"""Repository source-revision checks shared by WSL runtime clients.

The Windows worker and WSL runtime must execute the same committed source for
state-changing GMAT operations.  A revision therefore includes a ``-dirty``
marker whenever tracked or untracked source differs from ``HEAD``.  The WSL
checkout has one deliberately local exception: the two Codex UI preferences
in ``.codex/config.toml``.  They are ignored only when they are the *only*
insertions in that file; staging the file or changing any other line keeps the
checkout dirty.
"""

from __future__ import annotations

import difflib
import subprocess
from pathlib import Path


_PERSONAL_CODEX_CONFIG_LINES = frozenset((
    'model_verbosity = "high"',
    'model_reasoning_summary = "auto"',
))


def git_source_revision(
    root: Path,
    *,
    allow_personal_codex_config: bool = False,
) -> str:
    """Return ``HEAD``, ``HEAD-dirty``, or ``HEAD-unknown-status``.

    An empty string means that ``HEAD`` itself could not be resolved.  Unknown
    status is intentionally distinct from clean: callers must fail closed for
    state-changing operations when Git cannot prove the checkout is clean.
    """

    root = root.resolve()
    try:
        revision = _run_git(root, "rev-parse", "HEAD").strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    try:
        status = _run_git(
            root,
            "status",
            "--porcelain=v1",
            "--untracked-files=normal",
        ).splitlines()
    except (OSError, subprocess.SubprocessError):
        return f"{revision}-unknown-status" if revision else ""

    dirty = list(status)
    if allow_personal_codex_config and dirty:
        dirty = [
            line
            for line in dirty
            if not (
                line == " M .codex/config.toml"
                and _only_personal_codex_config_insertions(root)
            )
        ]
    return f"{revision}-dirty" if revision and dirty else revision


def source_revision_state(revision: str) -> tuple[str, str]:
    """Return ``(commit, state)`` where state is clean/dirty/unknown/missing."""

    value = str(revision or "").strip()
    if not value:
        return "", "missing"
    if value.endswith("-unknown-status"):
        return value[: -len("-unknown-status")], "unknown"
    if value.endswith("-dirty"):
        return value[: -len("-dirty")], "dirty"
    return value, "clean"


def _only_personal_codex_config_insertions(root: Path) -> bool:
    path = root / ".codex" / "config.toml"
    try:
        committed = _run_git(root, "show", "HEAD:.codex/config.toml")
        working = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return False

    committed_lines = committed.splitlines()
    working_lines = working.splitlines()
    inserted: list[str] = []
    matcher = difflib.SequenceMatcher(
        None,
        committed_lines,
        working_lines,
        autojunk=False,
    )
    for opcode, _a0, _a1, b0, b1 in matcher.get_opcodes():
        if opcode == "equal":
            continue
        if opcode != "insert":
            return False
        inserted.extend(working_lines[b0:b1])
    return (
        bool(inserted)
        and len(inserted) == len(set(inserted))
        and set(inserted).issubset(_PERSONAL_CODEX_CONFIG_LINES)
    )


def _run_git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        timeout=2.0,
    ).stdout
