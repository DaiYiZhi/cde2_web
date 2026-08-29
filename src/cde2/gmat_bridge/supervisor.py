"""Async supervisor for one isolated, serial GMAT engine child."""

from __future__ import annotations

import asyncio
import copy
import math
import multiprocessing
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, Callable, Mapping

from cde2.gmat_bridge.engine import engine_main
from cde2.gmat_bridge.protocol import (
    canonical_request_hash,
    new_request_id,
    parse_finite_burn_request,
    parse_future_request,
)


class SupervisorError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 503,
        retryable: bool = True,
        details: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable
        self.details = dict(details or {})
        self.request_id = request_id


@dataclass(frozen=True)
class WorkerConfig:
    gmat_dir: str | Path
    gmat_release: str = "R2026a"
    source_revision: str = ""
    source_digest: str = "0" * 64
    worker_version: str = "1"
    queue_size: int = 8
    probe_timeout_s: float = 30.0
    future_timeout_s: float = 120.0
    finite_burn_timeout_s: float = 180.0
    crash_limit: int = 3
    crash_window_s: float = 60.0
    circuit_cooldown_s: float = 30.0
    idempotency_ttl_s: float = 600.0
    idempotency_cache_size: int = 128
    restart_backoff_s: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0)
    start_method: str = "spawn"

    def validated(self) -> "WorkerConfig":
        if not 1 <= int(self.queue_size) <= 8:
            raise ValueError("queue_size must be between 1 and 8")
        if not 1 <= int(self.crash_limit) <= 100:
            raise ValueError("crash_limit must be between 1 and 100")
        if not 1 <= int(self.idempotency_cache_size) <= 128:
            raise ValueError("idempotency_cache_size must be between 1 and 128")
        for name in (
            "probe_timeout_s", "future_timeout_s", "finite_burn_timeout_s", "crash_window_s",
            "circuit_cooldown_s", "idempotency_ttl_s",
        ):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be positive and finite")
        if not self.restart_backoff_s or any(
            not math.isfinite(float(value)) or float(value) <= 0.0
            for value in self.restart_backoff_s
        ):
            raise ValueError("restart_backoff_s must contain positive finite delays")
        if self.start_method != "spawn":
            raise ValueError("GMAT engine isolation requires multiprocessing spawn")
        return self


@dataclass(order=True)
class _Job:
    priority: int
    sequence: int
    operation: str = field(compare=False)
    request_id: str = field(compare=False)
    payload: dict[str, Any] = field(compare=False)
    payload_hash: str = field(compare=False)
    timeout_s: float = field(compare=False)
    deadline_mono: float = field(compare=False)
    response: asyncio.Future[dict[str, Any]] = field(compare=False)
    cache_success: bool = field(compare=False, default=True)


@dataclass
class _CacheEntry:
    payload_hash: str
    response: dict[str, Any]
    expires_at: float


class _EngineTimeout(TimeoutError):
    pass


class _EngineConnectionLost(ConnectionError):
    pass


class GmatWorkerSupervisor:
    """Own one spawned engine and serialize all native GMAT operations."""

    def __init__(
        self,
        config: WorkerConfig,
        *,
        engine_target: Callable[[Connection, Mapping[str, Any]], None] = engine_main,
    ) -> None:
        self.config = config.validated()
        self._engine_target = engine_target
        self._mp = multiprocessing.get_context(self.config.start_method)
        self._queue: asyncio.PriorityQueue[_Job] = asyncio.PriorityQueue(maxsize=self.config.queue_size)
        self._state_lock = asyncio.Lock()
        self._pump_task: asyncio.Task[None] | None = None
        self._closing = False
        self._sequence = 0

        self._process: multiprocessing.Process | None = None
        self._connection: Connection | None = None
        self._generation = 0
        self._ready = False
        self._state = "stopped"
        self._active_operation: str | None = None
        self._last_error: str | None = None

        self._crashes: deque[float] = deque()
        self._circuit_open_until_mono: float | None = None
        self._consecutive_failures = 0
        self._restart_not_before_mono = 0.0

        self._inflight: dict[str, tuple[str, asyncio.Future[dict[str, Any]]]] = {}
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()

    async def start(self, *, probe: bool = True) -> None:
        async with self._state_lock:
            if self._closing:
                raise SupervisorError("bridge_stopping", "GMAT worker supervisor is stopping", retryable=True)
            if self._state == "stopped":
                self._state = "unavailable"
        if probe:
            try:
                await self.probe()
            except SupervisorError as exc:
                self._ready = False
                self._last_error = exc.message[-2_000:]

    async def probe(self) -> dict[str, Any]:
        return await self._submit(
            "probe",
            {},
            request_id=new_request_id(),
            priority=-100,
            timeout_s=self.config.probe_timeout_s,
            cache_success=False,
        )

    async def submit_future(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        request = parse_future_request(dict(payload))
        return await self._submit(
            "future_prediction",
            dict(payload),
            request_id=request.request_id,
            priority=10,
            timeout_s=self.config.future_timeout_s,
            cache_success=True,
        )

    async def submit_finite_burn(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        request_id, _, _ = parse_finite_burn_request(dict(payload))
        return await self._submit(
            "finite_burn",
            dict(payload),
            request_id=request_id,
            priority=0,
            timeout_s=self.config.finite_burn_timeout_s,
            cache_success=True,
        )

    def status(self) -> dict[str, Any]:
        self._refresh_process_state()
        circuit_until: float | None = None
        if self._circuit_is_open():
            assert self._circuit_open_until_mono is not None
            circuit_until = time.time() + max(0.0, self._circuit_open_until_mono - time.monotonic())
        process = self._process
        return {
            "ready": bool(self._ready and process is not None and process.is_alive() and not circuit_until),
            "state": "circuit_open" if circuit_until else self._state,
            "generation": self._generation,
            "queue_depth": self._queue.qsize(),
            "active_operation": self._active_operation,
            "circuit_open_until": circuit_until,
            "engine_pid": process.pid if process is not None and process.is_alive() else None,
            "last_error": self._last_error,
        }

    async def shutdown(self) -> None:
        async with self._state_lock:
            if self._closing:
                return
            self._closing = True
            pump = self._pump_task
            self._pump_task = None
        if pump is not None:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        error = SupervisorError("bridge_stopping", "GMAT worker supervisor stopped", retryable=True)
        async with self._state_lock:
            for _, future in self._inflight.values():
                if not future.done():
                    future.set_exception(error)
            self._inflight.clear()
            self._cache.clear()
            while True:
                try:
                    job = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if not job.response.done():
                    job.response.set_exception(error)
                self._queue.task_done()
        # The queue task may have been cancelled while a pipe poll is still
        # unwinding in a worker thread, so shutdown closes the child forcibly
        # instead of sending a concurrent graceful pipe message.
        await asyncio.to_thread(self._terminate_child, True)
        self._ready = False
        self._state = "stopped"
        self._active_operation = None

    async def _submit(
        self,
        operation: str,
        payload: dict[str, Any],
        *,
        request_id: str,
        priority: int,
        timeout_s: float,
        cache_success: bool,
    ) -> dict[str, Any]:
        await self.start(probe=False)
        payload_hash = canonical_request_hash({"operation": operation, "payload": payload})
        loop = asyncio.get_running_loop()
        response: asyncio.Future[dict[str, Any]]
        async with self._state_lock:
            if self._closing:
                raise SupervisorError("bridge_stopping", "GMAT worker supervisor is stopping", request_id=request_id)
            if self._circuit_is_open():
                raise SupervisorError(
                    "circuit_open",
                    "GMAT engine circuit is open after repeated child failures",
                    status=503,
                    retryable=True,
                    details={"retryAfterSeconds": self._circuit_retry_after()},
                    request_id=request_id,
                )
            self._prune_cache()
            cached = self._cache.get(request_id)
            if cached is not None:
                if cached.payload_hash != payload_hash:
                    raise self._idempotency_conflict(request_id)
                self._cache.move_to_end(request_id)
                return copy.deepcopy(cached.response)
            existing = self._inflight.get(request_id)
            if existing is not None:
                existing_hash, response = existing
                if existing_hash != payload_hash:
                    raise self._idempotency_conflict(request_id)
            else:
                if self._queue.full():
                    raise SupervisorError(
                        "queue_full",
                        "GMAT worker queue is full",
                        status=429,
                        retryable=True,
                        details={"maximum": self.config.queue_size},
                        request_id=request_id,
                    )
                response = loop.create_future()
                self._inflight[request_id] = (payload_hash, response)
                self._sequence += 1
                self._queue.put_nowait(
                    _Job(
                        priority=priority,
                        sequence=self._sequence,
                        operation=operation,
                        request_id=request_id,
                        payload=payload,
                        payload_hash=payload_hash,
                        timeout_s=float(timeout_s),
                        deadline_mono=time.monotonic() + float(timeout_s),
                        response=response,
                        cache_success=cache_success,
                    )
                )
                self._start_pump_locked()
        try:
            return copy.deepcopy(
                await asyncio.wait_for(asyncio.shield(response), timeout=float(timeout_s) + 1.0)
            )
        except asyncio.TimeoutError as exc:
            # The response Future can be shared by multiple idempotent callers.
            # A single waiter timing out must not cancel the underlying job,
            # remove its request-id/hash guard, or strand the other waiters.
            # The queue job owns final settlement and inflight cleanup.
            raise SupervisorError(
                "engine_timeout",
                f"GMAT {operation} exceeded its end-to-end deadline",
                status=504,
                retryable=True,
                request_id=request_id,
            ) from exc

    async def _run_queue(self) -> None:
        while True:
            try:
                job = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            if job.response.cancelled():
                self._queue.task_done()
                continue
            self._active_operation = job.operation
            self._state = "busy"
            try:
                result = await self._execute(job)
            except asyncio.CancelledError:
                if not job.response.done():
                    job.response.set_exception(
                        SupervisorError("bridge_stopping", "GMAT worker supervisor stopped", request_id=job.request_id)
                    )
                raise
            except SupervisorError as exc:
                await self._finish_error(job, exc)
            except Exception:
                # Keep internal details out of the HTTP response.
                await self._finish_error(
                    job,
                    SupervisorError(
                        "supervisor_error",
                        "GMAT worker supervisor failed unexpectedly",
                        status=500,
                        retryable=False,
                        request_id=job.request_id,
                    ),
                )
            else:
                await self._finish_success(job, result)
            finally:
                self._active_operation = None
                if self._circuit_is_open():
                    self._state = "circuit_open"
                elif self._ready:
                    self._state = "ready"
                elif not self._closing:
                    self._state = "unavailable"
                self._queue.task_done()

    async def _execute(self, job: _Job) -> dict[str, Any]:
        if self._circuit_is_open():
            raise SupervisorError(
                "circuit_open",
                "GMAT engine circuit is open after repeated child failures",
                status=503,
                retryable=True,
                details={"retryAfterSeconds": self._circuit_retry_after()},
                request_id=job.request_id,
            )
        remaining_s = job.deadline_mono - time.monotonic()
        if remaining_s <= 0.0:
            raise SupervisorError(
                "engine_timeout",
                f"GMAT {job.operation} exceeded its end-to-end deadline",
                status=504,
                retryable=True,
                request_id=job.request_id,
            )
        await self._ensure_child(job.request_id, deadline_mono=job.deadline_mono)
        connection = self._connection
        process = self._process
        if connection is None or process is None:
            raise SupervisorError("engine_unavailable", "GMAT engine is unavailable", request_id=job.request_id)
        message_id = str(uuid.uuid4())
        message = {
            "id": message_id,
            "operation": job.operation,
            "payload": job.payload,
        }
        try:
            remaining_s = job.deadline_mono - time.monotonic()
            if remaining_s <= 0.0:
                raise _EngineTimeout("engine request deadline elapsed")
            response = await asyncio.to_thread(
                self._exchange,
                connection,
                process,
                message,
                remaining_s,
            )
        except _EngineTimeout as exc:
            await self._handle_engine_fault(f"{job.operation} timed out", count_crash=True)
            raise SupervisorError(
                "engine_timeout",
                f"GMAT {job.operation} timed out after {job.timeout_s:g}s",
                status=504,
                retryable=True,
                request_id=job.request_id,
            ) from exc
        except (_EngineConnectionLost, EOFError, BrokenPipeError, OSError) as exc:
            await self._handle_engine_fault(f"{job.operation} child exited", count_crash=True)
            raise SupervisorError(
                "engine_crashed",
                "GMAT engine child exited before returning a result",
                status=502,
                retryable=True,
                request_id=job.request_id,
            ) from exc
        if not isinstance(response, dict) or response.get("id") != message_id:
            await self._handle_engine_fault("engine protocol mismatch", count_crash=True)
            raise SupervisorError(
                "engine_protocol_error",
                "GMAT engine returned a mismatched response",
                status=502,
                retryable=True,
                request_id=job.request_id,
            )
        if response.get("ok") is not True:
            error = response.get("error") if isinstance(response.get("error"), dict) else {}
            code = str(error.get("code") or "engine_error")
            message_text = str(error.get("message") or "GMAT engine request failed")[-2_000:]
            status = int(error.get("status") or 502)
            retryable = bool(error.get("retryable"))
            self._last_error = message_text
            if job.operation == "probe" or code == "gmat_initialization_failed":
                self._ready = False
                await self._handle_engine_fault(message_text, count_crash=False)
            raise SupervisorError(
                code,
                message_text,
                status=status if 400 <= status <= 599 else 502,
                retryable=retryable,
                request_id=job.request_id,
            )
        result = response.get("result")
        if not isinstance(result, dict):
            await self._handle_engine_fault("engine returned no result", count_crash=True)
            raise SupervisorError(
                "engine_protocol_error",
                "GMAT engine returned no result",
                status=502,
                retryable=True,
                request_id=job.request_id,
            )
        self._ready = True
        self._state = "ready"
        self._last_error = None
        self._consecutive_failures = 0
        self._restart_not_before_mono = 0.0
        return result

    async def _ensure_child(self, request_id: str, *, deadline_mono: float) -> None:
        process = self._process
        if process is not None and process.is_alive() and self._connection is not None:
            return
        if process is not None:
            self._record_crash("GMAT engine child exited")
            await asyncio.to_thread(self._terminate_child, False)
        if self._circuit_is_open():
            raise SupervisorError(
                "circuit_open",
                "GMAT engine circuit is open after repeated child failures",
                status=503,
                retryable=True,
                details={"retryAfterSeconds": self._circuit_retry_after()},
                request_id=request_id,
            )
        delay_s = max(0.0, self._restart_not_before_mono - time.monotonic())
        if delay_s > 0.0:
            if time.monotonic() + delay_s >= deadline_mono:
                raise SupervisorError(
                    "engine_timeout",
                    "GMAT engine restart backoff exceeded the request deadline",
                    status=504,
                    retryable=True,
                    request_id=request_id,
                )
            self._state = "restarting"
            await asyncio.sleep(delay_s)
            if self._circuit_is_open():
                raise SupervisorError(
                    "circuit_open",
                    "GMAT engine circuit is open after repeated child failures",
                    status=503,
                    retryable=True,
                    details={"retryAfterSeconds": self._circuit_retry_after()},
                    request_id=request_id,
                )
        try:
            await asyncio.to_thread(self._spawn_child)
        except Exception as exc:
            self._record_crash("GMAT engine child could not start")
            raise SupervisorError(
                "engine_start_failed",
                "GMAT engine child could not start",
                status=503,
                retryable=True,
                request_id=request_id,
            ) from exc

    def _spawn_child(self) -> None:
        parent_connection, child_connection = self._mp.Pipe(duplex=True)
        process = self._mp.Process(
            target=self._engine_target,
            args=(
                child_connection,
                {
                    "gmat_dir": str(self.config.gmat_dir),
                    "gmat_release": self.config.gmat_release,
                    "source_revision": self.config.source_revision,
                    "source_digest": self.config.source_digest,
                    "worker_version": self.config.worker_version,
                },
            ),
            name="cde2-gmat-engine",
            daemon=True,
        )
        try:
            process.start()
        except Exception:
            parent_connection.close()
            child_connection.close()
            raise
        child_connection.close()
        self._process = process
        self._connection = parent_connection
        self._generation += 1
        self._ready = False
        self._state = "starting"

    @staticmethod
    def _exchange(
        connection: Connection,
        process: multiprocessing.Process,
        message: dict[str, Any],
        timeout_s: float,
    ) -> dict[str, Any]:
        if not process.is_alive():
            raise _EngineConnectionLost("engine is not alive")
        try:
            connection.send(message)
        except (EOFError, BrokenPipeError, OSError) as exc:
            raise _EngineConnectionLost("engine pipe send failed") from exc
        if not connection.poll(max(0.001, float(timeout_s))):
            if not process.is_alive():
                raise _EngineConnectionLost("engine exited while request was running")
            raise _EngineTimeout("engine request timed out")
        try:
            response = connection.recv()
        except (EOFError, BrokenPipeError, OSError) as exc:
            raise _EngineConnectionLost("engine pipe receive failed") from exc
        if not isinstance(response, dict):
            raise _EngineConnectionLost("engine response was not an object")
        return response

    async def _handle_engine_fault(self, message: str, *, count_crash: bool) -> None:
        self._ready = False
        self._last_error = message[-2_000:]
        if count_crash:
            self._record_crash(message)
        await asyncio.to_thread(self._terminate_child, True)

    def _terminate_child(self, force: bool) -> None:
        connection, process = self._connection, self._process
        self._connection = None
        self._process = None
        if connection is not None:
            if not force and process is not None and process.is_alive():
                try:
                    connection.send({"id": str(uuid.uuid4()), "operation": "shutdown", "payload": {}})
                    connection.poll(0.25)
                except (EOFError, BrokenPipeError, OSError):
                    pass
            try:
                connection.close()
            except OSError:
                pass
        if process is None:
            return
        process.join(timeout=0.5)
        if process.is_alive():
            process.terminate()
            process.join(timeout=2.0)
        if process.is_alive() and hasattr(process, "kill"):
            process.kill()
            process.join(timeout=1.0)
        try:
            process.close()
        except (OSError, ValueError):
            pass

    async def _finish_success(self, job: _Job, result: dict[str, Any]) -> None:
        async with self._state_lock:
            self._inflight.pop(job.request_id, None)
            if job.cache_success:
                self._cache[job.request_id] = _CacheEntry(
                    payload_hash=job.payload_hash,
                    response=copy.deepcopy(result),
                    expires_at=time.monotonic() + self.config.idempotency_ttl_s,
                )
                self._cache.move_to_end(job.request_id)
                while len(self._cache) > self.config.idempotency_cache_size:
                    self._cache.popitem(last=False)
            if not job.response.done():
                job.response.set_result(copy.deepcopy(result))

    async def _finish_error(self, job: _Job, error: SupervisorError) -> None:
        async with self._state_lock:
            self._inflight.pop(job.request_id, None)
            if not job.response.done():
                job.response.set_exception(error)

    def _record_crash(self, message: str) -> None:
        now = time.monotonic()
        self._crashes.append(now)
        cutoff = now - self.config.crash_window_s
        while self._crashes and self._crashes[0] < cutoff:
            self._crashes.popleft()
        self._last_error = message[-2_000:]
        self._ready = False
        self._consecutive_failures += 1
        delays = self.config.restart_backoff_s
        delay_s = float(delays[min(self._consecutive_failures - 1, len(delays) - 1)])
        self._restart_not_before_mono = max(self._restart_not_before_mono, now + delay_s)
        if len(self._crashes) >= self.config.crash_limit:
            self._circuit_open_until_mono = now + self.config.circuit_cooldown_s
            self._state = "circuit_open"

    def _circuit_is_open(self) -> bool:
        until = self._circuit_open_until_mono
        if until is None:
            return False
        if time.monotonic() < until:
            return True
        self._circuit_open_until_mono = None
        self._state = "unavailable"
        return False

    def _circuit_retry_after(self) -> float:
        if self._circuit_open_until_mono is None:
            return 0.0
        return max(0.0, self._circuit_open_until_mono - time.monotonic())

    def _refresh_process_state(self) -> None:
        process = self._process
        if process is not None and not process.is_alive() and self._ready:
            self._ready = False
            self._state = "unavailable"
            self._last_error = "GMAT engine child exited"

    def _prune_cache(self) -> None:
        now = time.monotonic()
        expired = [request_id for request_id, entry in self._cache.items() if entry.expires_at <= now]
        for request_id in expired:
            self._cache.pop(request_id, None)

    @staticmethod
    def _idempotency_conflict(request_id: str) -> SupervisorError:
        return SupervisorError(
            "request_id_reused",
            "request_id was already used with a different payload",
            status=409,
            retryable=False,
            request_id=request_id,
        )

    def _pump_finished(self, task: asyncio.Task[None]) -> None:
        """Settle all callers if the queue task ever exits unexpectedly."""

        if task.cancelled():
            return
        error = task.exception()
        if error is None or self._closing:
            return
        self._ready = False
        self._state = "unavailable"
        self._last_error = f"queue task stopped: {type(error).__name__}"
        failure = SupervisorError(
            "supervisor_error",
            "GMAT worker queue stopped unexpectedly",
            status=502,
            retryable=True,
        )
        for _, response in self._inflight.values():
            if not response.done():
                response.set_exception(failure)
        self._inflight.clear()
        while True:
            try:
                job = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if not job.response.done():
                job.response.set_exception(failure)
            self._queue.task_done()

    def _start_pump_locked(self) -> None:
        """Start a drain task after at least one job has been enqueued."""

        if self._pump_task is not None and not self._pump_task.done():
            return
        self._state = "starting"
        self._pump_task = asyncio.create_task(self._run_queue(), name="gmat-worker-queue")
        self._pump_task.add_done_callback(self._pump_finished)
