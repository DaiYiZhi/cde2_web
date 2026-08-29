#!/usr/bin/env python3
"""Focused checks for GMAT-backed maneuver helpers."""

from __future__ import annotations

import math
import os
from pathlib import Path

from cde2.gmat_bridge.maneuver import (
    GMATManeuverError,
    GmatFiniteBurnRequest,
    finite_burn_required_fuel_kg,
    plan_finite_burn,
    plan_finite_burn_subprocess,
)


_CONFIGURED_GMAT_DIR = os.environ.get("CDE2_GMAT_DIR", "").strip()
if not _CONFIGURED_GMAT_DIR:
    raise RuntimeError(
        "CDE2_GMAT_DIR is required; run this Windows-only suite through "
        ".\\cde2.ps1 test so the locked GMAT worker supplies R2026a"
    )
GMAT_DIR = Path(_CONFIGURED_GMAT_DIR).resolve()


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
    result = plan_finite_burn(request, gmat_dir=GMAT_DIR)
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
        plan_finite_burn(
            GmatFiniteBurnRequest(direction=(0.0, 0.0, 0.0)),
            gmat_dir=GMAT_DIR,
        )
    except GMATManeuverError as exc:
        check("direction" in str(exc), "zero direction is rejected")
    else:
        raise AssertionError("zero direction should fail")


def test_plan_finite_burn_subprocess_handles_probe_y_direction() -> None:
    print("\n-- test_plan_finite_burn_subprocess_handles_probe_y_direction --")
    request = GmatFiniteBurnRequest(
        body_id="probe_1",
        dry_mass_kg=850.0,
        fuel_mass_kg=10.0,
        thrust_n=70.0,
        isp_s=1500.0,
        duration_s=10.0,
        direction=(0.0, 1.0, 0.0),
        samples=3,
    )
    result = plan_finite_burn_subprocess(request, gmat_dir=GMAT_DIR, timeout=120.0)

    check(result.body_id == "probe_1", "subprocess result preserves probe body id")
    check(len(result.samples) == 3, "subprocess returns requested samples")
    check(result.fuel_used_kg > 0.0, "subprocess finite burn consumes fuel")


def test_plan_finite_burn_rejects_insufficient_fuel_before_gmat() -> None:
    print("\n-- test_plan_finite_burn_rejects_insufficient_fuel_before_gmat --")
    request = GmatFiniteBurnRequest(fuel_mass_kg=0.0, thrust_n=10.0, isp_s=300.0, duration_s=1.0)
    try:
        plan_finite_burn(request, gmat_dir=GMAT_DIR)
    except GMATManeuverError as exc:
        check("insufficient fuel" in str(exc), "insufficient fuel is rejected before GMAT propagation")
    else:
        raise AssertionError("insufficient fuel should fail")


def test_plan_finite_burn_rejects_degenerate_vnb_axes() -> None:
    print("\n-- test_plan_finite_burn_rejects_degenerate_vnb_axes --")
    request = GmatFiniteBurnRequest(vx_km_s=0.0, vy_km_s=0.0, vz_km_s=0.0, fuel_mass_kg=10.0)
    try:
        plan_finite_burn(request, gmat_dir=GMAT_DIR)
    except GMATManeuverError as exc:
        check("axes require a non-zero" in str(exc), "degenerate VNB axes are rejected before GMAT initialization")
    else:
        raise AssertionError("degenerate VNB axes should fail")


def test_finite_burn_required_fuel() -> None:
    print("\n-- test_finite_burn_required_fuel --")
    request = GmatFiniteBurnRequest(thrust_n=10.0, isp_s=300.0, duration_s=1.0)
    check(abs(finite_burn_required_fuel_kg(request) - 0.0033978933) < 1.0e-9, "required fuel uses thrust over Isp*g0")


def main() -> None:
    print("=" * 60)
    print("GMAT maneuver tests")
    print("=" * 60)
    test_plan_finite_burn_changes_state_and_mass()
    test_plan_finite_burn_rejects_zero_direction()
    test_plan_finite_burn_subprocess_handles_probe_y_direction()
    test_plan_finite_burn_rejects_insufficient_fuel_before_gmat()
    test_plan_finite_burn_rejects_degenerate_vnb_axes()
    test_finite_burn_required_fuel()
    print("\nAll GMAT maneuver tests passed.")


if __name__ == "__main__":
    main()
