"""Shared WSL runtime helpers for the authenticated Windows GMAT bridge."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from cde2_gmat_bridge.client import GmatBridgeClient


DEFAULT_BRIDGE_URL = "http://127.0.0.1:8791"
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "cde2" / "gmat-bridge.token"


def add_gmat_bridge_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--gmat-mode",
        choices=("bridge", "disabled"),
        default="bridge",
        help="GMAT execution mode. WSL uses the authenticated Windows bridge.",
    )
    parser.add_argument(
        "--gmat-bridge-url",
        default=DEFAULT_BRIDGE_URL,
        help="Loopback base URL for the Windows GMAT bridge.",
    )
    parser.add_argument(
        "--gmat-bridge-token-file",
        default=str(DEFAULT_TOKEN_FILE),
        help="Server-side token file. The token itself is never placed on argv.",
    )
    parser.add_argument("--gmat-health-timeout", type=float, default=2.0)
    parser.add_argument("--gmat-future-timeout", type=float, default=120.0)
    parser.add_argument(
        "--gmat-finite-burn-timeout",
        "--gmat-maneuver-timeout",
        dest="gmat_finite_burn_timeout",
        type=float,
        default=180.0,
    )
    parser.add_argument(
        "--gmat-future-fallback",
        choices=("native", "disabled"),
        default="native",
        help="Fallback used only for future prediction; finite burns never fall back.",
    )


def bridge_client_from_args(args: argparse.Namespace) -> GmatBridgeClient:
    """Create and cache a bridge client without exposing its token."""
    cached = getattr(args, "_gmat_bridge_client", None)
    if isinstance(cached, GmatBridgeClient):
        return cached
    if str(getattr(args, "gmat_mode", "bridge")) != "bridge":
        raise RuntimeError("GMAT bridge is disabled for this runtime profile")

    token = os.environ.get("CDE2_GMAT_BRIDGE_TOKEN", "").strip()
    if not token:
        token_path = Path(str(getattr(args, "gmat_bridge_token_file", DEFAULT_TOKEN_FILE))).expanduser()
        try:
            token = token_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"could not read GMAT bridge token file: {token_path}") from exc
        if os.name != "nt":
            mode = token_path.stat().st_mode & 0o777
            if mode & 0o077:
                raise RuntimeError(
                    f"GMAT bridge token file must not be accessible by group/other: {token_path}"
                )
    if not token:
        raise RuntimeError("GMAT bridge token is empty")

    health_timeout = float(getattr(args, "gmat_health_timeout", 2.0))
    client = GmatBridgeClient(
        base_url=str(getattr(args, "gmat_bridge_url", DEFAULT_BRIDGE_URL)),
        token=token,
        connect_timeout_s=max(0.1, min(health_timeout, 5.0)),
        health_timeout_s=health_timeout,
        future_timeout_s=float(getattr(args, "gmat_future_timeout", 120.0)),
        finite_burn_timeout_s=float(getattr(args, "gmat_finite_burn_timeout", 180.0)),
    )
    setattr(args, "_gmat_bridge_client", client)
    return client


def gmat_service_status(args: argparse.Namespace) -> dict[str, Any]:
    """Return a token-free status payload suitable for logs or Operator events."""
    try:
        client = bridge_client_from_args(args)
        health = client.health()
        version = client.version()
        return {
            "state": "online" if health.ready else "degraded",
            "bridgeVersion": version.worker_version,
            "runtimeVersion": version.gmat_release,
            "sourceCommit": version.source_revision,
            "capabilities": list(version.capabilities),
        }
    except Exception as exc:
        return {"state": "offline", "code": type(exc).__name__, "message": str(exc)}
