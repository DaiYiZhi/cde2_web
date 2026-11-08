"""One cold 30-day preview and future production-producer diagnostic.

Uses verified installed code, the same frozen Rail snapshot, real prediction
workers and service chunk delivery. No TCP, Dashboard, browser or live ticking
is measured. Scalar probes are bounded; a failed request is never a latency.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
PROFILE = {
    "schema": "cde2.long-horizon-l1-profile.v1", "horizon_s": 2592000, "samples": 8192,
    "start_s": 0, "scene_end_s": 31536000, "ship": "l1_ship", "reference": "earth",
    "radius_m": 7000000, "dry_mass_kg": 850, "fuel_mass_kg": 100,
    "future_max_points": 24000, "request_deadline_s": 30, "poll_interval_s": .005,
    "case_supervisor_s": 90, "process_group_rss_cap_bytes": 2*1024**3,
    "probe_rows": 128, "probe_bytes": 262144, "probe_period_s": .5,
    "preview_node": "zero delta-v impulse at t=0; one continuous semantic event",
    "cases": ["preview", "future"], "runs_per_case": 1,
    "scope": "producer diagnostic, no TCP/browser/ticking or performance adoption",
}


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as output:
        output.write(json.dumps(value, indent=2, allow_nan=False)+"\n")


def setup(installation, scratch):
    sys.path.insert(0, str(Path(installation)/"python"))
    os.environ.update(CDE2_FLIGHT_BACKEND="native",
                      CDE2_FLIGHT_CORE=str(Path(installation)/"python/cde2/maneuvers/libcde2_flight_core.so"),
                      CDE2_DATA_ROOT=str(Path(scratch)/"data"), CDE2_TEMP_ROOT=str(Path(scratch)/"temp"),
                      CDE2_PREDICTION_RAIL_CACHE="0", CDE2_RAIL_GROUPING="single-v1")


class PreviewSummary:
    """Validate contiguous service output without retaining trajectories."""
    def __init__(self, request_id, bodies, samples, start, end):
        self.request_id, self.bodies = request_id, set(bodies)
        self.samples, self.start, self.end = samples, start, end
        self.count = self.sequence = 0
        self.first = self.last = self.generation = None
        self.done = False

    def add(self, packet):
        if self.done or packet.get("request_id") != self.request_id or not packet.get("ok"):
            raise ValueError("unexpected, failed or post-terminal preview packet")
        descriptor = packet["trajectory"]
        if descriptor["sequence"] != self.sequence or set(descriptor["body_ids"]) != self.bodies:
            raise ValueError("chunk sequence/entity mismatch")
        if self.generation is not None and descriptor["generation"] != self.generation:
            raise ValueError("mixed prediction generation")
        self.generation = descriptor["generation"]
        value = packet["preview"]
        if descriptor["kind"] == "chunk":
            times = value["times_s"]
            if descriptor["start_index"] != self.count or not times:
                raise ValueError("missing/duplicate/empty chunk")
            if any(not math.isfinite(t) for t in times) or any(b <= a for a, b in zip(times, times[1:])):
                raise ValueError("invalid output time grid")
            if self.last is not None and times[0] <= self.last:
                raise ValueError("overlapping chunk coverage")
            tracks = value["tracks_m"]
            if set(tracks) != self.bodies or any(len(points) != len(times) for points in tracks.values()):
                raise ValueError("missing body positions")
            if any(len(point) != 3 or not all(math.isfinite(v) for v in point)
                   for points in tracks.values() for point in points):
                raise ValueError("invalid FP64 positions")
            self.first = times[0] if self.first is None else self.first
            self.last = times[-1]
            self.count += len(times)
            self.sequence += 1
        elif descriptor["kind"] == "final":
            if (not value["complete"] or self.count != self.samples or descriptor["total_points"] != self.samples
                    or self.first != self.start or self.last != self.end
                    or value["coverage_end_s"] != self.end or descriptor["coverage"] != [self.start, self.end]):
                raise ValueError("terminal does not cover original request")
            self.done = True
        else:
            raise ValueError("unknown chunk kind")


def future_summary(payload, expected_ids, samples, start, end):
    """Decode actual CDE2FT1 bounds and all FP64 points; no product re-encoding."""
    if len(payload) < 16:
        raise ValueError("truncated future prefix")
    magic, header_size, offset = struct.unpack_from("<8sII", payload)
    if magic != b"CDE2FT1\0" or not 0 < header_size <= 4*1024**2 or offset < 16+header_size or offset > len(payload):
        raise ValueError("invalid future header")
    header = json.loads(payload[16:16+header_size])
    trails = header["trails"]
    if len(trails) != len(expected_ids) or {t["id"] for t in trails} != set(expected_ids):
        raise ValueError("future output entities differ from admission")
    consumed = 0
    for trail in trails:
        if trail["offset"] != consumed or trail["count"] != samples:
            raise ValueError("future count/offset mismatch")
        previous = None
        for i in range(samples):
            pos = offset+32*(consumed+i)
            if pos+32 > len(payload):
                raise ValueError("truncated future data")
            point = struct.unpack_from("<4d", payload, pos)
            if not all(math.isfinite(v) for v in point) or (previous is not None and point[0] <= previous):
                raise ValueError("invalid future FP64 point/grid")
            if (i == 0 and point[0] != start) or (i == samples-1 and point[0] != end):
                raise ValueError("future was clipped relative to original horizon")
            previous = point[0]
        consumed += samples
    if offset+consumed*32 != len(payload) or header["t0"] != start or header["horizon"] != end-start:
        raise ValueError("future payload size/horizon mismatch")
    metadata = {key: header.get(key) for key in ("t0", "horizon", "dt", "source", "sampling_kind", "trajectory_id")}
    return {"points": consumed, "body_ids": [t["id"] for t in trails], "metadata": metadata,
            "events": len(header.get("trajectory_events", [])),
            "payload_bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}


def observed_child(connection, snapshot=None, request=None):
    """Spawn target wraps installed functions; does not edit the installation."""
    from cde2.maneuvers import preview
    from cde2.maneuvers.dynamics import FlightDynamics
    original_calculate, original_restore = preview.calculate, preview.restore
    original_advance = FlightDynamics.advance_to_boundary
    state = {"flight": None, "calls": 0, "rows": 0, "bytes": 0, "overhead_ms": 0., "last_emit": 0.}
    log = open(os.environ["CDE2_LONG_HORIZON_PROBE"], "x", buffering=1)

    def record(kind, **values):
        mark = time.perf_counter()
        flight = state["flight"]
        row = {"kind": kind, "at": time.monotonic(), "pid": os.getpid(), "boundary_calls": state["calls"],
               "sim_time_s": float(flight.sim.t) if flight else None,
               "native": flight.native.metrics() if flight and flight.native else None, **values}
        line = json.dumps(row, allow_nan=False)+"\n"
        if state["rows"] >= PROFILE["probe_rows"] or state["bytes"]+len(line.encode()) > PROFILE["probe_bytes"]:
            raise RuntimeError("bounded diagnostic probe overflow")
        log.write(line)
        state["rows"] += 1
        state["bytes"] += len(line.encode())
        state["last_emit"] = time.monotonic()
        state["overhead_ms"] += (time.perf_counter()-mark)*1000

    def restore(*args, **kwargs):
        value = original_restore(*args, **kwargs)
        state["flight"] = value[0]  # One existing isolated workspace, no trajectory copy.
        if value[0].native is not None:
            # Enable existing scalar native counters without requesting the
            # growing accepted_intervals/recomputed_intervals diagnostic arrays.
            value[0].native.diagnostics()
        return value

    def advance(self, *args, **kwargs):
        value = original_advance(self, *args, **kwargs)
        state["calls"] += 1
        if time.monotonic()-state["last_emit"] >= PROFILE["probe_period_s"]:
            record("progress")
        return value

    def calculate(snapshot, request, **kwargs):
        record("begin", snapshot_id=request.get("snapshot_id"), generation=request.get("_generation"))
        try:
            value = original_calculate(snapshot, request, **kwargs)
            record("calculated", complete=value["complete"], coverage=[value["coverage_start_s"], value["coverage_end_s"]],
                   packet_times=len(value["times_s"]),
                   covered_output_times=value.get("start_index", 0)+len(value["times_s"]),
                   output_bodies=len(value["_trajectory"][0]),
                   events=len(value.get("trajectory_events", [])), timings_ms=value["timings_ms"],
                   recording_overhead_ms_before_final=state["overhead_ms"])
            return value
        except Exception as exc:
            record("error", error=str(exc))
            raise
        finally:
            state["flight"] = None

    preview.restore, preview.calculate = restore, calculate
    FlightDynamics.advance_to_boundary = advance
    try:
        preview._child(connection, snapshot, request)
    finally:
        log.close()


def freeze(config):
    from cde2.streams.rails import RailTable, RailDrivenReboundRuntime, parse_args, rail_snapshot, source_gravity_constant
    from cde2.maneuvers.service import ManeuverService
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.preview import FrozenSnapshot
    table = RailTable(Path(config["rail"]))
    try:
        if table.descriptor.to_dict()["sha256"] != config["rail_sha256"] or table.interpolation != "hermite-v1":
            raise ValueError("Rail identity/policy drift")
        table.require_coverage(0, PROFILE["horizon_s"])
        units = Units.from_metadata(table.header)
        earth_index = next(i for i, b in enumerate(table.bodies) if b["body_id"] == PROFILE["reference"])
        earth = table.sample(0)[earth_index]
        radius = PROFILE["radius_m"]/units.meters_per_unit
        velocity = math.sqrt(source_gravity_constant(table)*table.bodies[earth_index]["mass_kg"]/radius)
        initial = [earth[i]+(radius if i == 0 else velocity if i == 4 else 0) for i in range(6)]
        body = {"body_id": PROFILE["ship"], "source_index": table.body_count, "state": initial, "t0": 0,
                "tags": {"maneuver_dry_mass_kg": PROFILE["dry_mass_kg"], "maneuver_fuel_mass_kg": PROFILE["fuel_mass_kg"]}}
        args = parse_args(["--input", str(table.path), "--rail-grouping", "single-v1"])
        args._maneuver_flight = None
        service = ManeuverService(lambda: args._maneuver_flight, end_time=PROFILE["scene_end_s"])
        args._maneuver_service = service
        runtime = RailDrivenReboundRuntime(table, args, [body], 0)
        frozen = FrozenSnapshot.seal(rail_snapshot(args, table, [body]))
        (Path(config["output"])/"snapshot.bin").write_bytes(frozen.payload)
        fixture = {"snapshot_id": frozen.identity, "initial_state_source_units": initial,
                   "units": table.header["units"], "frame": units.frame,
                   "render_ids": [b["body_id"] for b in table.bodies]+[PROFILE["ship"]],
                   "earth_index": earth_index, "ship_index": table.body_count,
                   "gravity_source_count": len(runtime.sources), "G_source_units": runtime.G,
                   "dry_mass_kg": PROFILE["dry_mass_kg"], "fuel_mass_kg": PROFILE["fuel_mass_kg"]}
        write_json(Path(config["output"])/"fixture.json", fixture)
        service.close(wait=True)
        return fixture
    finally:
        table.close()


def case(config, mode):
    folder = Path(config["output"])/mode
    setup(config["installation"], folder)
    os.environ["CDE2_LONG_HORIZON_PROBE"] = str(folder/"worker.jsonl")
    from cde2.maneuvers import preview
    from cde2.maneuvers.service import ManeuverService
    from cde2.maneuvers.future import ManeuverFuture
    fixture = json.loads((Path(config["output"])/"fixture.json").read_text())
    frozen = preview.FrozenSnapshot((Path(config["output"])/"snapshot.bin").read_bytes(), fixture["snapshot_id"])
    flight, table = preview.restore(frozen.restore())
    service = ManeuverService(lambda: flight, end_time=PROFILE["scene_end_s"], snapshot=lambda: frozen.restore())
    service.instance_id = "long-horizon-l1-frozen"
    future = ManeuverFuture()
    preview._child = observed_child
    result = {"mode": mode, "original_horizon_s": PROFILE["horizon_s"], "fixture_snapshot_id": fixture["snapshot_id"],
              "status": "incomplete", "consumer_boundary": "service packets" if mode == "preview" else "future binary packet",
              "no_network_or_browser": True}
    started = time.monotonic()
    first = None
    wire_bytes = packets = 0
    poll_ms = validation_ms = 0.
    worker_pid = None
    try:
        if mode == "preview":
            plan = {"schema": "cde2.maneuver-plan.v1", "id": "l1-plan", "name": "L1 coast", "revision": 1,
                    "body_id": PROFILE["ship"], "scene_frame": fixture["frame"], "segments": [
                        {"id": "l1-zero", "kind": "impulse", "start_s": 0, "duration_s": 0, "delta_v_m_s": 0,
                         "isp_s": 300, "direction": {"mode": "vector", "frame": "inertial", "vector": [1, 0, 0]}}]}
            command = {"command": "maneuver.preview", "request_id": "l1-preview", "stream_instance_id": service.instance_id,
                       "body_id": PROFILE["ship"], "plan": plan, "effective_time_s": 0,
                       "horizon_s": PROFILE["horizon_s"], "samples": PROFILE["samples"], "purpose": "confirm",
                       "edit_revision": 1, "reference_body_id": "earth", "view_reference_body_id": "earth",
                       "progress_protocol": "cde2.prediction-chunks.v1"}
            write_json(folder/"request.json", command)
            ack = service.handle(command, 0)
            if not ack.get("queued"):
                raise RuntimeError(str(ack))
            worker_pid = service.worker.process.pid
            summary = PreviewSummary("l1-preview", fixture["render_ids"], PROFILE["samples"], 0, PROFILE["horizon_s"])
        else:
            args = argparse.Namespace(position_scale=1., future_samples=PROFILE["samples"],
                future_max_points=PROFILE["future_max_points"], future_priority_indices=[fixture["ship_index"], fixture["earth_index"]],
                future_horizon=PROFILE["horizon_s"], mode="tcp", future_wire_format="binary")
            write_json(folder/"request.json", vars(args))
            if not future.request(service, args):
                raise RuntimeError("future request not admitted")
            worker_pid = future.worker.process.pid
            original_poll = future.job.poll
            def observed_poll():
                packet = original_poll()
                if packet is not None and not packet.get("ok"):
                    result.update(status="product_failure", error=packet.get("code"), message=packet.get("error"))
                return packet
            future.job.poll = observed_poll
            result["admitted_ids"] = list(future.indices)
            result["omitted_ids"] = [body for body in fixture["render_ids"] if body not in future.indices]
        with (folder/"progress.jsonl").open("x", buffering=1) as progress:
            while time.monotonic()-started < 40:
                mark = time.monotonic()
                outgoing = service.poll() if mode == "preview" else [future.pop_ready()]
                poll_ms += (time.monotonic()-mark)*1000
                for packet in outgoing:
                    if packet is None:
                        continue
                    arrived = time.monotonic()
                    first = arrived if first is None else first
                    mark = time.monotonic()
                    if mode == "preview":
                        if not packet.get("ok"):
                            result.update(status="product_failure", error=packet.get("code"), message=packet.get("error"))
                            break
                        summary.add(packet)
                        wire_bytes += len(json.dumps(packet, allow_nan=False, separators=(",", ":")).encode())
                        packets += 1
                        progress.write(json.dumps({"at_s": arrived-started, "sequence": packet["trajectory"]["sequence"],
                            "kind": packet["trajectory"]["kind"], "received_times": summary.count})+"\n")
                        if summary.done:
                            result.update(status="complete", output_times=summary.count, output_bodies=len(summary.bodies),
                                chunks=summary.sequence, events=len(packet["preview"].get("trajectory_events", [])),
                                complete_ms=(arrived-started)*1000, worker_timings_ms=packet["preview"]["timings_ms"],
                                preview_token_present=bool(packet.get("preview_token")))
                    else:
                        result.update(future_summary(packet, future.indices, PROFILE["samples"], 0, PROFILE["horizon_s"]),
                                      status="complete", complete_ms=(arrived-started)*1000)
                    validation_ms += (time.monotonic()-mark)*1000
                if result["status"] != "incomplete":
                    break
                if mode == "future" and future.job is None:
                    result.update(status="product_failure", error="future_failed_without_packet", message="see owned worker log and stderr")
                    break
                time.sleep(PROFILE["poll_interval_s"])
        if result["status"] == "incomplete":
            result.update(status="diagnostic_failure", error="controller_deadline")
        result.update(first_packet_ms=None if first is None else (first-started)*1000, service_json_utf8_bytes=wire_bytes,
                      packet_count=packets, poll_inclusive_ms=poll_ms, validation_encoding_ms=validation_ms,
                      observed_until_ms=(time.monotonic()-started)*1000, worker_pid=worker_pid)
    except Exception as exc:
        result.update(status="diagnostic_failure", error=repr(exc))
    finally:
        service.close(wait=True)
        future.close()
        table.close()
        gc.collect()
        result["owned_worker_exited"] = worker_pid is None or not Path(f"/proc/{worker_pid}").exists()
        write_json(folder/"result.json", result)
    return 0 if result["status"] == "complete" and result["owned_worker_exited"] else 2


def group_rss(pgid):
    total = 0
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry/"stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == pgid:
                total += int((entry/"statm").read_text().split()[1])*os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError, IndexError):
            continue
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--case", choices=PROFILE["cases"])
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    if args.case:
        return case(json.loads(args.config.read_text()), args.case)
    if not args.preflight or not args.output_dir:
        parser.error("--preflight and --output-dir are required")
    from orbital_p1 import digest, verify_installation
    preflight = json.loads(args.preflight.read_text())
    identity = verify_installation(Path(preflight["installation"]["path"]))
    if identity != preflight["installation"] or digest(preflight["rail"]["path"]) != preflight["rail"]["sha256"]:
        raise ValueError("preflight authority changed")
    if digest(preflight["operator"]["path"]) != preflight["operator"]["sha256"]:
        raise ValueError("Operator changed since preflight; register updated inputs first")
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) or not preflight["all_registered_intervals_covered"]:
        raise ValueError("use external evidence and satisfied coverage")
    output.mkdir(parents=True, exist_ok=False)
    config = {"installation": identity["path"], "rail": preflight["rail"]["path"],
              "rail_sha256": preflight["rail"]["sha256"], "output": str(output)}
    write_json(output/"config.json", config)
    setup(identity["path"], output/"setup")
    fixture = freeze(config)
    gc.collect()
    write_json(output/"registration.json", {"profile": PROFILE, "installation": identity,
        "tool_sha256": digest(__file__), "preflight_sha256": digest(args.preflight),
        "fixture": fixture, "snapshot_bytes_sha256": digest(output/"snapshot.bin"),
        "cache": "new processes; OS file cache uncontrolled; prediction Rail cache disabled",
        "observation": "existing scalar native diagnostics enabled; bounded Python counters; native probe overhead not subtracted; no formal latency claim",
        "stop": "two independent single-chain cases only; any failure bars L2; never retry for a pass"})
    outcomes = []
    for mode in PROFILE["cases"]:
        folder = output/mode
        folder.mkdir()
        with (folder/"process.log").open("x") as log:
            child = subprocess.Popen([sys.executable, __file__, "--case", mode, "--config", str(output/"config.json")],
                                     stdout=log, stderr=log, start_new_session=True)
            began, peak, reason = time.monotonic(), 0, None
            while child.poll() is None:
                peak = max(peak, group_rss(child.pid))
                if peak > PROFILE["process_group_rss_cap_bytes"] or time.monotonic()-began > PROFILE["case_supervisor_s"]:
                    reason = "resource_cap" if peak > PROFILE["process_group_rss_cap_bytes"] else "supervisor_deadline"
                    os.killpg(child.pid, signal.SIGTERM)
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                    # The group was created by this invocation; kill only it.
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
                    break
                time.sleep(.1)
            outcome = {"mode": mode, "exit_code": child.wait(), "peak_group_rss_bytes": peak,
                       "supervisor_stop": reason, "remaining_group_rss_bytes": group_rss(child.pid)}
            write_json(folder/"exit.json", outcome)
            outcomes.append(outcome)
    complete = all(o["exit_code"] == 0 and not o["remaining_group_rss_bytes"] for o in outcomes)
    write_json(output/"summary.json", {"cases": outcomes, "all_producers_complete": complete,
               "l2_eligible": complete, "browser_or_transport_validated": False, "adopted": False})
    print(json.dumps({"output": str(output), "all_producers_complete": complete, "outcomes": outcomes}))
    return 0 if complete else 2


if __name__ == "__main__":
    raise SystemExit(main())
