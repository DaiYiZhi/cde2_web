from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tarfile
import zipfile

import pytest

from tools.release import package_source


def _identity() -> package_source.GitIdentity:
    return package_source.GitIdentity(
        tag="v1.2.3",
        commit="a" * 40,
        commit_epoch=int(datetime(2026, 1, 2, 3, 4, 6, tzinfo=timezone.utc).timestamp()),
    )


def _files() -> list[package_source.PayloadFile]:
    return [
        package_source.PayloadFile("README.md", 0o644, b"hello\n"),
        package_source.PayloadFile("cde2.ps1", 0o644, b"param()\n"),
        package_source.PayloadFile("config/environments/conda-lock-linux-64.txt", 0o644, b"lock\n"),
        package_source.PayloadFile("src/cde2/__init__.py", 0o644, b"\n"),
        package_source.PayloadFile("src/frontend/package-lock.json", 0o644, b"{}\n"),
        package_source.PayloadFile("src/native/jolt_consumer/JoltConsumer.cpp", 0o644, b"// source\n"),
        package_source.PayloadFile("third_party/ephemeris/README.md", 0o644, b"download manifest\n"),
        package_source.PayloadFile("third_party/ephemeris/kernels/.gitignore", 0o644, b"*\n!.gitignore\n"),
        package_source.PayloadFile("third_party/ephemeris/kernels.manifest.json", 0o644, b"{}\n"),
        package_source.PayloadFile("third_party/rebound/LICENSE", 0o644, b"license\n"),
        package_source.PayloadFile("tools/release/tool.sh", 0o755, b"#!/bin/sh\nexit 0\n"),
        package_source.PayloadFile("tools/runtime/runtime.sh", 0o755, b"#!/bin/sh\nexit 0\n"),
        package_source.PayloadFile("examples/inputs/many_body_100.bin", 0o644, b"fixture"),
    ]


def test_deterministic_release_zip_and_manifest_verification(tmp_path: Path) -> None:
    identity = _identity()
    files = _files()
    manifest = package_source.build_release_manifest(identity, files)
    first = tmp_path / "first.zip"
    second = tmp_path / "second.zip"

    package_source.write_release_zip(first, identity, files, manifest)
    package_source.write_release_zip(second, identity, files, manifest)

    assert package_source.sha256_file(first) == package_source.sha256_file(second)
    verified = package_source.verify_release_zip(first)
    assert verified["tag"] == "v1.2.3"
    assert verified["commit"] == "a" * 40
    assert verified["contentDigest"] == manifest["contentDigest"]


def test_release_zip_rejects_payload_tampering(tmp_path: Path) -> None:
    identity = _identity()
    files = _files()
    manifest = package_source.build_release_manifest(identity, files)
    original = tmp_path / "original.zip"
    package_source.write_release_zip(original, identity, files, manifest)

    corrupt = tmp_path / "corrupt.zip"
    with zipfile.ZipFile(original, "r") as source, zipfile.ZipFile(corrupt, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename.endswith("README.md"):
                data = b"tampered\n"
            target.writestr(info, data)

    with pytest.raises(RuntimeError, match="hash mismatch"):
        package_source.verify_release_zip(corrupt)


def test_release_zip_rejects_duplicate_entries_and_wrong_root(tmp_path: Path) -> None:
    identity = _identity()
    files = _files()
    manifest = package_source.build_release_manifest(identity, files)
    original = tmp_path / "original.zip"
    package_source.write_release_zip(original, identity, files, manifest)

    duplicate = tmp_path / "duplicate.zip"
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(original, "r") as source, zipfile.ZipFile(duplicate, "w") as target:
            for info in source.infolist():
                target.writestr(info, source.read(info.filename))
            target.writestr("cde2_web-v1.2.3/README.md", b"ambiguous")
    with pytest.raises(RuntimeError, match="duplicate ZIP entries"):
        package_source.verify_release_zip(duplicate)

    wrong_root = tmp_path / "wrong-root.zip"
    with zipfile.ZipFile(original, "r") as source, zipfile.ZipFile(wrong_root, "w") as target:
        for info in source.infolist():
            renamed = zipfile.ZipInfo(
                info.filename.replace("cde2_web-v1.2.3/", "unexpected-root/", 1),
                info.date_time,
            )
            renamed.external_attr = info.external_attr
            renamed.create_system = info.create_system
            renamed.compress_type = info.compress_type
            target.writestr(renamed, source.read(info.filename))
    with pytest.raises(RuntimeError, match="does not match manifest tag"):
        package_source.verify_release_zip(wrong_root)


def test_release_zip_contains_classified_source_and_no_external_state(tmp_path: Path) -> None:
    identity = _identity()
    files = _files()
    manifest = package_source.build_release_manifest(identity, files)
    archive_path = tmp_path / "release.zip"
    package_source.write_release_zip(archive_path, identity, files, manifest)

    verified = package_source.verify_release_zip(archive_path)
    paths = {entry["path"] for entry in verified["files"]}
    required = {
        "cde2.ps1",
        "config/environments/conda-lock-linux-64.txt",
        "src/cde2/__init__.py",
        "src/frontend/package-lock.json",
        "src/native/jolt_consumer/JoltConsumer.cpp",
        "third_party/ephemeris/README.md",
        "third_party/ephemeris/kernels/.gitignore",
        "third_party/ephemeris/kernels.manifest.json",
        "third_party/rebound/LICENSE",
        "tools/runtime/runtime.sh",
        "examples/inputs/many_body_100.bin",
    }
    assert required <= paths
    forbidden_roots = {
        ".git",
        ".conda",
        "data",
        "static",
        "temp",
        "dist",
        "node_modules",
    }
    assert not {Path(path).parts[0] for path in paths} & forbidden_roots
    assert "maneuvers" in verified["notes"]
    assert "excluded" in verified["notes"]["maneuvers"]


def _required_tar_paths() -> tuple[str, ...]:
    return (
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
    )


def _write_tar(path: Path, names: tuple[str, ...]) -> None:
    with tarfile.open(path, "w") as archive:
        for name in names:
            data = f"payload:{name}\n".encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            from io import BytesIO

            archive.addfile(info, BytesIO(data))


def test_git_archive_payload_requires_new_layout_contract(tmp_path: Path) -> None:
    tar_path = tmp_path / "source.tar"
    required = _required_tar_paths()
    downloaded_kernels = (
        "third_party/ephemeris/kernels/de440.bsp",
        "third_party/ephemeris/kernels/naif0012.tls",
        "third_party/ephemeris/kernels/future-extension.dsk",
        "third_party/ephemeris/kernels/extensionless-kernel",
        "temp/ephemeris/outputs/solar_system_de440.json",
        "temp/ephemeris/rails/solar_system_de440.trk",
        "data/ephemeris/legacy-kernel.bsp",
    )
    _write_tar(tar_path, required + downloaded_kernels)
    files = package_source._payload_from_tar(tar_path)
    assert {item.path for item in files} == set(required)
    assert any(item.path.startswith("third_party/") for item in files)
    assert any(item.path.startswith("src/") for item in files)
    assert any(item.path.startswith("tools/") for item in files)

    missing_tar = tmp_path / "missing.tar"
    _write_tar(missing_tar, required[:-1])
    with pytest.raises(RuntimeError, match="missing required tracked files"):
        package_source._payload_from_tar(missing_tar)


@pytest.mark.parametrize(
    "relative",
    (
        "third_party/ephemeris/kernels/de440.bsp",
        "third_party/ephemeris/kernels/future-extension.dsk",
        "third_party/ephemeris/kernels/extensionless-kernel",
        "temp/ephemeris/rails/solar_system_de440.trk",
    ),
)
def test_release_verifier_rejects_ephemeris_external_state(
    tmp_path: Path, relative: str,
) -> None:
    identity = _identity()
    files = _files() + [package_source.PayloadFile(relative, 0o644, b"machine state")]
    manifest = package_source.build_release_manifest(identity, files)
    archive_path = tmp_path / "invalid-release.zip"
    package_source.write_release_zip(archive_path, identity, files, manifest)

    with pytest.raises(RuntimeError, match="external/generated state"):
        package_source.verify_release_zip(archive_path)


def test_legacy_stage_filter_keeps_classified_source_and_excludes_state(tmp_path: Path) -> None:
    source = tmp_path / "source"
    for relative in (
        "src/cde2/module.py",
        "src/frontend/src/App.vue",
        "src/native/jolt_consumer/JoltConsumer.cpp",
        "third_party/ephemeris/README.md",
        "third_party/ephemeris/kernels.manifest.json",
        "third_party/ephemeris/kernels/local.bsp",
        "third_party/ephemeris/kernels/naif0012.tls",
        "third_party/ephemeris/kernels/future-extension.dsk",
        "third_party/ephemeris/kernels/extensionless-kernel",
        "third_party/ephemeris/kernels/.gitignore",
        "third_party/rebound/LICENSE",
        "tools/runtime/runtime.sh",
        "config/environments/environment-wsl.yml",
        "examples/inputs/many_body_100.bin",
        "resources/ephemeris/README.md",
        "static/index.html",
        "temp/ephemeris/outputs/solar_system_de440.json",
        "temp/ephemeris/rails/solar_system_de440.trk",
        "node_modules/pkg/index.js",
        ".codex/config.toml",
    ):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
    stage = tmp_path / "stage"
    package_source.stage_source(source, stage)

    for relative in (
        "src/cde2/module.py",
        "src/frontend/src/App.vue",
        "src/native/jolt_consumer/JoltConsumer.cpp",
        "third_party/ephemeris/README.md",
        "third_party/ephemeris/kernels.manifest.json",
        "third_party/ephemeris/kernels/.gitignore",
        "third_party/rebound/LICENSE",
        "tools/runtime/runtime.sh",
        "config/environments/environment-wsl.yml",
        "examples/inputs/many_body_100.bin",
        "resources/ephemeris/README.md",
    ):
        assert (stage / relative).is_file()
    assert not (stage / "third_party/ephemeris/kernels/local.bsp").exists()
    assert not (stage / "third_party/ephemeris/kernels/naif0012.tls").exists()
    assert not (stage / "third_party/ephemeris/kernels/future-extension.dsk").exists()
    assert not (stage / "third_party/ephemeris/kernels/extensionless-kernel").exists()
    assert (stage / "third_party/ephemeris/kernels/.gitignore").is_file()
    for root in ("data", "static", "temp", "node_modules", ".codex"):
        assert not (stage / root).exists()


def test_external_checksum_format(tmp_path: Path) -> None:
    archive = tmp_path / "CDE2-Source-v1.2.3.zip"
    archive.write_bytes(b"archive")
    manifest = {"contentDigest": "b" * 64}
    manifest_path, checksum_path = package_source._write_external_metadata(
        tmp_path, archive, _identity(), manifest
    )
    external = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = hashlib.sha256(b"archive").hexdigest()
    assert external["archiveSha256"] == expected
    assert checksum_path.read_text(encoding="ascii") == f"{expected}  {archive.name}\n"


@pytest.mark.parametrize("failure", ["checksum", "head"])
def test_windows_source_archive_is_verified_before_reading_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    source = tmp_path / "checkout"
    source.mkdir()
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"untrusted archive bytes")
    monkeypatch.setenv("CDE2_RUNTIME_ROOT", str(tmp_path / "runtime"))
    monkeypatch.setattr(package_source, "require_release_identity", lambda *args: _identity())
    monkeypatch.setattr(package_source, "_run_git", lambda *args: "b" * 40)
    monkeypatch.setattr(package_source, "_payload_from_tar", lambda *args: pytest.fail("unverified payload consumed"))
    digest = "0" * 64 if failure == "checksum" else hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(RuntimeError, match="checksum mismatch" if failure == "checksum" else "HEAD changed"):
        package_source.create_release(source, tmp_path / "packages", source_tar=archive, source_tar_sha256=digest)
