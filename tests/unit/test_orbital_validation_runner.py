"""Evidence admission and budget handling, independent of long experiments."""
import json
from pathlib import Path
import sys
import subprocess
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/benchmarks"))
import orbital_validation as validation


def result(status="completed", accuracy="not_evaluated", correctness="passed"):
    return {"id": "example", "execution_status": status,
            "checks": {"accuracy": {"status": accuracy, "oracle": "analytic-test"}, "correctness": {"status": correctness}}}


def test_execution_success_is_not_accuracy_certification():
    summary = validation.classify([result()], expected_count=1)
    assert summary["status"] == "completed"
    assert not summary["accuracy_certified"]
    assert summary["accuracy_counts"] == {"not_evaluated": 1}


@pytest.mark.parametrize("row", [result("timeout", "passed"), result("not_run"), result(accuracy="inconclusive")])
def test_missing_execution_or_reference_cannot_complete_profile(row):
    summary = validation.classify([row], expected_count=1)
    assert summary["status"] == "incomplete" and not summary["accuracy_certified"]


def test_failed_accuracy_or_subset_cannot_pass():
    assert validation.classify([result(accuracy="failed")], expected_count=1)["status"] == "failed"
    assert validation.classify([result(accuracy="passed")], expected_count=1, subset=True)["status"] == "incomplete"


def test_failed_correctness_cannot_certify_otherwise_complete_accuracy():
    row = result(accuracy="passed", correctness="failed")
    row["actual"] = {"crafts": 1, "checked_crafts": 1, "checked_state_rows": 42}
    summary = validation.classify([row], expected_count=1)
    assert summary["status"] == "failed"
    assert not summary["profile_complete"] and not summary["accuracy_certified"]


def test_certification_requires_named_reference_and_unique_executed_cases():
    row = result(accuracy="passed")
    del row["checks"]["accuracy"]["oracle"]
    assert not validation.classify([row], expected_count=1)["accuracy_certified"]
    assert validation.classify([result(), result()], expected_count=2)["status"] == "failed"
    assert not validation.classify([], expected_count=0)["profile_complete"]
    partial = result(accuracy="passed")
    partial["actual"] = {"crafts": 100, "checked_crafts": 4, "checked_state_rows": 20}
    assert not validation.classify([partial], expected_count=1)["accuracy_certified"]


def test_profiles_expand_real_joint_scale_and_preserve_soak_duration():
    standard, cases = validation.load_profile(validation.PROFILE, "Standard")
    _, nightly = validation.load_profile(validation.PROFILE, "Nightly")
    assert standard["budget_minutes"] == 30
    assert {c["id"] for c in cases} < {c["id"] for c in nightly}
    assert any(c.get("crafts") == 1024 and c.get("sources") == 32 for c in nightly)
    assert next(c for c in nightly if c["kind"] == "service_soak")["duration_s"] == 7200
    assert {c["rate_hz"] for c in cases if c["kind"] == "service_open_loop"} == {2, 10, 30}


@pytest.mark.parametrize("mutation", [
    lambda c: c.update(id="../escape"), lambda c: c.update(horizon_s=float("nan")),
    lambda c: c.update(crafts=True), lambda c: c.update(kind="pretend-success"),
])
def test_invalid_profile_is_rejected_before_launch(tmp_path, mutation):
    value = json.loads(validation.PROFILE.read_text())
    mutation(value["profiles"]["Standard"]["cases"][0])
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        validation.load_profile(path, "Standard")


def test_partial_evidence_roundtrip_keeps_nonpass_state(tmp_path):
    path = tmp_path / "result.json"
    row = validation.not_run({"id": "large", "kind": "capacity", "crafts": 1024}, "deadline")
    validation.write_json(path, row)
    assert json.loads(path.read_text())["execution_status"] == "not_run"
    assert not path.with_suffix(".json.part").exists()


def test_parent_deadline_keeps_progress_and_does_not_kill_unowned_process(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    sentinel = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    script = ("import pathlib,time; "
              f"pathlib.Path({str(tmp_path / 'case' / 'progress.jsonl')!r}).write_text(" 
              "'{\"coverage_end_s\": 17.25}\\n'); time.sleep(30)")
    def launch(*args, **kwargs):
        return real_popen([sys.executable, "-c", script], **kwargs)
    monkeypatch.setattr(validation.subprocess, "Popen", launch)
    try:
        row = validation.execute_case({"id": "case", "kind": "capacity", "timeout_s": .5},
                                      tmp_path, tmp_path / "case", time.monotonic()+2, 1024)
        assert row["execution_status"] == "timeout"
        assert row["partial_progress"]["coverage_end_s"] == 17.25
        assert sentinel.poll() is None
        assert not validation.classify([row], expected_count=1)["profile_complete"]
    finally:
        validation.stop_owned_group(sentinel)


def test_managed_parser_exposes_profiles_without_weakening_default_gate():
    from tools.build.dev import _parser
    args = _parser().parse_args(["test", "--full", "--orbital-validation", "Nightly",
                                 "--validation-budget-minutes", "240"])
    assert args.full and not args.quick and args.orbital_validation == "Nightly"
    assert args.validation_budget_minutes == 240
    base = _parser().parse_args(["test", "--full"])
    assert base.full and base.orbital_validation is None
