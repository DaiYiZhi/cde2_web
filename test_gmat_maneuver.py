#!/usr/bin/env python3
"""Focused checks for GMAT-backed maneuver helpers."""

from __future__ import annotations

import math

from gmat_maneuver import (
    GMATManeuverError,
    GmatFiniteBurnRequest,
    plan_finite_burn,
)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def test_plan_finite_burn_changes_state_and_mass() -> None:
    print("\n-- test_plan_finite_burn_changes_state_and_mass --")
    request = GmatFiniteBurnRequest(
        body_id="probe",
        x_km=7000.0,
        y_km=0.0,
        z_km=0.0,
        vx_km_s=0.0,
        vy_km_s=7.5,
        vz_km_s=0.0,
        dry_mass_kg=850.0,
        fuel_mass_kg=100.0,
        thrust_n=1000.0,
        isp_s=300.0,
        duration_s=60.0,
        direction=(1.0, 0.0, 0.0),
        axes="VNB",
        samples=4,
        initial_step_s=10.0,
    )
    result = plan_finite_burn(request)
    final = result.final
    initial_speed = math.sqrt(request.vx_km_s**2 + request.vy_km_s**2 + request.vz_km_s**2)
    final_speed = math.sqrt(final.vx_km_s**2 + final.vy_km_s**2 + final.vz_km_s**2)

    check(result.body_id == "probe", "result preserves body id")
    check(len(result.samples) == 4, "result includes requested sample count")
    check(result.samples[0].t_s == 0.0 and result.samples[-1].t_s == 60.0, "samples span burn duration")
    check(final.mass_kg < request.dry_mass_kg + request.fuel_mass_kg, "finite burn consumes fuel mass")
    check(result.fuel_used_kg > 0.0, "fuel_used_kg is positive")
    check(abs(final_speed - initial_speed) > 1.0e-4, "finite burn changes velocity")


def test_plan_finite_burn_rejects_zero_direction() -> None:
    print("\n-- test_plan_finite_burn_rejects_zero_direction --")
    try:
        plan_finite_burn(GmatFiniteBurnRequest(direction=(0.0, 0.0, 0.0)))
    except GMATManeuverError as exc:
        check("direction" in str(exc), "zero direction is rejected")
    else:
        raise AssertionError("zero direction should fail")


def main() -> None:
    print("=" * 60)
    print("GMAT maneuver tests")
    print("=" * 60)
    test_plan_finite_burn_changes_state_and_mass()
    test_plan_finite_burn_rejects_zero_direction()
    print("\nAll GMAT maneuver tests passed.")


if __name__ == "__main__":
    main()
