#!/usr/bin/env python3
"""Stream a CDE2TRK1 trajectory rail cache as JSONL kinematic body frames."""

from __future__ import annotations

import argparse
from array import array
import copy
import hashlib
import json
import queue
import socket
import struct
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Sequence

from cde2.gmat_bridge.client import BridgeClientError
from cde2.gmat_bridge.maneuver import (
    GmatFiniteBurnRequest,
    finite_burn_required_fuel_kg,
    plan_finite_burn_subprocess as _legacy_plan_finite_burn_subprocess,
)
from cde2.gmat_bridge.runtime import add_gmat_bridge_arguments, bridge_client_from_args
from cde2.runtime.future_wire import (
    binary_envelope,
    encode_future_trails_arrays,
    maybe_encode_future_packet,
    should_write_binary_future,
)
from cde2.runtime.timing import (
    RealtimePacer,
    RuntimeCommandRequest,
    RuntimeControlServer,
    RuntimeTimingState,
    apply_runtime_timing_command,
    resolve_runtime_seek_command,
    runtime_seek_packet,
)
from cde2.runtime.time_basis import time_basis_from_metadata, utcgregorian_at
from cde2.runtime.paths import runtime_paths


PATHS = runtime_paths()
ROOT = PATHS.app_root
LOCAL_REBOUND = ROOT / "third_party" / "rebound"
DEFAULT_INPUT = PATHS.temp_root / "ephemeris" / "rails" / "solar_system_de440.trk"
DEFAULT_OUTPUT = PATHS.temp_root / "streams" / "rails_jolt_stream.jsonl"
MAGIC = b"CDE2TRK1"
SCHEMA = "rebound.jolt.kinematic.v1"
MIN_FUTURE_EVERY = 60.0
MAX_FUTURE_WORKERS = 128
RAIL_FRAME_CACHE_SIZE = 8
G_BY_DISTANCE_UNIT = {
    "cm": 6.67430e-5,
    "m": 6.67430e-11,
    "km": 6.67430e-20,
}
rebound = None
_BURN_COUNTER = 0

# Compatibility injection point for existing pure-Python runtime tests. Production
# parsers always set ``gmat_mode`` and therefore never use the local subprocess.
plan_finite_burn_subprocess = _legacy_plan_finite_burn_subprocess


def next_burn_id() -> str:
    global _BURN_COUNTER
    _BURN_COUNTER += 1
    return f"burn_{int(time.time() * 1000):x}_{_BURN_COUNTER}"


class ReboundUnavailableError(RuntimeError):
    pass


def load_rebound_module() -> Any:
    global rebound
    if rebound is not None:
        return rebound

    try:
        import rebound as rebound_module
    except Exception as first_exc:  # pragma: no cover - depends on local environment
        if LOCAL_REBOUND.exists():
            sys.path.insert(0, str(LOCAL_REBOUND))
            try:
                import rebound as rebound_module
            except Exception as second_exc:
                raise ReboundUnavailableError(
                    "Could not import rebound. Install it with `pip install rebound` or build "
                    "the vendored third_party/rebound Python package first. The local source tree exists "
                    "but its compiled library was not loadable."
                ) from second_exc
        else:
            raise ReboundUnavailableError("Could not import rebound. Install it with `pip install rebound`.") from first_exc

    rebound = rebound_module
    return rebound_module


class RailTable:
    def __init__(self, path: Path) -> None:
        self.path = path
        with path.open("rb") as f:
            magic = f.read(len(MAGIC))
            if magic != MAGIC:
                raise ValueError(f"Unsupported rail cache magic in {path}")
            header_len = struct.unpack("<I", f.read(4))[0]
            self.header = json.loads(f.read(header_len).decode("utf-8"))
            self.data_offset = len(MAGIC) + 4 + header_len

        self.frame_count = int(self.header["frame_count"])
        self.body_count = int(self.header["body_count"])
        self.sample_dt = float(self.header["sample_dt_seconds"])
        self.bodies = list(self.header["bodies"])
        expected = self.frame_count * self.body_count * 6 * 8
        actual = path.stat().st_size - self.data_offset
        if actual != expected:
            raise ValueError(f"Rail data size mismatch: {actual} != {expected}")
        self._file = path.open("rb")
        self._frame_cache: dict[int, list[tuple[float, float, float, float, float, float]]] = {}
        self._frame_cache_order: list[int] = []

    def close(self) -> None:
        self._file.close()

    def _read_frame(self, frame_index: int) -> list[tuple[float, float, float, float, float, float]]:
        frame_index = max(0, min(frame_index, self.frame_count - 1))
        cached = self._frame_cache.get(frame_index)
        if cached is not None:
            return cached
        offset = self.data_offset + frame_index * self.body_count * 6 * 8
        self._file.seek(offset)
        raw = self._file.read(self.body_count * 6 * 8)
        values = struct.unpack("<" + "6d" * self.body_count, raw)
        frame = [tuple(values[i * 6:(i + 1) * 6]) for i in range(self.body_count)]
        self._frame_cache[frame_index] = frame
        self._frame_cache_order.append(frame_index)
        while len(self._frame_cache_order) > RAIL_FRAME_CACHE_SIZE:
            old = self._frame_cache_order.pop(0)
            self._frame_cache.pop(old, None)
        return frame

    def sample(self, t_seconds: float) -> list[tuple[float, float, float, float, float, float]]:
        if self.frame_count <= 1 or self.sample_dt <= 0:
            return self._read_frame(0)
        position = max(0.0, min(t_seconds / self.sample_dt, self.frame_count - 1))
        left = int(position)
        if left >= self.frame_count - 1:
            return self._read_frame(self.frame_count - 1)
        alpha = position - left
        a = self._read_frame(left)
        b = self._read_frame(left + 1)
        out = []
        for av, bv in zip(a, b):
            out.append(tuple(av[i] + (bv[i] - av[i]) * alpha for i in range(6)))
        return out


def stream_time_basis(table: RailTable, args: argparse.Namespace) -> dict[str, Any] | None:
    return time_basis_from_metadata(
        table.header,
        override_epoch=getattr(args, "epoch_utcgregorian", ""),
        source="rail",
    )


class Sink(AbstractContextManager):
    def write(self, packet: dict[str, Any]) -> None:
        raise NotImplementedError

    def write_future(self, packet: dict[str, Any] | bytes, args: argparse.Namespace) -> None:
        self.write(packet)

    def pop_commands(self) -> list[dict[str, Any]]:
        return []

    def close(self) -> None:
        pass

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class StdoutSink(Sink):
    def write(self, packet: dict[str, Any]) -> None:
        print(json.dumps(packet, separators=(",", ":")), flush=True)


class FileSink(Sink):
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("w", encoding="utf-8", newline="\n")

    def write(self, packet: dict[str, Any]) -> None:
        self._file.write(json.dumps(packet, separators=(",", ":")) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()


class TCPSink(Sink):
    def __init__(self, host: str, port: int) -> None:
        self._socket = socket.create_connection((host, port))
        self._commands: queue.Queue[dict[str, Any]] = queue.Queue()
        self._closed = False
        self._reader = threading.Thread(target=self._read_commands, daemon=True)
        self._reader.start()

    def write(self, packet: dict[str, Any]) -> None:
        self._socket.sendall(json.dumps(packet, separators=(",", ":")).encode("utf-8") + b"\n")

    def write_future(self, packet: dict[str, Any] | bytes, args: argparse.Namespace) -> None:
        if isinstance(packet, bytes):
            self._socket.sendall(binary_envelope(packet))
            return
        payload = maybe_encode_future_packet(
            packet,
            mode=getattr(args, "mode", "tcp"),
            future_wire_format=getattr(args, "future_wire_format", "auto"),
        )
        if payload is None:
            self.write(packet)
            return
        self._socket.sendall(binary_envelope(payload))

    def _read_commands(self) -> None:
        buf = bytearray()
        while not self._closed:
            try:
                data = self._socket.recv(4096)
            except OSError:
                break
            if not data:
                break
            buf.extend(data)
            while True:
                newline = buf.find(b"\n")
                if newline < 0:
                    break
                line = bytes(buf[:newline])
                del buf[:newline + 1]
                try:
                    packet = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(packet, dict):
                    self._commands.put(packet)

    def pop_commands(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            try:
                out.append(self._commands.get_nowait())
            except queue.Empty:
                return out

    def close(self) -> None:
        self._closed = True
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()


class UDPSink(Sink):
    def __init__(self, host: str, port: int) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._address = (host, port)

    def write(self, packet: dict[str, Any]) -> None:
        payload = json.dumps(packet, separators=(",", ":")).encode("utf-8")
        if len(payload) > 65000:
            raise RuntimeError("UDP packet is too large; use tcp or file")
        self._socket.sendto(payload, self._address)

    def close(self) -> None:
        self._socket.close()


def make_sink(args: argparse.Namespace) -> Sink:
    if args.mode == "stdout":
        return StdoutSink()
    if args.mode == "file":
        return FileSink(Path(args.output))
    if args.mode == "tcp":
        return TCPSink(args.host, args.port)
    if args.mode == "udp":
        return UDPSink(args.host, args.port)
    raise ValueError(args.mode)


def _command_float(command: dict[str, Any], key: str, fallback: float = 0.0) -> float:
    try:
        return float(command.get(key, fallback))
    except (TypeError, ValueError):
        return fallback


def _command_int(command: dict[str, Any], key: str, fallback: int = -1) -> int:
    try:
        return int(float(command.get(key, fallback)))
    except (TypeError, ValueError):
        return fallback


def _command_vector3(command: dict[str, Any], key: str, fallback: tuple[float, float, float]) -> tuple[float, float, float]:
    value = command.get(key)
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            return (float(value[0]), float(value[1]), float(value[2]))
        except (TypeError, ValueError):
            return fallback
    if isinstance(value, dict):
        try:
            return (float(value.get("x", fallback[0])), float(value.get("y", fallback[1])), float(value.get("z", fallback[2])))
        except (TypeError, ValueError):
            return fallback
    return fallback


def _body_tag_float(body: dict[str, Any], key: str, fallback: float) -> float:
    tags = body.get("tags")
    if isinstance(tags, dict):
        try:
            value = float(tags.get(key, fallback))
            if value == value:
                return value
        except (TypeError, ValueError):
            pass
    return fallback


def _body_tag_optional_float(body: dict[str, Any], key: str) -> float | None:
    tags = body.get("tags")
    if isinstance(tags, dict) and key in tags:
        try:
            value = float(tags.get(key))
            if value == value:
                return value
        except (TypeError, ValueError):
            pass
    return None


def _normalize_id(value: Any) -> str:
    return str(value or "").strip().lower()


def _sanitize_body_id(value: Any, fallback: str) -> str:
    raw = str(value or "").strip() or fallback
    cleaned = []
    for char in raw:
        if char.isalnum() or char in ("_", "-", "."):
            cleaned.append(char)
        elif char.isspace():
            cleaned.append("_")
    body_id = "".join(cleaned).strip("._-")
    return body_id or fallback


def _unique_dynamic_body_id(table: RailTable, dynamic_bodies: list[dict[str, Any]], requested: str, fallback: str) -> str:
    existing = {_normalize_id(body.get("body_id")) for body in table.bodies}
    existing.update(_normalize_id(body.get("body_id")) for body in dynamic_bodies)
    base = _sanitize_body_id(requested, fallback)
    candidate = base
    suffix = 1
    while _normalize_id(candidate) in existing:
        suffix += 1
        candidate = f"{base}_{suffix}"
    return candidate


def _sample_time(sample: dict[str, Any]) -> float:
    return float(sample.get("t_s", sample.get("t", 0.0)) or 0.0)


def _sample_state(sample: dict[str, Any]) -> tuple[float, float, float, float, float, float]:
    return (
        float(sample.get("x", 0.0) or 0.0),
        float(sample.get("y", 0.0) or 0.0),
        float(sample.get("z", 0.0) or 0.0),
        float(sample.get("vx", 0.0) or 0.0),
        float(sample.get("vy", 0.0) or 0.0),
        float(sample.get("vz", 0.0) or 0.0),
    )


def interpolate_burn_samples(samples: list[dict[str, Any]], elapsed: float) -> tuple[float, float, float, float, float, float]:
    if not samples:
        raise ValueError("active burn has no samples")
    if len(samples) == 1 or elapsed <= _sample_time(samples[0]):
        return _sample_state(samples[0])
    for index in range(1, len(samples)):
        left = samples[index - 1]
        right = samples[index]
        left_t = _sample_time(left)
        right_t = _sample_time(right)
        if elapsed <= right_t or index == len(samples) - 1:
            if right_t <= left_t:
                return _sample_state(right)
            alpha = max(0.0, min(1.0, (elapsed - left_t) / (right_t - left_t)))
            left_state = _sample_state(left)
            right_state = _sample_state(right)
            return tuple(
                left_value + (right_value - left_value) * alpha
                for left_value, right_value in zip(left_state, right_state)
            )  # type: ignore[return-value]
    return _sample_state(samples[-1])


def burn_state_at(active_burn: dict[str, Any], t: float) -> tuple[float, float, float, float, float, float] | None:
    samples = active_burn.get("samples")
    if not isinstance(samples, list) or not samples:
        return None
    start_t = float(active_burn.get("start_t", 0.0) or 0.0)
    elapsed = float(t) - start_t
    if elapsed < -1.0e-9:
        return None
    return interpolate_burn_samples(samples, elapsed)


def dynamic_state_at(body: dict[str, Any], t: float) -> tuple[float, float, float, float, float, float]:
    active_burn = body.get("active_burn")
    if isinstance(active_burn, dict):
        burn_state = burn_state_at(active_burn, t)
        if burn_state is not None:
            return burn_state
    x, y, z, vx, vy, vz = body["state"]
    dt = float(t) - float(body.get("t0", 0.0))
    return (x + vx * dt, y + vy * dt, z + vz * dt, vx, vy, vz)


def dynamic_backend(args: argparse.Namespace) -> str:
    backend = str(getattr(args, "dynamic_backend", "rebound") or "rebound").strip().lower()
    if not getattr(args, "dynamic_gravity", True):
        return "constant"
    if backend not in {"rebound", "rk4", "constant"}:
        return "rebound"
    return backend


def source_gravity_constant(table: RailTable) -> float | None:
    units = table.header.get("units", {})
    source_unit = str(units.get("position", "")).lower() if isinstance(units, dict) else ""
    return G_BY_DISTANCE_UNIT.get(source_unit)


def scaled_gravity_constant(table: RailTable, args: argparse.Namespace) -> float | None:
    source_g = source_gravity_constant(table)
    if source_g is None:
        return None
    return source_g * float(args.position_scale or 1.0) ** 3


def gravity_sources(table: RailTable) -> list[tuple[int, float]]:
    sources: list[tuple[int, float]] = []
    for i, body in enumerate(table.bodies):
        try:
            mass = float(body.get("mass_kg", 0.0))
        except (TypeError, ValueError):
            mass = 0.0
        if mass > 0.0:
            sources.append((i, mass))
    return sources


def dynamic_acceleration(
    position: tuple[float, float, float],
    rail_states: list[tuple[float, float, float, float, float, float]],
    sources: list[tuple[int, float]],
    G: float,
    softening: float,
) -> tuple[float, float, float]:
    x, y, z = position
    ax = ay = az = 0.0
    eps2 = max(0.0, softening) ** 2
    for source_index, mass in sources:
        sx, sy, sz = rail_states[source_index][:3]
        dx = sx - x
        dy = sy - y
        dz = sz - z
        r2 = dx * dx + dy * dy + dz * dz + eps2
        if r2 <= 0.0:
            continue
        inv_r = r2 ** -0.5
        factor = G * mass * inv_r * inv_r * inv_r
        ax += dx * factor
        ay += dy * factor
        az += dz * factor
    return ax, ay, az


def rk4_dynamic_step(
    state: tuple[float, float, float, float, float, float],
    dt: float,
    rail_start: list[tuple[float, float, float, float, float, float]],
    rail_mid: list[tuple[float, float, float, float, float, float]],
    rail_end: list[tuple[float, float, float, float, float, float]],
    sources: list[tuple[int, float]],
    G: float,
    softening: float,
) -> tuple[float, float, float, float, float, float]:
    def deriv(
        rail_states: list[tuple[float, float, float, float, float, float]],
        x: float,
        y: float,
        z: float,
        vx: float,
        vy: float,
        vz: float,
    ) -> tuple[float, float, float, float, float, float]:
        ax, ay, az = dynamic_acceleration((x, y, z), rail_states, sources, G, softening)
        return vx, vy, vz, ax, ay, az

    x, y, z, vx, vy, vz = state
    k1 = deriv(rail_start, x, y, z, vx, vy, vz)
    k2 = deriv(
        rail_mid,
        x + k1[0] * dt * 0.5,
        y + k1[1] * dt * 0.5,
        z + k1[2] * dt * 0.5,
        vx + k1[3] * dt * 0.5,
        vy + k1[4] * dt * 0.5,
        vz + k1[5] * dt * 0.5,
    )
    k3 = deriv(
        rail_mid,
        x + k2[0] * dt * 0.5,
        y + k2[1] * dt * 0.5,
        z + k2[2] * dt * 0.5,
        vx + k2[3] * dt * 0.5,
        vy + k2[4] * dt * 0.5,
        vz + k2[5] * dt * 0.5,
    )
    k4 = deriv(
        rail_end,
        x + k3[0] * dt,
        y + k3[1] * dt,
        z + k3[2] * dt,
        vx + k3[3] * dt,
        vy + k3[4] * dt,
        vz + k3[5] * dt,
    )
    values = []
    for i, value in enumerate(state):
        values.append(value + dt * (k1[i] + 2.0 * k2[i] + 2.0 * k3[i] + k4[i]) / 6.0)
    return tuple(values)  # type: ignore[return-value]


class RailDrivenReboundRuntime:
    def __init__(self, table: RailTable, args: argparse.Namespace, dynamic_bodies: list[dict[str, Any]], t: float) -> None:
        rb = load_rebound_module()
        self.table = table
        self.args = args
        self.sources = gravity_sources(table)
        self.G = source_gravity_constant(table)
        self.softening = float(getattr(args, "dynamic_softening", 0.0) or 0.0)
        self.body_ids = [int(body["source_index"]) for body in dynamic_bodies]
        self.sim = rb.Simulation()
        self.sim.G = 0.0
        self.sim.integrator = "ias15"
        self.sim.t = float(t)
        for body in dynamic_bodies:
            x, y, z, vx, vy, vz = dynamic_state_at(body, t)
            self.sim.add(m=0.0, x=x, y=y, z=z, vx=vx, vy=vy, vz=vz)
        if self.G is not None and self.G > 0.0 and self.sources:
            self.sim.additional_forces = self._additional_forces

    def _additional_forces(self, reb_sim: Any) -> None:
        sim = reb_sim.contents if hasattr(reb_sim, "contents") else reb_sim
        particles = sim.particles
        rail_states = self.table.sample(float(sim.t))
        eps2 = max(0.0, self.softening) ** 2
        G = float(self.G or 0.0)
        for p in particles:
            ax = ay = az = 0.0
            px, py, pz = float(p.x), float(p.y), float(p.z)
            for source_index, mass in self.sources:
                sx, sy, sz = rail_states[source_index][:3]
                dx = sx - px
                dy = sy - py
                dz = sz - pz
                r2 = dx * dx + dy * dy + dz * dz + eps2
                if r2 <= 0.0:
                    continue
                inv_r = r2 ** -0.5
                factor = G * mass * inv_r * inv_r * inv_r
                ax += dx * factor
                ay += dy * factor
                az += dz * factor
            p.ax += ax
            p.ay += ay
            p.az += az

    def matches(self, dynamic_bodies: list[dict[str, Any]]) -> bool:
        return self.body_ids == [int(body["source_index"]) for body in dynamic_bodies]

    def integrate(self, t: float) -> None:
        target = float(t)
        if self.sim.N <= 0:
            self.sim.t = target
            return
        if target != float(self.sim.t):
            self.sim.integrate(target)

    def write_back(self, dynamic_bodies: list[dict[str, Any]], t: float) -> None:
        for body, p in zip(dynamic_bodies, self.sim.particles):
            body["state"] = (float(p.x), float(p.y), float(p.z), float(p.vx), float(p.vy), float(p.vz))
            body["t0"] = float(t)

    def advance(self, dynamic_bodies: list[dict[str, Any]], t: float) -> None:
        self.integrate(t)
        self.write_back(dynamic_bodies, t)


def advance_dynamic_bodies_constant(
    dynamic_bodies: list[dict[str, Any]],
    t1: float,
) -> None:
    for body in dynamic_bodies:
        body["state"] = dynamic_state_at(body, t1)
        body["t0"] = float(t1)


def advance_dynamic_bodies_rk4(
    table: RailTable,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]],
    t0: float,
    t1: float,
) -> None:
    if not dynamic_bodies or t1 == t0:
        return
    G = source_gravity_constant(table)
    sources = gravity_sources(table)
    if G is None or G <= 0.0 or not sources:
        advance_dynamic_bodies_constant(dynamic_bodies, t1)
        return

    max_step = max(1.0e-9, float(getattr(args, "dynamic_max_step", 60.0) or 60.0))
    total_dt = float(t1) - float(t0)
    steps = max(1, int(abs(total_dt) / max_step) + (1 if abs(total_dt) % max_step > 1.0e-9 else 0))
    dt = total_dt / steps
    softening = float(getattr(args, "dynamic_softening", 0.0) or 0.0)

    body_states = [dynamic_state_at(body, t0) for body in dynamic_bodies]
    t = float(t0)
    for _ in range(steps):
        rail_start = table.sample(t)
        rail_mid = table.sample(t + dt * 0.5)
        rail_end = table.sample(t + dt)
        body_states = [
            rk4_dynamic_step(state, dt, rail_start, rail_mid, rail_end, sources, G, softening)
            for state in body_states
        ]
        t += dt

    for body, state in zip(dynamic_bodies, body_states):
        body["state"] = state
        body["t0"] = float(t1)


def advance_dynamic_bodies(
    table: RailTable,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]],
    t0: float,
    t1: float,
    runtime: RailDrivenReboundRuntime | None = None,
) -> RailDrivenReboundRuntime | None:
    if not dynamic_bodies:
        return runtime
    active: list[dict[str, Any]] = []
    inactive: list[dict[str, Any]] = []
    for body in dynamic_bodies:
        if isinstance(body.get("active_burn"), dict):
            active.append(body)
        else:
            inactive.append(body)
    if active:
        for body in active:
            body["state"] = dynamic_state_at(body, t1)
            body["t0"] = float(t1)
        runtime = None
    if inactive and len(inactive) != len(dynamic_bodies):
        backend = dynamic_backend(args)
        if backend == "constant":
            advance_dynamic_bodies_constant(inactive, t1)
        elif backend == "rk4":
            advance_dynamic_bodies_rk4(table, args, inactive, t0, t1)
        else:
            temp_runtime = RailDrivenReboundRuntime(table, args, inactive, t0)
            temp_runtime.advance(inactive, t1)
        return None

    backend = dynamic_backend(args)
    if backend == "constant":
        advance_dynamic_bodies_constant(dynamic_bodies, t1)
        return None
    if backend == "rk4":
        advance_dynamic_bodies_rk4(table, args, dynamic_bodies, t0, t1)
        return None

    if runtime is None or not runtime.matches(dynamic_bodies):
        runtime = RailDrivenReboundRuntime(table, args, dynamic_bodies, t0)
    runtime.advance(dynamic_bodies, t1)
    return runtime


def create_packet(table: RailTable, args: argparse.Namespace, dynamic_bodies: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    bodies = []
    for i, body in enumerate(table.bodies):
        radius = float(body.get("radius", args.default_radius)) * args.radius_scale
        visual = normalize_visual(body.get("visual"), radius)
        bodies.append(
            {
                "body_id": body.get("body_id", f"rail_{i}"),
                "source_index": i,
                "motion_type": "kinematic",
                "object_layer": args.object_layer,
                "shape": {"type": "sphere", "radius": radius},
                "visual": visual,
                "mass": float(body.get("mass_kg", 0.0)),
                "display_name": body.get("display_name"),
                "tags": {
                    "group": body.get("group", "unknown"),
                    "source": "rail",
                    "barycenter": bool(body.get("barycenter", False)),
                    "requires_kernel": body.get("requires_kernel"),
                    "parent_body_id": body.get("parent_body_id"),
                },
                "user_data": i,
            }
        )
    for body in dynamic_bodies or []:
        idx = int(body["source_index"])
        radius = float(body.get("radius", args.default_radius)) * args.radius_scale
        visual = normalize_visual(body.get("visual"), radius)
        bodies.append(
            {
                "body_id": body.get("body_id", f"dynamic_{idx}"),
                "source_index": idx,
                "motion_type": "kinematic",
                "object_layer": args.object_layer,
                "shape": {"type": "sphere", "radius": radius},
                "visual": visual,
                "mass": 0.0,
                "display_name": body.get("display_name"),
                "tags": body.get("tags", {}),
                "user_data": idx,
            }
        )
    packet = {
        "type": "create_bodies",
        "schema": SCHEMA,
        "G": scaled_gravity_constant(table, args),
        "units": table.header.get("units", {}),
        "position_scale": args.position_scale,
        "radius_scale": args.radius_scale,
        "bodies": bodies,
    }
    time_basis = getattr(args, "_time_basis", None)
    if isinstance(time_basis, dict):
        packet["time_basis"] = time_basis
    return packet


def snapshot_packet(
    table: RailTable,
    states: list[tuple[float, float, float, float, float, float]],
    t: float,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    scale = args.position_scale
    bodies = []
    for i, state in enumerate(states):
        meta = table.bodies[i]
        radius = float(meta.get("radius", args.default_radius)) * args.radius_scale
        tags = {
            "group": meta.get("group", "unknown"),
            "source": "rail",
            "barycenter": bool(meta.get("barycenter", False)),
            "requires_kernel": meta.get("requires_kernel"),
            "parent_body_id": meta.get("parent_body_id"),
        }
        bodies.append(
            {
                "body_id": meta.get("body_id", f"rail_{i}"),
                "source_index": i,
                "position": [state[0] * scale, state[1] * scale, state[2] * scale],
                "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
                "linear_velocity": [state[3] * scale, state[4] * scale, state[5] * scale],
                "angular_velocity": [0.0, 0.0, 0.0],
                "mass": float(meta.get("mass_kg", 0.0)),
                "radius": radius,
                "visual": normalize_visual(meta.get("visual"), radius),
                "display_name": meta.get("display_name"),
                "tags": tags,
            }
        )
    for body in dynamic_bodies or []:
        state = dynamic_state_at(body, t)
        bodies.append(
            {
                "body_id": body.get("body_id", f"dynamic_{body['source_index']}"),
                "source_index": int(body["source_index"]),
                "position": [state[0] * scale, state[1] * scale, state[2] * scale],
                "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
                "linear_velocity": [state[3] * scale, state[4] * scale, state[5] * scale],
                "angular_velocity": [0.0, 0.0, 0.0],
                "mass": 0.0,
                "radius": float(body.get("radius", args.default_radius)) * args.radius_scale,
                "visual": normalize_visual(
                    body.get("visual"),
                    float(body.get("radius", args.default_radius)) * args.radius_scale,
                ),
                "display_name": body.get("display_name"),
                "tags": body.get("tags", {}),
            }
        )
    return {"type": "snapshot", "schema": SCHEMA, "time": t, "bodies": bodies}


def capped_future_samples(requested: int, body_count: int, max_points: int) -> int:
    samples = max(2, int(requested or 2))
    if max_points > 0 and body_count > 0:
        samples = min(samples, max(2, max_points // body_count))
    return samples


def _int_set_setting(value: Any) -> set[int]:
    if value is None:
        return set()
    if isinstance(value, str):
        items = [item.strip() for item in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = [value]
    out: set[int] = set()
    for item in items:
        if item in (None, ""):
            continue
        try:
            out.add(int(float(item)))
        except (TypeError, ValueError):
            continue
    return out


def priority_rail_indices(args: argparse.Namespace, table: RailTable) -> set[int]:
    wanted = _int_set_setting(getattr(args, "future_priority_indices", None))
    return {idx for idx in wanted if 0 <= idx < table.body_count}


def future_sample_counts(
    requested: int,
    rail_count: int,
    dynamic_count: int,
    max_points: int,
    protected_rail_count: int = 0,
) -> tuple[int, int]:
    requested_samples = max(2, int(requested or 2))
    protected_rail_count = max(0, min(rail_count, protected_rail_count))
    high_priority_count = dynamic_count + protected_rail_count
    if max_points <= 0 or high_priority_count <= 0:
        samples = capped_future_samples(requested_samples, rail_count + dynamic_count, max_points)
        return samples, samples

    high_priority_samples = min(
        requested_samples,
        max(2, max_points // high_priority_count),
    )
    background_rail_count = max(0, rail_count - protected_rail_count)
    remaining = max_points - high_priority_samples * high_priority_count
    if background_rail_count <= 0 or remaining < background_rail_count * 2:
        background_rail_samples = 0
    else:
        background_rail_samples = min(requested_samples, max(2, remaining // background_rail_count))
    return background_rail_samples, high_priority_samples


def dynamic_reference_rail_indices(table: RailTable, dynamic_bodies: list[dict[str, Any]]) -> set[int]:
    indices: set[int] = set()
    for body in dynamic_bodies:
        tags = body.get("tags") if isinstance(body.get("tags"), dict) else {}
        for value in (tags.get("frame_idx"), body.get("frame_idx")):
            try:
                idx = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= idx < table.body_count:
                indices.add(idx)
        wanted = _normalize_id(tags.get("frame_body_id") or body.get("frame_body_id"))
        if wanted:
            for idx, rail_body in enumerate(table.bodies):
                candidates = {
                    _normalize_id(rail_body.get("body_id")),
                    _normalize_id(rail_body.get("display_name")),
                }
                if wanted in candidates:
                    indices.add(idx)
                    break
    return indices


def rail_future_trails_for_indices(
    table: RailTable,
    indices: list[int],
    t: float,
    horizon: float,
    samples: int,
    scale: float,
) -> list[dict[str, Any]]:
    if samples < 2 or not indices:
        return []
    dt = horizon / (samples - 1)
    trails = [
        {
            "body_id": table.bodies[i].get("body_id", f"rail_{i}"),
            "idx": i,
            "source_index": i,
            "kind": "rail",
            "points": [],
        }
        for i in indices
    ]
    for step in range(samples):
        sample_t = t + step * dt
        states = table.sample(sample_t)
        for trail, i in zip(trails, indices):
            state = states[i]
            trail["points"].append(
                [sample_t, state[0] * scale, state[1] * scale, state[2] * scale]
            )
    return trails


def rail_future_arrays_for_indices(
    table: RailTable,
    indices: list[int],
    t: float,
    horizon: float,
    samples: int,
    scale: float,
) -> list[dict[str, Any]]:
    if samples < 2 or not indices:
        return []
    dt = horizon / (samples - 1)
    values_by_index = {i: array("d") for i in indices}
    for step in range(samples):
        sample_t = t + step * dt
        states = table.sample(sample_t)
        for i, values in values_by_index.items():
            state = states[i]
            values.extend((sample_t, state[0] * scale, state[1] * scale, state[2] * scale))
    return [
        {
            "idx": i,
            "id": table.bodies[i].get("body_id", f"rail_{i}"),
            "kind": "rail",
            "values": values_by_index[i],
        }
        for i in indices
    ]


def clone_dynamic_bodies(dynamic_bodies: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    clones: list[dict[str, Any]] = []
    for body in dynamic_bodies or []:
        clone = dict(body)
        clone["state"] = tuple(body["state"])
        tags = body.get("tags")
        if isinstance(tags, dict):
            clone["tags"] = dict(tags)
        active_burn = body.get("active_burn")
        if isinstance(active_burn, dict):
            cloned_burn = dict(active_burn)
            samples = active_burn.get("samples")
            if isinstance(samples, list):
                cloned_burn["samples"] = [dict(sample) for sample in samples if isinstance(sample, dict)]
            clone["active_burn"] = cloned_burn
        clones.append(clone)
    return clones


def any_active_burn(dynamic_bodies: list[dict[str, Any]] | None) -> bool:
    return any(isinstance(body.get("active_burn"), dict) for body in dynamic_bodies or [])


def future_worker_count(args: argparse.Namespace, task_count: int) -> int:
    try:
        requested = int(float(getattr(args, "future_workers", 1) or 1))
    except (TypeError, ValueError):
        requested = 1
    requested = max(1, min(MAX_FUTURE_WORKERS, requested))
    if task_count <= 0:
        return 1
    return min(requested, task_count)


def request_future_if_idle(
    future_worker: FutureTrailWorker | None,
    t: float,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]],
) -> bool:
    if future_worker is None or any_active_burn(dynamic_bodies):
        return False
    return future_worker.request(t, args, dynamic_bodies)


def split_evenly(items: list[dict[str, Any]], chunk_count: int) -> list[list[dict[str, Any]]]:
    if not items:
        return []
    chunk_count = max(1, min(chunk_count, len(items)))
    base, extra = divmod(len(items), chunk_count)
    chunks = []
    start = 0
    for i in range(chunk_count):
        size = base + (1 if i < extra else 0)
        chunks.append(items[start:start + size])
        start += size
    return chunks


def dynamic_future_trails_for_bodies(
    table: RailTable,
    t: float,
    dt: float,
    samples: int,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    dynamic_prediction = clone_dynamic_bodies(dynamic_bodies)
    trails = []
    for body in dynamic_prediction:
        idx = int(body["source_index"])
        trails.append(
            {
                "body_id": body.get("body_id", f"dynamic_{idx}"),
                "idx": idx,
                "source_index": idx,
                "kind": "dynamic",
                "points": [],
            }
        )
    scale = args.position_scale
    last_dynamic_t = float(t)
    runtime: RailDrivenReboundRuntime | None = None
    for step in range(samples):
        sample_t = t + step * dt
        runtime = advance_dynamic_bodies(table, args, dynamic_prediction, last_dynamic_t, sample_t, runtime)
        for i, body in enumerate(dynamic_prediction):
            state = dynamic_state_at(body, sample_t)
            trails[i]["points"].append(
                [sample_t, state[0] * scale, state[1] * scale, state[2] * scale]
            )
        last_dynamic_t = sample_t
    return trails


def dynamic_future_trails_from_path(
    path: str,
    t: float,
    dt: float,
    samples: int,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    table = RailTable(Path(path))
    try:
        return dynamic_future_trails_for_bodies(table, t, dt, samples, args, dynamic_bodies)
    finally:
        table.close()


def dynamic_future_trails_parallel(
    table: RailTable,
    t: float,
    dt: float,
    samples: int,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    workers = future_worker_count(args, len(dynamic_bodies))
    if workers <= 1:
        return dynamic_future_trails_for_bodies(table, t, dt, samples, args, dynamic_bodies)

    chunks = split_evenly(clone_dynamic_bodies(dynamic_bodies), workers)
    trails: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="future-body") as executor:
        futures = [
            (chunk, executor.submit(dynamic_future_trails_from_path, str(table.path), t, dt, samples, args, chunk))
            for chunk in chunks
        ]
        for chunk, future in futures:
            try:
                trails.extend(future.result())
            except Exception as exc:
                print(
                    f"[rails_to_jolt] future worker failed for {len(chunk)} bodies; "
                    f"falling back to serial chunk: {exc}",
                    file=sys.stderr,
                )
                trails.extend(dynamic_future_trails_for_bodies(table, t, dt, samples, args, chunk))
    return trails


def future_trails_packet(
    table: RailTable,
    t: float,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    horizon = max(0.0, float(args.future_horizon or 0.0))
    dynamic_prediction = clone_dynamic_bodies(dynamic_bodies)
    if horizon <= 0.0:
        return None

    duration = float(table.header.get("duration_seconds", 0.0))
    if duration > 0.0:
        horizon = max(0.0, min(horizon, duration - t))
    if horizon <= 0.0:
        return None

    protected_indices = dynamic_reference_rail_indices(table, dynamic_prediction) if dynamic_prediction else set()
    protected_indices.update(priority_rail_indices(args, table))
    rail_samples, dynamic_samples = future_sample_counts(
        args.future_samples,
        table.body_count,
        len(dynamic_prediction),
        getattr(args, "future_max_points", 6000),
        len(protected_indices),
    )
    rail_dt = horizon / (rail_samples - 1) if rail_samples >= 2 else 0.0
    dynamic_dt = horizon / (dynamic_samples - 1)
    scale = args.position_scale
    protected = sorted(protected_indices)
    background = [i for i in range(table.body_count) if i not in protected_indices]
    trails = []
    trails.extend(rail_future_trails_for_indices(table, protected, t, horizon, dynamic_samples, scale))
    trails.extend(rail_future_trails_for_indices(table, background, t, horizon, rail_samples, scale))
    if dynamic_prediction:
        trails.extend(dynamic_future_trails_parallel(table, t, dynamic_dt, dynamic_samples, args, dynamic_prediction))

    return {
        "type": "future_trails",
        "schema": SCHEMA,
        "source": "rail",
        "time": t,
        "t0": t,
        "horizon": horizon,
        "dt": min(value for value in (rail_dt, dynamic_dt) if value > 0.0),
        "rail_dt": rail_dt,
        "dynamic_dt": dynamic_dt if dynamic_prediction else None,
        "rail_samples": rail_samples,
        "dynamic_samples": dynamic_samples if dynamic_prediction else 0,
        "trails": trails,
    }


def future_trails_binary_packet(
    table: RailTable,
    t: float,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]] | None = None,
) -> bytes | None:
    horizon = max(0.0, float(args.future_horizon or 0.0))
    dynamic_prediction = clone_dynamic_bodies(dynamic_bodies)
    if horizon <= 0.0:
        return None

    duration = float(table.header.get("duration_seconds", 0.0))
    if duration > 0.0:
        horizon = max(0.0, min(horizon, duration - t))
    if horizon <= 0.0:
        return None

    protected_indices = dynamic_reference_rail_indices(table, dynamic_prediction) if dynamic_prediction else set()
    protected_indices.update(priority_rail_indices(args, table))
    rail_samples, dynamic_samples = future_sample_counts(
        args.future_samples,
        table.body_count,
        len(dynamic_prediction),
        getattr(args, "future_max_points", 6000),
        len(protected_indices),
    )
    rail_dt = horizon / (rail_samples - 1) if rail_samples >= 2 else 0.0
    dynamic_dt = horizon / (dynamic_samples - 1)
    scale = args.position_scale
    protected = sorted(protected_indices)
    background = [i for i in range(table.body_count) if i not in protected_indices]
    trails = []
    trails.extend(rail_future_arrays_for_indices(table, protected, t, horizon, dynamic_samples, scale))
    trails.extend(rail_future_arrays_for_indices(table, background, t, horizon, rail_samples, scale))
    if dynamic_prediction:
        for trail in dynamic_future_trails_parallel(table, t, dynamic_dt, dynamic_samples, args, dynamic_prediction):
            values = array("d")
            for point in trail.get("points", []) or []:
                if len(point) >= 4:
                    values.extend((float(point[0]), float(point[1]), float(point[2]), float(point[3])))
            trails.append(
                {
                    "idx": trail.get("source_index", trail.get("idx", 0)),
                    "id": trail.get("body_id", trail.get("id", "")),
                    "kind": trail.get("kind", "dynamic"),
                    "values": values,
                }
            )
    return encode_future_trails_arrays(
        schema=SCHEMA,
        source="rail",
        time_value=t,
        t0=t,
        horizon=horizon,
        dt=min(value for value in (rail_dt, dynamic_dt) if value > 0.0),
        trail_arrays=trails,
    )


def future_trails_packet_from_path(
    path: str,
    t: float,
    args: argparse.Namespace,
    dynamic_bodies: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    table = RailTable(Path(path))
    try:
        if should_write_binary_future(getattr(args, "mode", "stdout"), getattr(args, "future_wire_format", "auto")):
            return future_trails_binary_packet(table, t, args, dynamic_bodies)
        return future_trails_packet(table, t, args, dynamic_bodies)
    finally:
        table.close()


class FutureTrailWorker:
    def __init__(self, rail_path: str) -> None:
        self._rail_path = rail_path
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="future-rails")
        self._pending: Future[dict[str, Any] | bytes | None] | None = None

    def request(self, t: float, args: argparse.Namespace, dynamic_bodies: list[dict[str, Any]] | None = None) -> bool:
        if self._pending is not None and not self._pending.done():
            return False
        self._pending = self._executor.submit(
            future_trails_packet_from_path,
            self._rail_path,
            t,
            args,
            clone_dynamic_bodies(dynamic_bodies),
        )
        return True

    def pop_ready(self, wait: bool = False) -> dict[str, Any] | None:
        if self._pending is None:
            return None
        if not wait and not self._pending.done():
            return None
        try:
            return self._pending.result()
        except Exception as exc:
            print(f"[rails_to_jolt] future worker failed: {exc}", file=sys.stderr)
            return None
        finally:
            self._pending = None

    def close(self, wait: bool = False) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self._pending = None


def _float_setting(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _int_setting(value: Any, fallback: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return fallback


def default_future_every(args: argparse.Namespace) -> float:
    horizon = max(0.0, float(getattr(args, "future_horizon", 0.0) or 0.0))
    if horizon > 0.0:
        return max(MIN_FUTURE_EVERY, min(horizon / 24.0, 3600.0))
    return MIN_FUTURE_EVERY


VISUAL_GEOMETRIES = {"sphere", "box", "cone", "cylinder", "capsule", "disk"}
VISUAL_ORIENTATION_MODES = {"velocity", "velocity_reverse", "orbit_normal", "orbit_normal_reverse", "euler"}
VISUAL_FORWARD_AXES = {"+x", "-x", "+y", "-y", "+z", "-z"}
VISUAL_DIMENSION_KEYS = ("radius", "width", "height", "depth", "thickness")


def _positive_float(value: Any, fallback: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0.0 else fallback


def normalize_visual(value: Any, radius: float) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    geometry = str(source.get("geometry") or source.get("type") or "sphere").strip().lower()
    if geometry not in VISUAL_GEOMETRIES:
        geometry = "sphere"

    default_radius = max(float(radius or 0.0), 1.0e-9)
    dims_source = source.get("dimensions") if isinstance(source.get("dimensions"), dict) else source
    dimensions: dict[str, float] = {}
    for key in VISUAL_DIMENSION_KEYS:
        if key in dims_source:
            dimensions[key] = _positive_float(dims_source.get(key), default_radius)

    if geometry == "sphere":
        dimensions = {"radius": dimensions.get("radius", default_radius)}
    elif geometry == "box":
        edge = default_radius * 2.0
        dimensions = {
            "width": dimensions.get("width", edge),
            "height": dimensions.get("height", edge),
            "depth": dimensions.get("depth", edge),
        }
    elif geometry in {"cone", "cylinder", "capsule"}:
        dimensions = {
            "radius": dimensions.get("radius", default_radius),
            "height": dimensions.get("height", default_radius * 4.0),
        }
    elif geometry == "disk":
        dimensions = {
            "radius": dimensions.get("radius", default_radius),
            "thickness": dimensions.get("thickness", default_radius * 0.2),
        }

    orientation_source = source.get("orientation") if isinstance(source.get("orientation"), dict) else {}
    mode = str(orientation_source.get("mode") or source.get("orientation_mode") or "velocity").strip().lower()
    if mode not in VISUAL_ORIENTATION_MODES:
        mode = "velocity"
    axis = str(
        orientation_source.get("forward_axis")
        or orientation_source.get("forwardAxis")
        or source.get("forward_axis")
        or source.get("forwardAxis")
        or ("-z" if geometry == "cone" else "+z")
    ).strip().lower()
    if axis not in VISUAL_FORWARD_AXES:
        axis = "-z" if geometry == "cone" else "+z"
    orientation = {"mode": mode, "forward_axis": axis}
    for key in ("yaw", "pitch", "roll"):
        try:
            orientation[key] = float(orientation_source.get(key, source.get(key, 0.0)))
        except (TypeError, ValueError):
            orientation[key] = 0.0

    return {"geometry": geometry, "dimensions": dimensions, "orientation": orientation}


def _valid_frame_idx(table: RailTable, dynamic_bodies: list[dict[str, Any]], frame_idx: int) -> bool:
    if 0 <= frame_idx < table.body_count:
        return True
    return any(int(body.get("source_index", -1)) == frame_idx for body in dynamic_bodies)


def _frame_idx_by_id(table: RailTable, dynamic_bodies: list[dict[str, Any]], frame_id: Any) -> int:
    wanted = _normalize_id(frame_id)
    if not wanted:
        return -1
    for i, body in enumerate(table.bodies):
        candidates = {
            _normalize_id(body.get("body_id")),
            _normalize_id(body.get("display_name")),
        }
        if wanted in candidates:
            return i
    for body in dynamic_bodies:
        candidates = {
            _normalize_id(body.get("body_id")),
            _normalize_id(body.get("display_name")),
        }
        if wanted in candidates:
            return int(body.get("source_index", -1))
    return -1


def resolve_command_frame_idx(
    table: RailTable,
    dynamic_bodies: list[dict[str, Any]],
    command: dict[str, Any],
) -> int:
    requested = _command_int(command, "frame_idx", -1)
    by_id = _frame_idx_by_id(table, dynamic_bodies, command.get("frame_body_id"))
    if by_id >= 0 and (not _valid_frame_idx(table, dynamic_bodies, requested) or requested != by_id):
        return by_id
    if _valid_frame_idx(table, dynamic_bodies, requested):
        return requested
    return by_id


def resolve_command_body_idx(table: RailTable, dynamic_bodies: list[dict[str, Any]], command: dict[str, Any]) -> int:
    for key in ("idx", "source_index", "frame_idx"):
        requested = _command_int(command, key, -1)
        if _valid_frame_idx(table, dynamic_bodies, requested):
            return requested
    return _frame_idx_by_id(table, dynamic_bodies, command.get("body_id"))


def _frame_state(
    table: RailTable,
    states: list[tuple[float, float, float, float, float, float]],
    dynamic_bodies: list[dict[str, Any]],
    frame_idx: int,
    t: float,
) -> tuple[float, float, float, float, float, float] | None:
    if 0 <= frame_idx < table.body_count:
        return states[frame_idx]
    for body in dynamic_bodies:
        if int(body.get("source_index", -1)) == frame_idx:
            return dynamic_state_at(body, t)
    return None


def _central_body_frame_idx(table: RailTable, dynamic_bodies: list[dict[str, Any]], central_body: str) -> int:
    aliases = {
        "luna": "moon",
        "jupiter": "jupiter_barycenter",
        "saturn": "saturn_barycenter",
        "uranus": "uranus_barycenter",
        "neptune": "neptune_barycenter",
    }
    candidates = [central_body, aliases.get(_normalize_id(central_body), "")]
    for candidate in candidates:
        idx = _frame_idx_by_id(table, dynamic_bodies, candidate)
        if idx >= 0:
            return idx
    return -1


def _relative_to_frame_state(
    state: tuple[float, float, float, float, float, float],
    frame: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    return tuple(value - origin for value, origin in zip(state, frame))  # type: ignore[return-value]


def active_burn_packets(dynamic_bodies: list[dict[str, Any]], t: float) -> list[dict[str, Any]]:
    packets: list[dict[str, Any]] = []
    for body in dynamic_bodies:
        active_burn = body.get("active_burn")
        if not isinstance(active_burn, dict):
            continue
        end_t = float(active_burn.get("end_t", 0.0) or 0.0)
        if float(t) + 1.0e-9 < end_t:
            continue
        final_state = burn_state_at(active_burn, end_t)
        if final_state is not None:
            body["state"] = final_state
            body["t0"] = end_t
        burn_id = str(active_burn.get("burn_id") or "")
        tags = body.get("tags")
        if isinstance(tags, dict):
            tags.pop("active_burn_id", None)
            tags.pop("maneuver_active", None)
            if active_burn.get("final_mass_kg") is not None:
                tags["maneuver_last_mass_kg"] = active_burn.get("final_mass_kg")
            if active_burn.get("dry_mass_kg") is not None:
                tags["maneuver_dry_mass_kg"] = active_burn.get("dry_mass_kg")
            if active_burn.get("remaining_fuel_kg") is not None:
                tags["maneuver_fuel_mass_kg"] = active_burn.get("remaining_fuel_kg")
            tags["maneuver_generation"] = _maneuver_generation(body) + 1
        body.pop("active_burn", None)
        packet = {
            "type": "maneuver_complete",
            "schema": "cde2.maneuver_complete.v1",
            "ok": True,
            "command": "commit_finite_burn",
            "burn_id": burn_id,
            "body_id": body.get("body_id", ""),
            "source_index": int(body.get("source_index", -1)),
            "time": end_t,
            "final_state": {
                "x": body["state"][0],
                "y": body["state"][1],
                "z": body["state"][2],
                "vx": body["state"][3],
                "vy": body["state"][4],
                "vz": body["state"][5],
                "mass_kg": active_burn.get("final_mass_kg"),
            },
            "fuel_used_kg": active_burn.get("fuel_used_kg"),
            "remaining_fuel_kg": active_burn.get("remaining_fuel_kg"),
        }
        if active_burn.get("end_utc"):
            packet["time_utcgregorian"] = active_burn.get("end_utc")
            packet["end_utcgregorian"] = active_burn.get("end_utc")
        if active_burn.get("start_utc"):
            packet["start_utcgregorian"] = active_burn.get("start_utc")
        packets.append(packet)
    return packets


def apply_add_body_command(
    table: RailTable,
    args: argparse.Namespace,
    command: dict[str, Any],
    t: float,
    states: list[tuple[float, float, float, float, float, float]],
    dynamic_bodies: list[dict[str, Any]],
) -> bool:
    if command.get("type") != "command" or command.get("command") != "add_body":
        return False

    index = table.body_count + len(dynamic_bodies)
    group = str(command.get("group") or "probe").strip().lower()
    if group not in {"ship", "probe", "debris"}:
        group = "probe"
    body_id = _unique_dynamic_body_id(table, dynamic_bodies, str(command.get("body_id") or ""), f"{group}_{index}")
    display_name = str(command.get("display_name") or body_id).strip() or body_id

    position_scale = float(args.position_scale or 1.0)
    if position_scale == 0.0:
        position_scale = 1.0
    radius_scale = float(args.radius_scale or 1.0)
    if radius_scale == 0.0:
        radius_scale = 1.0

    frame_mode = str(command.get("frame_mode") or "").strip().lower()
    frame_idx = resolve_command_frame_idx(table, dynamic_bodies, command)
    frame = _frame_state(table, states, dynamic_bodies, frame_idx, t)
    if frame is None and frame_mode not in ("", "inertial"):
        print(
            "[rails_to_jolt] rejected add_body "
            f"{body_id!r}: frame {command.get('frame_body_id')!r}/{command.get('frame_idx')!r} "
            f"for mode {frame_mode!r} was not found",
            file=sys.stderr,
        )
        return False
    base_x, base_y, base_z, base_vx, base_vy, base_vz = frame or (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    state = (
        base_x + _command_float(command, "x") / position_scale,
        base_y + _command_float(command, "y") / position_scale,
        base_z + _command_float(command, "z") / position_scale,
        base_vx + _command_float(command, "vx") / position_scale,
        base_vy + _command_float(command, "vy") / position_scale,
        base_vz + _command_float(command, "vz") / position_scale,
    )
    radius = max(0.0, _command_float(command, "radius", args.default_radius * args.radius_scale)) / radius_scale
    dynamic_bodies.append(
        {
            "source_index": index,
            "body_id": body_id,
            "display_name": display_name,
            "radius": radius,
            "visual": normalize_visual(command.get("visual"), radius),
            "t0": float(t),
            "state": state,
            "tags": {
                "group": group,
                "source": "web",
                "dynamic": True,
                "rail_overlay": True,
                "frame_mode": frame_mode or "inertial",
                "frame_idx": frame_idx if frame is not None else None,
                "frame_body_id": command.get("frame_body_id"),
                "maneuver_dry_mass_kg": max(1.0, _command_float(command, "dry_mass_kg", 850.0)),
                "maneuver_fuel_mass_kg": max(0.0, _command_float(command, "fuel_mass_kg", 100.0)),
                "maneuver_generation": 0,
            },
        }
    )
    print(
        f"[rails_to_jolt] added dynamic overlay body {body_id!r} at index {index} "
        f"frame={frame_idx if frame is not None else 'inertial'}",
        file=sys.stderr,
    )
    return True


def apply_set_visual_command(
    table: RailTable,
    args: argparse.Namespace,
    command: dict[str, Any],
    dynamic_bodies: list[dict[str, Any]],
) -> bool:
    if command.get("type") != "command" or command.get("command") != "set_visual":
        return False
    idx = resolve_command_body_idx(table, dynamic_bodies, command)
    if 0 <= idx < table.body_count:
        body = table.bodies[idx]
        radius = float(body.get("radius", args.default_radius)) * args.radius_scale
        body["visual"] = normalize_visual(command.get("visual"), radius)
        print(f"[rails_to_jolt] updated visual for {body.get('body_id', f'rail_{idx}')!r}", file=sys.stderr)
        return True
    for body in dynamic_bodies:
        if int(body.get("source_index", -1)) == idx:
            radius = float(body.get("radius", args.default_radius)) * args.radius_scale
            body["visual"] = normalize_visual(command.get("visual"), radius)
            print(f"[rails_to_jolt] updated visual for {body.get('body_id', f'dynamic_{idx}')!r}", file=sys.stderr)
            return True
    print(
        f"[rails_to_jolt] rejected set_visual for {command.get('body_id')!r}/{command.get('idx')!r}: body not found",
        file=sys.stderr,
    )
    return False


def maneuver_plan_packet(
    table: RailTable,
    args: argparse.Namespace,
    command: dict[str, Any],
    dynamic_bodies: list[dict[str, Any]],
    t: float,
    *,
    state_token: str = "",
) -> dict[str, Any] | None:
    if command.get("type") != "command" or command.get("command") not in {"plan_finite_burn", "commit_finite_burn"}:
        return None
    command_name = str(command.get("command") or "plan_finite_burn")
    idx = resolve_command_body_idx(table, dynamic_bodies, command)
    body = next((item for item in dynamic_bodies if int(item.get("source_index", -1)) == idx), None)
    if body is None:
        return {
            "type": "maneuver_plan" if command_name == "plan_finite_burn" else "maneuver_commit",
            "schema": "cde2.maneuver_plan.v1" if command_name == "plan_finite_burn" else "cde2.maneuver_commit.v1",
            "ok": False,
            "command": command_name,
            "body_id": command.get("body_id"),
            "source_index": idx,
            "time": t,
            "error": "finite-burn planning requires a dynamic overlay body",
        }

    position_scale = float(args.position_scale or 1.0)
    if position_scale == 0.0:
        position_scale = 1.0
    central_body = str(command.get("central_body") or "Earth").strip() or "Earth"
    states = table.sample(t)
    central_idx = _central_body_frame_idx(table, dynamic_bodies, central_body)
    central_state = _frame_state(table, states, dynamic_bodies, central_idx, t)
    body_state = dynamic_state_at(body, t)
    if central_state is None:
        central_state = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    x, y, z, vx, vy, vz = _relative_to_frame_state(body_state, central_state)
    saved_dry_mass = _body_tag_optional_float(body, "maneuver_dry_mass_kg")
    saved_fuel_mass = _body_tag_optional_float(body, "maneuver_fuel_mass_kg")
    requested_dry_mass = max(1.0, _command_float(command, "dry_mass_kg", saved_dry_mass if saved_dry_mass is not None else 850.0))
    requested_fuel_mass = max(0.0, _command_float(command, "fuel_mass_kg", saved_fuel_mass if saved_fuel_mass is not None else 100.0))
    if saved_fuel_mass is not None:
        requested_fuel_mass = min(requested_fuel_mass, max(0.0, saved_fuel_mass))
    duration_s = max(1.0e-9, _command_float(command, "duration_s", 60.0))
    start_utc = utcgregorian_at(getattr(args, "_time_basis", None), t)
    if not start_utc:
        return _maneuver_failure_packet(
            command,
            t,
            "missing_epoch",
            "finite-burn planning requires an explicit UTCGregorian time basis",
        )
    request = GmatFiniteBurnRequest(
        body_id=str(body.get("body_id", f"dynamic_{idx}")),
        x_km=x * position_scale / 100000.0,
        y_km=y * position_scale / 100000.0,
        z_km=z * position_scale / 100000.0,
        vx_km_s=vx * position_scale / 100000.0,
        vy_km_s=vy * position_scale / 100000.0,
        vz_km_s=vz * position_scale / 100000.0,
        dry_mass_kg=requested_dry_mass,
        fuel_mass_kg=requested_fuel_mass,
        thrust_n=max(1.0e-12, _command_float(command, "thrust_n", 1000.0)),
        isp_s=max(1.0e-12, _command_float(command, "isp_s", 300.0)),
        duration_s=duration_s,
        direction=_command_vector3(command, "direction", (1.0, 0.0, 0.0)),
        axes=str(command.get("axes") or "VNB").strip() or "VNB",
        central_body=central_body,
        coordinate_system=str(command.get("coordinate_system") or "").strip(),
        epoch=start_utc,
        samples=max(2, min(4096, _command_int(command, "samples", 64))),
    )
    try:
        backend = getattr(args, "_gmat_backend", None)
        if backend is not None:
            result = backend.plan_finite_burn(request, state_token=state_token)
        elif not hasattr(args, "gmat_mode") and plan_finite_burn_subprocess is not _legacy_plan_finite_burn_subprocess:
            result = plan_finite_burn_subprocess(
                request,
                timeout=getattr(args, "gmat_maneuver_timeout", 180.0),
            )
        else:
            result = bridge_client_from_args(args).plan_finite_burn(
                request,
                state_token=state_token,
            )
    except Exception as exc:
        failure = _maneuver_failure_from_exception(command, t, exc)
        failure["body_id"] = request.body_id
        failure["source_index"] = idx
        return failure

    raw_samples = [
        {
            "t_s": sample.t_s,
            "x": sample.x_km * 100000.0 / position_scale + central_state[0],
            "y": sample.y_km * 100000.0 / position_scale + central_state[1],
            "z": sample.z_km * 100000.0 / position_scale + central_state[2],
            "vx": sample.vx_km_s * 100000.0 / position_scale + central_state[3],
            "vy": sample.vy_km_s * 100000.0 / position_scale + central_state[4],
            "vz": sample.vz_km_s * 100000.0 / position_scale + central_state[5],
            "mass_kg": sample.mass_kg,
        }
        for sample in result.samples
    ]
    points = [[sample["x"], sample["y"], sample["z"]] for sample in raw_samples]
    final = result.final
    end_utc = utcgregorian_at(getattr(args, "_time_basis", None), t + result.duration_s)
    packet = {
        "type": "maneuver_plan",
        "schema": "cde2.maneuver_plan.v1",
        "ok": True,
        "command": command_name,
        "body_id": result.body_id,
        "source_index": idx,
        "time": t,
        "start_time": t,
        "end_time": t + result.duration_s,
        "central_body": result.central_body,
        "coordinate_system": result.coordinate_system,
        "axes": result.axes,
        "duration_s": result.duration_s,
        "thrust_n": result.thrust_n,
        "isp_s": result.isp_s,
        "fuel_used_kg": result.fuel_used_kg,
        "final_state": {
            "x": final.x_km * 100000.0 / position_scale + central_state[0],
            "y": final.y_km * 100000.0 / position_scale + central_state[1],
            "z": final.z_km * 100000.0 / position_scale + central_state[2],
            "vx": final.vx_km_s * 100000.0 / position_scale + central_state[3],
            "vy": final.vy_km_s * 100000.0 / position_scale + central_state[4],
            "vz": final.vz_km_s * 100000.0 / position_scale + central_state[5],
            "mass_kg": final.mass_kg,
        },
        "required_fuel_kg": finite_burn_required_fuel_kg(request),
        "remaining_fuel_kg": max(0.0, request.fuel_mass_kg - result.fuel_used_kg),
        "trail": {
            "kind": "finite_burn_preview",
            "points": points,
            "dt": result.duration_s / max(1, len(result.samples) - 1),
        },
    }
    if start_utc:
        packet["time_utcgregorian"] = start_utc
        packet["start_utcgregorian"] = start_utc
    if end_utc:
        packet["end_utcgregorian"] = end_utc
    if command_name == "plan_finite_burn":
        return packet

    burn_id = str(command.get("burn_id") or next_burn_id())
    remaining_fuel_kg = max(0.0, request.fuel_mass_kg - result.fuel_used_kg)
    final_mass_kg = request.dry_mass_kg + remaining_fuel_kg
    body["active_burn"] = {
        "burn_id": burn_id,
        "start_t": float(t),
        "end_t": float(t) + result.duration_s,
        "samples": raw_samples,
        "fuel_used_kg": result.fuel_used_kg,
        "final_mass_kg": final_mass_kg,
        "dry_mass_kg": request.dry_mass_kg,
        "initial_fuel_kg": request.fuel_mass_kg,
        "remaining_fuel_kg": remaining_fuel_kg,
    }
    if start_utc:
        body["active_burn"]["start_utc"] = start_utc
    if end_utc:
        body["active_burn"]["end_utc"] = end_utc
    body["state"] = dynamic_state_at(body, t)
    body["t0"] = float(t)
    tags = body.get("tags")
    if isinstance(tags, dict):
        tags["active_burn_id"] = burn_id
        tags["maneuver_active"] = True
        tags["maneuver_dry_mass_kg"] = request.dry_mass_kg
        tags["maneuver_fuel_mass_kg"] = remaining_fuel_kg
        tags["maneuver_generation"] = _maneuver_generation(body) + 1
    packet.update(
        {
            "type": "maneuver_commit",
            "schema": "cde2.maneuver_commit.v1",
            "burn_id": burn_id,
            "trail": {
                "kind": "finite_burn_committed",
                "points": points,
                "dt": result.duration_s / max(1, len(result.samples) - 1),
            },
        }
    )
    return packet


def maneuver_state_token(
    table: RailTable,
    args: argparse.Namespace,
    command: dict[str, Any],
    dynamic_bodies: list[dict[str, Any]],
    t: float,
) -> str:
    """Hash the WSL-owned state that a finite-burn result is allowed to update."""
    idx = resolve_command_body_idx(table, dynamic_bodies, command)
    body = next(
        (item for item in dynamic_bodies if int(item.get("source_index", -1)) == idx),
        None,
    )
    tags = body.get("tags") if isinstance(body, dict) and isinstance(body.get("tags"), dict) else {}
    payload = {
        "source_index": idx,
        "body_id": body.get("body_id") if body is not None else None,
        "time": float(t),
        "state": dynamic_state_at(body, t) if body is not None else None,
        "body_t0": body.get("t0") if body is not None else None,
        "active_burn": body.get("active_burn") if body is not None else None,
        "maneuver_generation": _maneuver_generation(body),
        "dry_mass_kg": tags.get("maneuver_dry_mass_kg"),
        "fuel_mass_kg": tags.get("maneuver_fuel_mass_kg"),
        "command": {
            key: command.get(key)
            for key in (
                "command", "body_id", "idx", "source_index", "duration_s",
                "thrust_n", "isp_s", "dry_mass_kg", "fuel_mass_kg",
                "direction", "axes", "central_body", "coordinate_system",
                "samples", "burn_id",
            )
        },
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _maneuver_generation(body: dict[str, Any] | None) -> int:
    if not isinstance(body, dict):
        return -1
    tags = body.get("tags")
    if not isinstance(tags, dict):
        return 0
    value = tags.get("maneuver_generation", 0)
    if isinstance(value, bool):
        return 0
    try:
        generation = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, generation)


def _bump_maneuver_generation(body: dict[str, Any]) -> int:
    tags = body.setdefault("tags", {})
    if not isinstance(tags, dict):
        tags = {}
        body["tags"] = tags
    generation = _maneuver_generation(body) + 1
    tags["maneuver_generation"] = generation
    return generation


class ManeuverWorker:
    """Single-slot GMAT worker that never mutates live runtime state off-thread."""

    def __init__(self) -> None:
        self._pending: Future[tuple[dict[str, Any] | None, dict[str, Any] | None]] | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._token = ""
        self._command: dict[str, Any] | None = None
        self._request_time = 0.0
        self._source_index = -1
        self._generation = -1

    def request(
        self,
        table: RailTable,
        args: argparse.Namespace,
        command: dict[str, Any],
        dynamic_bodies: list[dict[str, Any]],
        t: float,
    ) -> bool:
        # A completed result still owns the slot until the main thread pops it.
        # Otherwise a second request could replace an uncommitted result and
        # overwrite the token/generation metadata used for its stale check.
        if self._closed or self._pending is not None:
            return False
        command_copy = copy.deepcopy(command)
        bodies_copy = copy.deepcopy(dynamic_bodies)
        request_token = maneuver_state_token(table, args, command_copy, dynamic_bodies, t)
        self._token = request_token
        self._command = command_copy
        self._request_time = float(t)
        self._source_index = resolve_command_body_idx(table, dynamic_bodies, command_copy)
        live = next(
            (
                item
                for item in dynamic_bodies
                if int(item.get("source_index", -1)) == self._source_index
            ),
            None,
        )
        self._generation = _maneuver_generation(live)

        def calculate() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
            packet = maneuver_plan_packet(
                table,
                args,
                command_copy,
                bodies_copy,
                t,
                state_token=request_token,
            )
            idx = resolve_command_body_idx(table, bodies_copy, command_copy)
            calculated = next(
                (item for item in bodies_copy if int(item.get("source_index", -1)) == idx),
                None,
            )
            return packet, calculated

        pending: Future[tuple[dict[str, Any] | None, dict[str, Any] | None]] = Future()

        def run() -> None:
            if not pending.set_running_or_notify_cancel():
                return
            try:
                result = calculate()
            except BaseException as exc:
                pending.set_exception(exc)
            else:
                pending.set_result(result)

        self._pending = pending
        self._thread = threading.Thread(
            target=run,
            name="gmat-maneuver",
            daemon=True,
        )
        self._thread.start()
        return True

    def pop_ready(
        self,
        table: RailTable,
        args: argparse.Namespace,
        dynamic_bodies: list[dict[str, Any]],
        current_t: float,
    ) -> dict[str, Any] | None:
        pending = self._pending
        command = self._command
        if pending is None or command is None or not pending.done():
            return None
        try:
            try:
                packet, calculated = pending.result()
            except Exception as exc:
                failure = _maneuver_failure_from_exception(command, self._request_time, exc)
                failure["source_index"] = self._source_index
                return failure
            if packet is None or not packet.get("ok") or packet.get("type") != "maneuver_commit":
                return packet
            idx = self._source_index
            live = next(
                (item for item in dynamic_bodies if int(item.get("source_index", -1)) == idx),
                None,
            )
            current_token = (
                maneuver_state_token(
                    table,
                    args,
                    command,
                    dynamic_bodies,
                    self._request_time,
                )
                if live is not None
                else ""
            )
            if (
                live is None
                or calculated is None
                or live.get("body_id") != calculated.get("body_id")
                or _maneuver_generation(live) != self._generation
                or current_token != self._token
            ):
                return _maneuver_failure_packet(
                    command,
                    current_t,
                    "stale_result",
                    "runtime body state or maneuver generation changed while GMAT was calculating",
                )
            for key in ("active_burn", "state", "t0"):
                if key in calculated:
                    live[key] = copy.deepcopy(calculated[key])
            live_tags = live.get("tags")
            calculated_tags = calculated.get("tags")
            if isinstance(live_tags, dict) and isinstance(calculated_tags, dict):
                for key in (
                    "active_burn_id", "maneuver_active", "maneuver_dry_mass_kg",
                    "maneuver_fuel_mass_kg", "maneuver_generation",
                ):
                    if key in calculated_tags:
                        live_tags[key] = copy.deepcopy(calculated_tags[key])
            return packet
        finally:
            self._pending = None
            self._thread = None
            self._command = None
            self._token = ""
            self._source_index = -1
            self._generation = -1

    def close(self) -> None:
        self._closed = True
        pending = self._pending
        if pending is not None and not pending.done():
            pending.cancel()


def _maneuver_failure_packet(
    command: dict[str, Any],
    t: float,
    code: str,
    message: str,
) -> dict[str, Any]:
    commit = command.get("command") == "commit_finite_burn"
    return {
        "type": "maneuver_commit" if commit else "maneuver_plan",
        "schema": "cde2.maneuver_commit.v1" if commit else "cde2.maneuver_plan.v1",
        "ok": False,
        "command": command.get("command"),
        "body_id": command.get("body_id"),
        "source_index": command.get("source_index", command.get("idx")),
        "time": float(t),
        "code": code,
        "error": message,
    }


def _maneuver_failure_from_exception(
    command: dict[str, Any],
    t: float,
    exc: Exception,
) -> dict[str, Any]:
    """Normalize bridge/worker failures without ever touching runtime state."""
    if not isinstance(exc, BridgeClientError):
        return _maneuver_failure_packet(command, t, "bridge_failure", str(exc))

    bridge_code = exc.code
    code = "stale_result" if bridge_code == "state_token_mismatch" else bridge_code
    failure = _maneuver_failure_packet(command, t, code, str(exc))
    failure["retryable"] = exc.retryable
    failure["http_status"] = exc.status
    details = dict(exc.details)
    if bridge_code == "state_token_mismatch":
        details.setdefault("bridge_code", bridge_code)
    if details:
        failure["details"] = details
    return failure


def apply_future_settings(args: argparse.Namespace, command: dict[str, Any]) -> bool:
    if command.get("type") != "command" or command.get("command") != "future_settings":
        return False
    changed = False

    if "future_horizon" in command:
        value = max(0.0, _float_setting(command.get("future_horizon"), args.future_horizon))
        if value != args.future_horizon:
            args.future_horizon = value
            changed = True
    if "future_samples" in command:
        value = max(2, min(8192, _int_setting(command.get("future_samples"), args.future_samples)))
        if value != args.future_samples:
            args.future_samples = value
            changed = True
    if "future_every" in command:
        requested = _float_setting(command.get("future_every"), args.future_every)
        value = default_future_every(args) if requested <= 0.0 else max(MIN_FUTURE_EVERY, requested)
        if value != args.future_every:
            args.future_every = value
            changed = True
    if "future_max_points" in command:
        value = max(0, min(500000, _int_setting(command.get("future_max_points"), args.future_max_points)))
        if value != args.future_max_points:
            args.future_max_points = value
            changed = True
    if "future_priority_indices" in command:
        value = sorted(_int_set_setting(command.get("future_priority_indices")))
        if value != list(getattr(args, "future_priority_indices", [])):
            args.future_priority_indices = value
            changed = True

    if changed:
        print(
            "[rails_to_jolt] future settings: "
            f"horizon={args.future_horizon:g}, samples={args.future_samples}, "
            f"every={args.future_every:g}, max_points={args.future_max_points}",
            file=sys.stderr,
        )
    return changed


def effective_future_every(args: argparse.Namespace, dt_out: float) -> float:
    requested = float(args.future_every or 0.0)
    cadence = default_future_every(args) if requested <= 0.0 else requested
    return max(MIN_FUTURE_EVERY, cadence, float(dt_out or 0.0))


def iter_times(t_end: float, dt_out: float):
    steps = int(t_end / dt_out)
    yield 0.0
    for i in range(1, steps + 1):
        yield i * dt_out


def run(args: argparse.Namespace) -> None:
    table = RailTable(Path(args.input))
    args._time_basis = stream_time_basis(table, args)
    try:
        if dynamic_backend(args) == "rebound":
            try:
                load_rebound_module()
            except ReboundUnavailableError as exc:
                raise SystemExit(str(exc))
        t_end = args.t_end if args.t_end is not None else float(table.header["duration_seconds"])
        dt_out = args.dt_out if args.dt_out is not None else table.sample_dt
        timing = RuntimeTimingState(time_scale=args.time_scale, dt_out=dt_out)
        timing_snapshot = timing.snapshot()
        args.time_scale = timing_snapshot.time_scale
        args.dt_out = timing_snapshot.dt_out
        dt_out = args.dt_out
        control_server = RuntimeControlServer(args.control_host, args.control_port, timing, name="rails_to_jolt")
        control_server.start()
        pacer = RealtimePacer()
        pacer.reset(0.0, timing_snapshot)
        dynamic_bodies: list[dict[str, Any]] = []
        dynamic_runtime: RailDrivenReboundRuntime | None = None
        with make_sink(args) as sink:
            def apply_timing_status(packet: dict[str, Any]) -> bool:
                nonlocal dt_out
                sink.write(packet)
                if not packet.get("ok"):
                    return False
                args.time_scale = float(packet.get("time_scale", args.time_scale))
                args.dt_out = float(packet.get("dt_out", dt_out))
                dt_out = args.dt_out
                return True

            def drain_control_statuses() -> bool:
                changed = False
                for packet in control_server.pop_statuses():
                    changed = apply_timing_status(packet) or changed
                return changed

            def apply_seek_command(command: dict[str, Any], t: float) -> tuple[dict[str, Any] | None, float | None]:
                nonlocal dynamic_runtime, last_dynamic_t
                try:
                    seek = resolve_runtime_seek_command(command, current_time=t, t_end=t_end)
                except Exception as exc:
                    packet = runtime_seek_packet(
                        ok=False,
                        previous_time=t,
                        paused=timing.snapshot().paused,
                        error=str(exc),
                    )
                    sink.write(packet)
                    return packet, None
                if seek is None:
                    return None, None
                target_states = table.sample(seek.target_time)
                dynamic_runtime = advance_dynamic_bodies(
                    table,
                    args,
                    dynamic_bodies,
                    last_dynamic_t,
                    seek.target_time,
                    dynamic_runtime,
                )
                for dynamic_body in dynamic_bodies:
                    _bump_maneuver_generation(dynamic_body)
                last_dynamic_t = seek.target_time
                timing_snapshot = timing.set_paused(True) if seek.pause_after else timing.snapshot()
                packet = runtime_seek_packet(
                    ok=True,
                    previous_time=seek.previous_time,
                    target_time=seek.target_time,
                    delta_seconds=seek.delta_seconds,
                    paused=timing_snapshot.paused,
                )
                sink.write(snapshot_packet(table, target_states, seek.target_time, args, dynamic_bodies))
                sink.write(packet)
                pacer.reset(seek.target_time, timing_snapshot)
                return packet, seek.target_time

            maneuver_worker = ManeuverWorker()

            def process_commands(t: float, states: list[tuple[float, float, float, float, float, float]]) -> tuple[bool, bool, bool, bool, bool, float | None]:
                settings_changed = False
                topology_changed = False
                visual_changed = False
                maneuver_changed = False
                timing_changed = False
                seek_target: float | None = None
                completed = maneuver_worker.pop_ready(table, args, dynamic_bodies, t)
                if completed is not None:
                    sink.write(completed)
                    maneuver_changed = bool(
                        completed.get("ok") and completed.get("type") == "maneuver_commit"
                    )
                pending: list[tuple[dict[str, Any], RuntimeCommandRequest | None]] = [
                    (command, None) for command in sink.pop_commands()
                ]
                pending.extend((request.command, request) for request in control_server.pop_commands())
                for command, responder in pending:
                    response: dict[str, Any] | None = None
                    timing_packet = apply_runtime_timing_command(timing, command)
                    if timing_packet is not None:
                        timing_changed = apply_timing_status(timing_packet) or timing_changed
                        response = timing_packet
                    else:
                        seek_packet, command_seek_target = apply_seek_command(command, t)
                        if seek_packet is not None:
                            response = seek_packet
                            if command_seek_target is not None:
                                seek_target = command_seek_target
                        elif apply_future_settings(args, command):
                            settings_changed = True
                        elif apply_add_body_command(table, args, command, t, states, dynamic_bodies):
                            topology_changed = True
                        elif apply_set_visual_command(table, args, command, dynamic_bodies):
                            visual_changed = True
                        else:
                            command_name = command.get("command")
                            if command_name in {"plan_finite_burn", "commit_finite_burn"}:
                                if maneuver_worker.request(table, args, command, dynamic_bodies, t):
                                    response = {
                                        "type": "maneuver_status",
                                        "schema": "cde2.maneuver_status.v1",
                                        "ok": True,
                                        "queued": True,
                                        "command": command_name,
                                        "body_id": command.get("body_id"),
                                        "source_index": command.get("source_index", command.get("idx")),
                                        "time": float(t),
                                    }
                                    sink.write(response)
                                else:
                                    response = _maneuver_failure_packet(
                                        command,
                                        t,
                                        "queue_full",
                                        "another finite-burn calculation is already pending",
                                    )
                                    sink.write(response)
                    if responder is not None:
                        if response is None:
                            response = runtime_seek_packet(ok=False, error="unsupported runtime command")
                        responder.respond(response)
                return settings_changed, topology_changed, visual_changed, maneuver_changed, timing_changed, seek_target

            apply_timing_status(timing_snapshot.packet(ok=True))
            sink.write(create_packet(table, args, dynamic_bodies))
            future_worker = FutureTrailWorker(args.input) if args.future_horizon > 0.0 else None
            next_future_t = 0.0
            last_dynamic_t = 0.0
            lag_warning_count = 0
            if future_worker is not None:
                request_future_if_idle(future_worker, 0.0, args, dynamic_bodies)
                next_future_t = effective_future_every(args, dt_out)

            def refresh_future_after_seek(t: float) -> None:
                nonlocal future_worker, next_future_t
                if future_worker is not None:
                    future_worker.close()
                future_worker = FutureTrailWorker(args.input) if args.future_horizon > 0.0 else None
                if future_worker is not None:
                    if request_future_if_idle(future_worker, t, args, dynamic_bodies):
                        next_future_t = t + effective_future_every(args, dt_out)
                else:
                    next_future_t = float("inf")

            try:
                t = 0.0
                while t <= t_end + 1.0e-12:
                    states = table.sample(t)
                    dynamic_runtime = advance_dynamic_bodies(
                        table,
                        args,
                        dynamic_bodies,
                        last_dynamic_t,
                        t,
                        dynamic_runtime,
                    )
                    completed_maneuvers = active_burn_packets(dynamic_bodies, t)
                    if completed_maneuvers:
                        dynamic_runtime = None
                        for packet in completed_maneuvers:
                            end_time = float(packet.get("time", t) or t)
                            if float(t) <= end_time + 1.0e-9:
                                continue
                            idx = int(packet.get("source_index", -1))
                            completed_body = next((body for body in dynamic_bodies if int(body.get("source_index", -1)) == idx), None)
                            if completed_body is not None:
                                advance_dynamic_bodies(table, args, [completed_body], end_time, t, None)
                    sink.write(snapshot_packet(table, states, t, args, dynamic_bodies))
                    for packet in completed_maneuvers:
                        sink.write(packet)
                    maneuver_changed = bool(completed_maneuvers)
                    timing_changed = drain_control_statuses()
                    settings_changed, topology_changed, visual_changed, command_maneuver_changed, command_timing_changed, seek_target = process_commands(t, states)
                    maneuver_changed = maneuver_changed or command_maneuver_changed
                    timing_changed = timing_changed or command_timing_changed
                    if timing_changed:
                        next_future_t = min(next_future_t, t + effective_future_every(args, dt_out))
                    if seek_target is not None:
                        t = seek_target
                        refresh_future_after_seek(t)
                        continue
                    if topology_changed:
                        dynamic_runtime = None
                        dynamic_runtime = advance_dynamic_bodies(table, args, dynamic_bodies, t, t, dynamic_runtime)
                        sink.write(create_packet(table, args, dynamic_bodies))
                        sink.write(snapshot_packet(table, states, t, args, dynamic_bodies))
                        if future_worker is not None:
                            future_worker.close()
                        future_worker = FutureTrailWorker(args.input) if args.future_horizon > 0.0 else None
                        if args.future_horizon > 0.0:
                            if request_future_if_idle(future_worker, t, args, dynamic_bodies):
                                next_future_t = t + effective_future_every(args, dt_out)
                    if settings_changed:
                        if future_worker is not None:
                            future_worker.close()
                        future_worker = FutureTrailWorker(args.input) if args.future_horizon > 0.0 else None
                        if future_worker is not None:
                            if request_future_if_idle(future_worker, t, args, dynamic_bodies):
                                next_future_t = t + effective_future_every(args, dt_out)
                        else:
                            next_future_t = float("inf")
                    if maneuver_changed and not topology_changed:
                        dynamic_runtime = None
                        sink.write(snapshot_packet(table, states, t, args, dynamic_bodies))
                        if request_future_if_idle(future_worker, t, args, dynamic_bodies):
                            next_future_t = t + effective_future_every(args, dt_out)
                    elif visual_changed and not topology_changed:
                        sink.write(snapshot_packet(table, states, t, args, dynamic_bodies))
                    if future_worker is not None:
                        packet = future_worker.pop_ready()
                        if packet is not None:
                            if not any_active_burn(dynamic_bodies):
                                sink.write_future(packet, args)
                        if t + 1.0e-9 >= next_future_t:
                            if request_future_if_idle(future_worker, t, args, dynamic_bodies):
                                future_every = effective_future_every(args, dt_out)
                                next_future_t = t + future_every
                    if args.realtime:
                        lag = pacer.wait(t, timing)
                        if lag_warning_count < 5 and lag > 1:
                            print(f"[rails_to_jolt] realtime lag {lag:.2f}s", file=sys.stderr)
                            lag_warning_count += 1
                    last_dynamic_t = t
                    if t >= t_end:
                        break
                    while True:
                        timing_changed = drain_control_statuses()
                        settings_changed, topology_changed, visual_changed, command_maneuver_changed, command_timing_changed, seek_target = process_commands(t, states)
                        if timing_changed or command_timing_changed:
                            next_future_t = min(next_future_t, t + effective_future_every(args, dt_out))
                        if seek_target is not None:
                            t = seek_target
                            states = table.sample(t)
                            refresh_future_after_seek(t)
                            continue
                        if settings_changed:
                            if future_worker is not None:
                                future_worker.close()
                            future_worker = FutureTrailWorker(args.input) if args.future_horizon > 0.0 else None
                            if future_worker is not None:
                                if request_future_if_idle(future_worker, t, args, dynamic_bodies):
                                    next_future_t = t + effective_future_every(args, dt_out)
                            else:
                                next_future_t = float("inf")
                        if topology_changed or command_maneuver_changed:
                            dynamic_runtime = None
                            sink.write(create_packet(table, args, dynamic_bodies))
                            sink.write(snapshot_packet(table, states, t, args, dynamic_bodies))
                        elif visual_changed:
                            sink.write(snapshot_packet(table, states, t, args, dynamic_bodies))
                        timing_snapshot = timing.snapshot()
                        if not timing_snapshot.paused:
                            break
                        pacer.reset(t, timing_snapshot)
                        time.sleep(0.05)
                    t = min(t + timing.snapshot().dt_out, t_end)
            finally:
                drain_control_statuses()
                maneuver_worker.close()
                if future_worker is not None:
                    packet = future_worker.pop_ready(wait=True)
                    if packet is not None:
                        sink.write_future(packet, args)
                    future_worker.close(wait=True)
                control_server.close()
            sink.write({"type": "end", "schema": SCHEMA, "time": t_end})
    finally:
        table.close()


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stream CDE2TRK1 rails as dashboard/Jolt JSONL.")
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="CDE2TRK1 rail cache.")
    parser.add_argument("--t-end", type=float, help="End time in rail seconds; default uses rail duration.")
    parser.add_argument("--dt-out", type=float, help="Output interval in rail seconds; default uses rail sample dt.")
    parser.add_argument("--position-scale", type=float, default=1.0, help="Position/velocity scale applied to rail units.")
    parser.add_argument("--radius-scale", type=float, default=1.0, help="Radius scale.")
    parser.add_argument("--default-radius", type=float, default=1.0, help="Fallback radius.")
    parser.add_argument("--object-layer", default="MOVING", help="Jolt object layer.")
    parser.add_argument("--realtime", action="store_true", help="Pace output by wall clock.")
    parser.add_argument("--time-scale", type=float, default=1.0, help="Rail seconds per wall-clock second.")
    parser.add_argument("--control-host", default="127.0.0.1", help="Runtime control listen host.")
    parser.add_argument("--control-port", type=int, default=0, help="Runtime control TCP port; 0 disables.")
    parser.add_argument("--epoch-utcgregorian", default="", help="Optional rail stream epoch override in GMAT UTCGregorian or UTC text.")
    parser.add_argument("--future-horizon", type=float, default=0.0, help="Future trail horizon in rail seconds; 0 disables.")
    parser.add_argument("--future-samples", type=int, default=128, help="Samples per future trail packet.")
    parser.add_argument("--future-every", type=float, default=3600.0, help="Future trail recompute interval in rail seconds.")
    parser.add_argument("--future-max-points", type=int, default=6000, help="Maximum total points per future trail packet; 0 disables capping.")
    parser.add_argument("--future-priority-indices", default="", help="Comma-separated source indices that should keep requested future sample density before background rail bodies.")
    parser.add_argument("--future-workers", type=int, default=1, help="Maximum worker threads for dynamic future trajectory prediction.")
    parser.add_argument("--future-wire-format", choices=("auto", "json", "binary"), default="json", help="Wire format for future_trails on TCP.")
    parser.add_argument("--dynamic-backend", choices=("rebound", "rk4", "constant"), default="rebound", help="Backend for web-created dynamic bodies in rail mode.")
    parser.add_argument("--dynamic-max-step", type=float, default=60.0, help="Maximum integration step for web-created dynamic bodies, in seconds.")
    parser.add_argument("--dynamic-softening", type=float, default=0.0, help="Gravity softening length for dynamic bodies, in rail distance units.")
    parser.add_argument("--no-dynamic-gravity", dest="dynamic_gravity", action="store_false", help="Use constant-velocity overlays for web-created bodies.")
    add_gmat_bridge_arguments(parser)
    parser.set_defaults(dynamic_gravity=True)
    parser.add_argument("--mode", choices=("stdout", "file", "tcp", "udp"), default="stdout")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="File output path.")
    parser.add_argument("--host", default="127.0.0.1", help="TCP/UDP host.")
    parser.add_argument("--port", type=int, default=7777, help="TCP/UDP port.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    run(parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
