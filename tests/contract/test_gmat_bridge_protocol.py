#!/usr/bin/env python3
"""Pure-Python quick tests for the strict GMAT bridge protocol."""

from __future__ import annotations

import copy
import math
import unittest
from dataclasses import replace

from cde2.gmat_bridge.future import GmatInitialState
from cde2.gmat_bridge.maneuver import (
    GmatFiniteBurnRequest,
    GmatFiniteBurnResult,
    GmatFiniteBurnSample,
)

from cde2.gmat_bridge.protocol import (
    FINITE_BURN_REQUEST_SCHEMA,
    FINITE_BURN_RESULT_SCHEMA,
    FUTURE_REQUEST_SCHEMA,
    FUTURE_RESULT_SCHEMA,
    MAX_FINITE_BURN_SAMPLES,
    MAX_FUTURE_SAMPLES,
    MAX_HORIZON_S,
    MAX_JSON_BODY_BYTES,
    MAX_TOTAL_POINTS,
    FuturePredictionRequest,
    ProtocolError,
    finite_burn_request_to_wire,
    finite_burn_result_to_wire,
    canonical_json_bytes,
    future_request_to_wire,
    future_response_size_budget,
    future_result_from_legacy,
    future_result_to_wire,
    parse_finite_burn_request,
    parse_finite_burn_result,
    parse_future_request,
    parse_future_result,
    parse_version,
    version_to_wire,
)


def future_request(*, samples: int = 3, body_count: int = 1) -> FuturePredictionRequest:
    return FuturePredictionRequest(
        states=tuple(
            GmatInitialState(
                source_index=index + 1,
                body_id=f"probe_{index + 1}",
                x_km=7000.0 + index,
                y_km=0.0,
                z_km=0.0,
                vx_km_s=0.0,
                vy_km_s=7.5,
                vz_km_s=0.0,
                mass_kg=1000.0,
            )
            for index in range(body_count)
        ),
        horizon_s=10.0,
        samples=samples,
        central_body="Earth",
        coordinate_system="EarthMJ2000Eq",
        epoch_utcgregorian="21 May 2026 00:00:05.000",
        initial_step_s=1.0,
    )


class FutureProtocolTests(unittest.TestCase):
    def test_future_request_and_result_round_trip(self) -> None:
        request = future_request()
        request_wire = future_request_to_wire(request)
        self.assertEqual(request_wire["schema"], FUTURE_REQUEST_SCHEMA)
        parsed = parse_future_request(request_wire)
        self.assertEqual(parsed, request)
        legacy = {1: [(7000.0 + step, 0.0, 0.0) for step in range(request.samples)]}
        result = future_result_from_legacy(request, legacy, coordinate_system="EarthMJ2000Eq")
        result_wire = future_result_to_wire(result)
        self.assertEqual(result_wire["schema"], FUTURE_RESULT_SCHEMA)
        self.assertNotIn("bodies", result_wire["result"])
        self.assertEqual(result_wire["result"]["sample_times_s"], [0.0, 5.0, 10.0])
        self.assertEqual(result_wire["result"]["results"][0]["source_index"], 1)
        parsed_result = parse_future_result(result_wire, expected=request)
        self.assertEqual(parsed_result.as_legacy_points(), legacy)
        self.assertEqual(parsed_result.sample_times_s, (0.0, 5.0, 10.0))

    def test_unknown_fields_bool_numbers_and_nan_are_rejected(self) -> None:
        payload = future_request_to_wire(future_request())
        with self.subTest("unknown field"):
            changed = copy.deepcopy(payload)
            changed["surprise"] = True
            with self.assertRaisesRegex(ProtocolError, "unknown fields"):
                parse_future_request(changed)
        with self.subTest("boolean sample count"):
            changed = copy.deepcopy(payload)
            changed["samples"] = True
            with self.assertRaisesRegex(ProtocolError, "must be an integer"):
                parse_future_request(changed)
        with self.subTest("NaN state"):
            changed = copy.deepcopy(payload)
            changed["states"][0]["x_km"] = math.nan
            with self.assertRaisesRegex(ProtocolError, "must be finite"):
                parse_future_request(changed)

    def test_duplicate_indices_and_total_point_limit_are_rejected(self) -> None:
        request = future_request(body_count=2)
        payload = future_request_to_wire(request)
        payload["states"][1]["source_index"] = payload["states"][0]["source_index"]
        with self.assertRaisesRegex(ProtocolError, "duplicate source_index"):
            parse_future_request(payload)

        # Dataclass construction remains lightweight; serialization enforces the cap.
        too_many = future_request(samples=2_000, body_count=(MAX_TOTAL_POINTS // 2_000) + 1)
        with self.assertRaisesRegex(ProtocolError, r"states \* samples"):
            future_request_to_wire(too_many)

    def test_future_response_budget_is_enforced_before_execution(self) -> None:
        # This request respects the public 100,000-point cap but its worst-case
        # JSON response cannot fit the locked 4 MiB transport boundary.
        oversized = future_request(samples=MAX_FUTURE_SAMPLES, body_count=48)
        self.assertLessEqual(len(oversized.states) * oversized.samples, MAX_TOTAL_POINTS)
        self.assertGreater(future_response_size_budget(oversized), MAX_JSON_BODY_BYTES)
        with self.assertRaisesRegex(ProtocolError, "worst-case JSON size") as captured:
            future_request_to_wire(oversized)
        self.assertEqual(captured.exception.code, "limit_exceeded")
        self.assertEqual(captured.exception.details["maximumBytes"], MAX_JSON_BODY_BYTES)

        admitted = future_request(samples=MAX_FUTURE_SAMPLES, body_count=1)
        future_request_to_wire(admitted)
        points = {
            1: [(-999_999_999_999_999.9, 5e-324, 999_999_999_999_999.9)]
            * admitted.samples
        }
        response = future_result_to_wire(future_result_from_legacy(admitted, points))
        self.assertLessEqual(len(canonical_json_bytes(response)), future_response_size_budget(admitted))
        self.assertLessEqual(len(canonical_json_bytes(response)), MAX_JSON_BODY_BYTES)

    def test_future_limits_epoch_and_envelope_statuses(self) -> None:
        accepted = replace(future_request(samples=2), horizon_s=MAX_HORIZON_S)
        self.assertEqual(parse_future_request(future_request_to_wire(accepted)), accepted)

        for invalid in (
            replace(accepted, horizon_s=MAX_HORIZON_S + 1.0),
            future_request(samples=MAX_FUTURE_SAMPLES + 1),
            replace(future_request(), epoch_utcgregorian="2026-05-21T00:00:00Z"),
            replace(future_request(), epoch_utcgregorian="31 Feb 2026 00:00:00.000"),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ProtocolError) as captured:
                    future_request_to_wire(invalid)
                self.assertEqual(captured.exception.status, 422)

        payload = future_request_to_wire(future_request())
        missing_schema = copy.deepcopy(payload)
        del missing_schema["schema"]
        with self.assertRaises(ProtocolError) as captured:
            parse_future_request(missing_schema)
        self.assertEqual(captured.exception.status, 400)

        incompatible = copy.deepcopy(payload)
        incompatible["schema"] = "cde2.gmat.future-prediction.request.v2"
        with self.assertRaises(ProtocolError) as captured:
            parse_future_request(incompatible)
        self.assertEqual(captured.exception.status, 409)

        with self.assertRaises(ProtocolError) as captured:
            parse_future_request([])
        self.assertEqual(captured.exception.status, 400)

    def test_future_result_requires_exact_sample_time_shape_and_endpoints(self) -> None:
        request = future_request()
        result = future_result_from_legacy(
            request,
            {1: [(7000.0 + step, 0.0, 0.0) for step in range(request.samples)]},
        )
        wire = future_result_to_wire(result)
        for changed_times in ([0.0, 10.0], [0.5, 5.0, 10.0], [0.0, 5.0, 9.5]):
            changed = copy.deepcopy(wire)
            changed["result"]["sample_times_s"] = changed_times
            with self.subTest(changed_times=changed_times):
                with self.assertRaises(ProtocolError) as captured:
                    parse_future_result(changed, expected=request)
                self.assertEqual(captured.exception.status, 502)

    def test_future_result_is_bound_to_request_frame_epoch_and_body_identity(self) -> None:
        request = future_request()
        wire = future_result_to_wire(
            future_result_from_legacy(
                request,
                {1: [(7000.0 + step, 0.0, 0.0) for step in range(request.samples)]},
                coordinate_system=request.coordinate_system,
            )
        )
        mutations = (
            ("central body", lambda payload: payload["result"].__setitem__("central_body", "Mars")),
            ("central body canonical form", lambda payload: payload["result"].__setitem__("central_body", "earth")),
            ("coordinate system", lambda payload: payload["result"].__setitem__("coordinate_system", "EarthFixed")),
            ("epoch", lambda payload: payload["result"].__setitem__("epoch_utcgregorian", "21 May 2026 00:00:06.000")),
            ("body identity", lambda payload: payload["result"]["results"][0].__setitem__("body_id", "another_probe")),
        )
        for label, mutate in mutations:
            changed = copy.deepcopy(wire)
            mutate(changed)
            with self.subTest(label=label):
                with self.assertRaises(ProtocolError) as captured:
                    parse_future_result(changed, expected=request)
                self.assertEqual(captured.exception.status, 502)

    def test_future_result_binds_default_frame_and_source_to_body_mapping(self) -> None:
        request = replace(future_request(body_count=2), coordinate_system="")
        result = future_result_from_legacy(
            request,
            {
                state.source_index: [(state.x_km, state.y_km, state.z_km)] * request.samples
                for state in request.states
            },
        )
        wire = future_result_to_wire(result)
        self.assertEqual(wire["result"]["coordinate_system"], "EarthMJ2000Eq")
        parse_future_result(wire, expected=request)

        wrong_frame = copy.deepcopy(wire)
        wrong_frame["result"]["coordinate_system"] = "EarthFixed"
        with self.assertRaisesRegex(ProtocolError, "coordinate system"):
            parse_future_result(wrong_frame, expected=request)

        swapped_identity = copy.deepcopy(wire)
        first, second = swapped_identity["result"]["results"]
        first["body_id"], second["body_id"] = second["body_id"], first["body_id"]
        with self.assertRaisesRegex(ProtocolError, "body identity"):
            parse_future_result(swapped_identity, expected=request)


class FiniteBurnProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = GmatFiniteBurnRequest(
            body_id="probe_1",
            dry_mass_kg=850.0,
            fuel_mass_kg=10.0,
            thrust_n=70.0,
            isp_s=1500.0,
            duration_s=10.0,
            direction=(1.0, 0.0, 0.0),
            samples=3,
        )

    def test_request_is_strict_and_round_trips(self) -> None:
        wire = finite_burn_request_to_wire(self.request, state_token="state-v7")
        self.assertEqual(wire["schema"], FINITE_BURN_REQUEST_SCHEMA)
        request_id, state_token, parsed = parse_finite_burn_request(wire)
        self.assertEqual(parsed, self.request)
        self.assertEqual(request_id, wire["request_id"])
        self.assertEqual(state_token, "state-v7")

        changed = copy.deepcopy(wire)
        changed["request"]["decrement_mass"] = "false"
        with self.assertRaisesRegex(ProtocolError, "true or false"):
            parse_finite_burn_request(changed)

    def test_finite_burn_limits_epoch_zero_direction_and_envelope(self) -> None:
        accepted = replace(self.request, samples=MAX_FINITE_BURN_SAMPLES)
        finite_burn_request_to_wire(accepted, state_token="state-v8")
        for invalid in (
            replace(self.request, samples=MAX_FINITE_BURN_SAMPLES + 1),
            replace(self.request, direction=(0.0, 0.0, 0.0)),
            replace(self.request, epoch="2026-05-21T00:00:00Z"),
            replace(self.request, epoch="31 Feb 2026 00:00:00.000"),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ProtocolError) as captured:
                    finite_burn_request_to_wire(invalid, state_token="state-v8")
                self.assertEqual(captured.exception.status, 422)

        wire = finite_burn_request_to_wire(self.request, state_token="state-v8")
        missing_token = copy.deepcopy(wire)
        del missing_token["state_token"]
        with self.assertRaises(ProtocolError) as captured:
            parse_finite_burn_request(missing_token)
        self.assertEqual(captured.exception.status, 400)

        incompatible = copy.deepcopy(wire)
        incompatible["schema"] = "cde2.gmat.finite-burn.request.v2"
        with self.assertRaises(ProtocolError) as captured:
            parse_finite_burn_request(incompatible)
        self.assertEqual(captured.exception.status, 409)

    def test_result_round_trip_checks_time_and_mass(self) -> None:
        samples = [
            GmatFiniteBurnSample(0.0, 7000.0, 0.0, 0.0, 0.0, 7.5, 0.0, 860.0),
            GmatFiniteBurnSample(5.0, 7000.1, 1.0, 0.0, 0.01, 7.5, 0.0, 859.99),
            GmatFiniteBurnSample(10.0, 7000.2, 2.0, 0.0, 0.02, 7.5, 0.0, 859.98),
        ]
        result = GmatFiniteBurnResult(
            body_id="probe_1",
            central_body="Earth",
            coordinate_system="EarthMJ2000Eq",
            axes="VNB",
            duration_s=10.0,
            thrust_n=70.0,
            isp_s=1500.0,
            fuel_used_kg=0.02,
            samples=samples,
        )
        request_wire = finite_burn_request_to_wire(self.request, state_token="state-v7")
        result_wire = finite_burn_result_to_wire(
            result,
            request_id=request_wire["request_id"],
            state_token=request_wire["state_token"],
        )
        self.assertEqual(result_wire["schema"], FINITE_BURN_RESULT_SCHEMA)
        parsed = parse_finite_burn_result(
            result_wire,
            expected_request_id=request_wire["request_id"],
            expected_state_token=request_wire["state_token"],
            expected_request=self.request,
        )
        self.assertEqual(parsed, result)

        mismatched = copy.deepcopy(result_wire)
        mismatched["state_token"] = "stale-state"
        with self.assertRaises(ProtocolError) as captured:
            parse_finite_burn_result(
                mismatched,
                expected_request_id=request_wire["request_id"],
                expected_state_token=request_wire["state_token"],
                expected_request=self.request,
            )
        self.assertEqual(captured.exception.code, "state_token_mismatch")
        self.assertEqual(captured.exception.status, 502)

        bad = copy.deepcopy(result_wire)
        bad["result"]["samples"][-1]["t_s"] = 9.0
        with self.assertRaisesRegex(ProtocolError, "end at duration"):
            parse_finite_burn_result(bad, expected_request=self.request)

        wrong_frame = copy.deepcopy(result_wire)
        wrong_frame["result"]["coordinate_system"] = "EarthFixed"
        with self.assertRaisesRegex(ProtocolError, "coordinate system"):
            parse_finite_burn_result(wrong_frame, expected_request=self.request)

        wrong_central_body = copy.deepcopy(result_wire)
        wrong_central_body["result"]["central_body"] = "earth"
        with self.assertRaisesRegex(ProtocolError, "frame"):
            parse_finite_burn_result(wrong_central_body, expected_request=self.request)


class VersionProtocolTests(unittest.TestCase):
    def test_version_uses_public_source_commit_and_rejects_new_api_major(self) -> None:
        wire = version_to_wire(
            worker_version="test",
            gmat_release="R2026a",
            source_commit="abc123",
            source_digest="0" * 64,
            python_version="3.11",
            platform="win32-amd64",
        )
        self.assertEqual(wire["source_commit"], "abc123")
        self.assertEqual(wire["source_digest"], "0" * 64)
        self.assertNotIn("source_revision", wire)
        parsed = parse_version(wire)
        self.assertEqual(parsed.source_commit, "abc123")
        self.assertEqual(parsed.source_revision, "abc123")
        self.assertEqual(parsed.source_digest, "0" * 64)

        invalid_digest = copy.deepcopy(wire)
        invalid_digest["source_digest"] = "not-a-digest"
        with self.assertRaisesRegex(ProtocolError, "source_digest"):
            parse_version(invalid_digest)

        incompatible = copy.deepcopy(wire)
        incompatible["protocol_version"] = "2"
        with self.assertRaises(ProtocolError) as captured:
            parse_version(incompatible)
        self.assertEqual(captured.exception.status, 409)


if __name__ == "__main__":
    unittest.main(verbosity=2)
