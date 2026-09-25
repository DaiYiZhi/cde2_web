"""P0 input/snapshot/trajectory ownership contracts."""
from dataclasses import FrozenInstanceError

import pytest
import rebound

from cde2.maneuvers.dynamics import CraftInput, FlightDynamics
from cde2.maneuvers.model import ManeuverError, Units
from cde2.maneuvers.preview import calculate, restore
from cde2.streams.native_maneuvers import craft_input


def test_numeric_admission_whitelists_metadata_and_preserves_mass_authority():
    tags = {"maneuver_dry_mass_kg": 850, "maneuver_fuel_mass_kg": 100,
            "component_tree": {"private": object()}, "name": "display only"}
    value = craft_input("ship", 0, tags)
    assert set(vars(value)) == {"body_id", "index", "dry_mass_kg", "fuel_mass_kg"}
    with pytest.raises(FrozenInstanceError):
        value.fuel_mass_kg = 0
    sim = rebound.Simulation()
    sim.G = 0
    sim.add(m=0, x=1, vx=1)
    mapping = {"ship": 0}
    flight = FlightDynamics(sim, Units(1), mapping)
    mapping["ship"] = 99
    flight.register_input(value)
    tags["maneuver_fuel_mass_kg"] = 500
    flight.crafts["ship"].fuel_mass_kg = 20
    flight.register_input(craft_input("ship", 0, tags))
    assert flight.crafts["ship"].fuel_mass_kg == 20
    assert sim.particles[0].m == 0 and flight.body_indices["ship"] == 0
    with pytest.raises(ManeuverError):
        flight.register_input(CraftInput("missing", 2))
    assert "missing" not in flight.crafts and "missing" not in flight.body_indices


@pytest.mark.parametrize("args", [("", 0), ("ship", -1), ("ship", True),
                                  ("ship", 0, 0, 1), ("ship", 0, 1, float("nan"))])
def test_invalid_numeric_admission_is_rejected(args):
    with pytest.raises(ManeuverError):
        CraftInput(*args)


def test_snapshot_restore_and_progress_are_detached_and_diagnostics_are_additive():
    sim = rebound.Simulation()
    sim.G = 0
    sim.add(x=10, vx=1)
    flight = FlightDynamics(sim, Units(1), {"ship": 0})
    flight.register("ship", 0)
    snapshot = flight.snapshot()
    detached, table = restore(snapshot)
    assert table is None
    detached.crafts["ship"].fuel_mass_kg = 0
    detached.sim.particles[0].x = -100
    assert snapshot["crafts"]["ship"].fuel_mass_kg == flight.crafts["ship"].fuel_mass_kg == 100
    request = {"horizon_s": 100, "samples": 64, "required_body_ids": ["ship"]}
    plain = calculate(snapshot, request)
    profiled = calculate(snapshot, {**request, "_diagnostics": True})
    for key in ("times_s", "tracks_m", "velocities_m_s", "crafts", "nodes", "final_states"):
        assert plain[key] == profiled[key]
    assert "diagnostics" not in plain
    assert profiled["diagnostics"]["native"]["accepted_steps"] > 0
    plain["tracks_m"]["ship"][0][0] = -99
    assert calculate(snapshot, request)["tracks_m"]["ship"][0][0] == 10
    assert sim.t == 0 and sim.particles[0].x == 10


def test_benchmark_rail_policy_matches_production(tmp_path, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    from orbital_p0 import fixture
    from cde2.streams.rails import RailDrivenReboundRuntime, RailTable, parse_args
    initial, snapshot = fixture(tmp_path, {"sources": 1})
    table = RailTable(Path(snapshot["rail"]["path"]))
    try:
        args = parse_args(["--input", str(table.path)])
        body = {"source_index": 1, "state": (7e6, 0, 0, 0, 7546, 0), "t0": 0}
        production = RailDrivenReboundRuntime(table, args, [body], 0)
        assert initial.sim.ri_ias15.adaptive_mode == production.sim.ri_ias15.adaptive_mode == "prs23"
        assert initial.sim.ri_ias15.epsilon == production.sim.ri_ias15.epsilon
    finally:
        table.close()
