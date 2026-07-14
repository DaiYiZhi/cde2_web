"""Typed operator configuration, normalization, and validation."""

from __future__ import annotations

import dataclasses
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    path: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return dataclasses.asdict(self)


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    time_scale: float = 1.0
    output_fps: float = 30.0
    paused: bool = False


@dataclass(frozen=True, slots=True)
class DashboardConfig:
    source: str = "listen"
    listen_host: str = "127.0.0.1"
    listen_port: int = 7777
    connect_endpoint: str = "127.0.0.1:7777"
    replay_path: str = "test_data.jsonl"
    web_port: int = 8788
    replay_speed: float = 1.0
    gravity_constant: float | None = 1.0
    control_targets: tuple[str, ...] = ("127.0.0.1:7778", "127.0.0.1:7779")


@dataclass(frozen=True, slots=True)
class FutureConfig:
    horizon: float = 3600.0
    samples: int = 720
    every: float = 60.0
    max_points: int = 24000
    workers: int = 1
    backend: str = "native"
    gmat_central_body: str = "Earth"
    gmat_central_index: int = -1
    gmat_units: str = "auto"
    gmat_groups: tuple[str, ...] = ("ship", "probe", "debris")


@dataclass(frozen=True, slots=True)
class StreamerConfig:
    source: str = "rebound"
    input_path: str = "temp/inputs/many_body_100.bin"
    rails_path: str = "temp/rails/solar_system_de440.trk"
    snapshot: int = -1
    integrator: str = ""
    dt: float | None = None
    epoch_utcgregorian: str = ""
    t_end: float = 3600.0
    dt_out: float = 0.1
    future: FutureConfig = field(default_factory=FutureConfig)
    dynamic_backend: str = "rebound"
    position_scale: float = 1.0
    radius_scale: float = 1.0
    default_radius: float = 0.02
    object_layer: str = "MOVING"
    include_static: bool = True
    realtime: bool = True
    time_scale: float = 1.0
    mode: str = "tcp"
    output_path: str = "temp/streams/rebound_jolt.jsonl"
    host: str = "127.0.0.1"
    port: int = 7777
    control_host: str = "127.0.0.1"
    control_port: int = 7778


@dataclass(frozen=True, slots=True)
class JoltConfig:
    exe_path: str = "temp/build/jolt-consumer/Release/JoltConsumer.exe"
    build_config: str = "Release"
    mode: str = "rails"
    rails_path: str = "temp/rails/solar_system_de440.trk"
    stream_port: int = 7777
    stream_time_scale: float = 1.0
    control_port: int = 7779
    duration: float = 3600.0
    physics_dt: float = 0.0166667
    time_scale: float = 1.0
    position_scale: float = 1e-11
    radius_scale: float = 1e-11
    origin_body: str = "earth"
    threads: int | None = None
    collision_steps: int = 1
    realtime: bool = True


@dataclass(frozen=True, slots=True)
class EphemerisConfig:
    bsp_paths: tuple[str, ...] = ()
    download_kernels: tuple[str, ...] = (
        "de440", "naif0012", "mars_moons", "jupiter_moons",
        "saturn_moons", "asteroids_300", "pluto_moons",
    )
    tls_path: str = "data/ephemeris/naif0012.tls"
    body_config_path: str = "data/ephemeris/body_constants.json"
    epoch: str = "2026-05-21 00:00:00 UTC"
    frame: str = "ECLIPJ2000"
    bodies: tuple[str, ...] = ()
    snapshot_json_path: str = "temp/inputs/solar_system_de440.json"
    rebound_output_path: str = "temp/inputs/solar_system_de440.bin"
    write_rebound: bool = True
    rails_output_path: str = "temp/rails/solar_system_de440.trk"
    write_rails: bool = True
    duration_days: float = 365.0
    sample_dt_hours: float = 1.0
    rails_units: str = "cm"
    move_to_com: bool = False


@dataclass(frozen=True, slots=True)
class GmatConfig:
    root_path: str = "third_party/gmat/R2026a"
    exe_path: str = "third_party/gmat/R2026a/bin/GMAT.exe"
    console_path: str = "third_party/gmat/R2026a/bin/GmatConsole.exe"
    script_path: str = ""
    version: str = "R2026a"
    batch_scripts: tuple[str, ...] = ()
    batch_list_paths: tuple[str, ...] = ()
    batch_workers: int = 1
    batch_output_path: str = "temp/gmat-batch"
    batch_timeout: float = 0.0


@dataclass(frozen=True, slots=True)
class OperatorConfig:
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    dashboard: DashboardConfig = field(default_factory=DashboardConfig)
    streamer: StreamerConfig = field(default_factory=StreamerConfig)
    jolt: JoltConfig = field(default_factory=JoltConfig)
    ephemeris: EphemerisConfig = field(default_factory=EphemerisConfig)
    gmat: GmatConfig = field(default_factory=GmatConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime": {
                "timeScale": _json_number(self.runtime.time_scale),
                "outputFps": _json_number(self.runtime.output_fps),
                "paused": self.runtime.paused,
            },
            "dashboard": {
                "source": self.dashboard.source,
                "listenHost": self.dashboard.listen_host,
                "listenPort": str(self.dashboard.listen_port),
                "connectEndpoint": self.dashboard.connect_endpoint,
                "replayPath": self.dashboard.replay_path,
                "webPort": str(self.dashboard.web_port),
                "replaySpeed": _json_number(self.dashboard.replay_speed),
                "gravityConstant": "" if self.dashboard.gravity_constant is None else _json_number(self.dashboard.gravity_constant),
                "controlTargets": list(self.dashboard.control_targets),
            },
            "streamer": {
                "source": self.streamer.source,
                "inputPath": self.streamer.input_path,
                "railsPath": self.streamer.rails_path,
                "snapshot": str(self.streamer.snapshot),
                "integrator": self.streamer.integrator,
                "dt": "" if self.streamer.dt is None else _json_number(self.streamer.dt),
                "epochUtcGregorian": self.streamer.epoch_utcgregorian,
                "tEnd": _json_number(self.streamer.t_end),
                "dtOut": _json_number(self.streamer.dt_out),
                "future": {
                    "horizon": _json_number(self.streamer.future.horizon),
                    "samples": str(self.streamer.future.samples),
                    "every": _json_number(self.streamer.future.every),
                    "maxPoints": str(self.streamer.future.max_points),
                    "workers": str(self.streamer.future.workers),
                    "backend": self.streamer.future.backend,
                    "gmatCentralBody": self.streamer.future.gmat_central_body,
                    "gmatCentralIndex": str(self.streamer.future.gmat_central_index),
                    "gmatUnits": self.streamer.future.gmat_units,
                    "gmatGroups": list(self.streamer.future.gmat_groups),
                },
                "dynamicBackend": self.streamer.dynamic_backend,
                "positionScale": _json_number(self.streamer.position_scale),
                "radiusScale": _json_number(self.streamer.radius_scale),
                "defaultRadius": _json_number(self.streamer.default_radius),
                "objectLayer": self.streamer.object_layer,
                "includeStatic": self.streamer.include_static,
                "realtime": self.streamer.realtime,
                "timeScale": _json_number(self.streamer.time_scale),
                "mode": self.streamer.mode,
                "outputPath": self.streamer.output_path,
                "host": self.streamer.host,
                "port": str(self.streamer.port),
                "controlHost": self.streamer.control_host,
                "controlPort": str(self.streamer.control_port),
            },
            "jolt": {
                "exePath": self.jolt.exe_path,
                "buildConfig": self.jolt.build_config,
                "mode": self.jolt.mode,
                "railsPath": self.jolt.rails_path,
                "streamPort": str(self.jolt.stream_port),
                "streamTimeScale": _json_number(self.jolt.stream_time_scale),
                "controlPort": str(self.jolt.control_port),
                "duration": _json_number(self.jolt.duration),
                "physicsDt": _json_number(self.jolt.physics_dt),
                "timeScale": _json_number(self.jolt.time_scale),
                "positionScale": _json_number(self.jolt.position_scale),
                "radiusScale": _json_number(self.jolt.radius_scale),
                "originBody": self.jolt.origin_body,
                "threads": "" if self.jolt.threads is None else str(self.jolt.threads),
                "collisionSteps": str(self.jolt.collision_steps),
                "realtime": self.jolt.realtime,
            },
            "ephemeris": {
                "bspPaths": list(self.ephemeris.bsp_paths),
                "downloadKernels": list(self.ephemeris.download_kernels),
                "tlsPath": self.ephemeris.tls_path,
                "bodyConfigPath": self.ephemeris.body_config_path,
                "epoch": self.ephemeris.epoch,
                "frame": self.ephemeris.frame,
                "bodies": list(self.ephemeris.bodies),
                "snapshotJsonPath": self.ephemeris.snapshot_json_path,
                "reboundOutputPath": self.ephemeris.rebound_output_path,
                "writeRebound": self.ephemeris.write_rebound,
                "railsOutputPath": self.ephemeris.rails_output_path,
                "writeRails": self.ephemeris.write_rails,
                "durationDays": _json_number(self.ephemeris.duration_days),
                "sampleDtHours": _json_number(self.ephemeris.sample_dt_hours),
                "railsUnits": self.ephemeris.rails_units,
                "moveToCom": self.ephemeris.move_to_com,
            },
            "gmat": {
                "rootPath": self.gmat.root_path,
                "exePath": self.gmat.exe_path,
                "consolePath": self.gmat.console_path,
                "scriptPath": self.gmat.script_path,
                "version": self.gmat.version,
                "batchScripts": list(self.gmat.batch_scripts),
                "batchListPaths": list(self.gmat.batch_list_paths),
                "batchWorkers": str(self.gmat.batch_workers),
                "batchOutputPath": self.gmat.batch_output_path,
                "batchTimeout": _json_number(self.gmat.batch_timeout),
            },
        }


def default_config(root: Path) -> OperatorConfig:
    """Return checkout-portable defaults while respecting an existing Debug Jolt build."""
    cpu_count = os.cpu_count() or 2
    workers = max(1, min(4, cpu_count))
    batch_workers = max(1, min(4, cpu_count - 1))
    release = root / "temp/build/jolt-consumer/Release/JoltConsumer.exe"
    jolt_path = (
        "temp/build/jolt-consumer/Release/JoltConsumer.exe"
        if release.exists()
        else "temp/build/jolt-consumer/Debug/JoltConsumer.exe"
    )
    bsp_names = (
        "mar099s.bsp", "jup365.bsp", "sat441.bsp",
        "codes_300ast_20100725.bsp", "plu060.bsp", "de440.bsp",
    )
    return OperatorConfig(
        streamer=dataclasses.replace(
            StreamerConfig(), future=dataclasses.replace(FutureConfig(), workers=workers)
        ),
        jolt=dataclasses.replace(JoltConfig(), exe_path=jolt_path),
        ephemeris=dataclasses.replace(
            EphemerisConfig(),
            bsp_paths=tuple(f"data/ephemeris/{name}" for name in bsp_names),
        ),
        gmat=dataclasses.replace(GmatConfig(), batch_workers=batch_workers),
    )


class _Reader:
    def __init__(self, value: Any, defaults: OperatorConfig) -> None:
        self.data = value if isinstance(value, Mapping) else {}
        self.defaults = defaults
        self.issues: list[ValidationIssue] = []
        if not isinstance(value, Mapping):
            self.issue("config", "type", "config must be an object")

    def issue(self, path: str, code: str, message: str) -> None:
        self.issues.append(ValidationIssue(path, code, message))

    def section(self, key: str) -> Mapping[str, Any]:
        value = self.data.get(key, {})
        if not isinstance(value, Mapping):
            self.issue(key, "type", f"{key} must be an object")
            return {}
        return value

    def text(self, section: Mapping[str, Any], key: str, default: str, path: str, *, required: bool = False) -> str:
        value = section.get(key, default)
        if not isinstance(value, str):
            self.issue(path, "type", f"{path} must be text")
            return default
        value = value.strip()
        if required and not value:
            self.issue(path, "required", f"{path} is required")
        return value

    def boolean(self, section: Mapping[str, Any], key: str, default: bool, path: str) -> bool:
        value = section.get(key, default)
        if isinstance(value, bool):
            return value
        self.issue(path, "type", f"{path} must be true or false")
        return default

    def number(
        self, section: Mapping[str, Any], key: str, default: float, path: str,
        *, minimum: float | None = None, positive: bool = False,
    ) -> float:
        value = section.get(key, default)
        if isinstance(value, bool):
            self.issue(path, "number", f"{path} must be a finite number")
            return default
        try:
            parsed = float(value)
        except (TypeError, ValueError, OverflowError):
            self.issue(path, "number", f"{path} must be a finite number")
            return default
        if not math.isfinite(parsed):
            self.issue(path, "number", f"{path} must be a finite number")
            return default
        if positive and parsed <= 0:
            self.issue(path, "range", f"{path} must be greater than zero")
        elif minimum is not None and parsed < minimum:
            self.issue(path, "range", f"{path} must be at least {minimum:g}")
        return parsed

    def optional_number(
        self, section: Mapping[str, Any], key: str, default: float | None, path: str,
        *, positive: bool = False,
    ) -> float | None:
        value = section.get(key, default)
        if value is None or value == "":
            return None
        return self.number({key: value}, key, default or 0.0, path, positive=positive)

    def integer(
        self, section: Mapping[str, Any], key: str, default: int, path: str,
        *, minimum: int | None = None, maximum: int | None = None,
    ) -> int:
        value = section.get(key, default)
        if isinstance(value, bool):
            self.issue(path, "integer", f"{path} must be an integer")
            return default
        try:
            numeric = float(value)
            parsed = int(numeric)
            if not math.isfinite(numeric) or numeric != parsed:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            self.issue(path, "integer", f"{path} must be an integer")
            return default
        if minimum is not None and parsed < minimum or maximum is not None and parsed > maximum:
            bounds = f"{minimum if minimum is not None else '-inf'}..{maximum if maximum is not None else 'inf'}"
            self.issue(path, "range", f"{path} must be in {bounds}")
        return parsed

    def optional_integer(
        self, section: Mapping[str, Any], key: str, default: int | None, path: str,
        *, minimum: int | None = None,
    ) -> int | None:
        value = section.get(key, default)
        if value is None or value == "":
            return None
        return self.integer({key: value}, key, default or 0, path, minimum=minimum)

    def choice(self, section: Mapping[str, Any], key: str, default: str, path: str, values: Iterable[str]) -> str:
        parsed = self.text(section, key, default, path)
        allowed = tuple(values)
        if parsed not in allowed:
            self.issue(path, "choice", f"{path} must be one of: {', '.join(allowed)}")
            return default
        return parsed

    def texts(self, section: Mapping[str, Any], key: str, default: tuple[str, ...], path: str) -> tuple[str, ...]:
        value = section.get(key, list(default))
        if isinstance(value, str):
            # Accept legacy semicolon/newline lists at the API edge, then normalize.
            parts = value.replace("\n", ";").split(";")
        elif isinstance(value, (list, tuple)):
            parts = value
        else:
            self.issue(path, "type", f"{path} must be an array of text")
            return default
        output: list[str] = []
        for index, part in enumerate(parts):
            if not isinstance(part, str):
                self.issue(f"{path}[{index}]", "type", "list item must be text")
                continue
            if part.strip():
                output.append(part.strip())
        return tuple(output)


def parse_config(value: Any, root: Path) -> tuple[OperatorConfig, tuple[ValidationIssue, ...]]:
    defaults = default_config(root)
    r = _Reader(value, defaults)
    runtime = r.section("runtime")
    dashboard = r.section("dashboard")
    streamer = r.section("streamer")
    future = streamer.get("future", {})
    if not isinstance(future, Mapping):
        r.issue("streamer.future", "type", "streamer.future must be an object")
        future = {}
    jolt = r.section("jolt")
    ephemeris = r.section("ephemeris")
    gmat = r.section("gmat")

    cfg = OperatorConfig(
        runtime=RuntimeConfig(
            time_scale=r.number(runtime, "timeScale", defaults.runtime.time_scale, "runtime.timeScale", positive=True),
            output_fps=r.number(runtime, "outputFps", defaults.runtime.output_fps, "runtime.outputFps", positive=True),
            paused=r.boolean(runtime, "paused", defaults.runtime.paused, "runtime.paused"),
        ),
        dashboard=DashboardConfig(
            source=r.choice(dashboard, "source", defaults.dashboard.source, "dashboard.source", ("listen", "connect", "replay")),
            listen_host=r.text(dashboard, "listenHost", defaults.dashboard.listen_host, "dashboard.listenHost"),
            listen_port=r.integer(dashboard, "listenPort", defaults.dashboard.listen_port, "dashboard.listenPort", minimum=1, maximum=65535),
            connect_endpoint=r.text(dashboard, "connectEndpoint", defaults.dashboard.connect_endpoint, "dashboard.connectEndpoint"),
            replay_path=r.text(dashboard, "replayPath", defaults.dashboard.replay_path, "dashboard.replayPath"),
            web_port=r.integer(dashboard, "webPort", defaults.dashboard.web_port, "dashboard.webPort", minimum=1, maximum=65535),
            replay_speed=r.number(dashboard, "replaySpeed", defaults.dashboard.replay_speed, "dashboard.replaySpeed", positive=True),
            gravity_constant=r.optional_number(dashboard, "gravityConstant", defaults.dashboard.gravity_constant, "dashboard.gravityConstant"),
            control_targets=r.texts(dashboard, "controlTargets", defaults.dashboard.control_targets, "dashboard.controlTargets"),
        ),
        streamer=StreamerConfig(
            source=r.choice(streamer, "source", defaults.streamer.source, "streamer.source", ("rebound", "rails")),
            input_path=r.text(streamer, "inputPath", defaults.streamer.input_path, "streamer.inputPath"),
            rails_path=r.text(streamer, "railsPath", defaults.streamer.rails_path, "streamer.railsPath"),
            snapshot=r.integer(streamer, "snapshot", defaults.streamer.snapshot, "streamer.snapshot"),
            integrator=r.text(streamer, "integrator", defaults.streamer.integrator, "streamer.integrator"),
            dt=r.optional_number(streamer, "dt", defaults.streamer.dt, "streamer.dt", positive=True),
            epoch_utcgregorian=r.text(streamer, "epochUtcGregorian", defaults.streamer.epoch_utcgregorian, "streamer.epochUtcGregorian"),
            t_end=r.number(streamer, "tEnd", defaults.streamer.t_end, "streamer.tEnd", minimum=0),
            dt_out=r.number(streamer, "dtOut", defaults.streamer.dt_out, "streamer.dtOut", positive=True),
            future=FutureConfig(
                horizon=r.number(future, "horizon", defaults.streamer.future.horizon, "streamer.future.horizon", minimum=0),
                samples=r.integer(future, "samples", defaults.streamer.future.samples, "streamer.future.samples", minimum=1),
                every=r.number(future, "every", defaults.streamer.future.every, "streamer.future.every", positive=True),
                max_points=r.integer(future, "maxPoints", defaults.streamer.future.max_points, "streamer.future.maxPoints", minimum=0),
                workers=r.integer(future, "workers", defaults.streamer.future.workers, "streamer.future.workers", minimum=1),
                backend=r.choice(future, "backend", defaults.streamer.future.backend, "streamer.future.backend", ("native", "gmat", "auto")),
                gmat_central_body=r.text(future, "gmatCentralBody", defaults.streamer.future.gmat_central_body, "streamer.future.gmatCentralBody", required=True),
                gmat_central_index=r.integer(future, "gmatCentralIndex", defaults.streamer.future.gmat_central_index, "streamer.future.gmatCentralIndex"),
                gmat_units=r.choice(future, "gmatUnits", defaults.streamer.future.gmat_units, "streamer.future.gmatUnits", ("auto", "cm", "m", "km")),
                gmat_groups=r.texts(future, "gmatGroups", defaults.streamer.future.gmat_groups, "streamer.future.gmatGroups"),
            ),
            dynamic_backend=r.choice(streamer, "dynamicBackend", defaults.streamer.dynamic_backend, "streamer.dynamicBackend", ("rebound", "rk4", "constant")),
            position_scale=r.number(streamer, "positionScale", defaults.streamer.position_scale, "streamer.positionScale"),
            radius_scale=r.number(streamer, "radiusScale", defaults.streamer.radius_scale, "streamer.radiusScale"),
            default_radius=r.number(streamer, "defaultRadius", defaults.streamer.default_radius, "streamer.defaultRadius", positive=True),
            object_layer=r.text(streamer, "objectLayer", defaults.streamer.object_layer, "streamer.objectLayer", required=True),
            include_static=r.boolean(streamer, "includeStatic", defaults.streamer.include_static, "streamer.includeStatic"),
            realtime=r.boolean(streamer, "realtime", defaults.streamer.realtime, "streamer.realtime"),
            time_scale=r.number(streamer, "timeScale", defaults.streamer.time_scale, "streamer.timeScale", positive=True),
            mode=r.choice(streamer, "mode", defaults.streamer.mode, "streamer.mode", ("stdout", "file", "tcp", "udp")),
            output_path=r.text(streamer, "outputPath", defaults.streamer.output_path, "streamer.outputPath"),
            host=r.text(streamer, "host", defaults.streamer.host, "streamer.host"),
            port=r.integer(streamer, "port", defaults.streamer.port, "streamer.port", minimum=1, maximum=65535),
            control_host=r.text(streamer, "controlHost", defaults.streamer.control_host, "streamer.controlHost", required=True),
            control_port=r.integer(streamer, "controlPort", defaults.streamer.control_port, "streamer.controlPort", minimum=0, maximum=65535),
        ),
        jolt=JoltConfig(
            exe_path=r.text(jolt, "exePath", defaults.jolt.exe_path, "jolt.exePath", required=True),
            build_config=r.choice(jolt, "buildConfig", defaults.jolt.build_config, "jolt.buildConfig", ("Debug", "Release", "Distribution")),
            mode=r.choice(jolt, "mode", defaults.jolt.mode, "jolt.mode", ("rails", "stream")),
            rails_path=r.text(jolt, "railsPath", defaults.jolt.rails_path, "jolt.railsPath"),
            stream_port=r.integer(jolt, "streamPort", defaults.jolt.stream_port, "jolt.streamPort", minimum=1, maximum=65535),
            stream_time_scale=r.number(jolt, "streamTimeScale", defaults.jolt.stream_time_scale, "jolt.streamTimeScale", positive=True),
            control_port=r.integer(jolt, "controlPort", defaults.jolt.control_port, "jolt.controlPort", minimum=0, maximum=65535),
            duration=r.number(jolt, "duration", defaults.jolt.duration, "jolt.duration", minimum=0),
            physics_dt=r.number(jolt, "physicsDt", defaults.jolt.physics_dt, "jolt.physicsDt", positive=True),
            time_scale=r.number(jolt, "timeScale", defaults.jolt.time_scale, "jolt.timeScale", positive=True),
            position_scale=r.number(jolt, "positionScale", defaults.jolt.position_scale, "jolt.positionScale"),
            radius_scale=r.number(jolt, "radiusScale", defaults.jolt.radius_scale, "jolt.radiusScale"),
            origin_body=r.text(jolt, "originBody", defaults.jolt.origin_body, "jolt.originBody"),
            threads=r.optional_integer(jolt, "threads", defaults.jolt.threads, "jolt.threads", minimum=1),
            collision_steps=r.integer(jolt, "collisionSteps", defaults.jolt.collision_steps, "jolt.collisionSteps", minimum=1),
            realtime=r.boolean(jolt, "realtime", defaults.jolt.realtime, "jolt.realtime"),
        ),
        ephemeris=EphemerisConfig(
            bsp_paths=r.texts(ephemeris, "bspPaths", defaults.ephemeris.bsp_paths, "ephemeris.bspPaths"),
            download_kernels=r.texts(ephemeris, "downloadKernels", defaults.ephemeris.download_kernels, "ephemeris.downloadKernels"),
            tls_path=r.text(ephemeris, "tlsPath", defaults.ephemeris.tls_path, "ephemeris.tlsPath", required=True),
            body_config_path=r.text(ephemeris, "bodyConfigPath", defaults.ephemeris.body_config_path, "ephemeris.bodyConfigPath", required=True),
            epoch=r.text(ephemeris, "epoch", defaults.ephemeris.epoch, "ephemeris.epoch", required=True),
            frame=r.text(ephemeris, "frame", defaults.ephemeris.frame, "ephemeris.frame", required=True),
            bodies=r.texts(ephemeris, "bodies", defaults.ephemeris.bodies, "ephemeris.bodies"),
            snapshot_json_path=r.text(ephemeris, "snapshotJsonPath", defaults.ephemeris.snapshot_json_path, "ephemeris.snapshotJsonPath"),
            rebound_output_path=r.text(ephemeris, "reboundOutputPath", defaults.ephemeris.rebound_output_path, "ephemeris.reboundOutputPath"),
            write_rebound=r.boolean(ephemeris, "writeRebound", defaults.ephemeris.write_rebound, "ephemeris.writeRebound"),
            rails_output_path=r.text(ephemeris, "railsOutputPath", defaults.ephemeris.rails_output_path, "ephemeris.railsOutputPath"),
            write_rails=r.boolean(ephemeris, "writeRails", defaults.ephemeris.write_rails, "ephemeris.writeRails"),
            duration_days=r.number(ephemeris, "durationDays", defaults.ephemeris.duration_days, "ephemeris.durationDays", minimum=0),
            sample_dt_hours=r.number(ephemeris, "sampleDtHours", defaults.ephemeris.sample_dt_hours, "ephemeris.sampleDtHours", positive=True),
            rails_units=r.choice(ephemeris, "railsUnits", defaults.ephemeris.rails_units, "ephemeris.railsUnits", ("cm", "m", "km")),
            move_to_com=r.boolean(ephemeris, "moveToCom", defaults.ephemeris.move_to_com, "ephemeris.moveToCom"),
        ),
        gmat=GmatConfig(
            root_path=r.text(gmat, "rootPath", defaults.gmat.root_path, "gmat.rootPath", required=True),
            exe_path=r.text(gmat, "exePath", defaults.gmat.exe_path, "gmat.exePath", required=True),
            console_path=r.text(gmat, "consolePath", defaults.gmat.console_path, "gmat.consolePath", required=True),
            script_path=r.text(gmat, "scriptPath", defaults.gmat.script_path, "gmat.scriptPath"),
            version=r.text(gmat, "version", defaults.gmat.version, "gmat.version", required=True),
            batch_scripts=r.texts(gmat, "batchScripts", defaults.gmat.batch_scripts, "gmat.batchScripts"),
            batch_list_paths=r.texts(gmat, "batchListPaths", defaults.gmat.batch_list_paths, "gmat.batchListPaths"),
            batch_workers=r.integer(gmat, "batchWorkers", defaults.gmat.batch_workers, "gmat.batchWorkers", minimum=1),
            batch_output_path=r.text(gmat, "batchOutputPath", defaults.gmat.batch_output_path, "gmat.batchOutputPath", required=True),
            batch_timeout=r.number(gmat, "batchTimeout", defaults.gmat.batch_timeout, "gmat.batchTimeout", minimum=0),
        ),
    )

    if cfg.dashboard.source == "listen" and not cfg.dashboard.listen_host:
        r.issue("dashboard.listenHost", "required", "dashboard.listenHost is required in listen mode")
    if cfg.dashboard.source == "connect" and not _valid_endpoint(cfg.dashboard.connect_endpoint):
        r.issue("dashboard.connectEndpoint", "endpoint", "dashboard.connectEndpoint must be host:port")
    if cfg.dashboard.source == "replay" and not cfg.dashboard.replay_path:
        r.issue("dashboard.replayPath", "required", "dashboard.replayPath is required in replay mode")
    for index, target in enumerate(cfg.dashboard.control_targets):
        if not _valid_endpoint(target):
            r.issue(f"dashboard.controlTargets[{index}]", "endpoint", "control target must be host:port")
    if cfg.streamer.source == "rebound" and not cfg.streamer.input_path:
        r.issue("streamer.inputPath", "required", "streamer.inputPath is required for REBOUND")
    if cfg.streamer.source == "rails" and not cfg.streamer.rails_path:
        r.issue("streamer.railsPath", "required", "streamer.railsPath is required for rails")
    if cfg.streamer.mode == "file" and not cfg.streamer.output_path:
        r.issue("streamer.outputPath", "required", "streamer.outputPath is required in file mode")
    if cfg.streamer.mode in ("tcp", "udp") and not cfg.streamer.host:
        r.issue("streamer.host", "required", "streamer.host is required in network mode")
    if cfg.jolt.mode == "rails" and not cfg.jolt.rails_path:
        r.issue("jolt.railsPath", "required", "jolt.railsPath is required in rails mode")
    if cfg.ephemeris.write_rebound and not cfg.ephemeris.rebound_output_path:
        r.issue("ephemeris.reboundOutputPath", "required", "REBOUND output path is required")
    if cfg.ephemeris.write_rails and not cfg.ephemeris.rails_output_path:
        r.issue("ephemeris.railsOutputPath", "required", "rails output path is required")
    return cfg, tuple(r.issues)


def _valid_endpoint(value: str) -> bool:
    host, separator, raw_port = value.rpartition(":")
    if not separator or not host:
        return False
    try:
        port = int(raw_port)
    except ValueError:
        return False
    return 0 < port < 65536


def portable_path(value: str, root: Path) -> str:
    """Store checkout-owned paths relative to root; retain external absolute paths."""
    if not value:
        return ""
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = (root / candidate).resolve(strict=False)
    try:
        return candidate.resolve(strict=False).relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(candidate.resolve(strict=False))


def portable_config(config: OperatorConfig, root: Path) -> OperatorConfig:
    """Normalize all path-bearing fields for durable config persistence."""
    s, j, e, g, d = config.streamer, config.jolt, config.ephemeris, config.gmat, config.dashboard
    return dataclasses.replace(
        config,
        dashboard=dataclasses.replace(d, replay_path=portable_path(d.replay_path, root)),
        streamer=dataclasses.replace(
            s,
            input_path=portable_path(s.input_path, root),
            rails_path=portable_path(s.rails_path, root),
            output_path=portable_path(s.output_path, root),
        ),
        jolt=dataclasses.replace(
            j, exe_path=portable_path(j.exe_path, root), rails_path=portable_path(j.rails_path, root)
        ),
        ephemeris=dataclasses.replace(
            e,
            bsp_paths=tuple(portable_path(path, root) for path in e.bsp_paths),
            tls_path=portable_path(e.tls_path, root),
            body_config_path=portable_path(e.body_config_path, root),
            snapshot_json_path=portable_path(e.snapshot_json_path, root),
            rebound_output_path=portable_path(e.rebound_output_path, root),
            rails_output_path=portable_path(e.rails_output_path, root),
        ),
        gmat=dataclasses.replace(
            g,
            root_path=portable_path(g.root_path, root),
            exe_path=portable_path(g.exe_path, root),
            console_path=portable_path(g.console_path, root),
            script_path=portable_path(g.script_path, root),
            batch_scripts=tuple(portable_path(path, root) for path in g.batch_scripts),
            batch_list_paths=tuple(portable_path(path, root) for path in g.batch_list_paths),
            batch_output_path=portable_path(g.batch_output_path, root),
        ),
    )


def _json_number(value: float) -> str:
    return repr(float(value))
