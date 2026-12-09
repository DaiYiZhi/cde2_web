#!/usr/bin/env python3
"""
REBOUND → Jolt 二进制桥接流。

以紧凑二进制协议将 REBOUND 粒子轨迹流式输出到 Jolt 消费者（C++ 应用）。
协议: rebound.jolt.kinematic.binary.v2，支持输出 v1 快照

帧类型:
  create_bodies (0x4A4F4C42)  — 初始化刚体（名称、半径、质量）
  snapshot      (0x4A4F4C44)  — 索引、双精度位置和速度；v1 (0x4A4F4C53) 使用单精度
  discontinuity (0x4A4F4C52)  — 下一帧是时间跳转的终点
  end           (0x4A4F4C45)  — 仿真结束标记

用法:
  python -m cde2.streams.binary --mode tcp --host 127.0.0.1 --port 7777
  python -m cde2.streams.binary --mode file --output trajectory.bin
"""

from __future__ import annotations

import argparse
import io
import json
import socket
import struct
import sys
import time
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

from cde2.runtime.timing import (
    RealtimePacer,
    RuntimeControlServer,
    RuntimeTimingState,
    resolve_runtime_seek_command,
    runtime_seek_packet,
)
from cde2.runtime.paths import runtime_paths
from cde2.streams.rebound_gravity import configure_stream_simulation

PATHS = runtime_paths()
ROOT = PATHS.app_root
LOCAL_REBOUND = ROOT / "third_party" / "rebound"
DEFAULT_OUTPUT = PATHS.temp_root / "streams" / "trajectory.bin"
rebound = None

# ─── 二进制协议 ──────────────────────────────────────────────
MAGIC_CREATE_BODIES = 0x4A4F4C42
MAGIC_SNAPSHOT      = 0x4A4F4C53
MAGIC_SNAPSHOT_F64  = 0x4A4F4C44
MAGIC_DISCONTINUITY = 0x4A4F4C52
DISCONTINUITY_FRAME = struct.pack("<I", MAGIC_DISCONTINUITY)
MAGIC_END           = 0x4A4F4C45

# struct 格式 (little-endian)
FMT_CREATE_HDR  = "<II"       # magic(u32) + n_bodies(u32)
FMT_BODY_ENTRY  = "<Hff"      # name_len(u16) + radius(f32) + mass(f32)
FMT_SNAPSHOT_HDR = "<IdI"     # magic(u32) + time(f64) + n_bodies(u32)
FMT_PARTICLE     = "<Iffffff"  # index(u32) + x,y,z,vx,vy,vz (6×f32)
PARTICLE_F32 = struct.Struct(FMT_PARTICLE)
PARTICLE_F64 = struct.Struct("<I6d")
FMT_END          = "<Id"       # magic(u32) + time(f64)


# ─── REBOUND 模块加载 ────────────────────────────────────────

def load_rebound_module() -> Any:
    global rebound
    if rebound is not None:
        return rebound
    try:
        import rebound as rebound_module
    except Exception as first_exc:
        if LOCAL_REBOUND.exists():
            sys.path.insert(0, str(LOCAL_REBOUND))
            try:
                import rebound as rebound_module
            except Exception as second_exc:
                raise SystemExit(
                    "Could not import rebound. Install it with `pip install rebound` "
                    "or build the vendored third_party/rebound Python package first."
                ) from second_exc
        else:
            raise SystemExit("Could not import rebound.") from first_exc
    rebound = rebound_module
    return rebound_module


# ─── 输出目标 (BinarySink) ───────────────────────────────────

class BinarySink(AbstractContextManager):
    def write_bytes(self, data: bytes) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class BinaryTCPSink(BinarySink):
    def __init__(self, host: str, port: int):
        self._socket = socket.create_connection((host, port))
        self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def write_bytes(self, data: bytes) -> None:
        self._socket.sendall(data)

    def close(self) -> None:
        self._socket.close()


class BinaryFileSink(BinarySink):
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("wb")

    def write_bytes(self, data: bytes) -> None:
        self._file.write(data)
        self._file.flush()

    def close(self) -> None:
        self._file.close()


def make_binary_sink(args: argparse.Namespace) -> BinarySink:
    if args.mode == "tcp":
        return BinaryTCPSink(args.host, args.port)
    if args.mode == "file":
        return BinaryFileSink(Path(args.output))
    raise ValueError(f"Unsupported binary sink mode: {args.mode}")


# ─── 帧构建函数 ─────────────────────────────────────────────

def load_input_metadata(input_path: str | None) -> list[dict[str, Any]]:
    if not input_path:
        return []
    metadata_path = Path(input_path).with_suffix(Path(input_path).suffix + ".json")
    if not metadata_path.exists():
        return []
    try:
        packet = json.loads(metadata_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[rebound_binary_stream] warning: could not read metadata {metadata_path}: {exc}", file=sys.stderr)
        return []
    bodies = packet.get("bodies", [])
    return bodies if isinstance(bodies, list) else []


def body_metadata(args: argparse.Namespace | None, index: int) -> dict[str, Any]:
    metadata = getattr(args, "_body_metadata", []) if args is not None else []
    if 0 <= index < len(metadata) and isinstance(metadata[index], dict):
        return metadata[index]
    return {}


def particle_name(index: int, particle: Any, args: argparse.Namespace | None = None) -> str:
    meta = body_metadata(args, index)
    if meta.get("body_id"):
        return str(meta["body_id"])
    try:
        hash_val = int(particle.hash.value)
    except AttributeError:
        hash_val = int(particle.hash)
    return f"rebound_{index}_{hash_val}"


def particle_radius(particle: Any, fallback: float) -> float:
    r = float(getattr(particle, "r", 0.0))
    return r if r > 0.0 else fallback


def metadata_radius(args: argparse.Namespace, index: int) -> float | None:
    meta = body_metadata(args, index)
    for key in ("radius", "radius_cm"):
        if key in meta:
            try:
                radius = float(meta[key])
            except (TypeError, ValueError):
                return None
            return radius if radius > 0.0 else None
    return None


def build_create_frame(sim: Any, args: argparse.Namespace) -> bytes:
    particles = list(sim.particles)
    buf = io.BytesIO()
    buf.write(struct.pack(FMT_CREATE_HDR, MAGIC_CREATE_BODIES, len(particles)))
    for i, p in enumerate(particles):
        name = particle_name(i, p, args).encode("utf-8")
        radius = (metadata_radius(args, i) or particle_radius(p, args.default_radius)) * args.radius_scale
        mass = float(p.m)
        buf.write(struct.pack(FMT_BODY_ENTRY, len(name), radius, mass))
        buf.write(name)
    return buf.getvalue()


def build_snapshot_frame(sim: Any, args: argparse.Namespace) -> bytes:
    return particle_snapshot(sim, args.position_scale, legacy=getattr(args, "snapshot_format", "f64") == "f32")


def particle_snapshot(sim: Any, scale: float, *, legacy: bool = False) -> bytes:
    particles = sim.particles
    n = len(particles)
    row = PARTICLE_F32 if legacy else PARTICLE_F64
    header = struct.pack(FMT_SNAPSHOT_HDR, MAGIC_SNAPSHOT if legacy else MAGIC_SNAPSHOT_F64, float(sim.t), n)
    if n and hasattr(sim, "serialize_particle_data"):
        states = np.empty((n, 6), dtype=np.float64)
        sim.serialize_particle_data(xyzvxvyvz=states)
        states *= scale
        records = np.empty(n, dtype=[("index", "<u4"), ("state", "<f4" if legacy else "<f8", (6,))])
        records["index"] = np.arange(n, dtype=np.uint32)
        try:
            with np.errstate(over="raise"):
                records["state"] = states
        except FloatingPointError as exc:
            raise OverflowError("Particle state exceeds the snapshot format") from exc
        return b"".join((header, memoryview(records).cast("B")))
    buf = bytearray(n * row.size)
    offset = 0
    for i, p in enumerate(particles):
        row.pack_into(buf, offset,
            i,
            float(p.x) * scale, float(p.y) * scale, float(p.z) * scale,
            float(p.vx) * scale, float(p.vy) * scale, float(p.vz) * scale,
        )
        offset += row.size
    return b"".join((header, buf))


def build_end_frame(sim: Any) -> bytes:
    return struct.pack(FMT_END, MAGIC_END, float(sim.t))


# ─── 仿真构建 ────────────────────────────────────────────────

def build_default_simulation(integrator: str | None = None) -> Any:
    sim = load_rebound_module().Simulation()
    sim.G = 1.0
    sim.integrator = "ias15"
    sim.add(m=1.0, hash="star", r=0.08)
    sim.add(m=1.0e-3, a=1.0, e=0.03, hash="planet", r=0.025)
    sim.add(m=0.0, a=1.45, e=0.15, f=0.8, hash="test_0", r=0.012)
    sim.add(m=0.0, a=1.75, e=0.08, f=2.1, hash="test_1", r=0.012)
    sim.move_to_com()
    return configure_stream_simulation(sim, integrator)


def load_simulation(path: Path, snapshot: int, integrator: str | None = None) -> Any:
    sim = load_rebound_module().Simulation(str(path), snapshot=snapshot)
    return configure_stream_simulation(sim, integrator)


def stream_times(t_start: float, t_end: float, dt_out: float) -> Iterable[float]:
    n_steps = int((t_end - t_start) / dt_out)
    for i in range(1, n_steps + 1):
        yield t_start + i * dt_out


# ─── 主循环 ──────────────────────────────────────────────────

def run(args: argparse.Namespace) -> None:
    args._body_metadata = load_input_metadata(args.input)
    if args.input:
        sim = load_simulation(Path(args.input), args.snapshot, args.integrator)
    else:
        sim = build_default_simulation(args.integrator)
    if args.dt is not None:
        sim.dt = args.dt

    timing = RuntimeTimingState(time_scale=args.time_scale, dt_out=args.dt_out, output_role="physical")
    timing_snapshot = timing.snapshot()
    args.time_scale = timing_snapshot.time_scale
    args.dt_out = timing_snapshot.dt_out
    control_server = RuntimeControlServer(args.control_host, args.control_port, timing, name="rebound_binary_stream")
    control_server.start()
    pacer = RealtimePacer()
    pacer.reset(float(sim.t), timing_snapshot)

    with make_binary_sink(args) as sink:
        sink.write_bytes(build_create_frame(sim, args))
        sink.write_bytes(build_snapshot_frame(sim, args))

        lag_warning_count = 0

        def process_control_commands() -> None:
            for request in control_server.pop_commands():
                try:
                    seek = resolve_runtime_seek_command(
                        request.command,
                        current_time=float(sim.t),
                        t_end=args.t_end,
                    )
                    if seek is None:
                        response = runtime_seek_packet(ok=False, error="unsupported runtime command")
                    else:
                        if seek.target_time > float(sim.t) + 1.0e-12:
                            sim.integrate(seek.target_time)
                            sink.write_bytes(DISCONTINUITY_FRAME)
                        timing_snapshot = timing.set_paused(True) if seek.pause_after else timing.snapshot()
                        sink.write_bytes(build_snapshot_frame(sim, args))
                        pacer.reset(float(sim.t), timing_snapshot)
                        response = runtime_seek_packet(
                            ok=True,
                            previous_time=seek.previous_time,
                            target_time=float(sim.t),
                            delta_seconds=float(sim.t) - seek.previous_time,
                            paused=timing_snapshot.paused,
                        )
                except Exception as exc:
                    response = runtime_seek_packet(
                        ok=False,
                        previous_time=float(sim.t),
                        paused=timing.snapshot().paused,
                        error=str(exc),
                    )
                request.respond(response)

        try:
            while float(sim.t) + 1.0e-12 < args.t_end:
                for packet in control_server.pop_statuses():
                    if packet.get("ok"):
                        args.time_scale = float(packet.get("time_scale", args.time_scale))
                        args.dt_out = float(packet.get("dt_out", args.dt_out))
                process_control_commands()
                timing_snapshot = timing.snapshot()
                if timing_snapshot.paused:
                    pacer.reset(float(sim.t), timing_snapshot)
                    time.sleep(0.05)
                    continue

                target_t = min(float(sim.t) + timing_snapshot.dt_out, args.t_end)
                sim.integrate(target_t)
                sink.write_bytes(build_snapshot_frame(sim, args))

                if args.realtime:
                    lag = pacer.wait(float(sim.t), timing)
                    if lag_warning_count < 5 and lag > 1.0:
                        print(
                            f"[rebound_binary_stream] realtime lag {lag:.2f}s; "
                            "integration/output is slower than requested time-scale",
                            file=sys.stderr,
                        )
                        lag_warning_count += 1
        finally:
            control_server.close()

        sink.write_bytes(build_end_frame(sim))


# ─── 命令行参数 ──────────────────────────────────────────────

def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Stream REBOUND particles as binary kinematic frames for a Jolt receiver."
    )
    p.add_argument("--input", help="REBOUND SimulationArchive/bin 输入文件。")
    p.add_argument("--snapshot", type=int, default=-1, help="输入文件快照索引。")
    p.add_argument("--snapshot-format", choices=("f64", "f32"), default="f64",
                   help="Binary position/velocity precision; use f32 for legacy consumers.")
    p.add_argument("--integrator", help="覆盖积分器类型（如 ias15, leapfrog）。")
    p.add_argument("--dt", type=float, help="Fixed internal timestep for fixed-step integrators such as whfast.")
    p.add_argument("--t-end", type=float, default=20.0, help="仿真结束时间。")
    p.add_argument("--dt-out", type=float, default=1.0 / 60.0, help="输出步长（默认 60 FPS）。")
    p.add_argument("--position-scale", type=float, default=1.0, help="坐标缩放系数。")
    p.add_argument("--radius-scale", type=float, default=1.0, help="半径缩放系数。")
    p.add_argument("--default-radius", type=float, default=0.02, help="默认球体半径。")
    p.add_argument("--realtime", action="store_true", help="实时模式。")
    p.add_argument("--time-scale", type=float, default=1.0, help="实时模式时间倍率。")
    p.add_argument("--mode", choices=("tcp", "file"), default="tcp", help="输出模式。")
    p.add_argument("--output", default=str(DEFAULT_OUTPUT), help="file 模式输出路径。")
    p.add_argument("--host", default="127.0.0.1", help="tcp 模式目标主机。")
    p.add_argument("--port", type=int, default=7777, help="tcp 模式目标端口。")
    p.add_argument("--control-host", default="127.0.0.1", help="Runtime control listen host.")
    p.add_argument("--control-port", type=int, default=0, help="Runtime control TCP port; 0 disables.")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    run(parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
