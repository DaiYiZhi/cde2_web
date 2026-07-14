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

from .models import OperatorConfig, ValidationIssue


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

    def dashboard(self, config: OperatorConfig) -> CommandSpec:
        c = config.dashboard
        argv = [str(self.python), "dashboard.py"]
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
            argv = [str(self.python), "rails_to_jolt.py"]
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
            argv = [str(self.python), "rebound_to_jolt.py"]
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
                "--future-gmat-dir", self.path(config.gmat.root_path),
                "--future-gmat-central-body", f.gmat_central_body,
                "--future-gmat-central-index", str(f.gmat_central_index),
                "--future-gmat-units", f.gmat_units,
                "--future-gmat-groups", ",".join(f.gmat_groups) or "ship,probe,debris",
            ]

    def jolt(self, config: OperatorConfig) -> CommandSpec:
        c = config.jolt
        argv = [self.path(c.exe_path)]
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
            self.powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(self.root / "scripts/build_jolt_consumer.ps1"),
            "-Config",
            config.jolt.build_config,
        ])

    def kernels_download(self, config: OperatorConfig) -> CommandSpec:
        argv = [str(self.python), "scripts/download_spice_kernels.py"]
        for key in config.ephemeris.download_kernels:
            argv += ["--kernel", key]
        return self._spec("kernelsDownload", argv)

    def kernels_list(self, config: OperatorConfig) -> CommandSpec:
        return self._spec("kernelsList", [str(self.python), "scripts/download_spice_kernels.py", "--list"])

    def ephemeris(self, config: OperatorConfig) -> CommandSpec:
        c = config.ephemeris
        argv = [
            str(self.python),
            "scripts/create_solar_system_from_spice.py",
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

    def gmat_gui(self, config: OperatorConfig) -> CommandSpec:
        exe = self.path(config.gmat.exe_path)
        return self._spec("gmatGui", [exe], cwd=str(Path(exe).parent), visible=True)

    def gmat_console(self, config: OperatorConfig) -> CommandSpec:
        exe = self.path(config.gmat.console_path)
        argv = [exe]
        if config.gmat.script_path:
            argv.append(self.path(config.gmat.script_path))
        return self._spec("gmatConsole", argv, cwd=str(Path(exe).parent))

    def gmat_download(self, config: OperatorConfig) -> CommandSpec:
        install = Path(self.path(config.gmat.root_path))
        return self._spec("gmatDownload", [
            str(self.python),
            "scripts/download_gmat.py",
            "--version", config.gmat.version,
            "--root", str(install.parent),
            "--install-dir", str(install),
        ])

    def gmat_batch(self, config: OperatorConfig) -> CommandSpec:
        c = config.gmat
        argv = [
            str(self.python),
            "scripts/run_gmat_batch.py",
            "--gmat-console", self.path(c.console_path),
            "--jobs", str(c.batch_workers),
            "--output-dir", self.path(c.batch_output_path),
            "--timeout", _number(c.batch_timeout),
        ]
        for script in c.batch_scripts:
            argv += ["--script", self.path(script)]
        for path in c.batch_list_paths:
            argv += ["--script-list", self.path(path)]
        return self._spec("gmatBatch", argv)

    def all(self, config: OperatorConfig) -> dict[str, CommandSpec]:
        builders: tuple[tuple[str, Callable[[OperatorConfig], CommandSpec]], ...] = (
            ("dashboard", self.dashboard),
            ("streamer", self.streamer),
            ("jolt", self.jolt),
            ("joltBuild", self.jolt_build),
            ("kernelsDownload", self.kernels_download),
            ("kernelsList", self.kernels_list),
            ("ephemeris", self.ephemeris),
            ("gmatDownload", self.gmat_download),
            ("gmatGui", self.gmat_gui),
            ("gmatConsole", self.gmat_console),
            ("gmatBatch", self.gmat_batch),
        )
        commands = {name: builder(config) for name, builder in builders}
        workflow_config = self.realtime_config(config)
        commands["workflow.dashboard"] = dataclasses.replace(
            self.dashboard(workflow_config), kind="workflow.dashboard"
        )
        commands["workflow.streamer"] = dataclasses.replace(
            self.streamer(workflow_config), kind="workflow.streamer"
        )
        return commands

    def realtime_config(self, config: OperatorConfig) -> OperatorConfig:
        dashboard, streamer = config.dashboard, config.streamer
        targets: list[str] = []
        if streamer.control_port > 0:
            targets.append(f"{streamer.control_host}:{streamer.control_port}")
        if config.jolt.control_port > 0:
            targets.append(f"127.0.0.1:{config.jolt.control_port}")
        connect_host = (
            "127.0.0.1" if dashboard.listen_host in ("0.0.0.0", "::", "")
            else dashboard.listen_host
        )
        return dataclasses.replace(
            config,
            dashboard=dataclasses.replace(dashboard, source="listen", control_targets=tuple(targets)),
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
            path = self.root / path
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
