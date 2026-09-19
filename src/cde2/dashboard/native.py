"""Batch display diagnostics using the installed flight core, with owned output."""
from __future__ import annotations

import ctypes as ct
import math
import numpy as np

from cde2.maneuvers.native import NativeContext, library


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
