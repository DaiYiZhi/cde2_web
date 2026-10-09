"""Immutable sampled blocks, retained until a consumer needs JSON or an array.

No solver or writable ndarray is retained. Array views are created afresh so a
consumer changing a view's shape cannot change another consumer's descriptor.
"""
from __future__ import annotations

from dataclasses import dataclass
import pickle
import sys

import numpy as np


@dataclass(frozen=True)
class TrajectoryBlocks:
    buffers: tuple[bytes, ...]
    bodies: int

    def __post_init__(self):
        if (not isinstance(self.buffers, tuple) or self.bodies < 1
                or any(type(b) is not bytes or len(b) % (48*self.bodies) for b in self.buffers)):
            raise ValueError("Invalid sealed trajectory blocks")

    @property
    def nbytes(self):
        return sum(map(len, self.buffers))

    @property
    def shape(self):
        return (self.nbytes // (48*self.bodies), self.bodies, 6)

    @property
    def resident_bytes(self):
        return sys.getsizeof(self)+sys.getsizeof(self.buffers)+sum(map(sys.getsizeof, self.buffers))

    def __deepcopy__(self, memo):
        return self

    @classmethod
    def seal(cls, states):
        if isinstance(states, cls):
            return states
        if states.dtype != np.float64 or states.ndim != 3 or states.shape[2] != 6:
            raise ValueError("Prediction states must be Float64 rows")
        # The generic compatibility boundary owns a copy even for read-only
        # arrays: their producer may still own a writable base.
        return cls((states.tobytes(),), states.shape[1])

    def views(self, start=0, stop=None):
        stop = self.shape[0] if stop is None else stop
        if start < 0 or stop < start or stop > self.shape[0]:
            raise ValueError("Invalid trajectory slice")
        offset = 0
        for buffer in self.buffers:
            count = len(buffer) // (48*self.bodies)
            left, right = max(start-offset, 0), min(stop-offset, count)
            if right > left:
                yield np.frombuffer(buffer, dtype=np.float64).reshape(count, self.bodies, 6)[left:right]
            offset += count
            if offset >= stop:
                break

    def array(self):
        """Explicit compatibility materialization; never used by block consumers."""
        return np.frombuffer(b"".join(self.buffers), dtype=np.float64).reshape(self.shape)

    def lists(self, ids, required, start=0, stop=None):
        tracks = {body: [] for body in ids}
        velocities = {body: [] for body in ids if body in required}
        for rows in self.views(start, stop):
            for i, body in enumerate(ids):
                tracks[body].extend(rows[:, i, :3].tolist())
                if body in velocities:
                    velocities[body].extend(rows[:, i, 3:].tolist())
        return tracks, velocities


@dataclass(frozen=True)
class SealedPrediction:
    """A result-cache value; each replay gets independent metadata and lists."""
    metadata: bytes
    ids: tuple[str, ...]
    required: tuple[str, ...]
    states: TrajectoryBlocks

    @classmethod
    def seal(cls, value):
        ids, required, states = value["_trajectory"]
        metadata = pickle.dumps({k: v for k, v in value.items() if k != "_trajectory"}, protocol=5)
        return cls(metadata, tuple(ids), tuple(required), TrajectoryBlocks.seal(states))

    @property
    def resident_bytes(self):
        return (sys.getsizeof(self)+sys.getsizeof(self.metadata)+self.states.resident_bytes
                +sys.getsizeof(self.ids)+sys.getsizeof(self.required)
                +sum(sys.getsizeof(body) for body in (*self.ids, *self.required)))

    def __deepcopy__(self, memo):
        return self

    def materialize(self):
        value = pickle.loads(self.metadata)
        value["tracks_m"], value["velocities_m_s"] = self.states.lists(self.ids, self.required)
        return value
