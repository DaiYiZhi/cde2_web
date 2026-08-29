#!/usr/bin/env python3
"""Run the mandatory authenticated smoke tests against a live GMAT bridge.

The token is read from an ACL-protected file.  Its value is never accepted on
the command line and is never included in output or exception text.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def _find_app_root() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "src" / "cde2" / "gmat_bridge").is_dir():
            return candidate
    raise RuntimeError("could not locate the CDE2 worker payload root")


ROOT = _find_app_root()
SOURCE_ROOT = ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from cde2.gmat_bridge.client import BridgeClientError, GmatBridgeClient
from cde2.gmat_bridge.future import GmatInitialState
from cde2.gmat_bridge.maneuver import GmatFiniteBurnRequest
from cde2.gmat_bridge.protocol import FuturePredictionRequest


def _read_token(path: Path) -> str:
    token = path.read_text(encoding="ascii")
    if token != token.strip() or len(token.encode("ascii", errors="strict")) < 32:
        raise RuntimeError("GMAT bridge token file is invalid")
    return token


def run_smoke(
    *,
    endpoint: str,
    token_file: Path,
    expected_source_revision: str,
    expected_source_digest: str,
) -> dict[str, object]:
    token = _read_token(token_file)
    try:
        client = GmatBridgeClient(
            endpoint,
            token,
            connect_timeout_s=3.0,
            health_timeout_s=5.0,
            future_timeout_s=120.0,
            finite_burn_timeout_s=180.0,
        )
    finally:
        # Do not retain a second, caller-visible token variable.  The client
        # needs its private copy for the duration of the smoke process only.
        token = ""

    health = client.health()
    if not health.ready:
        raise RuntimeError(f"GMAT bridge is not ready (state={health.state})")
    version = client.version()
    if version.protocol_version != "1" or version.gmat_release != "R2026a":
        raise RuntimeError(
            "GMAT bridge version mismatch: expected protocol 1 / R2026a, "
            f"got {version.protocol_version} / {version.gmat_release}"
        )
    if version.source_commit != expected_source_revision:
        raise RuntimeError(
            "GMAT bridge source revision does not match the immutable worker manifest"
        )
    if version.source_digest != expected_source_digest:
        raise RuntimeError(
            "GMAT bridge source digest does not match the immutable worker manifest"
        )
    required_capabilities = {"health", "version", "future_prediction", "finite_burn"}
    missing = required_capabilities.difference(version.capabilities)
    if missing:
        raise RuntimeError(f"GMAT bridge is missing required capabilities: {sorted(missing)}")

    future_request = FuturePredictionRequest(
        states=(
            GmatInitialState(
                1,
                "cde2-smoke-probe",
                7000.0,
                0.0,
                0.0,
                0.0,
                7.5,
                0.0,
            ),
        ),
        horizon_s=10.0,
        samples=3,
        epoch_utcgregorian="21 May 2026 00:00:00.000",
        initial_step_s=1.0,
    )
    future = client.predict_future(future_request)
    if future.sample_times_s != (0.0, 5.0, 10.0):
        raise RuntimeError("GMAT future-prediction smoke returned an unexpected sample cadence")
    if len(future.bodies) != 1 or len(future.bodies[0].points_km) != 3:
        raise RuntimeError("GMAT future-prediction smoke returned an unexpected result shape")

    burn_request = GmatFiniteBurnRequest(
        body_id="cde2-smoke-burn",
        fuel_mass_kg=10.0,
        thrust_n=70.0,
        isp_s=1500.0,
        duration_s=1.0,
        samples=3,
        initial_step_s=0.1,
    )
    burn = client.plan_finite_burn(
        burn_request,
        state_token="cde2-gmat-smoke-v1",
    )
    if burn.body_id != burn_request.body_id or len(burn.samples) != burn_request.samples:
        raise RuntimeError("GMAT finite-burn smoke returned an unexpected result shape")
    if burn.samples[0].t_s != 0.0 or burn.samples[-1].t_s != burn_request.duration_s:
        raise RuntimeError("GMAT finite-burn smoke returned an unexpected time range")
    if not (0.0 < burn.fuel_used_kg <= burn_request.fuel_mass_kg):
        raise RuntimeError("GMAT finite-burn smoke returned an invalid fuel consumption")

    return {
        "ok": True,
        "gmatRelease": version.gmat_release,
        "protocolVersion": version.protocol_version,
        "sourceRevision": version.source_commit,
        "sourceDigest": version.source_digest,
        "futureSamples": len(future.sample_times_s),
        "finiteBurnSamples": len(burn.samples),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--expected-source-revision", required=True)
    parser.add_argument("--expected-source-digest", required=True)
    args = parser.parse_args()
    try:
        result = run_smoke(
            endpoint=args.endpoint,
            token_file=args.token_file,
            expected_source_revision=args.expected_source_revision,
            expected_source_digest=args.expected_source_digest,
        )
    except (OSError, ValueError, RuntimeError, BridgeClientError) as exc:
        raise SystemExit(f"[gmat-smoke] ERROR: {exc}") from exc
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
