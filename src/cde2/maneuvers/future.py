"""Maneuver-aware predictions in the existing streamed future-trail format."""

from __future__ import annotations

import sys
import time
from typing import Any

from .preview import PredictionJob, PredictionWorker


class ManeuverFuture:
    def __init__(self) -> None:
        self.job: PredictionJob | None = None
        self.worker: PredictionWorker | None = None
        self.service: Any = None
        self.context = -1
        self.indices: dict[str, int] = {}
        self.factor = 1.0

    def request(self, service: Any, args: Any) -> bool:
        if self.job is not None:
            return False
        snapshot = service.snapshot()
        self.service = service
        self.context = service.context_revision
        indices = snapshot.get("render_indices", snapshot["body_indices"])
        self.factor = float(args.position_scale)/snapshot["units"].meters_per_unit
        requested = max(2, min(8192, int(args.future_samples)))
        configured = int(getattr(args, "future_max_points", 24000))
        budget = min(262144, configured) if configured > 0 else 262144
        if budget < 2 or not indices:
            return False
        # Every displayed trail needs at least two points. Restrict only the
        # rendered set; all gravitational bodies remain in the simulation.
        self.indices = dict(list(indices.items())[:budget//2])
        snapshot["render_indices"] = self.indices
        samples = min(requested, budget // len(self.indices))
        if self.worker is None or self.worker.closed:
            self.worker = PredictionWorker(name="cde2-future")
        self.job = self.worker.submit(snapshot, {"horizon_s": float(args.future_horizon), "samples": samples,
                                                "end_time_s": service.end_time})
        return True

    def pop_ready(self, wait: bool = False) -> dict | None:
        if self.job is None:
            return None
        completed = self.job.poll()
        if completed is not None and completed.get("progress"):
            completed = None
        while wait and completed is None:
            time.sleep(.01)
            completed = self.job.poll()
            if completed is not None and completed.get("progress"):
                completed = None
        if completed is None:
            return None
        self.job = None
        if self.context != self.service.context_revision:
            return None
        if not completed["ok"]:
            print(f"[prediction] {completed.get('code')}: {completed.get('error')}", file=sys.stderr)
            return None
        preview = completed["preview"]
        times = preview["times_s"]
        trails = [{"body_id": body_id, "idx": index, "source_index": index, "kind": "native",
                   "points": [[t, *(v*self.factor for v in point)] for t, point in zip(times, preview["tracks_m"].get(body_id, []))]}
                  for body_id, index in self.indices.items()]
        return {"type": "future_trails", "schema": "rebound.jolt.kinematic.v1", "source": "native",
                "time": times[0], "t0": times[0], "horizon": times[-1]-times[0],
                "dt": (times[-1]-times[0])/(len(times)-1), "trails": trails}

    def close(self) -> None:
        if self.job is not None:
            self.job.close()
            self.job = None
        if self.worker is not None:
            self.worker.close(wait=True)
            self.worker = None
