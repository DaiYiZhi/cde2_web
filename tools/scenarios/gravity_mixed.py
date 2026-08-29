#!/usr/bin/env python3
"""
混合物理场景测试：引力多体 + 限制性多体问题（CR3BP）。

场景构成:
  组 A — 有引力影响的物体（N体）:
    中心恒星 + 行星系。恒星质量大，行星有引力交互，轨道力学主导运动。

  组 B — 限制性多体问题（Circular Restricted 3-Body Problem, CR3BP）:
    两个主天体（如地月系统）做圆轨道运动，多个测试粒子在它们的联合引力场中运动。
    测试粒子质量为零，不反作用于主天体，但受到双体引力的复杂影响。
    可在拉格朗日点附近放置粒子以观察稳定/不稳定轨道。

输出:
  <prefix>_rebound.jsonl  — REBOUND 原生帧（含引力轨迹数据）
  <prefix>_jolt.jsonl     — Jolt JSONL 流
  <prefix>_jolt.bin       — Jolt 二进制流（--binary 时）

用法:
  python tools/scenarios/gravity_mixed.py --t-end 20 --dt-out 0.1 --binary
  python tools/scenarios/gravity_mixed.py --n-test-particles 6 --t-end 50
"""

from __future__ import annotations

import argparse
import io
import json
import math
import struct
import sys
from pathlib import Path
from typing import Any

from cde2.runtime.paths import runtime_paths

PATHS = runtime_paths()
ROOT = PATHS.app_root
LOCAL_REBOUND = ROOT / "third_party" / "rebound"
DEFAULT_OUTPUT_PREFIX = PATHS.temp_root / "scenarios" / "gravity-mixed"
rebound = None

SCHEMA = "rebound.jolt.kinematic.v1"

MAGIC_CREATE_BODIES = 0x4A4F4C42
MAGIC_SNAPSHOT      = 0x4A4F4C53
MAGIC_END           = 0x4A4F4C45

FMT_CREATE_HDR   = "<II"
FMT_BODY_ENTRY   = "<Hff"
FMT_SNAPSHOT_HDR = "<IdI"
FMT_PARTICLE     = "<Iffffff"
FMT_END          = "<Id"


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


def stream_times(t_start: float, t_end: float, dt_out: float):
    n_steps = int((t_end - t_start) / dt_out)
    for i in range(1, n_steps + 1):
        yield t_start + i * dt_out


# ─── 场景生成 ──────────────────────────────────────────────────

def build_mixed_simulation(rb: Any, args: argparse.Namespace) -> Any:
    """
    构建混合引力 + CR3BP 场景。

    组 A — N体引力系统 (位于 x < 0 半空间):
      - 恒星 A (m=1.0, 中心)
      - 行星 A1 (m=1e-3, 圆轨道 a=1.0)
      - 行星 A2 (m=5e-4, 椭圆轨道 a=1.8, e=0.2)
      - 行星 A3 (m=2e-4, 倾斜轨道 a=0.6, e=0.05, inc=15°)

    组 B — CR3BP 限制性多体 (位于 x > 0 半空间):
      - 主天体 B1 (m=1.0, 类地球, 固定在中心偏移位置)
      - 主天体 B2 (m=0.012, 类月球, 绕 B1 做圆轨道)
      - 测试粒子 T1~Tn (m=0, 在拉格朗日点附近)
    """
    sim = rb.Simulation()
    sim.G = 1.0
    sim.integrator = "ias15"

    offset_x = -3.0  # 组 A 的整体偏移

    # ── 组 A：有引力的行星系统 ──
    sim.add(m=1.0, x=offset_x, y=0.0, z=0.0,
            vx=0.0, vy=0.0, vz=0.0,
            hash="star_A", r=0.08)

    # 行星 A1：近圆轨道
    sim.add(m=1e-3, a=1.0, e=0.02, f=0.0,
            primary=sim.particles[0],
            hash="planet_A1", r=0.03)

    # 行星 A2：椭圆轨道
    sim.add(m=5e-4, a=1.8, e=0.2, f=math.pi / 3,
            primary=sim.particles[0],
            hash="planet_A2", r=0.025)

    # 行星 A3：近圆内侧轨道
    sim.add(m=2e-4, a=0.6, e=0.05, f=math.pi,
            omega=math.pi / 4,
            primary=sim.particles[0],
            hash="planet_A3", r=0.02)

    # ── 组 B：CR3BP（限制性三体问题）──
    cr3bp_x = 3.0  # 组 B 中心偏移
    mu = args.cr3bp_mass_ratio  # B2/B1 质量比

    m_total = 1.0
    m_primary = m_total / (1.0 + mu)
    m_secondary = m_total * mu / (1.0 + mu)

    d = args.cr3bp_separation  # 两主天体间距

    # B1 主天体位于质心偏左
    x_b1 = cr3bp_x - m_secondary * d / m_total
    x_b2 = cr3bp_x + m_primary * d / m_total

    # 圆轨道速度（约化质量单位制，G=1, m_total=1）
    v_orb = math.sqrt(m_total / d)
    vy_b1 = -m_secondary * v_orb / m_total
    vy_b2 = m_primary * v_orb / m_total

    sim.add(m=m_primary,
            x=x_b1, y=0.0, z=0.0,
            vx=0.0, vy=vy_b1, vz=0.0,
            hash="primary_B1", r=0.07)

    sim.add(m=m_secondary,
            x=x_b2, y=0.0, z=0.0,
            vx=0.0, vy=vy_b2, vz=0.0,
            hash="primary_B2", r=0.03)

    # CR3BP 拉格朗日点附近的测试粒子
    cr3bp_particles = generate_cr3bp_test_particles(
        args.n_test_particles, x_b1, x_b2, m_primary, m_secondary, d, args.seed
    )

    for i, (px, py, pz, pvx, pvy, pvz, name) in enumerate(cr3bp_particles):
        sim.add(m=0.0,
                x=px, y=py, z=pz,
                vx=pvx, vy=pvy, vz=pvz,
                hash=name, r=0.012)

    sim.move_to_com()
    return sim


def generate_cr3bp_test_particles(
    n: int,
    x_b1: float, x_b2: float,
    m1: float, m2: float,
    d: float, seed: int
) -> list[tuple[float, float, float, float, float, float, str]]:
    """
    在 CR3BP 拉格朗日点附近生成测试粒子。

    L4/L5（三角形点）：与两主天体构成等边三角形，稳定平衡点。
    L1（内拉格朗日点）：两主天体之间，不稳定。
    L2（外拉格朗日点）：小天体外侧，不稳定。
    L3（对侧点）：大天体对侧，不稳定。

    每个粒子加入小扰动以观察轨道演化。
    """
    import random
    rng = random.Random(seed)

    mu = m2 / (m1 + m2)
    particles = []

    # 拉格朗日点位置（旋转系，质心为原点）
    # 归一化后 d=1，再缩放
    x_L1 = d * (1.0 - (mu / 3.0) ** (1.0 / 3.0))
    x_L2 = d * (1.0 + (mu / 3.0) ** (1.0 / 3.0))
    x_L3 = -d * (1.0 + 5.0 * mu / 12.0)

    # L4/L5 等边三角形的顶点
    half_d = d / 2.0
    tri_y = d * math.sqrt(3.0) / 2.0

    lagrange_configs = [
        ("L4", x_b2 - half_d, tri_y, 0.0),
        ("L5", x_b2 - half_d, -tri_y, 0.0),
        ("L1", x_b1 + x_L1, 0.0, 0.0),
        ("L2", x_b1 + x_L2, 0.0, 0.0),
        ("L3", x_b1 + x_L3, 0.0, 0.0),
    ]

    # 圆轨道角速度（共转系）
    omega = math.sqrt((m1 + m2) / d ** 3)

    for i in range(n):
        idx = i % len(lagrange_configs)
        name_prefix, lx, ly, lz = lagrange_configs[idx]

        perturbation = rng.uniform(0.01, 0.05)

        px = lx + rng.gauss(0, perturbation * d * 0.1)
        py = ly + rng.gauss(0, perturbation * d * 0.1)
        pz = lz + rng.gauss(0, perturbation * d * 0.02)

        # 共转系中的速度：近似为零（平衡点附近）
        # 惯性系中：绕质心的圆速度 + 小扰动
        r_cm = math.sqrt((px - (x_b1 * m1 + x_b2 * m2) / (m1 + m2)) ** 2 + py ** 2)
        v_circ = math.sqrt((m1 + m2) / max(r_cm, 0.1)) if r_cm > 0.01 else 0.0
        angle = math.atan2(py, px - (x_b1 * m1 + x_b2 * m2) / (m1 + m2))

        pvx = -v_circ * math.sin(angle) + rng.gauss(0, perturbation * 0.3)
        pvy = v_circ * math.cos(angle) + rng.gauss(0, perturbation * 0.3)
        pvz = rng.gauss(0, perturbation * 0.1)

        particles.append((px, py, pz, pvx, pvy, pvz, f"cr3bp_{name_prefix}_p{i}"))

    return particles


# ─── 输出记录器 ──────────────────────────────────────────────────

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


# ─── 数据帧构建 ──────────────────────────────────────────────────

def build_rebound_record(sim: Any, group_info: dict[int, str]) -> dict[str, Any]:
    particles = []
    for i, p in enumerate(sim.particles):
        particles.append({
            "index": i,
            "body_id": particle_name(i, p),
            "group": group_info.get(i, "unknown"),
            "x": float(p.x), "y": float(p.y), "z": float(p.z),
            "vx": float(p.vx), "vy": float(p.vy), "vz": float(p.vz),
            "ax": float(p.ax), "ay": float(p.ay), "az": float(p.az),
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


# ─── 诊断输出 ────────────────────────────────────────────────────

def compute_orbital_elements(sim: Any, primary_idx: int, particle_idx: int) -> dict[str, float]:
    """计算粒子相对于指定主天体的简化轨道要素。"""
    pp = sim.particles[primary_idx]
    ps = sim.particles[particle_idx]
    dx = ps.x - pp.x
    dy = ps.y - pp.y
    dz = ps.z - pp.z
    dvx = ps.vx - pp.vx
    dvy = ps.vy - pp.vy
    dvz = ps.vz - pp.vz

    r = math.sqrt(dx * dx + dy * dy + dz * dz)
    v2 = dvx * dvx + dvy * dvy + dvz * dvz
    mu = sim.G * (pp.m + ps.m)

    energy = 0.5 * v2 - mu / r if r > 1e-10 else float("nan")
    a = -mu / (2.0 * energy) if abs(energy) > 1e-15 else float("inf")

    h_x = dy * dvz - dz * dvy
    h_y = dz * dvx - dx * dvz
    h_z = dx * dvy - dy * dvx
    h = math.sqrt(h_x * h_x + h_y * h_y + h_z * h_z)

    e_sq = 1.0 + 2.0 * energy * h * h / (mu * mu) if abs(mu) > 1e-15 else float("nan")
    e = math.sqrt(max(0.0, e_sq))

    return {"r": r, "a": a, "e": e, "energy": energy}


def print_initial_conditions(sim: Any) -> dict[int, str]:
    """打印初始条件摘要并返回 group_info 映射。"""
    group_info: dict[int, str] = {}
    print("=" * 70)
    print("  INITIAL CONDITIONS - Mixed Gravity + CR3BP Simulation")
    print("=" * 70)
    print()

    print("  Group A - N-body Gravitational System (star + planets):")
    print("  " + "-" * 50)
    labels_a = {0: "Star A", 1: "Planet A1", 2: "Planet A2", 3: "Planet A3"}
    for i in range(4):
        p = sim.particles[i]
        r = math.sqrt(p.x ** 2 + p.y ** 2 + p.z ** 2)
        v = math.sqrt(p.vx ** 2 + p.vy ** 2 + p.vz ** 2)
        label = labels_a.get(i, f"Body A{i}")
        group_info[i] = "Nbody"
        print(f"    [{i:2d}] {label:16s}  m={p.m:.4e}  r={r:.4f}  v={v:.4f}  hash={p.hash}")

    if len(sim.particles) > 4:
        print()
        print("  Group B - CR3BP (two primaries + test particles):")
        print("  " + "-" * 50)
        p4 = sim.particles[4]
        p5 = sim.particles[5]
        sep = math.sqrt((p4.x - p5.x) ** 2 + (p4.y - p5.y) ** 2 + (p4.z - p5.z) ** 2)
        print(f"    [ 4] Primary B1      m={p4.m:.6f}")
        print(f"    [ 5] Primary B2      m={p5.m:.6f}")
        print(f"         Separation: {sep:.4f}")
        group_info[4] = "CR3BP_Primary"
        group_info[5] = "CR3BP_Primary"

        for i in range(6, len(sim.particles)):
            p = sim.particles[i]
            r_to_b1 = math.sqrt((p.x - p4.x) ** 2 + (p.y - p4.y) ** 2 + (p.z - p4.z) ** 2)
            r_to_b2 = math.sqrt((p.x - p5.x) ** 2 + (p.y - p5.y) ** 2 + (p.z - p5.z) ** 2)
            group_info[i] = "CR3BP_Test"
            print(f"    [{i:2d}] {str(p.hash):18s}  d(B1)={r_to_b1:.4f}  d(B2)={r_to_b2:.4f}")

    print()
    n_a = sum(1 for v in group_info.values() if v == "Nbody")
    n_b = sum(1 for v in group_info.values() if v.startswith("CR3BP"))
    print(f"  Total: {len(sim.particles)} particles  (Group A: {n_a}, Group B: {n_b})")
    print(f"  Integrator: {sim.integrator}, G={sim.G}")
    print("=" * 70)
    print()
    return group_info


# ─── 主循环 ─────────────────────────────────────────────────────

def run(args: argparse.Namespace) -> None:
    rb = load_rebound_module()
    sim = build_mixed_simulation(rb, args)
    group_info = print_initial_conditions(sim)

    print(f"  Simulation: t=0 -> t={args.t_end}, dt_out={args.dt_out}")
    print()

    recorder = DualRecorder(args.output_prefix, binary=args.binary)

    recorder.write_jolt(build_jolt_create_packet(sim, args))
    if args.binary:
        recorder.write_jolt_binary(build_jolt_create_binary(sim, args))

    recorder.write_rebound(build_rebound_record(sim, group_info))
    recorder.write_jolt(build_jolt_snapshot_packet(sim, args))
    if args.binary:
        recorder.write_jolt_binary(build_jolt_snapshot_binary(sim, args))

    last_diagnostic = 0.0
    diagnostic_interval = args.t_end / 10.0 if args.t_end > 0 else 1.0

    for target_t in stream_times(float(sim.t), args.t_end, args.dt_out):
        sim.integrate(target_t)

        recorder.write_rebound(build_rebound_record(sim, group_info))
        recorder.write_jolt(build_jolt_snapshot_packet(sim, args))
        if args.binary:
            recorder.write_jolt_binary(build_jolt_snapshot_binary(sim, args))

        if target_t - last_diagnostic >= diagnostic_interval:
            last_diagnostic = target_t
            print_diagnostics(sim, target_t, group_info)

    recorder.write_jolt({"type": "end", "schema": SCHEMA, "time": float(sim.t)})
    if args.binary:
        recorder.write_jolt_binary(build_jolt_end_binary(sim))
    recorder.close()

    print()
    print(f"  REBOUND data  -> {recorder.reb_path}")
    print(f"  Jolt stream   -> {recorder.jolt_path}")
    if args.binary:
        print(f"  Jolt binary   -> {recorder._jolt_bin_path}")


def print_diagnostics(sim: Any, t: float, group_info: dict[int, str]) -> None:
    """定期输出轨道诊断。"""
    nbody_indices = [i for i, g in group_info.items() if g == "Nbody" and i > 0]
    cr3bp_test = [i for i, g in group_info.items() if g == "CR3BP_Test"]

    parts = [f"t={t:8.2f}"]

    for idx in nbody_indices:
        elem = compute_orbital_elements(sim, 0, idx)
        a_str = f"{elem['a']:.3f}" if abs(elem["a"]) < 100 else "unbound"
        parts.append(f"A{idx}:a={a_str},e={elem['e']:.4f}")

    if len(sim.particles) > 5:
        p4 = sim.particles[4]
        p5 = sim.particles[5]
        for idx in cr3bp_test[:3]:
            p = sim.particles[idx]
            d1 = math.sqrt((p.x - p4.x) ** 2 + (p.y - p4.y) ** 2 + (p.z - p4.z) ** 2)
            d2 = math.sqrt((p.x - p5.x) ** 2 + (p.y - p5.y) ** 2 + (p.z - p5.z) ** 2)
            parts.append(f"B{idx}:d1={d1:.3f},d2={d2:.3f}")

    print("  | " + "  ".join(parts))


# ─── 命令行参数 ──────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mixed gravity + CR3BP simulation test with dual JSONL/binary output."
    )
    parser.add_argument("--t-end", type=float, default=20.0,
                        help="Simulation end time (default 20.0)")
    parser.add_argument("--dt-out", type=float, default=0.1,
                        help="Output timestep (default 0.1)")
    parser.add_argument("--n-test-particles", type=int, default=6,
                        help="Number of CR3BP test particles (default 6)")
    parser.add_argument("--cr3bp-mass-ratio", type=float, default=0.012,
                        help="CR3BP mass ratio mu = m2/m1 (default 0.012, Earth-Moon)")
    parser.add_argument("--cr3bp-separation", type=float, default=1.0,
                        help="CR3BP primary separation distance (default 1.0)")
    parser.add_argument("--seed", type=int, default=42,
                        help="Random seed for CR3BP perturbations (default 42)")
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
