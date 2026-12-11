"""Zero-copy ctypes FFI binding to `libcde2_sim_core.so`.

Architectural invariant:
- No physics loops or per-entity Python dicts in hot paths.
- State inspection borrows zero-copy NumPy views over C++ SoA arrays.
"""

from __future__ import annotations

import ctypes as ct
from dataclasses import dataclass
from functools import lru_cache
from operator import index
import os
from pathlib import Path
from typing import Sequence

import numpy as np

from .maneuver_compiler import CManeuverPlan, CompiledPlan, PlanConfirmation, PlanPreview

_Vec3 = ct.c_double * 3
_DoublePtr = ct.POINTER(ct.c_double)
Vector3 = tuple[float, float, float]


class CRailGravitySource(ct.Structure):
    _fields_ = [("rail_body_index", ct.c_uint32), ("mu_m3_s2", ct.c_double), ("radius_m", ct.c_double)]


class CMassiveState(ct.Structure):
    _fields_ = [("position_m", _Vec3), ("velocity_m_s", _Vec3), ("acceleration_m_s2", _Vec3)]


class CMassiveBody(ct.Structure):
    _fields_ = [("start", CMassiveState), ("end", CMassiveState), ("mu_m3_s2", ct.c_double), ("radius_m", ct.c_double)]


class CSimEvent(ct.Structure):
    _fields_ = [
        ("time_s", ct.c_double), ("kind", ct.c_uint16), ("flags", ct.c_uint16), ("aux_id", ct.c_uint32),
        ("entity_a", ct.c_uint64), ("entity_b", ct.c_uint64), ("position_m", _Vec3), ("rel_velocity_m_s", _Vec3),
        ("scalar_a", ct.c_double), ("scalar_b", ct.c_double),
    ]


class CProximityHit(ct.Structure):
    _fields_ = [
        ("entity_a", ct.c_uint64), ("entity_b", ct.c_uint64), ("planet_index", ct.c_int32),
        ("t_contact_s", ct.c_double), ("fraction", ct.c_double), ("min_distance_m", ct.c_double),
        ("contact_pos_m", _Vec3), ("rel_vel_m_s", _Vec3),
    ]


class CContactDetail(CProximityHit):
    _fields_ = [("exit_fraction", ct.c_double), ("normal", _Vec3)]


class CEventDetail(CSimEvent):
    _fields_ = [("normal", _Vec3)]


class CPredictionRequest(ct.Structure):
    _fields_ = [
        ("entity_id", ct.c_uint64), ("sample_times_s", _DoublePtr), ("sample_count", ct.c_size_t),
        ("out_states", _DoublePtr), ("state_capacity_doubles", ct.c_size_t),
        ("out_fuel_kg", _DoublePtr), ("fuel_capacity", ct.c_size_t), ("coast", ct.c_uint32), ("status", ct.c_int32),
    ]


class CAdaptivePredictionRequest(ct.Structure):
    _fields_ = [
        ("entity_id", ct.c_uint64), ("min_horizon_s", ct.c_double), ("max_horizon_s", ct.c_double),
        ("max_turns", ct.c_double), ("max_angle_rad", ct.c_double), ("rel_chord_tol", ct.c_double),
        ("sampling_mode", ct.c_uint32), ("coast", ct.c_uint32), ("out_times_s", _DoublePtr),
        ("out_states", _DoublePtr), ("out_fuel_kg", _DoublePtr), ("capacity", ct.c_size_t),
        ("out_count", ct.c_size_t), ("out_swept_rad", ct.c_double), ("truncated", ct.c_uint32),
        ("status", ct.c_int32),
    ]


class CSimConfig(ct.Structure):
    _fields_ = [
        ("struct_size", ct.c_uint32),
        ("worker_threads", ct.c_uint32),
        ("chunk_size", ct.c_uint32),
        ("initial_capacity", ct.c_uint32),
        ("integrator_kind", ct.c_uint32),
        ("abs_tol", ct.c_double),
        ("rel_tol", ct.c_double),
        ("min_dt_s", ct.c_double),
        ("max_dt_s", ct.c_double),
        ("max_substeps_per_tick", ct.c_uint32),
        ("reserved", ct.c_uint32),
    ]


class CSpawnDesc(ct.Structure):
    _fields_ = [
        ("x", ct.c_double), ("y", ct.c_double), ("z", ct.c_double),
        ("vx", ct.c_double), ("vy", ct.c_double), ("vz", ct.c_double),
        ("qw", ct.c_double), ("qx", ct.c_double), ("qy", ct.c_double), ("qz", ct.c_double),
        ("bounding_radius_m", ct.c_double),
        ("dry_mass_kg", ct.c_double),
        ("fuel_mass_kg", ct.c_double),
        ("max_thrust_n", ct.c_double),
        ("isp_s", ct.c_double),
        ("faction_id", ct.c_uint32),
        ("flags", ct.c_uint32),
        ("user_tag", ct.c_uint64),
    ]


class CGravitySourceDesc(ct.Structure):
    _fields_ = [
        ("x", ct.c_double), ("y", ct.c_double), ("z", ct.c_double),
        ("vx", ct.c_double), ("vy", ct.c_double), ("vz", ct.c_double),
        ("mu_m3_s2", ct.c_double),
        ("radius_m", ct.c_double),
        ("orbit_radius_m", ct.c_double),
        ("angular_rate_rad_s", ct.c_double),
        ("initial_phase_rad", ct.c_double),
    ]


class CSoAView(ct.Structure):
    _fields_ = [
        ("count", ct.c_size_t),
        ("entity_ids", ct.POINTER(ct.c_uint64)),
        ("user_tags", ct.POINTER(ct.c_uint64)),
        ("faction_ids", ct.POINTER(ct.c_uint32)),
        ("flags", ct.POINTER(ct.c_uint32)),
        ("revisions", ct.POINTER(ct.c_uint32)),
        ("x", ct.POINTER(ct.c_double)),
        ("y", ct.POINTER(ct.c_double)),
        ("z", ct.POINTER(ct.c_double)),
        ("vx", ct.POINTER(ct.c_double)),
        ("vy", ct.POINTER(ct.c_double)),
        ("vz", ct.POINTER(ct.c_double)),
        ("gx", ct.POINTER(ct.c_double)),
        ("gy", ct.POINTER(ct.c_double)),
        ("gz", ct.POINTER(ct.c_double)),
        ("tx", ct.POINTER(ct.c_double)),
        ("ty", ct.POINTER(ct.c_double)),
        ("tz", ct.POINTER(ct.c_double)),
        ("radius_m", ct.POINTER(ct.c_double)),
        ("dry_mass_kg", ct.POINTER(ct.c_double)),
        ("fuel_mass_kg", ct.POINTER(ct.c_double)),
        ("dt_s", ct.POINTER(ct.c_double)),
    ]


class CStepStats(ct.Structure):
    _fields_ = [
        ("active_entities", ct.c_uint64),
        ("total_substeps", ct.c_uint64),
        ("rejected_substeps", ct.c_uint64),
        ("force_evaluations", ct.c_uint64),
        ("step_wall_ns", ct.c_uint64),
        ("gravity_prep_ns", ct.c_uint64),
        ("spatial_build_ns", ct.c_uint64),
        ("command_apply_ns", ct.c_uint64),
    ]


class CSalvoArcQuery(ct.Structure):
    _fields_ = [
        ("salvo_id", ct.c_uint32),
        ("source_faction", ct.c_uint32),
        ("target_faction_mask", ct.c_uint32),
        ("reserved", ct.c_uint32),
        ("start_x", ct.c_double), ("start_y", ct.c_double), ("start_z", ct.c_double),
        ("end_x", ct.c_double), ("end_y", ct.c_double), ("end_z", ct.c_double),
        ("start_dispersion_radius_m", ct.c_double),
        ("end_dispersion_radius_m", ct.c_double),
    ]


class CSalvoEncounter(ct.Structure):
    _fields_ = [
        ("salvo_id", ct.c_uint32),
        ("reserved", ct.c_uint32),
        ("target_entity_id", ct.c_uint64),
        ("t_cpa_s", ct.c_double),
        ("fraction", ct.c_double),
        ("miss_distance_m", ct.c_double),
        ("cone_radius_m", ct.c_double),
        ("target_radius_m", ct.c_double),
        ("rel_pos", ct.c_double * 3),
        ("rel_vel", ct.c_double * 3),
        ("target_accel", ct.c_double * 3),
    ]


@dataclass(frozen=True, slots=True)
class SimConfig:
    worker_threads: int = 0
    chunk_size: int = 64
    initial_capacity: int = 16384
    integrator_kind: int = 0
    abs_tol: float = 1e-6
    rel_tol: float = 1e-9
    min_dt_s: float = 1e-4
    max_dt_s: float = 60.0
    max_substeps_per_tick: int = 4096


@dataclass(frozen=True, slots=True)
class SpawnDesc:
    position_m: tuple[float, float, float]
    velocity_m_s: tuple[float, float, float]
    orientation: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)
    bounding_radius_m: float = 10.0
    dry_mass_kg: float = 1000.0
    fuel_mass_kg: float = 0.0
    max_thrust_n: float = 0.0
    isp_s: float = 300.0
    faction_id: int = 0
    flags: int = 0x0F
    user_tag: int = 0


@dataclass(frozen=True, slots=True)
class GravitySourceDesc:
    position_m: tuple[float, float, float]
    mu_m3_s2: float
    radius_m: float = 0.0
    velocity_m_s: tuple[float, float, float] = (0.0, 0.0, 0.0)
    orbit_radius_m: float = 0.0
    angular_rate_rad_s: float = 0.0
    initial_phase_rad: float = 0.0


@dataclass(frozen=True, slots=True)
class RailGravitySource:
    rail_body_index: int
    mu_m3_s2: float
    radius_m: float = 0.0


@dataclass(frozen=True, slots=True)
class MassiveState:
    position_m: Vector3
    velocity_m_s: Vector3
    acceleration_m_s2: Vector3


@dataclass(frozen=True, slots=True)
class MassiveBody:
    start: MassiveState
    end: MassiveState
    mu_m3_s2: float
    radius_m: float = 0.0


@dataclass(frozen=True, slots=True)
class SimEvent:
    time_s: float
    kind: int
    flags: int
    aux_id: int
    entity_a: int
    entity_b: int
    position_m: Vector3
    rel_velocity_m_s: Vector3
    scalar_a: float
    scalar_b: float
    normal: Vector3 = (0.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class ProximityHit:
    entity_a: int
    entity_b: int
    planet_index: int
    t_contact_s: float
    fraction: float
    min_distance_m: float
    contact_pos_m: Vector3
    rel_vel_m_s: Vector3
    exit_fraction: float = 0.0
    normal: Vector3 = (0.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class PredictionResult:
    entity_id: int
    status: int
    states: np.ndarray
    fuel_kg: np.ndarray


@dataclass(frozen=True, slots=True)
class AdaptivePredictionResult(PredictionResult):
    times_s: np.ndarray
    swept_rad: float
    truncated: bool


@dataclass(frozen=True, slots=True)
class StepStats:
    active_entities: int
    total_substeps: int
    rejected_substeps: int
    force_evaluations: int
    step_wall_ns: int
    gravity_prep_ns: int
    spatial_build_ns: int
    command_apply_ns: int


@dataclass(frozen=True, slots=True)
class SalvoArcQuery:
    salvo_id: int
    start_pos_m: tuple[float, float, float]
    end_pos_m: tuple[float, float, float]
    start_dispersion_radius_m: float
    end_dispersion_radius_m: float
    source_faction: int = 0
    target_faction_mask: int = 0xFFFFFFFF


@dataclass(frozen=True, slots=True)
class SalvoEncounter:
    salvo_id: int
    target_entity_id: int
    t_cpa_s: float
    fraction: float
    miss_distance_m: float
    cone_radius_m: float
    target_radius_m: float
    rel_pos_m: tuple[float, float, float]
    rel_vel_m_s: tuple[float, float, float]
    target_accel_m_s2: tuple[float, float, float]


@lru_cache(maxsize=4)
def load_sim_core(path: str | Path | None = None) -> ct.CDLL:
    resolved = Path(path or os.environ.get("CDE2_SIM_CORE") or Path(__file__).with_name("libcde2_sim_core.so"))
    lib = ct.CDLL(str(resolved.resolve(strict=True)))

    lib.cde2_sim_abi_version.restype = ct.c_uint32
    lib.cde2_sim_abi_version.argtypes = []
    if lib.cde2_sim_abi_version() != 1:
        raise RuntimeError(f"Unsupported cde2_sim_core ABI version: {lib.cde2_sim_abi_version()}")

    lib.cde2_sim_create.restype = ct.c_void_p
    lib.cde2_sim_create.argtypes = [ct.POINTER(CSimConfig)]
    lib.cde2_sim_destroy.restype = None
    lib.cde2_sim_destroy.argtypes = [ct.c_void_p]
    lib.cde2_sim_set_analytic_gravity.restype = ct.c_int32
    lib.cde2_sim_set_analytic_gravity.argtypes = [
        ct.c_void_p, ct.POINTER(CGravitySourceDesc), ct.c_size_t, ct.c_double
    ]
    entity = [ct.c_void_p, ct.c_uint64]
    count_out = ct.POINTER(ct.c_size_t)
    signatures = {
        "set_rail_gravity": [ct.c_void_p, ct.c_char_p, ct.POINTER(CRailGravitySource), ct.c_size_t,
                             ct.c_double, ct.c_double],
        "set_dynamic_massive_gravity": [ct.c_void_p, ct.c_double, ct.c_double, ct.POINTER(CMassiveBody),
                                        ct.c_size_t, ct.c_double],
        "apply_impulse": [*entity, ct.c_double, ct.c_double, ct.c_double, ct.c_double, ct.c_uint32],
        "set_mass": [*entity, ct.c_double, ct.c_double],
        "set_propulsion_limits": [*entity, ct.c_double, ct.c_double],
        "set_coast": entity,
        "apply_pending_commands": [ct.c_void_p],
        "sample_gravity_body": [ct.c_void_p, ct.c_uint32, _DoublePtr, ct.c_size_t, _DoublePtr, ct.c_size_t],
        "set_flags": [*entity, ct.c_uint32],
        "get_events": [ct.c_void_p, ct.POINTER(CSimEvent), ct.c_size_t, count_out],
        "query_proximity": [ct.c_void_p, ct.c_double, ct.POINTER(CProximityHit), ct.c_size_t, count_out],
        "get_event_details": [ct.c_void_p, ct.POINTER(CEventDetail), ct.c_size_t, count_out],
        "query_contact_details": [ct.c_void_p, ct.c_double, ct.POINTER(CContactDetail), ct.c_size_t, count_out],
        "query_radius": [ct.c_void_p, ct.c_double, ct.c_double, ct.c_double, ct.c_double,
                         ct.POINTER(ct.c_uint64), ct.c_size_t, count_out],
        "predict_batch": [ct.c_void_p, ct.POINTER(CPredictionRequest), ct.c_size_t],
        "predict_adaptive_batch": [ct.c_void_p, ct.POINTER(CAdaptivePredictionRequest), ct.c_size_t],
        "sample_gravity_body_adaptive": [ct.c_void_p, ct.c_uint32, ct.c_double, ct.c_double, ct.c_double,
                                         ct.c_double, ct.c_uint32, _DoublePtr, _DoublePtr, ct.c_size_t, count_out],
        "preview_plan": [ct.c_void_p, ct.POINTER(CManeuverPlan), ct.c_double,
                         ct.POINTER(CPredictionRequest), ct.POINTER(ct.c_uint64)],
        "commit_plan": [*entity, ct.c_uint64],
    }
    for name, args in signatures.items():
        function = getattr(lib, "cde2_sim_" + name)
        function.restype = ct.c_int32
        function.argtypes = args
    lib.cde2_sim_spawn.restype = ct.c_uint64
    lib.cde2_sim_spawn.argtypes = [ct.c_void_p, ct.POINTER(CSpawnDesc)]
    lib.cde2_sim_despawn.restype = ct.c_int32
    lib.cde2_sim_despawn.argtypes = [ct.c_void_p, ct.c_uint64]
    lib.cde2_sim_set_external_thrust.restype = ct.c_int32
    lib.cde2_sim_set_external_thrust.argtypes = [
        ct.c_void_p, ct.c_uint64, ct.c_double, ct.c_double, ct.c_double, ct.c_double, ct.c_double
    ]
    lib.cde2_sim_set_closed_loop_guidance.restype = ct.c_int32
    lib.cde2_sim_set_closed_loop_guidance.argtypes = [
        ct.c_void_p, ct.c_uint64, ct.c_uint64, ct.c_uint8, ct.c_double, ct.c_double, ct.c_double
    ]
    lib.cde2_sim_step.restype = ct.c_int32
    lib.cde2_sim_step.argtypes = [ct.c_void_p, ct.c_double, ct.POINTER(CStepStats)]
    lib.cde2_sim_time.restype = ct.c_double
    lib.cde2_sim_time.argtypes = [ct.c_void_p]
    lib.cde2_sim_spatial_ready.argtypes = [ct.c_void_p]
    lib.cde2_sim_spatial_ready.restype = ct.c_int32
    lib.cde2_sim_worker_threads.restype = ct.c_uint32
    lib.cde2_sim_worker_threads.argtypes = [ct.c_void_p]
    lib.cde2_sim_view_soa.restype = ct.c_int32
    lib.cde2_sim_view_soa.argtypes = [ct.c_void_p, ct.POINTER(CSoAView)]
    lib.cde2_sim_pack_kinematics.restype = ct.c_int32
    lib.cde2_sim_pack_kinematics.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_size_t, ct.c_double, ct.POINTER(ct.c_double), ct.c_size_t
    ]
    lib.cde2_sim_query_salvos.restype = ct.c_int32
    lib.cde2_sim_query_salvos.argtypes = [
        ct.c_void_p, ct.POINTER(CSalvoArcQuery), ct.c_size_t,
        ct.POINTER(CSalvoEncounter), ct.c_size_t, ct.POINTER(ct.c_size_t),
    ]
    return lib


def _borrow_array(ptr, count: int, dtype) -> np.ndarray:
    if count == 0:
        return np.empty(0, dtype=dtype)
    arr = np.ctypeslib.as_array(ptr, shape=(count,))
    arr.flags.writeable = False
    return arr


def _unsigned(value: int, bits: int) -> int:
    value = index(value)
    if not 0 <= value < (1 << bits):
        raise ValueError(f"value does not fit uint{bits}")
    return value


def _massive_state(state: MassiveState) -> CMassiveState:
    vectors = (state.position_m, state.velocity_m_s, state.acceleration_m_s2)
    if any(len(v) != 3 for v in vectors):
        raise ValueError("massive-body endpoint vectors must have three components")
    return CMassiveState(*(_Vec3(*v) for v in vectors))


class SimCoreWorld:
    """Owns one native world. Serialize calls on this instance while stepping or borrowing views."""

    def __init__(self, config: SimConfig | None = None, *, library_path: str | Path | None = None) -> None:
        self._lib = load_sim_core(library_path)
        cfg = config or SimConfig()
        c_cfg = CSimConfig(
            struct_size=ct.sizeof(CSimConfig),
            worker_threads=cfg.worker_threads,
            chunk_size=cfg.chunk_size,
            initial_capacity=cfg.initial_capacity,
            integrator_kind=cfg.integrator_kind,
            abs_tol=cfg.abs_tol,
            rel_tol=cfg.rel_tol,
            min_dt_s=cfg.min_dt_s,
            max_dt_s=cfg.max_dt_s,
            max_substeps_per_tick=cfg.max_substeps_per_tick,
            reserved=0,
        )
        self._handle = self._lib.cde2_sim_create(ct.byref(c_cfg))
        if not self._handle:
            raise RuntimeError("Failed to create C++ SimCoreWorld")

    def close(self) -> None:
        if getattr(self, "_handle", None):
            self._lib.cde2_sim_destroy(self._handle)
            self._handle = None

    def __enter__(self) -> "SimCoreWorld":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    @property
    def time_s(self) -> float:
        return float(self._lib.cde2_sim_time(self._handle))

    @property
    def worker_threads(self) -> int:
        return int(self._lib.cde2_sim_worker_threads(self._handle))

    def set_analytic_gravity(self, sources: Sequence[GravitySourceDesc], softening_m: float = 0.0) -> None:
        arr = (CGravitySourceDesc * len(sources))(
            *(
                CGravitySourceDesc(
                    s.position_m[0], s.position_m[1], s.position_m[2],
                    s.velocity_m_s[0], s.velocity_m_s[1], s.velocity_m_s[2],
                    s.mu_m3_s2, s.radius_m, s.orbit_radius_m, s.angular_rate_rad_s, s.initial_phase_rad,
                )
                for s in sources
            )
        )
        code = self._lib.cde2_sim_set_analytic_gravity(self._handle, arr, len(sources), softening_m)
        if code:
            raise RuntimeError(f"cde2_sim_set_analytic_gravity failed (code {code})")

    def _call(self, function, *args) -> None:
        code = function(self._handle, *args)
        if code:
            raise RuntimeError(f"{function.__name__} failed (code {code})")

    def set_rail_gravity(self, path: str | Path, sources: Sequence[RailGravitySource], *,
                         meters_per_unit: float | None = None, softening_m: float = 0.0) -> None:
        """Map a Rail read-only. Files without unit metadata require an explicit SI scale."""
        encoded = os.fsencode(path)
        if b"\0" in encoded:
            raise ValueError("Rail path contains a null byte")
        rows = (CRailGravitySource * len(sources))(*(
            CRailGravitySource(_unsigned(s.rail_body_index, 32), s.mu_m3_s2, s.radius_m) for s in sources
        ))
        self._call(self._lib.cde2_sim_set_rail_gravity, encoded, rows, len(rows),
                   0.0 if meters_per_unit is None else meters_per_unit, softening_m)

    def set_dynamic_massive_gravity(self, t0: float, t1: float, bodies: Sequence[MassiveBody],
                                   softening_m: float = 0.0) -> None:
        """Install an immutable [t0, t1] window from external position, velocity and acceleration samples."""
        rows = (CMassiveBody * len(bodies))(*(
            CMassiveBody(_massive_state(b.start), _massive_state(b.end), b.mu_m3_s2, b.radius_m) for b in bodies
        ))
        self._call(self._lib.cde2_sim_set_dynamic_massive_gravity, t0, t1, rows, len(rows), softening_m)

    def apply_impulse(self, entity_id: int, delta_v_m_s: Vector3, *, isp_s: float = 0.0,
                      consume_fuel: bool = True) -> None:
        """Queue delta-v for the next tick. Successful execution emits an ImpulseApplied event."""
        dx, dy, dz = delta_v_m_s
        self._call(self._lib.cde2_sim_apply_impulse, _unsigned(entity_id, 64), dx, dy, dz, isp_s, consume_fuel)

    def set_mass(self, entity_id: int, dry_mass_kg: float, fuel_mass_kg: float) -> None:
        self._call(self._lib.cde2_sim_set_mass, _unsigned(entity_id, 64), dry_mass_kg, fuel_mass_kg)

    def set_propulsion_limits(self, entity_id: int, max_thrust_n: float, isp_s: float) -> None:
        self._call(self._lib.cde2_sim_set_propulsion_limits, _unsigned(entity_id, 64), max_thrust_n, isp_s)

    def set_coast(self, entity_id: int) -> None:
        self._call(self._lib.cde2_sim_set_coast, _unsigned(entity_id, 64))

    def apply_pending_commands(self) -> None:
        self._call(self._lib.cde2_sim_apply_pending_commands)

    def sample_gravity_body(self, index: int, times_s: Sequence[float]) -> np.ndarray:
        times = np.ascontiguousarray(times_s, dtype=np.float64)
        if times.ndim != 1:
            raise ValueError("times_s must be one-dimensional")
        rows = np.empty((len(times), 6), dtype=np.float64)
        self._call(self._lib.cde2_sim_sample_gravity_body, _unsigned(index, 32), times.ctypes.data_as(_DoublePtr),
                   times.size, rows.ctypes.data_as(_DoublePtr), rows.size)
        return rows

    def sample_gravity_body_adaptive(self, index: int, t_start_s: float, t_end_s: float, *,
                                     max_angle_rad: float = .03, rel_chord_tol: float = 1e-4,
                                     sampling_mode: int = 0, max_points: int = 512) -> tuple[np.ndarray, np.ndarray]:
        if max_points < 2:
            raise ValueError("max_points must be at least two")
        times, states = np.empty(max_points), np.empty((max_points, 6))
        count = ct.c_size_t()
        self._call(self._lib.cde2_sim_sample_gravity_body_adaptive, _unsigned(index, 32), t_start_s, t_end_s,
                   max_angle_rad, rel_chord_tol, _unsigned(sampling_mode, 32), times.ctypes.data_as(_DoublePtr),
                   states.ctypes.data_as(_DoublePtr), max_points, ct.byref(count))
        return times[:count.value], states[:count.value]

    def set_flags(self, entity_id: int, flags: int) -> None:
        self._call(self._lib.cde2_sim_set_flags, _unsigned(entity_id, 64), _unsigned(flags, 32))

    def _records(self, function, row_type, *args):
        capacity = 64
        total = ct.c_size_t()
        while True:
            rows = (row_type * capacity)()
            self._call(function, *args, rows, capacity, ct.byref(total))
            if total.value <= capacity:
                return rows[:total.value]
            capacity = total.value

    def get_events(self) -> list[SimEvent]:
        """Return deterministic events from the last completed tick, including its boundary changes."""
        return [SimEvent(e.time_s, e.kind, e.flags, e.aux_id, e.entity_a, e.entity_b,
                         tuple(e.position_m), tuple(e.rel_velocity_m_s), e.scalar_a, e.scalar_b, tuple(e.normal))
                for e in self._records(self._lib.cde2_sim_get_event_details, CEventDetail)]

    def query_proximity(self, extra_margin_m: float = 0.0) -> list[ProximityHit]:
        """Query the last tick's sweeps before the next spawn/despawn. Margin applies to entity pairs."""
        return [ProximityHit(h.entity_a, h.entity_b, h.planet_index, h.t_contact_s, h.fraction, h.min_distance_m,
                             tuple(h.contact_pos_m), tuple(h.rel_vel_m_s), h.exit_fraction, tuple(h.normal))
                for h in self._records(self._lib.cde2_sim_query_contact_details, CContactDetail, extra_margin_m)]

    def query_radius(self, center_m: Vector3, radius_m: float, *, limit: int | None = None) -> list[int]:
        """Return active entity IDs whose end-of-tick spheres touch or overlap the query sphere."""
        x, y, z = center_m
        if limit is not None:
            rows = (ct.c_uint64 * limit)()
            total = ct.c_size_t()
            self._call(self._lib.cde2_sim_query_radius, x, y, z, radius_m, rows, limit, ct.byref(total))
            return rows[:min(total.value, limit)]
        return self._records(self._lib.cde2_sim_query_radius, ct.c_uint64, x, y, z, radius_m)

    @property
    def spatial_ready(self) -> bool:
        return bool(self._lib.cde2_sim_spatial_ready(self._handle))

    def predict_batch(self, entity_ids: Sequence[int], sample_times_s: Sequence[float], *,
                      coast: bool = False) -> list[PredictionResult]:
        """Preview each entity at the given simulation times. Failed rows have a status and empty arrays."""
        times = np.asarray(sample_times_s, dtype=np.float64)
        if times.ndim != 1:
            raise ValueError("sample_times_s must be one-dimensional")
        times = np.ascontiguousarray(times)
        times_ptr = times.ctypes.data_as(_DoublePtr)
        requests = (CPredictionRequest * len(entity_ids))()
        states = np.empty((len(entity_ids), len(times), 6), dtype=np.float64)
        fuel = np.empty((len(entity_ids), len(times)), dtype=np.float64)
        for i, entity_id in enumerate(entity_ids):
            requests[i] = CPredictionRequest(
                _unsigned(entity_id, 64), times_ptr, times.size, states[i].ctypes.data_as(_DoublePtr), states[i].size,
                fuel[i].ctypes.data_as(_DoublePtr), times.size, coast, 0,
            )
        self._call(self._lib.cde2_sim_predict_batch, requests, len(requests))
        return [PredictionResult(r.entity_id, r.status, states[i, :0] if r.status else states[i],
                                 fuel[i, :0] if r.status else fuel[i]) for i, r in enumerate(requests)]

    def predict_adaptive_batch(self, entity_ids: Sequence[int], *, min_horizon_s: float = 0.,
                               max_horizon_s: float = 3600., max_turns: float = 1.25, max_angle_rad: float = 0.,
                               rel_chord_tol: float = 0., sampling_mode: int = 0, max_points: int = 512,
                               coast: bool = False) -> list[AdaptivePredictionResult]:
        if max_points < 2:
            raise ValueError("max_points must be at least two")
        shape = (len(entity_ids), max_points)
        times, states, fuel = np.empty(shape), np.empty((*shape, 6)), np.empty(shape)
        requests = (CAdaptivePredictionRequest * len(entity_ids))()
        for i, eid in enumerate(entity_ids):
            requests[i] = CAdaptivePredictionRequest(
                _unsigned(eid, 64), min_horizon_s, max_horizon_s, max_turns, max_angle_rad, rel_chord_tol,
                _unsigned(sampling_mode, 32), _unsigned(coast, 32), times[i].ctypes.data_as(_DoublePtr),
                states[i].ctypes.data_as(_DoublePtr), fuel[i].ctypes.data_as(_DoublePtr), max_points)
        code = self._lib.cde2_sim_predict_adaptive_batch(self._handle, requests, len(requests))
        if code and not (code == 1 and any(r.status == 1 for r in requests)):
            raise RuntimeError(f"cde2_sim_predict_adaptive_batch failed (code {code})")
        return [AdaptivePredictionResult(r.entity_id, r.status, states[i, :r.out_count], fuel[i, :r.out_count],
                                         times[i, :r.out_count], r.out_swept_rad, bool(r.truncated))
                for i, r in enumerate(requests)]

    def preview_plan(self, entity_id: int, plan: CompiledPlan, sample_times_s: Sequence[float], *,
                     effective_time_s: float | None = None, confirmable: bool = True) -> PlanPreview:
        """Preview from the live state through the candidate's end without arming it."""
        epoch = self.time_s if effective_time_s is None else float(effective_time_s)
        plan.plan.validate_times(epoch)
        times = np.asarray(sample_times_s, dtype=np.float64)
        if times.ndim != 1 or times.size == 0:
            raise ValueError("sample_times_s must be a nonempty one-dimensional array")
        times = np.ascontiguousarray(times)
        states = np.empty((times.size, 6), dtype=np.float64)
        fuel = np.empty(times.size, dtype=np.float64)
        request = CPredictionRequest(_unsigned(entity_id, 64), times.ctypes.data_as(_DoublePtr), times.size,
            states.ctypes.data_as(_DoublePtr), states.size, fuel.ctypes.data_as(_DoublePtr), fuel.size, 0, 0)
        token = ct.c_uint64()
        self._call(self._lib.cde2_sim_preview_plan, ct.byref(plan.buffers), epoch, ct.byref(request),
                   ct.byref(token) if confirmable else None)
        return PlanPreview(entity_id, epoch, states, fuel, self, token.value)

    def commit_plan(self, preview: PlanPreview | PlanConfirmation) -> None:
        """Explicitly confirm the latest successful preview for this entity in this world."""
        if preview._owner is not self:
            raise ValueError("The plan preview belongs to a different world")
        self._call(self._lib.cde2_sim_commit_plan, preview.entity_id, preview._token)

    def spawn(self, desc: SpawnDesc) -> int:
        c_desc = CSpawnDesc(
            desc.position_m[0], desc.position_m[1], desc.position_m[2],
            desc.velocity_m_s[0], desc.velocity_m_s[1], desc.velocity_m_s[2],
            desc.orientation[0], desc.orientation[1], desc.orientation[2], desc.orientation[3],
            desc.bounding_radius_m, desc.dry_mass_kg, desc.fuel_mass_kg,
            desc.max_thrust_n, desc.isp_s, desc.faction_id, desc.flags, desc.user_tag,
        )
        entity_id = int(self._lib.cde2_sim_spawn(self._handle, ct.byref(c_desc)))
        if entity_id == 0:
            raise RuntimeError("cde2_sim_spawn failed")
        return entity_id

    def despawn(self, entity_id: int) -> bool:
        return self._lib.cde2_sim_despawn(self._handle, entity_id) == 0

    def set_external_thrust(
        self, entity_id: int, direction: tuple[float, float, float], throttle: float, end_time_s: float = 0.0
    ) -> None:
        code = self._lib.cde2_sim_set_external_thrust(
            self._handle, entity_id, direction[0], direction[1], direction[2], throttle, end_time_s
        )
        if code:
            raise RuntimeError(f"cde2_sim_set_external_thrust failed (code {code})")

    def set_closed_loop_guidance(
        self,
        entity_id: int,
        target_entity_id: int,
        *,
        guidance_law: int = 1,
        nav_gain: float = 4.0,
        max_throttle: float = 1.0,
        cutoff_range_m: float = 0.0,
    ) -> None:
        code = self._lib.cde2_sim_set_closed_loop_guidance(
            self._handle, entity_id, target_entity_id, guidance_law, nav_gain, max_throttle, cutoff_range_m
        )
        if code:
            raise RuntimeError(f"cde2_sim_set_closed_loop_guidance failed (code {code})")

    def step(self, dt_s: float) -> StepStats:
        st = CStepStats()
        code = self._lib.cde2_sim_step(self._handle, dt_s, ct.byref(st))
        if code:
            raise RuntimeError(f"cde2_sim_step failed (code {code})")
        return StepStats(
            active_entities=st.active_entities,
            total_substeps=st.total_substeps,
            rejected_substeps=st.rejected_substeps,
            force_evaluations=st.force_evaluations,
            step_wall_ns=st.step_wall_ns,
            gravity_prep_ns=st.gravity_prep_ns,
            spatial_build_ns=st.spatial_build_ns,
            command_apply_ns=st.command_apply_ns,
        )

    def view_soa(self) -> dict[str, np.ndarray]:
        """Borrow read-only zero-copy NumPy arrays over C++ SoA memory."""
        view = CSoAView()
        code = self._lib.cde2_sim_view_soa(self._handle, ct.byref(view))
        if code:
            raise RuntimeError(f"cde2_sim_view_soa failed (code {code})")
        n = int(view.count)
        return {
            "entity_ids": _borrow_array(view.entity_ids, n, np.uint64),
            "user_tags": _borrow_array(view.user_tags, n, np.uint64),
            "faction_ids": _borrow_array(view.faction_ids, n, np.uint32),
            "flags": _borrow_array(view.flags, n, np.uint32),
            "revisions": _borrow_array(view.revisions, n, np.uint32),
            "x": _borrow_array(view.x, n, np.float64),
            "y": _borrow_array(view.y, n, np.float64),
            "z": _borrow_array(view.z, n, np.float64),
            "vx": _borrow_array(view.vx, n, np.float64),
            "vy": _borrow_array(view.vy, n, np.float64),
            "vz": _borrow_array(view.vz, n, np.float64),
            "gx": _borrow_array(view.gx, n, np.float64),
            "gy": _borrow_array(view.gy, n, np.float64),
            "gz": _borrow_array(view.gz, n, np.float64),
            "tx": _borrow_array(view.tx, n, np.float64),
            "ty": _borrow_array(view.ty, n, np.float64),
            "tz": _borrow_array(view.tz, n, np.float64),
            "radius_m": _borrow_array(view.radius_m, n, np.float64),
            "dry_mass_kg": _borrow_array(view.dry_mass_kg, n, np.float64),
            "fuel_mass_kg": _borrow_array(view.fuel_mass_kg, n, np.float64),
            "dt_s": _borrow_array(view.dt_s, n, np.float64),
        }

    def pack_kinematics(self, dense_indices: np.ndarray | None = None, scale: float = 1.0) -> np.ndarray:
        """Pack [N, 6] contiguous FP64 (x,y,z,vx,vy,vz) rows in C++ for Web CDE2KIN1."""
        if dense_indices is not None:
            idx = np.ascontiguousarray(dense_indices, dtype=np.uint32)
            count = len(idx)
            ptr = idx.ctypes.data_as(ct.POINTER(ct.c_uint32))
        else:
            count = len(self.view_soa()["entity_ids"])
            ptr = None
        out = np.empty((count, 6), dtype="<f8")
        if count == 0:
            return out
        code = self._lib.cde2_sim_pack_kinematics(
            self._handle, ptr, count, scale, out.ctypes.data_as(ct.POINTER(ct.c_double)), count * 6
        )
        if code:
            raise RuntimeError(f"cde2_sim_pack_kinematics failed (code {code})")
        return out

    def query_salvos(self, salvos: Sequence[SalvoArcQuery], max_results: int = 4096) -> list[SalvoEncounter]:
        if not salvos:
            return []
        c_in = (CSalvoArcQuery * len(salvos))(
            *(
                CSalvoArcQuery(
                    q.salvo_id, q.source_faction, q.target_faction_mask, 0,
                    q.start_pos_m[0], q.start_pos_m[1], q.start_pos_m[2],
                    q.end_pos_m[0], q.end_pos_m[1], q.end_pos_m[2],
                    q.start_dispersion_radius_m, q.end_dispersion_radius_m,
                )
                for q in salvos
            )
        )
        c_out = (CSalvoEncounter * max_results)()
        total = ct.c_size_t(0)
        code = self._lib.cde2_sim_query_salvos(self._handle, c_in, len(salvos), c_out, max_results, ct.byref(total))
        if code:
            raise RuntimeError(f"cde2_sim_query_salvos failed (code {code})")
        n = min(max_results, int(total.value))
        return [
            SalvoEncounter(
                salvo_id=c_out[i].salvo_id,
                target_entity_id=c_out[i].target_entity_id,
                t_cpa_s=c_out[i].t_cpa_s,
                fraction=c_out[i].fraction,
                miss_distance_m=c_out[i].miss_distance_m,
                cone_radius_m=c_out[i].cone_radius_m,
                target_radius_m=c_out[i].target_radius_m,
                rel_pos_m=tuple(c_out[i].rel_pos),
                rel_vel_m_s=tuple(c_out[i].rel_vel),
                target_accel_m_s2=tuple(c_out[i].target_accel),
            )
            for i in range(n)
        ]
