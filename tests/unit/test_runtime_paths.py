from __future__ import annotations

from pathlib import Path

from cde2.runtime.paths import (
    APP_ROOT_ENV,
    ARTIFACT_ROOT_ENV,
    DATA_ROOT_ENV,
    EPHEMERIS_ROOT_ENV,
    EXAMPLES_ROOT_ENV,
    STATE_ROOT_ENV,
    TEMP_ROOT_ENV,
    runtime_paths,
)


def test_runtime_paths_are_independent_and_environment_overridable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    app = tmp_path / "installed app"
    data = tmp_path / "user data"
    state = tmp_path / "native state"
    temp = tmp_path / "cache root"
    ephemeris = tmp_path / "upstream ephemeris"
    examples = tmp_path / "examples"
    artifacts = tmp_path / "artifacts"
    monkeypatch.setenv(APP_ROOT_ENV, str(app))
    monkeypatch.setenv(DATA_ROOT_ENV, str(data))
    monkeypatch.setenv(STATE_ROOT_ENV, str(state))
    monkeypatch.setenv(TEMP_ROOT_ENV, str(temp))
    monkeypatch.setenv(EPHEMERIS_ROOT_ENV, str(ephemeris))
    monkeypatch.setenv(EXAMPLES_ROOT_ENV, str(examples))
    monkeypatch.setenv(ARTIFACT_ROOT_ENV, str(artifacts))

    resolved = runtime_paths(tmp_path / "payload/python/cde2/runtime/paths.py")

    assert resolved.app_root == app.resolve()
    assert resolved.data_root == data.resolve()
    assert resolved.temp_root == temp.resolve()
    assert resolved.ephemeris_root == ephemeris.resolve()
    assert resolved.state_root == state.resolve()
    assert resolved.examples_root == examples.resolve()
    assert resolved.artifact_root == artifacts.resolve()


def test_runtime_paths_infer_payload_root_without_a_checkout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    for name in (
        APP_ROOT_ENV,
        DATA_ROOT_ENV,
        EPHEMERIS_ROOT_ENV,
        STATE_ROOT_ENV,
        TEMP_ROOT_ENV,
        EXAMPLES_ROOT_ENV,
        ARTIFACT_ROOT_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    anchor = tmp_path / "runtime payload" / "python" / "cde2" / "runtime" / "paths.py"

    resolved = runtime_paths(anchor)

    payload = tmp_path / "runtime payload"
    assert resolved.app_root == payload.resolve()
    assert resolved.data_root == (payload / "data").resolve()
    assert resolved.temp_root == (payload / "temp").resolve()
    assert resolved.ephemeris_root == (payload / "third_party" / "ephemeris").resolve()
    assert resolved.examples_root == (payload / "examples").resolve()
    assert resolved.artifact_root == payload.resolve()
    assert resolved.state_root == (tmp_path / "xdg-state" / "cde2" / "runtime").resolve()
