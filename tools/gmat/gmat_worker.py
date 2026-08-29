#!/usr/bin/env python3
"""Build, verify, and run an immutable CDE2 GMAT worker payload."""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence


def _find_source_root() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "src" / "cde2" / "gmat_bridge").is_dir():
            return candidate
    raise RuntimeError("could not locate the CDE2 source root")


ROOT = _find_source_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WORKER_MANIFEST_NAME = "worker-manifest.json"
WORKER_MANIFEST_SCHEMA = "cde2.gmat-worker.v1"
WORKER_VERSION = "1.0.0"
PROTOCOL_VERSION = "1"
GMAT_RELEASE = "R2026a"
DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
PAYLOAD_FILES = (
    "src/cde2/__init__.py",
    "src/cde2/gmat_bridge/__init__.py",
    "src/cde2/gmat_bridge/__main__.py",
    "src/cde2/gmat_bridge/backend.py",
    "src/cde2/gmat_bridge/client.py",
    "src/cde2/gmat_bridge/engine.py",
    "src/cde2/gmat_bridge/future.py",
    "src/cde2/gmat_bridge/maneuver.py",
    "src/cde2/gmat_bridge/protocol.py",
    "src/cde2/gmat_bridge/runtime.py",
    "src/cde2/gmat_bridge/server.py",
    "src/cde2/gmat_bridge/supervisor.py",
    "src/cde2/runtime/__init__.py",
    "src/cde2/runtime/paths.py",
    "src/cde2/runtime/source_revision.py",
    "config/environments/conda-lock-win-64.txt",
    "config/environments/environment-gmat-worker.yml",
    "third_party/gmat/R2026a.manifest.json",
    "tools/gmat/gmat_smoke.py",
    "tools/gmat/gmat_worker.py",
)


class WorkerPayloadError(RuntimeError):
    """An immutable worker payload is missing, inconsistent, or corrupt."""


def default_app_root() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "CDE2"
    return Path.home() / ".local" / "share" / "CDE2"


def validate_source_digest(value: str) -> str:
    digest = str(value or "").strip().lower()
    if not DIGEST_PATTERN.fullmatch(digest):
        raise WorkerPayloadError("source digest must be exactly 64 lowercase hexadecimal characters")
    return digest


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def collect_payload_files(source_root: Path) -> list[dict[str, object]]:
    source_root = source_root.resolve(strict=True)
    files: list[dict[str, object]] = []
    for relative_text in PAYLOAD_FILES:
        relative = PurePosixPath(relative_text)
        path = source_root.joinpath(*relative.parts)
        if not path.is_file() or path.is_symlink():
            raise WorkerPayloadError(f"required worker source file is missing or linked: {path}")
        stat_result = path.stat()
        files.append(
            {
                "path": relative.as_posix(),
                "size": stat_result.st_size,
                "sha256": sha256_file(path),
            }
        )
    return files


def payload_digest(source_digest: str, files: Sequence[Mapping[str, object]]) -> str:
    identity = {"sourceDigest": validate_source_digest(source_digest), "files": list(files)}
    return hashlib.sha256(_canonical_json_bytes(identity)).hexdigest()


def _bridge_source_revision(source_root: Path, source_digest: str) -> str:
    git = shutil.which("git.exe") or shutil.which("git")
    if not git:
        return _release_bridge_revision(source_root, source_digest)
    try:
        revision = subprocess.run(
            [git, "-C", str(source_root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=15.0,
        ).stdout.strip()
        status = subprocess.run(
            [git, "-C", str(source_root), "status", "--porcelain=v1", "--untracked-files=normal"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=30.0,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return _release_bridge_revision(source_root, source_digest)
    if not revision or len(revision) > 128:
        raise WorkerPayloadError("Git returned an invalid bridge source revision")
    return f"{revision}-dirty" if status else revision


def _release_bridge_revision(source_root: Path, source_digest: str) -> str:
    release_manifest = source_root / "CDE2_RELEASE.json"
    try:
        payload = json.loads(release_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkerPayloadError(
            "a Git checkout or valid CDE2_RELEASE.json is required to record the bridge revision"
        ) from exc
    if payload.get("schema") != "cde2.source-release.v1":
        raise WorkerPayloadError("CDE2_RELEASE.json has an unsupported schema")
    revision = payload.get("commit")
    if not isinstance(revision, str) or not revision.strip():
        raise WorkerPayloadError("CDE2_RELEASE.json has no source commit")
    return revision.strip()


def worker_manifest(
    *,
    source_digest: str,
    files: Sequence[Mapping[str, object]],
    source_revision: str,
    gmat_dir: Path,
    environment_prefix: Path,
    python_executable: Path,
) -> dict[str, object]:
    digest = validate_source_digest(source_digest)
    normalized_files = [dict(value) for value in files]
    return {
        "schema": WORKER_MANIFEST_SCHEMA,
        "sourceDigest": digest,
        "payloadDigest": payload_digest(digest, normalized_files),
        "sourceRevision": str(source_revision).strip(),
        "release": {
            "worker": WORKER_VERSION,
            "protocol": PROTOCOL_VERSION,
            "gmat": GMAT_RELEASE,
        },
        "runtime": {
            "gmatDir": str(gmat_dir.resolve(strict=False)),
            "environmentPrefix": str(environment_prefix.resolve(strict=False)),
            "python": str(python_executable.resolve(strict=False)),
        },
        "files": normalized_files,
    }


def build_worker_payload(
    source_root: Path,
    workers_root: Path,
    *,
    source_digest: str,
    gmat_dir: Path,
    environment_prefix: Path,
    python_executable: Path,
    source_revision: str | None = None,
    force: bool = False,
) -> Path:
    source_root = source_root.resolve(strict=True)
    workers_root = workers_root.resolve(strict=False)
    digest = validate_source_digest(source_digest)
    files = collect_payload_files(source_root)
    revision = str(source_revision or _bridge_source_revision(source_root, digest)).strip()
    if not revision:
        raise WorkerPayloadError("bridge source revision must not be empty")
    manifest = worker_manifest(
        source_digest=digest,
        files=files,
        source_revision=revision,
        gmat_dir=gmat_dir,
        environment_prefix=environment_prefix,
        python_executable=python_executable,
    )
    workers_root.mkdir(parents=True, exist_ok=True)
    destination = workers_root / digest
    if destination.exists() and not force:
        verify_worker_payload(destination, expected_source_digest=digest)
        return destination
    if destination.exists():
        _remove_readonly_tree(destination)

    staging = Path(tempfile.mkdtemp(prefix=f".{digest}.build-", dir=workers_root))
    try:
        for metadata in files:
            relative = PurePosixPath(str(metadata["path"]))
            source = source_root.joinpath(*relative.parts)
            target = staging.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        (staging / WORKER_MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        verify_worker_payload(
            staging,
            expected_source_digest=digest,
            require_directory_name=False,
        )
        _make_payload_readonly(staging)
        os.replace(staging, destination)
    finally:
        if staging.exists():
            _remove_readonly_tree(staging)
    verify_worker_payload(destination, expected_source_digest=digest)
    return destination


def _load_worker_manifest(worker_dir: Path) -> dict[str, Any]:
    path = worker_dir / WORKER_MANIFEST_NAME
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkerPayloadError(f"could not read worker manifest {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != WORKER_MANIFEST_SCHEMA:
        raise WorkerPayloadError(f"unsupported worker manifest schema: {path}")
    return payload


def verify_worker_payload(
    worker_dir: Path,
    *,
    expected_source_digest: str | None = None,
    require_directory_name: bool = True,
) -> dict[str, Any]:
    worker_dir = worker_dir.resolve(strict=True)
    manifest = _load_worker_manifest(worker_dir)
    source_digest = validate_source_digest(str(manifest.get("sourceDigest", "")))
    if expected_source_digest is not None and source_digest != validate_source_digest(expected_source_digest):
        raise WorkerPayloadError(
            f"worker source digest mismatch: expected {expected_source_digest}, got {source_digest}"
        )
    if require_directory_name and worker_dir.name != source_digest:
        raise WorkerPayloadError(
            f"worker directory name must equal source digest: {worker_dir.name} != {source_digest}"
        )
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise WorkerPayloadError("worker manifest files must be a non-empty array")
    expected_paths: set[str] = set()
    normalized_files: list[dict[str, object]] = []
    for raw in files:
        if not isinstance(raw, dict):
            raise WorkerPayloadError("worker manifest contains an invalid file entry")
        relative = PurePosixPath(str(raw.get("path", "")))
        relative_text = relative.as_posix()
        if relative.is_absolute() or ".." in relative.parts or relative_text in ("", "."):
            raise WorkerPayloadError(f"worker manifest contains an unsafe path: {relative_text!r}")
        if relative_text in expected_paths:
            raise WorkerPayloadError(f"worker manifest contains a duplicate path: {relative_text}")
        size = raw.get("size")
        digest = str(raw.get("sha256", "")).lower()
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise WorkerPayloadError(f"worker manifest has an invalid size: {relative_text}")
        if not DIGEST_PATTERN.fullmatch(digest):
            raise WorkerPayloadError(f"worker manifest has an invalid SHA-256: {relative_text}")
        path = worker_dir.joinpath(*relative.parts)
        if not path.is_file() or path.is_symlink():
            raise WorkerPayloadError(f"worker payload file is missing or linked: {path}")
        actual_size = path.stat().st_size
        actual_digest = sha256_file(path)
        if actual_size != size or actual_digest != digest:
            raise WorkerPayloadError(f"worker payload file failed integrity verification: {path}")
        expected_paths.add(relative_text)
        normalized_files.append({"path": relative_text, "size": size, "sha256": digest})
    actual_paths = {
        path.relative_to(worker_dir).as_posix()
        for path in worker_dir.rglob("*")
        if path.is_file() and path.name != WORKER_MANIFEST_NAME
    }
    if actual_paths != expected_paths:
        extras = sorted(actual_paths - expected_paths)
        missing = sorted(expected_paths - actual_paths)
        raise WorkerPayloadError(f"worker payload file set mismatch; extra={extras}, missing={missing}")
    expected_payload_digest = payload_digest(source_digest, normalized_files)
    if manifest.get("payloadDigest") != expected_payload_digest:
        raise WorkerPayloadError("worker payload digest does not match its file manifest")
    runtime = manifest.get("runtime")
    release = manifest.get("release")
    if not isinstance(runtime, dict) or not isinstance(release, dict):
        raise WorkerPayloadError("worker manifest is missing runtime or release metadata")
    if release.get("gmat") != GMAT_RELEASE or release.get("protocol") != PROTOCOL_VERSION:
        raise WorkerPayloadError("worker manifest release metadata is incompatible")
    if not str(manifest.get("sourceRevision", "")).strip():
        raise WorkerPayloadError("worker manifest has no bridge source revision")
    return manifest


def _make_payload_readonly(root: Path) -> None:
    for path in sorted(root.rglob("*"), reverse=True):
        if path.is_file():
            path.chmod(stat.S_IREAD)
        elif os.name != "nt":
            path.chmod(stat.S_IREAD | stat.S_IEXEC)
    if os.name != "nt":
        root.chmod(stat.S_IREAD | stat.S_IEXEC)


def _make_writable(path: Path) -> None:
    try:
        path.chmod(stat.S_IREAD | stat.S_IWRITE | (stat.S_IEXEC if path.is_dir() else 0))
    except OSError:
        pass


def _remove_readonly_tree(path: Path) -> None:
    if not path.exists():
        return
    for child in path.rglob("*"):
        _make_writable(child)
    _make_writable(path)
    shutil.rmtree(path)


def _same_path(left: object, right: Path) -> bool:
    try:
        left_path = Path(str(left)).resolve(strict=False)
    except (OSError, ValueError):
        return False
    if os.name == "nt":
        return os.path.normcase(str(left_path)) == os.path.normcase(str(right.resolve(strict=False)))
    return left_path == right.resolve(strict=False)


def run_worker(
    worker_dir: Path,
    *,
    source_digest: str,
    python_executable: Path,
    gmat_dir: Path,
    token_file: Path,
    host: str,
    port: int,
    log_file: Path | None = None,
) -> int:
    manifest = verify_worker_payload(worker_dir, expected_source_digest=source_digest)
    runtime = manifest["runtime"]
    assert isinstance(runtime, dict)
    if not _same_path(runtime.get("python"), python_executable):
        raise WorkerPayloadError("worker Python does not match the immutable worker manifest")
    if not _same_path(runtime.get("gmatDir"), gmat_dir):
        raise WorkerPayloadError("GMAT runtime does not match the immutable worker manifest")
    if not token_file.is_file():
        raise WorkerPayloadError(f"GMAT bridge token file was not found: {token_file}")
    token = token_file.read_text(encoding="ascii")
    if (
        token != token.strip()
        or len(token.encode("ascii", errors="strict")) < 32
        or "\r" in token
        or "\n" in token
    ):
        raise WorkerPayloadError("GMAT bridge token file is invalid")
    del token

    app_root = default_app_root()
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    sys.dont_write_bytecode = True
    os.environ["CDE2_GMAT_MANEUVER_TEMP_DIR"] = str(app_root / "temp" / "gmat-maneuver")
    os.environ.pop("CDE2_GMAT_BRIDGE_TOKEN", None)
    worker_root = worker_dir.resolve(strict=True)
    source_layer = worker_root / "src"
    if str(source_layer) not in sys.path:
        sys.path.insert(0, str(source_layer))
    from cde2.gmat_bridge.__main__ import main as run_gmat_bridge

    source_revision = str(manifest["sourceRevision"])
    os.environ["CDE2_SOURCE_REVISION"] = source_revision
    os.environ["CDE2_SOURCE_DIGEST"] = source_digest
    arguments = [
        "--host",
        host,
        "--port",
        str(port),
        "--gmat-dir",
        str(gmat_dir.resolve(strict=True)),
        "--gmat-release",
        GMAT_RELEASE,
        "--source-digest",
        source_digest,
        "--token-file",
        str(token_file.resolve(strict=True)),
    ]
    if log_file is not None:
        arguments.extend(("--log-file", str(log_file.resolve(strict=False))))
    return int(run_gmat_bridge(arguments))


def _parser() -> argparse.ArgumentParser:
    app_root = default_app_root()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    identify = commands.add_parser("identify", help="Describe the worker payload for an authoritative source digest.")
    identify.add_argument("--source-root", type=Path, default=ROOT)
    identify.add_argument("--source-digest", required=True)

    build = commands.add_parser("build", help="Build an immutable worker payload.")
    build.add_argument("--source-root", type=Path, default=ROOT)
    build.add_argument("--workers-root", type=Path, default=app_root / "workers")
    build.add_argument("--source-digest", required=True)
    build.add_argument("--gmat-dir", type=Path, default=app_root / "gmat" / GMAT_RELEASE)
    build.add_argument("--environment-prefix", type=Path, default=app_root / "envs" / "gmat-worker")
    build.add_argument("--python", type=Path, default=app_root / "envs" / "gmat-worker" / "python.exe")
    build.add_argument("--force", action="store_true")

    verify = commands.add_parser("verify", help="Verify an immutable worker payload.")
    verify.add_argument("--worker-dir", type=Path, required=True)
    verify.add_argument("--source-digest", required=True)

    run = commands.add_parser("run", help="Verify and run the authenticated GMAT bridge.")
    run.add_argument("--worker-dir", type=Path, required=True)
    run.add_argument("--source-digest", required=True)
    run.add_argument("--python", type=Path, required=True)
    run.add_argument("--gmat-dir", type=Path, required=True)
    run.add_argument("--token-file", type=Path, required=True)
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8791)
    run.add_argument("--log-file", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "identify":
            files = collect_payload_files(args.source_root)
            digest = validate_source_digest(args.source_digest)
            print(json.dumps({"sourceDigest": digest, "payloadDigest": payload_digest(digest, files)}))
        elif args.command == "build":
            worker_dir = build_worker_payload(
                args.source_root,
                args.workers_root,
                source_digest=args.source_digest,
                gmat_dir=args.gmat_dir,
                environment_prefix=args.environment_prefix,
                python_executable=args.python,
                force=args.force,
            )
            manifest = verify_worker_payload(worker_dir, expected_source_digest=args.source_digest)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "workerDir": str(worker_dir),
                        "manifest": str(worker_dir / WORKER_MANIFEST_NAME),
                        "sourceDigest": manifest["sourceDigest"],
                        "payloadDigest": manifest["payloadDigest"],
                    }
                )
            )
        elif args.command == "verify":
            manifest = verify_worker_payload(args.worker_dir, expected_source_digest=args.source_digest)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "workerDir": str(args.worker_dir.resolve()),
                        "sourceDigest": manifest["sourceDigest"],
                        "payloadDigest": manifest["payloadDigest"],
                    }
                )
            )
        elif args.command == "run":
            return run_worker(
                args.worker_dir,
                source_digest=args.source_digest,
                python_executable=args.python,
                gmat_dir=args.gmat_dir,
                token_file=args.token_file,
                host=args.host,
                port=args.port,
                log_file=args.log_file,
            )
        return 0
    except (WorkerPayloadError, OSError, ValueError) as exc:
        print(f"[gmat-worker] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
