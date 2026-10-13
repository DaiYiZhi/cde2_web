"""Grouped IAS15 transactions require a real, exact common endpoint."""
import copy
import ctypes as ct
import json
import math
import struct

import numpy as np
import pytest
import rebound

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.groups import POLICY, enable
from cde2.maneuvers.model import Units, parse_plan
from cde2.maneuvers.native import NativeContext, NativeSampler, SealedTrajectory
from cde2.maneuvers.preview import restore
from cde2.streams.rail_table import RailTable
from tests.unit.test_native_maneuvers import definition


@pytest.fixture
def coast_rail(tmp_path):
    # Zero source mass makes restoration use the same force-free Rail contract.
    header = json.dumps({
        "frame_count": 2, "body_count": 1, "sample_dt_seconds": 1000.,
        "bodies": [{"body_id": "anchor", "mass_kg": 0.}],
        "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"},
    }).encode()
    path = tmp_path / "coast rail endpoint 星历.trk"
    path.write_bytes(b"CDE2TRK1" + struct.pack("<I", len(header)) + header +
                     struct.pack("<12d", *([0.] * 12)))
    table = RailTable(path)
    try:
        yield table
    finally:
        table.close()


def coast(table, begin, *, count=1, specialized=False, workers=None):
    sim = rebound.Simulation()
    sim.rand_seed = 17
    sim.G = 0
    sim.integrator = "ias15"
    sim.t = begin
    sim.dt = 100
    ids = {}
    for index in range(count):
        body = "ship" if index == 0 else f"ship_{index}"
        ids[body] = index
        sim.add(x=1.25 + index, y=-2.5, z=.75,
                vx=.375 + index / 16, vy=-.8125, vz=1.125)
    core = NativeContext(sim)
    core.configure_rail(table, 0, [], 0)
    core.force_specialization(specialized)
    flight = FlightDynamics(sim, Units(1), ids, native=core, external_state=core.external_state)
    for body, index in ids.items():
        flight.register(body, index)
    if workers is not None:
        enable(flight, POLICY, workers=workers)
        # Complete force admission before fixing the numerical reproduction dt.
        core.groups.prepare()
        core.groups._synchronize()
        for group in core.groups.sessions:
            group.sim.dt = 100
    return flight


def group_advance(cores, target, *, record, workers=1):
    handles = (ct.POINTER(rebound.Simulation) * len(cores))(
        *(ct.pointer(core.sim) for core in cores))
    failed = ct.c_int32(-1)
    code = cores[0].lib.cde2_fc_group_advance(
        handles, len(handles), target, int(record), workers, ct.byref(failed))
    return code, failed.value


def assert_coast(flight, begin, target):
    elapsed = target - begin
    for index, particle in enumerate(flight.sim.particles):
        velocity = np.asarray([.375 + index / 16, -.8125, 1.125])
        expected = np.concatenate((np.asarray([1.25 + index, -2.5, .75]) + elapsed * velocity,
                                   velocity))
        actual = np.asarray(particle.xyz + particle.vxyz)
        np.testing.assert_allclose(actual, expected, rtol=0, atol=2e-13)


def assert_sample_boundary(flight, begin, target):
    sampler = NativeSampler(flight, tuple(flight.body_indices))
    times = [target, begin, math.nextafter(target, -math.inf), target]
    before = flight.sim.__reduce__()[1][0]
    values, kinds = sampler.sample_trajectory(times, with_kinds=True)
    reverse, reverse_kinds = sampler.sample_trajectory(times[::-1], with_kinds=True)
    assert values.tobytes() == reverse[::-1].tobytes()
    assert kinds.tobytes() == reverse_kinds[::-1].tobytes()
    assert values[0].tobytes() == sampler.sample().tobytes()
    assert kinds[0] == kinds[-1] == 0
    assert flight.sim.__reduce__()[1][0] == before
    with pytest.raises(RuntimeError, match="code 13"):
        sampler.sample_trajectory([math.nextafter(target, math.inf)])
    assert flight.sim.__reduce__()[1][0] == before


@pytest.mark.parametrize("begin,target,rounded_side", [
    pytest.param(48 * .1, 60.1, -1, id="rounded-under"),
    pytest.param(41 * .1, 12.4, 1, id="rounded-over"),
])
@pytest.mark.parametrize("record", [False, True])
@pytest.mark.parametrize("specialized", [False, True])
def test_group_abi_integrates_rounding_residual_to_exact_endpoint(
        coast_rail, begin, target, rounded_side, record, specialized):
    rounded = begin + (target - begin)
    assert (rounded - target) * rounded_side > 0
    flight = coast(coast_rail, begin, specialized=specialized)
    code, failed = group_advance([flight.native], target, record=record)
    assert (code, failed) == (0, -1)
    assert flight.sim.t == target
    # Both fixtures need a real positive residual IAS15 step. A time-label
    # assignment alone cannot produce this accepted dt_last_done.
    assert flight.sim.dt_last_done == math.ulp(target)
    assert_coast(flight, begin, target)
    if record:
        intervals = flight.native.trajectory_intervals()
        np.testing.assert_array_equal(intervals, [
            [begin, math.nextafter(target, -math.inf)],
            [math.nextafter(target, -math.inf), target],
        ])
        assert_sample_boundary(flight, begin, target)
        # The C ABI must also leave caller output untouched on coverage failure.
        output = (ct.c_double * 12)(*([123.] * 12))
        assert flight.native.lib.cde2_fc_trajectory_sample(
            ct.byref(flight.sim), (ct.c_double * 2)(target, math.nextafter(target, math.inf)),
            2, (ct.c_int32 * 1)(0), 1, 1, output, len(output)) == 13
        assert list(output) == [123.] * 12
    else:
        assert flight.native.trajectory_info()["cache_steps"] == 0


def test_ordinary_integrator_keeps_its_existing_last_step_policy(coast_rail):
    begin, target = 48 * .1, 60.1
    flight = coast(coast_rail, begin)
    assert flight.native.advance(target) == 0
    assert flight.sim.t == math.nextafter(target, -math.inf)
    assert flight.sim.dt_last_done == target - begin
    assert_coast(flight, begin, target)


@pytest.mark.parametrize("specialized", [False, True])
def test_public_group_endpoint_and_worker_count_preserve_bits(coast_rail, specialized):
    begin, target = 48 * .1, 60.1
    first = coast(coast_rail, begin, count=2, specialized=specialized, workers=1)
    second = coast(coast_rail, begin, count=2, specialized=specialized, workers=4)
    for flight in (first, second):
        flight.advance_to_boundary(target)
        assert flight.sim.t == target
        assert all(group.sim.t == target for group in flight.native.groups.sessions)
        assert all(group.native._force_specialization_enabled is specialized
                   for group in flight.native.groups.sessions)
        assert_coast(flight, begin, target)
        assert_sample_boundary(flight, begin, target)
    assert first.sim == second.sim
    assert first.native.trajectory_info() == second.native.trajectory_info()
    for a, b in zip(first.native.groups.sessions, second.native.groups.sessions):
        assert a.sim == b.sim
        np.testing.assert_array_equal(a.native.trajectory_intervals(), b.native.trajectory_intervals())
    query = [target, begin, begin, math.nextafter(target, -math.inf)]
    assert (NativeSampler(first, tuple(first.body_indices)).sample_trajectory(query).tobytes() ==
            NativeSampler(second, tuple(second.body_indices)).sample_trajectory(query).tobytes())


@pytest.mark.parametrize("begin", [2. ** 40 + .1, -(2. ** 40) + .1],
                         ids=["positive-epoch", "negative-epoch"])
def test_adjacent_epoch_boundary_equal_time_and_backward_rejection(coast_rail, begin):
    flight = coast(coast_rail, begin, count=2, workers=4)
    target = math.nextafter(begin, math.inf)
    flight.advance_to_boundary(target)
    assert flight.sim.t == target
    assert all(group.sim.t == target for group in flight.native.groups.sessions)
    assert_coast(flight, begin, target)
    assert_sample_boundary(flight, begin, target)
    groups = flight.native.groups.sessions
    before = [group.sim.__reduce__()[1][0] for group in groups]
    parent = flight.sim.__reduce__()[1][0]
    info = flight.native.trajectory_info()
    for record in (False, True):
        method = flight.native.advance_to_boundary if record else flight.native.advance
        assert method(target) == 0
        assert method(math.nextafter(target, -math.inf)) == 1
        assert [group.sim.__reduce__()[1][0] for group in groups] == before
        assert flight.sim.__reduce__()[1][0] == parent
        assert flight.native.trajectory_info() == info


def test_rounding_event_left_right_retained_window_and_snapshot_continuation(coast_rail):
    begin, target = 48 * .1, 60.1
    flight = coast(coast_rail, begin, count=2, workers=4)
    raw = definition(kind="impulse")
    flight.schedule(parse_plan(raw), target)
    event = flight.advance_to_boundary(target + 1)
    assert event["time_s"] == target and not event["continuous"]
    assert flight.sim.t == target
    assert event["left"]["ship"][1] == (.375, -.8125, 1.125)
    assert event["right"]["ship"][1][0] > event["left"]["ship"][1][0]
    assert flight.crafts["ship"].fuel_mass_kg < 100
    group = next(group for group in flight.native.groups.sessions if "ship" in group.body_indices)
    child = NativeSampler(group, ["ship"])
    np.testing.assert_array_equal(child.sample_trajectory([target])[0, 0],
                                  np.concatenate(event["left"]["ship"]))
    np.testing.assert_array_equal(NativeSampler(flight, ["ship"]).sample_trajectory([target])[0, 0],
                                  np.concatenate(event["right"]["ship"]))
    retained = SealedTrajectory(child)
    reader = None
    try:
        snapshot = {**flight.snapshot(), "rail": {"path": str(coast_rail.path),
                    "descriptor": coast_rail.descriptor.to_dict()}}
        assert snapshot["time_s"] == target
        assert all(group.sim.t == target for group in flight.native.groups.sessions)
        other, reader = restore(snapshot)
        assert other.sim.t == target
        assert all(group.sim.t == target for group in other.native.groups.sessions)
        before_events = len(flight.events)
        for runtime in (flight, other):
            runtime.advance_to_boundary(target + 7.25)
        assert flight.status() == other.status()
        assert flight.events[before_events:] == other.events
        for a, b in zip(flight.native.groups.sessions, other.native.groups.sessions):
            assert a.sim == b.sim
        values, kinds = retained.sample([target, begin, target])
        np.testing.assert_array_equal(values[0, 0], np.concatenate(event["left"]["ship"]))
        assert values[0].tobytes() == values[-1].tobytes()
        assert kinds[0] == kinds[-1] == 0
    finally:
        retained.close()
        if reader is not None:
            reader.close()


def test_unrepresentable_fixed_step_fails_without_losing_previous_epoch(coast_rail):
    begin = 2. ** 40 + .1
    flight = coast(coast_rail, begin, count=2, workers=4)
    reached = math.nextafter(begin, math.inf)
    flight.advance_to_boundary(reached)
    groups = flight.native.groups.sessions
    for group in groups:
        group.sim.ri_ias15.epsilon = 0
        group.sim.dt = 1e-8
        assert group.sim.t + group.sim.dt == group.sim.t
    before = [group.sim.__reduce__()[1][0] for group in groups]
    parent = flight.sim.__reduce__()[1][0]
    info = flight.native.trajectory_info()
    sampler = NativeSampler(flight, tuple(flight.body_indices))
    previous = sampler.sample_trajectory([begin, reached]).tobytes()
    assert flight.native.advance_to_boundary(reached + 1) != 0
    assert [group.sim.__reduce__()[1][0] for group in groups] == before
    assert flight.sim.__reduce__()[1][0] == parent
    assert flight.native.trajectory_info() == info
    assert sampler.sample_trajectory([begin, reached]).tobytes() == previous
    for group in groups:
        group.sim.dt = 1
    assert flight.native.advance_to_boundary(reached + 1) == 0
    assert flight.sim.t == reached + 1


def test_overflowing_remaining_interval_rejects_without_integrating(coast_rail):
    flight = coast(coast_rail, -1e308)
    flight.native.diagnostics()
    flight.sim.dt = 1e308
    target = 1e308
    assert math.isinf(target - flight.sim.t)
    before = flight.sim.__reduce__()[1][0]
    code, failed = group_advance([flight.native], target, record=True)
    assert code != 0 and failed == 0
    assert flight.sim.__reduce__()[1][0] == before
    assert flight.native.trajectory_info()["cache_steps"] == 0
    assert flight.native.metrics()["accepted_steps"] == 0
    assert flight.native.metrics()["force_calls"] == 0


@pytest.mark.parametrize("workers", [1, 4])
@pytest.mark.parametrize("record", [False, True])
def test_failed_group_rounding_transaction_restores_all_states_and_coverage(coast_rail, workers, record):
    begin, target = 48 * .1, 60.1
    flight = coast(coast_rail, 0, count=2, workers=workers)
    flight.advance_to_boundary(begin)
    groups = flight.native.groups.sessions
    for group in groups:
        group.sim.dt = 100
    groups[1].sim.exit_max_distance = 5
    before = [group.sim.__reduce__()[1][0] for group in groups]
    parent = flight.sim.__reduce__()[1][0]
    status = copy.deepcopy(flight.status())
    info = flight.native.trajectory_info()
    sampler = NativeSampler(flight, tuple(flight.body_indices))
    previous = sampler.sample_trajectory([0, begin]).tobytes()
    method = flight.native.advance_to_boundary if record else flight.native.advance
    code = method(target)
    assert code != 0 and code != 13
    assert [group.sim.__reduce__()[1][0] for group in groups] == before
    assert flight.sim.__reduce__()[1][0] == parent
    assert flight.status() == status
    assert flight.native.trajectory_info() == info
    assert sampler.sample_trajectory([0, begin]).tobytes() == previous
    groups[1].sim.exit_max_distance = 0
    assert method(target) == 0
    assert flight.sim.t == target
    assert all(group.sim.t == target for group in groups)
