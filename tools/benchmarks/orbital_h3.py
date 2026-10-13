"""H3 finite-burn specialization screening through managed WSL exec only.

Each immutable-installation/case/block has a fresh process, one cold calculate,
12+ warm calculates with cache=None, then a separate instrumented diagnostic.
The measured boundary includes restoration, plan/window preparation, integration
and complete array output. It excludes process startup, fixture setup and hashes.
This diagnostic never changes the product default or adopts a plan or Rail.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import traceback

import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]
CASES = [
    {"id": f"{scene}-{mode}", "rail": rail, "mode": mode,
     "horizon_s": 12000, "samples": 128, "target": mode != "coast"}
    for scene, rail in (("earth", 0), ("rail7", 7))
    for mode in ("coast", "inertial", "rtn-segmented")
]
FORCE_METRICS = (
    "prepare_calls", "prepare_wall_ns", "force_calls", "force_wall_ns",
    "rail_wall_ns", "burn_wall_ns",
)
EXIT = {
    "target_median_ratio_max": .90,
    "target_p95_ratio_max": 1.0,
    "guard_ratio_max": 1.10,
    "guard_median_add_ms": .25,
    "guard_p95_add_ms": 1.0,
    "required_target_wins": 1,
}


def emit(value):
    print(json.dumps(value, allow_nan=False), flush=True)


def setup(config):
    installation = Path(config["installation"])
    sys.path.insert(0, str(installation/"python"))
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    os.environ["CDE2_FLIGHT_CORE"] = str(installation/"python/cde2/maneuvers/libcde2_flight_core.so")
    from cde2.maneuvers import native

    lib = native.library()
    setter = getattr(lib, "cde2_fc_force_specialization", None)
    mode = config.get("mode", "default")
    if mode != "default":
        if setter is None:
            raise RuntimeError("Candidate is missing the explicit H3 specialization ABI")
        original_init = native.NativeContext.__init__

        def initialize(context, sim):
            original_init(context, sim)
            context.force_specialization(mode == "specialized")

        native.NativeContext.__init__ = initialize

    metrics = getattr(lib, "cde2_fc_force_metrics", None)
    if metrics is not None:
        original_metrics = native.NativeContext.metrics

        def read_metrics(context):
            result = original_metrics(context)
            result.update({f"h3_{key}": value for key, value in context.force_metrics().items()})
            return result

        native.NativeContext.metrics = read_metrics
    return {"specialization_abi": setter is not None, "force_metrics_abi": metrics is not None,
            "requested_mode": mode}


def request(spec):
    result = {"command": "maneuver.preview", "purpose": "confirm", "effective_time_s": 0,
              "horizon_s": spec["horizon_s"], "samples": spec["samples"],
              "required_body_ids": ["ship", "earth"]}
    if spec["mode"] == "coast":
        return result
    inertial = spec["mode"] == "inertial"
    direction = ({"mode": "vector", "vector": [1, 2, .5]} if inertial else
                 {"mode": "frame", "frame": "RTN", "reference_body_id": "earth", "vector": [0, 1, 0]})
    duration = 10800 if inertial else 3000
    keys = [(0, 10), (duration, 10)] if inertial else [(0, 10), (1000, 20), (2000, 5), (3000, 15)]
    result["plan"] = {
        "schema": "cde2.maneuver-plan.v1", "id": "h3-finite-burn", "name": "H3 finite burn",
        "revision": 1, "body_id": "ship", "scene_frame": "simulation_inertial",
        "segments": [{"id": f"burn-{i}", "kind": "burn", "start_s": start,
                      "duration_s": duration, "isp_s": 300, "direction": direction,
                      "thrust_curve": [{"t_s": t, "thrust_n": thrust} for t, thrust in keys]}
                     for i, start in enumerate((60,) if inertial else (60, 4000, 8000))],
    }
    return result


def physical_hashes(value):
    """Separate exact FP64 fingerprints, including signed zero and event metadata."""
    import numpy as np

    def digest(data):
        h = hashlib.sha256()

        def add(item):
            if isinstance(item, np.ndarray):
                h.update(b"array")
                add(item.shape)
                h.update(np.asarray(item, dtype="<f8").tobytes(order="C"))
            elif isinstance(item, float):
                h.update(b"f"+struct.pack("<d", item))
            elif isinstance(item, dict):
                h.update(b"{")
                for key in sorted(item):
                    add(key)
                    add(item[key])
                h.update(b"}")
            elif isinstance(item, (list, tuple)):
                h.update(b"[")
                for child in item:
                    add(child)
                h.update(b"]")
            else:
                h.update(json.dumps(item, ensure_ascii=True, allow_nan=False).encode()+b";")

        add(data)
        return h.hexdigest()

    return {
        "trajectory": digest((value["times_s"], value["sample_kinds"], value["_trajectory"])),
        "events": digest((value["trajectory_events"], value["nodes"])),
        "fuel_and_execution": digest(value["crafts"]),
        "final_states": digest(value["final_states"]),
        "contract": digest({key: value[key] for key in (
            "time_s", "coverage_start_s", "coverage_end_s", "requested_end_s", "complete",
            "sampling_kind", "authoritative_time_s")}),
    }


def measure(config):
    try:
        abi = setup(config)
        from cde2.maneuvers.preview import calculate, FrozenSnapshot
        from maneuver_preview import scene

        spec = config["spec"]
        with tempfile.TemporaryDirectory(prefix="h3-", dir=ROOT/"temp/reports") as directory:
            flight, source, table = scene(Path(directory), spec["rail"])
            try:
                snapshot = FrozenSnapshot.seal(source()).restore()
                base = request(spec)
                emit({"kind": "metadata", "abi": abi, "request": base,
                      "affinity": sorted(os.sched_getaffinity(0))})
                for index in range(config["repeats"]+2):
                    diagnostic = index == config["repeats"]+1
                    current = {**base, "_diagnostics": True} if diagnostic else base
                    began = time.perf_counter()
                    value = calculate(snapshot, current, cache=None, array_output=True)
                    elapsed_ms = (time.perf_counter()-began)*1000
                    if not value["complete"] or value["prefix_cache_hit"] or value.get("trajectory_cache_hit"):
                        raise AssertionError("H3 requires a complete, uncached integration")
                    record = {"kind": "diagnostic" if diagnostic else "cold" if index == 0 else "warm",
                              "index": index, "calculate_ms": elapsed_ms,
                              "timings_ms": value["timings_ms"], "physical_sha256": physical_hashes(value),
                              "output_points": len(value["times_s"])*len(value["_trajectory"][0])}
                    if diagnostic:
                        record["diagnostics"] = value["diagnostics"]
                        if value["diagnostics"]["native"]["accepted_steps"] <= 0:
                            raise AssertionError("Diagnostic did not observe actual IAS15 integration")
                    emit(record)
                if flight.sim.t != 0 or flight.crafts["ship"].fuel_mass_kg != 100 or flight.executions:
                    raise AssertionError("Preview mutated the source scene")
            finally:
                if table is not None:
                    table.close()
    except Exception:
        emit({"kind": "failure", "traceback": traceback.format_exc()})
        raise SystemExit(1)


def distribution(values):
    """Same nearest-rank p95 convention as maneuver_preview.distribution."""
    ordered = sorted(values)
    return {"n": len(values), "median_ms": statistics.median(values),
            "p95_ms": ordered[max(0, math.ceil(len(values)*.95)-1)], "max_ms": max(values)}


def compare(report):
    results = []
    versions = report["versions"]
    for spec in report["cases"]:
        runs = [run for run in report["runs"] if run["case"] == spec["id"]]
        blocks = {version: [[row["calculate_ms"] for row in run["records"] if row["kind"] == "warm"]
                            for run in runs if run["version"] == version]
                  for version in versions}
        stats = {version: distribution(sum(values, [])) for version, values in blocks.items()}
        before, after, generic = stats["baseline"], stats.get("candidate"), stats["generic"]
        guard = report.get("frozen_guard_limits_ms", {}).get(spec["id"]) or {
            key: max(before[key]*EXIT["guard_ratio_max"], before[key]+EXIT[f"guard_{metric}_add_ms"])
            for metric, key in (("median", "median_ms"), ("p95", "p95_ms"))}
        fingerprints = [row["physical_sha256"] for run in runs for row in run["records"]
                        if "physical_sha256" in row]
        physical_equal = all(value == fingerprints[0] for value in fingerprints)
        diagnostic = [next(row["diagnostics"] for row in run["records"] if row["kind"] == "diagnostic")
                      for run in runs]
        # Accepted intervals and step hash expose changes hidden by endpoint-only checks.
        work = [{"accepted_steps": value["native"]["accepted_steps"],
                 "rejected_steps": value["native"]["rejected_steps"],
                 "force_calls": value["native"]["force_calls"],
                 "trajectory": value["trajectory"], "accepted_intervals": value["accepted_intervals"]}
                for value in diagnostic]
        work_equal = all(value == work[0] for value in work)
        target_win = bool(after and spec["target"] and after["median_ms"] <= before["median_ms"]*.90
                          and after["p95_ms"] <= before["p95_ms"])
        force_profiles = {}
        for version in versions:
            counters = [row["diagnostics"]["native"] for run in runs if run["version"] == version
                        for row in run["records"] if row["kind"] == "diagnostic"]
            force_profiles[version] = ({key: statistics.median(row[f"h3_{key}"] for row in counters)
                                        for key in FORCE_METRICS}
                                       if all("h3_force_wall_ns" in row for row in counters) else None)
        results.append({"case": spec["id"], **stats, "physical_bits_equal": physical_equal,
                        "accepted_work_equal": work_equal, "guard_limits_ms": guard,
                        "guard_passed": all(after[key] <= ceiling for key, ceiling in guard.items()) if after else None,
                        "generic_guard_passed": all(generic[key] <= ceiling for key, ceiling in guard.items()),
                        "target_win": target_win, "median_ratio": after["median_ms"]/before["median_ms"] if after else None,
                        "p95_ratio": after["p95_ms"]/before["p95_ms"] if after else None,
                        "generic_median_ratio": generic["median_ms"]/before["median_ms"],
                        "generic_p95_ratio": generic["p95_ms"]/before["p95_ms"],
                        "diagnostic_force_profiles": force_profiles,
                        "blocks": {version: [distribution(values) for values in rows]
                                   for version, rows in blocks.items()}})
    report["comparisons"] = results
    report["physical_gate_passed"] = all(row["physical_bits_equal"] and row["accepted_work_equal"] for row in results)
    report["generic_guard_passed"] = all(row["generic_guard_passed"] for row in results)
    report["default_guard_passed"] = report["physical_gate_passed"] and report["generic_guard_passed"]
    report["full_default_guard_passed"] = report["default_guard_passed"] and not report["subset"]
    report["performance_gate_passed"] = (all(row["guard_passed"] for row in results)
                                          and report["generic_guard_passed"]
                                          and sum(row["target_win"] for row in results) >= EXIT["required_target_wins"])
    report["screening_passed"] = report["physical_gate_passed"] and report["performance_gate_passed"]
    report["passed"] = report["screening_passed"] and not report["subset"] and not report["generic_only"]
    report["command_passed"] = report["default_guard_passed"] if report["generic_only"] else report["passed"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-installation", type=Path, required=True)
    parser.add_argument("--candidate-installation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--generic-only", action="store_true", help="A/G default-path regression check; never adopts specialization")
    parser.add_argument("--frozen-report", type=Path, help="Reuse the prior baseline identity and absolute guard ceilings")
    parser.add_argument("--blocks", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--case", action="append", help="Focused diagnostic subset; cannot pass the full H3 gate")
    args = parser.parse_args()
    if args.blocks < 4 or args.blocks % 2 or args.repeats < 12:
        parser.error("Use 4+ balanced blocks and 12+ warm repetitions")
    if not args.output.resolve().is_relative_to((ROOT/"temp/reports").resolve()):
        parser.error("Use a new output file under managed temp/reports")
    specs = [spec for spec in CASES if not args.case or spec["id"] in args.case]
    if not specs or args.case and set(args.case)-{spec["id"] for spec in specs}:
        parser.error("Unknown H3 case")
    identities = {version: p1.verify_installation(path) for version, path in (
        ("baseline", args.baseline_installation), ("candidate", args.candidate_installation))}
    frozen = json.loads(args.frozen_report.read_text()) if args.frozen_report else None
    if frozen and (frozen["installations"]["baseline"] != identities["baseline"] or frozen["exit_criteria"] != EXIT):
        parser.error("Frozen report baseline identity or exit criteria differ")
    frozen_guards = {row["case"]: row["guard_limits_ms"] for row in frozen["comparisons"]} if frozen else {}
    if frozen and any(spec["id"] not in frozen_guards for spec in specs):
        parser.error("Frozen report does not contain every selected case")
    versions = ("baseline", "generic") if args.generic_only else ("baseline", "generic", "candidate")
    report = {"schema": "cde2.orbital-h3.v1", "installations": identities, "cases": specs,
              "exit_criteria": EXIT, "blocks": args.blocks, "warm_repeats": args.repeats,
              "candidate_mode": "not measured" if args.generic_only else "specialized",
              "generic_control": "candidate installation, specialization disabled",
              "versions": versions, "generic_only": args.generic_only,
              "subset": len(specs) != len(CASES),
              "code_sha256": {name: p1.digest(Path(__file__).with_name(name)) for name in
                              ("orbital_h3.py", "orbital_p1.py", "maneuver_preview.py")},
              "source_manifest_sha256": p1.digest(ROOT.parent/"source-manifest.json"),
              "machine": {"platform": platform.platform(), "python": platform.python_version(),
                          "cpu": Path("/proc/cpuinfo").read_text().split("model name", 1)[-1].splitlines()[0],
                          "affinity": sorted(os.sched_getaffinity(0)),
                          "threads": {key: os.environ.get(key) for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")}},
              "scope": "Uncached complete calculate, 6 synthetic Earth/Rail7 cases, separate diagnostic clocks. "
                       "Cold includes calculate preparation; startup/fixture creation excluded. No service/browser claim. "
                       "Old baseline force wall-time is unavailable when the optional ABI is absent. "
                       "Small bounded screening, not a high-confidence population estimate.",
              "runs": [], "comparisons": [], "passed": False}
    if args.frozen_report:
        report.update(frozen_report_sha256=p1.digest(args.frozen_report),
                      frozen_report_path=str(args.frozen_report.resolve()), frozen_guard_limits_ms=frozen_guards)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation refuses existing reports, including concurrent writers.
    with args.output.open("x", encoding="utf-8") as output:
        def save():
            output.seek(0)
            json.dump(report, output, indent=2, allow_nan=False)
            output.write("\n")
            output.truncate()
            output.flush()

        save()
        for spec in specs:
            for block in range(args.blocks):
                order = versions if block % 2 == 0 else tuple(reversed(versions))
                for version in order:
                    config = {"installation": identities["baseline" if version == "baseline" else "candidate"]["path"],
                              "spec": spec, "repeats": args.repeats,
                              "mode": {"baseline": "default", "generic": "generic", "candidate": "specialized"}[version]}
                    run = {"case": spec["id"], "block": block, "version": version, "records": []}
                    try:
                        child = subprocess.run([sys.executable, __file__, "--measure"], input=json.dumps(config),
                                               text=True, capture_output=True, timeout=180)
                        run.update(returncode=child.returncode, stderr=child.stderr)
                        stdout = child.stdout
                    except subprocess.TimeoutExpired as error:
                        stdout = error.stdout or ""
                        if isinstance(stdout, bytes):
                            stdout = stdout.decode("utf-8", errors="replace")
                        stderr = error.stderr or ""
                        if isinstance(stderr, bytes):
                            stderr = stderr.decode("utf-8", errors="replace")
                        run.update(returncode=None, stderr=stderr, failure="child timeout after 180 seconds")
                    for line in stdout.splitlines():
                        try:
                            run["records"].append(json.loads(line))
                        except json.JSONDecodeError:
                            run.setdefault("unparsed_stdout", []).append(line)
                    report["runs"].append(run)
                    expected = ["metadata", "cold"]+["warm"]*args.repeats+["diagnostic"]
                    if run["returncode"] != 0 or [row.get("kind") for row in run["records"]] != expected:
                        report["failure"] = {"case": spec["id"], "block": block, "version": version,
                                             "reason": "Child failed or produced incomplete measurements; raw evidence retained"}
                        save()
                        raise RuntimeError(report["failure"])
                    save()
                emit({"case": spec["id"], "block": block, "status": "measured"})
        compare(report)
        save()
    emit({"comparisons": report["comparisons"], "passed": report["passed"],
          "screening_passed": report["screening_passed"], "default_guard_passed": report["default_guard_passed"],
          "full_default_guard_passed": report["full_default_guard_passed"],
          "command_passed": report["command_passed"], "sha256": p1.digest(args.output)})
    if not report["command_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]:
        measure(json.load(sys.stdin))
    else:
        main()
