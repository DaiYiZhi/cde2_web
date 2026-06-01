"""GMAT-backed finite-burn maneuver helpers.

This module keeps GMAT maneuver planning independent from the live dashboard
runtime. Callers provide a single central-body-relative Cartesian state in GMAT
units: km, km/s, kg, N, seconds.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from pathlib import Path

from gmat_future import (
    DEFAULT_GMAT_DIR,
    GMATFutureError,
    _clear_gmat,
    _load_gmat,
    default_coordinate_system,
    normalize_gmat_body_name,
)


_GMAT_MANEUVER_LOCK = threading.Lock()


class GMATManeuverError(RuntimeError):
    """Raised when GMAT cannot produce a maneuver result."""


@dataclass(frozen=True)
class GmatFiniteBurnRequest:
    body_id: str = "CDE2BurnSat"
    x_km: float = 7000.0
    y_km: float = 0.0
    z_km: float = 0.0
    vx_km_s: float = 0.0
    vy_km_s: float = 7.5
    vz_km_s: float = 0.0
    dry_mass_kg: float = 850.0
    fuel_mass_kg: float = 100.0
    thrust_n: float = 1000.0
    isp_s: float = 300.0
    duration_s: float = 60.0
    direction: tuple[float, float, float] = (1.0, 0.0, 0.0)
    axes: str = "VNB"
    central_body: str = "Earth"
    coordinate_system: str = ""
    epoch: str = "01 Jan 2026 00:00:00.000"
    samples: int = 2
    initial_step_s: float = 10.0
    accuracy: float = 1.0e-10
    decrement_mass: bool = True


@dataclass(frozen=True)
class GmatFiniteBurnSample:
    t_s: float
    x_km: float
    y_km: float
    z_km: float
    vx_km_s: float
    vy_km_s: float
    vz_km_s: float
    mass_kg: float


@dataclass(frozen=True)
class GmatFiniteBurnResult:
    body_id: str
    central_body: str
    coordinate_system: str
    axes: str
    duration_s: float
    thrust_n: float
    isp_s: float
    fuel_used_kg: float
    samples: list[GmatFiniteBurnSample]

    @property
    def final(self) -> GmatFiniteBurnSample:
        return self.samples[-1]


def plan_finite_burn(
    request: GmatFiniteBurnRequest,
    *,
    gmat_dir: str | Path = DEFAULT_GMAT_DIR,
) -> GmatFiniteBurnResult:
    """Propagate one spacecraft through a finite burn using GMAT."""

    _validate_request(request)
    with _GMAT_MANEUVER_LOCK:
        gmat = _load_gmat(gmat_dir)
        _clear_gmat(gmat)
        try:
            return _plan_finite_burn_with_loaded_gmat(gmat, request)
        except GMATManeuverError:
            raise
        except Exception as exc:
            raise GMATManeuverError(str(exc)) from exc


def _plan_finite_burn_with_loaded_gmat(gmat, request: GmatFiniteBurnRequest) -> GmatFiniteBurnResult:
    central_body = normalize_gmat_body_name(request.central_body)
    coordinate_system = request.coordinate_system.strip() or default_coordinate_system(central_body)
    direction = _unit_vector(request.direction)

    if coordinate_system.startswith("CDE2"):
        gmat.Construct("CoordinateSystem", coordinate_system, central_body, "BodyInertial")

    sat = gmat.Construct("Spacecraft", "CDE2BurnSat")
    sat.SetField("DateFormat", "UTCGregorian")
    sat.SetField("Epoch", request.epoch)
    sat.SetField("CoordinateSystem", coordinate_system)
    sat.SetField("DisplayStateType", "Cartesian")
    sat.SetField("X", request.x_km)
    sat.SetField("Y", request.y_km)
    sat.SetField("Z", request.z_km)
    sat.SetField("VX", request.vx_km_s)
    sat.SetField("VY", request.vy_km_s)
    sat.SetField("VZ", request.vz_km_s)
    sat.SetField("DryMass", request.dry_mass_kg)
    sat.SetField("Cd", 2.2)
    sat.SetField("Cr", 1.8)
    sat.SetField("DragArea", 1.0)
    sat.SetField("SRPArea", 1.0)

    tank = gmat.Construct("ChemicalTank", "CDE2Fuel")
    tank.SetField("FuelMass", request.fuel_mass_kg)

    thruster = gmat.Construct("ChemicalThruster", "CDE2Thruster")
    thruster.SetField("CoordinateSystem", "Local")
    thruster.SetField("Origin", central_body)
    thruster.SetField("Axes", request.axes)
    thruster.SetField("ThrustDirection1", direction[0])
    thruster.SetField("ThrustDirection2", direction[1])
    thruster.SetField("ThrustDirection3", direction[2])
    thruster.SetField("DutyCycle", 1.0)
    thruster.SetField("ThrustScaleFactor", 1.0)
    thruster.SetField("DecrementMass", bool(request.decrement_mass))
    thruster.SetField("Tank", "CDE2Fuel")
    thruster.SetField("GravitationalAccel", 9.81)
    for index in range(1, 17):
        thruster.SetField(f"C{index}", request.thrust_n if index == 1 else 0.0)
        thruster.SetField(f"K{index}", request.isp_s if index == 1 else 0.0)

    sat.SetField("Tanks", "CDE2Fuel")
    sat.SetField("Thrusters", "CDE2Thruster")

    gmat.Initialize()

    burn = gmat.Construct("FiniteBurn", "CDE2FiniteBurn")
    burn.SetField("Thrusters", "CDE2Thruster")
    burn.SetSolarSystem(gmat.GetSolarSystem())
    burn.SetSpacecraftToManeuver(sat)

    burn_force = gmat.FiniteThrust("CDE2FiniteThrust")
    burn_force.SetRefObjectName(gmat.SPACECRAFT, sat.GetName())
    burn_force.SetReference(burn)
    gmat.ConfigManager.Instance().AddPhysicalModel(burn_force)

    force_model = gmat.Construct("ForceModel", "CDE2BurnForceModel")
    force_model.SetField("CentralBody", central_body)
    point_mass = gmat.Construct("PointMassForce", f"{central_body}PointMass")
    point_mass.SetField("BodyName", central_body)
    force_model.AddForce(point_mass)

    propagator = gmat.Construct("Propagator", "CDE2BurnPropagator")
    integrator = gmat.Construct("PrinceDormand78", "CDE2BurnIntegrator")
    propagator.SetReference(integrator)
    propagator.SetReference(force_model)
    propagator.SetField("InitialStepSize", max(1.0e-6, float(request.initial_step_s)))
    propagator.SetField("Accuracy", max(1.0e-14, float(request.accuracy)))
    propagator.SetField("MinStep", 0.0)

    gmat.Initialize()
    propagator.AddPropObject(sat)
    propagator.PrepareInternals()
    thruster_ref = sat.GetRefObject(gmat.THRUSTER, "CDE2Thruster")
    initial_mass = _total_mass(sat, request)

    thruster_ref.SetField("IsFiring", True)
    sat.IsManeuvering(True)
    burn.SetSpacecraftToManeuver(sat)
    propagator.AddForce(burn_force)
    propagator.GetPropStateManager().SetProperty("MassFlow")
    propagator.PrepareInternals()
    integrator = propagator.GetPropagator()

    samples: list[GmatFiniteBurnSample] = [_sample_from_state(0.0, integrator.GetState(), initial_mass)]
    sample_count = max(2, int(request.samples))
    for sample_index in range(1, sample_count):
        target_t = request.duration_s * sample_index / (sample_count - 1)
        previous_t = samples[-1].t_s
        step = target_t - previous_t
        if step > 0.0:
            integrator.Step(step)
            integrator.UpdateSpaceObject()
        samples.append(_sample_from_state(target_t, integrator.GetState(), _total_mass(sat, request)))

    final_mass = samples[-1].mass_kg
    return GmatFiniteBurnResult(
        body_id=request.body_id,
        central_body=central_body,
        coordinate_system=coordinate_system,
        axes=request.axes,
        duration_s=request.duration_s,
        thrust_n=request.thrust_n,
        isp_s=request.isp_s,
        fuel_used_kg=max(0.0, initial_mass - final_mass),
        samples=samples,
    )


def _validate_request(request: GmatFiniteBurnRequest) -> None:
    for name in ("x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s"):
        if not math.isfinite(float(getattr(request, name))):
            raise GMATManeuverError(f"{name} must be finite")
    if request.dry_mass_kg <= 0.0 or not math.isfinite(request.dry_mass_kg):
        raise GMATManeuverError("dry_mass_kg must be positive")
    if request.fuel_mass_kg < 0.0 or not math.isfinite(request.fuel_mass_kg):
        raise GMATManeuverError("fuel_mass_kg must be non-negative")
    if request.thrust_n <= 0.0 or not math.isfinite(request.thrust_n):
        raise GMATManeuverError("thrust_n must be positive")
    if request.isp_s <= 0.0 or not math.isfinite(request.isp_s):
        raise GMATManeuverError("isp_s must be positive")
    if request.duration_s <= 0.0 or not math.isfinite(request.duration_s):
        raise GMATManeuverError("duration_s must be positive")
    if int(request.samples) < 2:
        raise GMATManeuverError("samples must be at least 2")


def _unit_vector(values: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = (float(values[0]), float(values[1]), float(values[2]))
    mag = math.sqrt(x * x + y * y + z * z)
    if not math.isfinite(mag) or mag <= 0.0:
        raise GMATManeuverError("direction must be non-zero")
    return x / mag, y / mag, z / mag


def _sample_from_state(t_s: float, state, fallback_mass_kg: float) -> GmatFiniteBurnSample:
    values = list(state)
    mass = float(values[6]) if len(values) > 6 else fallback_mass_kg
    return GmatFiniteBurnSample(
        t_s=float(t_s),
        x_km=float(values[0]),
        y_km=float(values[1]),
        z_km=float(values[2]),
        vx_km_s=float(values[3]),
        vy_km_s=float(values[4]),
        vz_km_s=float(values[5]),
        mass_kg=mass,
    )


def _total_mass(sat, request: GmatFiniteBurnRequest) -> float:
    try:
        return float(sat.GetField("TotalMass"))
    except Exception:
        return request.dry_mass_kg + request.fuel_mass_kg
