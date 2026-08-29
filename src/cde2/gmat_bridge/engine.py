"""Entry point for the isolated GMAT engine child process.

This module deliberately performs no GMAT imports at module import time.  The
supervisor can therefore import and spawn ``engine_main`` without loading
``gmatpy`` or any GMAT DLL into the server process.
"""

from __future__ import annotations

from multiprocessing.connection import Connection
from typing import Any, Mapping

from cde2.gmat_bridge.protocol import (
    ProtocolError,
    finite_burn_result_to_wire,
    future_result_to_wire,
    parse_finite_burn_request,
    parse_future_request,
)


def engine_main(connection: Connection, config: Mapping[str, Any]) -> None:
    """Serve one request at a time over a private multiprocessing pipe."""

    backend = None
    gmat_dir = str(config.get("gmat_dir") or "")
    try:
        while True:
            try:
                message = connection.recv()
            except EOFError:
                return
            if not isinstance(message, dict):
                connection.send(_failure(None, "invalid_engine_message", "engine message must be an object"))
                continue
            message_id = message.get("id")
            operation = message.get("operation")
            if operation == "shutdown":
                connection.send({"id": message_id, "ok": True, "result": {"stopped": True}})
                return
            try:
                if backend is None:
                    # Import only inside the child after multiprocessing spawn.
                    from .backend import DirectGmatBackend

                    backend = DirectGmatBackend(
                        gmat_dir=gmat_dir,
                        gmat_release=str(config.get("gmat_release") or "R2026a"),
                        worker_version=str(config.get("worker_version") or "1"),
                        source_revision=str(config.get("source_revision") or ""),
                        source_digest=str(config.get("source_digest") or ""),
                    )
                payload = _execute(backend, operation, message.get("payload"))
                connection.send({"id": message_id, "ok": True, "result": payload})
            except ProtocolError as exc:
                connection.send(
                    _failure(
                        message_id,
                        exc.code,
                        _redact(exc.message, gmat_dir),
                        retryable=exc.retryable,
                        status=exc.status,
                    )
                )
            except Exception as exc:
                from .backend import BackendExecutionError

                if isinstance(exc, BackendExecutionError):
                    code = exc.code
                    retryable = exc.retryable
                else:
                    code = "engine_error"
                    retryable = False
                connection.send(
                    _failure(
                        message_id,
                        code,
                        _redact(str(exc).strip() or type(exc).__name__, gmat_dir),
                        retryable=retryable,
                        status=502,
                    )
                )
    finally:
        try:
            connection.close()
        except OSError:
            pass


def _execute(backend: Any, operation: Any, payload: Any) -> dict[str, Any]:
    if operation == "probe":
        health = backend.health()
        version = backend.version()
        return {
            "ready": health.ready,
            "gmat_release": version.gmat_release,
            "source_revision": version.source_revision,
            "source_digest": version.source_digest,
        }
    if operation == "future_prediction":
        request = parse_future_request(payload)
        return future_result_to_wire(backend.predict_future(request))
    if operation == "finite_burn":
        request_id, state_token, request = parse_finite_burn_request(payload)
        result = backend.plan_finite_burn(request, state_token=state_token)
        return finite_burn_result_to_wire(
            result,
            request_id=request_id,
            state_token=state_token,
        )
    raise ProtocolError(
        "unsupported_operation",
        f"unsupported engine operation {operation!r}",
        status=422,
    )


def _failure(
    message_id: Any,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    status: int = 502,
) -> dict[str, Any]:
    return {
        "id": message_id,
        "ok": False,
        "error": {
            "code": str(code or "engine_error"),
            "message": str(message or "GMAT engine failed")[-2_000:],
            "retryable": bool(retryable),
            "status": int(status),
        },
    }


def _redact(message: str, gmat_dir: str) -> str:
    text = str(message or "GMAT engine failed")
    if gmat_dir:
        variants = {gmat_dir, gmat_dir.replace("\\", "/"), gmat_dir.replace("/", "\\")}
        for value in sorted(variants, key=len, reverse=True):
            if value:
                text = text.replace(value, "<gmat-dir>")
    return text[-2_000:]
