"""Earth–Moon scenario with live IAS15 flight and isolated maneuver previews."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.model import Units
from cde2.maneuvers.service import ManeuverService
from cde2.runtime.paths import runtime_paths
from cde2.streams.rebound import load_simulation

from .contacts import JoltContacts
from .ships import ShipCatalog


TICK = 0.125  # seconds of simulation time, independent of display/clock rate


class Encounter:
    def __init__(self, scene: Path | None = None, *, catalog: ShipCatalog | None = None):
        self.scene = scene or runtime_paths().examples_root / "inputs/earth_moon_encounter.json"
        self.catalog = catalog or ShipCatalog()
        self.jolt = JoltContacts()
        self.service = None
        try:
            self.reset()
        except BaseException:
            self.close()
            raise

    def reset(self):
        source = json.loads(self.scene.read_text(encoding="utf-8"))
        bindings = self.catalog.bind(source["bodies"])
        if self.service:
            self.service.close(wait=True)
        self.ship_types = bindings
        self.player, self.traffic = (source["encounter"][key] for key in ("player", "traffic"))
        self.bodies = {body["body_id"]: body for body in source["bodies"]}
        self.sim = load_simulation(self.scene, -1)
        self.flight = FlightDynamics(self.sim, Units.from_metadata(source),
                                     {key: index for index, key in enumerate(self.bodies)})
        if self.flight.native is None:
            raise RuntimeError("The encounter requires the native IAS15 flight core")
        for index, (key, body) in enumerate(self.bodies.items()):
            tags = body["tags"]
            if tags.get("dynamic"):
                self.flight.register(key, index, tags["maneuver_dry_mass_kg"], tags["maneuver_fuel_mass_kg"])
        self.service = ManeuverService(lambda: self.flight, end_time=1e12)
        self.events = []
        self.contact_count = 0
        self.outcome = "approach"
        self.paused, self.speed = True, 1
        self.serial = 0
        self.preview = None
        self.last_burn = None
        self._bind_roster()
        self.closest = self._distance()

    def _bind_roster(self):
        self._craft_ids = tuple(self.flight.crafts)
        indices = [self.flight.body_indices[key] for key in self._craft_ids]
        if indices and indices == list(range(indices[0], indices[0] + len(indices))):
            self._craft_rows = slice(indices[0], indices[-1] + 1)
        else:
            self._craft_rows = np.asarray(indices, dtype=np.intp)
        self._contact_frame = np.empty((len(indices), 7), dtype="<f8")
        self._contact_frame[:, 0] = [self.bodies[key]["radius"] for key in self._craft_ids]
        # A new catalog object names a new row layout, even if the body count is unchanged.
        self.body_catalog = [
            {"id": key, "name": body["display_name"], "radius": body["radius"],
             "primary": body["tags"].get("primary", "")}
            for key, body in self.bodies.items()
        ]
        self._xyz = np.empty((self.sim.N, 3), dtype=np.float64)
        self._next_xyz = np.empty_like(self._xyz)
        self.sim.serialize_particle_data(xyz=self._xyz)
        self._positions_cache = None
        self._body_snapshot = None

    @property
    def position_rows(self):
        """Borrow catalog-ordered FP64 XYZ until the next call to step or reset."""
        return self._xyz

    @property
    def positions(self):
        if self._positions_cache is None:
            self._positions_cache = dict(zip(self.bodies, map(tuple, self._xyz.tolist()), strict=True))
        return self._positions_cache

    def _distance(self):
        indices = self.flight.body_indices
        return math.dist(self._xyz[indices[self.player]], self._xyz[indices[self.traffic]])

    def _event(self, kind, time_s, **fields):
        sequence = self.events[-1]["sequence"] + 1 if self.events else 1
        self.events.append(dict(sequence=sequence, kind=kind, time_s=time_s, **fields))
        self.events = self.events[-16:]

    def _remove_spacecraft(self, ids):
        # The maneuver service may still hold a preview of the old roster.
        self.service.invalidate()
        self.preview = None
        for key in sorted(ids, key=self.flight.body_indices.__getitem__, reverse=True):
            self.sim.remove(index=self.flight.body_indices[key], keep_sorted=True)
            del self.flight.body_indices[key], self.bodies[key], self.flight.crafts[key]
            self.flight.executions.pop(key, None)
            self.flight.replacements.pop(key, None)
        for index, key in enumerate(self.bodies):
            self.flight.body_indices[key] = index
            if key in self.flight.crafts:
                self.flight.crafts[key].index = index
        self._bind_roster()
        # IAS15's saved acceleration coefficients use particle indices.
        self.sim.reset_integrator()
        self.flight.bind()

    def step(self):
        now = float(self.sim.t)
        self.flight.advance(now + TICK)
        self.sim.serialize_particle_data(xyz=self._next_xyz)
        self._xyz, self._next_xyz = self._next_xyz, self._xyz
        self._positions_cache = None
        self._body_snapshot = None
        self._contact_frame[:, 1:4] = self._next_xyz[self._craft_rows]
        self._contact_frame[:, 4:7] = self._xyz[self._craft_rows]
        for contact in self.jolt.between_frame(self._craft_ids, self._contact_frame, now, TICK):
            if not all(key in self.flight.crafts for key in contact.bodies):
                continue  # An earlier collision in this tick already removed a participant.
            self._event("contact", contact.time_s, bodies=list(contact.bodies))
            self._remove_spacecraft(contact.bodies)
            self.contact_count += 1
            if self.player in contact.bodies or self.traffic in contact.bodies:
                self.outcome = "contact"
        if self.player not in self.bodies or self.traffic not in self.bodies:
            return
        distance = self._distance()
        self.closest = min(self.closest, distance)
        if self.outcome == "approach" and distance > self.closest + 2:
            self.outcome = "clear"
            self._event("clear", float(self.sim.t))

    def _maneuver(self, name, **fields):
        self.serial += 1
        result = self.service.handle(dict(command="maneuver." + name, request_id=f"game-{self.serial}",
                                          body_id=self.player, stream_instance_id=self.service.instance_id,
                                          **fields), float(self.sim.t))
        if not result["ok"]:
            raise ValueError(result["error"])
        return result

    def plan(self, side):
        if self.player not in self.flight.crafts or self.traffic not in self.flight.crafts:
            raise ValueError("The encounter has ended")
        if side not in (-1, 1):
            raise ValueError("Select a normal direction")
        self.cancel()
        self.paused = True
        ship = self.catalog.types[self.ship_types[self.player]]
        delta = ship.impulse_m_s
        plan = {"schema": "cde2.maneuver-plan.v1", "id": f"trim-{self.serial + 1}", "revision": 1,
                "name": "Cross-track impulse", "body_id": self.player, "scene_frame": self.flight.units.frame,
                "segments": [{"id": "trim", "kind": "impulse", "start_s": 0, "duration_s": 0,
                              "delta_v_m_s": delta, "isp_s": ship.isp_s,
                              "direction": {"mode": "vector", "vector": [0, 0, side]}}]}
        result = self._maneuver("preview", plan=plan, effective_time_s=float(self.sim.t), horizon_s=40,
                                reference_body_id=self.traffic, samples=161, purpose="confirm")
        self.preview = dict(request_id=result["request_id"], side=side, delta=delta, status="pending")

    def poll(self) -> bool:
        changed = False
        for packet in self.service.poll():
            if not self.preview or packet.get("request_id") != self.preview["request_id"]:
                continue
            changed = True
            if "preview_token" not in packet:
                self.preview.update(status="failed", error=packet.get("error", "Incomplete preview"))
                continue
            tracks = packet["preview"]["tracks_m"]
            distances = [math.dist(a, b) for a, b in zip(tracks[self.player], tracks[self.traffic])]
            self.preview.update(status="ready", token=packet["preview_token"],
                                clearance=min(distances) - self.bodies[self.player]["radius"]
                                          - self.bodies[self.traffic]["radius"])
        return changed

    def confirm(self, token):
        if not self.preview or self.preview.get("status") != "ready" or token != self.preview["token"]:
            raise ValueError("A fresh completed preview is required")
        self._maneuver("commit", preview_token=token)
        self.last_burn = {"delta": self.preview["delta"], "side": self.preview["side"], "time_s": float(self.sim.t)}
        self._event("burn", float(self.sim.t), delta=self.preview["delta"])
        self.preview = None
        self.paused = False

    def cancel(self):
        if self.preview:
            self.service.invalidate()
            self.preview = None

    def hud_state(self):
        player = self.flight.crafts.get(self.player)
        remaining_dv = None
        if player:
            ship = self.catalog.types[self.ship_types[self.player]]
            remaining_dv = ship.remaining_delta_v(player.dry_mass_kg, player.fuel_mass_kg)
        distance = self._distance() if player and self.traffic in self.bodies else None
        return dict(session=self.service.instance_id, time_s=float(self.sim.t), paused=self.paused,
                    speed=self.speed, player=self.player, traffic=self.traffic,
                    fuel=player.fuel_mass_kg if player else None, fleet_count=len(self.flight.crafts),
                    remaining_delta_v_m_s=remaining_dv,
                    distance=distance,
                    closest=self.closest, outcome=self.outcome, contact_count=self.contact_count,
                    events=self.events, preview=self.preview, last_burn=self.last_burn)

    def state(self, *, share_bodies=False):
        """Materialize the legacy full snapshot for callers that request it."""
        if self._body_snapshot is None:
            self._body_snapshot = [
                {**meta, "position": tuple(row)}
                for meta, row in zip(self.body_catalog, self._xyz.tolist(), strict=True)
            ]
        bodies = self._body_snapshot if share_bodies else [body.copy() for body in self._body_snapshot]
        return {**self.hud_state(), "bodies": bodies}

    def close(self):
        if self.service:
            self.service.close(wait=True)
        self.jolt.close()
