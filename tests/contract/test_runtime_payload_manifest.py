from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.runtime import install_payload


RUNTIME_DIGEST = "c" * 64


def _write_payload(installation: Path) -> tuple[Path, Path]:
    first = installation / "python" / "cde2" / "__init__.py"
    second = installation / "bin" / "JoltConsumer"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    first.write_text("VERSION = 1\n", encoding="utf-8")
    second.write_bytes(b"jolt payload\n")
    second.chmod(second.stat().st_mode | 0o100)
    manifest = {
        "schema": install_payload.SCHEMA,
        "runtimeDigest": RUNTIME_DIGEST,
        "files": install_payload.payload_files(installation),
    }
    install_payload.write_json_atomic(installation / install_payload.MANIFEST_NAME, manifest)
    return first, second


def _read_manifest(installation: Path) -> dict[str, object]:
    return json.loads((installation / install_payload.MANIFEST_NAME).read_text(encoding="utf-8"))


def test_verify_manifest_hashes_each_payload_file_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installation = tmp_path / RUNTIME_DIGEST
    files = _write_payload(installation)
    original = install_payload.sha256_file
    hashed: list[Path] = []

    def counted_sha256(path: Path) -> str:
        hashed.append(path)
        return original(path)

    monkeypatch.setattr(install_payload, "sha256_file", counted_sha256)

    verified = install_payload.verify_manifest(installation, RUNTIME_DIGEST)

    assert verified["runtimeDigest"] == RUNTIME_DIGEST
    assert sorted(hashed) == sorted(files)


def test_verify_manifest_rejects_missing_extra_and_tampered_files(tmp_path: Path) -> None:
    missing_installation = tmp_path / "missing"
    missing, _ = _write_payload(missing_installation)
    missing.unlink()
    with pytest.raises(RuntimeError, match="missing or unsafe"):
        install_payload.verify_manifest(missing_installation, RUNTIME_DIGEST)

    extra_installation = tmp_path / "extra"
    _write_payload(extra_installation)
    (extra_installation / "unmanifested.txt").write_text("extra\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unmanifested file"):
        install_payload.verify_manifest(extra_installation, RUNTIME_DIGEST)

    tampered_installation = tmp_path / "tampered"
    tampered, _ = _write_payload(tampered_installation)
    tampered.write_text("VERSION = 2\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="does not match"):
        install_payload.verify_manifest(tampered_installation, RUNTIME_DIGEST)


def test_verify_manifest_rejects_unsafe_paths_symlinks_and_identity(tmp_path: Path) -> None:
    escaping_installation = tmp_path / "escaping"
    _write_payload(escaping_installation)
    manifest = _read_manifest(escaping_installation)
    manifest["files"][0]["path"] = "../outside"
    install_payload.write_json_atomic(escaping_installation / install_payload.MANIFEST_NAME, manifest)
    with pytest.raises(RuntimeError, match="unsafe path"):
        install_payload.verify_manifest(escaping_installation, RUNTIME_DIGEST)

    symlink_installation = tmp_path / "symlink"
    _write_payload(symlink_installation)
    outside = tmp_path / "outside"
    outside.write_text("outside\n", encoding="utf-8")
    (symlink_installation / "unsafe-link").symlink_to(outside)
    with pytest.raises(RuntimeError, match="may not contain symlinks"):
        install_payload.verify_manifest(symlink_installation, RUNTIME_DIGEST)

    identity_installation = tmp_path / "identity"
    _write_payload(identity_installation)
    with pytest.raises(RuntimeError, match="identity mismatch"):
        install_payload.verify_manifest(identity_installation, "d" * 64)


def test_verify_manifest_rejects_executable_mode_tampering(tmp_path: Path) -> None:
    installation = tmp_path / "mode"
    _, executable = _write_payload(installation)
    executable.chmod(executable.stat().st_mode & ~0o100)

    with pytest.raises(RuntimeError, match="does not match"):
        install_payload.verify_manifest(installation, RUNTIME_DIGEST)
