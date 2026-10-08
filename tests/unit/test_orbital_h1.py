"""H1: exact dependency invalidation, isolated branches and bounded ownership."""
import copy
import ctypes as ct
import gc
import json

import numpy as np
import pytest

from cde2.maneuvers import preview
from cde2.maneuvers.model import ManeuverError
from cde2.maneuvers.native import NativeSampler, SealedTrajectory, library
from tests.unit.test_native_maneuvers import definition, reference_flight


def request(interactive=False):
    raw = definition(kind="impulse")
    raw["segments"][0]["start_s"] = 20
    raw["segments"].append({**copy.deepcopy(raw["segments"][0]), "id": "edit", "start_s": 60})
    return {"command": "maneuver.preview", "purpose": "interactive" if interactive else "confirm",
            "plan": raw, "samples": 31, "horizon_s": 120, "required_body_ids": ["ship", "reference"],
            "selected_node_id": "edit", "work_budget_ms": 500}


def same(a, b):
    assert a["_trajectory"][:2] == b["_trajectory"][:2]
    assert a["_trajectory"][2].tobytes() == b["_trajectory"][2].tobytes()
    keys = ("times_s", "sample_kinds", "trajectory_events", "nodes", "final_states", "crafts", "authoritative_time_s")
    assert json.dumps({k: a[k] for k in keys}, sort_keys=True) == json.dumps({k: b[k] for k in keys}, sort_keys=True)


@pytest.mark.parametrize("interactive", [False, True])
def test_a_b_a_and_density_reuse_without_restoring_or_integrating(interactive, monkeypatch):
    snapshot = reference_flight().snapshot()
    a = request(interactive)
    b = copy.deepcopy(a)
    b["plan"]["segments"][-1]["delta_v_m_s"] = 35
    dense = {**a, "samples": 61}
    expected = preview.calculate(snapshot, dense, array_output=True)
    cache = preview.PredictionCache()
    try:
        original = preview.calculate(snapshot, a, cache=cache, array_output=True)
        edited = preview.calculate(snapshot, b, cache=cache, array_output=True)
        assert edited["prefix_cache_hit"] == interactive
        assert not edited["trajectory_cache_hit"]
        monkeypatch.setattr(preview, "restore", lambda *a, **k: pytest.fail("restored a completed branch"))
        same(original, preview.calculate(snapshot, a, cache=cache, array_output=True))
        replay = preview.calculate(snapshot, {**dense, "_diagnostics": True}, cache=cache, array_output=True)
        same(expected, replay)
        assert replay["trajectory_cache_hit"] and replay["diagnostics"]["native"]["advances"] == 0
        assert replay["trajectory_id"] == original["trajectory_id"]
        assert replay["diagnostics"]["reuse"]["recomputed_intervals"] == []
        with pytest.raises(ValueError):
            replay["_trajectory"][2].flags.writeable = True
        replay["nodes"][0]["position_m"] = (999, 0, 0)
        same(original, preview.calculate(snapshot, a, cache=cache, array_output=True))
    finally:
        cache.close()


@pytest.mark.parametrize("change", ["fuel", "particle", "ias15", "units", "plan", "revision", "effective", "bodies", "policy"])
def test_dependencies_invalidate_completed_branches(change):
    runtime = reference_flight()
    a = request()
    cache = preview.PredictionCache()
    try:
        preview.calculate(runtime.snapshot(), a, cache=cache)
        if change == "fuel": runtime.crafts["ship"].fuel_mass_kg -= 1
        if change == "particle": runtime.sim.particles[1].vx += .1
        if change == "ias15": runtime.sim.dt *= 2
        if change == "units":
            from cde2.maneuvers.model import Units
            runtime.units = Units(2)
        if change == "plan": a["plan"]["segments"][0]["delta_v_m_s"] += 1
        if change == "revision": a["plan"]["revision"] += 1
        if change == "effective": a["effective_time_s"] = 1
        if change == "bodies": a["required_body_ids"] = ["ship"]
        if change == "policy": a["_sampling_policy"] = preview.EXACT_POLICY
        result = preview.calculate(runtime.snapshot(), a, cache=cache, array_output=True)
        assert not result["trajectory_cache_hit"]
        same(result, preview.calculate(runtime.snapshot(), a, array_output=True))
    finally:
        cache.close()


def test_eviction_small_budget_and_failed_partial_jobs_release_every_handle(monkeypatch):
    gc.collect()
    lib = library()
    handles = lib.cde2_fc_trajectory_handles()
    snapshot = reference_flight().snapshot()
    a = request()
    cache = preview.PredictionCache(max_bytes=100_000)
    try:
        for i in range(100):
            a["plan"]["segments"][-1]["delta_v_m_s"] = 1+i/100
            assert preview.calculate(snapshot, a, cache=cache)["complete"]
            assert len(cache.branches) <= 4 and cache.nbytes <= cache.max_bytes
        assert lib.cde2_fc_trajectory_handles() <= handles+sum(len(b.windows) for b in cache.branches.values())
    finally:
        cache.close()
    assert lib.cde2_fc_trajectory_handles() == handles
    cache = preview.PredictionCache(max_bytes=1)
    try:
        same(preview.calculate(snapshot, a, cache=cache, array_output=True), preview.calculate(snapshot, a, array_output=True))
        assert not cache.branches
    finally:
        cache.close()
    cache = preview.PredictionCache()
    def fail(*a, **k): raise RuntimeError("injected sampling failure")
    monkeypatch.setattr(NativeSampler, "sample_trajectory", fail)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            preview.calculate(snapshot, a, cache=cache)
        assert not cache.branches and lib.cde2_fc_trajectory_handles() == handles
    finally:
        cache.close()


def test_rail_replay_preserves_events_and_revalidates_replaced_file(tmp_path):
    from tools.benchmarks.maneuver_preview import scene, plan
    runtime, snapshot, table = scene(tmp_path, 7)
    cache = preview.PredictionCache()
    try:
        source = snapshot()
        a = {**request(), "plan": plan(False), "required_body_ids": ["ship", "earth"]}
        frozen = preview.FrozenSnapshot.seal(source)
        a["snapshot_id"] = frozen.identity
        original = preview.calculate(frozen.restore(), a, cache=cache, array_output=True)
        dense = {**a, "samples": 121}
        same(preview.calculate(frozen.restore(), dense, array_output=True),
             preview.calculate(frozen.restore(), dense, cache=cache, array_output=True))
        assert original["trajectory_events"][0]["left"] != original["trajectory_events"][0]["right"]
        path = table.path
        contents = bytearray(path.read_bytes())
        contents[-1] ^= 1
        path.write_bytes(contents)
        with pytest.raises((ValueError, RuntimeError, ManeuverError)):
            preview.calculate(frozen.restore(), a, cache=cache)
        assert not cache.branches
    finally:
        cache.close()
        table.close()


def test_detached_native_window_lifetime_query_order_and_atomic_failure():
    gc.collect()
    lib = library()
    contexts = lib.cde2_fc_contexts()
    handles = lib.cde2_fc_trajectory_handles()
    runtime = reference_flight()
    sampler = NativeSampler(runtime, ["ship", "reference"])
    runtime.advance_to_boundary(30)
    times = [30., 0., 13., 13., 1.]
    expected = sampler.sample_trajectory(times, with_kinds=True)
    window = SealedTrajectory(sampler)
    try:
        runtime.advance_to_boundary(100)
        del sampler, runtime
        gc.collect()
        assert lib.cde2_fc_contexts() == contexts
        for a, b in zip(window.sample(times), expected): assert a.tobytes() == b.tobytes()
        for a, b in zip(window.sample(times[::-1]), expected): assert a[::-1].tobytes() == b.tobytes()
        output = (ct.c_double*12)(*([123.]*12))
        flags = (ct.c_uint8*1)(99)
        assert lib.cde2_fc_trajectory_read(window.handle, (ct.c_double*1)(31.), 1,
            window.ids, 2, 1., output, 12, flags) == 13
        assert list(output) == [123.]*12 and list(flags) == [99]
    finally:
        window.close()
    assert lib.cde2_fc_trajectory_handles() == handles


def test_hit_checks_new_point_budget_and_exact_strategy_never_reuses_windows():
    snapshot = reference_flight().snapshot()
    cache = preview.PredictionCache()
    try:
        a = request()
        preview.calculate(snapshot, a, cache=cache)
        with pytest.raises(ManeuverError, match="budget"):
            preview.calculate(snapshot, {**a, "_max_points": 2}, cache=cache)
        identities = set()
        for n in (31, 61):
            exact = {**a, "_sampling_policy": preview.EXACT_POLICY, "samples": n}
            result = preview.calculate(snapshot, exact, cache=cache, array_output=True)
            assert not result["trajectory_cache_hit"]
            identities.add(result["trajectory_id"])
            same(result, preview.calculate(snapshot, exact, array_output=True))
        assert len(identities) == 2
    finally:
        cache.close()


def test_incomplete_job_does_not_publish_a_branch(monkeypatch):
    from cde2.maneuvers.dynamics import FlightDynamics
    clock = [0.0]
    original = FlightDynamics.advance_to_boundary
    def advance(self, target, **kwargs):
        event = original(self, target, **kwargs)
        clock[0] += 1
        return event
    monkeypatch.setattr(FlightDynamics, "advance_to_boundary", advance)
    monkeypatch.setattr(preview.time, "perf_counter", lambda: clock[0])
    a = request(True)
    a["selected_node_id"] = a["plan"]["segments"][0]["id"]
    a["plan"]["segments"][0]["start_s"] = 0
    cache = preview.PredictionCache()
    try:
        assert not preview.calculate(reference_flight().snapshot(), a, cache=cache)["complete"]
        assert not cache.branches
    finally:
        cache.close()


def test_unique_edits_stop_retention_and_returning_to_a_branch_recovers():
    snapshot = reference_flight().snapshot()
    a = request(True)
    cache = preview.PredictionCache()
    try:
        for i in range(20):
            a["plan"]["segments"][-1]["delta_v_m_s"] = 5+i*.1
            value = preview.calculate(snapshot, a, cache=cache, array_output=True)
            assert not value["trajectory_cache_hit"]
            assert cache.nbytes <= cache.max_bytes
            if i == 4:
                retained = tuple(cache.branches)
        assert tuple(cache.branches) == retained and len(cache.recent_branches) == 16
        # The first repeated miss records a new branch; its next consumer hits.
        repeated = preview.calculate(snapshot, a, cache=cache, array_output=True)
        assert not repeated["trajectory_cache_hit"]
        replay = preview.calculate(snapshot, a, cache=cache, array_output=True)
        assert replay["trajectory_cache_hit"]
        same(value, replay)
        same(repeated, replay)
    finally:
        cache.close()


def test_persistent_worker_replays_under_fresh_generations_and_restart_is_cold():
    import time
    frozen = preview.FrozenSnapshot.seal(reference_flight().snapshot())
    a = request()
    worker = preview.PredictionWorker()
    def receive(request):
        job = worker.submit(frozen, request)
        deadline = time.monotonic()+15
        while time.monotonic() < deadline:
            result = job.poll()
            if result is not None and not result.get("progress"):
                assert result["ok"], result
                return result["preview"]
            time.sleep(.001)
        pytest.fail("worker timeout")
    try:
        for index in range(6):
            value = receive({**a, "samples": 31 if index % 2 else 61})
            assert value["trajectory_cache_hit"] == (index > 0)
            same(value, preview.calculate(frozen.restore(), {**a, "samples": 31 if index % 2 else 61}, array_output=True))
    finally:
        worker.close(wait=True)
    worker = preview.PredictionWorker()
    try:
        assert not receive(a)["trajectory_cache_hit"]
    finally:
        worker.close(wait=True)
