"""Portable SI maneuver definitions. Parsing never changes live flight state."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

SCHEMA = "cde2.maneuver-plan.v1"
G0 = 9.80665
MAX_SEGMENTS = 128
MAX_KEYS = 256
Vec = tuple[float, float, float]


class ManeuverError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def number(value: Any, name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ManeuverError("invalid_plan", f"{name} must be a finite number")
    value = float(value)
    if minimum is not None and value < minimum:
        raise ManeuverError("invalid_plan", f"{name} must be >= {minimum:g}")
    return value


def identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[\w.:-]{1,128}", value):
        raise ManeuverError("invalid_plan", f"{name} must be a stable identifier (1-128 characters)")
    return value


def vec(value: Any, name: str = "vector") -> Vec:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ManeuverError("invalid_plan", f"{name} requires three components")
    return tuple(number(v, name) for v in value)  # type: ignore[return-value]


def add(a: Vec, b: Vec) -> Vec:
    return tuple(x + y for x, y in zip(a, b))  # type: ignore[return-value]


def scale(a: Vec, k: float) -> Vec:
    return tuple(x * k for x in a)  # type: ignore[return-value]


def cross(a: Vec, b: Vec) -> Vec:
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def dot(a: Vec, b: Vec) -> float:
    return sum(x*y for x, y in zip(a, b))


def norm(a: Vec) -> float:
    return math.hypot(*a)


def unit(a: Vec) -> Vec:
    length = norm(a)
    if length <= 1e-14 or not math.isfinite(length):
        raise ManeuverError("undefined_direction", "Direction or orbital reference axes are undefined")
    return scale(a, 1.0 / length)


def slerp(a: Vec, b: Vec, f: float) -> Vec:
    cosine = max(-1.0, min(1.0, dot(a, b)))
    if cosine < -1.0 + 1e-10:
        raise ManeuverError("ambiguous_direction", "Opposite direction keys require an intermediate key")
    if cosine > 1.0 - 1e-10:
        return unit(add(scale(a, 1-f), scale(b, f)))
    angle = math.acos(cosine)
    return add(scale(a, math.sin((1-f)*angle)/math.sin(angle)), scale(b, math.sin(f*angle)/math.sin(angle)))


def orbital_basis(r: Vec, v: Vec, frame: str) -> tuple[Vec, Vec, Vec]:
    radial, normal = unit(r), unit(cross(r, v))
    if frame == "RTN":
        return radial, unit(cross(normal, radial)), normal
    velocity = unit(v)
    return velocity, normal, unit(cross(velocity, normal))


@dataclass(frozen=True)
class Units:
    meters_per_unit: float
    frame: str = "simulation_inertial"

    @classmethod
    def from_metadata(cls, metadata: dict[str, Any], override: str = "auto") -> "Units":
        values = metadata.get("units") or {}
        if not isinstance(values, dict):
            raise ManeuverError("units_required", "Physical units must be specified as scene metadata")
        length = values.get("position", "") if isinstance(values, dict) else ""
        if override != "auto" and length and override != length:
            raise ManeuverError("units_conflict", "Explicit input units conflict with scene metadata")
        length = length or (override if override != "auto" else "")
        factors = {"cm": .01, "m": 1.0, "km": 1000.0}
        if length not in factors:
            raise ManeuverError("units_required", "Set physical scene units (cm, m or km) before planning a maneuver")
        if values.get("velocity", f"{length}/s") != f"{length}/s" or values.get("mass", "kg") != "kg" or values.get("time", "s") != "s":
            raise ManeuverError("unsupported_units", "Maneuvers require seconds, kilograms and matching position/velocity units")
        return cls(factors[length], str(metadata.get("frame") or "simulation_inertial"))


@dataclass(frozen=True)
class Direction:
    mode: str
    frame: str = "inertial"
    reference_body_id: str = ""
    vector: Vec = (1.0, 0.0, 0.0)
    point_m: Vec = (0.0, 0.0, 0.0)
    keys: tuple[tuple[float, Vec], ...] = ()

    def at(self, elapsed: float, position: Vec, velocity: Vec, reference: tuple[Vec, Vec] | None) -> Vec:
        if self.mode == "target":
            return unit(add(self.point_m, scale(position, -1)))
        result = self.vector
        if self.mode == "curve":
            result = self.keys[-1][1]
            if elapsed <= self.keys[0][0]:
                result = self.keys[0][1]
            else:
                for (t0, a), (t1, b) in zip(self.keys, self.keys[1:]):
                    if elapsed <= t1:
                        result = slerp(a, b, (elapsed-t0)/(t1-t0))
                        break
        if self.frame != "inertial":
            if reference is None:
                raise ManeuverError("reference_missing", f"Reference body {self.reference_body_id!r} is unavailable")
            basis = orbital_basis(add(position, scale(reference[0], -1)), add(velocity, scale(reference[1], -1)), self.frame)
            result = add(add(scale(basis[0], result[0]), scale(basis[1], result[1])), scale(basis[2], result[2]))
        return unit(result)

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode, "frame": self.frame, "reference_body_id": self.reference_body_id,
                "vector": self.vector, "point_m": self.point_m,
                "keys": [{"t_s": t, "vector": list(v)} for t, v in self.keys]}


@dataclass(frozen=True)
class Segment:
    id: str
    kind: str
    start_s: float
    duration_s: float
    isp_s: float
    direction: Direction
    thrust_curve: tuple[tuple[float, float], ...] = ()
    delta_v_m_s: float = 0.0

    @property
    def end_s(self) -> float:
        return self.start_s + self.duration_s

    def elapsed_at(self, now: float, epoch: float) -> float:
        if now >= epoch + self.end_s:
            return self.duration_s
        return max(0.0, now - (epoch + self.start_s))

    def thrust(self, elapsed: float) -> float:
        if not self.thrust_curve:
            return 0.0
        elapsed = max(0.0, min(elapsed, self.duration_s))
        for (t0, a), (t1, b) in zip(self.thrust_curve, self.thrust_curve[1:]):
            if elapsed <= t1:
                return a + (b-a)*(elapsed-t0)/(t1-t0)
        return self.thrust_curve[-1][1]

    def impulse_ns(self, elapsed: float) -> float:
        elapsed = max(0.0, min(elapsed, self.duration_s))
        result = 0.0
        for (t0, a), (t1, b) in zip(self.thrust_curve, self.thrust_curve[1:]):
            if elapsed <= t0:
                break
            dt = min(t1, elapsed)-t0
            result += a*dt + .5*(b-a)*dt*dt/(t1-t0)
        return result

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "start_s": self.start_s,
                "duration_s": self.duration_s, "isp_s": self.isp_s, "direction": self.direction.to_dict(),
                "thrust_curve": [{"t_s": t, "thrust_n": v} for t, v in self.thrust_curve], "delta_v_m_s": self.delta_v_m_s}


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    revision: int
    body_id: str
    segments: tuple[Segment, ...]
    scene_frame: str = "simulation_inertial"

    def __deepcopy__(self, memo):
        # Segments, directions and their tuple-valued curves are immutable.
        return self

    @property
    def duration_s(self) -> float:
        return max(s.end_s for s in self.segments)

    def to_dict(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "id": self.id, "name": self.name, "revision": self.revision,
                "body_id": self.body_id, "scene_frame": self.scene_frame, "segments": [s.to_dict() for s in self.segments]}

    def fuel_used(self, fuel: float, dry: float, elapsed: float = math.inf) -> float:
        return self.fuel_used_at(fuel, dry, elapsed, 0.0)

    def validate_times(self, epoch: float) -> None:
        previous_end = 0.0
        for segment in self.segments:
            start = epoch + segment.start_s
            if not math.isfinite(epoch + segment.end_s) or (
                    segment.start_s > previous_end and start <= epoch + previous_end):
                raise ManeuverError("time_precision", "Segment boundaries cannot be represented at this plan epoch")
            offsets = {t for t, _ in segment.thrust_curve}
            offsets.update(t for t, _ in segment.direction.keys)
            offsets.add(segment.duration_s)
            previous = start
            for offset in sorted(offsets - {0.0}):
                boundary = epoch + (segment.start_s + offset)
                if boundary <= previous:
                    raise ManeuverError("time_precision", "Distinct maneuver times coincide at this plan epoch")
                previous = boundary
            previous_end = segment.end_s

    def fuel_used_at(self, fuel: float, dry: float, now: float, epoch: float, *, left: bool = False) -> float:
        mass = dry + fuel
        for segment in self.segments:
            start = epoch + segment.start_s
            if now < start or (left and now == start):
                break
            if segment.kind == "impulse":
                mass *= math.exp(-segment.delta_v_m_s/(segment.isp_s*G0))
            else:
                mass -= segment.impulse_ns(segment.elapsed_at(now, epoch))/(segment.isp_s*G0)
            if mass < dry - 1e-9:
                raise ManeuverError("insufficient_fuel", "The complete plan exceeds the available propellant")
        return min(fuel, max(0.0, dry+fuel-mass))


def _keys(data: Any, duration: float, *, direction: bool) -> tuple:
    if not isinstance(data, (tuple, list)) or not 2 <= len(data) <= MAX_KEYS:
        raise ManeuverError("invalid_plan", f"A curve requires 2-{MAX_KEYS} keys")
    result = []
    for key in data:
        if not isinstance(key, dict):
            raise ManeuverError("invalid_plan", "Curve keys must be objects")
        t = number(key.get("t_s"), "key.t_s", minimum=0)
        value = unit(vec(key.get("vector"))) if direction else number(key.get("thrust_n"), "thrust_n", minimum=0)
        if t > duration or (result and t <= result[-1][0]):
            raise ManeuverError("invalid_plan", "Curve key times must increase within the segment duration")
        if direction and result:
            slerp(result[-1][1], value, .5)
        result.append((t, value))
    if result[0][0] != 0 or result[-1][0] != duration:
        raise ManeuverError("invalid_plan", "Curve keys must include zero and the segment duration")
    return tuple(result)


def parse_plan(data: Any) -> Plan:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ManeuverError("unsupported_schema", f"Expected {SCHEMA}")
    revision = data.get("revision", 1)
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ManeuverError("invalid_plan", "revision must be a positive integer")
    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list) or not 1 <= len(raw_segments) <= MAX_SEGMENTS:
        raise ManeuverError("invalid_plan", f"A plan requires 1-{MAX_SEGMENTS} segments")
    segments: list[Segment] = []
    ids: set[str] = set()
    for raw in raw_segments:
        if not isinstance(raw, dict):
            raise ManeuverError("invalid_plan", "Segments must be objects")
        sid = identifier(raw.get("id"), "segment.id")
        if sid in ids:
            raise ManeuverError("invalid_plan", "Segment IDs must be unique")
        ids.add(sid)
        kind = raw.get("kind")
        if kind not in {"burn", "impulse"}:
            raise ManeuverError("invalid_plan", "Segment kind must be burn or impulse")
        duration = number(raw.get("duration_s", 0), "duration_s", minimum=0)
        if (kind == "burn" and duration <= 0) or (kind == "impulse" and duration != 0):
            raise ManeuverError("invalid_plan", "Burns need positive duration; impulses have zero duration")
        start = number(raw.get("start_s"), "start_s", minimum=0)
        isp = number(raw.get("isp_s"), "isp_s", minimum=1e-12)
        d = raw.get("direction")
        if not isinstance(d, dict) or d.get("mode") not in {"frame", "vector", "target", "curve"}:
            raise ManeuverError("invalid_plan", "A direction mode is required")
        mode = d["mode"]
        frame = str(d.get("frame", "inertial"))
        if frame not in {"inertial", "RTN", "VNB"} or (mode == "frame" and frame == "inertial") or (mode in {"vector", "target"} and frame != "inertial"):
            raise ManeuverError("invalid_plan", "Direction mode and reference frame do not match")
        reference = identifier(d.get("reference_body_id"), "reference_body_id") if frame != "inertial" else ""
        if reference == data.get("body_id"):
            raise ManeuverError("invalid_plan", "A spacecraft cannot be its own orbital reference")
        if mode == "curve" and kind == "impulse":
            raise ManeuverError("invalid_plan", "Direction curves require a finite burn")
        direction = Direction(mode, frame, reference,
                              unit(vec(d.get("vector", [1, 0, 0]))) if mode != "target" else (1.0, 0.0, 0.0),
                              vec(d.get("point_m", [0, 0, 0])),
                              _keys(d.get("keys"), duration, direction=True) if mode == "curve" else ())
        segment = Segment(sid, kind, start, duration, isp, direction,
                          _keys(raw.get("thrust_curve"), duration, direction=False) if kind == "burn" else (),
                          number(raw.get("delta_v_m_s", 0), "delta_v_m_s", minimum=0))
        if segments and (start < segments[-1].end_s or (start == segments[-1].start_s and segments[-1].kind == "impulse" and kind == "impulse")):
            raise ManeuverError("overlapping_segments", "Segments must be ordered without overlaps or simultaneous impulses")
        segments.append(segment)
    name = data.get("name", "Maneuver plan")
    if not isinstance(name, str) or len(name) > 200:
        raise ManeuverError("invalid_plan", "Plan name must be at most 200 characters")
    return Plan(identifier(data.get("id"), "plan.id"), name, revision,
                identifier(data.get("body_id"), "body_id"), tuple(segments), str(data.get("scene_frame") or "simulation_inertial"))
