#!/usr/bin/env python3
"""WSL developer entry point for the hybrid CDE2 workspace.

The authoritative source and Git checkout live on the Windows filesystem.
Linux commands synchronize portable source into a native-ext4 shadow workspace
before they build, test, package, or run project code.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


def _find_default_root() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "cde2.ps1").is_file() and (candidate / "src" / "cde2").is_dir():
            return candidate
    raise RuntimeError("could not locate the CDE2 source root from the build driver")


DEFAULT_ROOT = _find_default_root()
for import_root in (DEFAULT_ROOT, DEFAULT_ROOT / "src"):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))
from tools.build.source_digest import map_source_reads


WSL_ENV_NAME = "cde2-wsl"
WSL_STATE_ENV = "CDE2_WSL_STATE_ROOT"
WSL_CONDA_BASE_ENV = "CDE2_WSL_CONDA_BASE"
BUILD_CONFIG_ENV = "CDE2_BUILD_CONFIG"
SOURCE_ROOT_ENV = "CDE2_SOURCE_ROOT"
RUNTIME_ROOT_ENV = "CDE2_RUNTIME_ROOT"
SOURCE_REVISION_ENV = "CDE2_SOURCE_REVISION_SNAPSHOT"
SHARED_WINDOWS_FILESYSTEMS = frozenset(("9p", "drvfs", "fuseblk"))
WINDOWS_LOCAL_PATH = re.compile(r"^[A-Za-z]:[\\/]")
RELEASE_IDENTITY_FILE = "CDE2_RELEASE.json"
BUILD_MANIFEST_SCHEMA = 3
SOURCE_EXCLUDED_DIRECTORIES = frozenset((
    ".claude",
    ".codex",
    ".git",
    ".conda",
    ".venv",
    ".vscode",
    ".worktrees",
    "node_modules",
    "__pycache__",
))
TEMP_EXCLUDED_DIRECTORIES = frozenset((
    "artifacts",
    "bin",
    "build",
    "ephemeris-tests",
    "logs",
    "package-stage",
    "operator",
    "pycache",
    "streams",
    "test-output",
    "vite-cache",
))
NATIVE_SOURCE_SUFFIXES = frozenset((
    ".a",
    ".dll",
    ".dylib",
    ".exe",
    ".exp",
    ".idb",
    ".ilk",
    ".lib",
    ".o",
    ".obj",
    ".pdb",
    ".pyc",
    ".pyd",
    ".so",
    ".tlog",
))
MUTABLE_RUNTIME_SEEDS = (
    Path("temp/operator/config-v1.json"),
    Path("temp/operator/config-v2.wsl.json"),
    Path("temp/operator/config-v3.wsl.json"),
    Path("temp/operator/config-v4.wsl.json"),
)
LEGACY_OPERATOR_MIGRATION_MARKER = "legacy-operator-config-migration-v1.json"
INSTALLED_OPERATOR_MIGRATION_MARKER = "operator/source-config-migration-v1.json"
BUILD_CONFIGS = ("Debug", "Release", "Distribution")
QUICK_TESTS = (
    "tests/native/test_binary_protocol.py",
    "tests/unit/test_time_basis.py",
    "tests/unit/test_runtime_timing.py",
    "tests/contract/test_maneuver_protocol.py",
    "tests/integration/test_maneuver_runtime.py",
    "tests/unit/test_native_maneuvers.py",
    "tests/unit/test_rebound_ephemeris.py",
    "tests/contract/test_source_revision.py",
)
DISCOVERED_TEST_PATTERNS = (
    "tests/contract/test_operator_*.py",
    "tests/integration/test_operator_*.py",
)
FIRST_PARTY_PYTEST_EXCLUSIONS = frozenset((
    # command_check already runs this script in the same high-level command.
    "test_build_configuration.py",
    # This is an explicit no-skip native executable gate below.
    "test_e2e_tcp.py",
))


@dataclass(frozen=True, slots=True)
class PreparedWorkspace:
    root: Path
    source_identity: dict[str, object]
    shadow_verified: bool = True


@contextmanager
def _timed_phase(name: str):
    started = time.perf_counter()
    print(f"[verify] phase={name} state=begin", flush=True)
    try:
        yield
    except Exception:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        print(f"[verify] phase={name} state=failed elapsed_ms={elapsed_ms}", flush=True)
        raise
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    print(f"[verify] phase={name} state=passed elapsed_ms={elapsed_ms}", flush=True)


class DevError(RuntimeError):
    """A user-actionable developer command failure."""


def default_build_config() -> str:
    configured = os.environ.get(BUILD_CONFIG_ENV, "Release").strip()
    return configured if configured in BUILD_CONFIGS else "Release"


def _xdg_state_home() -> Path:
    configured = os.environ.get("XDG_STATE_HOME", "").strip()
    path = Path(configured).expanduser() if configured else Path.home() / ".local" / "state"
    if not path.is_absolute():
        raise DevError(f"XDG_STATE_HOME must be an absolute WSL path: {path}")
    return path.resolve()


def _xdg_data_home() -> Path:
    configured = os.environ.get("XDG_DATA_HOME", "").strip()
    path = Path(configured).expanduser() if configured else Path.home() / ".local" / "share"
    if not path.is_absolute():
        raise DevError(f"XDG_DATA_HOME must be an absolute WSL path: {path}")
    return path.resolve()


def wsl_install_root() -> Path:
    configured = os.environ.get("CDE2_WSL_INSTALL_ROOT", "").strip()
    path = Path(configured).expanduser() if configured else _xdg_data_home() / "cde2" / "installations"
    if not path.is_absolute():
        raise DevError(f"CDE2_WSL_INSTALL_ROOT must be an absolute WSL path: {path}")
    return path.resolve()


def installed_state_root(source_root: Path | None = None) -> Path:
    """Return the native, per-checkout mutable state for installed runtimes."""

    return (wsl_state_root(source_root) / "installed-runtime").resolve()


def _source_path_key(source_root: Path) -> str:
    resolved = source_root.resolve()
    normalized = str(resolved)
    wslpath = shutil.which("wslpath") if platform.system() == "Linux" else None
    if wslpath is not None:
        try:
            converted = subprocess.run(
                [wslpath, "-w", str(resolved)],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="strict",
                timeout=10,
            ).stdout.strip()
            if WINDOWS_LOCAL_PATH.match(converted):
                normalized = converted
        except (OSError, subprocess.SubprocessError):
            pass
    normalized = normalized.replace("\\", "/").rstrip("/").casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def default_wsl_state_root(source_root: Path) -> Path:
    """Return a checkout-specific native-state path under XDG state."""

    return _xdg_state_home() / "cde2_web" / _source_path_key(source_root)


def wsl_state_root(source_root: Path | None = None) -> Path:
    """Return the native-Linux state root used by the hybrid workspace."""

    raw = os.environ.get(WSL_STATE_ENV, "").strip()
    path = Path(raw).expanduser() if raw else default_wsl_state_root(source_root or DEFAULT_ROOT)
    if not path.is_absolute():
        raise DevError(f"{WSL_STATE_ENV} must be an absolute WSL path: {path}")
    return path.resolve()


def wsl_workspace_root(source_root: Path | None = None) -> Path:
    return wsl_state_root(source_root) / "workspace"


def _same_source_root(first: Path, second: Path) -> bool:
    """Recognize an existing directory through Windows/DrvFS case aliases."""

    try:
        first = first.resolve()
        second = second.resolve()
        # Linux resolve() preserves the caller's casing on DrvFS. Ask the
        # filesystem before accepting another spelling; casefold() alone
        # would also merge distinct roots on a case-sensitive filesystem.
        return first == second or first.samefile(second)
    except (OSError, ValueError, RuntimeError):
        return False


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _source_file_allowed(relative: Path) -> bool:
    parts = relative.parts
    if not parts:
        return False
    if any(part in SOURCE_EXCLUDED_DIRECTORIES for part in parts):
        return False
    if parts[0] in {"build", "dist", "out"}:
        return False
    if parts[0] == "temp" and len(parts) > 1 and parts[1] in TEMP_EXCLUDED_DIRECTORIES:
        return False
    if relative.suffix.lower() in NATIVE_SOURCE_SUFFIXES:
        return False
    if relative.name.endswith(".lastbuildstate"):
        return False
    return True


def _source_snapshot_records(
    root: Path,
    identity: dict[str, object] | None = None,
    *,
    validate_source_paths: bool = True,
) -> tuple[dict[str, object], list[tuple[Path, dict[str, object]]]]:
    root = root.resolve()
    if identity is None:
        identity = _portable_source_identity(root, include_files=True)
    digest = identity.get("contentDigest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise DevError("portable source identity has no valid content digest")
    identity_root = identity.get("root")
    if identity.get("kind") in {"git", "release"} and (
        not isinstance(identity_root, str) or not _same_source_root(Path(identity_root), root)
    ):
        raise DevError("portable source identity belongs to a different source root")
    records = identity.get("files")
    if not isinstance(records, list):
        raise DevError("portable source identity did not return its exact files list")
    selected: list[tuple[Path, dict[str, object]]] = []
    digest_records: list[tuple[str, str]] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("path"), str):
            raise DevError("portable source identity contains an invalid file record")
        relative = Path(str(record["path"]))
        key = relative.as_posix()
        size = record.get("size")
        expected_hash = record.get("sha256")
        if relative.is_absolute() or ".." in relative.parts or key in seen:
            raise DevError(f"portable source identity contains an unsafe path: {relative}")
        if not isinstance(size, int) or isinstance(size, bool) or size < -1:
            raise DevError(f"portable source identity contains an invalid size for {relative}")
        if (
            not isinstance(expected_hash, str)
            or len(expected_hash) != 64
            or any(character not in "0123456789abcdef" for character in expected_hash)
        ):
            raise DevError(f"portable source identity contains an invalid digest for {relative}")
        seen.add(key)
        digest_records.append((key, expected_hash))
        if size == -1:
            continue
        path = root / relative
        if validate_source_paths and (not path.is_file() or path.is_symlink()):
            raise DevError(f"source identity file is missing or unsafe: {path}")
        selected.append((path, record))
    snapshot_digest = hashlib.sha256()
    for key, expected_hash in sorted(digest_records, key=lambda item: item[0].encode("utf-8")):
        snapshot_digest.update(key.encode("utf-8"))
        snapshot_digest.update(b"\0")
        snapshot_digest.update(expected_hash.encode("ascii"))
        snapshot_digest.update(b"\0")
    if snapshot_digest.hexdigest() != digest:
        raise DevError("portable source identity file records do not match its content digest")
    return identity, selected


def _source_files(root: Path) -> list[Path]:
    _identity, records = _source_snapshot_records(root)
    return [path for path, _record in records]


def _normalize_sync_metadata(value: object) -> dict[str, int | str] | None:
    if (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(item, int) for item in value)
    ):
        return {"size": value[0], "mtimeNs": value[1]}
    if not isinstance(value, dict):
        return None
    size = value.get("size")
    mtime_ns = value.get("mtimeNs")
    digest = value.get("sha256")
    if not isinstance(size, int) or not isinstance(mtime_ns, int):
        return None
    if digest is not None and (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
    ):
        return None
    metadata: dict[str, int | str] = {"size": size, "mtimeNs": mtime_ns}
    if digest is not None:
        metadata["sha256"] = digest
    return metadata


def _read_sync_manifest(path: Path) -> tuple[str, dict[str, dict[str, int | str]], str]:
    if not path.exists():
        return "", {}, ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        source = payload.get("source")
        files = payload.get("files")
        revision = payload.get("revision", "")
        if (
            not isinstance(source, str)
            or not isinstance(files, dict)
            or not isinstance(revision, str)
        ):
            raise ValueError("invalid manifest envelope")
        parsed: dict[str, dict[str, int | str]] = {}
        for name, metadata in files.items():
            relative = Path(name)
            normalized = _normalize_sync_metadata(metadata)
            if (
                isinstance(name, str)
                and not relative.is_absolute()
                and ".." not in relative.parts
                and normalized is not None
            ):
                parsed[name] = normalized
            else:
                raise ValueError(f"invalid manifest entry: {name!r}")
        return source, parsed, revision
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise DevError(
            f"the WSL source manifest is invalid: {path}; "
            "use a fresh CDE2_WSL_STATE_ROOT or repair the manifest after reviewing the shadow"
        ) from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _release_identity(root: Path) -> tuple[str, str] | None:
    """Read a portable source identity when a release tree has no .git."""

    path = root / RELEASE_IDENTITY_FILE
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DevError(f"invalid {RELEASE_IDENTITY_FILE}: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise DevError(f"{RELEASE_IDENTITY_FILE} must contain a JSON object: {path}")

    candidates: list[object] = [
        payload.get("sourceRevision"),
        payload.get("source_revision"),
        payload.get("revision"),
        payload.get("commit"),
        payload.get("tag"),
        payload.get("identity"),
        payload.get("version"),
    ]
    for section_name in ("source", "release", "build"):
        section = payload.get(section_name)
        if isinstance(section, dict):
            candidates.extend(
                section.get(name)
                for name in ("sourceRevision", "revision", "commit", "tag", "identity", "version")
            )
    identity = next(
        (value.strip() for value in candidates if isinstance(value, str) and value.strip()),
        "",
    )
    if not identity:
        raise DevError(
            f"{RELEASE_IDENTITY_FILE} does not contain a source identity; "
            "expected sourceRevision, revision, commit, tag, identity, or version"
        )
    descriptor_digest = _sha256(path)
    return f"release:{identity}:{descriptor_digest[:16]}", str(path)


def _source_revision(root: Path) -> tuple[str, str]:
    """Return a Git revision or the checked release descriptor identity."""

    from cde2.runtime.source_revision import git_source_revision

    revision = git_source_revision(root)
    if revision:
        return revision, "Windows Git"
    release = _release_identity(root)
    if release is not None:
        return release
    return "", "neither Windows Git nor CDE2_RELEASE.json supplied an identity"


def _portable_source_identity(root: Path, *, include_files: bool = False) -> dict[str, object]:
    """Use the shared Windows/WSL source-digest contract."""

    try:
        from tools.build.source_digest import source_identity

        payload = source_identity(root, include_files=include_files)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot compute portable source identity for {root}: {exc}") from exc
    digest = payload.get("contentDigest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise DevError(f"portable source identity has no valid contentDigest: {root}")
    return payload


def _portable_runtime_identity(
    root: Path,
    *,
    include_files: bool = False,
    source_identity: dict[str, object] | None = None,
) -> dict[str, object]:
    try:
        from tools.build.source_digest import runtime_identity, runtime_identity_from_source

        payload = (
            runtime_identity_from_source(source_identity, include_files=include_files)
            if source_identity is not None
            else runtime_identity(root, include_files=include_files)
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot compute portable runtime identity for {root}: {exc}") from exc
    digest = payload.get("contentDigest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise DevError(f"portable runtime identity has no valid contentDigest: {root}")
    return payload


def _synchronized_source_identity(
    source_root: Path,
    runtime_root: Path,
    source_identity: dict[str, object] | None = None,
) -> dict[str, object]:
    """Prove every source-digest input is identical in the execution shadow."""

    payload, records = _source_snapshot_records(source_root, source_identity)
    raw_records = payload.get("files")
    if not isinstance(raw_records, list):
        raise DevError("portable source identity did not return file records")
    for record in raw_records:
        if isinstance(record, dict) and record.get("size") == -1:
            relative = Path(str(record["path"]))
            destination = runtime_root / relative
            if destination.exists():
                raise DevError(f"deleted source path remains in the runtime shadow: {destination}")
    for _source, record in records:
        relative = Path(str(record["path"]))
        expected_hash = record.get("sha256")
        destination = runtime_root / relative
        if not destination.is_file() or destination.is_symlink() or _sha256(destination) != expected_hash:
            raise DevError(
                f"runtime shadow does not match source-digest input {relative}; rerun after source synchronization"
            )
    portable = dict(payload)
    portable.pop("files", None)
    return portable


def _portable_identity_from_snapshot(
    source_root: Path,
    source_identity: dict[str, object],
) -> dict[str, object]:
    # A successful synchronization already checked every source path and
    # proved the shadow bytes against this exact snapshot.  Revalidate the
    # snapshot structure here without issuing another cross-DrvFS stat for
    # every Windows source file.
    payload, _records = _source_snapshot_records(
        source_root,
        source_identity,
        validate_source_paths=False,
    )
    portable = dict(payload)
    portable.pop("files", None)
    return portable


def _content_digest(root: Path, files: Sequence[Path] | None = None) -> str:
    """Hash portable source paths and bytes into a stable content identity."""

    digest = hashlib.sha256()
    selected = list(files) if files is not None else _source_files(root)
    for path in sorted(selected, key=lambda value: value.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(relative)
        digest.update(b"\0")
        digest.update(_sha256(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _managed_shadow_files(runtime_root: Path) -> list[Path]:
    manifest_path = runtime_root.parent / "source-manifest.json"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = payload["files"]
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot read synchronized source manifest: {manifest_path}") from exc
    if not isinstance(entries, dict):
        raise DevError(f"invalid synchronized source manifest: {manifest_path}")
    files: list[Path] = []
    for name in sorted(entries):
        relative = Path(name)
        if not isinstance(name, str) or relative.is_absolute() or ".." in relative.parts:
            raise DevError(f"invalid synchronized source path in {manifest_path}: {name!r}")
        path = runtime_root / relative
        if not path.is_file() or path.is_symlink():
            raise DevError(f"synchronized source file is missing or unsafe: {path}")
        files.append(path)
    return files


def _artifact_file(path: Path, root: Path) -> dict[str, int | str]:
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": _sha256(path),
        "size": path.stat().st_size,
    }


def _directory_artifact(path: Path, root: Path) -> dict[str, object]:
    files = [candidate for candidate in path.rglob("*") if candidate.is_file()]
    entries = [_artifact_file(candidate, root) for candidate in sorted(files)]
    digest = hashlib.sha256(b"cde2-directory-artifact-v1\0")
    for entry in entries:
        relative = str(entry["path"]).encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(bytes.fromhex(str(entry["sha256"])))
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": digest.hexdigest(),
        "files": entries,
    }


def _regular_source_stat(source: Path) -> os.stat_result:
    try:
        info = source.lstat()
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise DevError(f"source identity file is missing: {source}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise DevError(f"source identity file is not a regular file: {source}")
    return info


def _destination_matches(destination: Path, metadata: dict[str, int | str]) -> bool:
    if not destination.is_file() or destination.is_symlink():
        return False
    stat = destination.stat()
    if stat.st_size != metadata["size"] or stat.st_mtime_ns != metadata["mtimeNs"]:
        return False
    expected_digest = metadata.get("sha256")
    return not isinstance(expected_digest, str) or _sha256(destination) == expected_digest


def _assert_source_snapshot_stable(
    source_root: Path,
    source_identity: dict[str, object],
    source_by_key: dict[str, Path],
    metadata_by_key: dict[str, dict[str, int | str]],
) -> None:
    """Reject ordinary source/file-set races without rereading file contents."""

    observed = map_source_reads(_regular_source_stat, source_by_key.values())
    for (key, source), info in zip(source_by_key.items(), observed, strict=True):
        expected = metadata_by_key[key]
        if info.st_size != expected["size"] or info.st_mtime_ns != expected["mtimeNs"]:
            raise DevError(f"source changed while its WSL snapshot was being synchronized: {source}")

    if source_identity.get("kind") not in {"git", "release"}:
        return
    try:
        from tools.build.source_digest import source_paths

        live_paths = source_paths(source_root)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot recheck the synchronized source path set: {exc}") from exc
    records = source_identity.get("files")
    if not isinstance(records, list):
        raise DevError("portable source identity did not return file records")
    snapshot_paths = sorted([
        str(record["path"])
        for record in records
        if isinstance(record, dict) and isinstance(record.get("path"), str)
    ], key=lambda value: value.encode("utf-8"))
    if live_paths != snapshot_paths:
        raise DevError("the Windows source file set changed while it was being synchronized; rerun the command")


def _prune_empty_parents(path: Path, workspace: Path) -> None:
    current = path
    while current != workspace:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


def _ensure_workspace_parent(workspace: Path, relative_parent: Path, *, create: bool) -> bool:
    """Reject shadow path escapes and optionally create real parent directories."""

    if workspace.is_symlink() or not workspace.is_dir():
        raise DevError(f"the WSL shadow workspace is not a real directory: {workspace}")
    current = workspace
    for part in relative_parent.parts:
        if part in ("", "."):
            continue
        current = current / part
        if current.is_symlink():
            raise DevError(f"managed WSL shadow path contains a symbolic-link parent: {current}")
        if current.exists():
            if not current.is_dir():
                raise DevError(f"managed WSL shadow parent is not a directory: {current}")
        elif create:
            current.mkdir()
        else:
            return False
    return True


def _atomic_copy_source(
    source: Path,
    destination: Path,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> None:
    """Replace a managed leaf without ever following a destination symlink."""

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".cde2-sync-",
        dir=destination.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        shutil.copy2(source, temporary, follow_symlinks=False)
        if expected_size is not None and temporary.stat().st_size != expected_size:
            raise DevError(f"source changed while it was copied into the WSL shadow: {source}")
        if expected_sha256 is not None and _sha256(temporary) != expected_sha256:
            raise DevError(f"source changed while it was copied into the WSL shadow: {source}")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _seed_mutable_runtime_files(source_root: Path, workspace: Path) -> int:
    seeded = 0
    for relative in MUTABLE_RUNTIME_SEEDS:
        source = source_root / relative
        destination = workspace / relative
        _ensure_workspace_parent(workspace, relative.parent, create=True)
        if destination.is_symlink():
            raise DevError(f"mutable WSL runtime seed cannot be a symbolic link: {destination}")
        if source.is_file() and not destination.exists():
            _atomic_copy_source(source, destination)
            seeded += 1
    return seeded


def _migrate_legacy_operator_config_once(
    source_root: Path,
    state_root: Path,
    workspace: Path,
) -> None:
    """Copy matching legacy Operator state into a checkout-specific state once.

    The pre-cutover default placed ``workspace`` directly under
    ``$XDG_STATE_HOME/cde2_web``.  New defaults add a source-path hash below
    that directory.  Only the mutable v2 Operator config is copied; neither the
    old shadow nor any build/dependency state is moved or deleted.
    """

    marker = state_root / LEGACY_OPERATOR_MIGRATION_MARKER
    if marker.exists():
        return
    legacy_root = _xdg_state_home() / "cde2_web"
    outcome = "legacy-state-not-applicable"
    copied_from = ""
    if legacy_root.resolve() != state_root.resolve():
        legacy_manifest = legacy_root / "source-manifest.json"
        legacy_config = legacy_root / "workspace" / "temp" / "operator" / "config-v2.wsl.json"
        try:
            old_source, _old_files, _old_revision = _read_sync_manifest(legacy_manifest)
            source_matches = bool(old_source) and _same_source_root(Path(old_source), source_root)
        except (DevError, OSError):
            source_matches = False
            outcome = "legacy-manifest-invalid"
        if source_matches and legacy_config.is_file() and not legacy_config.is_symlink():
            destination = workspace / "temp" / "operator" / "config-v2.wsl.json"
            _ensure_workspace_parent(workspace, destination.relative_to(workspace).parent, create=True)
            if not destination.exists():
                _atomic_copy_source(legacy_config, destination)
                outcome = "copied"
                copied_from = str(legacy_config)
                print(
                    f"[dev] migrated matching legacy Operator config once: {legacy_config} -> {destination}",
                    flush=True,
                )
            else:
                outcome = "destination-already-exists"
        elif source_matches:
            outcome = "matching-legacy-config-not-found"
        elif outcome != "legacy-manifest-invalid":
            outcome = "legacy-source-mismatch"
    _write_json_atomic(
        marker,
        {
            "schemaVersion": 1,
            "outcome": outcome,
            "sourceRoot": str(source_root.resolve()),
            "copiedFrom": copied_from,
        },
    )


def _seed_installed_operator_config_once(root: Path, source_root: Path) -> None:
    """Seed installed state from shadow config without changing legacy files."""

    state = installed_state_root(source_root)
    marker = state / INSTALLED_OPERATOR_MIGRATION_MARKER
    if marker.exists():
        return
    names = ("config-v4.wsl.json", "config-v3.wsl.json", "config-v2.wsl.json", "config-v1.json")
    source = next((root / "temp/operator" / name for name in names
                   if (root / "temp/operator" / name).is_file()), root / "temp/operator" / names[0])
    target = state / "operator" / source.name
    outcome = "source-config-not-found"
    copied_from = ""
    if state.is_symlink() or target.parent.is_symlink():
        raise DevError(f"installed runtime state may not be a symbolic link: {state}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if any((target.parent / name).exists() for name in names):
        outcome = "destination-already-exists"
    elif source.is_file() and not source.is_symlink():
        _atomic_copy_source(source, target)
        outcome = "copied"
        copied_from = str(source)
        print(f"[runtime] seeded Operator config: {source} -> {target}", flush=True)
    _write_json_atomic(
        marker,
        {
            "schemaVersion": 1,
            "outcome": outcome,
            "sourceRoot": str(source_root.resolve()),
            "copiedFrom": copied_from,
        },
    )


@contextmanager
def _wsl_sync_lock(state_root: Path):
    """Serialize shadow updates across independent Windows/WSL launchers."""

    try:
        import fcntl
    except ImportError as exc:  # pragma: no cover - guarded by WSL entry points
        raise DevError("the WSL shadow sync lock requires Linux fcntl support") from exc

    state_root.mkdir(parents=True, exist_ok=True)
    lock_path = state_root / "sync.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def sync_wsl_workspace(
    source_root: Path,
    state_root: Path | None = None,
    *,
    source_revision: str = "",
    source_identity: dict[str, object] | None = None,
    _lock_held: bool = False,
) -> Path:
    """Incrementally mirror portable source into the native WSL state tree.

    The manifest records only files copied from the Windows source tree.  This
    lets later syncs remove deleted source files without deleting Linux-only
    dependencies and build products that share the shadow workspace.
    """

    source_root = source_root.resolve()
    state_root = (state_root or wsl_state_root(source_root)).resolve()
    if _is_relative_to(state_root, source_root) or _is_relative_to(source_root, state_root):
        raise DevError("the WSL state root and Windows source root must not contain one another")
    state_root.mkdir(parents=True, exist_ok=True)
    if not _lock_held:
        with _wsl_sync_lock(state_root):
            return sync_wsl_workspace(
                source_root,
                state_root,
                source_revision=source_revision,
                source_identity=source_identity,
                _lock_held=True,
            )
    workspace = state_root / "workspace"
    if workspace.is_symlink():
        raise DevError(f"the WSL shadow workspace cannot be a symbolic link: {workspace}")
    workspace.mkdir(parents=True, exist_ok=True)
    if not workspace.is_dir():
        raise DevError(f"the WSL shadow workspace is not a directory: {workspace}")
    _migrate_legacy_operator_config_once(source_root, state_root, workspace)
    manifest_path = state_root / "source-manifest.json"
    old_source, old_files, old_revision = _read_sync_manifest(manifest_path)
    if old_source and not _same_source_root(Path(old_source), source_root):
        raise DevError(
            f"the WSL shadow belongs to a different source root: {old_source}; "
            f"refusing to merge it with {source_root}"
        )

    # Operator configuration is a source seed, then WSL-owned mutable state.
    # Preserve it when upgrading a manifest that previously managed the files.
    for relative in MUTABLE_RUNTIME_SEEDS:
        old_files.pop(relative.as_posix(), None)

    source_identity, source_records = _source_snapshot_records(
        source_root, source_identity, validate_source_paths=False,
    )
    new_files: dict[str, dict[str, int | str]] = {}
    source_by_key: dict[str, Path] = {}
    record_by_key: dict[str, dict[str, object]] = {}
    observed = map_source_reads(_regular_source_stat, (path for path, _ in source_records))
    for (source, record), info in zip(source_records, observed, strict=True):
        if info.st_size != record["size"]:
            raise DevError(f"source changed while its WSL snapshot was being prepared: {source}")
        key = source.relative_to(source_root).as_posix()
        new_files[key] = {
            "size": info.st_size,
            "mtimeNs": info.st_mtime_ns,
            "sha256": str(record["sha256"]),
        }
        source_by_key[key] = source
        record_by_key[key] = record

    removed = 0
    for key in sorted(set(old_files) - set(new_files), key=lambda value: value.count("/"), reverse=True):
        relative = Path(key)
        if not _ensure_workspace_parent(workspace, relative.parent, create=False):
            continue
        destination = workspace / relative
        if destination.is_file() or destination.is_symlink():
            destination.unlink()
            _prune_empty_parents(destination.parent, workspace)
            removed += 1
        elif destination.is_dir():
            try:
                destination.rmdir()
            except OSError as exc:
                raise DevError(
                    f"stale managed WSL shadow path became a non-empty directory: {destination}; "
                    "use a fresh CDE2_WSL_STATE_ROOT"
                ) from exc
            _prune_empty_parents(destination.parent, workspace)
            removed += 1

    raw_records = source_identity.get("files")
    if not isinstance(raw_records, list):
        raise DevError("portable source identity did not return file records")
    for record in raw_records:
        if not isinstance(record, dict) or record.get("size") != -1:
            continue
        relative = Path(str(record["path"]))
        if _ensure_workspace_parent(workspace, relative.parent, create=False):
            destination = workspace / relative
            if destination.exists():
                raise DevError(f"deleted source path remains in the runtime shadow: {destination}")

    copied = 0
    unchanged = 0
    repaired = 0
    for key, source in source_by_key.items():
        relative = Path(key)
        metadata = new_files[key]
        destination = workspace / relative
        _ensure_workspace_parent(workspace, relative.parent, create=True)
        if old_files.get(key) == metadata and _destination_matches(destination, metadata):
            unchanged += 1
            continue
        if destination.is_dir() and not destination.is_symlink():
            try:
                destination.rmdir()
            except OSError as exc:
                raise DevError(
                    f"managed source changed from a directory to a file but the shadow directory "
                    f"is not empty: {destination}; use a fresh CDE2_WSL_STATE_ROOT"
                ) from exc
        record = record_by_key[key]
        _atomic_copy_source(
            source,
            destination,
            expected_size=int(record["size"]),
            expected_sha256=str(record["sha256"]),
        )
        copied += 1
        if old_files.get(key) == metadata:
            repaired += 1

    seeded = _seed_mutable_runtime_files(source_root, workspace)
    _assert_source_snapshot_stable(source_root, source_identity, source_by_key, new_files)

    temporary = manifest_path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "source": str(source_root),
                "revision": source_revision or old_revision,
                "files": new_files,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, manifest_path)
    print(
        f"[dev] WSL shadow workspace: {workspace} "
        f"({copied} copied, {unchanged} unchanged, {removed} removed, "
        f"{repaired} repaired, {seeded} seeded)",
        flush=True,
    )
    return workspace


def _display_command(argv: Sequence[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(list(argv))
    return shlex.join(argv)


def run_checked(
    argv: Sequence[str | os.PathLike[str]],
    *,
    root: Path = DEFAULT_ROOT,
    label: str | None = None,
    env: dict[str, str] | None = None,
) -> None:
    command = [os.fspath(value) for value in argv]
    child_env = (env or os.environ).copy()
    if platform.system() == "Linux":
        native_temp = root / "temp" / "build" / "linux" / "tmp"
        native_temp.mkdir(parents=True, exist_ok=True)
        for name in ("TMPDIR", "TEMP", "TMP"):
            child_env[name] = str(native_temp)
    print(f"[dev] {label or command[0]}: {_display_command(command)}", flush=True)
    subprocess.run(command, cwd=root, env=child_env, check=True)


def _tool(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise DevError(f"required tool was not found on PATH: {name}")
    return executable


def _npm() -> str:
    # ``_require_wsl_toolchain`` has already constrained PATH to the active
    # Linux Conda prefix before any public command reaches this helper.
    return _tool("npm")


def jolt_build_dir(root: Path, config: str) -> Path:
    # Keep the post-migration source layout isolated from pre-v2 CMake caches;
    # CMake refuses to reuse a cache generated from the old vendor path.
    return root / "temp" / "build" / "linux" / "jolt-consumer-layout-v2" / config


def _jolt_candidates(root: Path, config: str) -> tuple[Path, ...]:
    build_dir = jolt_build_dir(root, config)
    candidates = (
        build_dir / config / "JoltConsumer",
        build_dir / "JoltConsumer",
    )
    return tuple(dict.fromkeys(candidates))


def build_jolt(root: Path, config: str, jobs: int | None = None) -> Path:
    source_dir = root / "third_party" / "jolt" / "Build"
    consumer_dir = root / "src" / "native" / "jolt_consumer"
    if not source_dir.is_dir():
        raise DevError(f"Jolt CMake source directory was not found: {source_dir}")
    if not (consumer_dir / "JoltConsumer.cmake").is_file():
        raise DevError(f"first-party JoltConsumer source directory was not found: {consumer_dir}")

    cmake = _tool("cmake")
    build_dir = jolt_build_dir(root, config)
    build_dir.mkdir(parents=True, exist_ok=True)
    configure = [
        cmake,
        "-S",
        str(source_dir),
        "-B",
        str(build_dir),
        f"-DCMAKE_BUILD_TYPE={config}",
        "-DJPH_USE_DX12=OFF",
        "-DJPH_USE_VK=OFF",
        "-DJPH_USE_CPU_COMPUTE=OFF",
        "-DCPP_EXCEPTIONS_ENABLED=ON",
        "-DDOUBLE_PRECISION=ON",
        "-DTARGET_UNIT_TESTS=OFF",
        "-DTARGET_HELLO_WORLD=OFF",
        "-DTARGET_PERFORMANCE_TEST=OFF",
        "-DTARGET_JOLT_CONSUMER=ON",
        "-DTARGET_SAMPLES=OFF",
        "-DTARGET_VIEWER=OFF",
        f"-DCDE2_JOLT_CONSUMER_ROOT={consumer_dir}",
    ]
    # The WSL Conda environment supplies Ninja. Reuse an existing generator if
    # the build tree was already configured; otherwise select Ninja explicitly
    # so the Linux setup does not depend on a system make package.
    if not (build_dir / "CMakeCache.txt").exists():
        configure.extend(("-G", "Ninja"))
    run_checked(configure, root=root, label="configure JoltConsumer")

    build = [cmake, "--build", str(build_dir), "--target", "JoltConsumer", "--config", config, "--parallel"]
    if jobs is not None:
        build.append(str(jobs))
    run_checked(build, root=root, label="build JoltConsumer")

    built = next((path for path in _jolt_candidates(root, config) if path.is_file()), None)
    if built is None:
        expected = ", ".join(str(path) for path in _jolt_candidates(root, config))
        raise DevError(f"JoltConsumer was not produced; checked: {expected}")
    print(f"[dev] JoltConsumer: {built}")
    return built


def _first_party_python_sources(root: Path) -> list[Path]:
    sources = list((root / "src" / "cde2").rglob("*.py"))
    for tool_root in (root / "tools" / "build", root / "tools" / "runtime", root / "tools" / "release"):
        if tool_root.is_dir():
            sources.extend(tool_root.rglob("*.py"))
    return sorted(set(path.resolve() for path in sources if path.is_file()))


def flight_build_dir(root: Path, config: str) -> Path:
    return root / "temp" / "build" / "linux" / "flight-core-v1" / config


def build_flight_core(root: Path, config: str) -> Path:
    directory = flight_build_dir(root, config)
    cmake = _tool("cmake")
    run_checked([cmake, "-S", str(root / "src/native/jolt_consumer/flight_core"),
                 "-B", str(directory), "-G", "Ninja", f"-DCMAKE_BUILD_TYPE={config}"],
                root=root, label="configure C++ flight core")
    run_checked([cmake, "--build", str(directory), "--target", "cde2_flight_core", "--parallel"],
                root=root, label="build C++ flight core")
    result = directory / "libcde2_flight_core.so"
    if not result.is_file():
        raise DevError(f"C++ flight core was not produced: {result}")
    return result


def sim_core_build_dir(root: Path, config: str, version: str) -> Path:
    return root / "temp/build/linux/sim-core" / config / version


def build_sim_core(root: Path, config: str, version: str) -> Path:
    directory = sim_core_build_dir(root, config, version)
    cmake = _tool("cmake")
    run_checked([cmake, "-S", str(root / "src/native/sim_core"), "-B", str(directory),
                 "-G", "Ninja", f"-DCMAKE_BUILD_TYPE={config}", "-DCDE2_SIM_BUILD_TESTS=ON"],
                root=root, label="configure sim_core")
    run_checked([cmake, "--build", str(directory), "--parallel"], root=root, label="build sim_core")
    return directory / "libcde2_sim_core.so"


def _dev_env(root: Path, config: str, *, jolt: Path | None = None) -> dict[str, str]:
    env = os.environ.copy()
    pycache = root / "temp" / "pycache"
    pycache.mkdir(parents=True, exist_ok=True)
    env["PYTHONPYCACHEPREFIX"] = str(pycache)
    consumer = jolt
    if consumer is not None and consumer.is_file():
        env["CDE2_JOLT_CONSUMER"] = str(consumer.resolve())
        env["CDE2_JOLT_EXECUTABLE"] = str(consumer.resolve())
        env["CDE2_FLIGHT_CORE"] = str(consumer.parent.parent / "flight" / "libcde2_flight_core.so")
        env["CDE2_SIM_CORE"] = str(consumer.parent.parent / "sim-core" / "libcde2_sim_core.so")
    else:
        env.pop("CDE2_JOLT_CONSUMER", None)
        env.pop("CDE2_JOLT_EXECUTABLE", None)
    # Directly executed test files put their own directory, not the workspace
    # root, at sys.path[0].  Keep both import roots explicit so first-party
    # packages resolve from src/ and shared helpers resolve from tests/.
    env["PYTHONPATH"] = os.pathsep.join((str(root / "src"), str(root)))
    return env


def compile_python(root: Path, config: str) -> None:
    sources = _first_party_python_sources(root)
    if not sources:
        raise DevError(f"no first-party Python sources were found under {root}")
    run_checked(
        [sys.executable, "-m", "py_compile", *(str(path) for path in sources)],
        root=root,
        label="compile first-party Python",
        env=_dev_env(root, config),
    )


def bootstrap_python(root: Path) -> None:
    """Build vendored REBOUND before REBOUNDx inside the active Conda env."""
    conda_name = os.environ.get("CONDA_DEFAULT_ENV", "")
    if conda_name != WSL_ENV_NAME:
        raise DevError(f"activate the {WSL_ENV_NAME!r} Conda environment before bootstrapping native Python packages")
    install = [sys.executable, "-m", "pip", "install", "--no-index", "--no-build-isolation",
               "--no-deps", "--force-reinstall"]
    run_checked(
        [*install, str(root / "third_party" / "rebound")],
        root=root,
        label="install vendored REBOUND",
    )
    run_checked(
        [*install, str(root / "third_party" / "reboundx")],
        root=root,
        label="install vendored REBOUNDx",
    )


def bootstrap_frontend(root: Path) -> None:
    """Install Linux frontend dependencies and Chromium in the ext4 shadow."""

    frontend_root = root / "src" / "frontend"
    run_checked([_npm(), "ci"], root=frontend_root, label="install frontend dependencies")
    env = os.environ.copy()
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(wsl_state_root() / "playwright")
    run_checked(
        [_tool("npx"), "playwright", "install", "chromium"],
        root=frontend_root,
        label="install Playwright Chromium",
        env=env,
    )


def frontend_check(root: Path) -> None:
    frontend_root = root / "src" / "frontend"
    run_checked([_npm(), "run", "check"], root=frontend_root, label="frontend check")


def build_frontend(root: Path, output_dir: Path | None = None) -> None:
    frontend_root = root / "src" / "frontend"
    command = [_npm(), "run", "build"]
    if output_dir is not None:
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        command.extend(("--", "--outDir", str(output_dir)))
    run_checked(command, root=frontend_root, label="frontend production build")


def _tool_inventory() -> dict[str, object]:
    inventory: dict[str, object] = {
        "python": {
            "executable": sys.executable,
            "version": platform.python_version(),
        }
    }
    for name, arguments in (
        ("node", ("--version",)),
        ("npm", ("--version",)),
        ("cmake", ("--version",)),
        ("ninja", ("--version",)),
    ):
        executable, detail, returncode = _command_version(name, arguments)
        inventory[name] = {
            "executable": executable or "",
            "version": detail,
            "status": returncode,
        }
    compiler = os.environ.get("CXX", "").strip()
    if compiler and not Path(compiler).is_file():
        compiler = shutil.which(compiler) or ""
    if not compiler:
        compiler = next(
            (shutil.which(name) or "" for name in ("c++", "g++", "clang++") if shutil.which(name)),
            "",
        )
    compiler_detail = "not found"
    if compiler:
        try:
            completed = subprocess.run(
                [compiler, "--version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            lines = completed.stdout.strip().splitlines()
            compiler_detail = lines[0] if lines else f"exit {completed.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            compiler_detail = str(exc)
    inventory["cxx"] = {"executable": compiler, "version": compiler_detail}
    return inventory


def _toolchain_fingerprint(inventory: dict[str, object]) -> dict[str, object]:
    """Return the portable toolchain portion that participates in runtime IDs."""

    fingerprint: dict[str, object] = {}
    for name in sorted(inventory):
        value = inventory[name]
        if isinstance(value, dict):
            fingerprint[name] = {
                key: item for key, item in value.items() if key != "executable"
            }
        else:
            fingerprint[name] = value
    return fingerprint


def _runtime_digest(runtime_input_digest: str, config: str, toolchain: dict[str, object]) -> str:
    payload = {
        "schema": "cde2.runtime-id.v1",
        "runtimeInputDigest": runtime_input_digest,
        "config": config,
        "toolchain": toolchain,
        "manifestSchema": "cde2.runtime-manifest.v1",
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_json_atomic(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def command_build(
    root: Path,
    source_root: Path,
    config: str,
    *,
    source_identity: dict[str, object] | None = None,
    shadow_verified: bool = False,
) -> Path:
    """Build and atomically install a source-independent runtime payload."""

    with _timed_phase("shadow-integrity"):
        if shadow_verified:
            if source_identity is None:
                raise DevError("verified shadow evidence requires a source snapshot")
            portable_identity = _portable_identity_from_snapshot(source_root, source_identity)
        else:
            portable_identity = (
                _synchronized_source_identity(source_root, root, source_identity)
                if source_identity is not None
                else _synchronized_source_identity(source_root, root)
            )
    source_digest = str(portable_identity["contentDigest"])
    with _timed_phase("runtime-identity"):
        runtime_identity = (
            _portable_runtime_identity(source_root, source_identity=source_identity)
            if source_identity is not None
            else _portable_runtime_identity(source_root)
        )
    runtime_input_digest = str(runtime_identity["contentDigest"])
    with _timed_phase("toolchain-fingerprint"):
        tools = _tool_inventory()
        toolchain = _toolchain_fingerprint(tools)
    runtime_digest = _runtime_digest(runtime_input_digest, config, toolchain)
    artifact_version = runtime_digest[:16]
    artifact_root = root / "temp" / "artifacts" / config / artifact_version
    frontend_artifact = artifact_root / "frontend"
    jolt_artifact = artifact_root / "jolt" / "JoltConsumer"
    flight_artifact = artifact_root / "flight" / "libcde2_flight_core.so"
    sim_artifact = artifact_root / "sim-core" / "libcde2_sim_core.so"

    # Build owns compilation and strict static analysis, but deliberately does
    # not own dependency bootstrap or the test suite.  Keep these probes in the
    # same prepared shadow so one public build still performs exactly one
    # source synchronization.
    compile_python(root, config)
    frontend_check(root)
    build_frontend(root, frontend_artifact)
    canonical_jolt = build_jolt(root, config)
    jolt_artifact.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(canonical_jolt, jolt_artifact)
    canonical_flight = build_flight_core(root, config)
    flight_artifact.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(canonical_flight, flight_artifact)
    canonical_sim = build_sim_core(root, config, artifact_version)
    sim_artifact.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(canonical_sim, sim_artifact)

    try:
        from tools.runtime.install_payload import assemble, verify_manifest

        runtime_installation = assemble(
            root=root,
            destination_root=wsl_install_root(),
            frontend=frontend_artifact,
            jolt=jolt_artifact,
            flight_core=flight_artifact,
            sim_core=sim_artifact,
            runtime_digest=runtime_digest,
            source_digest=source_digest,
            runtime_input_digest=runtime_input_digest,
            configuration=config,
            toolchain=toolchain,
        )
        runtime_manifest = runtime_installation / "runtime-manifest.json"
        verify_manifest(runtime_installation, runtime_digest)
        _seed_installed_operator_config_once(root, source_root)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot install immutable runtime payload: {exc}") from exc

    source_identity = os.environ.get(SOURCE_REVISION_ENV, "").strip()
    if not source_identity:
        source_identity, identity_detail = _source_revision(source_root)
        if not source_identity:
            raise DevError(f"cannot create build manifest without source identity: {identity_detail}")
    manifest_path = artifact_root / "build-manifest.json"
    payload: dict[str, object] = {
        "schemaVersion": BUILD_MANIFEST_SCHEMA,
        "source": {
            "identity": source_identity,
            "portableIdentity": portable_identity,
            "contentDigest": {
                "algorithm": "sha256",
                "value": source_digest,
            },
        },
        "config": config,
        "artifactVersion": artifact_version,
        "tools": tools,
        "runtime": {
            "identity": runtime_identity,
            "inputDigest": runtime_input_digest,
            "digest": runtime_digest,
            "installation": runtime_installation.relative_to(wsl_install_root()).as_posix(),
            "manifest": runtime_manifest.name,
            "manifestSha256": _sha256(runtime_manifest),
        },
        "artifacts": {
            "frontend": _directory_artifact(frontend_artifact, root),
            "jolt": _artifact_file(jolt_artifact, root),
            "flight": _artifact_file(flight_artifact, root),
            "simCore": _artifact_file(sim_artifact, root),
        },
        "verification": {"status": "not-run"},
    }
    _write_json_atomic(manifest_path, payload)
    print(f"[build] source-digest: {source_digest}", flush=True)
    print(f"[build] runtime-input-digest: {runtime_input_digest}", flush=True)
    print(f"[build] runtime-digest: {runtime_digest}", flush=True)
    print(f"[build] manifest: {manifest_path.resolve()}", flush=True)
    print(f"[build] frontend-artifact: {frontend_artifact.resolve()}", flush=True)
    print(f"[build] runtime-installation: {runtime_installation}", flush=True)
    print(f"[build] runtime-manifest: {runtime_manifest}", flush=True)
    print(f"[build] runtime-state-root: {installed_state_root(source_root)}", flush=True)
    print(f"[build] wsl-distro: {os.environ.get('CDE2_WSL_DISTRO', '').strip()}", flush=True)
    print(f"[build] wsl-user: {os.environ.get('CDE2_WSL_USER', '').strip()}", flush=True)
    print(f"[build] conda-base: {os.environ.get('CDE2_WSL_CONDA_BASE', '').strip()}", flush=True)
    print(f"[build] conda-prefix: {os.environ.get('CONDA_PREFIX', '').strip()}", flush=True)
    return manifest_path


def mark_build_verified(manifest_path: Path, mode: str) -> None:
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot update build manifest: {manifest_path}") from exc
    if not isinstance(payload, dict):
        raise DevError(f"invalid build manifest: {manifest_path}")
    payload["verification"] = {"mode": mode, "status": "passed"}
    _write_json_atomic(manifest_path, payload)


def _manifest_artifact_path(root: Path, value: object, subject: str) -> Path:
    if not isinstance(value, str) or not value:
        raise DevError(f"build manifest {subject} path is missing")
    if Path(value).is_absolute():
        raise DevError(f"build manifest {subject} path must be relative: {value}")
    path = (root / value).resolve()
    if not _is_relative_to(path, root.resolve()):
        raise DevError(f"build manifest {subject} path escapes the runtime root: {value}")
    return path


def verify_build(
    root: Path,
    source_root: Path,
    config: str,
    *,
    source_identity: dict[str, object] | None = None,
    shadow_verified: bool = False,
) -> Path:
    """Fail closed unless the current synchronized source and artifacts match."""

    with _timed_phase("shadow-integrity"):
        if shadow_verified:
            if source_identity is None:
                raise DevError("verified shadow evidence requires a source snapshot")
            portable_identity = _portable_identity_from_snapshot(source_root, source_identity)
        else:
            portable_identity = (
                _synchronized_source_identity(source_root, root, source_identity)
                if source_identity is not None
                else _synchronized_source_identity(source_root, root)
            )
    source_digest = str(portable_identity["contentDigest"])
    with _timed_phase("runtime-identity"):
        runtime_identity = (
            _portable_runtime_identity(source_root, source_identity=source_identity)
            if source_identity is not None
            else _portable_runtime_identity(source_root)
        )
    runtime_input_digest = str(runtime_identity["contentDigest"])
    with _timed_phase("toolchain-fingerprint"):
        tools = _tool_inventory()
        toolchain = _toolchain_fingerprint(tools)
    runtime_digest = _runtime_digest(runtime_input_digest, config, toolchain)
    artifact_version = runtime_digest[:16]
    manifest_path = root / "temp" / "artifacts" / config / artifact_version / "build-manifest.json"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise DevError(
            f"no build manifest matches the current source/config: {manifest_path}; run build first"
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot read build manifest: {manifest_path}") from exc
    if not isinstance(payload, dict) or payload.get("schemaVersion") != BUILD_MANIFEST_SCHEMA:
        raise DevError(f"unsupported build manifest schema: {manifest_path}")
    if payload.get("config") != config or payload.get("artifactVersion") != artifact_version:
        raise DevError(f"build manifest config/version is stale: {manifest_path}")
    runtime = payload.get("runtime")
    if not isinstance(runtime, dict):
        raise DevError(f"build manifest runtime section is invalid: {manifest_path}")
    if (
        runtime.get("identity") != runtime_identity
        or runtime.get("inputDigest") != runtime_input_digest
    ):
        raise DevError(f"build manifest runtime inputs are stale: {manifest_path}")
    if runtime.get("digest") != runtime_digest:
        raise DevError(f"build manifest runtime digest is stale: {manifest_path}")
    if payload.get("tools") != tools:
        raise DevError(f"build manifest tool inventory no longer matches the active environment: {manifest_path}")

    with _timed_phase("artifact-integrity"):
        artifacts = payload.get("artifacts")
        if not isinstance(artifacts, dict):
            raise DevError(f"build manifest artifacts section is invalid: {manifest_path}")
        frontend = artifacts.get("frontend")
        jolt = artifacts.get("jolt")
        if not isinstance(frontend, dict) or not isinstance(jolt, dict):
            raise DevError(f"build manifest frontend/Jolt entries are invalid: {manifest_path}")
        frontend_path = _manifest_artifact_path(root, frontend.get("path"), "frontend")
        jolt_path = _manifest_artifact_path(root, jolt.get("path"), "jolt")
        if not frontend_path.is_dir() or _directory_artifact(frontend_path, root) != frontend:
            raise DevError(f"frontend artifact hash/path does not match build manifest: {frontend_path}")
        if not jolt_path.is_file() or _artifact_file(jolt_path, root) != jolt:
            raise DevError(f"Jolt artifact hash/path does not match build manifest: {jolt_path}")
        for key in ("flight", "simCore"):
            record = artifacts.get(key)
            if not isinstance(record, dict):
                raise DevError(f"build manifest {key} entry is invalid: {manifest_path}")
            path = _manifest_artifact_path(root, record.get("path"), key)
            if not path.is_file() or _artifact_file(path, root) != record:
                raise DevError(f"{key} artifact hash/path does not match build manifest: {path}")

    installation_value = runtime.get("installation")
    if installation_value != f"{config}/{runtime_digest}":
        raise DevError("build manifest runtime installation must be relative to the selected install root")
    if runtime.get("manifest") != "runtime-manifest.json":
        raise DevError("build manifest runtime manifest must be relative to the installation")
    runtime_installation = wsl_install_root() / installation_value
    with _timed_phase("runtime-payload-integrity"):
        try:
            from tools.runtime.install_payload import verify_manifest

            verify_manifest(runtime_installation, runtime_digest)
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
            raise DevError(f"installed runtime payload is invalid: {exc}") from exc

    print(f"[build] source-digest: {source_digest}", flush=True)
    print(f"[build] runtime-input-digest: {runtime_input_digest}", flush=True)
    print(f"[build] runtime-digest: {runtime_digest}", flush=True)
    print(f"[build] manifest: {manifest_path.resolve()}", flush=True)
    print(f"[build] frontend-artifact: {frontend_path.resolve()}", flush=True)
    print(f"[build] runtime-installation: {runtime_installation}", flush=True)
    print(f"[build] runtime-manifest: {runtime_installation / 'runtime-manifest.json'}", flush=True)
    print(f"[build] runtime-state-root: {installed_state_root(source_root)}", flush=True)
    print(
        json.dumps(
            {
                "artifactVersion": artifact_version,
                "buildManifest": str(manifest_path.resolve()),
                "config": config,
                "sourceContentDigest": source_digest,
                "runtimeInputDigest": runtime_input_digest,
                "runtimeDigest": runtime_digest,
                "runtimeInstallation": str(runtime_installation),
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        flush=True,
    )
    return manifest_path


def execute_in_workspace(root: Path, arguments: Sequence[str]) -> None:
    forwarded = list(arguments)
    if forwarded[:1] == ["--"]:
        forwarded.pop(0)
    if not forwarded:
        raise DevError("exec requires a command after --")
    if Path(forwarded[0]).name.casefold() in {"git", "git.exe"}:
        raise DevError(
            "Git operations are Windows-owned; run Git from Windows PowerShell in the authoritative checkout"
        )
    run_checked(forwarded, root=root, label="workspace command")


def frontend_test(root: Path, *, env: dict[str, str] | None = None) -> None:
    frontend_root = root / "src" / "frontend"
    run_checked(
        [_npm(), "run", "test:frontend"],
        root=frontend_root,
        label="frontend Playwright tests",
        env=env,
    )


def run_python_test(root: Path, path: Path, config: str, *, jolt: Path | None = None) -> None:
    if not path.is_file():
        raise DevError(f"test file is missing: {path}")
    run_checked(
        [sys.executable, str(path)],
        root=root,
        label=path.name,
        env=_dev_env(root, config, jolt=jolt),
    )


def command_check(root: Path, config: str, *, jolt: Path | None = None) -> None:
    compile_python(root, config)
    frontend_check(root)
    run_python_test(root, root / "tests" / "contract" / "test_build_configuration.py", config, jolt=jolt)


def _discovered_tests(root: Path) -> list[Path]:
    paths: set[Path] = set()
    for pattern in DISCOVERED_TEST_PATTERNS:
        paths.update(path for path in root.glob(pattern) if path.is_file())
    return sorted(paths)


def _first_party_pytest_files(root: Path) -> list[Path]:
    paths: list[Path] = []
    for category in ("unit", "contract", "integration", "native", "sim_core"):
        directory = root / "tests" / category
        if directory.is_dir():
            paths.extend(directory.glob("test_*.py"))
    return [path for path in sorted(set(paths)) if path.is_file() and path.name not in FIRST_PARTY_PYTEST_EXCLUSIONS]


def _manifest_jolt_artifact(root: Path, manifest_path: Path) -> Path:
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        record = payload["artifacts"]["jolt"]
        path = _manifest_artifact_path(root, record["path"], "jolt")
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot select Jolt artifact from {manifest_path}") from exc
    if not path.is_file() or _artifact_file(path, root) != record:
        raise DevError(f"Jolt artifact does not match build manifest: {path}")
    return path


def command_test(
    root: Path,
    source_root: Path,
    config: str,
    full: bool,
    *,
    quick: bool = False,
    orbital_validation: str | None = None,
    validation_budget_minutes: float | None = None,
    validation_output_root: str | None = None,
    validation_data_root: str | None = None,
    validation_ephemeris_root: str | None = None,
    source_identity: dict[str, object] | None = None,
    shadow_verified: bool = False,
) -> None:
    if orbital_validation and (quick or not full):
        raise DevError("orbital validation requires the full test gate")
    if validation_budget_minutes is not None and not orbital_validation:
        raise DevError("validation budget requires an orbital validation profile")
    # Test results are meaningful only for the exact source and toolchain that
    # produced the versioned artifacts. Keep this check inside the high-level
    # command so callers need only one prepare/sync WSL invocation.
    manifest_path = (
        verify_build(
            root,
            source_root,
            config,
            source_identity=source_identity,
            shadow_verified=shadow_verified,
        )
        if source_identity is not None
        else verify_build(root, source_root, config)
    )
    consumer = _manifest_jolt_artifact(root, manifest_path)
    command_check(root, config, jolt=consumer)
    if quick:
        for name in QUICK_TESTS:
            run_python_test(root, root / name, config, jolt=consumer)
        for path in _discovered_tests(root):
            run_python_test(root, path, config, jolt=consumer)
        print("[dev] quick checks completed")
        return
    frontend_test(root, env=_dev_env(root, config, jolt=consumer))
    if full:
        if not consumer.is_file():
            raise DevError(f"full tests require JoltConsumer; run build first ({consumer})")
        run_checked([_tool("ctest"), "--test-dir", str(sim_core_build_dir(root, config, manifest_path.parent.name)),
                     "-C", config, "--output-on-failure", "--no-tests=error"], root=root, label="sim_core CTest")
        # Collect only first-party root tests. Recursing from the repository
        # root would accidentally execute the vendored projects' own upstream
        # suites, whose optional dependencies and collection conventions are
        # not CDE2 release gates. Run each file in a fresh interpreter so test
        # modules that intentionally reload protocol/runtime modules cannot
        # invalidate exception/dataclass identities in later files.
        for path in _first_party_pytest_files(root):
            run_checked(
                [sys.executable, "-m", "pytest", "-q", *(["-rP"] if path.parent.name == "sim_core" else []), str(path)],
                root=root,
                label=f"first-party Python tests: {path.name}",
                env=_dev_env(root, config, jolt=consumer),
            )
        # Keep the direct native probe as a no-skip gate: pytest
        # skip/collection behavior must never make missing Jolt pass.
        run_python_test(root, root / "tests" / "native" / "test_e2e_tcp.py", config, jolt=consumer)
        print("[dev] tests completed")
        if orbital_validation:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            installation = wsl_install_root() / manifest["runtime"]["installation"]
            command = [sys.executable, str(root / "tools/benchmarks/orbital_validation.py"),
                       "--installation", str(installation), "--profile", orbital_validation,
                       "--operator-config-path", str(installed_state_root(source_root) / "operator/config-v4.wsl.json")]
            if validation_budget_minutes is not None:
                command.extend(("--budget-minutes", str(validation_budget_minutes)))
            for flag, value in (("--output-root", validation_output_root), ("--data-root", validation_data_root),
                                ("--ephemeris-root", validation_ephemeris_root)):
                if value:
                    command.extend((flag, value))
            run_checked(command, root=root, label="orbital validation", env=_dev_env(root, config, jolt=consumer))
        return
    for name in QUICK_TESTS:
        run_python_test(root, root / name, config, jolt=consumer)
    for path in _discovered_tests(root):
        run_python_test(root, path, config, jolt=consumer)
    print("[dev] tests completed")


def command_release_gate(
    root: Path,
    source_root: Path,
    config: str,
    *,
    source_identity: dict[str, object] | None = None,
    shadow_verified: bool = False,
) -> Path:
    manifest_path = command_build(
        root,
        source_root,
        config,
        source_identity=source_identity,
        shadow_verified=shadow_verified,
    )
    # A release gate can run for a long time. Re-snapshot once after the build
    # rather than silently reusing stale source evidence across the full test.
    refreshed_identity = _portable_source_identity(source_root, include_files=True)
    if (
        source_identity is not None
        and refreshed_identity.get("contentDigest") != source_identity.get("contentDigest")
    ):
        raise DevError("the Windows source changed during the release build; rerun the command")
    command_test(
        root,
        source_root,
        config,
        full=True,
        source_identity=refreshed_identity,
        shadow_verified=False,
    )
    mark_build_verified(manifest_path, "full")
    verify_build(root, source_root, config, source_identity=refreshed_identity)
    print(f"[dev] release gate passed: {manifest_path}", flush=True)
    return manifest_path


def command_start(
    root: Path,
    source_root: Path,
    config: str,
    *,
    no_browser: bool = False,
    run_id: str = "",
    source_identity: dict[str, object] | None = None,
    shadow_verified: bool = False,
) -> None:
    # Starting is deliberately a freshness-gated high-level action. The
    # launcher inherits the foreground terminal and therefore owns the normal
    # Ctrl+C shutdown path for its supervised children.
    manifest_path = (
        verify_build(
            root,
            source_root,
            config,
            source_identity=source_identity,
            shadow_verified=shadow_verified,
        )
        if source_identity is not None
        else verify_build(root, source_root, config)
    )
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        frontend_record = payload["artifacts"]["frontend"]
        frontend_path = _manifest_artifact_path(
            root, frontend_record.get("path"), "frontend"
        )
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise DevError(f"cannot select frontend artifact from {manifest_path}") from exc
    start_env = _dev_env(root, config)
    start_env["CDE2_STATIC_ROOT"] = str(frontend_path)
    start_env["CDE2_SOURCE_DIGEST"] = str(
        payload["source"]["contentDigest"]["value"]
    )
    start_env["PYTHONPATH"] = str(root / "src")
    start_env["CDE2_APP_ROOT"] = str(root)
    start_env["CDE2_ARTIFACT_ROOT"] = str(root)
    start_env["CDE2_EXAMPLES_ROOT"] = str(root / "examples")
    start_env["CDE2_DATA_ROOT"] = str(root / "temp" / "runtime-data")
    start_env["CDE2_STATE_ROOT"] = str(root / "temp" / "operator")
    start_env["CDE2_JOLT_EXECUTABLE"] = str(_manifest_jolt_artifact(root, manifest_path))
    arguments = [sys.executable, "-m", "cde2.operator", "--start-demo"]
    if no_browser:
        arguments.append("--no-browser")
    if run_id:
        arguments.extend(("--run-id", run_id))
    run_checked(arguments, root=root, label="start CDE2 Operator", env=start_env)


def run_jolt(root: Path, config: str, arguments: Sequence[str]) -> None:
    candidates = [path for path in (root / "temp" / "artifacts" / config).glob("*/jolt/JoltConsumer") if path.is_file()]
    if len(candidates) != 1:
        raise DevError("run-jolt requires exactly one verified build; use the installed runtime launcher")
    consumer = candidates[0]
    forwarded = list(arguments)
    if forwarded[:1] == ["--"]:
        forwarded.pop(0)
    run_checked([str(consumer), *forwarded], root=root, label="run JoltConsumer")


@dataclass(frozen=True, slots=True)
class DoctorResult:
    level: str
    subject: str
    detail: str


def _command_version(name: str, arguments: Sequence[str]) -> tuple[str | None, str, int]:
    executable = shutil.which(name)
    if executable is None:
        return None, "not found on PATH", 127
    completed = subprocess.run(
        [executable, *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    first_line = completed.stdout.strip().splitlines()
    detail = first_line[0] if first_line else f"exit {completed.returncode}"
    return executable, detail, completed.returncode


def _is_wsl() -> bool:
    if platform.system() != "Linux":
        return False
    release = platform.release().lower()
    try:
        version = Path("/proc/version").read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        version = ""
    return "microsoft" in release or "microsoft" in version or "WSL_INTEROP" in os.environ


def _filesystem_type(path: Path) -> str:
    findmnt = shutil.which("findmnt")
    if findmnt is None:
        return "unknown"
    completed = subprocess.run(
        [findmnt, "-T", str(path), "-n", "-o", "FSTYPE"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    lines = completed.stdout.strip().splitlines()
    return lines[0] if lines else "unknown"


def _native_linux_filesystem(path: Path, fs_type: str | None = None) -> bool:
    detected = fs_type or _filesystem_type(path.resolve())
    # Mount-point spelling is not an authority: WSL supports a configurable
    # DrvFs automount root and users may mount a native ext4 volume below
    # /mnt.  The selected distribution's filesystem type is the stable test.
    return detected not in SHARED_WINDOWS_FILESYSTEMS and detected != "unknown"


def _shared_windows_source(path: Path, fs_type: str | None = None) -> bool:
    resolved = path.resolve()
    detected = fs_type or _filesystem_type(resolved)
    if detected not in SHARED_WINDOWS_FILESYSTEMS:
        return False
    wslpath = shutil.which("wslpath")
    if wslpath is None:
        return False
    try:
        converted = subprocess.run(
            [wslpath, "-w", str(resolved)],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return WINDOWS_LOCAL_PATH.match(converted) is not None


def _windows_git_probe(root: Path) -> tuple[bool, str]:
    def release_fallback(failure: str) -> tuple[bool, str]:
        try:
            release = _release_identity(root)
        except DevError as exc:
            return False, str(exc)
        if release is not None:
            revision, path = release
            return True, f"{path}: {revision}"
        return False, failure

    executable = shutil.which("git.exe")
    wslpath = shutil.which("wslpath")
    if executable is None or wslpath is None:
        return release_fallback("Windows git.exe or wslpath was not found on the WSL interop PATH")
    try:
        converted = subprocess.run(
            [wslpath, "-w", str(root.resolve())],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        ).stdout.strip()
        completed = subprocess.run(
            [executable, "-C", converted, "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        actual = completed.stdout.strip()
        expected = converted.replace("\\", "/").rstrip("/").casefold()
        valid = actual.replace("\\", "/").rstrip("/").casefold() == expected
        if valid:
            return True, f"{executable}: {actual}"
        return release_fallback(f"{executable}: {actual or 'no Git root'}")
    except (OSError, subprocess.SubprocessError) as exc:
        return release_fallback(f"Windows Git probe failed: {exc}")


def _source_native_artifacts(root: Path) -> list[Path]:
    candidates = [
        root / "node_modules",
        root / ".conda",
        root / ".venv",
        root / ".pytest_cache",
        root / ".mypy_cache",
        root / ".ruff_cache",
        root / "temp" / "bin",
        root / "temp" / "build",
        root / "temp" / "pycache",
        root / "temp" / "test-output",
        root / "temp" / "vite-cache",
    ]
    found = [path for path in candidates if path.exists()]
    native_suffixes = {".a", ".dll", ".dylib", ".exe", ".o", ".pyc", ".pyd", ".so"}
    for directory, names, filenames in os.walk(root):
        current = Path(directory)
        names[:] = [
            name
            for name in names
            if name not in {".git", ".worktrees", "third_party"}
        ]
        for name in tuple(names):
            if name == "__pycache__" or name.endswith(".egg-info"):
                found.append(current / name)
                names.remove(name)
        for name in filenames:
            path = current / name
            if path.suffix.lower() in native_suffixes:
                found.append(path)
    return sorted(set(path.resolve() for path in found))


def _require_wsl_toolchain() -> None:
    if not _is_wsl():
        raise DevError("Linux build, test, package, and runtime commands must run through WSL")
    conda_prefix = os.environ.get("CONDA_PREFIX", "")
    conda_name = os.environ.get("CONDA_DEFAULT_ENV", "") or (Path(conda_prefix).name if conda_prefix else "")
    if not conda_prefix or conda_name != WSL_ENV_NAME:
        raise DevError(f"activate the Anaconda environment {WSL_ENV_NAME!r} before running this command")
    prefix = Path(conda_prefix).resolve()
    if Path(sys.prefix).resolve() != prefix:
        raise DevError(f"Python is not from the active Conda prefix: {sys.executable}")
    for name in ("node", "npm", "cmake", "ninja"):
        executable = shutil.which(name)
        if executable is None or not Path(executable).resolve().is_relative_to(prefix):
            raise DevError(f"{name} must come from the active Linux Conda environment, got {executable or 'not found'}")


def prepare_wsl_workspace(source_root: Path) -> PreparedWorkspace:
    source_root = source_root.resolve()
    _require_wsl_toolchain()
    source_fs = _filesystem_type(source_root)
    if not source_root.is_dir() or not _shared_windows_source(source_root, source_fs):
        raise DevError(
            "the source checkout must be a local Windows drive exposed through a WSL shared mount; "
            f"got {source_root} on {source_fs}"
        )
    state_root = wsl_state_root(source_root)
    if _is_relative_to(state_root, source_root) or _is_relative_to(source_root, state_root):
        raise DevError("the Windows source and native WSL state roots must not contain one another")
    state_root.mkdir(parents=True, exist_ok=True)
    state_fs = _filesystem_type(state_root)
    if not _native_linux_filesystem(state_root, state_fs):
        raise DevError(
            f"{WSL_STATE_ENV} must be on the native WSL filesystem, got {state_root} on {state_fs}"
        )
    os.environ[WSL_STATE_ENV] = str(state_root)
    os.environ[SOURCE_ROOT_ENV] = str(source_root)
    # Raw upstream kernels intentionally stay in the Windows checkout and are
    # excluded from the tracked-only WSL shadow. Direct maintainer tools still
    # need explicit access to that read-mostly authority, while all rebuildable
    # outputs stay under the checkout's ignored temp tree.
    os.environ.setdefault("CDE2_EPHEMERIS_ROOT", str(source_root / "third_party" / "ephemeris"))
    os.environ.setdefault("CDE2_TEMP_ROOT", str(source_root / "temp"))
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(state_root / "playwright")

    with _wsl_sync_lock(state_root):
        revision_before, identity_source = _source_revision(source_root)
        if not revision_before:
            raise DevError(f"could not resolve the authoritative source identity: {identity_source}")
        with _timed_phase("source-snapshot"):
            source_identity = _portable_source_identity(source_root, include_files=True)
        with _timed_phase("wsl-shadow-sync"):
            workspace = sync_wsl_workspace(
                source_root,
                state_root,
                source_revision=revision_before,
                source_identity=source_identity,
                _lock_held=True,
            )
        revision_after, _identity_source_after = _source_revision(source_root)
        if revision_after != revision_before:
            raise DevError(
                "the Windows source changed while it was being synchronized; rerun the command "
                f"(before={revision_before or 'missing'}, after={revision_after or 'missing'})"
            )
    os.environ[RUNTIME_ROOT_ENV] = str(workspace)
    os.environ[SOURCE_REVISION_ENV] = revision_before
    return PreparedWorkspace(workspace, source_identity)


def doctor(root: Path, profile: str = "wsl") -> int:
    results: list[DoctorResult] = []

    def result(ok: bool, subject: str, success: str, failure: str, *, warning: bool = False) -> None:
        level = "PASS" if ok else ("WARN" if warning else "FAIL")
        results.append(DoctorResult(level, subject, success if ok else failure))

    if profile != "wsl":
        raise DevError(f"unsupported doctor profile: {profile}")
    result(_is_wsl(), "WSL", platform.release(), "this primary environment must run under WSL2")
    fs_type = _filesystem_type(root)
    shared_source = root.is_dir() and _shared_windows_source(root, fs_type)
    result(
        shared_source,
        "Windows source workspace",
        f"{root} ({fs_type})",
        f"expected a local Windows drive exposed through a WSL shared mount, got {root} on {fs_type}",
    )

    try:
        state_root = wsl_state_root(root)
        state_root.mkdir(parents=True, exist_ok=True)
        state_fs = _filesystem_type(state_root)
        state_native = _native_linux_filesystem(state_root, state_fs)
        state_separate = not _is_relative_to(state_root, root) and not _is_relative_to(root, state_root)
    except (DevError, OSError) as exc:
        state_root = Path("<invalid>")
        state_fs = "unknown"
        state_native = False
        state_separate = False
        state_error = str(exc)
    else:
        state_error = f"{state_root} is on {state_fs}; use an ext4 path under the WSL home directory"
    result(state_native, "native WSL state root", f"{state_root} ({state_fs})", state_error)
    result(
        state_separate,
        "source/state separation",
        f"source={root}; state={state_root}",
        "the Windows source and native WSL state roots must not contain one another",
    )
    runtime_workspace = state_root / "workspace"

    windows_git_ok, windows_git_detail = _windows_git_probe(root)
    result(
        windows_git_ok,
        "source identity authority",
        windows_git_detail,
        windows_git_detail,
    )

    conda_prefix = os.environ.get("CONDA_PREFIX", "")
    conda_name = os.environ.get("CONDA_DEFAULT_ENV", "") or (Path(conda_prefix).name if conda_prefix else "")
    result(bool(conda_prefix), "Conda activation", conda_prefix, "CONDA_PREFIX is not set; activate cde2-wsl")
    result(conda_name == WSL_ENV_NAME, "Conda environment", conda_name, f"expected active environment {WSL_ENV_NAME!r}, got {conda_name or 'none'!r}")
    active_python = bool(conda_prefix) and Path(sys.prefix).resolve() == Path(conda_prefix).resolve()
    result(active_python, "Conda Python", sys.executable, f"{sys.executable} is not from the active Conda prefix")
    result(sys.version_info[:2] == (3, 11), "Python", platform.python_version(), f"expected Python 3.11, got {platform.python_version()}")

    temp_dir = os.environ.get("TMPDIR") or os.environ.get("TEMP") or os.environ.get("TMP") or tempfile.gettempdir()
    temp_path = Path(temp_dir).expanduser() if temp_dir else Path()
    temp_fs = _filesystem_type(temp_path) if temp_dir and temp_path.is_absolute() else "unknown"
    native_temp = bool(temp_dir) and temp_path.is_absolute() and _native_linux_filesystem(temp_path, temp_fs)
    result(
        native_temp,
        "native temporary directory",
        f"{temp_path} ({temp_fs})",
        f"temporary files must use a native WSL filesystem, got {temp_dir or 'unset'} on {temp_fs}",
    )

    tool_checks = (
        ("node", ("--version",)),
        ("npm", ("--version",)),
        ("cmake", ("--version",)),
        ("ninja", ("--version",)),
    )
    for name, arguments in tool_checks:
        executable, detail, returncode = _command_version(name, arguments)
        valid = executable is not None and returncode == 0
        if name == "node" and valid:
            valid = detail.lstrip("v").split(".", 1)[0] == "24"
        if name in {"node", "npm", "cmake", "ninja"} and valid and conda_prefix:
            valid = Path(executable).resolve().is_relative_to(Path(conda_prefix).resolve())
        failure = detail if name != "node" else f"expected Node 24, got {detail}"
        if executable is not None and returncode == 0 and not valid and name != "node":
            failure = f"{executable} is not provided by the active Conda environment"
        result(valid, name, f"{detail} ({executable})", failure)

    compiler_path = os.environ.get("CXX", "")
    if compiler_path and not Path(compiler_path).is_file():
        compiler_path = shutil.which(compiler_path) or ""
    if not compiler_path:
        compiler_path = next((shutil.which(name) for name in ("c++", "g++", "clang++") if shutil.which(name)), "")
    compiler_valid = bool(compiler_path)
    if compiler_valid and conda_prefix:
        compiler_valid = Path(compiler_path).resolve().is_relative_to(Path(conda_prefix).resolve())
    result(compiler_valid, "C++ compiler", compiler_path, "no compiler from the active Conda environment was found")

    module_specs: dict[str, importlib.machinery.ModuleSpec | None] = {}
    for module in ("aiohttp", "numpy", "pytest", "rebound", "reboundx", "spiceypy", "mpmath", "heyoka"):
        spec = importlib.util.find_spec(module)
        module_specs[module] = spec
        result(spec is not None, f"Python module {module}", "importable",
               "not importable; see bootstrap-validation in docs/windows-wsl-install.md"
               if module in ("mpmath", "heyoka") else "not importable")

    for module in ("rebound", "reboundx"):
        spec = module_specs[module]
        origin = Path(spec.origin).resolve() if spec is not None and spec.origin else None
        expected_prefix = Path(conda_prefix).resolve() if conda_prefix else Path("/")
        valid = origin is not None and bool(conda_prefix) and _is_relative_to(origin, expected_prefix)
        result(
            valid,
            f"Python module {module} installation",
            str(origin or "unknown"),
            (
                f"reinstall the vendored packages non-editably in order: "
                "python tools/build/dev.py bootstrap-python (REBOUND first, then REBOUNDx)"
            ),
        )

    for relative in (
        "config/environments/environment-wsl.yml",
        "src/frontend/package-lock.json",
        "third_party/jolt/Build",
        "src/native/jolt_consumer/JoltConsumer.cmake",
        "src/native/sim_core/CMakeLists.txt",
    ):
        path = root / relative
        result(path.exists(), relative, "present", f"missing: {path}")

    source_native_artifacts = _source_native_artifacts(root)
    result(
        not source_native_artifacts,
        "clean shared source",
        "no Linux dependencies, virtual environments, native binaries, or build caches",
        "remove shared-tree native state: " + ", ".join(str(path) for path in source_native_artifacts[:8]),
    )

    result(
        runtime_workspace.is_dir(),
        "WSL shadow workspace",
        str(runtime_workspace),
        "run a dev command once to create the ext4 shadow workspace",
        warning=True,
    )
    node_modules = runtime_workspace / "src" / "frontend" / "node_modules"
    result(
        node_modules.is_dir(),
        "Linux frontend dependencies",
        str(node_modules),
        "run python tools/build/dev.py bootstrap-frontend",
        warning=True,
    )

    for item in results:
        print(f"[{item.level}] {item.subject}: {item.detail}")
    failures = sum(item.level == "FAIL" for item in results)
    warnings = sum(item.level == "WARN" for item in results)
    print(f"[doctor] {len(results) - failures - warnings} passed, {warnings} warnings, {failures} failures")
    return 1 if failures else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Authoritative Windows source root.")
    commands = parser.add_subparsers(dest="command", required=True)

    doctor_parser = commands.add_parser("doctor", help="Validate the activated WSL Conda development environment.")
    doctor_parser.add_argument("--profile", choices=("wsl",), default="wsl")

    digest_parser = commands.add_parser(
        "source-digest",
        help="Print the portable source-content digest without preparing the WSL runtime.",
    )

    digest_parser.add_argument("--kind", choices=("source", "runtime"), default="source")
    package_parser = commands.add_parser("package-source", help="Package a verified Windows Git archive.")
    package_parser.add_argument("--version", required=True)
    package_parser.add_argument("--package-root", type=Path, required=True)
    package_parser.add_argument("--source-tar", type=Path, required=True)
    package_parser.add_argument("--source-tar-sha256", required=True)

    commands.add_parser(
        "bootstrap-python",
        help="Install vendored REBOUND and REBOUNDx from the ext4 shadow workspace.",
    )
    commands.add_parser(
        "bootstrap-frontend",
        help="Install Linux node_modules into the ext4 shadow workspace with npm ci.",
    )
    commands.add_parser("bootstrap-validation", help="Install hash-locked, test-only numerical reference wheels.")

    aggregate_build = commands.add_parser(
        "build",
        help="Build versioned frontend and Jolt artifacts and write a content-addressed manifest.",
    )
    aggregate_build.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())

    build = commands.add_parser("build-jolt", help="Configure and build Linux JoltConsumer in the ext4 shadow workspace.")
    build.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())
    build.add_argument("--jobs", type=int, default=None)

    check = commands.add_parser("check", help="Compile Python, check the frontend, and run build configuration checks.")
    check.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())

    test = commands.add_parser("test", help="Run lightweight, standard, or full validation after one workspace sync.")
    test.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())
    test.add_argument("--orbital-validation", choices=("Standard", "Nightly"))
    test.add_argument("--validation-budget-minutes", type=float)
    test.add_argument("--validation-output-root")
    test.add_argument("--validation-data-root")
    test.add_argument("--validation-ephemeris-root")
    test_mode = test.add_mutually_exclusive_group()
    test_mode.add_argument(
        "--quick",
        action="store_true",
        help=(
            "Run compile/type and selected portable Python/protocol checks; "
            "omit Playwright, native Jolt, and native maneuver release gates."
        ),
    )
    test_mode.add_argument("--full", action="store_true", help="Also require and run native JoltConsumer end-to-end validation.")

    verify = commands.add_parser(
        "verify-build",
        help="Verify that source, tools, config, and versioned artifacts exactly match a build manifest.",
    )
    verify.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())

    release_gate = commands.add_parser(
        "release-gate",
        help="Build versioned artifacts and run full tests without writing tracked static assets.",
    )
    release_gate.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())

    start = commands.add_parser(
        "start",
        help="Verify the current build manifest and start the local Operator in the foreground.",
    )
    start.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())
    start.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not ask the launcher to open the Operator URL in a browser.",
    )
    start.add_argument(
        "--run-id",
        default="",
        help=argparse.SUPPRESS,
    )

    run = commands.add_parser("run-jolt", help="Run the canonical Linux JoltConsumer artifact.")
    run.add_argument("--config", choices=BUILD_CONFIGS, default=default_build_config())
    run.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments forwarded after an optional -- separator.")
    execute = commands.add_parser(
        "exec",
        help="Run an approved Linux command from the synchronized ext4 shadow workspace.",
    )
    execute.add_argument("arguments", nargs=argparse.REMAINDER, help="Command and arguments after an optional -- separator.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    source_root = args.root.resolve()
    try:
        runtime_value = os.environ.get(RUNTIME_ROOT_ENV, "").strip()
        source_value = os.environ.get(SOURCE_ROOT_ENV, "").strip()
        if runtime_value and source_value:
            runtime_root = Path(runtime_value).expanduser().resolve()
            if source_root == runtime_root:
                source_root = Path(source_value).expanduser().resolve()
        if args.command == "doctor":
            return doctor(source_root, args.profile)
        if args.command == "source-digest":
            identity = _portable_runtime_identity(source_root) if args.kind == "runtime" else _portable_source_identity(source_root)
            digest = str(identity["contentDigest"])
            print(f"[build] source-digest: {digest}", flush=True)
            return 0
        if args.command == "package-source":
            from tools.release.package_source import create_release
            for artifact in create_release(
                source_root, args.package_root, args.version,
                source_tar=args.source_tar, source_tar_sha256=args.source_tar_sha256,
            ):
                print(f"[package] wrote {artifact}", flush=True)
            return 0
        prepared = prepare_wsl_workspace(source_root)
        root = prepared.root
        source_identity = prepared.source_identity
        if args.command == "bootstrap-python":
            bootstrap_python(root)
        elif args.command == "bootstrap-validation":
            run_checked([sys.executable, "-m", "pip", "install", "--require-hashes", "--no-deps",
                         "--only-binary=:all:", "-r", str(root / "config/environments/validation-linux-py311.lock")],
                        root=root, label="locked test-only numerical references")
        elif args.command == "bootstrap-frontend":
            bootstrap_frontend(root)
        elif args.command == "build":
            command_build(
                root,
                source_root,
                args.config,
                source_identity=source_identity,
                shadow_verified=prepared.shadow_verified,
            )
        elif args.command == "build-jolt":
            build_jolt(root, args.config, args.jobs)
        elif args.command == "check":
            command_check(root, args.config)
        elif args.command == "test":
            command_test(
                root,
                source_root,
                args.config,
                args.full,
                quick=args.quick,
                orbital_validation=args.orbital_validation,
                validation_budget_minutes=args.validation_budget_minutes,
                validation_output_root=args.validation_output_root,
                validation_data_root=args.validation_data_root,
                validation_ephemeris_root=args.validation_ephemeris_root,
                source_identity=source_identity,
                shadow_verified=prepared.shadow_verified,
            )
        elif args.command == "verify-build":
            verify_build(
                root,
                source_root,
                args.config,
                source_identity=source_identity,
                shadow_verified=prepared.shadow_verified,
            )
        elif args.command == "release-gate":
            command_release_gate(
                root,
                source_root,
                args.config,
                source_identity=source_identity,
                shadow_verified=prepared.shadow_verified,
            )
        elif args.command == "start":
            command_start(
                root,
                source_root,
                args.config,
                no_browser=args.no_browser,
                run_id=args.run_id,
                source_identity=source_identity,
                shadow_verified=prepared.shadow_verified,
            )
        elif args.command == "run-jolt":
            run_jolt(root, args.config, args.arguments)
        elif args.command == "exec":
            execute_in_workspace(root, args.arguments)
        else:  # pragma: no cover - argparse rejects unknown commands.
            raise DevError(f"unknown command: {args.command}")
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"[dev] ERROR: command exited with status {exc.returncode}", file=sys.stderr)
        return exc.returncode or 1
    except (DevError, OSError, subprocess.SubprocessError) as exc:
        print(f"[dev] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
