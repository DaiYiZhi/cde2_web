#!/usr/bin/env python3
"""Deprecated compatibility launcher for the packaged GMAT bridge entry point."""

from __future__ import annotations

import multiprocessing
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from cde2.gmat_bridge.__main__ import main  # noqa: E402


if __name__ == "__main__":
    print(
        "[deprecated] tools/gmat/run_gmat_bridge.py is a compatibility launcher; "
        "use the root cde2.ps1 workflow or python -m cde2.gmat_bridge.",
        file=sys.stderr,
    )
    multiprocessing.freeze_support()
    raise SystemExit(main())
