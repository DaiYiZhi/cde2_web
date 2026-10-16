"""Small real native executions prove validation config and fault sensitivity."""
from pathlib import Path
import time

import pytest


@pytest.fixture
def physics(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    import orbital_validation_physics
    return orbital_validation_physics


@pytest.mark.parametrize("kind,sources", [("kepler", 1), ("ballistic", 0), ("thrust", 0), ("impulse", 0)])
def test_native_analytic_cases_validate_state_fuel_and_actual_coverage(physics, tmp_path, kind, sources):
    budget = {"position_max_m": .01, "velocity_max_m_s": 1e-5}
    if kind in {"thrust", "impulse"}:
        budget["fuel_max_kg"] = 1e-8
    result = physics.run_case({"id": kind, "kind": kind, "sources": sources, "crafts": 2,
        "samples": 9, "horizon_s": 60., "window_s": 17., "accuracy_budget": budget},
        tmp_path/kind, time.monotonic()+60)
    assert result["execution_status"] == "completed", result
    assert result["checks"]["accuracy"]["status"] == "passed", result
    assert result["actual"]["coverage_end_s"] == 60.
    assert result["actual"]["crafts"] == result["actual"]["checked_crafts"] == 2
    assert result["actual"]["query_times_completed"] > 9
    assert result["metrics"]["native"]["accepted_steps"] > 0
    if kind == "kepler":
        assert "energy_relative_error_abs" in result["metrics"]["error_peak"]
    else:
        assert "energy_relative_error_abs" not in result["metrics"]["error_peak"]


def test_native_joint_capacity_uses_every_source_and_craft_without_claiming_accuracy(physics, tmp_path):
    result = physics.run_case({"kind": "capacity", "sources": 7, "crafts": 16,
        "samples": 17, "horizon_s": 90., "rail_dt_s": 10., "window_s": 30.}, tmp_path, time.monotonic()+60)
    assert result["execution_status"] == "completed", result
    assert result["checks"]["accuracy"]["status"] == "not_evaluated"
    assert result["metrics"]["error_samples"] == []
    assert result["checks"]["correctness"]["status"] == "passed"
    assert result["actual"]["crafts"] == 16 and result["actual"]["sources"] == 7
    assert result["actual"]["rail"]["frame_count"] == 10
    assert result["metrics"]["native"]["rail_evaluations"] > 0
    assert result["actual"]["output_points"] == result["actual"]["query_times_completed"]*16


def test_capacity_sentinel_plot_contains_only_independently_checked_times(physics, tmp_path):
    import json
    result = physics.run_case({"kind": "capacity", "sources": 2, "crafts": 16,
        "samples": 17, "horizon_s": 90., "rail_dt_s": 10., "window_s": 30.,
        "oracle": "heyoka", "reference_crafts": 1, "reference_samples": 4},
        tmp_path, time.monotonic()+120)
    assert result["execution_status"] == "completed", result
    assert result["checks"]["accuracy"]["status"] == "measured", result
    actual = result["actual"]
    errors = [json.loads(line) for line in (tmp_path/"errors.jsonl").read_text().splitlines()]
    points = result["metrics"]["error_samples"]
    assert 0 < len(points) == len(errors) == actual["checked_state_rows"] <= 5
    assert [point["time_s"] for point in points] == [error["time_s"] for error in errors]
    assert len(points) < actual["query_times_completed"]
    assert actual["output_points"] == actual["query_times_completed"]*16


def test_dense_multi_craft_output_chunks_native_reads_without_dropping_requested_points(physics, tmp_path, monkeypatch):
    from cde2.maneuvers.native import NativeSampler
    original = NativeSampler.sample_trajectory
    call_rows = []
    def record(self, times, **kwargs):
        call_rows.append(len(times)*len(self.body_ids))
        return original(self, times, **kwargs)
    monkeypatch.setattr(NativeSampler, "sample_trajectory", record)
    result = physics.run_case({"kind": "capacity", "sources": 1, "crafts": 128,
        "samples": 2049, "horizon_s": 10., "window_s": 10.}, tmp_path, time.monotonic()+60)
    assert result["execution_status"] == "completed", result
    assert result["checks"]["correctness"]["status"] == "passed"
    assert result["metrics"]["native"]["advances"] == 1
    assert len(call_rows) == 2 and max(call_rows) <= 262144
    actual = result["actual"]
    assert actual["query_times_completed"] == actual["requested_query_times"] > 2049
    assert actual["output_points"] == sum(call_rows) == actual["query_times_completed"]*128
    assert actual["coverage_end_s"] == 10.


def test_moving_rail_uses_independent_two_precision_taylor_reference(physics, tmp_path):
    result = physics.run_case({"kind": "moving_rail", "sources": 1, "crafts": 1,
        "samples": 3, "horizon_s": 10., "rail_dt_s": 5., "window_s": 10.},
        tmp_path, time.monotonic()+120)
    assert result["execution_status"] == "completed", result
    # A missing or unusable reference is intentionally a gate failure here.
    assert result["checks"]["accuracy"]["status"] == "measured", result
    assert "128/192" in result["checks"]["accuracy"]["oracle"]
    assert result["metrics"]["reference_gap_peak"]["position_error_m"] < 1e-10


def test_midpoint_fault_in_real_sampler_is_rejected_with_unchanged_endpoints(physics, tmp_path, monkeypatch):
    from cde2.maneuvers.native import NativeSampler
    original = NativeSampler.sample_trajectory
    def corrupt(self, times, **kwargs):
        rows = original(self, times, **kwargs)
        if len(times) > 2:
            rows[len(rows)//2, 0, 0] += 10.
        return rows
    monkeypatch.setattr(NativeSampler, "sample_trajectory", corrupt)
    result = physics.run_case({"kind": "kepler", "sources": 1, "samples": 16,
        "horizon_s": 30., "accuracy_budget": {"position_max_m": .01, "velocity_max_m_s": 1e-5}},
        tmp_path, time.monotonic()+60)
    assert result["execution_status"] == "completed"
    assert result["checks"]["accuracy"]["status"] == "failed", result
    assert result["metrics"]["body_errors"]["ship_0"]["position_error_m"] > 9.


def test_completed_reference_is_reused_but_changed_horizon_is_not(physics, tmp_path):
    spec = {"kind": "kepler", "sources": 1, "samples": 5, "horizon_s": 20.}
    first = physics.run_case(spec, tmp_path/"one", time.monotonic()+60)
    second = physics.run_case(spec, tmp_path/"two", time.monotonic()+60)
    changed = physics.run_case({**spec, "horizon_s": 25.}, tmp_path/"three", time.monotonic()+60)
    assert first["checks"]["accuracy"]["status"] == second["checks"]["accuracy"]["status"] == "measured"
    assert not first["metrics"]["reference_cache_hit"] and second["metrics"]["reference_cache_hit"]
    assert not changed["metrics"]["reference_cache_hit"]
    assert changed["actual"]["coverage_end_s"] == 25.


def test_deadline_is_incomplete_and_cannot_pass_accuracy(physics, tmp_path):
    result = physics.run_case({"kind": "kepler", "horizon_s": 1e9, "samples": 16},
                              tmp_path, time.monotonic()-1.)
    assert result["execution_status"] == "timeout"
    assert result["checks"]["accuracy"]["status"] == "inconclusive"
    assert not result["checks"]["correctness"]["coverage_complete"]


def test_physical_rotation_equivalence_uses_two_actual_native_runs(physics, tmp_path):
    result = physics.run_case({"kind": "equivalence", "sources": 1, "crafts": 2,
        "samples": 8, "horizon_s": 40., "transform": "rotation"}, tmp_path, time.monotonic()+60)
    assert result["execution_status"] == "completed", result
    assert result["checks"]["accuracy"]["status"] == "measured", result
    assert "metamorphic" in result["checks"]["accuracy"]["oracle"]
    assert result["metrics"]["error_peak"]["position_error_m"] < .01
    assert len(result["artifacts"]) == 6
