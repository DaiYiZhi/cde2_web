"""P2 delivery measurements against verified P1/P2 immutable installations.

Managed WSL diagnostic only. Report lives in temp/reports; raw samples, identities,
IPC bytes, actual output, physical hashes and parent/worker RSS are retained.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import multiprocessing.connection
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]


def distribution(values):
    ordered = sorted(values)
    return {"median": statistics.median(values), "p95": ordered[max(0, int(len(values)*.95+.999)-1)]}


def rss(pid):
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1])*os.sysconf("SC_PAGE_SIZE")
    except FileNotFoundError:
        return 0


def measure(config):
    installation = Path(config["installation"])
    sys.path.insert(0, str(installation/"python"))
    os.environ["CDE2_FLIGHT_CORE"] = str(installation/"python/cde2/maneuvers/libcde2_flight_core.so")
    from maneuver_preview import scene, plan
    from orbital_p1 import physical_digest
    from cde2.maneuvers.service import ManeuverService
    counter = [0]
    original = multiprocessing.connection.Connection._recv_bytes
    def measured_recv(self, *args, **kwargs):
        value = original(self, *args, **kwargs)
        if value is not None:
            counter[0] += value.getbuffer().nbytes
        return value
    multiprocessing.connection.Connection._recv_bytes = measured_recv
    rows = []
    with tempfile.TemporaryDirectory(prefix="cde2-p2-") as directory:
        flight, snapshot, table = scene(Path(directory), config["sources"])
        service = ManeuverService(lambda: flight, end_time=20000, snapshot=snapshot)
        try:
            for i in range(config["repeats"]+1):
                command = {"command": "maneuver.preview", "request_id": f"bench-{i}", "plan": plan(True),
                    "stream_instance_id": service.instance_id, "body_id": "ship", "effective_time_s": 0,
                    "horizon_s": 12000, "samples": config["samples"], "purpose": "confirm",
                    "reference_body_id": "earth", "view_reference_body_id": "earth",
                    "progress_protocol": "cde2.prediction-chunks.v1"}
                baseline_bytes = counter[0]
                begin = time.perf_counter()
                first = None
                wire_bytes = 0
                times, tracks, velocities = [], {}, {}
                assert service.handle(command, 0).get("queued")
                peak = 0
                while time.perf_counter()-begin < 40:
                    peak = max(peak, rss(os.getpid())+rss(service.worker.process.pid))
                    packets = service.poll()
                    done = None
                    for packet in packets:
                        if packet.get("request_id") != command["request_id"]:
                            continue
                        wire_bytes += len(json.dumps(packet).encode())
                        if not packet["ok"]:
                            raise RuntimeError(packet)
                        value = packet.get("preview")
                        if value and first is None: first = (time.perf_counter()-begin)*1000
                        descriptor = packet.get("trajectory")
                        if descriptor and descriptor["kind"] == "chunk":
                            assert descriptor["start_index"] == len(times)
                            times.extend(value["times_s"])
                            for target, field in ((tracks, "tracks_m"), (velocities, "velocities_m_s")):
                                for key, points in value[field].items(): target.setdefault(key, []).extend(points)
                        if not packet.get("progress"):
                            if descriptor:
                                assert descriptor["total_points"] == len(times)
                                value = {**value, "times_s": times, "tracks_m": tracks, "velocities_m_s": velocities}
                            done = value
                    if done is not None:
                        rows.append({"cold": i == 0, "first_ms": first, "complete_ms": (time.perf_counter()-begin)*1000,
                            "ipc_bytes": counter[0]-baseline_bytes, "wire_json_bytes": wire_bytes,
                            "output_points": sum(len(v) for v in done["tracks_m"].values()),
                            "physical_sha256": physical_digest(done), "peak_parent_worker_rss": peak,
                            "idle_parent_worker_rss": rss(os.getpid())+rss(service.worker.process.pid)})
                        break
                    time.sleep(.001)
                else:
                    raise TimeoutError("P2 prediction deadline exceeded")
        finally:
            service.close(wait=True)
            if table is not None: table.close()
    print(json.dumps(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-installation", type=Path, required=True)
    parser.add_argument("--candidate-installation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 20 or args.output.exists() or not args.output.resolve().is_relative_to((ROOT/"temp/reports").resolve()):
        parser.error("Use 20+ repetitions and a new managed temp/reports output")
    from orbital_p1 import verify_installation, digest
    identities = {"baseline": verify_installation(args.baseline_installation), "candidate": verify_installation(args.candidate_installation)}
    report = {"schema": "cde2.orbital-p2.v1", "installations": identities, "repeats": args.repeats,
              "script_sha256": digest(Path(__file__)), "source_manifest_sha256": digest(ROOT.parent/"source-manifest.json"),
              "platform": platform.platform(), "cpu_count": os.cpu_count(), "affinity": sorted(os.sched_getaffinity(0)),
              "scope": "Service -> actual worker IPC -> JSON delivery; numerical parameters and output unchanged; sequential single workers.",
              "cases": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for sources, samples in ((0, 256), (7, 1024), (7, 8192)):
        row = {"sources": sources, "samples": samples, "horizon_s": 12000, "versions": {}}
        for version in ("baseline", "candidate"):
            config = {"installation": identities[version]["path"], "sources": sources, "samples": samples, "repeats": args.repeats}
            child = subprocess.run([sys.executable, str(Path(__file__)), "--measure", json.dumps(config)], capture_output=True, text=True, timeout=1800)
            if child.returncode: raise RuntimeError(child.stderr+child.stdout)
            rows = json.loads(child.stdout)
            warm = rows[1:]
            summary = {key: distribution([r[key] for r in warm]) for key in ("first_ms", "complete_ms", "ipc_bytes", "wire_json_bytes", "peak_parent_worker_rss")}
            summary["ipc_bytes_per_output_point"] = summary["ipc_bytes"]["median"]/warm[0]["output_points"]
            # Idle RSS after the first and last fifth of warm requests.
            fifth = max(1, len(warm)//5)
            summary["idle_rss_growth_bytes"] = (statistics.median(r["idle_parent_worker_rss"] for r in warm[-fifth:])
                                                - statistics.median(r["idle_parent_worker_rss"] for r in warm[:fifth]))
            row["versions"][version] = {"rows": rows, "summary": summary}
        before, after = (row["versions"][v] for v in ("baseline", "candidate"))
        row["physical_match"] = len({r["physical_sha256"] for r in before["rows"]} | {r["physical_sha256"] for r in after["rows"]}) == 1
        report["cases"].append(row)
        args.output.write_text(json.dumps(report, indent=2)+"\n")
        print(json.dumps({"sources": sources, "samples": samples, "physical_match": row["physical_match"],
                          **{v: data["summary"] for v, data in row["versions"].items()}}), flush=True)
    # Same entities, 8x output: linear delivery keeps the IPC byte ratio near 8.
    small, large = ({row["samples"]: row for row in report["cases"] if row["sources"] == 7}[s] for s in (1024, 8192))
    report["ipc_output_ratio"] = {version: large["versions"][version]["summary"]["ipc_bytes"]["median"]
                                  / small["versions"][version]["summary"]["ipc_bytes"]["median"] for version in identities}
    report["passed"] = (all(row["physical_match"] for row in report["cases"])
                        and 8*.8 <= report["ipc_output_ratio"]["candidate"] <= 8*1.25)
    args.output.write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps({"ipc_output_ratio": report["ipc_output_ratio"], "passed": report["passed"],
                      "report_sha256": digest(args.output)}), flush=True)
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--measure"]: measure(json.loads(sys.argv[2]))
    else: main()
