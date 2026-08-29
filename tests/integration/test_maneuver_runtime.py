#!/usr/bin/env python3
"""Runtime checks for GMAT-sampled dynamic overlay burns."""

from __future__ import annotations

import argparse
import copy
import sys
import threading
import time

from cde2.streams import rails as rails_to_jolt
from cde2.streams import rebound as rebound_to_jolt
from cde2.gmat_bridge.maneuver import (
    GmatFiniteBurnRequest,
    GmatFiniteBurnResult,
    GmatFiniteBurnSample,
    finite_burn_request_from_dict,
    finite_burn_request_to_dict,
    finite_burn_result_from_dict,
    finite_burn_result_to_dict,
)
from cde2.runtime.time_basis import time_basis_from_epoch


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


class _ManeuverWorkerTable:
    body_count = 1
    bodies = [{"body_id": "earth"}]

    def sample(self, _t):
        return [(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)]


def _maneuver_worker_body() -> dict:
    return {
        "source_index": 1,
        "body_id": "async_probe",
        "state": (700000000.0, 0.0, 0.0, 0.0, 750000.0, 0.0),
        "t0": 5.0,
        "mass_kg": 950.0,
        "fuel_kg": 100.0,
        "tags": {
            "group": "probe",
            "dynamic": True,
            "rail_overlay": True,
            "maneuver_dry_mass_kg": 850.0,
            "maneuver_fuel_mass_kg": 100.0,
            "maneuver_generation": 7,
            "unrelated_runtime_tag": {"preserve": [1, 2, 3]},
        },
    }


def _maneuver_worker_command() -> dict:
    return {
        "type": "command",
        "command": "commit_finite_burn",
        "source_index": 1,
        "body_id": "async_probe",
        "duration_s": 10.0,
        "samples": 2,
        "dry_mass_kg": 850.0,
        "fuel_mass_kg": 100.0,
        "burn_id": "async_burn",
    }


def _successful_worker_result(request: GmatFiniteBurnRequest) -> GmatFiniteBurnResult:
    initial_mass = request.dry_mass_kg + request.fuel_mass_kg
    fuel_used = 1.25
    return GmatFiniteBurnResult(
        body_id=request.body_id,
        central_body=request.central_body,
        coordinate_system=request.coordinate_system or "EarthMJ2000Eq",
        axes=request.axes,
        duration_s=request.duration_s,
        thrust_n=request.thrust_n,
        isp_s=request.isp_s,
        fuel_used_kg=fuel_used,
        samples=[
            GmatFiniteBurnSample(
                0.0,
                request.x_km,
                request.y_km,
                request.z_km,
                request.vx_km_s,
                request.vy_km_s,
                request.vz_km_s,
                initial_mass,
            ),
            GmatFiniteBurnSample(
                request.duration_s,
                request.x_km + 1.0,
                request.y_km + 0.5,
                request.z_km,
                request.vx_km_s + 0.01,
                request.vy_km_s,
                request.vz_km_s,
                initial_mass - fuel_used,
            ),
        ],
    )


class _BlockingManeuverBackend:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.started = threading.Event()
        self.release = threading.Event()
        self.state_tokens: list[str] = []

    def plan_finite_burn(self, request, *, state_token=""):
        self.state_tokens.append(state_token)
        self.started.set()
        if not self.release.wait(timeout=5.0):
            raise TimeoutError("test backend was not released")
        if self.error is not None:
            raise self.error
        return _successful_worker_result(request)


def _maneuver_worker_args(backend: _BlockingManeuverBackend) -> argparse.Namespace:
    return argparse.Namespace(
        position_scale=1.0,
        _time_basis=time_basis_from_epoch("21 May 2026 00:00:00.000"),
        _gmat_backend=backend,
    )


def _wait_for_worker_packet(
    worker: rails_to_jolt.ManeuverWorker,
    table: _ManeuverWorkerTable,
    args: argparse.Namespace,
    bodies: list[dict],
    current_t: float,
) -> dict:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        packet = worker.pop_ready(table, args, bodies, current_t)
        if packet is not None:
            return packet
        time.sleep(0.005)
    raise AssertionError("timed out waiting for ManeuverWorker result")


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

        def sample(self, _t):
            return [(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)]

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

        def sample(self, _t):
            return [(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)]

    body = {
        "source_index": 1,
        "body_id": "probe_1",
        "state": (1.0, 2.0, 3.0, 0.1, 0.2, 0.3),
        "t0": 5.0,
        "tags": {"group": "probe", "dynamic": True, "rail_overlay": True},
    }
    args = type("Args", (), {"position_scale": 1.0, "_time_basis": time_basis_from_epoch("21 May 2026 00:00:00.000")})()
    seen_epochs = []

    def fake_plan(request, **_kwargs):
        seen_epochs.append(request.epoch)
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

    previous = rails_to_jolt.plan_finite_burn_subprocess
    rails_to_jolt.plan_finite_burn_subprocess = fake_plan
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
        check(commit["remaining_fuel_kg"] == 98.75, "commit returns remaining fuel")
        check(body["tags"]["maneuver_fuel_mass_kg"] == 98.75, "commit stores remaining fuel in tags")
        check(seen_epochs == ["21 May 2026 00:00:05.000", "21 May 2026 00:00:05.000"], "GMAT requests use time_basis plus current t")
        check(commit["start_utcgregorian"] == "21 May 2026 00:00:05.000", "commit reports absolute start UTCGregorian")
        check(commit["end_utcgregorian"] == "21 May 2026 00:00:15.000", "commit reports absolute end UTCGregorian")
    finally:
        rails_to_jolt.plan_finite_burn_subprocess = previous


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


def test_active_burn_clone_is_independent() -> None:
    print("\n-- test_active_burn_clone_is_independent --")
    body = {
        "source_index": 5,
        "body_id": "probe_1",
        "state": (0.0, 0.0, 0.0, 1.0, 0.0, 0.0),
        "t0": 0.0,
        "tags": {"group": "probe", "dynamic": True, "rail_overlay": True},
        "active_burn": {
            "burn_id": "burn_clone",
            "start_t": 0.0,
            "end_t": 10.0,
            "samples": [
                {"t_s": 0.0, "x": 0.0, "y": 0.0, "z": 0.0, "vx": 1.0, "vy": 0.0, "vz": 0.0},
            ],
        },
    }
    clone = rails_to_jolt.clone_dynamic_bodies([body])[0]
    clone["active_burn"]["samples"][0]["x"] = 99.0
    clone["tags"]["group"] = "debris"
    check(body["active_burn"]["samples"][0]["x"] == 0.0, "active burn samples are deep-copied")
    check(body["tags"]["group"] == "probe", "tags remain independent")
    check(rails_to_jolt.any_active_burn([body]) is True, "active burn detection is true")
    body.pop("active_burn")
    check(rails_to_jolt.any_active_burn([body]) is False, "active burn detection is false")


def test_gmat_maneuver_json_round_trip() -> None:
    print("\n-- test_gmat_maneuver_json_round_trip --")
    request = GmatFiniteBurnRequest(
        body_id="probe_1",
        x_km=1.0,
        y_km=2.0,
        z_km=3.0,
        vx_km_s=4.0,
        vy_km_s=5.0,
        vz_km_s=6.0,
        direction=(0.0, 1.0, 0.0),
        samples=3,
    )
    request_round_trip = finite_burn_request_from_dict(finite_burn_request_to_dict(request))
    check(request_round_trip == request, "finite-burn request JSON round-trips")
    result = GmatFiniteBurnResult(
        body_id="probe_1",
        central_body="Earth",
        coordinate_system="EarthMJ2000Eq",
        axes="VNB",
        duration_s=10.0,
        thrust_n=1000.0,
        isp_s=300.0,
        fuel_used_kg=1.5,
        samples=[
            GmatFiniteBurnSample(0.0, 1.0, 2.0, 3.0, 0.1, 0.2, 0.3, 950.0),
            GmatFiniteBurnSample(10.0, 2.0, 3.0, 4.0, 0.2, 0.3, 0.4, 948.5),
        ],
    )
    result_round_trip = finite_burn_result_from_dict(finite_burn_result_to_dict(result))
    check(result_round_trip == result, "finite-burn result JSON round-trips")


def test_second_burn_uses_saved_remaining_fuel() -> None:
    print("\n-- test_second_burn_uses_saved_remaining_fuel --")

    class Table:
        body_count = 1
        bodies = [{"body_id": "earth"}]

        def sample(self, _t):
            return [(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)]

    body = {
        "source_index": 1,
        "body_id": "probe_1",
        "state": (700000000.0, 0.0, 0.0, 0.0, 750000.0, 0.0),
        "t0": 0.0,
        "tags": {"group": "probe", "dynamic": True, "rail_overlay": True, "maneuver_fuel_mass_kg": 1.0},
    }
    args = type(
        "Args",
        (),
        {
            "position_scale": 1.0,
            "_time_basis": time_basis_from_epoch("21 May 2026 00:00:00.000"),
        },
    )()
    seen_fuel = []

    def fake_plan(request, **_kwargs):
        seen_fuel.append(request.fuel_mass_kg)
        return GmatFiniteBurnResult(
            body_id=request.body_id,
            central_body=request.central_body,
            coordinate_system=request.coordinate_system or "EarthMJ2000Eq",
            axes=request.axes,
            duration_s=request.duration_s,
            thrust_n=request.thrust_n,
            isp_s=request.isp_s,
            fuel_used_kg=0.25,
            samples=[
                GmatFiniteBurnSample(0.0, 7000.0, 0.0, 0.0, 0.0, 7.5, 0.0, 851.0),
                GmatFiniteBurnSample(request.duration_s, 7000.0, 7.5, 0.0, 0.1, 7.5, 0.0, 850.75),
            ],
        )

    previous = rails_to_jolt.plan_finite_burn_subprocess
    rails_to_jolt.plan_finite_burn_subprocess = fake_plan
    try:
        packet = rails_to_jolt.maneuver_plan_packet(
            Table(),
            args,
            {
                "type": "command",
                "command": "commit_finite_burn",
                "source_index": 1,
                "fuel_mass_kg": 100.0,
                "dry_mass_kg": 850.0,
                "duration_s": 1.0,
                "samples": 2,
            },
            [body],
            0.0,
        )
        check(packet["ok"] is True, "second burn commit succeeds")
        check(seen_fuel == [1.0], "saved remaining fuel overrides stale command fuel")
        check(packet["remaining_fuel_kg"] == 0.75, "second burn reports updated remaining fuel")
    finally:
        rails_to_jolt.plan_finite_burn_subprocess = previous


def test_maneuver_worker_rejects_mismatched_bridge_state_token() -> None:
    print("\n-- test_maneuver_worker_rejects_mismatched_bridge_state_token --")
    table = _ManeuverWorkerTable()
    body = _maneuver_worker_body()
    bodies = [body]
    command = _maneuver_worker_command()
    backend = _BlockingManeuverBackend(
        rails_to_jolt.BridgeClientError(
            "state_token_mismatch",
            "response state_token does not match request",
            status=409,
            retryable=False,
        )
    )
    args = _maneuver_worker_args(backend)
    expected_token = rails_to_jolt.maneuver_state_token(table, args, command, bodies, 5.0)
    before = copy.deepcopy(body)
    worker = rails_to_jolt.ManeuverWorker()
    try:
        check(worker.request(table, args, command, bodies, 5.0), "mismatched-token burn is queued")
        check(backend.started.wait(timeout=2.0), "bridge receives the finite-burn request")
        check(backend.state_tokens == [expected_token], "worker sends the WSL-owned state token")
        backend.release.set()
        packet = _wait_for_worker_packet(worker, table, args, bodies, 5.25)
    finally:
        backend.release.set()
        worker.close()

    check(packet["ok"] is False and packet["code"] == "stale_result", "bridge token mismatch is normalized to stale_result")
    check(packet.get("details", {}).get("bridge_code") == "state_token_mismatch", "failure retains the bridge machine code")
    check(body == before, "token mismatch leaves body, tags, mass, fuel, and generation exactly unchanged")


def test_maneuver_worker_rejects_generation_change_while_pending() -> None:
    print("\n-- test_maneuver_worker_rejects_generation_change_while_pending --")
    table = _ManeuverWorkerTable()
    body = _maneuver_worker_body()
    bodies = [body]
    command = _maneuver_worker_command()
    backend = _BlockingManeuverBackend()
    args = _maneuver_worker_args(backend)
    worker = rails_to_jolt.ManeuverWorker()
    try:
        check(worker.request(table, args, command, bodies, 5.0), "generation-race burn is queued")
        check(backend.started.wait(timeout=2.0), "finite-burn request is hanging in the backend")
        body["tags"]["maneuver_generation"] = 8
        externally_changed = copy.deepcopy(body)
        backend.release.set()
        packet = _wait_for_worker_packet(worker, table, args, bodies, 5.5)
    finally:
        backend.release.set()
        worker.close()

    check(packet["ok"] is False and packet["code"] == "stale_result", "generation change rejects the delayed result")
    check(body == externally_changed, "stale worker does not overwrite the externally advanced generation or any body state")
    check("active_burn" not in body, "generation race does not install an active burn")


def test_maneuver_worker_rejects_body_state_change_while_pending() -> None:
    print("\n-- test_maneuver_worker_rejects_body_state_change_while_pending --")
    table = _ManeuverWorkerTable()
    body = _maneuver_worker_body()
    bodies = [body]
    command = _maneuver_worker_command()
    backend = _BlockingManeuverBackend()
    args = _maneuver_worker_args(backend)
    worker = rails_to_jolt.ManeuverWorker()
    try:
        check(worker.request(table, args, command, bodies, 5.0), "state-race burn is queued")
        check(backend.started.wait(timeout=2.0), "finite-burn request is hanging in the backend")
        body["state"] = (700100000.0, 0.0, 0.0, 0.0, 750000.0, 0.0)
        body["t0"] = 5.25
        externally_changed = copy.deepcopy(body)
        backend.release.set()
        packet = _wait_for_worker_packet(worker, table, args, bodies, 5.25)
    finally:
        backend.release.set()
        worker.close()

    check(packet["ok"] is False and packet["code"] == "stale_result", "body state change rejects the delayed result")
    check(body == externally_changed, "stale worker preserves the externally advanced body bit-for-bit")
    check(body["tags"]["maneuver_generation"] == 7, "state-token rejection does not mutate generation")
    check("active_burn" not in body, "state race does not install an active burn")


def test_maneuver_worker_bridge_failures_preserve_runtime_state() -> None:
    print("\n-- test_maneuver_worker_bridge_failures_preserve_runtime_state --")
    failures = (
        ("bridge_unreachable", 503, "GMAT bridge is offline"),
        ("bridge_timeout", 504, "GMAT bridge calculation timed out"),
    )
    for code, status, message in failures:
        table = _ManeuverWorkerTable()
        body = _maneuver_worker_body()
        bodies = [body]
        command = _maneuver_worker_command()
        backend = _BlockingManeuverBackend(
            rails_to_jolt.BridgeClientError(
                code,
                message,
                status=status,
                retryable=True,
                details={"operation": "finite_burn"},
            )
        )
        args = _maneuver_worker_args(backend)
        before = copy.deepcopy(body)
        worker = rails_to_jolt.ManeuverWorker()
        try:
            check(worker.request(table, args, command, bodies, 5.0), f"{code} burn is queued")
            check(backend.started.wait(timeout=2.0), f"{code} reaches the backend")
            backend.release.set()
            packet = _wait_for_worker_packet(worker, table, args, bodies, 5.25)
        finally:
            backend.release.set()
            worker.close()

        check(packet["ok"] is False and packet["type"] == "maneuver_commit", f"{code} returns a structured commit failure")
        check(packet["code"] == code and packet["http_status"] == status, f"{code} preserves code and HTTP status")
        check(packet["retryable"] is True, f"{code} preserves retryable metadata")
        check(body == before, f"{code} leaves all runtime state exactly unchanged")


def test_maneuver_worker_commits_only_matching_token_and_generation() -> None:
    print("\n-- test_maneuver_worker_commits_only_matching_token_and_generation --")
    table = _ManeuverWorkerTable()
    body = _maneuver_worker_body()
    bodies = [body]
    command = _maneuver_worker_command()
    backend = _BlockingManeuverBackend()
    args = _maneuver_worker_args(backend)
    expected_token = rails_to_jolt.maneuver_state_token(table, args, command, bodies, 5.0)
    worker = rails_to_jolt.ManeuverWorker()
    try:
        check(worker.request(table, args, command, bodies, 5.0), "matching burn is queued")
        check(backend.started.wait(timeout=2.0), "matching request reaches the backend")
        check(worker._thread is not None and worker._thread.daemon, "finite-burn transport thread cannot hold process shutdown open")
        check(backend.state_tokens == [expected_token], "successful bridge call uses the exact expected state token")
        check(body["tags"]["maneuver_generation"] == 7, "generation remains stable while result is pending")
        backend.release.set()
        deadline = time.monotonic() + 2.0
        while worker._pending is not None and not worker._pending.done() and time.monotonic() < deadline:
            time.sleep(0.005)
        check(worker._pending is not None and worker._pending.done(), "completed result is ready before the main-thread pop")
        check(not worker.request(table, args, command, bodies, 5.25), "completed unpopped result retains the single worker slot")
        packet = _wait_for_worker_packet(worker, table, args, bodies, 5.25)
    finally:
        backend.release.set()
        worker.close()

    check(packet["ok"] is True and packet["type"] == "maneuver_commit", "matching result publishes the existing maneuver_commit packet")
    check(packet["schema"] == "cde2.maneuver_commit.v1", "successful async commit keeps the public maneuver schema")
    check(body["active_burn"]["burn_id"] == "async_burn", "matching result installs the calculated active burn")
    check(body["tags"]["maneuver_generation"] == 8, "successful commit advances maneuver generation once")
    check(body["tags"]["maneuver_fuel_mass_kg"] == 98.75, "successful commit stores calculated remaining fuel")
    check(body["mass_kg"] == 950.0 and body["fuel_kg"] == 100.0, "unowned top-level mass and fuel fields are not overwritten")


def test_dynamic_future_samples_survive_large_rail_scene() -> None:
    print("\n-- test_dynamic_future_samples_survive_large_rail_scene --")

    class FakeStates:
        def __init__(self, t: float) -> None:
            self.t = float(t)

        def __getitem__(self, index: int):
            return (float(index), self.t, 0.0, 0.0, 0.0, 0.0)

    class Table:
        body_count = 12000
        header = {"duration_seconds": 7200.0}
        bodies = [{"body_id": f"rail_{i}", "mass_kg": 0.0} for i in range(body_count)]
        bodies[3]["body_id"] = "earth"

        def sample(self, t):
            return FakeStates(t)

    args = argparse.Namespace(
        future_horizon=5400.0,
        future_samples=720,
        future_max_points=24000,
        future_workers=1,
        position_scale=1.0,
        dynamic_backend="constant",
        dynamic_gravity=False,
    )
    body = {
        "source_index": Table.body_count,
        "body_id": "leo_probe",
        "state": (7000.0, 0.0, 0.0, 0.0, 7.5, 0.0),
        "t0": 0.0,
        "tags": {"group": "probe", "dynamic": True, "rail_overlay": True, "frame_idx": 3},
    }

    packet = rails_to_jolt.future_trails_packet(Table(), 0.0, args, [body])
    trails = {trail["idx"]: trail for trail in packet["trails"]}
    check(packet["dynamic_samples"] == 720, "dynamic future sample count is not capped by rail body count")
    check(len(trails[Table.body_count]["points"]) == 720, "dynamic LEO future trail keeps requested resolution")
    check(len(trails[3]["points"]) == 720, "dynamic reference rail body keeps matching resolution")
    check(0 not in trails, "background rail future trails are dropped when the point budget is exhausted")


def test_runtime_parsers_keep_bridge_timeout_and_fallback_defaults() -> None:
    print("\n-- test_runtime_parsers_keep_bridge_timeout_and_fallback_defaults --")
    previous_argv = sys.argv
    try:
        sys.argv = ["cde2.streams.rebound"]
        rebound_args = rebound_to_jolt.parse_args()
        check(rebound_args.gmat_future_fallback == "native", "REBOUND defaults to native GMAT future fallback")
        check(rebound_args.gmat_finite_burn_timeout == 180.0, "REBOUND finite-burn timeout has a numeric default")

        sys.argv = ["cde2.streams.rails"]
        rails_args = rails_to_jolt.parse_args()
        check(rails_args.gmat_future_fallback == "native", "rails defaults to native GMAT future fallback")
        check(rails_args.gmat_finite_burn_timeout == 180.0, "rails finite-burn timeout has a numeric default")

        sys.argv = ["cde2.streams.rebound", "--no-future-gmat-fallback"]
        disabled = rebound_to_jolt.parse_args()
        check(disabled.gmat_future_fallback == "disabled", "legacy no-fallback flag remains deterministic")
    finally:
        sys.argv = previous_argv


def main() -> None:
    print("=" * 60)
    print("Maneuver runtime tests")
    print("=" * 60)
    test_active_burn_interpolates_and_completes()
    test_maneuver_rejects_rail_body()
    test_preview_and_commit_with_stubbed_gmat()
    test_completed_burn_can_resume_constant_backend_after_end()
    test_active_burn_clone_is_independent()
    test_gmat_maneuver_json_round_trip()
    test_second_burn_uses_saved_remaining_fuel()
    test_maneuver_worker_rejects_mismatched_bridge_state_token()
    test_maneuver_worker_rejects_generation_change_while_pending()
    test_maneuver_worker_rejects_body_state_change_while_pending()
    test_maneuver_worker_bridge_failures_preserve_runtime_state()
    test_maneuver_worker_commits_only_matching_token_and_generation()
    test_dynamic_future_samples_survive_large_rail_scene()
    test_runtime_parsers_keep_bridge_timeout_and_fallback_defaults()
    print("\nAll maneuver runtime tests passed.")


if __name__ == "__main__":
    main()
