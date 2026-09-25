"""P1 transaction acceptance against the actual REBOUND/flight shared libraries."""
import ctypes as ct
import warnings

import numpy as np
import pytest
import rebound

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.model import Units
from cde2.maneuvers.native import NativeContext, NativeSampler
from tests.native.test_flight_core import rail_fixture


@pytest.mark.parametrize("failure", [1, 4, 8])
@pytest.mark.parametrize("kind", ["integration", "sampling"])
@pytest.mark.parametrize("rail", [False, True])
def test_entire_batch_restores_at_first_middle_last_failure(tmp_path, failure, kind, rail):
    table = rail_fixture(tmp_path) if rail else None
    sim = rebound.Simulation()
    sim.G = 0
    sim.add(x=2-.25*failure if kind == "sampling" else 0, vx=.25)
    sim.dt = .1
    core = NativeContext(sim)
    if table:
        core.configure_rail(table, 0, [], 0)
    flight = FlightDynamics(sim, Units(1), {"ship": 0}, native=core)
    flight.register("ship", 0)
    if kind == "integration":
        sim.exit_max_distance = .25*(failure-.5)
    meters = 1e308 if kind == "sampling" else 1
    core.diagnostics()
    before = sim.__reduce__()[1][0]
    out = (ct.c_double*48)(*([123.]*48))
    completed = ct.c_size_t(99)
    try:
        code = core.lib.cde2_fc_batch(ct.byref(sim), (ct.c_double*8)(*range(1, 9)), 8,
            (ct.c_int32*1)(0), 1, meters, out, 48, ct.byref(completed))
        assert code and completed.value == 0 and list(out) == [123.]*48
        assert sim.__reduce__()[1][0] == before
        assert core.metrics()["advances"] == failure
        assert core.metrics()["checkpoints"] == core.metrics()["rollbacks"] == 1
        assert flight.crafts["ship"].fuel_mass_kg == 100 and not flight.events
        sim.exit_max_distance = 0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            clean = rebound.Simulation(before)
        clean.exit_max_distance = 0
        clean_core = NativeContext(clean)
        if table:
            clean_core.configure_rail(table, 0, [], 0)
        control = FlightDynamics(clean, Units(1), {"ship": 0}, native=clean_core)
        expected, expected_code = NativeSampler(control, ["ship"]).batch(list(range(1, 9)))
        actual, actual_code = NativeSampler(flight, ["ship"]).batch(list(range(1, 9)))
        assert expected_code == actual_code == 0
        assert actual.tobytes() == expected.tobytes()
        # REBOUND compares all saved numerical/integrator fields, excluding
        # process addresses in particles and elapsed wall-clock accounting.
        assert sim == clean
        if table:
            assert list(core.rail_sample(0)) == list(clean_core.rail_sample(0))
    finally:
        if table:
            table.close()


def test_batch_matches_per_stop_during_burn_without_committing_fuel():
    from tests.unit.test_native_maneuvers import flight, definition
    from cde2.maneuvers.model import parse_plan
    from cde2.maneuvers.preview import restore
    runtime = flight()
    runtime.schedule(parse_plan(definition(duration=20)), 0)
    runtime.advance(0)
    snapshot = runtime.snapshot()
    control, _ = restore(snapshot)
    control.advance(0)
    runtime.native.diagnostics()
    sampler = NativeSampler(runtime, ["ship"])
    rows, code = sampler.batch(list(range(1, 9)))
    expected = []
    for t in range(1, 9):
        control.advance(t)
        expected.append(NativeSampler(control, ["ship"]).sample())
    assert code == 0 and np.array(expected).tobytes() == rows.tobytes()
    assert runtime.crafts["ship"].fuel_mass_kg == 100
    assert runtime.native.metrics()["checkpoints"] == 1
    runtime._due()
    assert runtime.crafts["ship"].fuel_mass_kg == control.crafts["ship"].fuel_mass_kg
