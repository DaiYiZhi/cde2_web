"""Accepted IAS15 output must not become a second integrator or writable state."""
import ctypes as ct
import math

import numpy as np
import pytest
import rebound

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.model import Units
from cde2.maneuvers.native import NativeSampler

MU = 6.6743e-11 * 5.972168e24


def orbit():
    sim = rebound.Simulation()
    sim.G = MU
    sim.add(m=1)
    sim.add(x=7e6, vy=math.sqrt(MU/7e6))
    flight = FlightDynamics(sim, Units(1), {"earth": 0, "ship": 1})
    flight.register("ship", 1)
    return flight


def test_dense_queries_are_accurate_read_only_and_order_independent():
    flight = orbit()
    from cde2.maneuvers.preview import restore
    control, _ = restore(flight.snapshot())
    sampler = NativeSampler(flight, ["ship"])
    flight.native.diagnostics()
    for end in range(300, 3601, 300):
        flight.advance_to_boundary(end)
        control.advance(end)
        before = flight.sim.__reduce__()[1][0]
        times = np.concatenate(([end-300, end], np.random.default_rng(end).uniform(end-300, end, 255)))
        values = sampler.sample_trajectory(times)[:, 0]
        reverse = sampler.sample_trajectory(times[::-1])[:, 0]
        assert values.tobytes() == reverse[::-1].tobytes()
        rate = math.sqrt(MU/7e6**3)
        positions = np.column_stack((7e6*np.cos(rate*times), 7e6*np.sin(rate*times), times*0))
        velocities = np.column_stack((-7e6*rate*np.sin(rate*times), 7e6*rate*np.cos(rate*times), times*0))
        assert np.max(np.linalg.norm(values[:, :3]-positions, axis=1)) < .01
        assert np.max(np.linalg.norm(values[:, 3:]-velocities, axis=1)) < 1e-5
        assert flight.sim.__reduce__()[1][0] == before
        assert flight.sim == control.sim
    assert flight.native.metrics()["checkpoints"] == 12


@pytest.mark.parametrize("bad_index", [0, 1, 2])
def test_query_failure_is_atomic_and_does_not_revoke_sealed_state(bad_index):
    flight = orbit()
    flight.advance_to_boundary(300)
    before = flight.sim.__reduce__()[1][0]
    out = (ct.c_double*18)(*([123.]*18))
    times = [50., 150., 250.]; times[bad_index] = 301.
    code = flight.native.lib.cde2_fc_trajectory_sample(ct.byref(flight.sim),
        (ct.c_double*3)(*times), 3, (ct.c_int32*1)(1), 1, 1, out, 18)
    assert code == 13 and list(out) == [123.]*18
    assert flight.sim.__reduce__()[1][0] == before


@pytest.mark.parametrize("end", [1, 4, 8])
def test_recording_failure_restores_integrator_and_previous_coverage(end):
    sim = rebound.Simulation(); sim.G = 0
    sim.add(vx=1); sim.dt = 1; sim.ri_ias15.epsilon = 0
    flight = FlightDynamics(sim, Units(1), {"ship": 0})
    flight.advance_to_boundary(2)
    flight.sim.exit_max_distance = 2+end-.5
    flight.native.diagnostics()
    before = flight.sim.__reduce__()[1][0]
    info = flight.native.trajectory_info()
    assert flight.native.advance_to_boundary(10)
    assert flight.sim.__reduce__()[1][0] == before
    assert flight.native.trajectory_info() == info
    assert flight.native.metrics()["accepted_steps"] == end


def test_single_step_coefficient_storage_overflow_is_atomic():
    sim = rebound.Simulation(); sim.G = 0; sim.gravity = "none"
    for index in range(50000):
        sim.add(x=index, vx=1)
    flight = FlightDynamics(sim, Units(1), {})
    before = sim.__reduce__()[1][0]
    assert flight.native.advance_to_boundary(1) == 12
    assert sim.__reduce__()[1][0] == before
    assert flight.native.trajectory_info()["accepted_steps"] == 0


def test_bounded_continuation_cache_eviction_and_exact_accepted_endpoints():
    flight = orbit()
    flight.sim.dt = .01
    flight.sim.ri_ias15.epsilon = 0  # Test-only fixed accepted steps exercise the resource boundary.
    sampler = NativeSampler(flight, ["ship"])
    flight.advance_to_boundary(100)
    assert 0 < flight.sim.t < 100
    assert flight.native.trajectory_info()["cache_steps"] == 4096
    assert flight.native.trajectory_info()["cache_bytes"] <= 16*1024*1024
    end = flight.sim.t
    exact = np.asarray(flight.sim.particles[1].xyz+flight.sim.particles[1].vxyz)
    assert sampler.sample_trajectory([end])[0, 0].tobytes() == exact.tobytes()
    flight.advance_to_boundary(100)
    assert flight.sim.t > end
    before = flight.sim.__reduce__()[1][0]
    with pytest.raises(RuntimeError):
        sampler.sample_trajectory([0])
    assert flight.sim.__reduce__()[1][0] == before
    while flight.sim.t < 100:
        flight.advance_to_boundary(100)
    assert flight.sim.t == 100
