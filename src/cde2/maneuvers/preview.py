"""Bounded prediction workers, isolated from authoritative flight state."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import multiprocessing as mp
import os
import pickle
import threading
import time
import warnings
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .dynamics import FlightDynamics
from .model import ManeuverError, parse_plan
from .delivery import SCHEMA as CHUNK_SCHEMA, ChunkReader, ChunkWriter, DeliveryLost, MAX_BYTES, MAX_POINTS, send_frame

SAMPLING_POLICY = "ias15-accepted-trajectory-v1"
EXACT_POLICY = "exact-output-stops"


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
    descriptor = snapshot["rail"].get("descriptor")
    if descriptor is None:
        from cde2.streams.rail_table import RailTable
        table = RailTable(Path(snapshot["rail"]["path"]))
        try:
            descriptor = table.descriptor.to_dict()
        finally:
            table.close()
    return (json.dumps(descriptor, sort_keys=True, separators=(",", ":")),)


@dataclass(frozen=True)
class FrozenSnapshot:
    """The sole encoded request snapshot; immutable across queues and IPC."""
    payload: bytes
    identity: str

    @classmethod
    def seal(cls, snapshot: dict[str, Any], instance: str = "", context: int = 0) -> FrozenSnapshot:
        identity = rail_identity(snapshot)
        access = b""
        if identity is not None:
            rail = {key:value for key,value in snapshot['rail'].items() if key != 'path'}
            rail['descriptor'] = json.loads(identity[0])
            access = str(snapshot['rail']['path']).encode('utf-8')
            snapshot = {**snapshot, 'rail':rail}
        payload = pickle.dumps((instance, context, snapshot, identity), protocol=5)
        digest = hashlib.sha256(payload).hexdigest()
        if identity is not None:
            # One physics encoding. Access information travels beside it but
            # does not make byte-identical Rails different physical contexts.
            payload = b'CDR4'+len(access).to_bytes(4,'little')+access+payload
        return cls(payload, digest)

    def restore(self) -> dict[str, Any]:
        if self.payload[:4] == b'CDR4':
            end = 8+int.from_bytes(self.payload[4:8],'little')
            snapshot = pickle.loads(memoryview(self.payload)[end:])[2]
            snapshot['rail']['path'] = self.payload[8:end].decode('utf-8')
            return snapshot
        return pickle.loads(self.payload)[2]


def snapshot_identity(snapshot: dict[str, Any] | FrozenSnapshot, instance: str = "", context: int = 0) -> str:
    """Include integrator bytes, fuel, schedules, units and external-rail identity."""
    return snapshot.identity if isinstance(snapshot, FrozenSnapshot) else FrozenSnapshot.seal(snapshot, instance, context).identity


class PredictionCache:
    """Bounded dependency nodes: restorable prefixes and read-only trajectories."""

    def __init__(self, *, reuse_trajectories: bool = True, max_bytes: int = 32*1024*1024) -> None:
        self.rail_key: tuple | None = None
        self.table: Any = None
        self.prefixes: OrderedDict[str, bytes] = OrderedDict()
        self.branches: OrderedDict[str, Any] = OrderedDict()
        self.reuse_trajectories = reuse_trajectories
        self.max_bytes = max_bytes
        self.recent_branches: OrderedDict[str, None] = OrderedDict()
        self.branch_misses = 0

    @property
    def nbytes(self) -> int:
        return (sum(len(value)+1024 for value in self.prefixes.values())
                +sum(value.nbytes for value in self.branches.values())+256*len(self.recent_branches))

    def record_branch(self, key: str) -> bool:
        """Stop retaining churn after four distinct misses; repetition reopens admission.

        Existing branches remain usable. Only a bounded 16-key history is needed
        to recognize a return to comparisons after a continuous parameter drag.
        """
        limit = min(16, self.max_bytes//1024)
        if not limit:
            return False
        repeated = key in self.recent_branches
        self.recent_branches[key] = None
        self.recent_branches.move_to_end(key)
        while len(self.recent_branches) > limit:
            self.recent_branches.popitem(last=False)
        self.branch_misses = 0 if repeated else min(5, self.branch_misses+1)
        self.trim()
        return self.branch_misses <= 4

    def trim(self) -> None:
        while self.branches and (len(self.branches) > 4 or self.nbytes > self.max_bytes):
            self.branches.popitem(last=False)[1].close()
        while self.prefixes and (len(self.prefixes) > 4 or self.nbytes > self.max_bytes):
            self.prefixes.popitem(last=False)

    def put_branch(self, key, branch) -> None:
        if branch is not None:
            old = self.branches.pop(key, None)
            if old is not None:
                old.close()
            self.branches[key] = branch
            self.trim()

    def rail(self, snapshot: dict) -> Any:
        key = rail_identity(snapshot)
        path = Path(snapshot["rail"]["path"]) if key is not None else None
        changed = self.table is not None and (path != self.table.path or
            self.table._stat_key(path.stat()) != getattr(self.table, "authority_stat", self.table.file_stat) or
            (hasattr(self.table, "authority_stat") and
             self.table._stat_key(os.fstat(self.table._file.fileno())) != self.table.file_stat))
        if key != self.rail_key or changed:
            for branch in self.branches.values():
                branch.close()
            self.branches.clear()
            if self.table is not None:
                self.table.close()
            self.table = None
            self.rail_key = key
        if key is not None and self.table is None:
            from cde2.streams.rail_cache import prediction_rail
            self.table = prediction_rail(path, expected=json.loads(key[0]))
        return self.table

    def put_prefix(self, key: str, flight: FlightDynamics, source: dict) -> None:
        snapshot = {**source, **flight.snapshot()}
        payload = pickle.dumps((snapshot, flight.nodes), protocol=5)
        if len(payload)+1024 > self.max_bytes:
            return
        self.prefixes[key] = payload
        self.prefixes.move_to_end(key)
        self.trim()

    def close(self) -> None:
        for branch in self.branches.values():
            branch.close()
        self.branches.clear()
        if self.table is not None:
            self.table.close()
        self.table = None
        self.prefixes.clear()
        self.recent_branches.clear()
        self.branch_misses = 0


def restore(snapshot: dict[str, Any], cache: PredictionCache | None = None,
            timings: dict[str, float] | None = None) -> tuple[FlightDynamics, Any]:
    if snapshot.get("numerical_policy") not in (None, SAMPLING_POLICY, EXACT_POLICY):
        raise ManeuverError("invalid_numerical_policy", "Unknown snapshot numerical policy")
    import rebound
    table = None
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*function pointers.*")
        sim = rebound.Simulation(snapshot["simulation"])
    from .native import NativeContext, enabled
    external = gravity = native = None
    if snapshot.get("rail"):
        from cde2.streams.rail_table import RailTable
        from cde2.streams.rail_gravity import RailForces, gravity_sources, source_gravity_constant
        rail = snapshot["rail"]
        table = cache.rail(snapshot) if cache is not None else RailTable(Path(rail["path"]), expected=rail.get("descriptor"))
        sources = gravity_sources(table)
        g = float(source_gravity_constant(table) or 0)
        softening = float(rail.get("softening", 0))
        if enabled():
            native = NativeContext(sim)
            native.configure_rail(table, g, sources, softening)
            external = native.external_state
        else:
            gravity = RailForces(table, g, sources, softening, timings)
            external = gravity.external_state
    flight = FlightDynamics(sim, snapshot["units"], dict(snapshot["body_indices"]),
                            external_state=external, gravity=gravity, native=native)
    flight.crafts = copy.deepcopy(snapshot["crafts"])
    flight.executions = copy.deepcopy(snapshot["executions"])
    flight.replacements = copy.deepcopy(snapshot["replacements"])
    policy = snapshot.get("rail_grouping", "single-v1")
    if policy != "single-v1" or snapshot.get("group_states"):
        from .groups import enable
        try:
            enable(flight, policy, saved=snapshot.get("group_states"))
            if flight.native.groups is not None:
                flight.native.groups.prepare()
        except Exception:
            if table is not None and cache is None:
                table.close()
            raise
    return flight, table


def trajectory_lists(value: dict, *, start=0, stop=None) -> dict:
    """Materialize caller-owned JSON lists only at the public result boundary."""
    if "_trajectory" not in value:
        return value
    result = dict(value)
    ids, required, states = result.pop("_trajectory")
    from .trajectory_blocks import TrajectoryBlocks
    if isinstance(states, TrajectoryBlocks):
        result["tracks_m"], result["velocities_m_s"] = states.lists(ids, required, start, stop)
        return result
    states = states[start:stop]
    result["tracks_m"] = {body: states[:, i, :3].tolist() for i, body in enumerate(ids)}
    result["velocities_m_s"] = {body: states[:, i, 3:].tolist() for i, body in enumerate(ids) if body in required}
    return result


def calculate(snapshot: dict[str, Any], request: dict[str, Any], *, cache: PredictionCache | None = None,
              on_progress: Callable[[dict], None] | None = None, array_output: bool = False,
              incremental: bool = False, check_active=None) -> dict[str, Any]:
    import numpy as np
    from .native import enabled
    if snapshot.get("numerical_policy") not in (None, SAMPLING_POLICY, EXACT_POLICY):
        raise ManeuverError("invalid_numerical_policy", "Unknown snapshot numerical policy")
    requested_policy = request.get("_sampling_policy")
    if requested_policy not in (None, SAMPLING_POLICY, EXACT_POLICY):
        raise ManeuverError("invalid_numerical_policy", "Unknown prediction sampling policy")
    native_backend = enabled()
    reference = request.get("command") == "maneuver.reference"
    if requested_policy == SAMPLING_POLICY and not native_backend:
        raise ManeuverError("sampling_unavailable", "Accepted trajectories require native IAS15")
    sampling_policy = EXACT_POLICY if reference or not native_backend else requested_policy or SAMPLING_POLICY
    began = time.perf_counter()
    timings = {key: 0.0 for key in ("restoration", "integration", "sampling", "rail_sampling", "gravity_callback")}
    timings["queue"] = max(0.0, (time.monotonic()-request.get("_queued_at", time.monotonic()))*1000)
    # Select a prefix before allocating/restoring an IAS15 workspace. Older
    # in-process snapshots without time metadata retain one compatibility read.
    initial_t = snapshot.get("time_s")
    flight = table = None
    if initial_t is None:
        flight, table = restore(snapshot, cache, timings)
        initial_t = float(flight.sim.t)
    base_identity = request.get("snapshot_id") or snapshot_identity(snapshot)
    purpose = request.get("purpose", "confirm")
    interactive = purpose == "interactive" and not reference
    raw = reference_plan(request) if reference else request.get("plan")
    plan = parse_plan(raw) if raw else None
    plan_value = plan.to_dict() if plan else None
    start = float(request.get("effective_time_s", initial_t))
    horizon = float(request.get("horizon_s", 3600))
    local_start = initial_t
    prefix_key = None
    cached = None
    if interactive and plan:
        selected = request.get("selected_node_id", request.get("selected_segment_id"))
        index = next((i for i, segment in enumerate(plan.segments) if segment.id == selected), 0)
        local_start = max(initial_t, start+plan.segments[index].start_s)
        horizon = min(300.0, horizon)
        if cache is not None and local_start > initial_t:
            prefix = {**plan_value, "segments": plan_value["segments"][:index]}
            prefix_key = hashlib.sha256(json.dumps({"snapshot": base_identity,
                "numerical_policy": sampling_policy, "backend": "native" if native_backend else "python",
                "plan": prefix, "effective": start,
                "required_body_ids": request.get("required_body_ids", []),
                "replace": bool(request.get("replace_active"))}, sort_keys=True).encode()).hexdigest()
            # The selected node has not fired at a strictly earlier checkpoint.
            candidates = [key for key in cache.prefixes if isinstance(key, tuple)
                          and key[0] == prefix_key and key[1] < local_start]
            if candidates:
                restored_key = max(candidates, key=lambda key: key[1])
                cached = cache.prefixes[restored_key]
    cache_hit = cached is not None
    from .reuse import physical_key, BranchBuilder
    branch_key = None
    builder = None
    if (cache is not None and cache.reuse_trajectories and native_backend and not reference
            and request.get("command") == "maneuver.preview" and sampling_policy == SAMPLING_POLICY
            and snapshot.get("rail_grouping", "single-v1") == "single-v1" and not snapshot.get("group_states")):
        branch_end = local_start+horizon if interactive else max(initial_t+horizon, start+plan.duration_s if plan else initial_t)
        branch_end = min(branch_end, float(request.get("end_time_s", branch_end)))
        branch_key = physical_key(base_identity, request, plan_value,
                                  sampling_policy, start, local_start, branch_end)
        # Revalidate the external resource before a hit can bypass restoration.
        if branch_key in cache.branches and snapshot.get("rail"):
            cache.rail(snapshot)
        branch = cache.branches.get(branch_key)
        if branch is not None:
            cache.branches.move_to_end(branch_key)
            cache.branch_misses = 0
            timings["restoration"] = (time.perf_counter()-began)*1000
            return branch.replay(request, array_output=array_output, incremental=incremental, began=began,
                                 timings=timings, prefix_hit=cache_hit, cache_bytes=cache.nbytes)
        if cache.record_branch(branch_key):
            builder = BranchBuilder(cache.max_bytes)
    if cached is not None:
        selected_snapshot, nodes = pickle.loads(cached)
        flight, table = restore(selected_snapshot, cache, timings)
        flight.nodes = nodes
        if plan.body_id in flight.replacements:
            boundary, _ = flight.replacements[plan.body_id]
            flight.replacements[plan.body_id] = (boundary, plan)
        else:
            flight.executions[plan.body_id].plan = plan
        cache.prefixes.move_to_end(restored_key)
    else:
        if flight is None:
            flight, table = restore(snapshot, cache, timings)
    timings["restoration"] = (time.perf_counter()-began)*1000
    diagnostic = bool(request.get("_diagnostics"))
    if diagnostic and flight.native is not None:
        flight.native.diagnostics()
    try:
        if plan and cache_hit:
            # Prefix admission already checked schedule conflicts for this base
            # identity. Revalidate the edited suffix with the original fuel
            # budget (or the replacement boundary's budget), not prefix fuel.
            craft = snapshot["crafts"][plan.body_id]
            fuel = craft.fuel_mass_kg
            if request.get("replace_active"):
                fuel = snapshot["executions"][plan.body_id].committed_fuel_at(start, craft.dry_mass_kg)
            flight.validate(plan, initial_t, epoch=start, fuel=fuel)
        if plan and not cache_hit:
            flight.schedule(plan, start, replace=bool(request.get("replace_active")))
        end = local_start+horizon if interactive else max(initial_t+horizon, start+plan.duration_s if plan else initial_t)
        end = min(end, float(request.get("end_time_s", end)))
        if table is not None:
            table.require_coverage(initial_t, end)
        samples = max(2, min(64 if interactive else 8192, int(request.get("samples", 256))))
        required = list(dict.fromkeys(request.get("required_body_ids", [])))
        if interactive and plan and plan.body_id not in required:
            required.insert(0, plan.body_id)
        flight.node_reference_ids = required
        body_ids = required if reference or interactive else list(dict.fromkeys([*snapshot.get("render_indices", flight.body_indices), *required]))
        point_budget = min(MAX_POINTS, int(request.get("_max_points", MAX_POINTS)))
        if samples*max(1, len(body_ids)) > point_budget:
            raise ManeuverError("preview_too_large", "Prediction output exceeds point budget")
        states = np.empty((samples+2, len(body_ids), 6), dtype=np.float64)
        from .native import NativeSampler
        sampler = NativeSampler(flight, body_ids) if flight.native is not None else None
        if sampler is None and requested_policy == SAMPLING_POLICY:
            raise ManeuverError("sampling_unavailable", "Accepted trajectories require native IAS15")
        dense = sampler is not None and sampling_policy == SAMPLING_POLICY
        sampling_policy = SAMPLING_POLICY if dense else EXACT_POLICY
        trajectory_id = branch_key or physical_key(base_identity, request, plan_value,
            sampling_policy, start, local_start, end, backend="native" if native_backend else "python",
            samples=None if dense else samples)
        trajectory_events: list[dict] = []
        accepted_intervals: list[list[float]] = []
        recomputed_intervals: list[list[float]] = []
        times: list[float] = []
        sample_kinds: list[int] = []  # 0 accepted, 1 display polynomial, 2 event, 3 exact reference/compatibility.
        budget_s = min(.5, max(.01, float(request.get("work_budget_ms", 150))/1000)) if interactive else math.inf
        last_progress = time.perf_counter()
        published = 0

        def advance(t: float) -> None:
            if check_active:
                check_active()
            integration = time.perf_counter()
            flight.advance(t)
            timings["integration"] += (time.perf_counter()-integration)*1000

        def sample(t: float) -> None:
            sampling = time.perf_counter()
            rows = sampler.sample() if sampler is not None else None
            if rows is not None:
                states[len(times)] = rows
            else:
                for j, body_id in enumerate(body_ids):
                    position, velocity = flight.state(body_id, t)
                    states[len(times), j, :3] = position
                    states[len(times), j, 3:] = velocity
            times.append(t)
            sample_kinds.append(2 if any(e["time_s"] == t for e in trajectory_events) else 0 if dense else 3)
            timings["sampling"] += (time.perf_counter()-sampling)*1000

        def packet(complete: bool) -> dict:
            nonlocal published
            constructing = time.perf_counter()
            if plan:
                execution = flight.executions.get(plan.body_id)
                if execution and execution.status == "failed":
                    raise ManeuverError("prediction_failed", execution.error)
            coverage_end = times[-1] if times else float(flight.sim.t)
            # Byte-backed arrays cannot be made writable by a downstream view.
            # JSON callers convert directly, without a redundant array copy.
            offset = published if incremental else 0
            rows = states[offset:len(times)]
            if array_output:
                rows = np.frombuffer(rows.tobytes(), dtype=np.float64).reshape(rows.shape)
            result = {"time_s": initial_t, "times_s": list(times[offset:]),
                      "sample_kinds": sample_kinds[offset:] if dense else [3]*len(times[offset:]),
                      "_trajectory": (tuple(body_ids), tuple(required), rows), "purpose": purpose,
                      "coverage_start_s": times[0] if times else float(flight.sim.t),
                      "coverage_end_s": coverage_end, "requested_end_s": end, "complete": complete,
                      "snapshot_id": request.get("snapshot_id", ""), "prefix_cache_hit": cache_hit,
                      "trajectory_cache_hit": False,
                      "sampling_kind": sampling_policy,
                      "trajectory_id": trajectory_id,
                      "authoritative_time_s": float(flight.sim.t),
                      "trajectory_events": copy.deepcopy(trajectory_events),
                      "timings_ms": {**timings, "total": (time.perf_counter()-began)*1000}}
            if incremental:
                result["start_index"] = offset
                published = len(times)
            if reference:
                result.update(reference_body_id=request.get("reference_body_id", ""),
                              view_reference_body_id=request.get("view_reference_body_id", ""),
                              before_segment_id=request.get("before_segment_id", ""))
            else:
                result.update(nodes=copy.deepcopy(flight.nodes),
                              final_states={body_id: flight.state(body_id, float(flight.sim.t)) for body_id in flight.crafts},
                              crafts=flight.status())
            if not array_output:
                result = trajectory_lists(result)
            result["timings_ms"]["total"] = (time.perf_counter()-began)*1000
            if diagnostic:
                result["diagnostics"] = {
                    "schema": "cde2.prediction-diagnostics.v1",
                    "native": flight.native.metrics() if flight.native is not None else None,
                    "output_points": len(times)*len(body_ids),
                    "packet_copy_ms": (time.perf_counter()-constructing)*1000,
                    "sampling_kind": sampling_policy,
                    "trajectory": flight.native.trajectory_info() if dense else None,
                    "accepted_intervals": accepted_intervals.copy() if dense else None,
                    "integration_timing_includes_batch_sampling": not dense,
                    "reuse": {"windows": 0, "cache_bytes": cache.nbytes if cache else 0,
                              "recomputed_intervals": recomputed_intervals.copy()},
                }
            if complete and builder is not None:
                cache.put_branch(branch_key, builder.finish(result, body_ids, required, states[0], local_start, end))
            return result

        if interactive and local_start > float(flight.sim.t):
            sample(float(flight.sim.t))
            boundary = math.nextafter(local_start, -math.inf)
            while float(flight.sim.t) < boundary:
                advance(min(boundary, float(flight.sim.t)+30.0))
                if time.perf_counter()-began >= budget_s:
                    if prefix_key is not None and cache is not None:
                        cache.put_prefix((prefix_key, float(flight.sim.t)), flight, snapshot)
                    sample(float(flight.sim.t))
                    return packet(False)
            if prefix_key is not None and cache is not None:
                cache.put_prefix((prefix_key, float(flight.sim.t)), flight, snapshot)
            times.clear()
            sample_kinds.clear()
        output_times = [local_start+(end-local_start)*i/(samples-1) for i in range(samples)]
        if interactive:
            # Sub-ULP interior requests coincide; preserve both representable endpoints.
            output_times = list(dict.fromkeys(output_times))
        if interactive and plan and end > local_start and not dense:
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
        if dense:
            # Samples do not enter event/window selection. The native cache is
            # consumed before advancing another bounded transaction.
            event_bytes = event_points = 0

            def retain_event(event):
                nonlocal event_bytes, event_points
                if event is None:
                    return
                event_bytes += len(pickle.dumps(event, protocol=5))
                event_points += 2*len(event["left"])
                if event_bytes+states.nbytes+len(output_times)*8 > MAX_BYTES or event_points+len(output_times)*len(body_ids) > point_budget:
                    raise ManeuverError("preview_too_large", "Required event states exceed prediction budget")
                trajectory_events.append(event)

            if float(flight.sim.t) == local_start:
                left = {body: flight.state(body, local_start) for body in body_ids}
                old_nodes = len(flight.nodes)
                advance(local_start)
                if len(flight.nodes) != old_nodes:
                    right = {body: flight.state(body, local_start) for body in body_ids}
                    retain_event({"time_s": local_start, "kind": "exact-event", "left": left,
                                  "right": right, "continuous": left == right})
            i = 0
            while i < len(output_times) and output_times[i] <= float(flight.sim.t):
                sample(output_times[i]); i += 1
            window = 30.0 if interactive else 300.0
            window_end = min(end, float(flight.sim.t)+window)
            while float(flight.sim.t) < end:
                if check_active:
                    check_active()
                integration = time.perf_counter()
                before = float(flight.sim.t)
                event = flight.advance_to_boundary(window_end, event_body_ids=body_ids)
                if builder is not None:
                    builder.append(sampler)
                if diagnostic:
                    accepted_intervals.extend(flight.native.trajectory_intervals().tolist())
                    recomputed_intervals.append([before, float(flight.sim.t)])
                timings["integration"] += (time.perf_counter()-integration)*1000
                retain_event(event)
                reached = float(flight.sim.t)
                stop = i
                while stop < len(output_times) and output_times[stop] <= reached:
                    stop += 1
                if stop > i:
                    sampling = time.perf_counter()
                    rows, kinds = sampler.sample_trajectory(output_times[i:stop], with_kinds=True)
                    if event is not None:
                        kinds[np.asarray(output_times[i:stop]) == event["time_s"]] = 2
                    states[len(times):len(times)+len(rows)] = rows
                    times.extend(output_times[i:stop])
                    sample_kinds.extend(kinds.tolist())
                    timings["sampling"] += (time.perf_counter()-sampling)*1000
                    i = stop
                if reached >= window_end:
                    window_end = min(end, window_end+window)
                current = time.perf_counter()
                if reached < end and interactive and current-began >= budget_s:
                    if not times or times[-1] != reached:
                        sample(reached)
                    return packet(False)
                progress_enabled = interactive or (request.get("command") == "maneuver.preview"
                    and request.get("_progress_enabled", request.get("purpose") == "confirm"))
                if reached < end and len(times) >= 2 and progress_enabled and on_progress is not None and current-last_progress >= .05:
                    on_progress(packet(False)); last_progress = current
            return packet(True)

        i = 0
        while i < len(output_times):
            if check_active:
                check_active()
            t = output_times[i]
            batched = False
            if sampler is not None and not interactive and t > float(flight.sim.t):
                # Python admits only stops strictly before the next event.
                # Every complete group of eight shares one native checkpoint.
                boundary = flight._next_boundary(math.inf)
                stop = i
                while stop < min(len(output_times), i+8) and output_times[stop] < boundary:
                    stop += 1
                if stop > i:
                    integration = time.perf_counter()
                    rows, code = sampler.batch(output_times[i:stop])
                    timings["integration"] += (time.perf_counter()-integration)*1000
                    if not code:
                        flight._due()
                        sampling = time.perf_counter()
                        states[len(times):len(times)+len(rows)] = rows
                        times.extend(output_times[i:stop])
                        timings["sampling"] += (time.perf_counter()-sampling)*1000
                        i = stop-1
                        batched = True
                    # Failure restores the entire entry. Retry this first stop
                    # through normal advance for existing per-craft recovery.
            # Low requested sample counts must not turn an interactive job into
            # one unbounded coast. Wall budgets remain cooperative at accepted
            # IAS15 boundaries; the supervisor handles a native call that stalls.
            while interactive and t-float(flight.sim.t) > 30:
                advance(float(flight.sim.t)+30)
                if time.perf_counter()-began >= budget_s and times:
                    sample(float(flight.sim.t))
                    return packet(False)
            if not batched:
                advance(t)
                sample(t)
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
        if builder is not None:
            builder.close()
        if table is not None and cache is None:
            table.close()


def _child(connection: Any, snapshot: FrozenSnapshot | None = None, request: dict[str, Any] | None = None,
           generation=None) -> None:
    cache = PredictionCache()
    persistent = snapshot is None
    try:
        while True:
            if persistent:
                try:
                    request = pickle.loads(connection.recv_bytes())
                    payload = connection.recv_bytes()
                except EOFError:
                    return
                snapshot = FrozenSnapshot(payload, request["snapshot_id"])
            assert snapshot is not None and request is not None
            future_format = request.get("_future_packet")
            key = "future" if future_format is not None else ("reference" if request.get("command") == "maneuver.reference" else "preview")
            # The persistent mailbox drains continuously, so a stalled frame is
            # a failure. A disposable job is read only when its owner polls.
            deadline = 2.0 if persistent else float(request.get("_send_timeout", 30))
            def check_active():
                if generation is not None and generation.value != request["_generation"]:
                    raise InterruptedError("Prediction superseded")

            def deliver(frame: dict) -> int:
                check_active()
                if generation is not None:
                    frame["_generation"] = request["_generation"]
                return send_frame(connection, frame, timeout=deadline)
            try:
                check_active()
                def progress(value: dict) -> None:
                    chunks.emit(value, key)
                chunks = ChunkWriter(request.get("_job_id"), request.get("_generation"), deliver)
                incremental = persistent and future_format is None
                value = calculate(snapshot.restore(), request, cache=cache, array_output=True,
                                  on_progress=progress if incremental else None, incremental=incremental,
                                  check_active=check_active if generation is not None else None)
                if future_format is not None:
                    from cde2.runtime.future_wire import packet_from_prediction
                    value = packet_from_prediction(value, **future_format)
                if incremental:
                    chunks.emit(value, key, terminal=True)
                else:
                    deliver({"ok": True, "progress": False, key: value})
            except InterruptedError:
                pass
            except DeliveryLost:
                # Never append a frame after a partial one; the owner reports
                # the closed pipe as a crash and replaces this process.
                return
            except Exception as exc:
                try:
                    deliver({"ok": False, "code": getattr(exc, "code", "prediction_failed"), "error": str(exc)})
                except InterruptedError:
                    pass
                except DeliveryLost:
                    return
            if not persistent:
                return
            # IPC owns sampled arrays. Retain only bounded dependency nodes,
            # never another expanded trajectory or writable solver workspace.
            snapshot = request = value = None
            payload = b""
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

    def __init__(self, connection: Any, activity=None) -> None:
        self.connection = connection
        self.activity = activity
        self.messages: deque[dict] = deque()
        self.lock = threading.Lock()
        self.error: str | None = None
        self.assembler: ChunkReader | None = None
        self.generation = None
        self.pending_bytes = 0
        self.reader = threading.Thread(target=self._receive, name="cde2-prediction-results", daemon=True)
        self.reader.start()

    def _receive(self) -> None:
        try:
            while True:
                payload = self.connection.recv_bytes(MAX_BYTES)
                result = pickle.loads(payload)
                with self.lock:
                    if "_generation" in result and result.pop("_generation") != self.generation:
                        continue
                    if result.get("schema") == CHUNK_SCHEMA:
                        if self.assembler is None:
                            raise ValueError("Prediction generation was not admitted")
                        result = self.assembler.accept(result)
                        if not result.get("progress"):
                            # The validated final owns a complete baseline.
                            # Undelivered deltas can be replaced only here;
                            # service emits the suffix after its last wire cut.
                            self.messages.clear()
                            self.pending_bytes = 0
                        self.pending_bytes += len(payload)
                        if self.pending_bytes > MAX_BYTES or len(self.messages) >= 512:
                            raise ValueError("Prediction mailbox exceeds budget")
                        # Deltas are ordered and never latest-only coalesced.
                        self.messages.append(result)
                        if self.activity is not None:
                            self.activity.set()
                        continue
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
                    if self.activity is not None:
                        self.activity.set()
        except (EOFError, OSError, ValueError, KeyError, TypeError, pickle.UnpicklingError) as exc:
            self.error = str(exc) or "Prediction process exited unexpectedly"
            if self.activity is not None:
                self.activity.set()

    def pop(self) -> dict | None:
        if not self.lock.acquire(blocking=False):
            return None
        try:
            result = self.messages.popleft() if self.messages else None
            if not self.messages:
                self.pending_bytes = 0
            return result
        finally:
            self.lock.release()


class PredictionWorker:
    def __init__(self, *, name: str = "cde2-prediction", retain_blocks: bool = False, activity=None) -> None:
        context = mp.get_context("spawn")
        self.connection, writer = context.Pipe()
        # One parent writer and one child reader on the supported 64-bit runtime.
        # A terminated child must never leave a semaphore locked.
        self.current = context.RawValue("Q", 0)
        self.process = context.Process(target=_child, args=(writer, None, None, self.current), name=name, daemon=True)
        self.process.start()
        writer.close()
        self.closed = False
        self.active: PredictionJob | None = None
        self.reaper: threading.Thread | None = None
        self.mailbox = _ResultMailbox(self.connection, activity)
        self.generation = 0
        self.retain_blocks = retain_blocks
        self.condition = threading.Condition()
        self.queued = None
        self.writer = threading.Thread(target=self._send_jobs, name="cde2-prediction-submit", daemon=True)
        self.writer.start()

    def _send_jobs(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.queued is not None)
                if self.closed:
                    return
                job, request, payload = self.queued
                self.queued = None
            try:
                self.connection.send_bytes(request)
                self.connection.send_bytes(payload)
            except (OSError, ValueError) as exc:
                job.send_error = str(exc)
            finally:
                del job, request, payload

    def cancel(self, job):
        if self.active is not job:
            return
        self.active = None
        self.current.value = 0
        with self.condition:
            self.queued = None
        with self.mailbox.lock:
            self.mailbox.generation = self.mailbox.assembler = None
            self.mailbox.messages.clear()
            self.mailbox.pending_bytes = 0

    def submit(self, snapshot: dict | FrozenSnapshot, request: dict, timeout: float = 30) -> PredictionJob:
        if self.closed or self.active is not None:
            raise RuntimeError("Prediction worker is unavailable or busy")
        frozen = snapshot if isinstance(snapshot, FrozenSnapshot) else FrozenSnapshot.seal(snapshot)
        if len(frozen.payload) > MAX_BYTES:
            raise ValueError("Prediction snapshot exceeds byte budget")
        self.generation += 1
        self.current.value = self.generation
        request = {**request, "snapshot_id": frozen.identity, "_job_id": uuid.uuid4().hex,
                   "_generation": self.generation}
        with self.mailbox.lock:
            self.mailbox.generation = self.generation
            self.mailbox.assembler = ChunkReader(request["_job_id"], self.generation, retain_blocks=self.retain_blocks)
        # Freeze both frames before returning: the caller may mutate its request
        # immediately while the pipe writer waits for the worker to import.
        request_bytes = pickle.dumps(request, protocol=5)
        job = PredictionJob.__new__(PredictionJob)
        job.worker = self
        job.connection, job.process = self.connection, self.process
        job.deadline = time.monotonic()+timeout
        job.closed = False
        job.send_error = None
        self.active = job
        # A large binary snapshot can exceed the OS pipe buffer while a newly
        # spawned worker imports modules. Keep that write off the flight loop.
        with self.condition:
            self.queued = (job, request_bytes, frozen.payload)
            self.condition.notify()
        return job

    def close(self, *, wait: bool = False) -> None:
        if not self.closed:
            with self.condition:
                self.closed = True
                self.queued = None
                self.condition.notify()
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
        frozen = FrozenSnapshot.seal(snapshot)
        request = {**copy.deepcopy(request), "snapshot_id": frozen.identity, "_send_timeout": timeout}
        self.process = context.Process(target=_child, args=(writer, frozen, request), name="cde2-prediction", daemon=True)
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
                for key in ("preview", "reference"):
                    if key in result:
                        result[key] = trajectory_lists(result[key])
            except (EOFError, OSError):
                result = {"ok": False, "code": "prediction_crashed", "error": "Prediction process exited unexpectedly"}
        elif not self.process.is_alive():
            result = {"ok": False, "code": "prediction_crashed", "error": f"Prediction process exited ({self.process.exitcode})"}
        if result is not None and not result.get("progress"):
            if self.worker is None:
                self.close()
            else:
                self.closed = True
                if result.get("code") in {"prediction_crashed", "prediction_timeout"}:
                    self.worker.close()
                else:
                    self.worker.active = None
        return result

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.worker is not None:
            self.worker.cancel(self)
        else:
            if self.process.is_alive():
                self.process.terminate()
            threading.Thread(target=_reap, args=(self.process, self.connection), name="cde2-prediction-reaper", daemon=True).start()
