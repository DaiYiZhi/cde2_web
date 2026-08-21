"""Operator orchestration, workflows, and the strict action allow-list."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import socket
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from runtime_timing import send_control_command

from .commands import CommandFactory, CommandPreview, CommandSpec
from .events import EventHub
from .models import (
    SCHEMA_VERSION,
    OperatorConfig,
    ValidationIssue,
    default_config,
    parse_config,
    portable_config,
)
from .persistence import ConfigStore
from .supervisor import (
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
    "process.stopDashboard", "process.stopStreamer", "process.stopJolt", "process.stopJoltBuild",
    "ephemeris.stop", "gmat.stop", "gmat.openFolder", "gmat.openBatchOutput",
    "system.stopAll", "system.shutdown", "system.openDashboard",
))

ALL_ACTIONS = SAFE_ACTIONS | frozenset((
    "workflow.startRealtime",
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
            missing = [
                str(path) for path in (
                    Path(self.factory.path(self.config.gmat.exe_path)),
                    Path(self.factory.path(self.config.gmat.console_path)),
                ) if not path.exists()
            ]
            if missing:
                raise OperatorError(422, "gmat_missing", "required GMAT files are missing", details={"missing": missing})
            return {"message": "GMAT runtime is ready"}
        if action == "gmat.download":
            record, created = await self._start(
                "gmat_download", self.factory.gmat_download(self.config), self.config, params
            )
            return {"runId": record.run_id, "created": created}
        if action == "gmat.startGui":
            spec = self.factory.gmat_gui(self.config)
            if self._should_preflight("gmat_gui", spec, params):
                self._require_file(self.config.gmat.exe_path, "gmat.exePath")
            record, created = await self._start("gmat_gui", spec, self.config, params)
            return {"runId": record.run_id, "created": created}
        if action == "gmat.startConsole":
            spec = self.factory.gmat_console(self.config)
            if self._should_preflight("gmat_console", spec, params):
                self._require_file(self.config.gmat.console_path, "gmat.consolePath")
            record, created = await self._start(
                "gmat_console", spec, self.config, params
            )
            return {"runId": record.run_id, "created": created}
        if action == "gmat.startBatch":
            spec = self.factory.gmat_batch(self.config)
            if self._should_preflight("gmat_batch", spec, params):
                self._require_file(self.config.gmat.console_path, "gmat.consolePath")
                if not self.config.gmat.batch_scripts and not self.config.gmat.batch_list_paths:
                    raise OperatorError(422, "gmat_batch_input", "choose at least one GMAT script or script-list file")
            record, created = await self._start(
                "gmat_batch", spec, self.config, params
            )
            return {"runId": record.run_id, "created": created}
        if action == "gmat.stop":
            return await self._stop_group(
                ("gmat_batch", "gmat_console", "gmat_gui", "gmat_download"), run_id
            )
        if action == "gmat.openFolder":
            path = Path(self.factory.path(self.config.gmat.root_path))
            if not path.exists():
                raise OperatorError(422, "path_missing", f"GMAT folder does not exist: {path}")
            await asyncio.to_thread(_open_path, path)
            return {"message": str(path)}
        if action == "gmat.openBatchOutput":
            path = Path(self.factory.path(self.config.gmat.batch_output_path))
            await asyncio.to_thread(path.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(_open_path, path)
            return {"message": str(path)}
        if action == "runtime.applyTiming":
            return await self._apply_runtime_timing()
        if action == "system.openDashboard":
            return await self._open_dashboard(params)
        if action == "system.stopAll":
            self._workflow_cancel.set()
            await self._stop_all_barrier()
            return {"message": "all managed processes stopped"}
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
        cancel_workflow = slot in ("dashboard", "streamer") and self._workflow_lock.locked()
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
                await asyncio.to_thread(webbrowser.open, f"{url}/?v=vue-three-1-{int(time.time())}")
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
        await asyncio.to_thread(webbrowser.open, f"{url}/?v=vue-three-1-{int(time.time())}")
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
        relative = f"temp/build/jolt-consumer/{self.config.jolt.build_config}/JoltConsumer.exe"
        if Path(self.factory.path(self.config.jolt.exe_path)) == Path(self.factory.path(relative)):
            return self.config
        config = dataclasses.replace(
            self.config, jolt=dataclasses.replace(self.config.jolt, exe_path=relative)
        )
        async with self._config_lock:
            await self._commit_locked(config)
        return self.config

    async def _use_download_keys(self) -> dict[str, Any]:
        names = {
            "de440": "de440.bsp", "de440s": "de440s.bsp", "mars_moons": "mar099s.bsp",
            "jupiter_moons": "jup365.bsp", "saturn_moons": "sat441.bsp",
            "pluto_moons": "plu060.bsp", "asteroids_300": "codes_300ast_20100725.bsp",
        }
        unknown = [
            key for key in self.config.ephemeris.download_kernels
            if key not in names and key != "naif0012"
        ]
        paths = list(dict.fromkeys(
            f"data/ephemeris/{names[key]}"
            for key in self.config.ephemeris.download_kernels if key in names
        ))
        if not paths:
            return {"unknownKeys": unknown, "message": "no BSP kernel keys were recognized"}
        paths.sort(key=_bsp_load_sort_key)
        config = dataclasses.replace(
            self.config,
            ephemeris=dataclasses.replace(self.config.ephemeris, bsp_paths=tuple(paths)),
        )
        async with self._config_lock:
            await self._commit_locked(config)
        return {"unknownKeys": unknown}

    async def _use_ephemeris_output(self, *, rails: bool) -> None:
        e, s, j = self.config.ephemeris, self.config.streamer, self.config.jolt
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
            s = dataclasses.replace(s, source="rails", rails_path=e.rails_output_path)
            j = dataclasses.replace(
                j, mode="rails", rails_path=e.rails_output_path,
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
        async with self._config_lock:
            await self._commit_locked(config)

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
            self._require_available_port("0.0.0.0", config.dashboard.web_port, "dashboard.webPort")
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
        self._require_file(config.ephemeris.tls_path, "ephemeris.tlsPath")
        self._require_file(config.ephemeris.body_config_path, "ephemeris.bodyConfigPath")
        for index, path in enumerate(config.ephemeris.bsp_paths):
            self._require_file(path, f"ephemeris.bspPaths[{index}]")

    def _preflight_jolt(self, config: OperatorConfig) -> None:
        c = config.jolt
        self._require_file(c.exe_path, "jolt.exePath")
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
                self._require_available_port("0.0.0.0", c.stream_port, "jolt.streamPort")

    def _require_file(self, value: str, field: str) -> None:
        path = Path(self.factory.path(value))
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


def _port_available(host: str, port: int) -> bool:
    bind_host = host
    if bind_host in ("localhost", ""):
        bind_host = "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((bind_host, port))
        return True
    except OSError:
        return False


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
        webbrowser.open(path.as_uri())


def _bsp_load_sort_key(value: str) -> tuple[int, str]:
    name = Path(value).name.lower()
    if name.startswith("de") and name.endswith("s.bsp"):
        return (1, name)
    if name.startswith("de") and name.endswith(".bsp"):
        return (2, name)
    return (0, name)
