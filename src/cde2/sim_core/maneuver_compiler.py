"""Compile Web maneuver-plan.v1 to owned SI buffers for the sim_core C ABI."""
from __future__ import annotations

import ctypes as ct
from dataclasses import dataclass
from operator import index
from typing import Mapping

import numpy as np

from cde2.maneuvers.model import Plan, parse_plan
from cde2.maneuvers.plan_buffers import DirectionKey, SegmentInput, ThrustKey, plan_buffers


class CManeuverPlan(ct.Structure):
    _fields_ = [("segments", ct.POINTER(SegmentInput)), ("segment_count", ct.c_size_t),
                ("thrust", ct.POINTER(ThrustKey)), ("thrust_count", ct.c_size_t),
                ("directions", ct.POINTER(DirectionKey)), ("direction_count", ct.c_size_t)]


@dataclass(frozen=True)
class CompiledPlan:
    plan: Plan
    buffers: CManeuverPlan


def compile_plan(document: dict | Plan, reference_bodies: Mapping[str, int]) -> CompiledPlan:
    """Resolve Web body IDs to the indices accepted by the world's gravity field."""
    plan = document if isinstance(document, Plan) else parse_plan(document)
    references = {}
    for segment in plan.segments:
        direction = segment.direction
        if direction.frame != "inertial":
            name = direction.reference_body_id
            if name not in reference_bodies:
                raise ValueError(f"Unknown orbital reference body {name!r}")
            body = index(reference_bodies[name])
            if not 0 <= body <= 0x7fffffff:
                raise ValueError(f"Invalid gravity field index for {name!r}")
            references[name] = body
    segments, thrust, directions = plan_buffers(plan, references)
    # The ctypes structure retains each source array for the lifetime of its pointers.
    return CompiledPlan(plan, CManeuverPlan(segments, len(segments), thrust, len(thrust), directions, len(directions)))


@dataclass(frozen=True)
class PlanConfirmation:
    entity_id: int
    effective_time_s: float
    _owner: object
    _token: int


@dataclass(frozen=True)
class PlanPreview:
    entity_id: int
    effective_time_s: float
    states: np.ndarray
    fuel_kg: np.ndarray
    _owner: object
    _token: int

    def confirmation(self) -> PlanConfirmation:
        return PlanConfirmation(self.entity_id, self.effective_time_s, self._owner, self._token)
