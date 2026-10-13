"""Regression tests for false acceptance, ignored profile inputs and reporting."""
import copy
import json
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def benchmarks(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools/benchmarks'))


def test_missing_reference_and_nonfinite_error_never_pass(benchmarks):
    from orbital_p0 import accuracy_check
    budget = {'position_max_m': .1, 'position_p95_m': .05,
              'velocity_max_m_s': 1e-4, 'velocity_p95_m_s': 5e-5}
    assert accuracy_check(None, budget)['status'] == 'not_evaluated'
    errors = {'reference': 'analytic fixture', 'position_m': {'max': .01, 'p95': .005},
              'velocity_m_s': {'max': 1e-6, 'p95': 5e-7}}
    assert accuracy_check(errors, budget)['status'] == 'passed'
    errors['position_m']['max'] = float('nan')
    assert accuracy_check(errors, budget)['status'] == 'failed'
    errors['position_m']['max'] = .2
    assert accuracy_check(errors, budget)['status'] == 'failed'


def test_spacecraft_profile_controls_real_execution_and_short_final_boundary(tmp_path, monkeypatch, benchmarks):
    import orbital_p4_spice as benchmark
    from cde2.maneuvers.dynamics import FlightDynamics
    class EarthReference:
        header = {'body_count': 1, 'bodies': [{'body_id': 'earth', 'mass_kg': 5.972168e24,
                   'radius': 637100000.}], 'epoch': 'test', 'et_start_seconds_tdb': 0.,
                  'frame': 'ECLIPJ2000', 'observer': 'SSB', 'abcorr': 'NONE', 'source': {'test': True}}

        def km(self, body, times):
            return np.zeros(np.asarray(times).shape+(6,))

        def all(self, t):
            return np.zeros((1, 6))

    spec = {'id': 'short-circle', 'center': 'earth', 'periapsis_m': 7e6,
            'eccentricity': 0., 'horizon_s': 17.25, 'samples': 9, 'advance_window_s': 5.}
    profile = {'spacecraft': [spec], 'budgets': {'spacecraft': {'position_max_m': 1., 'velocity_max_m_s': .01}}}
    calls = []
    original = FlightDynamics.advance_to_boundary
    def advance(flight, target, **kwargs):
        calls.append(target)
        return original(flight, target, **kwargs)
    monkeypatch.setattr(FlightDynamics, 'advance_to_boundary', advance)
    rows = benchmark.spacecraft(EarthReference(), 10., tmp_path/'rails', profile, tmp_path/'raw')
    row = rows[0]
    assert row['passed'] and row['actual']['horizon_s'] == 17.25
    assert row['actual']['samples'] == 9 and row['requested']['samples'] == 9
    assert set(calls) == {5., 10., 15., 17.25}
    assert row['actual']['rail_coverage_s'] > 17.25
    with np.load(row['raw_path']) as data:
        assert data['times_s'][-1] == 17.25 and data['candidate_si'].shape == (9, 6)
        # Verify the changed horizon affected physics, not just the report label.
        assert data['candidate_si'][-1, 1] > 120000.
        assert data['candidate_si'][-1, 0] > 6.9e6


def test_spacecraft_custom_budget_is_enforced_and_invalid_profile_rejected(benchmarks):
    from orbital_p4_spice import spacecraft_budget_passed, spacecraft_parameters
    spec = {'horizon_s': 600.125, 'samples': 3, 'advance_window_s': 500.}
    profile = {'budgets': {'spacecraft': {'position_max_m': 1., 'velocity_max_m_s': .01}}}
    _, grid, ends, budget = spacecraft_parameters(spec, profile)
    assert list(grid) == [0., 300.0625, 600.125]
    assert list(ends) == [500., 600.125]
    position, velocity = {'max': .2, 'p95': .1}, {'max': .001, 'p95': .0005}
    assert spacecraft_budget_passed(position, velocity, budget)
    profile['budgets']['spacecraft']['position_max_m'] = .05
    assert not spacecraft_budget_passed(position, velocity, spacecraft_parameters(spec, profile)[3])
    for changes in ({'horizon_s': 0}, {'samples': True}, {'advance_window_s': float('nan')}):
        with pytest.raises(ValueError):
            spacecraft_parameters({**spec, **changes}, profile)


def test_spice_interval_never_queries_outside_short_configured_duration(tmp_path, monkeypatch, benchmarks):
    import orbital_p4_spice as benchmark
    monkeypatch.setattr(benchmark, 'ROOT', tmp_path)
    class Reference:
        et = 832593669.1851524
        header = {'bodies': [{'body_id': body} for body in ('sun', 'mercury')]}
        calls = []
        def km(self, body, times):
            times = np.asarray(times)
            self.calls.extend(times.reshape(-1))
            assert np.min(times) >= 0 and np.max(times) <= 12.5
            result = np.zeros(times.shape+(6,))
            result[..., 0] = 10. if body['body_id'] == 'mercury' else 0.
            return result
        def body(self, body, times):
            return self.km(body, times)*1000
    profile = {'spice': {'duration_s': 12.5, 'stratified_intervals': 3,
                        'fractions': [.2, .5, .8], 'knot_side_fraction': 1e-7},
               'budgets': {'other_each': {'position_max_m': .1, 'position_p95_m': .1,
                                          'velocity_max_m_s': .01, 'velocity_p95_m_s': .01}}}
    report = {'raw_directory': 'short', 'intervals': []}
    reference = Reference()
    assert benchmark.validate_interval(reference, 20., profile, report)
    assert max(reference.calls) == 12.5
    windows = report['intervals'][0]['bodies'][0]['windows']
    empty = next(row for row in windows if row['window'] == 'fast-satellites-day-90')
    assert empty['status'] == 'not_evaluated' and empty['passed'] is None


def test_report_escapes_evidence_and_does_not_infer_accuracy(tmp_path, benchmarks):
    from orbital_validation_report import render_report
    case = {'id': '<script>alert(1)</script>', 'category': 'accuracy', 'execution_status': 'completed',
            'checks': {'accuracy': {'status': 'passed'}}, 'metrics': {}}
    report = {'schema': 'test', 'execution_status': 'completed', 'cases': [case]}
    path = tmp_path/'report.html'
    render_report(report, path)
    value = path.read_text()
    assert '<script>' not in value and '&lt;script&gt;' in value
    assert 'not_evaluated (missing oracle)' in value
    assert 'No finite samples were recorded' in value
    report['cases'][0]['execution_status'] = 'timeout'
    report['cases'][0]['checks']['accuracy']['oracle'] = 'independent'
    render_report(report, path)
    assert 'incomplete (execution did not complete)' in path.read_text()


def test_report_renders_four_curve_families_and_preserves_partial_evidence(tmp_path, benchmarks):
    from orbital_validation_report import render_report
    errors = tmp_path/'errors.jsonl'
    errors.write_text(json.dumps({'time_s': 1., 'position_error_m': .01, 'velocity_error_m_s': .001})+'\n{"time_s":')
    case = {'id': 'sample', 'category': 'scale', 'execution_status': 'incomplete',
            'requested': {'scale_axis': 'spacecraft'}, 'actual': {'spacecraft': 128, 'gravity_sources': 7},
            'metrics': {'elapsed_s': .5, 'load_samples': [{'offered_rate_hz': 2., 'latest_result_latency_ms': 15.}],
                        'resource_samples': [{'wall_time_s': 1., 'parent_rss_bytes': 1048576}]},
            'artifacts': [{'kind': 'error_time_series', 'path': str(errors)}]}
    original = copy.deepcopy(case)
    path = tmp_path/'report.html'
    render_report({'schema': 'test', 'cases': [case]}, path)
    value = path.read_text()
    assert value.count('<svg ') == 5 and value.count('<polyline ') == 5
    assert 'incomplete/invalid JSONL line 2' in value
    assert 'From planned send (ms)' in value and 'Resident/cache memory (MiB)' in value
    assert case == original


def test_report_scale_axis_uses_actual_queries_and_keeps_fixed_workloads_separate(benchmarks):
    from orbital_validation_report import _scale_series
    def case(axis, crafts, sources, queries):
        return {'category': 'capacity', 'execution_status': 'completed', 'requested': {'scale_axis': axis},
                'actual': {'crafts': crafts, 'sources': sources, 'query_times_completed': queries,
                           'output_points': crafts*queries, 'horizon_s': 100.}, 'metrics': {'elapsed_s': .5}}
    series = _scale_series([case('crafts', 1, 7, 80), case('crafts', 16, 7, 80),
                            case('crafts', 16, 32, 80), case('samples', 16, 7, 1024)])
    craft_groups = list(series['spacecraft'].values())
    assert len(craft_groups) == 2 and sorted(map(len, craft_groups)) == [1, 2]
    assert next(iter(series['query_times'].values()))[0][0] == 1024


def test_report_labels_browser_layer_and_parent_killed_partial_evidence(tmp_path, benchmarks):
    from orbital_validation_report import render_report
    raw = tmp_path/'errors.jsonl'
    raw.write_text(json.dumps({'time_s': 1., 'position_error_m': float('nan'), 'velocity_error_m_s': .001})+'\n')
    case = {'id': 'partial', 'category': 'browser', 'execution_status': 'completed',
            'artifact_dir': str(tmp_path), 'artifacts': [], 'partial_progress': {'query_times_completed': 7},
            'checks': {'accuracy': {'status': 'passed', 'oracle': 'test'}},
            'metrics': {'measurement_layer': 'production_frontend_geometry_next_raf',
                        'load_samples': [{'offered_rate_hz': 10, 'latest_result_latency_ms': 100}]}}
    path = tmp_path/'report.html'
    render_report({'schema': 'test', 'accuracy_certified': True, 'cases': [case]}, path)
    value = path.read_text()
    assert 'full display geometry + next rAF' in value
    assert 'complete service result' not in value
    assert 'query_times_completed' in value and 'nonfinite error evidence' in value
    assert 'All-case accuracy certified: False' in value
