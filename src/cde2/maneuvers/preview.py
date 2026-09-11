"""Disposable, bounded prediction processes, isolated from authoritative flight."""

from __future__ import annotations

import copy
import multiprocessing as mp
import time
import warnings
from pathlib import Path
from typing import Any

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
        # Keep the plan identity and revision so schedule() preserves the old
        # execution up to a replacement boundary, including its consumed fuel.
        raw["segments"] = [{"id": "reference-coast", "kind": "impulse", "start_s": 0,
                            "duration_s": 0, "isp_s": 300, "delta_v_m_s": 0,
                            "direction": {"mode": "vector", "vector": [1, 0, 0]}}]
    return raw


def restore(snapshot: dict[str, Any]) -> tuple[FlightDynamics, Any]:
    import rebound
    table = None
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*function pointers.*")
        sim = rebound.Simulation(snapshot["simulation"])
    external = gravity = None
    if snapshot.get("rail"):
        from cde2.streams.rails import RailTable, gravity_sources, source_gravity_constant
        rail = snapshot["rail"]
        table = RailTable(Path(rail["path"]))
        ids = {str(body.get("body_id", f"rail_{i}")): i for i, body in enumerate(table.bodies)}
        sources = gravity_sources(table)
        g = float(source_gravity_constant(table) or 0)
        softening = float(rail.get("softening", 0))

        def external(body_id: str, t: float) -> Any:
            return table.sample(t)[ids[body_id]] if body_id in ids else None

        def gravity(ptr: Any) -> None:
            current = ptr.contents if hasattr(ptr, "contents") else ptr
            states = table.sample(float(current.t))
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
    flight = FlightDynamics(sim, snapshot["units"], dict(snapshot["body_indices"]), external_state=external, gravity=gravity)
    flight.crafts = copy.deepcopy(snapshot["crafts"])
    flight.executions = copy.deepcopy(snapshot["executions"])
    flight.replacements = copy.deepcopy(snapshot["replacements"])
    return flight, table


def calculate(snapshot: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    flight, table = restore(snapshot)
    try:
        initial_t = float(flight.sim.t)
        reference = request.get("command") == "maneuver.reference"
        raw = reference_plan(request) if reference else request.get("plan")
        plan = parse_plan(raw) if raw else None
        start = float(request.get("effective_time_s", initial_t))
        if plan:
            flight.schedule(plan, start, replace=bool(request.get("replace_active")))
        horizon = float(request.get("horizon_s", 3600))
        end = max(initial_t+horizon, start+plan.duration_s if plan else initial_t)
        end = min(end, float(request.get("end_time_s", end)))
        samples = max(2, min(8192, int(request.get("samples", 256))))
        required = request.get("required_body_ids", [])
        flight.node_reference_ids = required
        body_ids = required if reference else list(dict.fromkeys([*snapshot.get("render_indices", flight.body_indices), *required]))
        tracks = {body_id: [] for body_id in body_ids}
        velocities: dict[str, list] = {body_id: [] for body_id in required}
        times = [initial_t+(end-initial_t)*i/(samples-1) for i in range(samples)]
        for t in times:
            flight.advance(t)
            for body_id, points in tracks.items():
                position, velocity = flight.state(body_id, t)
                points.append(list(position))
                if body_id in velocities:
                    velocities[body_id].append(list(velocity))
        if plan:
            execution = flight.executions[plan.body_id]
            if execution.status == "failed":
                raise ManeuverError("prediction_failed", execution.error)
        if reference:
            return {"time_s": initial_t, "times_s": times, "tracks_m": tracks,
                    "velocities_m_s": velocities, "reference_body_id": request.get("reference_body_id", ""),
                    "view_reference_body_id": request.get("view_reference_body_id", ""),
                    "before_segment_id": request.get("before_segment_id", "")}
        return {"time_s": initial_t, "times_s": times, "tracks_m": tracks,
                "velocities_m_s": velocities,
                "nodes": flight.nodes, "final_states": {body_id: flight.state(body_id, end) for body_id in flight.crafts},
                "crafts": flight.status()}
    finally:
        if table is not None:
            table.close()


def _child(connection: Any, snapshot: dict[str, Any], request: dict[str, Any]) -> None:
    try:
        key = "reference" if request.get("command") == "maneuver.reference" else "preview"
        connection.send({"ok": True, key: calculate(snapshot, request)})
    except Exception as exc:
        connection.send({"ok": False, "code": getattr(exc, "code", "prediction_failed"), "error": str(exc)})
    finally:
        connection.close()


class PredictionJob:
    def __init__(self, snapshot: dict[str, Any], request: dict[str, Any], timeout: float = 30) -> None:
        context = mp.get_context("spawn")
        self.connection, writer = context.Pipe(duplex=False)
        self.process = context.Process(target=_child, args=(writer, snapshot, request), name="cde2-prediction", daemon=True)
        self.deadline = time.monotonic()+timeout
        self.process.start()
        writer.close()
        self.closed = False

    def poll(self) -> dict[str, Any] | None:
        if self.closed:
            return None
        result = None
        if self.connection.poll():
            try:
                result = self.connection.recv()
            except (EOFError, OSError):
                result = {"ok": False, "code": "prediction_crashed", "error": "Prediction process exited unexpectedly"}
        elif not self.process.is_alive():
            result = {"ok": False, "code": "prediction_crashed", "error": f"Prediction process exited ({self.process.exitcode})"}
        elif time.monotonic() >= self.deadline:
            result = {"ok": False, "code": "prediction_timeout", "error": "Prediction timed out; shorten the horizon or reduce samples"}
        if result is not None:
            self.close()
        return result

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.process.is_alive():
            self.process.terminate()
        self.process.join(timeout=1)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(timeout=1)
        self.connection.close()
        self.process.close()
