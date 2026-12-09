"""Reusable encounter ship types and their one-time presentation metadata."""

from dataclasses import dataclass
import json
import math
from pathlib import Path, PurePosixPath
import re

from cde2.maneuvers.model import G0
from cde2.runtime.paths import runtime_paths


@dataclass(frozen=True)
class ShipType:
    model: str
    map_color: str
    impulse_m_s: float
    isp_s: float

    def remaining_delta_v(self, dry_mass_kg: float, fuel_mass_kg: float) -> float:
        return self.isp_s * G0 * math.log1p(fuel_mass_kg / dry_mass_kg)


class ShipCatalog:
    def __init__(self, path: Path | None = None):
        self.path = path or runtime_paths().app_root / "resources/ships/catalog.json"
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != "cde2.ship-types.v1":
            raise ValueError(f"{self.path}: expected cde2.ship-types.v1")
        entries = data.get("types")
        self.default = data.get("default_type")
        if not isinstance(entries, dict) or not isinstance(self.default, str) or self.default not in entries:
            raise ValueError(f"{self.path}: default_type must name a ship type")
        self.types: dict[str, ShipType] = {}
        for key, entry in entries.items():
            if not key or not isinstance(entry, dict):
                raise ValueError(f"{self.path}: invalid ship type {key!r}")
            model = entry.get("model")
            if not isinstance(model, str) or not model.startswith("res://"):
                raise ValueError(f"{key}: model must be a Godot res:// mesh path")
            relative = PurePosixPath(model.removeprefix("res://"))
            if not relative.name or relative.is_absolute() or ".." in relative.parts or "\\" in model:
                raise ValueError(f"{key}: invalid Godot mesh path {model!r}")
            color = entry.get("map_color")
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError(f"{key}: map_color must be #RRGGBB")
            for field in ("impulse_m_s", "isp_s"):
                value = entry.get(field)
                if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                    raise ValueError(f"{key}: {field} must be finite and positive")
            self.types[key] = ShipType(model, color, entry["impulse_m_s"], entry["isp_s"])

    def bind(self, bodies: list[dict]) -> dict[str, str]:
        bindings = {}
        for body in bodies:
            tags = body["tags"]
            if tags.get("dynamic"):
                key = tags.get("ship_type", self.default)
                if not isinstance(key, str) or key not in self.types:
                    raise ValueError(f"{body['body_id']}: unknown ship_type {key!r} in {self.path}")
                bindings[body["body_id"]] = key
        return bindings

    def visuals(self, bindings: dict[str, str]) -> dict:
        used = set(bindings.values()) | {self.default}
        return {
            "default": self.default,
            "types": {key: {"model": spec.model, "map_color": spec.map_color}
                      for key, spec in self.types.items() if key in used},
            "bindings": bindings,
        }
