#!/usr/bin/env python3
"""Precompute and load REBOUND-authored massive-body ephemeris caches.

The cache format is intentionally simple:

  [8-byte magic: CDE2EPH1]
  [u32 little-endian JSON header byte length]
  [UTF-8 JSON header]
  [frame_count * body_count * 6 little/native f64 values]

The six state values are x, y, z, vx, vy, vz in cm and cm/s. Frames are sampled
at a uniform cadence, so time is reconstructed from the header.
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
LOCAL_REBOUND = ROOT / "rebound-main"
DEFAULT_OUTPUT = ROOT / "temp" / "ephemeris" / "rebound_sources.eph"
MAGIC = b"CDE2EPH1"
SCHEMA = "cde2.rebound.ephemeris.v1"
SECONDS_PER_YEAR = 365.25 * 24.0 * 3600.0
SECONDS_PER_DAY = 24.0 * 3600.0


@dataclass(frozen=True)
class EphemerisBody:
    body_id: str
    mass_kg: float
    radius_cm: float
    position_cm: tuple[float, float, float]
    velocity_cm_s: tuple[float, float, float]


class EphemerisTable:
    def __init__(self, header: dict[str, Any], data: array):
        self.header = header
        self.data = data
        self.bodies = list(header["bodies"])
        self.body_count = int(header["body_count"])
        self.frame_count = int(header["frame_count"])
        self.t_start = float(header["t_start_seconds"])
        self.t_end = float(header["t_end_seconds"])
        self.sample_dt = float(header["sample_dt_seconds"])
        expected = self.frame_count * self.body_count * 6
        if len(data) != expected:
            raise ValueError(f"Ephemeris data length mismatch: {len(data)} != {expected}")
        if self.frame_count < 1 or self.body_count < 1:
            raise ValueError("Ephemeris cache must contain at least one frame and one body")

    @classmethod
    def load(cls, path: str | Path) -> "EphemerisTable":
        cache_path = Path(path)
        with cache_path.open("rb") as f:
            magic = f.read(len(MAGIC))
            if magic != MAGIC:
                raise ValueError(f"Unsupported ephemeris magic in {cache_path}")
            header_len = struct.unpack("<I", f.read(4))[0]
            header = json.loads(f.read(header_len).decode("utf-8"))
            data = array("d")
            data.fromfile(f, int(header["frame_count"]) * int(header["body_count"]) * 6)
            if sys.byteorder != "little":
                data.byteswap()
        return cls(header, data)

    def sample(self, time_seconds: float) -> list[dict[str, Any]]:
        if time_seconds < self.t_start - 1e-9 or time_seconds > self.t_end + 1e-9:
            raise ValueError(
                f"Ephemeris time {time_seconds:g}s is outside "
                f"[{self.t_start:g}, {self.t_end:g}]"
            )

        if self.frame_count == 1 or self.sample_dt <= 0.0:
            return self._frame_states(0)

        position = (time_seconds - self.t_start) / self.sample_dt
        left = max(0, min(int(math.floor(position)), self.frame_count - 1))
        if left >= self.frame_count - 1:
            return self._frame_states(self.frame_count - 1)
        alpha = max(0.0, min(1.0, position - left))
        return self._interpolated_states(left, alpha)

    def _frame_states(self, frame_index: int) -> list[dict[str, Any]]:
        states: list[dict[str, Any]] = []
        base = frame_index * self.body_count * 6
        for i, meta in enumerate(self.bodies):
            off = base + i * 6
            states.append(
                {
                    "body_id": meta["body_id"],
                    "mass_kg": float(meta["mass_kg"]),
                    "position_cm": (self.data[off], self.data[off + 1], self.data[off + 2]),
                    "velocity_cm_s": (self.data[off + 3], self.data[off + 4], self.data[off + 5]),
                }
            )
        return states

    def _interpolated_states(self, left: int, alpha: float) -> list[dict[str, Any]]:
        states: list[dict[str, Any]] = []
        base0 = left * self.body_count * 6
        base1 = (left + 1) * self.body_count * 6
        s = alpha
        s2 = s * s
        s3 = s2 * s
        h00 = 2.0 * s3 - 3.0 * s2 + 1.0
        h10 = s3 - 2.0 * s2 + s
        h01 = -2.0 * s3 + 3.0 * s2
        h11 = s3 - s2
        dh00 = 6.0 * s2 - 6.0 * s
        dh10 = 3.0 * s2 - 4.0 * s + 1.0
        dh01 = -6.0 * s2 + 6.0 * s
        dh11 = 3.0 * s2 - 2.0 * s

        for i, meta in enumerate(self.bodies):
            off0 = base0 + i * 6
            off1 = base1 + i * 6
            pos: list[float] = []
            vel: list[float] = []
            for axis in range(3):
                p0 = self.data[off0 + axis]
                p1 = self.data[off1 + axis]
                v0 = self.data[off0 + 3 + axis]
                v1 = self.data[off1 + 3 + axis]
                pos.append(h00 * p0 + h10 * self.sample_dt * v0 + h01 * p1 + h11 * self.sample_dt * v1)
                vel.append((dh00 * p0 + dh10 * self.sample_dt * v0 + dh01 * p1 + dh11 * self.sample_dt * v1) / self.sample_dt)
            states.append(
                {
                    "body_id": meta["body_id"],
                    "mass_kg": float(meta["mass_kg"]),
                    "position_cm": (pos[0], pos[1], pos[2]),
                    "velocity_cm_s": (vel[0], vel[1], vel[2]),
                }
            )
        return states


def load_rebound_module() -> Any:
    try:
        import rebound as rebound_module
    except Exception as first_exc:
        if LOCAL_REBOUND.exists():
            sys.path.insert(0, str(LOCAL_REBOUND))
            try:
                import rebound as rebound_module
            except Exception as second_exc:
                raise SystemExit("Could not import rebound. Install or build rebound-main first.") from second_exc
        else:
            raise SystemExit("Could not import rebound.") from first_exc
    return rebound_module


def _vector3(value: Any, field: str) -> tuple[float, float, float]:
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise ValueError(f"{field} must be a 3-element array")
    return (float(value[0]), float(value[1]), float(value[2]))


def _radius_cm(item: dict[str, Any], default_radius_cm: float) -> float:
    for key in ("radius_cm", "collision_radius_cm", "radius"):
        if key in item:
            return max(0.0, float(item[key]))
    shape = item.get("shape")
    if isinstance(shape, dict) and "radius" in shape:
        return max(0.0, float(shape["radius"]))
    return max(0.0, default_radius_cm)


def load_massive_bodies(path: Path, default_radius_cm: float) -> list[EphemerisBody]:
    packet = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(packet, list):
        packet = {"bodies": packet}
    bodies_raw = packet.get("bodies")
    if not isinstance(bodies_raw, list):
        raise ValueError("Input must be a JSON object with a bodies array, or a bodies array")

    bodies: list[EphemerisBody] = []
    for item in bodies_raw:
        if not isinstance(item, dict):
            continue
        mass = max(0.0, float(item.get("mass_kg", 0.0)))
        if mass <= 0.0:
            continue
        body_id = str(item.get("body_id", ""))
        if not body_id:
            raise ValueError("Massive body is missing body_id")
        bodies.append(
            EphemerisBody(
                body_id=body_id,
                mass_kg=mass,
                radius_cm=_radius_cm(item, default_radius_cm),
                position_cm=_vector3(item.get("position_cm", [0.0, 0.0, 0.0]), "position_cm"),
                velocity_cm_s=_vector3(item.get("velocity_cm_s", [0.0, 0.0, 0.0]), "velocity_cm_s"),
            )
        )
    if not bodies:
        raise ValueError("Input contains no bodies with mass_kg > 0")
    return bodies


def append_frame(data: array, sim: Any) -> None:
    for p in sim.particles:
        data.extend((float(p.x), float(p.y), float(p.z), float(p.vx), float(p.vy), float(p.vz)))


def check_collisions(
    sim: Any,
    bodies: list[EphemerisBody],
    seen_pairs: set[tuple[str, str]],
    warnings: list[dict[str, Any]],
    margin_cm: float,
    max_warnings: int,
) -> None:
    n = len(bodies)
    for i in range(n):
        p1 = sim.particles[i]
        for j in range(i + 1, n):
            p2 = sim.particles[j]
            limit = bodies[i].radius_cm + bodies[j].radius_cm + margin_cm
            if limit <= 0.0:
                continue
            dx = float(p2.x - p1.x)
            dy = float(p2.y - p1.y)
            dz = float(p2.z - p1.z)
            distance = math.sqrt(dx * dx + dy * dy + dz * dz)
            if distance > limit:
                continue
            pair = (bodies[i].body_id, bodies[j].body_id)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            if len(warnings) < max_warnings:
                warnings.append(
                    {
                        "time_seconds": float(sim.t),
                        "time_years": float(sim.t) / SECONDS_PER_YEAR,
                        "body_a": pair[0],
                        "body_b": pair[1],
                        "distance_cm": distance,
                        "collision_distance_cm": limit,
                    }
                )


def build_simulation(rb: Any, bodies: list[EphemerisBody], args: argparse.Namespace) -> Any:
    sim = rb.Simulation()
    sim.G = args.gravity_constant * args.gravity_scale
    sim.integrator = args.integrator
    sim.gravity = args.gravity
    sim.softening = max(0.0, args.softening_cm)
    for body in bodies:
        x, y, z = body.position_cm
        vx, vy, vz = body.velocity_cm_s
        sim.add(m=body.mass_kg, x=x, y=y, z=z, vx=vx, vy=vy, vz=vz, r=body.radius_cm)
    return sim


def precompute(args: argparse.Namespace) -> dict[str, Any]:
    rb = load_rebound_module()
    bodies = load_massive_bodies(Path(args.input), args.default_radius_cm)
    duration = args.duration_seconds if args.duration_seconds is not None else args.duration_years * SECONDS_PER_YEAR
    sample_dt = args.sample_dt_seconds if args.sample_dt_seconds is not None else args.sample_dt_days * SECONDS_PER_DAY
    if duration < 0.0:
        raise ValueError("Duration must be non-negative")
    if sample_dt <= 0.0:
        raise ValueError("Sample dt must be positive")
    frame_count = int(math.floor(duration / sample_dt)) + 1
    if abs((frame_count - 1) * sample_dt - duration) > 1e-9:
        frame_count += 1

    estimated_mib = frame_count * len(bodies) * 6 * 8 / (1024.0 * 1024.0)
    print(
        f"[ephemeris] bodies={len(bodies)}, frames={frame_count}, "
        f"duration={duration / SECONDS_PER_YEAR:.6g} years, sample_dt={sample_dt:g}s, "
        f"estimated_data={estimated_mib:.2f} MiB",
        flush=True,
    )

    sim = build_simulation(rb, bodies, args)
    data = array("d")
    warnings: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for frame in range(frame_count):
        target_t = min(frame * sample_dt, duration)
        if target_t > float(sim.t):
            sim.integrate(target_t)
        check_collisions(sim, bodies, seen_pairs, warnings, args.collision_margin_cm, args.max_collision_warnings)
        append_frame(data, sim)
        if args.progress and (frame == 0 or frame == frame_count - 1 or frame % args.progress == 0):
            print(f"[ephemeris] frame {frame + 1}/{frame_count} t={target_t / SECONDS_PER_YEAR:.6g} years", flush=True)

    header = {
        "schema": SCHEMA,
        "version": 1,
        "units": {"time": "s", "position": "cm", "velocity": "cm/s", "mass": "kg", "radius": "cm"},
        "generator": "rebound_ephemeris.py",
        "rebound_version": getattr(rb, "__version__", "unknown"),
        "integrator": args.integrator,
        "gravity": args.gravity,
        "gravity_constant": args.gravity_constant * args.gravity_scale,
        "softening_cm": args.softening_cm,
        "t_start_seconds": 0.0,
        "t_end_seconds": min((frame_count - 1) * sample_dt, duration),
        "requested_duration_seconds": duration,
        "sample_dt_seconds": sample_dt,
        "frame_count": frame_count,
        "body_count": len(bodies),
        "state_components": ["x", "y", "z", "vx", "vy", "vz"],
        "bodies": [
            {"body_id": body.body_id, "mass_kg": body.mass_kg, "radius_cm": body.radius_cm}
            for body in bodies
        ],
        "collision_warnings": warnings,
    }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    with output.open("wb") as f:
        f.write(MAGIC)
        f.write(struct.pack("<I", len(header_bytes)))
        f.write(header_bytes)
        if sys.byteorder == "little":
            data.tofile(f)
        else:
            swapped = array("d", data)
            swapped.byteswap()
            swapped.tofile(f)

    print(f"[ephemeris] wrote {output}", flush=True)
    if warnings:
        print(f"[ephemeris] WARNING: {len(warnings)} massive-body collision warning(s) detected.", flush=True)
        for warning in warnings[: args.print_collision_warnings]:
            print(
                "[ephemeris] collision "
                f"t={warning['time_years']:.6g} years "
                f"{warning['body_a']} <-> {warning['body_b']} "
                f"distance={warning['distance_cm']:.6g} cm "
                f"threshold={warning['collision_distance_cm']:.6g} cm",
                flush=True,
            )
    else:
        print("[ephemeris] no massive-body collision warnings detected.", flush=True)
    return header


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Precompute REBOUND massive-body ephemeris and report collision warnings."
    )
    parser.add_argument("--input", required=True, help="JSON post_jolt_state packet or bodies array.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output ephemeris cache path.")
    parser.add_argument("--duration-years", type=float, default=500.0, help="Prediction duration in Julian years.")
    parser.add_argument("--duration-seconds", type=float, help="Prediction duration in seconds; overrides years.")
    parser.add_argument("--sample-dt-days", type=float, default=1.0, help="Uniform sample interval in days.")
    parser.add_argument("--sample-dt-seconds", type=float, help="Uniform sample interval in seconds; overrides days.")
    parser.add_argument("--integrator", default="ias15", help="REBOUND integrator.")
    parser.add_argument("--gravity", default="basic", help="REBOUND gravity module.")
    parser.add_argument("--gravity-constant", type=float, default=6.67430e-5, help="cm^3 kg^-1 s^-2.")
    parser.add_argument("--gravity-scale", type=float, default=1.0, help="Multiplier for gravity constant.")
    parser.add_argument("--softening-cm", type=float, default=1.0, help="REBOUND gravitational softening.")
    parser.add_argument("--default-radius-cm", type=float, default=0.0, help="Collision radius for bodies without radius metadata.")
    parser.add_argument("--collision-margin-cm", type=float, default=0.0, help="Extra margin added to radius overlap checks.")
    parser.add_argument("--max-collision-warnings", type=int, default=100, help="Maximum warnings stored in the cache.")
    parser.add_argument("--print-collision-warnings", type=int, default=10, help="Maximum warnings printed to stdout.")
    parser.add_argument("--progress", type=int, default=0, help="Print progress every N frames; 0 disables periodic progress.")
    return parser.parse_args()


def main() -> None:
    precompute(parse_args())


if __name__ == "__main__":
    main()
