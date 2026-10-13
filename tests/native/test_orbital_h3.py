"""H3 must preserve the generic force kernel's bits and transaction semantics."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO

import pytest
import rebound

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.groups import POLICY, enable
from cde2.maneuvers.model import Units, parse_plan
from cde2.maneuvers.native import NativeContext, NativePlan, NativeSampler
from tests.native.test_flight_core import rail_fixture
from tests.unit.test_native_maneuvers import definition, flight


def seeded_flight(meters=1):
    runtime = flight(meters)
    # REBOUND serializes this independently initialized seed and includes it in
    # equality. Set the same initial condition before either kernel runs.
    runtime.sim.rand_seed = 17
    return runtime


def assert_same_simulation(first, second):
    if first != second:
        difference = StringIO()
        with redirect_stdout(difference):
            first.diff(second)
        pytest.fail("REBOUND numerical/workspace mismatch:\n"+difference.getvalue())


@pytest.mark.parametrize("kind,meters", [("constant", .01), ("curve", 1000), ("RTN", 1)])
def test_specialized_burning_trajectory_is_bit_exact(kind, meters):
    direction = {"mode": "vector", "vector": [1, 2, 3]}
    if kind == "RTN":
        direction = {"mode": "frame", "frame": "RTN", "reference_body_id": "reference",
                     "vector": [1, 2, 3]}
    raw = definition(direction=direction)
    if kind == "curve":
        raw["segments"][0]["thrust_curve"] = [
            {"t_s": 0, "thrust_n": 10}, {"t_s": 3, "thrust_n": 150},
            {"t_s": 10, "thrust_n": 30}]
    runtimes = [seeded_flight(meters), seeded_flight(meters)]
    for specialized, runtime in enumerate(runtimes):
        runtime.sim.add(m=0, vx=2/meters)
        runtime.body_indices["reference"] = 1
        runtime.native.force_specialization(bool(specialized))
        runtime.native.diagnostics()
        runtime.schedule(parse_plan(raw), 0)
        runtime.advance(0)
        assert runtime.native._burn_key  # A prepared, nonzero burn is actually exercised.
    generic, specialized = runtimes
    for end in (1.25, 3, 5, 10, 12):
        begin = generic.sim.t
        generic.advance_to_boundary(end)
        specialized.advance_to_boundary(end)
        assert_same_simulation(generic.sim, specialized.sim)
        assert generic.native.trajectory_info() == specialized.native.trajectory_info()
        query = [generic.sim.t, (begin+generic.sim.t)/2, begin]
        first = NativeSampler(generic, ["ship", "reference"]).sample_trajectory(query)
        second = NativeSampler(specialized, ["ship", "reference"]).sample_trajectory(query)
        assert first.tobytes() == second.tobytes()
        assert generic.status() == specialized.status()
        assert generic.nodes == specialized.nodes and generic.events == specialized.events
    assert specialized.sim.t == 12
    assert specialized.crafts["ship"].fuel_mass_kg < 100
    assert abs(specialized.sim.particles[0].vx*meters) > .01
    assert specialized.native.force_metrics()["force_calls"] > 0


def test_invalid_cached_direction_waits_for_positive_thrust_and_rollback_is_reusable():
    raw = definition(duration=3)
    raw["segments"][0]["thrust_curve"] = [
        {"t_s": 0, "thrust_n": 0}, {"t_s": 1, "thrust_n": 0},
        {"t_s": 2, "thrust_n": 100}, {"t_s": 3, "thrust_n": 100}]
    valid = parse_plan(raw)
    segment = valid.segments[0]
    # The native ABI accepts finite vectors, including zero, and reports an
    # undefined direction only when a positive-thrust callback needs it.
    invalid = replace(valid, segments=(replace(segment,
        direction=replace(segment.direction, vector=(0., 0., 0.))),))
    runtimes = [seeded_flight(), seeded_flight()]
    for enabled, runtime in enumerate(runtimes):
        core = runtime.native
        core.force_specialization(bool(enabled))
        core.diagnostics()
        compiled = NativePlan(invalid, 100, 850, {})
        core.set_burns([(compiled, 0, "node1", 0)], 1)
        assert core.advance(1) == 0
        before = runtime.sim.__reduce__()[1][0]
        assert core.advance(2) == 6
        assert core.failed_particle == 0
        assert runtime.sim.__reduce__()[1][0] == before
        assert compiled.remaining(1) == 100
        assert core._force_specialization_enabled is bool(enabled)
        repaired = NativePlan(valid, 100, 850, {})
        core.set_burns([(repaired, 0, "node1", 0)], 1)
        assert core.advance(2) == 0
        assert runtime.sim.particles[0].vx > 0
    assert_same_simulation(runtimes[0].sim, runtimes[1].sim)
    assert bytes(runtimes[0].native.states([0])) == bytes(runtimes[1].native.states([0]))


def test_switch_after_binding_preserves_batch_bits_and_default_is_generic():
    runtimes = [seeded_flight(), seeded_flight()]
    for runtime in runtimes:
        assert runtime.native._force_specialization_enabled is False
        runtime.schedule(parse_plan(definition(duration=20,
            direction={"mode": "vector", "vector": [1, 2, 3]})), 0)
        runtime.advance(0)
        runtime.native.diagnostics()
    generic, specialized = runtimes
    specialized.native.force_specialization()
    for times in ([1, 2, 3], [4, 5, 6]):
        first, code_a = NativeSampler(generic, ["ship"]).batch(times)
        second, code_b = NativeSampler(specialized, ["ship"]).batch(times)
        assert code_a == code_b == 0
        assert first.tobytes() == second.tobytes()
        assert_same_simulation(generic.sim, specialized.sim)
        specialized.native.force_specialization(False)
        generic.native.diagnostics(False)
        specialized.native.diagnostics(False)
    assert specialized.sim.particles[0].vx > 0


def test_group_creation_shared_advance_and_rollback_preserve_specialization(tmp_path):
    table = rail_fixture(tmp_path)
    runtimes = []
    try:
        for specialized in (False, True):
            sim = rebound.Simulation()
            # Group simulations inherit the parent's serialized initial seed
            # through REBOUND's template/copy path.
            sim.rand_seed = 17
            sim.G = 0
            sim.add(x=7e6, vy=7546)
            sim.add(x=8e6, vy=7100)
            core = NativeContext(sim)
            core.configure_rail(table, 6.6743e-11, [(0, 5.972168e24)], 0)
            runtime = FlightDynamics(sim, Units(1), {"ship": 0, "other": 1}, native=core)
            runtime.register("ship", 0)
            runtime.register("other", 1)
            enable(runtime, POLICY, workers=2)
            core.force_specialization(specialized)
            runtime.schedule(parse_plan(definition(duration=10)), 0)
            runtime.advance_to_boundary(1)
            assert len(core.groups.sessions) == 2
            assert all(g.native._force_specialization_enabled is specialized for g in core.groups.sessions)
            runtimes.append(runtime)
        generic, specialized = runtimes
        for first, second in zip(generic.native.groups.sessions, specialized.native.groups.sessions):
            assert first.sim.rand_seed == second.sim.rand_seed == 17
            assert_same_simulation(first.sim, second.sim)
        assert generic.status() == specialized.status()
        assert specialized.crafts["ship"].fuel_mass_kg < 100
        for runtime in runtimes:
            groups = runtime.native.groups.sessions
            groups[1].sim.exit_max_distance = 1
            before = [g.sim.__reduce__()[1][0] for g in groups]
            old = runtime.native.trajectory_info()
            assert runtime.native.advance_to_boundary(2) != 0
            assert [g.sim.__reduce__()[1][0] for g in groups] == before
            assert runtime.native.trajectory_info() == old
            groups[1].sim.exit_max_distance = 0
            runtime.advance_to_boundary(2)
        assert all(g.native._force_specialization_enabled for g in specialized.native.groups.sessions)
        for first, second in zip(generic.native.groups.sessions, specialized.native.groups.sessions):
            assert_same_simulation(first.sim, second.sim)
        assert generic.status() == specialized.status()
        query = [1, 1.5, 2]
        assert (NativeSampler(generic, ["ship", "other"]).sample_trajectory(query).tobytes()
                == NativeSampler(specialized, ["ship", "other"]).sample_trajectory(query).tobytes())
        specialized.native.force_specialization(False)
        assert all(not g.native._force_specialization_enabled for g in specialized.native.groups.sessions)
    finally:
        table.close()
