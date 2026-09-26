"""Bounded, ordered prediction chunks. A terminal manifest closes one generation."""
from __future__ import annotations

import math
import os
import pickle
import select
import struct
import time

import numpy as np

SCHEMA = "cde2.prediction-chunks.v1"
MAX_POINTS = 262144
MAX_BYTES = 32 * 1024 * 1024
CHUNK_BYTES = 256 * 1024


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
            metadata = {k: v for k, v in value.items() if k not in {"_trajectory", "times_s", "start_index"}}
            self.send({"schema": SCHEMA, "job_id": self.job_id, "generation": self.generation,
                       "sequence": self.sequence, "kind": "final", "key": key, "value": metadata,
                       "body_ids": ids, "required_ids": required, "total_points": self.count,
                       "coverage": [self.start, self.end], "ipc_bytes": self.bytes})


class ChunkReader:
    def __init__(self, job_id, generation):
        self.identity = (job_id, generation)
        self.sequence = self.count = self.bytes = 0
        self.ids = self.required = self.key = None
        self.parts = []
        self.times = []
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
        if frame["kind"] == "chunk":
            ids, required, states = value["_trajectory"]
            ids, required = tuple(ids), tuple(required)
            times = value["times_s"]
            if self.ids is None:
                self.ids, self.required = ids, required
            if (ids, required) != (self.ids, self.required) or len(set(ids)) != len(ids) or not set(required) <= set(ids):
                raise ValueError("Prediction entities changed")
            if value["start_index"] != self.count or not times or states.shape != (len(times), len(ids), 6):
                raise ValueError("Prediction coverage gap")
            if (not all(math.isfinite(t) for t in times) or any(b < a for a, b in zip(times, times[1:]))
                    or self.times and times[0] < self.times[-1] or not np.isfinite(states).all()
                    or [value["coverage_start_s"], value["coverage_end_s"]] != [times[0], times[-1]]):
                raise ValueError("Invalid prediction states or times")
            self.bytes += states.nbytes + len(times)*8
            if self.bytes > MAX_BYTES or (self.count+len(times))*max(1, len(ids)) > MAX_POINTS:
                raise ValueError("Prediction assembly exceeds budget")
            # Own sealed bytes, never mutable unpickled numpy storage.
            states = np.frombuffer(states.tobytes(), dtype=np.float64).reshape(states.shape)
            self.parts.append(states)
            self.times.extend(times)
            self.count += len(times)
            self.sequence += 1
            return {"ok": True, "progress": True, key: {**value, "_trajectory": (ids, required, states)}}
        if (frame["kind"] != "final" or self.ids is None or frame["total_points"] != self.count
                or tuple(frame["body_ids"]) != self.ids or tuple(frame["required_ids"]) != self.required
                or frame["coverage"] != [self.times[0], self.times[-1]]):
            raise ValueError("Incomplete prediction terminal manifest")
        self.closed = True
        shape = (self.count, len(self.ids), 6)
        states = np.frombuffer(b"".join(part.tobytes() for part in self.parts), dtype=np.float64).reshape(shape)
        self.parts.clear()
        return {"ok": True, "progress": False, key: {**value, "times_s": self.times,
                "_trajectory": (self.ids, self.required, states), "ipc_bytes": frame["ipc_bytes"]}}
