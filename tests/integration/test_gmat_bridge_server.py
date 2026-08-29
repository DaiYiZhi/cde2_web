#!/usr/bin/env python3
"""Quick aiohttp route/auth tests with a fake non-GMAT supervisor."""

from __future__ import annotations

import copy
import unittest

from aiohttp.test_utils import TestClient, TestServer

from cde2.gmat_bridge.future import GmatInitialState, default_coordinate_system, normalize_gmat_body_name
from cde2.gmat_bridge.maneuver import GmatFiniteBurnRequest, GmatFiniteBurnResult, GmatFiniteBurnSample

from cde2.gmat_bridge.protocol import (
    AUTH_HEADER,
    FuturePredictionRequest,
    ProtocolError,
    finite_burn_request_to_wire,
    finite_burn_result_to_wire,
    future_request_to_wire,
    future_result_from_legacy,
    future_result_to_wire,
    parse_finite_burn_request,
    parse_future_request,
)
from cde2.gmat_bridge.server import MAX_BODY_BYTES, ServerConfig, _json_response, create_app
from cde2.gmat_bridge.supervisor import WorkerConfig


TOKEN = "fedcba9876543210" * 4


class FakeSupervisor:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.future_override = None
        self.future_exception: Exception | None = None

    async def start(self, *, probe: bool = True) -> None:
        self.started = True

    async def probe(self):
        return {"ready": True}

    async def shutdown(self) -> None:
        self.stopped = True

    def status(self):
        return {
            "ready": True,
            "state": "ready",
            "generation": 2,
            "queue_depth": 0,
            "active_operation": None,
            "circuit_open_until": None,
            "engine_pid": 1234,
            "last_error": None,
        }

    async def submit_future(self, payload):
        if self.future_exception is not None:
            raise self.future_exception
        if self.future_override is not None:
            return copy.deepcopy(self.future_override)
        request = parse_future_request(payload)
        points = {
            state.source_index: [(state.x_km + index, state.y_km, state.z_km) for index in range(request.samples)]
            for state in request.states
        }
        return future_result_to_wire(future_result_from_legacy(request, points))

    async def submit_finite_burn(self, payload):
        request_id, state_token, request = parse_finite_burn_request(payload)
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
        result = GmatFiniteBurnResult(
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
        return finite_burn_result_to_wire(
            result,
            request_id=request_id,
            state_token=state_token,
        )


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.supervisor = FakeSupervisor()
        worker = WorkerConfig(gmat_dir="unused", source_revision="abc123")
        app = create_app(
            ServerConfig(token=TOKEN, worker=worker, startup_probe=False),
            supervisor=self.supervisor,  # type: ignore[arg-type]
        )
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.headers = {AUTH_HEADER: TOKEN}

    async def asyncTearDown(self) -> None:
        await self.client.close()

    async def test_auth_health_and_version(self) -> None:
        response = await self.client.get("/api/gmat/v1/health")
        self.assertEqual(response.status, 401)
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)
        unauthorized = await response.json()
        self.assertEqual(unauthorized["error"]["code"], "unauthorized")

        response = await self.client.get("/api/gmat/v1/health", headers=self.headers)
        self.assertEqual(response.status, 200)
        health = await response.json()
        self.assertTrue(health["ready"])
        self.assertEqual(health["generation"], 2)

        response = await self.client.get("/api/gmat/v1/version", headers=self.headers)
        version = await response.json()
        self.assertEqual(response.status, 200)
        self.assertEqual(version["source_commit"], "abc123")
        self.assertNotIn("source_revision", version)
        self.assertNotIn(TOKEN, await response.text())
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    async def test_future_route_validates_and_returns_typed_result(self) -> None:
        request = FuturePredictionRequest(
            states=(GmatInitialState(1, "probe", 7000.0, 0.0, 0.0, 0.0, 7.5, 0.0),),
            horizon_s=10.0,
            samples=3,
            epoch_utcgregorian="21 May 2026 00:00:00.000",
        )
        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers=self.headers,
            json=future_request_to_wire(request),
        )
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["request_id"], request.request_id)
        self.assertNotIn("bodies", payload["result"])
        self.assertEqual(payload["result"]["sample_times_s"], [0.0, 5.0, 10.0])
        self.assertEqual(len(payload["result"]["results"][0]["points_km"]), 3)
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

        invalid = future_request_to_wire(request)
        invalid["unknown"] = True
        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers=self.headers,
            json=invalid,
        )
        self.assertEqual(response.status, 422)
        payload = await response.json()
        self.assertEqual(payload["error"]["code"], "unknown_field")

    async def test_request_error_status_matrix_and_four_mib_limit(self) -> None:
        request = FuturePredictionRequest(
            states=(GmatInitialState(1, "probe", 7000.0, 0.0, 0.0, 0.0, 7.5, 0.0),),
            horizon_s=10.0,
            samples=3,
            epoch_utcgregorian="21 May 2026 00:00:00.000",
        )
        valid = future_request_to_wire(request)

        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers={**self.headers, "Content-Type": "text/plain"},
            data="{}",
        )
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["error"]["code"], "invalid_content_type")

        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers={**self.headers, "Content-Type": "application/json"},
            data="{not-json",
        )
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["error"]["code"], "invalid_json")

        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers=self.headers,
            json=[],
        )
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["error"]["code"], "invalid_type")

        incompatible = copy.deepcopy(valid)
        incompatible["schema"] = "cde2.gmat.future-prediction.request.v2"
        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers=self.headers,
            json=incompatible,
        )
        self.assertEqual(response.status, 409)

        invalid_field = copy.deepcopy(valid)
        invalid_field["horizon_s"] = 31_536_001.0
        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers=self.headers,
            json=invalid_field,
        )
        self.assertEqual(response.status, 422)

        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers={**self.headers, "Content-Type": "application/json"},
            data=b" " * (MAX_BODY_BYTES + 1),
        )
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["error"]["code"], "request_too_large")

        response = await self.client.get("/api/gmat/v2/health", headers=self.headers)
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["error"]["code"], "incompatible_api")

    async def test_bad_or_unexpected_engine_output_is_always_502(self) -> None:
        request = FuturePredictionRequest(
            states=(GmatInitialState(1, "probe", 7000.0, 0.0, 0.0, 0.0, 7.5, 0.0),),
            horizon_s=10.0,
            samples=3,
            epoch_utcgregorian="21 May 2026 00:00:00.000",
        )
        self.supervisor.future_override = {"schema": "not-an-engine-result"}
        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers=self.headers,
            json=future_request_to_wire(request),
        )
        self.assertEqual(response.status, 502)
        self.assertEqual((await response.json())["error"]["code"], "invalid_engine_result")

        self.supervisor.future_override = None
        self.supervisor.future_exception = RuntimeError("unexpected engine boundary failure")
        response = await self.client.post(
            "/api/gmat/v1/future-prediction",
            headers=self.headers,
            json=future_request_to_wire(request),
        )
        self.assertEqual(response.status, 502)
        payload = await response.json()
        self.assertEqual(payload["error"]["code"], "bridge_internal_error")
        self.assertNotIn(TOKEN, await response.text())

    async def test_finite_burn_route_preserves_state_token(self) -> None:
        request = GmatFiniteBurnRequest(
            body_id="probe",
            fuel_mass_kg=10.0,
            thrust_n=70.0,
            isp_s=1500.0,
            duration_s=10.0,
            samples=3,
        )
        wire = finite_burn_request_to_wire(request, state_token="server-state-v10")
        response = await self.client.post(
            "/api/gmat/v1/finite-burn",
            headers=self.headers,
            json=wire,
        )
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(payload["request_id"], wire["request_id"])
        self.assertEqual(payload["state_token"], "server-state-v10")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    def test_server_config_requires_32_byte_token_and_caps_body_size(self) -> None:
        worker = WorkerConfig(gmat_dir="unused")
        with self.assertRaises(ValueError):
            ServerConfig(token="short", worker=worker).validated()
        with self.assertRaises(ValueError):
            ServerConfig(
                token=TOKEN,
                worker=worker,
                client_max_size=MAX_BODY_BYTES + 1,
            ).validated()
        with self.assertRaises(ProtocolError) as captured:
            _json_response({"blob": "x" * MAX_BODY_BYTES})
        self.assertEqual(captured.exception.code, "response_too_large")
        self.assertEqual(captured.exception.status, 502)


if __name__ == "__main__":
    unittest.main(verbosity=2)
