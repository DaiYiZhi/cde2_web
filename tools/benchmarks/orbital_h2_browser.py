"""Paired frozen-H2 browser diagnostic; run via the managed Windows WSL runner.

Serves each verified installation's production assets unchanged. The isolated
Dashboard talks to its real native prediction service on the frozen H2 snapshot.
This deliberately excludes a running streamer, Jolt, and continuous telemetry.
It is a diagnostic, never a replacement for the public build/test gate.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

import orbital_h2 as h2
import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]


def verify(path):
    identity = p1.verify_installation(Path(path))
    root = Path(identity["path"])
    manifest = json.loads((root / "runtime-manifest.json").read_text())
    expected = {r["path"] for r in manifest["files"]} | {"runtime-manifest.json"}
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if actual != expected or any(p.is_symlink() for p in root.rglob("*")):
        raise ValueError("Unexpected installation files or symlinks")
    return identity, {r["path"]: r["sha256"] for r in manifest["files"] if r["path"].startswith("frontend/")}


def assembled(packets):
    """Outside the timed interval: compare every FP64 and semantic output field."""
    times, kinds, tracks, velocities = [], [], {}, {}
    final = None
    for packet in packets:
        if packet.get("queued"):
            continue
        if not packet["ok"]:
            raise ValueError(packet)
        value = packet.get("preview", {})
        descriptor = packet.get("trajectory", {})
        if descriptor.get("kind") == "chunk":
            assert descriptor["start_index"] == len(times)
            times.extend(value["times_s"])
            kinds.extend(value.get("sample_kinds", []))
            for target, field in ((tracks, "tracks_m"), (velocities, "velocities_m_s")):
                for body, points in value[field].items():
                    target.setdefault(body, []).extend(points)
        if descriptor.get("kind") == "final":
            assert descriptor["total_points"] == len(times)
            final = {**value, "times_s": times, "sample_kinds": kinds,
                     "tracks_m": tracks, "velocities_m_s": velocities}
    assert final is not None
    return final


async def serve(config):
    h2.setup(config)
    from aiohttp import web
    from cde2.dashboard.server import DashboardServer
    from cde2.maneuvers.service import ManeuverService
    from maneuver_preview import scene, plan

    scratch = Path(config["scratch"])
    os.environ["CDE2_DATA_ROOT"] = str(scratch / "data")
    flight, source, table = scene(scratch, config["spec"]["rail"])
    service = ManeuverService(lambda: flight, end_time=20000, snapshot=source)
    raw_plan = plan(True)
    rows = {}
    measured = set()
    forbidden = []
    dashboard = DashboardServer()
    dashboard._loop = asyncio.get_running_loop()

    def publish(packet):
        row = rows.get(packet.get("request_id"))
        began = time.perf_counter()
        dashboard.broadcast(packet)
        end = time.perf_counter()
        if row is not None:
            row["broadcast_cpu_ms"] += (end - began) * 1000
            if packet.get("preview"):
                row.setdefault("first_broadcast_ms", (end - row["started"]) * 1000)
                if not packet.get("progress"):
                    row["final_broadcast_ms"] = (end - row["started"]) * 1000
                # Keep the original packets. No hash, copy, or extra JSON in timing.
                row["packets"].append(packet)

    def command(packet):
        name = packet.get("command", "")
        if name == "future_settings":
            # The frozen fixture has no autonomous future producer. Preserve
            # the command/negative ACK; do not silently start another workload.
            return False
        if name == "runtime_timing":
            assert packet.get("paused") is True
            dashboard.broadcast({"type": "runtime_timing", "ok": True, "paused": True,
                                 "time_scale": 1, "output_fps": 30, "dt_out": 1 / 30})
            return True
        if name not in {"maneuver.status", "maneuver.preview", "maneuver.reference", "maneuver.cancel_preview"}:
            forbidden.append(packet)
            raise ValueError("Read-only prediction benchmark rejects flight/persistence commands")
        row = None
        if name == "maneuver.preview":
            row = rows[packet["request_id"]] = {"request": packet, "started": time.perf_counter(),
                "handle_cpu_ms": 0., "poll_cpu_ms": 0., "broadcast_cpu_ms": 0., "packets": []}
        began = time.perf_counter()
        ack = service.handle(packet, 0)
        if row is not None:
            row["handle_cpu_ms"] += (time.perf_counter() - began) * 1000
        if ack:
            publish(ack)
        return True

    dashboard.set_command_handler(command)
    # Catalog/state is fixed visualization metadata; physics comes only from scene().
    bodies = [{"idx": 0, "id": "earth", "body_id": "earth", "m": 5.972168e24,
               "r": 6371000, "tags": {"group": "planet"}}]
    states = [{"idx": 0, "x": 0, "y": 0, "z": 0, "vx": 0, "vy": 0, "vz": 0}]
    for i in range(1, config["spec"]["rail"]):
        bodies.append({"idx": i, "id": f"source_{i}", "body_id": f"source_{i}",
                       "m": 1e22, "r": 1e5, "tags": {"group": "planet"}})
        states.append({"idx": i, "x": 1e9*i, "y": 2e8*i, "z": 0, "vx": 0, "vy": 0, "vz": 0})
    index = len(bodies)
    bodies.append({"idx": index, "id": "ship", "body_id": "ship", "m": 0,
                   "r": 10000, "tags": {"group": "ship", "parent": "earth"}})
    states.append({"idx": index, "x": 7000000, "y": 0, "z": 0, "vx": 0, "vy": 7546.053, "vz": 0})
    dashboard.broadcast({"type": "init", "G": 6.6743e-11, "units": {"position": "m", "velocity": "m/s"},
                         "position_scale": 1, "radius_scale": 1, "bodies": bodies, **service.capabilities()})
    dashboard.broadcast({"type": "state", "t": 0, "bodies": states})
    dashboard.broadcast({"type": "runtime_timing", "ok": True, "paused": True,
                         "time_scale": 1, "output_fps": 30, "dt_out": 1/30})
    dashboard.broadcast(service.state_packet())

    async def polling():
        while True:
            pending_ids = [key for key, row in rows.items() if "final_broadcast_ms" not in row]
            began = time.perf_counter()
            packets = service.poll()
            elapsed = (time.perf_counter() - began) * 1000
            if len(pending_ids) == 1:
                rows[pending_ids[0]]["poll_cpu_ms"] += elapsed
            for packet in packets:
                publish(packet)
            await asyncio.sleep(.001)

    async def evidence(request):
        key = request.match_info["request"]
        row = rows[key]
        assert "final_broadcast_ms" in row
        value = assembled(row["packets"])
        result = {k: v for k, v in row.items() if k not in {"packets", "started"}}
        result.update(fingerprint=h2.fingerprint(value), points=len(value["times_s"]),
            body_ids=list(value["tracks_m"]), required_ids=list(value["velocities_m_s"]),
            event_times=[e["time_s"] for e in value.get("trajectory_events", [])],
            node_ids=[n["segment_id"] for n in value["nodes"]],
            node_revisions=[n["revision"] for n in value["nodes"]],
            crafts=value["crafts"], worker_timings_ms=value.get("timings_ms"),
            prefix_cache_hit=value.get("prefix_cache_hit"), trajectory_cache_hit=value.get("trajectory_cache_hit"),
            coverage=[value.get("coverage_start_s"), value.get("coverage_end_s")],
            sampling_kind=value.get("sampling_kind"), complete=value.get("complete"),
            chunk_count=sum(p.get("trajectory", {}).get("kind") == "chunk" for p in row["packets"]))
        measured.add(key)
        # Retain one full output per independent block, after measurement.
        canonical = scratch / "canonical-output.json"
        if not canonical.exists():
            with canonical.open("x") as stream:
                json.dump(value, stream, allow_nan=False)
        row["packets"].clear()
        return web.json_response(result)

    async def fixture(_):
        return web.json_response({"plan": raw_plan, "ship_index": index})

    async def index_page(_):
        return web.FileResponse(Path(config["installation"]) / "frontend/index.html")

    app = web.Application()
    app.router.add_get("/ws", dashboard._ws_handler)
    app.router.add_get("/bench/fixture", fixture)
    app.router.add_get("/bench/evidence/{request}", evidence)
    app.router.add_get("/static/", index_page)
    app.router.add_static("/static", Path(config["installation"]) / "frontend")
    runner = web.AppRunner(app)
    task = None
    try:
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        task = asyncio.create_task(polling())
        print(json.dumps({"url": f"http://127.0.0.1:{runner.addresses[0][1]}"}), flush=True)
        await asyncio.to_thread(sys.stdin.read)
        assert not forbidden and flight.sim.t == 0 and flight.crafts["ship"].fuel_mass_kg == 100 and not flight.executions, {
            "forbidden": forbidden, "time": flight.sim.t, "craft": flight.crafts["ship"]}
    finally:
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for client in list(dashboard.clients):
            await client.close()
        await runner.cleanup()
        service.close(wait=True)
        if table:
            table.close()


def stats(values):
    return {"n": len(values), "median": statistics.median(values),
            "p95": sorted(values)[max(0, int(len(values)*.95+.999)-1)], "max": max(values)}


def summarize(report):
    import numpy as np
    rng = np.random.default_rng(20261009)
    comparisons = []
    for spec in report["cases"]:
        runs = [r for r in report["runs"] if r["case"] == spec["id"]]
        grouped = {v: [r["rows"][1:] for r in runs if r["version"] == v] for v in ("baseline", "candidate")}
        fields = list(grouped["baseline"][0][0]["metrics_ms"])
        before, after = {k: stats([r["metrics_ms"][k] for b in grouped["baseline"] for r in b]) for k in fields}, {
            k: stats([r["metrics_ms"][k] for b in grouped["candidate"] for r in b]) for k in fields}
        intervals = {}
        for key in ("first_frame_ms", "full_frame_ms", "first_geometry_ms", "full_geometry_ms"):
            ratios = []
            for _ in range(2000):
                selected = rng.integers(0, len(grouped["baseline"]), len(grouped["baseline"]))
                ratios.append(statistics.median([r["metrics_ms"][key] for i in selected for r in grouped["candidate"][i]]) /
                              statistics.median([r["metrics_ms"][key] for i in selected for r in grouped["baseline"][i]]))
            intervals[key] = np.quantile(ratios, [.025, .975]).tolist()
        comparisons.append({"case": spec["id"], "baseline_ms": before, "candidate_ms": after,
            "ratio_block_bootstrap_95": intervals,
            "cold": {v: [r["rows"][0]["metrics_ms"] for r in runs if r["version"] == v] for v in grouped}})
    return comparisons


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-service-report", type=Path, required=True)
    parser.add_argument("--baseline-installation", type=Path)
    parser.add_argument("--candidate-installation", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory under managed temp/reports or outside source")
    parser.add_argument("--blocks", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=25)
    parser.add_argument("--smoke", action="store_true", help="Development only; never a performance conclusion")
    args = parser.parse_args()
    if not args.smoke and (args.blocks < 8 or args.blocks % 2 or args.repeats < 25):
        parser.error("Use at least 8 balanced blocks and 25 warm repetitions")
    if args.blocks < 1 or args.repeats < 1:
        parser.error("Counts must be positive")
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) and not output.is_relative_to((ROOT / "temp/reports").resolve()):
        parser.error("Generated evidence cannot be written into source")
    output.mkdir(parents=True, exist_ok=False)
    frozen = json.loads(args.frozen_service_report.read_text())
    if p1.digest(Path(__file__).with_name("maneuver_preview.py")) != frozen["fixture_sha256"]:
        raise ValueError("Frozen H2 scene helper changed")
    identities, assets = {}, {}
    for version in ("baseline", "candidate"):
        path = getattr(args, version + "_installation") or frozen["installations"][version]["path"]
        identities[version], assets[version] = verify(path)
        for key in ("manifest_sha256", "runtime_digest"):
            assert identities[version][key] == frozen["installations"][version][key]
    assert assets["baseline"] == assets["candidate"], "Frontend assets differ: expand interpretation before measuring"
    report = {"schema": "cde2.orbital-h2-browser.v1", "installations": identities,
        "frozen_service_report_sha256": p1.digest(args.frozen_service_report),
        "frontend_assets": assets["baseline"], "cases": [s for s in h2.CASES if s.get("main")],
        "fixture_sha256": {name: p1.digest(Path(__file__).with_name(name)) for name in (
            "orbital_h2_browser.py", "orbital_h2_browser.mjs", "orbital_h2.py", "maneuver_preview.py")},
        "machine": {"platform": platform.platform(), "python": platform.python_version(),
            "cpu": next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")),
            "affinity": sorted(os.sched_getaffinity(0)), "threads": {k: os.environ.get(k) for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")}},
        "source_manifest_sha256": p1.digest(ROOT.parent / "source-manifest.json"),
        "smoke": args.smoke, "blocks": args.blocks, "warm_repeats": args.repeats,
        "scope": "Real button -> production Dashboard WS -> frozen real service/native worker -> production browser Worker/store/overlay; no live streamer/Jolt/telemetry. Frame is next-rAF opportunity, not GPU scanout.",
        "runs": [], "comparisons": [], "passed": False}
    def save():
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    save()
    try:
        for spec in report["cases"]:
            for block in range(args.blocks):
                order = ["baseline", "candidate"] if block % 2 == 0 else ["candidate", "baseline"]
                pair = []
                for version in order:
                    scratch = output / f"{spec['id']}-{block}-{version}"
                    scratch.mkdir()
                    config = {"installation": identities[version]["path"], "spec": spec,
                              "scratch": str(scratch), "repeats": args.repeats, "python": sys.executable}
                    with (scratch / "driver.log").open("x") as log:
                        result = subprocess.run(["node", str(Path(__file__).with_suffix(".mjs"))],
                            input=json.dumps(config), text=True, stdout=log, stderr=subprocess.STDOUT, timeout=300)
                    if result.returncode:
                        raise RuntimeError(f"Browser block failed: {scratch / 'driver.log'}")
                    measured = json.loads((scratch / "result.json").read_text())
                    original = {row["fingerprint"] for run in frozen["runs"]
                                if run["case"] == spec["id"] and run["version"] == version
                                for row in [run["cold"], *run["rows"]]}
                    assert len(original) == 1
                    assert all(row["server"]["fingerprint"] in original for row in measured["rows"]), "Frozen H2 output changed"
                    report["runs"].append({"case": spec["id"], "block": block, "version": version, **measured})
                    pair.append(measured)
                    save()
                for a, c in zip(pair[0]["rows"], pair[1]["rows"]):
                    assert a["server"]["fingerprint"] == c["server"]["fingerprint"], "Output bits/semantics differ"
                    assert a["request_normalized"] == c["request_normalized"], "Input/revision differs"
                    assert a["display"] == c["display"], "Displayed geometry/semantics differ"
                assert pair[0]["edit_guard"] == pair[1]["edit_guard"], "Numeric-edit revision semantics differ"
                print(json.dumps({"case": spec["id"], "block": block, "paired_equal": True}), flush=True)
        report["comparisons"] = summarize(report)
        # Verify the immutable payloads again after measurement.
        for identity in identities.values():
            assert verify(identity["path"])[0] == identity
        report["passed"] = True
    except BaseException as exc:
        report["failure"] = repr(exc)
        raise
    finally:
        save()
    print(json.dumps({"report": str(output / "report.json"), "passed": report["passed"], "smoke": args.smoke}))


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        asyncio.run(serve(json.loads(sys.stdin.readline())))
    else:
        main()
