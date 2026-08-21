#!/usr/bin/env python3
"""Run the authenticated Windows GMAT calculation bridge."""

from __future__ import annotations

import argparse
import ipaddress
import logging
from logging.handlers import RotatingFileHandler
import multiprocessing
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aiohttp import web  # noqa: E402

from cde2_gmat_bridge.server import ServerConfig, create_app  # noqa: E402
from cde2_gmat_bridge.supervisor import WorkerConfig  # noqa: E402


HTTP_SHUTDOWN_TIMEOUT_S = 5.0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the CDE2 Windows GMAT calculation bridge.")
    parser.add_argument("--host", default=os.environ.get("CDE2_GMAT_BRIDGE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CDE2_GMAT_BRIDGE_PORT", "8791")))
    parser.add_argument("--gmat-dir", default=str(ROOT / "third_party" / "gmat" / "R2026a"))
    parser.add_argument("--gmat-release", default=os.environ.get("CDE2_GMAT_RELEASE", "R2026a"))
    parser.add_argument("--token-env", default="CDE2_GMAT_BRIDGE_TOKEN")
    parser.add_argument("--token-file", default=str(ROOT.parent / "runtime-config" / "gmat-bridge.token"))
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
    parser.add_argument("--log-file", default=str(_default_log_file()))
    parser.add_argument(
        "--create-token",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.create_token:
        raise SystemExit(
            "--create-token is disabled; run scripts\\start_gmat_bridge.ps1 on Windows "
            "so the token receives a current-user-only ACL"
        )
    if not 1 <= args.port <= 65535:
        raise SystemExit("--port must be between 1 and 65535")
    _require_loopback(args.host)
    source_revision = _detect_source_revision()
    _configure_logging(args.log_level, _resolve_path(args.log_file, relative_to_root=False))
    token_file = _resolve_path(args.token_file)
    token = _load_token(args.token_env, token_file)
    worker = WorkerConfig(
        gmat_dir=_resolve_path(args.gmat_dir),
        gmat_release=args.gmat_release,
        source_revision=source_revision,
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
        source_revision or "unknown",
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


def _resolve_path(value: str, *, relative_to_root: bool = True) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = (ROOT if relative_to_root else Path.cwd()) / path
    return path.resolve(strict=False)


def _default_log_file() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "CDE2" / "logs" / "gmat-bridge.log"
    return ROOT / "temp" / "logs" / "gmat-bridge.log"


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


def _require_loopback(host: str) -> None:
    try:
        address = ipaddress.ip_address(host.strip())
    except ValueError as exc:
        raise SystemExit("--host must be a numeric loopback address") from exc
    if not address.is_loopback:
        raise SystemExit("--host must be loopback-only; use 127.0.0.1")


def _load_token(env_name: str, token_file: Path) -> str:
    token = os.environ.get(env_name, "").strip() if env_name else ""
    if token:
        return _validate_token(token)
    try:
        token = token_file.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        token = ""
    except OSError as exc:
        raise SystemExit(f"could not read GMAT bridge token file {token_file}: {exc}") from exc
    if token:
        return _validate_token(token)
    raise SystemExit(
        f"GMAT bridge token is missing; set {env_name} or create {token_file} "
        "with scripts/start_gmat_bridge.ps1 so Windows applies a current-user-only ACL"
    )


def _validate_token(token: str) -> str:
    if len(token.encode("utf-8")) < 32 or "\r" in token or "\n" in token:
        raise SystemExit("GMAT bridge token must be a single line containing at least 32 bytes")
    return token


def _detect_source_revision() -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit("could not determine the GMAT worker source commit") from exc
    value = completed.stdout.strip()
    if completed.returncode != 0 or not value or len(value) > 128:
        raise SystemExit("could not determine the GMAT worker source commit")
    try:
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise SystemExit("could not verify that the GMAT worker checkout is clean")
    dirty = status.stdout.splitlines()
    if status.returncode != 0 or dirty:
        raise SystemExit(
            "GMAT worker checkout has source changes; commit/fetch a clean worker revision before starting"
        )
    return value


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
