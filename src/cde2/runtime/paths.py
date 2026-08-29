"""Resolve the independent application, data, state, and artifact roots.

The installed runtime supplies these values explicitly.  Source-tree fallbacks
exist for direct development and tests, but runtime code never needs to infer a
Git checkout from its current working directory.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


APP_ROOT_ENV = "CDE2_APP_ROOT"
DATA_ROOT_ENV = "CDE2_DATA_ROOT"
STATE_ROOT_ENV = "CDE2_STATE_ROOT"
EXAMPLES_ROOT_ENV = "CDE2_EXAMPLES_ROOT"
ARTIFACT_ROOT_ENV = "CDE2_ARTIFACT_ROOT"
EPHEMERIS_ROOT_ENV = "CDE2_EPHEMERIS_ROOT"
TEMP_ROOT_ENV = "CDE2_TEMP_ROOT"


@dataclass(frozen=True, slots=True)
class RuntimePaths:
    app_root: Path
    data_root: Path
    temp_root: Path
    ephemeris_root: Path
    state_root: Path
    examples_root: Path
    artifact_root: Path


def _configured_path(name: str, fallback: Path, *, anchor: Path) -> Path:
    value = os.environ.get(name, "").strip()
    candidate = Path(value).expanduser() if value else fallback
    if not candidate.is_absolute():
        candidate = anchor / candidate
    return candidate.resolve(strict=False)


def _default_state_root() -> Path:
    configured = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(configured).expanduser() if configured else Path.home() / ".local" / "state"
    if not base.is_absolute():
        base = Path.home() / ".local" / "state"
    return base / "cde2" / "runtime"


def runtime_paths(anchor: Path | None = None) -> RuntimePaths:
    """Return normalized runtime roots using the public environment contract."""

    module_path = (anchor or Path(__file__)).resolve()
    # Both ``<repo>/src/cde2/runtime`` and
    # ``<payload>/python/cde2/runtime`` place their logical app root four
    # directory levels above this module file.
    inferred_app_root = module_path.parents[3]
    app_root = _configured_path(APP_ROOT_ENV, inferred_app_root, anchor=inferred_app_root)
    return RuntimePaths(
        app_root=app_root,
        data_root=_configured_path(DATA_ROOT_ENV, app_root / "data", anchor=app_root),
        temp_root=_configured_path(TEMP_ROOT_ENV, app_root / "temp", anchor=app_root),
        ephemeris_root=_configured_path(
            EPHEMERIS_ROOT_ENV,
            app_root / "third_party" / "ephemeris",
            anchor=app_root,
        ),
        state_root=_configured_path(STATE_ROOT_ENV, _default_state_root(), anchor=app_root),
        examples_root=_configured_path(EXAMPLES_ROOT_ENV, app_root / "examples", anchor=app_root),
        artifact_root=_configured_path(ARTIFACT_ROOT_ENV, app_root, anchor=app_root),
    )
