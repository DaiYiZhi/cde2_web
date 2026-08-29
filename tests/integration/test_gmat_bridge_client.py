#!/usr/bin/env python3
"""Pure-Python HTTP client tests using a local stdlib server."""

from __future__ import annotations

import io
import json
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from cde2.gmat_bridge.future import GmatInitialState, default_coordinate_system, normalize_gmat_body_name
from cde2.gmat_bridge.maneuver import GmatFiniteBurnRequest, GmatFiniteBurnResult, GmatFiniteBurnSample

from cde2.gmat_bridge.client import (
    MAX_RESPONSE_BYTES,
    BridgeClientError,
    GmatBridgeClient,
    _read_limited,
)
from cde2.gmat_bridge.protocol import (
    AUTH_HEADER,
    FuturePredictionRequest,
    error_to_wire,
    finite_burn_result_to_wire,
    future_result_from_legacy,
    future_result_to_wire,
    health_to_wire,
    parse_finite_burn_request,
    parse_future_request,
    version_to_wire,
)


TOKEN = "0123456789abcdef" * 4


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        if self.path.endswith("/health"):
            self._json(health_to_wire({"ready": True, "state": "ready", "generation": 1, "queue_depth": 0}))
        elif self.path.endswith("/version"):
            self._json(
                version_to_wire(
                    worker_version="test",
                    gmat_release="R2026a",
                    source_commit="abc123",
                    source_digest="0" * 64,
                    python_version="3.test",
                    platform="win32-test",
                )
            )
        else:
            self._json(error_to_wire("not_found", "not found"), status=404)

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path.endswith("/future-prediction"):
            request = parse_future_request(body)
            points = {
                state.source_index: [(state.x_km + step, state.y_km, state.z_km) for step in range(request.samples)]
                for state in request.states
            }
            self._json(future_result_to_wire(future_result_from_legacy(request, points)))
            return
        if self.path.endswith("/finite-burn"):
            request_id, state_token, request = parse_finite_burn_request(body)
            if request.body_id == "remote_error":
                self._json(error_to_wire("engine_busy", "engine is busy", request_id=request_id, retryable=True), status=503)
                return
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
            response_state_token = "stale-state" if request.body_id == "token_mismatch" else state_token
            self._json(
                finite_burn_result_to_wire(
                    result,
                    request_id=request_id,
                    state_token=response_state_token,
                )
            )
            return
        self._json(error_to_wire("not_found", "not found"), status=404)

    def _authorized(self) -> bool:
        if self.headers.get(AUTH_HEADER) == TOKEN:
            return True
        self._json(error_to_wire("unauthorized", "invalid token"), status=401)
        return False

    def _json(self, payload, *, status: int = 200) -> None:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args) -> None:
        return


class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), BridgeHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}/api/gmat/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2.0)

    def client(self, token: str = TOKEN) -> GmatBridgeClient:
        return GmatBridgeClient(self.base_url, token, health_timeout_s=2.0, future_timeout_s=2.0, finite_burn_timeout_s=2.0)

    def test_health_version_and_future(self) -> None:
        client = self.client()
        self.assertTrue(client.health().ready)
        version = client.version()
        self.assertEqual(version.gmat_release, "R2026a")
        self.assertEqual(version.source_commit, "abc123")
        request = FuturePredictionRequest(
            states=(GmatInitialState(1, "probe", 7000.0, 0.0, 0.0, 0.0, 7.5, 0.0),),
            horizon_s=10.0,
            samples=3,
            epoch_utcgregorian="21 May 2026 00:00:00.000",
        )
        result = client.predict_future(request)
        self.assertEqual(len(result.bodies[0].points_km), 3)
        self.assertEqual(result.sample_times_s, (0.0, 5.0, 10.0))
        self.assertEqual(result.as_legacy_points()[1][-1][0], 7002.0)

    def test_finite_burn_and_remote_error(self) -> None:
        client = self.client()
        request = GmatFiniteBurnRequest(
            body_id="probe",
            fuel_mass_kg=10.0,
            thrust_n=70.0,
            isp_s=1500.0,
            duration_s=10.0,
            samples=3,
        )
        self.assertEqual(
            client.plan_finite_burn(request, state_token="runtime-state-v7").body_id,
            "probe",
        )
        with self.assertRaises(BridgeClientError) as captured:
            client.plan_finite_burn(
                GmatFiniteBurnRequest(
                    body_id="token_mismatch",
                    fuel_mass_kg=10.0,
                    thrust_n=70.0,
                    isp_s=1500.0,
                    duration_s=10.0,
                    samples=3,
                ),
                state_token="runtime-state-v7",
            )
        self.assertEqual(captured.exception.code, "state_token_mismatch")
        self.assertEqual(captured.exception.status, 502)
        with self.assertRaises(BridgeClientError) as captured:
            client.plan_finite_burn(
                GmatFiniteBurnRequest(
                    body_id="remote_error",
                    fuel_mass_kg=10.0,
                    thrust_n=70.0,
                    isp_s=1500.0,
                    duration_s=10.0,
                    samples=3,
                ),
                state_token="runtime-state-v8",
            )
        self.assertEqual(captured.exception.code, "engine_busy")
        self.assertTrue(captured.exception.retryable)

    def test_auth_failure_is_normalized(self) -> None:
        with self.assertRaises(BridgeClientError) as captured:
            self.client("wrong-token-" + "x" * 32).version()
        self.assertEqual(captured.exception.code, "unauthorized")
        self.assertEqual(captured.exception.status, 401)
        self.assertNotIn("wrong-token", str(captured.exception))

    def test_client_allows_only_http_loopback_and_bypasses_all_proxies(self) -> None:
        sentinel_opener = object()
        with mock.patch(
            "cde2.gmat_bridge.client.urllib.request.build_opener",
            return_value=sentinel_opener,
        ) as build_opener:
            client = GmatBridgeClient(self.base_url, TOKEN)
        self.assertIs(client.opener, sentinel_opener)
        proxy_handler = build_opener.call_args.args[0]
        self.assertIsInstance(proxy_handler, urllib.request.ProxyHandler)
        self.assertEqual(proxy_handler.proxies, {})

        localhost = GmatBridgeClient("http://localhost:8791", TOKEN)
        self.assertEqual(localhost.base_url, "http://localhost:8791/api/gmat/v1")
        for url in (
            "https://127.0.0.1:8791",
            "http://192.0.2.10:8791",
            "http://example.test:8791",
            "http://127.0.0.1:8791/other/api/gmat/v1",
            "http://user:password@127.0.0.1:8791",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    GmatBridgeClient(url, TOKEN)

    def test_token_and_bounded_future_response_limit_are_enforced(self) -> None:
        with self.assertRaises(ValueError):
            GmatBridgeClient("http://127.0.0.1:8791", "too-short")
        self.assertEqual(MAX_RESPONSE_BYTES, 4 * 1024 * 1024)

        class FakeResponse(io.BytesIO):
            headers = {"Content-Length": str(MAX_RESPONSE_BYTES + 1)}

        with self.assertRaises(BridgeClientError) as captured:
            _read_limited(FakeResponse(b"{}"))
        self.assertEqual(captured.exception.code, "response_too_large")


if __name__ == "__main__":
    unittest.main(verbosity=2)
