"""Shared WSL runtime helpers for the authenticated Windows GMAT bridge."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from cde2.gmat_bridge.client import BridgeClientError, GmatBridgeClient
from cde2.runtime.paths import runtime_paths
from cde2.runtime.source_revision import git_source_revision, source_revision_state


DEFAULT_BRIDGE_URL = "http://127.0.0.1:8791"


def default_token_file() -> Path:
    configured = os.environ.get("XDG_CONFIG_HOME", "").strip()
    home = os.environ.get("HOME", "").strip()
    if configured:
        base = Path(configured).expanduser()
    elif home:
        base = Path(home).expanduser() / ".config"
    else:
        base = Path.home() / ".config"
    if configured and not (base.is_absolute() or configured.startswith("/")):
        base = (Path(home).expanduser() if home else Path.home()) / ".config"
    return base / "cde2" / "gmat-bridge.token"


# Compatibility constant for external callers. Argument defaults below are
# resolved when parsers/clients are created so XDG_CONFIG_HOME is authoritative.
DEFAULT_TOKEN_FILE = default_token_file()


class RuntimeGmatBridgeClient(GmatBridgeClient):
    """Bridge client that fails closed before a state-changing finite burn."""

    expected_gmat_version: str = "R2026a"
    source_root: Path = runtime_paths().app_root

    def require_finite_burn_ready(self) -> None:
        health = self.health()
        if not health.ready:
            raise BridgeClientError(
                "engine_not_ready",
                "Windows GMAT engine is not ready for finite burn",
                status=503,
                retryable=True,
            )
        version = self.version()
        if version.protocol_version.split(".", 1)[0] != "1":
            raise BridgeClientError(
                "protocol_incompatible",
                f"GMAT bridge protocol {version.protocol_version!r} is incompatible with v1",
                status=409,
            )
        if self.expected_gmat_version and version.gmat_release != self.expected_gmat_version:
            raise BridgeClientError(
                "runtime_version_mismatch",
                f"GMAT runtime {version.gmat_release!r} does not match {self.expected_gmat_version!r}",
                status=409,
            )
        local_revision = git_source_revision(self.source_root)
        local_commit, local_state = source_revision_state(local_revision)
        worker_commit, worker_state = source_revision_state(version.source_revision)
        if local_state != "clean":
            raise BridgeClientError(
                f"local_source_{local_state}",
                "WSL source checkout is not a verified clean commit",
                status=409,
            )
        if worker_state != "clean":
            raise BridgeClientError(
                f"worker_source_{worker_state}",
                "Windows GMAT worker source checkout is not a verified clean commit",
                status=409,
            )
        if local_commit != worker_commit:
            raise BridgeClientError(
                "source_revision_mismatch",
                "WSL runtime and Windows GMAT worker are on different source commits",
                status=409,
            )
        if "finite_burn" not in version.capabilities:
            raise BridgeClientError(
                "finite_burn_unavailable",
                "Windows GMAT bridge does not advertise finite-burn capability",
                status=409,
            )

    def plan_finite_burn(self, request, *, state_token: str = "", request_id: str | None = None):
        self.require_finite_burn_ready()
        return super().plan_finite_burn(
            request,
            state_token=state_token,
            request_id=request_id,
        )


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
        default=str(default_token_file()),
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
    parser.add_argument(
        "--gmat-expected-version",
        default="R2026a",
        help="GMAT release required before state-changing finite burns are sent.",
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
        token_path = Path(str(getattr(args, "gmat_bridge_token_file", default_token_file()))).expanduser()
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
    client = RuntimeGmatBridgeClient(
        base_url=str(getattr(args, "gmat_bridge_url", DEFAULT_BRIDGE_URL)),
        token=token,
        connect_timeout_s=max(0.1, min(health_timeout, 5.0)),
        health_timeout_s=health_timeout,
        future_timeout_s=float(getattr(args, "gmat_future_timeout", 120.0)),
        finite_burn_timeout_s=float(getattr(args, "gmat_finite_burn_timeout", 180.0)),
    )
    client.expected_gmat_version = str(getattr(args, "gmat_expected_version", "R2026a"))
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
