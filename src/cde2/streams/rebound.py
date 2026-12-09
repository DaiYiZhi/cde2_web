#!/usr/bin/env python3
"""
将 REBOUND 粒子轨迹流式输出为 Jolt 友好的运动体变换数据。

本工作区中的 JoltPhysics 是一个 C++ 库，因此此脚本不直接调用 Jolt API。
而是输出换行分隔的 JSON 数据包，由独立的 Jolt C++ 应用接收并用于驱动运动学刚体。
"""

from __future__ import annotations

import argparse
from array import array
import json
import math
import queue
import socket
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, ExitStack
from pathlib import Path
from typing import Any, Iterable, Sequence

from cde2.maneuvers.state_stream import ManeuverStateStream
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
from cde2.runtime.delivery import TCPSink
from cde2.runtime.trajectory import TrajectorySchedule, publish_trajectory, sample_header, endpoint_thrust
from cde2.runtime.paths import runtime_paths
from cde2.streams.visual import normalize_visual, visual_result, stream_visual
from cde2.streams.identity import normalize_id as _normalize_id, sanitize_body_id as _sanitize_body_id
from cde2.maneuvers.future import ManeuverFuture, refresh_future_worker
from cde2.streams.native_maneuvers import attach_rebound, refresh_rebound
from cde2.streams.jolt_output import JoltOutput
from cde2.streams.rebound_gravity import configure_stream_simulation, use_massless_test_particles

# ---------------- 路径与全局变量 ----------------

PATHS = runtime_paths()
ROOT = PATHS.app_root
LOCAL_REBOUND = ROOT / "third_party" / "rebound"
DEFAULT_OUTPUT = PATHS.temp_root / "streams" / "rebound_jolt_stream.jsonl"
rebound = None                                   # 全局缓存：已加载的 rebound 模块

SCHEMA = "rebound.jolt.kinematic.v1"             # JSON 数据包协议版本标识
MIN_FUTURE_EVERY = 60.0

# ---------------- REBOUND 模块加载 ----------------

def load_rebound_module() -> Any:
    """
    加载 REBOUND 模块。优先级：
    1. 已 pip install 的系统级 rebound
    2. 仓库 third_party/rebound 源码树（仅开发 fallback）

    加载后缓存在全局变量 rebound 中，避免重复导入。
    """
    global rebound
    if rebound is not None:
        return rebound

    try:
        import rebound as rebound_module
    except Exception as first_exc:  # pragma: no cover - depends on user environment
        # 系统未安装，开发模式下尝试从 vendored REBOUND 源码树加载。
        if LOCAL_REBOUND.exists():
            sys.path.insert(0, str(LOCAL_REBOUND))
            try:
                import rebound as rebound_module
            except Exception as second_exc:
                raise SystemExit(
                    "Could not import rebound. Install it with `pip install rebound` or build "
                    "the vendored third_party/rebound Python package first. The local source tree exists "
                    "but its compiled library was not loadable."
                ) from second_exc
        else:
            raise SystemExit("Could not import rebound. Install it with `pip install rebound`.") from first_exc

    rebound = rebound_module
    return rebound_module

# ---------------- 输出目标（Sink）抽象层 ----------------
#
# Sink 是策略模式的抽象基类。每个子类代表一种输出目标：
#   - StdoutSink  → 标准输出（默认，管道给其他进程使用）
#   - FileSink    → 写入文件
#   - TCPSink     → 通过 TCP 流发送
#   - UDPSink     → 通过 UDP 数据包发送
#
# 设计要点：
#   - 继承 AbstractContextManager，支持 with 语句，确保资源清理
#   - 每个 Sink 把 JSON 序列化细节封装在内部，上层只需传入 dict
#   - UDP 有 65000 字节限制（防止分片），超出时抛出 RuntimeError

class Sink(AbstractContextManager):
    """输出目标抽象基类。子类必须实现 write() 方法。"""

    def write(self, packet: dict[str, Any]) -> None:
        """写入一个数据包（dict），由子类负责 JSON 序列化和传输。"""
        raise NotImplementedError

    def write_future(self, packet: dict[str, Any] | bytes, args: argparse.Namespace) -> None:
        self.write(packet)

    def pop_commands(self) -> list[dict[str, Any]]:
        return []

    def close(self) -> None:
        """关闭资源（文件/套接字）。默认无操作。"""
        pass

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class StdoutSink(Sink):
    """标准输出 Sink。每行一个 JSON 对象，立即 flush 以保证流式输出。"""

    def write(self, packet: dict[str, Any]) -> None:
        # separators=(",", ":") 去除 JSON 中的多余空格，最小化输出
        print(json.dumps(packet, separators=(",", ":")), flush=True)


class FileSink(Sink):
    """文件输出 Sink。每行一个 JSON 对象，写入后立即 flush 以保证数据不丢失。"""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("w", encoding="utf-8", newline="\n")

    def write(self, packet: dict[str, Any]) -> None:
        self._file.write(json.dumps(packet, separators=(",", ":")) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()


class UDPSink(Sink):
    """UDP 输出 Sink。通过 UDP 数据报发送，适合低延迟但不可靠传输的场景。"""

    def __init__(self, host: str, port: int):
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._address = (host, port)

    def write(self, packet: dict[str, Any]) -> None:
        payload = json.dumps(packet, separators=(",", ":")).encode("utf-8")
        # UDP 数据报文通常不应超过 65000 字节（以太网 MTU 为 1500，IP 分片上限约 65535）
        if len(payload) > 65000:
            raise RuntimeError("UDP packet is too large; use --mode tcp or --mode file.")
        self._socket.sendto(payload, self._address)

    def close(self) -> None:
        self._socket.close()


# ---------------- Sink 工厂函数 ----------------

def make_sink(args: argparse.Namespace) -> Sink:
    """根据命令行参数 --mode 创建对应的输出目标实例。"""
    if args.mode == "stdout":
        return StdoutSink()
    if args.mode == "file":
        return FileSink(Path(args.output))
    if args.mode == "tcp":
        return TCPSink(args.host, args.port, display=getattr(args, "tcp_delivery", "reliable") == "display")
    if args.mode == "udp":
        return UDPSink(args.host, args.port)
    raise ValueError(f"Unknown sink mode: {args.mode}")

# ---------------- 粒子工具函数 ----------------

def load_input_metadata_packet(input_path: str | None) -> dict[str, Any]:
    if not input_path:
        return {}
    metadata_path = Path(input_path).with_suffix(Path(input_path).suffix + ".json")
    if Path(input_path).suffix.lower() == ".json":
        metadata_path = Path(input_path)
    if not metadata_path.exists():
        return {}
    try:
        packet = json.loads(metadata_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[rebound_to_jolt] warning: could not read metadata {metadata_path}: {exc}", file=sys.stderr)
        return {}
    return packet if isinstance(packet, dict) else {}


def load_input_metadata(input_path: str | None) -> list[dict[str, Any]]:
    packet = load_input_metadata_packet(input_path)
    bodies = packet.get("bodies", [])
    return bodies if isinstance(bodies, list) else []


def stream_time_basis(args: argparse.Namespace) -> dict[str, Any] | None:
    return time_basis_from_metadata(
        getattr(args, "_input_metadata_packet", {}),
        override_epoch=getattr(args, "epoch_utcgregorian", ""),
        source="rebound",
    )


def body_metadata(args: argparse.Namespace | None, index: int) -> dict[str, Any]:
    metadata = getattr(args, "_body_metadata", []) if args is not None else []
    if 0 <= index < len(metadata) and isinstance(metadata[index], dict):
        return metadata[index]
    return {}


def particle_name(index: int, particle: Any, args: argparse.Namespace | None = None) -> str:
    meta = body_metadata(args, index)
    if meta.get("body_id"):
        return str(meta["body_id"])
    """
    为粒子生成唯一 ID 字符串。
    格式: rebound_<索引>_<hash值>
    REBOUND 的 hash 是 uint32，索引用于保证跨快照的稳定排序。
    """
    try:
        hash_value = int(particle.hash.value)   # REBOUND 版本 < 4.0 的 hash 为 struct
    except AttributeError:
        hash_value = int(particle.hash)          # REBOUND >= 4.0 hash 为 property
    return f"rebound_{index}_{hash_value}"


def particle_radius(particle: Any, fallback: float) -> float:
    """
    获取粒子半径。如果粒子设置了 r 属性且 > 0 则使用该值，
    否则使用 fallback 默认半径（粒度为 0 的测试粒子通常 r=0）。
    """
    radius = float(getattr(particle, "r", 0.0))
    return radius if radius > 0.0 else fallback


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

# ---------------- 仿真构建 ----------------

def body_visual(args: argparse.Namespace, index: int, radius: float) -> dict[str, Any]:
    return stream_visual(args, index, body_metadata(args, index).get("visual"), radius)


def ensure_metadata_slot(args: argparse.Namespace, index: int) -> dict[str, Any]:
    metadata = getattr(args, "_body_metadata", None)
    if not isinstance(metadata, list):
        metadata = []
        args._body_metadata = metadata
    while len(metadata) <= index:
        metadata.append({})
    if not isinstance(metadata[index], dict):
        metadata[index] = {}
    return metadata[index]


def build_default_simulation(integrator: str | None = None) -> Any:
    """
    构建默认的 N 体仿真场景（当 --input 未指定时使用）。
    场景为一个类太阳系：
      - 中心恒星 (m=1.0, r=0.08)
      - 行星 (m=1e-3, a=1.0, e=0.03)
      - 两个无质量测试粒子 (m=0)
    使用 IAS15 高阶自适应积分器。
    """
    rebound_module = load_rebound_module()
    sim = rebound_module.Simulation()
    sim.G = 1.0                                      # 引力常数（归一化单位制）
    sim.integrator = "ias15"                         # IAS15: 15阶自适应积分器，高精度

    # 中心恒星：m=1, hash="star" 用于跨快照识别
    sim.add(m=1.0, hash="star", r=0.08)
    # 类地行星：半长轴 a=1, 偏心率 e=0.03
    sim.add(m=1.0e-3, a=1.0, e=0.03, hash="planet", r=0.025)
    # 两个无质量测试粒子，轨道参数稍有不同
    sim.add(m=0.0, a=1.45, e=0.15, f=0.8, hash="test_0", r=0.012)
    sim.add(m=0.0, a=1.75, e=0.08, f=2.1, hash="test_1", r=0.012)
    sim.move_to_com()                                # 将坐标原点移到质心
    return configure_stream_simulation(sim, integrator)


def load_simulation(path: Path, snapshot: int, integrator: str | None = None) -> Any:
    """从 REBOUND SimulationArchive 或二进制文件加载仿真。"""
    rebound_module = load_rebound_module()
    if path.suffix.lower() == ".json":
        from cde2.maneuvers.model import Units, identifier, number, vec
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != "cde2.physical-scene.v1":
            raise ValueError("JSON input must use cde2.physical-scene.v1")
        Units.from_metadata(data)
        bodies = data.get("bodies")
        if not isinstance(bodies, list) or not 1 <= len(bodies) <= 10000:
            raise ValueError("A physical scene requires 1-10000 bodies")
        sim = rebound_module.Simulation()
        sim.integrator = "ias15"
        sim.G = number(data.get("G"), "G", minimum=0)
        ids = set()
        for body in bodies:
            if not isinstance(body, dict):
                raise ValueError("Scene bodies must be objects")
            body_id = identifier(body.get("body_id"), "body_id")
            if body_id in ids:
                raise ValueError("Scene body IDs must be unique")
            ids.add(body_id)
            x, y, z = vec(body.get("position"))
            vx, vy, vz = vec(body.get("velocity"))
            sim.add(m=number(body.get("mass_kg", 0), "mass_kg", minimum=0),
                    r=number(body.get("radius", 0), "radius", minimum=0), x=x, y=y, z=z, vx=vx, vy=vy, vz=vz)
    else:
        sim = rebound_module.Simulation(str(path), snapshot=snapshot)
    return configure_stream_simulation(sim, integrator)

# ---------------- 数据包构建 ----------------
#
# 输出协议（rebound.jolt.kinematic.v1）包含三种包类型：
#   1. "create_bodies" — 首次发送，声明所有 Jolt 刚体的属性和形状
#   2. "snapshot"      — 每个时间步发送，包含所有刚体的位置/速度/质量
#   3. "end"           — 仿真结束标记

def create_packet(sim: Any, args: argparse.Namespace) -> dict[str, Any]:
    """
    构建 'create_bodies' 包——告知 Jolt 端需要创建哪些运动学刚体。
    每个粒子映射为一个球体形状的 kinematic 刚体。
    默认不包含粒子0（中心恒星），除非 --include-static-source 为真。
    """
    args._metadata_revision = getattr(args, "_metadata_revision", 0)+1
    bodies = []
    for i, p in enumerate(sim.particles):
        # 默认跳过中心质量（索引0），除非用户显式要求包含
        if not args.include_static_source and i == 0:
            continue
        radius = (metadata_radius(args, i) or particle_radius(p, args.default_radius)) * args.radius_scale
        meta = body_metadata(args, i)
        visual = body_visual(args, i, radius)
        bodies.append(
            {
                "body_id": particle_name(i, p, args),       # Jolt 端唯一标识
                "source_index": i,                     # REBOUND 粒子索引（调试用）
                "motion_type": "kinematic",            # 运动学类型：位置由外部驱动
                "object_layer": args.object_layer,     # 碰撞层
                "shape": {"type": "sphere", "radius": radius},  # 球体碰撞形状
                "visual": visual,
                "mass": float(p.m),                    # 质量
                "display_name": meta.get("display_name"),
                "tags": meta.get("tags", {}),
                "user_data": i,                        # 用户自定义数据（索引）
            }
        )
    packet = {
        "type": "create_bodies",
        "metadata_revision": args._metadata_revision,
        "schema": SCHEMA,
        "G": float(sim.G) * float(args.position_scale or 1.0) ** 3,
        "position_scale": args.position_scale,
        "radius_scale": args.radius_scale,
        "bodies": bodies,
    }
    units = getattr(args, "_input_metadata_units", {})
    if isinstance(units, dict) and units:
        packet["units"] = units
    time_basis = getattr(args, "_time_basis", None)
    if isinstance(time_basis, dict):
        packet["time_basis"] = time_basis
    return packet


def body_state(index: int, particle: Any, args: argparse.Namespace) -> dict[str, Any]:
    """
    构建单个粒子的运动状态 dict。
    位置和速度乘以 position_scale，将 REBOUND 无量纲坐标转换为 Jolt 米制坐标。
    rotation 固定为单位四元数（无旋转），angular_velocity 固定为零。
    """
    scale = args.position_scale
    if getattr(args, "tcp_delivery", "reliable") == "display":
        return {"body_id": particle_name(index, particle, args), "source_index": index,
                "position": [float(particle.x)*scale, float(particle.y)*scale, float(particle.z)*scale],
                "linear_velocity": [float(particle.vx)*scale, float(particle.vy)*scale, float(particle.vz)*scale],
                "mass": float(particle.m)}
    meta = body_metadata(args, index)
    radius = (metadata_radius(args, index) or particle_radius(particle, args.default_radius)) * args.radius_scale
    return {
        "body_id": particle_name(index, particle, args),
        "source_index": index,
        "position": [float(particle.x) * scale, float(particle.y) * scale, float(particle.z) * scale],
        "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],    # 单位四元数：无旋转
        "linear_velocity": [float(particle.vx) * scale, float(particle.vy) * scale, float(particle.vz) * scale],
        "angular_velocity": [0.0, 0.0, 0.0],       # 无角速度（粒子是点质量）
        "mass": float(particle.m),
        "radius": radius,
        "visual": body_visual(args, index, radius),
        "display_name": meta.get("display_name"),
        "tags": meta.get("tags", {}),
    }


def energy_sample(sim, args):
    cached = getattr(args, "_energy_sample", None)
    now = time.monotonic()
    if cached is None or now >= cached[0] or float(sim.t) < cached[1]:
        if not hasattr(sim, "energy"):
            return {}
        cached = args._energy_sample = (now + 1.0, float(sim.t), float(sim.energy()))
    return {"energy": cached[2], "energy_time_s": cached[1]} if math.isfinite(cached[2]) else {}


def exact_metadata(sim, args):
    t = float(sim.t)
    return {"authoritative_time_s": t, "sampling_kind": "exact-output-stops", **energy_sample(sim, args),
            **endpoint_thrust(getattr(args, "_maneuver_flight", None), t, args.position_scale)}


def write_current_snapshot(sim, args, sink):
    if not getattr(sink, "kinematics", False):
        sink.write(snapshot_packet(sim, args))
        return
    import numpy as np
    rows = getattr(args, "_kinematic_rows", None)
    if rows is None or len(rows) != sim.N:
        rows = args._kinematic_rows = np.empty((sim.N, 6), dtype=np.float64)
    sim.serialize_particle_data(xyzvxvyvz=rows)
    visible = rows if args.include_static_source else rows[1:]
    sink.write_kinematics(visible, args.position_scale, args._metadata_revision,
                          {"type": "state", "t": float(sim.t), **exact_metadata(sim, args)})


def snapshot_packet(sim: Any, args: argparse.Namespace) -> dict[str, Any]:
    """
    构建 'snapshot' 包——包含当前时间步所有粒子的运动状态。
    这是流中的高频数据包，每个 dt_out 间隔产生一个。
    """
    bodies = []
    for i, p in enumerate(sim.particles):
        if not args.include_static_source and i == 0:
            continue
        bodies.append(body_state(i, p, args))
    return {
        "type": "snapshot",
        "metadata_revision": getattr(args, "_metadata_revision", 0),
        "schema": SCHEMA,
        "time": float(sim.t),                        # 当前仿真时间
        **exact_metadata(sim, args),
        "bodies": bodies,
    }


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


def priority_future_indices(args: argparse.Namespace, included_indices: list[int]) -> set[int]:
    wanted = _int_set_setting(getattr(args, "future_priority_indices", None))
    if not wanted:
        return set()
    valid = set(included_indices)
    return {idx for idx in wanted if idx in valid}


def prioritized_future_sample_counts(requested: int, total_count: int, priority_count: int, max_points: int) -> tuple[int, int]:
    requested_samples = max(2, int(requested or 2))
    priority_count = max(0, min(total_count, priority_count))
    if max_points <= 0 or priority_count <= 0:
        samples = capped_future_samples(requested_samples, total_count, max_points)
        return samples, samples
    priority_samples = min(requested_samples, max(2, max_points // priority_count))
    background_count = max(0, total_count - priority_count)
    remaining = max_points - priority_samples * priority_count
    if background_count <= 0 or remaining < background_count * 2:
        background_samples = 0
    else:
        background_samples = min(requested_samples, max(2, remaining // background_count))
    return background_samples, priority_samples


def future_sample_steps(samples: int, max_samples: int) -> set[int]:
    if samples < 2 or max_samples < 2:
        return set()
    if samples >= max_samples:
        return set(range(max_samples))
    return {round(i * (max_samples - 1) / (samples - 1)) for i in range(samples)}


def native_future_trails_packet(sim: Any, args: argparse.Namespace, copy_sim: bool = True) -> dict[str, Any] | None:
    horizon = max(0.0, float(args.future_horizon or 0.0))
    if horizon <= 0.0:
        return None

    t0 = float(sim.t)
    included_indices = [
        i for i, _p in enumerate(sim.particles)
        if args.include_static_source or i != 0
    ]
    priority_indices = priority_future_indices(args, included_indices)
    background_samples, priority_samples = prioritized_future_sample_counts(
        args.future_samples,
        len(included_indices),
        len(priority_indices),
        getattr(args, "future_max_points", 6000),
    )
    samples_by_index = {
        i: priority_samples if i in priority_indices else background_samples
        for i in included_indices
    }
    max_samples = max((samples for samples in samples_by_index.values() if samples >= 2), default=0)
    if max_samples < 2:
        return None
    dt = horizon / (max_samples - 1)
    scale = args.position_scale
    future_sim = sim.copy() if copy_sim else sim
    trails = []
    trail_by_index: dict[int, dict[str, Any]] = {}
    sample_steps_by_index = {
        i: future_sample_steps(samples, max_samples)
        for i, samples in samples_by_index.items()
        if samples >= 2
    }
    for i, p in enumerate(future_sim.particles):
        if i not in sample_steps_by_index:
            continue
        trail = {
            "body_id": particle_name(i, p, args),
            "idx": i,
            "source_index": i,
            "kind": "rebound",
            "points": [],
        }
        trails.append(trail)
        trail_by_index[i] = trail

    for step in range(max_samples):
        target_t = t0 + step * dt
        if step > 0:
            future_sim.integrate(target_t)
        for i, p in enumerate(future_sim.particles):
            trail = trail_by_index.get(i)
            if trail is None or step not in sample_steps_by_index.get(i, set()):
                continue
            trail["points"].append([target_t, float(p.x) * scale, float(p.y) * scale, float(p.z) * scale])

    return {
        "type": "future_trails",
        "schema": SCHEMA,
        "source": "rebound",
        "time": t0,
        "t0": t0,
        "horizon": horizon,
        "dt": dt,
        "samples": max_samples,
        "priority_samples": priority_samples if priority_indices else 0,
        "background_samples": background_samples if priority_indices else max_samples,
        "priority_indices": sorted(priority_indices),
        "trails": trails,
    }


def native_future_trails_binary_packet(sim: Any, args: argparse.Namespace, copy_sim: bool = True) -> bytes | None:
    horizon = max(0.0, float(args.future_horizon or 0.0))
    if horizon <= 0.0:
        return None

    t0 = float(sim.t)
    included_indices = [
        i for i, _p in enumerate(sim.particles)
        if args.include_static_source or i != 0
    ]
    priority_indices = priority_future_indices(args, included_indices)
    background_samples, priority_samples = prioritized_future_sample_counts(
        args.future_samples,
        len(included_indices),
        len(priority_indices),
        getattr(args, "future_max_points", 6000),
    )
    samples_by_index = {
        i: priority_samples if i in priority_indices else background_samples
        for i in included_indices
    }
    max_samples = max((samples for samples in samples_by_index.values() if samples >= 2), default=0)
    if max_samples < 2:
        return None
    dt = horizon / (max_samples - 1)
    scale = args.position_scale
    future_sim = sim.copy() if copy_sim else sim
    trails = []
    values_by_index: dict[int, array] = {}
    sample_steps_by_index = {
        i: future_sample_steps(samples, max_samples)
        for i, samples in samples_by_index.items()
        if samples >= 2
    }
    for i, p in enumerate(future_sim.particles):
        if i not in sample_steps_by_index:
            continue
        values = array("d")
        values_by_index[i] = values
        trails.append({"idx": i, "id": particle_name(i, p, args), "kind": "rebound", "values": values})

    for step in range(max_samples):
        target_t = t0 + step * dt
        if step > 0:
            future_sim.integrate(target_t)
        for i, p in enumerate(future_sim.particles):
            values = values_by_index.get(i)
            if values is None or step not in sample_steps_by_index.get(i, set()):
                continue
            values.extend((target_t, float(p.x) * scale, float(p.y) * scale, float(p.z) * scale))

    return encode_future_trails_arrays(
        schema=SCHEMA,
        source="rebound",
        time_value=t0,
        t0=t0,
        horizon=horizon,
        dt=dt,
        trail_arrays=trails,
    )


def future_trails_packet(sim: Any, args: argparse.Namespace, copy_sim: bool = True) -> dict[str, Any] | None:
    return native_future_trails_packet(sim, args, copy_sim=copy_sim)


def future_trails_payload(sim: Any, args: argparse.Namespace, copy_sim: bool = True) -> dict[str, Any] | bytes | None:
    if should_write_binary_future(getattr(args, "mode", "stdout"), getattr(args, "future_wire_format", "auto")):
        backend = str(getattr(args, "future_backend", "native") or "native").lower()
        if backend == "native":
            return native_future_trails_binary_packet(sim, args, copy_sim=copy_sim)
    return future_trails_packet(sim, args, copy_sim=copy_sim)


class FutureTrailWorker:
    def __init__(self) -> None:
        self._native = ManeuverFuture()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="future-trails")
        self._pending: Future[dict[str, Any] | bytes | None] | None = None

    def request(self, sim: Any, args: argparse.Namespace) -> bool:
        if getattr(args, "_maneuver_flight", None) is not None:
            return self._native.request(args._maneuver_service, args)
        if self._pending is not None and not self._pending.done():
            return False
        sim_copy = sim.copy()
        self._pending = self._executor.submit(future_trails_payload, sim_copy, args, False)
        return True

    def pop_ready(self, wait: bool = False) -> dict[str, Any] | bytes | None:
        if self._native.job is not None:
            return self._native.pop_ready(wait)
        if self._pending is None:
            return None
        if not wait and not self._pending.done():
            return None
        try:
            return self._pending.result()
        finally:
            self._pending = None

    def invalidate(self):
        self._native.invalidate()
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def close(self) -> None:
        self._native.close()
        self._executor.shutdown(wait=False, cancel_futures=True)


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
            "[rebound_to_jolt] future settings: "
            f"horizon={args.future_horizon:g}, samples={args.future_samples}, "
            f"every={args.future_every:g}, max_points={args.future_max_points}",
            file=sys.stderr,
        )
    return changed


def effective_future_every(args: argparse.Namespace, dt_out: float) -> float:
    requested = float(args.future_every or 0.0)
    cadence = default_future_every(args) if requested <= 0.0 else requested
    return max(MIN_FUTURE_EVERY, cadence, float(dt_out or 0.0))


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


def _unique_body_id(sim: Any, args: argparse.Namespace, requested: str) -> str:
    existing = {
        _normalize_id(particle_name(i, p, args))
        for i, p in enumerate(sim.particles)
    }
    base = _sanitize_body_id(requested, f"probe_{len(sim.particles)}")
    candidate = base
    suffix = 1
    while _normalize_id(candidate) in existing:
        suffix += 1
        candidate = f"{base}_{suffix}"
    return candidate


def _frame_idx_by_id(sim: Any, args: argparse.Namespace, frame_id: Any) -> int:
    wanted = _normalize_id(frame_id)
    if not wanted:
        return -1
    alias = -1
    for i, p in enumerate(sim.particles):
        meta = body_metadata(args, i)
        body_id = particle_name(i, p, args)
        if body_id == frame_id:
            return i
        candidates = {
            _normalize_id(body_id),
            _normalize_id(meta.get("body_id")),
            _normalize_id(meta.get("display_name")),
        }
        if alias < 0 and wanted in candidates:
            alias = i
    return alias


def resolve_command_frame_idx(sim: Any, args: argparse.Namespace, command: dict[str, Any]) -> int:
    requested = _command_int(command, "frame_idx", -1)
    by_id = _frame_idx_by_id(sim, args, command.get("frame_body_id"))
    if by_id >= 0 and (not (0 <= requested < len(sim.particles)) or requested != by_id):
        return by_id
    if 0 <= requested < len(sim.particles):
        return requested
    return by_id


def resolve_command_body_idx(sim: Any, args: argparse.Namespace, command: dict[str, Any]) -> int:
    for key in ("idx", "source_index", "frame_idx"):
        requested = _command_int(command, key, -1)
        if 0 <= requested < len(sim.particles):
            return requested
    return _frame_idx_by_id(sim, args, command.get("body_id"))


def apply_add_body_command(sim: Any, args: argparse.Namespace, command: dict[str, Any]) -> bool:
    if command.get("type") != "command" or command.get("command") != "add_body":
        return False

    index = len(sim.particles)
    group = str(command.get("group") or "probe").strip().lower()
    if group not in {"ship", "probe", "debris"}:
        group = "probe"
    body_id = _unique_body_id(sim, args, str(command.get("body_id") or f"{group}_{index}"))
    display_name = str(command.get("display_name") or body_id).strip() or body_id

    position_scale = float(args.position_scale or 1.0)
    if position_scale == 0.0:
        position_scale = 1.0
    radius_scale = float(args.radius_scale or 1.0)
    if radius_scale == 0.0:
        radius_scale = 1.0

    frame_mode = str(command.get("frame_mode") or "").strip().lower()
    frame_idx = resolve_command_frame_idx(sim, args, command)
    frame = sim.particles[frame_idx] if 0 <= frame_idx < len(sim.particles) else None
    if frame is None and frame_mode not in ("", "inertial"):
        print(
            "[rebound_to_jolt] rejected add_body "
            f"{body_id!r}: frame {command.get('frame_body_id')!r}/{command.get('frame_idx')!r} "
            f"for mode {frame_mode!r} was not found",
            file=sys.stderr,
        )
        return False
    base_x = float(frame.x) if frame is not None else 0.0
    base_y = float(frame.y) if frame is not None else 0.0
    base_z = float(frame.z) if frame is not None else 0.0
    base_vx = float(frame.vx) if frame is not None else 0.0
    base_vy = float(frame.vy) if frame is not None else 0.0
    base_vz = float(frame.vz) if frame is not None else 0.0

    x = base_x + _command_float(command, "x") / position_scale
    y = base_y + _command_float(command, "y") / position_scale
    z = base_z + _command_float(command, "z") / position_scale
    vx = base_vx + _command_float(command, "vx") / position_scale
    vy = base_vy + _command_float(command, "vy") / position_scale
    vz = base_vz + _command_float(command, "vz") / position_scale
    radius = max(0.0, _command_float(command, "radius", args.default_radius * args.radius_scale)) / radius_scale

    try:
        sim.add(m=0.0, x=x, y=y, z=z, vx=vx, vy=vy, vz=vz, r=radius, hash=body_id)
    except Exception:
        sim.add(m=0.0, x=x, y=y, z=z, vx=vx, vy=vy, vz=vz, r=radius)
    use_massless_test_particles(sim)

    meta = ensure_metadata_slot(args, index)
    meta.clear()
    meta.update(
        {
            "body_id": body_id,
            "display_name": display_name,
            "mass_kg": 0.0,
            "radius": radius,
            "visual": normalize_visual(command.get("visual"), radius),
            "tags": {
                "group": group,
                "source": "web",
                "dynamic": True,
                "restricted_nbody": True,
                "frame_mode": frame_mode or "inertial",
                "frame_idx": frame_idx if frame is not None else None,
                "frame_body_id": command.get("frame_body_id"),
            },
        }
    )
    print(
        f"[rebound_to_jolt] added massless body {body_id!r} at index {index} "
        f"frame={frame_idx if frame is not None else 'inertial'}",
        file=sys.stderr,
    )
    return True


def apply_set_visual_command(sim: Any, args: argparse.Namespace, command: dict[str, Any]) -> dict | None:
    if command.get("type") != "command" or command.get("command") != "set_visual":
        return None
    index = (_frame_idx_by_id(sim, args, command["body_id"]) if command.get("body_id")
             else resolve_command_body_idx(sim, args, command))
    if not (0 <= index < len(sim.particles)):
        print(
            f"[rebound_to_jolt] rejected set_visual for {command.get('body_id')!r}/{command.get('idx')!r}: body not found",
            file=sys.stderr,
        )
        return visual_result(command)
    radius = (metadata_radius(args, index) or particle_radius(sim.particles[index], args.default_radius)) * args.radius_scale
    meta = ensure_metadata_slot(args, index)
    meta["visual"] = normalize_visual(command.get("visual"), radius)
    print(f"[rebound_to_jolt] updated visual for {particle_name(index, sim.particles[index], args)!r}", file=sys.stderr)
    return visual_result(command, index, particle_name(index, sim.particles[index], args), meta["visual"])


def stream_times(t_start: float, t_end: float, dt_out: float) -> Iterable[float]:
    """
    生成输出时间序列的生成器。
    从 t_start 到 t_end，每隔 dt_out 产生一个时间点。
    使用 range(n_steps) 避免二进制浮点累积误差。
    """
    n_steps = int((t_end - t_start) / dt_out)
    for i in range(1, n_steps + 1):
        yield t_start + i * dt_out

# ---------------- 主循环 ----------------

def run(args: argparse.Namespace) -> None:
    """
    仿真主循环：
    1. 加载或构建仿真
    2. 发送 create_bodies 包（一次性）
    3. 发送初始 snapshot 包
    4. 循环推进仿真时间，每个 dt_out 间隔发送 snapshot
    5. 发送 end 标记包
    6. 如果 --realtime 模式，通过 sleep 同步墙钟时间
    """
    args._input_metadata_packet = load_input_metadata_packet(args.input)
    args._body_metadata = args._input_metadata_packet.get("bodies", [])
    if not isinstance(args._body_metadata, list):
        args._body_metadata = []
    args._input_metadata_units = args._input_metadata_packet.get("units", {})
    if not isinstance(args._input_metadata_units, dict):
        args._input_metadata_units = {}
    args._time_basis = stream_time_basis(args)
    # 加载仿真：指定输入文件则从文件加载，否则构建默认场景
    if args.input:
        sim = load_simulation(Path(args.input), args.snapshot, args.integrator)
    else:
        sim = build_default_simulation(args.integrator)
    if args.dt is not None:
        sim.dt = args.dt

    maneuver_service = attach_rebound(args, sim)
    timing = RuntimeTimingState(time_scale=args.time_scale, dt_out=args.dt_out)
    timing_snapshot = timing.snapshot()
    args.time_scale = timing_snapshot.time_scale
    args.dt_out = timing_snapshot.dt_out
    control_server = RuntimeControlServer(args.control_host, args.control_port, timing, name="rebound_to_jolt")
    pacer = RealtimePacer()
    pacer.reset(float(sim.t), timing_snapshot)
    trajectory_schedule = TrajectorySchedule(float(sim.t))

    with ExitStack() as resources:
        resources.callback(maneuver_service.close)
        resources.callback(control_server.close)
        control_server.start()
        sink = resources.enter_context(make_sink(args))
        jolt = None
        if getattr(args, "jolt_port", 0):
            jolt = resources.enter_context(JoltOutput(args, float(sim.t)))
        status_stream = ManeuverStateStream(maneuver_service, sink)
        maneuver_service.activity = timing.activity
        if isinstance(sink, TCPSink):
            sink.activity = timing.activity
            sink.set_baseline(lambda: [
                {**create_packet(sim, args), **maneuver_service.capabilities()},
                snapshot_packet(sim, args), status_stream.reconnect_state(), timing.snapshot().packet(ok=True)])
        def apply_timing_status(packet: dict[str, Any]) -> bool:
            sink.write(packet)
            if not packet.get("ok"):
                return False
            args.time_scale = float(packet.get("time_scale", args.time_scale))
            args.dt_out = float(packet.get("dt_out", args.dt_out))
            return True

        def drain_control_statuses() -> bool:
            changed = False
            for packet in control_server.pop_statuses():
                changed = apply_timing_status(packet) or changed
            return changed

        def apply_seek_command(command: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
            nonlocal trajectory_schedule
            try:
                seek = resolve_runtime_seek_command(command, current_time=float(sim.t), t_end=args.t_end)
            except Exception as exc:
                packet = runtime_seek_packet(
                    ok=False,
                    previous_time=float(sim.t),
                    paused=timing.snapshot().paused,
                    error=str(exc),
                )
                sink.write(packet)
                return packet, False
            if seek is None:
                return None, False
            if seek.target_time > float(sim.t) + 1.0e-12:
                if args._maneuver_flight is not None:
                    args._maneuver_flight.advance(seek.target_time)
                else:
                    sim.integrate(seek.target_time)
                if jolt is not None:
                    jolt.seek(sim)
            maneuver_service.invalidate()
            timing_snapshot = timing.set_paused(True) if seek.pause_after else timing.snapshot()
            packet = runtime_seek_packet(
                ok=True,
                previous_time=seek.previous_time,
                target_time=float(sim.t),
                delta_seconds=float(sim.t) - seek.previous_time,
                paused=timing_snapshot.paused,
            )
            sink.write({**snapshot_packet(sim, args), "trajectory_break": seek.previous_time != float(sim.t)})
            sink.write(packet)
            status_stream.baseline_after_cut()
            pacer.reset(float(sim.t), timing_snapshot)
            trajectory_schedule = TrajectorySchedule(float(sim.t))
            return packet, True

        def process_commands() -> tuple[bool, bool, bool, bool]:
            for completed in maneuver_service.poll():
                sink.write(completed)
            settings_changed = False
            topology_changed = False
            timing_changed = False
            seek_changed = False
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
                    seek_packet, did_seek = apply_seek_command(command)
                    if seek_packet is not None:
                        seek_changed = did_seek or seek_changed
                        response = seek_packet
                    elif apply_future_settings(args, command):
                        settings_changed = True
                    elif apply_add_body_command(sim, args, command):
                        topology_changed = True
                        refresh_rebound(args, sim)
                        maneuver_service.invalidate()
                        if jolt is not None:
                            jolt.topology(sim, args)
                    elif (visual := apply_set_visual_command(sim, args, command)) is not None:
                        response = visual
                        sink.write(visual)
                    else:
                        response = maneuver_service.handle(command, float(sim.t))
                        if response is not None:
                            status_stream.write_result(command, response, from_peer=responder is None)
                            settings_changed = settings_changed or (response.get("ok") and command.get("command") in {"maneuver.commit", "maneuver.update", "maneuver.abort"})
                            if response.get("ok") and command.get("command") in {"maneuver.commit", "maneuver.update", "maneuver.abort"}:
                                if jolt is not None:
                                    jolt.snapshot(sim)
                                sink.write(snapshot_packet(sim, args))
                if responder is not None:
                    if response is None:
                        response = runtime_seek_packet(ok=False, error="unsupported runtime command")
                    responder.respond(response)
            return settings_changed, topology_changed, timing_changed, seek_changed

        apply_timing_status(timing_snapshot.packet(ok=True))
        if jolt is not None:
            jolt.topology(sim, args)
        # 初始握手：先声明刚体属性，再发送初始状态
        status_stream.write_topology(create_packet(sim, args))
        status_stream.publish()
        sink.write(snapshot_packet(sim, args))
        future_worker = FutureTrailWorker() if args.future_horizon > 0.0 else None

        wall_start = time.perf_counter()              # 实时模式用的墙钟起点
        sim_start = float(sim.t)                       # 仿真起始时间
        lag_warning_count = 0
        future_every = effective_future_every(args, args.dt_out)
        next_future_t = float(sim.t) + future_every
        if future_worker is not None:
            if args._maneuver_flight is not None:
                future_worker.request(sim, args)
            else:
                packet = future_trails_payload(sim, args)
                if packet is not None:
                    sink.write_future(packet, args)

        def refresh_future_after_seek() -> None:
            nonlocal future_worker, future_every, next_future_t
            future_worker = refresh_future_worker(future_worker, args.future_horizon, FutureTrailWorker)
            future_every = effective_future_every(args, args.dt_out)
            next_future_t = float(sim.t)
            if future_worker is not None and future_worker.request(sim, args):
                next_future_t = float(sim.t) + future_every

        sampler = None
        sampler_revision = None
        try:
            # 以固定 cadence 推进仿真
            while float(sim.t) + 1.0e-12 < args.t_end:
                timing.activity.clear()
                timing_changed = drain_control_statuses()
                settings_changed, topology_changed, command_timing_changed, seek_changed = process_commands()
                timing_changed = timing_changed or command_timing_changed
                if timing_changed:
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = min(next_future_t, float(sim.t) + future_every)
                if seek_changed:
                    refresh_future_after_seek()
                if settings_changed or topology_changed:
                    future_worker = refresh_future_worker(future_worker, args.future_horizon, FutureTrailWorker)
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = float(sim.t)
                    if topology_changed:
                        status_stream.write_topology(create_packet(sim, args))
                        sink.write(snapshot_packet(sim, args))
                    if future_worker is not None and future_worker.request(sim, args):
                        next_future_t = float(sim.t) + future_every

                timing_snapshot = timing.snapshot()
                if timing_snapshot.paused:
                    if future_worker is not None and (ready := future_worker.pop_ready()) is not None:
                        sink.write_future(ready, args)
                    pacer.reset(float(sim.t), timing_snapshot)
                    maneuver_service.wait_paused()
                    continue

                flight = args._maneuver_flight
                dense_display = flight is not None and flight.native is not None
                emit_snapshot = not dense_display
                if dense_display:
                    from cde2.maneuvers.native import NativeSampler
                    trajectory_schedule.configure_output(float(sim.t), timing_snapshot)
                    target_t = trajectory_schedule.boundary(float(sim.t), timing_snapshot, args.t_end, realtime=args.realtime)
                    if sampler is None or sampler.flight is not flight or sampler_revision != args._metadata_revision:
                        sampler = NativeSampler(flight, [particle_name(i, p, args) for i, p in enumerate(sim.particles)])
                        sampler.meters = 1.0  # Stream coordinates remain in source units.
                        sampler_revision = args._metadata_revision

                    def emit(t, rows, authority, *, sample_kind, step_hash, event=None):
                        header = sample_header(maneuver_service, sampler, rows, t, authority,
                                               sample_kind, step_hash, event, args.position_scale)
                        header.update(energy_sample(sim, args))
                        if args.realtime:
                            pacer.wait(t, timing)
                        if getattr(sink, "kinematics", False) and event is None:
                            visible = rows if args.include_static_source else rows[1:]
                            sink.write_kinematics(visible, args.position_scale, args._metadata_revision, header)
                            return
                        packet = snapshot_packet(sim, args)
                        packet.update(header, type="snapshot", time=t)
                        for body in packet["bodies"]:
                            row = rows[body["source_index"]]
                            body["position"] = (row[:3]*args.position_scale).tolist()
                            body["linear_velocity"] = (row[3:]*args.position_scale).tolist()
                        sink.write(packet)

                    publish_trajectory(flight, target_t, trajectory_schedule, sampler, emit,
                                       single_window=args.realtime,
                                       on_window=jolt.accepted_window if jolt is not None else None)
                else:
                    if jolt is not None:
                        trajectory_schedule.configure_output(float(sim.t), timing_snapshot)
                        target_t = min(jolt.next_time, args.t_end)
                    else:
                        target_t = min(float(sim.t) + timing_snapshot.dt_out, args.t_end)
                    if flight is not None:
                        flight.advance(target_t)
                    else:
                        sim.integrate(target_t)
                    if jolt is not None:
                        jolt.endpoint(sim)
                        emit_snapshot = trajectory_schedule.display_due(float(sim.t)) or target_t == args.t_end
                status_stream.publish()
                if emit_snapshot:
                    write_current_snapshot(sim, args, sink)
                timing_changed = drain_control_statuses()
                settings_changed, topology_changed, command_timing_changed, seek_changed = process_commands()
                timing_changed = timing_changed or command_timing_changed
                if timing_changed:
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = min(next_future_t, float(sim.t) + future_every)
                if seek_changed:
                    refresh_future_after_seek()
                if settings_changed or topology_changed:
                    future_worker = refresh_future_worker(future_worker, args.future_horizon, FutureTrailWorker)
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = float(sim.t)
                    if topology_changed:
                        status_stream.write_topology(create_packet(sim, args))
                        sink.write(snapshot_packet(sim, args))
                    if future_worker is not None and future_worker.request(sim, args):
                        next_future_t = float(sim.t) + future_every
                if future_worker is not None:
                    packet = future_worker.pop_ready()
                    if packet is not None:
                        sink.write_future(packet, args)
                    if float(sim.t) + 1.0e-9 >= next_future_t:
                        if future_worker.request(sim, args):
                            next_future_t = float(sim.t) + future_every

                # 实时模式：根据 time_scale 计算应消耗的墙钟时间，必要时 sleep
                if args.realtime:
                    lag = pacer.wait(float(sim.t), timing)
                    if lag_warning_count < 5 and lag > 1.0:
                        print(
                            f"[rebound_to_jolt] realtime lag {lag:.2f}s; "
                            "integration/output is slower than requested time-scale",
                            file=sys.stderr,
                        )
                        lag_warning_count += 1
        finally:
            drain_control_statuses()
            if future_worker is not None:
                packet = future_worker.pop_ready(wait=True)
                if packet is not None:
                    sink.write_future(packet, args)
                future_worker.close()

        # 仿真结束标记
        if jolt is not None:
            jolt.finish(sim)
        sink.write({"type": "end", "schema": SCHEMA, "time": float(sim.t)})

# ---------------- 命令行参数解析 ----------------

def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """解析命令行参数，返回 argparse.Namespace 对象。"""
    parser = argparse.ArgumentParser(
        description="Stream REBOUND particles as kinematic body transforms for a Jolt receiver."
    )
    # --- 仿真输入 ---
    parser.add_argument("--input", help="可选的 REBOUND SimulationArchive/bin 输入文件。")
    parser.add_argument("--snapshot", type=int, default=-1, help="使用 --input 时指定快照索引。")
    parser.add_argument("--integrator", help="覆盖 REBOUND 积分器，如 ias15 或 whfast。")
    parser.add_argument("--dt", type=float, help="Fixed internal timestep for fixed-step integrators such as whfast.")
    # --- 时间控制 ---
    parser.add_argument("--t-end", type=float, default=20.0, help="仿真结束时间（REBOUND 时间单位）。")
    parser.add_argument("--dt-out", type=float, default=1.0 / 60.0, help="输出步长（仿真时间单位，默认约 60 FPS）。")
    # --- 空间缩放 ---
    parser.add_argument("--position-scale", type=float, default=1.0, help="REBOUND 坐标到 Jolt 米制坐标的缩放系数。")
    parser.add_argument("--radius-scale", type=float, default=1.0, help="粒子半径缩放系数。")
    parser.add_argument("--default-radius", type=float, default=0.02, help="当粒子 r<=0 时使用的默认球体半径。")
    # --- Jolt 刚体属性 ---
    parser.add_argument("--object-layer", default="MOVING", help="创建的 Jolt 刚体所属的碰撞层名称/ID。")
    parser.add_argument("--include-static-source", action="store_true", help="是否也流式输出粒子0（通常是中心质量）。")
    # --- 实时模式 ---
    parser.add_argument("--realtime", action="store_true", help="开启实时模式，通过 sleep 同步墙钟时间。")
    parser.add_argument("--time-scale", type=float, default=1.0, help="实时模式下，每秒墙钟时间对应的仿真时间。")
    parser.add_argument("--control-host", default="127.0.0.1", help="Runtime control listen host.")
    parser.add_argument("--control-port", type=int, default=0, help="Runtime control TCP port; 0 disables.")
    parser.add_argument("--jolt-port", type=int, default=0, help="Send live physical states to this loopback Jolt port (0 disables).")
    parser.add_argument("--jolt-dt", type=float, default=0.1, help="Collision sampling interval in simulation time.")
    parser.add_argument("--epoch-utcgregorian", default="", help="Optional stream epoch override in UTCGregorian or UTC text.")
    parser.add_argument("--future-horizon", type=float, default=0.0, help="Future trail horizon in simulation seconds; 0 disables.")
    parser.add_argument("--future-samples", type=int, default=128, help="Samples per future trail packet.")
    parser.add_argument("--future-every", type=float, default=60.0, help="Future trail recompute interval in simulation seconds.")
    parser.add_argument("--future-max-points", type=int, default=6000, help="Maximum total points per future trail packet; 0 disables capping.")
    parser.add_argument("--future-priority-indices", default="", help="Comma-separated source indices that should keep requested future sample density before background bodies.")
    parser.add_argument("--future-workers", type=int, default=1, help="Accepted for launcher parity; native REBOUND future prediction uses one simulation copy.")
    parser.add_argument("--future-wire-format", choices=("auto", "json", "binary"), default="json", help="Wire format for future_trails on TCP.")
    parser.add_argument("--tcp-delivery", choices=("reliable", "display"), default="reliable", help="Display permits bounded telemetry coalescing and reconnect; reliable never drops physical samples.")
    parser.add_argument("--future-backend", choices=("native",), default="native")
    parser.add_argument("--input-units", choices=("auto", "cm", "m", "km"), default="auto", help="Physical source units; metadata wins and conflicts are rejected.")
    # --- 输出模式 ---
    parser.add_argument("--mode", choices=("stdout", "file", "tcp", "udp"), default="stdout",
                        help="输出模式：stdout（默认）、file、tcp、udp。")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="--mode file 时的输出路径。")
    parser.add_argument("--host", default="127.0.0.1", help="--mode tcp/udp 时的目标主机。")
    parser.add_argument("--port", type=int, default=7777, help="--mode tcp/udp 时的目标端口。")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    run(parse_args(argv))
    return 0

# ---------------- 入口点 ----------------

if __name__ == "__main__":
    raise SystemExit(main())
