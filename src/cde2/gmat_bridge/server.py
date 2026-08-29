"""Authenticated aiohttp API for the isolated Windows GMAT worker."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import platform
import sys
from dataclasses import dataclass
from typing import Any, Mapping

from aiohttp import web

from cde2.gmat_bridge.protocol import (
    API_PREFIX,
    AUTH_HEADER,
    MAX_JSON_BODY_BYTES,
    ProtocolError,
    error_to_wire,
    health_to_wire,
    parse_finite_burn_request,
    parse_finite_burn_result,
    parse_future_request,
    parse_future_result,
    version_to_wire,
)
from cde2.gmat_bridge.supervisor import GmatWorkerSupervisor, SupervisorError, WorkerConfig


LOGGER = logging.getLogger("cde2.gmat_bridge")
MAX_BODY_BYTES = MAX_JSON_BODY_BYTES
_PUBLIC_STATUSES = frozenset({400, 401, 409, 422, 429, 502, 503, 504})
SUPERVISOR_KEY = web.AppKey("gmat_supervisor", GmatWorkerSupervisor)
PROBE_TASK_KEY = web.AppKey("gmat_probe_task", asyncio.Task)


@dataclass(frozen=True)
class ServerConfig:
    token: str
    worker: WorkerConfig
    client_max_size: int = MAX_BODY_BYTES
    startup_probe: bool = True

    def validated(self) -> "ServerConfig":
        if not isinstance(self.token, str) or len(self.token.encode("utf-8")) < 32:
            raise ValueError("GMAT bridge token must contain at least 32 bytes")
        if "\r" in self.token or "\n" in self.token:
            raise ValueError("GMAT bridge token must be a single line")
        if not 1_024 <= int(self.client_max_size) <= MAX_BODY_BYTES:
            raise ValueError("client_max_size must be between 1 KiB and 4 MiB")
        self.worker.validated()
        return self


CONFIG_KEY = web.AppKey("gmat_server_config", ServerConfig)


def create_app(
    config: ServerConfig,
    *,
    supervisor: GmatWorkerSupervisor | None = None,
) -> web.Application:
    config = config.validated()
    app = web.Application(
        client_max_size=config.client_max_size,
        middlewares=(_error_middleware, _auth_middleware, _response_headers_middleware),
    )
    app[CONFIG_KEY] = config
    app[SUPERVISOR_KEY] = supervisor or GmatWorkerSupervisor(config.worker)
    app.router.add_get(f"{API_PREFIX}/health", _health)
    app.router.add_get(f"{API_PREFIX}/version", _version)
    app.router.add_post(f"{API_PREFIX}/future-prediction", _future_prediction)
    app.router.add_post(f"{API_PREFIX}/finite-burn", _finite_burn)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return app


@web.middleware
async def _error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except ProtocolError as exc:
        return _error_response(
            exc.code,
            exc.message,
            status=exc.status,
            retryable=exc.retryable,
            details=exc.details,
            request_id=exc.request_id,
        )
    except SupervisorError as exc:
        headers = None
        if exc.code in {"queue_full", "circuit_open"}:
            retry_after = exc.details.get("retryAfterSeconds", 1)
            headers = {"Retry-After": str(max(1, int(float(retry_after) + 0.999)))}
        return _error_response(
            exc.code,
            exc.message,
            status=_public_status(exc.status),
            retryable=exc.retryable,
            details=exc.details,
            request_id=exc.request_id,
            headers=headers,
        )
    except web.HTTPRequestEntityTooLarge:
        return _error_response(
            "request_too_large",
            "request body exceeds the bridge limit",
            status=400,
            retryable=False,
        )
    except web.HTTPException as exc:
        if (
            exc.status == 404
            and request.path.startswith("/api/gmat/")
            and not request.path.startswith(f"{API_PREFIX}/")
        ):
            return _error_response(
                "incompatible_api",
                "requested GMAT bridge API major is not supported",
                status=409,
                retryable=False,
            )
        return _error_response(
            "invalid_http_request",
            "GMAT bridge endpoint or method is invalid",
            status=400,
            retryable=False,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # Do not log exception text here: a third-party/native exception may
        # embed request state.  The class is enough for local diagnostics.
        LOGGER.error(
            "unhandled GMAT bridge request failure (%s)",
            type(exc).__name__,
        )
        return _error_response(
            "bridge_internal_error",
            "GMAT bridge failed unexpectedly",
            status=502,
            retryable=False,
        )


@web.middleware
async def _auth_middleware(request: web.Request, handler):
    config = request.app[CONFIG_KEY]
    supplied = request.headers.get(AUTH_HEADER, "")
    if not supplied or not hmac.compare_digest(supplied, config.token):
        return _error_response(
            "unauthorized",
            "missing or invalid GMAT bridge token",
            status=401,
            retryable=False,
            headers={"WWW-Authenticate": "CDE2-GMAT-Token"},
        )
    return await handler(request)


@web.middleware
async def _response_headers_middleware(request: web.Request, handler):
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


async def _health(request: web.Request) -> web.Response:
    status = request.app[SUPERVISOR_KEY].status()
    return _json_response(health_to_wire(status), status=200 if status.get("ready") else 503)


async def _version(request: web.Request) -> web.Response:
    config = request.app[CONFIG_KEY]
    payload = version_to_wire(
        worker_version=config.worker.worker_version,
        gmat_release=config.worker.gmat_release,
        source_commit=config.worker.source_revision,
        source_digest=config.worker.source_digest,
        python_version=platform.python_version(),
        platform=f"{sys.platform}-{platform.machine()}",
    )
    return _json_response(payload)


async def _future_prediction(request: web.Request) -> web.Response:
    payload = await _read_json(request)
    # Validate before queue admission. The child validates independently too.
    parsed_request = parse_future_request(payload)
    result = await request.app[SUPERVISOR_KEY].submit_future(payload)
    try:
        parse_future_result(result, expected=parsed_request)
    except ProtocolError as exc:
        raise _bad_engine_response(exc, request_id=parsed_request.request_id) from exc
    return _json_response(result)


async def _finite_burn(request: web.Request) -> web.Response:
    payload = await _read_json(request)
    request_id, state_token, parsed_request = parse_finite_burn_request(payload)
    result = await request.app[SUPERVISOR_KEY].submit_finite_burn(payload)
    try:
        parse_finite_burn_result(
            result,
            expected_request_id=request_id,
            expected_state_token=state_token,
            expected_request=parsed_request,
        )
    except ProtocolError as exc:
        raise _bad_engine_response(exc, request_id=request_id) from exc
    return _json_response(result)


async def _read_json(request: web.Request) -> dict[str, Any]:
    if request.content_type != "application/json":
        raise ProtocolError(
            "invalid_content_type",
            "Content-Type must be application/json",
            status=400,
        )
    try:
        raw = await request.read()
        value = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ProtocolError("invalid_json", "request body must be UTF-8 JSON", status=400) from exc
    except json.JSONDecodeError as exc:
        raise ProtocolError("invalid_json", "request body is not valid JSON", status=400) from exc
    if not isinstance(value, dict):
        raise ProtocolError("invalid_type", "request body must be a JSON object", status=400)
    return value


def _bad_engine_response(exc: ProtocolError, *, request_id: str) -> ProtocolError:
    return ProtocolError(
        "invalid_engine_result",
        f"GMAT engine returned an invalid result: {exc.message}",
        status=502,
        retryable=False,
        request_id=request_id,
    )


def _public_status(value: Any) -> int:
    try:
        status = int(value)
    except (TypeError, ValueError):
        return 502
    if status in _PUBLIC_STATUSES:
        return status
    return 502 if status >= 500 else 422


async def _on_startup(app: web.Application) -> None:
    supervisor = app[SUPERVISOR_KEY]
    await supervisor.start(probe=False)
    if app[CONFIG_KEY].startup_probe:
        app[PROBE_TASK_KEY] = asyncio.create_task(_initial_probe(supervisor), name="gmat-initial-probe")


async def _initial_probe(supervisor: GmatWorkerSupervisor) -> None:
    try:
        await supervisor.probe()
    except SupervisorError as exc:
        LOGGER.warning("GMAT engine startup probe failed: %s", exc.code)
    except asyncio.CancelledError:
        raise


async def _on_cleanup(app: web.Application) -> None:
    task = app.get(PROBE_TASK_KEY)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await app[SUPERVISOR_KEY].shutdown()


def _error_response(
    code: str,
    message: str,
    *,
    status: int,
    retryable: bool,
    details: Mapping[str, Any] | None = None,
    request_id: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> web.Response:
    return _json_response(
        error_to_wire(
            code,
            message,
            request_id=request_id,
            retryable=retryable,
            details=details,
        ),
        status=status,
        headers=headers,
    )


def _json_response(
    payload: Mapping[str, Any],
    *,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
) -> web.Response:
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(text.encode("utf-8")) > MAX_BODY_BYTES:
        raise ProtocolError(
            "response_too_large",
            "GMAT bridge response exceeds the 4 MiB limit",
            status=502,
            retryable=False,
        )
    response_headers = dict(headers or {})
    response_headers.setdefault("Cache-Control", "no-store")
    response_headers.setdefault("X-Content-Type-Options", "nosniff")
    return web.Response(
        text=text,
        status=status,
        headers=response_headers,
        content_type="application/json",
        charset="utf-8",
    )
