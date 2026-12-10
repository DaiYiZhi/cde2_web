"""Thin Web Dashboard compatibility bridge over C++ `SimCoreWorld`.

Keeps existing Web Dashboard (`CDE2KIN1` binary kinematics + `create_bodies`)
working seamlessly while allowing the C++ engine to run 10,000+ targets at full
speed by capping/filtering the browser display roster independently of physics.
"""

from __future__ import annotations

from typing import Any, Sequence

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
        self.metadata_revision = 0
        self._display_entity_ids: np.ndarray = np.empty(0, dtype=np.uint64)

    def _select_dense_indices(self) -> tuple[np.ndarray, np.ndarray]:
        soa = self.world.view_soa()
        eids = soa["entity_ids"]
        limit = min(len(eids), self.max_display_entities)
        # Skeleton policy: first `limit` entities (Phase 4 adds faction/viewport/priority LOD).
        dense = np.arange(limit, dtype=np.uint32)
        return dense, eids[:limit].copy()

    def build_create_bodies(self) -> dict[str, Any]:
        """Emit a Web-compatible `create_bodies` baseline packet for the selected display roster."""
        self.metadata_revision += 1
        dense, eids = self._select_dense_indices()
        self._display_entity_ids = eids
        soa = self.world.view_soa()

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
        for offset, slot in enumerate(dense.tolist()):
            eid = int(soa["entity_ids"][slot])
            bodies.append({
                "body_id": f"ent_{eid:016x}",
                "display_name": f"Craft {eid & 0xFFFFFFFF}",
                "source_index": base_index + offset,
                "motion_type": "kinematic",
                "shape": {"type": "sphere", "radius": float(soa["radius_m"][slot]) * self.position_scale},
                "mass": 0.0,
                "tags": {
                    "group": "ship",
                    "dynamic": True,
                    "faction_id": int(soa["faction_ids"][slot]),
                    "user_tag": int(soa["user_tags"][slot]),
                },
            })

        return {
            "type": "create_bodies",
            "schema": "rebound.jolt.kinematic.v1",
            "metadata_revision": self.metadata_revision,
            "tcp_delivery": "display",
            "kinematic_format": state_frame.FORMAT,
            "G": self.gravity_constant_si * (self.position_scale ** 3),
            "position_scale": self.position_scale,
            "radius_scale": self.position_scale,
            "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"},
            "bodies": bodies,
        }

    def encode_kinematics_frame(self) -> bytes:
        """Encode current displayed celestial + entity rows into zero-overhead `CDE2KIN1` bytes."""
        dense, eids = self._select_dense_indices()
        if not np.array_equal(eids, self._display_entity_ids):
            raise RuntimeError("Display roster changed; call build_create_bodies() before encoding kinematics")

        entity_rows = self.world.pack_kinematics(dense, scale=1.0)
        if self.gravity_sources:
            src_rows = np.array(
                [(*src.position_m, *src.velocity_m_s) for _, src in self.gravity_sources],
                dtype="<f8",
            )
            rows = np.concatenate((src_rows, entity_rows), axis=0) if len(entity_rows) else src_rows
        else:
            rows = entity_rows

        t = self.world.time_s
        header = {
            "type": "state",
            "t": t,
            "authoritative_time_s": t,
            "sampling_kind": "sim-core-dopri54-v1",
            "total_sim_entities": len(self.world.view_soa()["entity_ids"]),
            "displayed_entities": len(dense),
        }
        return state_frame.encode(rows, self.position_scale, self.metadata_revision, header)
