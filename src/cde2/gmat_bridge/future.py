"""GMAT-backed future trajectory prediction helpers.

This module intentionally stays independent of REBOUND. Callers pass
central-body-relative Cartesian states in GMAT units: km and km/s.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _default_gmat_dir() -> Path:
    configured = os.environ.get("CDE2_GMAT_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser().resolve(strict=False)
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data).expanduser() / "CDE2" / "gmat" / "R2026a"
    # Direct GMAT loading is Windows-worker-only.  Keep the fallback outside
    # source trees even when this module is imported for protocol tests in WSL.
    return Path.home() / ".local" / "share" / "cde2" / "gmat" / "R2026a"


DEFAULT_GMAT_DIR = _default_gmat_dir()

_GMAT_LOCK = threading.Lock()
_GMAT_MODULE: Any | None = None
_GMAT_SETUP_DIR: Path | None = None


class GMATFutureError(RuntimeError):
    """Raised when GMAT cannot produce a prediction packet."""


@dataclass(frozen=True)
class GmatInitialState:
    source_index: int
    body_id: str
    x_km: float
    y_km: float
    z_km: float
    vx_km_s: float
    vy_km_s: float
    vz_km_s: float
    mass_kg: float = 1000.0


def predict_point_mass_relative(
    states: list[GmatInitialState],
    horizon: float,
    samples: int,
    *,
    gmat_dir: str | Path = DEFAULT_GMAT_DIR,
    central_body: str = "Earth",
    coordinate_system: str = "",
    epoch: str,
    initial_step: float = 60.0,
    accuracy: float = 1.0e-10,
) -> dict[int, list[tuple[float, float, float]]]:
    """Propagate independent spacecraft states with GMAT.

    Returns source_index -> relative position samples in km. The sample cadence
    is uniform over [0, horizon].
    """

    if horizon <= 0.0:
        return {}
    if samples < 2:
        raise GMATFutureError("GMAT future prediction requires at least 2 samples")
    if not states:
        raise GMATFutureError("No GMAT prediction states were provided")

    with _GMAT_LOCK:
        gmat = _load_gmat(gmat_dir)
        _clear_gmat(gmat)
        try:
            return _predict_with_loaded_gmat(
                gmat,
                states,
                horizon,
                samples,
                central_body=central_body,
                coordinate_system=coordinate_system,
                epoch=epoch,
                initial_step=initial_step,
                accuracy=accuracy,
            )
        except Exception as exc:
            raise GMATFutureError(str(exc)) from exc


def _predict_with_loaded_gmat(
    gmat: Any,
    states: list[GmatInitialState],
    horizon: float,
    samples: int,
    *,
    central_body: str,
    coordinate_system: str,
    epoch: str,
    initial_step: float,
    accuracy: float,
) -> dict[int, list[tuple[float, float, float]]]:
    central_body = normalize_gmat_body_name(central_body)
    coordinate_system = coordinate_system.strip() or default_coordinate_system(central_body)

    if coordinate_system.startswith("CDE2"):
        gmat.Construct("CoordinateSystem", coordinate_system, central_body, "BodyInertial")

    spacecraft = []
    for n, state in enumerate(states):
        sat = gmat.Construct("Spacecraft", f"CDE2Future{n}")
        sat.SetField("DateFormat", "UTCGregorian")
        sat.SetField("Epoch", epoch)
        sat.SetField("CoordinateSystem", coordinate_system)
        sat.SetField("DisplayStateType", "Cartesian")
        sat.SetField("X", state.x_km)
        sat.SetField("Y", state.y_km)
        sat.SetField("Z", state.z_km)
        sat.SetField("VX", state.vx_km_s)
        sat.SetField("VY", state.vy_km_s)
        sat.SetField("VZ", state.vz_km_s)
        sat.SetField("DryMass", max(1.0, float(state.mass_kg or 1.0)))
        spacecraft.append(sat)

    force_model = gmat.Construct("ForceModel", "CDE2FutureForceModel")
    force_model.SetField("CentralBody", central_body)
    point_mass = gmat.Construct("PointMassForce", f"{central_body}PointMass")
    point_mass.SetField("BodyName", central_body)
    force_model.AddForce(point_mass)

    propagator = gmat.Construct("Propagator", "CDE2FuturePropagator")
    integrator = gmat.Construct("PrinceDormand78", "CDE2FutureIntegrator")
    propagator.SetReference(integrator)
    propagator.SetReference(force_model)
    propagator.SetField("InitialStepSize", max(1.0e-6, float(initial_step)))
    propagator.SetField("Accuracy", max(1.0e-14, float(accuracy)))
    propagator.SetField("MinStep", 0.0)

    gmat.Initialize()
    for sat in spacecraft:
        propagator.AddPropObject(sat)
    propagator.PrepareInternals()
    integrator = propagator.GetPropagator()

    dt = horizon / (samples - 1)
    out: dict[int, list[tuple[float, float, float]]] = {
        state.source_index: [] for state in states
    }
    for step in range(samples):
        if step > 0:
            integrator.Step(dt)
        flat_state = list(integrator.GetState())
        for n, state in enumerate(states):
            base = n * 6
            out[state.source_index].append(
                (
                    float(flat_state[base]),
                    float(flat_state[base + 1]),
                    float(flat_state[base + 2]),
                )
            )
    return out


def _load_gmat(gmat_dir: str | Path) -> Any:
    global _GMAT_MODULE, _GMAT_SETUP_DIR
    gmat_dir = Path(gmat_dir).resolve()
    if _GMAT_MODULE is not None and _GMAT_SETUP_DIR == gmat_dir:
        return _GMAT_MODULE

    startup = prepare_gmat_runtime(gmat_dir)
    bin_dir = gmat_dir / "bin"

    sys.path.insert(0, str(bin_dir))
    import gmatpy as gmat  # type: ignore

    gmat.Setup(str(startup))
    _GMAT_MODULE = gmat
    _GMAT_SETUP_DIR = gmat_dir
    return gmat


def prepare_gmat_runtime(gmat_dir: str | Path) -> Path:
    """Validate a Windows GMAT R2026a tree and regenerate its API startup file.

    ``api_startup_file.txt`` embeds absolute paths, so existence alone is not
    sufficient after moving a checkout. The worker rebuilds it before the
    engine imports ``gmatpy`` and then verifies it names the current GMAT root.
    """

    root = Path(gmat_dir).resolve()
    bin_dir = root / "bin"
    required = (
        bin_dir / "GMAT.exe",
        bin_dir / "GmatConsole.exe",
        bin_dir / "gmat_startup_file.txt",
        bin_dir / "gmatpy" / "_py311" / "_gmat_py.pyd",
        bin_dir / "libGmatBase.dll",
        bin_dir / "libGmatUtil.dll",
    )
    missing = [path for path in required if not path.is_file()]
    if missing:
        joined = ", ".join(str(path) for path in missing)
        raise GMATFutureError(f"GMAT runtime is incomplete; missing: {joined}")

    builder = root / "api" / "BuildApiStartupFile.py"
    if not builder.is_file():
        raise GMATFutureError(f"GMAT API startup builder not found: {builder}")
    try:
        subprocess.run([sys.executable, str(builder)], cwd=builder.parent, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise GMATFutureError(f"could not regenerate GMAT API startup file with {builder}") from exc

    startup = bin_dir / "api_startup_file.txt"
    if not startup.is_file():
        raise GMATFutureError(f"GMAT API startup file was not created: {startup}")
    try:
        startup_text = startup.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise GMATFutureError(f"could not read GMAT API startup file: {startup}") from exc
    normalized_text = startup_text.replace("\\", "/").casefold()
    normalized_root = str(root).replace("\\", "/").rstrip("/").casefold() + "/"
    if normalized_root not in normalized_text:
        raise GMATFutureError(
            f"GMAT API startup file does not reference the current runtime root: {root}"
        )
    return startup


def _clear_gmat(gmat: Any) -> None:
    for scope in ("SimData", "GDS"):
        try:
            gmat.Clear(scope)
        except Exception:
            pass


def normalize_gmat_body_name(value: str) -> str:
    key = value.strip().lower().replace("_", " ")
    mapping = {
        "sun": "Sun",
        "mercury": "Mercury",
        "venus": "Venus",
        "earth": "Earth",
        "moon": "Luna",
        "luna": "Luna",
        "mars": "Mars",
        "jupiter": "Jupiter",
        "saturn": "Saturn",
        "uranus": "Uranus",
        "neptune": "Neptune",
        "pluto": "Pluto",
    }
    return mapping.get(key, value.strip() or "Earth")


def default_coordinate_system(central_body: str) -> str:
    if central_body == "Earth":
        return "EarthMJ2000Eq"
    if central_body == "Luna":
        return "CDE2LunaInertial"
    return f"CDE2{central_body}Inertial"
