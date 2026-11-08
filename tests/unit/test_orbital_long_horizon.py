"""Guard evidence against clipped coverage, aliased curves and false quality."""
import importlib
import math
from pathlib import Path

import pytest


@pytest.fixture
def module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    return importlib.import_module("orbital_long_horizon")


def test_month_grid_fails_near_view_while_short_grid_passes(module):
    args = (7e6, 3.986004418e14)
    short = module.circle_quality(*args, 3600, 8192, [.2, .5, .8], [400], .5)
    month = module.circle_quality(*args, 2592000, 8192, [.2, .5, .8], [400], .5)
    assert short["views"][0]["geometric_target_met"]
    assert not month["views"][0]["geometric_target_met"]
    assert 100000 < month["geometric_max_m"] < 103000
    assert month["initial_phase_time_branches"] > 400
    assert month["queries"][0]["local_pick_time_error_s"] > .1


def test_full_orbit_alias_cannot_be_called_zero_error(module):
    period = 2*math.pi
    result = module.circle_quality(1, 1, period, 2, [.5], [400], .5)
    assert result["alias_risk"]
    assert result["geometric_max_m"] is None
    assert not result["views"][0]["geometric_target_met"]
    assert result["queries"][0]["same_time_error_m"] == pytest.approx(2)


def test_sagitta_matches_independent_off_grid_midpoint(module):
    result = module.circle_quality(3., 9., 2., 8, [.5], [40], .5)
    assert result["geometric_max_m"] == pytest.approx(result["queries"][0]["same_time_error_m"])
    assert result["queries"][0]["local_pick_time_error_s"] < 1e-14


def test_accelerated_refresh_requires_coverage_beyond_first_request(module):
    result = module.coverage(0, 100, 0, 200, 200, 2, 60)
    assert result["first_requested_end_s"] == 100
    assert result["latest_requested_end_s"] == 220
    assert not result["satisfiable"]
    assert result["reasons"] == ["insufficient_rail_coverage", "scenario_would_clip_horizon"]


def test_scene_clip_and_rail_start_are_reported_separately(module):
    result = module.coverage(10, 100, 20, 1000, 100, 0, 1)
    assert result["reasons"] == ["before_rail_start", "scenario_would_clip_horizon"]
    exact = module.coverage(20, 80, 20, 100, 100, 0, 1)
    assert exact["satisfiable"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, True])
def test_invalid_inputs_cannot_become_quality_evidence(module, value):
    with pytest.raises(ValueError):
        module.circle_quality(7e6, 3.986004418e14, value, 8192, [.5], [400], .5)


def test_queries_cannot_only_measure_output_nodes(module):
    with pytest.raises(ValueError):
        module.circle_quality(1, 1, 1, 10, [0, 1], [400], .5)
