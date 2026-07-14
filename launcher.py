"""Start the loopback-only CDE2 Web Operator."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from cde2_operator import run_operator


ROOT = Path(__file__).resolve().parent
DEFAULT_OPERATOR_PORT = 8787


def _operator_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be in the range 1..65535")
    return port


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Start the local CDE2 browser Operator on loopback only."
    )
    parser.add_argument(
        "--port",
        type=_operator_port,
        default=DEFAULT_OPERATOR_PORT,
        help=f"Operator HTTP port on 127.0.0.1 (default: {DEFAULT_OPERATOR_PORT}).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Start the Operator without opening the default browser.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_operator(ROOT, port=args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
