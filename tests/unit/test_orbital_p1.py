"""P1 snapshot, prefix and continuous trajectory ownership contracts."""
import copy
import time

import pytest

from cde2.maneuvers import preview
from cde2.runtime.future_wire import packet_from_prediction
from tests.unit.test_native_maneuvers import flight, reference_flight, definition


def test_snapshot_encodes_once_and_owns_all_input(monkeypatch):
    runtime = flight()
    snapshot = runtime.snapshot()
    original = preview.pickle.dumps
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(preview.pickle, "dumps", counted)
    frozen = preview.FrozenSnapshot.seal(snapshot, "instance", 3)
    assert preview.snapshot_identity(frozen) == frozen.identity
    snapshot["crafts"]["ship"].fuel_mass_kg = 0
    snapshot["body_indices"]["ship"] = 999
    restored = frozen.restore()
    assert restored["crafts"]["ship"].fuel_mass_kg == 100
    assert restored["body_indices"]["ship"] == 0
    restored["crafts"]["ship"].fuel_mass_kg = 50
    assert frozen.restore()["crafts"]["ship"].fuel_mass_kg == 100
    assert len(calls) == 1


def test_prefix_hit_restores_one_workspace_and_revalidates_suffix(monkeypatch):
    runtime = reference_flight()
    raw = definition(kind="impulse")
    raw["segments"][0]["start_s"] = 20
    edited = copy.deepcopy(raw["segments"][0])
    edited.update(id="edited", start_s=300, delta_v_m_s=5)
    raw["segments"].append(edited)
    request = {"command": "maneuver.preview", "purpose": "interactive", "plan": raw,
        "effective_time_s": 0, "selected_node_id": "edited", "horizon_s": 60, "samples": 32,
        "required_body_ids": ["ship", "reference"], "work_budget_ms": 500}
    cache = preview.PredictionCache()
    try:
        snapshot = runtime.snapshot()
        preview.calculate(snapshot, request, cache=cache)
        # Exercise a real suffix edit. An identical completed H1 branch now
        # correctly needs zero restores; that path is covered by test_orbital_h1.
        request["plan"]["segments"][1]["delta_v_m_s"] += 1
        original = preview.restore
        calls = []
        def counted(*args, **kwargs):
            calls.append(args[0]["time_s"])
            return original(*args, **kwargs)
        monkeypatch.setattr(preview, "restore", counted)
        result = preview.calculate(snapshot, request, cache=cache)
        assert result["prefix_cache_hit"] and len(calls) == 1 and calls[0] > 0
        assert not result["trajectory_cache_hit"]
        assert all(isinstance(value, bytes) for value in cache.prefixes.values())
        result["nodes"].clear()
        assert preview.calculate(snapshot, request, cache=cache)["nodes"]
        edited = request["plan"]["segments"][1]
        edited["start_s"] = 350
        later = preview.calculate(snapshot, request, cache=cache)
        assert later["prefix_cache_hit"] and later["complete"]
        edited["start_s"] = 200
        earlier = preview.calculate(snapshot, request, cache=cache)
        assert not earlier["prefix_cache_hit"] and earlier["complete"]
        request["plan"]["segments"][1]["delta_v_m_s"] = 100000
        with pytest.raises(preview.ManeuverError):
            preview.calculate(snapshot, request, cache=cache)
    finally:
        cache.close()


def test_continuous_output_is_sealed_and_future_wire_matches_lists():
    runtime = flight()
    request = {"samples": 64, "horizon_s": 100, "required_body_ids": ["ship"]}
    arrays = preview.calculate(runtime.snapshot(), request, array_output=True)
    states = arrays["_trajectory"][2]
    assert states.flags.c_contiguous and not states.flags.writeable
    with pytest.raises(ValueError):
        states.setflags(write=True)
    lists = preview.trajectory_lists(arrays)
    assert packet_from_prediction(arrays, {"ship": 0}, .01, binary=True) == packet_from_prediction(lists, {"ship": 0}, .01, binary=True)
    assert packet_from_prediction(arrays, {"ship": 0}, .01, binary=False) == packet_from_prediction(lists, {"ship": 0}, .01, binary=False)
    lists["tracks_m"]["ship"][0][0] = -99
    assert preview.trajectory_lists(arrays)["tracks_m"]["ship"][0][0] == 10
    assert runtime.sim.t == 0


def test_submission_freezes_snapshot_and_request_before_async_send():
    runtime = flight()
    snapshot = runtime.snapshot()
    request = {"samples": 8, "horizon_s": 10, "required_body_ids": ["ship"]}
    worker = preview.PredictionWorker()
    try:
        job = worker.submit(snapshot, request)
        snapshot["crafts"]["ship"].fuel_mass_kg = 0
        request["required_body_ids"].append("missing")
        result = None
        deadline = time.monotonic()+15
        while result is None and time.monotonic() < deadline:
            result = job.poll()
            time.sleep(.01)
        assert result and result["ok"]
        assert result["preview"]["crafts"][0]["fuel_mass_kg"] == 100
        assert result["preview"]["_trajectory"][0] == ("ship",)
    finally:
        worker.close(wait=True)


def test_array_progress_remains_detached_while_prediction_continues(monkeypatch):
    runtime = flight()
    clock = [0.]
    original = preview.FlightDynamics.advance_to_boundary
    def advance(self, target, **kwargs):
        event = original(self, target, **kwargs)
        clock[0] += .025
        return event
    monkeypatch.setattr(preview.FlightDynamics, "advance_to_boundary", advance)
    monkeypatch.setattr(preview.time, "perf_counter", lambda: clock[0])
    chunks = []
    def receive(value):
        chunks.append((value, value["_trajectory"][2].tobytes()))
        # Public list materialization is caller-owned and cannot change arrays.
        preview.trajectory_lists(value)["tracks_m"]["ship"][0][0] = -1
    result = preview.calculate(runtime.snapshot(), {"command": "maneuver.preview", "purpose": "interactive",
        "horizon_s": 100, "samples": 64, "work_budget_ms": 500,
        "required_body_ids": ["ship"]}, array_output=True, on_progress=receive)
    assert chunks
    for chunk, frozen_bytes in chunks:
        states = chunk["_trajectory"][2]
        assert states.tobytes() == frozen_bytes
        assert states.tobytes() == result["_trajectory"][2][:len(states)].tobytes()
        assert not states.flags.writeable


def test_prefix_byte_limit_includes_metadata_and_nodes():
    runtime = flight()
    cache = preview.PredictionCache()
    try:
        cache.put_prefix("small", runtime, runtime.snapshot())
        assert "small" in cache.prefixes
        cache.put_prefix("large", runtime, {**runtime.snapshot(), "metadata": b"x"*(32*1024*1024)})
        assert "large" not in cache.prefixes
    finally:
        cache.close()
