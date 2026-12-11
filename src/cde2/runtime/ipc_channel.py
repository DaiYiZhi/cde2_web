"""Bounded loopback JSONL requests dispatched on the simulation owner's thread."""
from __future__ import annotations

from concurrent.futures import Future
import json
import queue
import socket
import socketserver
import threading

from .delivery import MAX_COMMAND_BYTES


class _Handler(socketserver.StreamRequestHandler):
    timeout = 2.0

    def handle(self):
        while not self.server.stopping.is_set():
            try:
                line = self.rfile.readline(MAX_COMMAND_BYTES + 1)
                if not line or not line.endswith(b"\n") or len(line) > MAX_COMMAND_BYTES:
                    return
                command = json.loads(line)
                if not isinstance(command, dict) or command.get("type") != "command":
                    raise ValueError("Expected a command object")
                reply = Future()
                self.server.pending.put_nowait((command, reply))
                self.server.activity.set()
                try:
                    packet = reply.result(timeout=self.timeout)
                except TimeoutError:
                    reply.cancel()
                    raise ValueError("Command deadline exceeded")
            except (ValueError, RecursionError, queue.Full) as exc:
                packet = {"type": "sim_core_ack", "ok": False, "error": str(exc) or "Control queue full"}
            except OSError:
                return
            try:
                self.wfile.write(json.dumps(packet, separators=(",", ":"), allow_nan=False).encode() + b"\n")
            except OSError:
                return


class BoundaryControlServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, host, port, activity):
        if host not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Control host must be loopback")
        self.address_family = socket.AF_INET6 if host == "::1" else socket.AF_INET
        self.activity = activity
        self.stopping = threading.Event()
        self.pending = queue.Queue(maxsize=32)
        self.clients = threading.BoundedSemaphore(32)
        super().__init__((host, port), _Handler)
        self.thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05},
                                       name="sim-core-control")

    def __enter__(self):
        self.thread.start()
        return self

    def process_request(self, request, address):
        if self.clients.acquire(blocking=False):
            super().process_request(request, address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.clients.release()

    def drain(self, handle):
        for _ in range(32):
            try:
                command, reply = self.pending.get_nowait()
            except queue.Empty:
                return
            if reply.set_running_or_notify_cancel():
                try:
                    reply.set_result(handle(command))
                except Exception as exc:
                    reply.set_exception(exc)
                    raise

    def __exit__(self, *args):
        self.stopping.set()
        self.shutdown()
        self.thread.join()
        self.server_close()
