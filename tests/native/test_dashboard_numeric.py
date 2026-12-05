"""Native display semantics against the existing implementation and CSPICE."""
import math
import random

import pytest
import rebound

from cde2.dashboard.native import compute_frame
from cde2.dashboard.orbital import compute_orbital_elements
from cde2.dashboard.__main__ import _compute_gravity_acceleration


def body(p, index):
    return {**{key: getattr(p, key) for key in ("x", "y", "z", "vx", "vy", "vz", "m")}, "idx": index}


@pytest.mark.parametrize("meters", [.01, 1, 1000])
def test_display_matches_python_for_normal_singular_and_unbound_orbits(monkeypatch, meters):
    sim = rebound.Simulation()
    sim.G = 6.6743e-11/meters**3
    sim.add(m=5.972168e24)
    rng = random.Random(412)
    for i in range(80):
        ecc = rng.choice([0., 1e-16, 1e-12, .2, .8, 1.2, 2.])
        p = rebound.Particle(simulation=sim, primary=sim.particles[0],
            a=(7e6 if ecc < 1 else -7e6)/meters, e=ecc,
            inc=rng.choice([0., 1e-10, .3, 1.9, math.pi]), Omega=.7, omega=.4, f=.8)
        sim.add(p)
    bodies = [body(p, i*17) for i, p in enumerate(sim.particles)]
    bodies.extend([dict(bodies[0], idx=9999), dict(bodies[0], x=3/meters, vx=1, idx=9998)])
    bodies.append(dict(bodies[5], idx=bodies[4]["idx"], m=1e10))  # duplicate IDs
    monkeypatch.setenv("CDE2_FLIGHT_BACKEND", "python")
    expected_orbits = compute_orbital_elements(sim.G, bodies)
    expected_gravity = _compute_gravity_acceleration(bodies, sim.G, softening=2/meters)
    actual_orbits, actual_gravity = compute_frame(bodies, sim.G, softening=2/meters)
    for actual, expected in zip(actual_orbits, expected_orbits):
        for key, value in expected.items():
            if value is None or not math.isfinite(value):
                assert actual[key] is None
            else:
                assert actual[key] == pytest.approx(value, rel=3e-13, abs=3e-8 if key in {"inc","Omega","omega","f"} else 1e-15)
    for key, expected in expected_gravity.items():
        assert actual_gravity[key] == pytest.approx(expected, rel=3e-14, abs=1e-15)


@pytest.mark.parametrize("scale", [1.0, 1e-18])
@pytest.mark.parametrize("ecc", [0.0, 0.5, 1.0, 1.75])
@pytest.mark.parametrize("sense", [1, -1])
def test_equatorial_conics_at_positive_y(monkeypatch, scale, ecc, sense):
    # At periapsis, v² = mu * (1+e)/r. Rescaling lengths also rescales mu.
    mu = scale**3
    rp = 4 * scale
    bodies = [{"m": 1, "idx": 0},
              {"idx": 1, "y": rp, "vx": -sense * scale * math.sqrt((1 + ecc) / 4)}]
    monkeypatch.setenv("CDE2_FLIGHT_BACKEND", "python")
    for orbit in (compute_orbital_elements(mu, bodies)[1], compute_frame(bodies, mu)[0][1]):
        assert orbit["inc"] == pytest.approx(0 if sense == 1 else math.pi)
        assert orbit["Omega"] == 0
        longitude = math.pi / 2 if sense == 1 else 3 * math.pi / 2
        assert orbit["omega"] == pytest.approx(longitude if ecc else 0)
        assert math.remainder(orbit["f"] - (0 if ecc else longitude), math.tau) == pytest.approx(0, abs=1e-14)
        assert orbit["r_peri"] / rp == pytest.approx(1)
        if ecc == 1:
            assert orbit["a"] is None
        else:
            assert orbit["a"] / rp == pytest.approx(1 / (1 - ecc))
        if ecc < 1:
            assert orbit["r_apo"] / rp == pytest.approx((1 + ecc) / (1 - ecc))
        else:
            assert orbit["r_apo"] is None and orbit["P"] is None


def test_display_primary_massless_empty_and_bad_numeric_inputs(monkeypatch):
    bodies = [{"m": 0, "idx": 1}, {"x": 1, "vy": 1, "m": 1, "idx": 2},
              {"x": "bad", "vy": None, "m": -1, "idx": 3}]
    monkeypatch.setenv("CDE2_FLIGHT_BACKEND", "python")
    for primary in [-1, 0, 1, 99]:
        actual, _ = compute_frame(bodies, 1, primary_index=primary)
        expected = compute_orbital_elements(1, bodies, primary)
        assert actual == expected
    assert compute_frame([], 1) == ([], {})


def test_display_matches_cspice_elliptic_reference():
    import spiceypy
    sim = rebound.Simulation()
    sim.G = 6.6743e-11
    sim.add(m=5.972168e24)
    sim.add(a=9e6, e=.23, inc=.6, Omega=.7, omega=.4, f=1.2)
    bodies = [body(p, i) for i, p in enumerate(sim.particles)]
    actual = compute_frame(bodies, sim.G)[0][1]
    p = sim.particles[1]
    state = [getattr(p, key)/1000 for key in ("x","y","z","vx","vy","vz")]
    elements = spiceypy.oscltx(state, 0, sim.G*sim.particles[0].m/1e9)
    for key, expected in zip(("r_peri", "e", "inc", "Omega", "omega"), elements[:5]):
        assert actual[key] == pytest.approx(expected*1000 if key == "r_peri" else expected, rel=3e-13)
    assert actual["f"] == pytest.approx(elements[8], abs=3e-13)
    assert actual["a"] == pytest.approx(elements[9]*1000, rel=3e-13)
    assert actual["P"] == pytest.approx(elements[10], rel=3e-13)
