from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tools.build import source_digest
from tools.release import package_source


def test_source_reads_preserve_digest_order_and_deleted_paths(tmp_path: Path) -> None:
    names = ["航 天.txt", "deleted.txt", "a.txt"]
    (tmp_path / names[0]).write_bytes(b"first")
    (tmp_path / names[2]).write_bytes(b"last")
    digest, records = source_digest._digest_files(tmp_path, names)

    expected = hashlib.sha256()
    for name, content in zip(names, (b"first", b"<missing>", b"last"), strict=True):
        expected.update(name.encode("utf-8") + b"\0")
        expected.update(hashlib.sha256(content).hexdigest().encode("ascii") + b"\0")
    assert digest == expected.hexdigest()
    assert [(record["path"], record["size"]) for record in records] == list(zip(names, (5, -1, 4)))


def test_gitless_release_uses_embedded_identity_and_detects_changes(tmp_path: Path) -> None:
    files = [
        package_source.PayloadFile("README.md", 0o644, b"hello\n"),
        package_source.PayloadFile("nested/tool.py", 0o644, b"print('ok')\n"),
    ]
    identity = package_source.GitIdentity("v2.3.4", "c" * 40, 1_700_000_000)
    release = package_source.build_release_manifest(identity, files)
    for item in files:
        path = tmp_path / item.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(item.data)
    (tmp_path / "CDE2_RELEASE.json").write_text(
        json.dumps(release), encoding="utf-8"
    )

    pristine = source_digest.source_identity(tmp_path)
    assert pristine["kind"] == "release"
    assert pristine["contentDigest"] == release["contentDigest"]
    assert pristine["modified"] is False

    (tmp_path / "README.md").write_text("changed\n", encoding="utf-8")
    changed = source_digest.source_identity(tmp_path)
    assert changed["modified"] is True
    assert changed["contentDigest"] != release["contentDigest"]


def test_gitless_release_new_source_file_changes_digest(tmp_path: Path) -> None:
    item = package_source.PayloadFile("README.md", 0o644, b"hello\n")
    identity = package_source.GitIdentity("v1.0.0", "d" * 40, 1_700_000_000)
    release = package_source.build_release_manifest(identity, [item])
    (tmp_path / item.path).write_bytes(item.data)
    (tmp_path / "CDE2_RELEASE.json").write_text(json.dumps(release), encoding="utf-8")
    baseline = source_digest.source_identity(tmp_path)["contentDigest"]

    (tmp_path / "new_module.py").write_text("value = 1\n", encoding="utf-8")
    assert source_digest.source_identity(tmp_path)["contentDigest"] != baseline


def test_gitless_release_ignores_generated_dist(tmp_path: Path) -> None:
    item = package_source.PayloadFile("README.md", 0o644, b"hello\n")
    identity = package_source.GitIdentity("v1.0.0", "e" * 40, 1_700_000_000)
    release = package_source.build_release_manifest(identity, [item])
    (tmp_path / item.path).write_bytes(item.data)
    (tmp_path / "CDE2_RELEASE.json").write_text(json.dumps(release), encoding="utf-8")
    baseline = source_digest.source_identity(tmp_path)["contentDigest"]

    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "artifact.zip").write_bytes(b"generated")
    assert source_digest.source_identity(tmp_path)["contentDigest"] == baseline


def _write_release(tmp_path: Path, files: list[package_source.PayloadFile]) -> None:
    identity = package_source.GitIdentity("v3.4.5", "f" * 40, 1_700_000_000)
    for item in files:
        path = tmp_path / item.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(item.data)
    release = package_source.build_release_manifest(identity, files)
    (tmp_path / "CDE2_RELEASE.json").write_text(json.dumps(release), encoding="utf-8")


def test_runtime_identity_includes_new_runtime_layout_but_not_docs_or_tests(tmp_path: Path) -> None:
    files = [
        package_source.PayloadFile("README.md", 0o644, b"overview\n"),
        package_source.PayloadFile("docs/build-test.md", 0o644, b"guide\n"),
        package_source.PayloadFile("tests/unit/test_example.py", 0o644, b"assert True\n"),
        package_source.PayloadFile("src/cde2/runtime/core.py", 0o644, b"VALUE = 1\n"),
        package_source.PayloadFile("src/frontend/src/App.vue", 0o644, b"<template/>\n"),
        package_source.PayloadFile("src/native/jolt_consumer/JoltConsumer.cpp", 0o644, b"// consumer\n"),
        package_source.PayloadFile("third_party/rebound/LICENSE", 0o644, b"license\n"),
        package_source.PayloadFile("third_party/rebound/rebound.c", 0o644, b"/* rebound */\n"),
        package_source.PayloadFile("third_party/reboundx/reboundx.c", 0o644, b"/* reboundx */\n"),
        package_source.PayloadFile("third_party/jolt/Build/CMakeLists.txt", 0o644, b"project(jolt)\n"),
        package_source.PayloadFile("resources/maneuver-profile.json", 0o644, b"{}\n"),
        package_source.PayloadFile("third_party/ephemeris/kernels.manifest.json", 0o644, b"{}\n"),
        package_source.PayloadFile("tools/build/dev.py", 0o644, b"# build\n"),
        package_source.PayloadFile("tools/runtime/runtime.sh", 0o755, b"#!/bin/sh\n"),
        package_source.PayloadFile("src/cde2/maneuvers/dynamics.py", 0o644, b"# worker\n"),
        package_source.PayloadFile("examples/inputs/example.bin", 0o644, b"fixture"),
        package_source.PayloadFile("config/environments/lock.txt", 0o644, b"lock\n"),
        package_source.PayloadFile("pyproject.toml", 0o644, b"[project]\nname='cde2'\n"),
    ]
    _write_release(tmp_path, files)
    source_before = source_digest.source_identity(tmp_path)["contentDigest"]
    runtime_before = source_digest.runtime_identity(tmp_path, include_files=True)
    runtime_paths = {entry["path"] for entry in runtime_before["files"]}
    assert "README.md" not in runtime_paths
    assert "docs/build-test.md" not in runtime_paths
    assert "tests/unit/test_example.py" not in runtime_paths
    assert "src/cde2/runtime/core.py" in runtime_paths
    assert "src/frontend/src/App.vue" in runtime_paths
    assert "src/native/jolt_consumer/JoltConsumer.cpp" in runtime_paths
    assert "third_party/rebound/rebound.c" in runtime_paths
    assert "resources/maneuver-profile.json" in runtime_paths
    assert "third_party/ephemeris/kernels.manifest.json" in runtime_paths
    assert "tools/runtime/runtime.sh" in runtime_paths
    assert "src/cde2/maneuvers/dynamics.py" in runtime_paths

    (tmp_path / "README.md").write_text("revised overview\n", encoding="utf-8")
    assert source_digest.source_identity(tmp_path)["contentDigest"] != source_before
    assert source_digest.runtime_identity(tmp_path, include_files=True) == runtime_before

    (tmp_path / "src" / "cde2" / "runtime" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
    after_first_party = source_digest.runtime_identity(tmp_path)["contentDigest"]
    assert after_first_party != runtime_before["contentDigest"]

    (tmp_path / "third_party" / "rebound" / "rebound.c").write_text("/* changed */\n", encoding="utf-8")
    assert source_digest.runtime_identity(tmp_path)["contentDigest"] != after_first_party


def test_runtime_identity_reuses_the_source_snapshot_hashes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    files = [
        package_source.PayloadFile("README.md", 0o644, b"overview\n"),
        package_source.PayloadFile("src/cde2/runtime/core.py", 0o644, b"VALUE = 1\n"),
        package_source.PayloadFile("tools/runtime/runtime.sh", 0o755, b"#!/bin/sh\n"),
    ]
    _write_release(tmp_path, files)
    original = source_digest._sha256_file
    reads: list[Path] = []

    def recording_sha256(path: Path) -> str:
        reads.append(path)
        return original(path)

    monkeypatch.setattr(source_digest, "_sha256_file", recording_sha256)
    runtime = source_digest.runtime_identity(tmp_path, include_files=True)

    assert len(reads) == len(files)
    assert len(set(reads)) == len(files)
    assert {record["path"] for record in runtime["files"]} == {
        "src/cde2/runtime/core.py",
        "tools/runtime/runtime.sh",
    }


def test_runtime_identity_from_snapshot_preserves_the_byte_contract(tmp_path: Path) -> None:
    files = [
        package_source.PayloadFile("README.md", 0o644, b"overview\n"),
        package_source.PayloadFile("src/cde2/runtime/core.py", 0o644, b"VALUE = 1\n"),
        package_source.PayloadFile("tools/runtime/runtime.sh", 0o755, b"#!/bin/sh\n"),
    ]
    _write_release(tmp_path, files)
    snapshot = source_digest.source_identity(tmp_path, include_files=True)
    derived = source_digest.runtime_identity_from_source(snapshot, include_files=True)
    expected_digest, expected_records = source_digest._digest_files(
        tmp_path,
        ["src/cde2/runtime/core.py", "tools/runtime/runtime.sh"],
    )

    assert derived["contentDigest"] == expected_digest
    assert derived["files"] == expected_records


def test_committing_a_deleted_file_does_not_change_runtime_inputs(tmp_path: Path) -> None:
    files = [
        package_source.PayloadFile("src/cde2/runtime/core.py", 0o644, b"VALUE = 1\n"),
        package_source.PayloadFile("src/cde2/runtime/obsolete.py", 0o644, b"OLD = 1\n"),
    ]
    _write_release(tmp_path, files)
    before = source_digest.runtime_identity(tmp_path, include_files=True)
    (tmp_path / files[1].path).unlink()
    pending = source_digest.source_identity(tmp_path, include_files=True)
    assert any(record["size"] == -1 for record in pending["files"])
    uncommitted = source_digest.runtime_identity_from_source(pending, include_files=True)

    # Committing a deletion removes the missing record from Git's file list.
    committed = {**pending, "files": [record for record in pending["files"] if record["size"] != -1]}
    assert source_digest.runtime_identity_from_source(committed, include_files=True) == uncommitted
    assert uncommitted["contentDigest"] != before["contentDigest"]
    assert [record["path"] for record in uncommitted["files"]] == [files[0].path]


def test_gitless_release_ignores_all_external_and_generated_roots(tmp_path: Path) -> None:
    item = package_source.PayloadFile("src/cde2/__init__.py", 0o644, b"\n")
    _write_release(tmp_path, [item])
    baseline = source_digest.source_identity(tmp_path)["contentDigest"]
    runtime_baseline = source_digest.runtime_identity(tmp_path)

    generated = {
        "data/ephemeris/local.bsp": b"kernel",
        "third_party/ephemeris/kernels/local.bsp": b"verified upstream bytes",
        "third_party/ephemeris/kernels/naif0012.tls": b"KPL/LSK",
        "static/index.html": b"generated frontend",
        "temp/logs/run.log": b"log",
        "dist/CDE2-Source-v3.4.5.zip": b"archive",
        "node_modules/pkg/index.js": b"dependency",
        ".conda/pkgs/cache": b"environment",
        ".codex/config.toml": b"local agent state",
    }
    for relative, data in generated.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    assert source_digest.source_identity(tmp_path)["contentDigest"] == baseline
    assert source_digest.runtime_identity(tmp_path) == runtime_baseline

    raw_kernel = tmp_path / "third_party" / "ephemeris" / "kernels" / "local.bsp"
    raw_kernel.write_bytes(b"changed machine-local bytes")
    assert source_digest.source_identity(tmp_path)["contentDigest"] == baseline
    assert source_digest.runtime_identity(tmp_path) == runtime_baseline
