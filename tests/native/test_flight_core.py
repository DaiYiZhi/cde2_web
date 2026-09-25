"""Exercise the actual shared library; absence/ABI mismatch is a gate failure."""
import ctypes as ct
import gc
import warnings
from concurrent.futures import ThreadPoolExecutor

import pytest
import rebound

from cde2.maneuvers.native import NativeContext, library


def test_native_abi_and_atomic_buffer_validation():
    lib = library()
    assert lib.cde2_fc_abi() == 1
    assert len(lib.cde2_fc_rebound_header()) == 64
    sim = rebound.Simulation()
    sim.add(x=1, y=2, z=3, vx=4, vy=5, vz=6)
    native = NativeContext(sim)
    assert list(native.states([0])) == [1, 2, 3, 4, 5, 6]
    with pytest.raises(RuntimeError):
        native.states([0, 1])
    out = (ct.c_double*6)(*([123]*6))
    assert lib.cde2_fc_states(ct.byref(sim), (ct.c_int32*1)(0), 1, out, 5)
    assert list(out) == [123]*6


def test_context_ownership_copy_restore_cleanup_and_parallel_simulations():
    gc.collect()
    before = library().cde2_fc_contexts()
    def run(offset):
        sim = rebound.Simulation()
        sim.G = 0
        sim.integrator = "ias15"
        sim.ri_ias15.adaptive_mode = "individual"
        sim.add(x=offset, vx=1)
        core = NativeContext(sim)
        sim.integrate(10)
        assert core.calls > 0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            clone = rebound.Simulation(sim.__reduce__()[1][0])
        other = NativeContext(clone)
        assert other.calls == 0
        clone.integrate(20)
        assert list(core.states([0]))[0] == pytest.approx(offset+10)
        assert list(other.states([0]))[0] == pytest.approx(offset+20)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(run, range(100)))
    gc.collect()
    assert library().cde2_fc_contexts() == before


def test_foreign_callback_is_not_overwritten():
    sim = rebound.Simulation()
    sim.additional_forces = lambda _ptr: None
    with pytest.raises(RuntimeError):
        NativeContext(sim)


def test_batch_sampling_owns_output_and_validates_before_propagation(tmp_path):
    from cde2.maneuvers.native import NativeSampler
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    table = rail_fixture(tmp_path)
    try:
        sim = rebound.Simulation()
        sim.G = 0
        sim.add(x=1, vx=2)
        sim.integrator = "ias15"
        core = NativeContext(sim)
        core.configure_rail(table, 0, [], 0)
        flight = FlightDynamics(sim, Units(1000), {"ship": 0}, native=core)
        sampler = NativeSampler(flight, ["moon", "ship", "earth"])
        first = sampler.sample()
        rows, code = sampler.batch([1, 2, 10])
        assert code == 0 and rows.shape == (3, 3, 6)
        assert rows[:, 1, 0].tolist() == pytest.approx([3000, 5000, 21000])
        assert first[1, 0] == 1000
        assert rows[-1, 0].tolist() == pytest.approx([v*1000 for v in table.sample(10)[1]])
        rows, code = sampler.batch([11, 9])
        assert code and len(rows) == 0 and sim.t == 10
    finally:
        table.close()


def rail_fixture(tmp_path, frames=3, dt=10):
    import json
    import struct
    from cde2.streams.rails import RailTable
    bodies = [{"body_id": "earth", "mass_kg": 5.972168e24}, {"body_id": "moon", "mass_kg": 7.342e22}]
    values = [[0., float(k), 0., 0., .1, 0., 384400000.+1000*k, 100.*k, 0., 100., 10., 0.]
              for k in range(frames)]
    header = json.dumps({"frame_count": frames, "body_count": 2, "sample_dt_seconds": dt,
        "bodies": bodies, "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"}}).encode()
    path = tmp_path / "rail with spaces 星历.trk"
    flat = [v for row in values for v in row]
    path.write_bytes(b"CDE2TRK1"+struct.pack("<I", len(header))+header+struct.pack(f"<{len(flat)}d", *flat))
    return RailTable(path)


@pytest.mark.parametrize("frames,dt", [(1, 10), (3, 10), (3, 0)])
def test_rail_sampling_matches_linear_reference_at_edges_and_reverse_times(tmp_path, frames, dt):
    table = rail_fixture(tmp_path, frames, dt)
    sim = rebound.Simulation()
    sim.G = 0
    core = NativeContext(sim)
    core.configure_rail(table, 6.6743e-11, [(0, 5.972168e24), (1, 7.342e22)], 0)
    try:
        for t in [-100, 0, 1.25, 9.99, 10, 20, 100, 1.25, 1.25, 0]:
            expected = [v for row in table.sample(t) for v in row]
            assert list(core.rail_sample(t)) == expected
        table.close()
        # Mapping lifetime does not depend on the Python reader remaining open.
        assert list(core.rail_sample(0))[:3] == [0, 0, 0]
    finally:
        table.close()


def test_rail_forces_recompute_same_time_state_and_restore_gravity_mode(tmp_path):
    table = rail_fixture(tmp_path)
    sim = rebound.Simulation()
    sim.G = 0
    sim.integrator = "ias15"
    sim.add(x=7e6, vy=7500)
    sim.add(x=8e6, vy=7300)
    core = NativeContext(sim)
    core.configure_rail(table, 6.6743e-11, [(0, 5.972168e24), (1, 7.342e22)], 2)
    try:
        for x in [7e6, 8e6, 7e6]:
            sim.particles[0].x = x
            for p in sim.particles:
                p.ax = p.ay = p.az = 0
            sim._additional_forces(ct.byref(sim))
            for p in sim.particles:
                expected = [0., 0., 0.]
                for state, mass in zip(table.sample(sim.t), [5.972168e24, 7.342e22]):
                    d = [state[0]-p.x, state[1]-p.y, state[2]-p.z]
                    inv = (sum(v*v for v in d)+4)**-.5
                    factor = 6.6743e-11*mass*inv*inv*inv
                    expected = [a+v*factor for a, v in zip(expected, d)]
                assert [p.ax, p.ay, p.az] == pytest.approx(expected, rel=2e-15, abs=1e-18)
        sim.reset_integrator()
        assert sim.gravity == "basic"
        core.bind()
        assert sim.gravity == "none"
        sim.integrate(1)
        assert core.calls > 3
        assert not core.error()
    finally:
        table.close()


def test_rail_native_live_preview_and_python_reference_agree(tmp_path, monkeypatch):
    import copy
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units, parse_plan
    from cde2.maneuvers.preview import restore
    from tests.unit.test_native_maneuvers import definition
    table = rail_fixture(tmp_path)
    sim = rebound.Simulation()
    sim.G = 0
    sim.integrator = "ias15"
    sim.add(x=7e6, vy=7546.053)
    initial = FlightDynamics(sim, Units(1), {"ship": 0})
    initial.register("ship", 0)
    snapshot = initial.snapshot()
    snapshot["rail"] = {"path": str(table.path), "softening": 0}
    raw = definition(kind="impulse")
    raw["segments"][0]["start_s"] = 2
    burn = definition(duration=5)["segments"][0]
    burn.update(id="burn", start_s=4)
    raw["segments"].append(burn)
    try:
        monkeypatch.setenv("CDE2_FLIGHT_BACKEND", "python")
        reference, ref_table = restore(copy.deepcopy(snapshot))
        monkeypatch.setenv("CDE2_FLIGHT_BACKEND", "native")
        actual, native_table = restore(copy.deepcopy(snapshot))
        try:
            for runtime in [reference, actual]:
                runtime.schedule(parse_plan(raw), 0)
                for t in [0, 3, 7, 10, 3600]:
                    runtime.advance(t)
            assert actual.state("ship", 3600)[0] == pytest.approx(reference.state("ship", 3600)[0], abs=.001)
            assert actual.state("ship", 3600)[1] == pytest.approx(reference.state("ship", 3600)[1], abs=1e-6)
            assert actual.crafts["ship"].fuel_mass_kg == reference.crafts["ship"].fuel_mass_kg
            assert actual.sim.gravity == "none"
            assert [n["node_id"] for n in actual.nodes] == ["node1", "burn"]
        finally:
            ref_table.close()
            native_table.close()
    finally:
        table.close()


@pytest.mark.parametrize("direction", [
    {"mode": "vector", "vector": [1, 2, 3]},
    {"mode": "target", "point_m": [100, 200, 300]},
    {"mode": "frame", "frame": "RTN", "reference_body_id": "reference", "vector": [0, 1, 0]},
    {"mode": "frame", "frame": "VNB", "reference_body_id": "reference", "vector": [0, 0, 1]},
    {"mode": "curve", "keys": [{"t_s": 0, "vector": [1, 0, 0]}, {"t_s": 10, "vector": [0, 1, 0]}]},
])
@pytest.mark.parametrize("length", [.01, 1, 1000])
def test_native_thrust_matches_python_with_units_and_current_reference_state(monkeypatch, direction, length):
    from cde2.maneuvers.model import parse_plan
    from tests.unit.test_native_maneuvers import flight, definition
    outputs = []
    for backend in ["python", "native"]:
        monkeypatch.setenv("CDE2_FLIGHT_BACKEND", backend)
        runtime = flight(length)
        runtime.sim.add(m=0, vx=2/length)
        runtime.body_indices["reference"] = 1
        runtime.schedule(parse_plan(definition(direction=direction)), 0)
        if backend == "native":
            def forbidden(_ptr):
                raise AssertionError("the numerical force callback returned to Python")
            runtime._additional_forces = forbidden
        for t in [0, 1.25, 3, 10, 20]:
            runtime.advance(t)
        outputs.append((runtime.state("ship", 20), runtime.crafts["ship"].fuel_mass_kg))
    assert outputs[1][0][0] == pytest.approx(outputs[0][0][0], abs=2e-7)
    assert outputs[1][0][1] == pytest.approx(outputs[0][0][1], abs=2e-8)
    assert outputs[1][1] == pytest.approx(outputs[0][1], abs=1e-10)


def test_native_ordered_mass_prefix_dense_keys_and_nonmonotonic_queries():
    import copy
    import math
    from cde2.maneuvers.model import parse_plan
    from cde2.maneuvers.native import NativePlan
    from tests.unit.test_native_maneuvers import definition
    raw = definition()
    burn = raw["segments"][0]
    burn["duration_s"] = 1
    burn["thrust_curve"] = [{"t_s": i/255, "thrust_n": .1+(i%2)*.1} for i in range(256)]
    impulse = definition(kind="impulse")["segments"][0]
    impulse["delta_v_m_s"] = .01
    raw["segments"] = []
    for i in range(128):
        segment = copy.deepcopy(burn if i%2 else impulse)
        segment.update(id=f"node_{i}", start_s=2*i)
        raw["segments"].append(segment)
    plan = parse_plan(raw)
    native = NativePlan(plan, 100, 850, {})
    for t in [math.inf, 200, 10, 0, -1, 21.234, 8, 250.2, math.nextafter(4, -math.inf), 4, 4]:
        assert native.remaining(t) == pytest.approx(100-plan.fuel_used(100, 850, t), abs=2e-10)
    start = 1e12
    now = math.nextafter(start+2, -math.inf)
    assert native.next_boundary(now, start, start+10) == start+2
    assert native.next_boundary(start+2, start, start+10) > start+2


def test_native_failure_restores_ias15_checkpoint_and_keeps_fuel_pure():
    from cde2.maneuvers.model import parse_plan
    from cde2.maneuvers.native import NativePlan
    from tests.unit.test_native_maneuvers import definition
    sim = rebound.Simulation()
    sim.G = 0
    sim.integrator = "ias15"
    sim.ri_ias15.adaptive_mode = "individual"
    sim.add(vx=1)
    core = NativeContext(sim)
    sim.integrate(2)
    plan = parse_plan(definition(direction={"mode": "target", "point_m": [sim.particles[0].x, 0, 0]}))
    compiled = NativePlan(plan, 100, 850, {})
    core.set_burns([(compiled, 0, "node1", sim.t)], 1)
    before = sim.__reduce__()[1][0]
    before_calls = core.calls
    assert core.advance(3) == 6
    assert core.calls > before_calls
    assert core.failed_particle == 0
    assert sim.__reduce__()[1][0] == before
    assert compiled.remaining(0) == 100
    assert compiled.remaining(3) == compiled.remaining(3)
    core.set_burns([], 1)
    assert core.advance(3) == 0
    assert sim.particles[0].x == pytest.approx(3)

def test_p0_metrics_are_opt_in_exact_and_do_not_change_numerics(tmp_path):
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.native import NativeSampler
    from cde2.maneuvers.preview import restore
    table = rail_fixture(tmp_path)
    try:
        sim = rebound.Simulation()
        sim.G = 0
        sim.add(x=7e6, vy=7546)
        core = NativeContext(sim)
        core.configure_rail(table, 6.6743e-11, [(0, 5.972168e24)], 0)
        flight = FlightDynamics(sim, Units(1), {"ship": 0}, native=core)
        snapshot = {**flight.snapshot(), "rail": {"path": str(table.path), "softening": 0}}
        plain, plain_table = restore(snapshot)
        measured, measured_table = restore(snapshot)
        try:
            measured.native.diagnostics()
            baseline_steps = measured.sim.steps_done
            a, code_a = NativeSampler(plain, ["ship", "earth"]).batch([1, 2, 3, 4, 5, 6, 7, 8])
            b, code_b = NativeSampler(measured, ["ship", "earth"]).batch([1, 2, 3, 4, 5, 6, 7, 8])
            assert code_a == code_b == 0
            assert (a == b).all()
            assert plain.sim.dt == measured.sim.dt
            m = measured.native.metrics()
            assert m["checkpoints"] == 1
            assert m["advances"] == m["samples"] == 8
            assert m["batches"] == 1 and m["sampled_rows"] == 16
            assert m["checkpoint_bytes"] == len(snapshot["simulation"])
            assert m["accepted_steps"] == measured.sim.steps_done-baseline_steps > 0
            assert m["force_calls"] == measured.native.calls > 0
            assert m["rail_queries"] >= m["rail_evaluations"] > 0
            assert m["integrate_cpu_ns"] > 0 and m["checkpoint_wall_ns"] > 0
            assert all(v == 0 for v in plain.native.metrics().values())
            measured.native.diagnostics(False)
            assert measured.native.advance(9) == 0
            assert measured.native.metrics() == m
            measured.native.diagnostics()
            assert all(v == 0 for v in measured.native.metrics().values())
            output = (ct.c_uint64*16)(*([99]*16))
            assert measured.native.lib.cde2_fc_metrics(ct.byref(measured.sim), output, 15) != 0
            assert list(output) == [99]*16
        finally:
            plain_table.close()
            measured_table.close()
    finally:
        table.close()


def test_p0_rejected_trials_and_thread_local_observers():
    def run(_):
        sim = rebound.Simulation()
        sim.G = 1
        sim.add(m=1)
        sim.add(x=1, vy=1)
        sim.dt = 100
        core = NativeContext(sim)
        core.diagnostics()
        assert core.advance(2) == 0
        result = core.metrics()
        assert result["rejected_steps"] > 0
        assert result["accepted_steps"] == sim.steps_done
        assert result["checkpoints"] == 0
        # The scoped observer was released, including between repeated calls.
        assert core.advance(3) == 0
        return tuple(core.states([1])), result["rejected_steps"]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, range(12)))
    assert all(result == results[0] for result in results)


def test_p0_diagnostics_observer_does_not_escape_failure(tmp_path):
    table = rail_fixture(tmp_path)
    try:
        sim = rebound.Simulation()
        sim.G = 0
        sim.add(x=1e-200)
        core = NativeContext(sim)
        core.configure_rail(table, 1e300, [(0, 1e300)], 0)
        core.diagnostics()
        before = list(core.states([0]))
        assert core.advance(1) != 0
        assert list(core.states([0])) == before and sim.t == 0
        assert core.metrics()["rollbacks"] == 1
        core.configure_rail(table, 0, [], 0)
        sim.ri_ias15.adaptive_mode = "individual"
        assert core.advance(1) == 0
        assert core.metrics()["checkpoints"] == 2
    finally:
        table.close()
