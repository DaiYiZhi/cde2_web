"""CDE2 Dashboard WebSocket server."""

from __future__ import annotations

import asyncio
import json
import math
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from aiohttp import web, WSMsgType

from cde2.dashboard.state_wire import PackedState, StateLayout, STATE_FORMAT, pack_state, legacy_encoder
from cde2.runtime.state_frame import FORMAT as KINEMATIC_FORMAT, KinematicFrame
from cde2.maneuvers.state_stream import ManeuverStateCache, STATE_PROTOCOL
from cde2.runtime.paths import runtime_paths

PATHS = runtime_paths()

# Bounds apply before scheduling work on the event loop, as well as while a
# socket is blocked. Events/command results are never silently discarded.
MAX_PENDING_MESSAGES = 256
MAX_PENDING_BYTES = 64 * 1024 * 1024
SEND_TIMEOUT_SECONDS = 10.0
_TELEMETRY = frozenset({"state", "maneuver_state", "future_trails"})


@dataclass(frozen=True, slots=True)
class _Message:
    payload: str | bytes
    key: str | None
    size: int

    @classmethod
    def create(cls, payload: str | bytes, kind: str = "") -> _Message:
        return cls(payload, kind if kind in _TELEMETRY else None,
                   len(payload.encode("utf-8")) if isinstance(payload, str) and not payload.isascii() else len(payload))


class _Outbox:
    """Latest telemetry between reliable ordering barriers; guarded by server lock."""
    def __init__(self) -> None:
        self.messages: OrderedDict[int, _Message] = OrderedDict()
        self.latest: dict[str, int] = {}
        self.sequence = 0
        self.size = 0
        self.overflow = False

    def push(self, message: _Message, reserved: int = 0) -> None:
        if self.overflow:
            return
        if message.key is None:
            # Never coalesce across init, seek, maneuver events or command results.
            self.latest.clear()
        elif message.key in self.latest:
            previous = self.messages.pop(self.latest.pop(message.key))
            self.size -= previous.size
        if len(self.messages) >= MAX_PENDING_MESSAGES or self.size + message.size + reserved > MAX_PENDING_BYTES:
            self.overflow = True
            self.messages.clear()
            self.latest.clear()
            self.size = 0
            return
        self.sequence += 1
        self.messages[self.sequence] = message
        self.size += message.size
        if message.key is not None:
            self.latest[message.key] = self.sequence

    def pop(self) -> _Message | None:
        if not self.messages:
            return None
        sequence, message = self.messages.popitem(last=False)
        self.size -= message.size
        if message.key is not None and self.latest.get(message.key) == sequence:
            del self.latest[message.key]
        return message


@dataclass(slots=True)
class _Client:
    outbox: _Outbox = field(default_factory=_Outbox)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    active: bool = False
    task: asyncio.Task | None = None
    inflight_bytes: int = 0
    maneuver_deltas: bool = False
    compact_states: bool = False
    kinematics: bool = False
    frame_credit: bool = False
    awaiting_frame: int | None = None
    layout_revision: int = 0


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


def _json_text(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except ValueError:
        return json.dumps(_json_safe(value), ensure_ascii=False, allow_nan=False)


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
        self._client_state: dict[web.WebSocketResponse, _Client] = {}
        self._lock = threading.Lock()
        self._last_init: str | None = None
        self._visual_edits: dict[int, dict] = {}
        self._last_state: str | PackedState | KinematicFrame | None = None
        self._kinematic_bodies = []
        self._sim_instance = None
        self._legacy_encoder = None
        self._gravity = 0.
        self._last_state_kind = "state"
        self._state_layout: StateLayout | None = None
        self._layout_revision = 0
        self._last_future: str | None = None
        self._last_future_binary: bytes | None = None
        self._last_runtime_timing: str | None = None
        self._last_maneuver_state: str | None = None
        self._maneuver_view: ManeuverStateCache | None = None
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    # ---- public API (called from data-feed thread) ----

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _legacy_state(self, frame: KinematicFrame) -> str:
        if self._legacy_encoder is None:
            self._legacy_encoder = legacy_encoder(self._kinematic_bodies)
        return self._legacy_encoder(frame, self._gravity)

    def broadcast(self, data: dict[str, Any] | bytes) -> None:
        if isinstance(data, KinematicFrame):
            with self._lock:
                self._last_state, self._last_state_kind = data, "state"
                frame = _Message.create(data.payload, "state")
                legacy = None
                for client in self._client_state.values():
                    if self._sim_instance and client.frame_credit:
                        if client.awaiting_frame is None:
                            client.awaiting_frame = data.header["frame_sequence"]
                            self._enqueue(client, frame)
                        continue
                    if not client.kinematics and legacy is None:
                        legacy = _Message.create(self._legacy_state(data), "state")
                    self._enqueue(client, frame if client.kinematics else legacy)
            return
        binary = isinstance(data, bytes)
        kind = "future_trails" if binary else data.get("type", "")
        if kind == "state":
            self._broadcast_state(data)
            return
        if kind in {"init", "body_visuals", "maneuver_state", "maneuver_state_delta"}:
            # These packets retain nested values beyond the broadcast call.
            data = _json_safe(data)
        payload = data if binary else _json_text(data)
        message = _Message.create(payload, "trajectory_event" if not binary and data.get("trajectory_events") else kind)
        with self._lock:
            if kind == "init" or kind == "stream_delivery" and not data.get("connected"):
                self._sim_instance = data.get("stream_instance_id") if data.get("sim_core_protocol") else None
                for client in self._client_state.values():
                    client.awaiting_frame = None
            if kind == "init":
                self._kinematic_bodies = [{**b, "display_name": b.get("id"), "id": b.get("body_id", b.get("id"))}
                                          for b in data.get("bodies", [])]
                self._legacy_encoder = None
                self._gravity = data.get("G", 0.)
                self._last_init = payload
                self._visual_edits.clear()
                self._last_state = self._last_maneuver_state = None
                self._state_layout = None
                self._maneuver_view = None
                self._last_future = self._last_future_binary = None
            elif kind == "body_visuals" and data.get("ok"):
                for row in data.get("bodies", []):
                    if isinstance(row, dict) and isinstance(row.get("idx"), int) and isinstance(row.get("visual"), dict):
                        self._visual_edits[row["idx"]] = row
                        for meta in self._kinematic_bodies:
                            if meta["idx"] == row["idx"] and meta.get("body_id") == row.get("body_id"):
                                meta["visual"] = row["visual"]
                                self._legacy_encoder = None
                                break
            elif kind == "future_trails":
                self._last_future_binary = payload if binary else None
                self._last_future = None if binary else payload
            elif kind == "runtime_timing":
                self._last_runtime_timing = payload
            elif kind == "maneuver_state":
                self._last_maneuver_state = payload
                self._maneuver_view = ManeuverStateCache(data) if "state_revision" in data else None
            elif kind == "maneuver_state_delta":
                if self._maneuver_view is None:
                    raise ValueError("Maneuver state delta arrived before its baseline")
                self._maneuver_view.apply(data)
                self._last_maneuver_state = None
            elif kind == "runtime_seek" and data.get("ok"):
                self._last_future = self._last_future_binary = None
            elif kind == "stream_delivery" and not data.get("connected"):
                self._legacy_encoder = None
                self._kinematic_bodies = []
                self._visual_edits.clear()
                self._last_init = self._last_state = self._last_maneuver_state = None
                self._state_layout = None
                self._maneuver_view = None
                self._last_future = self._last_future_binary = None
            legacy = None
            for client in self._client_state.values():
                if kind == "maneuver_state_delta" and not client.maneuver_deltas:
                    if legacy is None:
                        legacy = _Message.create(self._maneuver_snapshot(), "maneuver_state")
                    self._enqueue(client, legacy)
                else:
                    self._enqueue(client, message)

    def _broadcast_state(self, data: dict) -> None:
        with self._lock:
            clients = self._client_state.values()
            packed = None
            if not clients or any(client.compact_states for client in clients):
                packed = pack_state(data, self._state_layout, self._layout_revision % 0xffffffff + 1)
            kind = "trajectory_event" if data.get("trajectory_break") or data.get("trajectory_events") or data.get("sample_kind") == 2 else "state"
            self._last_state_kind = kind
            legacy = None
            if packed is None or any(not client.compact_states for client in clients):
                legacy = _Message.create(_json_text(data), kind)
            if packed is None:
                self._last_state = legacy.payload
                for client in clients:
                    self._enqueue(client, legacy)
                return
            self._state_layout = packed.layout
            self._layout_revision = packed.layout.revision
            self._last_state = packed
            frame = _Message.create(packed.payload, "state")
            catalog = None
            for client in clients:
                if not client.compact_states:
                    self._enqueue(client, legacy)
                    continue
                if client.layout_revision != packed.layout.revision:
                    if catalog is None:
                        catalog = _Message.create(packed.layout.text)
                    self._enqueue(client, catalog)
                    client.layout_revision = packed.layout.revision
                self._enqueue(client, frame)

    def _maneuver_snapshot(self):
        if self._maneuver_view is None:
            return self._last_maneuver_state
        return json.dumps(self._maneuver_view.snapshot(), ensure_ascii=False, allow_nan=False)

    def set_command_handler(self, command_handler: Callable[[dict[str, Any]], bool] | None) -> None:
        self.command_handler = command_handler

    # ---- internals ----

    def _enqueue(self, client: _Client, message: _Message) -> None:
        """Called under _lock; at most one wake callback per active sender."""
        client.outbox.push(message, client.inflight_bytes)
        if not client.active and self._loop is not None:
            client.active = True
            self._loop.call_soon_threadsafe(client.wake.set)

    async def _send_client(self, ws: web.WebSocketResponse, client: _Client) -> None:
        close_code = 1000
        reason = b""
        try:
            while True:
                await client.wake.wait()
                with self._lock:
                    if client.outbox.overflow:
                        close_code, reason = 1013, b"Dashboard client backlog exceeded; reconnect for latest state"
                        break
                    message = client.outbox.pop()
                    if message is None:
                        client.active = False
                        client.wake.clear()
                        continue
                    client.inflight_bytes = message.size
                # One writer per client, including initial snapshots and acks.
                # Slow clients cannot stall another client's writer or the feed.
                async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                    if isinstance(message.payload, bytes):
                        await ws.send_bytes(message.payload)
                    else:
                        await ws.send_str(message.payload)
                with self._lock:
                    client.inflight_bytes = 0
        except TimeoutError:
            close_code, reason = 1013, b"Dashboard client send timed out; reconnect for latest state"
        except (ConnectionError, RuntimeError):
            pass
        finally:
            with self._lock:
                self.clients.discard(ws)
                self._client_state.pop(ws, None)
            await ws.close(code=close_code, message=reason)

    async def _ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(timeout=2.0, compress=False)
        await ws.prepare(request)
        client = _Client()
        with self._lock:
            # Registration and snapshot form one boundary with feed broadcasts.
            self.clients.add(ws)
            self._client_state[ws] = client
            latest_state = self._last_state
            if isinstance(latest_state, KinematicFrame):
                latest_state = self._legacy_state(latest_state)
            elif isinstance(latest_state, PackedState):
                latest_state = latest_state.legacy_json()
            visuals = (json.dumps({"type": "body_visuals", "ok": True, "bodies": list(self._visual_edits.values())})
                       if self._visual_edits else None)
            for payload, kind in ((self._last_init, "init"), (latest_state, self._last_state_kind),
                                  (visuals, "body_visuals"),
                                  (self._last_runtime_timing, "runtime_timing"),
                                  (self._maneuver_snapshot(), "maneuver_state"),
                                  (self._last_future_binary or self._last_future, "future_trails")):
                if payload is not None:
                    self._enqueue(client, _Message.create(payload, kind))
        client.task = asyncio.create_task(self._send_client(ws, client), name="dashboard-sender")
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._handle_client_message(ws, msg.data)
                    continue
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            with self._lock:
                self.clients.discard(ws)
                self._client_state.pop(ws, None)
            client.task.cancel()
            await asyncio.gather(client.task, return_exceptions=True)
        return ws

    async def _handle_client_message(self, ws: web.WebSocketResponse, text: str) -> None:
        try:
            packet = json.loads(text)
        except json.JSONDecodeError:
            return
        if not isinstance(packet, dict):
            return
        if packet.get("type") == "display_subscribe" and packet.get("state_format") == STATE_FORMAT:
            with self._lock:
                client = self._client_state.get(ws)
                if client is not None:
                    client.compact_states = True
                    client.kinematics = packet.get("kinematic_format") == KINEMATIC_FORMAT
                    client.frame_credit = client.kinematics and packet.get("frame_credit") == 1
                    client.layout_revision = 0
            return
        if packet.get("type") == "kinematic_received":
            with self._lock:
                client = self._client_state.get(ws)
                if (client and client.frame_credit and client.awaiting_frame is not None and
                        self._sim_instance == packet.get("stream_instance_id") and
                        client.awaiting_frame == packet.get("frame_sequence")):
                    received, client.awaiting_frame = client.awaiting_frame, None
                    latest = self._last_state
                    if isinstance(latest, KinematicFrame) and latest.header["frame_sequence"] != received:
                        client.awaiting_frame = latest.header["frame_sequence"]
                        self._enqueue(client, _Message.create(latest.payload, "state"))
            return
        if packet.get("type") != "command":
            return
        if packet.get("command") == "maneuver.status" and packet.get("state_protocol") == STATE_PROTOCOL:
            with self._lock:
                client = self._client_state.get(ws)
                if client is not None:
                    client.maneuver_deltas = True
                    if self._maneuver_view is not None:
                        self._enqueue(client, _Message.create(self._maneuver_snapshot(), "maneuver_state"))
        ok = False
        error = None
        if self.command_handler is None:
            error = "no command channel"
        else:
            try:
                ok = bool(await asyncio.to_thread(self.command_handler, packet))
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
        message = _Message.create(_json_text(response))
        with self._lock:
            client = self._client_state.get(ws)
            if client is not None:
                self._enqueue(client, message)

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
