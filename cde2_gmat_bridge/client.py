"""Synchronous WSL client for the Windows CDE2 GMAT bridge."""

from __future__ import annotations

import ipaddress
import json
import math
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from gmat_future import GmatInitialState
from gmat_maneuver import GmatFiniteBurnRequest, GmatFiniteBurnResult

from .protocol import (
    API_PREFIX,
    AUTH_HEADER,
    BridgeHealth,
    BridgeVersion,
    FuturePredictionRequest,
    FuturePredictionResult,
    ProtocolError,
    canonical_json_bytes,
    finite_burn_request_to_wire,
    future_request_to_wire,
    new_request_id,
    parse_error,
    parse_finite_burn_result,
    parse_future_result,
    parse_health,
    parse_version,
)


# The locked 4 MiB boundary applies to request bodies admitted by the HTTP
# server. A valid future response can contain up to 100,000 three-dimensional
# points and therefore needs a separate bounded receive budget.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class BridgeClientError(RuntimeError):
    """A normalized transport, HTTP, or remote bridge failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 502,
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


@dataclass
class GmatBridgeClient:
    base_url: str
    token: str
    connect_timeout_s: float = 2.0
    health_timeout_s: float = 2.0
    future_timeout_s: float = 120.0
    finite_burn_timeout_s: float = 180.0
    opener: Any | None = None

    def __post_init__(self) -> None:
        self.base_url = _normalize_base_url(self.base_url)
        if (
            not isinstance(self.token, str)
            or len(self.token.encode("utf-8")) < 32
            or "\r" in self.token
            or "\n" in self.token
        ):
            raise ValueError("bridge token must be a single-line string containing at least 32 bytes")
        for name in ("connect_timeout_s", "health_timeout_s", "future_timeout_s", "finite_burn_timeout_s"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or value <= 0:
                raise ValueError(f"{name} must be a positive finite number")
        if self.opener is None:
            # The bridge is always local TCP.  Explicitly bypass system/Clash
            # proxy discovery so loopback traffic can never leave the host.
            self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def health(self) -> BridgeHealth:
        payload = self._request_json(
            "GET",
            "/health",
            timeout=min(self.health_timeout_s, self.connect_timeout_s + self.health_timeout_s),
            accepted_statuses=(200, 503),
        )
        try:
            return parse_health(payload)
        except ProtocolError as exc:
            raise _client_protocol_error(exc) from exc

    def version(self) -> BridgeVersion:
        payload = self._request_json("GET", "/version", timeout=self.health_timeout_s)
        try:
            return parse_version(payload)
        except ProtocolError as exc:
            raise _client_protocol_error(exc) from exc

    def predict_future(self, request: FuturePredictionRequest) -> FuturePredictionResult:
        try:
            body = future_request_to_wire(request)
        except ProtocolError as exc:
            raise _client_protocol_error(exc, status=422) from exc
        payload = self._request_json("POST", "/future-prediction", body=body, timeout=self.future_timeout_s)
        try:
            return parse_future_result(payload, expected=request)
        except ProtocolError as exc:
            raise _client_protocol_error(exc) from exc

    def plan_finite_burn(
        self,
        request: GmatFiniteBurnRequest,
        *,
        state_token: str = "",
        request_id: str | None = None,
    ) -> GmatFiniteBurnResult:
        try:
            body = finite_burn_request_to_wire(
                request,
                request_id=request_id or new_request_id(),
                state_token=state_token,
            )
        except ProtocolError as exc:
            raise _client_protocol_error(exc, status=422) from exc
        payload = self._request_json("POST", "/finite-burn", body=body, timeout=self.finite_burn_timeout_s)
        try:
            return parse_finite_burn_result(
                payload,
                expected_request_id=body["request_id"],
                expected_state_token=state_token,
                expected_request=request,
            )
        except ProtocolError as exc:
            raise _client_protocol_error(exc) from exc

    def predict_point_mass_relative(
        self,
        states: Sequence[GmatInitialState],
        horizon: float,
        samples: int,
        *,
        central_body: str = "Earth",
        coordinate_system: str = "",
        epoch: str,
        initial_step: float = 60.0,
        accuracy: float = 1.0e-10,
        request_id: str | None = None,
    ) -> dict[int, list[tuple[float, float, float]]]:
        """Compatibility adapter for existing ``gmat_future`` call sites."""

        request = FuturePredictionRequest(
            states=tuple(states),
            horizon_s=horizon,
            samples=samples,
            central_body=central_body,
            coordinate_system=coordinate_system,
            epoch_utcgregorian=epoch,
            initial_step_s=initial_step,
            accuracy=accuracy,
            request_id=request_id or new_request_id(),
        )
        return self.predict_future(request).as_legacy_points()

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        timeout: float,
        accepted_statuses: tuple[int, ...] = (200,),
    ) -> Any:
        url = f"{self.base_url}{path}"
        data = None if body is None else canonical_json_bytes(body)
        headers = {
            "Accept": "application/json",
            AUTH_HEADER: self.token,
            "User-Agent": "cde2-gmat-bridge-client/1",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=float(timeout))
            with response:
                response_status = getattr(response, "status", None)
                status = int(response_status if response_status is not None else response.getcode())
                raw = _read_limited(response)
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            raw = _read_limited(exc)
            if status in accepted_statuses:
                return _decode_json(raw, status=status)
            payload = _decode_json_or_none(raw)
            if payload is not None:
                try:
                    remote = parse_error(payload, default_status=status)
                except ProtocolError:
                    pass
                else:
                    raise BridgeClientError(
                        remote.code,
                        remote.message,
                        status=status,
                        retryable=remote.retryable,
                        details=remote.details,
                        request_id=remote.request_id,
                    ) from exc
            raise BridgeClientError(
                "bridge_http_error",
                f"GMAT bridge returned HTTP {status}",
                status=status,
                retryable=status in (408, 425, 429, 502, 503, 504),
            ) from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            code = "bridge_timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "bridge_unreachable"
            raise BridgeClientError(
                code,
                f"GMAT bridge request failed: {reason}",
                status=504 if code == "bridge_timeout" else 503,
                retryable=True,
            ) from exc
        if status not in accepted_statuses:
            raise BridgeClientError(
                "bridge_http_error",
                f"GMAT bridge returned HTTP {status}",
                status=status,
                retryable=status in (408, 425, 429, 502, 503, 504),
            )
        payload = _decode_json(raw, status=status)
        if isinstance(payload, dict) and payload.get("ok") is False and payload.get("schema") != "cde2.gmat.health.v1":
            try:
                remote = parse_error(payload, default_status=status)
            except ProtocolError as exc:
                raise _client_protocol_error(exc) from exc
            raise BridgeClientError(
                remote.code,
                remote.message,
                status=status,
                retryable=remote.retryable,
                details=remote.details,
                request_id=remote.request_id,
            )
        return payload


def _normalize_base_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("base_url must be a non-empty URL")
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme != "http" or not parsed.netloc:
        raise ValueError("base_url must be an absolute http URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("base_url must not contain credentials, query text, or a fragment")
    host = parsed.hostname
    if host is None:
        raise ValueError("base_url must include a loopback host")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("base_url port is invalid") from exc
    normalized_host = host.rstrip(".").lower()
    if normalized_host != "localhost":
        try:
            address = ipaddress.ip_address(normalized_host)
        except ValueError as exc:
            raise ValueError("base_url host must be a numeric loopback address or localhost") from exc
        if not address.is_loopback:
            raise ValueError("base_url host must be loopback-only")
    path = parsed.path.rstrip("/")
    if not path:
        path = API_PREFIX
    elif path != API_PREFIX:
        raise ValueError(f"base_url path must be exactly {API_PREFIX}")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _read_limited(response: Any) -> bytes:
    declared = response.headers.get("Content-Length") if getattr(response, "headers", None) is not None else None
    if declared:
        try:
            if int(declared) > MAX_RESPONSE_BYTES:
                raise BridgeClientError("response_too_large", "GMAT bridge response is too large", status=502)
        except ValueError:
            pass
    raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise BridgeClientError("response_too_large", "GMAT bridge response is too large", status=502)
    return raw


def _decode_json(raw: bytes, *, status: int) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BridgeClientError(
            "invalid_bridge_response",
            f"GMAT bridge returned invalid JSON with HTTP {status}",
            status=502,
        ) from exc


def _decode_json_or_none(raw: bytes) -> Any | None:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _client_protocol_error(exc: ProtocolError, *, status: int | None = None) -> BridgeClientError:
    return BridgeClientError(
        exc.code,
        exc.message,
        status=status or exc.status,
        retryable=exc.retryable,
        details=exc.details,
        request_id=exc.request_id,
    )
