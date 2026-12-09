"""Full REBOUND gravity partitioning through the stream and runtime entry points."""

import json
from pathlib import Path
import threading

import pytest

from cde2.streams import binary
from cde2.streams import rebound as stream
from cde2.runtime.future_wire import encode_future_trails_packet


@pytest.mark.parametrize("budget", [6, 16, 200])
def test_compatibility_prediction_formats_share_priority_samples(budget):
    sim = stream.build_default_simulation()
    args = stream.parse_args([])
    args.include_static_source = True
    args.future_horizon, args.future_samples, args.future_max_points = 1., 6, budget
    args.future_priority_indices = [1]
    packet = stream.native_future_trails_packet(sim, args)
    encoded = stream.native_future_trails_binary_packet(sim, args)
    assert encoded == encode_future_trails_packet(packet)
    assert len(packet["trails"][0 if budget == 6 else 1]["points"]) == 6
    assert sim.t == 0
    cancelled = threading.Event()
    cancelled.set()
    assert stream.future_trails_payload(sim, args, cancelled=cancelled) is None


@pytest.mark.parametrize("producer", [stream, binary], ids=["jsonl", "binary"])
def test_default_scene_matches_all_active_ias15(producer):
    sim = producer.build_default_simulation()
    assert sim.N_active == 2
    assert producer.build_default_simulation("whfast").N_active == -1
    baseline = sim.copy()
    baseline.N_active = -1
    for epoch in (.1, .5, 1.0):
        sim.integrate(epoch)
        baseline.integrate(epoch)
        assert sim.steps_done == baseline.steps_done
        assert [p.xyz + p.vxyz for p in sim.particles] == [p.xyz + p.vxyz for p in baseline.particles]


@pytest.mark.parametrize(("masses", "active"), [
    ([1, 1e-15, 0, 0], 2), ([1, 0, 1e-15, 0], -1), ([0, 0], -1),
])
def test_physical_scene_preserves_particle_order(tmp_path, masses, active):
    bodies = [{"body_id": f"body_{i}", "mass_kg": mass, "position": [i, 0, 0], "velocity": [0, 0, 0]}
              for i, mass in enumerate(masses)]
    scene = tmp_path / "scene.json"
    scene.write_text(json.dumps({"schema": "cde2.physical-scene.v1", "units": {"position": "m"},
                                 "G": 1, "bodies": bodies}), encoding="utf-8")
    sim = stream.load_simulation(scene, -1)
    assert sim.N_active == active
    assert [(p.x, p.m) for p in sim.particles] == list(enumerate(masses))
    assert stream.load_simulation(scene, -1, "whfast").N_active == -1


@pytest.mark.parametrize("archive", ["solar_system_de440.bin", "many_body_100.bin"])
def test_first_spawn_after_massive_archive_sets_boundary(archive):
    path = Path(__file__).resolve().parents[2] / "examples" / "inputs" / archive
    sim = stream.load_simulation(path, -1)
    massive = sim.N
    assert sim.N_active == -1 and all(p.m > 0 for p in sim.particles)
    args = stream.parse_args([])
    spawn = {"type": "command", "command": "add_body", "group": "ship"}
    assert not stream.apply_add_body_command(sim, args, {**spawn, "frame_mode": "relative", "frame_body_id": "unknown"})
    assert sim.N_active == -1 and sim.N == massive
    for index in (massive, massive + 1):
        body_id = f"ship_{index}"
        assert stream.apply_add_body_command(sim, args, {**spawn, "body_id": body_id, "x": index})
        assert sim.N_active == massive
        assert sim.particles[index].m == 0 and sim.particles[index].x == index
        assert stream.particle_name(index, sim.particles[index], args) == body_id


@pytest.mark.parametrize(("stored", "expected"), [(-1, 2), (3, 3)])
def test_archived_massless_tail_and_explicit_partition(tmp_path, stored, expected):
    sim = stream.build_default_simulation()
    sim.N_active = stored
    path = tmp_path / "particles.bin"
    sim.save_to_file(str(path))
    for producer in (stream, binary):
        restored = producer.load_simulation(path, -1)
        assert restored.N_active == expected
        assert producer.load_simulation(path, -1, "whfast").N_active == stored
    restored = stream.load_simulation(path, -1)
    assert stream.apply_add_body_command(restored, stream.parse_args([]),
                                         {"type": "command", "command": "add_body", "body_id": "ship"})
    assert restored.N_active == expected
    assert restored.copy().N_active == expected


@pytest.mark.parametrize(("attribute", "value"), [
    ("testparticle_type", 1), ("gravity", "compensated"), ("collision", "direct"), ("boundary", "open"),
])
def test_custom_archive_keeps_its_gravity_policy(tmp_path, attribute, value):
    sim = stream.build_default_simulation()
    sim.N_active = -1
    setattr(sim, attribute, value)
    path = tmp_path / "custom.bin"
    sim.save_to_file(str(path))
    restored = stream.load_simulation(path, -1)
    assert restored.N_active == -1 and getattr(restored, attribute) == value


def test_variational_particles_are_not_classified_by_mass(tmp_path):
    sim = stream.build_default_simulation()
    sim.N_active = -1
    sim.add_variation()
    path = tmp_path / "variations.bin"
    sim.save_to_file(str(path))
    restored = stream.load_simulation(path, -1)
    assert restored.N_var > 0 and restored.N_active == -1
