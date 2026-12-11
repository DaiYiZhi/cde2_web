"""Thin Python bindings and Web compatibility bridge for the C++ sim_core engine."""

from .bindings import (
    AdaptivePredictionResult,
    GravitySourceDesc,
    MassiveBody,
    MassiveState,
    PredictionResult,
    ProximityHit,
    RailGravitySource,
    SalvoArcQuery,
    SalvoEncounter,
    SimConfig,
    SimEvent,
    SimCoreWorld,
    SpawnDesc,
    StepStats,
    load_sim_core,
)
from .web_bridge import WebDisplayBridge
from .maneuver_compiler import CompiledPlan, PlanPreview, compile_plan

__all__ = [
    "AdaptivePredictionResult",
    "CompiledPlan",
    "PlanPreview",
    "compile_plan",
    "GravitySourceDesc",
    "MassiveBody",
    "MassiveState",
    "PredictionResult",
    "ProximityHit",
    "RailGravitySource",
    "SalvoArcQuery",
    "SalvoEncounter",
    "SimConfig",
    "SimEvent",
    "SimCoreWorld",
    "SpawnDesc",
    "StepStats",
    "WebDisplayBridge",
    "load_sim_core",
]
