#!/usr/bin/env python3
"""Create a REBOUND binary input file for a many-body dashboard test."""

from __future__ import annotations

import argparse
import math
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LOCAL_REBOUND = ROOT / "rebound-main"
DEFAULT_OUTPUT = ROOT / "temp" / "inputs" / "many_body_100.bin"


def load_rebound_module() -> Any:
    try:
        import rebound as rebound_module
    except Exception as first_exc:
        if LOCAL_REBOUND.exists():
            sys.path.insert(0, str(LOCAL_REBOUND))
            try:
                import rebound as rebound_module
            except Exception as second_exc:
                raise SystemExit(
                    "Could not import rebound. Activate cde2-wsl or run "
                    "python scripts/dev.py bootstrap-python through Debian WSL."
                ) from second_exc
        else:
            raise SystemExit("Could not import rebound.") from first_exc
    return rebound_module


def build_many_body_simulation(args: argparse.Namespace) -> Any:
    rb = load_rebound_module()
    rng = random.Random(args.seed)
    n_bodies = max(2, int(args.n_bodies))

    sim = rb.Simulation()
    sim.G = args.gravity_constant
    sim.integrator = args.integrator

    sim.add(m=args.star_mass, hash="star_0", r=0.075)

    n_orbital = n_bodies - 1
    n_planets = min(args.max_planets, max(4, n_orbital // 10))
    n_swarm = n_orbital - n_planets

    for i in range(n_planets):
        fraction = (i + 0.5) / max(1, n_planets)
        a = args.disk_inner + fraction * (args.disk_outer - args.disk_inner)
        mass = rng.uniform(2.0e-4, 2.0e-3) * args.mass_scale
        radius = 0.014 + 0.016 * (mass / max(1e-12, 2.0e-3 * args.mass_scale)) ** (1.0 / 3.0)
        sim.add(
            m=mass,
            a=a,
            e=rng.uniform(0.01, 0.09),
            inc=rng.uniform(0.0, 0.045),
            omega=rng.uniform(0.0, 2.0 * math.pi),
            Omega=rng.uniform(0.0, 2.0 * math.pi),
            f=rng.uniform(0.0, 2.0 * math.pi),
            primary=sim.particles[0],
            hash=f"planet_{i:02d}",
            r=radius,
        )

    for i in range(n_swarm):
        a = args.disk_inner + rng.random() * (args.disk_outer - args.disk_inner)
        if i % 9 == 0:
            a *= rng.choice((0.72, 1.28))
        a = max(0.15, min(args.disk_outer * 1.35, a))
        mass = 10.0 ** rng.uniform(-7.2, -5.2) * args.mass_scale
        radius = 0.005 + 0.018 * (mass / max(1e-12, 6.0e-6 * args.mass_scale)) ** (1.0 / 3.0)
        sim.add(
            m=mass,
            a=a,
            e=rng.uniform(0.0, 0.18),
            inc=rng.uniform(0.0, 0.075),
            omega=rng.uniform(0.0, 2.0 * math.pi),
            Omega=rng.uniform(0.0, 2.0 * math.pi),
            f=rng.uniform(0.0, 2.0 * math.pi),
            primary=sim.particles[0],
            hash=f"body_{i:03d}",
            r=max(0.004, min(0.03, radius)),
        )

    sim.move_to_com()
    return sim


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a many-body REBOUND input file.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output REBOUND binary path.")
    parser.add_argument("--n-bodies", type=int, default=100, help="Total body count, including the central star.")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic random seed.")
    parser.add_argument("--disk-inner", type=float, default=0.55, help="Inner semi-major-axis boundary.")
    parser.add_argument("--disk-outer", type=float, default=4.2, help="Outer semi-major-axis boundary.")
    parser.add_argument("--mass-scale", type=float, default=1.0, help="Mass scale for non-central bodies.")
    parser.add_argument("--star-mass", type=float, default=1.0, help="Central star mass.")
    parser.add_argument("--max-planets", type=int, default=12, help="Maximum number of massive perturbers.")
    parser.add_argument("--gravity-constant", type=float, default=1.0, help="REBOUND gravitational constant.")
    parser.add_argument("--integrator", default="ias15", help="Integrator stored in the simulation.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    sim = build_many_body_simulation(args)
    sim.save_to_file(str(output))
    massive = sum(1 for particle in sim.particles if particle.m > 0.0)
    print(f"[many-body-input] wrote {output}")
    print(f"[many-body-input] bodies={sim.N}, massive={massive}, G={sim.G}, integrator={sim.integrator}")


if __name__ == "__main__":
    main()
