"""H1 paired immutable-installation replay; managed WSL exec only.

Numeric calculate, worker service and browser fixtures have separate boundaries.
This harness does not submit/commit a maneuver or adopt a rail.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]
CASES = [
    {"id": "earth-interactive", "rail": 0, "interactive": True},
    {"id": "rail32-interactive", "rail": 32, "interactive": True},
    {"id": "earth-8192", "rail": 0, "interactive": False},
    {"id": "rail7-8192", "rail": 7, "interactive": False},
    {"id": "earth-miss", "rail": 0, "interactive": True, "miss": True},
    {"id": "rail32-miss", "rail": 32, "interactive": True, "miss": True},
    {"id": "service-earth", "rail": 0, "interactive": True, "service": True},
    {"id": "service-rail7-8192", "rail": 7, "interactive": False, "service": True},
]


def measure(config):
    installation = Path(config["installation"])
    sys.path.insert(0, str(installation/"python"))
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    os.environ["CDE2_FLIGHT_CORE"] = str(installation/"python/cde2/maneuvers/libcde2_flight_core.so")
    import numpy as np
    from cde2.maneuvers.preview import calculate, PredictionCache, FrozenSnapshot
    from cde2.maneuvers.service import ManeuverService
    from cde2.maneuvers import native
    import maneuver_preview as m
    spec = config["spec"]
    with tempfile.TemporaryDirectory(prefix="h1-", dir=ROOT/"temp/reports") as directory:
        flight, source, table = m.scene(Path(directory), spec["rail"])
        frozen = FrozenSnapshot.seal(source())
        snapshot = frozen.restore()
        raw = m.plan(True)
        for segment, start in zip(raw["segments"], (60, 120, 180)):
            segment["start_s"] = start
        base = {"command": "maneuver.preview", "plan": raw, "effective_time_s": 0,
            "purpose": "interactive" if spec["interactive"] else "confirm", "horizon_s": 120 if spec["interactive"] else 3600,
            "samples": 32 if spec["interactive"] else 8192, "required_body_ids": ["ship", "earth"],
            "selected_node_id": raw["segments"][-1]["id"], "work_budget_ms": 500, "snapshot_id": frozen.identity}
        variants = [copy.deepcopy(base) for _ in range(4)]
        variants[1]["plan"]["segments"][-1]["delta_v_m_s"] += 1
        variants[3]["samples"] = 64 if spec["interactive"] else 4096
        cache = PredictionCache()
        service = ManeuverService(lambda: flight, end_time=20000, snapshot=source) if spec.get("service") else None
        runs, hashes, structural, rss = [], [], [], []
        try:
            for cycle in range(config["repeats"]+1):
                cycle_ms, first_ms, hits, step_hashes = [], [], [], []
                for index, variant in enumerate(variants):
                    request = copy.deepcopy(variant)
                    if spec.get("miss"):
                        request["plan"]["segments"][-1]["delta_v_m_s"] += (cycle*4+index)*.001
                    if service:
                        request.update(stream_instance_id=service.instance_id, body_id="ship",
                            reference_body_id="earth", view_reference_body_id="earth",
                            request_id=f"h1-{cycle}-{index}", edit_revision=cycle*4+index)
                        record = m.measure_service(service, request)
                        cycle_ms.append(record["complete_ms"])
                        first_ms.append(record["first_result_ms"])
                    else:
                        started = time.perf_counter()
                        result = calculate(snapshot, request, cache=cache, array_output=True)
                        cycle_ms.append((time.perf_counter()-started)*1000)
                        assert result["complete"]
                        hits.append(bool(result.get("trajectory_cache_hit")))
                        # Hashing is outside the timing interval, preserves all FP64 bits.
                        values = {key: result[key] for key in ("times_s", "sample_kinds", "trajectory_events", "nodes", "final_states", "crafts")}
                        digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode()+result["_trajectory"][2].tobytes()).hexdigest()
                        step_hashes.append(digest)
                runs.append({"cycle_ms": sum(cycle_ms), "steps_ms": cycle_ms, "first_ms": first_ms, "hits": hits})
                hashes.append(step_hashes)
                if cycle % 5 == 0:
                    rss.append({"cycle": cycle, "rss_kib": int(Path("/proc/self/statm").read_text().split()[1])*os.sysconf("SC_PAGE_SIZE")//1024,
                        "cache_bytes": getattr(cache, "nbytes", None),
                        "handles": native.library().cde2_fc_trajectory_handles() if hasattr(native.library(), "cde2_fc_trajectory_handles") else None})
            if not service:
                for variant in variants:
                    result = calculate(snapshot, {**variant, "_diagnostics": True}, cache=cache, array_output=True)
                    structural.append({"hit": result.get("trajectory_cache_hit", False),
                        "prefix": result["prefix_cache_hit"], "diagnostics": result["diagnostics"], "timings": result["timings_ms"]})
            output = {"cold": runs[0], "runs": runs[1:], "physical_sha256": hashes,
                "structural": structural, "rss": rss, "affinity": sorted(os.sched_getaffinity(0))}
            print(json.dumps(output), flush=True)
        finally:
            cache.close()
            if service: service.close(wait=True)
            if table: table.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-installation", type=Path, required=True)
    parser.add_argument("--candidate-installation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--frozen-report", type=Path, help="Retain first-round absolute p95 ceilings on subsequent candidates")
    parser.add_argument("--case", action="append")
    parser.add_argument("--blocks", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=25)
    args = parser.parse_args()
    if args.blocks < 8 or args.blocks % 2 or args.repeats < 25:
        parser.error("Use at least 8 balanced blocks and 25 warm replays")
    if args.output.exists() or not args.output.resolve().is_relative_to((ROOT/"temp/reports").resolve()):
        parser.error("Use a new report under managed temp/reports")
    specs = [spec for spec in CASES if not args.case or spec["id"] in args.case]
    if not specs or args.case and set(args.case)-{spec["id"] for spec in specs}:
        parser.error("Unknown replay case")
    identities = {"baseline": p1.verify_installation(args.baseline_installation), "candidate": p1.verify_installation(args.candidate_installation)}
    frozen = json.loads(args.frozen_report.read_text()) if args.frozen_report else None
    if frozen and frozen["installations"]["baseline"] != identities["baseline"]:
        parser.error("Frozen baseline installation differs")
    report = {"schema": "cde2.orbital-h1.v1", "installations": identities, "cases": specs,
        "script_sha256": p1.digest(__file__), "fixture_sha256": p1.digest(Path(__file__).with_name("maneuver_preview.py")),
        "source_manifest_sha256": p1.digest(ROOT.parent/"source-manifest.json"),
        "machine": {"platform": platform.platform(), "python": platform.python_version(),
            "cpu": Path("/proc/cpuinfo").read_text().split("model name", 1)[-1].splitlines()[0],
            "affinity": sorted(os.sched_getaffinity(0)), "threads": {key: os.environ.get(key) for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")}},
        "scope": "Four-request replay cycle; numerical calculate or actual worker service; no browser/network display claim.",
        "runs": [], "comparisons": []}
    if args.frozen_report:
        report["frozen_report_sha256"] = p1.digest(args.frozen_report)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save(): args.output.write_text(json.dumps(report, indent=2)+"\n")
    for spec in specs:
        for block in range(args.blocks):
            paired = {}
            for version in (("baseline", "candidate") if block % 2 == 0 else ("candidate", "baseline")):
                config = {"installation": identities[version]["path"], "spec": spec, "repeats": args.repeats}
                child = subprocess.run([sys.executable, __file__, "--measure"], input=json.dumps(config), text=True,
                    capture_output=True, timeout=600)
                if child.returncode:
                    report["failure"] = {"case": spec["id"], "block": block, "version": version, "stderr": child.stderr, "stdout": child.stdout}
                    save()
                    raise RuntimeError(child.stderr)
                row = json.loads(child.stdout)
                paired[version] = row
                report["runs"].append({"case": spec["id"], "block": block, "version": version, **row})
                save()
            if paired["baseline"]["physical_sha256"] != paired["candidate"]["physical_sha256"]:
                report["failure"] = {"case": spec["id"], "block": block, "error": "Physical bits differ"}
                save()
                raise AssertionError(report["failure"])
            print(json.dumps({"case": spec["id"], "block": block,
                              "physical_bits_equal": None if spec.get("service") else True}), flush=True)
    import numpy as np
    from maneuver_preview import distribution
    rng = np.random.default_rng(20261008)
    for spec in specs:
        rows = [row for row in report["runs"] if row["case"] == spec["id"]]
        blocks = {version: [[r["cycle_ms"] for r in row["runs"]] for row in rows if row["version"] == version] for version in identities}
        stats = {version: distribution(sum(values, [])) for version, values in blocks.items()}
        before, after = stats["baseline"], stats["candidate"]
        ratios = []
        for _ in range(2000):
            selected = rng.integers(0, args.blocks, args.blocks)
            ratios.append(statistics.median(sum([blocks["candidate"][i] for i in selected], []))/statistics.median(sum([blocks["baseline"][i] for i in selected], [])))
        guard = spec.get("miss") or spec.get("service")
        limits = {metric: max(1.1*before[metric], before[metric]+1.0) if guard else .8*before[metric] for metric in ("median_ms", "p95_ms")}
        frozen_before = next(row["baseline"] for row in frozen["comparisons"] if row["case"] == spec["id"]) if frozen else before
        ceiling = max(1.25*frozen_before["p95_ms"], frozen_before["p95_ms"]+20)
        passed = all(after[key] <= limit for key, limit in limits.items()) and after["p95_ms"] <= ceiling
        report["comparisons"].append({"case": spec["id"], **stats, "limits_ms": limits, "passed": passed,
            "median_ratio": after["median_ms"]/before["median_ms"], "p95_ratio": after["p95_ms"]/before["p95_ms"],
            "frozen_p95_ceiling_ms": ceiling,
            "median_ratio_block_bootstrap_95": np.quantile(ratios, [.025,.975]).tolist(),
            "blocks": {v: [distribution(b) for b in data] for v, data in blocks.items()}})
    report["passed"] = all(row["passed"] for row in report["comparisons"])
    stress = subprocess.run([sys.executable, __file__, "--stress"],
        input=json.dumps({"installation": identities["candidate"]["path"]}), text=True, capture_output=True, timeout=90)
    if stress.returncode:
        report["stress_failure"] = stress.stderr
        report["passed"] = False
    else:
        report["memory_stress"] = json.loads(stress.stdout)
        report["passed"] &= report["memory_stress"]["released"]
    save()
    print(json.dumps({"comparisons": report["comparisons"], "passed": report["passed"], "sha256": p1.digest(args.output)}))
    if not report["passed"]: raise SystemExit(1)


def stress(config):
    """Thirty seconds of cache churn after fill, in a separate process."""
    import gc
    installation = Path(config["installation"])
    sys.path.insert(0, str(installation/"python"))
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    os.environ["CDE2_FLIGHT_CORE"] = str(installation/"python/cde2/maneuvers/libcde2_flight_core.so")
    from cde2.maneuvers.preview import calculate, PredictionCache, FrozenSnapshot
    from cde2.maneuvers.native import library
    import maneuver_preview as m
    with tempfile.TemporaryDirectory(prefix="h1-stress-", dir=ROOT/"temp/reports") as directory:
        flight, source, table = m.scene(Path(directory), 32)
        frozen = FrozenSnapshot.seal(source())
        snapshot = frozen.restore()
        raw = m.plan(False)
        cache = PredictionCache()
        base = {"command": "maneuver.preview", "purpose": "interactive", "plan": raw,
            "samples": 64, "horizon_s": 120, "required_body_ids": ["ship", "earth"],
            "work_budget_ms": 500, "snapshot_id": frozen.identity}
        baseline_handles = library().cde2_fc_trajectory_handles()
        records, count = [], 0
        start = time.monotonic()
        try:
            while time.monotonic()-start < 30:
                raw["segments"][-1]["delta_v_m_s"] = 5+(count % 16)*.001
                result = calculate(snapshot, base, cache=cache, array_output=True)
                assert result["complete"] and cache.nbytes <= cache.max_bytes
                count += 1
                if count % 500 == 0:
                    gc.collect()
                    records.append({"elapsed_s": time.monotonic()-start, "requests": count,
                        "rss_kib": int(Path("/proc/self/statm").read_text().split()[1])*os.sysconf("SC_PAGE_SIZE")//1024,
                        "cache_bytes": cache.nbytes, "branches": len(cache.branches),
                        "handles": library().cde2_fc_trajectory_handles()})
        finally:
            cache.close()
            table.close()
        gc.collect()
        print(json.dumps({"duration_s": time.monotonic()-start, "requests": count, "samples": records,
            "released": library().cde2_fc_trajectory_handles() == baseline_handles,
            "handles_after_close": library().cde2_fc_trajectory_handles()}))


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]: measure(json.load(sys.stdin))
    elif sys.argv[1:] == ["--stress"]: stress(json.load(sys.stdin))
    else: main()
