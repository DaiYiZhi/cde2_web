"""Versioned, atomic persistence for the last valid operator configuration."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import SCHEMA_VERSION, OperatorConfig, default_config, parse_config, portable_config


@dataclass(frozen=True, slots=True)
class StoredConfig:
    config: OperatorConfig
    revision: int
    updated_at: str
    diagnostic: str | None = None


class ConfigStore:
    def __init__(self, root: Path, path: Path | None = None) -> None:
        self.root = root.resolve()
        self.path = (path or self.root / "temp/operator/config-v1.json").resolve()
        self._lock = threading.RLock()

    def load(self) -> StoredConfig:
        with self._lock:
            if not self.path.exists():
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


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
