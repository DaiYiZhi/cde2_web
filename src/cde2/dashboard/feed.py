"""CDE2 Dashboard data feed: JSONL replay plus TCP client/server streams."""

from __future__ import annotations

import json
import select
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable

from cde2.runtime.future_wire import FUTURE_MAGIC, FUTURE_MAGIC_V2, binary_payload_length
from cde2.runtime import state_frame


_DISPLAY_DRAIN_SECONDS = 0.008


class StreamCommandChannel:
    """Thread-safe command bridge back to the active TCP streamer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self.sim_core_control: tuple[str, int] | None = None

    def attach(self, sock: socket.socket) -> None:
        with self._lock:
            self._sock = sock
            self.sim_core_control = None

    def detach(self, sock: socket.socket) -> None:
        with self._lock:
            if self._sock is sock:
                self._sock = None
                self.sim_core_control = None

    def send(self, command: dict[str, Any]) -> bool:
        if command.get("target") not in (None, "streamer", "runtime"):
            return False
        name = command.get("command")
        if not name:
            return False
        packet = {"type": "command", "command": name}
        allowed_fields = (
            "command_id", "entity_id", "expected_revision", "center_m", "radius_m", "throttle",
            "after_sequence", "entity_ids", "target_entity_id", "follow_focus",
            "request_id", "stream_instance_id", "plan", "plan_id", "preview_token",
            "effective_time_s", "replace_active", "horizon_s",
            "reference_body_id", "view_reference_body_id", "before_segment_id",
            "purpose", "edit_revision", "selected_node_id", "prediction_request_id",
            "selected_segment_id", "work_budget_ms",
            "progress_protocol", "state_protocol", "target_request_id",
            "future_horizon",
            "future_mode", "future_turns", "future_min_horizon", "future_max_angle_deg",
            "future_samples",
            "future_every",
            "future_max_points",
            "future_priority_indices",
            "future_priority_body_ids",
            "body_id",
            "idx",
            "source_index",
            "display_name",
            "group",
            "frame_mode",
            "frame_idx",
            "frame_body_id",
            "x",
            "y",
            "z",
            "vx",
            "vy",
            "vz",
            "radius",
            "visual",
            "duration_s",
            "thrust_n",
            "isp_s",
            "dry_mass_kg",
            "fuel_mass_kg",
            "direction",
            "axes",
            "central_body",
            "coordinate_system",
            "samples",
            "burn_id",
            "time_scale",
            "output_fps",
            "output_scope",
            "paused",
            "delta_seconds",
            "target_time",
            "pause_after",
        )
        for key in allowed_fields:
            if key in command:
                packet[key] = command[key]
        return self._send(packet)

    def subscribe_kinematics(self) -> bool:
        return self._send({"type": "display_subscribe", "kinematic_format": state_frame.FORMAT})

    def received_kinematics(self, sequence: int) -> bool:
        return self._send({"type": "kinematic_received", "frame_sequence": sequence})

    def _send(self, packet) -> bool:
        payload = (json.dumps(packet, separators=(",", ":")) + "\n").encode("utf-8")
        with self._lock:
            if self._sock is None:
                return False
            try:
                self._sock.sendall(payload)
                return True
            except OSError:
                self._sock = None
                return False


def parse_jsonl_line(line: str) -> dict[str, Any] | None:
    """Parse a single JSONL line into a packet dict. Returns None on failure."""
    line = line.strip()
    if not line:
        return None
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        return None


def convert_create_bodies(packet: dict) -> dict:
    """Convert rebound.jolt.kinematic.v1 create_bodies to dashboard init frame."""
    bodies = []
    for b in packet.get("bodies", []):
        body = {
            "id": b.get("display_name") or b.get("body_id", ""),
            "body_id": b.get("body_id", ""),
            "idx": b.get("source_index", 0),
            "m": b.get("mass", 0.0),
            "r": b.get("shape", {}).get("radius", 0.0),
            "tags": b.get("tags", {}),
        }
        if isinstance(b.get("visual"), dict):
            body["visual"] = b["visual"]
        bodies.append(body)
    init = {
        "type": "init",
        "schema": packet.get("schema", ""),
        "bodies": bodies,
    }
    if isinstance(packet.get("units"), dict):
        init["units"] = packet["units"]
    if packet.get("G") is not None:
        init["G"] = packet.get("G")
    if packet.get("position_scale") is not None:
        init["position_scale"] = packet.get("position_scale")
    if packet.get("radius_scale") is not None:
        init["radius_scale"] = packet.get("radius_scale")
    if isinstance(packet.get("time_basis"), dict):
        init["time_basis"] = packet["time_basis"]
    for key in ("stream_instance_id", "context_revision", "maneuver_capabilities", "metadata_revision",
                "event_sequence", "sim_core_protocol", "total_sim_entities", "displayed_entities"):
        if key in packet:
            init[key] = packet[key]
    return init


def convert_snapshot(packet: dict) -> dict:
    """Convert rebound.jolt.kinematic.v1 snapshot to dashboard state frame."""
    bodies = []
    for b in packet.get("bodies", []):
        pos = b.get("position", [0, 0, 0])
        vel = b.get("linear_velocity", [0, 0, 0])
        body = {
            "idx": b.get("source_index", 0),
            "id": b.get("body_id", ""),
            "body_id": b.get("body_id", ""),
            "x": pos[0],
            "y": pos[1],
            "z": pos[2],
            "vx": vel[0],
            "vy": vel[1],
            "vz": vel[2],
            "m": b.get("mass", 0.0),
        }
        radius = b.get("radius")
        if radius is None:
            radius = b.get("shape", {}).get("radius")
        if radius is not None:
            body["r"] = radius
        if b.get("display_name"):
            body["display_name"] = b["display_name"]
        if isinstance(b.get("tags"), dict):
            body["tags"] = b["tags"]
        if isinstance(b.get("visual"), dict):
            body["visual"] = b["visual"]

        accel = b.get("acceleration", b.get("acceleration_cm_s2"))
        if isinstance(accel, (list, tuple)) and len(accel) == 3:
            body["ax"] = accel[0]
            body["ay"] = accel[1]
            body["az"] = accel[2]

        bodies.append(body)

    return {
        "type": "state",
        "t": packet.get("time", 0.0),
        "bodies": bodies,
        **{key: packet[key] for key in ("authoritative_time_s", "sampling_kind", "sample_kind", "trajectory_id", "trajectory_events", "trajectory_break", "thrust_acceleration", "energy", "energy_time_s") if key in packet},
    }


def convert_future_trails(packet: dict) -> dict:
    """Convert future trajectory packets to dashboard-facing coordinates."""
    trails = []
    for trail in packet.get("trails", []):
        trails.append(
            {
                "idx": trail.get("source_index", trail.get("idx", 0)),
                "id": trail.get("body_id", ""),
                "kind": trail.get("kind", "prediction"),
                "points": trail.get("points", []),
            }
        )
    return {
        "type": "future_trails",
        "schema": packet.get("schema", ""),
        "t": packet.get("time", packet.get("t0", 0.0)),
        "t0": packet.get("t0", packet.get("time", 0.0)),
        "horizon": packet.get("horizon", 0.0),
        "dt": packet.get("dt", 0.0),
        "source": packet.get("source", "unknown"),
        "trails": trails,
        **{key: packet[key] for key in ("sampling_kind", "trajectory_id", "trajectory_events", "sample_kinds") if key in packet},
    }


def dispatch_packet(packet: dict, broadcast: Callable[[dict], None]) -> bool:
    """Convert one CDE2 JSONL packet and broadcast it.

    Returns True when the packet marks the end of the current stream.
    """
    ptype = packet.get("type")
    if ptype == "create_bodies":
        broadcast(convert_create_bodies(packet))
    elif ptype == "snapshot":
        broadcast(convert_snapshot(packet))
    elif ptype == "future_trails":
        broadcast(convert_future_trails(packet))
    elif ptype in {"maneuver_result", "maneuver_state", "maneuver_state_delta", "maneuver_event"}:
        broadcast(packet)
    elif ptype in {"runtime_timing", "runtime_seek", "body_visuals", "sim_core_ack", "sim_core_events"}:
        broadcast(packet)
    elif ptype == "end":
        broadcast({"type": "end", "t": packet.get("time", 0.0)})
        return True
    return False


def replay_jsonl(
    path: str | Path,
    broadcast: Callable[[dict], None],
    speed: float = 1.0,
) -> None:
    """Replay a JSONL file, calling broadcast() for each converted frame."""
    prev_t: float | None = None
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            packet = parse_jsonl_line(line)
            if packet is None:
                continue

            if packet.get("type") == "snapshot":
                cur_t = packet.get("time", 0.0)
                if prev_t is not None and speed > 0:
                    dt = (cur_t - prev_t) / speed
                    if dt > 0:
                        time.sleep(min(dt, 0.5))
                prev_t = cur_t

            if dispatch_packet(packet, broadcast):
                break


def _read_exact(sock: socket.socket, size: int, initial: bytes) -> bytes | None:
    if len(initial) == size:
        return initial
    chunks = [initial]
    remaining = size - len(initial)
    while remaining > 0:
        data = sock.recv(min(65536, remaining))
        if not data:
            return None
        chunks.append(data)
        remaining -= len(data)
    return b"".join(chunks)


def _read_jsonl_socket(sock: socket.socket, broadcast: Callable[[dict | bytes], None], command_channel=None) -> None:
    """Read newline-delimited CDE2 JSON packets from a connected socket."""
    buf = bytearray()
    scanned = 0
    limit = 16 * 1024 * 1024
    metadata_revision = None
    body_count = 0
    announced = False
    display = False
    frame_credit = False
    pending: dict[str, dict] = {}
    deadline = 0.0

    def flush():
        for packet in pending.values():
            if isinstance(packet, state_frame.KinematicFrame):
                broadcast(packet)
            else:
                dispatch_packet(packet, broadcast)
        pending.clear()

    while True:
        if pending and (time.monotonic() >= deadline or not select.select([sock], [], [], 0)[0]):
            flush()
        try:
            data = sock.recv(65536)
        except OSError:
            flush()
            raise
        if not data:
            flush()
            break
        buf.extend(data)
        start = 0
        while True:
            newline = buf.find(b"\n", scanned)
            if newline < 0:
                if len(buf) - start > limit:
                    flush()
                    raise ValueError("Stream frame exceeds delivery budget")
                del buf[:start]
                scanned = len(buf)
                break
            if newline - start > limit:
                flush()
                raise ValueError("Stream frame exceeds delivery budget")
            line = bytes(memoryview(buf)[start:newline])
            scanned = start = newline + 1
            payload_size = binary_payload_length(line)
            if payload_size is not None:
                if not 0 <= payload_size <= limit:
                    raise ValueError("Binary frame exceeds delivery budget")
                if len(buf) - start < payload_size:
                    flush()
                end = min(len(buf), start + payload_size)
                payload = _read_exact(sock, payload_size, bytes(memoryview(buf)[start:end]))
                scanned = start = end
                if payload is None:
                    return
                if payload.startswith(state_frame.MAGIC):
                    if not display:
                        raise ValueError("Kinematic frame needs a display baseline")
                    frame = state_frame.KinematicFrame.read(payload, metadata_revision, body_count)
                    if frame_credit and (type(frame.header.get("frame_sequence")) is not int or frame.header["frame_sequence"] < 1):
                        raise ValueError("Invalid sim_core frame sequence")
                    if frame_credit and command_channel is not None:
                        command_channel.received_kinematics(frame.header["frame_sequence"])
                    if not pending:
                        deadline = time.monotonic() + _DISPLAY_DRAIN_SECONDS
                    pending.pop("snapshot", None)
                    pending["snapshot"] = frame
                    if time.monotonic() >= deadline:
                        flush()
                else:
                    if frame_credit and not payload.startswith((FUTURE_MAGIC, FUTURE_MAGIC_V2)):
                        raise ValueError("Unknown sim_core binary frame")
                    flush()
                    broadcast(payload)
                continue
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            packet = parse_jsonl_line(text)
            if packet is None:
                continue
            kind = packet.get("type")
            if kind == "snapshot" and packet.get("metadata_revision") != metadata_revision:
                flush()
                raise ValueError("Telemetry metadata baseline is missing")
            if (display and kind in ("snapshot", "maneuver_state")
                    and not packet.get("trajectory_break") and not packet.get("trajectory_events") and packet.get("sample_kind") != 2):
                if not pending:
                    deadline = time.monotonic() + _DISPLAY_DRAIN_SECONDS
                # Reinsertion keeps the relative wire order of the surviving packets.
                pending.pop(kind, None)
                pending[kind] = packet
                if time.monotonic() >= deadline:
                    flush()
                continue
            flush()
            if kind == "create_bodies":
                metadata_revision = packet.get("metadata_revision")
                body_count = len(packet.get("bodies", []))
                display = metadata_revision is not None and packet.get("tcp_delivery") == "display"
                frame_credit = packet.get("sim_core_protocol") == "cde2.sim-core.v1"
                if command_channel is not None:
                    endpoint = packet.get("control_endpoint")
                    command_channel.sim_core_control = (tuple(endpoint) if frame_credit and isinstance(endpoint, list)
                        and len(endpoint) == 2 and endpoint[0] in ("localhost", "127.0.0.1", "::1")
                        and type(endpoint[1]) is int else None)
                if display and command_channel and packet.get("kinematic_format") == state_frame.FORMAT:
                    command_channel.subscribe_kinematics()
            dispatch_packet(packet, broadcast)
            if packet.get("type") == "create_bodies" and not announced:
                # The first baseline of a connection is the reconnect cut;
                # later topology updates are not new delivery sessions.
                announced = True
                print("[dashboard] CDE2 producer baseline received", flush=True)
                broadcast({"type": "stream_delivery", "connected": True,
                           "stream_instance_id": packet.get("stream_instance_id")})


def tcp_client(
    host: str,
    port: int,
    broadcast: Callable[[dict], None],
    command_channel: StreamCommandChannel | None = None,
) -> None:
    """Connect to an existing TCP JSONL stream and broadcast each frame."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    print(f"[dashboard] connecting to {host}:{port} ...")
    try:
        sock.connect((host, port))
        print(f"[dashboard] connected to {host}:{port}")
        if command_channel is not None:
            command_channel.attach(sock)
        _read_jsonl_socket(sock, broadcast, command_channel)
    except ConnectionRefusedError:
        print(f"[dashboard] connection refused: {host}:{port}")
    except KeyboardInterrupt:
        pass
    finally:
        if command_channel is not None:
            command_channel.detach(sock)
        sock.close()
        broadcast({"type": "stream_delivery", "connected": False})
        print("[dashboard] disconnected")


def tcp_server(
    host: str,
    port: int,
    broadcast: Callable[[dict], None],
    command_channel: StreamCommandChannel | None = None,
) -> None:
    """Listen for CDE2 JSONL streams, e.g. ``python -m cde2.streams.rebound``."""
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server_sock.bind((host, port))
        server_sock.listen(4)
        print(f"[dashboard] listening for CDE2 JSONL on {host}:{port}")
        while True:
            client, address = server_sock.accept()
            peer = f"{address[0]}:{address[1]}"
            print(f"[dashboard] CDE2 stream connected: {peer}")
            try:
                with client:
                    if command_channel is not None:
                        command_channel.attach(client)
                    _read_jsonl_socket(client, broadcast, command_channel)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                print(f"[dashboard] CDE2 stream error from {peer}: {exc}")
            finally:
                if command_channel is not None:
                    command_channel.detach(client)
                broadcast({"type": "stream_delivery", "connected": False})
                print(f"[dashboard] CDE2 stream disconnected: {peer}")
    except KeyboardInterrupt:
        pass
    finally:
        server_sock.close()
