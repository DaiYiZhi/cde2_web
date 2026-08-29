"""GMAT-backed finite-burn maneuver helpers.

This module keeps GMAT maneuver planning independent from the live dashboard
runtime. Callers provide a single central-body-relative Cartesian state in GMAT
units: km, km/s, kg, N, seconds.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from cde2.gmat_bridge.future import (
    DEFAULT_GMAT_DIR,
    GMATFutureError,
    _clear_gmat,
    _load_gmat,
    default_coordinate_system,
    normalize_gmat_body_name,
)
from cde2.runtime.paths import runtime_paths


PATHS = runtime_paths()
ROOT = PATHS.app_root
_DEFAULT_GMAT_MANEUVER_TEMP_DIR = PATHS.state_root / "gmat-maneuver"
GMAT_MANEUVER_TEMP_DIR = Path(
    os.environ.get("CDE2_GMAT_MANEUVER_TEMP_DIR", "").strip()
    or _DEFAULT_GMAT_MANEUVER_TEMP_DIR
).expanduser()
_GMAT_MANEUVER_LOCK = threading.Lock()
STANDARD_GRAVITY_M_S2 = 9.81
ALLOWED_THRUSTER_AXES = {"VNB", "LVLH", "MJ2000Eq", "SpacecraftBody"}
GMAT_THRUSTER_Y_SINGULAR_TOL = 1.0e-4
GMAT_THRUSTER_Y_SURROGATE_EPS = 1.0e-3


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


@dataclass(frozen=True)
class _GmatThrusterSpec:
    name: str
    direction: tuple[float, float, float]
    thrust_n: float
    isp_s: float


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


def plan_finite_burn_subprocess(
    request: GmatFiniteBurnRequest,
    *,
    gmat_dir: str | Path = DEFAULT_GMAT_DIR,
    timeout: float = 180.0,
) -> GmatFiniteBurnResult:
    """Run GMAT in a child process so native API faults cannot kill the caller."""

    _validate_request(request)
    output_path = ""
    try:
        GMAT_MANEUVER_TEMP_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix="cde2_gmat_burn_",
            suffix=".json",
            dir=GMAT_MANEUVER_TEMP_DIR,
            delete=False,
        ) as output:
            output_path = output.name
        payload = {
            "gmat_dir": str(gmat_dir),
            "request": finite_burn_request_to_dict(request),
        }
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "cde2.gmat_bridge.maneuver",
                "finite-burn-json",
                "--output",
                output_path,
            ],
            input=json.dumps(payload, separators=(",", ":")),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=max(1.0, float(timeout or 180.0)),
            check=False,
        )
        data = _read_subprocess_response(output_path, completed.stdout)
        if completed.returncode != 0:
            error = _subprocess_error_message(completed.returncode, data, completed.stderr, completed.stdout)
            raise GMATManeuverError(error)
        if not data.get("ok"):
            raise GMATManeuverError(str(data.get("error") or "GMAT finite burn subprocess failed"))
        result_data = data.get("result")
        if not isinstance(result_data, dict):
            raise GMATManeuverError("GMAT finite burn subprocess returned no result")
        return finite_burn_result_from_dict(result_data)
    except subprocess.TimeoutExpired as exc:
        raise GMATManeuverError(f"GMAT finite burn subprocess timed out after {timeout:g}s") from exc
    finally:
        if output_path:
            try:
                Path(output_path).unlink()
            except OSError:
                pass


def finite_burn_request_to_dict(request: GmatFiniteBurnRequest) -> dict[str, object]:
    return {
        "body_id": request.body_id,
        "x_km": request.x_km,
        "y_km": request.y_km,
        "z_km": request.z_km,
        "vx_km_s": request.vx_km_s,
        "vy_km_s": request.vy_km_s,
        "vz_km_s": request.vz_km_s,
        "dry_mass_kg": request.dry_mass_kg,
        "fuel_mass_kg": request.fuel_mass_kg,
        "thrust_n": request.thrust_n,
        "isp_s": request.isp_s,
        "duration_s": request.duration_s,
        "direction": list(request.direction),
        "axes": request.axes,
        "central_body": request.central_body,
        "coordinate_system": request.coordinate_system,
        "epoch": request.epoch,
        "samples": request.samples,
        "initial_step_s": request.initial_step_s,
        "accuracy": request.accuracy,
        "decrement_mass": request.decrement_mass,
    }


def finite_burn_request_from_dict(data: dict[str, object]) -> GmatFiniteBurnRequest:
    direction = data.get("direction", (1.0, 0.0, 0.0))
    if not isinstance(direction, (list, tuple)) or len(direction) != 3:
        raise GMATManeuverError("direction must contain three values")
    return GmatFiniteBurnRequest(
        body_id=str(data.get("body_id", "CDE2BurnSat")),
        x_km=float(data.get("x_km", 7000.0)),
        y_km=float(data.get("y_km", 0.0)),
        z_km=float(data.get("z_km", 0.0)),
        vx_km_s=float(data.get("vx_km_s", 0.0)),
        vy_km_s=float(data.get("vy_km_s", 7.5)),
        vz_km_s=float(data.get("vz_km_s", 0.0)),
        dry_mass_kg=float(data.get("dry_mass_kg", 850.0)),
        fuel_mass_kg=float(data.get("fuel_mass_kg", 100.0)),
        thrust_n=float(data.get("thrust_n", 1000.0)),
        isp_s=float(data.get("isp_s", 300.0)),
        duration_s=float(data.get("duration_s", 60.0)),
        direction=(float(direction[0]), float(direction[1]), float(direction[2])),
        axes=str(data.get("axes", "VNB")),
        central_body=str(data.get("central_body", "Earth")),
        coordinate_system=str(data.get("coordinate_system", "")),
        epoch=str(data.get("epoch", "01 Jan 2026 00:00:00.000")),
        samples=int(float(data.get("samples", 2))),
        initial_step_s=float(data.get("initial_step_s", 10.0)),
        accuracy=float(data.get("accuracy", 1.0e-10)),
        decrement_mass=bool(data.get("decrement_mass", True)),
    )


def finite_burn_result_to_dict(result: GmatFiniteBurnResult) -> dict[str, object]:
    return {
        "body_id": result.body_id,
        "central_body": result.central_body,
        "coordinate_system": result.coordinate_system,
        "axes": result.axes,
        "duration_s": result.duration_s,
        "thrust_n": result.thrust_n,
        "isp_s": result.isp_s,
        "fuel_used_kg": result.fuel_used_kg,
        "samples": [
            {
                "t_s": sample.t_s,
                "x_km": sample.x_km,
                "y_km": sample.y_km,
                "z_km": sample.z_km,
                "vx_km_s": sample.vx_km_s,
                "vy_km_s": sample.vy_km_s,
                "vz_km_s": sample.vz_km_s,
                "mass_kg": sample.mass_kg,
            }
            for sample in result.samples
        ],
    }


def finite_burn_result_from_dict(data: dict[str, object]) -> GmatFiniteBurnResult:
    raw_samples = data.get("samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        raise GMATManeuverError("GMAT finite burn result has no samples")
    samples: list[GmatFiniteBurnSample] = []
    for raw_sample in raw_samples:
        if not isinstance(raw_sample, dict):
            raise GMATManeuverError("GMAT finite burn sample must be an object")
        samples.append(
            GmatFiniteBurnSample(
                t_s=float(raw_sample.get("t_s", 0.0)),
                x_km=float(raw_sample.get("x_km", 0.0)),
                y_km=float(raw_sample.get("y_km", 0.0)),
                z_km=float(raw_sample.get("z_km", 0.0)),
                vx_km_s=float(raw_sample.get("vx_km_s", 0.0)),
                vy_km_s=float(raw_sample.get("vy_km_s", 0.0)),
                vz_km_s=float(raw_sample.get("vz_km_s", 0.0)),
                mass_kg=float(raw_sample.get("mass_kg", 0.0)),
            )
        )
    return GmatFiniteBurnResult(
        body_id=str(data.get("body_id", "CDE2BurnSat")),
        central_body=str(data.get("central_body", "Earth")),
        coordinate_system=str(data.get("coordinate_system", "")),
        axes=str(data.get("axes", "VNB")),
        duration_s=float(data.get("duration_s", samples[-1].t_s)),
        thrust_n=float(data.get("thrust_n", 0.0)),
        isp_s=float(data.get("isp_s", 0.0)),
        fuel_used_kg=float(data.get("fuel_used_kg", 0.0)),
        samples=samples,
    )


def _read_subprocess_response(output_path: str, stdout_text: str) -> dict[str, object]:
    text = ""
    try:
        text = Path(output_path).read_text(encoding="utf-8").strip()
    except OSError:
        pass
    if not text:
        text = stdout_text.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
    return {}


def _subprocess_error_message(
    returncode: int,
    data: dict[str, object],
    stderr_text: str,
    stdout_text: str,
) -> str:
    if data.get("error"):
        detail = str(data["error"])
    else:
        detail = (stderr_text or stdout_text or "").strip()
    if detail:
        detail = detail[-2000:]
        return f"GMAT finite burn subprocess failed with exit code {returncode}: {detail}"
    return f"GMAT finite burn subprocess failed with exit code {returncode}"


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

    tank_name = "CDE2Fuel"
    thruster_name = "CDE2Thruster"
    burn_name = "CDE2FiniteBurn"

    tank = gmat.Construct("ChemicalTank", tank_name)
    tank.SetField("FuelMass", request.fuel_mass_kg)

    thruster_specs = _gmat_thruster_specs(thruster_name, direction, request.thrust_n, request.isp_s)
    thruster_list = "{" + ", ".join(spec.name for spec in thruster_specs) + "}"
    for spec in thruster_specs:
        thruster = gmat.Construct("ChemicalThruster", spec.name)
        thruster.SetField("CoordinateSystem", "Local")
        thruster.SetField("Origin", central_body)
        thruster.SetField("Axes", request.axes)
        thruster.SetField("ThrustDirection1", spec.direction[0])
        thruster.SetField("ThrustDirection2", spec.direction[1])
        thruster.SetField("ThrustDirection3", spec.direction[2])
        thruster.SetField("DutyCycle", 1.0)
        thruster.SetField("ThrustScaleFactor", 1.0)
        thruster.SetField("DecrementMass", bool(request.decrement_mass))
        thruster.SetField("Tank", f"{{{tank_name}}}")
        thruster.SetField("GravitationalAccel", 9.81)
        for index in range(1, 17):
            thruster.SetField(f"C{index}", spec.thrust_n if index == 1 else 0.0)
            thruster.SetField(f"K{index}", spec.isp_s if index == 1 else 0.0)

    sat.SetField("Tanks", f"{{{tank_name}}}")
    sat.SetField("Thrusters", thruster_list)

    gmat.Initialize()

    burn = gmat.Construct("FiniteBurn", burn_name)
    burn.SetField("Thrusters", thruster_list)
    burn.SetField("ThrottleLogicAlgorithm", "MaxNumberOfThrusters")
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
    initial_mass = _total_mass(sat, request)

    for spec in thruster_specs:
        thruster_ref = sat.GetRefObject(gmat.THRUSTER, spec.name)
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
    if request.axes not in ALLOWED_THRUSTER_AXES:
        allowed = ", ".join(sorted(ALLOWED_THRUSTER_AXES))
        raise GMATManeuverError(f"axes must be one of: {allowed}")
    _validate_local_axes_geometry(request)
    required_fuel = finite_burn_required_fuel_kg(request)
    if request.fuel_mass_kg + 1.0e-9 < required_fuel:
        raise GMATManeuverError(
            "insufficient fuel for finite burn: "
            f"need {required_fuel:.9g} kg, available {request.fuel_mass_kg:.9g} kg"
        )


def finite_burn_required_fuel_kg(request: GmatFiniteBurnRequest) -> float:
    return float(request.thrust_n) * float(request.duration_s) / (float(request.isp_s) * STANDARD_GRAVITY_M_S2)


def _validate_local_axes_geometry(request: GmatFiniteBurnRequest) -> None:
    if request.axes not in {"VNB", "LVLH"}:
        return
    r = (float(request.x_km), float(request.y_km), float(request.z_km))
    v = (float(request.vx_km_s), float(request.vy_km_s), float(request.vz_km_s))
    r_norm = _vector_norm(r)
    v_norm = _vector_norm(v)
    h_norm = _vector_norm(_cross(r, v))
    if r_norm <= 1.0e-9:
        raise GMATManeuverError(f"{request.axes} axes require a non-zero central-body-relative position")
    if v_norm <= 1.0e-12:
        raise GMATManeuverError(f"{request.axes} axes require a non-zero central-body-relative velocity")
    if h_norm <= max(1.0e-12, r_norm * v_norm * 1.0e-12):
        raise GMATManeuverError(f"{request.axes} axes are undefined when position and velocity are parallel")


def _unit_vector(values: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = (float(values[0]), float(values[1]), float(values[2]))
    mag = math.sqrt(x * x + y * y + z * z)
    if not math.isfinite(mag) or mag <= 0.0:
        raise GMATManeuverError("direction must be non-zero")
    return x / mag, y / mag, z / mag


def _gmat_thruster_specs(
    base_name: str,
    direction: tuple[float, float, float],
    thrust_n: float,
    isp_s: float,
) -> list[_GmatThrusterSpec]:
    lateral = math.hypot(direction[0], direction[2])
    if abs(direction[1]) < 1.0e-12 or lateral >= GMAT_THRUSTER_Y_SINGULAR_TOL:
        return [_GmatThrusterSpec(base_name, direction, float(thrust_n), float(isp_s))]

    offset = _perpendicular_unit(direction)
    eps = GMAT_THRUSTER_Y_SURROGATE_EPS
    scale = math.sqrt(1.0 + eps * eps)
    # GMAT R2026a fails ChemicalThruster initialization for local +/-Y
    # directions. These paired thrusters cancel their offset components.
    return [
        _GmatThrusterSpec(
            f"{base_name}A",
            (
                direction[0] + eps * offset[0],
                direction[1] + eps * offset[1],
                direction[2] + eps * offset[2],
            ),
            float(thrust_n) * scale * 0.5,
            float(isp_s) * scale,
        ),
        _GmatThrusterSpec(
            f"{base_name}B",
            (
                direction[0] - eps * offset[0],
                direction[1] - eps * offset[1],
                direction[2] - eps * offset[2],
            ),
            float(thrust_n) * scale * 0.5,
            float(isp_s) * scale,
        ),
    ]


def _perpendicular_unit(direction: tuple[float, float, float]) -> tuple[float, float, float]:
    offset = _cross(direction, (1.0, 0.0, 0.0))
    norm = _vector_norm(offset)
    if norm <= 1.0e-12:
        offset = _cross(direction, (0.0, 0.0, 1.0))
        norm = _vector_norm(offset)
    if norm <= 1.0e-12:
        raise GMATManeuverError("direction surrogate could not be constructed")
    return offset[0] / norm, offset[1] / norm, offset[2] / norm


def _vector_norm(values: tuple[float, float, float]) -> float:
    return math.sqrt(sum(value * value for value in values))


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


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


def _write_cli_response(response: dict[str, object], output_path: str) -> None:
    text = json.dumps(response, separators=(",", ":"))
    if output_path:
        Path(output_path).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def _run_finite_burn_json_cli(args: argparse.Namespace) -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        request_data = payload.get("request", payload)
        if not isinstance(request_data, dict):
            raise GMATManeuverError("request must be an object")
        request = finite_burn_request_from_dict(request_data)
        gmat_dir = payload.get("gmat_dir", DEFAULT_GMAT_DIR)
        result = plan_finite_burn(request, gmat_dir=gmat_dir)
        _write_cli_response({"ok": True, "result": finite_burn_result_to_dict(result)}, args.output)
        return 0
    except Exception as exc:
        _write_cli_response({"ok": False, "error": str(exc)}, args.output)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GMAT finite-burn helper utilities.")
    subparsers = parser.add_subparsers(dest="command")
    burn_parser = subparsers.add_parser("finite-burn-json", help="Run one finite burn from stdin JSON.")
    burn_parser.add_argument("--output", default="", help="Optional JSON output path.")
    args = parser.parse_args(argv)
    if args.command == "finite-burn-json":
        return _run_finite_burn_json_cli(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
