"""Operator orchestration, workflows, and the strict action allow-list."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timezone
import json
import math
import os
import platform
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from cde2.runtime.source_revision import git_source_revision, source_revision_state
from cde2.runtime.timing import send_control_command
from cde2.game import godot_binary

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
    SCHEMA_VERSION,
    OperatorConfig,
    ValidationIssue,
    default_config,
    ephemeris_kernel_path,
    parse_config,
    portable_config,
)
from cde2.operator.persistence import ConfigStore
from cde2.operator.rail_adoption import RailAdoption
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
    "process.stopJoltStreamer", "process.stopJoltBuild", "process.stopGame",
    "ephemeris.stop",
    "system.stopAll", "system.shutdown", "system.openDashboard",
))

ALL_ACTIONS = SAFE_ACTIONS | frozenset((
    "workflow.startRealtime", "workflow.startDemo", "workflow.startGame",
    "process.startDashboard", "process.startStreamer", "process.startJolt", "process.buildJolt",
    "ephemeris.downloadKernels", "ephemeris.listKernels", "ephemeris.convert",
    "ephemeris.useDownloadKeys", "ephemeris.useReboundOutput", "ephemeris.useRailsOutput",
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
        self.factory = CommandFactory(self.root)
        self._rail_adoption = RailAdoption(self.store.path,
            self._durable_data_path(default_config(self.root).streamer.rails_path))
        self._rail_adoption.recover()
        loaded = self.store.load()
        self.config = loaded.config
        self.revision = loaded.revision
        self.updated_at = loaded.updated_at
        self.load_diagnostic = loaded.diagnostic
        self.supervisor = ProcessSupervisor(self.events)
        self.shutdown_callback = shutdown_callback
        self.workflow_timeout = max(0.25, workflow_timeout)
        self._config_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()
        self._runtime_lock = asyncio.Lock()
        self._workflow_lock = asyncio.Lock()
        self._workflow_cancel = asyncio.Event()
        self._last_positive_scale = max(1e-12, self.config.runtime.time_scale)
    async def initialize(self) -> None:
        if self.load_diagnostic:
            await self.supervisor.log("operator", None, f"config recovery: {self.load_diagnostic}")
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
            "services": {"maneuvers": {"backend": "native"}},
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
        if not godot_binary():
            actions["workflow.startGame"] = {
                "available": False, "reason": "请在 WSL 安装 Godot 4.6，或通过 CDE2_GODOT 指定可执行文件。",
            }
        if not (self.root / "tools" / "build" / "dev.py").is_file():
            actions["process.buildJolt"] = {
                "available": False,
                "reason": "Installed runtimes are immutable; run `.\\cde2.ps1 build` from a source checkout.",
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
            "services": {"maneuvers": {"backend": "native"}},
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
        if action == "workflow.startGame":
            record, created = await self._start("game", self.factory.game(self.config), self.config, params)
            return {"runId": record.run_id, "created": created}
        if action == "process.stopGame":
            return await self._stop("game", run_id)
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
        if action == "runtime.applyTiming":
            return await self._apply_runtime_timing()
        if action == "system.openDashboard":
            return await self._open_dashboard(params)
        if action == "system.stopAll":
            self._workflow_cancel.set()
            await self._stop_all_barrier()
            return {
                "message": (
                    "managed workload processes stopped; the Operator remains available"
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
                "output_scope": "display",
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
            if rails:
                await self._adopt_rail_locked()
            else:
                await self._use_ephemeris_output_locked(rails=False)

    async def _adopt_rail_locked(self) -> None:
        # Public actions (including every start workflow) share _command_lock.
        # Also reject direct/internal adoption while a workflow is starting.
        destination = self._durable_data_path(default_config(self.root).streamer.rails_path)
        def uses_target(slot):
            record = self.supervisor.record(slot)
            if not record or record.state not in ACTIVE_STATES:
                return False
            if slot == "ephemeris_convert":
                return True
            settings = record.active_config.streamer if slot == "streamer" else record.active_config.jolt
            mode = settings.source if slot == "streamer" else settings.mode
            return mode == "rails" and Path(self.factory.path(settings.rails_path)).resolve() == destination.resolve()
        if self._workflow_lock.locked() or any(uses_target(slot) for slot in ("streamer", "jolt", "ephemeris_convert")):
            raise OperatorError(409, "rail_consumers_running", "Stop Rail consumers and generation before adoption")
        source = Path(self.factory.path(self.config.ephemeris.rails_output_path))
        self._require_file(self.config.ephemeris.rails_output_path, "ephemeris.railsOutputPath")
        before = self.config, self.revision, self.updated_at

        async def recover():
            # Cancellation can arrive repeatedly while a filesystem worker is
            # still restoring files. Keep both startup/config locks until done.
            task = asyncio.create_task(asyncio.to_thread(self._rail_adoption.recover))
            while True:
                try:
                    await asyncio.shield(task)
                    return
                except asyncio.CancelledError:
                    if task.cancelled():
                        raise

        async def durable():
            try:
                header, _ = await asyncio.to_thread(self._rail_adoption.prepare, source)
                sample = float(header["sample_dt_seconds"])
                duration = float(header.get("duration_seconds", header.get("t_end_seconds", (header["frame_count"]-1)*sample)))
                units = header.get("units", {}).get("position", "cm")
                if units not in ("cm", "m", "km") or sample <= 0 or duration < 0:
                    raise ValueError("Unsupported Rail units or coverage")
                if header.get("version") == 2 and header.get("t_start_seconds") != 0:
                    raise ValueError("Adopted Rail must cover runtime startup at relative time zero")
                canonical = default_config(self.root).streamer.rails_path
                replacing_current = (self.config.streamer.source == "rails" and
                    Path(self.factory.path(self.config.streamer.rails_path)).resolve() == destination.resolve())
                # Knot density controls interpolation accuracy, not playback or
                # prediction workload. Preserve those settings when replacing
                # the current Rail; only cap the horizon to its new coverage.
                if replacing_current:
                    future = dataclasses.replace(self.config.streamer.future,
                        horizon=min(duration, self.config.streamer.future.horizon))
                else:
                    future = dataclasses.replace(self.config.streamer.future, horizon=min(duration, 30*86400.0),
                        samples=720, every=max(1.0, min(sample, 3600.0)), max_points=24000)
                config = dataclasses.replace(self.config,
                    runtime=self.config.runtime if replacing_current else dataclasses.replace(self.config.runtime, time_scale=sample),
                    streamer=dataclasses.replace(self.config.streamer, source="rails", rails_path=canonical,
                        t_end=duration, dt_out=self.config.streamer.dt_out if replacing_current else max(1.0,sample/max(1.0,self.config.runtime.output_fps)),
                        time_scale=self.config.streamer.time_scale if replacing_current else sample, future=future),
                    jolt=dataclasses.replace(self.config.jolt, mode="rails", rails_path=canonical,
                        duration=duration, time_scale=self.config.jolt.time_scale if replacing_current else sample,
                        position_scale={"cm":1e-11,"m":1e-9,"km":1e-6}[units],
                        radius_scale={"cm":1e-11,"m":1e-9,"km":1e-6}[units]))
                config, issues = parse_config(portable_config(config, self.root).to_dict(), self.root)
                if issues:
                    raise ValueError("Rail-derived configuration is invalid")
                await asyncio.to_thread(self._rail_adoption.promote)
                return await asyncio.to_thread(self.store.save, config, self.revision+1)
            except BaseException:
                await recover()
                raise

        transaction = asyncio.create_task(durable(), name="operator-rail-adoption")
        cancelled = False
        try:
            while True:
                try:
                    stored = await asyncio.shield(transaction)
                    break
                except asyncio.CancelledError:
                    if transaction.cancelled():
                        raise
                    cancelled = True
            if cancelled:
                await recover()
                raise asyncio.CancelledError
            # No await between committing the journal and publishing memory.
            self._rail_adoption.finish()
            self.config, self.revision, self.updated_at = stored.config, stored.revision, stored.updated_at
        except (ValueError, OSError) as exc:
            await recover()
            self.config, self.revision, self.updated_at = before
            raise OperatorError(422 if isinstance(exc, ValueError) else 500,
                "invalid_rail_output" if isinstance(exc, ValueError) else "rail_promotion_failed", str(exc)) from exc
        await self.events.publish("config", {"revision": self.revision, "config": self.config.to_dict(),
                                            "previews": self.current_preview().to_dict()})

    async def _use_ephemeris_output_locked(self, *, rails: bool) -> None:
        assert not rails  # Rail uses the recoverable file/config transaction.
        e, s, j = self.config.ephemeris, self.config.streamer, self.config.jolt
        self._require_file(e.rebound_output_path, "ephemeris.reboundOutputPath")
        duration = max(0.0, e.duration_days * 86400.0)
        sample = max(1.0, e.sample_dt_hours * 3600.0)
        dt_out = max(1.0, sample / max(1.0, self.config.runtime.output_fps))
        future = dataclasses.replace(s.future,
            horizon=min(duration, max(sample * 24.0, dt_out * 8.0)), samples=720,
            every=max(dt_out, min(sample, 3600.0)), max_points=24000,
            workers=default_config(self.root).streamer.future.workers)
        config = dataclasses.replace(self.config,
            runtime=dataclasses.replace(self.config.runtime, time_scale=sample),
            streamer=dataclasses.replace(s, source="rebound", input_path=e.rebound_output_path,
                snapshot=-1, integrator="whfast", dt=86400.0, t_end=duration,
                dt_out=dt_out, future=future, time_scale=sample),
            jolt=dataclasses.replace(j, duration=duration, time_scale=sample))
        await self._commit_locked(config)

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
