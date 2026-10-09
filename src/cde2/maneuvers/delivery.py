"""Bounded, ordered prediction chunks. A terminal manifest closes one generation."""
from __future__ import annotations

import math
import os
import pickle
import select
import struct
import time

import numpy as np

from .trajectory_blocks import TrajectoryBlocks

SCHEMA = "cde2.prediction-chunks.v1"
MAX_POINTS = 262144
MAX_BYTES = 32 * 1024 * 1024
CHUNK_BYTES = 256 * 1024


def validate_events(value, ids, grid_points, grid_bytes):
    events = value.get("trajectory_events", [])
    if not isinstance(events, list):
        raise ValueError("Invalid trajectory event list")
    points, previous = grid_points, -math.inf
    for event in events:
        if (event.get("kind") != "exact-event" or not isinstance(event.get("continuous"), bool)
                or not math.isfinite(event["time_s"]) or event["time_s"] <= previous):
            raise ValueError("Invalid trajectory event boundary")
        previous = event["time_s"]
        for side in ("left", "right"):
            states = event[side]
            if not isinstance(states, dict) or not set(ids) <= set(states):
                raise ValueError("Missing trajectory event entity")
            for state in states.values():
                if len(state) != 2 or any(len(vector) != 3 or not all(map(math.isfinite, vector)) for vector in state):
                    raise ValueError("Invalid trajectory event state")
            points += len(states)
    if points > MAX_POINTS or grid_bytes+len(pickle.dumps(events, protocol=5)) > MAX_BYTES:
        raise ValueError("Trajectory events exceed assembly budget")


class DeliveryLost(Exception):
    """A frame may be partially written; nothing can follow it on this pipe."""


def send_frame(connection, value, timeout=2.0):
    """Connection framing with a finite write deadline; no background writer."""
    payload = pickle.dumps(value, protocol=5)
    if len(payload) > MAX_BYTES:
        raise ValueError("Prediction frame exceeds byte budget")
    try:
        return _write_frame(connection, payload, timeout)
    except (TimeoutError, OSError) as exc:
        raise DeliveryLost(str(exc) or "Prediction IPC delivery failed") from exc


def _write_frame(connection, payload, timeout):
    data = memoryview(struct.pack("!i", len(payload)) + payload)
    fd = connection.fileno()
    deadline = time.monotonic() + timeout
    os.set_blocking(fd, False)
    try:
        while data:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
                raise TimeoutError("Prediction IPC delivery timed out")
            try:
                data = data[os.write(fd, data):]
            except BlockingIOError:
                continue
    finally:
        os.set_blocking(fd, True)
    return len(payload)


class ChunkWriter:
    def __init__(self, job_id, generation, send):
        self.job_id, self.generation, self.send = job_id, generation, send
        self.sequence = self.count = self.bytes = 0
        self.start = self.end = None

    def emit(self, value, key, terminal=False):
        ids, required, states = value["_trajectory"]
        times = value["times_s"]
        start = value.get("start_index", 0)
        if start != self.count:
            raise ValueError("Prediction chunk coverage changed")
        step = max(1, CHUNK_BYTES // max(8 + 48 * len(ids), 1))
        for left in range(0, len(times), step):
            right = min(left + step, len(times))
            block = {**value, "times_s": times[left:right], "start_index": self.count,
                     "_trajectory": (ids, required, states[left:right]), "complete": False}
            if "sample_kinds" in value:
                block["sample_kinds"] = value["sample_kinds"][left:right]
            block["coverage_start_s"], block["coverage_end_s"] = times[left], times[right-1]
            if self.start is None:
                self.start = times[left]
            self.end = times[right-1]
            envelope = {"schema": SCHEMA, "job_id": self.job_id, "generation": self.generation,
                        "sequence": self.sequence, "kind": "chunk", "key": key, "value": block}
            self.bytes += self.send(envelope)
            self.count += right-left
            self.sequence += 1
            if self.bytes > MAX_BYTES:
                raise ValueError("Prediction generation exceeds IPC byte budget")
        if terminal:
            metadata = {k: v for k, v in value.items() if k not in {"_trajectory", "times_s", "start_index", "sample_kinds"}}
            final = {"schema": SCHEMA, "job_id": self.job_id, "generation": self.generation,
                       "sequence": self.sequence, "kind": "final", "key": key, "value": metadata,
                       "body_ids": ids, "required_ids": required, "total_points": self.count,
                       "coverage": [self.start, self.end], "ipc_bytes": self.bytes}
            if self.bytes+len(pickle.dumps(final, protocol=5)) > MAX_BYTES:
                raise ValueError("Prediction terminal exceeds IPC byte budget")
            self.send(final)


class ChunkReader:
    def __init__(self, job_id, generation, *, retain_blocks=False):
        self.identity = (job_id, generation)
        self.retain_blocks = retain_blocks
        self.sequence = self.count = self.bytes = 0
        self.ids = self.required = self.key = None
        self.parts = []
        self.times = []
        self.sample_kinds = []
        self.physics = None
        self.closed = False

    def accept(self, frame):
        if self.closed or (frame.get("job_id"), frame.get("generation")) != self.identity:
            raise ValueError("Closed or stale prediction generation")
        if frame.get("schema") != SCHEMA or frame.get("sequence") != self.sequence:
            raise ValueError("Missing, duplicate or reordered prediction chunk")
        value, key = frame["value"], frame["key"]
        if self.key is not None and key != self.key:
            raise ValueError("Prediction result kind changed")
        self.key = key
        physics = (value.get("trajectory_id"), value.get("sampling_kind"))
        if self.physics is not None and physics != self.physics:
            raise ValueError("Prediction physical trajectory changed")
        self.physics = physics
        if frame["kind"] == "chunk":
            ids, required, states = value["_trajectory"]
            ids, required = tuple(ids), tuple(required)
            times = value["times_s"]
            kinds = value.get("sample_kinds", [3]*len(times))
            if len(kinds) != len(times) or any(kind not in (0, 1, 2, 3) for kind in kinds):
                raise ValueError("Invalid trajectory sample kinds")
            if self.ids is None:
                self.ids, self.required = ids, required
            if (ids, required) != (self.ids, self.required) or len(set(ids)) != len(ids) or not set(required) <= set(ids):
                raise ValueError("Prediction entities changed")
            if (value["start_index"] != self.count or not times or not ids
                    or not isinstance(states, np.ndarray) or states.dtype != np.float64
                    or states.shape != (len(times), len(ids), 6)):
                raise ValueError("Prediction coverage gap")
            if (not all(math.isfinite(t) for t in times) or any(b < a for a, b in zip(times, times[1:]))
                    or self.times and times[0] < self.times[-1] or not np.isfinite(states).all()
                    or [value["coverage_start_s"], value["coverage_end_s"]] != [times[0], times[-1]]):
                raise ValueError("Invalid prediction states or times")
            self.bytes += states.nbytes + len(times)*8
            if self.bytes > MAX_BYTES or (self.count+len(times))*max(1, len(ids)) > MAX_POINTS:
                raise ValueError("Prediction assembly exceeds budget")
            validate_events(value, ids, (self.count+len(times))*max(1, len(ids)), self.bytes)
            # Own sealed bytes, never mutable unpickled numpy storage.
            buffer = states.tobytes()
            self.parts.append(buffer)
            states = np.frombuffer(buffer, dtype=np.float64).reshape(states.shape)
            self.times.extend(times)
            self.sample_kinds.extend(kinds)
            self.count += len(times)
            self.sequence += 1
            return {"ok": True, "progress": True, key: {**value, "_trajectory": (ids, required, states)}}
        if (frame["kind"] != "final" or self.ids is None or frame["total_points"] != self.count
                or tuple(frame["body_ids"]) != self.ids or tuple(frame["required_ids"]) != self.required
                or frame["coverage"] != [self.times[0], self.times[-1]]):
            raise ValueError("Incomplete prediction terminal manifest")
        self.closed = True
        validate_events(value, self.ids, self.count*max(1, len(self.ids)), self.bytes)
        blocks = TrajectoryBlocks(tuple(self.parts), len(self.ids))
        states = blocks if self.retain_blocks else blocks.array()
        self.parts.clear()
        return {"ok": True, "progress": False, key: {**value, "times_s": self.times,
                "sample_kinds": self.sample_kinds,
                "_trajectory": (self.ids, self.required, states), "ipc_bytes": frame["ipc_bytes"]}}
