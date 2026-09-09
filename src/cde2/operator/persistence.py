"""Versioned, atomic persistence for the last valid operator configuration."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cde2.operator.models import (
    EPHEMERIS_KERNEL_FILENAMES,
    SCHEMA_VERSION,
    OperatorConfig,
    default_config,
    ephemeris_kernel_path,
    parse_config,
    portable_config,
)


@dataclass(frozen=True, slots=True)
class StoredConfig:
    config: OperatorConfig
    revision: int
    updated_at: str
    diagnostic: str | None = None


class ConfigStore:
    def __init__(self, root: Path, path: Path | None = None) -> None:
        self.root = root.resolve()
        self.path = (path or self.root / "temp/operator/config-v4.wsl.json").resolve()
        if path is None:
            candidates = (
                self.root / "temp/operator/config-v3.wsl.json",
                self.root / "temp/operator/config-v2.wsl.json",
                self.root / "temp/operator/config-v1.json",
            )
        elif self.path.name == "config-v4.wsl.json":
            candidates = tuple(self.path.with_name(name) for name in ("config-v3.wsl.json", "config-v2.wsl.json", "config-v1.json"))
        else:
            candidates = ()
        self.legacy_paths = tuple(dict.fromkeys(candidates))
        self._lock = threading.RLock()

    def load(self) -> StoredConfig:
        with self._lock:
            if not self.path.exists():
                migrated = self._migrate_legacy()
                if migrated is not None:
                    stored = self.save(migrated.config, migrated.revision)
                    return StoredConfig(
                        stored.config,
                        stored.revision,
                        stored.updated_at,
                        migrated.diagnostic,
                    )
                return StoredConfig(default_config(self.root), 0, _utc_now())
            try:
                payload: Any = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("top-level config file must be an object")
                if payload.get("schemaVersion") != SCHEMA_VERSION:
                    raise IncompatibleConfig(
                        f"unsupported schemaVersion {payload.get('schemaVersion')!r}; expected {SCHEMA_VERSION}"
                    )
                revision = payload.get("revision")
                if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                    raise ValueError("revision must be a non-negative integer")
                config, issues = parse_config(payload.get("config"), self.root)
                if issues:
                    joined = "; ".join(f"{issue.path}: {issue.message}" for issue in issues[:5])
                    raise ValueError(f"stored config failed validation: {joined}")
                config = portable_config(config, self.root)
                updated_at = payload.get("updatedAt")
                if not isinstance(updated_at, str):
                    updated_at = _utc_now()
                layout_diagnostics: list[str] = []
                for migrate_layout in (
                    _migrate_ephemeris_kernel_layout,
                    _migrate_generated_output_layout,
                ):
                    config, diagnostic = migrate_layout(config, self.root)
                    if diagnostic is not None:
                        layout_diagnostics.append(diagnostic)
                layout_diagnostic = "; ".join(layout_diagnostics) or None
                if layout_diagnostic is not None:
                    try:
                        stored = self.save(config, revision)
                    except OSError as exc:
                        return StoredConfig(
                            config,
                            revision,
                            updated_at,
                            f"{layout_diagnostic}; could not persist migration: {exc}",
                        )
                    return StoredConfig(
                        stored.config,
                        stored.revision,
                        stored.updated_at,
                        layout_diagnostic,
                    )
                return StoredConfig(config, revision, updated_at)
            except IncompatibleConfig as exc:
                backup = self._quarantine("incompatible")
                return StoredConfig(default_config(self.root), 0, _utc_now(), f"{exc}; moved to {backup}")
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                backup = self._quarantine("corrupt")
                return StoredConfig(default_config(self.root), 0, _utc_now(), f"{exc}; moved to {backup}")

    def _migrate_legacy(self) -> StoredConfig | None:
        """Read the first usable v1/v2/v3 config without modifying legacy state."""
        path = next((candidate for candidate in self.legacy_paths if candidate.is_file()), None)
        if path is None:
            return None
        try:
            payload: Any = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("schemaVersion") not in (1, 2, 3):
                return None
            legacy = payload.get("config")
            if not isinstance(legacy, dict):
                raise ValueError("legacy config must contain an object config")

            defaults = default_config(self.root)
            migrated: dict[str, Any] = defaults.to_dict()

            # Never transplant path-bearing Windows values into the WSL
            # profile.  Preserve only portable scalar policy/settings; all
            # checkout paths are regenerated from WSL defaults.
            _merge_known(
                migrated["runtime"],
                legacy.get("runtime"),
                {"timeScale", "outputFps", "paused"},
            )
            _merge_known(
                migrated["dashboard"],
                legacy.get("dashboard"),
                {
                    "source", "listenHost", "listenPort", "connectEndpoint",
                    "webPort", "replaySpeed", "gravityConstant", "controlTargets",
                },
            )
            _merge_known(
                migrated["streamer"],
                legacy.get("streamer"),
                {
                    "source", "snapshot", "integrator", "dt", "epochUtcGregorian",
                    "tEnd", "dtOut", "dynamicBackend", "positionScale", "radiusScale",
                    "defaultRadius", "objectLayer", "includeStatic", "realtime",
                    "timeScale", "mode", "host", "port", "controlHost", "controlPort",
                },
            )
            legacy_streamer = legacy.get("streamer")
            if isinstance(legacy_streamer, dict):
                _merge_known(
                    migrated["streamer"]["future"],
                    legacy_streamer.get("future"),
                    {
                        "horizon", "samples", "every", "maxPoints", "workers",
                    },
                )
            _merge_known(
                migrated["ephemeris"],
                legacy.get("ephemeris"),
                {
                    "downloadKernels", "epoch", "frame", "bodies", "writeRebound",
                    "writeRails", "durationDays", "sampleDtHours", "railsUnits",
                    "moveToCom",
                },
            )

            legacy_jolt = legacy.get("jolt")
            if isinstance(legacy_jolt, dict):
                _merge_known(
                    migrated["jolt"],
                    legacy_jolt,
                    {
                        "buildConfig", "mode", "streamPort", "streamTimeScale",
                        "controlPort", "duration", "physicsDt", "timeScale",
                        "positionScale", "radiusScale", "originBody", "threads",
                        "collisionSteps", "realtime",
                    },
                )

            if payload["schemaVersion"] == 3:
                # v3 is already WSL-native. Preserve user-selected paths/settings.
                for section, template in migrated.items():
                    if isinstance(template, dict) and isinstance(legacy.get(section), dict):
                        _merge_known(template, legacy[section], set(template) - {"future"})
                old_future = legacy.get("streamer", {}).get("future", {})
                _merge_known(migrated["streamer"]["future"], old_future,
                             {"horizon", "samples", "every", "maxPoints", "workers"})
            old_future = legacy.get("streamer", {}).get("future", {})
            if isinstance(old_future, dict) and old_future.get("gmatUnits") in {"cm", "m", "km"}:
                migrated["streamer"]["inputUnits"] = old_future["gmatUnits"]
            migrated["streamer"]["future"]["backend"] = "native"
            config, issues = parse_config(migrated, self.root)
            if issues:
                joined = "; ".join(f"{issue.path}: {issue.message}" for issue in issues[:5])
                raise ValueError(f"legacy v1 migration failed validation: {joined}")
            revision = payload.get("revision", 0)
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                revision = 0
            config = portable_config(config, self.root)
            for migrate_layout in (_migrate_ephemeris_kernel_layout, _migrate_generated_output_layout):
                config, _ = migrate_layout(config, self.root)
            return StoredConfig(
                config,
                revision,
                _utc_now(),
                f"migrated read-only schema v{payload.get('schemaVersion')} config from {path} "
                f"to schema v{SCHEMA_VERSION}",
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return StoredConfig(
                default_config(self.root),
                0,
                _utc_now(),
                f"legacy config was preserved but could not be migrated: {exc}",
            )

    def save(self, config: OperatorConfig, revision: int) -> StoredConfig:
        with self._lock:
            config = portable_config(config, self.root)
            updated_at = _utc_now()
            payload = {
                "schemaVersion": SCHEMA_VERSION,
                "revision": revision,
                "updatedAt": updated_at,
                "config": config.to_dict(),
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            try:
                with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            return StoredConfig(config, revision, updated_at)

    def _quarantine(self, label: str) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = self.path.with_name(f"{self.path.stem}.{label}-{stamp}{self.path.suffix}")
        try:
            os.replace(self.path, backup)
        except OSError:
            # Loading must still recover to defaults even if antivirus/file locks
            # prevent the diagnostic move.
            return self.path
        return backup


class IncompatibleConfig(ValueError):
    pass


def _migrate_ephemeris_kernel_layout(
    config: OperatorConfig,
    root: Path,
) -> tuple[OperatorConfig, str | None]:
    """Move known v3 raw-kernel defaults from DataRoot to EphemerisRoot.

    Two intermediate v3 layouts used ``data/spice`` and ``data/ephemeris``
    for manifest-owned raw inputs.  Schema v3 persisted those values after the
    raw-kernel authority moved to ``third_party/ephemeris/kernels``.  Rewrite
    only exact known defaults so unrelated user-selected paths remain intact.
    """

    ephemeris = config.ephemeris
    legacy_to_current = {
        f"{prefix}/{filename}": ephemeris_kernel_path(key)
        for prefix in ("data/spice", "data/ephemeris")
        for key, filename in EPHEMERIS_KERNEL_FILENAMES.items()
    }
    migrated_bsp_paths = tuple(
        legacy_to_current.get(path, path) for path in ephemeris.bsp_paths
    )
    migrated_tls_path = legacy_to_current.get(ephemeris.tls_path, ephemeris.tls_path)
    legacy_body_paths = {
        "data/spice/body_constants.json",
        "data/ephemeris/body_constants.json",
    }
    migrated_body_path = (
        default_config(root).ephemeris.body_config_path
        if ephemeris.body_config_path in legacy_body_paths
        else ephemeris.body_config_path
    )
    if (
        migrated_bsp_paths == ephemeris.bsp_paths
        and migrated_tls_path == ephemeris.tls_path
        and migrated_body_path == ephemeris.body_config_path
    ):
        return config, None

    migrated = replace(
        config,
        ephemeris=replace(
            ephemeris,
            bsp_paths=migrated_bsp_paths,
            tls_path=migrated_tls_path,
            body_config_path=migrated_body_path,
        ),
    )
    migrated_fields: list[str] = []
    if migrated_bsp_paths != ephemeris.bsp_paths:
        migrated_fields.append("BSP inputs")
    if migrated_tls_path != ephemeris.tls_path:
        migrated_fields.append("TLS input")
    if migrated_body_path != ephemeris.body_config_path:
        migrated_fields.append("body constants")
    return (
        portable_config(migrated, root),
        f"migrated {'/'.join(migrated_fields)} from legacy DataRoot paths to "
        "the manifest-owned EphemerisRoot layout",
    )


def _migrate_generated_output_layout(
    config: OperatorConfig,
    root: Path,
) -> tuple[OperatorConfig, str | None]:
    """Move one known v3 generated-output bundle out of durable user data.

    Canonical Rail inputs live under ``data/rails``.  An intermediate v3
    default also placed every generated output there or under ``data/outputs``.
    Match the complete old bundle so custom durable output paths are preserved,
    while also recognizing the exact REBOUND input left by an earlier partial
    migration of that same bundle.
    """

    streamer = config.streamer
    ephemeris = config.ephemeris
    defaults = default_config(root)
    legacy_output_bundle = (
        streamer.output_path == "data/outputs/rebound_jolt.jsonl"
        and ephemeris.snapshot_json_path == "data/outputs/solar_system_de440.json"
        and ephemeris.rebound_output_path == "data/outputs/solar_system_de440.bin"
        and ephemeris.rails_output_path == "data/rails/solar_system_de440.trk"
    )
    current_output_bundle = (
        streamer.output_path == defaults.streamer.output_path
        and ephemeris.snapshot_json_path == defaults.ephemeris.snapshot_json_path
        and ephemeris.rebound_output_path == defaults.ephemeris.rebound_output_path
        and ephemeris.rails_output_path == defaults.ephemeris.rails_output_path
    )
    legacy_rebound_input = (
        streamer.input_path == "data/outputs/solar_system_de440.bin"
        and (legacy_output_bundle or current_output_bundle)
    )
    if not legacy_output_bundle and not legacy_rebound_input:
        return config, None

    migrated = replace(
        config,
        streamer=replace(
            streamer,
            input_path=(
                defaults.ephemeris.rebound_output_path
                if legacy_rebound_input
                else streamer.input_path
            ),
            output_path=(
                defaults.streamer.output_path
                if legacy_output_bundle
                else streamer.output_path
            ),
        ),
        ephemeris=(
            replace(
                ephemeris,
                snapshot_json_path=defaults.ephemeris.snapshot_json_path,
                rebound_output_path=defaults.ephemeris.rebound_output_path,
                rails_output_path=defaults.ephemeris.rails_output_path,
            )
            if legacy_output_bundle
            else ephemeris
        ),
    )
    migrated_items: list[str] = []
    if legacy_output_bundle:
        migrated_items.append("generated outputs")
    if legacy_rebound_input:
        migrated_items.append("matching REBOUND input")
    return (
        portable_config(migrated, root),
        f"migrated {' and '.join(migrated_items)} from durable data to temp/ephemeris; "
        "canonical Rail inputs remain under data/rails",
    )


def _merge_known(target: dict[str, Any], value: Any, keys: set[str]) -> None:
    if not isinstance(value, dict):
        return
    for key in keys:
        if key in value:
            target[key] = value[key]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
