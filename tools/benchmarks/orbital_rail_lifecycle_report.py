"""Evaluate a completed paired run against its separately frozen registration.

Offline only: never changes the samples, installation, Rail, or frozen caps.
Priming requests remain in correctness checks but not performance guardrails.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
from pathlib import Path
import statistics

VERSIONS = ("baseline", "candidate")
PRIMES = {"hit_prime", "large_prime"}


def stats(values):
    ordered = sorted(values)
    return {"n": len(values), "p50": statistics.median(ordered),
            "p95": ordered[math.ceil(.95*len(ordered))-1], "max": ordered[-1]}


def request_identity(request):
    return {k: v for k, v in request.items() if k not in {"request_id", "stream_instance_id"}}


def analyze(report_path, registration_path):
    import numpy as np
    report = json.loads(report_path.read_text())
    frozen = json.loads(registration_path.read_text())
    assert not report["diagnostic"]
    assert report["blocks"] == frozen["blocks"]
    assert report["repeats"] == frozen["warm_repeats"]
    assert report["recovery_repeats"] == frozen["recovery_repeats"]
    assert report["large_repeats"] == frozen["large_repeats"]
    assert report["rail_sha256"] == frozen["rail_sha256"]
    assert frozen["baseline_runtime"] in report["installations"]["baseline"]["path"]
    runs = {(r["block"], r["version"]): r for r in report["runs"]}
    assert len(runs) == 2*frozen["blocks"]
    assert len({json.dumps(r["result"]["browser"], sort_keys=True) for r in runs.values()}) == 1
    paired, path_equal, failures = 0, 0, []
    for block in range(frozen["blocks"]):
        expected_order = list(VERSIONS)[::1 if block % 2 == 0 else -1]
        assert [r["version"] for r in report["runs"] if r["block"] == block] == expected_order
        a, b = (runs[block, v] for v in VERSIONS)
        assert a["exit"] == b["exit"] == 0
        assert len(a["result"]["rows"]) == len(b["result"]["rows"])
        for x, y in zip(a["result"]["rows"], b["result"]["rows"]):
            identity = [block, x["kind"], x["index"]]
            for label, same in (
                ("scenario", (x["kind"], x["index"]) == (y["kind"], y["index"])),
                ("request", request_identity(x["raw"]["request"]) == request_identity(y["raw"]["request"])),
                ("fp64_and_physical_metadata", x["server"]["fingerprint"] == y["server"]["fingerprint"]),
            ):
                if not same:
                    failures.append({"check": label, "identity": identity})
            paired += 1
            path_equal += x["raw"]["path_sha256"] == y["raw"]["path_sha256"]

    rng = np.random.default_rng(20261016)
    selected = rng.integers(0, frozen["blocks"], (2000, frozen["blocks"]))
    kinds = list(dict.fromkeys(r["kind"] for r in runs[0, "baseline"]["result"]["rows"]))
    comparisons = []
    for kind in kinds:
        grouped = {v: [[r for r in runs[b, v]["result"]["rows"] if r["kind"] == kind]
                       for b in range(frozen["blocks"])] for v in VERSIONS}
        metrics = {}
        for metric in ("first_frame", "full_frame", "first_geometry", "full_geometry", "server_complete"):
            values = {v: [[r["metrics_ms"][metric] for r in block] for block in grouped[v]] for v in VERSIONS}
            totals = {v: stats([x for block in values[v] for x in block]) for v in VERSIONS}
            ratios = {q: totals["candidate"][q]/totals["baseline"][q] for q in ("p50", "p95", "max")}
            intervals = {}
            if metric in {"first_frame", "full_frame"}:
                draws = {q: [] for q in ("p50", "p95")}
                for indices in selected:
                    draw = {v: stats([x for i in indices for x in values[v][i]]) for v in VERSIONS}
                    for q in draws:
                        draws[q].append(draw["candidate"][q]/draw["baseline"][q])
                intervals = {q: np.quantile(draws[q], [.025, .975]).tolist() for q in draws}
            metrics[metric] = {"ms": totals, "ratios": ratios, "ratio_block_bootstrap_95": intervals,
                               "blocks": {v: [stats(block) for block in values[v]] for v in VERSIONS}}
            if kind not in PRIMES and metric in {"first_frame", "full_frame"}:
                primary = kind == frozen["primary"] and metric == "full_frame"
                limits = {"p50": frozen["main_p50_ratio_max"] if primary else frozen["other_p50_p95_ratio_max"],
                          "p95": frozen["main_p95_ratio_max"] if primary else frozen["other_p50_p95_ratio_max"]}
                cap = frozen["baseline_freeze"][kind][metric]["absolute_p95_cap"]
                for q, limit in limits.items():
                    if ratios[q] > limit:
                        failures.append({"check": "relative_guard", "kind": kind, "metric": metric,
                                         "quantile": q, "ratio": ratios[q], "limit": limit})
                if totals["candidate"]["p95"] > cap:
                    failures.append({"check": "frozen_absolute_guard", "kind": kind, "metric": metric,
                                     "value_ms": totals["candidate"]["p95"], "limit_ms": cap})
        layers = {}
        for metric in ("restoration", "integration", "total", "queue"):
            layers[metric] = {v: stats([r["server"]["timings_ms"][metric]
                                        for block in grouped[v] for r in block]) for v in VERSIONS}
        comparisons.append({"kind": kind, "priming_only": kind in PRIMES, "metrics": metrics,
                            "worker_intervals_ms_not_additive": layers})

    run_checks, cold = [], {v: [] for v in VERSIONS}
    for (block, version), run in runs.items():
        result = run["result"]
        evidence_dir = Path(run.get("evidence_dir", report_path.parent/f"{block:02d}-{version}"))
        service = json.loads((evidence_dir/"service.json").read_text())
        assert result["cleanup"]["code"] == 0 and not result["errors"] and not result["service_stderr"]
        assert result["trace"]["connections"] == 1
        assert all(x.get("exited") for x in service["events"][-1]["resource"])
        samples = result["rows"]
        for row in samples:
            server, raw = row["server"], row["raw"]
            assert server["complete"] and raw["display"]["complete"] and not raw["display"]["stale"]
            assert raw["display"]["revision"] == raw["request"]["edit_revision"]
            assert raw["display"]["displayed_revision"] == raw["request"]["edit_revision"]
            if row["kind"] in {"hot_reintegrate", "large_reintegrate", "crash_recovery"}:
                assert not server["trajectory_cache_hit"] and server["timings_ms"]["integration"] > 0
            if row["kind"] in {"trajectory_hit", "large_hit"}:
                assert server["trajectory_cache_hit"] and server["timings_ms"]["integration"] == 0
        recovery_pids = [r["server"]["worker"]["pid"] for r in samples if r["kind"] == "crash_recovery"]
        assert len(set(recovery_pids)) == len(recovery_pids)
        resources = [r["server"]["resource"] for r in samples]
        for event in service["events"]:
            resources.extend(event.get("resource", []))
        peaks = {key: max((r.get(key, 0) for r in resources), default=0)
                 for key in ("Rss_kib", "Pss_kib", "VmHWM_kib", "fds")}
        for key in ("Rss_kib", "Pss_kib", "VmHWM_kib"):
            assert peaks[key] <= frozen["worker_rss_pss_limit_mib"]*1024
        assert peaks["fds"] <= frozen["worker_fd_limit"]
        parent = next(e["service_resource"] for e in service["events"] if e["kind"] == "drain")
        assert parent["Rss_kib"] <= frozen["service_rss_limit_mib"]*1024
        copies = [p for p in service["cache_files"] if Path(p["path"]).name == "rail.trk"]
        assert len(copies) == (1 if version == "candidate" else 0)
        assert not any(p["path"].endswith(".part") for p in service["cache_files"])
        assert all(p["mode"] == "0o444" and p["bytes"] == 353212532 for p in copies)
        initial_id, initial = next((k, r) for k, r in service["rows"].items()
                                  if r["request"]["command"] == "maneuver.reference" and r.get("worker_timings_ms"))
        initial_browser = next(r for r in result["trace"]["rows"] if r["request"]["request_id"] == initial_id)
        cold[version].append({"block": block, "service_complete_ms": initial["final_broadcast_ms"],
                              "worker_ms": initial["worker_timings_ms"],
                              "browser_terminal_receipt_ms": initial_browser["terminal"]-initial_browser["sent"]})
        # Complete packets during editing can already be superseded. Report
        # that denominator separately from the captured latest visible results.
        completed = latest = 0
        for row in result["trace"]["rows"]:
            if row["request"]["command"] != "maneuver.preview":
                continue
            finals = [m for m in row["main"] if m.get("kind") == "final" and m["ok"]]
            if not finals:
                continue
            completed += 1
            at = finals[-1]["end"]
            revisions = [e["revision"] for e in result["trace"]["edits"] if e["at"] <= at]
            revisions += [c["packet"]["edit_revision"] for c in result["trace"]["commands"]
                          if c["at"] <= at and "edit_revision" in c["packet"]]
            latest += row["request"]["edit_revision"] == max(revisions, default=0)
        cancels = [e for e in service["events"] if e["kind"] == "command"
                   and e["request"]["command"] == "maneuver.cancel_preview"]
        codes = collections.Counter(e.get("code") for e in service["events"] if e["kind"] == "terminal" and not e["ok"])
        run_checks.append({"block": block, "version": version, "samples": len(samples),
                           "worker_max_observed": peaks, "service_drain": parent,
                           "workers_closed": len(service["events"][-1]["resource"]),
                           "cache_files": service["cache_files"], "latest_visible_captures": len(samples),
                           "completed_previews": completed, "latest_at_receipt": latest,
                           "latest_final_ratio": latest/completed, "terminal_error_codes": dict(codes),
                           "cancel_commands": len(cancels),
                           "cancel_active_job": sum(e["request"].get("prediction_request_id") == e["pending"] for e in cancels),
                           "cancel_delivery": sum(e["request"].get("prediction_request_id") == e["delivery"] for e in cancels)})
    return {"schema": "cde2.rail-lifecycle-analysis.v1", "report": str(report_path),
            "registration": str(registration_path), "registration_sha256": hashlib.sha256(registration_path.read_bytes()).hexdigest(),
            "paired_requests": paired, "equal_projected_paths": path_equal, "failures": failures,
            "frozen_gate_passed": not failures, "comparisons": comparisons, "run_checks": run_checks,
            "first_reference_including_cache_miss": cold,
            "limits": ["Rendering opportunity at rAF, not physical GPU display completion",
                       "Fixed snapshot, headless Chromium, no live streamer/Jolt forwarding",
                       "Layer intervals overlap and must not be summed",
                       "First reference browser endpoint is packet receipt, not visible geometry",
                       "Resource boundary samples and VmHWM are not a long-duration leak certificate"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--registration", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    summary = analyze(args.report, args.registration)
    with args.output.open("x") as stream:
        json.dump(summary, stream, indent=2, allow_nan=False)
    print(json.dumps({k: summary[k] for k in ("paired_requests", "equal_projected_paths", "frozen_gate_passed", "failures")}, indent=2))
