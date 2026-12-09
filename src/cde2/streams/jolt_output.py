"""Reliable physical samples from the running REBOUND simulation to local Jolt."""

import math
import struct

import numpy as np

from cde2.maneuvers.model import Units
from cde2.streams.binary import (
    BinaryTCPSink, DISCONTINUITY_FRAME, MAGIC_SNAPSHOT_F64, build_end_frame,
    metadata_radius, particle_name, particle_radius, particle_snapshot,
)


MAGIC_CATALOG = 0x4A4F4C54
SAMPLE_ROW = np.dtype([("index", "<u4"), ("state", "<f8", (6,))])


class JoltOutput(BinaryTCPSink):
    def __init__(self, args, start):
        self.dt = args.jolt_dt
        self.anchor = start
        self.index = 1
        self.last_sample = None
        if not math.isfinite(self.dt) or self.dt <= 0 or self.next_time <= start:
            raise ValueError("Jolt sample interval must advance simulation time")
        # An unlabelled normalized scene retains its native unit. Dashboard
        # position and radius scales never enter the physical stream.
        metadata = args._input_metadata_packet
        self.scale = (Units.from_metadata(metadata, args.input_units).meters_per_unit
                      if metadata.get("units") or args.input_units != "auto" else 1.0)
        super().__init__("127.0.0.1", args.jolt_port)

    @property
    def next_time(self):
        return self.anchor + self.index * self.dt

    def topology(self, sim, args):
        catalog = bytearray(struct.pack("<II", MAGIC_CATALOG, sim.N))
        for i, particle in enumerate(sim.particles):
            name = particle_name(i, particle, args).encode("utf-8")
            radius = metadata_radius(args, i) or particle_radius(particle, args.default_radius)
            catalog.extend(struct.pack("<Hf", len(name), radius * self.scale))
            catalog.extend(name)
        self.write_bytes(catalog)
        self.snapshot(sim)

    def snapshot(self, sim):
        self.write_bytes(particle_snapshot(sim, self.scale))
        self.last_sample = float(sim.t)

    def seek(self, sim):
        self.anchor = float(sim.t)
        self.index = 1
        if self.next_time <= self.anchor:
            raise ValueError("Jolt sample interval cannot be represented at the seek destination")
        self.write_bytes(DISCONTINUITY_FRAME)
        self.snapshot(sim)

    def _consume_time(self):
        t = self.next_time
        self.index += 1
        if self.next_time <= t:
            raise ValueError("Jolt sample interval no longer advances simulation time")
        return t

    def accepted_window(self, sim, sampler, event):
        """Sample the sealed IAS15 window before the next advance replaces it."""
        reached = float(sim.t)
        frame_type = np.dtype([("magic", "<u4"), ("time", "<f8"), ("count", "<u4"), ("rows", SAMPLE_ROW, (sim.N,))])
        limit = max(1, min(8192, (1024 * 1024) // frame_type.itemsize))
        while self.next_time < reached:
            times = []
            while self.next_time < reached and len(times) < limit:
                times.append(self._consume_time())
            samples = sampler.sample_trajectory(times)
            frames = np.empty(len(times), dtype=frame_type)
            frames["magic"] = MAGIC_SNAPSHOT_F64
            frames["time"] = times
            frames["count"] = sim.N
            frames["rows"]["index"] = np.arange(sim.N, dtype=np.uint32)
            np.multiply(samples, self.scale, out=frames["rows"]["state"])
            self.write_bytes(memoryview(frames).cast("B"))
            self.last_sample = times[-1]
        self.endpoint(sim, event is not None)

    def endpoint(self, sim, event=False):
        due = self.next_time == float(sim.t)
        if due:
            self._consume_time()
        if due or event:
            self.snapshot(sim)

    def finish(self, sim):
        if self.last_sample != float(sim.t):
            self.snapshot(sim)
        self.write_bytes(build_end_frame(sim))
