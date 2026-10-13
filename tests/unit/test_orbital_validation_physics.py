"""Trust the validation harness only after its independent checks reject faults."""
from pathlib import Path
import math

import pytest


@pytest.fixture
def oracle(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    import orbital_validation_oracles
    return orbital_validation_oracles


@pytest.fixture
def physics(oracle):
    import orbital_validation_physics
    return orbital_validation_physics


def test_universal_reference_closes_ten_thousand_orbits_without_float_phase_reduction(oracle):
    c = oracle.precision_context(100)
    mu, radius = c.mpf("398600441800000"), c.mpf("7000000")
    speed = c.sqrt(mu/radius)
    period = 2*c.pi*c.sqrt(radius**3/mu)
    initial = (radius, 0, 0, 0, speed, 0)
    expected = oracle.kepler_state(10000*period, initial, mu, dps=90)
    assert max(abs(x-c.mpf(y)) for x, y in zip(expected, initial)) < c.mpf("1e-60")


def test_hyperbolic_reference_preserves_independent_energy_and_angular_momentum(oracle):
    c = oracle.precision_context(100)
    mu, radius, e = c.mpf("398600441800000"), c.mpf("7000000"), c.mpf("1.5")
    initial = (radius, 0, 0, 0, c.sqrt(mu*(1+e)/radius), 0)
    state = oracle.kepler_state(1e6, initial, mu, dps=90)
    energy = sum(x*x for x in state[3:])/2-mu/c.sqrt(sum(x*x for x in state[:3]))
    initial_energy = initial[4]**2/2-mu/radius
    assert abs((energy-initial_energy)/initial_energy) < c.mpf("1e-60")
    assert abs((state[0]*state[4]-state[1]*state[3])/(radius*initial[4])-1) < c.mpf("1e-60")


def test_precision_gap_is_not_rounded_to_float_before_comparison(oracle):
    c = oracle.precision_context()
    first = [c.mpf("7000000.0000000000000000001"), 0, 0, 0, 1, 0]
    second = [c.mpf("7000000"), 0, 0, 0, 1, 0]
    assert oracle.state_errors(first, second)["position_error_m"] == pytest.approx(1e-19)


def test_rtn_components_follow_the_moving_central_body_not_the_global_origin(oracle):
    reference = (1e9+7e6, 2e9, 0., 100., 7500., 0.)
    actual = (reference[0]+2., reference[1]+3., 4., *reference[3:])
    error = oracle.state_errors(actual, reference, origin=(1e9, 2e9, 0., 100., 0., 0.))
    assert error["radial_error_m"] == 2.
    assert error["along_track_error_m"] == 3.
    assert error["normal_error_m"] == 4.
    assert error["position_error_m"] == pytest.approx(math.sqrt(29.))


def test_rocket_reference_coasts_after_fuel_exhaustion_and_impulses_are_right_sided(oracle):
    initial = (0, 0, 0, 0, 0, 0)
    c = oracle.precision_context()
    flow = c.mpf(100)/(c.mpf(300)*c.mpf(9.80665))
    depletion = c.mpf(1)/flow
    end, fuel = oracle.propulsion_state(float(depletion)+100, initial, fuel_kg=1,
                                       thrust_n=100, duration_s=1000)
    at, remaining = oracle.propulsion_state(depletion, initial, fuel_kg=1,
                                          thrust_n=100, duration_s=1000)
    assert abs(fuel) < 1e-50 and abs(remaining) < 1e-50
    assert float(end[0]-at[0]) == pytest.approx(float(at[3])*100, abs=1e-10)
    before, _ = oracle.propulsion_state(math.nextafter(10., -math.inf), initial,
                                        impulses=[(10., 5., (0., 1., 0.))])
    after, _ = oracle.propulsion_state(10., initial, impulses=[(10., 5., (0., 1., 0.))])
    assert before[4] == 0 and after[4] == 5


def test_no_reference_or_no_budget_never_becomes_an_accuracy_pass(oracle):
    peak = {"position_error_m": .001, "velocity_error_m_s": 1e-8}
    assert oracle.accuracy_verdict(peak, None, oracle="analytic")["status"] == "measured"
    assert oracle.accuracy_verdict({}, None, oracle=None)["status"] == "inconclusive"
    assert oracle.accuracy_verdict({}, None, oracle=None, evaluated=False)["status"] == "not_evaluated"
    assert oracle.accuracy_verdict(peak, {"fuel_max_kg": .1}, oracle="analytic")["status"] == "inconclusive"
    assert oracle.accuracy_verdict(peak, {"position_max_m": .01}, oracle="analytic",
        reference_gap={"position_error_m": .002})["status"] == "inconclusive"


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_nonfinite_errors_cannot_become_measured_when_no_budget_exists(oracle, bad):
    assert oracle.accuracy_verdict({"position_error_m": bad}, None, oracle="analytic")["status"] == "failed"
    assert oracle.accuracy_verdict({"position_error_m": .1}, None, oracle="analytic",
        reference_gap={"position_error_m": bad})["status"] == "inconclusive"


def test_wrong_thrust_scale_fails_the_analytic_check(oracle):
    initial = (0.,)*6
    expected, _ = oracle.propulsion_state(30., initial, thrust_n=100., start_s=5., duration_s=10.)
    corrupted, _ = oracle.propulsion_state(30., initial, thrust_n=10., start_s=5., duration_s=10.)
    verdict = oracle.accuracy_verdict(oracle.state_errors(corrupted, expected),
        {"position_max_m": .01, "velocity_max_m_s": 1e-5}, oracle="analytic rocket equation")
    assert verdict["status"] == "failed"


@pytest.mark.parametrize("fault", ["units", "event_delay", "fuel", "midpoint_only"])
def test_known_faults_are_detected_even_with_a_correct_final_position(oracle, fault):
    baseline = (7000000., 0., 0., 0., 7500., 0.)
    corrupted = list(baseline)
    if fault == "units":
        corrupted = [x*1000 for x in baseline]
    elif fault == "event_delay":
        expected, _ = oracle.propulsion_state(10., (0.,)*6, impulses=[(10., 5., (1., 0., 0.))])
        corrupted = (0.,)*6
        baseline = expected
    elif fault != "fuel":
        corrupted[0] += 1.
    peak = oracle.state_errors(corrupted, baseline)
    if fault == "fuel":
        peak["fuel_error_kg"] = 1.
    if fault == "midpoint_only":
        # Endpoints remain exact; the sampled midpoint must still fail.
        assert oracle.state_errors(baseline, baseline)["position_error_m"] == 0
    budget = {"position_max_m": .01, "velocity_max_m_s": 1e-5}
    if fault == "fuel":
        budget["fuel_max_kg"] = 1e-8
    verdict = oracle.accuracy_verdict(peak, budget, oracle="analytic")
    assert verdict["status"] == "failed"
    if fault == "fuel":
        assert verdict["failed_metrics"] == ["fuel_max_kg"]


def test_requested_horizon_sample_count_and_periods_drive_the_actual_query_grid(physics):
    first = physics.validate_spec({"kind": "kepler", "horizon_s": 60., "samples": 8})
    second = physics.validate_spec({**first, "horizon_s": 600., "samples": 32})
    a, b = physics.query_grid(first), physics.query_grid(second)
    assert a[-1] == 60. and b[-1] == 600. and len(b) > len(a)
    period = physics.validate_spec({**first, "periods": 100.})
    assert period["horizon_s"] > 500000
    with pytest.raises(ValueError, match="exactly one"):
        physics.validate_spec({**first, "sources": 7})
    with pytest.raises(ValueError, match="Unknown accuracy"):
        physics.validate_spec({**first, "accuracy_budget": {"misspelled": 1.}})
    with pytest.raises(ValueError, match="at least two"):
        physics.validate_spec({"kind": "moving_rail", "sources": 1, "near_encounter": True})


def test_window_and_close_encounter_probes_are_focused_and_bounded(physics):
    spec = physics.validate_spec({"kind": "moving_rail", "sources": 2, "near_encounter": True,
        "horizon_s": 43200., "window_s": 3600., "samples": 9})
    points = physics.query_grid(spec)
    for target in (3600., 21600., 21600.+1000./256):
        assert target in points
        assert math.nextafter(target, -math.inf) in points
        assert math.nextafter(target, math.inf) in points
    long = physics.validate_spec({"kind": "kepler", "periods": 10000., "samples": 9})
    # The number of probes does not grow to every window of a long integration.
    assert len(physics.query_grid(long)) < 150


@pytest.mark.parametrize("status", ["failed", "inconclusive"])
def test_equivalence_cannot_hide_a_failed_or_untrusted_independent_baseline(physics, monkeypatch, tmp_path, status):
    def fake_execute(spec, folder, deadline, *, transform="none", comparison=None):
        accuracy = status if comparison is None else "measured"
        return {"execution_status": "completed", "checks": {
            "accuracy": {"status": accuracy, "oracle": "test reference"},
            "correctness": {"status": "passed"}}, "metrics": {"wall_elapsed_s": 1.},
            "actual": {}, "artifacts": []}, {}
    monkeypatch.setattr(physics, "_execute", fake_execute)
    result = physics.run_case({"kind": "equivalence"}, tmp_path, math.inf)
    assert result["checks"]["accuracy"]["status"] == "measured"
    assert result["checks"]["baseline_accuracy"]["status"] == status


def test_reference_cache_identity_includes_actual_serialized_rail(physics, tmp_path):
    spec = physics.validate_spec({"kind": "moving_rail"})
    initial = {"ship_0": (7e6, 0., 0., 0., 7500., 0.)}
    first = physics.ReferenceBank(spec, initial, None, None, tmp_path, math.inf, rail_sha256="a"*64)
    second = physics.ReferenceBank(spec, initial, None, None, tmp_path, math.inf, rail_sha256="b"*64)
    assert first.cache_path != second.cache_path


@pytest.mark.parametrize("kind", ["translation", "rotation", "boost", "epoch", "units", "combined"])
def test_frame_transforms_are_invertible_within_admitted_float_precision(physics, kind):
    state = (7e6, 123.25, 99.5, 0., 7546.125, 1.5)
    transformed = physics.transform_state(state, 100., kind)
    recovered = physics.transform_state(transformed, 100., kind, inverse=True)
    assert recovered == pytest.approx(state, abs=1e-6)


def test_rail_knots_actually_move_and_cover_the_configured_year(physics, tmp_path):
    import time
    spec = physics.validate_spec({"kind": "moving_rail", "horizon_s": 365*86400.,
                                  "sources": 7, "rail_dt_s": 86400., "samples": 16})
    frames, masses, metadata = physics.rail_fixture(spec, tmp_path/"moving.trk", time.monotonic()+30)
    assert len(masses) == metadata["body_count"] == 7
    assert metadata["frame_count"] == 366 and metadata["coverage_end_s"] == 365*86400.
    assert frames(0) != frames(1) and frames(1) != frames(365)
