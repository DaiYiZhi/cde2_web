"""Bounded multi-craft production delivery/display diagnostics, via managed WSL.

Each registered case owns a fresh Rail streamer, Dashboard and test browser.
No Operator, persistent plans, commits, capacity changes or adoption are used.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

import orbital_h2 as h2
import orbital_h2_browser as browser_base
import orbital_p1 as p1
from orbital_long_horizon_l1 import observed_child, write_json
from orbital_rail_lifecycle import resources

ROOT = Path(__file__).resolve().parents[2]
DAY = 86400
CASES = [
    dict(id="four-priority-30d", ships=4, all_tracks=False, horizon=30*DAY, samples=4096, preview_samples=4096),
    dict(id="four-all-30d", ships=4, all_tracks=True, horizon=30*DAY, samples=4096, preview_samples=4096),
    dict(id="eight-priority-30d", ships=8, all_tracks=False, horizon=30*DAY, samples=4096, preview_samples=4096),
    dict(id="eight-all-30d", ships=8, all_tracks=True, horizon=30*DAY, samples=4096, preview_samples=4096),
    dict(id="four-mixed-1d-30d", ships=4, all_tracks=True, horizon=30*DAY, samples=8192, preview_samples=4096, mixed=True),
    dict(id="four-all-90d", ships=4, all_tracks=True, horizon=90*DAY, samples=4096, preview_samples=4096),
    dict(id="eight-all-8192-limit", ships=8, all_tracks=True, horizon=30*DAY, samples=8192, preview_samples=8192, expect_budget_rejection=True),
]


def binary_info(payload):
    if len(payload) < 16:
        raise ValueError("truncated future prefix")
    magic, size, offset = struct.unpack_from("<8sII", payload)
    if magic != b"CDE2FT1\0" or size <= 0 or offset < 16+size or offset > len(payload):
        raise ValueError("invalid future payload")
    header = json.loads(payload[16:16+size])
    trails = header["trails"]
    if offset+32*sum(t["count"] for t in trails) != len(payload):
        raise ValueError("future payload size mismatch")
    consumed = 0
    for trail in trails:
        if trail["offset"] != consumed or trail["count"] < 2:
            raise ValueError("non-contiguous or empty future trail")
        consumed += trail["count"]
    return {"trajectory_id": header.get("trajectory_id"), "t0": header["t0"],
            "horizon": header["horizon"], "dt": header["dt"], "bytes": len(payload),
            "trails": [{**t, "first": struct.unpack_from("<d", payload, offset+32*t["offset"])[0],
                        "last": struct.unpack_from("<d", payload, offset+32*(t["offset"]+t["count"]-1))[0]}
                       for t in trails]}


def child_probe(*args):
    os.environ["CDE2_LONG_HORIZON_PROBE"] = str(Path(os.environ["CDE2_MULTI_SCRATCH"])/f"worker-{os.getpid()}.jsonl")
    observed_child(*args)


class Log:
    def __init__(self, path):
        self.file = Path(path).open("x", buffering=65536)
        self.lock = threading.Lock()
        self.size = 0

    def add(self, kind, **fields):
        line = json.dumps(dict(kind=kind, at=time.monotonic(), **fields), allow_nan=False)+"\n"
        with self.lock:
            self.size += len(line)
            if self.size > 64*1024**2:
                raise RuntimeError("diagnostic log exceeded 64 MiB bound")
            self.file.write(line)

    def close(self):
        self.file.close()


def setup(config):
    h2.setup(config)
    os.environ.update(CDE2_DATA_ROOT=str(Path(config["scratch"])/"data"),
                      CDE2_TEMP_ROOT=str(Path(config["scratch"])/"temp"),
                      CDE2_PREDICTION_RAIL_CACHE="0", CDE2_RAIL_GROUPING="single-v1",
                      CDE2_MULTI_SCRATCH=config["scratch"])


def stream(config):
    setup(config)
    from cde2.maneuvers import preview
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.future import ManeuverFuture
    from cde2.maneuvers.service import ManeuverService
    from cde2.runtime.delivery import TCPSink
    from cde2.streams import rails
    log = Log(Path(config["scratch"])/"authority.jsonl")
    preview._child = child_probe
    original_submit = preview.PredictionWorker.submit
    def submit(self, snapshot, request, *args, **kwargs):
        began = time.monotonic()
        job = original_submit(self, snapshot, request, *args, **kwargs)
        log.add("prediction_submit", begin=began, pid=self.process.pid, generation=self.generation,
                request={key:value for key,value in request.items() if key not in {"plan", "_prefix"}})
        return job
    preview.PredictionWorker.submit = submit
    for name in ("advance", "advance_to_boundary"):
        original = getattr(FlightDynamics, name)
        def advance(self, target, *args, _fn=original, _name=name, **kwargs):
            began = time.monotonic()
            result = _fn(self, target, *args, **kwargs)
            log.add("advance", method=_name, begin=began, elapsed_ms=(time.monotonic()-began)*1000,
                    sim_time=float(self.sim.t), target=target)
            return result
        setattr(FlightDynamics, name, advance)
    original_request = ManeuverFuture.request
    def request(self, service, args):
        began = time.monotonic()
        result = original_request(self, service, args)
        log.add("future_request", begin=began, accepted=result, context=service.context_revision,
                samples=args.future_samples, horizon=args.future_horizon,
                budget=args.future_max_points, priorities=args.future_priority_indices,
                indices=self.indices, generation=self.worker.generation if self.worker else None)
        return result
    ManeuverFuture.request = request
    for name in ("handle", "poll"):
        original = getattr(ManeuverService, name)
        def service(self, *args, _fn=original, _name=name, **kwargs):
            began = time.monotonic()
            result = _fn(self, *args, **kwargs)
            log.add("service_"+_name, begin=began, elapsed_ms=(time.monotonic()-began)*1000,
                    request=args[0] if _name == "handle" else None,
                    request_time=args[1] if _name == "handle" and len(args)>1 else None)
            return result
        setattr(ManeuverService, name, service)
    original_write, original_future, original_failure = TCPSink.write, TCPSink.write_future, TCPSink._failure
    def write(self, packet):
        began = time.monotonic()
        result = original_write(self, packet)
        log.add("sink_write", begin=began, elapsed_ms=(time.monotonic()-began)*1000,
                type=packet.get("type"), request_id=packet.get("request_id"), sim_time=packet.get("time"),
                trajectory=packet.get("trajectory"), ok=packet.get("ok"), code=packet.get("code"),
                timings_ms=(packet.get("preview") or packet.get("reference") or {}).get("timings_ms"))
        return result
    def write_future(self, packet, args):
        began = time.monotonic()
        info = binary_info(packet) if isinstance(packet, bytes) else {"json": True}
        result = original_future(self, packet, args)
        log.add("sink_future", begin=began, elapsed_ms=(time.monotonic()-began)*1000, **info)
        return result
    def failure(self, reason):
        with self.lock:
            state = dict(pending_bytes=self.pending_bytes, inflight_bytes=self.inflight_bytes,
                         max_bytes=self.max_bytes, queued_messages=len(self.queue), peak_bytes=self.peak_bytes)
        log.add("tcp_failure", reason=str(reason), **state)
        return original_failure(self, reason)
    TCPSink.write, TCPSink.write_future, TCPSink._failure = write, write_future, failure
    original_close = ManeuverService.close
    ManeuverService.close = lambda self, **kwargs: original_close(self, wait=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        rails.run(rails.parse_args([
            "--input", config["rail"], "--mode", "tcp", "--host", "127.0.0.1", "--port", str(config["port"]),
            "--t-end", "31536000", "--dt-out", str(1/30), "--time-scale", "1", "--realtime",
            "--future-horizon", "0", "--future-wire-format", "binary", "--tcp-delivery", "display",
            "--rail-grouping", "single-v1",
        ]))
    finally:
        log.close()


async def serve(config):
    setup(config)
    from aiohttp import web
    from cde2.dashboard.__main__ import _broadcast_with_grouping
    from cde2.dashboard.feed import StreamCommandChannel, _read_jsonl_socket
    from cde2.dashboard.server import DashboardServer
    from cde2.maneuvers.model import Units
    from cde2.streams.rail_table import RailTable
    from cde2.streams.rails import source_gravity_constant
    from maneuver_preview import plan
    scratch, case = Path(config["scratch"]), config["case"]
    with contextlib.closing(RailTable(Path(config["rail"]))) as table:
        if table.descriptor.to_dict()["sha256"] != config["rail_sha256"]:
            raise ValueError("Rail identity drift")
        # Include the forward fixture seek, observation window and scheduled prefix.
        table.require_coverage(120, 120+config["duration_s"]+case["horizon"]+600)
        units, gravity = Units.from_metadata(table.header), source_gravity_constant(table)
        earth = next(i for i, b in enumerate(table.bodies) if b["body_id"] == "earth")
        count, mass = table.body_count, table.bodies[earth]["mass_kg"]
    dashboard = DashboardServer()
    dashboard._loop = asyncio.get_running_loop()
    channel, latest, errors = StreamCommandChannel(), {}, []
    log = Log(scratch/"feed.jsonl")
    resource_log = Log(scratch/"resources.jsonl")
    grouping = _broadcast_with_grouping(dashboard, gravity)
    def broadcast(packet):
        began = time.monotonic()
        if isinstance(packet, bytes):
            info = binary_info(packet)
            latest["future"] = info
            log.add("future_feed", begin=began, **info)
        else:
            kind = packet.get("type")
            if kind in ("init", "runtime_timing", "maneuver_state"):
                latest[kind] = packet
            if kind == "state":
                latest["time"] = packet["t"]
            value = packet.get("preview") or packet.get("reference") or {}
            log.add("feed", begin=began, type=kind, sim_time=packet.get("t"),
                    request_id=packet.get("request_id"), edit_revision=packet.get("edit_revision"),
                    trajectory=packet.get("trajectory"), ok=packet.get("ok"), code=packet.get("code"),
                    complete=value.get("complete"), coverage=[value.get("coverage_start_s"),value.get("coverage_end_s")],
                    timings_ms=value.get("timings_ms"), points=len(value.get("times_s", [])))
        grouping(packet)
        log.add("grouping", begin=began, elapsed_ms=(time.monotonic()-began)*1000)
    def command(packet):
        if packet.get("command") in {"maneuver.commit", "maneuver.save", "maneuver.load", "maneuver.abort", "runtime_seek", "add_body"}:
            raise ValueError("Outside diagnostic preview/display scope")
        log.add("command", packet=packet)
        return channel.send(packet)
    dashboard.set_command_handler(command)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(35)
    config = {**config, "port": listener.getsockname()[1]}
    child_log = (scratch/"streamer.log").open("x")
    child = subprocess.Popen([sys.executable, __file__, "--stream"], stdin=subprocess.PIPE,
                             stdout=child_log, stderr=child_log, text=True, env={**os.environ,"PYTHONPATH":""})
    child.stdin.write(json.dumps(config)+"\n")
    child.stdin.close()
    connection = reader = runner = sampler = None
    try:
        connection, _ = await asyncio.to_thread(listener.accept)
        connection.settimeout(None)
        channel.attach(connection)
        def read():
            nonlocal connection
            while child.poll() is None:
                current = connection
                try:
                    _read_jsonl_socket(current, broadcast)
                except (OSError, ValueError) as exc:
                    if child.poll() is None:
                        errors.append(repr(exc))
                finally:
                    channel.detach(current)
                    current.close()
                    broadcast({"type":"stream_delivery", "connected":False})
                while child.poll() is None:
                    try:
                        connection, _ = listener.accept()
                        connection.settimeout(None)
                        channel.attach(connection)
                        break
                    except socket.timeout:
                        continue
                    except OSError:
                        return
        listener.settimeout(.5)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        async def until(predicate):
            deadline = time.monotonic()+35
            while not predicate():
                if child.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("stream readiness failure")
                await asyncio.sleep(.02)
        await until(lambda: "init" in latest)
        channel.send({"command":"runtime_timing", "paused":True})
        await until(lambda: latest.get("runtime_timing",{}).get("paused"))
        # Seek forward in the empty disposable fixture before adding craft, so all cases
        # have the same initial epoch despite process-readiness timing jitter.
        channel.send({"command":"runtime_seek", "target_time":120, "pause_after":True})
        await until(lambda: latest.get("time") == 120)
        ships = []
        for i in range(case["ships"]):
            radius = 7e6+i*1e5
            phase = i*math.pi/4
            inclination = (i % 4)*math.pi/12
            v = math.sqrt(6.67430e-11*mass/radius)
            xyz = [radius*math.cos(phase), radius*math.sin(phase)*math.cos(inclination), radius*math.sin(phase)*math.sin(inclination)]
            vel = [-v*math.sin(phase), v*math.cos(phase)*math.cos(inclination), v*math.cos(phase)*math.sin(inclination)]
            body_id = f"multi_ship_{i}"
            packet = dict(command="add_body", body_id=body_id, display_name=f"Multi ship {i+1}", group="ship",
                          frame_body_id="earth", frame_mode="body", frame_idx=earth,
                          radius=10000/units.meters_per_unit, dry_mass_kg=850, fuel_mass_kg=100,
                          **dict(zip(("x","y","z","vx","vy","vz"), [n/units.meters_per_unit for n in xyz+vel])))
            channel.send(packet)
            await until(lambda: body_id in latest["init"].get("maneuver_capabilities",{}).get("target_ids",[]))
            ships.append(dict(id=body_id, idx=count+i, radius_m=radius, phase=phase, inclination=inclination, command=packet))
        raw_plan = plan(False)
        raw_plan.update(body_id=ships[0]["id"], scene_frame=units.frame)
        raw_plan["segments"][0].update(start_s=0, delta_v_m_s=0)
        raw_plan["segments"][0]["direction"] = {"mode":"vector", "frame":"inertial", "vector":[1,0,0]}
        fixture = dict(plan=raw_plan, ships=ships, earth_index=earth, body_count=count+case["ships"],
                       meters_per_unit=units.meters_per_unit, setup_time=latest.get("time"), case=case)
        write_json(scratch/"fixture.json", fixture)
        async def fixture_handler(_):
            return web.json_response(fixture)
        async def status(_):
            return web.json_response(dict(now=time.monotonic(), sim_time=latest.get("time"),
                runtime=latest.get("runtime_timing"), future=latest.get("future"), errors=errors,
                streamer_pid=child.pid, streamer_exit=child.poll(), resource_failure=latest.get("resource_failure")))
        async def start(_):
            if latest.get("started"):
                raise web.HTTPConflict(text="already started")
            latest["started"] = time.monotonic()
            channel.send({"command":"runtime_timing", "paused":False})
            await until(lambda: latest.get("runtime_timing",{}).get("paused") is False)
            marker = dict(at=latest["started"], sim_time=latest.get("time"))
            write_json(scratch/"start.json", marker)
            return web.json_response(marker)
        async def sample():
            while True:
                pids = [child.pid]
                for pid in pids:
                    with contextlib.suppress(FileNotFoundError):
                        pids.extend(int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split())
                rows = [resources(p) for p in set(pids)]
                resource_log.add("sample", streamer_tree=rows, dashboard=resources(os.getpid()))
                rss = sum(h2.rss(p) for p in set(pids))
                if rss > 2*1024**3:
                    latest["resource_failure"] = "owned streamer tree RSS exceeded 2 GiB"
                    child.terminate()
                    return
                await asyncio.sleep(.5)
        app = web.Application()
        app.router.add_get("/ws", dashboard._ws_handler)
        app.router.add_get("/bench/fixture", fixture_handler)
        app.router.add_get("/bench/status", status)
        app.router.add_post("/bench/start", start)
        app.router.add_get("/static/", lambda _: web.FileResponse(Path(config["installation"])/"frontend/index.html"))
        app.router.add_static("/static", Path(config["installation"])/"frontend")
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        sampler = asyncio.create_task(sample())
        print(json.dumps({"url":f"http://127.0.0.1:{runner.addresses[0][1]}"}), flush=True)
        await asyncio.to_thread(sys.stdin.read)
    finally:
        if sampler:
            sampler.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sampler
        if child.poll() is None:
            child.terminate()
        try:
            await asyncio.to_thread(child.wait, 20)
        except subprocess.TimeoutExpired:
            child.kill()
            await asyncio.to_thread(child.wait, 5)
        if connection:
            channel.detach(connection)
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            connection.close()
        listener.close()
        if reader:
            await asyncio.to_thread(reader.join, 3)
        for client in list(dashboard.clients):
            await client.close()
        if runner:
            await runner.cleanup()
        log.close()
        resource_log.close()
        child_log.close()
        write_json(scratch/"cleanup.json", dict(streamer_exit=child.returncode,
                   reader_stopped=reader is None or not reader.is_alive(), errors=errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", type=Path, required=True)
    parser.add_argument("--rail", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--case", choices=[c["id"] for c in CASES])
    parser.add_argument("--skip-case", action="append", default=[], choices=[c["id"] for c in CASES],
                        help="Explicitly omit a completed case when resuming; previous evidence is retained")
    parser.add_argument("--smoke", action="store_true", help="Short tool check; excluded from matrix evidence")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT):
        parser.error("Evidence must be outside source")
    output.mkdir(parents=True, exist_ok=False)
    identity = browser_base.verify(args.installation)[0]
    config = dict(installation=identity["path"], rail=str(args.rail.resolve()), rail_sha256=p1.digest(args.rail),
                  python=sys.executable, duration_s=40, helper=str(Path(__file__)))
    cases = [c for c in CASES if (not args.case or c["id"] == args.case) and c["id"] not in args.skip_case]
    if args.smoke:
        cases = [dict(CASES[0], id="tool-smoke", horizon=3600, samples=256, preview_samples=256)]
        config["duration_s"] = 5
    write_json(output/"registration.json", dict(schema="cde2.long-horizon-multi.v1", cases=cases,
        installation=identity, config=config, runs_per_case=1, omitted_completed_cases=args.skip_case,
        physics="28 immutable Hermite Rail sources, 4/8 massless-gravity craft, native IAS15 single-v1, 1x, 30 Hz",
        orbit="7000+100*i km, phase i*pi/4, inclination (i mod 4)*pi/12, 850 kg dry + 100 kg fuel",
        sequence="seek empty disposable scene forward to t=120 while paused; add craft; unpause; simultaneous future settings and editor preview; 40 s observation; zoom and reference probes",
        endpoints="producer, TCP feed, WS callback, Worker callback, viewer geometry and draw submission; not GPU scanout",
        limits=dict(worker_deadline_s=30, case_supervisor_s=180, streamer_rss_bytes=2*1024**3,
                    raw_browser_heap_bytes=512*1024**2, dom_nodes=50000, log_bytes_per_file=64*1024**2),
        stop="Each case once. Preserve timeouts/budget/backpressure/resource failures. Continue independent cases only after cleanup. No adoption or retries for a pass.",
        excluded=["physical oracle certification", "Jolt collision timing", "3600x runtime", "long-run leak gate", "performance A/B"],
        scripts={p.name:p1.digest(p) for p in (Path(__file__),Path(__file__).with_suffix('.mjs'),
            Path(__file__).with_name('orbital_long_horizon_probe.mjs'),Path(__file__).with_name('orbital_browser_observer.mjs'),
            Path(__file__).with_name('orbital_long_horizon_l1.py'))}))
    exits = []
    for case in cases:
        scratch = output/case["id"]
        scratch.mkdir()
        current = dict(config, case=case, scratch=str(scratch))
        write_json(scratch/"config.json", current)
        # The supervisor owns this session, including its disposable browser and workers.
        with (scratch/"node.stdout.log").open("x") as stdout, (scratch/"node.stderr.log").open("x") as stderr:
            process = subprocess.Popen(["node", str(Path(__file__).with_suffix(".mjs"))], stdin=subprocess.PIPE,
                stdout=stdout, stderr=stderr, text=True, start_new_session=True)
            try:
                process.communicate(json.dumps(current), timeout=180)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(5)
                write_json(scratch/"supervisor-timeout.json", {"seconds":180})
        remaining = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                stat = (proc/'stat').read_text().rsplit(')',1)[1].split()
                if int(stat[2]) == process.pid and stat[0] != 'Z':
                    remaining.append(int(proc.name))
            except (FileNotFoundError, ProcessLookupError):
                pass
        row = dict(case=case["id"], exit=process.returncode, remaining_session_pids=remaining)
        exits.append(row)
        write_json(scratch/"exit.json", row)
        print(json.dumps(row), flush=True)
        if remaining:
            os.killpg(process.pid, signal.SIGTERM)
            raise RuntimeError("owned diagnostic processes remained; matrix stopped")
        result_path = scratch/'result.json'
        if not result_path.exists() or not json.loads(result_path.read_text()).get('input'):
            write_json(output/'aborted-before-workload.json', row)
            break
    write_json(output/"exits.json", exits)


if __name__ == "__main__":
    if "--stream" in sys.argv:
        stream(json.loads(sys.stdin.readline()))
    elif "--serve" in sys.argv:
        asyncio.run(serve(json.loads(sys.stdin.readline())))
    else:
        main()
