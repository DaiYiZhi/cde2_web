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

    def packet(self, ok: bool = True, error: str | None = None) -> dict[str, Any]:
        packet: dict[str, Any] = {
            "type": "runtime_timing",
            "ok": ok,
            "time_scale": self.time_scale,
            "output_fps": self.output_fps,
            "dt_out": self.dt_out,
            "paused": self.paused,
        }
        if error:
            packet["error"] = error
        return packet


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
        self._time_scale = scale
        self._output_fps = max(MIN_OUTPUT_FPS, fps)
        self._paused = bool(paused)
        self._version = 0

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
        )

    def apply_command(self, command: dict[str, Any]) -> dict[str, Any]:
        if command.get("type") != "command" or command.get("command") != "runtime_timing":
            raise ValueError("not a runtime_timing command")

        with self._lock:
            changed = False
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

            if "output_fps" in command:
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
            return self._snapshot_locked().packet(ok=True)


class RealtimePacer:
    """Wall-clock pacer that re-anchors on timing changes."""

    def __init__(self, *, max_sleep: float = 0.05) -> None:
        self.max_sleep = max(0.001, float(max_sleep))
        self.anchor_sim = 0.0
        self.anchor_wall = time.perf_counter()
        self.version = -1

    def reset(self, sim_time: float, snapshot: TimingSnapshot | None = None) -> None:
        self.anchor_sim = float(sim_time)
        self.anchor_wall = time.perf_counter()
        self.version = -1 if snapshot is None else snapshot.version

    def wait(self, sim_time: float, timing: RuntimeTimingState) -> float:
        """Sleep until `sim_time` should be visible.

        Returns positive lag seconds when the runtime is behind schedule.
        """
        snapshot = timing.snapshot()
        if snapshot.paused:
            self.reset(sim_time, snapshot)
            return 0.0
        if snapshot.version != self.version:
            self.reset(sim_time, snapshot)
            return 0.0

        desired = max(0.0, (float(sim_time) - self.anchor_sim) / snapshot.time_scale)
        while True:
            latest = timing.snapshot()
            if latest.paused or latest.version != snapshot.version:
                self.reset(sim_time, latest)
                return 0.0
            elapsed = time.perf_counter() - self.anchor_wall
            delay = desired - elapsed
            if delay <= 0.0:
                return -delay
            time.sleep(min(delay, self.max_sleep))


class RuntimeControlServer:
    """Small localhost JSONL control server for runtime_timing commands."""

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
                try:
                    packet = json.loads(raw.decode("utf-8", errors="replace"))
                    if not isinstance(packet, dict):
                        raise ValueError("command must be a JSON object")
                    response = self.timing.apply_command(packet)
                    self._statuses.put(response)
                except Exception as exc:
                    response = self.timing.snapshot().packet(ok=False, error=str(exc))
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
