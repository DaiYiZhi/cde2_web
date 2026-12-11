"""Phase 2 numerical acceptance against a separate, vendored REBOUND IAS15 simulation."""
import json
import math
from pathlib import Path

import numpy as np
import pytest
import rebound

from cde2.sim_core import GravitySourceDesc, SimConfig, SimCoreWorld, SpawnDesc, compile_plan


G0 = 9.80665
EARTH, MOON, SEPARATION = 3.986004418e14, 4.9048695e12, 384400000.
RADIUS = 7.e6
PERIOD = 2 * math.pi * math.sqrt(RADIUS**3 / EARTH)
EXAMPLE = Path(__file__).resolve().parents[2] / "examples/maneuvers/earth_transfer.json"
X_DIRECTION = {"mode": "vector", "vector": [1, 0, 0]}


def world(method=1):
    return SimCoreWorld(SimConfig(worker_threads=4, initial_capacity=8, integrator_kind=method,
                                  abs_tol=1.e-9, rel_tol=1.e-12, max_dt_s=120.))


def plan(*segments):
    return compile_plan({"schema": "cde2.maneuver-plan.v1", "id": "orbit", "body_id": "ship",
                         "segments": list(segments)}, {"earth": 1})


def impulse(start, dv=1., direction=X_DIRECTION, name="impulse"):
    return {"kind": "impulse", "id": name, "start_s": start, "isp_s": 300., "delta_v_m_s": dv,
            "direction": direction}


def burn(start, duration, initial, final, direction=X_DIRECTION):
    return {"kind": "burn", "id": "burn", "start_s": start, "duration_s": duration, "isp_s": 300.,
            "thrust_curve": [{"t_s": 0., "thrust_n": initial}, {"t_s": duration, "thrust_n": final}],
            "direction": direction}


def spacecraft(fuel=100., position=(0, 0, 0), velocity=(0, 0, 0)):
    return SpawnDesc(position, velocity, dry_mass_kg=850., fuel_mass_kg=fuel, max_thrust_n=1000.)


def earth_moon_oracle():
    omega = math.sqrt((EARTH + MOON) / SEPARATION**3)
    earth_x = -SEPARATION * MOON / (EARTH + MOON)
    moon_x = SEPARATION + earth_x
    sim = rebound.Simulation()
    sim.integrator = "ias15"
    sim.G = 1.
    sim.add(m=EARTH, x=earth_x, vy=earth_x * omega)
    sim.add(m=MOON, x=moon_x, vy=moon_x * omega)
    v = earth_x * omega + math.sqrt(EARTH / RADIUS)
    ship = spacecraft(position=(earth_x + RADIUS, 0, 0), velocity=(0, v, 0))
    sim.add(m=0, x=ship.position_m[0], vy=v)
    # Put Earth second on the sim_core side to exercise a nonzero RTN reference.
    sources = [GravitySourceDesc((0, 0, 0), mu, orbit_radius_m=abs(x), angular_rate_rad_s=omega,
                                 initial_phase_rad=0 if x > 0 else math.pi)
               for x, mu in ((moon_x, MOON), (earth_x, EARTH))]
    return sim, ship, sources


def test_earth_transfer_vs_ias15():
    oracle, desc, sources = earth_moon_oracle()
    compiled = compile_plan(json.loads(EXAMPLE.read_text(encoding="utf8")), {"earth": 1})
    dry = desc.dry_mass_kg
    mass_after_impulse = (dry + desc.fuel_mass_kg) * math.exp(-20. / (300 * G0))
    oracle.particles[2].vy += 20.
    oracle.integrate(600.)

    def finite_burn(ptr):
        sim = ptr.contents
        elapsed = min(120., max(0., sim.t - 600.))
        if elapsed <= 30.:
            force = 200. * elapsed / 30.
            area = elapsed * force / 2
        elif elapsed <= 90.:
            force = 200.
            area = 3000. + 200. * (elapsed - 30.)
        else:
            force = 200. * (120. - elapsed) / 30.
            area = 15000. + .5 * (200. + force) * (elapsed - 90.)
        earth, craft = sim.particles[0], sim.particles[2]
        r = np.asarray(craft.xyz) - earth.xyz
        v = np.asarray(craft.vxyz) - earth.vxyz
        tangent = np.cross(np.cross(r, v), r)
        accel = tangent * (force / ((mass_after_impulse - area / (300 * G0)) * np.linalg.norm(tangent)))
        craft.ax += accel[0]
        craft.ay += accel[1]
        craft.az += accel[2]

    oracle.additional_forces = finite_burn
    oracle.force_is_velocity_dependent = 1
    for boundary in (630., 690., 720.):
        oracle.integrate(boundary)
    # Every later callback has zero thrust. IAS15 remains the sole oracle integrator.
    expected_fuel = mass_after_impulse - dry - 18000. / (300 * G0)
    with world() as live:
        live.set_analytic_gravity(sources)
        entity = live.spawn(desc)
        samples = np.unique(np.r_[np.linspace(0., PERIOD, 2049), 3600.])
        preview = live.preview_plan(entity, compiled, samples)
        assert live.time_s == 0 and live.view_soa()["fuel_mass_kg"][0] == desc.fuel_mass_kg
        live.commit_plan(preview)
        for end in (3600., PERIOD):
            oracle.integrate(end)
            expected = np.array([*oracle.particles[2].xyz, *oracle.particles[2].vxyz])
            while live.time_s < end:
                live.step(min(37., end - live.time_s))
            state = live.pack_kinematics()[0]
            fuel = live.view_soa()["fuel_mass_kg"][0]
            ep = np.linalg.norm(state[:3] - expected[:3])
            ev = np.linalg.norm(state[3:] - expected[3:])
            ef = abs(fuel - expected_fuel)
            print(f"t={end:.3f} s IAS15 position={ep:.4g} m velocity={ev:.4g} m/s fuel={ef:.4g} kg")
            assert ep < .1 and ev < 1e-4 and ef < 1e-6
            row = np.searchsorted(samples, end)
            assert np.linalg.norm(preview.states[row, :3] - state[:3]) < .01
            assert np.linalg.norm(preview.states[row, 3:] - state[3:]) < 1e-5
            assert abs(preview.fuel_kg[row] - fuel) < 1e-9


@pytest.mark.parametrize("method", [0, 1])
def test_future_revision_and_one_shot_impulses(method):
    with world(method) as live:
        ship = live.spawn(spacecraft())
        live.spawn(spacecraft())
        old = plan(burn(0, 5, 100, 100), impulse(5, 10))
        live.commit_plan(live.preview_plan(ship, old, [0, 5, 8]))
        live.step(1.)
        revisions = live.view_soa()["revisions"].copy()
        before = live.view_soa()["fuel_mass_kg"][0]
        new = plan(impulse(0, 2), burn(0, 2, 50, 50))
        edit = live.preview_plan(ship, new, [1, 4, 5, 5, 7], effective_time_s=5.)
        np.testing.assert_array_equal(edit.states[2], edit.states[3])
        np.testing.assert_array_equal(live.view_soa()["revisions"], revisions)
        live.commit_plan(edit)
        # Accepting a future revision bumps the entity revision immediately at the command boundary.
        np.testing.assert_array_equal(live.view_soa()["revisions"], revisions + [1, 0])
        future = live.predict_batch([ship], [4, 5, 7])[0]
        assert future.status == 0
        np.testing.assert_allclose(future.states, edit.states[[1, 2, 4]], rtol=0, atol=1e-11)
        live.step(3.)
        np.testing.assert_array_equal(live.view_soa()["revisions"], revisions + [1, 0])
        live.step(1.)
        assert [(e.time_s, e.scalar_a) for e in live.get_events() if e.kind == 4] == [(5., 2.)]
        np.testing.assert_array_equal(live.view_soa()["revisions"], revisions + [1, 0])
        mass_at_switch = (850. + before - 400. / (300 * G0)) * math.exp(-2. / (300 * G0))
        assert live.view_soa()["fuel_mass_kg"][0] == pytest.approx(mass_at_switch - 850., abs=2e-12)
        live.step(2.)
        assert not [e for e in live.get_events() if e.kind == 4]
        np.testing.assert_allclose(live.pack_kinematics()[0], edit.states[-1], rtol=0, atol=1e-10)
        assert live.view_soa()["fuel_mass_kg"][0] == pytest.approx(edit.fuel_kg[-1], abs=2e-12)


@pytest.mark.parametrize("method", [0, 1])
def test_depletion_direction_and_engine_clipping(method):
    with world(method) as live:
        fuel = 250. / (300 * G0)  # area under 20*t reaches 250 N s at t=5
        ship = live.spawn(spacecraft())
        candidate = plan(burn(0, 10, 0, 200, {"mode": "target", "point_m": [10000, 0, 0]}))
        edit = live.preview_plan(ship, candidate, [0, 5, 10])
        live.commit_plan(edit)
        # Changing the tank after confirmation must interrupt the live burn inside the next tick.
        live.set_mass(ship, 850., fuel)
        live.step(2.)
        after_mass_change = live.predict_batch([ship], [5., 10.])[0]
        live.step(8.)
        assert after_mass_change.status == 0
        assert after_mass_change.fuel_kg[-1] == live.view_soa()["fuel_mass_kg"][0] == 0
        assert [e.time_s for e in live.get_events() if e.kind == 3] == pytest.approx([5.], abs=1e-12)
        expected_v = 300 * G0 * math.log1p(fuel / 850.)
        assert live.pack_kinematics()[0, 3] == pytest.approx(expected_v, abs=2e-10)
        assert live.view_soa()["tx"][0] == 0
        live.step(.5)
        assert not [e for e in live.get_events() if e.kind == 3]
        with pytest.raises(RuntimeError, match="code 4"):
            live.preview_plan(ship, candidate, [live.time_s + 10])
        ship = live.spawn(spacecraft())
        clip = live.preview_plan(ship, plan(burn(0, 10, 0, 2000)), [live.time_s + 10])
        assert clip.fuel_kg[-1] == pytest.approx(100. - 7500. / (300 * G0), abs=1e-11)


def test_direction_curve_vnb_and_failed_preview_isolation():
    with world() as live:
        live.set_analytic_gravity([GravitySourceDesc((0, 0, 0), 0), GravitySourceDesc((1000, 0, 0), 0)])
        ship = live.spawn(spacecraft(position=(1010, 0, 0), velocity=(0, 10, 0)))
        curve = {"mode": "curve", "frame": "VNB", "reference_body_id": "earth",
                 "keys": [{"t_s": 0, "vector": [1, 0, 0]}, {"t_s": 1, "vector": [0, 1, 0]}]}
        preview = live.preview_plan(ship, plan(burn(0, 1, 100, 100, curve)), [.5, 1])
        assert preview.states[-1, 4] > 10 and preview.states[-1, 5] > 0
        curve["keys"][-1]["vector"] = [-1, 0, 0]
        with pytest.raises(ValueError):
            plan(burn(0, 1, 100, 100, curve))
        with pytest.raises(RuntimeError):
            live.preview_plan(ship, plan(impulse(0, direction={"mode": "target", "point_m": [1010, 0, 0]})), [0])
        with pytest.raises(ValueError, match="Unknown orbital reference"):
            compile_plan(json.loads(EXAMPLE.read_text(encoding="utf8")), {})
        live.commit_plan(preview)
        live.step(1.)
        np.testing.assert_allclose(live.pack_kinematics()[0], preview.states[-1], atol=1e-9, rtol=0)


def test_failed_revision_can_retry_from_the_same_state():
    reference = [GravitySourceDesc((0, 0, 0), 0), GravitySourceDesc((0, 0, 0), 0)]
    with world() as live:
        live.set_analytic_gravity(reference)
        ship = live.spawn(spacecraft(position=(10, 0, 0), velocity=(0, 1, 0)))
        live.spawn(spacecraft(velocity=(5, 0, 0)))
        candidate = plan(impulse(0, direction={"mode": "frame", "frame": "RTN", "reference_body_id": "earth",
                                              "vector": [0, 1, 0]}))
        edit = live.preview_plan(ship, candidate, [1.5, 2.5], effective_time_s=1.5)
        live.commit_plan(edit)
        live.step(.5)
        before = live.pack_kinematics()
        fuel = live.view_soa()["fuel_mass_kg"].copy()
        revisions = live.view_soa()["revisions"].copy()
        events = live.get_events()
        live.set_analytic_gravity([])
        with pytest.raises(RuntimeError):
            live.step(2.)
        assert live.time_s == .5 and live.get_events() == events
        np.testing.assert_array_equal(live.pack_kinematics(), before)
        np.testing.assert_array_equal(live.view_soa()["fuel_mass_kg"], fuel)
        np.testing.assert_array_equal(live.view_soa()["revisions"], revisions)
        live.set_analytic_gravity(reference)
        live.step(2.)
        assert [e.time_s for e in live.get_events() if e.kind == 4] == [1.5]
        np.testing.assert_allclose(live.pack_kinematics()[0], edit.states[-1], rtol=0, atol=1e-11)


def test_100_preview_commit_execute_cycles_and_stale_tokens():
    with world() as live:
        ship = live.spawn(spacecraft())
        compiled = plan(impulse(0, .25))
        for i in range(1, 101):
            start = live.time_s
            preview = live.preview_plan(ship, compiled, [start + .25, start + 1.], effective_time_s=start + .25)
            live.commit_plan(preview)
            with pytest.raises(RuntimeError):
                live.commit_plan(preview)
            live.step(1.)
            assert [e.time_s for e in live.get_events() if e.kind == 4] == [start + .25]
            np.testing.assert_allclose(live.pack_kinematics()[0], preview.states[-1], atol=2e-12, rtol=0)
            assert live.view_soa()["fuel_mass_kg"][0] == pytest.approx(950. * math.exp(-.25*i/(300*G0)) - 850.,
                                                                      abs=2e-12)
            assert live.view_soa()["vx"][0] == .25 * i
        stale = live.preview_plan(ship, compiled, [102.], effective_time_s=101.)
        live.set_mass(ship, 851., 10.)
        with pytest.raises(RuntimeError):
            live.commit_plan(stale)
        live.step(.25)
        with pytest.raises(RuntimeError):
            live.commit_plan(stale)
        assert live.despawn(ship)
        replacement = live.spawn(spacecraft())
        assert replacement != ship
        with pytest.raises(RuntimeError):
            live.commit_plan(stale)
