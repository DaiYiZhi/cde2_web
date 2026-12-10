"""Batch display diagnostics using the installed flight core, with owned output."""
from __future__ import annotations

import ctypes as ct
import json
import math
import numpy as np

from cde2.maneuvers.native import DisplayBody, DisplayJson, DisplayThrust, NativeContext, library


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.


def compute_frame(bodies, g, softening=0., primary_index=0, flags=3):
    from .orbital import ORBIT_KEYS
    if not bodies:
        return [], {}
    # Compact equality classes preserve arbitrary/duplicate public integer IDs
    # without narrowing those IDs to an ABI integer.
    public_ids = [int(body.get("idx", 0)) for body in bodies]
    groups = {key: i for i, key in enumerate(dict.fromkeys(public_ids))}
    indices = (ct.c_int32*len(bodies))(*(groups[key] for key in public_ids))
    states = np.asarray([[_number(body.get(key)) for key in ("x", "y", "z", "vx", "vy", "vz", "m")]
                         for body in bodies], dtype=np.float64)
    result = np.empty((len(bodies), 17), dtype=np.float64)
    NativeContext.check(library().cde2_fc_display(states.ctypes.data_as(ct.POINTER(ct.c_double)), indices,
        len(bodies), _number(g), softening, primary_index if 0 <= primary_index < len(bodies) else 0, flags,
        result.ctypes.data_as(ct.POINTER(ct.c_double)), result.size))
    rows = result.tolist()
    orbits = [{key: value if math.isfinite(value) else None for key, value in zip(ORBIT_KEYS, row[:14])}
              for row in rows] if flags & 1 else []
    gravity = {key: tuple(row[14:]) for key, row in zip(public_ids, rows)} if flags & 2 else {}
    return orbits, gravity


def _object_prefix(metadata, exclude):
    """Leave an escaped JSON object open for the native numeric fields."""
    static = {key: value for key, value in metadata.items() if key not in exclude}
    encoded = json.dumps(static, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8", errors="backslashreplace")
    return encoded[:-1] + (b"," if static else b"")


class LegacyKinematicCatalog:
    """Prepared metadata shared by successive legacy conversions of one catalog."""

    def __init__(self, metadata, dynamic_keys):
        self.bodies = (DisplayBody * len(metadata))()
        self.slots = {}
        order = sorted(range(len(metadata)), key=lambda i: metadata[i]["idx"])
        ids = [int(body["idx"]) for body in metadata]
        last = {ids[i]: sorted_row for sorted_row, i in enumerate(order)}
        # Public IDs remain in the JSON metadata with their full precision.
        # The kernel only needs equality groups plus the last gravity row per ID.
        groups = {key: i for i, key in enumerate(last)}
        for sorted_row, i in enumerate(order):
            body = metadata[i]
            self.bodies[i] = DisplayBody(sorted_row, last[ids[i]], groups[ids[i]], _number(body.get("m")),
                                         _object_prefix(body, dynamic_keys))
            self.slots.setdefault(body["body_id"], []).append(i)

    def encode(self, frame, gravity_constant):
        rows = np.ascontiguousarray(frame.rows, dtype=np.float64)
        if rows.shape != (len(self.bodies), 6):
            raise ValueError("Kinematic frame does not match its catalog")
        prefix = _object_prefix(frame.header, {"bodies"}) + b'"bodies":['
        thrust = None
        for key, acceleration in frame.header.get("thrust_acceleration", {}).items():
            slots = self.slots.get(key)
            if not slots:
                continue
            x, y, z = acceleration
            # Keep supplied JSON number types, including integral values larger
            # than 2**53. Only the force calculation needs a double conversion.
            fields = json.dumps(dict(ngax=x, ngay=y, ngaz=z), allow_nan=False, separators=(",", ":"))
            entry = DisplayThrust((ct.c_double * 3)(x, y, z), ("," + fields[1:-1]).encode("ascii"))
            if thrust is None:
                thrust = (DisplayThrust * len(self.bodies))()
            for slot in slots:
                thrust[slot] = entry

        lib = library()
        result = DisplayJson()
        status = lib.cde2_fc_display_json(self.bodies, rows.ctypes.data_as(ct.POINTER(ct.c_double)),
                                          len(self.bodies), _number(gravity_constant), thrust, prefix,
                                          ct.byref(result))
        if status == 9:
            raise ValueError("Non-finite kinematic JSON value")
        NativeContext.check(status)
        try:
            return ct.string_at(result.data, result.size).decode("utf-8")
        finally:
            lib.cde2_fc_display_json_free(result.owner)
