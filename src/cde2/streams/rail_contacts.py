"""Send authoritative Rail and flight poses to a persistent Jolt contact query."""

from __future__ import annotations

import json
import math
import os
import struct
import subprocess
from contextlib import AbstractContextManager

import numpy as np

from cde2.runtime.paths import runtime_paths
from cde2.streams.rail_table import hermite


FLIGHT_GROUPS = {"ship", "spacecraft", "probe"}
POSE_HEADER = struct.Struct("<cd")


class RailFlightContacts(AbstractContextManager):
    def __init__(self, table):
        self.table = table
        self.process = None
        self.sampler = None
        self.ids = []
        self.catalog_size = -1
        self.time = None
        self.last_rows = None

    def topology(self, dynamic, t, rail_rows):
        size = self.table.body_count + len(dynamic)
        if self.catalog_size == size:
            return
        self.catalog_size = size
        def group(body):
            return str(body.get("group") or body.get("tags", {}).get("group", "")).lower()

        bodies = [*self.table.bodies, *dynamic]
        if not any(group(b) in FLIGHT_GROUPS and b.get("radius", 0) > 0 for b in bodies):
            return
        catalog = []
        for i, body in enumerate(bodies):
            policy = self.table.interpolation if i < self.table.body_count else "hermite-v1"
            entry = {"body_id": body.get("body_id", f"rail_{i}"), "radius": body.get("radius", 0),
                     "group": group(body), "interpolation": policy}
            if body.get("spice_target") is not None:
                entry["spice_target"] = body["spice_target"]
            catalog.append(entry)
        raw = json.dumps(catalog, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if self.process is None:
            program = os.environ.get("CDE2_JOLT_EXECUTABLE") or runtime_paths().app_root / "bin/JoltConsumer"
            # Jolt events share the streamer's diagnostic log. stdout can carry
            # the dashboard JSONL feed and must stay exclusively owned by it.
            self.process = subprocess.Popen([str(program), "--rail-flight-contacts"],
                                            stdin=subprocess.PIPE, stdout=2)
        self.process.stdin.write(struct.pack("<cI", b"C", len(raw)))
        self.process.stdin.write(raw)
        self.ids = [b["body_id"] for b in catalog]
        self.sampler = None
        self._pose(t, self._rows(rail_rows, dynamic))
        self.process.stdin.flush()

    @staticmethod
    def _rows(rail_rows, dynamic):
        rows = np.empty((len(rail_rows) + len(dynamic), 6), dtype="<f8")
        rows[:len(rail_rows)] = rail_rows
        if dynamic:
            rows[len(rail_rows):] = [body["state"] for body in dynamic]
        return rows

    def _pose(self, t, rows, *, reset=False):
        self.process.stdin.write(POSE_HEADER.pack(b"R" if reset else b"S", t))
        self.process.stdin.write(memoryview(np.ascontiguousarray(rows, dtype="<f8")).cast("B"))
        self.time = t
        self.last_rows = rows

    def reset(self, t, rail_rows, dynamic):
        if self.process is not None and t != self.time:
            self._pose(t, self._rows(rail_rows, dynamic), reset=True)
            self.process.stdin.flush()

    def _knots(self, end):
        table = self.table
        if table.frame_count < 2 or table.sample_dt <= 0:
            return
        first = max(1, math.floor((self.time-table.start)/table.sample_dt))
        for i in range(first, table.frame_count):
            t = table.end if table.hermite and i == table.frame_count-1 else table.start + i*table.sample_dt
            if t >= end:
                break
            if t > self.time:
                yield t

    def accepted_window(self, sim, sampler, event):
        """Consume the integrator's sealed trajectory before the next advance."""
        if self.process is None:
            return
        from cde2.maneuvers.native import NativeSampler
        if self.sampler is None or self.sampler.flight is not sampler.flight:
            self.sampler = NativeSampler(sampler.flight, self.ids)
            self.sampler.meters = 1.0  # Preserve the source's physical length unit.
        end = float(sim.t)
        boundaries = self.sampler.core.trajectory_intervals()[:, 1]
        # The first step can start with an impulse applied at commit time.
        # Read the outgoing velocity from the sealed step before sweeping it.
        begin = self.time
        times = np.unique(np.concatenate((boundaries[(boundaries > self.time) & (boundaries < end)],
                                          list(self._knots(end)), [begin, end])))
        limit = max(1, min(8192, 262144//len(self.ids)))
        for start in range(0, len(times), limit):
            batch = times[start:start+limit]
            poses = self.sampler.sample_trajectory(batch)
            for t, rows in zip(batch, poses):
                if t == begin and np.array_equal(rows, self.last_rows):
                    continue
                if event is not None and not event["continuous"] and t == end:
                    # The impulse's incoming and outgoing velocity belong to
                    # different arcs at the same position and simulation time.
                    left = rows.copy()
                    metres = sampler.flight.units.meters_per_unit
                    for i, body in enumerate(self.ids):
                        pos, vel = event["left"][body]
                        left[i] = np.asarray((*pos, *vel)) / metres
                    self._pose(t, left)
                self._pose(t, rows)
        self.last_rows = self.last_rows.copy()
        self.process.stdin.flush()

    def endpoint(self, t, rail_rows, dynamic):
        """Compatibility integrators supply endpoint poses and velocities."""
        if self.process is None or t == self.time:
            return
        start, initial = self.time, self.last_rows[self.table.body_count:]
        rows = self._rows(rail_rows, dynamic)
        final = rows[self.table.body_count:]
        for knot in self._knots(t):
            intermediate = np.empty_like(rows)
            intermediate[:self.table.body_count] = self.table.sample(knot)
            u = (knot-start)/(t-start)
            for i, (a, b) in enumerate(zip(initial, final), self.table.body_count):
                intermediate[i] = hermite(a, b, u, t-start)
            self._pose(knot, intermediate)
        self._pose(t, rows)
        self.process.stdin.flush()

    def __exit__(self, exc_type, exc, tb):
        if self.process is None:
            return
        try:
            self.process.stdin.close()
        finally:
            code = self.process.wait()
        if code and exc is None:
            raise RuntimeError(f"Jolt Rail contact process exited with status {code}")
