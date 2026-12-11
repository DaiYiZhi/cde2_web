"""Exercise the separately built sim_core shared library in the managed WSL environment."""
import json
import math
import struct

import numpy as np
import pytest
import rebound

from cde2.sim_core import (
    GravitySourceDesc, MassiveBody, MassiveState, RailGravitySource, SimConfig, SimCoreWorld, SpawnDesc,
)
from cde2.streams.rail_table import RailTable


def make_world():
    return SimCoreWorld(SimConfig(worker_threads=4, initial_capacity=128))


def test_adaptive_batch_bounds_and_reference_coverage():
    with make_world() as world:
        source = GravitySourceDesc((0, 0, 0), 0, orbit_radius_m=200., angular_rate_rad_s=.01)
        world.set_analytic_gravity([source, GravitySourceDesc((7, 2, 3), 0)])
        ship = world.spawn(SpawnDesc((0, 5, 0), (3, 0, 0), fuel_mass_kg=1., max_thrust_n=2))
        target = world.spawn(SpawnDesc((2, 9, 3), (0, 1, 0)))
        world.set_closed_loop_guidance(ship, target, guidance_law=4)
        world.apply_pending_commands()
        result, missing = world.predict_adaptive_batch([ship, 0], max_horizon_s=10)
        assert result.status == 0 and not result.truncated and missing.status == 2
        assert result.times_s[0] == 0 and result.times_s[-1] == 10 and result.swept_rad == 0
        assert result.fuel_kg[-1] < 1 and world.time_s == 0
        regular, = world.predict_batch([ship], result.times_s)
        np.testing.assert_allclose(result.states, regular.states, rtol=1e-7, atol=1e-6)
        assert not missing.states.size and not missing.times_s.size
        for kwargs in ({"max_horizon_s": float("nan")}, {"max_turns": -1}, {"min_horizon_s": 9000},
                       {"max_angle_rad": float("inf")}, {"sampling_mode": 3}):
            invalid, = world.predict_adaptive_batch([ship], **kwargs)
            assert invalid.status == 1 and not invalid.times_s.size
        t, states = world.sample_gravity_body_adaptive(1, 0, 3000)
        assert t.tolist() == [0, 3000]
        np.testing.assert_equal(states[:, :3], [[7, 2, 3]]*2)
        t, states = world.sample_gravity_body_adaptive(0, 0, 400*math.pi, max_points=9)
        assert len(t) == 9 and t[-1] == 400*math.pi and np.all(np.diff(t) > 0)
        np.testing.assert_allclose(states, world.sample_gravity_body(0, t))


def test_ias15_windows_and_isolated_previews():
    massive = rebound.Simulation()
    massive.integrator = "ias15"
    massive.G = 1.0
    massive.add(m=5.0, x=-2.0, vy=-0.1)
    massive.add(m=2.0, x=5.0, vy=0.25)
    oracle = massive.copy()
    oracle.add(m=0, x=10.0, y=2.0, vy=0.8)

    def endpoints():
        rows = []
        for i, p in enumerate(massive.particles):
            other = massive.particles[1-i]
            delta = np.asarray(other.xyz) - np.asarray(p.xyz)
            acceleration = massive.G * other.m * delta / np.linalg.norm(delta)**3
            rows.append(MassiveState(tuple(p.xyz), tuple(p.vxyz), tuple(acceleration)))
        return rows

    with make_world() as world:
        ship = world.spawn(SpawnDesc((10, 2, 0), (0, 0.8, 0)))
        for end in (0.125, 0.25):
            start = massive.t
            left = endpoints()
            massive.integrate(end)
            right = endpoints()
            bodies = [MassiveBody(a, b, massive.G*p.m) for a, b, p in zip(left, right, massive.particles)]
            world.set_dynamic_massive_gravity(start, end, bodies)
            with pytest.raises(RuntimeError):
                world.set_dynamic_massive_gravity(end, end, bodies)
            result, missing = world.predict_batch([ship, 0], [start, end])
            assert result.status == 0 and missing.status == 2 and missing.states.shape == (0, 6)
            assert world.predict_batch([ship], [end + 0.01])[0].status == 4
            assert world.predict_batch([ship], [end, start])[0].status == 1
            with pytest.raises(RuntimeError):
                world.step(end - start + 0.01)
            assert world.time_s == start
            world.step(end - start)
            oracle.integrate(end)
            expected = [*oracle.particles[2].xyz, *oracle.particles[2].vxyz]
            np.testing.assert_allclose(world.pack_kinematics()[0], expected, rtol=0, atol=1e-9)
            np.testing.assert_allclose(result.states[-1], expected, rtol=0, atol=1e-9)
        assert world.predict_batch([], []) == []


@pytest.mark.parametrize("version", [1, 2])
def test_rail_file_units_force_and_planet_indices(tmp_path, version):
    path = tmp_path / "两颗 天体.trk"
    header = {
        "frame_count": 2, "body_count": 2, "sample_dt_seconds": 2, "duration_seconds": 2,
        "bodies": [{"body_id": "unused"}, {"body_id": "source"}],
        "units": {"position": "km", "velocity": "km/s", "time": "s", "mass": "kg"},
    }
    if version == 2:
        header.update(schema="cde2.trajectory_rails.v2", version=2, interpolation="hermite-v1",
                      t_start_seconds=0, t_end_seconds=2, frame="J2000", observer="SSB", abcorr="NONE",
                      epoch="fixture", et_start_seconds_tdb=0, source={})
    encoded = json.dumps(header).encode()
    frames = np.zeros((2, 2, 6), dtype="<f8")
    frames[:, 1, 0] = [1.0, 1.25]
    frames[:, 1, 3] = 0.125
    path.write_bytes(f"CDE2TRK{version}".encode() + struct.pack("<I", len(encoded)) + encoded + frames.tobytes())
    table = RailTable(path)
    try:
        state = np.asarray(table.sample_selected(0, [1])[0]) * 1000
    finally:
        table.close()
    with make_world() as rail, make_world() as reference:
        rail.set_rail_gravity(path, [RailGravitySource(1, 2, 20)])
        reference.set_analytic_gravity([GravitySourceDesc(tuple(state[:3]), 2, 20, tuple(state[3:]))])
        for world in (rail, reference):
            world.spawn(SpawnDesc((1030, 5, 0), (0, 0, 0), bounding_radius_m=1))
        with pytest.raises(RuntimeError):
            rail.set_rail_gravity(path, [RailGravitySource(2, 2)])
        with pytest.raises(RuntimeError):
            rail.set_rail_gravity(path, [], meters_per_unit=1)
        for world in (rail, reference):
            world.step(0.125)
        np.testing.assert_allclose(rail.pack_kinematics(), reference.pack_kinematics(), atol=1e-12, rtol=0)
        impact, = rail.query_proximity()
        assert impact.planet_index == 1 and impact.entity_b == 0
        assert impact.t_contact_s == pytest.approx(reference.query_proximity()[0].t_contact_s)


def test_boundary_commands_events_and_batch():
    with make_world() as world:
        desc = SpawnDesc((10, 0, 0), (1, 0, 0), dry_mass_kg=100, fuel_mass_kg=5)
        ships = [world.spawn(desc) for _ in range(80)]
        ship = ships[0]
        world.set_mass(ship, 200, 10)
        world.set_propulsion_limits(ship, 5, 300)
        world.set_external_thrust(ship, (0, 1, 0), 1)
        world.set_coast(ship)
        world.set_flags(ship, 15)
        world.apply_impulse(ship, (1, 0, 0))
        world.apply_impulse(ship, (1e5, 0, 0))  # exceeds available propellant
        assert world.view_soa()["dry_mass_kg"][0] == 100
        world.step(0.125)
        view = world.view_soa()
        assert view["revisions"][0] == 7 and view["revisions"][1] == 1
        assert view["fuel_mass_kg"][0] == pytest.approx(210 * math.exp(-1/(300*9.80665)) - 200)
        assert view["vx"][0] == 2 and view["flags"][0] == 15
        events = world.get_events()
        assert len(events) == 81 and [e.kind for e in events[:2]] == [1, 4]
        assert events == world.get_events()
        assert len(world.query_proximity()) == 80*79//2
        world.set_external_thrust(ship, (0, 1, 0), 1)
        world.step(0.125)
        positions = world.pack_kinematics().copy()
        ids = [ships[1], ship, ships[1]]
        previews = world.predict_batch(ids, [0.25, 0.5])
        assert [p.entity_id for p in previews] == ids and all(p.status == 0 for p in previews)
        np.testing.assert_array_equal(previews[0].states, previews[2].states)
        assert previews[1].fuel_kg[-1] < world.predict_batch([ship], [0.5], coast=True)[0].fuel_kg[-1]
        np.testing.assert_array_equal(world.pack_kinematics(), positions)
        assert world.despawn(ship)
        with pytest.raises(RuntimeError):
            world.set_coast(ship)
        assert world.predict_batch([ship, ids[0]], [0.5])[1].status == 0


def test_surface_event_contact_intervals_and_end_of_tick_radius():
    with make_world() as world:
        world.set_analytic_gravity([GravitySourceDesc((0, 0, 0), 0, 5, (2, 0, 0))])
        moving = world.spawn(SpawnDesc((-20, 0, 0), (42, 0, 0), bounding_radius_m=1))
        marker = world.spawn(SpawnDesc((2, 0, 0), (0, 0, 0), bounding_radius_m=1, flags=1))
        with pytest.raises(RuntimeError):
            world.query_radius((0, 0, 0), 1)
        world.step(1)
        event, = [e for e in world.get_events() if e.kind == 6]
        hit, = world.query_proximity()
        assert event.time_s == hit.t_contact_s == pytest.approx(0.35)
        assert event.normal == hit.normal == (-1, 0, 0)
        assert event.aux_id == hit.planet_index == 0 and event.entity_a == moving
        assert hit.exit_fraction == pytest.approx(0.65)
        assert hit.contact_pos_m == pytest.approx((-4.3, 0, 0))
        assert hit.rel_vel_m_s == pytest.approx((40, 0, 0))
        assert world.query_radius((0, 0, 0), 1) == [marker]
        assert world.query_radius((0, 0, 0), 25) == [moving, marker]
        for bad in (-1, math.nan, math.inf):
            with pytest.raises(RuntimeError):
                world.query_radius((0, 0, 0), bad)
        assert world.despawn(marker)
        with pytest.raises(RuntimeError):
            world.query_radius((0, 0, 0), 25)
        world.step(1)
        assert world.query_radius((0, 0, 0), 25) == []
        assert all(e.kind != 6 for e in world.get_events())
