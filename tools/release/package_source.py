#!/usr/bin/env python3
"""Create and verify a deterministic CDE2 source release from a clean tag.

The release payload is read from ``git archive HEAD`` rather than by walking
the working tree. Git is therefore the only source of release files and
ignored, untracked, generated, and secret material cannot enter the archive.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile


# Retained for migration callers/tests which still use stage_source(). Formal
# releases use create_release() and never walk the working tree.
ARCHIVE_DIRECTORY = "CDE2_SourceBuild"
ROOT_EXCLUDED_NAMES = {
    ".git", ".conda", ".claude", ".codex", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".venv", ".vs", ".vscode", ".worktrees", "node_modules",
    "data", "static", "temp", "dist", "out", "build", "bin", "obj", "cache",
    "log", "logs", ARCHIVE_DIRECTORY,
}
EXCLUDED_DIRECTORY_PATTERNS = (
    "__pycache__", "*.egg-info", "Intermediate", "Binaries", "Saved",
    "DerivedDataCache", "lib-debug", "lib-development", "lib-shipping", "lib-test",
)
EXCLUDED_FILE_PATTERNS = (
    "*.pyc", "*.pyo", "*.pyd", "*.dll", "*.exe", "*.lib", "*.exp", "*.obj",
    "*.ilk", "*.pdb", "*.idb", "*.tlog", "*.lastbuildstate", "*.log", "*.tmp",
)
EPHEMERIS_KERNEL_PARTS = ("third_party", "ephemeris", "kernels")
EPHEMERIS_KERNEL_SENTINEL = EPHEMERIS_KERNEL_PARTS + (".gitignore",)
RELEASE_EXTERNAL_ROOTS = frozenset(
    (".codex", ".conda", ".git", "data", "dist", "node_modules", "static", "temp")
)

SEMVER_TAG_PATTERN = re.compile(
    r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
)
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
RELEASE_MANIFEST_NAME = "CDE2_RELEASE.json"
BUFFER_SIZE = 1024 * 1024


@dataclass(frozen=True)
class GitIdentity:
    tag: str
    commit: str
    commit_epoch: int

    @property
    def version(self) -> str:
        return self.tag[1:]


@dataclass(frozen=True)
class PayloadFile:
    path: str
    mode: int
    data: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def _is_release_external_state(path: PurePosixPath) -> bool:
    """Return whether *path* is machine/generated state, never release source.

    The ephemeris kernel directory is excluded as a directory contract rather
    than by a list of known suffixes.  This prevents a newly introduced SPICE
    kernel type or an extensionless download from accidentally making a
    multi-gigabyte source release.  The exact tracked ``kernels/.gitignore``
    sentinel is retained so a release tree keeps the same safety policy.  The
    reviewable ``third_party/ephemeris/README.md`` and
    ``kernels.manifest.json`` are siblings of that directory and remain source
    payload.
    """

    if path.parts and path.parts[0] in RELEASE_EXTERNAL_ROOTS:
        return True
    return (
        path.parts[: len(EPHEMERIS_KERNEL_PARTS)] == EPHEMERIS_KERNEL_PARTS
        and path.parts != EPHEMERIS_KERNEL_SENTINEL
    )


def environment_path(name: str, fallback: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else fallback


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path,
        default=environment_path("CDE2_SOURCE_ROOT", Path(__file__).resolve().parents[2]),
        help="Authoritative Windows Git source root (defaults to CDE2_SOURCE_ROOT).",
    )
    parser.add_argument(
        "--version", default="",
        help="Optional vX.Y.Z or X.Y.Z assertion; the exact Git tag remains authoritative.",
    )
    parser.add_argument(
        "--package-root", type=Path, default=None,
        help="Output directory (defaults to the sibling cde2_runtime/packages directory).",
    )
    parser.add_argument(
        "--verify", type=Path, default=None,
        help="Verify an existing CDE2 source ZIP instead of creating one.",
    )
    return parser.parse_args()


def _git_context(root: Path) -> tuple[str, str]:
    """Return (git program, root argument), using only Windows Git authority."""

    resolved = root.resolve(strict=True)
    if os.name == "nt":
        program = shutil.which("git.exe") or shutil.which("git")
        git_root = str(resolved)
    else:
        program = shutil.which("git.exe")
        wslpath = shutil.which("wslpath")
        if program is None or wslpath is None:
            raise RuntimeError("Windows git.exe and wslpath are required for source packaging")
        converted = subprocess.run(
            [wslpath, "-w", str(resolved)], check=True, capture_output=True,
            text=True, encoding="utf-8", errors="strict", timeout=15,
        )
        git_root = converted.stdout.strip()
    if not program:
        raise RuntimeError("Git for Windows was not found")
    return program, git_root


def _run_git(root: Path, *arguments: str) -> str:
    program, git_root = _git_context(root)
    result = subprocess.run(
        [program, "-C", git_root, *arguments], check=True, capture_output=True,
        text=True, encoding="utf-8", errors="strict", timeout=120,
    )
    return result.stdout


def require_release_identity(root: Path, requested_version: str = "") -> GitIdentity:
    status = _run_git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal")
    if status:
        preview = status.replace("\x00", "\n").strip().splitlines()[:8]
        raise RuntimeError(
            "source packaging requires a clean worktree, including no untracked files"
            + (":\n  " + "\n  ".join(preview) if preview else "")
        )

    commit = _run_git(root, "rev-parse", "HEAD").strip()
    tags = sorted(
        line.strip() for line in _run_git(root, "tag", "--points-at", "HEAD").splitlines()
        if line.strip()
    )
    if len(tags) != 1 or not SEMVER_TAG_PATTERN.fullmatch(tags[0]):
        rendered = ", ".join(tags) if tags else "none"
        raise RuntimeError(
            "HEAD must have exactly one SemVer tag of the form vMAJOR.MINOR.PATCH; "
            f"found: {rendered}"
        )
    tag = tags[0]
    if requested_version:
        expected = requested_version if requested_version.startswith("v") else f"v{requested_version}"
        if expected != tag:
            raise RuntimeError(f"requested version {expected!r} does not match HEAD tag {tag!r}")
    epoch_text = _run_git(root, "show", "-s", "--format=%ct", "HEAD").strip()
    return GitIdentity(tag=tag, commit=commit, commit_epoch=int(epoch_text))


def _archive_tar(root: Path, destination: Path, commit: str) -> None:
    """Stream git archive to disk so large vendored trees do not live in RAM twice."""

    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise RuntimeError(f"refusing to archive an invalid Git commit id: {commit!r}")
    program, git_root = _git_context(root)
    with destination.open("wb") as output:
        process = subprocess.run(
            [program, "-C", git_root, "archive", "--format=tar", commit],
            check=False, stdout=output, stderr=subprocess.PIPE, timeout=300,
        )
    if process.returncode != 0:
        detail = process.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git archive failed: {detail or process.returncode}")


def _payload_from_tar(tar_path: Path) -> list[PayloadFile]:
    payload: list[PayloadFile] = []
    with tarfile.open(tar_path, mode="r:") as archive:
        for member in archive.getmembers():
            relative = PurePosixPath(member.name)
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError(f"git archive returned an unsafe path: {member.name!r}")
            if member.isdir():
                continue
            if not member.isfile():
                raise RuntimeError(
                    f"source release does not permit links or special files: {member.name!r}"
                )
            if _is_release_external_state(relative):
                continue
            stream = archive.extractfile(member)
            if stream is None:
                raise RuntimeError(f"could not read archived source file: {member.name!r}")
            payload.append(PayloadFile(relative.as_posix(), member.mode & 0o777, stream.read()))
    payload.sort(key=lambda item: item.path.encode("utf-8"))
    required = {
        "cde2.ps1",
        "config/environments/conda-lock-linux-64.txt",
        "config/environments/conda-lock-win-64.txt",
        "docs/windows-wsl-install.md",
        "tools/release/env.sh",
        "examples/inputs/many_body_100.bin",
        "src/cde2/__init__.py",
        "src/frontend/package-lock.json",
        "src/native/jolt_consumer/JoltConsumer.cpp",
        "third_party/ephemeris/README.md",
        "third_party/ephemeris/kernels/.gitignore",
        "third_party/ephemeris/kernels.manifest.json",
        "third_party/rebound/LICENSE",
        "third_party/reboundx/LICENSE",
        "third_party/jolt/LICENSE",
    }
    missing = sorted(required - {item.path for item in payload})
    if missing:
        raise RuntimeError("release payload is missing required tracked files: " + ", ".join(missing))
    return payload


def _content_digest(files: list[PayloadFile]) -> str:
    digest = hashlib.sha256()
    for item in files:
        digest.update(item.path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(item.sha256.encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def build_release_manifest(identity: GitIdentity, files: list[PayloadFile]) -> dict[str, object]:
    commit_time = datetime.fromtimestamp(identity.commit_epoch, tz=timezone.utc)
    return {
        "schema": "cde2.source-release.v1",
        "version": identity.version,
        "tag": identity.tag,
        "commit": identity.commit,
        "commitTimeUtc": commit_time.isoformat().replace("+00:00", "Z"),
        "contentDigest": _content_digest(files),
        "files": [
            {"path": item.path, "size": len(item.data), "sha256": item.sha256,
             "mode": f"{item.mode:04o}"}
            for item in files
        ],
        "notes": {
            "maneuvers": "Saved plans and live execution state are user data, excluded from source releases.",
            "joltEvents": "The binary Jolt demo logs collision events; Dashboard event routing is not included.",
        },
    }


def _zip_timestamp(epoch: int) -> tuple[int, int, int, int, int, int]:
    moment = datetime.fromtimestamp(epoch, tz=timezone.utc)
    year = max(moment.year, 1980)
    return (year, moment.month, moment.day, moment.hour, moment.minute, moment.second // 2 * 2)


def _manifest_bytes(manifest: dict[str, object]) -> bytes:
    return (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def write_release_zip(
    destination: Path, identity: GitIdentity, files: list[PayloadFile],
    manifest: dict[str, object],
) -> None:
    prefix = f"cde2_web-{identity.tag}/"
    timestamp = _zip_timestamp(identity.commit_epoch)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    try:
        with zipfile.ZipFile(
            temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9,
            strict_timestamps=True,
        ) as archive:
            for item in files:
                info = zipfile.ZipInfo(prefix + item.path, timestamp)
                info.create_system = 3
                info.external_attr = ((0o100000 | item.mode) & 0xFFFF) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, item.data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            info = zipfile.ZipInfo(prefix + RELEASE_MANIFEST_NAME, timestamp)
            info.create_system = 3
            info.external_attr = (0o100644 & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(
                info, _manifest_bytes(manifest), compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            )
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(BUFFER_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_release_zip(archive_path: Path) -> dict[str, object]:
    archive_path = archive_path.resolve(strict=True)
    with zipfile.ZipFile(archive_path, "r") as archive:
        names = archive.namelist()
        if not names:
            raise RuntimeError("release archive is empty")
        if len(names) != len(set(names)):
            raise RuntimeError("release archive contains duplicate ZIP entries")
        roots = {PurePosixPath(name).parts[0] for name in names if PurePosixPath(name).parts}
        if len(roots) != 1:
            raise RuntimeError("release archive must contain one top-level directory")
        root = next(iter(roots))
        for name in names:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or path.parts[0] != root:
                raise RuntimeError(f"unsafe release archive path: {name!r}")
        manifest_name = f"{root}/{RELEASE_MANIFEST_NAME}"
        try:
            manifest = json.loads(archive.read(manifest_name).decode("utf-8"))
        except KeyError as exc:
            raise RuntimeError(f"release archive lacks {RELEASE_MANIFEST_NAME}") from exc
        if manifest.get("schema") != "cde2.source-release.v1":
            raise RuntimeError("unsupported CDE2 release manifest schema")
        tag = manifest.get("tag")
        commit = manifest.get("commit")
        if not isinstance(tag, str) or not SEMVER_TAG_PATTERN.fullmatch(tag):
            raise RuntimeError("release manifest tag is not vMAJOR.MINOR.PATCH SemVer")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise RuntimeError("release manifest commit is not a 40-character Git object id")
        if root != f"cde2_web-{tag}":
            raise RuntimeError(
                f"release archive root {root!r} does not match manifest tag {tag!r}"
            )
        files = manifest.get("files")
        if not isinstance(files, list):
            raise RuntimeError("release manifest files must be an array")
        expected_names = {manifest_name}
        manifest_paths: set[str] = set()
        digest = hashlib.sha256()
        for entry in files:
            if not isinstance(entry, dict):
                raise RuntimeError("invalid release manifest file entry")
            relative, expected_hash, expected_size = (
                entry.get("path"), entry.get("sha256"), entry.get("size")
            )
            if (
                not isinstance(relative, str)
                or not isinstance(expected_hash, str)
                or not isinstance(expected_size, int)
                or isinstance(expected_size, bool)
                or expected_size < 0
            ):
                raise RuntimeError("invalid release manifest path/hash")
            relative_path = PurePosixPath(relative)
            if (
                not relative
                or relative_path.is_absolute()
                or ".." in relative_path.parts
                or relative_path.as_posix() != relative
            ):
                raise RuntimeError(f"unsafe release manifest path: {relative!r}")
            if relative in manifest_paths:
                raise RuntimeError(f"duplicate release manifest path: {relative!r}")
            if _is_release_external_state(relative_path):
                raise RuntimeError(
                    f"release manifest contains external/generated state: {relative!r}"
                )
            manifest_paths.add(relative)
            if not SHA256_PATTERN.fullmatch(expected_hash):
                raise RuntimeError(f"invalid SHA-256 for {relative!r}")
            name = f"{root}/{relative}"
            expected_names.add(name)
            data = archive.read(name)
            if len(data) != expected_size or hashlib.sha256(data).hexdigest() != expected_hash:
                raise RuntimeError(f"release payload hash mismatch: {relative}")
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(expected_hash.encode("ascii"))
            digest.update(b"\0")
        actual_files = {name for name in names if not name.endswith("/")}
        if actual_files != expected_names:
            extra = sorted(actual_files - expected_names)
            missing = sorted(expected_names - actual_files)
            raise RuntimeError(f"release ZIP file list mismatch; extra={extra[:5]}, missing={missing[:5]}")
        if digest.hexdigest() != manifest.get("contentDigest"):
            raise RuntimeError("release content digest mismatch")
        return manifest


def _write_external_metadata(
    package_root: Path, archive_path: Path, identity: GitIdentity,
    release_manifest: dict[str, object],
) -> tuple[Path, Path]:
    archive_hash = sha256_file(archive_path)
    manifest_path = package_root / f"CDE2-Source-{identity.tag}.manifest.json"
    checksum_path = package_root / f"CDE2-Source-{identity.tag}.sha256"
    external = {
        "schema": "cde2.source-release-artifact.v1", "version": identity.version,
        "tag": identity.tag, "commit": identity.commit,
        "contentDigest": release_manifest["contentDigest"], "archive": archive_path.name,
        "archiveSize": archive_path.stat().st_size, "archiveSha256": archive_hash,
        "releaseManifest": release_manifest,
    }
    manifest_path.write_bytes(_manifest_bytes(external))
    checksum_path.write_text(
        f"{archive_hash}  {archive_path.name}\n", encoding="ascii", newline="\n"
    )
    return manifest_path, checksum_path


def create_release(
    root: Path, package_root: Path, requested_version: str = "",
    *, source_tar: Path | None = None, source_tar_sha256: str = "",
) -> tuple[Path, Path, Path]:
    root = root.resolve(strict=True)
    identity = require_release_identity(root, requested_version)
    package_root.mkdir(parents=True, exist_ok=True)
    runtime_root = environment_path("CDE2_RUNTIME_ROOT", root)
    scratch_parent = runtime_root / "temp" / "package-stage"
    scratch_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="release-", dir=scratch_parent) as temporary:
        tar_path = Path(temporary) / "source.tar"
        if source_tar is None:
            if os.name != "nt":
                raise RuntimeError("Create the source archive with Windows Git through cde2.ps1 package")
            _archive_tar(root, tar_path, identity.commit)
        else:
            # Copy before validating to bind the exact bytes consumed below.
            shutil.copyfile(source_tar, tar_path)
            with tar_path.open("rb") as handle:
                actual_hash = hashlib.file_digest(handle, "sha256").hexdigest()
            if not re.fullmatch(r"[0-9a-f]{64}", source_tar_sha256) or actual_hash != source_tar_sha256:
                raise RuntimeError("Windows source archive checksum mismatch")
        current_head = _run_git(root, "rev-parse", "HEAD").strip()
        if current_head != identity.commit:
            raise RuntimeError(
                "Git HEAD changed while the release payload was being archived; rerun package"
            )
        files = _payload_from_tar(tar_path)
        manifest = build_release_manifest(identity, files)
        archive_path = package_root / f"CDE2-Source-{identity.tag}.zip"
        write_release_zip(archive_path, identity, files, manifest)
    verified = verify_release_zip(archive_path)
    if verified.get("commit") != identity.commit:
        raise RuntimeError("post-write verification returned the wrong source commit")
    manifest_path, checksum_path = _write_external_metadata(
        package_root, archive_path, identity, manifest
    )
    return archive_path, manifest_path, checksum_path


def matches_any(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def stage_source(root: Path, stage_dir: Path) -> None:
    """Legacy filtered copier; not used by the formal release gate."""

    stage_dir.mkdir(parents=True)
    for current_dir, directory_names, file_names in os.walk(root, topdown=True):
        current = Path(current_dir)
        relative_dir = current.relative_to(root)
        kept_directories: list[str] = []
        for name in sorted(directory_names):
            if relative_dir == Path(".") and name in ROOT_EXCLUDED_NAMES:
                continue
            if matches_any(name, EXCLUDED_DIRECTORY_PATTERNS):
                continue
            kept_directories.append(name)
        directory_names[:] = kept_directories
        destination_dir = stage_dir / relative_dir
        destination_dir.mkdir(parents=True, exist_ok=True)
        for name in sorted(file_names):
            if matches_any(name, EXCLUDED_FILE_PATTERNS):
                continue
            source = current / name
            relative_source = PurePosixPath(source.relative_to(root).as_posix())
            if _is_release_external_state(relative_source):
                continue
            shutil.copy2(source, destination_dir / name, follow_symlinks=False)


def main() -> int:
    args = parse_args()
    try:
        if args.verify is not None:
            manifest = verify_release_zip(args.verify)
            print(f"[package] verified {args.verify}: {manifest.get('tag')} {manifest.get('commit')}")
            return 0
        root = args.root.resolve(strict=True)
        package_root = (
            args.package_root or (root.parent / "cde2_runtime" / "packages")
        ).expanduser().resolve()
        archive, manifest, checksum = create_release(
            root, package_root, requested_version=args.version,
        )
        print(f"[package] wrote {archive}")
        print(f"[package] wrote {manifest}")
        print(f"[package] wrote {checksum}")
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        raise SystemExit(f"[package] ERROR: {exc}") from exc


if __name__ == "__main__":
    raise SystemExit(main())
