"""One sim_core owner, its entity-scoped command receipts, and ordered event replay."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from collections import OrderedDict
from dataclasses import dataclass
from uuid import uuid4

import numpy as np

from cde2.maneuvers.model import identifier, number, orbital_basis, parse_plan, vec
from cde2.maneuvers.storage import PlanStore
from cde2.runtime.future_wire import encode_future_trails_hermite_arrays, packet_from_prediction
from cde2.runtime.paths import runtime_paths
from .maneuver_compiler import compile_plan


def body_id(eid):
    return f"ent_{eid:016x}"


def _integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")
    return value


@dataclass(frozen=True)
class FutureSettings:
    horizon: float
    samples: int
    every: float
    selected: list[str]
    mode: str
    turns: float
    minimum: float
    angle_deg: float | None


class SimCoreSession:
    def __init__(self, bridge, timing):
        self.bridge = bridge
        self.world = bridge.world
        self.timing = timing
        self.refs = {name: i for i, (name, _) in enumerate(bridge.gravity_sources)}
        self.store = PlanStore(runtime_paths().data_root)
        self.previews = {}
        self.plans = {}
        self.replacements = {}
        self.observed = OrderedDict()
        self.last_crafts = []
        self.next_status = 0.
        self.tick = self.sequence = self.step_wall_ns = 0
        # SQLite's private temporary database is removed on close. A disconnected
        # observer can catch up without pinning its backlog in the physics heap.
        self.journal = sqlite3.connect("")
        self.journal.executescript("""
            CREATE TABLE events (sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE receipts (id TEXT PRIMARY KEY, signature BLOB NOT NULL, result TEXT NOT NULL);
        """)
        self.catalog = None
        self.dirty_display = True
        self.future_settings = None
        self.clear_future = False
        self.next_future = 0.

    def close(self):
        self.journal.close()

    def snapshot(self, *, baseline=False):
        catalog, frame = self.bridge.snapshot(tick=self.tick, event_sequence=self.sequence,
                                              step_wall_ns=self.step_wall_ns)
        if catalog is not None:
            ids = [b["body_id"] for b in catalog["bodies"] if b["tags"].get("dynamic")]
            self.catalog = {**catalog, "context_revision": 0, "maneuver_capabilities": {
                "schema": "cde2.maneuver-capabilities.v1", "enabled": True, "reason": "",
                "scene_frame": "simulation_inertial", "meters_per_unit": 1,
                "target_ids": ids, "reference_query": True}}
        self.dirty_display = False
        packets = []
        if baseline or catalog is not None:
            packets.append({**self.catalog, "event_sequence": self.sequence})
        packets.append(frame)
        if baseline:
            packets.append(self.timing.snapshot().packet())
        return packets

    def step(self, dt):
        self.step_wall_ns = self.world.step(dt).step_wall_ns
        self.tick += 1
        rows = []
        names = {3: "fuel_depleted", 4: "impulse", 5: "plan_completed", 6: "contact"}
        for ev in self.world.get_events():
            if ev.kind in names:
                other = self.bridge.gravity_sources[ev.aux_id][0] if ev.kind == 6 else None
                rows.append((ev.time_s, ev.entity_a, 0, names[ev.kind], other))
            if ev.kind in (3, 5):
                state = self.replacements.get(ev.entity_a)
                if not state or ev.time_s < state["start_time_s"]:
                    state = self.plans.get(ev.entity_a)
                if state:
                    state["status"] = "failed" if ev.kind == 3 else "completed"
        for eid, replacement in list(self.replacements.items()):
            if self.world.time_s >= replacement["start_time_s"]:
                self.plans[eid] = self.replacements.pop(eid)
        for hit in self.world.query_proximity():
            if hit.planet_index < 0:
                rows.append((hit.t_contact_s, hit.entity_a, hit.entity_b, "contact", body_id(hit.entity_b)))
        if rows:
            first = self.sequence
            for t, eid, _, kind, other in sorted(rows):
                self.sequence += 1
                event = {"t": t, "event": kind, "body_id": body_id(eid), "other_body_id": other}
                self.journal.execute("INSERT INTO events VALUES (?,?)", (self.sequence, json.dumps(event)))
            return self.events_after(first)
        return None

    def events_after(self, after):
        after = _integer(after, "after_sequence", 0, self.sequence)
        rows = self.journal.execute("SELECT payload FROM events WHERE sequence > ? ORDER BY sequence LIMIT 64", (after,))
        return {"type": "sim_core_events", "stream_instance_id": self.bridge.instance_id, "first_sequence": after + 1,
                "event_sequence": self.sequence, "events": [json.loads(row[0]) for row in rows]}

    def future_frame(self):
        if self.catalog is None or self.world.time_s < self.next_future:
            return None
        if self.future_settings is None:
            if not self.clear_future:
                return None
            self.clear_future = False
            start = self.world.time_s
            return encode_future_trails_hermite_arrays(schema=self.catalog["schema"], source="sim_core",
                time_value=start, t0=start, horizon=0., dt=0., trail_arrays=())
        settings = self.future_settings
        horizon, samples = settings.horizon, settings.samples
        start = self.world.time_s
        self.next_future = start + settings.every
        current = {b["body_id"]: b["source_index"] for b in self.catalog["bodies"]}
        ids = [bid for bid in settings.selected if bid in current]
        dynamic = [bid for bid in ids if bid not in self.refs]
        entities = [int(bid[4:], 16) for bid in dynamic]
        if settings.mode != "uniform":
            predictions = self.world.predict_adaptive_batch(entities, min_horizon_s=settings.minimum,
                max_horizon_s=horizon, max_turns=settings.turns if settings.mode == "adaptive_turns" else 0,
                max_angle_rad=math.radians(settings.angle_deg) if settings.angle_deg is not None else 0.,
                rel_chord_tol=1e-5, sampling_mode=1, max_points=samples)
            tracks = {bid: (p.times_s, p.states, "native") for bid, p in zip(dynamic, predictions) if not p.status}
            # Preserve the existing display grid for controllers outside the orbital display path.
            legacy = [(bid, eid) for bid, eid, p in zip(dynamic, entities, predictions) if p.status == 8]
            if legacy:
                grid = np.linspace(start, start + horizon, samples)
                predictions = self.world.predict_batch([eid for _, eid in legacy], grid)
                tracks.update({bid: (grid, p.states, "uniform") for (bid, _), p in zip(legacy, predictions)
                               if not p.status})
            end = max((times[-1] for times, _, _ in tracks.values()), default=start + horizon)
            for bid in ids:
                if bid in self.refs:
                    times, states = self.world.sample_gravity_body_adaptive(self.refs[bid], start, end,
                                                                           sampling_mode=1, max_points=samples)
                    tracks[bid] = times, states, "native"

            def arrays():
                for bid, (times, states, kind) in tracks.items():
                    values = np.empty((len(times), 7), dtype="<f8")
                    values[:, 0] = times
                    np.multiply(states, self.bridge.position_scale, out=values[:, 1:])
                    yield {"idx": current[bid], "id": bid, "kind": kind, "values": values}

            return encode_future_trails_hermite_arrays(schema=self.catalog["schema"], source="sim_core", time_value=start,
                t0=start, horizon=end-start, dt=0., trail_arrays=arrays(),
                metadata={"sampling_kind": "sim-core-adaptive-hermite-v2", "future_mode": settings.mode})

        times = np.linspace(start, start + horizon, samples)
        tracks = {}
        predictions = self.world.predict_batch(entities, times)
        for bid, p in zip(dynamic, predictions):
            if not p.status:
                tracks[bid] = p.states
        for bid in ids:
            if bid in self.refs:
                tracks[bid] = self.world.sample_gravity_body(self.refs[bid], times)
        rows = np.stack(list(tracks.values()), axis=1) if tracks else np.empty((samples, 0, 6))
        return packet_from_prediction({"times_s": times, "_trajectory": (list(tracks), [], rows)},
                                      {bid: current[bid] for bid in tracks}, self.bridge.position_scale, binary=True)

    def _entity(self, value):
        if not isinstance(value, str) or len(value) != 20 or not value.startswith("ent_"):
            raise ValueError("Expected a generation-qualified entity ID")
        eid = int(value[4:], 16)
        soa = self.world.view_soa()
        slots = np.flatnonzero(soa["entity_ids"] == eid)
        if value != body_id(eid) or not len(slots):
            raise ValueError("Unknown entity")
        return eid, int(slots[0]), soa

    def _craft(self, eid, slot, soa):
        state = self.plans.get(eid, {})
        status = state.get("status", "idle")
        if status == "scheduled" and self.world.time_s > state["start_time_s"]:
            status = "running"
        dry, fuel = float(soa["dry_mass_kg"][slot]), float(soa["fuel_mass_kg"][slot])
        thrust = (dry + fuel) * math.hypot(*(float(soa[k][slot]) for k in ("tx", "ty", "tz")))
        return {"body_id": body_id(eid), "entity_revision": int(soa["revisions"][slot]),
                "dry_mass_kg": dry, "fuel_mass_kg": fuel,
                "status": status, "plan": state.get("plan"), "start_time_s": state.get("start_time_s"),
                "segment_id": None, "pending_revision": self.replacements[eid]["plan"]["revision"]
                if eid in self.replacements else None, "thrust_n": thrust, "error": ""}

    def _state(self, target):
        if target:
            eid, slot, soa = self._entity(target)
            self.observed[eid] = slot
            self.observed.move_to_end(eid)
            if len(self.observed) > 32:
                self.observed.popitem(last=False)
        else:
            soa = self.world.view_soa()
        eids = soa["entity_ids"]
        crafts = []
        for eid, slot in list(self.observed.items()):
            if slot >= len(eids) or int(eids[slot]) != eid:
                found = np.flatnonzero(eids == eid)
                if not len(found):
                    del self.observed[eid]
                    continue
                slot = int(found[0])
                self.observed[eid] = slot
            crafts.append(self._craft(eid, slot, soa))
        return {"type": "maneuver_state", "stream_instance_id": self.bridge.instance_id, "context_revision": 0,
                "time_s": self.world.time_s, "crafts": crafts}

    def changed_status(self):
        now = time.monotonic()
        if not self.observed or now < self.next_status:
            return None
        self.next_status = now + .25
        state = self._state(None)
        if self.last_crafts != state["crafts"]:
            self.last_crafts = state["crafts"]
            return state
        return None

    def handle(self, cmd):
        name = cmd.get("command")
        name = name if isinstance(name, str) else ""
        key = cmd.get("command_id", cmd.get("request_id"))
        target = cmd.get("entity_id") or cmd.get("body_id")
        result = {"type": "maneuver_result" if name.startswith("maneuver.") else "sim_core_ack",
                  "command_id": key, "request_id": cmd.get("request_id", key), "command": name,
                  "entity_id": target, "body_id": target, "revision": None, "ok": False,
                  "stream_instance_id": self.bridge.instance_id, "context_revision": 0, "time_s": self.world.time_s,
                  "tick": self.tick}
        remember = False
        try:
            if cmd.get("type") != "command" or not name:
                raise ValueError("Invalid command")
            if name in ("runtime_timing", "future_settings") and key is None:
                key = result["command_id"] = uuid4().hex  # Legacy Operator timing client.
            identifier(key, "command_id")
            instance = cmd.get("stream_instance_id")
            if instance != self.bridge.instance_id and (instance or name not in ("runtime_timing", "maneuver.status", "future_settings")):
                raise ValueError("Stream instance changed")
            signature = hashlib.sha256(json.dumps(cmd, allow_nan=False, sort_keys=True).encode()).digest()
            previous = self.journal.execute("SELECT signature,result FROM receipts WHERE id=?", (key,)).fetchone()
            if previous:
                if previous[0] != signature:
                    raise ValueError("command_id already used with different content")
                return json.loads(previous[1])
            remember = name not in ("sim_core.events", "maneuver.status", "maneuver.result", "sim_core.predict",
                                    "maneuver.list", "maneuver.load", "maneuver.reference")
            data = self._command(name, target, cmd)
            result.update(ok=True)
            result.update(data)
        except (ValueError, RuntimeError, KeyError, TypeError, OverflowError, RecursionError, OSError) as exc:
            result["error"] = str(exc)
            if name == "runtime_timing":
                result.update(self.timing.snapshot().packet(ok=False, error=str(exc)))
            for field in ("entity_id", "body_id", "command_id", "request_id"):
                if not isinstance(result[field], str):
                    result[field] = None
        if remember:
            wire_result = json.dumps(result, separators=(",", ":"), allow_nan=False)
            self.journal.execute("INSERT INTO receipts VALUES (?,?,?)", (key, signature, wire_result))
            return json.loads(wire_result)
        return result

    def _command(self, name, target, cmd):
        if name == "runtime_timing":
            if "expected_revision" in cmd and cmd["expected_revision"] != self.timing.snapshot().version:
                raise ValueError("Stale timing revision")
            if "output_fps" in cmd:
                fps = number(cmd["output_fps"], "output_fps", minimum=0.001)
                if fps > 240:
                    raise ValueError("output_fps exceeds 240")
            if "time_scale" in cmd:
                number(cmd["time_scale"], "time_scale", minimum=0)
            if "paused" in cmd and type(cmd["paused"]) is not bool:
                raise ValueError("paused must be a boolean")
            packet = self.timing.apply_command(cmd)
            self.dirty_display = True
            return {**packet, "revision": self.timing.snapshot().version}
        if name == "sim_core.events":
            return self.events_after(cmd.get("after_sequence"))
        if name == "future_settings":
            horizon = number(cmd.get("future_horizon", 0), "future_horizon", minimum=0)
            samples = _integer(cmd.get("future_samples", 256), "future_samples", 2, 100000)
            every = number(cmd.get("future_every", 60), "future_every", minimum=0)
            ids = cmd.get("future_priority_body_ids", [])
            if not isinstance(ids, list) or not all(isinstance(bid, str) for bid in ids):
                raise ValueError("Expected display body IDs")
            selected = list(dict.fromkeys(ids))
            reference = cmd.get("reference_body_id")
            if isinstance(reference, str) and reference in self.refs:
                selected = [bid for bid in selected if bid != reference][:32] + [reference]
            else:
                selected = selected[:32]
            mode = cmd.get("future_mode", "adaptive_turns")
            if mode not in ("adaptive_turns", "adaptive_horizon", "uniform"):
                raise ValueError("Unknown future_mode")
            turns = number(cmd.get("future_turns", 1.25), "future_turns", minimum=0)
            minimum = number(cmd.get("future_min_horizon", 0), "future_min_horizon", minimum=0)
            horizon = min(horizon, 604800)
            if turns > 20 or minimum > horizon:
                raise ValueError("Future turns or minimum horizon exceeds its limit")
            angle = None
            if "future_max_angle_deg" in cmd:
                angle = number(cmd["future_max_angle_deg"], "future_max_angle_deg", minimum=.5)
                if angle > 45:
                    raise ValueError("future_max_angle_deg exceeds 45 degrees")
            budget = _integer(cmd.get("future_max_points", 16384), "future_max_points", 0, 1000000)
            # Unioning a craft's knots with an independently moving reference
            # must leave room within the Viewer's 4096 vertices per trail.
            samples = min(samples, 1024 if mode == "uniform" else 2048,
                          min(budget, 16384) // max(1, len(selected)))
            enabled = horizon and selected and samples >= 2
            self.clear_future = not enabled and (self.clear_future or self.future_settings is not None)
            self.future_settings = FutureSettings(horizon, samples, max(every, 1), selected,
                mode, turns, minimum, angle) if enabled else None
            self.next_future = 0.
            return {}
        if name == "sim_core.focus":
            entity = self._entity(target) if target and target not in self.refs else None
            eid = entity[0] if entity else None
            center = vec(cmd["center_m"], "center_m") if cmd.get("center_m") is not None else None
            radius = number(cmd.get("radius_m", 0), "radius_m", minimum=0)
            self.bridge.focus, self.bridge.interest_center, self.bridge.interest_radius = eid, center, radius
            self.bridge.follow_focus = cmd.get("follow_focus") is True
            self.dirty_display = True
            return {"revision": int(entity[2]["revisions"][entity[1]]) if entity else None}
        if name == "maneuver.status":
            return {"state": self._state(target)}
        if name == "maneuver.result":
            original = identifier(cmd.get("target_request_id"), "target_request_id")
            row = self.journal.execute("SELECT result FROM receipts WHERE id=?", (original,)).fetchone()
            return {"delivery_status": "known" if row else "resync_required", "target_request_id": original,
                    "state": self._state(target), "result": json.loads(row[0]) if row else None}
        if name == "maneuver.save":
            return {"saved": self.store.save(parse_plan(cmd.get("plan")))}
        if name == "maneuver.load":
            return {"plan": self.store.load(cmd.get("plan_id")).to_dict()}
        if name == "maneuver.list":
            return {"plans": self.store.list()}
        if name == "sim_core.predict":
            ids = cmd.get("entity_ids")
            if not isinstance(ids, list) or not 1 <= len(ids) <= 32:
                raise ValueError("Batch prediction requires 1–32 entities")
            times = self._times(cmd, self.world.time_s)
            if len(times) * len(ids) > 4096:
                raise ValueError("Prediction exceeds 4096 rows")
            predictions = self.world.predict_batch([self._entity(value)[0] for value in ids], times)
            return {"times_s": times.tolist(), "predictions": [
                {"entity_id": body_id(p.entity_id), "status": p.status, "states": p.states.tolist()}
                for p in predictions]}
        eid, slot, soa = self._entity(target)
        revision = int(soa["revisions"][slot])
        if name == "maneuver.cancel_preview":
            previous = self.previews.get(eid)
            if previous and previous["id"] == cmd.get("prediction_request_id"):
                del self.previews[eid]
            return {"revision": revision}
        if name in ("maneuver.reference", "maneuver.preview"):
            return self._preview(eid, slot, soa, cmd, reference=name == "maneuver.reference")
        if name in ("maneuver.commit", "maneuver.update"):
            preview = self.previews.get(eid)
            if (not preview or preview["token"] != cmd.get("preview_token")
                    or preview["replace"] != (name == "maneuver.update")):
                raise ValueError("Fresh confirmation preview required for this entity")
            expected = cmd.get("expected_revision", preview["revision"])
        else:
            expected = cmd.get("expected_revision")
        if _integer(expected, "expected_revision", 0, 0xffffffff) != revision:
            raise ValueError(f"Stale entity revision (current {revision})")
        if name in ("maneuver.commit", "maneuver.update"):
            self.world.commit_plan(preview["native"])
            schedules = self.replacements if name == "maneuver.update" else self.plans
            schedules[eid] = {"plan": preview["plan"], "start_time_s": preview["native"].effective_time_s,
                              "status": "scheduled"}
        elif name in ("sim_core.coast", "maneuver.abort"):
            self.world.set_coast(eid)
        elif name == "sim_core.thrust":
            duration = number(cmd.get("duration_s"), "duration_s", minimum=0)
            throttle = number(cmd.get("throttle"), "throttle", minimum=0)
            direction = vec(cmd.get("direction"))
            if not duration or not math.hypot(*direction) or throttle > 1:
                raise ValueError("Thrust requires duration, direction and throttle in [0,1]")
            self.world.set_external_thrust(eid, direction, throttle, self.world.time_s + duration)
        elif name == "sim_core.match_velocity":
            other = self._entity(cmd.get("target_entity_id"))[0]
            if other == eid:
                raise ValueError("Choose another spacecraft as velocity reference")
            self.world.set_closed_loop_guidance(eid, other, guidance_law=4)
        else:
            raise ValueError(f"Unsupported sim_core command {name}")
        self.world.apply_pending_commands()
        self.next_future = 0.
        self.previews.pop(eid, None)
        if name not in ("maneuver.commit", "maneuver.update") and eid in self.plans:
            self.plans[eid]["status"] = "aborted"
            self.replacements.pop(eid, None)
        return {"revision": int(soa["revisions"][slot]), "state": self._state(target)}

    def _times(self, cmd, end_min, extra=()):
        start = self.world.time_s
        horizon = number(cmd.get("horizon_s", 3600), "horizon_s", minimum=0)
        end = max(start + horizon, end_min)
        if end - start > 7 * 86400:
            raise ValueError("Prediction horizon exceeds seven days")
        count = _integer(cmd.get("samples", 256), "samples", 2, 1024)
        return np.unique(np.concatenate((np.linspace(start, end, count), extra)))

    def _preview(self, eid, slot, soa, cmd, reference):
        bid = body_id(eid)
        epoch = number(cmd.get("effective_time_s", self.world.time_s), "effective_time_s", minimum=self.world.time_s)
        document = cmd.get("plan")
        plan = parse_plan(document) if document is not None else None
        if (plan and (plan.body_id != bid or plan.scene_frame != "simulation_inertial")) or (not reference and not plan):
            raise ValueError("Plan must belong to the selected spacecraft and scene")
        if not reference and self._craft(eid, slot, soa)["status"] in ("running", "scheduled") and not cmd.get("replace_active"):
            raise ValueError("Preview an update to replace the active plan")
        before = cmd.get("before_segment_id")
        if reference and before and plan:
            indices = [i for i, seg in enumerate(plan.segments) if seg.id == before]
            if not indices:
                raise ValueError("Unknown reference node")
            segments = document["segments"][:indices[0]]
            plan = parse_plan({**document, "segments": segments}) if segments else None
        starts = [epoch + seg.start_s for seg in plan.segments] if plan else []
        times = self._times(cmd, epoch + (plan.duration_s if plan else 0), starts)
        # Node directions use the incoming velocity. The public trajectory at
        # the impulse time contains the outgoing velocity.
        now = self.world.time_s
        incoming = {t: np.nextafter(t, -np.inf) for seg, t in zip(plan.segments if plan else (), starts)
                    if not reference and seg.kind == "impulse" and t > now}
        sample_times = np.union1d(times, list(incoming.values()))
        purpose = cmd.get("purpose", "confirm")
        if purpose not in ("interactive", "confirm"):
            raise ValueError("Unknown preview purpose")
        confirmable = not reference and purpose == "confirm"
        if plan:
            native = self.world.preview_plan(eid, compile_plan(plan, self.refs), sample_times, effective_time_s=epoch,
                                             confirmable=confirmable)
            indices = np.searchsorted(sample_times, times)
            states, fuel = native.states[indices], native.fuel_kg[indices]
        else:
            predicted, = self.world.predict_batch([eid], times)
            if predicted.status:
                raise ValueError(f"Reference prediction failed ({predicted.status})")
            states, fuel = predicted.states, predicted.fuel_kg
        tracks = {bid: states}
        ref_ids = {cmd.get("reference_body_id"), cmd.get("view_reference_body_id")}
        if plan:
            ref_ids.update(s.direction.reference_body_id for s in plan.segments)
        if len(times) * (1 + len(ref_ids - {None, "", bid})) > 8192:
            raise ValueError("Preview exceeds the reference track budget")
        for ref in filter(None, ref_ids):
            if ref in self.refs:
                tracks[ref] = self.world.sample_gravity_body(self.refs[ref], times)
            elif ref != bid:
                prediction, = self.world.predict_batch([self._entity(ref)[0]], times)
                if prediction.status:
                    raise ValueError("Reference body prediction failed")
                tracks[ref] = prediction.states
        craft = self._craft(eid, slot, soa)
        craft["fuel_mass_kg"] = float(fuel[-1])
        value = {"time_s": float(times[-1]), "times_s": times.tolist(), "complete": True,
                 "tracks_m": {k: a[:, :3].tolist() for k, a in tracks.items()},
                 "velocities_m_s": {k: a[:, 3:].tolist() for k, a in tracks.items()},
                 "final_states": {k: a[-1].reshape(2, 3).tolist() for k, a in tracks.items()},
                 "crafts": [craft], "reference_body_id": cmd.get("reference_body_id", ""),
                 "view_reference_body_id": cmd.get("view_reference_body_id", ""), "before_segment_id": before,
                 "nodes": []}
        revision = int(soa["revisions"][slot])
        if reference:
            return {"reference": value, "revision": revision}
        for segment, t in zip(plan.segments, starts):
            i = int(np.searchsorted(times, t))
            pos, vel = states[i].reshape(2, 3)
            if segment.kind == "impulse":
                left = (native.states[np.searchsorted(sample_times, incoming[t])] if t > now
                        else self.world.pack_kinematics(np.asarray([slot]))[0])
                vel = left[3:]
            ref = segment.direction.reference_body_id
            pair = tracks[ref][i].reshape(2, 3) if ref else None
            basis = orbital_basis(pos-pair[0], vel-pair[1], "RTN") if pair is not None else None
            value["nodes"].append({"node_id": segment.id, "segment_id": segment.id, "plan_id": plan.id,
                "revision": plan.revision, "body_id": bid, "time_s": t, "kind": segment.kind,
                "position_m": pos.tolist(), "velocity_m_s": vel.tolist(), "basis_rtn": basis,
                "direction_inertial": segment.direction.at(0, pos, vel, pair), "reference_body_id": ref,
                "reference_states": {k: {"position_m": a[i, :3].tolist(), "velocity_m_s": a[i, 3:].tolist()}
                                     for k, a in tracks.items() if k != bid},
                "delta_v_m_s": segment.delta_v_m_s, "duration_s": segment.duration_s,
                "editable": {"time": True, "delta_v": segment.kind == "impulse", "direction": True}})
        token = None
        if confirmable:
            token = uuid4().hex
            self.previews[eid] = {"native": native.confirmation(), "revision": revision, "token": token, "plan": plan.to_dict(),
                                  "id": cmd.get("command_id", cmd.get("request_id")), "replace": bool(cmd.get("replace_active"))}
        return {"preview": value, "preview_token": token, "revision": revision, "purpose": purpose,
                "edit_revision": cmd.get("edit_revision", 0)}
