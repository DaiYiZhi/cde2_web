"""Compare two verified immutable installations using the frozen P0 workload.

Run through managed WSL exec. Each case/version/round uses a fresh process;
two rounds reverse version order, each with a cold run and 20+ warm runs.
Neither installations nor the frozen baseline report are modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(__file__).with_name("orbital_p0.json")


def digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def physical_digest(result):
    """IEEE754 binary64, including signed zero; independent of object aliases."""
    hasher = hashlib.sha256()
    def add(value):
        if isinstance(value, float):
            hasher.update(b"f"+struct.pack("!d", value))
        elif isinstance(value, dict):
            hasher.update(b"{")
            for key in sorted(value):
                add(key)
                add(value[key])
            hasher.update(b"}")
        elif isinstance(value, (list, tuple)):
            hasher.update(b"[")
            for item in value:
                add(item)
            hasher.update(b"]")
        else:
            hasher.update(json.dumps(value, ensure_ascii=True).encode()+b";")
    add({key: result[key] for key in ("times_s", "tracks_m", "velocities_m_s", "nodes", "final_states", "crafts")})
    return hasher.hexdigest()


def measure(config):
    installation = Path(config["installation"])
    sys.path.insert(0, str(installation/"python"))
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    os.environ["CDE2_FLIGHT_CORE"] = str(installation/"python/cde2/maneuvers/libcde2_flight_core.so")
    import orbital_p0 as p0
    original = p0.run_prediction
    physical = []
    count = 0
    def run(snapshot, spec, diagnostics):
        nonlocal count
        result, record = original(snapshot, spec, diagnostics)
        if count == 0 or diagnostics:
            physical.append(physical_digest(result))
        count += 1
        return result, record
    p0.run_prediction = run
    class Capture:
        result = None
        def send(self, value):
            if "phase" not in value:
                self.result = value
        def close(self):
            pass
    capture = Capture()
    p0.case(capture, config["spec"], config["repeats"], config.get("rail"))
    row = capture.result
    row["physical_sha256"] = physical
    if config.get("sampling_errors"):
        row["sampling_errors"] = p0.sampling_errors()
    print(json.dumps(row, allow_nan=False))


def verify_installation(path):
    path = path.resolve(strict=True)
    manifest_path = path/"runtime-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if manifest["config"] != "Release":
        raise ValueError("P1 comparison requires Release installations")
    for record in manifest["files"]:
        target = (path/record["path"]).resolve(strict=True)
        if not target.is_relative_to(path) or target.stat().st_size != record["size"] or digest(target) != record["sha256"]:
            raise ValueError(f"installation artifact mismatch: {target}")
    return {"path": str(path), "manifest_sha256": digest(manifest_path), "runtime_digest": manifest["runtimeDigest"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-installation", type=Path, required=True)
    parser.add_argument("--candidate-installation", type=Path, required=True)
    parser.add_argument("--baseline-report", type=Path, required=True)
    parser.add_argument("--baseline-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rail", type=Path)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--case", action="append", help="Explicit subset for investigating an unresolved comparison")
    args = parser.parse_args()
    if args.repeats < 20 or not args.output.resolve().is_relative_to((ROOT/"temp/reports").resolve()):
        parser.error("Use 20+ repetitions and a managed temp/reports output")
    if args.output.exists():
        parser.error("Refusing to overwrite an existing comparison report")
    if digest(args.baseline_report) != args.baseline_sha256:
        parser.error("Frozen baseline report SHA-256 mismatch")
    frozen = json.loads(args.baseline_report.read_text())
    profile = json.loads(PROFILE.read_text())
    if frozen["profile_sha256"] != digest(PROFILE):
        parser.error("P0 profile changed")
    identities = {"baseline": verify_installation(args.baseline_installation),
                  "candidate": verify_installation(args.candidate_installation)}
    specs = list(profile["cases"])
    if args.rail:
        specs.append(profile["adopted_rail_case"])
    if args.case:
        unknown = set(args.case)-{spec["id"] for spec in specs}
        if unknown:
            parser.error(f"Unknown cases: {sorted(unknown)}")
        specs = [spec for spec in specs if spec["id"] in args.case]
    report = {"schema": "cde2.orbital-p1.v1", "profile_sha256": digest(PROFILE),
        "baseline_report_sha256": args.baseline_sha256, "installations": identities,
        "code_sha256": {name: digest(Path(__file__).with_name(name)) for name in
                        ("orbital_p1.py", "orbital_p0.py", "maneuver_preview.py")},
        "source_manifest_sha256": digest(ROOT.parent/"source-manifest.json"),
        "machine": {"platform": platform.platform(), "python": platform.python_version(),
            "cpu": Path("/proc/cpuinfo").read_text().split("model name", 1)[-1].splitlines()[0].strip(),
            "affinity": sorted(os.sched_getaffinity(0)), "cpu_count": os.cpu_count(),
            "threads": {key: os.environ.get(key) for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")}},
        "scope": "Two sequential, order-reversed rounds; 20+ warm runs per case/version/round. Cold separate. No socket/browser claims.",
        "subset": bool(args.case), "runs": [], "comparisons": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for round_index in range(2):
        for index, spec in enumerate(specs):
            versions = ("baseline", "candidate") if (round_index+index)%2 == 0 else ("candidate", "baseline")
            for version in versions:
                config = {"installation": identities[version]["path"], "spec": spec, "repeats": args.repeats,
                    "rail": str(args.rail.resolve()) if spec["id"] == "adopted-earth" else None,
                    "sampling_errors": round_index == 0 and index == 0}
                process = subprocess.run([sys.executable, __file__, "--measure"], input=json.dumps(config),
                    text=True, capture_output=True, timeout=profile["case_deadline_s"], check=True)
                row = {"round": round_index, "version": version, **json.loads(process.stdout)}
                report["runs"].append(row)
                args.output.write_text(json.dumps(report, indent=2)+"\n")
                print(json.dumps({"round": round_index, "version": version, "case": spec["id"],
                    "status": row["status"], "warm": row.get("warm")}), flush=True)
                if row["status"] != "ok" or row["budget_passed"] is False:
                    raise RuntimeError(f"Case failed: {row}")
    from maneuver_preview import distribution
    limits = profile["performance"]
    for spec in specs:
        name = spec["id"]
        rows = [r for r in report["runs"] if r["spec"]["id"] == name]
        stats = {version: distribution([s["complete_ms"] for r in rows if r["version"] == version for s in r["runs"]])
                 for version in identities}
        old, new = stats["baseline"], stats["candidate"]
        base = next(r for r in frozen["cases"] if r["spec"]["id"] == name)
        median_ratio, p95_ratio = new["median_ms"]/old["median_ms"], new["p95_ms"]/old["p95_ms"]
        physical_equal = len({h for r in rows for h in r["physical_sha256"]}) == 1
        passed = physical_equal and new["p95_ms"] <= base["frozen_p95_ceiling_ms"]
        if name in limits["phases"]["P1"]:
            passed &= median_ratio <= limits["median_ratio_max"] and p95_ratio <= limits["p95_ratio_max"]
        if name in limits["light_cases"]:
            passed &= median_ratio <= limits["light_ratio_max"] and p95_ratio <= limits["light_ratio_max"]
        report["comparisons"].append({"case": name, **stats, "median_ratio": median_ratio, "p95_ratio": p95_ratio,
            "frozen_p95_ceiling_ms": base["frozen_p95_ceiling_ms"], "physical_bitwise_equal": physical_equal,
            "passed": bool(passed), "noise_after_two_rounds": any(v["p95_ms"]/v["median_ms"] > 1.25 for v in stats.values())})
    report["passed"] = all(row["passed"] for row in report["comparisons"])
    args.output.write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps({"comparisons": report["comparisons"], "passed": report["passed"], "report_sha256": digest(args.output)}))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]:
        measure(json.load(sys.stdin))
    else:
        main()
