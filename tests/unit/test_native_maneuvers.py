"""Analytic propulsion checks and the runtime/visual-editor boundary."""

from __future__ import annotations

import copy
import math
import time

import pytest
import rebound

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.model import G0, ManeuverError, Units, orbital_basis, parse_plan
from cde2.maneuvers.preview import PredictionCache, PredictionJob, _ResultMailbox, calculate, snapshot_identity
from cde2.maneuvers.service import ManeuverService
from cde2.maneuvers.storage import PlanStore


@pytest.mark.parametrize("backend", ["python", "native"])
def test_exact_thrust_telemetry_tracks_applied_force_and_cutoff(monkeypatch, backend):
    from cde2.runtime.trajectory import endpoint_thrust
    monkeypatch.setenv("CDE2_FLIGHT_BACKEND", backend)
    runtime = flight()
    runtime.schedule(parse_plan(definition(duration=10, thrust=90)), 0.)
    runtime.advance(5.)
    craft = runtime.crafts["ship"]
    expected = 90 / (craft.dry_mass_kg + craft.fuel_mass_kg)
    assert endpoint_thrust(runtime, 5., 1.)["thrust_acceleration"]["ship"] == pytest.approx((expected, 0., 0.))
    runtime.advance(10.)
    assert endpoint_thrust(runtime, 10., 1.) == {"thrust_acceleration": {}}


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
    expected = calculate(snapshot, {**request, "command": "maneuver.preview", "plan": prefix,
                                    "_sampling_policy": "exact-output-stops"})
    assert result["tracks_m"] == expected["tracks_m"]
    assert result["velocities_m_s"] == expected["velocities_m_s"]
    assert "nodes" not in result and "crafts" not in result
    assert runtime.sim.t == 0 and runtime.crafts["ship"].fuel_mass_kg == 100
    assert not runtime.executions
    raw["segments"][1]["start_s"] = 35
    raw["segments"][1]["direction"] = {"mode": "frame", "frame": "RTN", "reference_body_id": "missing", "vector": [0, 1, 0]}
    repeated = calculate(snapshot, request)
    assert {k: v for k, v in repeated.items() if k != "timings_ms"} == {k: v for k, v in result.items() if k != "timings_ms"}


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
            if item["type"] == "maneuver_result" and not item.get("progress"):
                return item
        time.sleep(.01)
    pytest.fail("native preview did not finish")


def test_interactive_is_local_bounded_and_preserves_event_samples_and_physics():
    runtime = reference_flight()
    runtime.sim.add(m=1, x=1e8)
    runtime.body_indices["unrendered-gravity"] = 2
    raw = definition(duration=20)
    raw["segments"][0]["start_s"] = 10
    later = copy.deepcopy(raw["segments"][0])
    later.update(id="later", start_s=5000)
    raw["segments"].append(later)
    result = calculate(runtime.snapshot(), {"command": "maneuver.preview", "purpose": "interactive",
        "plan": raw, "effective_time_s": 0, "selected_node_id": "node1", "horizon_s": 6000,
        "samples": 8192, "required_body_ids": ["ship", "reference"], "work_budget_ms": 500})
    assert result["purpose"] == "interactive" and result["complete"]
    assert result["coverage_start_s"] == 10 and result["coverage_end_s"] == 310
    assert len(result["times_s"]) == 64
    assert 30 in [event["time_s"] for event in result["trajectory_events"]]
    assert set(result["tracks_m"]) == {"ship", "reference"}
    assert [node["node_id"] for node in result["nodes"]] == ["node1"]
    assert runtime.sim.N == 3 and runtime.sim.t == 0 and not runtime.executions
    assert all(result["timings_ms"][name] >= 0 for name in ("restoration", "integration", "sampling", "queue", "total"))


def test_interactive_one_ulp_horizon_preserves_endpoints_without_interior_samples():
    runtime = flight()
    initial_t = float(2**30)
    runtime.sim.t = initial_t
    end_t = math.nextafter(initial_t, math.inf)
    result = calculate(runtime.snapshot(), {"command": "maneuver.preview", "purpose": "interactive",
        "plan": definition(kind="impulse"), "effective_time_s": initial_t, "selected_node_id": "node1",
        "horizon_s": end_t-initial_t, "samples": 64, "required_body_ids": ["ship"], "work_budget_ms": 500})
    # Every nominal interior sample rounds onto one of the two endpoints.
    assert result["times_s"] == [initial_t, end_t]
    assert result["complete"] and result["coverage_end_s"] == end_t
    assert len(result["tracks_m"]["ship"]) == 2
    assert result["final_states"]["ship"][1] == pytest.approx([20, 1, 0])
    assert runtime.sim.t == initial_t and not runtime.executions


def test_interactive_prefix_reuse_matches_fresh_candidate_and_keys_fuel_and_prefix():
    runtime = reference_flight()
    raw = definition(kind="impulse")
    raw["segments"][0]["start_s"] = 20
    selected = copy.deepcopy(raw["segments"][0])
    selected.update(id="edited", start_s=300, delta_v_m_s=5)
    raw["segments"].append(selected)
    request = {"command": "maneuver.preview", "purpose": "interactive", "plan": raw,
               "effective_time_s": 0, "selected_node_id": "edited", "horizon_s": 60, "samples": 32,
               "required_body_ids": ["ship", "reference"], "work_budget_ms": 500}
    cache = PredictionCache()
    try:
        first = calculate(runtime.snapshot(), request, cache=cache)
        assert not first["prefix_cache_hit"]
        request["plan"]["segments"][1]["delta_v_m_s"] = 35
        reused = calculate(runtime.snapshot(), request, cache=cache)
        fresh = calculate(runtime.snapshot(), request)
        assert reused["prefix_cache_hit"]
        assert reused["final_states"]["ship"][0] == pytest.approx(fresh["final_states"]["ship"][0], abs=1e-6)
        assert reused["final_states"]["ship"][1] == pytest.approx(fresh["final_states"]["ship"][1], abs=1e-8)
        assert reused["crafts"][0]["fuel_mass_kg"] == pytest.approx(fresh["crafts"][0]["fuel_mass_kg"], abs=1e-10)
        assert [node["node_id"] for node in reused["nodes"]] == ["node1", "edited"]
        request["plan"]["segments"][0]["delta_v_m_s"] += 1
        assert not calculate(runtime.snapshot(), request, cache=cache)["prefix_cache_hit"]
        runtime.crafts["ship"].fuel_mass_kg -= 1
        assert not calculate(runtime.snapshot(), request, cache=cache)["prefix_cache_hit"]
        request["required_body_ids"] = ["ship"]
        assert not calculate(runtime.snapshot(), request, cache=cache)["prefix_cache_hit"]
    finally:
        cache.close()


def test_interactive_budget_returns_partial_cumulative_progress(monkeypatch):
    from cde2.maneuvers import preview
    runtime = flight()
    clock = [0.0]
    original = FlightDynamics.advance_to_boundary
    def advance(self, target, **kwargs):
        event = original(self, target, **kwargs)
        clock[0] += .025
        return event
    monkeypatch.setattr(FlightDynamics, "advance_to_boundary", advance)
    monkeypatch.setattr(preview.time, "perf_counter", lambda: clock[0])
    chunks = []
    request = {"command": "maneuver.preview", "purpose": "interactive", "plan": definition(kind="impulse"),
               "effective_time_s": 0, "horizon_s": 300, "samples": 64, "work_budget_ms": 100}
    result = calculate(runtime.snapshot(), request, on_progress=chunks.append)
    assert chunks and not result["complete"]
    assert 2 <= len(chunks[0]["times_s"]) < len(result["times_s"]) < 64
    assert result["coverage_end_s"] < result["requested_end_s"]
    assert result["tracks_m"]["ship"][:len(chunks[0]["times_s"])] == chunks[0]["tracks_m"]["ship"]
    assert runtime.sim.t == 0 and runtime.crafts["ship"].fuel_mass_kg == 100


def test_snapshot_identity_covers_context_units_fuel_execution_and_state():
    runtime = flight()
    identity = snapshot_identity(runtime.snapshot(), "one", 2)
    assert identity == snapshot_identity(runtime.snapshot(), "one", 2)
    assert identity != snapshot_identity(runtime.snapshot(), "one", 3)
    assert identity != snapshot_identity(runtime.snapshot(), "two", 2)
    runtime.crafts["ship"].fuel_mass_kg -= 1
    assert identity != snapshot_identity(runtime.snapshot(), "one", 2)
    runtime.crafts["ship"].fuel_mass_kg += 1
    runtime.schedule(parse_plan(definition()), 10)
    assert identity != snapshot_identity(runtime.snapshot(), "one", 2)


def test_interactive_latest_queue_finishes_active_and_never_issues_token():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=1000)
    base = {"command": "maneuver.preview", "purpose": "interactive", "stream_instance_id": service.instance_id,
            "body_id": "ship", "plan": definition(kind="impulse"), "effective_time_s": 10, "horizon_s": 100, "samples": 16}
    try:
        ack = service.handle({**base, "request_id": "first", "edit_revision": 1}, 0)
        job = service.pending[0]
        pid = job.process.pid
        service.handle({**base, "request_id": "middle", "edit_revision": 2}, 0)
        latest = {**base, "request_id": "latest", "edit_revision": 3}
        assert service.handle(latest, 0)["snapshot_id"] == ack["snapshot_id"]
        assert service.pending[0] is job and not job.closed
        assert service.waiting_preview[2]["request_id"] == "latest"
        packets = []
        deadline = time.monotonic()+30
        while time.monotonic() < deadline and not any(p.get("request_id") == "latest" and not p.get("progress") for p in packets):
            packets.extend(service.poll())
            time.sleep(.01)
        final = {p["request_id"]: p for p in packets if p.get("type") == "maneuver_result" and not p.get("progress")}
        assert final["first"]["ok"] and final["latest"]["ok"]
        assert final["middle"]["code"] == "preview_superseded"
        assert final["latest"]["edit_revision"] == 3
        assert final["latest"]["snapshot_id"] == ack["snapshot_id"]
        assert all("preview_token" not in packet for packet in packets)
        assert not service.previews and service.worker.process.pid == pid
        assert service.handle(latest, 0) == final["latest"]
        assert runtime.sim.t == 0 and not runtime.executions
    finally:
        service.close(wait=True)


def test_persistent_worker_crash_recovers_without_changing_authority():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=100)
    request = {"command": "maneuver.preview", "request_id": "crash", "stream_instance_id": service.instance_id,
               "body_id": "ship", "plan": definition(), "effective_time_s": 10, "horizon_s": 40, "samples": 16}
    try:
        assert service.handle(request, 0)["queued"]
        worker = service.worker
        worker.process.terminate()
        worker.process.join(2)
        assert not wait_result(service)["ok"]
        assert runtime.sim.t == 0 and not runtime.executions
        assert service.handle({**request, "request_id": "recovery"}, 0)["queued"]
        result = wait_result(service)
        assert result["ok"] and result["preview_token"]
        assert service.worker is not worker
    finally:
        service.close(wait=True)


def test_cancel_preview_only_matches_prediction_and_never_changes_flight():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=100)
    preview = {"command": "maneuver.preview", "purpose": "confirm", "request_id": "prediction",
               "stream_instance_id": service.instance_id, "body_id": "ship", "plan": definition(),
               "effective_time_s": 10, "horizon_s": 40, "samples": 64}
    cancel = {"command": "maneuver.cancel_preview", "stream_instance_id": service.instance_id,
              "body_id": "ship", "prediction_request_id": "prediction"}
    try:
        assert service.handle(preview, 0)["queued"]
        job = service.pending[0]
        wrong = service.handle({**cancel, "request_id": "wrong-id", "prediction_request_id": "different"}, 0)
        assert wrong["ok"] and not wrong["cancelled"] and service.pending[0] is job
        wrong = service.handle({**cancel, "request_id": "wrong-body", "body_id": "other"}, 0)
        assert wrong["code"] == "target_mismatch" and not job.closed
        accepted = service.handle({**cancel, "request_id": "cancel"}, 0)
        assert accepted["ok"] and accepted["cancelled"] and job.closed
        terminal = wait_result(service)
        assert terminal["request_id"] == "prediction" and terminal["code"] == "preview_superseded"
        assert not runtime.executions and runtime.sim.t == 0 and not service.previews
        assert service.handle({**preview, "request_id": "newer"}, 0)["queued"]
        # An old cancellation retry cannot interrupt the newly running job.
        assert service.handle({**cancel, "request_id": "cancel"}, 0) == accepted
        result = wait_result(service)
        assert result["request_id"] == "newer" and result["preview_token"]
        token = result["preview_token"]
        no_op = service.handle({**cancel, "request_id": "completed", "prediction_request_id": "newer"}, 0)
        assert no_op["ok"] and not no_op["cancelled"] and token in service.previews
    finally:
        service.close(wait=True)


def test_response_cache_bounds_large_visual_results():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=100)
    packet = {"preview": {"tracks_m": {"ship": [[0, 0, 0]]*8192}}}
    for i in range(40):
        service._remember({"request_id": f"r{i}"}, packet)
    assert len(service.results) < 40 and service.result_bytes <= 32*1024*1024
    assert "r39" in service.results


def test_worker_mailbox_coalesces_progress_without_losing_terminal_or_next_request():
    import queue
    import threading
    incoming = queue.Queue()
    received = threading.Event()
    class Receiver:
        def recv_bytes(self, maxlength):
            import pickle
            received.set()
            value = incoming.get()
            if value is None:
                raise EOFError
            return pickle.dumps(value)
    mailbox = _ResultMailbox(Receiver())
    try:
        assert received.wait(1)
        # A reader blocked on the rest of a pipe frame cannot block polling.
        started = time.monotonic()
        assert mailbox.pop() is None
        assert time.monotonic()-started < .1
        for i in range(100):
            incoming.put({"ok": True, "progress": True, "preview": {"sequence": i}})
        incoming.put({"ok": True, "progress": False, "preview": {"request": "first"}})
        deadline = time.monotonic()+2
        while time.monotonic() < deadline:
            with mailbox.lock:
                ready = len(mailbox.messages) == 2
            if ready:
                break
            time.sleep(.001)
        assert mailbox.pop()["preview"]["sequence"] == 99
        assert mailbox.pop()["preview"]["request"] == "first"
        assert mailbox.pop() is None
        incoming.put({"ok": True, "progress": False, "preview": {"request": "second"}})
        result = None
        deadline = time.monotonic()+2
        while result is None and time.monotonic() < deadline:
            result = mailbox.pop()
            time.sleep(.001)
        assert result["preview"]["request"] == "second"
        # Even disposal of a large superseded payload under the reader lock
        # cannot make the authoritative consumer wait for that lock.
        with mailbox.lock:
            assert mailbox.pop() is None
    finally:
        incoming.put(None)
        mailbox.reader.join(2)
    assert not mailbox.reader.is_alive()


def test_prediction_deadline_wins_over_available_progress():
    from types import SimpleNamespace
    calls = []
    worker = SimpleNamespace(mailbox=SimpleNamespace(pop=lambda: calls.append("read")),
                             close=lambda: calls.append("close"))
    job = PredictionJob.__new__(PredictionJob)
    job.closed, job.worker, job.deadline, job.send_error = False, worker, time.monotonic()-1, None
    result = job.poll()
    assert result["code"] == "prediction_timeout" and not result["ok"]
    assert calls == ["close"] and job.closed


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


@pytest.mark.parametrize("backend", ["native", "python"])
def test_decimal_epoch_boundaries_match_analytic_burn_and_terminal_impulse(monkeypatch, backend):
    monkeypatch.setenv("CDE2_FLIGHT_BACKEND", backend)
    runtime = flight()
    epoch = 10000.0
    runtime.sim.t = epoch
    raw = definition(duration=1.0)
    burn = raw["segments"][0]
    burn["start_s"] = 61.3
    kick = definition(kind="impulse")["segments"][0]
    kick.update(id="kick", start_s=70.3)
    raw["segments"].append(kick)
    plan = parse_plan(raw)
    ignition, cutoff, impulse = (epoch+t for t in (61.3, 62.3, 70.3))
    assert ignition-epoch < burn["start_s"] and impulse-epoch < kick["start_s"]

    preview = calculate(runtime.snapshot(), {"command": "maneuver.preview", "purpose": "confirm",
        "plan": raw, "effective_time_s": epoch, "horizon_s": 80, "samples": 2, "required_body_ids": ["ship"]})
    runtime.schedule(plan, epoch)
    runtime.advance(ignition)
    execution = runtime.executions["ship"]
    assert execution.active(math.nextafter(ignition, -math.inf)) is None
    assert execution.active(ignition).id == burn["id"]
    runtime.advance(cutoff)
    assert execution.active(math.nextafter(cutoff, -math.inf)).id == burn["id"]
    assert execution.active(cutoff) is None

    exhaust = 300*G0
    burn_mass = 950.0 - 100.0/exhaust
    burn_dv = exhaust*math.log(950.0/burn_mass)
    assert runtime.state("ship", cutoff)[1][0] == pytest.approx(burn_dv, abs=1e-10)
    runtime.advance(epoch+68)
    assert runtime.state("ship", epoch+68)[1][0] == pytest.approx(burn_dv, abs=1e-10)
    assert execution.fuel_at(impulse, 850, left=True) == pytest.approx(burn_mass-850, abs=1e-11)
    runtime.advance(epoch+80)
    remaining = burn_mass*math.exp(-kick["delta_v_m_s"]/exhaust) - 850
    expected_velocity = [burn_dv+kick["delta_v_m_s"], 1, 0]
    assert execution.applied == {"kick"} and execution.status == "completed"
    assert runtime.state("ship", epoch+80)[1] == pytest.approx(expected_velocity, abs=1e-10)
    assert preview["final_states"]["ship"][1] == pytest.approx(expected_velocity, abs=1e-10)
    assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(remaining, abs=1e-11)
    assert preview["crafts"][0]["fuel_mass_kg"] == pytest.approx(remaining, abs=1e-11)


def test_collapsed_burn_interval_rejected_before_scheduling():
    runtime = flight()
    epoch = float(2**40)
    with pytest.raises(ManeuverError, match="coincide"):
        runtime.schedule(parse_plan(definition(duration=math.ulp(epoch)/4)), epoch)
    assert not runtime.executions and runtime.crafts["ship"].fuel_mass_kg == 100


@pytest.mark.parametrize("backend", ["native", "python"])
@pytest.mark.parametrize("already_fired", [False, True])
def test_revision_at_decimal_impulse_only_keeps_executed_fuel(monkeypatch, backend, already_fired):
    monkeypatch.setenv("CDE2_FLIGHT_BACKEND", backend)
    runtime = flight()
    epoch = 10000.0
    runtime.sim.t = epoch
    boundary = epoch + 61.3
    original = definition(kind="impulse")
    original["segments"][0]["start_s"] = 61.3
    original["segments"].append(dict(definition()["segments"][0], id="later", start_s=120))
    runtime.schedule(parse_plan(original), epoch)
    if already_fired:
        runtime.advance(boundary)
    revised = definition(kind="impulse", revision=2)
    revised["segments"][0].update(id="new_kick", delta_v_m_s=5)
    preview = calculate(runtime.snapshot(), {"plan": revised, "replace_active": True,
        "effective_time_s": boundary, "horizon_s": 80, "samples": 2})
    runtime.schedule(parse_plan(revised), boundary, replace=True)
    runtime.advance(boundary + 1)

    delta_v = 25 if already_fired else 5
    fuel = 950 * math.exp(-delta_v / (300 * G0)) - 850
    assert runtime.state("ship", boundary + 1)[1][0] == pytest.approx(delta_v, abs=1e-11)
    assert preview["final_states"]["ship"][1][0] == pytest.approx(delta_v, abs=1e-11)
    assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(fuel, abs=1e-11)
    assert preview["crafts"][0]["fuel_mass_kg"] == pytest.approx(fuel, abs=1e-11)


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
        children = [p for p in multiprocessing.active_children() if p.name == "cde2-prediction"]
        assert len(children) == 1 and children[0].pid == service.worker.process.pid
        assert runtime.crafts["ship"].fuel_mass_kg == pytest.approx(100-50/(300*G0), abs=1e-8)
    finally:
        service.close(wait=True)
    assert not [p for p in multiprocessing.active_children() if p.name == "cde2-prediction"]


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
        assert not future.request(service, SimpleNamespace(position_scale=1, future_samples=1000, future_max_points=3, future_horizon=10))
        assert future.request(service, SimpleNamespace(position_scale=1, future_samples=3, future_max_points=3, future_horizon=10))
        packet = future.pop_ready(wait=True)
        assert sum(len(trail["points"]) for trail in packet["trails"]) <= 3
        assert runtime.sim.N == 10 and runtime.sim.t == 0
        worker = future.worker
        assert future.request(service, SimpleNamespace(position_scale=1, future_samples=20, future_max_points=200, future_horizon=10))
        assert future.pop_ready(wait=True) is not None
        assert future.worker is worker
        # Background death must not affect the authority or its editor worker.
        worker.process.kill()
        worker.process.join(timeout=3)
        assert future.request(service, SimpleNamespace(position_scale=1, future_samples=20, future_max_points=200, future_horizon=10))
        assert future.pop_ready(wait=True) is None
        assert worker.closed and runtime.sim.t == 0
        assert future.request(service, SimpleNamespace(position_scale=1, future_samples=20, future_max_points=200, future_horizon=10))
        assert future.pop_ready(wait=True) is not None
        assert future.worker is not worker
    finally:
        future.close()
        service.close()


def test_native_future_packs_binary_in_worker_with_same_units_and_epoch(monkeypatch):
    import json
    import struct
    from types import SimpleNamespace
    from cde2.maneuvers.future import ManeuverFuture
    from cde2.runtime import future_wire
    runtime = flight(length=.01)
    runtime.sim.t = 1e8
    service = ManeuverService(lambda: runtime, end_time=1e8+100)
    future = ManeuverFuture()
    args = SimpleNamespace(position_scale=.25, future_samples=20, future_max_points=100,
                           future_horizon=10, mode="tcp", future_wire_format="json")
    # Spawned prediction workers import their own encoder. Neither format should
    # traverse/pack the dense point tree back on the authoritative process.
    def forbidden(*args, **kwargs):
        raise AssertionError("Packing ran on the authority")
    monkeypatch.setattr(future_wire, "packet_from_prediction", forbidden)
    try:
        assert future.request(service, args)
        expected = future.pop_ready(wait=True)
        args.future_wire_format = "auto"
        assert future.request(service, args)
        payload = future.pop_ready(wait=True)
        assert isinstance(payload, bytes)
        magic, header_len, offset = future_wire.HEADER_PREFIX.unpack_from(payload)
        assert magic == future_wire.FUTURE_MAGIC
        header = json.loads(payload[16:16+header_len])
        assert header['t0'] == 1e8 and header['horizon'] == 10
        assert header['trails'][0]['id'] == 'ship' and header['trails'][0]['count'] == 20
        points = list(struct.iter_unpack('<4d', payload[offset:]))
        for actual, wanted in zip(points, expected['trails'][0]['points'], strict=True):
            assert actual == pytest.approx(wanted, rel=0, abs=0)
        assert points[0] == (1e8, 250, 0, 0)
        assert runtime.sim.t == 1e8 and runtime.crafts['ship'].fuel_mass_kg == 100
        # A completed result from the previous scene/revision remains invalid.
        assert future.request(service, args)
        service.invalidate()
        assert future.pop_ready(wait=True) is None
    finally:
        future.close()
        service.close()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
