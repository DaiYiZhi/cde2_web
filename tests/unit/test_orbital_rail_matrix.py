"""A matrix must compare identical queries and reject misleading profiles."""
import copy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest


@pytest.fixture
def matrix(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    return importlib.import_module("orbital_rail_matrix")


def test_profile_requires_balanced_blocks_and_representable_full_intervals(matrix):
    profile = json.loads(matrix.PROFILE.read_text())
    assert matrix.validate_profile(profile) == profile
    for mutate in (lambda p: p["performance"].update(blocks=3),
                   lambda p: p.update(intervals_s=[3600, 900, 900]),
                   lambda p: p.update(duration_s=31536000.1),
                   lambda p: p.update(policies=["hermite-v1"])):
        invalid = copy.deepcopy(profile)
        mutate(invalid)
        with pytest.raises(ValueError):
            matrix.validate_profile(invalid)


def test_distribution_is_nearest_rank_and_explicit_for_empty_evidence(matrix):
    assert matrix.distribution([]) == {"count": 0, "p50": None, "p95": None, "max": None}
    assert matrix.distribution([30., 10., 20., 40.]) == {
        "count": 4, "p50": 20., "p95": 40., "max": 40.}


def test_summary_keeps_warm_and_diagnostic_populations_separate(matrix):
    native = {name: 1 for name in ("accepted_steps", "rejected_steps", "force_calls",
              "rail_queries", "rail_evaluations", "integrate_wall_ns", "sample_wall_ns")}
    native.update(h3_force_wall_ns=2000000, h3_rail_wall_ns=1000000)
    candidates = [{"id": "candidate", "bytes": 100, "bodies": [{"body_id": "moon",
                   "position_m": {"max": 3.}, "velocity_m_s": {"max": 4.}}]}]
    runs = [{"candidate": "candidate", "load_ms": 7., "query_mean_us_per_batch": [2., 3.],
             "records": [{"kind": "cold", "calculate_ms": 900.},
                         {"kind": "warm", "calculate_ms": 10.},
                         {"kind": "diagnostic", "calculate_ms": 800., "diagnostics": {"native": native}}]}]
    result = matrix._candidate_summary("candidate", candidates, runs)
    assert result["warm_calculate_ms"] == {"count": 1, "p50": 10., "p95": 10., "max": 10.}
    assert result["diagnostics"]["force_ms"]["p50"] == 2.
    assert result["diagnostics"]["rail_ms"]["p50"] == 1.


def test_shared_queries_cover_adopted_endpoints_and_nonknots(matrix):
    profile = json.loads(matrix.PROFILE.read_text())
    table = SimpleNamespace(start=0., end=31536000., sample_dt=3600., frame_count=8761)
    times, interval = matrix.common_times(table, profile)
    assert times == sorted(set(times)) and len(times) == profile["max_probes"]
    assert times[0] == 0 and times[-1] == interval["end_s"]
    assert sum(all(t % dt != 0 for dt in profile["intervals_s"]) for t in times) > 3000


def test_quality_detects_corruption_and_preserves_explicit_measured_status(matrix):
    header = {"units": {"time": "s", "position": "m", "velocity": "m/s"},
              "frame": "J2000", "observer": "SSB", "abcorr": "NONE", "epoch": "test",
              "et_start_seconds_tdb": 0., "bodies": [{"body_id": "earth", "spice_target": "399"}]}
    table = SimpleNamespace(header=header, bodies=header["bodies"], hermite=True,
                            sample=lambda t: [(t*t+3., 4., 0., 2*t+2., 0., 0.)])
    times = [0., 5., 10.]
    truth = np.asarray([[(t*t, 0., 0., 2*t, 0., 0.)] for t in times])
    rows, _, _, _ = matrix.quality(table, times, truth)
    assert rows[0]["position_m"]["max"] == 5.
    assert rows[0]["velocity_m_s"]["max"] == 2.
    assert rows[0]["accuracy_status"] == "measured"
    with pytest.raises(ValueError, match="coverage"):
        matrix.quality(table, times, truth[:-1])
    truth[0, 0, 0] = np.nan
    with pytest.raises(ValueError, match="finiteness"):
        matrix.quality(table, times, truth)
