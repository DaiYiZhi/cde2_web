"""Analytic propulsion checks and the runtime/visual-editor boundary."""

from __future__ import annotations

import copy
import math
import time

import pytest
import rebound

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.model import G0, ManeuverError, Units, orbital_basis, parse_plan
from cde2.maneuvers.preview import PredictionJob, calculate
from cde2.maneuvers.service import ManeuverService
from cde2.maneuvers.storage import PlanStore


def definition(*, kind="burn", duration=10, thrust=100, revision=1, direction=None):
    return {"schema": "cde2.maneuver-plan.v1", "id": "plan1", "name": "Transfer", "revision": revision,
            "body_id": "ship", "scene_frame": "simulation_inertial", "segments": [
                {"id": "node1", "kind": kind, "start_s": 0, "duration_s": duration if kind == "burn" else 0,
                 "isp_s": 300, "thrust_curve": [{"t_s": 0, "thrust_n": thrust}, {"t_s": duration, "thrust_n": thrust}],
                 "delta_v_m_s": 20, "direction": direction or {"mode": "vector", "vector": [1, 0, 0]}}]}


def flight(length=1):
    sim = rebound.Simulation()
    sim.G = 0
    sim.integrator = "ias15"
    sim.add(m=0, x=10/length, vy=1/length)
    result = FlightDynamics(sim, Units(length), {"ship": 0})
    result.register("ship", 0, 850, 100)
    return result


def reference_flight():
    runtime = flight()
    runtime.sim.add(m=0, vx=2)
    runtime.body_indices["reference"] = 1
    return runtime


def test_reference_excludes_selected_node_and_suffix_without_mutating_snapshot():
    runtime = reference_flight()
    raw = definition(kind="impulse")
    raw["segments"][0]["start_s"] = 10
    second = copy.deepcopy(raw["segments"][0])
    second.update(id="node2", start_s=30, delta_v_m_s=1e9)
    raw["segments"].append(second)
    snapshot = runtime.snapshot()
    request = {"command": "maneuver.reference", "plan": raw, "before_segment_id": "node2",
               "effective_time_s": 0, "horizon_s": 40, "samples": 41,
               "required_body_ids": ["ship", "reference"], "reference_body_id": "reference"}
    result = calculate(snapshot, request)
    prefix = copy.deepcopy(raw)
    prefix["segments"] = prefix["segments"][:1]
    expected = calculate(snapshot, {**request, "command": "maneuver.preview", "plan": prefix})
    assert result["tracks_m"] == expected["tracks_m"]
    assert result["velocities_m_s"] == expected["velocities_m_s"]
    assert "nodes" not in result and "crafts" not in result
    assert runtime.sim.t == 0 and runtime.crafts["ship"].fuel_mass_kg == 100
    assert not runtime.executions
    raw["segments"][1]["start_s"] = 35
    raw["segments"][1]["direction"] = {"mode": "frame", "frame": "RTN", "reference_body_id": "missing", "vector": [0, 1, 0]}
    assert calculate(snapshot, request) == result


def test_reference_empty_prefix_is_coast_and_does_not_expose_placeholder():
    runtime = reference_flight()
    request = {"command": "maneuver.reference", "plan": definition(kind="impulse"), "before_segment_id": "node1",
               "effective_time_s": 10, "horizon_s": 40, "samples": 9, "required_body_ids": ["ship", "reference"]}
    result = calculate(runtime.snapshot(), request)
    coast = calculate(runtime.snapshot(), {**request, "plan": None})
    assert result["tracks_m"] == coast["tracks_m"]
    assert result["velocities_m_s"] == coast["velocities_m_s"]
    assert "reference-coast" not in repr(result)


def test_reference_revision_retains_old_burn_until_future_boundary():
    runtime = reference_flight()
    original = parse_plan(definition(duration=100))
    runtime.schedule(original, 0)
    runtime.advance(10)
    before = runtime.status()
    request = {"command": "maneuver.reference", "plan": definition(kind="impulse", revision=2), "before_segment_id": "node1",
               "effective_time_s": 30, "replace_active": True, "horizon_s": 40, "samples": 5,
               "required_body_ids": ["ship", "reference"]}
    result = calculate(runtime.snapshot(), request)
    expected_vx = 300*G0*math.log(950/(950-3000/(300*G0)))
    assert result["velocities_m_s"]["ship"][-1][0] == pytest.approx(expected_vx, abs=1e-8)
    assert runtime.sim.t == 10 and runtime.status() == before
    assert not runtime.replacements
    request["plan"]["segments"] = []
    request["before_segment_id"] = ""
    assert calculate(runtime.snapshot(), request)["tracks_m"] == result["tracks_m"]


def test_preview_inertial_node_contains_exact_pre_impulse_reference_state():
    runtime = reference_flight()
    raw = definition(kind="impulse")
    raw["segments"][0]["start_s"] = 13.7
    result = calculate(runtime.snapshot(), {"plan": raw, "effective_time_s": 0,
                       "required_body_ids": ["ship", "reference"], "horizon_s": 40, "samples": 3})
    node = result["nodes"][0]
    assert node["time_s"] == 13.7
    assert node["velocity_m_s"] == pytest.approx([0, 1, 0])
    assert node["reference_states"]["reference"]["position_m"] == pytest.approx([27.4, 0, 0])
    assert node["reference_states"]["reference"]["velocity_m_s"] == pytest.approx([2, 0, 0])
    assert result["velocities_m_s"]["ship"][1][0] == pytest.approx(20)


def test_reference_query_queues_behind_preview_and_never_issues_token():
    runtime = reference_flight()
    service = ManeuverService(lambda: runtime, end_time=100)
    preview = {"command": "maneuver.preview", "request_id": "preview", "stream_instance_id": service.instance_id,
               "body_id": "ship", "plan": definition(kind="impulse"), "effective_time_s": 10, "horizon_s": 40, "samples": 5}
    reference = {**preview, "command": "maneuver.reference", "request_id": "reference", "plan": None, "reference_body_id": "reference"}
    try:
        assert service.handle(preview, 0)["queued"]
        job = service.pending[0]
        assert service.handle(reference, 0)["queued"]
        assert service.pending[0] is job and not job.closed
        result = wait_result(service)
        assert result["ok"] and result["command"] == "maneuver.preview"
        tokens = dict(service.previews)
        result = wait_result(service)
        assert result["ok"] and result["command"] == "maneuver.reference"
        assert "preview_token" not in result and "reference" in result
        assert service.previews == tokens and service.context_revision == 0
        assert service.handle(reference, 0) == result
        assert not runtime.executions and runtime.crafts["ship"].fuel_mass_kg == 100
    finally:
        service.close()


def wait_result(service):
    deadline = time.monotonic()+30
    while time.monotonic() < deadline:
        for item in service.poll():
            if item["type"] == "maneuver_result":
                return item
        time.sleep(.01)
    pytest.fail("native preview did not finish")


@pytest.mark.parametrize("length", [.01, 1, 1000])
def test_constant_thrust_matches_rocket_equation_and_units(length):
    runtime = flight(length)
    plan = parse_plan(definition())
    runtime.schedule(plan, 0)
    runtime.advance(10)
    spent = 1000/(300*G0)
    assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(100-spent, abs=1e-10)
    assert runtime.state("ship", 10)[1][0] == pytest.approx(300*G0*math.log(950/(950-spent)), abs=1e-8)
    assert runtime.executions["ship"].status == "completed"


def test_linear_curve_consumption_is_analytic_and_never_spent_by_callbacks():
    raw = definition()
    raw["segments"][0]["thrust_curve"][0]["thrust_n"] = 0
    runtime = flight()
    runtime.schedule(parse_plan(raw), 0)
    runtime.advance(0)
    for _ in range(20):
        runtime._additional_forces(runtime.sim)
    assert runtime.crafts["ship"].fuel_mass_kg == 100
    runtime.advance(10)
    assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(100-500/(300*G0), abs=1e-10)


def test_impulse_and_burn_event_boundaries_do_not_depend_on_output_frames():
    raw = definition(kind="impulse")
    burn = definition(duration=30)["segments"][0]
    burn.update(id="node2", start_s=20)
    raw["segments"].append(burn)
    a, b = flight(), flight()
    for runtime in (a, b):
        runtime.schedule(parse_plan(raw), 5)
    a.advance(80)
    for t in range(81):
        b.advance(t)
    assert a.state("ship", 80)[0] == pytest.approx(b.state("ship", 80)[0], abs=1e-6)
    assert a.state("ship", 80)[1] == pytest.approx(b.state("ship", 80)[1], abs=1e-8)
    assert a.executions["ship"].applied == {"node1"}
    assert [n["time_s"] for n in a.nodes] == [5, 25]
    assert a.nodes[0]["editable"]["delta_v"] is True
    assert a.nodes[1]["editable"]["delta_v"] is False


def test_live_revision_preserves_spent_fuel_and_past_state():
    runtime = flight()
    runtime.schedule(parse_plan(definition(duration=60)), 0)
    runtime.advance(10)
    before = runtime.state("ship", 10)
    runtime.schedule(parse_plan(definition(duration=10, thrust=200, revision=2)), 20, replace=True)
    assert runtime.state("ship", 10) == before
    runtime.advance(40)
    assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(100-4000/(300*G0), abs=1e-9)
    assert runtime.executions["ship"].plan.revision == 2
    assert runtime.history[0]["replaced_at_s"] == 20


def test_moving_reference_and_direction_curve():
    runtime = flight()
    runtime.sim.add(m=0, x=0, vy=2)
    runtime.body_indices["earth"] = 1
    raw = definition(direction={"mode": "curve", "frame": "RTN", "reference_body_id": "earth",
                                "keys": [{"t_s": 0, "vector": [1, 0, 0]}, {"t_s": 10, "vector": [0, 1, 0]}]})
    runtime.schedule(parse_plan(raw), 2)
    runtime.advance(12)
    assert all(math.isfinite(v) for vector in runtime.state("ship", 12) for v in vector)
    assert runtime.nodes[0]["basis_rtn"] is not None
    assert orbital_basis((1, 0, 0), (0, 1, 0), "RTN") == ((1, 0, 0), (0, 1, 0), (0, 0, 1))
    assert orbital_basis((1, 0, 0), (0, 1, 0), "VNB") == ((0, 1, 0), (0, 0, 1), (1, 0, 0))


@pytest.mark.parametrize("mutation", ["nan", "overlap", "fuel", "opposite", "zero", "frame"])
def test_invalid_plans_are_rejected_atomically(mutation):
    raw = definition()
    if mutation == "nan":
        raw["segments"][0]["isp_s"] = float("nan")
    elif mutation == "overlap":
        raw["segments"].append({**raw["segments"][0], "id": "another", "start_s": 1})
    elif mutation == "fuel":
        raw = definition(thrust=1e12)
    elif mutation == "opposite":
        raw["segments"][0]["direction"] = {"mode": "curve", "keys": [{"t_s": 0, "vector": [1, 0, 0]}, {"t_s": 10, "vector": [-1, 0, 0]}]}
    elif mutation == "zero":
        raw["segments"][0]["direction"]["vector"] = [0, 0, 0]
    else:
        raw["scene_frame"] = "different_scene"
    runtime = flight()
    with pytest.raises(ManeuverError):
        runtime.schedule(parse_plan(raw), 0)
    assert runtime.executions == {}
    assert runtime.crafts["ship"].fuel_mass_kg == 100


def test_target_at_spacecraft_fails_without_corrupting_state():
    runtime = flight()
    runtime.schedule(parse_plan(definition(direction={"mode": "target", "point_m": [10, 0, 0]})), 0)
    runtime.advance(10)
    assert runtime.executions["ship"].status == "failed"
    assert runtime.crafts["ship"].fuel_mass_kg == 100
    assert runtime.state("ship", 10)[0] == pytest.approx((10, 10, 0))


def test_preview_matches_live_and_restores_callbacks():
    runtime = flight()
    raw = definition(duration=20)
    expected = calculate(runtime.snapshot(), {"plan": raw, "effective_time_s": 10, "horizon_s": 60, "samples": 61})
    assert runtime.sim.t == 0
    assert runtime.crafts["ship"].fuel_mass_kg == 100
    runtime.schedule(parse_plan(raw), 10)
    runtime.advance(60)
    assert expected["final_states"]["ship"][0] == pytest.approx(runtime.state("ship", 60)[0], abs=1e-6)
    assert expected["final_states"]["ship"][1] == pytest.approx(runtime.state("ship", 60)[1], abs=1e-8)


def test_correlated_preview_commit_is_idempotent_and_stale_safe():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=100)
    command = {"command": "maneuver.preview", "request_id": "p1", "body_id": "ship", "plan": definition(),
               "stream_instance_id": service.instance_id, "effective_time_s": 10, "horizon_s": 20, "samples": 10}
    try:
        assert service.handle(command, 0)["queued"]
        preview = wait_result(service)
        assert preview["ok"], preview
        commit = {"command": "maneuver.commit", "request_id": "c1", "body_id": "ship",
                  "stream_instance_id": service.instance_id, "preview_token": preview["preview_token"]}
        accepted = service.handle(commit, 0)
        assert accepted["ok"], accepted
        assert service.handle(commit, 0) == accepted
        assert not service.handle({**commit, "request_id": "c2"}, 0)["ok"]
        runtime.advance(20)
        assert len(runtime.nodes) == 1
    finally:
        service.close()


def test_prediction_process_crash_does_not_stop_authority():
    runtime = flight()
    runtime.schedule(parse_plan(definition(duration=50)), 0)
    job = PredictionJob(runtime.snapshot(), {"horizon_s": 100, "samples": 8192})
    try:
        job.process.terminate()
        job.process.join(2)
        result = job.poll()
        assert result and not result["ok"]
        runtime.advance(25)
        assert runtime.executions["ship"].status == "running"
        assert runtime.crafts["ship"].fuel_mass_kg < 100
    finally:
        job.close()


def test_plan_store_only_loads_a_definition(tmp_path):
    store = PlanStore(tmp_path)
    plan = parse_plan(definition())
    store.save(plan)
    assert store.load(plan.id) == plan
    assert store.list() == [{"id": "plan1", "name": "Transfer", "revision": 1}]
    before = (tmp_path/"maneuvers"/"plan1.json").read_bytes()
    with pytest.raises(ManeuverError):
        store.load("../plan1")
    assert (tmp_path/"maneuvers"/"plan1.json").read_bytes() == before


def test_physical_units_are_explicit_and_display_scaling_is_not_an_input():
    with pytest.raises(ManeuverError, match="physical"):
        Units.from_metadata({"position_scale": 100000})
    with pytest.raises(ManeuverError, match="conflict"):
        Units.from_metadata({"units": {"position": "km"}}, "m")


def test_earth_orbit_one_hour_preview_matches_live_with_different_cadence():
    from pathlib import Path
    from cde2.streams.rebound import load_simulation
    source = Path(__file__).resolve().parents[2]
    sim = load_simulation(source/"examples/inputs/maneuver_earth_orbit.json", -1)
    runtime = FlightDynamics(sim, Units(1, "Earth-centered demonstration inertial"), {"earth": 0, "ship": 1})
    runtime.register("ship", 1)
    import json
    plan = parse_plan(json.loads((source/"examples/maneuvers/earth_transfer.json").read_text()))
    predicted = calculate(runtime.snapshot(), {"plan": plan.to_dict(), "effective_time_s": 60, "horizon_s": 3600, "samples": 121})
    runtime.schedule(plan, 60)
    for i in range(1, 495):
        runtime.advance(min(3600, i*7.3))
    runtime.advance(3600)
    expected_position, expected_velocity = predicted["final_states"]["ship"]
    position, velocity = runtime.state("ship", 3600)
    assert math.dist(position, expected_position) < .1
    assert math.dist(velocity, expected_velocity) < 1e-4
    assert len(predicted["nodes"]) == 2


def test_replacement_at_impulse_boundary_does_not_spend_cancelled_impulse():
    runtime = flight()
    original = definition(kind="impulse")
    original["segments"][0]["start_s"] = 20
    runtime.schedule(parse_plan(original), 0)
    runtime.schedule(parse_plan(definition(revision=2)), 20, replace=True)
    runtime.advance(30)
    assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(100-1000/(300*G0), abs=1e-9)
    assert runtime.state("ship", 30)[1][0] < 2


def test_one_hundred_preview_commit_execute_cycles_leave_no_prediction_children():
    import multiprocessing
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=10000)
    try:
        for i in range(100):
            now = float(runtime.sim.t)
            raw = definition(duration=.5, thrust=1, revision=i+1)
            preview = {"command": "maneuver.preview", "request_id": f"p{i}", "stream_instance_id": service.instance_id,
                       "body_id": "ship", "plan": raw, "effective_time_s": now, "horizon_s": 1, "samples": 3}
            assert service.handle(preview, now)["queued"]
            result = wait_result(service)
            assert result["ok"], result
            command = {"command": "maneuver.commit", "request_id": f"c{i}", "stream_instance_id": service.instance_id,
                       "body_id": "ship", "preview_token": result["preview_token"]}
            assert service.handle(command, now)["ok"]
            runtime.advance(now+1)
            assert runtime.executions["ship"].status == "completed"
            assert service.handle(command, now+1)["ok"]  # duplicate never reignites
        assert not [p for p in multiprocessing.active_children() if p.name == "cde2-prediction"]
        assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(100-50/(300*G0), abs=1e-8)
    finally:
        service.close()


def test_pending_revision_reserves_craft_after_old_burn_completes_until_aborted():
    runtime = flight()
    runtime.schedule(parse_plan(definition()), 0)
    runtime.schedule(parse_plan(definition(revision=2)), 100, replace=True)
    runtime.advance(20)
    assert runtime.executions["ship"].status == "completed"
    assert runtime.status()[0]["pending_revision"] == 2
    another = definition()
    another["id"] = "another-plan"
    with pytest.raises(ManeuverError) as captured:
        runtime.schedule(parse_plan(another), 30)
    assert captured.value.code == "plan_active"
    assert runtime.executions["ship"].plan.id == "plan1"
    runtime.abort("ship")
    runtime.schedule(parse_plan(another), 30)
    runtime.advance(110)
    assert runtime.executions["ship"].plan.id == "another-plan"
    assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(100-2000/(300*G0), abs=1e-8)


def test_native_future_obeys_total_point_budget_without_removing_gravity_bodies():
    from types import SimpleNamespace
    from cde2.maneuvers.future import ManeuverFuture
    runtime = flight()
    for i in range(1, 10):
        runtime.sim.add(m=0, x=i+20, vy=1)
        runtime.body_indices[f"body{i}"] = i
    service = ManeuverService(lambda: runtime, end_time=100)
    future = ManeuverFuture()
    try:
        assert future.request(service, SimpleNamespace(position_scale=1, future_samples=1000, future_max_points=3, future_horizon=10))
        packet = future.pop_ready(wait=True)
        assert sum(len(trail["points"]) for trail in packet["trails"]) <= 3
        assert runtime.sim.N == 10 and runtime.sim.t == 0
    finally:
        future.close()
        service.close()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
