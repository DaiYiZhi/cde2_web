"""Maneuver-aware predictions in the existing streamed future-trail format."""

from __future__ import annotations

import sys
import time
from typing import Any

from cde2.runtime.future_wire import should_write_binary_future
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
        # Keep the requested grid for each admitted entity. Restrict only the
        # rendered set; all gravitational bodies remain in the simulation.
        configured_priority = getattr(args, "future_priority_indices", "")
        if isinstance(configured_priority, str):
            configured_priority = [int(value) for value in configured_priority.split(",") if value.strip()]
        priority_indices = set(configured_priority or ())
        required = list(snapshot.get("crafts", {}))
        plans = [(execution.start_time_s, execution.plan) for execution in snapshot.get("executions", {}).values()
                 if execution.status in {"scheduled", "running"}]
        plans.extend(snapshot.get("replacements", {}).values())
        start = snapshot["time_s"]
        end = min(service.end_time, start+float(args.future_horizon))
        event_times = set()
        for epoch, plan in plans:
            required.extend(segment.direction.reference_body_id for segment in plan.segments
                            if segment.direction.reference_body_id)
            for segment in plan.segments:
                offsets = (segment.start_s, segment.end_s,
                           *(segment.start_s+t for t, _ in segment.thrust_curve),
                           *(segment.start_s+t for t, _ in segment.direction.keys))
                event_times.update(epoch+t for t in offsets if start <= epoch+t <= end)
            if start <= epoch <= end:
                event_times.add(epoch)
        required.extend(body for body, index in indices.items() if index in priority_indices)
        required = list(dict.fromkeys(required))
        cost_per_body = requested+2*len(event_times)
        if any(body not in indices for body in required) or max(1, len(required))*cost_per_body > budget:
            print("[prediction] required future entities exceed point budget", file=sys.stderr)
            return False
        ordered = [*required, *(body for body in indices if body not in required)]
        self.indices = {body: indices[body] for body in ordered[:budget//cost_per_body]}
        snapshot["render_indices"] = self.indices
        samples = requested
        if self.worker is None or self.worker.closed:
            self.worker = PredictionWorker(name="cde2-future", activity=getattr(service, "activity", None))
        self.job = self.worker.submit(snapshot, {"horizon_s": float(args.future_horizon), "samples": samples,
            "required_body_ids": required,
            "_max_points": budget,
            "end_time_s": service.end_time,
            "_future_packet": {"indices": self.indices, "factor": self.factor,
                "binary": getattr(args, "mode", "stdout") == "tcp" and should_write_binary_future(
                    "tcp", getattr(args, "future_wire_format", "auto"))}})
        return True

    def pop_ready(self, wait: bool = False) -> dict | bytes | None:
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
        return completed["future"]

    def invalidate(self) -> None:
        if self.job is not None:
            self.job.close()
            self.job = None

    def close(self) -> None:
        self.invalidate()
        if self.worker is not None:
            self.worker.close(wait=True)
            self.worker = None


def refresh_future_worker(worker, horizon, factory, *args):
    if horizon <= 0:
        if worker is not None:
            worker.close()
        return None
    if worker is None:
        return factory(*args)
    worker.invalidate()
    return worker
