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
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path


_PERSONAL_CODEX_CONFIG_LINES = frozenset((
    'model_verbosity = "high"',
    'model_reasoning_summary = "auto"',
))
SOURCE_ROOT_ENV = "CDE2_SOURCE_ROOT"
RUNTIME_ROOT_ENV = "CDE2_RUNTIME_ROOT"
SOURCE_REVISION_ENV = "CDE2_SOURCE_REVISION_SNAPSHOT"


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

    requested_root = root.resolve()
    root, runtime_shadow = _authoritative_source_context(requested_root)
    revision = _live_git_source_revision(
        root,
        allow_personal_codex_config=allow_personal_codex_config,
    )
    if not runtime_shadow:
        return revision

    verification_revision = (
        revision
        if allow_personal_codex_config
        else _live_git_source_revision(root, allow_personal_codex_config=True)
    )
    manifest_valid, manifest_revision = _shadow_matches_manifest(requested_root, root)
    snapshot = os.environ.get(SOURCE_REVISION_ENV, "").strip() or manifest_revision
    if (
        not snapshot
        or verification_revision != snapshot
        or manifest_revision != snapshot
        or not manifest_valid
    ):
        commit, _state = source_revision_state(snapshot or verification_revision or revision)
        return f"{commit}-unknown-status" if commit else ""
    return revision


def _live_git_source_revision(
    root: Path,
    *,
    allow_personal_codex_config: bool,
) -> str:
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
    if str(root).startswith("/mnt/"):
        git = shutil.which("git.exe")
        wslpath = shutil.which("wslpath")
        if git is None or wslpath is None:
            raise OSError("Windows git.exe is unavailable from WSL")
        windows_root = subprocess.run(
            [wslpath, "-w", str(root)],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
        ).stdout.strip()
        return subprocess.run(
            [git, "-C", windows_root, *args],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
        ).stdout
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        timeout=10.0,
    ).stdout


def _authoritative_source_context(root: Path) -> tuple[Path, bool]:
    """Map an ext4 runtime mirror to its Windows-owned Git checkout."""

    requested = root.resolve()
    runtime_value = os.environ.get(RUNTIME_ROOT_ENV, "").strip()
    source_value = os.environ.get(SOURCE_ROOT_ENV, "").strip()
    if not runtime_value or not source_value:
        return requested, False
    try:
        runtime_root = Path(runtime_value).expanduser().resolve()
        source_root = Path(source_value).expanduser().resolve()
    except OSError:
        return requested, False
    return (source_root, True) if requested == runtime_root else (requested, False)


def _authoritative_source_root(root: Path) -> Path:
    """Backward-compatible helper returning only the authoritative root."""

    return _authoritative_source_context(root)[0]


def _shadow_matches_manifest(runtime_root: Path, source_root: Path) -> tuple[bool, str]:
    """Prove that the running shadow still matches its last managed sync."""

    manifest_path = runtime_root.parent / "source-manifest.json"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if payload.get("source") != str(source_root):
            return False, ""
        revision = payload.get("revision")
        files = payload.get("files")
        if not isinstance(revision, str) or not revision or not isinstance(files, dict):
            return False, ""
        for name, metadata in files.items():
            relative = Path(name)
            if (
                not isinstance(name, str)
                or relative.is_absolute()
                or ".." in relative.parts
            ):
                return False, revision
            if isinstance(metadata, list) and len(metadata) == 2:
                size, mtime_ns = metadata
                expected_digest = None
            elif isinstance(metadata, dict):
                size, mtime_ns = metadata.get("size"), metadata.get("mtimeNs")
                expected_digest = metadata.get("sha256")
            else:
                return False, revision
            if not isinstance(size, int) or not isinstance(mtime_ns, int):
                return False, revision
            if expected_digest is not None and (
                not isinstance(expected_digest, str) or len(expected_digest) != 64
            ):
                return False, revision
            path = runtime_root / relative
            if not path.is_file() or path.is_symlink():
                return False, revision
            stat = path.stat()
            if stat.st_size != size or stat.st_mtime_ns != mtime_ns:
                return False, revision
            if isinstance(expected_digest, str) and _sha256(path) != expected_digest:
                return False, revision
        for injected in ("sitecustomize.py", "usercustomize.py"):
            if injected not in files and (runtime_root / injected).exists():
                return False, revision
        return True, revision
    except (OSError, ValueError, json.JSONDecodeError):
        return False, ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
