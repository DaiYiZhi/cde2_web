"""Pure command construction for every operator-owned workflow."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from cde2.runtime.paths import runtime_paths

from cde2.operator.models import OperatorConfig, ValidationIssue, _default_jolt_executable


DEMO_HOST = "127.0.0.1"
DEMO_DASHBOARD_STREAM_PORT = 7777
DEMO_JSONL_CONTROL_PORT = 7778
DEMO_BINARY_CONTROL_PORT = 7779
DEMO_JOLT_STREAM_PORT = 7780
DEMO_DASHBOARD_WEB_PORT = 8788
DEMO_INPUT_PATH = "examples/inputs/many_body_100.bin"


@dataclass(frozen=True, slots=True)
class CommandSpec:
    kind: str
    argv: tuple[str, ...]
    cwd: str
    visible: bool = False

    @property
    def display(self) -> str:
        if os.name == "nt":
            return subprocess.list2cmdline(list(self.argv))
        return " ".join(_shell_quote(part) for part in self.argv)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "display": self.display,
            "visible": self.visible,
        }


@dataclass(frozen=True, slots=True)
class CommandPreview:
    commands: dict[str, CommandSpec]
    preview_hash: str
    issues: tuple[ValidationIssue, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "commands": [command.to_dict() for command in self.commands.values()],
            "previewHash": self.preview_hash,
            "issues": [issue.to_dict() for issue in self.issues],
        }


class CommandFactory:
    def __init__(self, root: Path, python: Path | None = None) -> None:
        self.root = root.resolve()
        self.python = (python or Path(sys.executable)).resolve()
        self.powershell = "powershell.exe" if os.name == "nt" else "pwsh"
        paths = runtime_paths()
        self.data_root = paths.data_root
        self.ephemeris_root = paths.ephemeris_root
        self.examples_root = paths.examples_root
        self.artifact_root = paths.artifact_root
        self.temp_root = paths.temp_root

    def dashboard(self, config: OperatorConfig) -> CommandSpec:
        c = config.dashboard
        argv = [str(self.python), "-m", "cde2.dashboard"]
        if c.source == "listen":
            argv += ["--listen", f"{c.listen_host}:{c.listen_port}"]
        elif c.source == "connect":
            argv += ["--connect", c.connect_endpoint]
        else:
            argv += ["--replay", self.path(c.replay_path), "--speed", _number(c.replay_speed)]
        argv += ["--port", str(c.web_port)]
        if c.gravity_constant is not None:
            argv += ["--gravity-constant", _number(c.gravity_constant, decimal_integer=True)]
        for target in c.control_targets:
            argv += ["--control-target", target]
        return self._spec("dashboard", argv)

    def streamer(self, config: OperatorConfig) -> CommandSpec:
        c, f = config.streamer, config.streamer.future
        if c.source == "rails":
            argv = [str(self.python), "-m", "cde2.streams.rails"]
            if c.rails_path:
                argv += ["--input", self.path(c.rails_path)]
            argv += [
                "--t-end", _number(c.t_end),
                "--dt-out", _number(c.dt_out),
                "--position-scale", _number(c.position_scale, decimal_integer=True),
                "--radius-scale", _number(c.radius_scale, decimal_integer=True),
                "--default-radius", _number(c.default_radius),
                "--object-layer", c.object_layer,
                "--dynamic-backend", c.dynamic_backend,
                "--time-scale", _number(c.time_scale, decimal_integer=True),
                "--control-host", c.control_host,
                "--control-port", str(c.control_port),
                "--mode", c.mode,
            ]
            self._future_args(argv, config, include_backend=False)
        else:
            argv = [str(self.python), "-m", "cde2.streams.rebound"]
            if c.input_path:
                argv += ["--input", self.path(c.input_path)]
            argv += ["--snapshot", str(c.snapshot)]
            if c.integrator:
                argv += ["--integrator", c.integrator]
            if c.dt is not None:
                argv += ["--dt", _number(c.dt)]
            argv += [
                "--t-end", _number(c.t_end),
                "--dt-out", _number(c.dt_out),
                "--position-scale", _number(c.position_scale, decimal_integer=True),
                "--radius-scale", _number(c.radius_scale, decimal_integer=True),
                "--default-radius", _number(c.default_radius),
                "--object-layer", c.object_layer,
                "--time-scale", _number(c.time_scale, decimal_integer=True),
                "--control-host", c.control_host,
                "--control-port", str(c.control_port),
                "--mode", c.mode,
            ]
            self._future_args(argv, config, include_backend=True)
            if c.include_static:
                argv.append("--include-static-source")
        if c.realtime:
            argv.append("--realtime")
        if c.mode == "file":
            argv += ["--output", self.path(c.output_path)]
        elif c.mode in ("tcp", "udp"):
            argv += ["--host", c.host, "--port", str(c.port)]
        if c.epoch_utcgregorian:
            argv += ["--epoch-utcgregorian", c.epoch_utcgregorian]
        return self._spec("streamer", argv)

    def _future_args(self, argv: list[str], config: OperatorConfig, *, include_backend: bool) -> None:
        f = config.streamer.future
        argv += [
            "--future-horizon", _number(f.horizon),
            "--future-samples", str(f.samples),
            "--future-every", _number(f.every),
            "--future-max-points", str(f.max_points),
            "--future-workers", str(max(1, f.workers)),
        ]
        if include_backend:
            argv += [
                "--future-backend", f.backend,
                "--future-gmat-central-body", f.gmat_central_body,
                "--future-gmat-central-index", str(f.gmat_central_index),
                "--future-gmat-units", f.gmat_units,
                "--future-gmat-groups", ",".join(f.gmat_groups) or "ship,probe,debris",
            ]
        self._gmat_bridge_args(argv, config)

    def _gmat_bridge_args(self, argv: list[str], config: OperatorConfig) -> None:
        gmat = config.gmat
        argv += ["--gmat-mode", gmat.mode]
        if gmat.mode != "bridge":
            return
        argv += [
            "--gmat-bridge-url", gmat.bridge_url,
            "--gmat-bridge-token-file", self.path(gmat.token_file),
            "--gmat-health-timeout", _number(gmat.health_timeout_s),
            "--gmat-future-timeout", _number(gmat.future_timeout_s),
            "--gmat-finite-burn-timeout", _number(gmat.finite_burn_timeout_s),
            "--gmat-future-fallback", gmat.future_fallback,
            "--gmat-expected-version", gmat.expected_version,
        ]

    def jolt(self, config: OperatorConfig) -> CommandSpec:
        c = config.jolt
        argv = [self.artifact_path(c.binary)]
        if c.mode == "rails":
            if c.rails_path:
                argv += ["--rails", self.path(c.rails_path)]
            argv += [
                "--duration", _number(c.duration),
                "--time-scale", _number(c.time_scale, decimal_integer=True),
                "--position-scale", _number(c.position_scale),
                "--radius-scale", _number(c.radius_scale),
            ]
            if c.origin_body:
                argv += ["--origin-body", c.origin_body]
            argv += ["--control-port", str(c.control_port)]
            if not c.realtime:
                argv.append("--no-realtime")
        else:
            argv += ["--port", str(c.stream_port)]
            if c.stream_time_scale != 1.0:
                argv += ["--time-scale", _number(c.stream_time_scale)]
        argv += ["--physics-dt", _number(c.physics_dt)]
        if c.threads is not None:
            argv += ["--threads", str(c.threads)]
        argv += ["--collision-steps", str(c.collision_steps)]
        return self._spec("jolt", argv)

    def jolt_build(self, config: OperatorConfig) -> CommandSpec:
        return self._spec("joltBuild", [
            str(self.python),
            "tools/build/dev.py",
            "build-jolt",
            "--config",
            config.jolt.build_config,
        ])

    def demo_config(self, config: OperatorConfig) -> OperatorConfig:
        """Return the fixed, loopback-only configuration for the complete demo.

        The demo intentionally runs two independent REBOUND consumers from the
        same installed example: JSONL feeds the browser Dashboard, while the
        compact binary stream feeds JoltConsumer.  Keeping both the input and
        ports fixed makes admission and rollback deterministic and prevents a
        disposable user-selected input from breaking the installed demo.
        """
        dashboard = dataclasses.replace(
            config.dashboard,
            source="listen",
            listen_host=DEMO_HOST,
            listen_port=DEMO_DASHBOARD_STREAM_PORT,
            web_port=DEMO_DASHBOARD_WEB_PORT,
            control_targets=(
                f"{DEMO_HOST}:{DEMO_JSONL_CONTROL_PORT}",
                f"{DEMO_HOST}:{DEMO_BINARY_CONTROL_PORT}",
            ),
        )
        streamer = dataclasses.replace(
            config.streamer,
            source="rebound",
            input_path=DEMO_INPUT_PATH,
            mode="tcp",
            host=DEMO_HOST,
            port=DEMO_DASHBOARD_STREAM_PORT,
            control_host=DEMO_HOST,
            control_port=DEMO_JSONL_CONTROL_PORT,
            realtime=True,
            time_scale=config.runtime.time_scale,
        )
        build_config = os.environ.get("CDE2_BUILD_CONFIG", "Release").strip()
        if build_config not in {"Debug", "Release", "Distribution"}:
            build_config = "Release"
        jolt = dataclasses.replace(
            config.jolt,
            binary=_default_jolt_executable(build_config),
            build_config=build_config,
            mode="stream",
            stream_port=DEMO_JOLT_STREAM_PORT,
            stream_time_scale=1.0,
            control_port=0,
        )
        return dataclasses.replace(
            config,
            dashboard=dashboard,
            streamer=streamer,
            jolt=jolt,
        )

    def demo_jolt(self, config: OperatorConfig) -> CommandSpec:
        return dataclasses.replace(
            self.jolt(self.demo_config(config)), kind="workflow.demo.jolt"
        )

    def demo_jolt_streamer(self, config: OperatorConfig) -> CommandSpec:
        demo = self.demo_config(config)
        c = demo.streamer
        argv = [str(self.python), "-m", "cde2.streams.binary"]
        if c.input_path:
            argv += ["--input", self.path(c.input_path)]
        argv += ["--snapshot", str(c.snapshot)]
        if c.integrator:
            argv += ["--integrator", c.integrator]
        if c.dt is not None:
            argv += ["--dt", _number(c.dt)]
        argv += [
            "--t-end", _number(c.t_end),
            "--dt-out", _number(c.dt_out),
            "--position-scale", _number(c.position_scale, decimal_integer=True),
            "--radius-scale", _number(c.radius_scale, decimal_integer=True),
            "--default-radius", _number(c.default_radius),
            "--time-scale", _number(demo.runtime.time_scale, decimal_integer=True),
            "--mode", "tcp",
            "--host", DEMO_HOST,
            "--port", str(DEMO_JOLT_STREAM_PORT),
            "--control-host", DEMO_HOST,
            "--control-port", str(DEMO_BINARY_CONTROL_PORT),
            "--realtime",
        ]
        return self._spec("workflow.demo.joltStreamer", argv)

    def demo_dashboard(self, config: OperatorConfig) -> CommandSpec:
        return dataclasses.replace(
            self.dashboard(self.demo_config(config)), kind="workflow.demo.dashboard"
        )

    def demo_streamer(self, config: OperatorConfig) -> CommandSpec:
        return dataclasses.replace(
            self.streamer(self.demo_config(config)), kind="workflow.demo.streamer"
        )

    def kernels_download(self, config: OperatorConfig) -> CommandSpec:
        argv = [str(self.python), "tools/ephemeris/download_spice_kernels.py"]
        for key in config.ephemeris.download_kernels:
            argv += ["--kernel", key]
        return self._spec("kernelsDownload", argv)

    def kernels_list(self, config: OperatorConfig) -> CommandSpec:
        return self._spec("kernelsList", [str(self.python), "tools/ephemeris/download_spice_kernels.py", "--list"])

    def ephemeris(self, config: OperatorConfig) -> CommandSpec:
        c = config.ephemeris
        argv = [
            str(self.python),
            "tools/ephemeris/create_solar_system_from_spice.py",
            "--tls", self.path(c.tls_path),
            "--body-config", self.path(c.body_config_path),
            "--epoch", c.epoch,
            "--frame", c.frame,
            "--snapshot-json", self.path(c.snapshot_json_path),
            "--duration-days", _number(c.duration_days),
            "--sample-dt-hours", _number(c.sample_dt_hours),
            "--rails-units", c.rails_units,
        ]
        for bsp in c.bsp_paths:
            argv += ["--bsp", self.path(bsp)]
        if c.bodies:
            argv.append("--bodies")
            argv.extend(c.bodies)
        argv += ["--rebound-output", self.path(c.rebound_output_path) if c.write_rebound else ""]
        if c.write_rails:
            argv += ["--rails-output", self.path(c.rails_output_path)]
        if c.move_to_com:
            argv.append("--move-to-com")
        return self._spec("ephemeris", argv)

    def all(self, config: OperatorConfig) -> dict[str, CommandSpec]:
        builders: tuple[tuple[str, Callable[[OperatorConfig], CommandSpec]], ...] = (
            ("dashboard", self.dashboard),
            ("streamer", self.streamer),
            ("jolt", self.jolt),
            ("joltBuild", self.jolt_build),
            ("kernelsDownload", self.kernels_download),
            ("kernelsList", self.kernels_list),
            ("ephemeris", self.ephemeris),
        )
        commands = {name: builder(config) for name, builder in builders}
        workflow_config = self.realtime_config(config)
        commands["workflow.dashboard"] = dataclasses.replace(
            self.dashboard(workflow_config), kind="workflow.dashboard"
        )
        commands["workflow.streamer"] = dataclasses.replace(
            self.streamer(workflow_config), kind="workflow.streamer"
        )
        commands["workflow.demo.jolt"] = self.demo_jolt(config)
        commands["workflow.demo.joltStreamer"] = self.demo_jolt_streamer(config)
        commands["workflow.demo.dashboard"] = self.demo_dashboard(config)
        commands["workflow.demo.streamer"] = self.demo_streamer(config)
        return commands

    def realtime_config(self, config: OperatorConfig) -> OperatorConfig:
        dashboard, streamer = config.dashboard, config.streamer
        targets: list[str] = []
        if streamer.control_port > 0:
            targets.append(f"{streamer.control_host}:{streamer.control_port}")
        if config.jolt.control_port > 0:
            targets.append(f"127.0.0.1:{config.jolt.control_port}")
        connect_host = dashboard.listen_host if dashboard.listen_host in ("127.0.0.1", "localhost", "::1") else "127.0.0.1"
        return dataclasses.replace(
            config,
            dashboard=dataclasses.replace(
                dashboard,
                source="listen",
                listen_host=connect_host,
                control_targets=tuple(targets),
            ),
            streamer=dataclasses.replace(
                streamer,
                mode="tcp",
                host=connect_host,
                port=dashboard.listen_port,
                realtime=True,
                time_scale=config.runtime.time_scale,
            ),
        )

    def workflow_dashboard(self, config: OperatorConfig) -> CommandSpec:
        return dataclasses.replace(
            self.dashboard(self.realtime_config(config)), kind="workflow.dashboard"
        )

    def workflow_streamer(self, config: OperatorConfig) -> CommandSpec:
        return dataclasses.replace(
            self.streamer(self.realtime_config(config)), kind="workflow.streamer"
        )

    def preview(self, config: OperatorConfig, issues: tuple[ValidationIssue, ...] = ()) -> CommandPreview:
        commands = self.all(config)
        canonical = {
            "config": config.to_dict(),
            "commands": {name: spec.to_dict() for name, spec in commands.items()},
        }
        digest = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return CommandPreview(commands, digest, issues)

    def path(self, value: str) -> str:
        if not value:
            return ""
        path = Path(value).expanduser()
        if not path.is_absolute():
            parts = path.parts
            if len(parts) >= 2 and parts[:2] == ("third_party", "ephemeris"):
                path = self.ephemeris_root.joinpath(*parts[2:])
            elif parts and parts[0] == "temp":
                path = self.temp_root.joinpath(*parts[1:])
            elif parts and parts[0] == "data":
                path = self.data_root.joinpath(*parts[1:])
            elif parts and parts[0] == "examples":
                path = self.examples_root.joinpath(*parts[1:])
            else:
                path = self.root / path
        return str(path.resolve(strict=False))

    def artifact_path(self, value: str) -> str:
        if not value:
            return ""
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.artifact_root / path
        return str(path.resolve(strict=False))

    def _spec(self, kind: str, argv: list[str], *, cwd: str | None = None, visible: bool = False) -> CommandSpec:
        return CommandSpec(kind, tuple(str(part) for part in argv), cwd or str(self.root), visible)


def _number(value: float, *, decimal_integer: bool = False) -> str:
    parsed = float(value)
    if parsed.is_integer():
        return f"{parsed:.1f}" if decimal_integer else str(int(parsed))
    return repr(parsed)


def _shell_quote(value: str) -> str:
    if not value or any(ch.isspace() or ch in "'\"$`" for ch in value):
        return "'" + value.replace("'", "'\\''") + "'"
    return value
