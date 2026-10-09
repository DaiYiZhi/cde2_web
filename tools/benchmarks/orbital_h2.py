"""H2 same-output A/B/C delivery experiment through managed WSL only.

Timing excludes hashes and allocation instrumentation. Raw failures are retained.
The service boundary includes IPC, JSON encoding and consumer assembly, not a
network or browser. The pipeline diagnostic starts from one sealed H1 trajectory.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import inspect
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

import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]
CASES = [
    {"id": "earth8192", "rail": 0, "samples": 8192, "main": True},
    {"id": "rail7-8192", "rail": 7, "samples": 8192, "main": True},
    {"id": "earth64", "rail": 0, "samples": 64, "interactive": True},
    {"id": "reference1024", "rail": 0, "samples": 1024, "reference": True},
    {"id": "legacy8192", "rail": 7, "samples": 8192, "legacy": True},
    {"id": "replay8192", "rail": 7, "samples": 8192, "replay": True},
]


def setup(config):
    installation = Path(config["installation"])
    sys.path.insert(0, str(installation/"python"))
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    os.environ["CDE2_FLIGHT_CORE"] = str(installation/"python/cde2/maneuvers/libcde2_flight_core.so")


def rss(pid):
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1])*os.sysconf("SC_PAGE_SIZE")
    except FileNotFoundError:
        return 0


def command(service, spec, index):
    from maneuver_preview import plan
    raw = plan(True)
    if spec.get("interactive"):
        for segment, start in zip(raw["segments"], (30, 60, 90)):
            segment["start_s"] = start
    return {"command": "maneuver.reference" if spec.get("reference") else "maneuver.preview",
        "request_id": f"h2-{index}", "stream_instance_id": service.instance_id, "body_id": "ship",
        "plan": raw, "effective_time_s": 0, "horizon_s": 120 if spec.get("interactive") else 12000,
        "samples": spec["samples"], "purpose": "interactive" if spec.get("interactive") else "confirm",
        "work_budget_ms": 500, "selected_node_id": raw["segments"][-1]["id"],
        "reference_body_id": "earth", "view_reference_body_id": "earth",
        **({} if spec.get("legacy") else {"progress_protocol": "cde2.prediction-chunks.v1"})}


def fingerprint(value):
    import numpy as np
    h = hashlib.sha256(np.asarray(value["times_s"], dtype="<f8").tobytes())
    for field in ("tracks_m", "velocities_m_s"):
        for body, points in value[field].items():
            h.update(body.encode()+b"\0"+np.asarray(points, dtype="<f8").tobytes())
    h.update(json.dumps({k: value.get(k) for k in ("sample_kinds", "trajectory_events", "nodes",
        "final_states", "crafts", "sampling_kind", "complete", "coverage_start_s", "coverage_end_s")},
        sort_keys=True, allow_nan=False).encode())
    return h.hexdigest()


def consume(service, request, *, replay=False):
    """Identical JSON consumer and full output contract for every version."""
    started = time.perf_counter()
    first = None
    encoded_bytes = 0
    encode_ms = assembly_ms = poll_ms = 0.0
    times, kinds, tracks, velocities = [], [], {}, {}
    ack = service.handle(request, 0)
    if replay:
        packets = [ack]
    else:
        assert ack.get("queued"), ack
        packets = []
    while time.perf_counter()-started < 40:
        if not packets:
            mark = time.perf_counter()
            packets = service.poll()
            poll_ms += (time.perf_counter()-mark)*1000
        for packet in packets:
            if packet.get("request_id") != request["request_id"]:
                continue
            if not packet["ok"]:
                raise RuntimeError(packet)
            mark = time.perf_counter()
            encoded_bytes += len(json.dumps(packet, allow_nan=False).encode())
            encode_ms += (time.perf_counter()-mark)*1000
            key = "reference" if request["command"] == "maneuver.reference" else "preview"
            value = packet.get(key)
            if value and first is None:
                first = (time.perf_counter()-started)*1000
            descriptor = packet.get("trajectory")
            mark = time.perf_counter()
            if descriptor and descriptor["kind"] == "chunk":
                assert descriptor["start_index"] == len(times)
                times.extend(value["times_s"])
                kinds.extend(value.get("sample_kinds", []))
                for target, field in ((tracks, "tracks_m"), (velocities, "velocities_m_s")):
                    for body, points in value[field].items():
                        target.setdefault(body, []).extend(points)
            if not packet.get("progress"):
                if descriptor:
                    assert descriptor["total_points"] == len(times)
                    value = {**value, "times_s": times, "sample_kinds": kinds,
                             "tracks_m": tracks, "velocities_m_s": velocities}
                assembly_ms += (time.perf_counter()-mark)*1000
                return value, {"first_ms": first, "complete_ms": (time.perf_counter()-started)*1000,
                    "json_bytes": encoded_bytes, "encode_ms": encode_ms, "assembly_ms": assembly_ms,
                    "poll_inclusive_ms": poll_ms, "worker_timings_ms": value.get("timings_ms"),
                    "cache_bytes": service.result_bytes}
            assembly_ms += (time.perf_counter()-mark)*1000
        packets = []
        time.sleep(.001)
    raise TimeoutError("H2 service deadline")


def measure(config):
    setup(config)
    from cde2.maneuvers.service import ManeuverService
    from maneuver_preview import scene
    spec = config["spec"]
    received = [0]
    original = multiprocessing.connection.Connection._recv_bytes
    def receive(connection, *args, **kwargs):
        result = original(connection, *args, **kwargs)
        if result is not None:
            received[0] += result.getbuffer().nbytes
        return result
    multiprocessing.connection.Connection._recv_bytes = receive
    with tempfile.TemporaryDirectory(prefix="h2-", dir=ROOT/"temp/reports") as directory:
        flight, source, table = scene(Path(directory), spec["rail"])
        service = ManeuverService(lambda: flight, end_time=20000, snapshot=source)
        rows = []
        try:
            for i in range(config["repeats"]+1):
                request = command(service, spec, i)
                before = received[0]
                value, row = consume(service, request)
                if spec.get("replay"):
                    before = received[0]
                    value, row = consume(service, request, replay=True)
                row.update(ipc_bytes=received[0]-before, fingerprint=fingerprint(value),
                    points=sum(map(len, value["tracks_m"].values())),
                    parent_rss=rss(os.getpid()), worker_rss=rss(service.worker.process.pid))
                rows.append(row)
            print(json.dumps({"cold": rows[0], "rows": rows[1:]}))
        finally:
            service.close(wait=True)
            if table:
                table.close()


def pipeline(config):
    """Instrumentation is separate from timing. Three versions, identical samples."""
    setup(config)
    import pickle
    import tracemalloc
    from types import SimpleNamespace
    from cde2.maneuvers.delivery import ChunkWriter, ChunkReader
    from cde2.maneuvers.preview import calculate, PredictionCache, FrozenSnapshot
    from cde2.maneuvers.service import ManeuverService
    import cde2.maneuvers.service as module
    from maneuver_preview import scene
    with tempfile.TemporaryDirectory(prefix="h2-pipeline-", dir=ROOT/"temp/reports") as directory:
        flight, source, table = scene(Path(directory), 7)
        service = ManeuverService(lambda: flight, end_time=20000, snapshot=source)
        cache = PredictionCache()
        try:
            request = command(service, CASES[1], 0)
            frozen = FrozenSnapshot.seal(source())
            internal = {**request, "snapshot_id": frozen.identity, "required_body_ids": ["ship", "earth"]}
            calculate(frozen.restore(), internal, cache=cache, array_output=True)
            value = calculate(frozen.restore(), internal, cache=cache, array_output=True)
            assert value["trajectory_cache_hit"]
            frames = []
            def send(frame):
                payload = pickle.dumps(frame, protocol=5)
                frames.append(payload)
                return len(payload)
            ChunkWriter("job", "generation", send).emit(value, "preview", terminal=True)
            materialized = [0]
            original_lists = module.trajectory_lists
            def lists(*args, **kwargs):
                result = original_lists(*args, **kwargs)
                materialized[0] += sum(len(points) for field in ("tracks_m", "velocities_m_s")
                                       for points in result.get(field, {}).values())
                return result
            module.trajectory_lists = lists
            list_copies = [0]
            original_copy = copy._deepcopy_dispatch[list]
            def copy_list(value, memo):
                list_copies[0] += 1
                return original_copy(value, memo)
            copy._deepcopy_dispatch[list] = copy_list
            kwargs = {"retain_blocks": True} if "retain_blocks" in inspect.signature(ChunkReader).parameters else {}
            tracemalloc.start()
            begin = time.perf_counter()
            reader = ChunkReader("job", "generation", **kwargs)
            first = None
            for frame in frames:
                completed = reader.accept(pickle.loads(frame))
                if first is None:
                    first = (time.perf_counter()-begin)*1000
            receive_ms = (time.perf_counter()-begin)*1000
            job = SimpleNamespace(poll=lambda: completed, request=internal, wire_count=0, wire_sequence=0)
            service.pending = (job, request, service.context_revision)
            packets = []
            while service.pending or service.delivery:
                packets.extend(service.poll())
            encoded = sum(len(json.dumps(packet).encode()) for packet in packets)
            elapsed = (time.perf_counter()-begin)*1000
            current, peak = tracemalloc.get_traced_memory()
            snapshot = tracemalloc.take_snapshot()
            traced_blocks = sum(stat.count for stat in snapshot.statistics("filename"))
            tracemalloc.stop()
            materialized_vectors, deepcopied_lists = materialized[0], list_copies[0]
            replay = service.handle(request, 0)["preview"]
            print(json.dumps({"first_block_profiled_ms": first, "receive_profiled_ms": receive_ms,
                "complete_profiled_ms": elapsed, "peak_traced_bytes": peak, "retained_traced_bytes": current,
                "retained_allocation_blocks": traced_blocks, "materialized_vectors": materialized_vectors,
                "deepcopied_lists": deepcopied_lists, "state_bytes": value["_trajectory"][2].nbytes,
                "ipc_bytes": sum(map(len, frames)), "json_bytes": encoded, "cache_bytes": service.result_bytes,
                "fingerprint": fingerprint(replay), "chunks": len(frames)-1}))
        finally:
            service.pending = None
            service.close(wait=True)
            cache.close()
            if table:
                table.close()


def stress(config):
    setup(config)
    import gc
    from cde2.maneuvers.service import ManeuverService
    from maneuver_preview import scene
    spec = CASES[1]
    with tempfile.TemporaryDirectory(prefix="h2-stress-", dir=ROOT/"temp/reports") as directory:
        flight, source, table = scene(Path(directory), spec["rail"])
        service = ManeuverService(lambda: flight, end_time=20000, snapshot=source)
        rows, count = [], 0
        began = time.monotonic()
        try:
            while time.monotonic()-began < 30 or count < 100:
                value, _ = consume(service, command(service, spec, count))
                assert value["complete"]
                count += 1
                assert service.result_bytes <= 32*1024*1024
                assert len(service.results) <= 4096
                if count % 10 == 0:
                    gc.collect()
                    rows.append({"requests": count, "elapsed_s": time.monotonic()-began,
                        "parent_rss": rss(os.getpid()), "worker_rss": rss(service.worker.process.pid),
                        "cache_bytes": service.result_bytes, "entries": len(service.results)})
        finally:
            service.close(wait=True)
            if table:
                table.close()
        print(json.dumps({"requests": count, "duration_s": time.monotonic()-began, "rows": rows,
            "released": service.result_bytes == 0 and not service.results and not service.result_sizes
                        and not service.worker.mailbox.reader.is_alive()}))


def distribution(values):
    ordered = sorted(values)
    return {"median": statistics.median(values), "p95": ordered[max(0, int(len(ordered)*.95+.999)-1)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-installation", type=Path, required=True)
    parser.add_argument("--blocks-installation", type=Path, required=True)
    parser.add_argument("--candidate-installation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--frozen-report", type=Path)
    parser.add_argument("--blocks", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=25)
    parser.add_argument("--case", action="append")
    args = parser.parse_args()
    if args.blocks < 8 or args.blocks % 2 or args.repeats < 25:
        parser.error("Use 8+ balanced blocks and 25+ warm repetitions")
    if args.output.exists() or not args.output.resolve().is_relative_to((ROOT/"temp/reports").resolve()):
        parser.error("Use a new managed temp/reports file")
    specs = [spec for spec in CASES if not args.case or spec["id"] in args.case]
    if not specs or args.case and set(args.case)-{s["id"] for s in specs}:
        parser.error("Unknown case")
    identities = {key: p1.verify_installation(path) for key, path in (
        ("baseline", args.baseline_installation), ("blocks", args.blocks_installation), ("candidate", args.candidate_installation))}
    frozen = json.loads(args.frozen_report.read_text()) if args.frozen_report else None
    if frozen and frozen["installations"]["baseline"] != identities["baseline"]:
        parser.error("Frozen baseline changed")
    report = {"schema": "cde2.orbital-h2.v1", "installations": identities, "cases": specs, "runs": [],
        "script_sha256": p1.digest(__file__), "fixture_sha256": p1.digest(Path(__file__).with_name("maneuver_preview.py")),
        "source_manifest_sha256": p1.digest(ROOT.parent/"source-manifest.json"),
        "machine": {"platform": platform.platform(), "python": platform.python_version(),
            "affinity": sorted(os.sched_getaffinity(0)), "threads": {k: os.environ.get(k) for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")}},
        "scope": "Service handle, worker IPC, poll, JSON encoding, consumer assembly; excludes browser/network/hash.",
        "comparisons": [], "pipeline": {}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        args.output.write_text(json.dumps(report, indent=2)+"\n")
    def child(mode, version, **config):
        process = subprocess.run([sys.executable, __file__, mode], input=json.dumps(
            {"installation": identities[version]["path"], **config}), text=True, capture_output=True, timeout=600)
        if process.returncode:
            report["failure"] = {"version": version, "mode": mode, "stderr": process.stderr, "stdout": process.stdout}
            save()
            raise RuntimeError(process.stderr)
        return json.loads(process.stdout)
    for spec in specs:
        for block in range(args.blocks):
            versions = ["baseline", "blocks", "candidate"] if spec.get("main") else ["baseline", "candidate"]
            if block % 2:
                versions.reverse()
            fingerprints = []
            for version in versions:
                measured = child("--measure", version, spec=spec, repeats=args.repeats)
                fingerprints.append([measured["cold"]["fingerprint"], *[r["fingerprint"] for r in measured["rows"]]])
                report["runs"].append({"case": spec["id"], "block": block, "version": version, **measured})
                save()
            if not all(f == fingerprints[0] for f in fingerprints):
                report["failure"] = {"case": spec["id"], "block": block, "error": "Output bits differ"}
                save()
                raise AssertionError(report["failure"])
            print(json.dumps({"case": spec["id"], "block": block, "bits_equal": True}), flush=True)
    import numpy as np
    rng = np.random.default_rng(20261008)
    for spec in specs:
        rows = [r for r in report["runs"] if r["case"] == spec["id"]]
        grouped = {version: [[r["complete_ms"] for r in row["rows"]] for row in rows if row["version"] == version]
                   for version in {r["version"] for r in rows}}
        stats = {version: distribution(sum(blocks, [])) for version, blocks in grouped.items()}
        before, after = stats["baseline"], stats["candidate"]
        limits = {"median": .7*before["median"], "p95": .8*before["p95"]} if spec.get("main") else {
            "median": max(1.1*before["median"], before["median"]+.25), "p95": max(1.1*before["p95"], before["p95"]+5)}
        if frozen:
            old = next(r for r in frozen["comparisons"] if r["case"] == spec["id"])
            limits = {key: min(value, old["limits_ms"][key]) for key, value in limits.items()}
        ratios = []
        for _ in range(2000):
            selected = rng.integers(0, args.blocks, args.blocks)
            ratios.append(statistics.median(sum([grouped["candidate"][i] for i in selected], []))/
                          statistics.median(sum([grouped["baseline"][i] for i in selected], [])))
        report["comparisons"].append({"case": spec["id"], "stats_ms": stats, "limits_ms": limits,
            "median_ratio_block_bootstrap_95": np.quantile(ratios, [.025, .975]).tolist(),
            "passed": all(after[k] <= limit for k, limit in limits.items())})
    for version in identities:
        report["pipeline"][version] = child("--pipeline", version)
        save()
    assert len({value["fingerprint"] for value in report["pipeline"].values()}) == 1
    report["stress"] = child("--stress", "candidate")
    report["passed"] = all(row["passed"] for row in report["comparisons"]) and report["stress"]["released"]
    save()
    print(json.dumps({"comparisons": report["comparisons"], "pipeline": report["pipeline"], "passed": report["passed"]}))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]:
        measure(json.load(sys.stdin))
    elif sys.argv[1:] == ["--pipeline"]:
        pipeline(json.load(sys.stdin))
    elif sys.argv[1:] == ["--stress"]:
        stress(json.load(sys.stdin))
    else:
        main()
