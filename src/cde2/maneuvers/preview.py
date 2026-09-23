"""Bounded prediction workers, isolated from authoritative flight state."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import multiprocessing as mp
import pickle
import threading
import time
import warnings
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Callable

from .dynamics import FlightDynamics
from .model import ManeuverError, parse_plan


def reference_plan(request: dict[str, Any]) -> dict | None:
    """Private prediction plan: execute the prefix, then coast. Never persisted."""
    raw = copy.deepcopy(request.get("plan"))
    if not raw:
        return None
    before = request.get("before_segment_id")
    if before:
        segments = raw.get("segments", [])
        index = next((i for i, segment in enumerate(segments) if segment.get("id") == before), None)
        if index is None:
            raise ManeuverError("invalid_node", "The reference node no longer exists")
        raw["segments"] = segments[:index]
    if not raw.get("segments"):
        raw["segments"] = [{"id": "reference-coast", "kind": "impulse", "start_s": 0,
                            "duration_s": 0, "isp_s": 300, "delta_v_m_s": 0,
                            "direction": {"mode": "vector", "vector": [1, 0, 0]}}]
    return raw


def rail_identity(snapshot: dict[str, Any]) -> tuple | None:
    if not snapshot.get("rail"):
        return None
    path = Path(snapshot["rail"]["path"])
    stat = path.stat()
    return str(path.resolve()), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def snapshot_identity(snapshot: dict[str, Any], instance: str = "", context: int = 0) -> str:
    """Include integrator bytes, fuel, schedules, units and external-rail identity."""
    return hashlib.sha256(pickle.dumps((instance, context, snapshot, rail_identity(snapshot)), protocol=5)).hexdigest()


class PredictionCache:
    """Worker-local read-only rails and independently restorable prefix states."""

    def __init__(self) -> None:
        self.rail_key: tuple | None = None
        self.table: Any = None
        self.prefixes: OrderedDict[str, tuple[dict, list, int]] = OrderedDict()

    def rail(self, snapshot: dict) -> Any:
        key = rail_identity(snapshot)
        if key != self.rail_key:
            if self.table is not None:
                self.table.close()
            self.table = None
            self.rail_key = key
        if key is not None and self.table is None:
            from cde2.streams.rails import RailTable
            self.table = RailTable(Path(snapshot["rail"]["path"]))
        return self.table

    def put_prefix(self, key: str, flight: FlightDynamics, source: dict) -> None:
        snapshot = {**source, **flight.snapshot()}
        size = len(snapshot["simulation"])
        if size > 32*1024*1024:
            return
        self.prefixes[key] = (snapshot, copy.deepcopy(flight.nodes), size)
        self.prefixes.move_to_end(key)
        while len(self.prefixes) > 4 or sum(item[2] for item in self.prefixes.values()) > 32*1024*1024:
            self.prefixes.popitem(last=False)

    def close(self) -> None:
        if self.table is not None:
            self.table.close()
        self.table = None
        self.prefixes.clear()


def restore(snapshot: dict[str, Any], cache: PredictionCache | None = None,
            timings: dict[str, float] | None = None) -> tuple[FlightDynamics, Any]:
    import rebound
    table = None
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*function pointers.*")
        sim = rebound.Simulation(snapshot["simulation"])
    external = gravity = None
    if snapshot.get("rail"):
        from cde2.streams.rails import RailTable, gravity_sources, source_gravity_constant
        rail = snapshot["rail"]
        table = cache.rail(snapshot) if cache is not None else RailTable(Path(rail["path"]))
        ids = {str(body.get("body_id", f"rail_{i}")): i for i, body in enumerate(table.bodies)}
        sources = gravity_sources(table)
        g = float(source_gravity_constant(table) or 0)
        softening = float(rail.get("softening", 0))
        sampled_t: float | None = None
        sampled_states: Any = None

        def states_at(t: float) -> Any:
            # Every body lookup at one instant shares one complete rail sample.
            nonlocal sampled_t, sampled_states
            if sampled_t != t:
                began = time.perf_counter()
                sampled_states = table.sample(t)
                sampled_t = t
                if timings is not None:
                    timings["rail_sampling"] += (time.perf_counter()-began)*1000
            return sampled_states

        def external(body_id: str, t: float) -> Any:
            return states_at(t)[ids[body_id]] if body_id in ids else None

        def gravity(ptr: Any) -> None:
            began = time.perf_counter()
            current = ptr.contents if hasattr(ptr, "contents") else ptr
            states = states_at(float(current.t))
            for p in current.particles:
                for i, mass in sources:
                    sx, sy, sz = states[i][:3]
                    dx, dy, dz = sx-p.x, sy-p.y, sz-p.z
                    r2 = dx*dx+dy*dy+dz*dz+softening*softening
                    if r2 > 0:
                        factor = g*mass/r2**1.5
                        p.ax += dx*factor
                        p.ay += dy*factor
                        p.az += dz*factor
            if timings is not None:
                timings["gravity_callback"] += (time.perf_counter()-began)*1000
    from .native import NativeContext, enabled
    native = None
    if table is not None and enabled():
        native = NativeContext(sim)
        native.configure_rail(table, g, sources, softening)
        external, gravity = native.external_state, None
    flight = FlightDynamics(sim, snapshot["units"], dict(snapshot["body_indices"]),
                            external_state=external, gravity=gravity, native=native)
    flight.crafts = copy.deepcopy(snapshot["crafts"])
    flight.executions = copy.deepcopy(snapshot["executions"])
    flight.replacements = copy.deepcopy(snapshot["replacements"])
    return flight, table


def calculate(snapshot: dict[str, Any], request: dict[str, Any], *, cache: PredictionCache | None = None,
              on_progress: Callable[[dict], None] | None = None) -> dict[str, Any]:
    began = time.perf_counter()
    timings = {key: 0.0 for key in ("restoration", "integration", "sampling", "rail_sampling", "gravity_callback")}
    timings["queue"] = max(0.0, (time.monotonic()-request.get("_queued_at", time.monotonic()))*1000)
    flight, table = restore(snapshot, cache, timings)
    timings["restoration"] = (time.perf_counter()-began)*1000
    try:
        initial_t = float(flight.sim.t)
        reference = request.get("command") == "maneuver.reference"
        purpose = request.get("purpose", "confirm")
        interactive = purpose == "interactive" and not reference
        raw = reference_plan(request) if reference else request.get("plan")
        plan = parse_plan(raw) if raw else None
        start = float(request.get("effective_time_s", initial_t))
        if plan:
            flight.schedule(plan, start, replace=bool(request.get("replace_active")))
        horizon = float(request.get("horizon_s", 3600))
        local_start = initial_t
        prefix_key = None
        cache_hit = False
        if interactive and plan:
            selected = request.get("selected_node_id", request.get("selected_segment_id"))
            index = next((i for i, segment in enumerate(plan.segments) if segment.id == selected), 0)
            local_start = max(initial_t, start+plan.segments[index].start_s)
            horizon = min(300.0, horizon)
            if cache is not None and local_start > initial_t:
                # Only state strictly BEFORE the edited event is reusable.
                # Complete physics/context keys include fuel and execution
                # boundaries, not merely positions and velocities.
                prefix = {**plan.to_dict(), "segments": plan.to_dict()["segments"][:index]}
                prefix_key = hashlib.sha256(json.dumps({"snapshot": request.get("snapshot_id") or snapshot_identity(snapshot),
                    "plan": prefix, "effective": start, "boundary": local_start,
                    "required_body_ids": request.get("required_body_ids", []),
                    "replace": bool(request.get("replace_active"))}, sort_keys=True).encode()).hexdigest()
                cached = cache.prefixes.get(prefix_key)
                if cached is not None:
                    restoring = time.perf_counter()
                    flight, table = restore(cached[0], cache, timings)
                    flight.nodes = copy.deepcopy(cached[1])
                    if plan.body_id in flight.replacements:
                        boundary, _ = flight.replacements[plan.body_id]
                        flight.replacements[plan.body_id] = (boundary, plan)
                    else:
                        flight.executions[plan.body_id].plan = plan
                    timings["restoration"] += (time.perf_counter()-restoring)*1000
                    cache.prefixes.move_to_end(prefix_key)
                    cache_hit = True
        end = local_start+horizon if interactive else max(initial_t+horizon, start+plan.duration_s if plan else initial_t)
        end = min(end, float(request.get("end_time_s", end)))
        samples = max(2, min(64 if interactive else 8192, int(request.get("samples", 256))))
        required = list(dict.fromkeys(request.get("required_body_ids", [])))
        if interactive and plan and plan.body_id not in required:
            required.insert(0, plan.body_id)
        flight.node_reference_ids = required
        body_ids = required if reference or interactive else list(dict.fromkeys([*snapshot.get("render_indices", flight.body_indices), *required]))
        tracks: dict[str, list] = {body_id: [] for body_id in body_ids}
        velocities: dict[str, list] = {body_id: [] for body_id in required}
        from .native import NativeSampler
        sampler = NativeSampler(flight, body_ids) if flight.native is not None else None
        times: list[float] = []
        budget_s = min(.5, max(.01, float(request.get("work_budget_ms", 150))/1000)) if interactive else math.inf
        last_progress = time.perf_counter()

        def advance(t: float) -> None:
            integration = time.perf_counter()
            flight.advance(t)
            timings["integration"] += (time.perf_counter()-integration)*1000

        def sample(t: float) -> None:
            sampling = time.perf_counter()
            times.append(t)
            rows = sampler.sample() if sampler is not None else None
            for j, (body_id, points) in enumerate(tracks.items()):
                position, velocity = (rows[j, :3].tolist(), rows[j, 3:].tolist()) if rows is not None else flight.state(body_id, t)
                points.append(list(position))
                if body_id in velocities:
                    velocities[body_id].append(list(velocity))
            timings["sampling"] += (time.perf_counter()-sampling)*1000

        def packet(complete: bool) -> dict:
            if plan:
                execution = flight.executions.get(plan.body_id)
                if execution and execution.status == "failed":
                    raise ManeuverError("prediction_failed", execution.error)
            coverage_end = times[-1] if times else float(flight.sim.t)
            result = {"time_s": initial_t, "times_s": list(times), "tracks_m": copy.deepcopy(tracks),
                      "velocities_m_s": copy.deepcopy(velocities), "purpose": purpose,
                      "coverage_start_s": times[0] if times else float(flight.sim.t),
                      "coverage_end_s": coverage_end, "requested_end_s": end, "complete": complete,
                      "snapshot_id": request.get("snapshot_id", ""), "prefix_cache_hit": cache_hit,
                      "timings_ms": {**timings, "total": (time.perf_counter()-began)*1000}}
            if reference:
                result.update(reference_body_id=request.get("reference_body_id", ""),
                              view_reference_body_id=request.get("view_reference_body_id", ""),
                              before_segment_id=request.get("before_segment_id", ""))
            else:
                result.update(nodes=copy.deepcopy(flight.nodes),
                              final_states={body_id: flight.state(body_id, coverage_end) for body_id in flight.crafts},
                              crafts=flight.status())
            return result

        if interactive and local_start > float(flight.sim.t):
            sample(float(flight.sim.t))
            boundary = math.nextafter(local_start, -math.inf)
            while float(flight.sim.t) < boundary:
                advance(min(boundary, float(flight.sim.t)+30.0))
                if time.perf_counter()-began >= budget_s:
                    if prefix_key is not None and cache is not None:
                        cache.put_prefix(prefix_key, flight, snapshot)
                    sample(float(flight.sim.t))
                    return packet(False)
            if prefix_key is not None and cache is not None:
                cache.put_prefix(prefix_key, flight, snapshot)
            times.clear()
            for points in (*tracks.values(), *velocities.values()):
                points.clear()
        output_times = [local_start+(end-local_start)*i/(samples-1) for i in range(samples)]
        if interactive and plan and end > local_start:
            events = {local_start, end}
            for segment in plan.segments:
                offsets = [segment.start_s, segment.end_s,
                           *(segment.start_s+t for t, _ in segment.thrust_curve),
                           *(segment.start_s+t for t, _ in segment.direction.keys)]
                events.update(start+t for t in offsets if local_start <= start+t <= end)
            ordered = sorted(events)
            if len(ordered) > samples:
                # Event processing remains exact in FlightDynamics; this caps
                # only visual output when a dense curve exceeds its point budget.
                output_times = [ordered[round(i*(len(ordered)-1)/(samples-1))] for i in range(samples)]
            else:
                candidates = [t for t in output_times if t not in events]
                remaining = samples-len(events)
                chosen = [candidates[min(len(candidates)-1, int(i*len(candidates)/remaining))]
                          for i in range(remaining)] if remaining and candidates else []
                output_times = sorted(events | set(chosen))
        i = 0
        while i < len(output_times):
            t = output_times[i]
            # Low requested sample counts must not turn an interactive job into
            # one unbounded coast. Wall budgets remain cooperative at accepted
            # IAS15 boundaries; the supervisor handles a native call that stalls.
            while interactive and t-float(flight.sim.t) > 30:
                advance(float(flight.sim.t)+30)
                if time.perf_counter()-began >= budget_s and times:
                    sample(float(flight.sim.t))
                    return packet(False)
            advance(t)
            sample(t)
            if sampler is not None and not interactive:
                # Only batch times strictly before the next event. Python owns
                # revision/node/history admission; all IAS15 output stops retain
                # exact_finish_time. A failed step falls back to normal advance
                # so per-craft abort and recovery keep their existing semantics.
                boundary = flight._next_boundary(math.inf)
                stop = i+1
                while stop < min(len(output_times), i+8) and output_times[stop] < boundary:
                    stop += 1
                if stop > i+1:
                    integration = time.perf_counter()
                    rows, _code = sampler.batch(output_times[i+1:stop])
                    timings["integration"] += (time.perf_counter()-integration)*1000
                    flight._due()
                    sampling = time.perf_counter()
                    count = len(rows)
                    times.extend(output_times[i+1:i+1+count])
                    for j, body_id in enumerate(body_ids):
                        tracks[body_id].extend(rows[:, j, :3].tolist())
                        if body_id in velocities:
                            velocities[body_id].extend(rows[:, j, 3:].tolist())
                    timings["sampling"] += (time.perf_counter()-sampling)*1000
                    i += count
            if len(times) >= 2 and i < len(output_times)-1:
                current = time.perf_counter()
                if interactive and current-began >= budget_s:
                    return packet(False)
                progress_enabled = interactive or (request.get("command") == "maneuver.preview"
                    and request.get("_progress_enabled", request.get("purpose") == "confirm"))
                if progress_enabled and on_progress is not None and current-last_progress >= .05:
                    on_progress(packet(False))
                    last_progress = current
            i += 1
        return packet(True)
    finally:
        if table is not None and cache is None:
            table.close()


def _child(connection: Any, snapshot: dict[str, Any] | None = None, request: dict[str, Any] | None = None) -> None:
    cache = PredictionCache()
    persistent = snapshot is None
    try:
        while True:
            if persistent:
                try:
                    snapshot, request = connection.recv()
                except EOFError:
                    return
                if snapshot is None:
                    return
            assert snapshot is not None and request is not None
            future_format = request.get("_future_packet")
            key = "future" if future_format is not None else ("reference" if request.get("command") == "maneuver.reference" else "preview")
            try:
                def progress(value: dict) -> None:
                    connection.send({"ok": True, "progress": True, key: value})
                value = calculate(snapshot, request, cache=cache,
                                  on_progress=progress if persistent and future_format is None else None)
                if future_format is not None:
                    from cde2.runtime.future_wire import packet_from_prediction
                    value = packet_from_prediction(value, **future_format)
                connection.send({"ok": True, "progress": False, key: value})
            except Exception as exc:
                connection.send({"ok": False, "code": getattr(exc, "code", "prediction_failed"), "error": str(exc)})
            if not persistent:
                return
    finally:
        cache.close()
        connection.close()


def _reap(process: Any, connection: Any) -> None:
    """Blocking OS cleanup runs outside the authoritative simulation loop."""
    try:
        process.join(timeout=1)
        if process.is_alive():
            process.kill()
            process.join(timeout=1)
        connection.close()
        if not process.is_alive():
            process.close()
    except (OSError, ValueError):
        pass


class _ResultMailbox:
    """Decode pipe frames off the flight loop, retaining latest progress + final."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.messages: deque[dict] = deque()
        self.lock = threading.Lock()
        self.error: str | None = None
        self.reader = threading.Thread(target=self._receive, name="cde2-prediction-results", daemon=True)
        self.reader.start()

    def _receive(self) -> None:
        try:
            while True:
                result = self.connection.recv()
                with self.lock:
                    if result.get("progress"):
                        if self.messages and self.messages[-1].get("progress"):
                            self.messages[-1] = result
                        elif not self.messages:
                            self.messages.append(result)
                    else:
                        # There is one active request. Its next request cannot
                        # start until the owner consumes this terminal message.
                        # Therefore at most one progress and one final coexist.
                        self.messages.append(result)
        except (EOFError, OSError, ValueError, pickle.UnpicklingError) as exc:
            self.error = str(exc) or "Prediction process exited unexpectedly"

    def pop(self) -> dict | None:
        if not self.lock.acquire(blocking=False):
            return None
        try:
            return self.messages.popleft() if self.messages else None
        finally:
            self.lock.release()


class PredictionWorker:
    def __init__(self, *, name: str = "cde2-prediction") -> None:
        context = mp.get_context("spawn")
        self.connection, writer = context.Pipe()
        self.process = context.Process(target=_child, args=(writer,), name=name, daemon=True)
        self.process.start()
        writer.close()
        self.closed = False
        self.active: PredictionJob | None = None
        self.reaper: threading.Thread | None = None
        self.mailbox = _ResultMailbox(self.connection)

    def submit(self, snapshot: dict, request: dict, timeout: float = 30) -> PredictionJob:
        if self.closed or self.active is not None:
            raise RuntimeError("Prediction worker is unavailable or busy")
        job = PredictionJob.__new__(PredictionJob)
        job.worker = self
        job.connection, job.process = self.connection, self.process
        job.deadline = time.monotonic()+timeout
        job.closed = False
        job.send_error = None
        self.active = job
        # A large binary snapshot can exceed the OS pipe buffer while a newly
        # spawned worker imports modules. Keep that write off the flight loop.
        def send() -> None:
            try:
                self.connection.send((snapshot, request))
            except (OSError, ValueError) as exc:
                job.send_error = str(exc)
        threading.Thread(target=send, name="cde2-prediction-submit", daemon=True).start()
        return job

    def close(self, *, wait: bool = False) -> None:
        if not self.closed:
            self.closed = True
            if self.process.is_alive():
                self.process.terminate()
            self.reaper = threading.Thread(target=_reap, args=(self.process, self.connection), name="cde2-prediction-reaper", daemon=True)
            self.reaper.start()
        if wait and self.reaper is not None:
            self.reaper.join(timeout=3)
            self.mailbox.reader.join(timeout=1)


class PredictionJob:
    """A disposable job for future trails, or a lease on a service worker."""

    def __init__(self, snapshot: dict[str, Any], request: dict[str, Any], timeout: float = 30) -> None:
        context = mp.get_context("spawn")
        self.connection, writer = context.Pipe(duplex=False)
        self.process = context.Process(target=_child, args=(writer, snapshot, request), name="cde2-prediction", daemon=True)
        self.deadline = time.monotonic()+timeout
        self.process.start()
        writer.close()
        self.closed = False
        self.worker: PredictionWorker | None = None
        self.send_error: str | None = None

    def poll(self) -> dict[str, Any] | None:
        if self.closed:
            return None
        result = None
        if time.monotonic() >= self.deadline:
            # A stream of queued progress must never extend the hard deadline.
            result = {"ok": False, "code": "prediction_timeout", "error": "Prediction timed out; shorten the horizon or reduce samples"}
        elif self.send_error is not None:
            result = {"ok": False, "code": "prediction_crashed", "error": self.send_error}
        elif self.worker is not None:
            result = self.worker.mailbox.pop()
            if result is None and self.worker.mailbox.error is not None:
                result = {"ok": False, "code": "prediction_crashed", "error": self.worker.mailbox.error}
            elif result is None and not self.process.is_alive():
                result = {"ok": False, "code": "prediction_crashed", "error": f"Prediction process exited ({self.process.exitcode})"}
        elif self.connection.poll():
            try:
                result = self.connection.recv()
            except (EOFError, OSError):
                result = {"ok": False, "code": "prediction_crashed", "error": "Prediction process exited unexpectedly"}
        elif not self.process.is_alive():
            result = {"ok": False, "code": "prediction_crashed", "error": f"Prediction process exited ({self.process.exitcode})"}
        if result is not None and not result.get("progress"):
            if self.worker is not None and result.get("code") not in {"prediction_crashed", "prediction_timeout"}:
                self.closed = True
                self.worker.active = None
            else:
                self.close()
        return result

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.worker is not None:
            self.worker.close()
        else:
            if self.process.is_alive():
                self.process.terminate()
            threading.Thread(target=_reap, args=(self.process, self.connection), name="cde2-prediction-reaper", daemon=True).start()
