#!/usr/bin/env python3
"""
碰撞测试脚本：随机生成初始条件，运行 REBOUND 碰撞仿真，
同时记录 REBOUND 原生数据和 Jolt JSONL 流格式数据。

输出两个文件：
  - *_rebound.jsonl : REBOUND 原生仿真记录（含碰撞事件）
  - *_jolt.jsonl    : Jolt kinematic 格式流
                      （与 cde2.streams.rebound 使用相同的 JSONL 状态语义）

用法:
  python tools/scenarios/collision.py --scenario two_groups --n 10 --t-end 10.0 --dt-out 0.2 --seed 42
"""

from __future__ import annotations

import argparse
import ctypes
import json
import random
import struct
import sys
from pathlib import Path
from typing import Any, Callable

from cde2.runtime.paths import runtime_paths


PATHS = runtime_paths()
ROOT = PATHS.app_root
LOCAL_REBOUND = ROOT / "third_party" / "rebound"
DEFAULT_OUTPUT_PREFIX = PATHS.temp_root / "scenarios" / "collision"
rebound = None

SCHEMA = "rebound.jolt.kinematic.v1"

# 二进制协议常量 (rebound.jolt.kinematic.binary.v1)
MAGIC_CREATE_BODIES = 0x4A4F4C42
MAGIC_SNAPSHOT      = 0x4A4F4C53
MAGIC_END           = 0x4A4F4C45
FMT_CREATE_HDR   = "<II"
FMT_BODY_ENTRY   = "<Hff"
FMT_SNAPSHOT_HDR = "<IdI"
FMT_PARTICLE     = "<Iffffff"
FMT_END          = "<Id"

# 全局碰撞日志
_collision_log: list[dict] = []


def load_rebound_module() -> Any:
    global rebound
    if rebound is not None:
        return rebound
    try:
        import rebound as rebound_module
    except Exception:
        if LOCAL_REBOUND.exists():
            sys.path.insert(0, str(LOCAL_REBOUND))
            import rebound as rebound_module
        else:
            raise SystemExit("REBOUND not installed and local tree not found.")
    rebound = rebound_module
    return rebound_module


def particle_name(index: int, particle: Any) -> str:
    try:
        hash_value = int(particle.hash.value)
    except AttributeError:
        hash_value = int(particle.hash)
    return f"rebound_{index}_{hash_value}"


def particle_radius(particle: Any, fallback: float) -> float:
    r = float(getattr(particle, "r", 0.0))
    return r if r > 0.0 else fallback

# ---------------- 碰撞回调 ----------------
#
# REBOUND 的碰撞解决方案通过回调函数实现。
# 我们在回调中记录碰撞事件，然后返回默认行为。

def make_collision_callback(resolve_behavior: int) -> Callable:
    """
    创建碰撞回调函数。
    回调签名: callback(sim_ptr, collision_struct) -> int
      - sim_ptr: ctypes 指向 Simulation 的指针
      - collision_struct: REBOUND 的 CollisionS 值类型（p1, p2, ri, gb）
        不是 ctypes 指针，直接 .p1 / .p2 / .ri 访问
    返回值含义: 0=硬球弹跳, 1=合并, 3=移除两方, 4=移除大质量方, 5=移除小质量方
    """

    def collision_callback(sim_ptr: Any, c: Any) -> int:
        event = {
            "p1": int(c.p1),
            "p2": int(c.p2),
        }
        _collision_log.append(event)
        return resolve_behavior

    return collision_callback

# ---------------- 随机场景生成 ----------------

def generate_crossing_scenario(rb, n: int, seed: int, box_radius: float) -> Any:
    """
    crossing 场景：N个带质量的粒子随机分布在以原点为中心的体积内，带随机速度。
    使用 box 边界将粒子约束在内部，碰撞方案为 hardsphere。
    G=0 时纯碰撞; G>0 时引力+碰撞。
    """
    rng = random.Random(seed)
    sim = rb.Simulation()
    sim.G = 0.0
    sim.integrator = "leapfrog"
    sim.dt = 0.005
    sim.configure_box(3 * box_radius)

    for i in range(n):
        x = rng.uniform(-box_radius, box_radius)
        y = rng.uniform(-box_radius, box_radius)
        z = rng.uniform(-box_radius * 0.3, box_radius * 0.3)
        vx = rng.uniform(-2.0, 2.0)
        vy = rng.uniform(-2.0, 2.0)
        vz = rng.uniform(-0.5, 0.5)
        m = rng.uniform(0.5, 2.0)
        r = rng.uniform(0.15, 0.4)
        sim.add(m=m, x=x, y=y, z=z, vx=vx, vy=vy, vz=vz, r=r)

    sim.collision = "direct"
    sim.collision_resolve = make_collision_callback(0)
    sim.move_to_com()
    return sim


def generate_two_groups_scenario(rb, n: int, seed: int, separation: float) -> Any:
    """
    two_groups 场景：两群粒子从左右两侧相向飞行，必然产生碰撞。
    每群粒子在 y,z 方向有小扰动，x 方向指向对方。
    无引力，纯碰撞测试。
    """
    rng = random.Random(seed)
    sim = rb.Simulation()
    sim.G = 0.0
    sim.integrator = "leapfrog"
    sim.dt = 0.005

    half = n // 2
    # 左群：x 接近 -separation，速度向右（正 vx）
    for i in range(half):
        x = -separation + rng.uniform(-0.3, 0.3)
        y = rng.uniform(-1.0, 1.0)
        z = rng.uniform(-0.5, 0.5)
        vx = rng.uniform(0.8, 2.5)
        vy = rng.uniform(-0.3, 0.3)
        vz = rng.uniform(-0.2, 0.2)
        m = rng.uniform(0.3, 1.0)
        r = rng.uniform(0.15, 0.4)
        sim.add(m=m, x=x, y=y, z=z, vx=vx, vy=vy, vz=vz, r=r)

    # 右群：x 接近 +separation，速度向左（负 vx）
    for i in range(n - half):
        x = separation + rng.uniform(-0.3, 0.3)
        y = rng.uniform(-1.0, 1.0)
        z = rng.uniform(-0.5, 0.5)
        vx = rng.uniform(-2.5, -0.8)
        vy = rng.uniform(-0.3, 0.3)
        vz = rng.uniform(-0.2, 0.2)
        m = rng.uniform(0.3, 1.0)
        r = rng.uniform(0.15, 0.4)
        sim.add(m=m, x=x, y=y, z=z, vx=vx, vy=vy, vz=vz, r=r)

    sim.collision = "direct"
    sim.collision_resolve = make_collision_callback(0)
    sim.move_to_com()
    return sim


def generate_scenario(rb, args: argparse.Namespace) -> Any:
    if args.scenario == "crossing":
        return generate_crossing_scenario(rb, args.n, args.seed, args.box_radius)
    elif args.scenario == "two_groups":
        return generate_two_groups_scenario(rb, args.n, args.seed, args.separation)
    else:
        raise ValueError(f"Unknown scenario: {args.scenario}")

# ---------------- 输出记录器 ----------------

class DualRecorder:
    def __init__(self, output_prefix: str, binary: bool = False):
        self.reb_path = Path(f"{output_prefix}_rebound.jsonl")
        self.jolt_path = Path(f"{output_prefix}_jolt.jsonl")
        self.reb_path.parent.mkdir(parents=True, exist_ok=True)
        self.jolt_path.parent.mkdir(parents=True, exist_ok=True)
        self._reb_file = self.reb_path.open("w", encoding="utf-8", newline="\n")
        self._jolt_file = self.jolt_path.open("w", encoding="utf-8", newline="\n")
        self.binary = binary
        if binary:
            self._jolt_bin_path = Path(f"{output_prefix}_jolt.bin")
            self._jolt_bin_path.parent.mkdir(parents=True, exist_ok=True)
            self._jolt_bin_file = self._jolt_bin_path.open("wb")

    def write_rebound(self, record: dict[str, Any]) -> None:
        self._reb_file.write(json.dumps(record, separators=(",", ":")) + "\n")
        self._reb_file.flush()

    def write_jolt(self, packet: dict[str, Any]) -> None:
        self._jolt_file.write(json.dumps(packet, separators=(",", ":")) + "\n")
        self._jolt_file.flush()

    def write_jolt_binary(self, data: bytes) -> None:
        if self.binary:
            self._jolt_bin_file.write(data)
            self._jolt_bin_file.flush()

    def close(self) -> None:
        self._reb_file.close()
        self._jolt_file.close()
        if self.binary:
            self._jolt_bin_file.close()


def build_rebound_record(sim: Any) -> dict[str, Any]:
    """构建 REBOUND 原生帧记录。不包含碰撞事件（碰撞通过回调已记录到全局日志）。"""
    particles = []
    for i, p in enumerate(sim.particles):
        particles.append({
            "index": i,
            "body_id": particle_name(i, p),
            "x": float(p.x), "y": float(p.y), "z": float(p.z),
            "vx": float(p.vx), "vy": float(p.vy), "vz": float(p.vz),
            "mass": float(p.m),
            "radius": particle_radius(p, 0.01),
        })
    return {
        "type": "rebound_frame",
        "time": float(sim.t),
        "n_particles": len(sim.particles),
        "particles": particles,
    }


def build_jolt_create_packet(sim: Any, args: argparse.Namespace) -> dict[str, Any]:
    bodies = []
    for i, p in enumerate(sim.particles):
        radius = particle_radius(p, args.default_radius) * args.radius_scale
        bodies.append({
            "body_id": particle_name(i, p),
            "source_index": i,
            "motion_type": "kinematic",
            "object_layer": args.object_layer,
            "shape": {"type": "sphere", "radius": radius},
            "mass": float(p.m),
            "user_data": i,
        })
    return {"type": "create_bodies", "schema": SCHEMA, "bodies": bodies}


def build_jolt_snapshot_packet(sim: Any, args: argparse.Namespace) -> dict[str, Any]:
    scale = args.position_scale
    bodies = []
    for i, p in enumerate(sim.particles):
        bodies.append({
            "body_id": particle_name(i, p),
            "source_index": i,
            "position": [float(p.x) * scale, float(p.y) * scale, float(p.z) * scale],
            "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
            "linear_velocity": [float(p.vx) * scale, float(p.vy) * scale, float(p.vz) * scale],
            "angular_velocity": [0.0, 0.0, 0.0],
            "mass": float(p.m),
        })
    return {"type": "snapshot", "schema": SCHEMA, "time": float(sim.t), "bodies": bodies}


def build_jolt_create_binary(sim: Any, args: argparse.Namespace) -> bytes:
    particles = list(sim.particles)
    header = struct.pack(FMT_CREATE_HDR, MAGIC_CREATE_BODIES, len(particles))
    entries: list[bytes] = []
    for i, p in enumerate(particles):
        name = particle_name(i, p).encode("utf-8")
        radius = particle_radius(p, args.default_radius) * args.radius_scale
        mass = float(p.m)
        entries.append(struct.pack(FMT_BODY_ENTRY, len(name), radius, mass) + name)
    return header + b"".join(entries)


def build_jolt_snapshot_binary(sim: Any, args: argparse.Namespace) -> bytes:
    scale = args.position_scale
    particles = list(sim.particles)
    header = struct.pack(FMT_SNAPSHOT_HDR, MAGIC_SNAPSHOT, float(sim.t), len(particles))
    body_data: list[bytes] = []
    for i, p in enumerate(particles):
        body_data.append(struct.pack(FMT_PARTICLE,
            i,
            float(p.x) * scale, float(p.y) * scale, float(p.z) * scale,
            float(p.vx) * scale, float(p.vy) * scale, float(p.vz) * scale,
        ))
    return header + b"".join(body_data)


def build_jolt_end_binary(sim: Any) -> bytes:
    return struct.pack(FMT_END, MAGIC_END, float(sim.t))


def stream_times(t_start: float, t_end: float, dt_out: float):
    n_steps = int((t_end - t_start) / dt_out)
    for i in range(1, n_steps + 1):
        yield t_start + i * dt_out

# ---------------- 主循环 ----------------

def run(args: argparse.Namespace) -> None:
    global _collision_log
    _collision_log = []

    rb = load_rebound_module()

    sim = generate_scenario(rb, args)
    print(f"Scenario: {args.scenario}, particles: {len(sim.particles)}, seed: {args.seed}")
    print(f"Simulation: t=0 → t={args.t_end}, dt_out={args.dt_out}")
    print(f"Integrator: {sim.integrator}, G={sim.G}, collision={sim.collision}")
    print()

    recorder = DualRecorder(args.output_prefix, binary=args.binary)

    # 先发送 Jolt create_bodies 包
    recorder.write_jolt(build_jolt_create_packet(sim, args))
    if args.binary:
        recorder.write_jolt_binary(build_jolt_create_binary(sim, args))

    # 初始状态
    recorder.write_rebound(build_rebound_record(sim))
    recorder.write_jolt(build_jolt_snapshot_packet(sim, args))
    if args.binary:
        recorder.write_jolt_binary(build_jolt_snapshot_binary(sim, args))

    for target_t in stream_times(float(sim.t), args.t_end, args.dt_out):
        sim.integrate(target_t)
        recorder.write_rebound(build_rebound_record(sim))
        recorder.write_jolt(build_jolt_snapshot_packet(sim, args))
        if args.binary:
            recorder.write_jolt_binary(build_jolt_snapshot_binary(sim, args))

    recorder.write_jolt({"type": "end", "schema": SCHEMA, "time": float(sim.t)})
    if args.binary:
        recorder.write_jolt_binary(build_jolt_end_binary(sim))
    recorder.close()

    n_steps = int(args.t_end / args.dt_out) + 1
    print(f"Done: {n_steps} timesteps, {len(_collision_log)} collisions detected")
    print(f"REBOUND data → {recorder.reb_path}")
    print(f"Jolt stream → {recorder.jolt_path}")
    if args.binary:
        print(f"Jolt binary → {recorder._jolt_bin_path}")

    # 输出碰撞摘要
    if _collision_log:
        print(f"\nCollision log ({len(_collision_log)} events):")
        for ev in _collision_log[:10]:
            print(f"  p{ev['p1']} <-> p{ev['p2']}")
        if len(_collision_log) > 10:
            print(f"  ... and {len(_collision_log) - 10} more")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Collision test: generate random ICs, run REBOUND, output both REBOUND and Jolt data."
    )
    parser.add_argument("--scenario", choices=("crossing", "two_groups"), default="two_groups",
                        help="Scenario: crossing (random in box) | two_groups (two groups fly toward each other)")
    parser.add_argument("--n", type=int, default=10,
                        help="Number of particles (default 10)")
    parser.add_argument("--seed", type=int, default=42,
                        help="Random seed (default 42)")
    parser.add_argument("--t-end", type=float, default=10.0,
                        help="Simulation end time (default 10.0)")
    parser.add_argument("--dt-out", type=float, default=0.2,
                        help="Output timestep (default 0.2)")
    parser.add_argument("--box-radius", type=float, default=3.0,
                        help="crossing scenario: random distribution radius (default 3.0)")
    parser.add_argument("--separation", type=float, default=5.0,
                        help="two_groups scenario: initial separation distance (default 5.0)")
    parser.add_argument("--position-scale", type=float, default=1.0,
                        help="Jolt position scale factor (default 1.0)")
    parser.add_argument("--radius-scale", type=float, default=1.0,
                        help="Jolt radius scale factor (default 1.0)")
    parser.add_argument("--default-radius", type=float, default=0.02,
                        help="Jolt default sphere radius (default 0.02)")
    parser.add_argument("--object-layer", default="MOVING",
                        help="Jolt collision layer name (default MOVING)")
    parser.add_argument("--output-prefix", default=str(DEFAULT_OUTPUT_PREFIX),
                        help=f"Output file prefix (default {DEFAULT_OUTPUT_PREFIX})")
    parser.add_argument("--binary", action="store_true",
                        help="Also output Jolt binary stream (*_jolt.bin)")
    return parser.parse_args()


if __name__ == "__main__":
    run(parse_args())
