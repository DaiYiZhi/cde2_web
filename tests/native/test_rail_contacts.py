"""Spacecraft contacts against recorded and live Rail trajectories."""

import json
import math
import os
import struct
import subprocess

import pytest

from tests.native.test_e2e_tcp import collision_begin_events


def write_rail(tmp_path, radii, frames, *, unit="m", legacy=False, spice_targets=(), ships=(1,), end=None):
    units_per_metre = {"cm": 100, "m": 1, "km": 0.001}[unit]
    bodies = [{"body_id": f"body{i}", "radius": radius * units_per_metre}
              for i, radius in enumerate(radii)]
    for i in ships:
        bodies[i]["group"] = "ship"
    for body, target in zip(bodies, spice_targets):
        body["spice_target"] = target
    end = len(frames) - 1 if end is None else end
    version = 1 if legacy else 2
    header = {
        "schema": f"cde2.trajectory_rails.v{version}", "version": version,
        "interpolation": "linear-v1" if legacy else "hermite-v1",
        "frame_count": len(frames), "body_count": len(bodies),
        "sample_dt_seconds": 1, "t_start_seconds": 0, "t_end_seconds": end,
        "duration_seconds": end, "epoch": "2026-05-21 UTC", "et_start_seconds_tdb": 0,
        "frame": "J2000", "observer": "SSB", "abcorr": "NONE", "source": {},
        "units": {"position": unit, "radius": unit, "velocity": f"{unit}/s", "mass": "kg", "time": "s"},
        "bodies": bodies,
    }
    encoded = json.dumps(header).encode()
    path = tmp_path / "contact rail.trk"
    with path.open("wb") as stream:
        stream.write(f"CDE2TRK{version}".encode() + struct.pack("<I", len(encoded)) + encoded)
        for frame in frames:
            for row in frame:
                state = (*row, 0, 0, 0) if len(row) == 3 else row
                stream.write(struct.pack("<6d", *(value * units_per_metre for value in state)))
    return path


def run_rail(tmp_path, radii, frames, *, scales=(), substeps=1, time_scale=1, end=None, duration=None, **catalog):
    path = write_rail(tmp_path, radii, frames, end=end, **catalog)
    end = len(frames)-1 if end is None else end
    duration = end if duration is None else duration
    proc = subprocess.run(
        [os.environ["CDE2_JOLT_CONSUMER"], "--rails", str(path), "--origin-body", "body0",
         "--threads", "1", "--no-realtime", "--physics-dt", "1", "--collision-steps", str(substeps),
         "--time-scale", str(time_scale), "--duration", str(duration), *scales],
        capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert f"Rail mode done. steps={1 + math.ceil(duration / time_scale)}" in proc.stdout
    return collision_begin_events(proc.stdout)


@pytest.mark.parametrize(("unit", "legacy", "scales"), [
    ("m", False, ("--position-scale", "1e-11", "--radius-scale", "1e-11")),
    ("cm", True, ("--position-scale", "1e-11", "--radius-scale", "1e-11")),
    ("km", False, ("--position-scale", "1e-6")),
    ("m", True, ()),
])
def test_spacecraft_gap_and_contact_at_planet_surface(tmp_path, unit, legacy, scales):
    # The two spacecraft sit on opposite sides of the planet. Only body2 touches it.
    origin = 150_000_000_000
    frame = [(origin, 0, 0), (origin + 9_376_000, 0, 0), (origin - 3_401_000, 0, 0)]
    events = run_rail(tmp_path, [3_390_000, 11_000, 11_000], [frame] * 4,
                      unit=unit, legacy=legacy, scales=scales, ships=(1, 2))
    assert [(e["body_a"]["source_index"], e["body_b"]["source_index"], e["step"])
            for e in events] == [(0, 2, 1)]
    assert events[0]["penetration_depth"] == 0


def test_sub_float_gap_and_penetration_at_planet_surface(tmp_path):
    # Both offsets round onto the planet surface in float32. The diagonal also
    # leaves the two bounding boxes overlapping in the separated case.
    radius_sum = 5_000_000
    gap = 0.01
    frame = [(0, 0, 0), (0.6 * (radius_sum + gap), 0.8 * (radius_sum + gap), 0),
             (-0.6 * (radius_sum - gap), -0.8 * (radius_sum - gap), 0)]
    events = run_rail(tmp_path, [radius_sum - 5.5, 5.5, 5.5], [frame] * 3, ships=(1, 2))
    assert [(e["body_a"]["source_index"], e["body_b"]["source_index"]) for e in events] == [(0, 2)]
    assert events[0]["penetration_depth"] == pytest.approx(gap, abs=1e-8)


def test_explicit_radius_scale_and_zero_radius_reference(tmp_path):
    frame = [(0, 0, 0), (0, 0, 0), (15, 0, 0)]
    events = run_rail(tmp_path, [5.5, 0, 5.5], [frame] * 3,
                      scales=("--position-scale", "1e-9", "--radius-scale", "2e-9"), ships=(2,))
    assert [(e["body_a"]["source_index"], e["body_b"]["source_index"]) for e in events] == [(0, 2)]
    assert events[0]["penetration_depth"] == pytest.approx(7)


def test_contact_ends_and_restarts_at_the_sampled_time(tmp_path):
    # At 2 s the smaller sphere retreats a centimetre, then re-enters at 3 s.
    frames = [[(0, 0, 0), (5_000_000 + gap, 0, 0)] for gap in (0.01, -0.01, 0.01, -0.02)]
    events = run_rail(tmp_path, [4_999_994.5, 5.5], frames)
    assert [(e["step"], e["simulation_time_s"]) for e in events] == [(2, 1), (4, 3)]
    assert [e["penetration_depth"] for e in events] == pytest.approx([0.01, 0.02], abs=1e-8)


def test_interior_substep_reports_contact_time(tmp_path):
    frames = [[(0, 0, 0), (x, 10, 0)] for x in (-20, 20)]
    events = run_rail(tmp_path, [5.5, 5.5], frames, substeps=2)
    assert [(e["step"], e["simulation_time_s"], e["penetration_depth"]) for e in events] == [(2, 0.5, 1)]


@pytest.mark.parametrize(("legacy", "times"), [(True, [0.5]), (False, [])])
def test_substep_uses_the_rail_interpolation_policy(tmp_path, legacy, times):
    # The straight segment crosses the origin. The Hermite curve has y=20 m
    # at midstep and its minimum distance from the origin is sqrt(300) m.
    frames = [[(0, 0, 0), (-20, 0, 0, 40, 80, 0)], [(0, 0, 0), (20, 0, 0, 40, -80, 0)]]
    events = run_rail(tmp_path, [5.5, 5.5], frames, legacy=legacy, substeps=2)
    assert [e["simulation_time_s"] for e in events] == times


@pytest.mark.parametrize("legacy", [False, True])
def test_only_resolved_planet_supersedes_barycenter_surface(tmp_path, legacy):
    # Pluto has a resolved center. Mars only has a barycenter proxy in this Rail.
    frame = [(0, 0, 0), (3, 0, 0), (8, 0, 0), (100, 0, 0), (105, 0, 0)]
    events = run_rail(tmp_path, [10, 10, 1, 10, 1], [frame] * 2, legacy=legacy,
                      spice_targets=("9", "PLUTO", "", "MARS BARYCENTER", ""), ships=(2, 4))
    assert [(e["body_a"]["source_index"], e["body_b"]["source_index"]) for e in events] == [(1, 2), (3, 4)]


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("substeps", [1, 8])
def test_fast_pass_between_substeps_uses_relative_motion(tmp_path, legacy, substeps):
    origin = 150_000_000_000
    frames = [[(origin + 100*t, 0, 0, 100, 0, 0),
               (origin + 100*t - 200 + 1000*t, 0, 0, 1100, 0, 0)] for t in (0, 1)]
    events = run_rail(tmp_path, [2, 3], frames, legacy=legacy, substeps=substeps)
    assert [e["contact_time_s"] for e in events] == pytest.approx([0.195], abs=1e-12)
    assert events[0]["simulation_time_s"] == (1 if substeps == 1 else 0.25)
    assert events[0]["penetration_depth"] == 0


def test_curved_excursion_and_chord_only_near_miss(tmp_path):
    frames = [[(0, 0, 0), (0, 20, 0, 0, -80, 0)], [(0, 0, 0), (0, 20, 0, 0, 80, 0)]]
    events = run_rail(tmp_path, [5, 5], frames)
    assert [e["contact_time_s"] for e in events] == pytest.approx([(1-math.sqrt(0.5))/2])
    assert not run_rail(tmp_path, [5, 5], frames, legacy=True)
    bend = [[(0, 0, 0), (-20, 0, 0, 40, 80, 0)], [(0, 0, 0), (20, 0, 0, 40, -80, 0)]]
    assert not run_rail(tmp_path, [5.5, 5.5], bend)


@pytest.mark.parametrize("legacy", [True, False])
def test_interior_tangent_and_one_ulp_clearance(tmp_path, legacy):
    for y, hit in [(5.0, True), (math.nextafter(5.0, math.inf), False)]:
        frames = [[(0, 0, 0), (x, y, 0, 3e6, 0, 0)] for x in (-1e6, 2e6)]
        events = run_rail(tmp_path, [2, 3], frames, legacy=legacy)
        assert [e["contact_time_s"] for e in events] == pytest.approx([1/3] if hit else [], abs=1e-12)


def test_three_distinct_entries_in_one_hermite_interval(tmp_path):
    # x(t) = 512 (t-1/4) (t-1/2) (t-3/4), crossing both surfaces three times.
    frames = [[(0, 0, 0), (x, 0, 0, 352, 0, 0)] for x in (-48, 48)]
    events = run_rail(tmp_path, [0.5, 0.5], frames)
    times = [e["contact_time_s"] for e in events]
    assert len(times) == 3 and times == sorted(times)
    assert [512*(t-0.25)*(t-0.5)*(t-0.75) for t in times] == pytest.approx([-1, 1, -1])
    assert all(e["simulation_time_s"] == 1 and e["penetration_depth"] == 0 for e in events)


def test_contact_leaves_and_returns_between_overlapping_endpoints(tmp_path):
    frames = [[(0, 0, 0), (0, 0, 0, 0, vy, 0)] for vy in (80, -80)]
    events = run_rail(tmp_path, [5, 5], frames)
    assert [e["contact_time_s"] for e in events] == pytest.approx([0, (1+math.sqrt(0.5))/2])
    assert [e["penetration_depth"] for e in events] == pytest.approx([10, 10])


def test_crossed_knots_and_short_final_interval(tmp_path):
    frames = [[(0, 0, 0), (x, 0, 0)] for x in (-2, 0, -2, 0)]
    events = run_rail(tmp_path, [0.5, 0.5], frames, end=2.5, time_scale=10)
    assert [e["contact_time_s"] for e in events] == pytest.approx([0.5, 2.25])
    assert [e["simulation_time_s"] for e in events] == [2.5, 2.5]
    assert [e["penetration_depth"] for e in events] == [0, 1]
    partial = run_rail(tmp_path, [0.5, 0.5], frames, end=2.5, time_scale=10, duration=2.125)
    assert [e["contact_time_s"] for e in partial] == pytest.approx([0.5])


def test_shared_knot_tangent_emitted_once_and_ties_in_slot_order(tmp_path):
    frames = [[(0, 0, 0), (x, 2, 0), (0, 20, 0), (x, 22, 0)] for x in (-4, 0, 4)]
    events = run_rail(tmp_path, [1]*4, frames, legacy=True, time_scale=2, ships=(1, 3))
    assert [(e["contact_time_s"], e["body_a"]["source_index"], e["body_b"]["source_index"])
            for e in events] == [(1, 0, 1), (1, 2, 3)]


def test_crossing_ephemerides_have_no_contact_work(tmp_path):
    # A crossing in the interior and a sustained overlap, with no spacecraft.
    frames = [[(0, 0, 0), (x, 0, 0), (0, 0, 0)] for x in (-100, 100)]
    timing = tmp_path / "contact-timing.csv"
    assert not run_rail(tmp_path, [10]*3, frames, ships=(), scales=("--timing-log", str(timing)))
    import csv
    with timing.open() as stream:
        assert [float(row["physics_ms"]) for row in csv.DictReader(stream)] == [0, 0]


def test_live_recorded_spacecraft_follows_its_rail_without_dynamic_particles(tmp_path, capfd):
    from cde2.streams import rails

    frames = [[(0, 0, 0), (x, 0, 0, 20, 0, 0)] for x in (-10, 10)]
    path = write_rail(tmp_path, [1, 1], frames)
    rails.run(rails.parse_args(["--input", str(path), "--dt-out", "1", "--t-end", "1"]))
    events = collision_begin_events(capfd.readouterr().err)
    assert [e["contact_time_s"] for e in events] == pytest.approx([0.4])


def test_impulse_at_window_start_uses_sealed_outgoing_velocity(tmp_path, capfd):
    from types import SimpleNamespace
    import numpy as np
    from cde2.streams.rail_contacts import RailFlightContacts
    from cde2.streams.rail_table import RailTable

    path = write_rail(tmp_path, [1], [[(0, 0, 0)]]*2, ships=())
    table = RailTable(path)
    try:
        flight = SimpleNamespace()
        sampler = SimpleNamespace(flight=flight, core=SimpleNamespace(trajectory_intervals=lambda: np.array([[0., 1.]])),
                                  sample_trajectory=lambda ts: np.array([
                                      [[0, 0, 0, 0, 0, 0], [-10+20*t, 0, 0, 20, 0, 0]] for t in ts]))
        with RailFlightContacts(table) as contacts:
            contacts.topology([{"body_id": "ship", "radius": 1, "tags": {"group": "ship"},
                                "state": (-10, 0, 0, 0, 0, 0)}], 0, table.sample(0))
            contacts.sampler = sampler
            contacts.accepted_window(SimpleNamespace(t=1), sampler, None)
    finally:
        table.close()
    assert [e["contact_time_s"] for e in collision_begin_events(capfd.readouterr().err)] == pytest.approx([0.4])


@pytest.mark.parametrize("backend,legacy", [("constant", True), ("rebound", False), ("rebound", True)])
def test_live_spawn_hits_moving_surface_and_spacecraft(tmp_path, monkeypatch, capfd, backend, legacy):
    from cde2.streams import rails

    # Two overlapping ephemeris surfaces move together. A created ship crosses
    # the first one and then a probe between two dashboard output samples.
    frames = [[(100*t, y, 0, 100, 0, 0) for y in (0, 17)] for t in (0, 1)]
    path = write_rail(tmp_path, [10, 10], frames, ships=(), legacy=legacy)
    class Feed(rails.Sink):
        pending = [
            {"type": "command", "command": "add_body", "frame_mode": "inertial",
             "group": group, "body_id": group, "radius": 2, "x": x*0.25, "vx": vx*0.25}
            for group, x, vx in (("ship", -100, 1100), ("probe", 200, 100))
        ]

        def pop_commands(self):
            commands, self.pending = self.pending, []
            return commands

        def write(self, packet):
            if packet.get("type") == "snapshot" and packet["time"] == 1:
                self.final = packet

    feed = Feed()
    monkeypatch.setattr(rails, "make_sink", lambda args: feed)
    rails.run(rails.parse_args(["--input", str(path), "--t-end", "1", "--dt-out", "1",
                                "--position-scale", ".25", "--radius-scale", "2", "--dynamic-backend", backend]))
    events = collision_begin_events(capfd.readouterr().err)
    assert [(e["body_a"]["body_id"], e["body_b"]["body_id"]) for e in events] == [
        ("body0", "ship"), ("ship", "probe")]
    assert [e["contact_time_s"] for e in events] == pytest.approx([0.089, 0.298], abs=1e-10)
    assert [b["position"] for b in feed.final["bodies"][:2]] == [[25, 0, 0], [25, 4.25, 0]]


def test_live_catalog_addition_seek_and_impulse_boundaries():
    def catalog(n):
        rows = [{"body_id": str(i), "group": "ship" if i else "planet",
                 "radius": 1, "interpolation": "hermite-v1"} for i in range(n)]
        raw = json.dumps(rows).encode()
        return b"C" + struct.pack("<I", len(raw)) + raw

    def pose(t, xs, *, reset=False):
        return (b"R" if reset else b"S") + struct.pack("<d", t) + b"".join(
            struct.pack("<6d", x, 0, 0, vx, 0, 0) for x, vx in xs)

    initial = [(0, 0), (0, 0)]
    records = (catalog(2) + pose(0, initial) + catalog(3) + pose(0, [*initial, (-10, 0)])
               + pose(1, [*initial, (10, 0)], reset=True)
               + pose(1, [*initial, (10, -20)]) + pose(2, [*initial, (-10, -20)]))
    cmd = [os.environ["CDE2_JOLT_CONSUMER"], "--rail-flight-contacts"]
    output = subprocess.run(cmd, input=records, capture_output=True, check=True, timeout=5)
    events = collision_begin_events(output.stdout.decode())
    assert [(e["body_a"]["body_id"], e["body_b"]["body_id"]) for e in events] == [
        ("0", "1"), ("0", "1"), ("0", "2"), ("1", "2")]
    assert [e["contact_time_s"] for e in events] == pytest.approx([0, 1, 1.4, 1.4])
    truncated = subprocess.run(cmd, input=catalog(2) + pose(0, initial)[:-1], capture_output=True, timeout=5)
    assert truncated.returncode and not collision_begin_events(truncated.stdout.decode())
