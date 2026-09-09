"""Atomic portable plan storage; loading a file never arms a spacecraft."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .model import ManeuverError, Plan, identifier, parse_plan

MAX_PLAN_BYTES = 1024 * 1024


class PlanStore:
    def __init__(self, data_root: Path) -> None:
        self.root = data_root / "maneuvers"

    def _path(self, plan_id: str) -> Path:
        identifier(plan_id, "plan_id")
        if any(c in plan_id for c in ":/\\") or plan_id in {".", ".."}:
            raise ManeuverError("invalid_plan_id", "Stored plan IDs must be portable file names")
        path = self.root / f"{plan_id}.json"
        if self.root.is_symlink() or path.is_symlink():
            raise ManeuverError("unsafe_path", "Plan storage must not use symbolic links")
        return path

    def save(self, plan: Plan) -> dict:
        path = self._path(plan.id)
        payload = (json.dumps(plan.to_dict(), ensure_ascii=False, allow_nan=False, indent=2)+"\n").encode("utf-8")
        if len(payload) > MAX_PLAN_BYTES:
            raise ManeuverError("plan_too_large", "Plan exceeds 1 MiB")
        self.root.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".plan-", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
        return {"id": plan.id, "name": plan.name, "revision": plan.revision}

    def load(self, plan_id: str) -> Plan:
        path = self._path(plan_id)
        if path.stat().st_size > MAX_PLAN_BYTES:
            raise ManeuverError("plan_too_large", "Plan exceeds 1 MiB")
        return parse_plan(json.loads(path.read_text(encoding="utf-8")))

    def list(self) -> list[dict]:
        result = []
        if not self.root.exists():
            return result
        for path in sorted(self.root.glob("*.json")):
            try:
                plan = self.load(path.stem)
                result.append({"id": plan.id, "name": plan.name, "revision": plan.revision})
            except (OSError, ValueError):
                continue
        return result
