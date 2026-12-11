"""Single-writer TCP delivery with bounded ownership and reconnect baselines.

Display mode must be selected explicitly. Reliable mode never coalesces physical
samples and fails its producer on delivery loss. All encoding/socket I/O belongs
to the writer; the producer transfers a detached snapshot without waiting on I/O.
"""
from __future__ import annotations

from collections import deque
from contextlib import AbstractContextManager
import json
import select
import socket
import sys
import threading
import time

from .future_wire import binary_envelope, maybe_encode_future_packet
from . import state_frame

MAX_BYTES = 64 * 1024 * 1024
MAX_FRAME = 16 * 1024 * 1024
MAX_COMMAND_BYTES = 1024 * 1024
SEND_TIMEOUT = 2.0
REPLACEABLE = {"snapshot", "maneuver_state", "future_trails"}


def freeze(value, budget=MAX_BYTES):
    """Detach and conservatively charge Python storage plus UTF-8 encoding."""
    if isinstance(value, bytes):
        if len(value)*2+128 > budget:
            raise ValueError("Delivery input exceeds byte budget")
        return value, len(value)*2+128
    if isinstance(value, dict):
        result, size = {}, 128
        for k, v in value.items():
            item, cost = freeze(v, budget-size)
            result[k] = item
            size += cost+128+len(str(k))*12
            if size > budget:
                raise ValueError("Delivery input exceeds byte budget")
        return result, size
    if isinstance(value, (list, tuple)):
        result, size = [], 64
        for v in value:
            item, cost = freeze(v, budget-size)
            result.append(item)
            size += cost+8
            if size > budget:
                raise ValueError("Delivery input exceeds byte budget")
        return result, size
    if isinstance(value, str):
        if 64+len(value)*12 > budget:
            raise ValueError("Delivery input exceeds byte budget")
        return value, 64+len(value)*12
    if value is None or isinstance(value, (bool, int, float)):
        return value, 96
    raise TypeError(f"Unsupported delivery value: {type(value).__name__}")


class TCPSink(AbstractContextManager):
    def __init__(self, host, port, *, display=False, max_bytes=MAX_BYTES, timeout=SEND_TIMEOUT,
                 connect_async=False, frame_credit=False):
        self.address = (host, port)
        self.display, self.max_bytes, self.timeout = display, max_bytes, timeout
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.signal_reader, self.signal_writer = socket.socketpair()
        self.signal_reader.setblocking(False)
        self.signal_writer.setblocking(False)
        self.queue = deque()
        self.pending_bytes = self.inflight_bytes = 0
        self.peak_bytes = self.coalesced = self.encoded = self.failures = self.sent_bytes = 0
        self.commands = deque()
        self.command_bytes = 0
        self.closed = self.closing = self.broken = False
        self.error = None
        self.baseline = None
        self.needs_baseline = False
        self.epoch = 0
        self.kinematics = False
        self.frame_credit = frame_credit
        self.latest_frame = self.awaiting_frame = None
        self.activity = None
        self._socket = None
        if not (display and connect_async):
            try:
                self._socket = socket.create_connection(self.address, timeout=self.timeout)
                self._socket.setblocking(False)
            except OSError:
                self.signal_reader.close()
                self.signal_writer.close()
                raise
        self.thread = threading.Thread(target=self._run, name="cde2-tcp-delivery", daemon=True)
        self.thread.start()

    def _signal(self):
        self.wake.set()
        try:
            self.signal_writer.send(b"w")
        except (OSError, BlockingIOError):
            pass

    def set_baseline(self, factory):
        self.baseline = factory

    def _failure(self, reason):
        """Bookkeeping from either thread; only the writer closes its socket."""
        with self.lock:
            if self.broken:
                return  # One consumer session fails once.
            self.error = str(reason)
            self.failures += 1
            self.queue.clear()
            self.latest_frame = self.awaiting_frame = None
            self.pending_bytes = 0
            self.commands.clear()
            self.command_bytes = 0
            self.needs_baseline = self.display
            self.kinematics = False
            self.broken = True
        print(f"[delivery] consumer disconnected: {reason}; command delivery may be unknown", file=sys.stderr)
        self._signal()

    def _teardown(self):
        with self.lock:
            sock, self._socket = self._socket, None
            self.broken = False
            self.inflight_bytes = 0
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    def _enqueue(self, packet, options=None, *, binary_kind="future_trails"):
        if self.closed or self.closing:
            return
        with self.lock:
            if self.error and not self.display:
                raise RuntimeError(f"Reliable TCP delivery failed: {self.error}")
            if self._socket is None or self.needs_baseline:
                return
            session = self.epoch
        try:
            owned, size = freeze(packet, self.max_bytes)
        except (ValueError, TypeError) as exc:
            self._failure(exc)
            return
        kind = binary_kind if isinstance(owned, bytes) else owned.get("type")
        key = kind if self.display and kind in REPLACEABLE else None
        if isinstance(owned, dict) and (owned.get("trajectory_break") or owned.get("trajectory_events") or owned.get("sample_kind") == 2):
            key = None  # Exact sides are reliable ordering barriers, even in display mode.
        overflow = False
        with self.lock:
            if self._socket is None or self.needs_baseline or session != self.epoch:
                return
            credit_frame = self.frame_credit and isinstance(owned, bytes) and key == "snapshot"
            if self.frame_credit and (credit_frame or kind == "create_bodies"):
                if self.latest_frame is not None:
                    self.pending_bytes -= self.latest_frame[3]
                    self.latest_frame = None
                    self.coalesced += 1
                if kind == "create_bodies":
                    self.awaiting_frame = None
            elif key:
                # A reliable item is an ordering barrier, even if a matching
                # replaceable item exists on the other side of it.
                for index in range(len(self.queue)-1, -1, -1):
                    old = self.queue[index]
                    if old[2] is None:
                        break
                    if old[2] == key:
                        self.pending_bytes -= old[3]
                        del self.queue[index]
                        self.coalesced += 1
                        break
            if len(self.queue) >= 256 or self.pending_bytes+self.inflight_bytes+size > self.max_bytes:
                overflow = True
            else:
                item = (owned, options, key, size)
                if credit_frame:
                    self.latest_frame = item
                else:
                    self.queue.append(item)
                self.pending_bytes += size
                self.peak_bytes = max(self.peak_bytes, self.pending_bytes+self.inflight_bytes)
        if overflow:
            self._failure("TCP backlog exceeded byte/message budget")
        self._signal()

    def write(self, packet):
        if isinstance(packet, bytes) and packet.startswith(state_frame.MAGIC):
            self._enqueue(packet, binary_kind="snapshot")
            return
        if self.display and isinstance(packet, dict) and packet.get("type") == "create_bodies":
            packet = {**packet, "tcp_delivery": "display", "kinematic_format": state_frame.FORMAT}
        self._enqueue(packet)

    def write_kinematics(self, rows, scale, revision, header):
        self._enqueue(state_frame.encode(rows, scale, revision, header), binary_kind="snapshot")

    def write_future(self, packet, args):
        self._enqueue(packet, {"mode": getattr(args, "mode", "tcp"),
                               "future_wire_format": getattr(args, "future_wire_format", "auto")})

    def pop_commands(self):
        # Called only at a simulation boundary. Baseline and the subsequent
        # event cut are generated by the same authoritative thread.
        with self.lock:
            ready = self.needs_baseline and self._socket is not None and not self.broken
            session = self.epoch
        if ready and self.baseline is not None:
            packets = self.baseline()
            with self.lock:
                if self.broken or self._socket is None or self.epoch != session:
                    return []
                self.needs_baseline = False
            for packet in packets:
                self.write(packet)
        with self.lock:
            result = list(self.commands)
            self.commands.clear()
            self.command_bytes = 0
        return result

    def _read(self, sock, buffer):
        data = sock.recv(65536)
        if not data:
            raise ConnectionError("TCP peer closed")
        buffer.extend(data)
        if len(buffer) > MAX_COMMAND_BYTES:
            raise ValueError("TCP command frame exceeds budget")
        while b"\n" in buffer:
            line, _, rest = buffer.partition(b"\n")
            buffer[:] = rest
            value = json.loads(line)
            if not isinstance(value, dict):
                continue
            with self.lock:
                if value.get("type") == "display_subscribe" and value.get("kinematic_format") == state_frame.FORMAT:
                    self.kinematics = self.display
                    continue
                if self.frame_credit and value.get("type") == "kinematic_received":
                    if value.get("frame_sequence") == self.awaiting_frame:
                        self.awaiting_frame = None
                    continue
                if len(self.commands) >= 256 or self.command_bytes+len(line) > MAX_COMMAND_BYTES:
                    raise ValueError("TCP command queue exceeds budget")
                self.commands.append(value)
                self.command_bytes += len(line)
                if self.activity is not None:
                    self.activity.set()

    def _run(self):
        buffer = bytearray()
        payload = None
        started = 0.0
        while not self.closed:
            if self.broken:
                payload = None
                buffer.clear()
                self._teardown()
            sock = self._socket
            if sock is None:
                if not self.display or self.closing:
                    return
                if self.wake.wait(.25):
                    self.wake.clear()
                try:
                    connected = socket.create_connection(self.address, timeout=self.timeout)
                    connected.setblocking(False)
                    with self.lock:
                        if self.closed:
                            connected.close()
                            return
                        self._socket = connected
                        self.epoch += 1
                        self.needs_baseline = True
                        if self.activity is not None:
                            self.activity.set()
                        # Nothing queued for a previous consumer crosses the cut.
                        self.queue.clear()
                        self.pending_bytes = 0
                except OSError:
                    continue
                continue
            try:
                item = None
                if payload is None:
                    with self.lock:
                        terminal_waits = (self.latest_frame and self.kinematics and self.queue and
                                          isinstance(self.queue[0][0], dict) and self.queue[0][0].get("type") == "end")
                        if self.queue and not terminal_waits:
                            item = self.queue.popleft()
                        elif self.latest_frame and self.kinematics and self.awaiting_frame is None:
                            item, self.latest_frame = self.latest_frame, None
                            frame = item[0]
                            header_length = state_frame.PREFIX.unpack_from(frame)[3]
                            self.awaiting_frame = json.loads(frame[state_frame.PREFIX.size:
                                                                   state_frame.PREFIX.size+header_length])["frame_sequence"]
                        if item is not None:
                            self.pending_bytes -= item[3]
                            self.inflight_bytes = item[3]
                    if item is not None:
                        value, options, _, charge = item
                        if isinstance(value, bytes):
                            encoded = binary_envelope(value)
                        else:
                            binary = maybe_encode_future_packet(value, **options) if options else None
                            encoded = binary_envelope(binary) if binary is not None else json.dumps(
                                value, separators=(",", ":"), allow_nan=False).encode()+b"\n"
                        if len(encoded) > MAX_FRAME or len(encoded) > charge:
                            raise ValueError("TCP encoded frame exceeds budget")
                        payload = memoryview(encoded)
                        value = item = encoded = binary = None
                        self.encoded += 1
                        started = time.monotonic()
                if payload is not None and time.monotonic()-started > self.timeout:
                    raise TimeoutError("TCP send deadline exceeded")
                readable, writable, _ = select.select([sock, self.signal_reader], [sock] if payload is not None else [], [], .1)
                if self.signal_reader in readable:
                    self.signal_reader.recv(65536)
                if sock in readable:
                    self._read(sock, buffer)
                if writable and payload is not None:
                    count = sock.send(payload[:65536])
                    if count == 0:
                        raise ConnectionError("TCP write closed")
                    self.sent_bytes += count
                    payload = payload[count:]
                    if not payload:
                        payload = None
                        with self.lock:
                            self.inflight_bytes = 0
                if self.closing and payload is None and not self.queue:
                    return
            except (OSError, ValueError, TypeError, RecursionError) as exc:
                payload = None
                self._failure(exc)

    def close(self):
        self.closing = True
        self._signal()
        # Every frame has its own send deadline, so a draining writer either
        # makes progress within one deadline or fails; stop waiting on a stall.
        progress = None
        while self.thread.is_alive() and progress != (self.encoded, self.sent_bytes):
            progress = (self.encoded, self.sent_bytes)
            self.thread.join(timeout=self.timeout+.2)
        self.closed = True
        sock = self._socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        self.thread.join(timeout=self.timeout+.2)
        self.signal_reader.close()
        self.signal_writer.close()

    def __exit__(self, *args):
        self.close()
