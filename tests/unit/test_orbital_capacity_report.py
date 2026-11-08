"""Continuity counts new authoritative states, including unseen endpoints."""
import importlib
from pathlib import Path


def report_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools/benchmarks'))
    return importlib.import_module('orbital_capacity_report')


def test_repeated_viewer_frames_do_not_hide_a_stale_interval(monkeypatch):
    module = report_module(monkeypatch)
    result = module.continuity([
        {'at': .02, 'sim_time': 1}, {'at': .07, 'sim_time': 1},
        {'at': .12, 'sim_time': .9}, {'at': .17, 'sim_time': 2},
        {'at': .19, 'sim_time': 2}], 0, .2)
    assert result['n'] == 3
    assert abs(result['max']-150) < 1e-10 and result['over_budget'] == 1


def test_missing_all_states_is_a_continuity_failure(monkeypatch):
    result = report_module(monkeypatch).continuity([], 10, 11)
    assert result['max'] == 1000 and result['over_budget'] == 1
