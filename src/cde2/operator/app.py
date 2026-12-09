"""Loopback-only aiohttp application and blocking launcher entry point."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import signal
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Awaitable, Callable
from weakref import WeakSet

from aiohttp import WSCloseCode, WSMsgType, web

from cde2.runtime.paths import runtime_paths
from cde2.maneuvers.model import ManeuverError, parse_plan
from cde2.maneuvers.storage import PlanStore

from cde2.operator.controller import OperatorController, OperatorError
from cde2.operator.events import EventHub
from cde2.operator.file_picker import NativeFilePicker
from cde2.operator.persistence import ConfigStore
from cde2.operator.supervisor import FINAL_STATES


AUTH_HEADER = "X-CDE2-Operator-Token"
API_ROOT = "/api/operator/v1"
CONTROLLER_KEY: web.AppKey[OperatorController] = web.AppKey("operator_controller", OperatorController)
TOKEN_KEY: web.AppKey[str] = web.AppKey("operator_token", str)
SHUTDOWN_KEY: web.AppKey[asyncio.Event] = web.AppKey("operator_shutdown", asyncio.Event)
PICKER_KEY: web.AppKey[Any] = web.AppKey("operator_file_picker", object)
INSTANCE_KEY: web.AppKey[dict[str, str]] = web.AppKey("operator_instance", dict)
STATIC_ROOT_KEY: web.AppKey[Path] = web.AppKey("operator_static_root", Path)
WEBSOCKETS_KEY: web.AppKey[WeakSet[web.WebSocketResponse]] = web.AppKey(
    "operator_websockets", WeakSet
)

INSTANCE_STATE_NAME = "operator-instance-v1.json"
STATIC_ROOT_ENV = "CDE2_STATIC_ROOT"


def create_operator_app(
    root: Path,
    *,
    config_path: Path | None = None,
    token: str | None = None,
    workflow_timeout: float = 10.0,
) -> web.Application:
    """Create the testable aiohttp app without binding a network interface."""
    root = root.resolve()
    static_root = _resolve_static_root(root)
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
    app[STATIC_ROOT_KEY] = static_root
    app[WEBSOCKETS_KEY] = WeakSet()
    app[INSTANCE_KEY] = {
        "id": secrets.token_urlsafe(24),
        "rootFingerprint": _root_fingerprint(root),
        "ownerFingerprint": _owner_fingerprint(controller.store),
    }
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
    app.router.add_get(f"{API_ROOT}/maneuvers/plans", _maneuver_plans)
    app.router.add_get(f"{API_ROOT}/maneuvers/plans/{{plan_id}}", _maneuver_plans)
    app.router.add_put(f"{API_ROOT}/maneuvers/plans/{{plan_id}}", _maneuver_plans)
    app.router.add_post(f"{API_ROOT}/files/pick", _pick_files)
    app.router.add_get(f"{API_ROOT}/logs", _logs)
    app.router.add_get(f"{API_ROOT}/events", _events)
    assets = static_root / "assets"
    if assets.is_dir():
        app.router.add_static("/assets/", assets, show_index=False, append_version=False)
        app.router.add_static("/static/assets/", assets, show_index=False, append_version=False)
    app.on_startup.append(_on_startup)
    app.on_shutdown.append(_on_shutdown)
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


async def _on_shutdown(app: web.Application) -> None:
    """Release authenticated event sockets before aiohttp waits for handlers.

    ``AppRunner.cleanup`` otherwise leaves each live Operator browser WebSocket
    request running until aiohttp's shutdown timeout.  The public ``stop``
    command has a shorter ownership-verification timeout, so an open dashboard
    could make a clean shutdown look like a failure even though every workload
    had already stopped.
    """

    sockets = tuple(app[WEBSOCKETS_KEY])
    if sockets:
        await asyncio.gather(
            *(
                socket.close(
                    code=WSCloseCode.GOING_AWAY,
                    message=b"operator shutdown",
                )
                for socket in sockets
            ),
            return_exceptions=True,
        )


async def _on_cleanup(app: web.Application) -> None:
    await app[CONTROLLER_KEY].shutdown()


async def _operator_page(request: web.Request) -> web.Response:
    static_html = request.app[STATIC_ROOT_KEY] / "operator.html"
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
    payload = request.app[CONTROLLER_KEY].bootstrap()
    payload["operatorInstance"] = dict(request.app[INSTANCE_KEY])
    return _json(payload)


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


async def _maneuver_plans(request: web.Request) -> web.Response:
    """Portable plan files only; execution requires a fresh streamer preview."""
    store = PlanStore(runtime_paths().data_root)
    plan_id = request.match_info.get("plan_id")
    try:
        if request.method == "PUT":
            plan = parse_plan(await _json_body(request))
            if plan.id != plan_id:
                raise ManeuverError("plan_id_mismatch", "URL and plan IDs differ")
            return _json({"saved": await asyncio.to_thread(store.save, plan)})
        if plan_id:
            plan = await asyncio.to_thread(store.load, plan_id)
            return _json({"plan": plan.to_dict()})
        return _json({"plans": await asyncio.to_thread(store.list)})
    except FileNotFoundError:
        return _json_error(404, "plan_missing", "Plan file not found")
    except (ValueError, OSError) as exc:
        return _json_error(422, getattr(exc, "code", "invalid_plan"), str(exc))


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
    after = _query_int(request, "after", 0, minimum=0) if "after" in request.query else None
    limit = _query_int(request, "limit", 5000, minimum=1)
    run_id = request.query.get("runId") or None
    slot = request.query.get("slot") or request.query.get("process") or None
    return _json(request.app[CONTROLLER_KEY].logs(
        after=after, limit=limit, run_id=run_id, slot=slot
    ))


async def _events(request: web.Request) -> web.StreamResponse:
    socket = web.WebSocketResponse(
        heartbeat=30,
        max_msg_size=64 * 1024,
        timeout=2.0,
    )
    await socket.prepare(request)
    request.app[WEBSOCKETS_KEY].add(socket)
    subscription_id: int | None = None
    receive_task: asyncio.Task[web.WSMessage] | None = None
    event_task: asyncio.Task[dict[str, Any]] | None = None
    try:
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
        if not isinstance(supplied, str) or not secrets.compare_digest(
            supplied, request.app[TOKEN_KEY]
        ):
            await socket.close(code=4001, message=b"invalid operator token")
            return socket

        subscription_id, subscription = await request.app[CONTROLLER_KEY].events.subscribe()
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
        pending = [
            task
            for task in (receive_task, event_task)
            if task is not None and not task.done()
        ]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if subscription_id is not None:
            await request.app[CONTROLLER_KEY].events.unsubscribe(subscription_id)
        request.app[WEBSOCKETS_KEY].discard(socket)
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
    *,
    start_demo: bool = False,
    run_id: str = "",
    source_digest: str = "",
    build_config: str = "Release",
) -> int:
    """Run the local operator until Ctrl+C or the shutdown API is invoked."""
    if start_demo:
        try:
            existing = _existing_operator_status(
                root,
                expected_port=port,
                config_path=config_path,
                expected_source_digest=source_digest,
                expected_build_config=build_config,
            )
        except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError) as exc:
            print(f"[operator] refusing to reuse an unverified Operator: {exc}", file=sys.stderr)
            return 1
        if existing is not None and existing.get("compatible") is False:
            print("[operator] upgrading the authenticated Operator for this state directory")
            if stop_operator(
                root, expected_port=port, config_path=config_path, timeout=30.0,
                expected_run_id=existing.get("runId") or "",
                expected_instance_id=existing["instanceId"],
            ) != 0:
                return 1
            existing = None
        if existing is not None:
            resumed = False
            if not existing["completeReady"]:
                if not existing["demoIdle"]:
                    states = ", ".join(
                        f"{slot}={state}"
                        for slot, state in existing["processStates"].items()
                    )
                    print(
                        "[operator] an authenticated Operator already exists but its "
                        f"complete demo is neither ready nor idle ({states})",
                        file=sys.stderr,
                    )
                    return 1
                try:
                    existing = _resume_existing_operator_demo(
                        root,
                        expected_port=port,
                        config_path=config_path,
                        expected_source_digest=source_digest,
                        expected_build_config=build_config,
                        existing=existing,
                    )
                except (
                    OSError,
                    ValueError,
                    json.JSONDecodeError,
                    urllib.error.URLError,
                ) as exc:
                    print(
                        f"[operator] could not resume the existing idle Operator: {exc}",
                        file=sys.stderr,
                    )
                    return 1
                resumed = True
            print(f"[operator] {existing['url']}")
            if resumed:
                print(
                    "[operator] resumed the complete demo in the existing authenticated Operator"
                )
            print(
                "[operator] attached read-only to an existing complete demo; "
                "complete demo is ready"
            )
            print(
                "[operator] attachment remains in the foreground; Ctrl+C detaches "
                "without stopping the existing run"
            )
            try:
                _wait_for_existing_operator(
                    root,
                    config_path=config_path,
                    existing=existing,
                )
            except KeyboardInterrupt:
                print(
                    "[operator] detached from the existing complete demo; "
                    "the existing run was not stopped"
                )
            return 0
    try:
        return asyncio.run(
            _serve_operator(
                root,
                port,
                open_browser,
                config_path,
                start_demo=start_demo,
                run_id=run_id,
                source_digest=source_digest,
                build_config=build_config,
            )
        )
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        print(f"[operator] failed to bind 127.0.0.1:{port}: {exc}", file=sys.stderr)
        return 1


async def _serve_operator(
    root: Path,
    port: int,
    open_browser: bool,
    config_path: Path | None,
    *,
    start_demo: bool = False,
    run_id: str = "",
    source_digest: str = "",
    build_config: str = "Release",
) -> int:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port < 65536:
        print(f"[operator] invalid port: {port!r}", file=sys.stderr)
        return 2
    token = secrets.token_urlsafe(32)
    try:
        app = create_operator_app(root, config_path=config_path, token=token)
    except ValueError as exc:
        print(f"[operator] startup configuration error: {exc}", file=sys.stderr)
        return 2
    # Keep the server-side graceful-shutdown bound comfortably below the
    # authenticated stop command's 15-second ownership-verification window.
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=5.0)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    state_path: Path | None = None
    installed: list[signal.Signals] = []
    try:
        await site.start()
        sockets = list(site._server.sockets) if site._server is not None else []  # type: ignore[union-attr]
        actual_port = int(sockets[0].getsockname()[1]) if sockets else port
        state_path = _instance_state_path(app[CONTROLLER_KEY].store)
        _write_instance_state(
            state_path,
            {
                "schemaVersion": 1,
                "instanceId": app[INSTANCE_KEY]["id"],
                "rootFingerprint": app[INSTANCE_KEY]["rootFingerprint"],
                "ownerFingerprint": app[INSTANCE_KEY]["ownerFingerprint"],
                "port": actual_port,
                "pid": os.getpid(),
                "processStartTicks": _process_start_ticks(os.getpid()),
                "token": token,
                "runId": run_id,
                "sourceDigest": source_digest,
                "buildConfig": build_config,
            },
        )
        url = f"http://127.0.0.1:{actual_port}/#token={token}"
        print(f"[operator] {url}")
        shutdown_event = app[SHUTDOWN_KEY]
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, shutdown_event.set)
                installed.append(signum)
            except (NotImplementedError, RuntimeError):
                pass
        if start_demo:
            controller = app[CONTROLLER_KEY]
            preview = controller.current_preview()
            demo_task = asyncio.create_task(
                controller.action({
                    "action": "workflow.startDemo",
                    "configRevision": controller.revision,
                    "previewHash": preview.preview_hash,
                }),
                name="operator-start-demo",
            )
            shutdown_wait = asyncio.create_task(
                shutdown_event.wait(), name="operator-start-demo-shutdown"
            )
            try:
                done, _ = await asyncio.wait(
                    (demo_task, shutdown_wait), return_when=asyncio.FIRST_COMPLETED
                )
                if shutdown_wait in done and demo_task not in done:
                    await controller.shutdown()
                    try:
                        await demo_task
                    except (OperatorError, asyncio.CancelledError):
                        pass
                    return 0
                shutdown_wait.cancel()
                try:
                    await shutdown_wait
                except asyncio.CancelledError:
                    pass
                result = await demo_task
            except OperatorError as exc:
                print(
                    f"[operator] complete demo failed ({exc.code}): {exc.message}",
                    file=sys.stderr,
                )
                return 1
            print(f"[operator] {result.get('message', 'complete demo is ready')}")
        if open_browser and os.name == "nt":
            await asyncio.to_thread(webbrowser.open, url)
        await shutdown_event.wait()
        return 0
    finally:
        loop = asyncio.get_running_loop()
        for signum in installed:
            loop.remove_signal_handler(signum)
        # Keep the authenticated ownership sidecar until aiohttp has actually
        # released 8787.  ``stop`` treats sidecar removal as clean-exit proof,
        # so deleting it before runner cleanup creates a small false-success
        # window in which a following start can still collide with the socket.
        await runner.cleanup()
        if state_path is not None:
            _remove_instance_state(state_path, app[INSTANCE_KEY]["id"])


def stop_operator(
    root: Path,
    *,
    expected_port: int | None = None,
    config_path: Path | None = None,
    timeout: float = 15.0,
    expected_run_id: str = "",
    expected_instance_id: str = "",
) -> int:
    """Authenticate and stop only the Operator instance owned by this root."""
    root = root.resolve()
    store = ConfigStore(root, config_path)
    state_path = _instance_state_path(store)
    state_identity_validated = False
    from .ownership import ChildRuns
    children = ChildRuns.for_state(store.path.parent)
    try:
        state = _read_instance_state(state_path)
        port = state.get("port")
        token = state.get("token")
        instance_id = state.get("instanceId")
        fingerprint = state.get("rootFingerprint")
        run_id = state.get("runId")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("instance state has an invalid port")
        if expected_port is not None and port != expected_port:
            raise ValueError(
                f"running Operator state uses port {port}, not requested port {expected_port}"
            )
        if not isinstance(token, str) or not token:
            raise ValueError("instance state has no authentication token")
        if not isinstance(instance_id, str) or not instance_id:
            raise ValueError("instance state has no instance id")
        _validate_instance_owner(state, store)
        if expected_run_id and run_id != expected_run_id:
            raise ValueError("instance state belongs to a different start run")
        if expected_instance_id and instance_id != expected_instance_id:
            raise ValueError("the Operator instance changed before shutdown")
        state_identity_validated = True

        base_url = f"http://127.0.0.1:{port}{API_ROOT}"
        bootstrap = _operator_request(
            f"{base_url}/bootstrap", token=token, timeout=timeout
        )
        identity = bootstrap.get("operatorInstance")
        if not isinstance(identity, dict):
            raise ValueError("listening service did not return an Operator identity")
        if (
            identity.get("id") != instance_id
            or identity.get("rootFingerprint") != fingerprint
            or (state.get("ownerFingerprint") is not None
                and identity.get("ownerFingerprint") != state["ownerFingerprint"])
        ):
            raise ValueError("listening service is not this project's Operator instance")
        response = _operator_request(
            f"{base_url}/actions",
            token=token,
            timeout=timeout,
            payload={"action": "system.shutdown"},
        )
        if response.get("ok") is not True or response.get("action") != "system.shutdown":
            raise ValueError("Operator did not acknowledge shutdown")
        print(f"[operator] shutdown requested for verified instance on 127.0.0.1:{port}")
        if not _wait_for_verified_operator_exit(
            state_path,
            state,
            timeout=timeout,
        ):
            print(
                "[operator] verified Operator acknowledged shutdown but did not exit "
                f"within {timeout:.1f} seconds",
                file=sys.stderr,
            )
            return 1
        print(f"[operator] verified instance on 127.0.0.1:{port} has stopped")
        return 0
    except FileNotFoundError:
        # A clean Operator exit removes its own sidecar.  Absence therefore
        # proves that there is no project-owned instance we are authorized to
        # address and makes repeated ``stop`` calls a safe no-op.  In contrast,
        # an existing but stale/unverifiable sidecar remains a hard failure.
        if children and not expected_run_id and not expected_instance_id:
            children.recover()
        print("[operator] no persisted Operator instance; already stopped")
        return 0
    except urllib.error.URLError as exc:
        if "state" in locals() and _state_process_definitely_dead(state):
            stale_id = state.get("instanceId")
            if isinstance(stale_id, str) and stale_id:
                if children and state_identity_validated:
                    children.recover()
                _remove_instance_state(state_path, stale_id)
                print("[operator] removed stale instance state; already stopped")
                return 0
        if (
            expected_run_id
            and state_identity_validated
            and "state" in locals()
            and state.get("runId") == expected_run_id
            and _state_process_matches(state)
        ):
            pid = int(state["pid"])
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + min(max(timeout, 1.0), 20.0)
            while time.monotonic() < deadline and _state_process_matches(state):
                time.sleep(0.1)
            if not _state_process_matches(state):
                stale_id = state.get("instanceId")
                if isinstance(stale_id, str) and stale_id:
                    _remove_instance_state(state_path, stale_id)
                print(f"[operator] stopped verified run {expected_run_id} by PID fallback")
                return 0
        print(f"[operator] refusing to stop an unverified Operator: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[operator] refusing to stop an unverified Operator: {exc}", file=sys.stderr)
        return 1


def _existing_operator_status(
    root: Path,
    *,
    expected_port: int,
    config_path: Path | None,
    expected_source_digest: str,
    expected_build_config: str,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    """Return an authenticated compatible demo, or ``None`` after safe stale cleanup."""

    root = root.resolve()
    store = ConfigStore(root, config_path)
    state_path = _instance_state_path(store)
    try:
        state = _read_instance_state(state_path)
    except FileNotFoundError:
        return None
    try:
        port = state.get("port")
        token = state.get("token")
        instance_id = state.get("instanceId")
        fingerprint = state.get("rootFingerprint")
        if port != expected_port:
            raise ValueError(f"existing Operator uses port {port}, not {expected_port}")
        if not isinstance(token, str) or not token:
            raise ValueError("instance state has no authentication token")
        if not isinstance(instance_id, str) or not instance_id:
            raise ValueError("instance state has no instance id")
        _validate_instance_owner(state, store)
        base_url = f"http://127.0.0.1:{port}{API_ROOT}"
        bootstrap = _operator_request(f"{base_url}/bootstrap", token=token, timeout=timeout)
        identity = bootstrap.get("operatorInstance")
        if not isinstance(identity, dict) or identity.get("id") != instance_id:
            raise ValueError("listening service is not the persisted Operator instance")
        if identity.get("rootFingerprint") != fingerprint or (
            state.get("ownerFingerprint") is not None
            and identity.get("ownerFingerprint") != state["ownerFingerprint"]
        ):
            raise ValueError("listening Operator belongs to a different project root")
        compatible = (fingerprint == _root_fingerprint(root)
                      and state.get("sourceDigest") == expected_source_digest
                      and state.get("buildConfig") == expected_build_config)
        processes = bootstrap.get("processes")
        ready_slots = ("jolt", "dashboard", "streamer")
        process_states = {
            slot: (
                processes[slot].get("state")
                if isinstance(processes, dict) and isinstance(processes.get(slot), dict)
                else None
            )
            for slot in ready_slots
        }
        process_ready = all(state == "ready" for state in process_states.values())
        process_idle = all(state in FINAL_STATES for state in process_states.values())
        complete_ready = process_ready and all(processes[slot].get("kind") == f"workflow.demo.{slot}" for slot in ready_slots)
        previews = bootstrap.get("previews")
        return {
            "compatible": compatible,
            "completeReady": complete_ready,
            "demoIdle": process_idle,
            "processStates": process_states,
            "revision": bootstrap.get("revision"),
            "previewHash": previews.get("previewHash") if isinstance(previews, dict) else None,
            "url": f"http://127.0.0.1:{port}/#token={token}",
            "runId": state.get("runId"),
            "instanceId": instance_id,
            "rootFingerprint": fingerprint,
            "port": port,
            "token": token,
        }
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError):
        if _state_process_definitely_dead(state):
            instance_id = state.get("instanceId")
            if isinstance(instance_id, str) and instance_id:
                _remove_instance_state(state_path, instance_id)
                return None
        raise


def _resume_existing_operator_demo(
    root: Path,
    *,
    expected_port: int,
    config_path: Path | None,
    expected_source_digest: str,
    expected_build_config: str,
    existing: dict[str, Any],
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Start the complete demo inside one verified, fully idle Operator."""

    if existing.get("completeReady") is True:
        return existing
    if existing.get("demoIdle") is not True:
        raise ValueError("the existing Operator demo is not fully idle")
    revision = existing.get("revision")
    preview_hash = existing.get("previewHash")
    token = existing.get("token")
    instance_id = existing.get("instanceId")
    port = existing.get("port")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise ValueError("the existing Operator returned an invalid config revision")
    if not isinstance(preview_hash, str) or not preview_hash:
        raise ValueError("the existing Operator returned no command preview hash")
    if not isinstance(token, str) or not token:
        raise ValueError("the existing Operator has no authentication token")
    if port != expected_port:
        raise ValueError("the existing Operator port changed before resume")

    response = _operator_request(
        f"http://127.0.0.1:{port}{API_ROOT}/actions",
        token=token,
        timeout=timeout,
        payload={
            "action": "workflow.startDemo",
            "configRevision": revision,
            "previewHash": preview_hash,
        },
    )
    if response.get("ok") is not True or response.get("action") != "workflow.startDemo":
        raise ValueError("the existing Operator did not acknowledge complete-demo startup")

    deadline = time.monotonic() + min(max(timeout, 0.1), 30.0)
    while True:
        refreshed = _existing_operator_status(
            root,
            expected_port=expected_port,
            config_path=config_path,
            expected_source_digest=expected_source_digest,
            expected_build_config=expected_build_config,
            timeout=min(5.0, max(0.1, timeout)),
        )
        if refreshed is None or refreshed.get("instanceId") != instance_id:
            raise ValueError("the verified Operator changed while resuming the demo")
        if refreshed.get("completeReady") is True:
            return refreshed
        if time.monotonic() >= deadline:
            states = refreshed.get("processStates")
            raise ValueError(f"the existing Operator did not become ready: {states}")
        time.sleep(0.1)


def _wait_for_existing_operator(
    root: Path,
    *,
    config_path: Path | None,
    existing: dict[str, Any],
    poll_interval: float = 0.25,
) -> None:
    """Keep a read-only attachment alive until its exact Operator exits.

    The attachment never calls the shutdown API and never removes ownership
    state.  Its only purpose is to preserve the public foreground ``start``
    contract when a compatible complete demo was already running.  A caller's
    ``KeyboardInterrupt`` therefore detaches only this process.
    """

    root = root.resolve()
    instance_id = existing.get("instanceId")
    fingerprint = existing.get("rootFingerprint")
    port = existing.get("port")
    token = existing.get("token")
    if not isinstance(instance_id, str) or not instance_id:
        raise ValueError("attached Operator identity is missing its instance id")
    if fingerprint != _root_fingerprint(root):
        raise ValueError("attached Operator identity belongs to a different project root")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError("attached Operator identity has an invalid port")
    if not isinstance(token, str) or not token:
        raise ValueError("attached Operator identity has no authentication token")
    if poll_interval <= 0:
        raise ValueError("attachment poll interval must be positive")

    state_path = _instance_state_path(ConfigStore(root, config_path))
    while True:
        try:
            state = _read_instance_state(state_path)
        except FileNotFoundError:
            # Clean shutdown removes the sidecar immediately before aiohttp
            # closes.  Authenticate once more so the attachment does not exit
            # during that small cleanup window while the original instance is
            # still reachable.
            if _attached_operator_reachable(
                port=port,
                token=token,
                instance_id=instance_id,
                fingerprint=fingerprint,
            ):
                time.sleep(poll_interval)
                continue
            print("[operator] existing complete demo stopped; attachment closed")
            return
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(
                f"[operator] existing complete demo is no longer verifiable; "
                f"attachment closed ({exc})"
            )
            return

        if (
            state.get("instanceId") != instance_id
            or state.get("rootFingerprint") != fingerprint
            or state.get("port") != port
            or state.get("token") != token
        ):
            print(
                "[operator] the attached complete demo was replaced; "
                "attachment closed without stopping either run"
            )
            return
        if _state_process_definitely_dead(state):
            print("[operator] existing complete demo stopped; attachment closed")
            return
        time.sleep(poll_interval)


def _attached_operator_reachable(
    *,
    port: int,
    token: str,
    instance_id: str,
    fingerprint: str,
) -> bool:
    """Return whether the exact authenticated instance still answers."""

    try:
        bootstrap = _operator_request(
            f"http://127.0.0.1:{port}{API_ROOT}/bootstrap",
            token=token,
            timeout=0.75,
        )
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError):
        return False
    identity = bootstrap.get("operatorInstance")
    return bool(
        isinstance(identity, dict)
        and identity.get("id") == instance_id
        and identity.get("rootFingerprint") == fingerprint
    )


def _process_start_ticks(pid: int) -> int | None:
    """Read Linux /proc start ticks so a stale PID cannot be mistaken for its old process."""

    if os.name == "nt":
        return None
    try:
        value = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        suffix = value[value.rfind(")") + 2 :].split()
        return int(suffix[19])
    except (OSError, ValueError, IndexError):
        return None


def _state_process_definitely_dead(state: dict[str, Any]) -> bool:
    pid = state.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, PermissionError):
        return False
    recorded_ticks = state.get("processStartTicks")
    if isinstance(recorded_ticks, int) and not isinstance(recorded_ticks, bool):
        current_ticks = _process_start_ticks(pid)
        return current_ticks is not None and current_ticks != recorded_ticks
    return False


def _state_process_matches(state: dict[str, Any]) -> bool:
    """Return true only while the sidecar still identifies the same live process."""

    pid = state.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError, PermissionError):
        return False
    recorded_ticks = state.get("processStartTicks")
    if isinstance(recorded_ticks, int) and not isinstance(recorded_ticks, bool):
        return _process_start_ticks(pid) == recorded_ticks
    # Old sidecars without start ticks are never eligible for force-stop.
    return False


def _root_fingerprint(root: Path) -> str:
    normalized = os.path.normcase(str(root.resolve()))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _owner_fingerprint(store: ConfigStore) -> str:
    """Bind ownership to persistent state, independently of an immutable build path."""
    return _root_fingerprint(store.path.parent)


def _legacy_instance_owns_config(state: dict[str, Any], store: ConfigStore) -> bool:
    """Prove the state location of a live pre-ownerFingerprint Linux Operator.

    A copied sidecar or an arbitrary old installation path is not ownership
    evidence. Require the recorded process birth time and its actual runtime
    environment, then authenticate the endpoint separately before any stop.
    """
    if os.name == "nt" or not _state_process_matches(state):
        return False
    try:
        values = Path(f"/proc/{state['pid']}/environ").read_bytes().split(b"\0")
        keys = {b"CDE2_STATE_ROOT", b"CDE2_APP_ROOT", b"CDE2_OPERATOR_CONFIG"}
        environment = {key.decode(): value.decode() for entry in values
                       for key, separator, value in [entry.partition(b"=")] if separator and key in keys}
        state_root = Path(environment["CDE2_STATE_ROOT"])
        app_root = Path(environment["CDE2_APP_ROOT"])
        if not state_root.is_absolute() or not app_root.is_absolute():
            return False
        configured = environment.get("CDE2_OPERATOR_CONFIG", "").strip()
        config = Path(configured) if configured else Path("operator/config-v4.wsl.json")
        if not config.is_absolute():
            config = state_root / config
        return (config.resolve() == store.path and _root_fingerprint(app_root) == state.get("rootFingerprint")
                and _state_process_matches(state))
    except (OSError, KeyError, ValueError, UnicodeError):
        return False


def _validate_instance_owner(state: dict[str, Any], store: ConfigStore) -> None:
    owner = state.get("ownerFingerprint")
    if owner is not None:
        if owner == _owner_fingerprint(store):
            return
    elif (state.get("rootFingerprint") == _root_fingerprint(store.root)
          or _legacy_instance_owns_config(state, store)):
        return
    raise ValueError("instance state belongs to a different project or state directory")


def _resolve_static_root(root: Path) -> Path:
    configured = os.environ.get(STATIC_ROOT_ENV, "").strip()
    if not configured:
        return (runtime_paths().artifact_root / "frontend").resolve()
    candidate = Path(configured).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    missing = [
        name for name in ("index.html", "operator.html")
        if not (candidate / name).is_file()
    ]
    if missing:
        names = ", ".join(missing)
        raise ValueError(
            f"{STATIC_ROOT_ENV} must name a built frontend directory containing "
            f"index.html and operator.html; missing {names} under {candidate}"
        )
    return candidate


def _instance_state_path(store: ConfigStore) -> Path:
    return store.path.with_name(INSTANCE_STATE_NAME)


def _write_instance_state(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        if os.name != "nt":
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _read_instance_state(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("instance state must not be a symbolic link")
    if os.name != "nt" and path.stat().st_mode & 0o077:
        raise ValueError("instance state permissions must be 0600")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schemaVersion") != 1:
        raise ValueError("instance state schema is invalid")
    return payload


def _remove_instance_state(path: Path, instance_id: str) -> None:
    try:
        current = _read_instance_state(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return
    if current.get("instanceId") != instance_id:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _wait_for_verified_operator_exit(
    state_path: Path,
    state: dict[str, Any],
    *,
    timeout: float,
) -> bool:
    """Wait for an authenticated Operator to release its exact sidecar.

    This wait never signals or kills a process.  It may remove a stale sidecar
    only after the already authenticated process identity is definitely dead;
    a missing sidecar or a replacement instance means the original verified
    Operator no longer owns the persisted endpoint.
    """

    instance_id = state.get("instanceId")
    if not isinstance(instance_id, str) or not instance_id:
        return False
    deadline = time.monotonic() + min(max(timeout, 0.1), 30.0)
    while True:
        try:
            current = _read_instance_state(state_path)
        except FileNotFoundError:
            return True
        except (OSError, ValueError, json.JSONDecodeError):
            return False
        if current.get("instanceId") != instance_id:
            return True
        if _state_process_definitely_dead(current):
            _remove_instance_state(state_path, instance_id)
            return not state_path.exists()
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _operator_request(
    url: str,
    *,
    token: str,
    timeout: float,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="GET" if payload is None else "POST",
        headers={
            AUTH_HEADER: token,
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    with urllib.request.urlopen(request, timeout=max(0.1, timeout)) as response:
        if int(response.status) != 200:
            raise ValueError(f"Operator request returned HTTP {response.status}")
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Operator response must be a JSON object")
    return value
