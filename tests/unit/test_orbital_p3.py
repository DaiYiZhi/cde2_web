import math

import numpy as np
import pytest

from cde2.maneuvers.preview import calculate
from cde2.runtime.timing import RuntimeTimingState, RealtimePacer
from cde2.runtime.trajectory import TrajectorySchedule, publish_trajectory
from cde2.maneuvers.native import NativeSampler
from tests.native.test_orbital_p3 import orbit
from tests.unit.test_native_maneuvers import flight, definition
from cde2.maneuvers.model import parse_plan


@pytest.mark.parametrize("maneuver", [False, True])
def test_prediction_points_do_not_select_steps_or_commit_state(maneuver):
    runtime = orbit()
    if maneuver:
        plan = definition(duration=40)
        runtime.schedule(parse_plan(plan), 17.3)
    snapshot = runtime.snapshot()
    results = [calculate(snapshot, {"horizon_s": 3600, "samples": samples, "required_body_ids": ["ship", "earth"],
                                  "_diagnostics": True}) for samples in (64, 256, 1024, 8192)]
    for value in results[1:]:
        for key in ("final_states", "crafts", "nodes", "trajectory_events"):
            assert value[key] == results[0][key]
        for key in ("accepted_steps", "rejected_steps", "force_calls", "checkpoints"):
            assert value["diagnostics"]["native"][key] == results[0]["diagnostics"]["native"][key]
        assert value["diagnostics"]["trajectory"] == results[0]["diagnostics"]["trajectory"]
        assert value["diagnostics"]["accepted_intervals"] == results[0]["diagnostics"]["accepted_intervals"]
    assert runtime.sim.__reduce__()[1][0] == snapshot["simulation"]


def test_display_fps_and_queries_do_not_move_control_boundaries():
    traces, finals = [], []
    for fps in (10, 30, 60, "switch"):
        runtime = orbit()
        timing = RuntimeTimingState(time_scale=30, output_fps=10 if fps == "switch" else fps)
        schedule = TrajectorySchedule(0)
        sampler = NativeSampler(runtime, ["ship"])
        samples = []
        while runtime.sim.t < 30:
            if fps == "switch" and runtime.sim.t == 15:
                timing.apply_command({"type": "command", "command": "runtime_timing", "output_fps": 60, "output_scope": "display"})
            settings = timing.snapshot()
            schedule.configure_output(runtime.sim.t, settings)
            end = schedule.boundary(runtime.sim.t, settings, 30)
            publish_trajectory(runtime, end, schedule, sampler, lambda t, states, authority, **metadata: samples.append((t, authority)))
        assert len(samples) == (35 if fps == "switch" else fps)
        assert all(t <= authority for t, authority in samples)
        traces.append(runtime.native.trajectory_info())
        finals.append(tuple(runtime.sim.particles[1].xyz + runtime.sim.particles[1].vxyz))
    assert traces[0] == traces[1] == traces[2] == traces[3]
    assert finals[0] == finals[1] == finals[2] == finals[3]


def test_display_timing_cannot_change_physical_delivery_or_pacer_anchor():
    timing = RuntimeTimingState(time_scale=30, output_fps=30, output_role="physical")
    command = {"type": "command", "command": "runtime_timing", "output_fps": 60, "output_scope": "display"}
    assert timing.apply_command(command)["output_fps"] == 30
    command.pop("output_scope")
    assert timing.apply_command(command)["output_fps"] == 60
    display = RuntimeTimingState(time_scale=30, output_fps=30)
    pacer = RealtimePacer(); pacer.reset(0, display.snapshot())
    anchor = pacer.anchor_wall
    display.apply_command(command)
    pacer.wait(0, display)
    assert pacer.anchor_wall == anchor


def test_event_sides_and_isolated_reference_stay_exact():
    runtime = flight()
    plan = definition(kind="impulse")
    runtime.schedule(parse_plan(plan), 17.3)
    source = runtime.snapshot()
    result = calculate(source, {"samples": 64, "horizon_s": 100, "required_body_ids": ["ship"]})
    event = next(e for e in result["trajectory_events"] if e["time_s"] == 17.3)
    assert not event["continuous"]
    assert event["left"]["ship"][0] == event["right"]["ship"][0]
    assert event["left"]["ship"][1] != event["right"]["ship"][1]
    assert runtime.snapshot()["simulation"] == source["simulation"]


@pytest.mark.parametrize("spec", [
    {"sources": 1, "eccentricity": .7}, {"sources": 1, "epoch_s": 1e8},
    *({"sources": 1, "plan": kind} for kind in ("impulse", "burn", "curve", "depletion", "revision")),
])
def test_rail_events_dense_accuracy_and_full_step_sequences(tmp_path, monkeypatch, spec):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    import orbital_p0 as p0
    _, snapshot = p0.fixture(tmp_path, spec)
    request = {"horizon_s": 3600, "required_body_ids": ["ship", "earth"], "_diagnostics": True}
    small = calculate(snapshot, {**request, "samples": 64})
    large = calculate(snapshot, {**request, "samples": 8192})
    for key in ("accepted_intervals", "trajectory"):
        assert small["diagnostics"][key] == large["diagnostics"][key]
    assert small["diagnostics"]["native"]["rejected_steps"] == large["diagnostics"]["native"]["rejected_steps"]
    for key in ("crafts", "nodes", "final_states", "trajectory_events", "trajectory_id"):
        assert small[key] == large[key]
    exact = calculate(snapshot, {**request, "samples": 64, "_sampling_policy": "exact-output-stops"})
    for key, bound in (("tracks_m", .1), ("velocities_m_s", 1e-4)):
        assert np.max(np.linalg.norm(np.asarray(small[key]["ship"])-exact[key]["ship"], axis=1)) < bound
    if not spec.get("plan"):
        errors = {name: p0.error_summary([math.dist(actual, p0.kepler(t-spec.get("epoch_s", 0), spec.get("eccentricity", 0))[i])
                   for t, actual in zip(large["times_s"], large[field]["ship"])])
                  for name, i, field in (("position_m", 0, "tracks_m"), ("velocity_m_s", 1, "velocities_m_s"))}
        import json
        p0.check_state_budget(errors, json.loads(p0.PROFILE.read_text())["error_budgets"]["orbit_integration"])


def test_future_event_metadata_preserves_grid_and_scales_separate_sides():
    import json, struct
    from cde2.runtime.future_wire import packet_from_prediction
    from cde2.dashboard.feed import convert_snapshot, convert_future_trails
    runtime = flight(); runtime.schedule(parse_plan(definition(kind="impulse")), 17.3)
    result = calculate(runtime.snapshot(), {"samples": 64, "horizon_s": 100, "required_body_ids": ["ship"]}, array_output=True)
    packet = packet_from_prediction(result, {"ship": 0}, 100, binary=False)
    assert len(packet["trails"][0]["points"]) == 64
    event = packet["trajectory_events"][0]
    assert event["time_s"] == 17.3
    assert event["left"]["ship"][0][0] == result["trajectory_events"][0]["left"]["ship"][0][0]*100
    binary = packet_from_prediction(result, {"ship": 0}, 100, binary=True)
    length = struct.unpack_from("<I", binary, 8)[0]
    header = json.loads(binary[16:16+length])
    assert header["trajectory_events"] == packet["trajectory_events"]
    assert convert_future_trails(packet)["trajectory_events"] == packet["trajectory_events"]
    assert convert_snapshot({"time": 1, "authoritative_time_s": 2})["authoritative_time_s"] == 2


@pytest.mark.parametrize("spec", [
    {"sources": 1, "eccentricity": .7}, {"sources": 1, "epoch_s": 1e8},
    *({"sources": 1, "plan": kind} for kind in ("impulse", "burn", "curve", "depletion", "revision")),
])
def test_off_grid_queries_preserve_later_steps_and_match_isolated_exact_states(tmp_path, monkeypatch, spec):
    from pathlib import Path
    from cde2.maneuvers.preview import restore
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    import orbital_p0 as p0
    _, snapshot = p0.fixture(tmp_path, spec)
    runtime, table = restore(snapshot)
    untouched, control_table = restore(snapshot)
    sampler = NativeSampler(runtime, ["ship", "earth"])
    rng = np.random.default_rng(33017)
    final = snapshot["time_s"]+3600
    try:
        while runtime.sim.t < final:
            start = float(runtime.sim.t)
            entry = {**snapshot, **runtime.snapshot()}
            boundary = min(final, start+300)
            runtime.advance_to_boundary(boundary)
            untouched.advance_to_boundary(boundary)
            end = float(runtime.sim.t)
            # These times are independent of the requested display grid and
            # exclude event endpoints, whose left/right contract is separate.
            times = np.sort(start+(end-start)*rng.uniform(.001, .999, 13))
            before = runtime.sim.__reduce__()[1][0]
            values = sampler.sample_trajectory(times)
            assert values.tobytes() == sampler.sample_trajectory(times[::-1])[::-1].tobytes()
            assert runtime.sim.__reduce__()[1][0] == before
            assert runtime.sim == untouched.sim
            assert runtime.status() == untouched.status()
            exact, exact_table = restore(entry)
            try:
                for time, states in zip(times, values):
                    exact.advance(float(time))
                    for body, state in zip(("ship", "earth"), states):
                        position, velocity = exact.state(body, float(time))
                        assert np.linalg.norm(state[:3]-position) < .01
                        assert np.linalg.norm(state[3:]-velocity) < 1e-5
            finally:
                if exact_table:
                    exact_table.close()
    finally:
        if table:
            table.close()
        if control_table:
            control_table.close()


def test_required_events_fail_explicitly_when_point_budget_cannot_hold_them():
    from cde2.maneuvers.model import ManeuverError
    runtime = flight(); runtime.schedule(parse_plan(definition(kind="impulse")), 17.3)
    with pytest.raises(ManeuverError, match="event states"):
        calculate(runtime.snapshot(), {"samples": 64, "horizon_s": 100, "required_body_ids": ["ship"], "_max_points": 64})


def test_live_event_between_display_ticks_retains_both_sides_and_exact_authority():
    from types import SimpleNamespace
    from cde2.runtime.trajectory import display_metadata
    from cde2.dashboard.feed import convert_snapshot
    runtime = flight(); runtime.schedule(parse_plan(definition(kind="impulse")), 17.3)
    schedule = TrajectorySchedule(0)
    schedule.configure_output(0, RuntimeTimingState(time_scale=300, output_fps=10).snapshot())
    frames = []
    publish_trajectory(runtime, 100, schedule, NativeSampler(runtime, ["ship"]),
        lambda t, rows, authority, **metadata: frames.append((t, authority, metadata)))
    assert [t for t, _, _ in frames] == [17.3, 30, 60, 90]
    event = frames[0][2]["event"]
    assert frames[0][1] == 17.3 and frames[0][2]["sample_kind"] == 2
    assert event["left"]["ship"][1] != event["right"]["ship"][1]
    metadata = display_metadata(SimpleNamespace(instance_id="session", context_revision=2), 2, 123, event, 100)
    assert metadata["trajectory_events"][0]["left"]["ship"][0][0] == event["left"]["ship"][0][0]*100
    assert convert_snapshot({"time": 17.3, **metadata})["trajectory_events"] == metadata["trajectory_events"]


def test_live_event_is_a_reliable_barrier_in_tcp_and_websocket(monkeypatch):
    import json, threading
    from cde2.runtime import delivery
    from cde2.dashboard.server import DashboardServer, _Client
    from tests.unit.test_orbital_p2 import listener
    event = {"trajectory_events": [{"time_s": 1}], "time": 1}
    dashboard = DashboardServer(); client_state = _Client()
    dashboard._client_state["probe"] = client_state
    for packet in ({"time": 0}, event, {"time": 2}, {"time": 3}):
        dashboard.broadcast({"type": "state", **packet})
    assert [message.key for message in client_state.outbox.messages.values()] == ["state", None, "state"]
    entered, release = threading.Event(), threading.Event()
    original = delivery.json.dumps
    def encode(value, **kwargs):
        if value.get("type") == "hold":
            entered.set(); assert release.wait(3)
        return original(value, **kwargs)
    monkeypatch.setattr(delivery.json, "dumps", encode)
    with listener() as server:
        sink = delivery.TCPSink(*server.getsockname(), display=True)
        client, _ = server.accept(); client.settimeout(3)
        try:
            sink.write({"type": "hold"}); assert entered.wait(2)
            for packet in ({"time": 0}, event, {"time": 2}, {"time": 3}):
                sink.write({"type": "snapshot", **packet})
            release.set()
            with client.makefile("rb") as stream:
                rows = [json.loads(stream.readline()) for _ in range(4)]
            assert [row["time"] for row in rows[1:]] == [0, 1, 3]
            assert rows[2]["trajectory_events"] == event["trajectory_events"]
        finally:
            release.set(); sink.close(); client.close()
