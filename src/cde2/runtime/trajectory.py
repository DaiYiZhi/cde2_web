"""Independent physical control windows and display output times.

The schedule owns no physical state. Windows are anchored to simulation time;
display FPS and output queries cannot move those boundaries.
"""
from __future__ import annotations

import math


class TrajectorySchedule:
    def __init__(self, start: float):
        self.start = float(start)
        self.window_end = float(start)
        self.window_scale = None
        self.output_dt = None
        self.output_anchor = float(start)
        self.output_index = 1

    def boundary(self, current: float, timing, end: float, *, realtime=True) -> float:
        if self.window_scale != timing.time_scale:
            self.window_scale = timing.time_scale
            self.window_end = float(current)
        span = .05 * timing.time_scale if realtime else 300.0
        if self.window_end <= current:
            self.window_end = max(math.nextafter(current, math.inf), self.window_end+span)
        return min(end, self.window_end)

    def configure_output(self, current: float, timing) -> None:
        if self.output_dt != timing.dt_out:
            self.output_dt = timing.dt_out
            self.output_anchor = float(current)
            self.output_index = 1

    def times(self, reached: float, limit=8192) -> list[float]:
        result = []
        if self.output_dt is None:
            return result
        while True:
            target = self.output_anchor+self.output_index*self.output_dt
            if target > reached:
                break
            result.append(target)
            self.output_index += 1
            if len(result) >= limit:
                break
        return result

    def display_due(self, reached: float) -> bool:
        """Without dense output, display at most once per accepted physical state."""
        if self.output_anchor + self.output_index * self.output_dt > reached:
            return False
        passed = math.floor((reached - self.output_anchor) / self.output_dt)
        self.output_index = max(self.output_index + 1, passed + 1)
        return True


def publish_trajectory(flight, target, schedule, sampler, emit, *, event_body_ids=(), on_window=None,
                       single_window=False):
    """Consume each bounded sealed window before allowing its cache replacement."""
    while float(flight.sim.t) < target:
        event = flight.advance_to_boundary(target, event_body_ids=(*sampler.body_ids, *event_body_ids))
        if on_window is not None:
            on_window(flight.sim, sampler, event)
        reached = float(flight.sim.t)
        identity = flight.native.trajectory_info()["step_hash"]
        while times := schedule.times(reached, min(8192, 262144//max(1, len(sampler.ids)))):
            states, kinds = sampler.sample_trajectory(times, with_kinds=True)
            for t, rows, kind in zip(times, states, kinds):
                # The exact event frame below owns both sides of this time.
                if event is None or t != event["time_s"]:
                    emit(t, rows, reached, sample_kind=int(kind), step_hash=identity)
        if event is not None:
            rows = sampler.sample_trajectory([reached])[0]
            emit(reached, rows, reached, sample_kind=2, step_hash=identity, event=event)
        if single_window:
            break
    return float(flight.sim.t)


def display_metadata(service, sample_kind, step_hash, event, factor):
    """Scope a live block to its authority and scale its independent event sides."""
    result = {"sampling_kind": "ias15-accepted-trajectory-v1", "sample_kind": sample_kind,
              "trajectory_id": f"{service.instance_id}:{service.context_revision}:{step_hash:016x}"}
    if event is not None:
        result["trajectory_events"] = [{**event, **{side: {
            body: [[value*factor for value in vector] for vector in state]
            for body, state in event[side].items()} for side in ("left", "right")}}]
    return result


def endpoint_thrust(flight, t, position_scale):
    if flight is None:
        return {"thrust_acceleration": {}}
    if t != float(flight.sim.t):
        return {}
    return {"thrust_acceleration": flight.thrust_accelerations(
        t, lambda body: flight.state(body, t), position_scale / flight.units.meters_per_unit)}


def sample_header(service, sampler, rows, t, reached, sample_kind, step_hash, event, position_scale):
    flight = sampler.flight
    meters = flight.units.meters_per_unit
    factor = position_scale / meters

    def state_at(body):
        if event is not None:
            return flight.state(body, t)
        index = flight.body_indices.get(body)
        if index is None:
            return flight.state(body, t)
        row = rows[index] * meters
        return row[:3], row[3:]

    return {"type": "state", "t": t, "authoritative_time_s": reached,
            "thrust_acceleration": flight.thrust_accelerations(t, state_at, factor),
            **display_metadata(service, sample_kind, step_hash, event, factor)}
