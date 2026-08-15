"""Source authority and finite-burn compatibility regression tests."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import source_revision as source_revision_module
from cde2_gmat_bridge.client import BridgeClientError
from gmat_bridge_runtime import RuntimeGmatBridgeClient, default_token_file
from source_revision import (
    RUNTIME_ROOT_ENV,
    SOURCE_ROOT_ENV,
    SOURCE_REVISION_ENV,
    git_source_revision,
    source_revision_state,
)


_FAKE_REPOSITORIES: dict[Path, dict[str, object]] = {}


def _working_snapshot(root: Path, tracked: set[str]) -> dict[str, bytes]:
    return {
        name: (root / name).read_bytes()
        for name in tracked
        if (root / name).is_file()
    }


def _fake_commit(root: Path, *paths: str) -> str:
    root = root.resolve()
    repository = _FAKE_REPOSITORIES.setdefault(
        root,
        {"head": "", "commits": {}, "tracked": set()},
    )
    tracked = repository["tracked"]
    assert isinstance(tracked, set)
    tracked.update(paths)
    commits = repository["commits"]
    assert isinstance(commits, dict)
    revision = hashlib.sha1(
        f"fake-revision-{len(commits) + 1}".encode("ascii"),
        usedforsecurity=False,
    ).hexdigest()
    commits[revision] = _working_snapshot(root, tracked)
    repository["head"] = revision
    return revision


def _fake_checkout(root: Path, revision: str, *paths: str) -> None:
    root = root.resolve()
    repository = _FAKE_REPOSITORIES[root]
    commits = repository["commits"]
    assert isinstance(commits, dict)
    snapshot = commits[revision]
    assert isinstance(snapshot, dict)
    selected = paths or tuple(snapshot)
    for name in selected:
        destination = root / name
        content = snapshot.get(name)
        if content is None:
            destination.unlink(missing_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
    if not paths:
        repository["head"] = revision


def _fake_run_git(root: Path, *args: str) -> str:
    root = root.resolve()
    repository = _FAKE_REPOSITORIES[root]
    head = repository["head"]
    commits = repository["commits"]
    tracked = repository["tracked"]
    assert isinstance(head, str) and isinstance(commits, dict) and isinstance(tracked, set)
    snapshot = commits[head]
    assert isinstance(snapshot, dict)

    if args == ("rev-parse", "HEAD"):
        return f"{head}\n"
    if args[:1] == ("status",):
        lines = []
        for name in sorted(tracked):
            path = root / name
            current = path.read_bytes() if path.is_file() else None
            if current != snapshot.get(name):
                lines.append(f" M {name}" if current is not None else f" D {name}")
        return "\n".join(lines) + ("\n" if lines else "")
    if len(args) == 2 and args[0] == "show" and args[1].startswith("HEAD:"):
        name = args[1][len("HEAD:") :]
        content = snapshot[name]
        assert isinstance(content, bytes)
        return content.decode("utf-8")
    raise AssertionError(f"unexpected fake Git command: {args!r}")


@pytest.fixture(autouse=True)
def _use_disposable_fixture_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise revision policy without launching Git from the WSL test process."""

    _FAKE_REPOSITORIES.clear()
    monkeypatch.setattr(source_revision_module, "_run_git", _fake_run_git)


def _repository(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".codex").mkdir()
    (root / ".codex" / "config.toml").write_text(
        'approval_policy = "on-request"\n', encoding="utf-8"
    )
    (root / "runtime.py").write_text("VALUE = 1\n", encoding="utf-8")
    revision = _fake_commit(root, ".codex/config.toml", "runtime.py")
    return root, revision


def test_git_source_revision_only_ignores_the_two_personal_codex_lines(tmp_path: Path) -> None:
    root, commit = _repository(tmp_path)
    config = root / ".codex" / "config.toml"
    config.write_text(
        'approval_policy = "on-request"\n'
        'model_verbosity = "high"\n'
        'model_reasoning_summary = "auto"\n',
        encoding="utf-8",
    )
    assert git_source_revision(root) == f"{commit}-dirty"
    assert git_source_revision(root, allow_personal_codex_config=True) == commit

    config.write_text(config.read_text(encoding="utf-8") + 'unrelated = "change"\n', encoding="utf-8")
    assert git_source_revision(root, allow_personal_codex_config=True) == f"{commit}-dirty"

    repository = _FAKE_REPOSITORIES[root.resolve()]
    _fake_checkout(root, str(repository["head"]), ".codex/config.toml")
    (root / "runtime.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert git_source_revision(root, allow_personal_codex_config=True) == f"{commit}-dirty"
    assert source_revision_state(f"{commit}-dirty") == (commit, "dirty")


def test_runtime_shadow_uses_the_authoritative_source_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root, commit = _repository(tmp_path)
    runtime_root = tmp_path / "native-state" / "workspace"
    runtime_root.mkdir(parents=True)
    shutil.copy2(source_root / "runtime.py", runtime_root / "runtime.py")
    runtime_stat = (runtime_root / "runtime.py").stat()
    (runtime_root.parent / "source-manifest.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "source": str(source_root),
                "revision": commit,
                "files": {
                    "runtime.py": {
                        "size": runtime_stat.st_size,
                        "mtimeNs": runtime_stat.st_mtime_ns,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(SOURCE_ROOT_ENV, str(source_root))
    monkeypatch.setenv(RUNTIME_ROOT_ENV, str(runtime_root))
    monkeypatch.setenv(SOURCE_REVISION_ENV, commit)

    assert git_source_revision(runtime_root) == commit

    (source_root / "runtime.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert git_source_revision(runtime_root) == f"{commit}-unknown-status"


def test_runtime_shadow_fails_closed_after_tamper_or_clean_head_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root, first_commit = _repository(tmp_path)
    runtime_root = tmp_path / "state" / "workspace"
    runtime_root.mkdir(parents=True)
    shadow_file = runtime_root / "runtime.py"
    shutil.copy2(source_root / "runtime.py", shadow_file)
    stat = shadow_file.stat()
    manifest = {
        "schemaVersion": 2,
        "source": str(source_root),
        "revision": first_commit,
        "files": {
            "runtime.py": {
                "size": stat.st_size,
                "mtimeNs": stat.st_mtime_ns,
                "sha256": hashlib.sha256(shadow_file.read_bytes()).hexdigest(),
            }
        },
    }
    (runtime_root.parent / "source-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv(SOURCE_ROOT_ENV, str(source_root))
    monkeypatch.setenv(RUNTIME_ROOT_ENV, str(runtime_root))
    monkeypatch.setenv(SOURCE_REVISION_ENV, first_commit)

    shadow_file.write_text("VALUE = 9\n", encoding="utf-8")
    os.utime(shadow_file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert git_source_revision(runtime_root) == f"{first_commit}-unknown-status"

    shutil.copy2(source_root / "runtime.py", shadow_file)
    (source_root / "runtime.py").write_text("VALUE = 2\n", encoding="utf-8")
    _fake_commit(source_root, "runtime.py")
    assert git_source_revision(runtime_root) == f"{first_commit}-unknown-status"


def test_runtime_snapshot_rejects_a_different_valid_manifest_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root, first_commit = _repository(tmp_path)
    (source_root / "runtime.py").write_text("VALUE = 2\n", encoding="utf-8")
    second_commit = _fake_commit(source_root, "runtime.py")

    runtime_root = tmp_path / "state" / "workspace"
    runtime_root.mkdir(parents=True)
    shadow_file = runtime_root / "runtime.py"
    shutil.copy2(source_root / "runtime.py", shadow_file)
    stat = shadow_file.stat()
    (runtime_root.parent / "source-manifest.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "source": str(source_root),
                "revision": second_commit,
                "files": {
                    "runtime.py": {
                        "size": stat.st_size,
                        "mtimeNs": stat.st_mtime_ns,
                        "sha256": hashlib.sha256(shadow_file.read_bytes()).hexdigest(),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    _fake_checkout(source_root, first_commit)
    monkeypatch.setenv(SOURCE_ROOT_ENV, str(source_root))
    monkeypatch.setenv(RUNTIME_ROOT_ENV, str(runtime_root))
    monkeypatch.setenv(SOURCE_REVISION_ENV, first_commit)

    assert git_source_revision(runtime_root) == f"{first_commit}-unknown-status"


def test_default_token_file_obeys_absolute_xdg_and_rejects_relative_xdg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/cde2-xdg")
    assert default_token_file() == Path("/tmp/cde2-xdg/cde2/gmat-bridge.token")
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative-config")
    assert default_token_file() == Path.home() / ".config" / "cde2" / "gmat-bridge.token"


def test_finite_burn_requires_clean_matching_source(tmp_path: Path) -> None:
    root, commit = _repository(tmp_path)
    client = RuntimeGmatBridgeClient(base_url="http://127.0.0.1:8791", token="x" * 32)
    client.source_root = root
    client.health = lambda: SimpleNamespace(ready=True)  # type: ignore[method-assign]

    def version(source: str = commit, runtime: str = "R2026a") -> SimpleNamespace:
        return SimpleNamespace(
            protocol_version="1",
            gmat_release=runtime,
            source_revision=source,
            capabilities=("health", "version", "future_prediction", "finite_burn"),
        )

    client.version = version  # type: ignore[method-assign]
    client.require_finite_burn_ready()

    client.version = lambda: version(f"{commit}-dirty")  # type: ignore[method-assign]
    with pytest.raises(BridgeClientError) as captured:
        client.require_finite_burn_ready()
    assert captured.value.code == "worker_source_dirty"
    assert captured.value.status == 409

    client.version = lambda: version("different-clean-commit")  # type: ignore[method-assign]
    with pytest.raises(BridgeClientError) as captured:
        client.require_finite_burn_ready()
    assert captured.value.code == "source_revision_mismatch"

    client.version = lambda: version(commit)  # type: ignore[method-assign]
    (root / "runtime.py").write_text("VALUE = 2\n", encoding="utf-8")
    with pytest.raises(BridgeClientError) as captured:
        client.require_finite_burn_ready()
    assert captured.value.code == "local_source_dirty"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
