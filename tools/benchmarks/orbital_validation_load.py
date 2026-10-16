"""Open-loop production prediction diagnostics (managed Linux runtime only).

Service timings stop at a validating consumer, never at browser presentation.
Raw events and resource windows are append-only; no forced garbage collection.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, deque
import contextlib
import json
import math
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
KINDS = {"service_open_loop", "service_soak", "browser_open_loop", "live_runtime"}


class Schedule:
    """Fixed arrival clock: processing delay never moves the next offered input."""

    def __init__(self, start: float, rate_hz: float, duration_s: float):
        if not all(math.isfinite(v) for v in (start, rate_hz, duration_s)) or rate_hz <= 0 or duration_s <= 0:
            raise ValueError("rate_hz and duration_s must be finite and positive")
        self.start, self.rate_hz = start, rate_hz
        self.count, self.index = math.ceil(rate_hz * duration_s), 0

    def due(self, now: float):
        while self.index < self.count and self.start + self.index / self.rate_hz <= now:
            index = self.index
            self.index += 1
            yield index, self.start + index / self.rate_hz


class LatestResult:
    """Consumer correlation oracle; superseded service results are legal but hidden."""

    def __init__(self):
        self.latest = None
        self.accepted_revision = -1
        self.stale = 0

    def expect(self, request: dict, context: int):
        self.latest = (request["request_id"], request["body_id"], request["edit_revision"], context)

    def accepts(self, packet: dict) -> bool:
        key = (packet.get("request_id"), packet.get("body_id"), packet.get("edit_revision"),
               packet.get("context_revision"))
        if key != self.latest:
            self.stale += 1
            return False
        if packet["edit_revision"] < self.accepted_revision:
            raise ValueError("Consumer revision regressed")
        self.accepted_revision = packet["edit_revision"]
        return True


class ChunkCheck:
    def __init__(self, body_id: str, expected_end: float | None = None):
        self.body_id, self.points, self.sequence, self.generation = body_id, 0, 0, None
        self.last_time = None
        self.expected_end = expected_end

    def accept(self, packet: dict) -> bool:
        descriptor = packet.get("trajectory", {})
        if descriptor.get("sequence") != self.sequence:
            raise ValueError("Lost, repeated or out-of-order trajectory chunk")
        self.sequence += 1
        generation = descriptor.get("generation")
        if not generation or self.generation not in (None, generation):
            raise ValueError("Trajectory generation changed")
        self.generation = generation
        value = packet.get("preview", {})
        if descriptor.get("kind") == "chunk":
            times = value.get("times_s", [])
            if descriptor.get("start_index") != self.points or not times:
                raise ValueError("Trajectory coverage gap")
            if any(not math.isfinite(t) for t in times) or any(b < a for a, b in zip(times, times[1:])):
                raise ValueError("Invalid trajectory times")
            if self.last_time is not None and times[0] < self.last_time:
                raise ValueError("Trajectory time regressed")
            for field in ("tracks_m", "velocities_m_s"):
                tracks = value.get(field, {})
                if self.body_id not in tracks:
                    raise ValueError("Requested craft is absent")
                for points in tracks.values():
                    if len(points) != len(times) or any(len(p) != 3 or any(not math.isfinite(x) for x in p) for p in points):
                        raise ValueError("Invalid trajectory coordinates")
            self.points += len(times)
            self.last_time = times[-1]
            return False
        if descriptor.get("kind") != "final" or descriptor.get("total_points") != self.points or self.points < 2:
            raise ValueError("Incomplete final trajectory")
        if not value.get("complete"):
            raise ValueError("Final confirm result does not cover requested horizon")
        if self.expected_end is not None and not math.isclose(self.last_time, self.expected_end, rel_tol=0,
                                                              abs_tol=4 * math.ulp(self.expected_end)):
            raise ValueError("Final trajectory endpoint differs from requested horizon")
        return True


def _write(stream, value):
    stream.write(json.dumps(value, allow_nan=False, separators=(",", ":")) + "\n")
    stream.flush()


def _process_metrics(pid):
    if not pid:
        return {"rss_bytes": None, "fd_count": None, "available": False}
    try:
        return {"rss_bytes": int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE"),
                "fd_count": len(list(Path(f"/proc/{pid}/fd").iterdir())), "available": True}
    except (OSError, ValueError):
        return {"rss_bytes": None, "fd_count": None, "available": False}


def _worker_pid(service):
    try:
        return service.worker.process.pid if service.worker and not service.worker.closed else None
    except ValueError:
        return None


def _summary(values):
    """Return deterministic nearest-rank latency statistics for evidence."""
    values = sorted(float(value) for value in values if math.isfinite(float(value)))
    if not values:
        return {"count": 0, "min": None, "p50": None, "p95": None, "p99": None, "max": None}

    def rank(fraction):
        return values[max(0, min(len(values) - 1, math.ceil(fraction * len(values)) - 1))]

    return {"count": len(values), "min": values[0], "p50": rank(.50), "p95": rank(.95),
            "p99": rank(.99), "max": values[-1]}


def _revision_statistics(path):
    """Aggregate after the measured service lifetime, never during RSS sampling."""
    values = {key: [] for key in ("all_complete", "latest_complete", "all_first_valid",
                                  "latest_first_valid", "revision_age")}
    tail = deque(maxlen=8192)
    with path.open() as stream:
        for line in stream:
            row = json.loads(line)
            if row["event"] == "first_valid":
                values["all_first_valid"].append(row["latency_ms"])
                if row["latest"]:
                    values["latest_first_valid"].append(row["latency_ms"])
            elif row["event"] == "complete":
                values["all_complete"].append(row["planned_latency_ms"])
                values["revision_age"].append(row["revision_age"])
                if row["latest"]:
                    values["latest_complete"].append(row["planned_latency_ms"])
                tail.append(row)
    metrics = {key: _summary(samples) for key, samples in values.items()}
    metrics["latest_complete_ratio"] = (len(values["latest_complete"])/len(values["all_complete"])
                                        if values["all_complete"] else None)
    return metrics, list(tail)


def _setup(spec, output_dir):
    os.environ["CDE2_DATA_ROOT"] = str(output_dir / "data")
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    if spec.get("installation"):
        installation = Path(spec["installation"])
        sys.path.insert(0, str(installation / "python"))
        os.environ["CDE2_FLIGHT_CORE"] = str(installation / "python/cde2/maneuvers/libcde2_flight_core.so")


def make_scene(spec, output_dir):
    """Varied craft phases plus moving, 60-second linear Rail knots."""
    import rebound
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.preview import restore

    crafts, sources = int(spec.get("crafts", 2)), int(spec.get("rail_sources", 7))
    if not 1 <= crafts <= 1024 or not 0 <= sources <= 32:
        raise ValueError("crafts must be 1..1024 and rail_sources 0..32")
    sim = rebound.Simulation()
    sim.integrator, sim.rand_seed = "ias15", int(spec.get("seed", 17))
    sim.G = 0 if sources else 6.6743e-11
    indices = {}
    if not sources:
        sim.add(m=5.972168e24)
        indices["earth"] = 0
    for i in range(crafts):
        phase = i * 2 * math.pi / crafts
        radius = 7e6 + i * 2000
        speed = math.sqrt(6.6743e-11 * 5.972168e24 / radius)
        indices[f"ship_{i}"] = sim.N
        sim.add(m=0, x=radius * math.cos(phase), y=radius * math.sin(phase), z=i * 100,
                vx=-speed * math.sin(phase), vy=speed * math.cos(phase))
    flight = FlightDynamics(sim, Units(1), indices)
    for body, index in indices.items():
        if body != "earth":
            flight.register(body, index, 850, 100)
    end = max(600., float(spec.get("horizon_s", 12000)) + 600.)
    if not sources:
        return flight, flight.snapshot, None, end
    bodies = [{"body_id": "earth", "mass_kg": 5.972168e24}]
    bodies += [{"body_id": f"source_{i}", "mass_kg": 7.342e22 / i} for i in range(1, sources)]
    knots = math.ceil(end / 60) + 1
    header = {"frame_count": knots, "body_count": sources, "sample_dt_seconds": 60,
              "duration_seconds": (knots - 1) * 60, "frame": "simulation_inertial", "bodies": bodies,
              "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"}}
    encoded = json.dumps(header).encode()
    path = output_dir / "moving-load-rails.trk"
    with path.open("wb") as stream:
        stream.write(b"CDE2TRK1" + struct.pack("<I", len(encoded)) + encoded)
        for knot in range(knots):
            states = [0.] * 6
            for i in range(1, sources):
                radius, omega = 384400000. * i, 2 * math.pi / (27.321661 * 86400 * i)
                phase = omega * knot * 60 + i * .7
                states.extend([radius * math.cos(phase), radius * math.sin(phase), 0.,
                               -radius * omega * math.sin(phase), radius * omega * math.cos(phase), 0.])
            stream.write(struct.pack(f"<{len(states)}d", *states))
    snapshot = flight.snapshot()
    snapshot["rail"] = {"path": str(path), "softening": 0}
    snapshot["render_indices"] = {body["body_id"]: i for i, body in enumerate(bodies)}
    snapshot["render_indices"].update({f"ship_{i}": sources + i for i in range(crafts)})
    flight, table = restore(snapshot)

    def source():
        return {**flight.snapshot(), "rail": snapshot["rail"], "render_indices": snapshot["render_indices"]}

    return flight, source, table, end


def make_request(service, spec, index):
    body = f"ship_{index % int(spec.get('crafts', 2))}"
    horizon = float(spec.get("horizon_s", 12000))
    raw = {"schema": "cde2.maneuver-plan.v1", "id": "validation-load", "name": "Validation load",
           "revision": index + 1, "body_id": body, "scene_frame": "simulation_inertial", "segments": [
               {"id": "node-0", "kind": "impulse", "start_s": horizon / 2, "duration_s": 0,
                "isp_s": 300, "delta_v_m_s": 1 + (index % 101) * .01,
                "direction": {"mode": "frame", "frame": "RTN", "reference_body_id": "earth", "vector": [0, 1, 0]}}]}
    return {"command": "maneuver.preview", "request_id": f"load-{index}", "stream_instance_id": service.instance_id,
            "body_id": body, "plan": raw, "effective_time_s": 0, "horizon_s": horizon,
            "samples": int(spec.get("samples", 256)), "purpose": "confirm", "edit_revision": index + 1,
            "selected_node_id": "node-0", "reference_body_id": "earth", "view_reference_body_id": "earth",
            "progress_protocol": "cde2.prediction-chunks.v1"}


def _service_case(spec, output_dir, deadline):
    _setup(spec, output_dir)
    from cde2.maneuvers.service import ManeuverService
    flight, snapshot, table, end = make_scene(spec, output_dir)
    if flight.native is None:
        raise RuntimeError("Native prediction backend is required")
    service = ManeuverService(lambda: flight, end_time=end, snapshot=snapshot)
    started = time.monotonic()
    duration, rate = float(spec.get("duration_s", 10)), float(spec.get("rate_hz", 10))
    arrival_mode = str(spec.get("arrival_mode", "open_loop"))
    if arrival_mode not in {"open_loop", "closed_loop"}:
        raise ValueError("arrival_mode must be open_loop or closed_loop")
    schedule = Schedule(started, rate, duration) if arrival_mode == "open_loop" else None
    guard, pending, counts = LatestResult(), {}, Counter()
    errors, samples, expected_failures = [], deque(maxlen=600), {}
    latest_first = latest_full = None
    stopped_at = None
    settle_time_ms = None
    window = float(spec.get("window_s", 5))
    if not math.isfinite(window) or window <= 0:
        raise ValueError("window_s must be positive")
    next_window = started
    fault_period = float(spec.get("fault_period_s", 30 if spec["kind"] == "service_soak" else 0))
    next_fault, fault_index, slow_until = started + fault_period, 0, 0.
    worker_pids = set()
    closed_ready, closed_index = arrival_mode == "closed_loop", 0
    requests_path, progress_path = output_dir / "requests.jsonl", output_dir / "progress.jsonl"
    revisions_path = output_dir / "revision-latencies.jsonl"
    stopped, next_poll = False, started
    status = "completed"
    final_id = None
    drain_deadline = min(deadline, started + duration + float(spec.get("drain_timeout_s", 30)))
    try:
        with requests_path.open("w") as requests, progress_path.open("w") as progress, revisions_path.open("w") as revisions:
            def dispatch(index, planned):
                """Offer one edit and retain the planned arrival for latency accounting."""
                nonlocal final_id, latest_first, latest_full
                command = make_request(service, spec, index)
                actual = time.monotonic()
                guard.expect(command, service.context_revision)
                latest_first = latest_full = None
                final_id = command["request_id"]
                pending[final_id] = {"planned": planned, "actual": actual,
                                     "check": ChunkCheck(command["body_id"], command["horizon_s"]),
                                     "first_valid_planned_ms": None,
                                     "first_valid_actual_ms": None}
                ack = service.handle(command, 0)
                counts["offered"] += 1
                _write(requests, {"event": "request", "request_id": final_id, "body_id": command["body_id"],
                                 "edit_revision": command["edit_revision"], "planned_time_s": planned - started,
                                 "actual_time_s": actual - started, "dispatch_lag_ms": (actual - planned) * 1000,
                                 "context_revision": service.context_revision, "arrival_mode": arrival_mode,
                                 "queued": bool(ack and ack.get("queued"))})
                receive(ack, time.monotonic())

            def receive(packet, now):
                nonlocal latest_first, latest_full, closed_ready, stopped_at, settle_time_ms
                if not packet or packet.get("command") != "maneuver.preview" or packet.get("queued"):
                    return
                key = packet.get("request_id")
                entry = pending.get(key)
                if entry is None:
                    counts["untracked_packets"] += 1
                    return
                current = guard.accepts(packet)
                current_revision = guard.latest[2] if guard.latest is not None else packet.get("edit_revision")
                revision_age = max(0, int(current_revision) - int(packet.get("edit_revision", current_revision)))
                event = {"event": "response", "request_id": key, "wall_time_s": now - started,
                         "ok": bool(packet.get("ok")), "code": packet.get("code"), "latest": current,
                         "edit_revision": packet.get("edit_revision"), "context_revision": packet.get("context_revision"),
                         "latest_revision_at_receive": current_revision, "revision_age": revision_age,
                         "trajectory": packet.get("trajectory"), "planned_latency_ms": (now - entry["planned"]) * 1000,
                         "actual_latency_ms": (now - entry["actual"]) * 1000}
                if not packet.get("ok"):
                    counts[packet.get("code", "failure")] += 1
                    allowed = {"preview_superseded", *expected_failures.pop(key, set())}
                    if packet.get("code") not in allowed:
                        errors.append({"request_id": key, "code": packet.get("code"), "error": packet.get("error")})
                    pending.pop(key, None)
                elif packet.get("preview"):
                    try:
                        complete = entry["check"].accept(packet)
                        counts["chunks"] += 1
                        if entry["first_valid_planned_ms"] is None:
                            entry["first_valid_planned_ms"] = event["planned_latency_ms"]
                            entry["first_valid_actual_ms"] = event["actual_latency_ms"]
                            _write(revisions, {"event": "first_valid", "request_id": key, "edit_revision": packet.get("edit_revision"),
                                "latest": current, "revision_age": revision_age,
                                "latency_ms": event["planned_latency_ms"]})
                        if current and latest_first is None:
                            latest_first = event["planned_latency_ms"]
                        if complete:
                            counts["completed"] += 1
                            expected_failures.pop(key, None)
                            if current:
                                latest_full = event["planned_latency_ms"]
                                if stopped_at is not None:
                                    settle_time_ms = (now - stopped_at) * 1000
                                    event["settle_latency_ms"] = settle_time_ms
                                if arrival_mode == "closed_loop":
                                    closed_ready = True
                            else:
                                counts["completed_stale"] += 1
                            if current:
                                counts["completed_latest"] += 1
                            _write(revisions, {"event": "complete", "request_id": key, "edit_revision": packet.get("edit_revision"),
                                "latest": current, "revision_age": revision_age,
                                "planned_latency_ms": event["planned_latency_ms"],
                                "actual_latency_ms": event["actual_latency_ms"],
                                "first_valid_latency_ms": entry["first_valid_planned_ms"]})
                            pending.pop(key, None)
                    except ValueError as exc:
                        errors.append({"request_id": key, "error": str(exc)})
                        pending.pop(key, None)
                _write(requests, event)

            while True:
                now = time.monotonic()
                if now >= deadline or now >= drain_deadline:
                    status = "timeout"
                    break
                if arrival_mode == "open_loop":
                    for index, planned in schedule.due(now):
                        dispatch(index, planned)
                elif closed_ready and not pending and now < started + duration:
                    closed_ready = False
                    dispatch(closed_index, now)
                    closed_index += 1
                if fault_period and arrival_mode == "open_loop" and now >= next_fault and schedule.index < schedule.count:
                    fault = ("cancel", "invalidate", "worker_exit", "slow_consumer")[fault_index % 4]
                    fault_index += 1
                    next_fault += fault_period
                    detail = {"event": "fault", "fault": fault, "wall_time_s": now - started}
                    if fault == "cancel" and service.pending:
                        command = service.pending[1]
                        ack = service.handle({"command": "maneuver.cancel_preview", "request_id": f"cancel-{fault_index}",
                            "prediction_request_id": command["request_id"], "body_id": command["body_id"],
                            "stream_instance_id": service.instance_id}, 0)
                        detail["cancelled"] = bool(ack and ack.get("cancelled"))
                    elif fault == "invalidate":
                        for key in pending:
                            expected_failures.setdefault(key, set()).add("stale_preview")
                        flight.sim.particles[flight.body_indices["ship_0"]].vx += .001
                        service.invalidate()
                        detail["context_revision"] = service.context_revision
                    elif fault == "worker_exit" and _worker_pid(service) and service.worker.process.is_alive():
                        if service.pending:
                            expected_failures.setdefault(service.pending[1]["request_id"], set()).add("prediction_crashed")
                        detail["owned_worker_pid"] = service.worker.process.pid
                        service.worker.process.terminate()
                    elif fault == "slow_consumer":
                        slow_until = now + min(2., fault_period / 2)
                    counts[f"fault_{fault}"] += 1
                    _write(requests, detail)
                if now >= next_poll:
                    for packet in service.poll():
                        receive(packet, time.monotonic())
                    next_poll = now + (.1 if now < slow_until else .001)
                if now >= next_window:
                    parent = _process_metrics(os.getpid())
                    pid = _worker_pid(service)
                    worker = _process_metrics(pid)
                    if pid:
                        worker_pids.add(pid)
                    resource = {"wall_time_s": now - started, "parent_rss_bytes": parent["rss_bytes"],
                        "rss_bytes": parent["rss_bytes"], "worker_rss_bytes": worker["rss_bytes"],
                        "parent_fd_count": parent["fd_count"], "worker_fd_count": worker["fd_count"],
                        "worker_pid": pid, "worker_alive": bool(pid and service.worker.process.is_alive()),
                        "cache_bytes": service.result_bytes, "cache_entries": len(service.results),
                        "queue_depth": int(service.pending is not None) + int(service.waiting_preview is not None)
                                      + int(service.waiting_reference is not None) + int(service.delivery is not None),
                        "outbox_packets": len(service.outbox), "tracked_requests": len(pending), "counts": dict(counts)}
                    _write(progress, resource)
                    samples.append(resource)
                    next_window += window
                input_complete = now >= started + duration and (schedule is None or schedule.index == schedule.count)
                if input_complete and not stopped:
                    stopped = True
                    stopped_at = now
                    _write(requests, {"event": "input_stopped", "wall_time_s": now - started, "latest_request_id": final_id})
                if stopped and latest_full is not None and not service.pending and service.delivery is None and not service.waiting_preview:
                    break
                time.sleep(.0005)
                if len(errors) > 100:
                    counts["additional_errors"] += len(errors) - 100
                    del errors[100:]
            if latest_full is None:
                errors.append({"error": "Latest offered edit did not reach a complete valid service result"})
            if not math.isclose(float(flight.sim.t), 0.) or flight.executions or any(c.fuel_mass_kg != 100 for c in flight.crafts.values()):
                errors.append({"error": "Isolated preview changed authoritative time, execution or fuel"})
            _write(progress, {"event": "finished", "wall_time_s": time.monotonic() - started,
                              "execution_status": status, "counts": dict(counts), "errors": errors})
    finally:
        service.close(wait=True)
        if table:
            table.close()
    if status == "completed" and errors:
        status = "failed"
    elapsed_s = time.monotonic() - started
    if stopped_at is not None and latest_full is not None and settle_time_ms is None:
        # The final current revision completed before input stopped; make the
        # zero drain cost explicit instead of conflating it with missing data.
        settle_time_ms = 0.0
    revision_metrics, revision_samples = _revision_statistics(revisions_path)
    revision_metrics["settle_time_ms"] = settle_time_ms
    latency = {"offered_rate_hz": rate, "latest_result_latency_ms": latest_full,
               "latest_first_valid_latency_ms": latest_first, "completed": counts["completed"], "offered": counts["offered"],
               "arrival_mode": arrival_mode, "latest_is_current": latest_full is not None}
    return {"id": spec["id"], "category": "soak" if spec["kind"] == "service_soak" else "load",
        "execution_status": status, "checks": {"correctness": {"status": "passed" if status == "completed" else "failed", "errors": errors},
                                                 "accuracy": {"status": "not_evaluated"}},
        "metrics": {"elapsed_s": elapsed_s, "load_samples": [latency], "counts": dict(counts),
                    "revision_latency": revision_metrics, "revision_samples": revision_samples,
                    "revision_aggregation": "after service close; full JSONL, last 8192 completion rows embedded",
                    "resource_samples": list(samples), "stale_results_hidden": guard.stale, "worker_pids": sorted(worker_pids),
                    "measurement_layer": "service_to_validating_consumer", "gc_policy": "natural", "browser_display_ms": None},
        "actual": {"spacecraft": len(flight.crafts), "sources": int(spec.get("rail_sources", 7)) or 1,
                   "horizon_s": float(spec.get("horizon_s", 12000)), "samples": int(spec.get("samples", 256)),
                   "offered_requests": counts["offered"], "scheduled_requests": schedule.count if schedule is not None else counts["offered"],
                   "arrival_mode": arrival_mode,
                   "wall_duration_s": elapsed_s, "body_switching": len(flight.crafts) > 1,
                   "transport_reconnect": False, "rail_fixture": "moving_60s_linear_knots"},
        "artifacts": [{"kind": "requests", "path": str(requests_path)}, {"kind": "resources", "path": str(progress_path)},
                      {"kind": "revision_latencies", "path": str(revisions_path)}]}


def run_case(spec: dict, output_dir: Path, deadline: float) -> dict:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if spec.get("kind") not in KINDS:
        raise ValueError(f"Unknown load kind: {spec.get('kind')}")
    if spec["kind"].startswith("service_"):
        return _service_case(spec, output_dir, deadline)
    node = spec.get("node") or shutil.which("node")
    if not node:
        raise RuntimeError("Managed Node and pinned Playwright are required; browser coverage was not executed")
    config = {"spec": spec, "scratch": str(output_dir), "python": sys.executable,
              "timeout_s": max(.01, deadline - time.monotonic())}
    path = output_dir / "browser-result.json"
    with (output_dir / "browser.stdout.log").open("w") as stdout, (output_dir / "browser.stderr.log").open("w") as stderr:
        process = subprocess.Popen([node, str(Path(__file__).with_suffix(".mjs"))], stdin=subprocess.PIPE,
                                   stdout=stdout, stderr=stderr, text=True, cwd=ROOT)
        try:
            process.communicate(json.dumps(config), timeout=max(.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise TimeoutError("Browser validation budget exhausted; partial JSONL evidence retained")
    if not path.exists():
        raise RuntimeError(f"Browser validation produced no result (exit={process.returncode}); see browser.stderr.log")
    return json.loads(path.read_text())


async def _serve(config):
    """Private helper: owns all created processes/sockets; never existing runtime."""
    spec, scratch = config["spec"], Path(config["scratch"])
    _setup(spec, scratch)
    from aiohttp import web
    from cde2.dashboard.server import DashboardServer
    installation = Path(spec["installation"])
    dashboard = DashboardServer()
    dashboard._loop = asyncio.get_running_loop()
    state = {"state_packets": 0, "commands": Counter(), "service_errors": [], "transport": "direct_service"}
    service = table = process = peer = listener = poll_task = None
    log = (scratch / "backend-progress.jsonl").open("w")
    original_broadcast = dashboard.broadcast

    def broadcast(packet):
        kind = packet.get("type")
        if kind == "state":
            state["state_packets"] += 1
            state["latest_simulation_time_s"] = packet.get("t")
        if kind == "maneuver_result" and not packet.get("ok"):
            state["service_errors"].append({"code": packet.get("code"), "request_id": packet.get("request_id")})
            state["service_errors"] = state["service_errors"][-100:]
        original_broadcast(packet)

    dashboard.broadcast = broadcast
    runner = None
    try:
        if spec["kind"] == "live_runtime":
            from cde2.dashboard.__main__ import _broadcast_with_grouping
            from cde2.dashboard.feed import StreamCommandChannel, dispatch_packet
            source = json.loads((ROOT / "examples/inputs/maneuver_earth_orbit.json").read_text())
            craft_count = int(spec.get("crafts", 2))
            if not 1 <= craft_count <= 128:
                raise ValueError("Live browser fixture supports 1..128 craft")
            template = source["bodies"][1]
            source["bodies"] = source["bodies"][:1]
            for i in range(craft_count):
                craft = json.loads(json.dumps(template))
                phase = 2 * math.pi * i / craft_count
                radius = 7e6 + i * 2000
                speed = math.sqrt(source["G"] * source["bodies"][0]["mass_kg"] / radius)
                craft.update(body_id=f"ship_{i}", display_name=f"Validation craft {i}",
                             position=[radius * math.cos(phase), radius * math.sin(phase), i * 100],
                             velocity=[-speed * math.sin(phase), speed * math.cos(phase), 0])
                source["bodies"].append(craft)
            input_path = scratch / "live-input.json"
            input_path.write_text(json.dumps(source))
            channel = StreamCommandChannel()
            grouped = _broadcast_with_grouping(dashboard, source["G"])
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(20)
            stderr = (scratch / "streamer.stderr.log").open("w")
            env = {**os.environ, "PYTHONPATH": str(installation / "python")}
            process = subprocess.Popen([sys.executable, "-m", "cde2.streams.rebound", "--input", str(input_path),
                "--mode", "tcp", "--host", "127.0.0.1", "--port", str(listener.getsockname()[1]),
                "--t-end", "10000000", "--dt-out", ".1", "--realtime", "--future-horizon", "0",
                "--tcp-delivery", "reliable", "--include-static-source"], env=env, cwd=scratch,
                stdout=subprocess.DEVNULL, stderr=stderr)
            peer, _ = await asyncio.to_thread(listener.accept)
            channel.attach(peer)

            def reader():
                try:
                    with peer.makefile("rb") as stream:
                        for line in stream:
                            dispatch_packet(json.loads(line), grouped)
                except (OSError, ValueError):
                    pass

            threading.Thread(target=reader, daemon=True).start()

            def command(packet):
                state["commands"][packet.get("command", "")] += 1
                return channel.send(packet)

            dashboard.set_command_handler(command)
            state.update(transport="production_streamer_tcp", streamer_pid=process.pid, jolt=False,
                         spacecraft=craft_count, sources=1)
            frame = source["frame"]
            # Observe real telemetry before the editor requests a paused preview.
            await asyncio.sleep(float(spec.get("telemetry_s", 2)))
        else:
            from cde2.maneuvers.service import ManeuverService
            flight, snapshot, table, end = make_scene(spec, scratch)
            service = ManeuverService(lambda: flight, end_time=end, snapshot=snapshot)
            frame = "simulation_inertial"

            def command(packet):
                name = packet.get("command", "")
                state["commands"][name] += 1
                if name == "runtime_timing":
                    broadcast({"type": "runtime_timing", "ok": True, "paused": True,
                               "time_scale": 1, "output_fps": 30, "dt_out": 1 / 30})
                    return True
                if name == "future_settings":
                    return False
                if name not in {"maneuver.preview", "maneuver.reference", "maneuver.status", "maneuver.cancel_preview", "maneuver.result"}:
                    raise ValueError("Validation Dashboard rejects execution/persistence commands")
                ack = service.handle(packet, 0)
                if ack:
                    broadcast(ack)
                return True

            dashboard.set_command_handler(command)
            bodies, states = [], []
            ids = list(snapshot().get("render_indices", flight.body_indices))
            for index, body in enumerate(ids):
                position, velocity = flight.state(body, 0)
                bodies.append({"idx": index, "id": body, "body_id": body, "m": 0 if body.startswith("ship") else 5.972168e24,
                               "r": 10000 if body.startswith("ship") else 6371000,
                               "tags": {"group": "ship" if body.startswith("ship") else "planet"}})
                states.append({"idx": index, **dict(zip(("x", "y", "z", "vx", "vy", "vz"), (*position, *velocity)))})
            broadcast({"type": "init", "G": 6.6743e-11, "units": {"position": "m", "velocity": "m/s"},
                       "position_scale": 1, "radius_scale": 1, "bodies": bodies, **service.capabilities()})
            broadcast({"type": "state", "t": 0, "bodies": states})
            broadcast({"type": "runtime_timing", "ok": True, "paused": True, "time_scale": 1, "output_fps": 30, "dt_out": 1 / 30})
            broadcast(service.state_packet())

        async def poll():
            while True:
                if service:
                    for packet in service.poll():
                        broadcast(packet)
                await asyncio.sleep(.001)

        async def resources():
            while True:
                worker_pid = _worker_pid(service) if service else None
                _write(log, {"time_monotonic_s": time.monotonic(), **state,
                    "parent": _process_metrics(os.getpid()), "worker": _process_metrics(worker_pid),
                    "streamer": _process_metrics(process.pid if process else None),
                    "cache_bytes": service.result_bytes if service else None,
                    "dashboard_clients": len(dashboard.clients)})
                await asyncio.sleep(float(spec.get("window_s", 5)))

        async def fixture(_):
            command = make_request(type("Fixture", (), {"instance_id": "fixture"})(), {**spec, "crafts": 1}, 0)
            command["plan"]["scene_frame"] = frame
            return web.json_response({"plan": command["plan"], "body_id": "ship_0", "live": spec["kind"] == "live_runtime"})

        async def metrics(_):
            return web.json_response({**state, "cache_bytes": service.result_bytes if service else None})

        async def reconnect(_):
            for client in list(dashboard.clients):
                await client.close()
            state["reconnects"] = state.get("reconnects", 0) + 1
            return web.json_response({"closed": True})

        async def index(_):
            return web.FileResponse(installation / "frontend/index.html")

        app = web.Application()
        app.router.add_get("/ws", dashboard._ws_handler)
        app.router.add_get("/bench/fixture", fixture)
        app.router.add_get("/bench/metrics", metrics)
        app.router.add_post("/bench/reconnect", reconnect)
        app.router.add_get("/static/", index)
        app.router.add_static("/static", installation / "frontend")
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        poll_task, resource_task = asyncio.create_task(poll()), asyncio.create_task(resources())
        print(json.dumps({"url": f"http://127.0.0.1:{runner.addresses[0][1]}"}), flush=True)
        try:
            await asyncio.to_thread(sys.stdin.read)
        finally:
            resource_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await resource_task
    finally:
        if poll_task:
            poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poll_task
        for client in list(dashboard.clients):
            await client.close()
        if runner:
            await runner.cleanup()
        if service:
            service.close(wait=True)
        if table:
            table.close()
        if process:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            stderr.close()
        if peer:
            peer.close()
        if listener:
            listener.close()
        log.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    if not args.serve:
        parser.error("Use the public cde2.ps1 test orbital validation entry")
    asyncio.run(_serve(json.loads(sys.stdin.readline())))
