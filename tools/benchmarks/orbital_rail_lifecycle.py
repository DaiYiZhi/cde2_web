"""Bounded production-browser Rail lifecycle experiment, via managed WSL exec.

Uses verified immutable installations and an explicitly supplied adopted Rail.
No flight commands, adoption, OS-cache eviction, or production state writes.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

import orbital_h2 as h2
import orbital_h2_browser as browser_base
import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]


def source_gravity_constant_for_display(table):
    from cde2.streams.rails import source_gravity_constant
    return source_gravity_constant(table)


def resources(pid):
    result = {"pid": pid}
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith(("Rss:", "Pss:")):
                key, value, _ = line.split()
                result[key.rstrip(":")+"_kib"] = int(value)
        result["fds"] = len(list(Path(f"/proc/{pid}/fd").iterdir()))
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                result["VmHWM_kib"] = int(line.split()[1])
    except (FileNotFoundError, ProcessLookupError):
        result["exited"] = True
    except PermissionError:
        # A just-killed process can lose /proc access before it disappears.
        # Do not misreport that observation as proof of a completed exit.
        result["unavailable"] = "process_exiting_or_permission"
    return result


def diagnostic_child(config, connection):
    """Diagnostic only: count actual Python Rail reads, including killed scans."""
    h2.setup(config)
    import io
    from cde2.maneuvers import preview
    from cde2.streams import rail_table
    path = Path(config["scratch"])/f"worker-{os.getpid()}.jsonl"
    context = {}
    def log(kind, **values):
        with path.open("a") as out:
            out.write(json.dumps({"kind": kind, "at": time.monotonic(), "pid": os.getpid(),
                                  **context, **values})+"\n")
    original_open, original_table, original_calculate = io.open, rail_table.RailTable, preview.calculate
    class CountedFile:
        def __init__(self, file, name):
            self.file, self.name, self.count = file, name, 0
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return self.file.__exit__(*args)
        def read(self, *args):
            value = self.file.read(*args)
            self.count += len(value)
            log("rail_read", path=self.name, bytes=len(value), total_bytes=self.count)
            return value
        def __getattr__(self, name):
            return getattr(self.file, name)
    def opened(file, *args, **kwargs):
        value = original_open(file, *args, **kwargs)
        if (str(file) == config["rail"] or str(file).startswith(config["cache_root"]+"/")) and args and args[0] == "rb":
            log("rail_open", path=str(file))
            return CountedFile(value, str(file))
        return value
    class Table(original_table):
        def __init__(self, *args, **kwargs):
            began = time.perf_counter()
            super().__init__(*args, **kwargs)
            log("rail_validated", elapsed_ms=(time.perf_counter()-began)*1000,
                path=str(self.path), bytes=self.file_stat[2], sha256=self.descriptor.to_dict()["sha256"])
    def calculate(snapshot, request, **kwargs):
        context.update(request_id=request.get("request_id"), generation=request.get("_generation"))
        log("calculate_begin")
        value = original_calculate(snapshot, request, **kwargs)
        log("calculate_end", timings_ms=value.get("timings_ms"),
            trajectory_cache_hit=value.get("trajectory_cache_hit"), resource=resources(os.getpid()))
        return value
    io.open, rail_table.RailTable, preview.calculate = opened, Table, calculate
    preview._child(connection)


def scene(config):
    import rebound
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.native import NativeContext
    from cde2.streams.rail_table import RailTable
    from cde2.streams.rails import gravity_sources, source_gravity_constant
    table = RailTable(Path(config["rail"]))
    assert table.descriptor.to_dict()["sha256"] == config["rail_sha256"]
    units = Units.from_metadata(table.header)
    earth = next(i for i, b in enumerate(table.bodies) if b["body_id"] == "earth")
    state = list(table.sample(0)[earth])
    state[0] += 7e6/units.meters_per_unit
    state[4] += math.sqrt(6.67430e-11*table.bodies[earth]["mass_kg"]/7e6)/units.meters_per_unit
    sim = rebound.Simulation()
    sim.G, sim.integrator, sim.rand_seed = 0, "ias15", 17
    sim.add(**dict(zip(("x", "y", "z", "vx", "vy", "vz"), state)))
    core = NativeContext(sim)
    core.configure_rail(table, source_gravity_constant(table), gravity_sources(table), 0.)
    flight = FlightDynamics(sim, units, {"ship": 0}, native=core, external_state=core.external_state)
    flight.register("ship", 0, 850., 100.)
    frozen = {**flight.snapshot(), "rail": {"path": str(table.path), "softening": 0,
              "descriptor": table.descriptor.to_dict()},
              "render_indices": {**{b["body_id"]: i for i, b in enumerate(table.bodies)}, "ship": table.body_count}}
    bodies, states = [], []
    for i, (body, values) in enumerate(zip(table.bodies, table.sample(0))):
        bodies.append({"idx": i, "id": body["body_id"], "body_id": body["body_id"],
                       "m": body["mass_kg"], "r": body.get("radius", 0),
                       "tags": {"group": "planet"}})
        states.append({"idx": i, **dict(zip(("x", "y", "z", "vx", "vy", "vz"),
                                             values))})
    index = table.body_count
    bodies.append({"idx": index, "id": "ship", "body_id": "ship", "m": 0, "r": 10000/units.meters_per_unit,
                   "tags": {"group": "ship", "parent": "earth"}})
    states.append({"idx": index, **dict(zip(("x", "y", "z", "vx", "vy", "vz"),
                                           state))})
    return flight, frozen, table, bodies, states, earth


async def serve(config):
    h2.setup(config)
    from aiohttp import web
    from cde2.dashboard.server import DashboardServer
    from cde2.maneuvers import preview
    from cde2.maneuvers.service import ManeuverService
    from maneuver_preview import plan
    os.environ["CDE2_DATA_ROOT"] = str(Path(config["scratch"])/"data")
    os.environ["CDE2_RAIL_CACHE_ROOT"] = config["cache_root"]
    if config["diagnostic"]:
        preview._child = functools.partial(diagnostic_child, config)
    flight, frozen, table, bodies, states, earth = scene(config)
    service = ManeuverService(lambda: flight, end_time=20000, snapshot=lambda: frozen)
    raw_plan = plan(False)
    raw_plan["scene_frame"] = flight.units.frame
    rows, events, workers = {}, [], {}
    dashboard = DashboardServer()
    dashboard._loop = asyncio.get_running_loop()
    def worker_state():
        worker = service.worker
        if worker is None:
            return None
        if id(worker) not in workers:
            workers[id(worker)] = {"worker": worker, "pid": worker.process.pid}
        return {"pid": workers[id(worker)]["pid"], "generation": worker.generation, "closed": worker.closed}
    def event(kind, **values):
        events.append({"kind": kind, "at": time.monotonic(), "worker": worker_state(), **values})
    def publish(packet):
        row = rows.get(packet.get("request_id"))
        began = time.perf_counter()
        dashboard.broadcast(packet)
        if row is not None:
            row["broadcast_cpu_ms"] += (time.perf_counter()-began)*1000
            if not packet.get("queued"):
                row["packets"].append(packet)
                if not packet.get("progress"):
                    row["final_broadcast_ms"] = (time.perf_counter()-row["started"])*1000
                    value = packet.get("preview", packet.get("reference", {}))
                    row["worker_timings_ms"] = value.get("timings_ms")
                    event("terminal", request_id=packet["request_id"], ok=packet["ok"], code=packet.get("code"))
    def command(packet):
        name = packet.get("command")
        if name == "future_settings":
            return False
        if name == "runtime_timing":
            assert packet["paused"] is True
            dashboard.broadcast({"type": "runtime_timing", "ok": True, "paused": True,
                                 "time_scale": 1, "output_fps": 30, "dt_out": 1/30})
            return True
        assert name in {"maneuver.status", "maneuver.preview", "maneuver.reference", "maneuver.cancel_preview"}, packet
        if name in {"maneuver.preview", "maneuver.reference"}:
            rows[packet["request_id"]] = {"request": packet, "started": time.perf_counter(),
                "handle_cpu_ms": 0., "poll_cpu_ms": 0., "broadcast_cpu_ms": 0., "packets": []}
        event("command", request=packet, pending=service.pending[1]["request_id"] if service.pending else None,
              delivery=service.delivery[1]["request_id"] if service.delivery else None)
        began = time.perf_counter()
        ack = service.handle(packet, 0)
        if packet["request_id"] in rows:
            rows[packet["request_id"]]["handle_cpu_ms"] += (time.perf_counter()-began)*1000
        event("handled", request_id=packet["request_id"], ack=ack)
        if ack:
            publish(ack)
        return True
    dashboard.set_command_handler(command)
    dashboard.broadcast({"type": "init", "G": source_gravity_constant_for_display(table), "units": table.header["units"],
                         "position_scale": 1, "radius_scale": 1, "bodies": bodies, **service.capabilities()})
    dashboard.broadcast({"type": "state", "t": 0, "bodies": states})
    dashboard.broadcast({"type": "runtime_timing", "ok": True, "paused": True,
                         "time_scale": 1, "output_fps": 30, "dt_out": 1/30})
    dashboard.broadcast(service.state_packet())
    async def polling():
        while True:
            active = service.pending[1]["request_id"] if service.pending else None
            began = time.perf_counter()
            packets = service.poll()
            if active:
                rows[active]["poll_cpu_ms"] += (time.perf_counter()-began)*1000
            for packet in packets:
                publish(packet)
            await asyncio.sleep(.001)
    async def fixture(_):
        return web.json_response({"plan": raw_plan, "ship_index": table.body_count, "earth_index": earth,
                                  "meters_per_unit": flight.units.meters_per_unit})
    async def evidence(request):
        row = rows[request.match_info["request"]]
        assert "final_broadcast_ms" in row
        value = browser_base.assembled(row["packets"])
        result = {k: v for k, v in row.items() if k not in {"packets", "started"}}
        result.update(fingerprint=h2.fingerprint(value), worker=worker_state(),
            points=len(value["times_s"]), complete=value.get("complete"),
            timings_ms=value.get("timings_ms"), trajectory_cache_hit=value.get("trajectory_cache_hit"),
            prefix_cache_hit=value.get("prefix_cache_hit"),
            resource=resources(worker_state()["pid"]))
        row["packets"].clear()
        row["summary"] = result
        return web.json_response(result)
    async def control(request):
        action = request.match_info["action"]
        event("control", action=action)
        if action == "crash":
            assert service.worker and not service.worker.closed
            service.worker.process.kill()
            # The timed request starts after a confirmed death. kill() only
            # sends a signal; a request during teardown may correctly fail
            # with prediction_crashed instead of exercising worker rebuild.
            await asyncio.to_thread(service.worker.process.join, 2.)
            assert not service.worker.process.is_alive(), "Owned worker did not exit within 2 s"
        elif action == "timeout":
            assert service.pending
            service.pending[0].deadline = time.monotonic()-1
        elif action == "resources":
            pass
        else:
            raise ValueError(action)
        return web.json_response({"worker": worker_state(), "resources": [resources(w["pid"]) for w in workers.values()]})
    async def index_page(_):
        return web.FileResponse(Path(config["installation"])/"frontend/index.html")
    app = web.Application()
    app.router.add_get("/ws", dashboard._ws_handler)
    app.router.add_get("/bench/fixture", fixture)
    app.router.add_get("/bench/evidence/{request}", evidence)
    app.router.add_post("/bench/control/{action}", control)
    app.router.add_get("/static/", index_page)
    app.router.add_static("/static", Path(config["installation"])/"frontend")
    runner, task = web.AppRunner(app), None
    try:
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        task = asyncio.create_task(polling())
        print(json.dumps({"url": f"http://127.0.0.1:{runner.addresses[0][1]}"}), flush=True)
        await asyncio.to_thread(sys.stdin.read)
        assert flight.sim.t == 0 and flight.crafts["ship"].fuel_mass_kg == 100 and not flight.executions
    finally:
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for client in list(dashboard.clients):
            await client.close()
        await runner.cleanup()
        event("drain", resource=[resources(w["pid"]) for w in workers.values()], service_resource=resources(os.getpid()))
        service.close(wait=True)
        for w in workers.values():
            w["worker"].close(wait=True)
        event("closed", resource=[resources(w["pid"]) for w in workers.values()])
        table.close()
        Path(config["scratch"], "service.json").write_text(json.dumps({"events": events,
            "cache_files": [{"path": str(p), "bytes": p.stat().st_size,
                             "mode": oct(p.stat().st_mode & 0o777)}
                            for p in Path(config["cache_root"]).rglob("*") if p.is_file()],
            "rows": {k: {a: b for a, b in v.items() if a not in {"packets", "started"}} for k, v in rows.items()}}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-installation", type=Path, required=True)
    parser.add_argument("--candidate-installation", type=Path)
    parser.add_argument("--rail", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--blocks", type=int, default=1)
    parser.add_argument("--start-block", type=int, default=0,
                        help="Resume only whole pairs into a new evidence directory, preserving AB/BA order")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--large-repeats", type=int, default=3)
    parser.add_argument("--recovery-repeats", type=int, default=3)
    parser.add_argument("--diagnostic", action="store_true")
    args = parser.parse_args()
    if not 0 <= args.start_block < args.blocks:
        parser.error("start-block must be in [0, blocks)")
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) and not output.is_relative_to(ROOT/"temp/reports"):
        parser.error("Evidence must be external or in managed temp/reports")
    output.mkdir(parents=True, exist_ok=False)
    identities = {"baseline": browser_base.verify(args.baseline_installation)[0]}
    if args.candidate_installation:
        identities["candidate"] = browser_base.verify(args.candidate_installation)[0]
    rail_sha = p1.digest(args.rail)
    report = {"installations": identities, "rail": str(args.rail), "rail_sha256": rail_sha,
        "diagnostic": args.diagnostic, "blocks": args.blocks, "start_block": args.start_block, "repeats": args.repeats,
        "large_repeats": args.large_repeats, "recovery_repeats": args.recovery_repeats,
        "scripts": {p.name: p1.digest(p) for p in (Path(__file__), Path(__file__).with_suffix(".mjs"))},
        "environment": {"platform": platform.platform(), "affinity": sorted(os.sched_getaffinity(0)),
                        "threads": {k: os.environ.get(k) for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")}},
        "runs": []}
    (output/"registration.json").write_text(json.dumps(report, indent=2))
    for block in range(args.start_block, args.blocks):
        for version in list(identities)[::1 if block % 2 == 0 else -1]:
            scratch = output/f"{block:02d}-{version}"
            scratch.mkdir()
            config = {"installation": identities[version]["path"], "rail": str(args.rail),
                "rail_sha256": rail_sha, "scratch": str(scratch), "python": sys.executable,
                "cache_root": str(ROOT.parent/"diagnostics"/output.name/scratch.name/"rail-cache"),
                "diagnostic": args.diagnostic, "repeats": args.repeats,
                "large_repeats": args.large_repeats, "recovery_repeats": args.recovery_repeats}
            run = subprocess.run(["node", str(Path(__file__).with_suffix(".mjs"))], input=json.dumps(config),
                text=True, capture_output=True, timeout=180+args.repeats*45+args.recovery_repeats*10)
            (scratch/"stdout.log").write_text(run.stdout)
            (scratch/"stderr.log").write_text(run.stderr)
            report["runs"].append({"block": block, "version": version, "exit": run.returncode,
                "result": json.loads((scratch/"result.json").read_text()) if (scratch/"result.json").exists() else None})
            (output/"report.json").write_text(json.dumps(report, indent=2))
            print(json.dumps({"block": block, "version": version, "exit": run.returncode}), flush=True)
            if run.returncode:
                raise RuntimeError(run.stderr[-6000:])


if __name__ == "__main__":
    if "--serve" in sys.argv:
        asyncio.run(serve(json.loads(sys.stdin.readline())))
    else:
        main()
