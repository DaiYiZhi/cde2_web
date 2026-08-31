#!/usr/bin/env python3
"""Install and validate the pinned NASA GMAT Windows runtime.

Remote installation is deliberately fail-closed: the release manifest must
contain both an exact byte count and SHA-256 before this program will contact
the network. A trusted local ZIP or extracted GMAT directory can instead be
supplied with ``--gmat-source``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import BinaryIO, Callable, Mapping


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_VERSION = "R2026a"
DEFAULT_MANIFEST = ROOT / "third_party" / "gmat" / "R2026a.manifest.json"
SOURCEFORGE_BASE = "https://downloads.sourceforge.net/project/gmat/GMAT"
MAX_DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
MAX_ARCHIVE_FILES = 100_000
MAX_EXTRACTED_BYTES = 16 * 1024 * 1024 * 1024
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class GmatInstallError(RuntimeError):
    """A fail-closed GMAT acquisition or validation error."""


@dataclass(frozen=True, slots=True)
class ReleaseManifest:
    version: str
    archive_name: str
    url: str
    expected_bytes: int | None
    sha256: str | None
    required_files: tuple[str, ...]

    @property
    def remote_integrity_configured(self) -> bool:
        return self.expected_bytes is not None and self.sha256 is not None


@dataclass(frozen=True, slots=True)
class ArtifactIdentity:
    bytes: int
    sha256: str


def default_app_root() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "CDE2"
    return Path.home() / ".local" / "share" / "CDE2"


def gmat_url(version: str) -> str:
    """Backward-compatible URL helper for the official SourceForge layout."""

    return f"{SOURCEFORGE_BASE}/GMAT-{version}/gmat-win-{version}.zip"


def load_manifest(path: Path = DEFAULT_MANIFEST) -> ReleaseManifest:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GmatInstallError(f"could not read GMAT release manifest {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schemaVersion") != 1:
        raise GmatInstallError(f"unsupported GMAT release manifest schema: {path}")

    version = _required_text(payload, "version")
    archive_name = _required_text(payload, "archiveName")
    url = _required_text(payload, "url")
    expected_bytes = payload.get("expectedBytes")
    if expected_bytes is not None and (
        not isinstance(expected_bytes, int) or isinstance(expected_bytes, bool) or expected_bytes <= 0
    ):
        raise GmatInstallError("manifest expectedBytes must be a positive integer or null")
    raw_sha256 = payload.get("sha256")
    sha256 = None if raw_sha256 is None else str(raw_sha256).strip().lower()
    if sha256 is not None and not SHA256_PATTERN.fullmatch(sha256):
        raise GmatInstallError("manifest sha256 must be 64 lowercase hexadecimal characters or null")
    required = payload.get("requiredFiles")
    if not isinstance(required, list) or not required:
        raise GmatInstallError("manifest requiredFiles must be a non-empty array")
    required_files: list[str] = []
    for value in required:
        text = str(value).replace("\\", "/").strip("/")
        path_value = PurePosixPath(text)
        if not text or path_value.is_absolute() or ".." in path_value.parts:
            raise GmatInstallError(f"invalid requiredFiles entry: {value!r}")
        required_files.append(path_value.as_posix())
    return ReleaseManifest(
        version=version,
        archive_name=archive_name,
        url=url,
        expected_bytes=expected_bytes,
        sha256=sha256,
        required_files=tuple(required_files),
    )


def _required_text(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise GmatInstallError(f"manifest {name} must be a non-empty string")
    return value.strip()


def file_identity(path: Path) -> ArtifactIdentity:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(DOWNLOAD_CHUNK_BYTES), b""):
            size += len(chunk)
            digest.update(chunk)
    return ArtifactIdentity(bytes=size, sha256=digest.hexdigest())


def directory_identity(root: Path) -> ArtifactIdentity:
    """Hash a local extracted source by relative path, size, and file bytes."""

    digest = hashlib.sha256()
    total = 0
    files: list[Path] = []
    for current, directory_names, file_names in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        if _is_link_or_reparse(current_path):
            raise GmatInstallError(f"links are not allowed in a GMAT source directory: {current_path}")
        for name in directory_names:
            child = current_path / name
            if _is_link_or_reparse(child):
                raise GmatInstallError(f"links are not allowed in a GMAT source directory: {child}")
        files.extend(current_path / name for name in file_names)
    for path in sorted(files, key=lambda candidate: candidate.relative_to(root).as_posix().encode("utf-8")):
        if _is_link_or_reparse(path):
            raise GmatInstallError(f"links are not allowed in a GMAT source directory: {path}")
        relative = path.relative_to(root).as_posix().encode("utf-8")
        size = path.stat().st_size
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(size.to_bytes(8, "big"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(DOWNLOAD_CHUNK_BYTES), b""):
                total += len(chunk)
                digest.update(chunk)
    return ArtifactIdentity(bytes=total, sha256=digest.hexdigest())


def verify_artifact(
    path: Path,
    *,
    expected_bytes: int | None,
    expected_sha256: str | None,
) -> ArtifactIdentity:
    if not path.is_file():
        raise GmatInstallError(f"GMAT archive was not found: {path}")
    identity = file_identity(path)
    if expected_bytes is not None and identity.bytes != expected_bytes:
        raise GmatInstallError(
            f"GMAT archive size mismatch: expected {expected_bytes}, got {identity.bytes}: {path}"
        )
    if expected_sha256 is not None and identity.sha256 != expected_sha256.lower():
        raise GmatInstallError(
            f"GMAT archive SHA-256 mismatch: expected {expected_sha256.lower()}, "
            f"got {identity.sha256}: {path}"
        )
    return identity


def _open_url(request: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout)


def download_verified(
    manifest: ReleaseManifest,
    downloads_dir: Path,
    *,
    force: bool = False,
    timeout: float = 60.0,
    attempts: int = MAX_DOWNLOAD_ATTEMPTS,
    opener: Callable[[urllib.request.Request, float], BinaryIO] = _open_url,
    sleeper: Callable[[float], None] = time.sleep,
) -> Path:
    """Download with a resumable ``.part`` file and strict final integrity."""

    if not manifest.remote_integrity_configured:
        raise GmatInstallError(
            "remote GMAT installation is disabled because the release manifest does not contain "
            "both expectedBytes and sha256; supply --gmat-source with a trusted local ZIP or directory"
        )
    if attempts < 1 or attempts > MAX_DOWNLOAD_ATTEMPTS:
        raise GmatInstallError(f"download attempts must be between 1 and {MAX_DOWNLOAD_ATTEMPTS}")
    if timeout <= 0.0 or timeout > 300.0:
        raise GmatInstallError("download timeout must be greater than zero and no more than 300 seconds")

    downloads_dir.mkdir(parents=True, exist_ok=True)
    archive = downloads_dir / manifest.archive_name
    partial = archive.with_suffix(archive.suffix + ".part")
    if archive.exists() and not force:
        verify_artifact(
            archive,
            expected_bytes=manifest.expected_bytes,
            expected_sha256=manifest.sha256,
        )
        return archive
    if force:
        archive.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)

    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            _download_once(
                manifest.url,
                partial,
                expected_bytes=manifest.expected_bytes,
                timeout=timeout,
                opener=opener,
            )
            verify_artifact(
                partial,
                expected_bytes=manifest.expected_bytes,
                expected_sha256=manifest.sha256,
            )
            os.replace(partial, archive)
            return archive
        except (OSError, urllib.error.URLError, urllib.error.HTTPError, GmatInstallError) as exc:
            last_error = exc
            if attempt == attempts:
                break
            sleeper(min(2.0, 0.25 * (2 ** (attempt - 1))))
    raise GmatInstallError(f"GMAT download failed after {attempts} attempts: {last_error}") from last_error


def _download_once(
    url: str,
    partial: Path,
    *,
    expected_bytes: int,
    timeout: float,
    opener: Callable[[urllib.request.Request, float], BinaryIO],
) -> None:
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > expected_bytes:
        raise GmatInstallError(
            f"partial GMAT archive exceeds expected size ({offset} > {expected_bytes}): {partial}"
        )
    if offset == expected_bytes:
        return

    headers = {"User-Agent": "cde2-gmat-installer/1"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    response = opener(request, timeout)
    try:
        status = int(getattr(response, "status", 200) or 200)
        append = offset > 0 and status == 206
        if offset and status not in (200, 206):
            raise GmatInstallError(f"server returned HTTP {status} for a resumed GMAT download")
        if append:
            content_range = str(getattr(response, "headers", {}).get("Content-Range", ""))
            if not content_range.startswith(f"bytes {offset}-"):
                raise GmatInstallError(
                    f"server returned an invalid Content-Range for resume: {content_range or 'missing'}"
                )
        mode = "ab" if append else "wb"
        written = offset if append else 0
        with partial.open(mode) as output:
            while True:
                chunk = response.read(DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > expected_bytes:
                    raise GmatInstallError(
                        f"download exceeded manifest size ({written} > {expected_bytes})"
                    )
                output.write(chunk)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def _safe_member_path(name: str) -> PurePosixPath:
    normalized = name.replace("\\", "/")
    posix = PurePosixPath(normalized)
    windows = PureWindowsPath(name)
    if (
        not normalized
        or normalized.startswith("/")
        or posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or ".." in posix.parts
    ):
        raise GmatInstallError(f"unsafe path in GMAT ZIP: {name!r}")
    return posix


def safe_extract_zip(archive: Path, destination: Path) -> None:
    """Extract a ZIP without accepting traversal, links, or special files."""

    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive) as bundle:
        infos = bundle.infolist()
        if len(infos) > MAX_ARCHIVE_FILES:
            raise GmatInstallError(f"GMAT ZIP contains too many entries: {len(infos)}")
        total = 0
        for info in infos:
            relative = _safe_member_path(info.filename)
            total += int(info.file_size)
            if total > MAX_EXTRACTED_BYTES:
                raise GmatInstallError("GMAT ZIP exceeds the maximum extracted size")
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(unix_mode)
            if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise GmatInstallError(f"links and special files are not allowed in GMAT ZIP: {info.filename}")
            if info.flag_bits & 0x1:
                raise GmatInstallError(f"encrypted entries are not allowed in GMAT ZIP: {info.filename}")
            target = destination.joinpath(*relative.parts)
            if info.is_dir() or info.filename.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info, "r") as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, length=DOWNLOAD_CHUNK_BYTES)


def _copy_source_directory(source: Path, destination: Path) -> None:
    for current, directory_names, file_names in os.walk(source, topdown=True, followlinks=False):
        current_path = Path(current)
        relative = current_path.relative_to(source)
        if _is_link_or_reparse(current_path):
            raise GmatInstallError(f"links are not allowed in a GMAT source directory: {current_path}")
        destination_dir = destination / relative
        destination_dir.mkdir(parents=True, exist_ok=True)
        for name in tuple(directory_names):
            child = current_path / name
            if _is_link_or_reparse(child):
                raise GmatInstallError(f"links are not allowed in a GMAT source directory: {child}")
        for name in file_names:
            source_file = current_path / name
            if _is_link_or_reparse(source_file):
                raise GmatInstallError(f"links are not allowed in a GMAT source directory: {source_file}")
            shutil.copy2(source_file, destination_dir / name)


def _is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        attributes = path.stat(follow_symlinks=False).st_file_attributes
    except (AttributeError, OSError):
        return False
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def discover_runtime_root(extracted_root: Path, required_files: tuple[str, ...]) -> Path:
    if _has_required_files(extracted_root, required_files):
        return extracted_root
    candidates = [path for path in extracted_root.iterdir() if path.is_dir()]
    matching = [path for path in candidates if _has_required_files(path, required_files)]
    if len(matching) == 1:
        return matching[0]
    raise GmatInstallError(
        f"could not locate a single GMAT {DEFAULT_VERSION} runtime root under {extracted_root}"
    )


def _has_required_files(root: Path, required_files: tuple[str, ...]) -> bool:
    return all((root / Path(relative)).is_file() for relative in required_files)


def validate_runtime(
    root: Path,
    manifest: ReleaseManifest,
    *,
    python_executable: Path | None = None,
    regenerate_startup: bool = False,
    probe_binding: bool = False,
) -> Path:
    root = root.resolve(strict=True)
    missing = [relative for relative in manifest.required_files if not (root / relative).is_file()]
    if missing:
        raise GmatInstallError("GMAT runtime is incomplete; missing: " + ", ".join(missing))
    if manifest.version != DEFAULT_VERSION:
        raise GmatInstallError(
            f"this installer supports {DEFAULT_VERSION}, not manifest version {manifest.version}"
        )

    startup = root / "bin" / "api_startup_file.txt"
    if regenerate_startup or not startup.is_file():
        executable = (python_executable or Path(sys.executable)).resolve()
        _require_python_311(executable)
        builder = root / "api" / "BuildApiStartupFile.py"
        try:
            completed = subprocess.run(
                [str(executable), str(builder)],
                cwd=builder.parent,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise GmatInstallError(f"could not run GMAT API startup builder: {exc}") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()[-2000:]
            raise GmatInstallError(f"GMAT API startup builder failed: {detail or completed.returncode}")
    if not startup.is_file():
        raise GmatInstallError(f"GMAT API startup file was not created: {startup}")
    text = startup.read_text(encoding="utf-8", errors="replace").replace("\\", "/").casefold()
    expected = str(root).replace("\\", "/").rstrip("/").casefold() + "/"
    if expected not in text:
        raise GmatInstallError(f"GMAT API startup file does not reference the installed runtime: {root}")

    if probe_binding:
        executable = (python_executable or Path(sys.executable)).resolve()
        _require_python_311(executable)
        bin_dir = root / "bin"
        probe = (
            "import sys;"
            f"sys.path.insert(0,{str(bin_dir)!r});"
            "import gmatpy;"
            "print(getattr(gmatpy,'__name__','gmatpy'))"
        )
        env = os.environ.copy()
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        completed = subprocess.run(
            [str(executable), "-c", probe],
            cwd=bin_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60.0,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()[-2000:]
            raise GmatInstallError(f"GMAT Python 3.11 binding probe failed: {detail or completed.returncode}")
    return startup


def _require_python_311(executable: Path) -> None:
    if executable == Path(sys.executable).resolve() and sys.version_info[:2] == (3, 11):
        return
    completed = subprocess.run(
        [str(executable), "-c", "import sys;raise SystemExit(sys.version_info[:2]!=(3,11))"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15.0,
        check=False,
    )
    if completed.returncode != 0:
        raise GmatInstallError(f"GMAT worker requires Python 3.11: {executable}")


def install_from_source(
    source: Path,
    install_dir: Path,
    manifest: ReleaseManifest,
    *,
    force: bool = False,
    python_executable: Path | None = None,
    probe_binding: bool = False,
    archive_identity: ArtifactIdentity | None = None,
) -> Path:
    """Validate a local ZIP/directory in staging and atomically promote it."""

    install_dir = install_dir.expanduser().resolve(strict=False)
    if install_dir.exists() and not force:
        validate_runtime(
            install_dir,
            manifest,
            python_executable=python_executable,
            regenerate_startup=True,
            probe_binding=probe_binding,
        )
        return install_dir

    # Resolve the external source only when an import is actually required.
    # A persistent bootstrap preference may legitimately disappear after a
    # verified managed runtime has been installed.
    source = source.expanduser().resolve(strict=True)
    if install_dir.exists() and source == install_dir:
        validate_runtime(
            install_dir,
            manifest,
            python_executable=python_executable,
            regenerate_startup=True,
            probe_binding=probe_binding,
        )
        return install_dir

    install_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{install_dir.name}.install-", dir=install_dir.parent))
    promoted_source: Path | None = None
    backup: Path | None = None
    try:
        extracted = staging / "extracted"
        if source.is_file():
            if source.suffix.casefold() != ".zip":
                raise GmatInstallError(f"--gmat-source file must be a ZIP archive: {source}")
            identity = archive_identity or file_identity(source)
            safe_extract_zip(source, extracted)
        elif source.is_dir():
            identity = archive_identity or directory_identity(source)
            extracted.mkdir()
            _copy_source_directory(source, extracted)
        else:
            raise GmatInstallError(f"unsupported GMAT source: {source}")

        runtime_root = discover_runtime_root(extracted, manifest.required_files)
        validate_runtime(
            runtime_root,
            manifest,
            python_executable=python_executable,
            regenerate_startup=True,
            probe_binding=probe_binding,
        )
        install_metadata = {
            "schemaVersion": 1,
            "version": manifest.version,
            "sourceKind": "zip" if source.is_file() else "directory",
            "sourceBytes": identity.bytes if identity else None,
            "sourceSha256": identity.sha256 if identity else None,
        }
        (runtime_root / "cde2-install-manifest.json").write_text(
            json.dumps(install_metadata, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        if runtime_root == extracted:
            promoted_source = staging / "runtime"
            extracted.rename(promoted_source)
        else:
            promoted_source = runtime_root
        if install_dir.exists():
            backup = install_dir.with_name(f".{install_dir.name}.old-{uuid.uuid4().hex}")
            install_dir.rename(backup)
        os.replace(promoted_source, install_dir)
        promoted_source = None
        try:
            validate_runtime(
                install_dir,
                manifest,
                python_executable=python_executable,
                regenerate_startup=True,
                probe_binding=probe_binding,
            )
        except Exception:
            if install_dir.exists():
                shutil.rmtree(install_dir, ignore_errors=True)
            if backup is not None and backup.exists():
                backup.rename(install_dir)
                backup = None
            raise
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=False)
            backup = None
        return install_dir
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if backup is not None and backup.exists() and not install_dir.exists():
            backup.rename(install_dir)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    app_root = default_app_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--version", default=DEFAULT_VERSION, help=argparse.SUPPRESS)
    parser.add_argument("--downloads-dir", type=Path, default=app_root / "downloads")
    parser.add_argument("--install-dir", type=Path, default=app_root / "gmat" / DEFAULT_VERSION)
    parser.add_argument("--gmat-source", "--source", type=Path, default=None)
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--skip-binding-probe", action="store_true")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--attempts", type=int, choices=range(1, MAX_DOWNLOAD_ATTEMPTS + 1), default=3)
    # Legacy options retained so old invocations fail clearly instead of being
    # misinterpreted. ``--root`` maps only the download cache location.
    parser.add_argument("--root", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--no-extract", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        manifest = load_manifest(args.manifest)
        if args.version != manifest.version:
            raise GmatInstallError(
                f"requested GMAT version {args.version!r} does not match manifest {manifest.version!r}"
            )
        if args.root is not None:
            args.downloads_dir = args.root / "downloads"
        if args.check:
            validate_runtime(
                args.install_dir,
                manifest,
                python_executable=args.python,
                regenerate_startup=True,
                probe_binding=not args.skip_binding_probe,
            )
            print(json.dumps({"ok": True, "version": manifest.version, "gmatDir": str(args.install_dir.resolve())}))
            return 0

        source = args.gmat_source
        archive_identity: ArtifactIdentity | None = None
        if source is None and args.install_dir.is_dir() and not args.force:
            validate_runtime(
                args.install_dir,
                manifest,
                python_executable=args.python,
                regenerate_startup=True,
                probe_binding=not args.skip_binding_probe,
            )
            print(json.dumps({"ok": True, "version": manifest.version, "gmatDir": str(args.install_dir.resolve())}))
            return 0
        if source is None:
            source = download_verified(
                manifest,
                args.downloads_dir,
                force=args.force,
                timeout=args.timeout,
                attempts=args.attempts,
            )
            archive_identity = verify_artifact(
                source,
                expected_bytes=manifest.expected_bytes,
                expected_sha256=manifest.sha256,
            )
        elif source.is_file():
            # A supplied local archive is intentionally allowed while the
            # official hash is unconfigured. Its observed identity is still
            # recorded in the installed manifest.
            archive_identity = verify_artifact(
                source,
                expected_bytes=manifest.expected_bytes if manifest.remote_integrity_configured else None,
                expected_sha256=manifest.sha256 if manifest.remote_integrity_configured else None,
            )
        if args.no_extract:
            if source is None or not source.is_file():
                raise GmatInstallError("--no-extract requires a ZIP source")
            print(str(source))
            return 0

        installed = install_from_source(
            source,
            args.install_dir,
            manifest,
            force=args.force,
            python_executable=args.python,
            probe_binding=not args.skip_binding_probe,
            archive_identity=archive_identity,
        )
        print(json.dumps({"ok": True, "version": manifest.version, "gmatDir": str(installed)}))
        return 0
    except (GmatInstallError, OSError, zipfile.BadZipFile) as exc:
        print(f"[gmat-install] ERROR: {exc}", file=sys.stderr)
        return 1


# Compatibility shims for callers of the previous module API.
def download(url: str, output: Path, force: bool = False) -> None:
    del url, output, force
    raise GmatInstallError(
        "unverified download(url, output) is disabled; use download_verified() with a configured manifest"
    )


def extract(zip_path: Path, install_dir: Path, force: bool = False) -> None:
    manifest = load_manifest()
    install_from_source(zip_path, install_dir, manifest, force=force, probe_binding=False)


def validate_install(install_dir: Path) -> None:
    validate_runtime(install_dir, load_manifest(), regenerate_startup=False, probe_binding=False)


if __name__ == "__main__":
    raise SystemExit(main())
