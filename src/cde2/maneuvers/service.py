"""Correlated preview/commit protocol and authoritative execution status."""

from __future__ import annotations

import copy
import json
import math
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable

from cde2.runtime.paths import runtime_paths
from .dynamics import FlightDynamics
from .model import ManeuverError, identifier, number, parse_plan
from .preview import FrozenSnapshot, PredictionJob, PredictionWorker, rail_identity, reference_plan, trajectory_lists
from .storage import PlanStore
from .delivery import SCHEMA as CHUNK_SCHEMA
from .trajectory_blocks import SealedPrediction


class ManeuverService:
    def __init__(self, flight: Callable[[], FlightDynamics | None], *, end_time: float,
                 snapshot: Callable[[], dict] | None = None, unavailable: str = "units_required") -> None:
        self.get_flight = flight
        self.snapshot_factory = snapshot
        self.end_time = end_time
        self.unavailable = unavailable
        self.instance_id = uuid.uuid4().hex
        self.context_revision = 0
        self._rail_identity = None
        self.previews: OrderedDict[str, dict] = OrderedDict()
        self.results: OrderedDict[str, tuple[str, dict]] = OrderedDict()
        self.result_sizes: dict[str, int] = {}
        self.result_bytes = 0
        self.pending: tuple[PredictionJob, dict, int] | None = None
        self.worker: PredictionWorker | None = None
        self.activity = None
        self.waiting_preview: tuple[FrozenSnapshot, dict, dict, int] | None = None
        self.waiting_reference: tuple[FrozenSnapshot, dict, dict, int] | None = None
        self.store = PlanStore(runtime_paths().data_root)
        self.now = 0.0
        self.outbox: list[dict] = []
        self.event_sequence = 0
        self.event_state_update: Callable[[], dict | None] | None = None
        # One wire delivery at a time: (chunk generator, command, context).
        self.delivery: tuple[Any, dict, int] | None = None

    def capabilities(self) -> dict:
        flight = self.get_flight()
        enabled = flight is not None and flight.sim.integrator == "ias15"
        return {"stream_instance_id": self.instance_id, "context_revision": self.context_revision,
                "event_sequence": self.event_sequence,
                "maneuver_capabilities": {"schema": "cde2.maneuver-capabilities.v1", "enabled": enabled,
                                          "reason": "" if enabled else (self.unavailable if flight is None else "integrator_required"),
                                          "scene_frame": flight.units.frame if flight else "simulation_inertial",
                                          "meters_per_unit": flight.units.meters_per_unit if flight else None,
                                          "target_ids": list(flight.crafts) if flight else [],
                                          "reference_query": True,
                                          "interactive_preview": True,
                                          "direction_modes": ["frame", "vector", "target", "curve"],
                                          "orbital_frames": ["RTN", "VNB"], "visual_nodes_schema": "cde2.maneuver-nodes.v1"}}

    def invalidate(self) -> None:
        self.context_revision += 1
        self.previews.clear()

    def _packet(self, command: dict, **values: Any) -> dict:
        flight = self.get_flight()
        return {"type": "maneuver_result", "schema": "cde2.maneuver-result.v1", "ok": True,
                "request_id": command.get("request_id"), "command": command.get("command"),
                "body_id": command.get("body_id"), "stream_instance_id": self.instance_id,
                "context_revision": self.context_revision, "time_s": float(flight.sim.t) if flight else self.now,
                **({"purpose": command.get("purpose", "confirm"), "edit_revision": command.get("edit_revision", 0)}
                   if command.get("command") == "maneuver.preview" else {}), **values}

    def state_packet(self) -> dict:
        flight = self.get_flight()
        return {"type": "maneuver_state", "schema": "cde2.maneuver-state.v1", **self.capabilities(),
                "time_s": float(flight.sim.t) if flight else self.now, "crafts": flight.status() if flight else []}

    def _remember(self, command: dict, packet: dict) -> None:
        request_id = command["request_id"]
        signature = json.dumps(command, sort_keys=True, allow_nan=False)
        # Keep sealed blocks through the cache boundary. Metadata is detached
        # once; block storage is immutable and can be shared with delivery.
        # JSON replay materializes independent lists only when requested.
        size = len(signature.encode("utf-8"))+2048
        stored = dict(packet)
        for field in ("preview", "reference"):
            value = packet.get(field, {})
            if "_trajectory" in value:
                sealed = SealedPrediction.seal(value)
                stored[field] = sealed
                size += sealed.resident_bytes
                continue
            for tracks in (value.get("tracks_m", {}), value.get("velocities_m_s", {})):
                size += sum(len(points)*192 for points in tracks.values())
            size += len(value.get("nodes", []))*4096
        if size > 32*1024*1024:
            self.results.pop(request_id, None)
            self.result_bytes -= self.result_sizes.pop(request_id, 0)
            return  # Result lookup explicitly reports resync_required after eviction.
        self.result_bytes -= self.result_sizes.get(request_id, 0)
        self.results[request_id] = (signature, copy.deepcopy(stored))
        self.result_sizes[request_id] = size
        self.result_bytes += size
        while len(self.results) > 4096 or self.result_bytes > 32*1024*1024:
            removed, _ = self.results.popitem(last=False)
            self.result_bytes -= self.result_sizes.pop(removed)

    @staticmethod
    def _public_result(packet: dict) -> dict:
        result = copy.deepcopy(packet)
        for key in ("preview", "reference"):
            value = result.get(key)
            if isinstance(value, SealedPrediction):
                result[key] = value.materialize()
            elif isinstance(value, dict):
                result[key] = trajectory_lists(value)
        return result

    def snapshot(self) -> dict:
        flight = self.get_flight()
        if flight is None:
            raise ManeuverError(self.unavailable, "Set physical input units and an IAS15 dynamic backend to enable maneuvers")
        snapshot = self.snapshot_factory() if self.snapshot_factory else flight.snapshot()
        identity = (rail_identity(snapshot), snapshot.get("numerical_policy"), snapshot.get("rail_grouping", "single-v1"))
        if identity != self._rail_identity:
            if self._rail_identity is not None:
                self.invalidate()
            self._rail_identity = identity
        return snapshot

    def handle(self, command: dict, now: float) -> dict | None:
        self.now = now
        name = str(command.get("command", ""))
        if name in {"plan_finite_burn", "commit_finite_burn"}:
            return self._packet(command, ok=False, code="protocol_upgrade_required", error="Use the native maneuver plan protocol")
        if not name.startswith("maneuver."):
            return None
        request_id = command.get("request_id")
        try:
            identifier(request_id, "request_id")
            signature = json.dumps(command, sort_keys=True, allow_nan=False)
            if request_id in self.results:
                previous_signature, packet = self.results[request_id]
                if previous_signature != signature:
                    raise ManeuverError("request_conflict", "This request_id was already used with different content")
                return self._public_result(packet)
            if name != "maneuver.status" and command.get("stream_instance_id") != self.instance_id:
                raise ManeuverError("runtime_changed", "The runtime changed; reload its state and preview again")
            if name == "maneuver.status":
                result = self._packet(command, state=self.state_packet())
            elif name == "maneuver.result":
                target = identifier(command.get("target_request_id"), "target_request_id")
                previous = self.results.get(target)
                # Absence never proves non-execution: the cache is bounded.
                result = self._packet(command, state=self.state_packet(), target_request_id=target,
                    delivery_status="known" if previous else "resync_required",
                    result=self._public_result(previous[1]) if previous else None)
                return result  # Queries must not recursively cache copied results.
            elif name == "maneuver.save":
                result = self._packet(command, saved=self.store.save(parse_plan(command.get("plan"))))
            elif name == "maneuver.list":
                result = self._packet(command, plans=self.store.list())
            elif name == "maneuver.load":
                result = self._packet(command, plan=self.store.load(str(command.get("plan_id", ""))).to_dict())
            else:
                result = self._flight_command(command, name, now)
            self._remember(command, result)
            return result
        except (ManeuverError, OSError, ValueError, KeyError, TypeError) as exc:
            return self._packet(command, ok=False, code=getattr(exc, "code", "invalid_request"), error=str(exc))

    def _flight_command(self, command: dict, name: str, now: float) -> dict:
        flight = self.get_flight()
        if flight is None:
            raise ManeuverError(self.unavailable, "Physical input units and an IAS15 dynamic backend are required")
        if name == "maneuver.cancel_preview":
            prediction_id = identifier(command.get("prediction_request_id"), "prediction_request_id")
            cancelled = False
            if self.pending and self.pending[1]["request_id"] == prediction_id:
                job, previous, _ = self.pending
                if command.get("body_id") != previous.get("body_id"):
                    raise ManeuverError("target_mismatch", "Prediction belongs to a different spacecraft")
                job.close()
                self.pending = None
                if self.delivery is not None and self.delivery[1]["request_id"] == prediction_id:
                    # The cancelled generation is closed; its unsent chunks are dropped.
                    self.delivery = None
                packet = self._packet(previous, ok=False, code="preview_superseded", error="Prediction cancelled after an edit",
                                      snapshot_id=job.request["snapshot_id"])
                self.outbox.append(packet)
                self._remember(previous, packet)
                cancelled = True
            for slot in ("waiting_preview", "waiting_reference"):
                waiting = getattr(self, slot)
                if waiting and waiting[2]["request_id"] == prediction_id:
                    _, request, previous, _ = waiting
                    if command.get("body_id") != previous.get("body_id"):
                        raise ManeuverError("target_mismatch", "Prediction belongs to a different spacecraft")
                    setattr(self, slot, None)
                    packet = self._packet(previous, ok=False, code="preview_superseded", error="Queued prediction cancelled after an edit",
                                          snapshot_id=request["snapshot_id"])
                    self.outbox.append(packet)
                    self._remember(previous, packet)
                    cancelled = True
            return self._packet(command, cancelled=cancelled)
        if name in {"maneuver.preview", "maneuver.reference"}:
            reference = name == "maneuver.reference"
            purpose = command.get("purpose", "confirm")
            if purpose not in {"interactive", "confirm"}:
                raise ManeuverError("invalid_request", "Preview purpose must be interactive or confirm")
            edit_revision = number(command.get("edit_revision", 0), "edit_revision", minimum=0)
            if edit_revision != int(edit_revision):
                raise ManeuverError("invalid_request", "Edit revision must be a non-negative integer")
            interactive = purpose == "interactive" and not reference
            raw = reference_plan(command) if reference else command.get("plan")
            plan = parse_plan(raw) if raw is not None else None
            if plan is None and not reference:
                raise ManeuverError("invalid_plan", "A preview requires a plan")
            if command.get("body_id") not in flight.crafts:
                raise ManeuverError("ineligible_target", "Only dynamic spacecraft accept reference queries")
            if plan and command.get("body_id") != plan.body_id:
                raise ManeuverError("target_mismatch", "Command and plan targets differ")
            effective = number(command.get("effective_time_s"), "effective_time_s", minimum=now)
            if effective + (plan.duration_s if plan else 0) > self.end_time:
                raise ManeuverError("time_coverage", "The complete plan exceeds the available simulation/rail interval")
            horizon = number(command.get("horizon_s", 3600), "horizon_s", minimum=0)
            samples = number(command.get("samples", 256), "samples", minimum=2)
            if samples > 8192 or samples != int(samples):
                raise ManeuverError("invalid_request", "Samples must be an integer between 2 and 8192")
            if plan:
                flight.validate(plan, now, epoch=effective)
                selected = command.get("selected_node_id", command.get("selected_segment_id"))
                if selected and not any(segment.id == selected for segment in plan.segments):
                    raise ManeuverError("invalid_node", "The selected preview node no longer exists")
            required = list(dict.fromkeys(filter(None, [command.get("body_id"), command.get("reference_body_id"), command.get("view_reference_body_id")])))
            if interactive and plan:
                required = list(dict.fromkeys([*required, *(segment.direction.reference_body_id
                    for segment in plan.segments if segment.direction.reference_body_id)]))
            for body_id in required:
                identifier(body_id, "required_body_id")
                flight.state(body_id, now)
            if reference and (not command.get("reference_body_id") or command.get("reference_body_id") == command.get("body_id")):
                raise ManeuverError("invalid_reference", "Select a reference body other than the spacecraft")
            snapshot = self.snapshot()
            if interactive:
                horizon, samples = min(300, horizon), min(64, samples)
            count = len(required) if reference or interactive else len(set(snapshot.get("render_indices", flight.body_indices)) | set(required))
            if samples * count > 262144:
                raise ManeuverError("preview_too_large", "Reduce samples; a preview supports at most 262144 body positions")
            snapshot = FrozenSnapshot.seal(snapshot, self.instance_id, self.context_revision)
            request = {**copy.deepcopy(command), "effective_time_s": effective,
                       "required_body_ids": required, "horizon_s": horizon, "samples": int(samples), "end_time_s": self.end_time,
                       "purpose": purpose, "edit_revision": int(edit_revision), "_queued_at": time.monotonic(),
                       "_progress_enabled": "purpose" in command,
                       "snapshot_id": snapshot.identity}
            if interactive:
                request["work_budget_ms"] = number(command.get("work_budget_ms", 150), "work_budget_ms", minimum=1)
            if not reference and plan:
                request["plan"] = plan.to_dict()
            if reference and (self.pending or self.delivery is not None):
                if self.waiting_reference:
                    _, _, previous, _ = self.waiting_reference
                    packet = self._packet(previous, ok=False, code="preview_superseded", error="A newer reference replaced this query")
                    self.outbox.append(packet)
                    self._remember(previous, packet)
                self.waiting_reference = (snapshot, request, copy.deepcopy(command), self.context_revision)
                return self._packet(command, queued=True, snapshot_id=request["snapshot_id"])
            if self.pending or self.delivery is not None:
                # Finish the active bounded job so continuous edits cannot
                # starve every visible result. Retain only the latest waiter.
                if self.waiting_preview:
                    _, _, previous, _ = self.waiting_preview
                    old_result = self._packet(previous, ok=False, code="preview_superseded", error="A newer preview replaced this queued request")
                    self.outbox.append(old_result)
                    self._remember(previous, old_result)
                self.waiting_preview = (snapshot, request, copy.deepcopy(command), self.context_revision)
            else:
                self._start_prediction(snapshot, request, copy.deepcopy(command), self.context_revision)
            return self._packet(command, queued=True, snapshot_id=request["snapshot_id"])
        if name in {"maneuver.commit", "maneuver.update"}:
            token = str(command.get("preview_token", ""))
            preview = self.previews.get(token)
            if self.snapshot_factory is not None:
                self.snapshot()  # A changed physical Rail context revokes tokens.
            if not preview or preview["context_revision"] != self.context_revision:
                raise ManeuverError("stale_preview", "Preview is missing or stale; preview again")
            plan = parse_plan(preview["command"]["plan"])
            if command.get("body_id") != plan.body_id:
                raise ManeuverError("target_mismatch", "Preview belongs to a different spacecraft")
            replacing = bool(preview["command"].get("replace_active"))
            if replacing != (name == "maneuver.update"):
                raise ManeuverError("invalid_request", "Preview operation and confirmation do not match")
            flight.schedule(plan, preview["command"]["effective_time_s"], replace=replacing)
            flight.advance(float(flight.sim.t))
            self.invalidate()
            return self._packet(command, plan_id=plan.id, revision=plan.revision, state=self.state_packet())
        if name == "maneuver.abort":
            body_id = str(command.get("body_id", ""))
            if body_id not in flight.crafts:
                raise ManeuverError("ineligible_target", "Spacecraft not found")
            flight.abort(body_id)
            flight.advance(float(flight.sim.t))
            self.invalidate()
            return self._packet(command, state=self.state_packet())
        raise ManeuverError("unsupported_command", f"Unsupported maneuver command {name}")

    def _start_prediction(self, snapshot: FrozenSnapshot, request: dict, command: dict, context: int) -> None:
        if self.worker is not None and not self.worker.closed and (
                self.worker.mailbox.error is not None or not self.worker.process.is_alive()):
            self.worker.close()
        if self.worker is None or self.worker.closed:
            self.worker = PredictionWorker(retain_blocks=True, activity=self.activity)
        job = self.worker.submit(snapshot, request)
        job.request = request
        job.wire_count = job.wire_sequence = 0
        self.pending = (job, command, context)

    def _deliver(self, packet: dict, completed: dict, job: PredictionJob, command: dict):
        """JSON at the edge: chunk-protocol clients receive only rows not yet on the wire."""
        key = "reference" if command["command"] == "maneuver.reference" else "preview"
        value = completed.get(key)
        if not value or "_trajectory" not in value or command.get("progress_protocol") != CHUNK_SCHEMA:
            if not completed.get("progress"):
                yield packet
            return
        ids, required, states = value["_trajectory"]
        offset = value.get("start_index", 0)
        left = job.wire_count-offset
        if left < 0:
            raise ValueError("Prediction delivery lost a chunk")
        times = value["times_s"]
        # Bound each JSON chunk well below a full prediction frame. The TCP
        # writer still accounts actual encoding and disconnects on overflow.
        step = max(1, 256*1024 // max(1, 8+len(ids)*48))
        base = {k: v for k, v in packet.items() if k not in {key, "preview_token"}}
        while left < len(times):
            right = min(len(times), left+step)
            chunk = trajectory_lists({**value, "times_s": times[left:right],
                "complete": False, "coverage_start_s": times[left], "coverage_end_s": times[right-1]},
                start=left, stop=right)
            chunk.pop("start_index", None)
            if "sample_kinds" in value:
                chunk["sample_kinds"] = value["sample_kinds"][left:right]
            outgoing = {**base, "progress": True, key: chunk, "trajectory": {
                "schema": CHUNK_SCHEMA, "job_id": command["request_id"], "generation": job.request["snapshot_id"],
                "sequence": job.wire_sequence, "kind": "chunk", "start_index": job.wire_count,
                "body_ids": ids, "required_ids": required, "coverage": [times[left], times[right-1]]}}
            job.wire_count += right-left
            job.wire_sequence += 1
            left = right
            yield outgoing
        if not completed.get("progress"):
            metadata = {k: v for k, v in value.items() if k not in {"_trajectory", "times_s", "start_index", "sample_kinds"}}
            yield {**packet, key: metadata, "trajectory": {
                "schema": CHUNK_SCHEMA, "job_id": command["request_id"], "generation": job.request["snapshot_id"],
                "sequence": job.wire_sequence, "kind": "final", "body_ids": ids, "required_ids": required,
                "total_points": len(times), "coverage": [times[0], times[-1]]}}

    def _abandon(self, command: dict, code: str, error: str) -> dict:
        """Close the active wire generation with one terminal failure."""
        self.delivery = None
        if self.pending and self.pending[1]["request_id"] == command["request_id"]:
            self.pending[0].close()
            self.pending = None
        packet = self._packet(command, ok=False, code=code, error=error)
        self._remember(command, packet)
        return packet

    def wait_paused(self):
        if self.delivery or self.outbox or (self.worker and self.worker.mailbox.messages):
            return
        self.activity.wait(.25)

    def poll(self) -> list[dict]:
        result, self.outbox = self.outbox, []
        if self.pending and self.delivery is None:
            job, command, context = self.pending
            completed = job.poll()
            if completed is not None:
                progress = bool(completed.get("progress"))
                if not progress:
                    self.pending = None
                if context != self.context_revision:
                    completed = {"ok": False, "code": "stale_preview", "error": "Scene or control context changed during preview"}
                    job.close()
                    self.pending = None
                    progress = False
                packet = self._packet(command, snapshot_id=job.request["snapshot_id"], **completed)
                if (completed["ok"] and not progress and command["command"] == "maneuver.preview"
                        and job.request["purpose"] == "confirm" and completed["preview"].get("complete")):
                    token = uuid.uuid4().hex
                    self.previews[token] = {"command": copy.deepcopy(command), "context_revision": context}
                    while len(self.previews) > 32:
                        self.previews.popitem(last=False)
                    packet.update(preview_token=token, effective_time_s=command["effective_time_s"],
                                  plan_id=command["plan"]["id"], revision=command["plan"]["revision"])
                if not progress:
                    self._remember(command, packet)
                if command.get("progress_protocol") == CHUNK_SCHEMA:
                    self.delivery = (self._deliver(packet, completed, job, command), command, context)
                elif not progress:
                    result.append(self._public_result(packet))
        if self.delivery is not None:
            chunks, command, context = self.delivery
            if context != self.context_revision:
                # A superseded scene must not keep flooding the stream.
                result.append(self._abandon(command, "stale_preview", "Scene or control context changed during preview"))
            else:
                # A finite publishing opportunity keeps large final suffixes
                # from flooding TCP before its writer has run. Controls are
                # polled by the streamer between these opportunities.
                for _ in range(4):
                    try:
                        result.append(next(chunks))
                    except StopIteration:
                        self.delivery = None
                        break
                    except (ValueError, KeyError, TypeError) as exc:
                        result.append(self._abandon(command, "prediction_delivery_incomplete", str(exc)))
                        break
        if not self.pending and self.delivery is None and (self.waiting_preview or self.waiting_reference):
            if self.waiting_preview:
                snapshot, request, command, context = self.waiting_preview
                self.waiting_preview = None
            else:
                assert self.waiting_reference is not None
                snapshot, request, command, context = self.waiting_reference
                self.waiting_reference = None
            if context == self.context_revision:
                try:
                    self._start_prediction(snapshot, request, command, context)
                except (OSError, ValueError, RuntimeError) as exc:
                    # Never raise into the authoritative loop; the request fails.
                    packet = self._packet(command, ok=False, code="prediction_failed", error=str(exc))
                    self._remember(command, packet)
                    result.append(packet)
            else:
                packet = self._packet(command, ok=False, code="stale_preview", error="Reference context changed")
                self._remember(command, packet)
                result.append(packet)
        flight = self.get_flight()
        if flight and flight.events:
            for event in flight.events:
                self.event_sequence += 1
                result.append({"type": "maneuver_event", "stream_instance_id": self.instance_id,
                               "event_sequence": self.event_sequence, **event})
            state = self.event_state_update() if self.event_state_update else self.state_packet()
            flight.events.clear()
            if state is not None:
                result.append(state)
        return result

    def close(self, *, wait: bool = False) -> None:
        self.event_state_update = None
        self.delivery = None
        self.waiting_reference = None
        self.waiting_preview = None
        if self.pending:
            self.pending[0].close()
            self.pending = None
        if self.worker is not None:
            self.worker.close(wait=wait)
        self.results.clear()
        self.result_sizes.clear()
        self.result_bytes = 0
        self.previews.clear()
