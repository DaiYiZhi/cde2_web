"""Thin Web Dashboard compatibility bridge over C++ `SimCoreWorld`.

Keeps existing Web Dashboard (`CDE2KIN1` binary kinematics + `create_bodies`)
working seamlessly while allowing the C++ engine to run 10,000+ targets at full
speed by capping/filtering the browser display roster independently of physics.
"""

from __future__ import annotations

from typing import Any, Sequence
from uuid import uuid4

import numpy as np

from cde2.runtime import state_frame
from .bindings import GravitySourceDesc, SimCoreWorld


class WebDisplayBridge:
    """Maps a bounded display subset of `SimCoreWorld` into Web `create_bodies` + `CDE2KIN1`."""

    def __init__(
        self,
        world: SimCoreWorld,
        *,
        gravity_sources: Sequence[tuple[str, GravitySourceDesc]] = (),
        position_scale: float = 1.0,
        max_display_entities: int = 512,
        gravity_constant_si: float = 6.6743e-11,
    ) -> None:
        self.world = world
        self.gravity_sources = list(gravity_sources)
        self.position_scale = float(position_scale)
        self.max_display_entities = max(1, int(max_display_entities))
        self.gravity_constant_si = float(gravity_constant_si)
        self.instance_id = uuid4().hex
        self.metadata_revision = 0
        self.frame_sequence = 0
        self._display_entity_ids: np.ndarray = np.empty(0, dtype=np.uint64)
        self.focus: int | None = None
        self.flagship: int | None = None
        self.interest_center: tuple[float, float, float] | None = None
        self.interest_radius = 0.0
        self.follow_focus = False
        self._ids = np.empty(0, dtype=np.uint64)
        self._factions = np.empty(0, dtype=np.uint32)
        self._order = self._representatives = np.empty(0, dtype=np.intp)
        self._catalog: dict | None = None

    def _select_dense_indices(self, soa) -> tuple[np.ndarray, np.ndarray]:
        eids = soa["entity_ids"]
        limit = self.max_display_entities
        if not np.array_equal(self._ids, eids) or not np.array_equal(self._factions, soa["faction_ids"]):
            self._ids = eids.copy()
            self._factions = soa["faction_ids"].copy()
            self._order = np.argsort(eids)
            _, first = np.unique(self._factions[self._order], return_index=True)
            self._representatives = self._order[first]
        priority = [eid for eid in (self.focus, self.flagship) if eid is not None]
        if self.interest_center is not None and self.world.spatial_ready:
            center = self.interest_center
            if self.follow_focus and self.focus is not None:
                found = np.flatnonzero(eids == self.focus)
                if len(found):
                    center = tuple(float(soa[k][found[0]]) + d for k, d in zip(("x", "y", "z"), center))
            priority.extend(self.world.query_radius(center, self.interest_radius, limit=limit))
        if priority and len(eids):
            wanted = np.asarray(priority, dtype=np.uint64)
            slots = self._order[np.minimum(np.searchsorted(eids, wanted, sorter=self._order), len(eids)-1)]
            slots = slots[eids[slots] == wanted]
        else:
            slots = np.empty(0, dtype=np.intp)
        candidates = np.concatenate((slots, self._representatives[:limit], self._order[:limit]))
        _, first = np.unique(candidates, return_index=True)
        selected = candidates[np.sort(first)[:limit]]
        dense = selected[np.argsort(eids[selected])]
        return dense, eids[dense]

    def build_create_bodies(self) -> dict[str, Any]:
        """Emit a Web-compatible `create_bodies` baseline packet for the selected display roster."""
        soa = self.world.view_soa()
        dense, eids = self._select_dense_indices(soa)
        return self._catalog_for(soa, dense, eids)

    def _catalog_for(self, soa, dense, eids) -> dict:
        if self._catalog is not None and np.array_equal(eids, self._display_entity_ids):
            return self._catalog
        self.metadata_revision += 1
        self._display_entity_ids = eids

        bodies: list[dict[str, Any]] = []
        for idx, (name, src) in enumerate(self.gravity_sources):
            mass_kg = src.mu_m3_s2 / self.gravity_constant_si if self.gravity_constant_si > 0 else 0.0
            bodies.append({
                "body_id": name,
                "display_name": name,
                "source_index": idx,
                "motion_type": "kinematic",
                "shape": {"type": "sphere", "radius": src.radius_m * self.position_scale},
                "mass": mass_kg,
                "tags": {"group": "planet", "source": "sim_core"},
            })

        base_index = len(bodies)
        representatives = set(self._representatives)
        for slot in dense:
            eid = int(soa["entity_ids"][slot])
            bodies.append({
                "body_id": f"ent_{eid:016x}",
                "display_name": f"Craft {eid & 0xFFFFFFFF}",
                "visual": {"icon_size_px": 5},
                "source_index": base_index + (eid & 0xFFFFFFFF),
                "motion_type": "kinematic",
                "shape": {"type": "sphere", "radius": float(soa["radius_m"][slot]) * self.position_scale},
                "mass": 0.0,
                "tags": {
                    "group": "ship",
                    "dynamic": True,
                    "faction_id": int(soa["faction_ids"][slot]),
                    "fleet_representative": slot in representatives,
                    "user_tag": int(soa["user_tags"][slot]),
                    "entity_revision": int(soa["revisions"][slot]),
                },
            })

        self._catalog = {
            "type": "create_bodies",
            "schema": "rebound.jolt.kinematic.v1",
            "metadata_revision": self.metadata_revision,
            "stream_instance_id": self.instance_id,
            "sim_core_protocol": "cde2.sim-core.v1",
            "total_sim_entities": len(soa["entity_ids"]),
            "displayed_entities": len(bodies),
            "tcp_delivery": "display",
            "kinematic_format": state_frame.FORMAT,
            "G": self.gravity_constant_si * (self.position_scale ** 3),
            "position_scale": self.position_scale,
            "radius_scale": self.position_scale,
            "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"},
            "bodies": bodies,
        }
        return self._catalog

    def encode_kinematics_frame(self) -> bytes:
        """Encode current displayed celestial + entity rows into zero-overhead `CDE2KIN1` bytes."""
        soa = self.world.view_soa()
        dense, eids = self._select_dense_indices(soa)
        if not np.array_equal(eids, self._display_entity_ids):
            raise RuntimeError("Display roster changed; call build_create_bodies() before encoding kinematics")

        return self._frame(dense, len(soa["entity_ids"]), {})

    def snapshot(self, **header) -> tuple[dict | None, bytes]:
        """Select and pack once at the same boundary. The catalog precedes its first frame."""
        soa = self.world.view_soa()
        dense, eids = self._select_dense_indices(soa)
        revision = self.metadata_revision
        catalog = self._catalog_for(soa, dense, eids)
        return (catalog if self.metadata_revision != revision else None,
                self._frame(dense, len(soa["entity_ids"]), header))

    def _frame(self, dense, total, extra):
        t = self.world.time_s
        self.frame_sequence += 1
        rows = self.world.pack_kinematics(dense, scale=self.position_scale)
        if self.gravity_sources:
            sources = [self.world.sample_gravity_body(i, [t]) for i in range(len(self.gravity_sources))]
            rows = np.concatenate([np.vstack(sources) * self.position_scale, rows])
        header = {
            **extra,
            "type": "state",
            "t": t,
            "frame_sequence": self.frame_sequence,
            "authoritative_time_s": t,
            "sampling_kind": "sim-core-dopri54-v1",
            "total_sim_entities": total,
            "displayed_entities": len(rows),
        }
        return state_frame.encode(rows, 1, self.metadata_revision, header)
