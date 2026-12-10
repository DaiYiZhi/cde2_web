"""Lossless WebSocket representation of ordinary enriched Dashboard state frames."""
from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from operator import itemgetter

from .orbital import ORBIT_KEYS

STATE_FORMAT = "cde2.live-state.v1"
MAGIC = b"CDE2POS1"
PREFIX = struct.Struct("<8sIIII")
FIELDS = ("x", "y", "z", "vx", "vy", "vz", "ax", "ay", "az",
          "gax", "gay", "gaz", "ngax", "ngay", "ngaz")
_DYNAMIC = frozenset((*FIELDS, "orbit"))
_ORBIT = frozenset(ORBIT_KEYS)
_body_values = itemgetter(*FIELDS)
_orbit_values = itemgetter(*ORBIT_KEYS)
ROW = struct.Struct("<" + "d" * (len(FIELDS) + len(ORBIT_KEYS)))


def legacy_encoder(metadata):
    """Prepare lazy per-catalog conversion when a JSON client subscribes."""
    from cde2.maneuvers.native import enabled
    if enabled():
        from .native import LegacyKinematicCatalog
        return LegacyKinematicCatalog(metadata, _DYNAMIC).encode
    return lambda frame, g: _python_legacy_kinematics(frame, metadata, g)


def legacy_kinematics(frame, metadata, gravity_constant):
    """One-shot conversion for callers without a persistent catalog."""
    return legacy_encoder(metadata)(frame, gravity_constant)


def _python_legacy_kinematics(frame, metadata, gravity_constant):
    from .__main__ import _compute_gravity_acceleration
    from .orbital import compute_orbital_elements
    bodies = [{**meta, **dict(zip(FIELDS[:6], row))}
              for meta, row in zip(metadata, frame.rows.tolist(), strict=True)]
    ordered = sorted(bodies, key=lambda b: b["idx"])
    gravity = _compute_gravity_acceleration(ordered, gravity_constant)
    orbits = compute_orbital_elements(gravity_constant, ordered)
    thrust = frame.header.get("thrust_acceleration", {})
    for body, orbit in zip(ordered, orbits, strict=True):
        g = gravity[body["idx"]]
        a = thrust.get(body["body_id"], (0., 0., 0.))
        body.update(zip(FIELDS[6:], (*[x+y for x, y in zip(g, a)], *g, *a)))
        body["orbit"] = orbit
    return json.dumps({**frame.header, "bodies": bodies}, ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True, slots=True)
class StateLayout:
    revision: int
    metadata_json: str
    text: str


@dataclass(frozen=True, slots=True)
class PackedState:
    layout: StateLayout
    payload: bytes

    def legacy_json(self) -> str:
        """A late, unnegotiated client can bootstrap from an owned binary frame."""
        _, _, _, header_length, offset = PREFIX.unpack_from(self.payload)
        packet = json.loads(self.payload[PREFIX.size:PREFIX.size + header_length])
        bodies = []
        metadata = json.loads(self.layout.metadata_json)
        for meta, values in zip(metadata, ROW.iter_unpack(memoryview(self.payload)[offset:])):
            numbers = [v if math.isfinite(v) else None for v in values]
            bodies.append({**meta, **dict(zip(FIELDS, numbers)), "orbit": dict(zip(ORBIT_KEYS, numbers[len(FIELDS):]))})
        packet["bodies"] = bodies
        return json.dumps(packet, ensure_ascii=False, allow_nan=False)


def pack_state(packet: dict, previous: StateLayout | None, next_revision: int) -> PackedState | None:
    """Use JSON for partial, nonnumeric, event-bearing or extended orbital samples."""
    bodies = packet.get("bodies")
    if not bodies or packet.get("trajectory_break") or packet.get("trajectory_events") or packet.get("sample_kind") == 2:
        return None
    try:
        header = json.dumps({k: v for k, v in packet.items() if k != "bodies"},
                            ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        offset = (PREFIX.size + len(header) + 7) & ~7
        buffer = bytearray(offset + ROW.size * len(bodies))
        buffer[PREFIX.size:PREFIX.size + len(header)] = header
        metadata = []
        at = offset
        for body in bodies:
            orbit = body["orbit"]
            if not isinstance(orbit, dict) or orbit.keys() != _ORBIT or type(body["idx"]) is not int:
                return None
            values = _body_values(body) + _orbit_values(orbit)
            if any(type(v) is bool for v in values):
                return None
            if None in values:
                values = tuple(math.nan if v is None else v for v in values)
            ROW.pack_into(buffer, at, *values)
            at += ROW.size
            metadata.append({k: v for k, v in body.items() if k not in _DYNAMIC})

        # Compare the wire representation: nested True and 1 compare equal in
        # Python, and signed zero is observable by the browser. The serialized
        # metadata also detaches the retained layout from caller-owned objects.
        metadata_json = json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        layout = previous
        if layout is None or layout.metadata_json != metadata_json:
            text = json.dumps({"type": "state_layout", "format": STATE_FORMAT, "revision": next_revision,
                               "bodies": metadata}, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            layout = StateLayout(next_revision, metadata_json, text)
        PREFIX.pack_into(buffer, 0, MAGIC, layout.revision, len(bodies), len(header), offset)
        return PackedState(layout, bytes(buffer))
    except (KeyError, TypeError, ValueError, OverflowError, struct.error):
        return None
