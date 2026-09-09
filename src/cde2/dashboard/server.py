"""CDE2 Dashboard WebSocket server."""

from __future__ import annotations

import asyncio
import json
import math
import os
import threading
from pathlib import Path
from typing import Any, Callable

from aiohttp import web, WSMsgType

from cde2.runtime.paths import runtime_paths

PATHS = runtime_paths()


def _static_directory() -> Path:
    """Resolve the verified frontend artifact selected by the build driver.

    The public runner supplies ``CDE2_STATIC_ROOT`` from the current build
    manifest.  Resolving it only when the server starts keeps package imports
    and ``--help`` usable before a frontend artifact has been built.
    """

    configured = os.environ.get("CDE2_STATIC_ROOT", "").strip()
    root = Path(configured).expanduser() if configured else PATHS.artifact_root / "frontend"
    root = root.resolve()
    index = root / "index.html"
    if not root.is_dir() or not index.is_file():
        raise RuntimeError(
            f"dashboard frontend artifact is incomplete: {root}. "
            "Run `.\\cde2.ps1 build` and start through the public runner."
        )
    return root


def _json_safe(value: Any) -> Any:
    # JS JSON.parse rejects NaN/Infinity tokens, so replace non-finite floats with None.
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, tuple):
        return [_json_safe(v) for v in value]
    return value


class DashboardServer:
    def __init__(
        self,
        port: int = 8765,
        command_handler: Callable[[dict[str, Any]], bool] | None = None,
    ):
        self.port = port
        self.command_handler = command_handler
        self._static_dir: Path | None = None
        self.clients: set[web.WebSocketResponse] = set()
        self._last_init: str | None = None
        self._last_state: str | None = None
        self._last_future: str | None = None
        self._last_future_binary: bytes | None = None
        self._last_runtime_timing: str | None = None
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    # ---- public API (called from data-feed thread) ----

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def broadcast(self, data: dict[str, Any] | bytes) -> None:
        if isinstance(data, bytes):
            self._last_future_binary = data
            self._last_future = None
            if self._loop is None or not self.clients:
                return
            asyncio.run_coroutine_threadsafe(self._do_broadcast_binary(data), self._loop)
            return
        text = json.dumps(_json_safe(data), ensure_ascii=False, allow_nan=False)
        if data.get("type") == "init":
            self._last_init = text
        elif data.get("type") == "state":
            self._last_state = text
        elif data.get("type") == "future_trails":
            self._last_future = text
            self._last_future_binary = None
        elif data.get("type") == "runtime_timing":
            self._last_runtime_timing = text
        if self._loop is None:
            return
        if not self.clients:
            return
        asyncio.run_coroutine_threadsafe(self._do_broadcast(text), self._loop)

    def set_command_handler(self, command_handler: Callable[[dict[str, Any]], bool] | None) -> None:
        self.command_handler = command_handler

    # ---- internals ----

    async def _do_broadcast(self, text: str) -> None:
        dead: list[web.WebSocketResponse] = []
        for ws in self.clients:
            try:
                await ws.send_str(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def _do_broadcast_binary(self, payload: bytes) -> None:
        dead: list[web.WebSocketResponse] = []
        for ws in self.clients:
            try:
                await ws.send_bytes(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def _ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.clients.add(ws)
        # Send cached state to new client
        if self._last_init:
            await ws.send_str(self._last_init)
        if self._last_state:
            await ws.send_str(self._last_state)
        if self._last_runtime_timing:
            await ws.send_str(self._last_runtime_timing)
        if self._last_future_binary:
            await ws.send_bytes(self._last_future_binary)
        elif self._last_future:
            await ws.send_str(self._last_future)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._handle_client_message(ws, msg.data)
                    continue
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.clients.discard(ws)
        return ws

    async def _handle_client_message(self, ws: web.WebSocketResponse, text: str) -> None:
        try:
            packet = json.loads(text)
        except json.JSONDecodeError:
            return
        if not isinstance(packet, dict) or packet.get("type") != "command":
            return
        ok = False
        error = None
        if self.command_handler is None:
            error = "no command channel"
        else:
            try:
                ok = bool(self.command_handler(packet))
            except Exception as exc:
                error = str(exc)
        response: dict[str, Any] = {
            "type": "command_ack",
            "command": packet.get("command", ""),
            "request_id": packet.get("request_id"),
            "ok": ok,
        }
        if error:
            response["error"] = error
        await ws.send_str(json.dumps(_json_safe(response), ensure_ascii=False, allow_nan=False))

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._static_dir = _static_directory()

        self._app = web.Application()
        self._app.router.add_get("/", self._index)
        self._app.router.add_static("/static", self._static_dir)
        self._app.router.add_get("/ws", self._ws_handler)

        self._runner = web.AppRunner(self._app)
        self._loop.run_until_complete(self._runner.setup())
        # The dashboard is a local control surface.  Keep the browser/API
        # endpoint on loopback so WSL migration never widens the network
        # exposure merely to make Windows localhost forwarding work.
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        self._loop.run_until_complete(site.start())
        print(f"[dashboard] http://localhost:{self.port}")
        self._loop.run_forever()

    async def _index(self, request: web.Request) -> web.StreamResponse:
        if self._static_dir is None:
            raise RuntimeError("dashboard server has not been started")
        if "v" not in request.query:
            stamp = int((self._static_dir / "index.html").stat().st_mtime)
            target = request.rel_url.with_query({**request.query, "v": str(stamp)})
            response = web.HTTPFound(str(target))
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            return response
        response = web.FileResponse(self._static_dir / "index.html")
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response
