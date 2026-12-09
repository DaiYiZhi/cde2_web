"""Shared runtime time-scale, pause, and control-port helpers."""

from __future__ import annotations

import json
import math
import queue
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any


MIN_DT_OUT = 1.0e-6
MIN_OUTPUT_FPS = 0.001
DEFAULT_OUTPUT_FPS = 30.0
SEEK_EPSILON = 1.0e-9


def _finite_float(value: Any, name: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be a finite number")
    return parsed


def _bool_value(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "paused"}
    return bool(value)


@dataclass(frozen=True)
class TimingSnapshot:
    time_scale: float
    output_fps: float
    dt_out: float
    paused: bool
    version: int
    clock_version: int = 0
    output_role: str = "display"

    def packet(self, ok: bool = True, error: str | None = None) -> dict[str, Any]:
        packet: dict[str, Any] = {
            "type": "runtime_timing",
            "ok": ok,
            "time_scale": self.time_scale,
            "output_fps": self.output_fps,
            "dt_out": self.dt_out,
            "paused": self.paused,
            "output_role": self.output_role,
        }
        if error:
            packet["error"] = error
        return packet


@dataclass(frozen=True)
class RuntimeSeek:
    previous_time: float
    target_time: float
    delta_seconds: float
    pause_after: bool


class RuntimeCommandRequest:
    """Runtime command received on the control port and applied by the stream loop."""

    def __init__(self, command: dict[str, Any]) -> None:
        self.command = command
        self._response: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)

    def wait(self, timeout: float) -> dict[str, Any] | None:
        try:
            return self._response.get(timeout=timeout)
        except queue.Empty:
            return None

    def respond(self, packet: dict[str, Any]) -> None:
        try:
            self._response.put_nowait(packet)
        except queue.Full:
            pass


class RuntimeTimingState:
    """Thread-safe runtime pacing state.

    `time_scale` is always the last positive speed. A requested `time_scale` of
    zero maps to `paused=True` and keeps the previous positive scale for resume.
    """

    def __init__(
        self,
        *,
        time_scale: float = 1.0,
        dt_out: float | None = None,
        output_fps: float | None = None,
        paused: bool = False,
        output_role: str = "display",
    ) -> None:
        scale = _finite_float(time_scale, "time_scale")
        if scale <= 0.0:
            raise ValueError("time_scale must be positive")
        if output_fps is None:
            if dt_out is not None and dt_out > 0.0:
                output_fps = scale / float(dt_out)
            else:
                output_fps = DEFAULT_OUTPUT_FPS
        fps = _finite_float(output_fps, "output_fps")
        if fps <= 0.0:
            raise ValueError("output_fps must be positive")
        self._lock = threading.Lock()
        self.activity = threading.Event()
        self.output_role = output_role
        self._time_scale = scale
        self._output_fps = max(MIN_OUTPUT_FPS, fps)
        self._paused = bool(paused)
        self._version = 0
        self._clock_version = 0

    def snapshot(self) -> TimingSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> TimingSnapshot:
        dt_out = max(MIN_DT_OUT, self._time_scale / self._output_fps)
        return TimingSnapshot(
            time_scale=self._time_scale,
            output_fps=self._output_fps,
            dt_out=dt_out,
            paused=self._paused,
            version=self._version,
            clock_version=self._clock_version,
            output_role=self.output_role,
        )

    def apply_command(self, command: dict[str, Any]) -> dict[str, Any]:
        if command.get("type") != "command" or command.get("command") != "runtime_timing":
            raise ValueError("not a runtime_timing command")

        with self._lock:
            changed = False
            old_clock = (self._time_scale, self._paused)
            requested_pause = command.get("paused")
            pause_set = "paused" in command
            next_paused = self._paused

            if "time_scale" in command:
                requested_scale = _finite_float(command.get("time_scale"), "time_scale")
                if requested_scale <= 0.0:
                    next_paused = True
                elif requested_scale != self._time_scale:
                    self._time_scale = requested_scale
                    changed = True
                    if not pause_set:
                        next_paused = False

            if "output_fps" in command and not (self.output_role == "physical" and command.get("output_scope") == "display"):
                requested_fps = _finite_float(command.get("output_fps"), "output_fps")
                if requested_fps <= 0.0:
                    raise ValueError("output_fps must be positive")
                next_fps = max(MIN_OUTPUT_FPS, requested_fps)
                if next_fps != self._output_fps:
                    self._output_fps = next_fps
                    changed = True

            if pause_set:
                next_paused = _bool_value(requested_pause)
            if next_paused != self._paused:
                self._paused = next_paused
                changed = True

            if changed:
                self._version += 1
            if old_clock != (self._time_scale, self._paused):
                self._clock_version += 1
            return {**self._snapshot_locked().packet(ok=True), "output_role": self.output_role}

    def set_paused(self, paused: bool) -> TimingSnapshot:
        with self._lock:
            next_paused = bool(paused)
            if next_paused != self._paused:
                self._paused = next_paused
                self._version += 1
                self._clock_version += 1
            return self._snapshot_locked()

    def touch(self) -> TimingSnapshot:
        with self._lock:
            self._version += 1
            self._clock_version += 1
            return self._snapshot_locked()


class RealtimePacer:
    """Wall-clock pacer that re-anchors on timing changes."""

    def __init__(self, *, max_sleep: float = 0.05) -> None:
        self.max_sleep = max(0.001, float(max_sleep))
        self.anchor_sim = 0.0
        self.anchor_wall = time.perf_counter()
        self.version = -1
        self.clock_key = None

    def reset(self, sim_time: float, snapshot: TimingSnapshot | None = None) -> None:
        self.anchor_sim = float(sim_time)
        self.anchor_wall = time.perf_counter()
        self.version = -1 if snapshot is None else snapshot.version
        self.clock_key = None if snapshot is None else snapshot.clock_version

    def wait(self, sim_time: float, timing: RuntimeTimingState) -> float:
        """Sleep until `sim_time` should be visible.

        Returns positive lag seconds when the runtime is behind schedule.
        """
        snapshot = timing.snapshot()
        if snapshot.paused:
            self.reset(sim_time, snapshot)
            return 0.0
        if snapshot.clock_version != self.clock_key:
            self.reset(sim_time, snapshot)
            return 0.0

        desired = max(0.0, (float(sim_time) - self.anchor_sim) / snapshot.time_scale)
        while True:
            latest = timing.snapshot()
            if latest.paused or latest.clock_version != snapshot.clock_version:
                self.reset(sim_time, latest)
                return 0.0
            elapsed = time.perf_counter() - self.anchor_wall
            delay = desired - elapsed
            if delay <= 0.0:
                return -delay
            time.sleep(min(delay, self.max_sleep))


class RuntimeControlServer:
    """Small localhost JSONL control server for runtime commands."""

    def __init__(
        self,
        host: str,
        port: int,
        timing: RuntimeTimingState,
        *,
        name: str = "runtime",
    ) -> None:
        self.host = host
        self.port = int(port)
        self.timing = timing
        self.name = name
        self._closed = threading.Event()
        self._statuses: queue.Queue[dict[str, Any]] = queue.Queue()
        self._commands: queue.Queue[RuntimeCommandRequest] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None

    def start(self) -> None:
        if self.port <= 0 or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def pop_statuses(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            try:
                out.append(self._statuses.get_nowait())
            except queue.Empty:
                return out

    def pop_commands(self) -> list[RuntimeCommandRequest]:
        out: list[RuntimeCommandRequest] = []
        while True:
            try:
                out.append(self._commands.get_nowait())
            except queue.Empty:
                return out

    def close(self) -> None:
        self._closed.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _serve(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            self._sock = server
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                server.bind((self.host, self.port))
                server.listen(4)
                server.settimeout(0.25)
                print(f"[{self.name}] runtime control listening on {self.host}:{self.port}", flush=True)
                while not self._closed.is_set():
                    try:
                        client, _address = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    threading.Thread(target=self._handle_client, args=(client,), daemon=True).start()
            finally:
                self._sock = None

    def _handle_client(self, client: socket.socket) -> None:
        with client:
            file = client.makefile("rwb")
            for raw in file:
                packet: dict[str, Any] = {}
                try:
                    decoded = json.loads(raw.decode("utf-8", errors="replace"))
                    if not isinstance(decoded, dict):
                        raise ValueError("command must be a JSON object")
                    packet = decoded
                    command_name = str(packet.get("command") or "")
                    if command_name == "runtime_timing":
                        response = self.timing.apply_command(packet)
                        self._statuses.put(response)
                        self.timing.activity.set()
                    elif command_name == "runtime_seek":
                        request = RuntimeCommandRequest(packet)
                        self._commands.put(request)
                        self.timing.activity.set()
                        self.timing.touch()
                        response = request.wait(0.75)
                        if response is None:
                            response = {"type": "runtime_seek", "ok": True, "queued": True}
                    else:
                        raise ValueError(f"unsupported runtime command: {command_name or '<missing>'}")
                except Exception as exc:
                    response_type = "runtime_seek" if packet.get("command") == "runtime_seek" else "runtime_timing"
                    response = {"type": response_type, "ok": False, "error": str(exc)}
                file.write((json.dumps(response, separators=(",", ":")) + "\n").encode("utf-8"))
                file.flush()


def parse_control_targets(values: list[str] | tuple[str, ...]) -> list[tuple[str, int]]:
    targets: list[tuple[str, int]] = []
    for raw in values:
        host, sep, port_text = str(raw).rpartition(":")
        if not sep or not host:
            raise ValueError(f"control target must be host:port: {raw!r}")
        port = int(port_text)
        if not (0 < port < 65536):
            raise ValueError(f"control target port out of range: {raw!r}")
        targets.append((host, port))
    return targets


def send_control_command(
    host: str,
    port: int,
    command: dict[str, Any],
    *,
    timeout: float = 1.0,
) -> dict[str, Any]:
    payload = (json.dumps(command, separators=(",", ":")) + "\n").encode("utf-8")
    with socket.create_connection((host, int(port)), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        file = sock.makefile("rb")
        line = file.readline()
    if not line:
        raise RuntimeError(f"no response from {host}:{port}")
    response = json.loads(line.decode("utf-8", errors="replace"))
    if not isinstance(response, dict):
        raise RuntimeError(f"invalid response from {host}:{port}")
    return response


def apply_runtime_timing_command(
    timing: RuntimeTimingState,
    command: dict[str, Any],
) -> dict[str, Any] | None:
    if command.get("type") != "command" or command.get("command") != "runtime_timing":
        return None
    try:
        return timing.apply_command(command)
    except Exception as exc:
        return timing.snapshot().packet(ok=False, error=str(exc))


def resolve_runtime_seek_command(
    command: dict[str, Any],
    *,
    current_time: float,
    t_end: float | None = None,
) -> RuntimeSeek | None:
    if command.get("type") != "command" or command.get("command") != "runtime_seek":
        return None
    previous = _finite_float(current_time, "current_time")
    if "target_time" in command:
        target = _finite_float(command.get("target_time"), "target_time")
    elif "delta_seconds" in command:
        delta = _finite_float(command.get("delta_seconds"), "delta_seconds")
        target = previous + delta
    else:
        raise ValueError("runtime_seek requires target_time or delta_seconds")

    if target < previous - SEEK_EPSILON:
        raise ValueError("runtime_seek cannot move backward")
    if t_end is not None and math.isfinite(float(t_end)):
        limit = float(t_end)
        if target > limit + SEEK_EPSILON:
            raise ValueError("runtime_seek target exceeds t_end")
        target = min(target, limit)
    target = max(target, previous)
    return RuntimeSeek(
        previous_time=previous,
        target_time=target,
        delta_seconds=target - previous,
        pause_after=_bool_value(command.get("pause_after", True)),
    )


def runtime_seek_packet(
    *,
    ok: bool,
    previous_time: float | None = None,
    target_time: float | None = None,
    delta_seconds: float | None = None,
    paused: bool | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    packet: dict[str, Any] = {"type": "runtime_seek", "ok": ok}
    if previous_time is not None:
        packet["previous_time"] = previous_time
    if target_time is not None:
        packet["target_time"] = target_time
    if delta_seconds is not None:
        packet["delta_seconds"] = delta_seconds
    if paused is not None:
        packet["paused"] = paused
    if error:
        packet["error"] = error
    return packet
