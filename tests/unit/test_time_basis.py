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


def test_rebound_gmat_future_uses_derived_epoch() -> None:
    print("\n-- test_rebound_gmat_future_uses_derived_epoch --")

    class Particle:
        def __init__(self, x, y, z, vx, vy, vz, m=1.0):
            self.x = x
            self.y = y
            self.z = z
            self.vx = vx
            self.vy = vy
            self.vz = vz
            self.m = m
            self.r = 1.0

    class Sim:
        def __init__(self):
            self.t = 5.0
            self.particles = [
                Particle(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 5.0),
                Particle(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0),
            ]

        def copy(self):
            clone = Sim()
            clone.t = self.t
            return clone

        def integrate(self, t):
            self.t = t

    seen_epochs = []
    previous = rebound_to_jolt.bridge_client_from_args

    class FakeBridgeClient:
        def predict_point_mass_relative(self, states, horizon, samples, **kwargs):
            seen_epochs.append(kwargs.get("epoch"))
            return {state.source_index: [(0.0, 0.0, 0.0) for _ in range(samples)] for state in states}

    rebound_to_jolt.bridge_client_from_args = lambda args: FakeBridgeClient()
    try:
        args = argparse.Namespace(
            future_horizon=10.0,
            future_samples=3,
            future_max_points=100,
            include_static_source=True,
            future_gmat_units="km",
            _input_metadata_units={"position": "km"},
            future_gmat_central_index=0,
            future_gmat_central_body="Earth",
            future_gmat_coordinate_system="",
            future_gmat_dir="",
            future_gmat_accuracy=1.0e-10,
            future_gmat_epoch="01 Jan 2026 00:00:00.000",
            future_gmat_groups="probe",
            position_scale=1.0,
            _body_metadata=[
                {"body_id": "earth", "display_name": "Earth", "tags": {"group": "planet"}},
                {"body_id": "probe_1", "display_name": "Probe", "tags": {"group": "probe"}},
            ],
            _time_basis=time_basis_from_epoch("21 May 2026 00:00:00.000"),
        )
        packet = rebound_to_jolt.gmat_future_trails_packet(Sim(), args)
        check(packet["source"] == "gmat", "GMAT future packet is produced")
        check(seen_epochs == ["21 May 2026 00:00:05.000"], "GMAT future uses time_basis plus current t")
    finally:
        rebound_to_jolt.bridge_client_from_args = previous


def main() -> None:
    print("=" * 60)
    print("Time basis tests")
    print("=" * 60)
    test_normalization()
    test_invalid_date_rejected()
    test_relative_offset()
    test_metadata_fallback_and_protocol_forwarding()
    test_streamer_create_packets_carry_time_basis_only_on_init()
    test_rebound_gmat_future_uses_derived_epoch()
    print("\nAll time basis tests passed.")


if __name__ == "__main__":
    main()
