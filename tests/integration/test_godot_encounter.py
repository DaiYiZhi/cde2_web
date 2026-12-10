"""Verify identical opening states against the real flight core and Jolt."""

from contextlib import closing
from itertools import combinations
import json
import math
import time

import pytest

from cde2.game.contacts import JoltContacts
from cde2.game.launcher import command
from cde2.game.ships import ShipCatalog
from cde2.game.world import Encounter, TICK
from cde2.maneuvers.model import G0
from cde2.runtime.paths import runtime_paths


def preview(world, side):
    world.plan(side)
    deadline = time.monotonic() + 20
    while world.preview["status"] == "pending" and time.monotonic() < deadline:
        world.poll()
        time.sleep(0.01)
    assert world.preview["status"] == "ready", world.preview
    return world.preview.copy()


def coast(world, seconds):
    for _ in range(round(seconds / TICK)):
        world.step()


def test_swept_contact_with_disjoint_endpoints():
    with closing(JoltContacts()) as jolt:
        hit, overlap = jolt.cast(5.5, 5.5, (-30, 5, 0), (30, 5, 0))
        assert hit == pytest.approx((30 - math.sqrt(11**2 - 5**2)) / 60, abs=0.001)
        assert not overlap
        assert jolt.cast(5.5, 5.5, (-30, 8, 8), (30, 8, 8)) == (-1, False)
        assert jolt.cast(5.5, 5.5, (0, 5, 0), (0, 5, 0)) == (0, True)
        radii = {"one": 5.5, "two": 5.5}
        before = {"one": (-30, 5, 0), "two": (0, 0, 0)}
        after = {"one": (30, 5, 0), "two": (0, 0, 0)}
        event, = jolt.between(radii, before, after, 10, 0.125)
        assert event.bodies == ("one", "two")
        assert event.time_s == pytest.approx(10 + hit*0.125)
        assert set(radii) == set(before) == set(after) == {"one", "two"}


@pytest.mark.parametrize("origin", [0.0, 3.8e8, -9.0e12])
def test_spatial_candidates_match_all_pairs_jolt(origin):
    # Initial position, displacement, and radius in metres. Dict order is the
    # roster order, deliberately distinct from both sweep order and ID order.
    still = (0, 0, 0)
    paths = {
        "zulu": ((0, 0, 0), still, 1),
        "middle": ((0, 0, 0), still, 0.25),
        "alpha": ((0, 0, 0), still, 1.5),
        "fast": ((-1_000_000, 100, 0), (2_000_000, 0, 0), 0.5),
        "large": ((0, 100, 0), still, 9),
        "corner-a": ((100, 400, 0), still, 2),
        "corner-b": ((102.5, 402.5, 0), still, 1),
        "touch-a": ((200, 700, 0), (-70, 0, 0), 2),
        "touch-b": ((202.5, 700, 0), (60, 0, 0), 0.5),
        "end-a": ((0, 900, 0), (0, 17, 0), 0.25),
        "end-b": ((0, 918, 0), still, 1),
    }
    radii, before, after = {}, {}, {}
    for key, (position, displacement, radius) in paths.items():
        radii[key] = radius
        before[key] = tuple(origin + value for value in position)
        after[key] = tuple(a + b for a, b in zip(before[key], displacement))
    t0 = 10.0
    with closing(JoltContacts()) as jolt:
        expected = []
        for a, b in combinations(radii, 2):
            start = tuple(x-y for x, y in zip(before[a], before[b]))
            end = tuple(x-y for x, y in zip(after[a], after[b]))
            fraction, _ = jolt.cast(radii[a], radii[b], start, end)
            if fraction >= 0:
                expected.append((t0 + fraction*TICK, (a, b)))
        actual = [(e.time_s, e.bodies) for e in jolt.between(radii, before, after, t0, TICK)]

    assert actual == sorted(expected)
    tied = {"zulu", "middle", "alpha"}
    assert [pair for time_s, pair in actual if time_s == t0 and set(pair) <= tied] == [
        ("middle", "alpha"), ("zulu", "alpha"), ("zulu", "middle")]
    pairs = {pair for _, pair in actual}
    assert {("fast", "large"), ("end-a", "end-b")} <= pairs
    assert ("corner-a", "corner-b") not in pairs  # Their swept boxes overlap.


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_sparse_fleet_prunes_pair_queries(axis):
    before = {}
    for i in range(1024):
        pos = [0.0, 0.0, 0.0]
        pos[axis] = i * 100.0
        before[f"s{i}"] = tuple(pos)
    after = before.copy()
    moved = list(before["s510"])
    moved[axis] += 115.0  # Cross s511 with disjoint start and end spheres.
    after["s510"] = tuple(moved)
    with closing(JoltContacts()) as jolt:
        event, = jolt.between(dict.fromkeys(before, 2.5), before, after, 0.0, TICK)
        assert event.bodies == ("s510", "s511")
        assert event.time_s == pytest.approx(TICK * 95 / 115, abs=1e-6)
        assert jolt.last_candidate_count == 1


def test_rounded_relative_tangency_reaches_jolt():
    # center + radius cancels at the large sphere's right edge. The old
    # relative-coordinate cast rounds the tiny gap away at this scale.
    radius = float(2**20)
    radii = {"large": radius, "small": 0.125}
    positions = {"large": (-radius, 0, 0), "small": (0.125 + math.ulp(radius)/4, 0, 0)}
    separation = positions["large"][0] - positions["small"][0]
    assert abs(separation) == sum(radii.values())
    with closing(JoltContacts()) as jolt:
        hit, _ = jolt.cast(radius, 0.125, (separation, 0, 0), (separation, 0, 0))
        events = jolt.between(radii, positions, positions, 0.0, TICK)
        assert jolt.last_candidate_count == 1
        assert [(e.time_s, e.bodies) for e in events] == (
            [(hit*TICK, ("large", "small"))] if hit >= 0 else [])


def test_fast_convoy_culls_in_a_common_translating_frame():
    radii = {str(i): 2.5 for i in range(128)}
    before = {key: (3.8e8 + 100*i, -9e12, 0.0) for i, key in enumerate(radii)}
    drift = (34000.0, -18000.0, 21000.0)
    after = {key: tuple(x + d for x, d in zip(point, drift)) for key, point in before.items()}
    x, y, z = after["62"]
    after["62"] = (x + 115.0, y, z)
    # A distant stationary first body must not dictate the convoy's frame.
    radii = {"outlier": 2.5, **radii}
    before["outlier"] = after["outlier"] = (0.0, 0.0, 1e8)
    with closing(JoltContacts()) as jolt:
        event, = jolt.between(radii, before, after, 10.0, TICK)
        assert jolt.last_candidate_count == 1
        assert event.bodies == ("62", "63")
        assert event.time_s == pytest.approx(10.0 + TICK * 95 / 115, abs=1e-6)


def test_ten_craft_playable_encounter():
    with closing(Encounter()) as world:
        assert (world.sim.N, world.sim.N_active, len(world.flight.crafts)) == (12, 2, 10)
        opening = world.positions.copy()
        session = world.service.instance_id
        coast(world, 40)
        survivors = {key: world.positions[key] for key in world.flight.crafts}
        assert all(math.dist(opening[key], pos) > 100 for key, pos in survivors.items())
        assert world.contact_count == 1 and world.outcome == "contact"
        contact, = [e for e in world.events if e["kind"] == "contact"]
        assert contact["bodies"] == [world.player, world.traffic]
        assert 25 < contact["time_s"] < 28
        assert (world.sim.N, world.sim.N_active, world.state()["fleet_count"]) == (10, 2, 8)
        assert set(world.positions) == set(world.flight.body_indices) == set(world.bodies) == set(opening) - set(contact["bodies"])
        assert {b["id"] for b in world.state()["bodies"]} == set(world.positions)
        for key, craft in world.flight.crafts.items():
            assert world.sim.particles[craft.index].xyz == list(survivors[key])
        assert world.state()["fuel"] is None and world.state()["distance"] is None
        assert world.state()["remaining_delta_v_m_s"] is None
        with pytest.raises(ValueError, match="ended"):
            world.plan(1)
        print(f"coast: one contact T+{contact['time_s']:.3f} s; {world.state()['fleet_count']} survivors")

        world.reset()
        assert world.positions == opening and world.state()["fuel"] == 100
        with pytest.raises(ValueError, match="earlier encounter"):
            command(world, {"session": session, "op": "pause"})
        old = preview(world, -1)
        world.cancel()
        with pytest.raises(ValueError, match="fresh"):
            world.confirm(old["token"])
        healthy = preview(world, 1)
        assert healthy["clearance"] > 30 and world.sim.t == 0 and world.state()["fuel"] == 100
        with pytest.raises(ValueError, match="fresh"):
            world.confirm(old["token"])
        world.confirm(healthy["token"])
        with pytest.raises(ValueError, match="fresh"):
            world.confirm(healthy["token"])
        ship = world.catalog.types[world.ship_types[world.player]]
        assert world.sim.particles[2].vz == pytest.approx(ship.impulse_m_s)
        assert world.state()["fuel"] == pytest.approx(950*math.exp(-ship.impulse_m_s/(ship.isp_s*G0))-850)
        coast(world, 40)
        assert world.outcome == "clear" and world.contact_count == 0 and world.state()["fleet_count"] == 10
        assert world.closest - 11 == pytest.approx(healthy["clearance"], abs=0.1)
        assert all(math.dist(world.positions[key], pos) < 0.001 for key, pos in survivors.items())
        print(f"avoid: actual clearance {world.closest-11:.3f} m, preview {healthy['clearance']:.3f} m; "
              f"10 survivors, fuel {world.state()['fuel']:.6f} kg")


def test_configured_ship_type_drives_preview_fuel_and_model(tmp_path):
    catalog_data = json.loads(ShipCatalog().path.read_text(encoding="utf-8"))
    catalog_data["types"]["test-hauler"] = dict(catalog_data["types"]["utility"], impulse_m_s=3.5, isp_s=320)
    catalog_path = tmp_path / "ships.json"
    catalog_path.write_text(json.dumps(catalog_data), encoding="utf-8")
    catalog = ShipCatalog(catalog_path)
    scene = json.loads((runtime_paths().examples_root / "inputs/earth_moon_encounter.json").read_text(encoding="utf-8"))
    player = next(body for body in scene["bodies"] if body["body_id"] == scene["encounter"]["player"])
    tags = player["tags"]
    tags["ship_type"] = "missing"
    with pytest.raises(ValueError, match="unknown ship_type"):
        catalog.bind(scene["bodies"])
    del tags["ship_type"]
    assert catalog.bind(scene["bodies"])[player["body_id"]] == catalog.default
    tags["ship_type"] = "test-hauler"
    scene_path = tmp_path / "encounter.json"
    scene_path.write_text(json.dumps(scene), encoding="utf-8")
    with closing(Encounter(scene_path, catalog=catalog)) as world:
        visuals = catalog.visuals(world.ship_types)
        assert visuals["types"][visuals["bindings"][world.player]]["model"] == catalog.types["utility"].model
        initial = world.state()
        exhaust = 320 * G0
        dry, fuel = tags["maneuver_dry_mass_kg"], tags["maneuver_fuel_mass_kg"]
        assert initial["remaining_delta_v_m_s"] == pytest.approx(exhaust * math.log1p(fuel / dry))
        course = preview(world, 1)
        assert course["delta"] == 3.5 and world.state()["fuel"] == fuel
        world.confirm(course["token"])
        assert world.state()["fuel"] == pytest.approx((dry + fuel) * math.exp(-3.5 / exhaust) - dry)
        assert world.state()["remaining_delta_v_m_s"] == pytest.approx(initial["remaining_delta_v_m_s"] - 3.5)
        assert world.sim.particles[world.flight.crafts[world.player].index].vz == pytest.approx(3.5)
