#!/usr/bin/env python3
"""Pure-Python quick tests for queueing, idempotency, timeout, and circuit behavior."""

from __future__ import annotations

import asyncio
import math
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cde2.gmat_bridge.future import GmatInitialState, default_coordinate_system, normalize_gmat_body_name
from cde2.gmat_bridge.maneuver import GmatFiniteBurnRequest, GmatFiniteBurnResult, GmatFiniteBurnSample

from cde2.gmat_bridge.engine import _execute
from cde2.gmat_bridge.protocol import (
    FuturePredictionRequest,
    finite_burn_request_to_wire,
    finite_burn_result_to_wire,
    future_request_to_wire,
    future_result_from_legacy,
    future_result_to_wire,
    parse_finite_burn_request,
    parse_finite_burn_result,
    parse_future_request,
)
from cde2.gmat_bridge.supervisor import GmatWorkerSupervisor, SupervisorError, WorkerConfig


TEST_SUBMIT_TIMEOUT_S = 3.0


async def submit_with_timeout(awaitable):
    return await asyncio.wait_for(awaitable, timeout=TEST_SUBMIT_TIMEOUT_S)


def fake_engine(connection, config) -> None:
    """Small child implementation that never imports GMAT."""

    release = str(config.get("gmat_release"))
    calls_path = Path(str(config.get("gmat_dir"))).with_suffix(".calls")
    while True:
        try:
            message = connection.recv()
        except EOFError:
            return
        operation = message.get("operation")
        if operation == "shutdown":
            connection.send({"id": message.get("id"), "ok": True, "result": {"stopped": True}})
            return
        with calls_path.open("a", encoding="ascii") as handle:
            handle.write(f"{operation}\n")
        if operation == "probe":
            connection.send({"id": message.get("id"), "ok": True, "result": {"ready": True}})
            continue
        if release == "CRASH":
            os._exit(23)
        if release == "HANG":
            time.sleep(5.0)
        if operation == "future_prediction":
            request = parse_future_request(message["payload"])
            if request.states[0].body_id == "slow":
                time.sleep(0.15)
            points = {
                state.source_index: [(state.x_km + index, state.y_km, state.z_km) for index in range(request.samples)]
                for state in request.states
            }
            result = future_result_to_wire(future_result_from_legacy(request, points))
            connection.send({"id": message.get("id"), "ok": True, "result": result})
            continue
        if operation == "finite_burn":
            request_id, state_token, burn = parse_finite_burn_request(message["payload"])
            result = finite_burn_result_to_wire(
                burn_result(burn),
                request_id=request_id,
                state_token=state_token,
            )
            connection.send({"id": message.get("id"), "ok": True, "result": result})
            continue
        connection.send(
            {
                "id": message.get("id"),
                "ok": False,
                "error": {"code": "unsupported", "message": "unsupported", "retryable": False, "status": 422},
            }
        )


def request(body_id: str = "probe", *, request_id: str | None = None, horizon: float = 10.0) -> dict:
    kwargs = {}
    if request_id is not None:
        kwargs["request_id"] = request_id
    return future_request_to_wire(
        FuturePredictionRequest(
            states=(GmatInitialState(1, body_id, 7000.0, 0.0, 0.0, 0.0, 7.5, 0.0),),
            horizon_s=horizon,
            samples=3,
            epoch_utcgregorian="21 May 2026 00:00:00.000",
            **kwargs,
        )
    )


def burn_request(*, state_token: str = "state-v7") -> dict:
    return finite_burn_request_to_wire(
        GmatFiniteBurnRequest(
            body_id="probe",
            fuel_mass_kg=10.0,
            thrust_n=70.0,
            isp_s=1500.0,
            duration_s=10.0,
            samples=3,
        ),
        state_token=state_token,
    )


def burn_result(request: GmatFiniteBurnRequest) -> GmatFiniteBurnResult:
    samples = [
        GmatFiniteBurnSample(
            t_s=request.duration_s * index / (request.samples - 1),
            x_km=request.x_km + index,
            y_km=request.y_km,
            z_km=request.z_km,
            vx_km_s=request.vx_km_s,
            vy_km_s=request.vy_km_s,
            vz_km_s=request.vz_km_s,
            mass_kg=request.dry_mass_kg + request.fuel_mass_kg - 0.001 * index,
        )
        for index in range(request.samples)
    ]
    central_body = normalize_gmat_body_name(request.central_body)
    return GmatFiniteBurnResult(
        body_id=request.body_id,
        central_body=central_body,
        coordinate_system=request.coordinate_system.strip() or default_coordinate_system(central_body),
        axes=request.axes,
        duration_s=request.duration_s,
        thrust_n=request.thrust_n,
        isp_s=request.isp_s,
        fuel_used_kg=0.001 * (request.samples - 1),
        samples=samples,
    )


class RecordingBackend:
    def __init__(self) -> None:
        self.state_token: str | None = None

    def plan_finite_burn(
        self,
        request: GmatFiniteBurnRequest,
        *,
        state_token: str = "",
    ) -> GmatFiniteBurnResult:
        self.state_token = state_token
        return burn_result(request)


class EngineFiniteBurnTests(unittest.TestCase):
    def test_engine_passes_and_echoes_state_token(self) -> None:
        payload = burn_request(state_token="engine-state-v8")
        backend = RecordingBackend()
        response = _execute(backend, "finite_burn", payload)
        self.assertEqual(backend.state_token, "engine-state-v8")
        self.assertEqual(response["state_token"], "engine-state-v8")
        parse_finite_burn_result(
            response,
            expected_request_id=payload["request_id"],
            expected_state_token="engine-state-v8",
        )

    def test_worker_limits_and_spawn_isolation_are_locked(self) -> None:
        self.assertEqual(WorkerConfig(gmat_dir=".").restart_backoff_s, (0.5, 1.0, 2.0, 4.0, 8.0))
        with self.assertRaises(ValueError):
            WorkerConfig(gmat_dir=".", queue_size=9).validated()
        with self.assertRaises(ValueError):
            WorkerConfig(gmat_dir=".", idempotency_cache_size=129).validated()
        with self.assertRaises(ValueError):
            WorkerConfig(gmat_dir=".", start_method="fork").validated()
        finite_fields = (
            "probe_timeout_s",
            "future_timeout_s",
            "finite_burn_timeout_s",
            "crash_window_s",
            "circuit_cooldown_s",
            "idempotency_ttl_s",
        )
        for field in finite_fields:
            for invalid in (math.nan, math.inf, -math.inf):
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaises(ValueError):
                        WorkerConfig(gmat_dir=".", **{field: invalid}).validated()
        for invalid in (math.nan, math.inf, -math.inf):
            with self.subTest(field="restart_backoff_s", invalid=invalid):
                with self.assertRaises(ValueError):
                    WorkerConfig(
                        gmat_dir=".",
                        restart_backoff_s=(0.5, invalid),
                    ).validated()


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)

    def config(self, release: str = "TEST", **changes) -> WorkerConfig:
        values = {
            "gmat_dir": Path(self.temporary.name) / "fake-gmat",
            "gmat_release": release,
            "start_method": "spawn",
            "probe_timeout_s": 0.5,
            "future_timeout_s": 0.5,
            "finite_burn_timeout_s": 0.5,
            "crash_limit": 2,
            "crash_window_s": 5.0,
            "circuit_cooldown_s": 0.2,
            "restart_backoff_s": (0.01, 0.02, 0.04, 0.08, 0.16),
        }
        values.update(changes)
        return WorkerConfig(**values)

    async def test_success_is_cached_and_conflicting_id_is_rejected(self) -> None:
        supervisor = GmatWorkerSupervisor(self.config(), engine_target=fake_engine)
        try:
            await supervisor.start(probe=True)
            payload = request()
            first = await submit_with_timeout(supervisor.submit_future(payload))
            second = await submit_with_timeout(supervisor.submit_future(payload))
            self.assertEqual(first, second)
            calls = (Path(self.temporary.name) / "fake-gmat.calls").read_text(encoding="ascii").splitlines()
            self.assertEqual(calls.count("future_prediction"), 1)

            changed = request(request_id=payload["request_id"], horizon=11.0)
            with self.assertRaises(SupervisorError) as captured:
                await submit_with_timeout(supervisor.submit_future(changed))
            self.assertEqual(captured.exception.code, "request_id_reused")
            self.assertEqual(captured.exception.status, 409)
        finally:
            await supervisor.shutdown()

    async def test_cancelled_idempotent_waiter_does_not_cancel_shared_job(self) -> None:
        supervisor = GmatWorkerSupervisor(self.config(), engine_target=fake_engine)
        first = None
        try:
            await supervisor.start(probe=False)
            payload = request(body_id="slow")
            first = asyncio.create_task(supervisor.submit_future(payload))
            for _ in range(100):
                if supervisor.status()["active_operation"] == "future_prediction":
                    break
                await asyncio.sleep(0.005)
            else:
                self.fail("shared future did not become active")

            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(first, timeout=0.01)
            self.assertTrue(first.cancelled())

            # A later identical waiter must join the still-live response
            # Future. It must not receive CancelledError or start another job.
            second = await submit_with_timeout(supervisor.submit_future(payload))
            cached = await submit_with_timeout(supervisor.submit_future(payload))
            self.assertEqual(second, cached)
            calls = (Path(self.temporary.name) / "fake-gmat.calls").read_text(encoding="ascii").splitlines()
            self.assertEqual(calls.count("future_prediction"), 1)
        finally:
            await supervisor.shutdown()
            if first is not None:
                await asyncio.gather(first, return_exceptions=True)

    async def test_finite_burn_preserves_state_token_through_spawned_child(self) -> None:
        supervisor = GmatWorkerSupervisor(self.config(), engine_target=fake_engine)
        try:
            await supervisor.start(probe=True)
            payload = burn_request(state_token="supervisor-state-v9")
            response = await submit_with_timeout(supervisor.submit_finite_burn(payload))
            self.assertEqual(response["state_token"], "supervisor-state-v9")
            parse_finite_burn_result(
                response,
                expected_request_id=payload["request_id"],
                expected_state_token="supervisor-state-v9",
            )
        finally:
            await supervisor.shutdown()

    async def test_timeout_kills_child_and_reports_retryable_error(self) -> None:
        supervisor = GmatWorkerSupervisor(
            self.config("HANG", future_timeout_s=0.05, crash_limit=3),
            engine_target=fake_engine,
        )
        try:
            await supervisor.start(probe=False)
            with self.assertRaises(SupervisorError) as captured:
                await submit_with_timeout(supervisor.submit_future(request()))
            self.assertEqual(captured.exception.code, "engine_timeout")
            self.assertEqual(captured.exception.status, 504)
            self.assertTrue(captured.exception.retryable)
            self.assertFalse(supervisor.status()["ready"])
            await asyncio.sleep(0)
            self.assertIsNotNone(supervisor._pump_task)
            self.assertTrue(supervisor._pump_task.done())
            self.assertIsNone(supervisor._pump_task.exception())
        finally:
            await supervisor.shutdown()

    async def test_repeated_child_crashes_open_the_circuit(self) -> None:
        supervisor = GmatWorkerSupervisor(
            self.config("CRASH", future_timeout_s=2.0),
            engine_target=fake_engine,
        )
        try:
            await supervisor.start(probe=False)
            for index in range(2):
                with self.assertRaises(SupervisorError) as captured:
                    await submit_with_timeout(supervisor.submit_future(request(body_id=f"probe_{index}")))
                self.assertEqual(captured.exception.code, "engine_crashed")
                self.assertEqual(captured.exception.status, 502)
                await asyncio.sleep(0)
                self.assertIsNotNone(supervisor._pump_task)
                self.assertTrue(supervisor._pump_task.done())
                self.assertIsNone(supervisor._pump_task.exception())
            status = supervisor.status()
            self.assertEqual(status["state"], "circuit_open")
            self.assertIsNotNone(status["circuit_open_until"])
            with self.assertRaises(SupervisorError) as captured:
                await submit_with_timeout(supervisor.submit_future(request(body_id="blocked")))
            self.assertEqual(captured.exception.code, "circuit_open")
        finally:
            await supervisor.shutdown()

    async def test_restart_backoff_delays_the_next_child(self) -> None:
        supervisor = GmatWorkerSupervisor(
            self.config(
                "CRASH",
                crash_limit=3,
                future_timeout_s=2.0,
                restart_backoff_s=(0.05, 0.1, 0.2, 0.4, 0.8),
            ),
            engine_target=fake_engine,
        )
        try:
            await supervisor.start(probe=False)
            with self.assertRaises(SupervisorError):
                await submit_with_timeout(supervisor.submit_future(request(body_id="first")))
            started = time.monotonic()
            with self.assertRaises(SupervisorError) as captured:
                await submit_with_timeout(supervisor.submit_future(request(body_id="second")))
            self.assertEqual(captured.exception.code, "engine_crashed")
            self.assertGreaterEqual(time.monotonic() - started, 0.04)
        finally:
            await supervisor.shutdown()

    async def test_finite_burn_has_priority_over_queued_future(self) -> None:
        supervisor = GmatWorkerSupervisor(self.config(), engine_target=fake_engine)
        try:
            await supervisor.start(probe=False)
            slow = asyncio.create_task(supervisor.submit_future(request(body_id="slow")))
            for _ in range(100):
                if supervisor.status()["active_operation"] == "future_prediction":
                    break
                await asyncio.sleep(0.005)
            else:
                self.fail("slow future did not become active")

            queued_future = asyncio.create_task(supervisor.submit_future(request(body_id="queued")))
            queued_burn = asyncio.create_task(supervisor.submit_finite_burn(burn_request()))
            await asyncio.gather(slow, queued_future, queued_burn)
            calls = (Path(self.temporary.name) / "fake-gmat.calls").read_text(encoding="ascii").splitlines()
            self.assertEqual(calls, ["future_prediction", "finite_burn", "future_prediction"])
        finally:
            await supervisor.shutdown()

    async def test_pending_queue_is_bounded(self) -> None:
        supervisor = GmatWorkerSupervisor(
            self.config("HANG", queue_size=1, future_timeout_s=0.2, crash_limit=3),
            engine_target=fake_engine,
        )
        first = second = None
        try:
            await supervisor.start(probe=False)
            first = asyncio.create_task(supervisor.submit_future(request(body_id="active")))
            for _ in range(100):
                if supervisor.status()["active_operation"] == "future_prediction":
                    break
                await asyncio.sleep(0.005)
            else:
                self.fail("first request did not become active")
            second = asyncio.create_task(supervisor.submit_future(request(body_id="pending")))
            for _ in range(100):
                if supervisor.status()["queue_depth"] == 1:
                    break
                await asyncio.sleep(0.005)
            else:
                self.fail("second request did not enter the pending queue")
            with self.assertRaises(SupervisorError) as captured:
                await submit_with_timeout(supervisor.submit_future(request(body_id="overflow")))
            self.assertEqual(captured.exception.code, "queue_full")
            self.assertEqual(captured.exception.status, 429)
        finally:
            await supervisor.shutdown()
            for task in (first, second):
                if task is not None:
                    await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
