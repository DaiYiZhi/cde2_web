"""P6 adopted defaults, explicit compatibility, and policy rollback contracts."""
import copy
import json
from types import SimpleNamespace

import numpy as np
import pytest

from cde2.maneuvers import preview
from cde2.maneuvers.model import ManeuverError, parse_plan
from cde2.runtime.future_wire import HEADER_PREFIX, encode_future_trails_arrays, packet_from_prediction
from cde2.streams.rail_gravity import RailForces
from tests.unit.test_native_maneuvers import definition, flight, reference_flight


@pytest.mark.parametrize("policy", ["typo", "hermite-v1", "", 1])
def test_unknown_sampling_policy_fails_before_restoring(policy, monkeypatch):
    monkeypatch.setattr(preview, "restore", lambda *a, **k: pytest.fail("restored invalid policy"))
    with pytest.raises(ManeuverError, match="Unknown prediction sampling policy"):
        preview.calculate({}, {"_sampling_policy": policy})


@pytest.mark.parametrize("policy", ["typo", "hermite-v1", "", 1])
def test_unknown_snapshot_policy_is_not_reinterpreted(policy):
    with pytest.raises(ManeuverError, match="Unknown snapshot numerical policy"):
        preview.restore({"numerical_policy": policy, "simulation": b"must not deserialize"})


def test_native_failure_does_not_select_python_or_exact_fallback(monkeypatch):
    snapshot = flight().snapshot()
    from cde2.maneuvers import native
    def unavailable(*args, **kwargs):
        raise RuntimeError("native library unavailable")
    monkeypatch.setattr(native, "NativeContext", unavailable)
    with pytest.raises(RuntimeError, match="native library unavailable"):
        preview.calculate(snapshot, {})
    monkeypatch.setenv("CDE2_FLIGHT_BACKEND", "python")
    with pytest.raises(ManeuverError, match="require native IAS15"):
        preview.calculate(snapshot, {"_sampling_policy": preview.SAMPLING_POLICY})
    fallback = preview.calculate(snapshot, {"samples": 8, "horizon_s": 10})
    assert fallback["complete"] and fallback["sampling_kind"] == preview.EXACT_POLICY
    assert flight().snapshot()["numerical_policy"] == preview.EXACT_POLICY


def test_prefix_cache_separates_sampling_and_backend_and_reuses_one_identity(monkeypatch):
    runtime = reference_flight()
    snapshot = runtime.snapshot()
    raw = definition(kind="impulse")
    raw["segments"][0]["start_s"] = 20
    raw["segments"].append({**copy.deepcopy(raw["segments"][0]), "id": "edited", "start_s": 300})
    request = {"command": "maneuver.preview", "purpose": "interactive", "plan": raw,
        "selected_node_id": "edited", "horizon_s": 60, "samples": 32,
        "required_body_ids": ["ship", "reference"], "work_budget_ms": 500}
    identity = preview.snapshot_identity
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return identity(*args, **kwargs)
    monkeypatch.setattr(preview, "snapshot_identity", counted)
    cache = preview.PredictionCache()
    try:
        for backend, policy in (("native", preview.SAMPLING_POLICY), ("native", preview.EXACT_POLICY),
                                ("python", preview.EXACT_POLICY)):
            monkeypatch.setenv("CDE2_FLIGHT_BACKEND", backend)
            selected = {**request, "_sampling_policy": policy}
            count = len(calls)
            first = preview.calculate(snapshot, selected, cache=cache)
            assert len(calls) == count+1
            assert first["complete"] and not first["prefix_cache_hit"]
            second = preview.calculate(snapshot, selected, cache=cache)
            assert second["prefix_cache_hit"] and second["sampling_kind"] == policy
            assert first["tracks_m"] == second["tracks_m"]
            assert first["crafts"] == second["crafts"]
        assert len(cache.prefixes) == 3
    finally:
        cache.close()
    assert runtime.sim.t == 0 and runtime.crafts["ship"].fuel_mass_kg == 100


def test_shared_python_force_recomputes_particles_at_repeated_and_reverse_times():
    class Table:
        bodies = [{"body_id": "source"}]
        calls = []
        def sample(self, t):
            self.calls.append(t)
            return [(t, 0, 0, 1, 0, 0)]
        def sample_selected(self, t, ids):
            return [self.sample(t)[i] for i in ids]
    table = Table()
    force = RailForces(table, 1, [(0, 2)], 0)
    particle = SimpleNamespace(x=4., y=0., z=0., ax=0., ay=0., az=0.)
    sim = SimpleNamespace(t=0., particles=[particle])
    for at, x in ((0., 4.), (0., 2.), (1., 5.), (0., 3.)):
        sim.t, particle.x = at, x
        particle.ax = particle.ay = particle.az = 0.
        force(sim)
        assert particle.ax == pytest.approx(-2/(x-at)**2, abs=1e-15)
        assert particle.ay == particle.az == 0
    assert table.calls == [0., 1., 0.]
    assert force.external_state("missing", 0) is None


def test_future_encoder_owns_each_yield_before_producer_reuses_storage():
    row = np.zeros(4, dtype=np.float64)
    def tracks():
        for index in range(3):
            row[:] = index
            yield {"idx": index, "id": str(index), "values": row}
    wire = encode_future_trails_arrays(schema="test", source="test", time_value=0., t0=0.,
                                      horizon=1., dt=1., trail_arrays=tracks())
    _, _, offset = HEADER_PREFIX.unpack_from(wire)
    np.testing.assert_array_equal(np.frombuffer(wire, dtype="<f8", offset=offset), np.repeat([0., 1., 2.], 4))


def test_future_shared_encoder_preserves_subset_order_events_and_float64():
    runtime = reference_flight()
    runtime.schedule(parse_plan(definition(kind="impulse")), 17.3)
    result = preview.calculate(runtime.snapshot(), {"samples": 64, "horizon_s": 100,
        "required_body_ids": ["reference", "ship"]}, array_output=True)
    for indices in ({"ship": 9, "reference": 4}, {"reference": 4}):
        for factor in (1., .01, 100.):
            payload = packet_from_prediction(result, indices, factor, binary=True)
            assert payload == packet_from_prediction(preview.trajectory_lists(result), indices, factor, binary=True)
            magic, size, offset = HEADER_PREFIX.unpack_from(payload)
            assert magic == b"CDE2FT1\0" and offset % 8 == 0
            header = json.loads(payload[HEADER_PREFIX.size:HEADER_PREFIX.size+size])
            assert [row["id"] for row in header["trails"]] == list(indices)
            assert all(set(event["left"]) == set(indices) for event in header["trajectory_events"])
            points = np.frombuffer(payload, dtype="<f8", offset=offset).reshape(len(indices), 64, 4)
            assert np.array_equal(points[:, :, 0], np.broadcast_to(result["times_s"], (len(indices), 64)))
    assert not result["_trajectory"][2].flags.writeable


def test_default_rail_and_group_rollback_preserve_pending_revision_and_fuel(tmp_path, monkeypatch):
    from cde2.maneuvers.groups import SINGLE, enable
    from cde2.maneuvers.service import ManeuverService
    from tests.native.test_orbital_p5 import scene
    monkeypatch.delenv("CDE2_RAIL_GROUPING", raising=False)
    runtime, table, source = scene(tmp_path)
    control_table = None
    service = ManeuverService(lambda: runtime, end_time=3600, snapshot=lambda: {**source, **runtime.snapshot()})
    try:
        assert table.interpolation == "linear-v1"
        default, reader = preview.restore(source)
        try:
            assert default.grouping_policy == SINGLE and default.native.groups is None
        finally:
            reader.close()
        raw = definition(duration=30)
        runtime.schedule(parse_plan(raw), 0)
        runtime.advance_to_boundary(10)
        revised = copy.deepcopy(raw)
        revised["revision"] = 2
        runtime.schedule(parse_plan(revised), 20, replace=True)
        snapshot = service.snapshot()
        control, control_table = preview.restore(snapshot)
        context = service.context_revision
        ledger = copy.deepcopy((runtime.status(), runtime.history, runtime.replacements))
        enable(runtime, SINGLE)
        fallback = service.snapshot()
        assert service.context_revision == context+1
        assert preview.snapshot_identity(fallback) != preview.snapshot_identity(snapshot)
        assert "group_states" not in fallback
        assert runtime.native.groups is None and runtime.grouping_policy == SINGLE
        assert ledger == (runtime.status(), runtime.history, runtime.replacements)
        for current in (runtime, control):
            current.advance(60)
        assert runtime.status() == control.status()
        assert runtime.executions["ship"].plan.revision == 2
        assert runtime.crafts["ship"].fuel_mass_kg < ledger[0][0]["fuel_mass_kg"]
        for body in runtime.crafts:
            for vector, limit in ((0, .01), (1, 1e-5)):
                assert np.linalg.norm(np.asarray(runtime.state(body, 60)[vector])-control.state(body, 60)[vector]) < limit
    finally:
        service.close()
        if control_table is not None:
            control_table.close()
        table.close()
