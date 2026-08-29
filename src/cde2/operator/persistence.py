"""Versioned, atomic persistence for the last valid operator configuration."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cde2.operator.models import (
    SCHEMA_VERSION,
    OperatorConfig,
    default_config,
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
        self.path = (path or self.root / "temp/operator/config-v3.wsl.json").resolve()
        if path is None:
            candidates = (
                self.root / "temp/operator/config-v2.wsl.json",
                self.root / "temp/operator/config-v1.json",
            )
        elif self.path.name == "config-v3.wsl.json":
            candidates = (self.path.with_name("config-v2.wsl.json"),)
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
                updated_at = payload.get("updatedAt")
                if not isinstance(updated_at, str):
                    updated_at = _utc_now()
                return StoredConfig(portable_config(config, self.root), revision, updated_at)
            except IncompatibleConfig as exc:
                backup = self._quarantine("incompatible")
                return StoredConfig(default_config(self.root), 0, _utc_now(), f"{exc}; moved to {backup}")
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                backup = self._quarantine("corrupt")
                return StoredConfig(default_config(self.root), 0, _utc_now(), f"{exc}; moved to {backup}")

    def _migrate_legacy(self) -> StoredConfig | None:
        """Read the first usable v1/v2 config without modifying legacy state."""
        path = next((candidate for candidate in self.legacy_paths if candidate.is_file()), None)
        if path is None:
            return None
        try:
            payload: Any = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("schemaVersion") not in (1, 2):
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
                        "backend", "gmatCentralBody", "gmatCentralIndex", "gmatUnits",
                        "gmatGroups",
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

            legacy_gmat = legacy.get("gmat")
            expected_version = defaults.gmat.expected_version
            if isinstance(legacy_gmat, dict):
                candidate = legacy_gmat.get("expectedVersion", legacy_gmat.get("version"))
                if isinstance(candidate, str) and candidate.strip():
                    expected_version = candidate.strip()
            migrated["gmat"] = {
                **defaults.to_dict()["gmat"],
                "expectedVersion": expected_version,
            }

            config, issues = parse_config(migrated, self.root)
            if issues:
                joined = "; ".join(f"{issue.path}: {issue.message}" for issue in issues[:5])
                raise ValueError(f"legacy v1 migration failed validation: {joined}")
            revision = payload.get("revision", 0)
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                revision = 0
            return StoredConfig(
                portable_config(config, self.root),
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


def _merge_known(target: dict[str, Any], value: Any, keys: set[str]) -> None:
    if not isinstance(value, dict):
        return
    for key in keys:
        if key in value:
            target[key] = value[key]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
