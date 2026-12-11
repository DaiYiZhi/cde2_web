#!/usr/bin/env python3
"""Assemble and atomically install an immutable CDE2 WSL runtime payload."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Iterable


BUFFER_SIZE = 1024 * 1024
SCHEMA = "cde2.runtime-manifest.v1"
MANIFEST_NAME = "runtime-manifest.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(BUFFER_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _payload_paths(root: Path) -> Iterable[tuple[Path, str]]:
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix().encode("utf-8")):
        if path.is_symlink():
            raise RuntimeError(f"runtime payload may not contain symlinks: {path}")
        relative = path.relative_to(root).as_posix()
        if not path.is_file() or relative == MANIFEST_NAME:
            continue
        yield path, relative


def payload_files(root: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for path, relative in _payload_paths(root):
        metadata = path.stat()
        records.append(
            {
                "path": relative,
                "size": metadata.st_size,
                "sha256": sha256_file(path),
                "executable": bool(metadata.st_mode & stat.S_IXUSR),
            }
        )
    return records


def canonical_json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("wb") as handle:
        handle.write(canonical_json(value))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def validate_digest(value: str, subject: str) -> str:
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        raise ValueError(f"{subject} must be a lowercase SHA-256 value")
    return normalized


def copy_tree(source: Path, destination: Path) -> None:
    source = source.resolve(strict=True)
    if source.is_symlink():
        raise RuntimeError(f"source directory may not be a symlink: {source}")
    shutil.copytree(source, destination, symlinks=False)


def install_python_source(source: Path, target: Path, label: str) -> None:
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-index",
        "--no-build-isolation",
        "--no-deps",
        "--no-compile",
        "--target",
        str(target),
        str(source),
    ]
    print(f"[runtime] installing {label} into immutable Python layer", flush=True)
    # REBOUNDx's build backend imports the REBOUND staged by the preceding install.
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(target)
    subprocess.run(command, cwd=source, env=environment, check=True)


def copy_licenses(root: Path, destination: Path) -> None:
    candidates: list[tuple[str, Path]] = []
    for component in ("jolt", "rebound", "reboundx"):
        component_root = root / "third_party" / component
        for name in ("LICENSE", "LICENSE.txt", "COPYING", "NOTICE"):
            path = component_root / name
            if path.is_file():
                candidates.append((f"{component}-{name}", path))
    if not candidates:
        raise RuntimeError("no vendored third-party licenses were found")
    destination.mkdir(parents=True, exist_ok=True)
    for name, source in candidates:
        shutil.copy2(source, destination / name)


def verify_manifest(installation: Path, expected_runtime_digest: str) -> dict[str, object]:
    if installation.is_symlink() or not installation.is_dir():
        raise RuntimeError(f"runtime installation is missing or unsafe: {installation}")
    manifest_path = installation / MANIFEST_NAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RuntimeError(f"runtime manifest is missing: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise RuntimeError(f"runtime manifest is not an object: {manifest_path}")
    if manifest.get("schema") != SCHEMA or manifest.get("runtimeDigest") != expected_runtime_digest:
        raise RuntimeError(f"runtime manifest identity mismatch: {manifest_path}")
    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise RuntimeError(f"runtime manifest has no files list: {manifest_path}")
    expected: dict[str, dict[str, object]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise RuntimeError(f"runtime manifest contains an invalid file record: {manifest_path}")
        relative = PurePosixPath(str(entry["path"]))
        name = relative.as_posix()
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or name in ("", ".", MANIFEST_NAME)
            or "\x00" in name
        ):
            raise RuntimeError(f"runtime manifest contains an unsafe path: {relative}")
        if name in expected:
            raise RuntimeError(f"runtime manifest contains a duplicate path: {name}")
        size = entry.get("size")
        checksum = entry.get("sha256")
        executable = entry.get("executable")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or not isinstance(checksum, str)
            or len(checksum) != 64
            or any(character not in "0123456789abcdef" for character in checksum)
            or not isinstance(executable, bool)
        ):
            raise RuntimeError(f"runtime manifest contains an invalid file record: {manifest_path}")
        expected[name] = entry

    seen: set[str] = set()
    for path, name in _payload_paths(installation):
        entry = expected.get(name)
        if entry is None:
            raise RuntimeError(f"installed runtime has an unmanifested file: {path}")
        metadata = path.stat()
        if (
            metadata.st_size != entry["size"]
            or bool(metadata.st_mode & stat.S_IXUSR) != entry["executable"]
            or sha256_file(path) != entry["sha256"]
        ):
            raise RuntimeError(f"installed runtime file does not match its manifest: {path}")
        seen.add(name)
    missing = set(expected).difference(seen)
    if missing:
        missing_path = installation.joinpath(*PurePosixPath(min(missing)).parts)
        raise RuntimeError(f"installed runtime file is missing or unsafe: {missing_path}")
    return manifest


def verify_imports(payload: Path) -> None:
    script = """
from pathlib import Path
import cde2
import rebound
import reboundx
from cde2.maneuvers.native import library
from cde2.sim_core import load_sim_core
assert load_sim_core().cde2_sim_abi_version() == 1
print('[runtime] verified sim_core ABI: 1')
flight = library()
print(f'[runtime] verified flight ABI: {flight.cde2_fc_abi()}, REBOUND header: {flight.cde2_fc_rebound_header().decode()}')
root = Path(__import__('os').environ['CDE2_VERIFY_PAYLOAD']).resolve()
for name, module in [('cde2', cde2), ('rebound', rebound), ('reboundx', reboundx)]:
    origin = Path(module.__file__).resolve()
    if not origin.is_relative_to(root / 'python'):
        raise SystemExit(f'{name} imported outside payload: {origin}')
    print(f'[runtime] verified {name}: {origin}')
"""
    environment = os.environ.copy()
    environment.pop("CDE2_FLIGHT_CORE", None)
    environment.pop("CDE2_SIM_CORE", None)
    environment.update(
        {
            "CDE2_VERIFY_PAYLOAD": str(payload),
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(payload / "python"),
        }
    )
    subprocess.run([sys.executable, "-B", "-c", script], cwd=payload, env=environment, check=True)


def assemble(
    root: Path,
    destination_root: Path,
    frontend: Path,
    jolt: Path,
    flight_core: Path,
    sim_core: Path,
    runtime_digest: str,
    source_digest: str,
    runtime_input_digest: str,
    configuration: str,
    toolchain: dict[str, object],
) -> Path:
    root = root.resolve(strict=True)
    destination_root = destination_root.expanduser().resolve()
    installation = destination_root / configuration / runtime_digest
    if installation.exists():
        verify_manifest(installation, runtime_digest)
        print(f"[runtime] reused immutable installation: {installation}", flush=True)
        return installation

    destination_root.mkdir(parents=True, exist_ok=True)
    stage_parent = destination_root / configuration
    stage_parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{runtime_digest}.staging-", dir=stage_parent))
    try:
        python_target = stage / "python"
        python_target.mkdir(parents=True)
        copy_tree(root / "src" / "cde2", python_target / "cde2")

        # Keep the vendored build order explicit. REBOUNDx imports and links
        # against the REBOUND layer installed by the immediately preceding step.
        install_python_source(root / "third_party" / "rebound", python_target, "REBOUND")
        install_python_source(root / "third_party" / "reboundx", python_target, "REBOUNDx")
        shutil.copy2(flight_core.resolve(strict=True), python_target / "cde2/maneuvers/libcde2_flight_core.so")
        shutil.copy2(sim_core.resolve(strict=True), python_target / "cde2/sim_core/libcde2_sim_core.so")

        copy_tree(frontend.resolve(strict=True), stage / "frontend")
        copy_tree(root / "src" / "frontend" / "godot", stage / "godot")
        (stage / "bin").mkdir()
        shutil.copy2(jolt.resolve(strict=True), stage / "bin" / "JoltConsumer")
        (stage / "bin" / "JoltConsumer").chmod((stage / "bin" / "JoltConsumer").stat().st_mode | stat.S_IXUSR)
        copy_tree(root / "examples", stage / "examples")
        copy_tree(root / "resources", stage / "resources")
        copy_licenses(root, stage / "licenses")
        (stage / "tools").mkdir()
        shutil.copy2(root / "tools" / "runtime" / "runtime.sh", stage / "tools" / "runtime.sh")
        copy_tree(root / "tools" / "ephemeris", stage / "tools" / "ephemeris")

        verify_imports(stage)
        records = payload_files(stage)
        manifest: dict[str, object] = {
            "schema": SCHEMA,
            "runtimeDigest": runtime_digest,
            "runtimeInputDigest": runtime_input_digest,
            "sourceDigest": source_digest,
            "config": configuration,
            "toolchain": toolchain,
            "entrypoints": {
                "operator": "cde2.operator",
                "game": "cde2.game",
                "dashboard": "cde2.dashboard",
                "reboundStream": "cde2.streams.rebound",
                "binaryStream": "cde2.streams.binary",
                "railsStream": "cde2.streams.rails",
                "jolt": "bin/JoltConsumer",
                "flightCore": "python/cde2/maneuvers/libcde2_flight_core.so",
                "simCore": "python/cde2/sim_core/libcde2_sim_core.so",
                "simCoreStream": "cde2.streams.sim_core_streamer",
                "frontend": "frontend",
            },
            "files": records,
        }
        write_json_atomic(stage / "runtime-manifest.json", manifest)
        verify_manifest(stage, runtime_digest)
        try:
            os.replace(stage, installation)
        except FileExistsError:
            verify_manifest(installation, runtime_digest)
        print(f"[runtime] installed immutable payload: {installation}", flush=True)
        return installation
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--root", type=Path, required=True)
    result.add_argument("--destination-root", type=Path, required=True)
    result.add_argument("--frontend", type=Path, required=True)
    result.add_argument("--jolt", type=Path, required=True)
    result.add_argument("--flight-core", type=Path, required=True)
    result.add_argument("--sim-core", type=Path, required=True)
    result.add_argument("--runtime-digest", required=True)
    result.add_argument("--runtime-input-digest", required=True)
    result.add_argument("--source-digest", required=True)
    result.add_argument("--config", choices=("Debug", "Release", "Distribution"), required=True)
    result.add_argument("--toolchain-json", required=True)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        toolchain = json.loads(args.toolchain_json)
        if not isinstance(toolchain, dict):
            raise ValueError("toolchain JSON must be an object")
        installation = assemble(
            root=args.root,
            destination_root=args.destination_root,
            frontend=args.frontend,
            jolt=args.jolt,
            flight_core=args.flight_core,
            sim_core=args.sim_core,
            runtime_digest=validate_digest(args.runtime_digest, "runtime digest"),
            runtime_input_digest=validate_digest(args.runtime_input_digest, "runtime input digest"),
            source_digest=validate_digest(args.source_digest, "source digest"),
            configuration=args.config,
            toolchain=toolchain,
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise SystemExit(f"[runtime] ERROR: {exc}") from exc
    print(f"[build] runtime-installation: {installation}")
    print(f"[build] runtime-manifest: {installation / 'runtime-manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
