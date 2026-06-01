#!/usr/bin/env python3
"""Runtime checks for GMAT-sampled dynamic overlay burns."""

from __future__ import annotations

import rails_to_jolt
from gmat_maneuver import GmatFiniteBurnResult, GmatFiniteBurnSample


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def test_active_burn_interpolates_and_completes() -> None:
    print("\n-- test_active_burn_interpolates_and_completes --")
    body = {
        "source_index": 5,
        "body_id": "probe_1",
        "state": (0.0, 0.0, 0.0, 1.0, 0.0, 0.0),
        "t0": 0.0,
        "tags": {"group": "probe", "dynamic": True, "rail_overlay": True},
        "active_burn": {
            "burn_id": "burn_test",
            "start_t": 10.0,
            "end_t": 20.0,
            "fuel_used_kg": 2.5,
            "final_mass_kg": 947.5,
            "samples": [
                {"t_s": 0.0, "x": 10.0, "y": 0.0, "z": 0.0, "vx": 1.0, "vy": 0.0, "vz": 0.0, "mass_kg": 950.0},
                {"t_s": 10.0, "x": 30.0, "y": 10.0, "z": 0.0, "vx": 3.0, "vy": 1.0, "vz": 0.0, "mass_kg": 947.5},
            ],
        },
    }
    mid = rails_to_jolt.dynamic_state_at(body, 15.0)
    check(mid == (20.0, 5.0, 0.0, 2.0, 0.5, 0.0), "active burn state is interpolated")
    packets = rails_to_jolt.active_burn_packets([body], 20.0)
    check(len(packets) == 1, "completion packet is emitted")
    check(packets[0]["type"] == "maneuver_complete", "completion packet type is maneuver_complete")
    check("active_burn" not in body, "active burn is cleared")
    check(body["state"] == (30.0, 10.0, 0.0, 3.0, 1.0, 0.0), "final state is written back")
    check(body["tags"].get("maneuver_last_mass_kg") == 947.5, "final mass is retained in tags")


def test_maneuver_rejects_rail_body() -> None:
    print("\n-- test_maneuver_rejects_rail_body --")

    class Table:
        body_count = 1
        bodies = [{"body_id": "earth"}]

    packet = rails_to_jolt.maneuver_plan_packet(
        Table(),
        type("Args", (), {"position_scale": 1.0})(),
        {"type": "command", "command": "commit_finite_burn", "source_index": 0, "body_id": "earth"},
        [],
        0.0,
    )
    check(packet is not None, "rail body rejection returns a packet")
    check(packet["type"] == "maneuver_commit", "rejection matches commit command")
    check(packet["ok"] is False, "rail body commit is rejected")


def test_preview_and_commit_with_stubbed_gmat() -> None:
    print("\n-- test_preview_and_commit_with_stubbed_gmat --")

    class Table:
        body_count = 1
        bodies = [{"body_id": "earth"}]

    body = {
        "source_index": 1,
        "body_id": "probe_1",
        "state": (1.0, 2.0, 3.0, 0.1, 0.2, 0.3),
        "t0": 5.0,
        "tags": {"group": "probe", "dynamic": True, "rail_overlay": True},
    }
    args = type("Args", (), {"position_scale": 1.0})()

    def fake_plan(request):
        return GmatFiniteBurnResult(
            body_id=request.body_id,
            central_body=request.central_body,
            coordinate_system=request.coordinate_system or "EarthMJ2000Eq",
            axes=request.axes,
            duration_s=request.duration_s,
            thrust_n=request.thrust_n,
            isp_s=request.isp_s,
            fuel_used_kg=1.25,
            samples=[
                GmatFiniteBurnSample(0.0, 0.00001, 0.00002, 0.00003, 0.000001, 0.000002, 0.000003, 950.0),
                GmatFiniteBurnSample(request.duration_s, 0.00002, 0.00003, 0.00004, 0.000002, 0.000003, 0.000004, 948.75),
            ],
        )

    previous = rails_to_jolt.plan_finite_burn
    rails_to_jolt.plan_finite_burn = fake_plan
    try:
        preview = rails_to_jolt.maneuver_plan_packet(
            Table(),
            args,
            {"type": "command", "command": "plan_finite_burn", "source_index": 1, "duration_s": 10.0, "samples": 2},
            [body],
            5.0,
        )
        check(preview["type"] == "maneuver_plan" and preview["ok"] is True, "preview returns ok maneuver_plan")
        check("active_burn" not in body, "preview does not mutate runtime state")

        commit = rails_to_jolt.maneuver_plan_packet(
            Table(),
            args,
            {
                "type": "command",
                "command": "commit_finite_burn",
                "source_index": 1,
                "duration_s": 10.0,
                "samples": 2,
                "burn_id": "burn_stub",
            },
            [body],
            5.0,
        )
        check(commit["type"] == "maneuver_commit" and commit["ok"] is True, "commit returns ok maneuver_commit")
        check(body["active_burn"]["burn_id"] == "burn_stub", "commit stores active burn")
        check(body["active_burn"]["end_t"] == 15.0, "commit stores end time")
        check(len(body["active_burn"]["samples"]) == 2, "commit stores GMAT samples")
    finally:
        rails_to_jolt.plan_finite_burn = previous


def test_completed_burn_can_resume_constant_backend_after_end() -> None:
    print("\n-- test_completed_burn_can_resume_constant_backend_after_end --")
    body = {
        "source_index": 5,
        "body_id": "probe_1",
        "state": (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        "t0": 0.0,
        "tags": {"group": "probe", "dynamic": True, "rail_overlay": True},
        "active_burn": {
            "burn_id": "burn_resume",
            "start_t": 0.0,
            "end_t": 10.0,
            "samples": [
                {"t_s": 0.0, "x": 0.0, "y": 0.0, "z": 0.0, "vx": 0.0, "vy": 0.0, "vz": 0.0},
                {"t_s": 10.0, "x": 100.0, "y": 0.0, "z": 0.0, "vx": 10.0, "vy": 0.0, "vz": 0.0},
            ],
        },
    }
    packets = rails_to_jolt.active_burn_packets([body], 12.0)
    rails_to_jolt.advance_dynamic_bodies_constant([body], 12.0)
    check(len(packets) == 1, "completion is emitted after crossing burn end")
    check(body["state"] == (120.0, 0.0, 0.0, 10.0, 0.0, 0.0), "post-burn propagation resumes from final state")


def main() -> None:
    print("=" * 60)
    print("Maneuver runtime tests")
    print("=" * 60)
    test_active_burn_interpolates_and_completes()
    test_maneuver_rejects_rail_body()
    test_preview_and_commit_with_stubbed_gmat()
    test_completed_burn_can_resume_constant_backend_after_end()
    print("\nAll maneuver runtime tests passed.")


if __name__ == "__main__":
    main()
