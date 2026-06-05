#!/usr/bin/env python3
"""Headless runtime bottleneck benchmark for rail + restricted dynamics.

This script intentionally measures the current architecture split:
large massive bodies are sampled from precomputed rails, while many
restricted/dynamic overlay bodies are advanced at runtime. It does not touch
the browser, WebSocket protocol, Jolt event policy, or frontend assets.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import rails_to_jolt  # noqa: E402
from future_wire import encode_future_trails_packet  # noqa: E402

DEFAULT_RAILS = ROOT / "temp" / "rails" / "solar_system_de440.trk"


@dataclass
class Timing:
    name: str
    repeats: int
    avg_ms: float
    min_ms: float
    max_ms: float


def parse_counts(value: str) -> list[int]:
    counts: list[int] = []
    for part in str(value or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        count = int(part)
        if count <= 0:
            raise argparse.ArgumentTypeError("counts must be positive")
        counts.append(count)
    if not counts:
        raise argparse.ArgumentTypeError("provide at least one count")
    return counts


def measure(name: str, repeat: int, func: Callable[[], Any]) -> tuple[Timing, Any]:
    repeat = max(1, int(repeat))
    times: list[float] = []
    result: Any = None
    for _ in range(repeat):
        start = time.perf_counter()
        result = func()
        times.append((time.perf_counter() - start) * 1000.0)
    return Timing(name, repeat, sum(times) / len(times), min(times), max(times)), result


def make_runtime_args(args: argparse.Namespace, *, backend: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        default_radius=args.default_radius,
        radius_scale=args.radius_scale,
        object_layer="MOVING",
        position_scale=args.position_scale,
        future_horizon=args.future_horizon,
        future_samples=args.future_samples,
        future_max_points=args.future_max_points,
        future_priority_indices=args.future_priority_indices,
        future_priority_body_ids=args.future_priority_body_ids,
        future_workers=args.future_workers,
        future_wire_format="json",
        mode="tcp",
        dynamic_backend=backend or args.dynamic_backend,
        dynamic_max_step=args.dynamic_max_step,
        dynamic_softening=args.dynamic_softening,
        gmat_maneuver_timeout=180.0,
    )


def make_dynamic_bodies(
    table: rails_to_jolt.RailTable,
    base_state: tuple[float, float, float, float, float, float],
    count: int,
) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []
    for i in range(count):
        dx = (i % 100) * 1.0e5
        dy = ((i // 100) % 100) * 1.0e5
        dz = (i // 10000) * 1.0e5
        bodies.append(
            {
                "body_id": f"dyn_{i}",
                "source_index": table.body_count + i,
                "state": (
                    base_state[0] + dx,
                    base_state[1] + dy,
                    base_state[2] + dz,
                    base_state[3],
                    base_state[4],
                    base_state[5],
                ),
                "t0": 0.0,
                "radius": 1.0,
                "tags": {"group": "probe"},
            }
        )
    return bodies


def choose_base_state(
    table: rails_to_jolt.RailTable,
    states: list[tuple[float, float, float, float, float, float]],
) -> tuple[float, float, float, float, float, float]:
    index = 3 if table.body_count > 3 else 0
    return states[index]


def benchmark_backend(
    table: rails_to_jolt.RailTable,
    args: argparse.Namespace,
    base_state: tuple[float, float, float, float, float, float],
    count: int,
    backend: str,
) -> Timing:
    runtime_args = make_runtime_args(args, backend=backend)
    prepared = [make_dynamic_bodies(table, base_state, count) for _ in range(args.repeats)]
    index = 0

    def run_once() -> list[dict[str, Any]]:
        nonlocal index
        bodies = prepared[index]
        index += 1
        rails_to_jolt.advance_dynamic_bodies(table, runtime_args, bodies, 0.0, args.dt, None)
        return bodies

    timing, _result = measure(f"{backend} advance {count}", args.repeats, run_once)
    return timing


def benchmark_snapshot(
    table: rails_to_jolt.RailTable,
    args: argparse.Namespace,
    states: list[tuple[float, float, float, float, float, float]],
    base_state: tuple[float, float, float, float, float, float],
    count: int,
) -> dict[str, Any]:
    runtime_args = make_runtime_args(args, backend="rk4")
    dynamic_bodies = make_dynamic_bodies(table, base_state, count)
    rails_to_jolt.advance_dynamic_bodies(table, runtime_args, dynamic_bodies, 0.0, args.dt, None)

    build_timing, packet = measure(
        f"snapshot build {count}",
        args.repeats,
        lambda: rails_to_jolt.snapshot_packet(table, states, args.dt, runtime_args, dynamic_bodies),
    )
    dump_timing, text = measure(
        f"snapshot json.dumps {count}",
        args.repeats,
        lambda: json.dumps(packet, separators=(",", ":")),
    )
    create_timing, create_packet = measure(
        f"create build {count}",
        args.repeats,
        lambda: rails_to_jolt.create_packet(table, runtime_args, dynamic_bodies),
    )
    create_dump_timing, create_text = measure(
        f"create json.dumps {count}",
        args.repeats,
        lambda: json.dumps(create_packet, separators=(",", ":")),
    )
    return {
        "count": count,
        "dynamic_bodies": dynamic_bodies,
        "snapshot_build": build_timing,
        "snapshot_json": dump_timing,
        "snapshot_bytes": len(text),
        "snapshot_bodies": len(packet.get("bodies", [])),
        "create_build": create_timing,
        "create_json": create_dump_timing,
        "create_bytes": len(create_text),
        "create_bodies": len(create_packet.get("bodies", [])),
    }


def benchmark_future(
    table: rails_to_jolt.RailTable,
    args: argparse.Namespace,
    base_state: tuple[float, float, float, float, float, float],
    count: int,
) -> dict[str, Any]:
    runtime_args = make_runtime_args(args, backend="rk4")
    dynamic_bodies = make_dynamic_bodies(table, base_state, count)
    protected = rails_to_jolt.dynamic_reference_rail_indices(table, dynamic_bodies)
    protected.update(rails_to_jolt.priority_rail_indices(runtime_args, table))
    rail_samples, dynamic_samples = rails_to_jolt.future_sample_counts(
        runtime_args.future_samples,
        table.body_count,
        len(dynamic_bodies),
        runtime_args.future_max_points,
        len(protected),
    )
    result: dict[str, Any] = {
        "count": count,
        "rail_samples": rail_samples,
        "dynamic_samples": dynamic_samples,
        "measured": False,
    }
    if args.skip_future_packet:
        return result

    timing, packet = measure(
        f"future packet {count}",
        1,
        lambda: rails_to_jolt.future_trails_packet(table, 0.0, runtime_args, dynamic_bodies),
    )
    json_timing, text = measure(
        f"future json.dumps {count}",
        1,
        lambda: json.dumps(packet, separators=(",", ":")),
    )
    binary_timing, binary_payload = measure(
        f"future encode binary {count}",
        1,
        lambda: encode_future_trails_packet(packet),
    )
    result.update(
        {
            "measured": True,
            "packet": timing,
            "json": json_timing,
            "json_bytes": len(text),
            "binary_encode": binary_timing,
            "binary_bytes": len(binary_payload),
            "trail_count": len(packet.get("trails", [])) if packet else 0,
        }
    )
    return result


def run_rebound_health_worker(args: argparse.Namespace) -> int:
    table = rails_to_jolt.RailTable(Path(args.rails))
    try:
        states = table.sample(0.0)
        base_state = choose_base_state(table, states)
        bodies = make_dynamic_bodies(table, base_state, args.rebound_count)
        runtime_args = make_runtime_args(args, backend="rebound")
        start = time.perf_counter()
        rails_to_jolt.advance_dynamic_bodies(table, runtime_args, bodies, 0.0, args.rebound_dt, None)
        print(
            json.dumps(
                {
                    "ok": True,
                    "count": args.rebound_count,
                    "dt": args.rebound_dt,
                    "ms": (time.perf_counter() - start) * 1000.0,
                },
                separators=(",", ":"),
            )
        )
        return 0
    finally:
        table.close()


def run_rebound_health(args: argparse.Namespace) -> dict[str, Any]:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--_rebound-health-worker",
        "--rails",
        str(args.rails),
        "--rebound-count",
        str(args.rebound_count),
        "--rebound-dt",
        str(args.rebound_dt),
        "--dynamic-max-step",
        str(args.dynamic_max_step),
        "--dynamic-softening",
        str(args.dynamic_softening),
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=max(0.1, float(args.rebound_timeout)),
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "timeout": True,
            "count": args.rebound_count,
            "dt": args.rebound_dt,
            "timeout_s": args.rebound_timeout,
        }
    output = (completed.stdout or "").strip().splitlines()
    data: dict[str, Any] = {}
    if output:
        try:
            data = json.loads(output[-1])
        except json.JSONDecodeError:
            data = {}
    data.setdefault("ok", completed.returncode == 0)
    data["returncode"] = completed.returncode
    if completed.stderr:
        data["stderr_tail"] = completed.stderr.strip()[-500:]
    return data


def print_timing_table(title: str, timings: list[Timing]) -> None:
    print(f"\n## {title}")
    print("| measurement | repeats | avg ms | min ms | max ms |")
    print("|---|---:|---:|---:|---:|")
    for timing in timings:
        print(
            f"| {timing.name} | {timing.repeats} | "
            f"{timing.avg_ms:.3f} | {timing.min_ms:.3f} | {timing.max_ms:.3f} |"
        )


def print_priority_table(rows: list[tuple[str, float, str]]) -> None:
    print("\n## Optimization Priority")
    print("| rank | area | observed ms | next evidence-driven direction |")
    print("|---:|---|---:|---|")
    for rank, (area, observed_ms, direction) in enumerate(
        sorted(rows, key=lambda row: row[1], reverse=True),
        start=1,
    ):
        print(f"| {rank} | {area} | {observed_ms:.3f} | {direction} |")


def run_benchmark(args: argparse.Namespace) -> int:
    rails_path = Path(args.rails)
    if not rails_path.exists():
        raise SystemExit(f"Rail cache does not exist: {rails_path}")

    table = rails_to_jolt.RailTable(rails_path)
    try:
        states = table.sample(0.0)
        base_state = choose_base_state(table, states)
        source_count = len(rails_to_jolt.gravity_sources(table))
        print("# CDE2 Runtime Bottleneck Benchmark")
        print()
        print("Architecture guardrails:")
        print("- Massive rail bodies are sampled from precomputed trajectories.")
        print("- Restricted dynamic bodies are the runtime integration target.")
        print("- Jolt/JoltConsumer remains the contact and collision event authority.")
        print()
        print(
            json.dumps(
                {
                    "rails": str(rails_path),
                    "rail_bodies": table.body_count,
                    "rail_frames": table.frame_count,
                    "rail_sample_dt_seconds": table.sample_dt,
                    "rail_duration_seconds": table.header.get("duration_seconds"),
                    "gravity_sources": source_count,
                    "dynamic_counts": args.counts,
                    "backends": args.backends,
                    "dt": args.dt,
                    "repeats": args.repeats,
                    "future_horizon": args.future_horizon,
                    "future_samples": args.future_samples,
                    "future_max_points": args.future_max_points,
                },
                separators=(",", ":"),
            )
        )

        rail_timing, _sample = measure(
            "rail.sample",
            args.rail_repeats,
            lambda: table.sample(args.dt),
        )
        print_timing_table("Rail Playback", [rail_timing])

        advance_timings: list[Timing] = []
        for count in args.counts:
            for backend in args.backends:
                advance_timings.append(benchmark_backend(table, args, base_state, count, backend))
        print_timing_table("Restricted Dynamic Advance", advance_timings)

        largest_count = max(args.counts)
        snapshot = benchmark_snapshot(table, args, states, base_state, largest_count)
        print_timing_table(
            f"Output Cost At {largest_count} Dynamic Bodies",
            [
                snapshot["snapshot_build"],
                snapshot["snapshot_json"],
                snapshot["create_build"],
                snapshot["create_json"],
            ],
        )
        print(
            json.dumps(
                {
                    "snapshot_bodies": snapshot["snapshot_bodies"],
                    "snapshot_bytes": snapshot["snapshot_bytes"],
                    "create_bodies": snapshot["create_bodies"],
                    "create_bytes": snapshot["create_bytes"],
                },
                separators=(",", ":"),
            )
        )

        future_count = min(max(args.counts), args.future_packet_count)
        future = benchmark_future(table, args, base_state, future_count)
        print("\n## Future Trail Sampling")
        print(
            json.dumps(
                {
                    "dynamic_count": future["count"],
                    "rail_samples": future["rail_samples"],
                    "dynamic_samples": future["dynamic_samples"],
                    "measured": future["measured"],
                    "future_max_points": args.future_max_points,
                },
                separators=(",", ":"),
            )
        )
        if future["measured"]:
            print_timing_table(
                f"Future Cost At {future_count} Dynamic Bodies",
                [future["packet"], future["json"], future["binary_encode"]],
            )
            print(
                json.dumps(
                    {
                        "future_trails": future["trail_count"],
                        "future_json_bytes": future["json_bytes"],
                        "future_binary_bytes": future["binary_bytes"],
                    },
                    separators=(",", ":"),
                )
            )

        rebound_health = run_rebound_health(args) if args.rebound_health else {"ok": None, "skipped": True}
        print("\n## Rebound Backend Health")
        print(json.dumps(rebound_health, separators=(",", ":")))

        priority_rows: list[tuple[str, float, str]] = []
        priority_rows.append(
            (
                "restricted dynamic advance",
                max(t.avg_ms for t in advance_timings),
                "Measure array/native/C++ restricted-body propagation before refactoring.",
            )
        )
        priority_rows.append(
            (
                "snapshot JSON serialization",
                snapshot["snapshot_json"].avg_ms,
                "Measure binary or tiered dynamic-state output if serialization dominates.",
            )
        )
        priority_rows.append(
            (
                "snapshot object build",
                snapshot["snapshot_build"].avg_ms,
                "Measure lean body-state packet construction after protocol choice is clear.",
            )
        )
        if future["measured"]:
            priority_rows.append(
                (
                    "future prediction packet",
                    future["packet"].avg_ms,
                    "Keep future prediction low-frequency, capped, and off the main runtime loop.",
                )
            )
        priority_rows.append(
            (
                "rail playback",
                rail_timing.avg_ms,
                "Keep massive bodies on precomputed rails; optimize only if body count changes dramatically.",
            )
        )
        print_priority_table(priority_rows)
        return 0
    finally:
        table.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark CDE2 rail playback plus restricted dynamic runtime costs."
    )
    parser.add_argument("--rails", default=str(DEFAULT_RAILS), help="CDE2TRK1 rail cache path.")
    parser.add_argument("--counts", type=parse_counts, default=parse_counts("1000,2000,5000"))
    parser.add_argument("--backends", nargs="+", choices=("constant", "rk4"), default=["constant", "rk4"])
    parser.add_argument("--repeats", type=int, default=3, help="Repeats for dynamic/output timings.")
    parser.add_argument("--rail-repeats", type=int, default=2000, help="Repeats for rail sample timing.")
    parser.add_argument("--dt", type=float, default=60.0, help="Runtime advance interval in rail seconds.")
    parser.add_argument("--position-scale", type=float, default=1.0)
    parser.add_argument("--radius-scale", type=float, default=1.0)
    parser.add_argument("--default-radius", type=float, default=1.0)
    parser.add_argument("--dynamic-backend", default="rk4", choices=("constant", "rk4", "rebound"))
    parser.add_argument("--dynamic-max-step", type=float, default=60.0)
    parser.add_argument("--dynamic-softening", type=float, default=0.0)
    parser.add_argument("--future-horizon", type=float, default=3600.0)
    parser.add_argument("--future-samples", type=int, default=720)
    parser.add_argument("--future-max-points", type=int, default=24000)
    parser.add_argument("--future-workers", type=int, default=1)
    parser.add_argument("--future-priority-indices", default="")
    parser.add_argument("--future-priority-body-ids", default="")
    parser.add_argument("--future-packet-count", type=int, default=5000)
    parser.add_argument("--skip-future-packet", action="store_true")
    parser.add_argument("--no-rebound-health", dest="rebound_health", action="store_false")
    parser.add_argument("--rebound-timeout", type=float, default=5.0)
    parser.add_argument("--rebound-count", type=int, default=1)
    parser.add_argument("--rebound-dt", type=float, default=1.0)
    parser.add_argument("--_rebound-health-worker", action="store_true", help=argparse.SUPPRESS)
    parser.set_defaults(rebound_health=True)
    args = parser.parse_args()
    if args.repeats <= 0:
        raise SystemExit("--repeats must be positive")
    if args.rail_repeats <= 0:
        raise SystemExit("--rail-repeats must be positive")
    if args.dt <= 0.0:
        raise SystemExit("--dt must be positive")
    if args.future_packet_count <= 0:
        raise SystemExit("--future-packet-count must be positive")
    return args


def main() -> int:
    args = parse_args()
    if args._rebound_health_worker:
        return run_rebound_health_worker(args)
    return run_benchmark(args)


if __name__ == "__main__":
    raise SystemExit(main())
