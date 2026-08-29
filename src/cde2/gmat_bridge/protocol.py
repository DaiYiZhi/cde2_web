"""Strict, cross-platform wire protocol for the CDE2 GMAT bridge.

The protocol module is intentionally safe to import on Linux and on machines
without a GMAT installation.  It validates every value before the Windows
engine process receives it and never imports ``gmatpy``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Sequence

from cde2.gmat_bridge.future import GmatInitialState, default_coordinate_system, normalize_gmat_body_name
from cde2.gmat_bridge.maneuver import (
    ALLOWED_THRUSTER_AXES,
    GMATManeuverError,
    GmatFiniteBurnRequest,
    GmatFiniteBurnResult,
    finite_burn_request_to_dict,
    finite_burn_result_from_dict,
    finite_burn_result_to_dict,
    _validate_request as _validate_existing_finite_burn_request,
)


API_PREFIX = "/api/gmat/v1"
AUTH_HEADER = "X-CDE2-GMAT-Token"
PROTOCOL_VERSION = "1"

FUTURE_REQUEST_SCHEMA = "cde2.gmat.future-prediction.request.v1"
FUTURE_RESULT_SCHEMA = "cde2.gmat.future-prediction.result.v1"
FINITE_BURN_REQUEST_SCHEMA = "cde2.gmat.finite-burn.request.v1"
FINITE_BURN_RESULT_SCHEMA = "cde2.gmat.finite-burn.result.v1"
HEALTH_SCHEMA = "cde2.gmat.health.v1"
VERSION_SCHEMA = "cde2.gmat.version.v1"
ERROR_SCHEMA = "cde2.gmat.error.v1"

CAPABILITIES = ("health", "version", "future_prediction", "finite_burn")

MAX_STATES = 256
MAX_FUTURE_SAMPLES = 2048
MAX_FINITE_BURN_SAMPLES = 4096
# Compatibility alias for callers that used the original future-only limit.
MAX_SAMPLES = MAX_FUTURE_SAMPLES
MAX_TOTAL_POINTS = 100_000
MAX_JSON_BODY_BYTES = 4 * 1024 * 1024
MAX_HORIZON_S = 31_536_000.0
MAX_BODY_ID_LENGTH = 256
MAX_TEXT_LENGTH = 512
MAX_STATE_TOKEN_LENGTH = 4096
MAX_ERROR_MESSAGE_LENGTH = 2_000
MAX_ABS_POSITION_KM = 1.0e15
MAX_ABS_VELOCITY_KM_S = 1.0e9
MAX_MASS_KG = 1.0e30
MAX_THRUST_N = 1.0e30
MAX_ISP_S = 1.0e12

# CPython serializes a finite IEEE-754 double with at most 24 ASCII bytes.
# Keep additional headroom so the admission calculation remains conservative
# if the JSON encoder's representation changes in a future Python release.
_MAX_JSON_NUMBER_BYTES = 32

_UTCGREGORIAN_RE = re.compile(
    r"^(?P<day>\d{1,2})\s+"
    r"(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+"
    r"(?P<year>\d{4})\s+"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2}):(?P<second>\d{2})"
    r"(?:\.(?P<fraction>\d{1,6}))?$",
    re.IGNORECASE,
)
_MONTH_NUMBERS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


class ProtocolError(ValueError):
    """A stable, client-safe protocol or validation failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 422,
        retryable: bool = False,
        details: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable
        self.details = dict(details or {})
        self.request_id = request_id


@dataclass(frozen=True)
class FuturePredictionRequest:
    states: tuple[GmatInitialState, ...]
    horizon_s: float
    samples: int
    central_body: str = "Earth"
    coordinate_system: str = ""
    epoch_utcgregorian: str = ""
    initial_step_s: float = 60.0
    accuracy: float = 1.0e-10
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass(frozen=True)
class FutureBodyPrediction:
    source_index: int
    body_id: str
    points_km: tuple[tuple[float, float, float], ...]


@dataclass(frozen=True)
class FuturePredictionResult:
    request_id: str
    central_body: str
    coordinate_system: str
    epoch_utcgregorian: str
    horizon_s: float
    samples: int
    sample_times_s: tuple[float, ...]
    bodies: tuple[FutureBodyPrediction, ...]

    @property
    def results(self) -> tuple[FutureBodyPrediction, ...]:
        """Typed counterpart of the public ``results`` wire array."""

        return self.bodies

    def as_legacy_points(self) -> dict[int, list[tuple[float, float, float]]]:
        """Return the shape expected by ``predict_point_mass_relative`` callers."""

        return {body.source_index: list(body.points_km) for body in self.bodies}


@dataclass(frozen=True)
class BridgeHealth:
    ready: bool
    state: str
    generation: int
    queue_depth: int
    active_operation: str | None
    capabilities: tuple[str, ...]
    circuit_open_until: float | None = None
    engine_pid: int | None = None
    last_error: str | None = None


@dataclass(frozen=True)
class BridgeVersion:
    protocol_version: str
    worker_version: str
    gmat_release: str
    source_commit: str
    source_digest: str
    python_version: str
    platform: str
    capabilities: tuple[str, ...]

    @property
    def source_revision(self) -> str:
        """Compatibility name for pre-v1 in-process callers.

        The public HTTP field is always ``source_commit``.
        """

        return self.source_commit


def new_request_id() -> str:
    return str(uuid.uuid4())


def canonical_json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError("invalid_json", f"payload is not canonical JSON: {exc}", status=400) from exc


def canonical_request_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _resolved_frame(central_body: str, coordinate_system: str) -> tuple[str, str]:
    resolved_central_body = normalize_gmat_body_name(central_body)
    resolved_coordinate_system = (
        coordinate_system.strip()
        or default_coordinate_system(resolved_central_body)
    )
    return resolved_central_body, resolved_coordinate_system


def validate_future_request(request: FuturePredictionRequest) -> None:
    _request_id(request.request_id, "request_id")
    _text(request.central_body, "central_body", required=True)
    _text(request.coordinate_system, "coordinate_system")
    _utcgregorian(request.epoch_utcgregorian, "epoch_utcgregorian")
    _finite_number(
        request.horizon_s,
        "horizon_s",
        minimum=0.0,
        maximum=MAX_HORIZON_S,
        exclusive_minimum=True,
    )
    samples = _strict_integer(
        request.samples,
        "samples",
        minimum=2,
        maximum=MAX_FUTURE_SAMPLES,
    )
    _finite_number(
        request.initial_step_s,
        "initial_step_s",
        minimum=0.0,
        maximum=MAX_HORIZON_S,
        exclusive_minimum=True,
    )
    _finite_number(request.accuracy, "accuracy", minimum=0.0, maximum=1.0, exclusive_minimum=True)
    if not isinstance(request.states, (tuple, list)):
        raise ProtocolError("invalid_type", "states must be an array", details={"path": "states"})
    if not request.states:
        raise ProtocolError("required", "states must not be empty", details={"path": "states"})
    if len(request.states) > MAX_STATES:
        raise ProtocolError(
            "limit_exceeded",
            f"states exceeds the maximum of {MAX_STATES}",
            details={"path": "states", "maximum": MAX_STATES},
        )
    if len(request.states) * samples > MAX_TOTAL_POINTS:
        raise ProtocolError(
            "limit_exceeded",
            f"states * samples exceeds the maximum of {MAX_TOTAL_POINTS}",
            details={"path": "states", "maximumTotalPoints": MAX_TOTAL_POINTS},
        )
    seen: set[int] = set()
    for index, state in enumerate(request.states):
        if not isinstance(state, GmatInitialState):
            raise ProtocolError(
                "invalid_type",
                "each state must be a GmatInitialState",
                details={"path": f"states[{index}]"},
            )
        _validate_initial_state(state, f"states[{index}]")
        if state.source_index in seen:
            raise ProtocolError(
                "duplicate_source_index",
                f"duplicate source_index {state.source_index}",
                details={"path": f"states[{index}].source_index", "sourceIndex": state.source_index},
            )
        seen.add(state.source_index)
    response_budget = future_response_size_budget(request)
    if response_budget > MAX_JSON_BODY_BYTES:
        raise ProtocolError(
            "limit_exceeded",
            "future response worst-case JSON size exceeds the 4 MiB bridge limit",
            details={
                "path": "states",
                "maximumBytes": MAX_JSON_BODY_BYTES,
                "estimatedBytes": response_budget,
            },
        )


def future_response_size_budget(request: FuturePredictionRequest) -> int:
    """Return a conservative UTF-8 byte ceiling for a future response.

    The calculation is deterministic from validated request metadata and does
    not allocate the requested point arrays.  It uses exact JSON sizes for all
    strings and integers, then budgets 32 bytes for every finite number emitted
    by the engine.  A request admitted under this ceiling therefore cannot
    produce a valid response larger than the shared 4 MiB HTTP body limit.
    """

    central_body, coordinate_system = _resolved_frame(
        request.central_body,
        request.coordinate_system,
    )
    skeleton = {
        "schema": FUTURE_RESULT_SCHEMA,
        "request_id": request.request_id,
        "ok": True,
        "result": {
            "central_body": central_body,
            "coordinate_system": coordinate_system,
            "epoch_utcgregorian": request.epoch_utcgregorian,
            "horizon_s": request.horizon_s,
            "samples": request.samples,
            "sample_times_s": [],
            "results": [
                {
                    "source_index": state.source_index,
                    "body_id": state.body_id,
                    "points_km": [],
                }
                for state in request.states
            ],
        },
    }
    # Replacing [] with n JSON numbers adds n * number_bytes plus n - 1
    # separators.  A point is itself [x,y,z], including two commas.
    samples = int(request.samples)
    number_array_extra = samples * _MAX_JSON_NUMBER_BYTES + samples - 1
    point_bytes = 2 + (3 * _MAX_JSON_NUMBER_BYTES) + 2
    point_array_extra = samples * point_bytes + samples - 1
    horizon_extra = max(
        0,
        _MAX_JSON_NUMBER_BYTES - len(canonical_json_bytes(request.horizon_s)),
    )
    return (
        len(canonical_json_bytes(skeleton))
        + horizon_extra
        + number_array_extra
        + len(request.states) * point_array_extra
    )


def future_request_to_wire(request: FuturePredictionRequest) -> dict[str, Any]:
    validate_future_request(request)
    return {
        "schema": FUTURE_REQUEST_SCHEMA,
        "request_id": request.request_id,
        "central_body": request.central_body,
        "coordinate_system": request.coordinate_system,
        "epoch_utcgregorian": request.epoch_utcgregorian,
        "horizon_s": request.horizon_s,
        "samples": request.samples,
        "initial_step_s": request.initial_step_s,
        "accuracy": request.accuracy,
        "states": [_initial_state_to_wire(state) for state in request.states],
    }


def parse_future_request(value: Any) -> FuturePredictionRequest:
    data = _request_envelope(value, path="request", required={"schema", "request_id"})
    _keys(
        data,
        required={
            "schema",
            "request_id",
            "central_body",
            "coordinate_system",
            "epoch_utcgregorian",
            "horizon_s",
            "samples",
            "initial_step_s",
            "accuracy",
            "states",
        },
        path="request",
    )
    _schema(data["schema"], FUTURE_REQUEST_SCHEMA)
    states_raw = _array(data["states"], "states", minimum=1, maximum=MAX_STATES)
    states = tuple(_parse_initial_state(item, f"states[{index}]") for index, item in enumerate(states_raw))
    request = FuturePredictionRequest(
        states=states,
        horizon_s=_finite_number(data["horizon_s"], "horizon_s"),
        samples=_strict_integer(data["samples"], "samples"),
        central_body=_text(data["central_body"], "central_body", required=True),
        coordinate_system=_text(data["coordinate_system"], "coordinate_system"),
        epoch_utcgregorian=_utcgregorian(data["epoch_utcgregorian"], "epoch_utcgregorian"),
        initial_step_s=_finite_number(data["initial_step_s"], "initial_step_s"),
        accuracy=_finite_number(data["accuracy"], "accuracy"),
        request_id=_request_id(data["request_id"], "request_id", status=400),
    )
    validate_future_request(request)
    return request


def future_result_from_legacy(
    request: FuturePredictionRequest,
    points_by_source_index: Mapping[int, Sequence[Sequence[float]]],
    *,
    central_body: str | None = None,
    coordinate_system: str | None = None,
) -> FuturePredictionResult:
    validate_future_request(request)
    resolved_central_body, resolved_coordinate_system = _resolved_frame(
        request.central_body,
        request.coordinate_system,
    )
    bodies: list[FutureBodyPrediction] = []
    expected_indices = {state.source_index for state in request.states}
    received_indices = set(points_by_source_index)
    if any(isinstance(index, bool) or not isinstance(index, int) for index in received_indices):
        raise ProtocolError(
            "invalid_engine_result",
            "future result source indices must be integers",
            status=502,
            request_id=request.request_id,
        )
    if received_indices != expected_indices:
        raise ProtocolError(
            "invalid_engine_result",
            "future result body indices do not match the request",
            status=502,
            details={"expected": sorted(expected_indices), "received": sorted(received_indices)},
            request_id=request.request_id,
        )
    for state in request.states:
        raw_points = points_by_source_index[state.source_index]
        if len(raw_points) != request.samples:
            raise ProtocolError(
                "invalid_engine_result",
                f"future result for source_index {state.source_index} has {len(raw_points)} points; expected {request.samples}",
                status=502,
                request_id=request.request_id,
            )
        points = tuple(
            _point3(point, f"result[{state.source_index}][{index}]")
            for index, point in enumerate(raw_points)
        )
        bodies.append(FutureBodyPrediction(state.source_index, state.body_id, points))
    return FuturePredictionResult(
        request_id=request.request_id,
        central_body=resolved_central_body if central_body is None else central_body,
        coordinate_system=(
            resolved_coordinate_system
            if coordinate_system is None
            else coordinate_system
        ),
        epoch_utcgregorian=request.epoch_utcgregorian,
        horizon_s=request.horizon_s,
        samples=request.samples,
        sample_times_s=_uniform_sample_times(request.horizon_s, request.samples),
        bodies=tuple(bodies),
    )


def future_result_to_wire(result: FuturePredictionResult) -> dict[str, Any]:
    _validate_future_result(result)
    return {
        "schema": FUTURE_RESULT_SCHEMA,
        "request_id": result.request_id,
        "ok": True,
        "result": {
            "central_body": result.central_body,
            "coordinate_system": result.coordinate_system,
            "epoch_utcgregorian": result.epoch_utcgregorian,
            "horizon_s": result.horizon_s,
            "samples": result.samples,
            "sample_times_s": list(result.sample_times_s),
            "results": [
                {
                    "source_index": body.source_index,
                    "body_id": body.body_id,
                    "points_km": [list(point) for point in body.points_km],
                }
                for body in result.bodies
            ],
        },
    }


def parse_future_result(value: Any, *, expected: FuturePredictionRequest | None = None) -> FuturePredictionResult:
    data = _object(value, "response")
    _keys(data, required={"schema", "request_id", "ok", "result"}, path="response")
    _schema(data["schema"], FUTURE_RESULT_SCHEMA)
    request_id = _request_id(data["request_id"], "request_id")
    if _strict_boolean(data["ok"], "ok") is not True:
        raise ProtocolError("invalid_response", "successful result must set ok=true", status=502, request_id=request_id)
    payload = _object(data["result"], "result")
    _keys(
        payload,
        required={
            "central_body",
            "coordinate_system",
            "epoch_utcgregorian",
            "horizon_s",
            "samples",
            "sample_times_s",
            "results",
        },
        path="result",
    )
    samples = _strict_integer(
        payload["samples"],
        "result.samples",
        minimum=2,
        maximum=MAX_FUTURE_SAMPLES,
    )
    horizon_s = _finite_number(
        payload["horizon_s"],
        "result.horizon_s",
        minimum=0.0,
        maximum=MAX_HORIZON_S,
        exclusive_minimum=True,
    )
    sample_times_s = _parse_sample_times(
        payload["sample_times_s"],
        samples=samples,
        horizon_s=horizon_s,
        request_id=request_id,
    )
    raw_bodies = _array(payload["results"], "result.results", minimum=1, maximum=MAX_STATES)
    bodies: list[FutureBodyPrediction] = []
    seen: set[int] = set()
    for body_index, raw_body in enumerate(raw_bodies):
        body_path = f"result.results[{body_index}]"
        body_data = _object(raw_body, body_path)
        _keys(body_data, required={"source_index", "body_id", "points_km"}, path=body_path)
        source_index = _strict_integer(body_data["source_index"], f"{body_path}.source_index", minimum=0)
        if source_index in seen:
            raise ProtocolError("duplicate_source_index", f"duplicate source_index {source_index}", status=502, request_id=request_id)
        seen.add(source_index)
        points_raw = _array(body_data["points_km"], f"{body_path}.points_km", minimum=samples, maximum=samples)
        points = tuple(_point3(point, f"{body_path}.points_km[{index}]") for index, point in enumerate(points_raw))
        bodies.append(
            FutureBodyPrediction(
                source_index=source_index,
                body_id=_text(body_data["body_id"], f"{body_path}.body_id", required=True, maximum=MAX_BODY_ID_LENGTH),
                points_km=points,
            )
        )
    result = FuturePredictionResult(
        request_id=request_id,
        central_body=_text(payload["central_body"], "result.central_body", required=True),
        coordinate_system=_text(payload["coordinate_system"], "result.coordinate_system"),
        epoch_utcgregorian=_utcgregorian(payload["epoch_utcgregorian"], "result.epoch_utcgregorian"),
        horizon_s=horizon_s,
        samples=samples,
        sample_times_s=sample_times_s,
        bodies=tuple(bodies),
    )
    _validate_future_result(result)
    if expected is not None:
        validate_future_request(expected)
        if result.request_id != expected.request_id:
            raise ProtocolError("request_id_mismatch", "response request_id does not match request", status=502)
        expected_bodies = {state.source_index: state.body_id for state in expected.states}
        expected_indices = set(expected_bodies)
        if seen != expected_indices or result.samples != expected.samples:
            raise ProtocolError("invalid_response", "future response shape does not match request", status=502, request_id=request_id)
        expected_central_body, expected_coordinate_system = _resolved_frame(
            expected.central_body,
            expected.coordinate_system,
        )
        if result.central_body != expected_central_body:
            raise ProtocolError("invalid_response", "future response central body does not match request", status=502, request_id=request_id)
        if result.coordinate_system != expected_coordinate_system:
            raise ProtocolError("invalid_response", "future response coordinate system does not match request", status=502, request_id=request_id)
        if result.epoch_utcgregorian != expected.epoch_utcgregorian:
            raise ProtocolError("invalid_response", "future response epoch does not match request", status=502, request_id=request_id)
        if any(expected_bodies.get(body.source_index) != body.body_id for body in result.bodies):
            raise ProtocolError("invalid_response", "future response body identity does not match request", status=502, request_id=request_id)
        if not math.isclose(result.horizon_s, expected.horizon_s, rel_tol=0.0, abs_tol=1.0e-9):
            raise ProtocolError("invalid_response", "future response horizon does not match request", status=502, request_id=request_id)
        if result.sample_times_s[0] != 0.0 or result.sample_times_s[-1] != expected.horizon_s:
            raise ProtocolError(
                "invalid_response",
                "future response sample time endpoints do not match request",
                status=502,
                request_id=request_id,
            )
    return result


def validate_finite_burn_request(request: GmatFiniteBurnRequest) -> None:
    if not isinstance(request, GmatFiniteBurnRequest):
        raise ProtocolError("invalid_type", "request must be a GmatFiniteBurnRequest")
    _text(request.body_id, "request.body_id", required=True, maximum=MAX_BODY_ID_LENGTH)
    for name in ("x_km", "y_km", "z_km"):
        _finite_number(getattr(request, name), f"request.{name}", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM)
    for name in ("vx_km_s", "vy_km_s", "vz_km_s"):
        _finite_number(getattr(request, name), f"request.{name}", minimum=-MAX_ABS_VELOCITY_KM_S, maximum=MAX_ABS_VELOCITY_KM_S)
    _finite_number(request.dry_mass_kg, "request.dry_mass_kg", minimum=0.0, maximum=MAX_MASS_KG, exclusive_minimum=True)
    _finite_number(request.fuel_mass_kg, "request.fuel_mass_kg", minimum=0.0, maximum=MAX_MASS_KG)
    _finite_number(request.thrust_n, "request.thrust_n", minimum=0.0, maximum=MAX_THRUST_N, exclusive_minimum=True)
    _finite_number(request.isp_s, "request.isp_s", minimum=0.0, maximum=MAX_ISP_S, exclusive_minimum=True)
    _finite_number(request.duration_s, "request.duration_s", minimum=0.0, maximum=MAX_HORIZON_S, exclusive_minimum=True)
    if not isinstance(request.direction, tuple) or len(request.direction) != 3:
        raise ProtocolError("invalid_type", "request.direction must be a three-value tuple")
    direction: list[float] = []
    for index, component in enumerate(request.direction):
        direction.append(
            _finite_number(
                component,
                f"request.direction[{index}]",
                minimum=-1.0e12,
                maximum=1.0e12,
            )
        )
    if not any(component != 0.0 for component in direction):
        raise ProtocolError(
            "zero_direction",
            "request.direction must be non-zero",
            details={"path": "request.direction"},
        )
    if request.axes not in ALLOWED_THRUSTER_AXES:
        raise ProtocolError(
            "invalid_choice",
            f"request.axes must be one of: {', '.join(sorted(ALLOWED_THRUSTER_AXES))}",
            details={"path": "request.axes"},
        )
    _text(request.central_body, "request.central_body", required=True)
    _text(request.coordinate_system, "request.coordinate_system")
    _utcgregorian(request.epoch, "request.epoch")
    _strict_integer(
        request.samples,
        "request.samples",
        minimum=2,
        maximum=MAX_FINITE_BURN_SAMPLES,
    )
    _finite_number(request.initial_step_s, "request.initial_step_s", minimum=0.0, maximum=MAX_HORIZON_S, exclusive_minimum=True)
    _finite_number(request.accuracy, "request.accuracy", minimum=0.0, maximum=1.0, exclusive_minimum=True)
    _strict_boolean(request.decrement_mass, "request.decrement_mass")
    try:
        _validate_existing_finite_burn_request(request)
    except GMATManeuverError as exc:
        raise ProtocolError("invalid_finite_burn", str(exc)) from exc


def finite_burn_request_to_wire(
    request: GmatFiniteBurnRequest,
    *,
    request_id: str | None = None,
    state_token: str = "",
) -> dict[str, Any]:
    validate_finite_burn_request(request)
    resolved_id = _request_id(request_id or new_request_id(), "request_id")
    resolved_state_token = _text(
        state_token,
        "state_token",
        maximum=MAX_STATE_TOKEN_LENGTH,
    )
    return {
        "schema": FINITE_BURN_REQUEST_SCHEMA,
        "request_id": resolved_id,
        "state_token": resolved_state_token,
        "request": finite_burn_request_to_dict(request),
    }


def parse_finite_burn_request(value: Any) -> tuple[str, str, GmatFiniteBurnRequest]:
    data = _request_envelope(
        value,
        path="request",
        required={"schema", "request_id", "state_token", "request"},
    )
    _keys(
        data,
        required={"schema", "request_id", "state_token", "request"},
        path="request",
    )
    _schema(data["schema"], FINITE_BURN_REQUEST_SCHEMA)
    request_id = _request_id(data["request_id"], "request_id", status=400)
    state_token = _text(
        data["state_token"],
        "state_token",
        maximum=MAX_STATE_TOKEN_LENGTH,
        status=400,
    )
    raw = _object(data["request"], "request.request")
    required = {
        "body_id", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s",
        "dry_mass_kg", "fuel_mass_kg", "thrust_n", "isp_s", "duration_s", "direction",
        "axes", "central_body", "coordinate_system", "epoch", "samples", "initial_step_s",
        "accuracy", "decrement_mass",
    }
    _keys(raw, required=required, path="request.request")
    direction_raw = _array(raw["direction"], "request.direction", minimum=3, maximum=3)
    request = GmatFiniteBurnRequest(
        body_id=_text(raw["body_id"], "request.body_id", required=True, maximum=MAX_BODY_ID_LENGTH),
        x_km=_finite_number(raw["x_km"], "request.x_km"),
        y_km=_finite_number(raw["y_km"], "request.y_km"),
        z_km=_finite_number(raw["z_km"], "request.z_km"),
        vx_km_s=_finite_number(raw["vx_km_s"], "request.vx_km_s"),
        vy_km_s=_finite_number(raw["vy_km_s"], "request.vy_km_s"),
        vz_km_s=_finite_number(raw["vz_km_s"], "request.vz_km_s"),
        dry_mass_kg=_finite_number(raw["dry_mass_kg"], "request.dry_mass_kg"),
        fuel_mass_kg=_finite_number(raw["fuel_mass_kg"], "request.fuel_mass_kg"),
        thrust_n=_finite_number(raw["thrust_n"], "request.thrust_n"),
        isp_s=_finite_number(raw["isp_s"], "request.isp_s"),
        duration_s=_finite_number(raw["duration_s"], "request.duration_s"),
        direction=tuple(_finite_number(item, f"request.direction[{index}]") for index, item in enumerate(direction_raw)),
        axes=_text(raw["axes"], "request.axes", required=True),
        central_body=_text(raw["central_body"], "request.central_body", required=True),
        coordinate_system=_text(raw["coordinate_system"], "request.coordinate_system"),
        epoch=_utcgregorian(raw["epoch"], "request.epoch"),
        samples=_strict_integer(raw["samples"], "request.samples"),
        initial_step_s=_finite_number(raw["initial_step_s"], "request.initial_step_s"),
        accuracy=_finite_number(raw["accuracy"], "request.accuracy"),
        decrement_mass=_strict_boolean(raw["decrement_mass"], "request.decrement_mass"),
    )
    validate_finite_burn_request(request)
    return request_id, state_token, request


def finite_burn_result_to_wire(
    result: GmatFiniteBurnResult,
    *,
    request_id: str,
    state_token: str = "",
) -> dict[str, Any]:
    resolved_id = _request_id(request_id, "request_id")
    resolved_state_token = _text(
        state_token,
        "state_token",
        maximum=MAX_STATE_TOKEN_LENGTH,
    )
    _validate_finite_burn_result(result)
    return {
        "schema": FINITE_BURN_RESULT_SCHEMA,
        "request_id": resolved_id,
        "state_token": resolved_state_token,
        "ok": True,
        "result": finite_burn_result_to_dict(result),
    }


def parse_finite_burn_result(
    value: Any,
    *,
    expected_request_id: str | None = None,
    expected_state_token: str | None = None,
    expected_request: GmatFiniteBurnRequest | None = None,
) -> GmatFiniteBurnResult:
    data = _object(value, "response")
    _keys(
        data,
        required={"schema", "request_id", "state_token", "ok", "result"},
        path="response",
    )
    _schema(data["schema"], FINITE_BURN_RESULT_SCHEMA)
    request_id = _request_id(data["request_id"], "request_id")
    if expected_request_id is not None and request_id != _request_id(expected_request_id, "expected_request_id"):
        raise ProtocolError("request_id_mismatch", "response request_id does not match request", status=502)
    state_token = _text(
        data["state_token"],
        "state_token",
        maximum=MAX_STATE_TOKEN_LENGTH,
    )
    if expected_state_token is not None:
        validated_expected_state_token = _text(
            expected_state_token,
            "expected_state_token",
            maximum=MAX_STATE_TOKEN_LENGTH,
        )
        if state_token != validated_expected_state_token:
            raise ProtocolError(
                "state_token_mismatch",
                "response state_token does not match request",
                status=502,
                request_id=request_id,
            )
    if _strict_boolean(data["ok"], "ok") is not True:
        raise ProtocolError("invalid_response", "successful result must set ok=true", status=502, request_id=request_id)
    raw = _object(data["result"], "result")
    _keys(
        raw,
        required={
            "body_id", "central_body", "coordinate_system", "axes", "duration_s", "thrust_n",
            "isp_s", "fuel_used_kg", "samples",
        },
        path="result",
    )
    sample_list = _array(
        raw["samples"],
        "result.samples",
        minimum=2,
        maximum=MAX_FINITE_BURN_SAMPLES,
    )
    validated_samples: list[dict[str, float]] = []
    previous_t = -math.inf
    previous_mass = math.inf
    for index, item in enumerate(sample_list):
        path = f"result.samples[{index}]"
        sample = _object(item, path)
        _keys(
            sample,
            required={"t_s", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s", "mass_kg"},
            path=path,
        )
        parsed = {
            "t_s": _finite_number(sample["t_s"], f"{path}.t_s", minimum=0.0, maximum=MAX_HORIZON_S),
            "x_km": _finite_number(sample["x_km"], f"{path}.x_km", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM),
            "y_km": _finite_number(sample["y_km"], f"{path}.y_km", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM),
            "z_km": _finite_number(sample["z_km"], f"{path}.z_km", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM),
            "vx_km_s": _finite_number(sample["vx_km_s"], f"{path}.vx_km_s", minimum=-MAX_ABS_VELOCITY_KM_S, maximum=MAX_ABS_VELOCITY_KM_S),
            "vy_km_s": _finite_number(sample["vy_km_s"], f"{path}.vy_km_s", minimum=-MAX_ABS_VELOCITY_KM_S, maximum=MAX_ABS_VELOCITY_KM_S),
            "vz_km_s": _finite_number(sample["vz_km_s"], f"{path}.vz_km_s", minimum=-MAX_ABS_VELOCITY_KM_S, maximum=MAX_ABS_VELOCITY_KM_S),
            "mass_kg": _finite_number(sample["mass_kg"], f"{path}.mass_kg", minimum=0.0, maximum=MAX_MASS_KG),
        }
        if parsed["t_s"] <= previous_t and index > 0:
            raise ProtocolError("invalid_response", "finite-burn sample times must increase strictly", status=502, request_id=request_id)
        if expected_request is not None and expected_request.decrement_mass and parsed["mass_kg"] > previous_mass + 1.0e-8:
            raise ProtocolError("invalid_response", "finite-burn mass increased while decrement_mass is enabled", status=502, request_id=request_id)
        previous_t = parsed["t_s"]
        previous_mass = parsed["mass_kg"]
        validated_samples.append(parsed)
    normalized = dict(raw)
    normalized["body_id"] = _text(raw["body_id"], "result.body_id", required=True, maximum=MAX_BODY_ID_LENGTH)
    normalized["central_body"] = _text(raw["central_body"], "result.central_body", required=True)
    normalized["coordinate_system"] = _text(raw["coordinate_system"], "result.coordinate_system")
    normalized["axes"] = _text(raw["axes"], "result.axes", required=True)
    normalized["duration_s"] = _finite_number(raw["duration_s"], "result.duration_s", minimum=0.0, maximum=MAX_HORIZON_S, exclusive_minimum=True)
    normalized["thrust_n"] = _finite_number(raw["thrust_n"], "result.thrust_n", minimum=0.0, maximum=MAX_THRUST_N, exclusive_minimum=True)
    normalized["isp_s"] = _finite_number(raw["isp_s"], "result.isp_s", minimum=0.0, maximum=MAX_ISP_S, exclusive_minimum=True)
    normalized["fuel_used_kg"] = _finite_number(raw["fuel_used_kg"], "result.fuel_used_kg", minimum=0.0, maximum=MAX_MASS_KG)
    normalized["samples"] = validated_samples
    duration = float(normalized["duration_s"])
    if not math.isclose(validated_samples[0]["t_s"], 0.0, rel_tol=0.0, abs_tol=1.0e-9):
        raise ProtocolError("invalid_response", "finite-burn samples must start at t=0", status=502, request_id=request_id)
    if not math.isclose(validated_samples[-1]["t_s"], duration, rel_tol=0.0, abs_tol=max(1.0e-9, duration * 1.0e-12)):
        raise ProtocolError("invalid_response", "finite-burn samples must end at duration_s", status=502, request_id=request_id)
    result = finite_burn_result_from_dict(normalized)
    _validate_finite_burn_result(result)
    if expected_request is not None:
        validate_finite_burn_request(expected_request)
        if result.body_id != expected_request.body_id or len(result.samples) != expected_request.samples:
            raise ProtocolError("invalid_response", "finite-burn response shape does not match request", status=502, request_id=request_id)
        expected_central_body, expected_coordinate_system = _resolved_frame(
            expected_request.central_body,
            expected_request.coordinate_system,
        )
        if (
            result.central_body != expected_central_body
            or result.axes != expected_request.axes
        ):
            raise ProtocolError("invalid_response", "finite-burn response frame does not match request", status=502, request_id=request_id)
        if result.coordinate_system != expected_coordinate_system:
            raise ProtocolError("invalid_response", "finite-burn response coordinate system does not match request", status=502, request_id=request_id)
        if not math.isclose(result.duration_s, expected_request.duration_s, rel_tol=0.0, abs_tol=1.0e-9):
            raise ProtocolError("invalid_response", "finite-burn response duration does not match request", status=502, request_id=request_id)
        if not math.isclose(result.thrust_n, expected_request.thrust_n, rel_tol=1.0e-12, abs_tol=0.0):
            raise ProtocolError("invalid_response", "finite-burn response thrust does not match request", status=502, request_id=request_id)
        if not math.isclose(result.isp_s, expected_request.isp_s, rel_tol=1.0e-12, abs_tol=0.0):
            raise ProtocolError("invalid_response", "finite-burn response Isp does not match request", status=502, request_id=request_id)
        if result.fuel_used_kg > expected_request.fuel_mass_kg + 1.0e-8:
            raise ProtocolError("invalid_response", "finite-burn response consumed more fuel than available", status=502, request_id=request_id)
    return result


def error_to_wire(
    code: str,
    message: str,
    *,
    request_id: str | None = None,
    retryable: bool = False,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    safe_message = str(message or "bridge request failed")[:MAX_ERROR_MESSAGE_LENGTH]
    return {
        "schema": ERROR_SCHEMA,
        "request_id": request_id,
        "ok": False,
        "error": {
            "code": str(code or "bridge_error"),
            "message": safe_message,
            "retryable": bool(retryable),
            "details": dict(details or {}),
        },
    }


def parse_error(value: Any, *, default_status: int = 502) -> ProtocolError:
    data = _object(value, "response")
    _keys(data, required={"schema", "request_id", "ok", "error"}, path="response")
    _schema(data["schema"], ERROR_SCHEMA)
    request_id_raw = data["request_id"]
    request_id = None if request_id_raw is None else _request_id(request_id_raw, "request_id")
    if _strict_boolean(data["ok"], "ok") is not False:
        raise ProtocolError("invalid_response", "error response must set ok=false", status=502)
    raw = _object(data["error"], "error")
    _keys(raw, required={"code", "message", "retryable", "details"}, path="error")
    details = _object(raw["details"], "error.details")
    return ProtocolError(
        _text(raw["code"], "error.code", required=True, maximum=128),
        _text(raw["message"], "error.message", required=True, maximum=MAX_ERROR_MESSAGE_LENGTH),
        status=default_status,
        retryable=_strict_boolean(raw["retryable"], "error.retryable"),
        details=details,
        request_id=request_id,
    )


def health_to_wire(status: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema": HEALTH_SCHEMA,
        "ok": bool(status.get("ready")),
        "ready": bool(status.get("ready")),
        "state": str(status.get("state") or "unknown"),
        "generation": int(status.get("generation") or 0),
        "queue_depth": int(status.get("queue_depth") or 0),
        "active_operation": status.get("active_operation"),
        "capabilities": list(CAPABILITIES),
        "circuit_open_until": status.get("circuit_open_until"),
        "engine_pid": status.get("engine_pid"),
        "last_error": status.get("last_error"),
    }


def parse_health(value: Any) -> BridgeHealth:
    data = _object(value, "response")
    _keys(
        data,
        required={
            "schema", "ok", "ready", "state", "generation", "queue_depth", "active_operation",
            "capabilities", "circuit_open_until", "engine_pid", "last_error",
        },
        path="response",
    )
    _schema(data["schema"], HEALTH_SCHEMA)
    ready = _strict_boolean(data["ready"], "ready")
    _strict_boolean(data["ok"], "ok")
    active = data["active_operation"]
    if active is not None:
        active = _text(active, "active_operation", required=True, maximum=64)
    circuit = data["circuit_open_until"]
    if circuit is not None:
        circuit = _finite_number(circuit, "circuit_open_until", minimum=0.0)
    engine_pid = data["engine_pid"]
    if engine_pid is not None:
        engine_pid = _strict_integer(engine_pid, "engine_pid", minimum=1)
    last_error = data["last_error"]
    if last_error is not None:
        last_error = _text(last_error, "last_error", required=True, maximum=MAX_ERROR_MESSAGE_LENGTH)
    capabilities = tuple(_text(item, f"capabilities[{index}]", required=True, maximum=64) for index, item in enumerate(_array(data["capabilities"], "capabilities", minimum=1, maximum=32)))
    return BridgeHealth(
        ready=ready,
        state=_text(data["state"], "state", required=True, maximum=64),
        generation=_strict_integer(data["generation"], "generation", minimum=0),
        queue_depth=_strict_integer(data["queue_depth"], "queue_depth", minimum=0),
        active_operation=active,
        capabilities=capabilities,
        circuit_open_until=circuit,
        engine_pid=engine_pid,
        last_error=last_error,
    )


def version_to_wire(
    *,
    worker_version: str,
    gmat_release: str,
    source_commit: str,
    source_digest: str,
    python_version: str,
    platform: str,
) -> dict[str, Any]:
    return {
        "schema": VERSION_SCHEMA,
        "ok": True,
        "protocol_version": PROTOCOL_VERSION,
        "worker_version": worker_version,
        "gmat_release": gmat_release,
        "source_commit": source_commit,
        "source_digest": source_digest,
        "python_version": python_version,
        "platform": platform,
        "capabilities": list(CAPABILITIES),
    }


def parse_version(value: Any) -> BridgeVersion:
    data = _object(value, "response")
    _keys(
        data,
        required={
            "schema", "ok", "protocol_version", "worker_version", "gmat_release",
            "source_commit", "source_digest", "python_version", "platform", "capabilities",
        },
        path="response",
    )
    _schema(data["schema"], VERSION_SCHEMA)
    if _strict_boolean(data["ok"], "ok") is not True:
        raise ProtocolError("invalid_response", "version response must set ok=true", status=502)
    protocol_version = _text(
        data["protocol_version"],
        "protocol_version",
        required=True,
        maximum=32,
    )
    if protocol_version.split(".", 1)[0] != PROTOCOL_VERSION.split(".", 1)[0]:
        raise ProtocolError(
            "incompatible_api",
            f"bridge API major {protocol_version!r} is incompatible with {PROTOCOL_VERSION!r}",
            status=409,
            details={"expected": PROTOCOL_VERSION, "actual": protocol_version},
        )
    capabilities = tuple(_text(item, f"capabilities[{index}]", required=True, maximum=64) for index, item in enumerate(_array(data["capabilities"], "capabilities", minimum=1, maximum=32)))
    source_digest = _text(
        data["source_digest"], "source_digest", required=True, maximum=64
    ).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", source_digest):
        raise ProtocolError(
            "invalid_response",
            "source_digest must be a 64-character lowercase SHA-256 value",
            status=502,
        )
    return BridgeVersion(
        protocol_version=protocol_version,
        worker_version=_text(data["worker_version"], "worker_version", required=True, maximum=128),
        gmat_release=_text(data["gmat_release"], "gmat_release", required=True, maximum=128),
        source_commit=_text(data["source_commit"], "source_commit", maximum=128),
        source_digest=source_digest,
        python_version=_text(data["python_version"], "python_version", required=True, maximum=128),
        platform=_text(data["platform"], "platform", required=True, maximum=128),
        capabilities=capabilities,
    )


def _initial_state_to_wire(state: GmatInitialState) -> dict[str, Any]:
    return {
        "source_index": state.source_index,
        "body_id": state.body_id,
        "x_km": state.x_km,
        "y_km": state.y_km,
        "z_km": state.z_km,
        "vx_km_s": state.vx_km_s,
        "vy_km_s": state.vy_km_s,
        "vz_km_s": state.vz_km_s,
        "mass_kg": state.mass_kg,
    }


def _parse_initial_state(value: Any, path: str) -> GmatInitialState:
    data = _object(value, path)
    _keys(
        data,
        required={"source_index", "body_id", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s", "mass_kg"},
        path=path,
    )
    state = GmatInitialState(
        source_index=_strict_integer(data["source_index"], f"{path}.source_index", minimum=0),
        body_id=_text(data["body_id"], f"{path}.body_id", required=True, maximum=MAX_BODY_ID_LENGTH),
        x_km=_finite_number(data["x_km"], f"{path}.x_km"),
        y_km=_finite_number(data["y_km"], f"{path}.y_km"),
        z_km=_finite_number(data["z_km"], f"{path}.z_km"),
        vx_km_s=_finite_number(data["vx_km_s"], f"{path}.vx_km_s"),
        vy_km_s=_finite_number(data["vy_km_s"], f"{path}.vy_km_s"),
        vz_km_s=_finite_number(data["vz_km_s"], f"{path}.vz_km_s"),
        mass_kg=_finite_number(data["mass_kg"], f"{path}.mass_kg"),
    )
    _validate_initial_state(state, path)
    return state


def _validate_initial_state(state: GmatInitialState, path: str) -> None:
    _strict_integer(state.source_index, f"{path}.source_index", minimum=0)
    _text(state.body_id, f"{path}.body_id", required=True, maximum=MAX_BODY_ID_LENGTH)
    for name in ("x_km", "y_km", "z_km"):
        _finite_number(getattr(state, name), f"{path}.{name}", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM)
    for name in ("vx_km_s", "vy_km_s", "vz_km_s"):
        _finite_number(getattr(state, name), f"{path}.{name}", minimum=-MAX_ABS_VELOCITY_KM_S, maximum=MAX_ABS_VELOCITY_KM_S)
    _finite_number(state.mass_kg, f"{path}.mass_kg", minimum=0.0, maximum=MAX_MASS_KG, exclusive_minimum=True)


def _validate_future_result(result: FuturePredictionResult) -> None:
    _request_id(result.request_id, "request_id")
    _text(result.central_body, "result.central_body", required=True)
    _text(result.coordinate_system, "result.coordinate_system")
    _utcgregorian(result.epoch_utcgregorian, "result.epoch_utcgregorian", status=502)
    _finite_number(result.horizon_s, "result.horizon_s", minimum=0.0, maximum=MAX_HORIZON_S, exclusive_minimum=True)
    _strict_integer(result.samples, "result.samples", minimum=2, maximum=MAX_FUTURE_SAMPLES)
    _validate_sample_times(
        result.sample_times_s,
        samples=result.samples,
        horizon_s=result.horizon_s,
        request_id=result.request_id,
    )
    if not result.bodies or len(result.bodies) > MAX_STATES or len(result.bodies) * result.samples > MAX_TOTAL_POINTS:
        raise ProtocolError("invalid_engine_result", "future result size is invalid", status=502, request_id=result.request_id)
    seen: set[int] = set()
    for index, body in enumerate(result.bodies):
        _strict_integer(body.source_index, f"result.results[{index}].source_index", minimum=0)
        if body.source_index in seen:
            raise ProtocolError("duplicate_source_index", f"duplicate source_index {body.source_index}", status=502, request_id=result.request_id)
        seen.add(body.source_index)
        _text(body.body_id, f"result.results[{index}].body_id", required=True, maximum=MAX_BODY_ID_LENGTH)
        if len(body.points_km) != result.samples:
            raise ProtocolError("invalid_engine_result", "future result sample count is invalid", status=502, request_id=result.request_id)
        for point_index, point in enumerate(body.points_km):
            _point3(point, f"result.results[{index}].points_km[{point_index}]")


def _validate_finite_burn_result(result: GmatFiniteBurnResult) -> None:
    if not isinstance(result, GmatFiniteBurnResult):
        raise ProtocolError("invalid_engine_result", "finite-burn result has the wrong type", status=502)
    _text(result.body_id, "result.body_id", required=True, maximum=MAX_BODY_ID_LENGTH)
    _text(result.central_body, "result.central_body", required=True)
    _text(result.coordinate_system, "result.coordinate_system")
    if result.axes not in ALLOWED_THRUSTER_AXES:
        raise ProtocolError("invalid_engine_result", "finite-burn result axes is invalid", status=502)
    _finite_number(result.duration_s, "result.duration_s", minimum=0.0, maximum=MAX_HORIZON_S, exclusive_minimum=True)
    _finite_number(result.thrust_n, "result.thrust_n", minimum=0.0, maximum=MAX_THRUST_N, exclusive_minimum=True)
    _finite_number(result.isp_s, "result.isp_s", minimum=0.0, maximum=MAX_ISP_S, exclusive_minimum=True)
    _finite_number(result.fuel_used_kg, "result.fuel_used_kg", minimum=0.0, maximum=MAX_MASS_KG)
    if not isinstance(result.samples, list) or not 2 <= len(result.samples) <= MAX_FINITE_BURN_SAMPLES:
        raise ProtocolError("invalid_engine_result", "finite-burn result sample count is invalid", status=502)
    previous_t = -math.inf
    for index, sample in enumerate(result.samples):
        path = f"result.samples[{index}]"
        t_s = _finite_number(sample.t_s, f"{path}.t_s", minimum=0.0, maximum=MAX_HORIZON_S)
        if index > 0 and t_s <= previous_t:
            raise ProtocolError("invalid_engine_result", "finite-burn sample times must increase strictly", status=502)
        previous_t = t_s
        for name in ("x_km", "y_km", "z_km"):
            _finite_number(getattr(sample, name), f"{path}.{name}", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM)
        for name in ("vx_km_s", "vy_km_s", "vz_km_s"):
            _finite_number(getattr(sample, name), f"{path}.{name}", minimum=-MAX_ABS_VELOCITY_KM_S, maximum=MAX_ABS_VELOCITY_KM_S)
        _finite_number(sample.mass_kg, f"{path}.mass_kg", minimum=0.0, maximum=MAX_MASS_KG)
    if not math.isclose(float(result.samples[0].t_s), 0.0, rel_tol=0.0, abs_tol=1.0e-9):
        raise ProtocolError("invalid_engine_result", "finite-burn samples must start at t=0", status=502)
    if not math.isclose(
        float(result.samples[-1].t_s),
        float(result.duration_s),
        rel_tol=0.0,
        abs_tol=max(1.0e-9, float(result.duration_s) * 1.0e-12),
    ):
        raise ProtocolError("invalid_engine_result", "finite-burn samples must end at duration_s", status=502)


def _uniform_sample_times(horizon_s: float, samples: int) -> tuple[float, ...]:
    times = [float(horizon_s) * index / (samples - 1) for index in range(samples)]
    times[0] = 0.0
    times[-1] = float(horizon_s)
    return tuple(times)


def _parse_sample_times(
    value: Any,
    *,
    samples: int,
    horizon_s: float,
    request_id: str,
) -> tuple[float, ...]:
    try:
        if not isinstance(value, list) or len(value) != samples:
            raise ProtocolError(
                "invalid_response",
                f"result.sample_times_s must contain exactly {samples} items",
            )
        parsed = tuple(
            _finite_number(
                item,
                f"result.sample_times_s[{index}]",
                minimum=0.0,
                maximum=horizon_s,
            )
            for index, item in enumerate(value)
        )
        _validate_sample_times(
            parsed,
            samples=samples,
            horizon_s=horizon_s,
            request_id=request_id,
            code="invalid_response",
        )
        return parsed
    except ProtocolError as exc:
        if exc.status == 502:
            raise
        raise ProtocolError(
            "invalid_response",
            exc.message,
            status=502,
            details=exc.details,
            request_id=request_id,
        ) from exc


def _validate_sample_times(
    value: Any,
    *,
    samples: int,
    horizon_s: float,
    request_id: str,
    code: str = "invalid_engine_result",
) -> None:
    if not isinstance(value, (tuple, list)) or len(value) != samples:
        raise ProtocolError(
            code,
            f"future sample_times_s must contain exactly {samples} items",
            status=502,
            request_id=request_id,
        )
    parsed: list[float] = []
    for index, item in enumerate(value):
        try:
            parsed.append(
                _finite_number(
                    item,
                    f"result.sample_times_s[{index}]",
                    minimum=0.0,
                    maximum=horizon_s,
                )
            )
        except ProtocolError as exc:
            raise ProtocolError(
                code,
                exc.message,
                status=502,
                details=exc.details,
                request_id=request_id,
            ) from exc
    if parsed[0] != 0.0 or parsed[-1] != horizon_s:
        raise ProtocolError(
            code,
            "future sample_times_s must start at 0 and end at horizon_s",
            status=502,
            request_id=request_id,
        )
    if any(current <= previous for previous, current in zip(parsed, parsed[1:])):
        raise ProtocolError(
            code,
            "future sample_times_s must increase strictly",
            status=502,
            request_id=request_id,
        )


def _utcgregorian(value: Any, path: str, *, status: int = 422) -> str:
    if not isinstance(value, str) or not value:
        raise ProtocolError(
            "invalid_utcgregorian",
            f"{path} must be a non-empty GMAT UTCGregorian string",
            status=status,
            details={"path": path},
        )
    match = _UTCGREGORIAN_RE.fullmatch(value)
    if match is None:
        raise ProtocolError(
            "invalid_utcgregorian",
            f"{path} must use GMAT UTCGregorian format, for example '21 May 2026 00:00:00.000'",
            status=status,
            details={"path": path},
        )
    fraction = match.group("fraction") or ""
    try:
        datetime(
            int(match.group("year")),
            _MONTH_NUMBERS[match.group("month")[:3].lower()],
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            int(match.group("second")),
            int((fraction + "000000")[:6]) if fraction else 0,
        )
    except (KeyError, ValueError) as exc:
        raise ProtocolError(
            "invalid_utcgregorian",
            f"{path} is not a valid UTCGregorian date",
            status=status,
            details={"path": path},
        ) from exc
    return value


def _request_envelope(value: Any, *, path: str, required: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProtocolError(
            "invalid_envelope",
            f"{path} envelope must be a JSON object",
            status=400,
            details={"path": path},
        )
    missing = sorted(required - set(value))
    if missing:
        raise ProtocolError(
            "invalid_envelope",
            f"{path} envelope is missing required fields: {', '.join(missing)}",
            status=400,
            details={"path": path, "missing": missing},
        )
    return value


def _point3(value: Any, path: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)):
        raise ProtocolError("invalid_type", f"{path} must be a three-value array", details={"path": path})
    raw = list(value)
    if len(raw) != 3:
        raise ProtocolError("limit", f"{path} must contain exactly 3 items", details={"path": path})
    return (
        _finite_number(raw[0], f"{path}[0]", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM),
        _finite_number(raw[1], f"{path}[1]", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM),
        _finite_number(raw[2], f"{path}[2]", minimum=-MAX_ABS_POSITION_KM, maximum=MAX_ABS_POSITION_KM),
    )


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProtocolError("invalid_type", f"{path} must be an object", details={"path": path})
    return value


def _array(value: Any, path: str, *, minimum: int = 0, maximum: int | None = None) -> list[Any]:
    if not isinstance(value, list):
        raise ProtocolError("invalid_type", f"{path} must be an array", details={"path": path})
    if len(value) < minimum:
        raise ProtocolError("limit", f"{path} must contain at least {minimum} items", details={"path": path})
    if maximum is not None and len(value) > maximum:
        raise ProtocolError("limit_exceeded", f"{path} must contain at most {maximum} items", details={"path": path})
    return value


def _keys(data: Mapping[str, Any], *, required: set[str], path: str) -> None:
    keys = set(data)
    missing = sorted(required - keys)
    if missing:
        raise ProtocolError("required", f"{path} is missing required fields: {', '.join(missing)}", details={"path": path, "missing": missing})
    unknown = sorted(keys - required)
    if unknown:
        raise ProtocolError("unknown_field", f"{path} contains unknown fields: {', '.join(unknown)}", details={"path": path, "unknown": unknown})


def _schema(value: Any, expected: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ProtocolError(
            "invalid_envelope",
            "schema must be a non-empty string of at most 128 characters",
            status=400,
            details={"path": "schema"},
        )
    actual = value
    if actual != expected:
        raise ProtocolError(
            "incompatible_schema",
            f"unsupported schema {actual!r}; expected {expected!r}",
            status=409,
            details={"expected": expected, "actual": actual},
        )


def _request_id(value: Any, path: str, *, status: int = 422) -> str:
    text = _text(value, path, required=True, maximum=64, status=status)
    try:
        parsed = uuid.UUID(text)
    except (ValueError, AttributeError) as exc:
        raise ProtocolError(
            "invalid_request_id",
            f"{path} must be a UUID",
            status=status,
            details={"path": path},
        ) from exc
    if str(parsed) != text.lower():
        raise ProtocolError(
            "invalid_request_id",
            f"{path} must use canonical UUID form",
            status=status,
            details={"path": path},
        )
    return str(parsed)


def _text(
    value: Any,
    path: str,
    *,
    required: bool = False,
    maximum: int = MAX_TEXT_LENGTH,
    status: int = 422,
) -> str:
    if not isinstance(value, str):
        raise ProtocolError("invalid_type", f"{path} must be a string", status=status, details={"path": path})
    if required and not value.strip():
        raise ProtocolError("required", f"{path} must not be empty", status=status, details={"path": path})
    if len(value) > maximum:
        raise ProtocolError("limit_exceeded", f"{path} exceeds {maximum} characters", status=status, details={"path": path, "maximum": maximum})
    return value


def _finite_number(
    value: Any,
    path: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    exclusive_minimum: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError("invalid_type", f"{path} must be a number", details={"path": path})
    number = float(value)
    if not math.isfinite(number):
        raise ProtocolError("not_finite", f"{path} must be finite", details={"path": path})
    if minimum is not None and (number <= minimum if exclusive_minimum else number < minimum):
        comparison = "greater than" if exclusive_minimum else "at least"
        raise ProtocolError("range", f"{path} must be {comparison} {minimum:g}", details={"path": path, "minimum": minimum})
    if maximum is not None and number > maximum:
        raise ProtocolError("range", f"{path} must be at most {maximum:g}", details={"path": path, "maximum": maximum})
    return number


def _strict_integer(
    value: Any,
    path: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError("invalid_type", f"{path} must be an integer", details={"path": path})
    if minimum is not None and value < minimum:
        raise ProtocolError("range", f"{path} must be at least {minimum}", details={"path": path, "minimum": minimum})
    if maximum is not None and value > maximum:
        raise ProtocolError("range", f"{path} must be at most {maximum}", details={"path": path, "maximum": maximum})
    return value


def _strict_boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        raise ProtocolError("invalid_type", f"{path} must be true or false", details={"path": path})
    return value
