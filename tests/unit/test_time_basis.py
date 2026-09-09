#!/usr/bin/env python3
"""Focused checks for UTCGregorian time-basis helpers and protocol forwarding."""

from __future__ import annotations

import argparse

from cde2.dashboard.feed import convert_create_bodies
from cde2.runtime.time_basis import normalize_utcgregorian, time_basis_from_epoch, time_basis_from_metadata, utcgregorian_at
from cde2.streams import rails as rails_to_jolt
from cde2.streams import rebound as rebound_to_jolt


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def test_normalization() -> None:
    print("\n-- test_normalization --")
    check(
        normalize_utcgregorian("21 May 2026 00:00:00.123") == "21 May 2026 00:00:00.123",
        "UTCGregorian with fractional seconds is preserved",
    )
    check(
        normalize_utcgregorian("2026-05-21 00:00:00 UTC") == "21 May 2026 00:00:00.000",
        "UTC timestamp normalizes to GMAT UTCGregorian",
    )
    check(
        normalize_utcgregorian("2026-05-21T00:00:00.500Z") == "21 May 2026 00:00:00.500",
        "ISO Z timestamp normalizes to UTCGregorian",
    )


def test_invalid_date_rejected() -> None:
    print("\n-- test_invalid_date_rejected --")
    try:
        normalize_utcgregorian("31 Feb 2026 00:00:00.000")
    except ValueError:
        check(True, "invalid UTCGregorian date is rejected")
    else:
        raise AssertionError("invalid UTCGregorian date should fail")


def test_relative_offset() -> None:
    print("\n-- test_relative_offset --")
    basis = time_basis_from_epoch("21 May 2026 00:00:00.000", source="test")
    check(basis["epoch_utcgregorian"] == "21 May 2026 00:00:00.000", "time_basis stores canonical epoch")
    check(utcgregorian_at(basis, 61.25) == "21 May 2026 00:01:01.250", "relative seconds add to epoch")


def test_metadata_fallback_and_protocol_forwarding() -> None:
    print("\n-- test_metadata_fallback_and_protocol_forwarding --")
    basis = time_basis_from_metadata({"epoch": "2026-05-21 00:00:00 UTC", "et_start_seconds_tdb": 123.0}, source="spice")
    check(basis["epoch_utcgregorian"] == "21 May 2026 00:00:00.000", "legacy metadata epoch becomes time_basis")
    check(basis["epoch_et_seconds_tdb"] == 123.0, "ET seconds are retained")
    init = convert_create_bodies({"type": "create_bodies", "time_basis": basis, "bodies": []})
    check(init["time_basis"] == basis, "create_bodies -> init preserves time_basis")


def test_streamer_create_packets_carry_time_basis_only_on_init() -> None:
    print("\n-- test_streamer_create_packets_carry_time_basis_only_on_init --")
    basis = time_basis_from_epoch("21 May 2026 00:00:00.000", source="test")

    rail_table = type(
        "RailTable",
        (),
        {
            "header": {"units": {"position": "km"}, "time_basis": basis},
            "body_count": 1,
            "bodies": [{"body_id": "earth", "radius": 1.0, "mass_kg": 1.0, "group": "planet"}],
        },
    )()
    rail_args = argparse.Namespace(
        default_radius=1.0,
        radius_scale=1.0,
        object_layer="MOVING",
        position_scale=1.0,
        _time_basis=basis,
    )
    rail_create = rails_to_jolt.create_packet(rail_table, rail_args, [])
    rail_snapshot = rails_to_jolt.snapshot_packet(rail_table, [(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)], 12.0, rail_args, [])
    check(rail_create["time_basis"] == basis, "rail create_bodies includes time_basis")
    check("time_basis" not in rail_snapshot, "rail snapshot keeps only relative time")

    particle = type("Particle", (), {"m": 1.0, "r": 1.0})()
    sim = type("Sim", (), {"G": 1.0, "particles": [particle]})()
    rebound_args = argparse.Namespace(
        object_layer="MOVING",
        default_radius=1.0,
        radius_scale=1.0,
        position_scale=1.0,
        include_static_source=True,
        _input_metadata_units={"position": "km"},
        _body_metadata=[{"body_id": "earth", "display_name": "Earth"}],
        _time_basis=basis,
    )
    rebound_create = rebound_to_jolt.create_packet(sim, rebound_args)
    check(rebound_create["time_basis"] == basis, "REBOUND create_bodies includes time_basis")



def test_native_future_keeps_relative_seconds_with_optional_epoch() -> None:
    import rebound
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.preview import calculate

    sim = rebound.Simulation()
    sim.G = 0
    sim.integrator = "ias15"
    sim.add(m=0, x=1, vy=2)
    sim.t = 5
    flight = FlightDynamics(sim, Units(1000), {"probe": 0})
    flight.register("probe", 0)
    packet = calculate(flight.snapshot(), {"horizon_s": 10, "samples": 3})
    check(packet["times_s"] == [5, 10, 15], "native prediction keeps relative seconds")
    check(packet["tracks_m"]["probe"][-1] == [1000, 20000, 0], "native prediction exports SI positions")

def main() -> None:
    print("=" * 60)
    print("Time basis tests")
    print("=" * 60)
    test_normalization()
    test_invalid_date_rejected()
    test_relative_offset()
    test_metadata_fallback_and_protocol_forwarding()
    test_streamer_create_packets_carry_time_basis_only_on_init()
    test_native_future_keeps_relative_seconds_with_optional_epoch()
    print("\nAll time basis tests passed.")


if __name__ == "__main__":
    main()
