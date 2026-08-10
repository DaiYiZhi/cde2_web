"""Regression tests for typed operator config and command construction."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest

from cde2_operator.commands import CommandFactory
from cde2_operator.models import default_config, parse_config, portable_config
from cde2_operator.persistence import ConfigStore


ROOT = Path(__file__).resolve().parent


def option(argv: tuple[str, ...], name: str) -> str:
    return argv[argv.index(name) + 1]


def test_default_config_round_trips_as_frontend_strings() -> None:
    config = default_config(ROOT)
    payload = config.to_dict()
    assert payload["runtimeProfile"] == "wsl"
    assert isinstance(payload["dashboard"]["webPort"], str)
    assert isinstance(payload["streamer"]["future"]["workers"], str)
    assert payload["jolt"]["threads"] == ""
    assert payload["jolt"]["binary"].endswith("/JoltConsumer")
    assert "exePath" not in payload["jolt"]
    parsed, issues = parse_config(payload, ROOT)
    assert not issues
    assert parsed == config


def test_default_token_path_is_server_derived_from_home_or_xdg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/home/codexdev")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert default_config(ROOT).gmat.token_file == "/home/codexdev/.config/cde2/gmat-bridge.token"

    monkeypatch.setenv("XDG_CONFIG_HOME", "/home/codexdev/.local/config")
    assert default_config(ROOT).gmat.token_file == "/home/codexdev/.local/config/cde2/gmat-bridge.token"

    monkeypatch.setenv("XDG_CONFIG_HOME", "relative-config")
    assert default_config(ROOT).gmat.token_file == "/home/codexdev/.config/cde2/gmat-bridge.token"


def test_command_factory_preserves_launcher_semantics_and_precision() -> None:
    factory = CommandFactory(ROOT, python=Path(sys.executable))
    base = default_config(ROOT)
    high_precision = 0.12345678901234568
    config = dataclasses.replace(
        base,
        streamer=dataclasses.replace(base.streamer, dt=high_precision),
        jolt=dataclasses.replace(base.jolt, physics_dt=high_precision),
    )
    dashboard = factory.dashboard(config).argv
    streamer = factory.streamer(config).argv
    jolt = factory.jolt(config).argv
    assert dashboard[:2] == (str(Path(sys.executable).resolve()), "dashboard.py")
    assert option(dashboard, "--listen") == "127.0.0.1:7777"
    assert option(dashboard, "--gravity-constant") == "1.0"
    assert option(streamer, "--snapshot") == "-1"
    assert option(streamer, "--position-scale") == "1.0"
    assert option(streamer, "--future-backend") == "native"
    assert option(streamer, "--dt") == repr(high_precision)
    assert "--include-static-source" in streamer and "--realtime" in streamer
    assert option(jolt, "--physics-dt") == repr(high_precision)


def test_rails_and_ephemeris_mode_specific_arguments() -> None:
    factory = CommandFactory(ROOT)
    base = default_config(ROOT)
    rails_config = dataclasses.replace(
        base,
        streamer=dataclasses.replace(base.streamer, source="rails", mode="file", realtime=False),
        ephemeris=dataclasses.replace(
            base.ephemeris, write_rebound=False, write_rails=False, move_to_com=True
        ),
    )
    streamer = factory.streamer(rails_config).argv
    ephemeris = factory.ephemeris(rails_config).argv
    assert streamer[1] == "rails_to_jolt.py"
    assert "--future-backend" not in streamer
    assert "--include-static-source" not in streamer
    assert "--realtime" not in streamer
    assert "--output" in streamer and "--host" not in streamer
    assert option(ephemeris, "--rebound-output") == ""
    assert "--rails-output" not in ephemeris
    assert "--move-to-com" in ephemeris


def test_workflow_preview_is_explicit_and_connectable() -> None:
    factory = CommandFactory(ROOT)
    base = default_config(ROOT)
    config = dataclasses.replace(
        base,
        dashboard=dataclasses.replace(base.dashboard, source="replay", listen_host="0.0.0.0"),
        streamer=dataclasses.replace(base.streamer, mode="file", control_port=0, time_scale=12.0),
        jolt=dataclasses.replace(base.jolt, control_port=0),
        runtime=dataclasses.replace(base.runtime, time_scale=42.0),
    )
    preview = factory.preview(config)
    dashboard = preview.commands["workflow.dashboard"].argv
    streamer = preview.commands["workflow.streamer"].argv
    assert option(dashboard, "--listen") == "127.0.0.1:7777"
    assert "--control-target" not in dashboard
    assert option(streamer, "--mode") == "tcp"
    assert option(streamer, "--host") == "127.0.0.1"
    assert option(streamer, "--time-scale") == "42.0"
    kinds = [item["kind"] for item in preview.to_dict()["commands"]]
    assert kinds[-2:] == ["workflow.dashboard", "workflow.streamer"]


def test_validation_rejects_non_finite_and_boolean_numbers() -> None:
    payload = default_config(ROOT).to_dict()
    payload["dashboard"]["webPort"] = True
    payload["streamer"]["dtOut"] = "nan"
    payload["jolt"]["physicsDt"] = "inf"
    _, issues = parse_config(payload, ROOT)
    paths = {issue.path for issue in issues}
    assert {"dashboard.webPort", "streamer.dtOut", "jolt.physicsDt"} <= paths


def test_validation_keeps_runtime_network_endpoints_on_loopback() -> None:
    payload = default_config(ROOT).to_dict()
    payload["dashboard"]["listenHost"] = "0.0.0.0"
    payload["dashboard"]["controlTargets"] = ["192.0.2.10:7778"]
    payload["streamer"]["host"] = "192.0.2.11"
    payload["streamer"]["controlHost"] = "0.0.0.0"
    _, issues = parse_config(payload, ROOT)
    paths = {issue.path for issue in issues if issue.code == "loopback"}
    assert {
        "dashboard.listenHost",
        "dashboard.controlTargets[0]",
        "streamer.host",
        "streamer.controlHost",
    } <= paths


def test_disabled_gmat_does_not_gate_non_gmat_runtime_on_bridge_fields() -> None:
    payload = default_config(ROOT).to_dict()
    payload["gmat"].update(
        {
            "mode": "disabled",
            "bridgeUrl": "",
            "tokenFile": "",
            "expectedVersion": "",
        }
    )
    parsed, issues = parse_config(payload, ROOT)
    assert parsed.gmat.mode == "disabled"
    issue_paths = {issue.path for issue in issues}
    assert not {"gmat.bridgeUrl", "gmat.tokenFile", "gmat.expectedVersion"} & issue_paths


def test_wsl_profile_rejects_absolute_and_relative_windows_paths() -> None:
    payload = default_config(ROOT).to_dict()
    payload["streamer"]["inputPath"] = r"temp\\inputs\\many_body.bin"
    payload["jolt"]["binary"] = r"C:\\Users\\example\\legacy-checkout\\JoltConsumer.exe"
    _, issues = parse_config(payload, ROOT)
    path_style = {issue.path for issue in issues if issue.code == "path_style"}
    assert {"streamer.inputPath", "jolt.binary"} <= path_style


def test_persistence_is_atomic_portable_and_quarantines_bad_files(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    store = ConfigStore(root)
    config = default_config(root)
    external = portable_config(
        dataclasses.replace(
            config,
            dashboard=dataclasses.replace(config.dashboard, replay_path="../outside.jsonl"),
        ),
        root,
    )
    assert Path(external.dashboard.replay_path).is_absolute()
    saved = store.save(external, 3)
    assert saved.revision == 3
    document = json.loads(store.path.read_text(encoding="utf-8"))
    assert document["schemaVersion"] == 2
    assert document["revision"] == 3
    loaded = store.load()
    assert loaded.config == external
    store.path.write_text("{ definitely not json", encoding="utf-8")
    recovered = store.load()
    assert recovered.revision == 0 and recovered.diagnostic
    assert list(store.path.parent.glob("config-v2.wsl.corrupt-*.json"))


def test_v1_migration_preserves_legacy_file_but_drops_windows_paths(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    legacy_path = root / "temp/operator/config-v1.json"
    legacy_path.parent.mkdir(parents=True)
    defaults = default_config(root).to_dict()
    legacy = {
        **defaults,
        "jolt": {
            **defaults["jolt"],
            "exePath": r"C:\\Users\\legacy\\old-checkout\\JoltConsumer.exe",
            "railsPath": r"C:\\Users\\legacy\\old-checkout\\temp\\rails\\old.trk",
        },
        "gmat": {
            "rootPath": r"C:\\Users\\legacy\\old-checkout\\third_party\\gmat\\R2026a",
            "version": "R2026a",
        },
        "streamer": {
            **defaults["streamer"],
            "inputPath": r"C:\\Users\\legacy\\old-checkout\\temp\\inputs\\old.bin",
        },
    }
    legacy_path.write_text(
        json.dumps({"schemaVersion": 1, "revision": 7, "config": legacy}),
        encoding="utf-8",
    )

    store = ConfigStore(root)
    loaded = store.load()

    assert legacy_path.is_file()
    assert loaded.revision == 7
    assert loaded.diagnostic and "migrated read-only legacy config" in loaded.diagnostic
    assert loaded.config.jolt.binary.endswith("/JoltConsumer")
    assert "old-checkout" not in json.dumps(loaded.config.to_dict())
    assert store.path.is_file()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
