"""Run-id-safe process supervision and bounded log retention."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from cde2.operator.commands import CommandSpec
from cde2.operator.events import EventHub
from cde2.operator.models import OperatorConfig


ACTIVE_STATES = frozenset(("starting", "ready", "running", "stopping"))
IDEMPOTENT_STATES = frozenset(("starting", "ready", "running"))
FINAL_STATES = frozenset(("stopped", "succeeded", "failed"))
SLOTS = (
    "dashboard", "streamer", "jolt", "jolt_streamer", "jolt_build",
    "spice_download", "spice_list", "ephemeris_convert",
    "gmat_download", "gmat_gui", "gmat_console", "gmat_batch",
)
CONFLICTS = {
    "jolt": frozenset(("jolt_build",)),
    "jolt_build": frozenset(("jolt",)),
    "spice_download": frozenset(("spice_list", "ephemeris_convert")),
    "spice_list": frozenset(("spice_download", "ephemeris_convert")),
    "ephemeris_convert": frozenset(("spice_download", "spice_list")),
    "gmat_download": frozenset(("gmat_gui", "gmat_console", "gmat_batch")),
    "gmat_gui": frozenset(("gmat_download", "gmat_console", "gmat_batch")),
    "gmat_console": frozenset(("gmat_download", "gmat_gui", "gmat_batch")),
    "gmat_batch": frozenset(("gmat_download", "gmat_gui", "gmat_console")),
}


class SupervisorError(RuntimeError):
    code = "supervisor_error"


class RestartRequired(SupervisorError):
    code = "restart_required"

    def __init__(self, snapshot: dict[str, Any]) -> None:
        super().__init__("a different command is already active in this process slot")
        self.snapshot = snapshot


class RunConflict(SupervisorError):
    code = "run_conflict"


class ResourceConflict(SupervisorError):
    code = "resource_conflict"

    def __init__(self, slot: str, conflicting: dict[str, Any]) -> None:
        super().__init__(f"{slot} conflicts with active process slot {conflicting.get('key')}")
        self.snapshot = conflicting


class ProcessStopping(SupervisorError):
    code = "process_stopping"


@dataclass(slots=True)
class RunRecord:
    slot: str
    run_id: str
    kind: str
    state: str
    command: CommandSpec
    active_config: OperatorConfig
    config_revision: int
    preview_hash: str
    process: asyncio.subprocess.Process | None = None
    pid: int | None = None
    started_at: str = field(default_factory=lambda: _utc_now())
    ended_at: str | None = None
    exit_code: int | None = None
    error: str | None = None
    reader_task: asyncio.Task[None] | None = None
    waiter_task: asyncio.Task[None] | None = None
    stop_task: asyncio.Task[RunRecord] | None = None
    start_claims: set[str] = field(default_factory=set, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "key": self.slot,
            "slot": self.slot,
            "runId": self.run_id,
            "kind": self.kind,
            "state": self.state,
            "pid": self.pid,
            "startedAt": self.started_at,
            "endedAt": self.ended_at,
            "exitCode": self.exit_code,
            "error": self.error,
            "message": self.error or "",
            "configRevision": self.config_revision,
            "activeConfigRevision": self.config_revision,
            "previewHash": self.preview_hash,
            "activeCommand": self.command.to_dict(),
            "activeConfig": self.active_config.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class LogEntry:
    seq: int
    timestamp: str
    slot: str
    run_id: str | None
    line: str
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "slot": self.slot,
            "process": self.slot,
            "runId": self.run_id,
            "line": self.line,
            "message": self.line,
            "truncated": self.truncated,
        }


class LogBuffer:
    def __init__(self, *, per_run_lines: int = 5000, max_bytes: int = 8 * 1024 * 1024, max_line_bytes: int = 8192) -> None:
        self.per_run_lines = max(10, per_run_lines)
        self.max_bytes = max(1024, max_bytes)
        self.max_line_bytes = max(256, max_line_bytes)
        self._entries: deque[LogEntry] = deque()
        self._sizes: deque[int] = deque()
        self._counts: Counter[str | None] = Counter()
        self._bytes = 0

    def normalize(self, line: str) -> tuple[str, bool]:
        raw = line.encode("utf-8", errors="replace")
        truncated = len(raw) > self.max_line_bytes
        if truncated:
            raw = raw[: self.max_line_bytes]
            line = raw.decode("utf-8", errors="ignore") + " …[truncated]"
        return line, truncated

    def append(
        self, seq: int, slot: str, run_id: str | None, line: str, *, truncated: bool = False
    ) -> LogEntry:
        line, extra_truncated = self.normalize(line)
        truncated = truncated or extra_truncated
        raw = line.encode("utf-8")
        entry = LogEntry(seq, _utc_now(), slot, run_id, line, truncated)
        self._entries.append(entry)
        size = len(raw) + 128
        self._sizes.append(size)
        self._bytes += size
        self._counts[run_id] += 1
        while self._counts[run_id] > self.per_run_lines:
            self._remove_oldest_for(run_id)
        while self._entries and self._bytes > self.max_bytes:
            self._popleft()
        return entry

    def query(
        self, *, after: int = 0, limit: int = 500, run_id: str | None = None, slot: str | None = None
    ) -> tuple[list[dict[str, Any]], int, int]:
        limit = max(1, min(5000, limit))
        selected: list[dict[str, Any]] = []
        for entry in self._entries:
            if entry.seq <= after:
                continue
            if run_id is not None and entry.run_id != run_id:
                continue
            if slot is not None and entry.slot != slot:
                continue
            selected.append(entry.to_dict())
            if len(selected) >= limit:
                break
        next_seq = selected[-1]["seq"] if selected else after
        earliest = self._entries[0].seq if self._entries else next_seq
        dropped = max(0, earliest - after - 1) if after else 0
        return selected, next_seq, dropped

    def _remove_oldest_for(self, run_id: str | None) -> None:
        for index, entry in enumerate(self._entries):
            if entry.run_id == run_id:
                entries = list(self._entries)
                sizes = list(self._sizes)
                removed = entries.pop(index)
                removed_size = sizes.pop(index)
                self._entries = deque(entries)
                self._sizes = deque(sizes)
                self._bytes -= removed_size
                self._counts[removed.run_id] -= 1
                return

    def _popleft(self) -> None:
        entry = self._entries.popleft()
        self._bytes -= self._sizes.popleft()
        self._counts[entry.run_id] -= 1


class ProcessSupervisor:
    def __init__(self, events: EventHub, logs: LogBuffer | None = None, *, stop_timeout: float = 5.0) -> None:
        self.events = events
        self.logs = logs or LogBuffer()
        self.stop_timeout = stop_timeout
        self._records: dict[str, RunRecord] = {}
        self._locks = {slot: asyncio.Lock() for slot in SLOTS}
        self._start_lock = asyncio.Lock()
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        self._cancelled_start_tasks: dict[str, asyncio.Task[None]] = {}
        self._cancelled_start_slots: set[str] = set()
        self._closing = False

    def snapshots(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for slot in SLOTS:
            record = self._records.get(slot)
            result[slot] = record.snapshot() if record else {
                "key": slot, "slot": slot, "runId": None, "kind": None, "state": "stopped",
                "pid": None, "startedAt": None, "endedAt": None,
                "exitCode": None, "error": None, "configRevision": None,
                "previewHash": None, "activeCommand": None, "activeConfig": None,
            }
        result["ephemeris"] = self._aggregate_snapshot(
            "ephemeris", ("ephemeris_convert", "spice_download", "spice_list")
        )
        result["gmat"] = self._aggregate_snapshot(
            "gmat", ("gmat_batch", "gmat_console", "gmat_gui", "gmat_download")
        )
        return result

    def record(self, slot: str) -> RunRecord | None:
        return self._records.get(slot)

    def active_records(self) -> dict[str, RunRecord]:
        return {
            slot: record for slot, record in self._records.items()
            if record.state in ACTIVE_STATES
        }

    async def begin_shutdown(self) -> None:
        async with self._start_lock:
            self._closing = True

    async def start(
        self,
        slot: str,
        command: CommandSpec,
        config: OperatorConfig,
        config_revision: int,
        preview_hash: str,
    ) -> tuple[RunRecord, bool]:
        """Start one command without letting caller cancellation orphan it.

        aiohttp request tasks can be cancelled when a client disconnects.  The
        actual admission/spawn operation therefore runs in its own task.  If
        the caller disappears after a new process was admitted, wait for the
        spawn boundary and stop that exact run before propagating cancellation.
        """
        if slot not in self._locks:
            raise SupervisorError(f"unknown process slot: {slot}")
        if self._closing:
            raise SupervisorError("process supervisor is shutting down")
        claim_id = uuid.uuid4().hex
        pending_cleanup = self._cancelled_start_tasks.get(slot)
        if pending_cleanup is not None and not pending_cleanup.done():
            await asyncio.shield(pending_cleanup)
        if slot in self._cancelled_start_slots:
            raise ProcessStopping(
                f"{slot} belongs to a cancelled start and has not finished cleanup"
            )
        if self._closing:
            raise SupervisorError("process supervisor is shutting down")
        operation = asyncio.create_task(
            self._start_impl(
                slot, command, config, config_revision, preview_hash, claim_id
            ),
            name=f"operator-start-{slot}",
        )
        try:
            return await asyncio.shield(operation)
        except asyncio.CancelledError:
            # The cleanup must not depend on this already-cancelled caller: a
            # second cancel can interrupt any await below.  A retained
            # background task waits for admission/spawn and stops only the
            # exact run that this invocation newly created.
            self._cancelled_start_slots.add(slot)
            cleanup = asyncio.create_task(
                self._cleanup_after_cancelled_start(operation, slot, claim_id),
                name=f"operator-cancel-start-{slot}",
            )
            self._cancelled_start_tasks[slot] = cleanup
            self._cleanup_tasks.add(cleanup)
            cleanup.add_done_callback(self._cleanup_tasks.discard)
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                pass
            raise

    async def _cleanup_after_cancelled_start(
        self,
        operation: asyncio.Task[tuple[RunRecord, bool]],
        slot: str,
        claim_id: str,
    ) -> None:
        try:
            record, _created = await operation
        except (Exception, asyncio.CancelledError):
            self._cancelled_start_slots.discard(slot)
            self._cancelled_start_tasks.pop(slot, None)
            return
        lifecycle: asyncio.Task[RunRecord] | None = None
        try:
            async with self._locks[slot]:
                current = self._records.get(slot)
                if current is record:
                    record.start_claims.discard(claim_id)
                    if not record.start_claims and record.state in ACTIVE_STATES:
                        lifecycle = self._ensure_stop_lifecycle(record)
            if lifecycle is not None:
                await asyncio.shield(lifecycle)
        except Exception as exc:
            try:
                await self.log(
                    "operator", record.run_id,
                    f"cancelled start cleanup failed for {slot}/{record.run_id}: {exc}",
                )
            except Exception:
                pass
        finally:
            if lifecycle is None or record.state in FINAL_STATES:
                self._cancelled_start_slots.discard(slot)
            self._cancelled_start_tasks.pop(slot, None)

    async def _start_impl(
        self,
        slot: str,
        command: CommandSpec,
        config: OperatorConfig,
        config_revision: int,
        preview_hash: str,
        claim_id: str,
    ) -> tuple[RunRecord, bool]:
        lock = self._locks[slot]
        async with self._start_lock, lock:
            if self._closing:
                raise SupervisorError("process supervisor is shutting down")
            if slot in self._cancelled_start_slots:
                raise ProcessStopping(
                    f"{slot} belongs to a cancelled start and is being cleaned up"
                )
            current = self._records.get(slot)
            if current and current.state == "stopping":
                raise ProcessStopping(f"{slot} is stopping; wait for its run to finish")
            if current and current.state in IDEMPOTENT_STATES:
                if _same_command(current.command, command):
                    current.start_claims.add(claim_id)
                    return current, False
                raise RestartRequired(current.snapshot())
            for conflicting_slot in CONFLICTS.get(slot, ()):
                conflicting = self._records.get(conflicting_slot)
                if conflicting and conflicting.state in ACTIVE_STATES:
                    raise ResourceConflict(slot, conflicting.snapshot())
            record = RunRecord(
                slot=slot,
                run_id=uuid.uuid4().hex,
                kind=command.kind,
                state="starting",
                command=command,
                active_config=config,
                config_revision=config_revision,
                preview_hash=preview_hash,
                start_claims={claim_id},
            )
            self._records[slot] = record
            try:
                await self._emit_process(record)
                await self.log(slot, record.run_id, f"$ {command.display}")
                kwargs: dict[str, Any] = {
                    "cwd": command.cwd,
                    "stdout": asyncio.subprocess.PIPE,
                    "stderr": asyncio.subprocess.STDOUT,
                    "stdin": asyncio.subprocess.DEVNULL,
                }
                if os.name == "nt":
                    kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
                    if not command.visible:
                        startupinfo = subprocess.STARTUPINFO()
                        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                        startupinfo.wShowWindow = 0
                        kwargs["startupinfo"] = startupinfo
                else:
                    kwargs["start_new_session"] = True
                process = await asyncio.create_subprocess_exec(*command.argv, **kwargs)
                record.process = process
                record.pid = process.pid
                record.state = "running"
                await self.log(slot, record.run_id, f"{command.kind} started, pid={process.pid}")
                await self._emit_process(record)
                record.reader_task = asyncio.create_task(
                    self._read_output(record), name=f"operator-read-{slot}-{record.run_id}"
                )
                record.waiter_task = asyncio.create_task(
                    self._wait_for_exit(record), name=f"operator-wait-{slot}-{record.run_id}"
                )
                return record, True
            except Exception as exc:
                record.state = "failed"
                record.error = str(exc)
                record.ended_at = _utc_now()
                await self.log(slot, record.run_id, f"failed to start: {exc}")
                await self._emit_process(record)
                raise SupervisorError(str(exc)) from exc

    async def mark_ready(self, slot: str, run_id: str) -> bool:
        async with self._locks[slot]:
            record = self._records.get(slot)
            if record and record.run_id == run_id and record.state == "running":
                record.state = "ready"
                await self._emit_process(record)
                return True
            return bool(record and record.run_id == run_id and record.state == "ready")

    async def stop(self, slot: str, run_id: str) -> RunRecord:
        if slot not in self._locks:
            raise RunConflict(f"unknown process slot: {slot}")
        lock = self._locks[slot]
        async with lock:
            record = self._records.get(slot)
            if record is None or record.run_id != run_id:
                raise RunConflict(f"runId does not match the active {slot} run")
            if record.state in FINAL_STATES:
                record.start_claims.clear()
                self._cancelled_start_slots.discard(slot)
                return record
            lifecycle = self._ensure_stop_lifecycle(record)
        try:
            return await asyncio.shield(lifecycle)
        except asyncio.CancelledError:
            # Do not strand the run in ``stopping`` when an HTTP request or the
            # caller is cancelled.  The shared lifecycle remains authoritative.
            try:
                await asyncio.shield(lifecycle)
            except (Exception, asyncio.CancelledError):
                pass
            raise

    def _ensure_stop_lifecycle(self, record: RunRecord) -> asyncio.Task[RunRecord]:
        if record.stop_task is None or record.stop_task.done():
            record.state = "stopping"
            record.stop_task = asyncio.create_task(
                self._stop_lifecycle(record),
                name=f"operator-stop-{record.slot}-{record.run_id}",
            )
        return record.stop_task

    async def _stop_lifecycle(self, record: RunRecord) -> RunRecord:
        await self.log(record.slot, record.run_id, f"stopping {record.kind}...")
        await self._emit_process(record)
        process = record.process
        if process is not None and process.returncode is None:
            await self._terminate_tree(record)
        if record.waiter_task:
            try:
                await asyncio.wait_for(
                    asyncio.shield(record.waiter_task), timeout=self.stop_timeout + 5.0
                )
            except asyncio.TimeoutError as exc:
                raise SupervisorError(
                    f"timed out waiting for {record.slot}/{record.run_id} to reach a final state"
                ) from exc
        if record.state in ACTIVE_STATES:
            raise SupervisorError(
                f"{record.slot}/{record.run_id} is still {record.state} after stop"
            )
        self._cancelled_start_slots.discard(record.slot)
        record.start_claims.clear()
        return record

    async def stop_slot(self, slot: str) -> RunRecord | None:
        record = self._records.get(slot)
        if not record or record.state in FINAL_STATES:
            return record
        return await self.stop(slot, record.run_id)

    async def stop_all(self) -> dict[str, dict[str, Any]]:
        results = await asyncio.gather(
            *(self.stop_slot(slot) for slot in SLOTS), return_exceptions=True
        )
        failures = [result for result in results if isinstance(result, BaseException)]
        active = self.active_records()
        if failures or active:
            parts = [f"{type(error).__name__}: {error}" for error in failures]
            parts.extend(f"{slot}: still {record.state}" for slot, record in active.items())
            detail = "; ".join(parts)
            raise SupervisorError(f"one or more process slots failed to stop: {detail}")
        return self.snapshots()

    async def shutdown(self) -> None:
        await self.begin_shutdown()
        if self._cleanup_tasks:
            await asyncio.gather(*tuple(self._cleanup_tasks), return_exceptions=True)
        await self.stop_all()

    async def log(self, slot: str, run_id: str | None, line: str) -> LogEntry:
        line, truncated = self.logs.normalize(line)
        payload = {
            "slot": slot, "process": slot, "runId": run_id,
            "line": line, "message": line, "truncated": truncated,
        }
        seq = await self.events.publish("log", payload)
        return self.logs.append(seq, slot, run_id, line, truncated=truncated)

    async def _read_output(self, record: RunRecord) -> None:
        process = record.process
        if process is None or process.stdout is None:
            return
        while True:
            try:
                raw = await process.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError) as exc:
                raw = await process.stdout.read(8192)
                if raw:
                    await self.log(record.slot, record.run_id, raw.decode("utf-8", errors="replace") + " …[oversize line]")
                    continue
                await self.log(record.slot, record.run_id, f"stdout read error: {exc}")
                return
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            await self.log(record.slot, record.run_id, line)

    async def _wait_for_exit(self, record: RunRecord) -> None:
        process = record.process
        if process is None:
            return
        # On Windows' Proactor loop ``Process.wait()`` may wait for inherited
        # stdout handles held by grandchildren even after the direct child has
        # exited. ``returncode`` is updated by the process transport itself, so
        # polling it lets the slot reach a final state at the real parent exit.
        while process.returncode is None:
            await asyncio.sleep(0.02)
        code = int(process.returncode)
        async with self._locks[record.slot]:
            record.exit_code = code
            record.ended_at = _utc_now()
            if record.state == "stopping":
                record.state = "stopped"
            elif code == 0:
                record.state = "succeeded"
            else:
                record.state = "failed"
                record.error = f"process exited with code {code}"
            record.start_claims.clear()
            self._cancelled_start_slots.discard(record.slot)
            await self.log(record.slot, record.run_id, f"{record.kind} exited with code {code}")
            # Only the exact record is announced as the slot's current state.
            if self._records.get(record.slot) is record:
                await self._emit_process(record)
        if record.reader_task:
            try:
                await asyncio.wait_for(asyncio.shield(record.reader_task), timeout=0.25)
            except asyncio.TimeoutError:
                record.reader_task.cancel()
                try:
                    await record.reader_task
                except asyncio.CancelledError:
                    pass
                transport = getattr(process, "_transport", None)
                if transport is not None:
                    transport.close()
                    await asyncio.sleep(0)
                await self.log(
                    record.slot,
                    record.run_id,
                    "stdout remained open after parent exit; detached reader",
                )
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                await self.log(record.slot, record.run_id, f"stdout reader failed: {exc}")

    async def _terminate_tree(self, record: RunRecord) -> None:
        process = record.process
        if process is None or process.returncode is not None:
            return
        try:
            if os.name == "nt":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.terminate()
            except ProcessLookupError:
                return
        deadline = time.monotonic() + self.stop_timeout
        while process.returncode is None and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if process.returncode is not None:
            return
        await self.log(record.slot, record.run_id, f"{record.kind} did not exit; killing process tree")
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill.exe", "/PID", str(process.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(process.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            await self.log(record.slot, record.run_id, "process tree kill timed out")

    async def _emit_process(self, record: RunRecord) -> None:
        await self.events.publish("process", record.snapshot())
        if record.slot in ("spice_download", "spice_list", "ephemeris_convert"):
            await self.events.publish(
                "process", self._aggregate_snapshot(
                    "ephemeris", ("ephemeris_convert", "spice_download", "spice_list")
                )
            )
        elif record.slot in ("gmat_download", "gmat_gui", "gmat_console", "gmat_batch"):
            await self.events.publish(
                "process", self._aggregate_snapshot(
                    "gmat", ("gmat_batch", "gmat_console", "gmat_gui", "gmat_download")
                )
            )

    def _aggregate_snapshot(self, key: str, slots: tuple[str, ...]) -> dict[str, Any]:
        records = [self._records[slot] for slot in slots if slot in self._records]
        active = next((record for record in records if record.state in ACTIVE_STATES), None)
        selected = active or max(records, key=lambda record: record.started_at, default=None)
        if selected is None:
            return {
                "key": key, "slot": key, "runId": None, "kind": None, "state": "stopped",
                "pid": None, "startedAt": None, "endedAt": None, "exitCode": None,
                "error": None, "message": "", "configRevision": None,
                "activeConfigRevision": None, "previewHash": None,
                "activeCommand": None, "activeConfig": None,
            }
        snapshot = selected.snapshot()
        snapshot["key"] = key
        snapshot["slot"] = selected.slot
        return snapshot


def _same_command(left: CommandSpec, right: CommandSpec) -> bool:
    return left.argv == right.argv and left.cwd == right.cwd and left.visible == right.visible


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
