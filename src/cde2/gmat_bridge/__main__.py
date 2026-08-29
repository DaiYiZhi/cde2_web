"""Run the authenticated, loopback-only Windows GMAT bridge."""

from __future__ import annotations

import argparse
import ipaddress
import logging
from logging.handlers import RotatingFileHandler
import multiprocessing
import os
import re
from pathlib import Path
from typing import Sequence

from aiohttp import web

from cde2.gmat_bridge.server import ServerConfig, create_app
from cde2.gmat_bridge.supervisor import WorkerConfig


HTTP_SHUTDOWN_TIMEOUT_S = 5.0


def _local_app_root() -> Path:
    configured = os.environ.get("CDE2_WINDOWS_APP_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser().resolve(strict=False)
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "CDE2"
    return Path.home() / "AppData" / "Local" / "CDE2"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    app_root = _local_app_root()
    parser = argparse.ArgumentParser(
        description="Run the CDE2 Windows GMAT calculation bridge."
    )
    parser.add_argument("--host", default=os.environ.get("CDE2_GMAT_BRIDGE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CDE2_GMAT_BRIDGE_PORT", "8791")))
    parser.add_argument("--gmat-dir", default=str(app_root / "gmat" / "R2026a"))
    parser.add_argument("--gmat-release", default=os.environ.get("CDE2_GMAT_RELEASE", "R2026a"))
    parser.add_argument("--source-revision", default=os.environ.get("CDE2_SOURCE_REVISION", ""))
    parser.add_argument("--source-digest", default=os.environ.get("CDE2_SOURCE_DIGEST", ""))
    parser.add_argument("--token-env", default="CDE2_GMAT_BRIDGE_TOKEN")
    parser.add_argument("--token-file", default=str(app_root / "config" / "gmat-bridge.token"))
    parser.add_argument("--queue-size", type=int, default=8)
    parser.add_argument("--probe-timeout", type=float, default=30.0)
    parser.add_argument("--future-timeout", type=float, default=120.0)
    parser.add_argument("--finite-burn-timeout", type=float, default=180.0)
    parser.add_argument("--crash-limit", type=int, default=3)
    parser.add_argument("--crash-window", type=float, default=60.0)
    parser.add_argument("--circuit-cooldown", type=float, default=30.0)
    parser.add_argument("--idempotency-ttl", type=float, default=600.0)
    parser.add_argument("--idempotency-cache-size", type=int, default=128)
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO")
    parser.add_argument("--log-file", default=str(app_root / "logs" / "gmat-bridge.log"))
    return parser.parse_args(argv)


def _resolve_path(value: str, *, base: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve(strict=False)


def _require_loopback(host: str) -> None:
    try:
        address = ipaddress.ip_address(host.strip())
    except ValueError as exc:
        raise SystemExit("--host must be a numeric loopback address") from exc
    if not address.is_loopback:
        raise SystemExit("--host must be loopback-only; use 127.0.0.1")


def _load_token(env_name: str, token_file: Path) -> str:
    token = os.environ.get(env_name, "").strip() if env_name else ""
    if not token:
        try:
            token = token_file.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            token = ""
        except OSError as exc:
            raise SystemExit(f"could not read GMAT bridge token file {token_file}: {exc}") from exc
    if len(token.encode("utf-8")) < 32 or "\r" in token or "\n" in token:
        raise SystemExit(
            "GMAT bridge token is missing or invalid; create it through the Windows worker "
            "launcher so it receives a current-user-only ACL"
        )
    return token


def _configure_logging(level_name: str, log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    rotating = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    rotating.setFormatter(formatter)
    logging.basicConfig(
        level=getattr(logging, level_name),
        handlers=(stream, rotating),
        force=True,
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if not 1 <= args.port <= 65535:
        raise SystemExit("--port must be between 1 and 65535")
    _require_loopback(args.host)
    source_revision = args.source_revision.strip()
    if not source_revision or len(source_revision) > 128:
        raise SystemExit("--source-revision must identify the verified worker source")
    source_digest = args.source_digest.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", source_digest):
        raise SystemExit("--source-digest must be a 64-character lowercase SHA-256 value")

    app_root = _local_app_root()
    _configure_logging(args.log_level, _resolve_path(args.log_file, base=app_root))
    token = _load_token(args.token_env, _resolve_path(args.token_file, base=app_root))
    worker = WorkerConfig(
        gmat_dir=_resolve_path(args.gmat_dir, base=app_root),
        gmat_release=args.gmat_release,
        source_revision=source_revision,
        source_digest=source_digest,
        worker_version="1.0.0",
        queue_size=args.queue_size,
        probe_timeout_s=args.probe_timeout,
        future_timeout_s=args.future_timeout,
        finite_burn_timeout_s=args.finite_burn_timeout,
        crash_limit=args.crash_limit,
        crash_window_s=args.crash_window,
        circuit_cooldown_s=args.circuit_cooldown,
        idempotency_ttl_s=args.idempotency_ttl,
        idempotency_cache_size=args.idempotency_cache_size,
        start_method="spawn",
    )
    app = create_app(ServerConfig(token=token, worker=worker))
    logging.getLogger("cde2.gmat_bridge").info(
        "starting GMAT bridge on %s:%d (release=%s, source=%s)",
        args.host,
        args.port,
        args.gmat_release,
        source_revision,
    )
    web.run_app(
        app,
        host=args.host,
        port=args.port,
        print=None,
        shutdown_timeout=HTTP_SHUTDOWN_TIMEOUT_S,
        handler_cancellation=True,
    )
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())

