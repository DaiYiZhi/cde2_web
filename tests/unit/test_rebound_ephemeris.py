#!/usr/bin/env python3
"""Tests for precomputed REBOUND ephemeris caches."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from cde2.streams.ephemeris import EphemerisTable, precompute

def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def make_args(input_path: Path, output_path: Path) -> argparse.Namespace:
    return argparse.Namespace(
        input=str(input_path),
        output=str(output_path),
        duration_years=0.0,
        duration_seconds=0.0,
        sample_dt_days=1.0,
        sample_dt_seconds=1.0,
        integrator="ias15",
        gravity="basic",
        gravity_constant=1.0,
        gravity_scale=1.0,
        softening_cm=0.0,
        default_radius_cm=0.0,
        collision_margin_cm=0.0,
        max_collision_warnings=10,
        print_collision_warnings=2,
        progress=0,
    )


def make_collision_cache(temp_root: Path) -> tuple[Path, dict, list[dict]]:
    print("\n-- test_precompute_collision_warning_and_sampling --")
    temp_root.mkdir(parents=True, exist_ok=True)
    input_path = temp_root / "massive_input.json"
    output_path = temp_root / "massive_sources.eph"
    input_path.write_text(
        json.dumps(
            {
                "type": "post_jolt_state",
                "bodies": [
                    {
                        "body_id": "planet_a",
                        "mass_kg": 10.0,
                        "radius_cm": 1.0,
                        "position_cm": [0.0, 0.0, 0.0],
                        "velocity_cm_s": [0.0, 0.0, 0.0],
                    },
                    {
                        "body_id": "planet_b",
                        "mass_kg": 20.0,
                        "radius_cm": 1.0,
                        "position_cm": [1.0, 0.0, 0.0],
                        "velocity_cm_s": [0.0, 0.0, 0.0],
                    },
                    {
                        "body_id": "ship",
                        "mass_kg": 0.0,
                        "position_cm": [5.0, 0.0, 0.0],
                        "velocity_cm_s": [0.0, 0.0, 0.0],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    header = precompute(make_args(input_path, output_path))
    table = EphemerisTable.load(output_path)
    sample = table.sample(0.0)
    return output_path, header, sample


def check_precompute_collision_warning_and_sampling(output_path: Path, header: dict, sample: list[dict]) -> None:
    check(output_path.exists(), "ephemeris cache is written")
    check(header["body_count"] == 2, "only massive bodies are cached")
    check(len(header["collision_warnings"]) == 1, "overlapping massive bodies create a collision warning")
    check([item["body_id"] for item in sample] == ["planet_a", "planet_b"], "sample preserves massive body ids")


def test_precompute_collision_warning_and_sampling(tmp_path: Path) -> None:
    output_path, header, sample = make_collision_cache(tmp_path)
    check_precompute_collision_warning_and_sampling(output_path, header, sample)


def main() -> None:
    print("=" * 60)
    print("REBOUND ephemeris tests")
    print("=" * 60)
    with tempfile.TemporaryDirectory(prefix="cde2-ephemeris-test-") as temporary:
        cache_path, header, sample = make_collision_cache(Path(temporary))
        check_precompute_collision_warning_and_sampling(cache_path, header, sample)
    print("\nAll ephemeris tests passed.")


if __name__ == "__main__":
    main()
