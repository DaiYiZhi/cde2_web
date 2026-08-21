"""Loopback-only aiohttp application and blocking launcher entry point."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import sys
import webbrowser
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import WSMsgType, web

from .controller import OperatorController, OperatorError
from .events import EventHub
from .file_picker import NativeFilePicker


AUTH_HEADER = "X-CDE2-Operator-Token"
API_ROOT = "/api/operator/v1"
CONTROLLER_KEY: web.AppKey[OperatorController] = web.AppKey("operator_controller", OperatorController)
TOKEN_KEY: web.AppKey[str] = web.AppKey("operator_token", str)
SHUTDOWN_KEY: web.AppKey[asyncio.Event] = web.AppKey("operator_shutdown", asyncio.Event)
PICKER_KEY: web.AppKey[Any] = web.AppKey("operator_file_picker", object)


def create_operator_app(
    root: Path,
    *,
    config_path: Path | None = None,
    token: str | None = None,
    workflow_timeout: float = 10.0,
) -> web.Application:
    """Create the testable aiohttp app without binding a network interface."""
    root = root.resolve()
    shutdown_event = asyncio.Event()
    auth_token = token or secrets.token_urlsafe(32)
    events = EventHub()
    app = web.Application(client_max_size=1024 * 1024, middlewares=[_security_middleware])
    controller = OperatorController(
        root,
        config_path=config_path,
        events=events,
        shutdown_callback=shutdown_event.set,
        workflow_timeout=workflow_timeout,
    )
    app[CONTROLLER_KEY] = controller
    app[TOKEN_KEY] = auth_token
    app[SHUTDOWN_KEY] = shutdown_event
    app[PICKER_KEY] = (
        NativeFilePicker(root)
        if controller.platform_info()["environment"] != "wsl"
        else None
    )

    app.router.add_get("/", _operator_page)
    app.router.add_get("/operator.html", _operator_page)
    app.router.add_get(f"{API_ROOT}/bootstrap", _bootstrap)
    app.router.add_post(f"{API_ROOT}/preview", _preview)
    app.router.add_put(f"{API_ROOT}/config", _update_config)
    app.router.add_post(f"{API_ROOT}/actions", _actions)
    app.router.add_get(f"{API_ROOT}/services/gmat-bridge", _gmat_bridge_service)
    app.router.add_post(f"{API_ROOT}/files/pick", _pick_files)
    app.router.add_get(f"{API_ROOT}/logs", _logs)
    app.router.add_get(f"{API_ROOT}/events", _events)
    assets = root / "static/assets"
    if assets.is_dir():
        app.router.add_static("/assets/", assets, show_index=False, append_version=False)
        app.router.add_static("/static/assets/", assets, show_index=False, append_version=False)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return app


@web.middleware
async def _security_middleware(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    if not _local_request(request):
        return _json_error(403, "forbidden_host", "operator only accepts local same-origin requests")
    if request.path.startswith(API_ROOT) and request.path != f"{API_ROOT}/events":
        supplied = request.headers.get(AUTH_HEADER, "")
        expected = request.app[TOKEN_KEY]
        if not supplied or not secrets.compare_digest(supplied, expected):
            return _json_error(401, "unauthorized", "operator token is missing or invalid")
    try:
        response = await handler(request)
    except OperatorError as exc:
        return web.json_response(exc.to_dict(), status=exc.status, headers=_no_store_headers())
    except web.HTTPException:
        raise
    except json.JSONDecodeError:
        return _json_error(400, "invalid_json", "request body must be valid JSON")
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; font-src 'self'; frame-ancestors 'none'")
    return response


async def _on_startup(app: web.Application) -> None:
    await app[CONTROLLER_KEY].initialize()


async def _on_cleanup(app: web.Application) -> None:
    await app[CONTROLLER_KEY].shutdown()


async def _operator_page(request: web.Request) -> web.Response:
    static_html = request.app[CONTROLLER_KEY].root / "static/operator.html"
    if static_html.is_file():
        content = await asyncio.to_thread(static_html.read_text, encoding="utf-8")
    else:
        content = """<!doctype html><html><head><meta charset=\"UTF-8\"><title>CDE2 Operator</title></head><body><main><h1>CDE2 Operator</h1><p>Operator frontend has not been built. Run npm run build.</p></main></body></html>"""
    token_json = json.dumps(request.app[TOKEN_KEY])
    injection = (
        "<script>(function(){try{var t=" + token_json + ";"
        "sessionStorage.setItem('cde2.operator.authToken.v1',t);"
        "if(!location.hash){history.replaceState(null,'',location.pathname+location.search+'#run');}"
        "}catch(e){}})();</script>"
    )
    if "</head>" in content:
        content = content.replace("</head>", injection + "</head>", 1)
    else:
        content = injection + content
    return web.Response(text=content, content_type="text/html", headers=_no_store_headers())


async def _bootstrap(request: web.Request) -> web.Response:
    return _json(request.app[CONTROLLER_KEY].bootstrap())


async def _preview(request: web.Request) -> web.Response:
    body = await _json_body(request)
    return _json(request.app[CONTROLLER_KEY].preview(body.get("config")))


async def _update_config(request: web.Request) -> web.Response:
    body = await _json_body(request)
    payload = await request.app[CONTROLLER_KEY].update_config(body.get("revision"), body.get("config"))
    return _json(payload)


async def _actions(request: web.Request) -> web.Response:
    body = await _json_body(request)
    return _json(await request.app[CONTROLLER_KEY].action(body))


async def _gmat_bridge_service(request: web.Request) -> web.Response:
    return _json(await request.app[CONTROLLER_KEY].gmat_service_status())


async def _pick_files(request: web.Request) -> web.Response:
    body = await _json_body(request)
    picker = request.app[PICKER_KEY]
    if picker is None:
        raise OperatorError(
            501,
            "capability_unavailable",
            "file picker is unavailable in WSL; enter a POSIX path manually",
            details={"capability": "filePicker"},
        )
    try:
        payload = await picker.pick(body)
    except ValueError as exc:
        raise OperatorError(422, "file_picker_request", str(exc)) from exc
    return _json(payload)


async def _logs(request: web.Request) -> web.Response:
    after = _query_int(request, "after", 0, minimum=0)
    limit = _query_int(request, "limit", 5000, minimum=1)
    run_id = request.query.get("runId") or None
    slot = request.query.get("slot") or request.query.get("process") or None
    return _json(request.app[CONTROLLER_KEY].logs(
        after=after, limit=limit, run_id=run_id, slot=slot
    ))


async def _events(request: web.Request) -> web.StreamResponse:
    socket = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024)
    await socket.prepare(request)
    try:
        message = await asyncio.wait_for(socket.receive(), timeout=5.0)
    except asyncio.TimeoutError:
        await socket.close(code=4001, message=b"authentication timeout")
        return socket
    if message.type != WSMsgType.TEXT:
        await socket.close(code=4001, message=b"authentication required")
        return socket
    try:
        auth = json.loads(message.data)
    except json.JSONDecodeError:
        await socket.close(code=4001, message=b"invalid authentication frame")
        return socket
    supplied = auth.get("token") if isinstance(auth, dict) else None
    if not isinstance(supplied, str) or not secrets.compare_digest(supplied, request.app[TOKEN_KEY]):
        await socket.close(code=4001, message=b"invalid operator token")
        return socket

    subscription_id, subscription = await request.app[CONTROLLER_KEY].events.subscribe()
    receive_task: asyncio.Task[web.WSMessage] | None = None
    event_task: asyncio.Task[dict[str, Any]] | None = None
    try:
        await socket.send_json({
            "type": "snapshot",
            "seq": request.app[CONTROLLER_KEY].events.sequence,
            "payload": {"processes": request.app[CONTROLLER_KEY].supervisor.snapshots()},
        })
        receive_task = asyncio.create_task(socket.receive())
        while not socket.closed:
            event_task = asyncio.create_task(subscription.queue.get())
            done, _ = await asyncio.wait(
                (receive_task, event_task), return_when=asyncio.FIRST_COMPLETED
            )
            if receive_task in done:
                incoming = receive_task.result()
                if incoming.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING, WSMsgType.ERROR):
                    if event_task not in done:
                        event_task.cancel()
                    break
                receive_task = asyncio.create_task(socket.receive())
            if event_task in done:
                event = event_task.result()
                if subscription.dropped:
                    event = dict(event)
                    payload = dict(event.get("payload") or {})
                    payload["dropped"] = subscription.dropped
                    event["payload"] = payload
                    subscription.dropped = 0
                await socket.send_json(event)
            else:
                event_task.cancel()
                try:
                    await event_task
                except asyncio.CancelledError:
                    pass
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        for task in (receive_task, event_task):
            if task is not None and not task.done():
                task.cancel()
        await request.app[CONTROLLER_KEY].events.unsubscribe(subscription_id)
        await socket.close()
    return socket


async def _json_body(request: web.Request) -> dict[str, Any]:
    try:
        value = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise OperatorError(400, "invalid_json", "request body must be valid JSON") from exc
    if not isinstance(value, dict):
        raise OperatorError(422, "invalid_body", "request body must be an object")
    return value


def _query_int(request: web.Request, name: str, default: int, *, minimum: int) -> int:
    raw = request.query.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise OperatorError(422, "invalid_query", f"{name} must be an integer") from exc
    if value < minimum:
        raise OperatorError(422, "invalid_query", f"{name} must be at least {minimum}")
    return value


def _json(payload: Any, *, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers=_no_store_headers())


def _json_error(status: int, code: str, message: str) -> web.Response:
    return _json({"error": message, "code": code, "message": message}, status=status)


def _no_store_headers() -> dict[str, str]:
    return {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _local_request(request: web.Request) -> bool:
    raw_host = request.host.lower()
    if raw_host.startswith("["):
        host = raw_host.split("]", 1)[0] + "]"
    else:
        host = raw_host.split(":", 1)[0]
    if host not in ("127.0.0.1", "localhost", "[::1]"):
        return False
    origin = request.headers.get("Origin")
    if not origin:
        return True
    try:
        from urllib.parse import urlsplit
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1") and parsed.netloc.lower() == raw_host


def run_operator(
    root: Path,
    port: int = 8787,
    open_browser: bool = True,
    config_path: Path | None = None,
) -> int:
    """Run the local operator until Ctrl+C or the shutdown API is invoked."""
    try:
        return asyncio.run(_serve_operator(root, port, open_browser, config_path))
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        print(f"[operator] failed to bind 127.0.0.1:{port}: {exc}", file=sys.stderr)
        return 1


async def _serve_operator(
    root: Path, port: int, open_browser: bool, config_path: Path | None
) -> int:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port < 65536:
        print(f"[operator] invalid port: {port!r}", file=sys.stderr)
        return 2
    token = secrets.token_urlsafe(32)
    app = create_operator_app(root, config_path=config_path, token=token)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    try:
        await site.start()
        sockets = list(site._server.sockets) if site._server is not None else []  # type: ignore[union-attr]
        actual_port = int(sockets[0].getsockname()[1]) if sockets else port
        url = f"http://127.0.0.1:{actual_port}/#token={token}"
        print(f"[operator] {url}")
        if open_browser and os.name == "nt":
            await asyncio.to_thread(webbrowser.open, url)
        shutdown_event = app[SHUTDOWN_KEY]
        loop = asyncio.get_running_loop()
        installed: list[signal.Signals] = []
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, shutdown_event.set)
                installed.append(signum)
            except (NotImplementedError, RuntimeError):
                pass
        await shutdown_event.wait()
        for signum in installed:
            loop.remove_signal_handler(signum)
        return 0
    finally:
        await runner.cleanup()
