"""Orbital element computation for dashboard frames.

The managed dashboard uses the same installed REBOUND ABI as the flight core.
The Python equations remain an explicit diagnostic reference for compatibility.
"""

from __future__ import annotations

import math
from typing import Any


OrbitValue = float | None


ORBIT_KEYS = (
    "a",
    "e",
    "inc",
    "Omega",
    "omega",
    "f",
    "P",
    "n",
    "h",
    "d",
    "v",
    "rhill",
    "r_peri",
    "r_apo",
)


def compute_orbital_elements(
    G: float,
    bodies: list[dict[str, Any]],
    primary_index: int = 0,
) -> list[dict[str, OrbitValue]]:
    """Compute classical orbital elements for each body relative to a primary."""
    if not bodies:
        return []
    from cde2.maneuvers.native import enabled
    if enabled():
        from .native import compute_frame
        return compute_frame(bodies, G, primary_index=primary_index, flags=1)[0]
    if primary_index < 0 or primary_index >= len(bodies):
        primary_index = 0

    primary = bodies[primary_index]
    results: list[dict[str, float]] = []
    for i, body in enumerate(bodies):
        if i == primary_index:
            results.append(_primary_orbit())
        else:
            results.append(_orbit_for_body(G, body, primary))
    return results


def _orbit_for_body(G: float, body: dict[str, Any], primary: dict[str, Any]) -> dict[str, OrbitValue]:
    try:
        px, py, pz = _vec(primary, "x", "y", "z")
        pvx, pvy, pvz = _vec(primary, "vx", "vy", "vz")
        bx, by, bz = _vec(body, "x", "y", "z")
        bvx, bvy, bvz = _vec(body, "vx", "vy", "vz")

        r = (bx - px, by - py, bz - pz)
        v = (bvx - pvx, bvy - pvy, bvz - pvz)
        rmag = _norm(r)
        vmag = _norm(v)
        primary_mass = max(0.0, _float(primary.get("m")))
        body_mass = max(0.0, _float(body.get("m")))
        mu = _float(G) * (primary_mass + body_mass)
        if rmag <= 0.0 or mu <= 0.0:
            return _nan_orbit()

        hvec = _cross(r, v)
        hmag = _norm(hvec)
        if hmag <= 0.0:
            return _nan_orbit()

        nvec = (-hvec[1], hvec[0], 0.0)
        nmag = _norm(nvec)

        evec = _sub(_scale(_cross(v, hvec), 1.0 / mu), _scale(r, 1.0 / rmag))
        ecc = _norm(evec)
        energy = 0.5 * vmag * vmag - mu / rmag
        semi_major = -mu / (2.0 * energy) if abs(energy) > 1e-30 else math.inf

        inc = _safe_acos(hvec[2] / hmag)
        Omega = _normalize_angle(math.atan2(nvec[1], nvec[0])) if nmag > 0.0 else 0.0

        if nmag > 0.0 and ecc > 1e-15:
            omega = _safe_acos(_dot(nvec, evec) / (nmag * ecc))
            if evec[2] < 0.0:
                omega = 2.0 * math.pi - omega
        else:
            omega = 0.0

        if ecc > 1e-15:
            true_anomaly = _safe_acos(_dot(evec, r) / (ecc * rmag))
            if _dot(r, v) < 0.0:
                true_anomaly = 2.0 * math.pi - true_anomaly
        elif nmag > 0.0:
            true_anomaly = _safe_acos(_dot(nvec, r) / (nmag * rmag))
            if r[2] < 0.0:
                true_anomaly = 2.0 * math.pi - true_anomaly
        else:
            true_anomaly = _normalize_angle(math.atan2(r[1], r[0]))

        if math.isfinite(semi_major) and semi_major > 0.0:
            mean_motion = math.sqrt(mu / (semi_major * semi_major * semi_major))
            period = 2.0 * math.pi / mean_motion if mean_motion > 0.0 else None
            r_peri = semi_major * (1.0 - ecc)
            r_apo = semi_major * (1.0 + ecc) if ecc < 1.0 else 0.0
        else:
            mean_motion = 0.0
            period = None
            r_peri = 0.0
            r_apo = 0.0

        rhill = 0.0
        if math.isfinite(semi_major) and semi_major > 0.0 and primary_mass > 0.0 and body_mass > 0.0:
            rhill = semi_major * (body_mass / (3.0 * primary_mass)) ** (1.0 / 3.0)

        return {
            "a": semi_major,
            "e": ecc,
            "inc": inc,
            "Omega": Omega,
            "omega": omega,
            "f": true_anomaly,
            "P": period,
            "n": mean_motion,
            "h": hmag,
            "d": rmag,
            "v": vmag,
            "rhill": rhill,
            "r_peri": r_peri,
            "r_apo": r_apo,
        }
    except Exception:
        return _nan_orbit()


def _primary_orbit() -> dict[str, OrbitValue]:
    return {key: 0.0 for key in ORBIT_KEYS}


def _nan_orbit() -> dict[str, OrbitValue]:
    return {key: None for key in ORBIT_KEYS}


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _vec(item: dict[str, Any], x: str, y: str, z: str) -> tuple[float, float, float]:
    return (_float(item.get(x)), _float(item.get(y)), _float(item.get(z)))


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: tuple[float, float, float]) -> float:
    return math.sqrt(_dot(a, a))


def _scale(a: tuple[float, float, float], scale: float) -> tuple[float, float, float]:
    return (a[0] * scale, a[1] * scale, a[2] * scale)


def _sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _safe_acos(value: float) -> float:
    return math.acos(max(-1.0, min(1.0, value)))


def _normalize_angle(value: float) -> float:
    return value % (2.0 * math.pi)
