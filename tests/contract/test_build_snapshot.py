from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tools.build import dev, source_digest
from tools.release import package_source
from tools.runtime import install_payload


def _release_snapshot(root: Path, content: bytes = b"trusted-code\n") -> tuple[Path, dict[str, object]]:
    item = package_source.PayloadFile("src/cde2/runtime.py", 0o644, content)
    source = root / item.path
    source.parent.mkdir(parents=True)
    source.write_bytes(item.data)
    release = package_source.build_release_manifest(
        package_source.GitIdentity("v1.2.3", "a" * 40, 1_700_000_000),
        [item],
    )
    (root / "CDE2_RELEASE.json").write_text(
        json.dumps(release),
        encoding="utf-8",
    )
    return source, source_digest.source_identity(root, include_files=True)


def test_sync_reuses_source_snapshot_and_still_repairs_shadow_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    source, snapshot = _release_snapshot(source_root)
    state_root = tmp_path / "state"
    original_sha256 = dev._sha256

    def reject_source_rehash(path: Path) -> str:
        if path.resolve().is_relative_to(source_root.resolve()):
            raise AssertionError(f"sync reopened authoritative source bytes: {path}")
        return original_sha256(path)

    monkeypatch.setattr(dev, "_sha256", reject_source_rehash)
    monkeypatch.setattr(
        dev,
        "_portable_source_identity",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("sync recomputed a supplied source snapshot")
        ),
    )

    workspace = dev.sync_wsl_workspace(
        source_root,
        state_root,
        source_revision="release-snapshot",
        source_identity=snapshot,
        _lock_held=True,
    )
    destination = workspace / "src" / "cde2" / "runtime.py"
    assert destination.read_bytes() == source.read_bytes()
    assert dev._synchronized_source_identity(source_root, workspace, snapshot)["contentDigest"] == snapshot[
        "contentDigest"
    ]

    original_stat = destination.stat()
    destination.write_bytes(b"X" * original_stat.st_size)
    os.utime(destination, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    dev.sync_wsl_workspace(
        source_root,
        state_root,
        source_revision="release-snapshot",
        source_identity=snapshot,
        _lock_held=True,
    )
    assert destination.read_bytes() == source.read_bytes()


def test_sync_rejects_a_file_set_change_after_snapshot(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    _source, snapshot = _release_snapshot(source_root)
    added = source_root / "src" / "cde2" / "added.py"
    added.write_text("VALUE = 1\n", encoding="utf-8")

    with pytest.raises(dev.DevError, match="file set changed"):
        dev.sync_wsl_workspace(
            source_root,
            tmp_path / "state",
            source_revision="release-snapshot",
            source_identity=snapshot,
            _lock_held=True,
        )


@pytest.mark.parametrize("replace_with_link", [False, True], ids=["retimed-file", "link-to-same-bytes"])
def test_sync_rechecks_source_before_publishing_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace_with_link: bool,
) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    source, snapshot = _release_snapshot(source_root)
    state = tmp_path / "state"
    dev.sync_wsl_workspace(source_root, state, source_identity=snapshot)
    manifest = state / "source-manifest.json"
    original_manifest = manifest.read_bytes()
    matches = dev._destination_matches

    def edit_during_sync(destination: Path, metadata: dict[str, int | str]) -> bool:
        result = matches(destination, metadata)
        if replace_with_link:
            original = source.rename(tmp_path / "original.py")
            source.symlink_to(original)
        else:
            info = source.stat()
            os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        return result

    monkeypatch.setattr(dev, "_destination_matches", edit_during_sync)
    with pytest.raises(dev.DevError, match="source changed|not a regular file"):
        dev.sync_wsl_workspace(source_root, state, source_revision="new", source_identity=snapshot)
    assert manifest.read_bytes() == original_manifest


def test_snapshot_reuse_rejects_records_that_do_not_match_the_digest(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    _source, snapshot = _release_snapshot(source_root)
    records = snapshot["files"]
    assert isinstance(records, list)
    assert isinstance(records[0], dict)
    records[0]["sha256"] = "b" * 64

    with pytest.raises(dev.DevError, match="records do not match"):
        dev._portable_identity_from_snapshot(source_root, snapshot)


def _simulate_drvfs_case_alias(
    source_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    alias = source_root.with_name(source_root.name.swapcase())
    original_stat = Path.stat

    def stat(path: Path, *args: object, **kwargs: object) -> os.stat_result:
        # Native Linux test directories are case-sensitive. Model DrvFS's
        # same directory identity without changing resolve()'s path spelling.
        target = source_root if path == alias else path
        return original_stat(target, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    return alias


def test_case_alias_reuses_shadow_and_snapshot_without_losing_mutable_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "Source with spaces 源码"
    source_root.mkdir()
    source, snapshot = _release_snapshot(source_root)
    state_root = tmp_path / "state"
    workspace = dev.sync_wsl_workspace(
        source_root, state_root, source_identity=snapshot, _lock_held=True,
    )
    config = workspace / "temp" / "operator" / "config-v4.wsl.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes(b'{"schemaVersion":4,"revision":17}\n')
    original_config = config.read_bytes()

    alias = _simulate_drvfs_case_alias(source_root, monkeypatch)
    assert alias.resolve() != source_root.resolve()
    assert alias.samefile(source_root)
    runtime_identity = source_digest.runtime_identity_from_source(snapshot)
    assert source_digest.runtime_identity_from_source({**snapshot, "root": str(alias)}) == runtime_identity
    manifest_path = state_root / "source-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source"] = str(alias)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    snapshot["root"] = str(alias)

    destination = workspace / "src" / "cde2" / "runtime.py"
    original_stat = destination.stat()
    destination.write_bytes(b"X" * original_stat.st_size)
    os.utime(destination, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert dev.sync_wsl_workspace(
        source_root, state_root, source_identity=snapshot, _lock_held=True,
    ) == workspace
    assert destination.read_bytes() == source.read_bytes()
    assert config.read_bytes() == original_config
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["source"] == str(source_root)
    assert dev._synchronized_source_identity(source_root, workspace, snapshot)["contentDigest"] == snapshot[
        "contentDigest"
    ]


def test_case_alias_can_migrate_matching_legacy_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "Source"
    source_root.mkdir()
    alias = _simulate_drvfs_case_alias(source_root, monkeypatch)
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    legacy = xdg / "cde2_web"
    config = legacy / "workspace" / "temp" / "operator" / "config-v2.wsl.json"
    config.parent.mkdir(parents=True)
    config.write_bytes(b'{"schemaVersion":2,"user":"legacy"}\n')
    (legacy / "source-manifest.json").write_text(
        json.dumps({"source": str(alias), "files": {}}), encoding="utf-8",
    )
    state = legacy / "checkout-hash"
    workspace = state / "workspace"
    workspace.mkdir(parents=True)

    dev._migrate_legacy_operator_config_once(source_root, state, workspace)
    destination = workspace / "temp" / "operator" / config.name
    assert destination.read_bytes() == config.read_bytes()
    original_config = destination.read_bytes()
    config.write_bytes(b'{"schemaVersion":2,"user":"changed"}\n')
    dev._migrate_legacy_operator_config_once(source_root, state, workspace)
    assert destination.read_bytes() == original_config
    assert b"changed" in config.read_bytes()


def test_distinct_case_sensitive_roots_cannot_share_shadow_or_snapshot(tmp_path: Path) -> None:
    source_root = tmp_path / "Source"
    other_root = tmp_path / "source"
    source_root.mkdir()
    other_root.mkdir()
    source, snapshot = _release_snapshot(source_root)
    _other, other_snapshot = _release_snapshot(other_root)
    assert snapshot["contentDigest"] == other_snapshot["contentDigest"]
    assert not source_root.samefile(other_root)
    assert source_digest.runtime_identity_from_source(snapshot) == source_digest.runtime_identity_from_source(
        other_snapshot
    )
    state = tmp_path / "state"
    workspace = dev.sync_wsl_workspace(
        source_root, state, source_identity=snapshot, _lock_held=True,
    )
    manifest_path = state / "source-manifest.json"
    original_manifest = manifest_path.read_bytes()

    with pytest.raises(dev.DevError, match="different source root"):
        dev.sync_wsl_workspace(
            other_root, state, source_identity=other_snapshot, _lock_held=True,
        )
    with pytest.raises(dev.DevError, match="different source root"):
        dev._portable_identity_from_snapshot(other_root, snapshot)
    assert manifest_path.read_bytes() == original_manifest
    assert (workspace / "src" / "cde2" / "runtime.py").read_bytes() == source.read_bytes()


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
def test_unverifiable_source_root_cannot_reuse_shadow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[OSError],
) -> None:
    source_root = tmp_path / "Source"
    source_root.mkdir()
    _source, snapshot = _release_snapshot(source_root)
    state = tmp_path / "state"
    dev.sync_wsl_workspace(source_root, state, source_identity=snapshot, _lock_held=True)
    manifest_path = state / "source-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source"] = str(source_root.with_name("source"))
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    original_manifest = manifest_path.read_bytes()

    def unavailable(*_args: object) -> bool:
        raise error("directory identity unavailable")

    monkeypatch.setattr(Path, "samefile", unavailable)
    with pytest.raises(dev.DevError, match="different source root"):
        dev.sync_wsl_workspace(source_root, state, source_identity=snapshot, _lock_held=True)
    assert manifest_path.read_bytes() == original_manifest


@pytest.fixture
def built_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source_root = tmp_path / "source with spaces 源码"
    source_root.mkdir()
    _source, snapshot = _release_snapshot(source_root)
    snapshot.update(kind="git", commit="a" * 40, dirty=True, tags=[])
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv(dev.WSL_STATE_ENV, str(tmp_path / "state"))
    monkeypatch.setenv("CDE2_WSL_INSTALL_ROOT", str(tmp_path / "installations"))
    monkeypatch.setenv(dev.SOURCE_REVISION_ENV, "a" * 40 + "-dirty")
    workspace = dev.sync_wsl_workspace(
        source_root, source_identity=snapshot, _lock_held=True,
    )
    monkeypatch.setattr(dev, "compile_python", lambda *_args: None)
    monkeypatch.setattr(dev, "frontend_check", lambda *_args: None)
    monkeypatch.setattr(dev, "_tool_inventory", lambda: {"python": {"version": "fixture"}})

    def frontend(_root: Path, destination: Path) -> None:
        destination.mkdir(parents=True)
        (destination / "index.html").write_text("frontend", encoding="utf-8")

    binary = tmp_path / "JoltConsumer"
    binary.write_bytes(b"native fixture")
    monkeypatch.setattr(dev, "build_frontend", frontend)
    monkeypatch.setattr(dev, "build_jolt", lambda *_args: binary)
    monkeypatch.setattr(dev, "build_flight_core", lambda *_args: binary)
    monkeypatch.setattr(dev, "build_sim_core", lambda *_args: binary)

    def assemble(**kwargs: object) -> Path:
        installation = Path(kwargs["destination_root"]) / str(kwargs["configuration"]) / str(kwargs["runtime_digest"])
        installation.mkdir(parents=True)
        (installation / "payload.txt").write_text("immutable fixture", encoding="utf-8")
        install_payload.write_json_atomic(installation / "runtime-manifest.json", {
            "schema": install_payload.SCHEMA,
            "runtimeDigest": kwargs["runtime_digest"],
            "files": install_payload.payload_files(installation),
        })
        return installation

    # Keep snapshot, sync, manifest creation and verification real. Replace
    # only the expensive compilers/package assembly with tiny payloads.
    monkeypatch.setattr(install_payload, "assemble", assemble)
    manifest = dev.command_build(workspace, source_root, "Release", source_identity=snapshot)
    return source_root, workspace, manifest, snapshot


def test_build_remains_current_after_committing_identical_source(built_runtime) -> None:
    source_root, workspace, manifest, snapshot = built_runtime
    original_manifest = manifest.read_bytes()
    current = {**snapshot, "commit": "b" * 40, "dirty": False, "tags": ["v1.2.3"]}

    assert dev.verify_build(workspace, source_root, "Release", source_identity=current) == manifest
    assert manifest.read_bytes() == original_manifest
    payload = json.loads(original_manifest)
    assert payload["source"]["portableIdentity"]["dirty"] is True
    assert payload["runtime"]["identity"] == source_digest.runtime_identity_from_source(current)
    assert set(payload["runtime"]["identity"]) == {"schema", "contentDigest", "fileCount"}


def test_docs_and_tests_changes_preserve_existing_runtime_build(built_runtime) -> None:
    source_root, workspace, manifest, snapshot = built_runtime
    for relative in ("docs/guide.md", "tests/unit/test_example.py"):
        path = source_root / relative
        path.parent.mkdir(parents=True)
        path.write_text("updated source provenance\n", encoding="utf-8")
    current = source_digest.source_identity(source_root, include_files=True)
    assert current["contentDigest"] != snapshot["contentDigest"]
    dev.sync_wsl_workspace(source_root, source_identity=current, _lock_held=True)
    assert dev.verify_build(workspace, source_root, "Release", source_identity=current) == manifest


def test_actual_runtime_source_change_requires_another_build(built_runtime) -> None:
    source_root, workspace, _manifest, _snapshot = built_runtime
    (source_root / "src/cde2/runtime.py").write_text("changed runtime\n", encoding="utf-8")
    current = source_digest.source_identity(source_root, include_files=True)
    dev.sync_wsl_workspace(source_root, source_identity=current, _lock_held=True)
    with pytest.raises(dev.DevError, match="no build manifest matches"):
        dev.verify_build(workspace, source_root, "Release", source_identity=current)


def test_build_manifest_uses_relative_artifact_and_installation_paths(built_runtime) -> None:
    source_root, workspace, manifest, snapshot = built_runtime
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    runtime = payload["runtime"]
    assert runtime["installation"] == "Release/" + runtime["digest"]
    assert runtime["manifest"] == "runtime-manifest.json"
    assert all(not Path(record["path"]).is_absolute() for record in payload["artifacts"].values())
    assert dev.verify_build(workspace, source_root, "Release", source_identity=snapshot) == manifest

    for invalid in (str(dev.wsl_install_root() / runtime["installation"]), "../another-installation"):
        runtime["installation"] = invalid
        manifest.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(dev.DevError, match="relative to the selected install root"):
            dev.verify_build(workspace, source_root, "Release", source_identity=snapshot)
