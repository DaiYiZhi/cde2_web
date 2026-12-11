"""Ordered kinematic rows for a negotiated display-stream topology."""
from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass

import numpy as np


FORMAT = "cde2.kinematics.v1"
MAGIC = b"CDE2KIN1"
PREFIX = struct.Struct("<8sIIII")


def encode(rows, scale, revision, header):
    values = np.asarray(rows, dtype="<f8").reshape(-1, 6)
    if scale != 1:
        values = values * scale
    if not np.isfinite(values).all():
        raise ValueError("Non-finite kinematic state")
    metadata = json.dumps(header, separators=(",", ":"), allow_nan=False).encode()
    offset = (PREFIX.size + len(metadata) + 7) & ~7
    return b"".join((PREFIX.pack(MAGIC, revision, len(values), len(metadata), offset),
                     metadata, bytes(offset - PREFIX.size - len(metadata)), values.tobytes()))


@dataclass(frozen=True)
class KinematicFrame:
    payload: bytes
    header: dict
    rows: np.ndarray

    @classmethod
    def read(cls, payload, revision, count):
        if len(payload) < PREFIX.size:
            raise ValueError("Truncated kinematic prefix")
        magic, rev, size, length, offset = PREFIX.unpack_from(payload)
        if (magic != MAGIC or rev != revision or size != count or
                offset != ((PREFIX.size + length + 7) & ~7) or len(payload) != offset + size * 48):
            raise ValueError("Kinematic frame does not match its topology")
        header = json.loads(payload[PREFIX.size:PREFIX.size + length])
        if (not isinstance(header, dict) or header.get("type") != "state"
                or type(header.get("t")) not in (int, float) or not math.isfinite(header["t"])
                or type(header.get("authoritative_time_s", 0)) not in (int, float)
                or not math.isfinite(header.get("authoritative_time_s", 0))
                or header.get("trajectory_events") or header.get("sample_kind") == 2):
            raise ValueError("Invalid kinematic header")
        rows = np.frombuffer(payload, "<f8", offset=offset).reshape(size, 6)
        if not np.isfinite(rows).all():
            raise ValueError("Non-finite kinematic state")
        return cls(payload, header, rows)
