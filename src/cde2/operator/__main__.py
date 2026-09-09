"""Start the loopback-only CDE2 Web Operator."""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Sequence
from pathlib import Path

from cde2.operator import run_operator, stop_operator
from cde2.runtime.paths import runtime_paths


PATHS = runtime_paths()
ROOT = PATHS.app_root
DEFAULT_OPERATOR_PORT = 8787


def _operator_config_path() -> Path:
    configured = os.environ.get("CDE2_OPERATOR_CONFIG", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = PATHS.state_root / path
        return path.resolve(strict=False)
    return PATHS.state_root / "operator" / "config-v4.wsl.json"


def _operator_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be in the range 1..65535")
    return port


def _run_id(value: str) -> str:
    if value == "":
        return ""
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        raise argparse.ArgumentTypeError("run id must be 32 lowercase hexadecimal characters")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Start the local CDE2 browser Operator on loopback only."
    )
    parser.add_argument(
        "--port",
        type=_operator_port,
        default=None,
        help=(
            f"Operator HTTP port on 127.0.0.1 (start default: {DEFAULT_OPERATOR_PORT}); "
            "with --stop, require the persisted instance to use this port."
        ),
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Start the Operator without opening the default browser.",
    )
    parser.add_argument(
        "--run-id",
        type=_run_id,
        default="",
        help=argparse.SUPPRESS,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--start-demo",
        action="store_true",
        help="Start the Operator in the foreground and internally orchestrate the complete demo.",
    )
    mode.add_argument(
        "--stop",
        action="store_true",
        help="Authenticate the persisted instance for this project and request a clean shutdown.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.stop:
        return stop_operator(
            ROOT,
            config_path=_operator_config_path(),
            expected_port=args.port,
            expected_run_id=args.run_id,
        )
    port = args.port if args.port is not None else DEFAULT_OPERATOR_PORT
    return run_operator(
        ROOT,
        port=port,
        config_path=_operator_config_path(),
        open_browser=not args.no_browser,
        start_demo=args.start_demo,
        run_id=args.run_id,
        source_digest=os.environ.get("CDE2_SOURCE_DIGEST", "").strip().lower(),
        build_config=os.environ.get("CDE2_BUILD_CONFIG", "Release").strip(),
    )


if __name__ == "__main__":
    raise SystemExit(main())
