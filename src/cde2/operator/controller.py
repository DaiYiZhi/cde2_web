"""Operator orchestration, workflows, and the strict action allow-list."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import platform
import re
import socket
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from cde2.gmat_bridge.client import BridgeClientError, GmatBridgeClient
from cde2.runtime.source_revision import git_source_revision, source_revision_state
from cde2.runtime.timing import send_control_command

from cde2.operator.commands import (
    DEMO_BINARY_CONTROL_PORT,
    DEMO_DASHBOARD_STREAM_PORT,
    DEMO_DASHBOARD_WEB_PORT,
    DEMO_HOST,
    DEMO_JOLT_STREAM_PORT,
    DEMO_JSONL_CONTROL_PORT,
    CommandFactory,
    CommandPreview,
    CommandSpec,
)
from cde2.operator.events import EventHub
from cde2.operator.models import (
    EPHEMERIS_KERNEL_FILENAMES,
    EPHEMERIS_TLS_KEY,
    GmatConfig,
    SCHEMA_VERSION,
    OperatorConfig,
    ValidationIssue,
    default_config,
    ephemeris_kernel_path,
    parse_config,
    portable_config,
)
from cde2.operator.persistence import ConfigStore
from cde2.operator.supervisor import (
    ACTIVE_STATES,
    FINAL_STATES,
    ProcessSupervisor,
    ProcessStopping,
    ResourceConflict,
    RestartRequired,
    RunConflict,
    RunRecord,
    SupervisorError,
)


SAFE_ACTIONS = frozenset((
    "process.stopDashboard", "process.stopStreamer", "process.stopJolt",
    "process.stopJoltStreamer", "process.stopJoltBuild",
    "ephemeris.stop", "gmat.validate",
    "system.stopAll", "system.shutdown", "system.openDashboard",
))

UNAVAILABLE_GMAT_ACTIONS = frozenset((
    "gmat.stop", "gmat.openFolder", "gmat.openBatchOutput", "gmat.download",
    "gmat.startGui", "gmat.startConsole", "gmat.startBatch",
))

ALL_ACTIONS = SAFE_ACTIONS | frozenset((
    "workflow.startRealtime", "workflow.startDemo",
    "process.startDashboard", "process.startStreamer", "process.startJolt", "process.buildJolt",
    "ephemeris.downloadKernels", "ephemeris.listKernels", "ephemeris.convert",
    "ephemeris.useDownloadKeys", "ephemeris.useReboundOutput", "ephemeris.useRailsOutput",
    "gmat.validate", "gmat.download", "gmat.startGui", "gmat.startConsole", "gmat.startBatch",
    "runtime.applyTiming",
))


class OperatorError(RuntimeError):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        issues: tuple[ValidationIssue, ...] = (),
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.issues = issues
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": self.message,
            "code": self.code,
            "message": self.message,
        }
        if self.issues:
            payload["issues"] = [issue.to_dict() for issue in self.issues]
        payload.update(self.details)
        return payload


class OperatorController:
    def __init__(
        self,
        root: Path,
        *,
        config_path: Path | None = None,
        events: EventHub | None = None,
        shutdown_callback: Callable[[], None] | None = None,
        workflow_timeout: float = 10.0,
    ) -> None:
        self.root = root.resolve()
        self.events = events or EventHub()
        self.store = ConfigStore(self.root, config_path)
        loaded = self.store.load()
        self.config = loaded.config
        self.revision = loaded.revision
        self.updated_at = loaded.updated_at
        self.load_diagnostic = loaded.diagnostic
        self.factory = CommandFactory(self.root)
        self.supervisor = ProcessSupervisor(self.events)
        self.shutdown_callback = shutdown_callback
        self.workflow_timeout = max(0.25, workflow_timeout)
        self._config_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()
        self._runtime_lock = asyncio.Lock()
        self._workflow_lock = asyncio.Lock()
        self._workflow_cancel = asyncio.Event()
        self._last_positive_scale = max(1e-12, self.config.runtime.time_scale)
        self._service_task: asyncio.Task[None] | None = None
        self._gmat_service_refresh_lock = asyncio.Lock()
        self._gmat_service_cache_ttl = 2.0
        self._gmat_service_cache_key: GmatConfig | None = None
        self._gmat_service_refreshed_at = float("-inf")
        self._gmat_service: dict[str, Any] = {
            "state": "unknown",
            "ready": False,
            "endpoint": self.config.gmat.bridge_url,
        }

    async def initialize(self) -> None:
        if self.load_diagnostic:
            await self.supervisor.log("operator", None, f"config recovery: {self.load_diagnostic}")
        await self._refresh_gmat_service(publish=False)
        self._service_task = asyncio.create_task(
            self._service_poll_loop(), name="operator-gmat-health"
        )

    def current_preview(self) -> CommandPreview:
        return self.factory.preview(self.config)

    def dashboard_url(self) -> str:
        record = self.supervisor.record("dashboard")
        config = record.active_config if record and record.state in ACTIVE_STATES else self.config
        return f"http://127.0.0.1:{config.dashboard.web_port}"

    def bootstrap(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "revision": self.revision,
            "updatedAt": self.updated_at,
            "config": self.config.to_dict(),
            "previews": self.current_preview().to_dict(),
            "processes": self.supervisor.snapshots(),
            "eventSeq": self.events.sequence,
            "dashboardUrl": self.dashboard_url(),
            "authHeader": "X-CDE2-Operator-Token",
            "platform": self.platform_info(),
            "capabilities": self.capabilities(),
            "services": {"gmatBridge": dict(self._gmat_service)},
        }

    def platform_info(self) -> dict[str, str]:
        if os.name == "nt":
            os_name = "windows"
        elif sys.platform == "darwin":
            os_name = "macos"
        else:
            os_name = "linux"
        is_wsl = os_name == "linux" and (
            bool(os.environ.get("WSL_DISTRO_NAME"))
            or "microsoft" in platform.release().lower()
        )
        return {
            "os": os_name,
            "environment": "wsl" if is_wsl else "native",
            "pathStyle": "windows" if os_name == "windows" else "posix",
            "executableSuffix": ".exe" if os_name == "windows" else "",
        }

    def capabilities(self) -> dict[str, Any]:
        platform_info = self.platform_info()
        is_wsl = platform_info["environment"] == "wsl"
        actions: dict[str, dict[str, Any]] = {
            action: {"available": True} for action in sorted(ALL_ACTIONS)
        }
        reason = "Windows GMAT GUI, Console, batch, download, and folders are not exposed by bridge v1."
        for action in UNAVAILABLE_GMAT_ACTIONS:
            actions[action] = {"available": False, "reason": reason}
        if not (self.root / "tools" / "build" / "dev.py").is_file():
            actions["process.buildJolt"] = {
                "available": False,
                "reason": "Installed runtimes are immutable; run `.\\cde2.ps1 build` from a source checkout.",
            }
        if self.config.gmat.mode == "disabled":
            actions["gmat.validate"] = {
                "available": False,
                "reason": "GMAT bridge is disabled in the WSL runtime profile.",
            }
        return {
            "filePicker": {
                "available": not is_wsl,
                **({"reason": "WSL Operator uses manually entered POSIX paths; no Tk picker is started."} if is_wsl else {}),
            },
            "openExternal": {
                "available": not is_wsl,
                **({"reason": "Open URLs in the Windows browser and copy WSL paths when needed."} if is_wsl else {}),
            },
            "actions": actions,
        }

    async def _service_poll_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(30.0)
                await self._refresh_gmat_service(publish=True, only_if_changed=True)
        except asyncio.CancelledError:
            raise

    async def _refresh_gmat_service(
        self,
        *,
        publish: bool,
        only_if_changed: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        requested_at = loop.time()
        async with self._gmat_service_refresh_lock:
            while True:
                gmat = self.config.gmat
                now = loop.time()
                same_config = self._gmat_service_cache_key == gmat
                refreshed_for_request = self._gmat_service_refreshed_at >= requested_at
                cache_fresh = now - self._gmat_service_refreshed_at < self._gmat_service_cache_ttl
                if same_config and ((force and refreshed_for_request) or (not force and cache_fresh)):
                    status = dict(self._gmat_service)
                    if publish and not only_if_changed:
                        await self.events.publish(
                            "service", {"key": "gmatBridge", "status": dict(status)}
                        )
                    return status

                previous = dict(self._gmat_service)
                status = await self._probe_gmat_service(gmat)
                # A config save can complete while a slow bridge request is in
                # flight. Never cache or publish a result for the old endpoint;
                # loop once more with the newly committed bridge settings.
                if gmat != self.config.gmat:
                    force = True
                    continue
                self._gmat_service = status
                self._gmat_service_cache_key = gmat
                self._gmat_service_refreshed_at = loop.time()
                changed = _service_signature(previous) != _service_signature(status)
                if publish and (changed or not only_if_changed):
                    await self.events.publish(
                        "service", {"key": "gmatBridge", "status": dict(status)}
                    )
                return dict(status)

    async def _probe_gmat_service(self, gmat: GmatConfig) -> dict[str, Any]:
        checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        endpoint = gmat.bridge_url
        if gmat.mode == "disabled":
            status: dict[str, Any] = {
                "state": "offline",
                "ready": False,
                "code": "disabled",
                "message": "GMAT bridge is disabled in this profile.",
                "checkedAt": checked_at,
                "endpoint": endpoint,
            }
        else:
            try:
                client = await asyncio.to_thread(self._gmat_client, gmat)
                health = await asyncio.to_thread(client.health)
                version = await asyncio.to_thread(client.version)
                worker_digest = str(getattr(version, "source_digest", ""))
                local_revision = await asyncio.to_thread(_git_revision, self.root)
                expected_digest = os.environ.get("CDE2_SOURCE_DIGEST", "").strip().lower()
                worker_commit, worker_source_state = source_revision_state(version.source_revision)
                local_commit, local_source_state = source_revision_state(local_revision)
                code: str | None = None
                message = "Windows GMAT bridge is ready."
                if not health.ready:
                    code = "engine_not_ready"
                    message = "Windows GMAT engine is not ready."
                elif version.protocol_version.split(".", 1)[0] != "1":
                    code = "protocol_incompatible"
                    message = f"GMAT bridge protocol {version.protocol_version!r} is incompatible with v1."
                elif gmat.expected_version and version.gmat_release != gmat.expected_version:
                    code = "runtime_version_mismatch"
                    message = (
                        f"GMAT runtime {version.gmat_release!r} does not match "
                        f"{gmat.expected_version!r}."
                    )
                elif expected_digest and worker_digest != expected_digest:
                    code = "source_digest_mismatch"
                    message = "WSL runtime and Windows GMAT worker have different source content digests."
                elif not expected_digest and local_source_state != "clean":
                    code = f"local_source_{local_source_state}"
                    message = "WSL source checkout is not a verified clean commit."
                elif not expected_digest and worker_source_state != "clean":
                    code = f"worker_source_{worker_source_state}"
                    message = "Windows GMAT worker source checkout is not a verified clean commit."
                elif not expected_digest and worker_commit != local_commit:
                    code = "source_revision_mismatch"
                    message = "WSL runtime and Windows GMAT worker are on different source commits."
                elif not {"future_prediction", "finite_burn"}.issubset(version.capabilities):
                    code = "capability_incomplete"
                    message = "GMAT bridge does not advertise all required calculation capabilities."
                ready = bool(health.ready and code is None)
                status = {
                    "state": "online" if ready else "degraded",
                    "ready": ready,
                    "message": message,
                    "checkedAt": checked_at,
                    "endpoint": endpoint,
                    "bridgeVersion": version.worker_version,
                    "runtimeVersion": version.gmat_release,
                    "sourceCommit": version.source_revision,
                    "sourceDigest": worker_digest,
                    "localSourceDigest": expected_digest or None,
                    "localSourceCommit": local_revision,
                    "sourceDirty": worker_source_state == "dirty",
                    "localSourceDirty": local_source_state == "dirty",
                    "capabilities": list(version.capabilities),
                    "queueDepth": health.queue_depth,
                    "generation": health.generation,
                }
                if code:
                    status["code"] = code
            except BridgeClientError as exc:
                status = {
                    "state": "offline",
                    "ready": False,
                    "code": exc.code,
                    "message": exc.message,
                    "checkedAt": checked_at,
                    "endpoint": endpoint,
                }
            except Exception as exc:
                status = {
                    "state": "offline",
                    "ready": False,
                    "code": "bridge_configuration_error",
                    "message": str(exc),
                    "checkedAt": checked_at,
                    "endpoint": endpoint,
                }
        return status

    def _gmat_client(self, gmat: GmatConfig | None = None) -> GmatBridgeClient:
        gmat = gmat or self.config.gmat
        token_path = Path(gmat.token_file).expanduser()
        if not token_path.is_absolute():
            token_path = self.root / token_path
        try:
            token = token_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError("GMAT bridge token file is unavailable") from exc
        if not token:
            raise RuntimeError("GMAT bridge token file is empty")
        if os.name != "nt" and token_path.stat().st_mode & 0o077:
            raise RuntimeError("GMAT bridge token file permissions must be 0600")
        return GmatBridgeClient(
            base_url=gmat.bridge_url,
            token=token,
            connect_timeout_s=max(0.1, min(gmat.health_timeout_s, 5.0)),
            health_timeout_s=gmat.health_timeout_s,
            future_timeout_s=gmat.future_timeout_s,
            finite_burn_timeout_s=gmat.finite_burn_timeout_s,
        )

    async def gmat_service_status(self, *, force: bool = False) -> dict[str, Any]:
        status = await self._refresh_gmat_service(
            publish=True, only_if_changed=True, force=force
        )
        return {
            "services": {"gmatBridge": status},
            "capabilities": self.capabilities(),
        }

    def preview(self, raw_config: Any) -> dict[str, Any]:
        config, issues = parse_config(raw_config, self.root)
        config = portable_config(config, self.root)
        payload = self.factory.preview(config, issues).to_dict()
        payload["config"] = config.to_dict()
        return payload

    async def update_config(self, expected_revision: Any, raw_config: Any) -> dict[str, Any]:
        if not isinstance(expected_revision, int) or isinstance(expected_revision, bool):
            raise OperatorError(422, "invalid_revision", "revision must be an integer")
        async with self._command_lock:
            async with self._config_lock:
                if expected_revision != self.revision:
                    raise OperatorError(
                        409,
                        "revision_conflict",
                        "configuration changed in another window",
                        details={"revision": self.revision, "config": self.config.to_dict()},
                    )
                config, issues = parse_config(raw_config, self.root)
                if issues:
                    raise OperatorError(422, "validation_failed", "configuration is invalid", issues=issues)
                await self._commit_locked(portable_config(config, self.root))
            await self._refresh_gmat_service(
                publish=True, only_if_changed=True, force=True
            )
            return self.bootstrap()

    async def action(self, request: Mapping[str, Any]) -> dict[str, Any]:
        action = request.get("action")
        if not isinstance(action, str) or action not in ALL_ACTIONS:
            raise OperatorError(422, "unknown_action", "action is not supported")
        availability = self.capabilities()["actions"].get(action, {"available": False})
        if not availability.get("available"):
            raise OperatorError(
                501,
                "capability_unavailable",
                str(availability.get("reason") or "action is unavailable in this runtime profile"),
                details={"capability": action},
            )
        params = request.get("params")
        if not isinstance(params, Mapping):
            params = {}
        if "forceRestart" in params and not isinstance(params.get("forceRestart"), bool):
            raise OperatorError(422, "invalid_params", "params.forceRestart must be true or false")
        # Stop, shutdown, and active-dashboard actions must remain available even
        # when another window has changed config or the current draft is invalid.
        try:
            if action in SAFE_ACTIONS:
                result = await self._dispatch(action, request.get("runId"), params)
            else:
                async with self._command_lock:
                    self._assert_preview(request.get("configRevision"), request.get("previewHash"))
                    result = await self._dispatch(action, request.get("runId"), params)
        except OperatorError:
            raise
        except RestartRequired as exc:
            raise OperatorError(409, exc.code, str(exc), details={"process": exc.snapshot}) from exc
        except ResourceConflict as exc:
            raise OperatorError(409, exc.code, str(exc), details={"process": exc.snapshot}) from exc
        except RunConflict as exc:
            raise OperatorError(409, exc.code, str(exc)) from exc
        except SupervisorError as exc:
            raise OperatorError(409, exc.code, str(exc)) from exc
        payload = {
            "ok": True,
            "action": action,
            "processes": self.supervisor.snapshots(),
            "dashboardUrl": self.dashboard_url(),
            "services": {"gmatBridge": dict(self._gmat_service)},
        }
        if result:
            payload.update(result)
        return payload

    def logs(
        self, *, after: int = 0, limit: int = 500, run_id: str | None = None, slot: str | None = None
    ) -> dict[str, Any]:
        entries, next_seq, dropped = self.supervisor.logs.query(
            after=after, limit=limit, run_id=run_id, slot=slot
        )
        return {"entries": entries, "nextSeq": next_seq, "dropped": dropped}

    async def shutdown(self) -> None:
        self._workflow_cancel.set()
        if self._service_task is not None:
            self._service_task.cancel()
            try:
                await self._service_task
            except asyncio.CancelledError:
                pass
            self._service_task = None
        await self.supervisor.shutdown()

    def _assert_preview(self, revision: Any, preview_hash: Any) -> None:
        if not isinstance(revision, int) or isinstance(revision, bool):
            raise OperatorError(422, "invalid_revision", "configRevision must be an integer")
        if revision != self.revision:
            raise OperatorError(
                409,
                "revision_conflict",
                "action was prepared from an outdated configuration",
                details={"revision": self.revision},
            )
        expected = self.current_preview().preview_hash
        if not isinstance(preview_hash, str) or preview_hash != expected:
            raise OperatorError(
                409,
                "preview_conflict",
                "command preview changed; refresh before running",
                details={"previewHash": expected},
            )

    async def _dispatch(
        self, action: str, run_id: Any, params: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        if action == "workflow.startRealtime":
            return await self._start_realtime(params)
        if action == "workflow.startDemo":
            return await self._start_demo(params)
        if action == "process.startDashboard":
            spec = self.factory.dashboard(self.config)
            if self._should_preflight("dashboard", spec, params):
                self._preflight_dashboard(self.config)
            record, created = await self._start("dashboard", spec, self.config, params)
            return {"runId": record.run_id, "created": created}
        if action == "process.stopDashboard":
            return await self._stop("dashboard", run_id)
        if action == "process.startStreamer":
            spec = self.factory.streamer(self.config)
            if self._should_preflight("streamer", spec, params):
                self._preflight_streamer(self.config)
            record, created = await self._start("streamer", spec, self.config, params)
            return {"runId": record.run_id, "created": created}
        if action == "process.stopStreamer":
            return await self._stop("streamer", run_id)
        if action == "process.startJolt":
            spec = self.factory.jolt(self.config)
            if self._should_preflight("jolt", spec, params):
                self._preflight_jolt(self.config)
            record, created = await self._start("jolt", spec, self.config, params)
            return {"runId": record.run_id, "created": created}
        if action == "process.stopJolt":
            return await self._stop("jolt", run_id)
        if action == "process.stopJoltStreamer":
            return await self._stop("jolt_streamer", run_id)
        if action == "process.buildJolt":
            requested = self.factory.jolt_build(self.config)
            if not self._should_preflight("jolt_build", requested, params):
                record, created = await self._start(
                    "jolt_build", requested, self.config, params
                )
                return {"runId": record.run_id, "created": created, **self._config_fields()}
            config = await self._select_jolt_build_output()
            record, created = await self._start("jolt_build", self.factory.jolt_build(config), config, params)
            return {"runId": record.run_id, "created": created, **self._config_fields()}
        if action == "process.stopJoltBuild":
            return await self._stop("jolt_build", run_id)
        if action == "ephemeris.downloadKernels":
            record, created = await self._start(
                "spice_download", self.factory.kernels_download(self.config), self.config, params
            )
            return {"runId": record.run_id, "created": created}
        if action == "ephemeris.listKernels":
            record, created = await self._start(
                "spice_list", self.factory.kernels_list(self.config), self.config, params
            )
            return {"runId": record.run_id, "created": created}
        if action == "ephemeris.convert":
            spec = self.factory.ephemeris(self.config)
            if self._should_preflight("ephemeris_convert", spec, params):
                self._preflight_ephemeris(self.config)
            record, created = await self._start(
                "ephemeris_convert", spec, self.config, params
            )
            return {"runId": record.run_id, "created": created}
        if action == "ephemeris.stop":
            return await self._stop_group(
                ("ephemeris_convert", "spice_download", "spice_list"), run_id
            )
        if action == "ephemeris.useDownloadKeys":
            details = await self._use_download_keys()
            return {**self._config_fields(), **details}
        if action == "ephemeris.useReboundOutput":
            await self._use_ephemeris_output(rails=False)
            return self._config_fields()
        if action == "ephemeris.useRailsOutput":
            await self._use_ephemeris_output(rails=True)
            return self._config_fields()
        if action == "gmat.validate":
            status = await self._refresh_gmat_service(publish=True, force=True)
            return {
                "message": "GMAT bridge is ready" if status.get("state") == "online" else "GMAT bridge is not ready",
                "services": {"gmatBridge": status},
            }
        if action in UNAVAILABLE_GMAT_ACTIONS:
            # Defense in depth: normal requests are rejected by the capability
            # gate before dispatch. Keep dispatch itself free of legacy Windows
            # paths so internal callers cannot accidentally start local GMAT.
            raise OperatorError(
                501,
                "capability_unavailable",
                "This GMAT action is not exposed by the WSL bridge profile.",
                details={"capability": action},
            )
        if action == "runtime.applyTiming":
            return await self._apply_runtime_timing()
        if action == "system.openDashboard":
            return await self._open_dashboard(params)
        if action == "system.stopAll":
            self._workflow_cancel.set()
            await self._stop_all_barrier()
            return {
                "message": (
                    "managed workload processes stopped; the Operator and external "
                    "GMAT bridge are not closed by this action"
                )
            }
        if action == "system.shutdown":
            self._workflow_cancel.set()
            await self.supervisor.begin_shutdown()
            await self._stop_all_barrier()
            if self.shutdown_callback:
                asyncio.get_running_loop().call_later(0.05, self.shutdown_callback)
            return {"message": "operator shutdown requested"}
        raise OperatorError(422, "unknown_action", "action is not supported")

    async def _start(
        self, slot: str, spec: CommandSpec, config: OperatorConfig, params: Mapping[str, Any]
    ) -> tuple[RunRecord, bool]:
        preview = self.factory.preview(config)
        try:
            return await self.supervisor.start(slot, spec, config, self.revision, preview.preview_hash)
        except RestartRequired as exc:
            if params.get("forceRestart") is not True:
                raise
            await self.supervisor.stop(slot, exc.snapshot["runId"])
            return await self.supervisor.start(slot, spec, config, self.revision, preview.preview_hash)

    def _should_preflight(
        self, slot: str, spec: CommandSpec, params: Mapping[str, Any]
    ) -> bool:
        current = self.supervisor.record(slot)
        if current is None or current.state not in ACTIVE_STATES:
            return True
        if current.state == "stopping":
            raise ProcessStopping(f"{slot} is stopping; wait for its run to finish")
        same = (
            current.command.argv == spec.argv
            and current.command.cwd == spec.cwd
            and current.command.visible == spec.visible
        )
        if same:
            return False
        if params.get("forceRestart") is not True:
            raise RestartRequired(current.snapshot())
        return True

    async def _stop(self, slot: str, run_id: Any) -> dict[str, Any]:
        if not isinstance(run_id, str) or not run_id:
            raise OperatorError(409, "run_id_required", f"exact runId is required to stop {slot}")
        current = self.supervisor.record(slot)
        if current is None or current.run_id != run_id:
            raise RunConflict(f"runId does not match the active {slot} run")
        cancel_workflow = slot in (
            "dashboard", "streamer", "jolt", "jolt_streamer"
        ) and self._workflow_lock.locked()
        if cancel_workflow:
            self._workflow_cancel.set()
        record = await self.supervisor.stop(slot, run_id)
        if cancel_workflow:
            async with self._workflow_lock:
                pass
        return {"runId": record.run_id, "message": f"{slot} stopped"}

    async def _stop_group(self, slots: tuple[str, ...], run_id: Any) -> dict[str, Any]:
        if not isinstance(run_id, str) or not run_id:
            raise OperatorError(409, "run_id_required", "exact runId is required to stop this job")
        slot = next(
            (slot for slot in slots if self.supervisor.record(slot) and self.supervisor.record(slot).run_id == run_id),
            None,
        )
        if slot is None:
            raise OperatorError(409, "run_conflict", "runId does not match an active job")
        return await self._stop(slot, run_id)

    async def _start_realtime(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self._workflow_lock.locked():
            raise OperatorError(409, "workflow_running", "realtime workflow is already starting")
        async with self._workflow_lock:
            self._workflow_cancel = asyncio.Event()
            config = self.factory.realtime_config(self.config)
            dashboard_spec = self.factory.workflow_dashboard(self.config)
            streamer_spec = self.factory.workflow_streamer(self.config)
            if self._should_preflight("dashboard", dashboard_spec, params):
                self._preflight_dashboard(config)
            if self._should_preflight("streamer", streamer_spec, params):
                self._preflight_streamer(config)
            created: list[tuple[str, str]] = []
            try:
                if self._workflow_cancel.is_set():
                    raise asyncio.CancelledError
                dashboard, dashboard_created = await self._start(
                    "dashboard", dashboard_spec, config, params
                )
                if dashboard_created:
                    created.append(("dashboard", dashboard.run_id))
                if self._workflow_cancel.is_set():
                    raise asyncio.CancelledError
                await self._wait_dashboard_ready(dashboard, self._workflow_cancel)
                if not await self.supervisor.mark_ready("dashboard", dashboard.run_id):
                    raise OperatorError(409, "dashboard_stopped", "dashboard was stopped during startup")
                if self._workflow_cancel.is_set():
                    raise asyncio.CancelledError
                streamer, streamer_created = await self._start(
                    "streamer", streamer_spec, config, params
                )
                if streamer_created:
                    created.append(("streamer", streamer.run_id))
                if self._workflow_cancel.is_set():
                    raise asyncio.CancelledError
                await asyncio.sleep(0.15)
                if streamer.state not in ("running", "ready"):
                    raise OperatorError(409, "streamer_failed", streamer.error or "streamer exited during startup")
                if not await self.supervisor.mark_ready("streamer", streamer.run_id):
                    raise OperatorError(409, "streamer_stopped", "streamer was stopped during startup")
                if self._workflow_cancel.is_set():
                    raise asyncio.CancelledError
                url = self.dashboard_url()
                dashboard_current = self.supervisor.record("dashboard")
                streamer_current = self.supervisor.record("streamer")
                if (
                    self._workflow_cancel.is_set()
                    or dashboard_current is None
                    or dashboard_current.run_id != dashboard.run_id
                    or dashboard_current.state != "ready"
                    or streamer_current is None
                    or streamer_current.run_id != streamer.run_id
                    or streamer_current.state != "ready"
                ):
                    raise asyncio.CancelledError
                return {
                    "runId": streamer.run_id,
                    "dashboardRunId": dashboard.run_id,
                    "dashboardUrl": url,
                    "message": "realtime visualization is ready",
                }
            except asyncio.CancelledError as exc:
                failures = await self._rollback(created)
                raise OperatorError(
                    409,
                    "workflow_cancelled",
                    "realtime workflow was cancelled",
                    details={"rollbackFailures": failures} if failures else None,
                ) from exc
            except Exception as exc:
                failures = await self._rollback(created)
                if failures:
                    if isinstance(exc, OperatorError):
                        exc.details["rollbackFailures"] = failures
                        raise
                    raise OperatorError(
                        500,
                        "workflow_rollback_failed",
                        f"workflow failed and rollback was incomplete: {exc}",
                        details={"rollbackFailures": failures},
                    ) from exc
                raise

    async def _start_demo(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Start the complete, fixed-port browser and Jolt demonstration.

        Listener/producer ordering is deliberate.  JoltConsumer must be
        waiting before the binary REBOUND producer connects, and Dashboard
        must own its JSONL port before the visualization producer starts.
        Every admission check happens before the first process is mutated.
        """
        if self._workflow_lock.locked():
            raise OperatorError(409, "workflow_running", "another workflow is already starting")
        async with self._workflow_lock:
            self._workflow_cancel = asyncio.Event()
            config = self.factory.demo_config(self.config)
            specs = {
                "jolt": self.factory.demo_jolt(self.config),
                "jolt_streamer": self.factory.demo_jolt_streamer(self.config),
                "dashboard": self.factory.demo_dashboard(self.config),
                "streamer": self.factory.demo_streamer(self.config),
            }
            needs_preflight = {
                slot: self._should_preflight(slot, spec, params)
                for slot, spec in specs.items()
            }
            self._preflight_demo(config, needs_preflight)

            created: list[tuple[str, str]] = []
            records: dict[str, RunRecord] = {}
            try:
                self._check_workflow_cancelled()
                jolt, jolt_created = await self._start(
                    "jolt", specs["jolt"], config, params
                )
                records["jolt"] = jolt
                if jolt_created:
                    created.append(("jolt", jolt.run_id))
                if jolt.state != "ready":
                    self._check_workflow_cancelled()
                    await self._wait_for_process_log(
                        jolt,
                        f"Waiting for stream on {DEMO_HOST}:{DEMO_JOLT_STREAM_PORT}",
                        "JoltConsumer binary listener",
                        self._workflow_cancel,
                    )
                    if not await self.supervisor.mark_ready("jolt", jolt.run_id):
                        raise OperatorError(
                            409, "jolt_stopped", "JoltConsumer stopped during startup"
                        )

                # A reused Jolt run can already contain an old "Client
                # connected" line.  Capture the sequence before admitting a
                # replacement producer so a stale marker cannot produce a
                # false-positive readiness result.
                _, jolt_connection_after, _ = self.supervisor.logs.query(
                    after=0, limit=5000, run_id=jolt.run_id
                )

                self._check_workflow_cancelled()
                binary, binary_created = await self._start(
                    "jolt_streamer", specs["jolt_streamer"], config, params
                )
                records["jolt_streamer"] = binary
                if binary_created:
                    created.append(("jolt_streamer", binary.run_id))
                self._check_workflow_cancelled()
                await self._wait_for_process_log(
                    binary,
                    f"[rebound_binary_stream] runtime control listening on {DEMO_HOST}:{DEMO_BINARY_CONTROL_PORT}",
                    "binary REBOUND control listener",
                    self._workflow_cancel,
                )
                if jolt_created or binary_created or binary.state != "ready":
                    await self._wait_for_process_log(
                        jolt,
                        "Client connected.",
                        "JoltConsumer binary client",
                        self._workflow_cancel,
                        after=(
                            jolt_connection_after
                            if jolt_created or binary_created
                            else 0
                        ),
                    )
                if not await self.supervisor.mark_ready("jolt_streamer", binary.run_id):
                    raise OperatorError(
                        409,
                        "jolt_streamer_stopped",
                        "binary REBOUND streamer stopped during startup",
                    )

                self._check_workflow_cancelled()
                dashboard, was_created = await self._start(
                    "dashboard", specs["dashboard"], config, params
                )
                records["dashboard"] = dashboard
                if was_created:
                    created.append(("dashboard", dashboard.run_id))
                self._check_workflow_cancelled()
                await self._wait_dashboard_ready(dashboard, self._workflow_cancel)
                if not await self.supervisor.mark_ready("dashboard", dashboard.run_id):
                    raise OperatorError(409, "dashboard_stopped", "dashboard stopped during startup")

                self._check_workflow_cancelled()
                streamer, was_created = await self._start(
                    "streamer", specs["streamer"], config, params
                )
                records["streamer"] = streamer
                if was_created:
                    created.append(("streamer", streamer.run_id))
                self._check_workflow_cancelled()
                await self._wait_for_process_log(
                    streamer,
                    f"[rebound_to_jolt] runtime control listening on {DEMO_HOST}:{DEMO_JSONL_CONTROL_PORT}",
                    "Dashboard JSONL control listener",
                    self._workflow_cancel,
                )
                await self._wait_for_process_log(
                    dashboard,
                    "[dashboard] CDE2 stream connected:",
                    "Dashboard JSONL producer connection",
                    self._workflow_cancel,
                )
                if not await self.supervisor.mark_ready("streamer", streamer.run_id):
                    raise OperatorError(409, "streamer_stopped", "JSONL streamer stopped during startup")

                self._check_workflow_cancelled()
                for slot, record in records.items():
                    current = self.supervisor.record(slot)
                    if (
                        current is None
                        or current.run_id != record.run_id
                        or current.state != "ready"
                    ):
                        raise asyncio.CancelledError
                return {
                    "runId": streamer.run_id,
                    "dashboardRunId": dashboard.run_id,
                    "joltRunId": jolt.run_id,
                    "joltStreamerRunId": binary.run_id,
                    "dashboardUrl": self.dashboard_url(),
                    "message": (
                        "complete demo is ready; Jolt collision events are available in "
                        "Jolt logs and are not yet forwarded to the Dashboard event feed"
                    ),
                }
            except asyncio.CancelledError as exc:
                failures = await self._rollback(created)
                raise OperatorError(
                    409,
                    "workflow_cancelled",
                    "complete demo workflow was cancelled",
                    details={"rollbackFailures": failures} if failures else None,
                ) from exc
            except Exception as exc:
                failures = await self._rollback(created)
                if failures:
                    if isinstance(exc, OperatorError):
                        exc.details["rollbackFailures"] = failures
                        raise
                    raise OperatorError(
                        500,
                        "workflow_rollback_failed",
                        f"complete demo failed and rollback was incomplete: {exc}",
                        details={"rollbackFailures": failures},
                    ) from exc
                raise

    def _check_workflow_cancelled(self) -> None:
        if self._workflow_cancel.is_set():
            raise asyncio.CancelledError

    def _preflight_demo(
        self, config: OperatorConfig, needs_preflight: Mapping[str, bool]
    ) -> None:
        if needs_preflight.get("jolt"):
            self._require_file(config.jolt.binary, "jolt.binary")
            if not self._active_command_owns_demo_port(
                "jolt", "--port", str(DEMO_JOLT_STREAM_PORT)
            ):
                self._require_fixed_demo_port(
                    DEMO_HOST, DEMO_JOLT_STREAM_PORT, "workflow.demo.joltStreamPort"
                )
        if needs_preflight.get("jolt_streamer"):
            self._require_file(config.streamer.input_path, "streamer.inputPath")
            if not self._active_command_owns_demo_port(
                "jolt_streamer", "--control-port", str(DEMO_BINARY_CONTROL_PORT)
            ):
                self._require_fixed_demo_port(
                    DEMO_HOST, DEMO_BINARY_CONTROL_PORT, "workflow.demo.binaryControlPort"
                )
        if needs_preflight.get("dashboard"):
            if not self._active_command_owns_demo_port(
                "dashboard",
                "--listen",
                f"{DEMO_HOST}:{DEMO_DASHBOARD_STREAM_PORT}",
            ):
                self._require_fixed_demo_port(
                    DEMO_HOST,
                    DEMO_DASHBOARD_STREAM_PORT,
                    "workflow.demo.dashboardStreamPort",
                )
            if not self._active_command_owns_demo_port(
                "dashboard", "--port", str(DEMO_DASHBOARD_WEB_PORT)
            ):
                self._require_fixed_demo_port(
                    DEMO_HOST, DEMO_DASHBOARD_WEB_PORT, "workflow.demo.dashboardWebPort"
                )
        if needs_preflight.get("streamer"):
            self._require_file(config.streamer.input_path, "streamer.inputPath")
            if not self._active_command_owns_demo_port(
                "streamer", "--control-port", str(DEMO_JSONL_CONTROL_PORT)
            ):
                self._require_fixed_demo_port(
                    DEMO_HOST, DEMO_JSONL_CONTROL_PORT, "workflow.demo.jsonlControlPort"
                )

    def _active_command_owns_demo_port(
        self, slot: str, option: str, expected_value: str
    ) -> bool:
        """Return whether an active managed slot owns a demo listener.

        This distinction matters for ``forceRestart``: the fixed port is
        expected to be busy while the old run is still alive, but it is safe
        to admit the replacement because the supervisor stops that exact run
        before spawning the new one.  A listener not attributable to the same
        managed slot still fails closed.
        """
        record = self.supervisor.record(slot)
        if record is None or record.state not in ACTIVE_STATES:
            return False
        argv = record.command.argv
        try:
            index = argv.index(option)
        except ValueError:
            return False
        return index + 1 < len(argv) and argv[index + 1] == expected_value

    def _require_fixed_demo_port(self, host: str, port: int, field: str) -> None:
        if _port_available(host, port):
            return
        owner = _port_owner_detail(host, port)
        raise OperatorError(
            409,
            "port_in_use",
            f"{host}:{port} is required by the complete demo and is already in use ({owner})",
            details={"path": field, "fixedPort": port, "owner": owner},
        )

    async def _wait_for_process_log(
        self,
        record: RunRecord,
        marker: str,
        label: str,
        cancel_event: asyncio.Event | None = None,
        *,
        after: int = 0,
    ) -> None:
        deadline = asyncio.get_running_loop().time() + self.workflow_timeout
        cursor = after
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            if record.state in FINAL_STATES:
                raise OperatorError(
                    409,
                    "process_failed",
                    record.error or f"{label} exited during startup",
                )
            entries, next_seq, _ = self.supervisor.logs.query(
                after=cursor, limit=5000, run_id=record.run_id
            )
            if any(marker in str(entry.get("line", "")) for entry in entries):
                return
            cursor = next_seq
            if asyncio.get_running_loop().time() >= deadline:
                raise OperatorError(
                    409,
                    "readiness_timeout",
                    f"{label} did not become ready before timeout",
                    details={"waitingFor": [marker]},
                )
            await asyncio.sleep(0.05)

    async def _wait_control_ready(
        self,
        record: RunRecord,
        host: str,
        port: int,
        label: str,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        deadline = asyncio.get_running_loop().time() + self.workflow_timeout
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            if record.state in FINAL_STATES:
                raise OperatorError(
                    409,
                    "process_failed",
                    record.error or f"{label} exited during startup",
                )
            if await _tcp_reachable(host, port):
                await asyncio.sleep(0)
                if record.state in FINAL_STATES:
                    continue
                return
            if asyncio.get_running_loop().time() >= deadline:
                raise OperatorError(
                    409,
                    "readiness_timeout",
                    f"{label} did not become ready before timeout",
                    details={"waitingFor": [f"{host}:{port}"]},
                )
            await asyncio.sleep(0.05)

    async def _wait_dashboard_ready(
        self, record: RunRecord, cancel_event: asyncio.Event | None = None
    ) -> None:
        config = record.active_config.dashboard
        deadline = asyncio.get_running_loop().time() + self.workflow_timeout
        web_ready = False
        targets: set[tuple[str, int]] = set()
        if config.source == "listen":
            targets.add((_connect_host(config.listen_host), config.listen_port))
        while not web_ready or targets:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            if record.state in FINAL_STATES:
                raise OperatorError(409, "dashboard_failed", record.error or "dashboard exited during startup")
            if not web_ready:
                web_ready = await _http_reachable(f"http://127.0.0.1:{config.web_port}/")
            for target in tuple(targets):
                if await _tcp_reachable(*target):
                    targets.discard(target)
            if web_ready and not targets:
                return
            if asyncio.get_running_loop().time() >= deadline:
                raise OperatorError(
                    409,
                    "readiness_timeout",
                    "dashboard did not become ready before timeout",
                    details={
                        "waitingFor": ([f"http://127.0.0.1:{config.web_port}/"] if not web_ready else [])
                        + [f"{host}:{port}" for host, port in sorted(targets)]
                    },
                )
            await asyncio.sleep(0.1)

    async def _rollback(self, created: list[tuple[str, str]]) -> list[dict[str, Any]]:
        failures: list[dict[str, Any]] = []
        for slot, run_id in reversed(created):
            record = self.supervisor.record(slot)
            if record and record.run_id == run_id and record.state in ACTIVE_STATES:
                try:
                    await self.supervisor.stop(slot, run_id)
                except Exception as exc:
                    current = self.supervisor.record(slot)
                    failures.append({
                        "slot": slot,
                        "runId": run_id,
                        "error": str(exc),
                        "state": current.state if current and current.run_id == run_id else None,
                    })
                    try:
                        await self.supervisor.log(
                            "operator", None, f"workflow rollback failed for {slot}/{run_id}: {exc}"
                        )
                    except Exception:
                        pass
        return failures

    async def _stop_all_barrier(self) -> None:
        listener_endpoints = _managed_listener_endpoints(
            {
                slot: record.command.argv
                for slot, record in self.supervisor.active_records().items()
            }
        )
        errors: list[str] = []
        try:
            await self.supervisor.stop_all()
        except Exception as exc:
            errors.append(str(exc))
        async with self._command_lock:
            async with self._workflow_lock:
                pass
            try:
                await self.supervisor.stop_all()
            except Exception as exc:
                errors.append(str(exc))
            active = {
                slot: record.snapshot()
                for slot, record in self.supervisor.active_records().items()
            }
        if active:
            raise OperatorError(
                500,
                "stop_failed",
                "one or more managed processes could not be stopped",
                details={"failures": errors, "activeProcesses": active},
            )
        unreleased = await _wait_for_listener_release(listener_endpoints)
        if unreleased:
            listeners = [
                {
                    "host": host,
                    "port": port,
                    "slots": sorted(slots),
                    "owner": _port_owner_detail(host, port),
                }
                for (host, port), slots in sorted(unreleased.items())
            ]
            raise OperatorError(
                500,
                "stop_failed",
                "one or more managed listener ports remain in use after stop",
                details={"failures": errors, "listeners": listeners},
            )
        for error in errors:
            await self.supervisor.log("operator", None, f"stop warning: {error}")

    async def _open_dashboard(self, params: Mapping[str, Any]) -> dict[str, Any]:
        record = self.supervisor.record("dashboard")
        created = False
        if record is None or record.state not in ACTIVE_STATES:
            async with self._command_lock:
                config = self.config
                self._preflight_dashboard(config)
                record, created = await self._start("dashboard", self.factory.dashboard(config), config, params)
        if record.state != "ready":
            try:
                await self._wait_dashboard_ready(record)
                if not await self.supervisor.mark_ready("dashboard", record.run_id):
                    raise OperatorError(409, "dashboard_stopped", "dashboard was stopped before it became ready")
            except Exception:
                if created and record.state in ACTIVE_STATES:
                    await self.supervisor.stop("dashboard", record.run_id)
                raise
        url = f"http://127.0.0.1:{record.active_config.dashboard.web_port}"
        current = self.supervisor.record("dashboard")
        if current is None or current.run_id != record.run_id or current.state != "ready":
            raise OperatorError(409, "dashboard_stopped", "dashboard stopped before its page was opened")
        return {"dashboardUrl": url, "runId": record.run_id}

    async def _apply_runtime_timing(self) -> dict[str, Any]:
        async with self._runtime_lock:
            runtime = self.config.runtime
            scale = runtime.time_scale
            if scale > 0:
                self._last_positive_scale = scale
            packet: dict[str, Any] = {
                "type": "command",
                "target": "runtime",
                "command": "runtime_timing",
                "time_scale": self._last_positive_scale,
                "output_fps": max(0.001, runtime.output_fps),
                "paused": runtime.paused or scale <= 0,
            }
            targets: list[tuple[str, int]] = []
            stream_record = self.supervisor.record("streamer")
            stream = (
                stream_record.active_config.streamer
                if stream_record and stream_record.state in ACTIVE_STATES
                else self.config.streamer
            )
            if stream.control_port > 0:
                targets.append((stream.control_host or "127.0.0.1", stream.control_port))
            binary_record = self.supervisor.record("jolt_streamer")
            if binary_record and binary_record.state in ACTIVE_STATES:
                targets.append((DEMO_HOST, DEMO_BINARY_CONTROL_PORT))
            jolt_record = self.supervisor.record("jolt")
            jolt = (
                jolt_record.active_config.jolt
                if jolt_record and jolt_record.state in ACTIVE_STATES
                else self.config.jolt
            )
            if jolt.mode == "rails" and jolt.control_port > 0:
                targets.append(("127.0.0.1", jolt.control_port))
            targets = list(dict.fromkeys(targets))
            if not targets:
                raise OperatorError(422, "control_target", "no valid runtime control targets are configured")
            responses: list[dict[str, Any]] = []
            for host, port in targets:
                try:
                    response = await asyncio.to_thread(send_control_command, host, port, packet, timeout=1.0)
                    responses.append({"host": host, "port": port, "response": response})
                    await self.supervisor.log("operator", None, f"runtime timing {host}:{port}: {response}")
                except Exception as exc:
                    responses.append({"host": host, "port": port, "error": str(exc)})
                    await self.supervisor.log("operator", None, f"runtime timing {host}:{port} failed: {exc}")
            return {"responses": responses}

    async def _select_jolt_build_output(self) -> OperatorConfig:
        suffix = ".exe" if os.name == "nt" else ""
        relative = f"bin/JoltConsumer{suffix}"
        if Path(self.factory.artifact_path(self.config.jolt.binary)) == Path(
            self.factory.artifact_path(relative)
        ):
            return self.config
        config = dataclasses.replace(
            self.config, jolt=dataclasses.replace(self.config.jolt, binary=relative)
        )
        async with self._config_lock:
            await self._commit_locked(config)
        return self.config

    async def _use_download_keys(self) -> dict[str, Any]:
        selected = self.config.ephemeris.download_kernels
        unknown = [
            key for key in selected if key not in EPHEMERIS_KERNEL_FILENAMES
        ]
        paths = list(dict.fromkeys(
            ephemeris_kernel_path(key)
            for key in selected
            if key in EPHEMERIS_KERNEL_FILENAMES
            and EPHEMERIS_KERNEL_FILENAMES[key].endswith(".bsp")
        ))
        use_tls = EPHEMERIS_TLS_KEY in selected
        if not paths and not use_tls:
            return {"unknownKeys": unknown, "message": "no conversion input keys were recognized"}
        paths.sort(key=_bsp_load_sort_key)
        ephemeris = dataclasses.replace(
            self.config.ephemeris,
            bsp_paths=tuple(paths) if paths else self.config.ephemeris.bsp_paths,
            tls_path=(
                ephemeris_kernel_path(EPHEMERIS_TLS_KEY)
                if use_tls
                else self.config.ephemeris.tls_path
            ),
        )
        if ephemeris == self.config.ephemeris:
            return {"unknownKeys": unknown, "message": "conversion inputs already match selected keys"}
        config = dataclasses.replace(
            self.config,
            ephemeris=ephemeris,
        )
        async with self._config_lock:
            await self._commit_locked(config)
        return {"unknownKeys": unknown}

    async def _use_ephemeris_output(self, *, rails: bool) -> None:
        async with self._config_lock:
            await self._use_ephemeris_output_locked(rails=rails)

    async def _use_ephemeris_output_locked(self, *, rails: bool) -> None:
        e, s, j = self.config.ephemeris, self.config.streamer, self.config.jolt
        self._require_file(
            e.rails_output_path if rails else e.rebound_output_path,
            "ephemeris.railsOutputPath" if rails else "ephemeris.reboundOutputPath",
        )
        canonical_rails_path = ""
        promotion_cancelled = False
        if rails:
            canonical_rails_path = default_config(self.root).streamer.rails_path
            generated = Path(self.factory.path(e.rails_output_path))
            durable = self._durable_data_path(canonical_rails_path)
            try:
                promotion_cancelled = await _await_rail_promotion(generated, durable)
            except ValueError as exc:
                raise OperatorError(
                    422,
                    "invalid_rail_output",
                    f"generated Rail output is invalid: {exc}",
                    details={"path": "ephemeris.railsOutputPath"},
                ) from exc
            except OSError as exc:
                raise OperatorError(
                    500,
                    "rail_promotion_failed",
                    f"could not promote generated Rail output to {durable}: {exc}",
                    details={"path": "ephemeris.railsOutputPath"},
                ) from exc
        duration_seconds = max(0.0, e.duration_days * 86400.0)
        sample_seconds = max(1.0, e.sample_dt_hours * 3600.0)
        fps = max(1.0, self.config.runtime.output_fps)
        dt_out = max(1.0, sample_seconds / fps)
        if rails:
            horizon = min(duration_seconds, 30.0 * 86400.0)
        else:
            horizon = min(duration_seconds, max(sample_seconds * 24.0, dt_out * 8.0))
        every = max(dt_out, min(sample_seconds, 3600.0))
        future = dataclasses.replace(
            s.future, horizon=horizon, samples=720, every=every, max_points=24000,
            workers=default_config(self.root).streamer.future.workers,
        )
        s = dataclasses.replace(
            s,
            t_end=duration_seconds,
            dt_out=dt_out,
            future=future,
            time_scale=sample_seconds,
        )
        j = dataclasses.replace(j, duration=duration_seconds, time_scale=sample_seconds)
        if rails:
            scale = {"cm": 1e-11, "m": 1e-9, "km": 1e-6}[e.rails_units]
            s = dataclasses.replace(s, source="rails", rails_path=canonical_rails_path)
            j = dataclasses.replace(
                j, mode="rails", rails_path=canonical_rails_path,
                position_scale=scale, radius_scale=scale,
            )
        else:
            s = dataclasses.replace(
                s, source="rebound", input_path=e.rebound_output_path,
                snapshot=-1, integrator="whfast", dt=86400.0,
            )
        config = dataclasses.replace(
            self.config,
            runtime=dataclasses.replace(self.config.runtime, time_scale=sample_seconds),
            streamer=s,
            jolt=j,
        )
        await self._commit_locked(config)
        if promotion_cancelled:
            raise asyncio.CancelledError

    def _durable_data_path(self, value: str) -> Path:
        """Resolve one canonical logical data path without following its leaf."""

        logical = Path(value)
        if logical.is_absolute() or not logical.parts or logical.parts[0] != "data":
            raise OperatorError(
                500,
                "invalid_runtime_layout",
                f"canonical Rail path is not under the data root: {value}",
            )
        data_root = self.factory.data_root.resolve(strict=False)
        unresolved = data_root.joinpath(*logical.parts[1:])
        parent = unresolved.parent.resolve(strict=False)
        try:
            parent.relative_to(data_root)
        except ValueError as exc:
            raise OperatorError(
                500,
                "invalid_runtime_layout",
                f"canonical Rail path escapes the data root: {value}",
            ) from exc
        destination = parent / unresolved.name
        if destination.is_symlink():
            raise OperatorError(
                500,
                "invalid_runtime_layout",
                f"canonical Rail path may not be a symbolic link: {destination}",
            )
        return destination

    async def _commit_locked(self, config: OperatorConfig) -> None:
        config = portable_config(config, self.root)
        config, issues = parse_config(config.to_dict(), self.root)
        if issues:
            raise OperatorError(422, "validation_failed", "configuration is invalid", issues=issues)
        revision = self.revision + 1

        async def durable_commit() -> None:
            # Disk and in-memory revision form one logical transaction.  The
            # blocking atomic replace continues in its worker thread even if an
            # HTTP handler is cancelled, so the state update must be shielded
            # and completed before the config lock is released as well.
            stored = await asyncio.to_thread(
                self.store.save, portable_config(config, self.root), revision
            )
            self.config = stored.config
            self.revision = stored.revision
            self.updated_at = stored.updated_at
            await self.events.publish("config", {
                "revision": self.revision,
                "config": self.config.to_dict(),
                "previews": self.current_preview().to_dict(),
            })

        transaction = asyncio.create_task(
            durable_commit(), name=f"operator-config-commit-r{revision}"
        )
        cancelled = False
        while True:
            try:
                await asyncio.shield(transaction)
            except asyncio.CancelledError:
                if transaction.cancelled():
                    raise
                # Keep both config locks until the durable write, in-memory
                # revision, and event publication have converged.  Multiple
                # cancellation requests are deliberately deferred here.
                cancelled = True
                continue
            break
        if cancelled:
            raise asyncio.CancelledError

    def _config_fields(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "revision": self.revision,
            "config": self.config.to_dict(),
            "previews": self.current_preview().to_dict(),
        }

    def _preflight_dashboard(self, config: OperatorConfig) -> None:
        current = self.supervisor.record("dashboard")
        active = current.active_config.dashboard if current and current.state in ACTIVE_STATES else None
        if active is None or active.web_port != config.dashboard.web_port:
            self._require_available_port("127.0.0.1", config.dashboard.web_port, "dashboard.webPort")
        same_listen = bool(
            active
            and active.source == "listen"
            and active.listen_host == config.dashboard.listen_host
            and active.listen_port == config.dashboard.listen_port
        )
        if config.dashboard.source == "listen" and not same_listen:
            self._require_available_port(
                config.dashboard.listen_host, config.dashboard.listen_port, "dashboard.listenPort"
            )
        if config.dashboard.source == "replay":
            self._require_file(config.dashboard.replay_path, "dashboard.replayPath")

    def _preflight_streamer(self, config: OperatorConfig) -> None:
        c = config.streamer
        self._require_file(c.input_path if c.source == "rebound" else c.rails_path,
                           "streamer.inputPath" if c.source == "rebound" else "streamer.railsPath")
        current = self.supervisor.record("streamer")
        active = current.active_config.streamer if current and current.state in ACTIVE_STATES else None
        same_control = bool(
            active and active.control_host == c.control_host and active.control_port == c.control_port
        )
        if c.control_port and not same_control:
            self._require_available_port(c.control_host, c.control_port, "streamer.controlPort")

    def _preflight_ephemeris(self, config: OperatorConfig) -> None:
        if not config.ephemeris.bsp_paths:
            raise OperatorError(
                422,
                "validation_failed",
                "configuration is invalid",
                issues=(ValidationIssue(
                    "ephemeris.bspPaths",
                    "required",
                    "at least one BSP kernel is required for ephemeris conversion",
                ),),
            )
        self._require_file(config.ephemeris.tls_path, "ephemeris.tlsPath")
        self._require_file(config.ephemeris.body_config_path, "ephemeris.bodyConfigPath")
        for index, path in enumerate(config.ephemeris.bsp_paths):
            self._require_file(path, f"ephemeris.bspPaths[{index}]")

    def _preflight_jolt(self, config: OperatorConfig) -> None:
        c = config.jolt
        self._require_file(c.binary, "jolt.binary")
        if c.mode == "rails":
            self._require_file(c.rails_path, "jolt.railsPath")
        current = self.supervisor.record("jolt")
        active = current.active_config.jolt if current and current.state in ACTIVE_STATES else None
        if c.mode == "rails":
            same_control = bool(
                active and active.mode == "rails" and active.control_port == c.control_port
            )
            if c.control_port and not same_control:
                self._require_available_port("127.0.0.1", c.control_port, "jolt.controlPort")
        else:
            same_stream = bool(
                active and active.mode == "stream" and active.stream_port == c.stream_port
            )
            if not same_stream:
                self._require_available_port("127.0.0.1", c.stream_port, "jolt.streamPort")

    def _require_file(self, value: str, field: str) -> None:
        resolver = self.factory.artifact_path if field == "jolt.binary" else self.factory.path
        path = Path(resolver(value))
        if not path.is_file():
            raise OperatorError(422, "file_missing", f"file does not exist: {path}", details={"path": field})

    def _require_available_port(self, host: str, port: int, field: str) -> None:
        if _port_available(host, port):
            return
        replacement = _next_available(port + 1, host)
        raise OperatorError(
            409,
            "port_in_use",
            f"{host}:{port} is already in use",
            details={"path": field, "suggestedPort": replacement},
        )


_RAIL_MAGIC = b"CDE2TRK1"
_RAIL_HEADER_MAX_BYTES = 16 * 1024 * 1024
_RAIL_STATE_BYTES = 6 * 8


async def _await_rail_promotion(source: Path, destination: Path) -> bool:
    """Finish the blocking promotion before honoring request cancellation."""

    transaction = asyncio.create_task(
        asyncio.to_thread(_promote_rail_file, source, destination),
        name="operator-rail-promotion",
    )
    cancelled = False
    while True:
        try:
            await asyncio.shield(transaction)
        except asyncio.CancelledError:
            if transaction.cancelled():
                raise
            cancelled = True
            continue
        break
    return cancelled


def _validate_rail_file(path: Path) -> None:
    """Validate the shared Python/Jolt CDE2TRK1 structural contract."""

    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Rail output is not a regular file: {path}")
    size = path.stat().st_size
    with path.open("rb") as handle:
        if handle.read(len(_RAIL_MAGIC)) != _RAIL_MAGIC:
            raise ValueError(f"unsupported CDE2TRK1 magic in {path}")
        encoded_length = handle.read(4)
        if len(encoded_length) != 4:
            raise ValueError(f"truncated CDE2TRK1 header length in {path}")
        header_length = struct.unpack("<I", encoded_length)[0]
        if not 0 < header_length <= _RAIL_HEADER_MAX_BYTES:
            raise ValueError(f"invalid CDE2TRK1 header length {header_length} in {path}")
        encoded_header = handle.read(header_length)
        if len(encoded_header) != header_length:
            raise ValueError(f"truncated CDE2TRK1 header in {path}")

    try:
        header = json.loads(encoded_header.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid CDE2TRK1 JSON header in {path}: {exc}") from exc
    if not isinstance(header, dict):
        raise ValueError(f"CDE2TRK1 header must be an object in {path}")

    frame_count = header.get("frame_count")
    body_count = header.get("body_count")
    if (
        not isinstance(frame_count, int)
        or isinstance(frame_count, bool)
        or frame_count <= 0
    ):
        raise ValueError(f"invalid CDE2TRK1 frame_count in {path}")
    if (
        not isinstance(body_count, int)
        or isinstance(body_count, bool)
        or body_count <= 0
    ):
        raise ValueError(f"invalid CDE2TRK1 body_count in {path}")
    sample_dt = header.get("sample_dt_seconds")
    if (
        not isinstance(sample_dt, (int, float))
        or isinstance(sample_dt, bool)
        or not math.isfinite(float(sample_dt))
        or float(sample_dt) <= 0.0
    ):
        raise ValueError(f"invalid CDE2TRK1 sample_dt_seconds in {path}")
    bodies = header.get("bodies")
    if not isinstance(bodies, list) or len(bodies) != body_count:
        raise ValueError(f"CDE2TRK1 body metadata does not match body_count in {path}")

    data_offset = len(_RAIL_MAGIC) + 4 + header_length
    expected_size = data_offset + frame_count * body_count * _RAIL_STATE_BYTES
    if size != expected_size:
        raise ValueError(
            f"CDE2TRK1 file size mismatch in {path}: {size} != {expected_size}"
        )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _promote_rail_file(source: Path, destination: Path) -> None:
    """Copy a generated Rail candidate into durable data with atomic replace."""

    source = source.resolve(strict=True)
    _validate_rail_file(source)
    if source == destination.resolve(strict=False):
        return

    source_before = source.stat()
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    temporary = Path(temporary_name)
    descriptor_open = True
    source_digest = hashlib.sha256()
    try:
        with source.open("rb") as reader, os.fdopen(descriptor, "wb") as writer:
            descriptor_open = False
            while chunk := reader.read(1024 * 1024):
                source_digest.update(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())

        source_after = source.stat()
        source_identity_before = (
            source_before.st_dev,
            source_before.st_ino,
            source_before.st_size,
            source_before.st_mtime_ns,
        )
        source_identity_after = (
            source_after.st_dev,
            source_after.st_ino,
            source_after.st_size,
            source_after.st_mtime_ns,
        )
        if source_identity_after != source_identity_before:
            raise ValueError(f"Rail output changed while it was being promoted: {source}")

        _validate_rail_file(temporary)
        if _sha256_file(temporary) != source_digest.hexdigest():
            raise OSError(f"copied Rail output failed SHA-256 verification: {source}")
        os.replace(temporary, destination)
    finally:
        if descriptor_open:
            os.close(descriptor)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


async def _tcp_reachable(host: str, port: int) -> bool:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=0.2)
        del reader
        writer.close()
        await writer.wait_closed()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def _http_reachable(url: str) -> bool:
    def check() -> bool:
        try:
            with urllib.request.urlopen(url, timeout=0.25) as response:
                return 200 <= int(response.status) < 500
        except urllib.error.HTTPError as exc:
            return 200 <= int(exc.code) < 500
        except Exception:
            return False

    return await asyncio.to_thread(check)


def _managed_listener_endpoints(
    commands: Mapping[str, tuple[str, ...]],
) -> dict[tuple[str, int], set[str]]:
    """Recover loopback listeners owned by the active managed commands."""

    endpoints: dict[tuple[str, int], set[str]] = {}

    def add(slot: str, host: str, raw_port: str | None) -> None:
        try:
            port = int(raw_port or "0")
        except ValueError:
            return
        if not 1 <= port <= 65535:
            return
        normalized_host = "127.0.0.1" if host in ("", "localhost") else host
        endpoints.setdefault((normalized_host, port), set()).add(slot)

    for slot, argv in commands.items():
        if slot == "dashboard":
            listen = _command_option(argv, "--listen")
            if listen and ":" in listen:
                host, raw_port = listen.rsplit(":", 1)
                add(slot, host, raw_port)
            add(slot, "127.0.0.1", _command_option(argv, "--port"))
        elif slot in ("streamer", "jolt_streamer"):
            add(
                slot,
                _command_option(argv, "--control-host") or "127.0.0.1",
                _command_option(argv, "--control-port"),
            )
        elif slot == "jolt":
            add(slot, "127.0.0.1", _command_option(argv, "--port"))
            add(slot, "127.0.0.1", _command_option(argv, "--control-port"))
    return endpoints


def _command_option(argv: tuple[str, ...], option: str) -> str | None:
    try:
        index = argv.index(option)
    except ValueError:
        return None
    return argv[index + 1] if index + 1 < len(argv) else None


async def _wait_for_listener_release(
    endpoints: Mapping[tuple[str, int], set[str]],
    *,
    timeout: float = 2.0,
) -> dict[tuple[str, int], set[str]]:
    if not endpoints:
        return {}
    deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
    while True:
        busy = {
            endpoint: set(slots)
            for endpoint, slots in endpoints.items()
            if not _port_available(*endpoint)
        }
        if not busy or asyncio.get_running_loop().time() >= deadline:
            return busy
        await asyncio.sleep(0.05)


def _port_available(host: str, port: int) -> bool:
    bind_host = host
    if bind_host in ("localhost", ""):
        bind_host = "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            # The Linux runtime listeners use SO_REUSEADDR so that a clean
            # stop can be followed by an immediate restart while old
            # connections finish their TCP TIME_WAIT lifecycle.  Admission
            # must use the same bind semantics or it reports a phantom
            # ``port_in_use`` even though no process is listening.  Keep the
            # Windows behavior unchanged: Winsock's SO_REUSEADDR semantics
            # are broader and are not the ownership contract used here.
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_host, port))
            # A successful bind alone is insufficient on a few socket stacks;
            # verify that the probe can assume the listener role as well.
            sock.listen(1)
        return True
    except OSError:
        return False


def _port_owner_detail(host: str, port: int) -> str:
    """Best-effort, read-only Linux listener attribution for conflict messages."""

    try:
        result = subprocess.run(
            ["ss", "-ltnp"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "owner unavailable"
    if result.returncode != 0:
        return "owner unavailable"
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        local = fields[3]
        if not local.endswith(f":{port}"):
            continue
        match = re.search(r'users:\(\(\"([^\"]+)\",pid=(\d+)', line)
        if match:
            return f"PID {match.group(2)} ({match.group(1)})"
        return f"listener at {local}; PID unavailable"
    return f"listener on {host}:{port}; owner unavailable"


def _next_available(preferred: int, host: str, attempts: int = 100) -> int | None:
    for port in range(max(1, preferred), min(65536, preferred + attempts)):
        if _port_available(host, port):
            return port
    return None


def _connect_host(host: str) -> str:
    return "127.0.0.1" if host in ("0.0.0.0", "::", "") else host


def _open_path(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        raise RuntimeError("opening host folders is unavailable outside native Windows")


def _git_revision(root: Path) -> str:
    return git_source_revision(root)


def _service_signature(status: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        status.get("state"),
        status.get("ready"),
        status.get("code"),
        status.get("message"),
        status.get("checkedAt"),
        status.get("endpoint"),
        status.get("bridgeVersion"),
        status.get("runtimeVersion"),
        status.get("sourceCommit"),
        status.get("sourceDigest"),
        status.get("localSourceCommit"),
        status.get("localSourceDigest"),
        status.get("sourceDirty"),
        status.get("localSourceDirty"),
        tuple(status.get("capabilities") or ()),
        status.get("queueDepth"),
        status.get("generation"),
    )


def _bsp_load_sort_key(value: str) -> tuple[int, str]:
    name = Path(value).name.lower()
    if name.startswith("de") and name.endswith("s.bsp"):
        return (1, name)
    if name.startswith("de") and name.endswith(".bsp"):
        return (2, name)
    return (0, name)
