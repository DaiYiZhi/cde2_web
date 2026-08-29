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
import queue
import socket
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Iterable, Sequence

from cde2.gmat_bridge.client import BridgeClientError
from cde2.gmat_bridge.future import DEFAULT_GMAT_DIR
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


class TCPSink(Sink):
    """TCP 输出 Sink。建立 TCP 连接到远程接收端，以流方式发送 JSONL。"""

    def __init__(self, host: str, port: int):
        self._socket = socket.create_connection((host, port))
        self._commands: queue.Queue[dict[str, Any]] = queue.Queue()
        self._closed = False
        self._reader = threading.Thread(target=self._read_commands, daemon=True)
        self._reader.start()

    def write(self, packet: dict[str, Any]) -> None:
        # JSONL 格式：每行一个 JSON + 换行符
        payload = json.dumps(packet, separators=(",", ":")).encode("utf-8") + b"\n"
        self._socket.sendall(payload)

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
        return TCPSink(args.host, args.port)
    if args.mode == "udp":
        return UDPSink(args.host, args.port)
    raise ValueError(f"Unknown sink mode: {args.mode}")

# ---------------- 粒子工具函数 ----------------

def load_input_metadata_packet(input_path: str | None) -> dict[str, Any]:
    if not input_path:
        return {}
    metadata_path = Path(input_path).with_suffix(Path(input_path).suffix + ".json")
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


def body_visual(args: argparse.Namespace, index: int, radius: float) -> dict[str, Any]:
    return normalize_visual(body_metadata(args, index).get("visual"), radius)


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


def build_default_simulation() -> Any:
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
    return sim


def load_simulation(path: Path, snapshot: int) -> Any:
    """从 REBOUND SimulationArchive 或二进制文件加载仿真。"""
    rebound_module = load_rebound_module()
    return rebound_module.Simulation(str(path), snapshot=snapshot)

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
        "schema": SCHEMA,
        "time": float(sim.t),                        # 当前仿真时间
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


def _normalize_id(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "_")


def _input_unit_to_km(args: argparse.Namespace) -> float | None:
    unit = str(getattr(args, "future_gmat_units", "auto") or "auto").lower()
    if unit == "auto":
        units = getattr(args, "_input_metadata_units", {}) or {}
        unit = str(units.get("position", "")).lower()
    return {
        "km": 1.0,
        "kilometer": 1.0,
        "kilometers": 1.0,
        "m": 1.0e-3,
        "meter": 1.0e-3,
        "meters": 1.0e-3,
        "cm": 1.0e-5,
        "centimeter": 1.0e-5,
        "centimeters": 1.0e-5,
    }.get(unit)


def _metadata_group(args: argparse.Namespace, index: int) -> str:
    tags = body_metadata(args, index).get("tags", {})
    if isinstance(tags, dict):
        return str(tags.get("group", "")).lower()
    return ""


def _gmat_group_allowed(args: argparse.Namespace, index: int) -> bool:
    configured = str(getattr(args, "future_gmat_groups", "ship,probe,debris") or "").strip().lower()
    if configured in ("*", "all"):
        return True
    allowed = {part.strip() for part in configured.replace(";", ",").split(",") if part.strip()}
    group = _metadata_group(args, index)
    return bool(group and group in allowed)


def _find_gmat_central_index(sim: Any, args: argparse.Namespace) -> int | None:
    explicit = int(getattr(args, "future_gmat_central_index", -1))
    if 0 <= explicit < len(sim.particles):
        return explicit
    wanted = _normalize_id(getattr(args, "future_gmat_central_body", "earth"))
    aliases = {
        "moon": {"moon", "luna"},
        "luna": {"moon", "luna"},
        "earth": {"earth", "terra"},
        "sun": {"sun", "solar", "sol"},
    }.get(wanted, {wanted})
    for i, p in enumerate(sim.particles):
        names = {
            _normalize_id(particle_name(i, p, args)),
            _normalize_id(body_metadata(args, i).get("display_name")),
            _normalize_id(body_metadata(args, i).get("body_id")),
        }
        if names & aliases:
            return i
    return None


def _gmat_future_initial_states(sim: Any, args: argparse.Namespace, central_index: int, unit_to_km: float) -> list[Any]:
    from cde2.gmat_bridge.future import GmatInitialState

    center = sim.particles[central_index]
    states = []
    for i, p in enumerate(sim.particles):
        if i == central_index:
            continue
        if not args.include_static_source and i == 0:
            continue
        if not _gmat_group_allowed(args, i):
            continue
        mass = float(getattr(p, "m", 0.0))
        if mass <= 0.0:
            mass = 1000.0
        states.append(
            GmatInitialState(
                source_index=i,
                body_id=particle_name(i, p, args),
                x_km=(float(p.x) - float(center.x)) * unit_to_km,
                y_km=(float(p.y) - float(center.y)) * unit_to_km,
                z_km=(float(p.z) - float(center.z)) * unit_to_km,
                vx_km_s=(float(p.vx) - float(center.vx)) * unit_to_km,
                vy_km_s=(float(p.vy) - float(center.vy)) * unit_to_km,
                vz_km_s=(float(p.vz) - float(center.vz)) * unit_to_km,
                mass_kg=mass,
            )
        )
    return states


def gmat_future_trails_packet(sim: Any, args: argparse.Namespace, copy_sim: bool = True) -> dict[str, Any] | None:
    horizon = max(0.0, float(args.future_horizon or 0.0))
    if horizon <= 0.0:
        return None

    unit_to_km = _input_unit_to_km(args)
    if unit_to_km is None or unit_to_km <= 0.0:
        raise RuntimeError("GMAT future backend requires physical input units: cm, m, or km")

    central_index = _find_gmat_central_index(sim, args)
    if central_index is None:
        raise RuntimeError(f"GMAT future backend could not find central body {args.future_gmat_central_body!r}")

    body_count = len(sim.particles) - (0 if args.include_static_source else 1)
    samples = capped_future_samples(args.future_samples, body_count, getattr(args, "future_max_points", 6000))
    dt = horizon / (samples - 1)
    t0 = float(sim.t)

    initial_states = _gmat_future_initial_states(sim, args, central_index, unit_to_km)
    if not initial_states:
        raise RuntimeError("GMAT future backend found no eligible dynamic bodies")

    gmat_epoch = utcgregorian_at(getattr(args, "_time_basis", None), t0) or str(
        getattr(args, "future_gmat_epoch", "") or ""
    ).strip()
    if not gmat_epoch:
        raise RuntimeError(
            "GMAT bridge future prediction requires stream time_basis or --future-gmat-epoch"
        )

    relative_points = bridge_client_from_args(args).predict_point_mass_relative(
        initial_states,
        horizon,
        samples,
        central_body=getattr(args, "future_gmat_central_body", "Earth"),
        coordinate_system=getattr(args, "future_gmat_coordinate_system", ""),
        epoch=gmat_epoch,
        initial_step=max(1.0e-6, min(abs(dt), 3600.0)),
        accuracy=getattr(args, "future_gmat_accuracy", 1.0e-10),
    )

    center_sim = sim.copy() if copy_sim else sim.copy()
    trails = [
        {
            "body_id": state.body_id,
            "idx": state.source_index,
            "source_index": state.source_index,
            "kind": "gmat",
            "points": [],
        }
        for state in initial_states
    ]
    trail_by_index = {trail["source_index"]: trail for trail in trails}
    scale = args.position_scale
    unit_from_km = 1.0 / unit_to_km

    for step in range(samples):
        target_t = t0 + step * dt
        if step > 0:
            center_sim.integrate(target_t)
        center = center_sim.particles[central_index]
        for state in initial_states:
            rel = relative_points[state.source_index][step]
            trail_by_index[state.source_index]["points"].append(
                [
                    target_t,
                    (float(center.x) + rel[0] * unit_from_km) * scale,
                    (float(center.y) + rel[1] * unit_from_km) * scale,
                    (float(center.z) + rel[2] * unit_from_km) * scale,
                ]
            )

    return {
        "type": "future_trails",
        "schema": SCHEMA,
        "source": "gmat",
        "time": t0,
        "t0": t0,
        "horizon": horizon,
        "dt": dt,
        "trails": trails,
    }


def future_trails_packet(sim: Any, args: argparse.Namespace, copy_sim: bool = True) -> dict[str, Any] | None:
    backend = str(getattr(args, "future_backend", "native") or "native").lower()
    if backend in ("gmat", "auto"):
        suppressed = getattr(args, "_gmat_future_suppressed", None)
        if suppressed is None:
            try:
                result = gmat_future_trails_packet(sim, args, copy_sim=copy_sim)
                setattr(args, "_gmat_future_degraded", None)
                return result
            except Exception as exc:
                if isinstance(exc, BridgeClientError):
                    setattr(
                        args,
                        "_gmat_future_degraded",
                        {
                            "code": exc.code,
                            "status": exc.status,
                            "retryable": exc.retryable,
                            "message": exc.message,
                        },
                    )
                    if exc.status in (401, 409):
                        setattr(args, "_gmat_future_suppressed", exc.code)
                if backend == "gmat":
                    print(f"[rebound_to_jolt] GMAT future backend unavailable: {exc}", file=sys.stderr)
                if backend == "gmat" and getattr(args, "gmat_future_fallback", "native") != "native":
                    return None
        elif backend == "gmat" and getattr(args, "gmat_future_fallback", "native") != "native":
            return None
    return native_future_trails_packet(sim, args, copy_sim=copy_sim)


def future_trails_payload(sim: Any, args: argparse.Namespace, copy_sim: bool = True) -> dict[str, Any] | bytes | None:
    if should_write_binary_future(getattr(args, "mode", "stdout"), getattr(args, "future_wire_format", "auto")):
        backend = str(getattr(args, "future_backend", "native") or "native").lower()
        if backend == "native":
            return native_future_trails_binary_packet(sim, args, copy_sim=copy_sim)
    return future_trails_packet(sim, args, copy_sim=copy_sim)


class FutureTrailWorker:
    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="future-trails")
        self._pending: Future[dict[str, Any] | bytes | None] | None = None

    def request(self, sim: Any, args: argparse.Namespace) -> bool:
        if self._pending is not None and not self._pending.done():
            return False
        sim_copy = sim.copy()
        self._pending = self._executor.submit(future_trails_payload, sim_copy, args, False)
        return True

    def pop_ready(self, wait: bool = False) -> dict[str, Any] | None:
        if self._pending is None:
            return None
        if not wait and not self._pending.done():
            return None
        try:
            return self._pending.result()
        finally:
            self._pending = None

    def close(self) -> None:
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
    for i, p in enumerate(sim.particles):
        meta = body_metadata(args, i)
        candidates = {
            _normalize_id(particle_name(i, p, args)),
            _normalize_id(meta.get("body_id")),
            _normalize_id(meta.get("display_name")),
        }
        if wanted in candidates:
            return i
    return -1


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


def apply_set_visual_command(sim: Any, args: argparse.Namespace, command: dict[str, Any]) -> bool:
    if command.get("type") != "command" or command.get("command") != "set_visual":
        return False
    index = resolve_command_body_idx(sim, args, command)
    if not (0 <= index < len(sim.particles)):
        print(
            f"[rebound_to_jolt] rejected set_visual for {command.get('body_id')!r}/{command.get('idx')!r}: body not found",
            file=sys.stderr,
        )
        return False
    radius = (metadata_radius(args, index) or particle_radius(sim.particles[index], args.default_radius)) * args.radius_scale
    meta = ensure_metadata_slot(args, index)
    meta["visual"] = normalize_visual(command.get("visual"), radius)
    print(f"[rebound_to_jolt] updated visual for {particle_name(index, sim.particles[index], args)!r}", file=sys.stderr)
    return True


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
        sim = load_simulation(Path(args.input), args.snapshot)
    else:
        sim = build_default_simulation()
    if args.integrator:
        sim.integrator = args.integrator              # 覆盖默认积分器
    if args.dt is not None:
        sim.dt = args.dt

    timing = RuntimeTimingState(time_scale=args.time_scale, dt_out=args.dt_out)
    timing_snapshot = timing.snapshot()
    args.time_scale = timing_snapshot.time_scale
    args.dt_out = timing_snapshot.dt_out
    control_server = RuntimeControlServer(args.control_host, args.control_port, timing, name="rebound_to_jolt")
    control_server.start()
    pacer = RealtimePacer()
    pacer.reset(float(sim.t), timing_snapshot)

    with make_sink(args) as sink:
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
                sim.integrate(seek.target_time)
            timing_snapshot = timing.set_paused(True) if seek.pause_after else timing.snapshot()
            packet = runtime_seek_packet(
                ok=True,
                previous_time=seek.previous_time,
                target_time=float(sim.t),
                delta_seconds=float(sim.t) - seek.previous_time,
                paused=timing_snapshot.paused,
            )
            sink.write(snapshot_packet(sim, args))
            sink.write(packet)
            pacer.reset(float(sim.t), timing_snapshot)
            return packet, True

        def process_commands() -> tuple[bool, bool, bool, bool, bool]:
            settings_changed = False
            topology_changed = False
            visual_changed = False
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
                    elif apply_set_visual_command(sim, args, command):
                        visual_changed = True
                if responder is not None:
                    if response is None:
                        response = runtime_seek_packet(ok=False, error="unsupported runtime command")
                    responder.respond(response)
            return settings_changed, topology_changed, visual_changed, timing_changed, seek_changed

        apply_timing_status(timing_snapshot.packet(ok=True))
        # 初始握手：先声明刚体属性，再发送初始状态
        sink.write(create_packet(sim, args))
        sink.write(create_packet(sim, args))
        sink.write(snapshot_packet(sim, args))
        future_worker = FutureTrailWorker() if args.future_horizon > 0.0 else None

        wall_start = time.perf_counter()              # 实时模式用的墙钟起点
        sim_start = float(sim.t)                       # 仿真起始时间
        lag_warning_count = 0
        future_every = effective_future_every(args, args.dt_out)
        next_future_t = float(sim.t) + future_every
        if future_worker is not None:
            packet = future_trails_payload(sim, args)
            if packet is not None:
                sink.write_future(packet, args)

        def refresh_future_after_seek() -> None:
            nonlocal future_worker, future_every, next_future_t
            if future_worker is not None:
                future_worker.close()
            future_worker = FutureTrailWorker() if args.future_horizon > 0.0 else None
            future_every = effective_future_every(args, args.dt_out)
            next_future_t = float(sim.t)
            if future_worker is not None and future_worker.request(sim, args):
                next_future_t = float(sim.t) + future_every

        try:
            # 以固定 cadence 推进仿真
            while float(sim.t) + 1.0e-12 < args.t_end:
                timing_changed = drain_control_statuses()
                settings_changed, topology_changed, visual_changed, command_timing_changed, seek_changed = process_commands()
                timing_changed = timing_changed or command_timing_changed
                if timing_changed:
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = min(next_future_t, float(sim.t) + future_every)
                if seek_changed:
                    refresh_future_after_seek()
                if settings_changed or topology_changed:
                    if future_worker is not None:
                        future_worker.close()
                    future_worker = FutureTrailWorker() if args.future_horizon > 0.0 else None
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = float(sim.t)
                    if topology_changed:
                        sink.write(create_packet(sim, args))
                        sink.write(snapshot_packet(sim, args))
                    if future_worker is not None and future_worker.request(sim, args):
                        next_future_t = float(sim.t) + future_every
                if visual_changed and not topology_changed:
                    sink.write(snapshot_packet(sim, args))

                timing_snapshot = timing.snapshot()
                if timing_snapshot.paused:
                    pacer.reset(float(sim.t), timing_snapshot)
                    time.sleep(0.05)
                    continue

                target_t = min(float(sim.t) + timing_snapshot.dt_out, args.t_end)
                sim.integrate(target_t)                   # REBOUND 积分到目标时间
                sink.write(snapshot_packet(sim, args))    # 输出该时间步状态
                timing_changed = drain_control_statuses()
                settings_changed, topology_changed, visual_changed, command_timing_changed, seek_changed = process_commands()
                timing_changed = timing_changed or command_timing_changed
                if timing_changed:
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = min(next_future_t, float(sim.t) + future_every)
                if seek_changed:
                    refresh_future_after_seek()
                if settings_changed or topology_changed:
                    if future_worker is not None:
                        future_worker.close()
                    future_worker = FutureTrailWorker() if args.future_horizon > 0.0 else None
                    future_every = effective_future_every(args, args.dt_out)
                    next_future_t = float(sim.t)
                    if topology_changed:
                        sink.write(create_packet(sim, args))
                        sink.write(snapshot_packet(sim, args))
                    if future_worker is not None and future_worker.request(sim, args):
                        next_future_t = float(sim.t) + future_every
                if visual_changed and not topology_changed:
                    sink.write(snapshot_packet(sim, args))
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
            control_server.close()

        # 仿真结束标记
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
    parser.add_argument("--epoch-utcgregorian", default="", help="Optional stream epoch override in GMAT UTCGregorian or UTC text.")
    parser.add_argument("--future-horizon", type=float, default=0.0, help="Future trail horizon in simulation seconds; 0 disables.")
    parser.add_argument("--future-samples", type=int, default=128, help="Samples per future trail packet.")
    parser.add_argument("--future-every", type=float, default=60.0, help="Future trail recompute interval in simulation seconds.")
    parser.add_argument("--future-max-points", type=int, default=6000, help="Maximum total points per future trail packet; 0 disables capping.")
    parser.add_argument("--future-priority-indices", default="", help="Comma-separated source indices that should keep requested future sample density before background bodies.")
    parser.add_argument("--future-workers", type=int, default=1, help="Accepted for launcher parity; native REBOUND future prediction uses one simulation copy.")
    parser.add_argument("--future-wire-format", choices=("auto", "json", "binary"), default="json", help="Wire format for future_trails on TCP.")
    parser.add_argument("--future-backend", choices=("native", "gmat", "auto"), default="native", help="Future trail backend for REBOUND streams.")
    parser.add_argument("--future-gmat-dir", default=str(DEFAULT_GMAT_DIR), help=argparse.SUPPRESS)
    parser.add_argument("--future-gmat-central-body", default="Earth", help="GMAT central body for dynamic future prediction.")
    parser.add_argument("--future-gmat-central-index", type=int, default=-1, help="REBOUND particle index of the GMAT central body; -1 auto-detects by name.")
    parser.add_argument("--future-gmat-coordinate-system", default="", help="GMAT coordinate system for initial relative states; default follows central body.")
    parser.add_argument("--future-gmat-epoch", default="", help="Explicit GMAT UTCGregorian epoch when stream time_basis is unavailable.")
    parser.add_argument("--future-gmat-units", choices=("auto", "cm", "m", "km"), default="auto", help="REBOUND position/velocity units for GMAT conversion.")
    parser.add_argument("--future-gmat-groups", default="ship,probe,debris", help="Comma-separated body groups predicted by GMAT, or 'all'.")
    parser.add_argument("--future-gmat-accuracy", type=float, default=1.0e-10, help="GMAT PrinceDormand78 accuracy.")
    add_gmat_bridge_arguments(parser)
    parser.add_argument(
        "--no-future-gmat-fallback",
        dest="gmat_future_fallback",
        action="store_const",
        const="disabled",
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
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
