#!/usr/bin/env python3
"""Tests for precomputed REBOUND ephemeris caches."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rebound_ephemeris import EphemerisTable, precompute
from rebound_unreal_bridge import EphemerisEngine, handle_packet


ROOT = Path(__file__).resolve().parent
TEMP = ROOT / "temp" / "ephemeris-tests"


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


def make_collision_cache() -> tuple[Path, dict, list[dict]]:
    print("\n-- test_precompute_collision_warning_and_sampling --")
    TEMP.mkdir(parents=True, exist_ok=True)
    input_path = TEMP / "massive_input.json"
    output_path = TEMP / "massive_sources.eph"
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


def test_precompute_collision_warning_and_sampling() -> None:
    output_path, header, sample = make_collision_cache()
    check_precompute_collision_warning_and_sampling(output_path, header, sample)


def check_ephemeris_engine_response(cache_path: Path) -> None:
    print("\n-- test_ephemeris_engine_response --")
    args = argparse.Namespace(
        engine="ephemeris",
        ephemeris_cache=str(cache_path),
        default_dt=0.0,
        gravity_constant=1.0,
        gravity_scale=1.0,
        softening_cm=0.0,
        response_state="auto",
    )
    args._orbital_engine = EphemerisEngine(args)
    response = handle_packet(
        {
            "type": "post_jolt_state",
            "sequence": 11,
            "fixed_dt": 0.0,
            "sim_time_seconds": 0.0,
            "bodies": [
                {"body_id": "planet_a", "mass_kg": 10.0, "position_cm": [0, 0, 0], "velocity_cm_s": [0, 0, 0]},
                {"body_id": "ship", "mass_kg": 0.0, "position_cm": [5, 0, 0], "velocity_cm_s": [0, 0, 0]},
            ],
        },
        args,
    )
    bodies = {body["body_id"]: body for body in response["bodies"]}
    check(response["engine"] == "ephemeris", "response is served by ephemeris engine")
    check(bodies["ship"]["acceleration_cm_s2"][0] < 0.0, "massless ship receives cached-source gravity")
    check("position_cm" in bodies["planet_a"], "cached massive body returns authoritative state")
    check("position_cm" not in bodies["ship"], "uncached massless body only returns acceleration")


def test_ephemeris_engine_response() -> None:
    cache_path, _, _ = make_collision_cache()
    check_ephemeris_engine_response(cache_path)


def main() -> None:
    print("=" * 60)
    print("REBOUND ephemeris tests")
    print("=" * 60)
    cache_path, header, sample = make_collision_cache()
    check_precompute_collision_warning_and_sampling(cache_path, header, sample)
    check_ephemeris_engine_response(cache_path)
    print("\nAll ephemeris tests passed.")


if __name__ == "__main__":
    main()
