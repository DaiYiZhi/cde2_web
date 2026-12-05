"""Physical sphere contacts from the standalone Jolt Rail executable."""

import json
import os
import struct
import subprocess

import pytest

from tests.native.test_e2e_tcp import collision_begin_events


def run_rail(tmp_path, radii, frames, *, unit="m", legacy=False, scales=(), substeps=1,
             spice_targets=()):
    units_per_metre = {"cm": 100, "m": 1, "km": 0.001}[unit]
    bodies = [{"body_id": f"body{i}", "radius": radius * units_per_metre}
              for i, radius in enumerate(radii)]
    for body, target in zip(bodies, spice_targets):
        body["spice_target"] = target
    duration = len(frames) - 1
    version = 1 if legacy else 2
    header = {
        "schema": f"cde2.trajectory_rails.v{version}", "version": version,
        "interpolation": "linear-v1" if legacy else "hermite-v1",
        "frame_count": len(frames), "body_count": len(bodies),
        "sample_dt_seconds": 1, "t_start_seconds": 0, "t_end_seconds": duration,
        "duration_seconds": duration, "epoch": "2026-05-21 UTC", "et_start_seconds_tdb": 0,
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
    proc = subprocess.run(
        [os.environ["CDE2_JOLT_CONSUMER"], "--rails", str(path), "--origin-body", "body0",
         "--threads", "1", "--no-realtime", "--physics-dt", "1", "--collision-steps", str(substeps), *scales],
        capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert f"Rail mode done. steps={len(frames)}" in proc.stdout
    return collision_begin_events(proc.stdout)


@pytest.mark.parametrize(("unit", "legacy", "scales"), [
    ("m", False, ("--position-scale", "1e-11", "--radius-scale", "1e-11")),
    ("cm", True, ("--position-scale", "1e-11", "--radius-scale", "1e-11")),
    ("km", False, ("--position-scale", "1e-6")),
    ("m", True, ()),
])
def test_planet_moon_gap_and_contact(tmp_path, unit, legacy, scales):
    # The two satellites sit on opposite sides of the planet. Only body2 touches it.
    origin = 150_000_000_000
    frame = [(origin, 0, 0), (origin + 9_376_000, 0, 0), (origin - 3_401_000, 0, 0)]
    events = run_rail(tmp_path, [3_390_000, 11_000, 11_000], [frame] * 4,
                      unit=unit, legacy=legacy, scales=scales)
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
    events = run_rail(tmp_path, [radius_sum - 5.5, 5.5, 5.5], [frame] * 3)
    assert [(e["body_a"]["source_index"], e["body_b"]["source_index"]) for e in events] == [(0, 2)]
    assert events[0]["penetration_depth"] == pytest.approx(gap, abs=1e-8)


def test_explicit_radius_scale_and_zero_radius_reference(tmp_path):
    frame = [(0, 0, 0), (0, 0, 0), (15, 0, 0)]
    events = run_rail(tmp_path, [5.5, 0, 5.5], [frame] * 3,
                      scales=("--position-scale", "1e-9", "--radius-scale", "2e-9"))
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
                      spice_targets=("9", "PLUTO", 901, "MARS BARYCENTER", "401"))
    assert [(e["body_a"]["source_index"], e["body_b"]["source_index"]) for e in events] == [(1, 2), (3, 4)]
