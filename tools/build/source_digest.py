#!/usr/bin/env python3
"""Compute the cross-boundary CDE2 source identity and content digest.

Windows Git owns file discovery in a checkout. A source release without
``.git`` uses ``CDE2_RELEASE.json`` as its baseline and includes local source
changes in the resulting digest. The digest algorithm is intentionally simple
and shared by the WSL build manifest and the Windows installation record.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
from typing import Callable, Iterable, Iterator, TypeVar


BUFFER_SIZE = 1024 * 1024
_T = TypeVar("_T")
_R = TypeVar("_R")
RELEASE_MANIFEST = "CDE2_RELEASE.json"
GITLESS_EXCLUDED_ROOTS = {
    ".git", ".codex", ".vscode", ".vs", ".venv", ".conda", "dist",
    "node_modules", "out", "build", "static", "temp", "data",
}
GITLESS_EXCLUDED_PREFIXES = (
    "third_party/ephemeris/kernels/",
)

RUNTIME_INCLUDED_PREFIXES = (
    "src/cde2/",
    "src/frontend/",
    "src/native/jolt_consumer/",
    "src/native/sim_core/",
    "third_party/jolt/",
    "third_party/rebound/",
    "third_party/reboundx/",
    "resources/",
    "examples/",
    "config/environments/",
    "tools/build/",
    "tools/ephemeris/",
    "tools/runtime/",
)
RUNTIME_INCLUDED_FILES = {
    "pyproject.toml",
    "third_party/ephemeris/kernels.manifest.json",
}


def _windows_git_context(root: Path) -> tuple[str, str]:
    resolved = root.resolve(strict=True)
    if os.name == "nt":
        program = shutil.which("git.exe") or shutil.which("git")
        git_root = str(resolved)
    else:
        program = shutil.which("git.exe")
        wslpath = shutil.which("wslpath")
        if program is None or wslpath is None:
            raise RuntimeError("Windows git.exe and wslpath are required for checkout identity")
        git_root = subprocess.run(
            [wslpath, "-w", str(resolved)], check=True, capture_output=True,
            text=True, encoding="utf-8", errors="strict", timeout=15,
        ).stdout.strip()
    if not program:
        raise RuntimeError("Git for Windows was not found")
    return program, git_root


def _git(root: Path, *arguments: str, binary: bool = False) -> bytes | str:
    program, git_root = _windows_git_context(root)
    result = subprocess.run(
        [program, "-C", git_root, *arguments], check=True, capture_output=True,
        text=not binary, encoding=None if binary else "utf-8",
        errors=None if binary else "strict", timeout=120,
    )
    return result.stdout


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(BUFFER_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checkout_files(root: Path) -> list[str]:
    raw = _git(
        root, "-c", "core.quotepath=false", "ls-files", "-z", "--cached",
        "--others", "--exclude-standard", binary=True,
    )
    assert isinstance(raw, bytes)
    names = [part.decode("utf-8", errors="strict") for part in raw.split(b"\0") if part]
    return sorted(set(names), key=lambda value: value.encode("utf-8"))


def _release_files(root: Path, manifest: dict[str, object]) -> list[str]:
    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise RuntimeError(f"{RELEASE_MANIFEST} has no files array")
    names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise RuntimeError(f"{RELEASE_MANIFEST} contains an invalid file entry")
        name = str(entry["path"])
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError(f"{RELEASE_MANIFEST} contains an unsafe path: {name!r}")
        names.add(relative.as_posix())

    # Include newly added source files as local release modifications. Runtime
    # and dependency roots are external or explicitly excluded.
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if relative.as_posix() == RELEASE_MANIFEST:
            continue
        if relative.parts and relative.parts[0] in GITLESS_EXCLUDED_ROOTS:
            continue
        name = relative.as_posix()
        if any(name.startswith(prefix) for prefix in GITLESS_EXCLUDED_PREFIXES):
            continue
        names.add(name)
    return sorted(names, key=lambda value: value.encode("utf-8"))


def source_paths(root: Path) -> list[str]:
    """Return the portable source path set without reading file contents."""

    root = root.resolve(strict=True)
    if (root / ".git").exists():
        return _checkout_files(root)
    release_path = root / RELEASE_MANIFEST
    if release_path.is_file():
        release = json.loads(release_path.read_text(encoding="utf-8"))
        if release.get("schema") != "cde2.source-release.v1":
            raise RuntimeError(f"unsupported {RELEASE_MANIFEST} schema")
        return _release_files(root, release)
    raise RuntimeError(
        f"source root contains neither .git nor {RELEASE_MANIFEST}: {root}"
    )


def map_source_reads(read: Callable[[_T], _R], items: Iterable[_T]) -> Iterator[_R]:
    """Overlap independent DrvFS reads and yield results in input order."""
    with ThreadPoolExecutor(max_workers=16) as pool:
        yield from pool.map(read, items)


def _digest_files(root: Path, names: Iterable[str]) -> tuple[str, list[dict[str, object]]]:
    def read_record(name: str) -> dict[str, object]:
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError(f"unsafe source path: {name!r}")
        path = root.joinpath(*relative.parts)
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        if info is not None and stat.S_ISLNK(info.st_mode):
            raise RuntimeError(f"source symlinks are not supported: {name}")
        if info is None or not stat.S_ISREG(info.st_mode):
            return {"path": name, "size": -1, "sha256": hashlib.sha256(b"<missing>").hexdigest()}
        return {"path": name, "size": info.st_size, "sha256": _sha256_file(path)}

    digest = hashlib.sha256()
    records = list(map_source_reads(read_record, names))
    for record in records:
        digest.update(str(record["path"]).encode("utf-8"))
        digest.update(b"\0")
        # Keep this byte contract identical in Windows and WSL: path UTF-8,
        # NUL, lowercase SHA-256 hex ASCII, NUL.
        digest.update(str(record["sha256"]).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest(), records


def _digest_records(
    records: Iterable[dict[str, object]],
) -> tuple[str, list[dict[str, object]]]:
    """Rebuild an identity from already verified per-file digests.

    A source snapshot is immutable for the lifetime of one high-level command.
    Deriving a narrower identity from that snapshot must not reopen the same
    Windows/DrvFS files: the path + NUL + SHA-256 + NUL byte contract is
    sufficient and is identical to :func:`_digest_files`.
    """

    normalized: list[dict[str, object]] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("path"), str):
            raise RuntimeError("source identity contains an invalid file record")
        name = PurePosixPath(str(record["path"])).as_posix()
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or name in seen:
            raise RuntimeError(f"source identity contains an unsafe or duplicate path: {name!r}")
        size = record.get("size")
        file_hash = record.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < -1:
            raise RuntimeError(f"source identity contains an invalid size for {name}")
        if (
            not isinstance(file_hash, str)
            or len(file_hash) != 64
            or any(character not in "0123456789abcdef" for character in file_hash)
        ):
            raise RuntimeError(f"source identity contains an invalid SHA-256 for {name}")
        seen.add(name)
        normalized.append({"path": name, "size": size, "sha256": file_hash})

    digest = hashlib.sha256()
    ordered = sorted(normalized, key=lambda item: str(item["path"]).encode("utf-8"))
    for record in ordered:
        digest.update(str(record["path"]).encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(record["sha256"]).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest(), ordered


def source_identity(root: Path, include_files: bool = False) -> dict[str, object]:
    root = root.resolve(strict=True)
    git_dir = root / ".git"
    release_path = root / RELEASE_MANIFEST
    if git_dir.exists():
        names = _checkout_files(root)
        digest, records = _digest_files(root, names)
        commit = str(_git(root, "rev-parse", "HEAD")).strip()
        status = str(
            _git(root, "status", "--porcelain=v1", "--untracked-files=normal")
        )
        tags = sorted(
            value for value in str(_git(root, "tag", "--points-at", "HEAD")).splitlines()
            if value
        )
        payload: dict[str, object] = {
            "schema": "cde2.source-identity.v1",
            "kind": "git",
            "root": str(root),
            "rootHash": hashlib.sha256(str(root).casefold().encode("utf-8")).hexdigest()[:16],
            "contentDigest": digest,
            "commit": commit,
            "dirty": bool(status),
            "tags": tags,
            "fileCount": len(records),
        }
    elif release_path.is_file():
        release = json.loads(release_path.read_text(encoding="utf-8"))
        if release.get("schema") != "cde2.source-release.v1":
            raise RuntimeError(f"unsupported {RELEASE_MANIFEST} schema")
        names = _release_files(root, release)
        digest, records = _digest_files(root, names)
        payload = {
            "schema": "cde2.source-identity.v1",
            "kind": "release",
            "root": str(root),
            "rootHash": hashlib.sha256(str(root).casefold().encode("utf-8")).hexdigest()[:16],
            "contentDigest": digest,
            "releaseContentDigest": release.get("contentDigest"),
            "commit": release.get("commit"),
            "tag": release.get("tag"),
            "version": release.get("version"),
            "modified": digest != release.get("contentDigest"),
            "fileCount": len(records),
        }
    else:
        raise RuntimeError(
            f"source root contains neither .git nor {RELEASE_MANIFEST}: {root}"
        )
    if include_files:
        payload["files"] = records
    return payload


def runtime_identity_from_source(
    source: dict[str, object],
    include_files: bool = False,
) -> dict[str, object]:
    """Derive location- and Git-independent inputs from a source snapshot.

    Source provenance remains in source_identity(). Only relative file names
    and their content hashes decide whether an existing runtime is current.
    """

    source_files = source.get("files")
    if not isinstance(source_files, list):
        raise RuntimeError("source identity did not provide its files list")
    selected: list[dict[str, object]] = []
    for record in source_files:
        if not isinstance(record, dict) or not isinstance(record.get("path"), str):
            raise RuntimeError("source identity contains an invalid file record")
        name = PurePosixPath(str(record["path"])).as_posix()
        if name in RUNTIME_INCLUDED_FILES or any(name.startswith(prefix) for prefix in RUNTIME_INCLUDED_PREFIXES):
            selected.append(record)
    digest, records = _digest_records(selected)
    # Git reports a deleted tracked file until its deletion is committed.
    # Keep that marker in source provenance, but never in runnable inputs.
    if any(record["size"] == -1 for record in records):
        digest, records = _digest_records(record for record in records if record["size"] != -1)
    payload: dict[str, object] = {
        "schema": "cde2.runtime-input-identity.v2",
        "contentDigest": digest,
        "fileCount": len(records),
    }
    if include_files:
        payload["files"] = records
    return payload


def runtime_identity(root: Path, include_files: bool = False) -> dict[str, object]:
    """Return the content identity for inputs that can change a runtime build.

    Documentation and tests remain part of ``source_identity`` provenance but
    deliberately do not invalidate an already installed runnable payload.
    Each source file is opened at most once; the runtime subset is derived from
    the verified per-file records instead of rereading almost the whole tree.
    """

    source = source_identity(root, include_files=True)
    return runtime_identity_from_source(source, include_files=include_files)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--digest-only", action="store_true")
    parser.add_argument("--include-files", action="store_true")
    parser.add_argument("--kind", choices=("source", "runtime"), default="source")
    args = parser.parse_args()
    try:
        identity_function = source_identity if args.kind == "source" else runtime_identity
        identity = identity_function(args.root, include_files=args.include_files)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise SystemExit(f"[source-identity] ERROR: {exc}") from exc
    if args.digest_only:
        print(identity["contentDigest"])
    else:
        print(json.dumps(identity, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
