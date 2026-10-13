"""Versioned, budgeted validation. Public entry: cde2.ps1 test -OrbitalValidation.

Every case runs in its own owned Linux process group against a verified immutable
installation. Execution, correctness, accuracy and completeness are separate.
Internal --case is a diagnostic subset and never certifies the selected profile.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import time
import traceback
import uuid

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(__file__).with_suffix(".json")
PHYSICS = {"kepler", "ballistic", "thrust", "impulse", "moving_rail", "capacity", "equivalence"}
LOAD = {"service_open_loop", "service_soak", "browser_open_loop", "live_runtime"}
EXTERNAL = {"ephemeris"}
STATUSES = {"passed", "failed", "measured", "not_evaluated", "inconclusive"}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    part.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    part.replace(path)


def load_profile(path: Path, name: str) -> tuple[dict, list[dict]]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "cde2.orbital-validation-profile.v1":
        raise ValueError("unsupported orbital validation profile schema")
    profiles = manifest["profiles"]
    selected = profiles[name]
    cases: list[dict] = []
    seen_profiles: set[str] = set()

    def expand(profile_name: str) -> None:
        if profile_name in seen_profiles:
            raise ValueError("cyclic or duplicate profile inheritance")
        seen_profiles.add(profile_name)
        value = profiles[profile_name]
        if value.get("extends"):
            expand(value["extends"])
        for case in value.get("cases", []):
            cases.append({**manifest.get("defaults", {}), **case})
        for scan in value.get("scans", []):
            for item in scan["values"]:
                case = {**manifest.get("defaults", {}), **scan["base"], scan["axis"]: item}
                case["id"] = f"{scan['id']}-{item}"
                case["scale_axis"] = scan["axis"]
                cases.append(case)

    expand(name)
    ids: set[str] = set()
    for case in cases:
        case_id = case.get("id", "")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,95}", case_id) or case_id in ids:
            raise ValueError(f"invalid/duplicate case id: {case_id!r}")
        ids.add(case_id)
        if case.get("kind") not in PHYSICS | LOAD | EXTERNAL:
            raise ValueError(f"unknown case kind: {case.get('kind')}")
        for key in ("horizon_s", "periods", "duration_s", "timeout_s", "rate_hz", "window_s"):
            if key in case and (not isinstance(case[key], (int, float)) or isinstance(case[key], bool)
                                or not math.isfinite(case[key]) or case[key] <= 0):
                raise ValueError(f"{case_id}: {key} must be finite and positive")
        for key in ("crafts", "sources", "samples"):
            minimum = 0 if key == "sources" else 2 if key == "samples" else 1
            if key in case and (not isinstance(case[key], int) or isinstance(case[key], bool) or case[key] < minimum):
                raise ValueError(f"{case_id}: {key} must be an integer >= {minimum}")
    if not cases:
        raise ValueError("a validation profile must contain cases")
    return selected, cases


def classify(cases: list[dict], *, expected_count: int, subset: bool = False) -> dict:
    executions = Counter(case.get("execution_status", "not_run") for case in cases)
    accuracy = Counter(case.get("checks", {}).get("accuracy", {}).get("status", "not_evaluated") for case in cases)
    failures = []
    uncertain = []
    ids = [case.get("id") for case in cases]
    if len(set(ids)) != len(ids):
        failures.append("duplicate_case_ids")
    for case in cases:
        for name, check in case.get("checks", {}).items():
            if check.get("status") == "failed":
                failures.append(f"{case['id']}:{name}")
            if check.get("status") == "inconclusive":
                uncertain.append(f"{case['id']}:{name}")
            if check.get("status") not in STATUSES:
                uncertain.append(f"{case['id']}:{name}:invalid_status")
            if name == "accuracy" and check.get("status") == "passed" and not check.get("oracle"):
                uncertain.append(f"{case['id']}:accuracy:missing_oracle")
    completed = (expected_count > 0 and len(cases) == expected_count
                 and executions.get("completed", 0) == expected_count and not subset and not uncertain and not failures)
    failed = bool(failures or executions.get("failed", 0))
    coverage_complete = all(
        case.get("actual", {}).get("checked_crafts") == case.get("actual", {}).get("crafts")
        and bool(case.get("actual", {}).get("checked_state_rows", 0))
        for case in cases)
    return {"status": "failed" if failed else "completed" if completed else "incomplete",
            "profile_complete": completed, "execution_counts": dict(executions),
            "accuracy_counts": dict(accuracy), "failed_checks": failures,
            "inconclusive_checks": uncertain,
            "accuracy_certified": bool(cases) and completed and coverage_complete and accuracy.get("passed", 0) == len(cases),
            "note": "A completed evaluation is not an accuracy or performance adoption certificate."}


def default_memory_limit_mib() -> int:
    try:
        value = next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                     if line.startswith("MemAvailable:"))
        return max(512, min(8192, int(value) // 2048))
    except (OSError, StopIteration, ValueError):
        return 4096


def group_rss_kib(pgid: int) -> int:
    total = 0
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            stat = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            if int(stat[2]) == pgid:
                total += int(stat[21]) * os.sysconf("SC_PAGE_SIZE") // 1024
        except (OSError, ValueError, IndexError):
            continue
    return total


def stop_owned_group(process: subprocess.Popen) -> None:
    # start_new_session below is the ownership evidence; never select by port/name.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)


def not_run(spec: dict, reason: str) -> dict:
    return {"id": spec["id"], "category": spec.get("category", "capacity" if spec["kind"] == "capacity" else "accuracy"),
            "requested": spec, "actual": {}, "execution_status": "not_run", "reason": reason,
            "checks": {"accuracy": {"status": "not_evaluated"}, "correctness": {"status": "not_evaluated"}},
            "metrics": {}, "artifacts": []}


def execute_case(spec: dict, installation: Path, directory: Path, deadline: float, memory_mib: int) -> dict:
    directory.mkdir(parents=True, exist_ok=False)
    request = {**spec, "installation": str(installation)}
    write_json(directory / "request.json", request)
    case_deadline = min(deadline, time.monotonic() + float(spec.get("timeout_s", 300)))
    command = [sys.executable, str(Path(__file__).resolve()), "--worker", str(directory / "request.json"),
               "--worker-deadline", repr(case_deadline)]
    start = time.monotonic()
    reason = None
    peak = 0
    with (directory / "worker.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while process.poll() is None:
                peak = max(peak, group_rss_kib(process.pid))
                if time.monotonic() >= case_deadline:
                    reason = "case_or_profile_deadline"
                    break
                if peak > memory_mib * 1024:
                    reason = "owned_process_group_memory_limit"
                    break
                time.sleep(.1)
        except BaseException:
            stop_owned_group(process)
            raise
        finally:
            stop_owned_group(process)
    result_path = directory / "result.json"
    if result_path.is_file():
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if not isinstance(result, dict) or result.get("id") != spec["id"] or not isinstance(result.get("checks"), dict):
                raise ValueError("worker result identity or structure is invalid")
        except (OSError, ValueError) as exc:
            malformed = directory / "malformed-result.json"
            result_path.replace(malformed)
            result = not_run(spec, f"invalid_worker_result: {exc}")
            result["execution_status"] = "failed"
    else:
        result = not_run(spec, reason or "worker_did_not_write_result")
        result["execution_status"] = "timeout" if reason else "failed"
    if reason:
        result.update(execution_status="resource_limit" if reason == "owned_process_group_memory_limit" else "timeout", reason=reason)
    elif process.returncode != 0 and result.get("execution_status") == "completed":
        result.update(execution_status="failed", worker_returncode=process.returncode)
    if result.get("execution_status") != "completed":
        phases = {}
        for progress in sorted(directory.rglob("progress.jsonl")):
            last = None
            with progress.open(encoding="utf-8") as records:
                for line in records:
                    try:
                        last = json.loads(line)
                    except json.JSONDecodeError:
                        continue
            phases[str(progress.relative_to(directory))] = last
        result["partial_progress_by_phase"] = phases
        result["partial_progress"] = phases.get("progress.jsonl")
    result.update(requested=spec, artifact_dir=str(directory), wall_s=time.monotonic() - start,
                  owned_group_peak_rss_kib=peak)
    result.setdefault("checks", {}).setdefault("accuracy", {"status": "not_evaluated"})
    if result["checks"]["accuracy"].get("status") not in STATUSES:
        result["checks"]["accuracy"] = {"status": "inconclusive", "reason": "invalid_worker_accuracy_status"}
    result["evidence"] = [{"path": str(p.relative_to(directory)), "bytes": p.stat().st_size, "sha256": digest(p)}
                          for p in sorted(directory.rglob("*")) if p.is_file() and p.name != "result.json"]
    write_json(result_path, result)
    return result


def worker(request_path: Path, deadline: float) -> int:
    spec = json.loads(request_path.read_text(encoding="utf-8"))
    installation = Path(spec["installation"])
    sys.path.insert(0, str(installation / "python"))
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    os.environ["CDE2_FLIGHT_CORE"] = str(installation / "python/cde2/maneuvers/libcde2_flight_core.so")
    os.environ["CDE2_JOLT_CONSUMER"] = str(installation / "bin/JoltConsumer")
    os.environ["CDE2_JOLT_EXECUTABLE"] = str(installation / "bin/JoltConsumer")
    try:
        if spec["kind"] in PHYSICS:
            from orbital_validation_physics import run_case
        elif spec["kind"] in EXTERNAL:
            from orbital_validation_ephemeris import run_case
        else:
            from orbital_validation_load import run_case
        result = run_case(spec, request_path.parent, deadline)
        result["loaded_runtime"] = {}
        for name in ("cde2", "rebound"):
            module = sys.modules.get(name)
            if module is not None:
                result["loaded_runtime"][name] = getattr(module, "__file__", None)
                module_path = getattr(module, "__file__", None)
                if module_path and not Path(module_path).resolve().is_relative_to((installation / "python").resolve()):
                    raise RuntimeError(f"{name} loaded outside the verified immutable installation: {module_path}")
    except Exception as exc:
        result = not_run(spec, f"{type(exc).__name__}: {exc}")
        result["execution_status"] = "failed"
        traceback.print_exc()
    write_json(request_path.parent / "result.json", result)
    return 0 if result["execution_status"] == "completed" else 1


def run(installation: Path, profile: str, *, budget_minutes: float | None = None,
        output: Path | None = None, profile_path: Path = PROFILE, case_ids: list[str] | None = None,
        memory_mib: int | None = None, output_root: Path | None = None,
        data_root: Path | None = None, ephemeris_root: Path | None = None,
        operator_config_path: Path | None = None) -> tuple[dict, Path]:
    import orbital_p1
    from orbital_validation_report import render_report
    identity = orbital_p1.verify_installation(installation)
    selected, cases = load_profile(profile_path, profile)
    budget = float(budget_minutes if budget_minutes is not None else selected["budget_minutes"])
    if not math.isfinite(budget) or not 0 < budget <= 480:
        raise ValueError("validation budget must be finite and in (0,480] minutes")
    if memory_mib is not None and (type(memory_mib) is not int or memory_mib <= 0):
        raise ValueError("memory limit must be a positive integer number of MiB")
    total_expected = len(cases)
    if case_ids:
        unknown = set(case_ids) - {case["id"] for case in cases}
        if unknown:
            raise ValueError(f"unknown case ids: {sorted(unknown)}")
        cases = [case for case in cases if case["id"] in case_ids]
    if output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = (output_root or ROOT / "temp") / "reports" / f"orbital-validation-{profile.lower()}-{stamp}-{uuid.uuid4().hex[:8]}"
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    deadline = start + budget * 60
    memory_limit = memory_mib or default_memory_limit_mib()
    dependency_versions = {}
    for name in ("numpy", "mpmath", "heyoka", "cloudpickle", "certifi"):
        try:
            dependency_versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            dependency_versions[name] = None
    report = {"schema": "cde2.orbital-validation.v1", "profile": profile, "subset": bool(case_ids),
              "created_utc": datetime.now(timezone.utc).isoformat(), "installation": identity,
              "profile_sha256": digest(profile_path), "profile_manifest": json.loads(profile_path.read_text()),
              "profile_origin": "frozen" if digest(profile_path) == digest(PROFILE) else "custom",
              "code_sha256": {p.name: digest(p) for p in sorted(Path(__file__).parent.glob("orbital_validation*")) if p.is_file()},
              "environment": {"platform": platform.platform(), "python": sys.version, "dependencies": dependency_versions},
              "budget_minutes": budget, "memory_limit_mib": memory_limit,
              "expected_cases": total_expected, "cases": [], "limits": [
                  "Finite probes do not certify continuous-interval error bounds.",
                  "New long cases measure error; no unstated accuracy budget is inferred.",
                  "Single-installation capacity data is not an optimization speedup."]}

    def checkpoint() -> None:
        report["wall_s"] = time.monotonic() - start
        report.update(classify(report["cases"], expected_count=total_expected, subset=bool(case_ids)))
        write_json(output / "report.json", report)
        render_report(report, output / "report.html")

    checkpoint()
    # Reserve the explicitly configured soak duration instead of allowing the
    # capacity sweep to silently consume all of the endurance budget.
    soak = [case for case in cases if case["kind"] == "service_soak"]
    try:
        for spec in cases:
            spec = dict(spec)
            if data_root:
                spec["data_root"] = str(data_root)
            if ephemeris_root:
                spec["ephemeris_root"] = str(ephemeris_root)
            if operator_config_path:
                spec["operator_config_path"] = str(operator_config_path)
            remaining_soak = sum(float(c["duration_s"]) + float(c.get("drain_timeout_s", 30)) + 5
                                 for c in soak if c["id"] not in {r["id"] for r in report["cases"]})
            limit = deadline if spec["kind"] == "service_soak" else deadline - remaining_soak
            if time.monotonic() >= limit:
                result = not_run(spec, "profile_budget_reserved_for_soak" if remaining_soak else "profile_deadline")
            else:
                print(json.dumps({"case": spec["id"], "state": "running", "remaining_s": round(limit-time.monotonic(), 2)}), flush=True)
                result = execute_case(spec, installation, output / spec["id"], limit, memory_limit)
            report["cases"].append(result)
            checkpoint()
            print(json.dumps({"case": spec["id"], "execution": result["execution_status"], "checks": result["checks"]}), flush=True)
    except KeyboardInterrupt:
        completed_ids = {case["id"] for case in report["cases"]}
        report["cases"].extend(not_run(case, "interrupted") for case in cases if case["id"] not in completed_ids)
        checkpoint()
        raise
    checkpoint()
    print(f"[orbital-validation] report: {output / 'report.html'}", flush=True)
    print(f"[orbital-validation] status: {report['status']}; accuracy_certified={report['accuracy_certified']}", flush=True)
    return report, output


def host_path(value: str) -> Path:
    """Generated evidence/external inputs may use the public Windows root overrides."""
    if re.match(r"^[a-zA-Z]:[\\/]", value):
        value = subprocess.check_output(["wslpath", "-a", "-u", value.replace("\\", "/")], text=True).strip()
    return Path(value).expanduser().resolve()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", type=Path)
    parser.add_argument("--profile", choices=("Standard", "Nightly"), default="Standard")
    parser.add_argument("--budget-minutes", type=float)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--profile-file", type=Path, default=PROFILE)
    parser.add_argument("--case", action="append", dest="case_ids")
    parser.add_argument("--memory-limit-mib", type=int)
    parser.add_argument("--output-root", type=host_path)
    parser.add_argument("--data-root", type=host_path)
    parser.add_argument("--ephemeris-root", type=host_path)
    parser.add_argument("--operator-config-path", type=host_path)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-deadline", type=float, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        return worker(args.worker, args.worker_deadline)
    if not args.installation:
        parser.error("--installation is required")
    report, _ = run(args.installation, args.profile, budget_minutes=args.budget_minutes, output=args.output,
                    profile_path=args.profile_file, case_ids=args.case_ids, memory_mib=args.memory_limit_mib,
                    output_root=args.output_root, data_root=args.data_root, ephemeris_root=args.ephemeris_root,
                    operator_config_path=args.operator_config_path)
    return 0 if report["status"] == "completed" else 1 if report["status"] == "failed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
