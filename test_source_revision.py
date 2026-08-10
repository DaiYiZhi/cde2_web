"""Source authority and finite-burn compatibility regression tests."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cde2_gmat_bridge.client import BridgeClientError
from gmat_bridge_runtime import RuntimeGmatBridgeClient, default_token_file
from source_revision import git_source_revision, source_revision_state


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _repository(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "tests@example.invalid")
    _git(root, "config", "user.name", "CDE2 Tests")
    (root / ".codex").mkdir()
    (root / ".codex" / "config.toml").write_text(
        'approval_policy = "on-request"\n', encoding="utf-8"
    )
    (root / "runtime.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "add", ".codex/config.toml", "runtime.py")
    _git(root, "commit", "-m", "baseline")
    return root, _git(root, "rev-parse", "HEAD").strip()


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

    _git(root, "checkout", "--", ".codex/config.toml")
    (root / "runtime.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert git_source_revision(root, allow_personal_codex_config=True) == f"{commit}-dirty"
    assert source_revision_state(f"{commit}-dirty") == (commit, "dirty")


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
