"""P3 alternating immutable-build measurements; run through managed WSL.

P0 workloads and budgets remain read-only. Different old/new step sequences are
compared by absolute accuracy, while same-build structural tests require exact
identity. Diagnostic attribution and uninstrumented warm timings stay separate.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]


def measure(config):
    captured = []
    original = p1.physical_digest
    def capture(value):
        if not captured:
            captured.append({key: value[key] for key in ("times_s", "tracks_m", "velocities_m_s", "crafts", "final_states")})
        return original(value)
    p1.physical_digest = capture
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        p1.measure(config)
    row = json.loads(output.getvalue())
    row["comparison_states"] = captured[0] if captured else None
    print(json.dumps(row, allow_nan=False))


def accuracy(before, after):
    import numpy as np
    if before["times_s"] != after["times_s"] or before["crafts"] != after["crafts"]:
        raise AssertionError("Output grid, fuel, or revision semantics changed")
    errors = {}
    for field, bound in (("tracks_m", .1), ("velocities_m_s", 1e-4), ("final_states", None)):
        if before[field].keys() != after[field].keys():
            raise AssertionError("Output entities changed")
        if field == "final_states":
            for body in before[field]:
                for i, limit in ((0, .1), (1, 1e-4)):
                    assert np.linalg.norm(np.asarray(before[field][body][i])-after[field][body][i]) < limit
            continue
        delta = np.concatenate([np.linalg.norm(np.asarray(before[field][body])-after[field][body], axis=1) for body in before[field]])
        errors[field] = {"max": float(delta.max()), "p95": float(np.quantile(delta, .95)), "budget": bound}
        assert delta.max() < bound, errors
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-installation", type=Path, required=True)
    parser.add_argument("--candidate-installation", type=Path, required=True)
    parser.add_argument("--baseline-report", type=Path, required=True)
    parser.add_argument("--baseline-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--case", action="append")
    parser.add_argument("--acceptance", choices=("P3", "P6", "convergence"), default="P3",
                        help="P6 checks all frozen slow targets; convergence requires unchanged physics and <=10%% regression")
    parser.add_argument("--service", action="store_true", help="Also measure actual worker IPC with the P2 harness")
    args = parser.parse_args()
    if args.repeats < 20 or args.output.exists() or not args.output.resolve().is_relative_to((ROOT/"temp/reports").resolve()):
        parser.error("Use 20+ repetitions and a new managed temp/reports report")
    if p1.digest(args.baseline_report) != args.baseline_sha256:
        parser.error("Frozen baseline report hash mismatch")
    frozen = json.loads(args.baseline_report.read_text())
    if frozen["profile_sha256"] != p1.digest(p1.PROFILE):
        parser.error("P0 workload profile changed")
    identities = {"baseline": p1.verify_installation(args.baseline_installation),
                  "candidate": p1.verify_installation(args.candidate_installation)}
    if identities["baseline"] != frozen["installation"]:
        parser.error("Comparison baseline is not the verified pre-change installation")
    profile = json.loads(p1.PROFILE.read_text())
    specs = [spec for spec in profile["cases"] if not args.case or spec["id"] in args.case]
    if not specs or args.case and set(args.case)-{spec["id"] for spec in specs}:
        parser.error("Unknown workload")
    report = {"schema": "cde2.orbital-p3.v1" if args.acceptance == "P3" else "cde2.orbital-p6.v1",
              "acceptance": args.acceptance, "installations": identities,
              "baseline_report_sha256": args.baseline_sha256, "profile_sha256": p1.digest(p1.PROFILE),
              "script_sha256": p1.digest(__file__),
              "code_sha256": {name: p1.digest(Path(__file__).with_name(name)) for name in
                              ("orbital_p0.py", "orbital_p1.py", "orbital_p2.py", "orbital_p3.py", "maneuver_preview.py")},
              "source_manifest_sha256": p1.digest(ROOT.parent/"source-manifest.json"),
              "machine": {"platform": platform.platform(), "python": platform.python_version(),
                          "affinity": sorted(os.sched_getaffinity(0)), "cpu_count": os.cpu_count()},
              "scope": "Two order-reversed rounds, independent processes, 20+ warm repetitions, cold separate.",
              "subset": bool(args.case), "runs": [], "accuracy": [], "comparisons": [], "service": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        args.output.write_text(json.dumps(report, indent=2)+"\n")
    for round_index in range(2):
        for index, spec in enumerate(specs):
            states = {}
            order = ("baseline", "candidate") if (round_index+index)%2 == 0 else ("candidate", "baseline")
            for version in order:
                config = {"installation": identities[version]["path"], "spec": spec, "repeats": args.repeats,
                          "sampling_errors": round_index == index == 0}
                child = subprocess.run([sys.executable, __file__, "--measure"], input=json.dumps(config),
                                       text=True, capture_output=True, timeout=profile["case_deadline_s"], check=True)
                row = json.loads(child.stdout)
                states[version] = row.pop("comparison_states")
                report["runs"].append({"round": round_index, "version": version, **row})
                save()
                print(json.dumps({"round": round_index, "version": version, "case": spec["id"],
                                  "warm": row.get("warm"), "status": row["status"]}), flush=True)
                if row["status"] != "ok" or row["budget_passed"] is False:
                    raise RuntimeError(row)
            report["accuracy"].append({"round": round_index, "case": spec["id"], **accuracy(states["baseline"], states["candidate"])})
    from maneuver_preview import distribution
    limits = profile["performance"]
    for spec in specs:
        name = spec["id"]
        rows = [row for row in report["runs"] if row["spec"]["id"] == name]
        stats = {version: distribution([run["complete_ms"] for row in rows if row["version"] == version for run in row["runs"]]) for version in identities}
        before, after = stats["baseline"], stats["candidate"]
        base = next(row for row in frozen["cases"] if row["spec"]["id"] == name)
        median = after["median_ms"]/before["median_ms"]
        p95 = after["p95_ms"]/before["p95_ms"]
        passed = after["p95_ms"] <= base["frozen_p95_ceiling_ms"]
        if args.acceptance == "convergence":
            passed &= median <= limits["light_ratio_max"] and p95 <= limits["light_ratio_max"]
            # Cleanup must preserve every physical bit, including nodes and fuel.
            passed &= len({digest for row in rows for digest in row["physical_sha256"]}) == 1
        elif name in limits["slow_cases"]:
            passed &= after["median_ms"] <= base["warm"]["median_ms"]
        targets = limits["slow_cases"] if args.acceptance == "P6" else ["earth-8192"] if args.acceptance == "P3" else []
        if name in targets:
            passed &= median <= limits["median_ratio_max"] and p95 <= limits["p95_ratio_max"]
        if name in limits["light_cases"]:
            passed &= median <= limits["light_ratio_max"] and p95 <= limits["light_ratio_max"]
        report["comparisons"].append({"case": name, **stats, "median_ratio": median, "p95_ratio": p95,
            "frozen_p95_ceiling_ms": base["frozen_p95_ceiling_ms"], "passed": bool(passed),
            "noise_after_two_rounds": any(value["p95_ms"]/value["median_ms"] > 1.25 for value in stats.values())})
    if args.service:
        for round_index in range(2):
            for sources, samples in ((0, 256), (7, 1024), (7, 8192)):
                for version in (("baseline", "candidate") if round_index == 0 else ("candidate", "baseline")):
                    config = {"installation": identities[version]["path"], "sources": sources, "samples": samples, "repeats": args.repeats}
                    child = subprocess.run([sys.executable, str(Path(__file__).with_name("orbital_p2.py")), "--measure", json.dumps(config)],
                                           capture_output=True, text=True, timeout=1800, check=True)
                    report["service"].append({"round": round_index, "version": version, "sources": sources,
                                              "samples": samples, "rows": json.loads(child.stdout)})
                    save()
                    print(json.dumps({"service": samples, "sources": sources, "version": version, "round": round_index}), flush=True)
    report["passed"] = all(row["passed"] for row in report["comparisons"])
    save()
    print(json.dumps({"comparisons": report["comparisons"], "passed": report["passed"], "report_sha256": p1.digest(args.output)}))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]:
        measure(json.load(sys.stdin))
    else:
        main()
