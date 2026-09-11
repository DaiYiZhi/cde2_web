"""Correlated preview/commit protocol and authoritative execution status."""

from __future__ import annotations

import copy
import json
import math
import uuid
from collections import OrderedDict
from typing import Any, Callable

from cde2.runtime.paths import runtime_paths
from .dynamics import FlightDynamics
from .model import ManeuverError, identifier, number, parse_plan
from .preview import PredictionJob, reference_plan
from .storage import PlanStore


class ManeuverService:
    def __init__(self, flight: Callable[[], FlightDynamics | None], *, end_time: float,
                 snapshot: Callable[[], dict] | None = None, unavailable: str = "units_required") -> None:
        self.get_flight = flight
        self.snapshot_factory = snapshot
        self.end_time = end_time
        self.unavailable = unavailable
        self.instance_id = uuid.uuid4().hex
        self.context_revision = 0
        self.previews: OrderedDict[str, dict] = OrderedDict()
        self.results: OrderedDict[str, tuple[str, dict]] = OrderedDict()
        self.pending: tuple[PredictionJob, dict, int] | None = None
        self.waiting_reference: tuple[dict, dict, dict, int] | None = None
        self.store = PlanStore(runtime_paths().data_root)
        self.now = 0.0
        self.outbox: list[dict] = []

    def capabilities(self) -> dict:
        flight = self.get_flight()
        enabled = flight is not None and flight.sim.integrator == "ias15"
        return {"stream_instance_id": self.instance_id, "context_revision": self.context_revision,
                "maneuver_capabilities": {"schema": "cde2.maneuver-capabilities.v1", "enabled": enabled,
                                          "reason": "" if enabled else (self.unavailable if flight is None else "integrator_required"),
                                          "scene_frame": flight.units.frame if flight else "simulation_inertial",
                                          "meters_per_unit": flight.units.meters_per_unit if flight else None,
                                          "target_ids": list(flight.crafts) if flight else [],
                                          "reference_query": True,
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
                "context_revision": self.context_revision, "time_s": float(flight.sim.t) if flight else self.now, **values}

    def state_packet(self) -> dict:
        flight = self.get_flight()
        return {"type": "maneuver_state", "schema": "cde2.maneuver-state.v1", **self.capabilities(),
                "time_s": float(flight.sim.t) if flight else self.now, "crafts": flight.status() if flight else []}

    def snapshot(self) -> dict:
        flight = self.get_flight()
        if flight is None:
            raise ManeuverError(self.unavailable, "Set physical input units and an IAS15 dynamic backend to enable maneuvers")
        return self.snapshot_factory() if self.snapshot_factory else flight.snapshot()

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
                return copy.deepcopy(packet)
            if name != "maneuver.status" and command.get("stream_instance_id") != self.instance_id:
                raise ManeuverError("runtime_changed", "The runtime changed; reload its state and preview again")
            if name == "maneuver.status":
                result = self._packet(command, state=self.state_packet())
            elif name == "maneuver.save":
                result = self._packet(command, saved=self.store.save(parse_plan(command.get("plan"))))
            elif name == "maneuver.list":
                result = self._packet(command, plans=self.store.list())
            elif name == "maneuver.load":
                result = self._packet(command, plan=self.store.load(str(command.get("plan_id", ""))).to_dict())
            else:
                result = self._flight_command(command, name, now)
            self.results[str(request_id)] = (signature, copy.deepcopy(result))
            while len(self.results) > 4096:
                self.results.popitem(last=False)
            return result
        except (ManeuverError, OSError, ValueError, KeyError, TypeError) as exc:
            return self._packet(command, ok=False, code=getattr(exc, "code", "invalid_request"), error=str(exc))

    def _flight_command(self, command: dict, name: str, now: float) -> dict:
        flight = self.get_flight()
        if flight is None:
            raise ManeuverError(self.unavailable, "Physical input units and an IAS15 dynamic backend are required")
        if name in {"maneuver.preview", "maneuver.reference"}:
            reference = name == "maneuver.reference"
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
                flight.validate(plan, now)
            required = list(dict.fromkeys(filter(None, [command.get("body_id"), command.get("reference_body_id"), command.get("view_reference_body_id")])))
            for body_id in required:
                identifier(body_id, "required_body_id")
                flight.state(body_id, now)
            if reference and (not command.get("reference_body_id") or command.get("reference_body_id") == command.get("body_id")):
                raise ManeuverError("invalid_reference", "Select a reference body other than the spacecraft")
            snapshot = self.snapshot()
            count = len(required) if reference else len(set(snapshot.get("render_indices", flight.body_indices)) | set(required))
            if samples * count > 262144:
                raise ManeuverError("preview_too_large", "Reduce samples; a preview supports at most 262144 body positions")
            request = {**copy.deepcopy(command), "effective_time_s": effective,
                       "required_body_ids": required, "horizon_s": horizon, "samples": int(samples), "end_time_s": self.end_time}
            if not reference and plan:
                request["plan"] = plan.to_dict()
            if reference and self.pending:
                if self.waiting_reference:
                    _, _, previous, _ = self.waiting_reference
                    packet = self._packet(previous, ok=False, code="preview_superseded", error="A newer reference replaced this query")
                    self.outbox.append(packet)
                    self.results[previous["request_id"]] = (json.dumps(previous, sort_keys=True, allow_nan=False), packet)
                self.waiting_reference = (snapshot, request, copy.deepcopy(command), self.context_revision)
                return self._packet(command, queued=True)
            if self.pending:
                previous_job, previous, _ = self.pending
                previous_job.close()
                old_result = self._packet(previous, ok=False, code="preview_superseded", error="A newer preview replaced this request")
                self.outbox.append(old_result)
                self.results[previous["request_id"]] = (json.dumps(previous, sort_keys=True, allow_nan=False), old_result)
            self.pending = (PredictionJob(snapshot, request), copy.deepcopy(command), self.context_revision)
            return self._packet(command, queued=True)
        if name in {"maneuver.commit", "maneuver.update"}:
            token = str(command.get("preview_token", ""))
            preview = self.previews.get(token)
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

    def poll(self) -> list[dict]:
        result, self.outbox = self.outbox, []
        if self.pending:
            job, command, context = self.pending
            completed = job.poll()
            if completed is not None:
                self.pending = None
                if context != self.context_revision:
                    completed = {"ok": False, "code": "stale_preview", "error": "Scene or control context changed during preview"}
                packet = self._packet(command, **completed)
                if completed["ok"] and command["command"] == "maneuver.preview":
                    token = uuid.uuid4().hex
                    self.previews[token] = {"command": copy.deepcopy(command), "context_revision": context}
                    while len(self.previews) > 32:
                        self.previews.popitem(last=False)
                    packet.update(preview_token=token, effective_time_s=command["effective_time_s"],
                                  plan_id=command["plan"]["id"], revision=command["plan"]["revision"])
                self.results[command["request_id"]] = (json.dumps(command, sort_keys=True, allow_nan=False), copy.deepcopy(packet))
                result.append(packet)
        if not self.pending and self.waiting_reference:
            snapshot, request, command, context = self.waiting_reference
            self.waiting_reference = None
            if context == self.context_revision:
                self.pending = (PredictionJob(snapshot, request), command, context)
            else:
                packet = self._packet(command, ok=False, code="stale_preview", error="Reference context changed")
                self.results[command["request_id"]] = (json.dumps(command, sort_keys=True, allow_nan=False), packet)
                result.append(packet)
        flight = self.get_flight()
        if flight and flight.events:
            for event in flight.events:
                result.append({"type": "maneuver_event", "stream_instance_id": self.instance_id, **event})
            flight.events.clear()
            result.append(self.state_packet())
        return result

    def close(self) -> None:
        self.waiting_reference = None
        if self.pending:
            self.pending[0].close()
            self.pending = None
