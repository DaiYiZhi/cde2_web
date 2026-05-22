"""Body grouping logic for CDE2 Dashboard."""

from __future__ import annotations

from typing import Any


GROUP_ORDER = ["star", "planet", "dwarf_planet", "moon", "asteroid", "kbo", "ship", "probe", "debris", "unknown"]

GROUP_LABELS = {
    "star": "恒星 Star",
    "planet": "行星 Planet",
    "dwarf_planet": "矮行星 Dwarf Planet",
    "moon": "卫星 Moon",
    "asteroid": "小行星 Asteroid",
    "kbo": "柯伊伯带 KBO",
    "ship": "飞船 Ship",
    "probe": "探测器 Probe",
    "debris": "碎片 Debris",
    "unknown": "未知 Unknown",
}

_MASS_THRESHOLDS = [
    ("star",   1e28),
    ("planet", 1e22),
    ("moon",   1e18),
]


def classify_body(mass: float, name: str = "", tags: dict[str, Any] | None = None) -> str:
    """Classify a body into a group based on mass, name, and optional tags."""
    tags = tags or {}

    # Explicit tag takes priority
    if "group" in tags:
        return tags["group"]

    # Zero-mass bodies: ship or probe
    if mass <= 0:
        return "ship" if tags.get("type") == "ship" else "probe"

    # Positive mass: classify by threshold
    for group, threshold in _MASS_THRESHOLDS:
        if mass >= threshold:
            return group

    return "debris"


def group_bodies(bodies: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Sort bodies into groups. Adds 'group' key to each body dict."""
    result: dict[str, list[dict[str, Any]]] = {}
    for body in bodies:
        group = classify_body(
            body.get("m", 0.0),
            body.get("id", ""),
            body.get("tags"),
        )
        body["group"] = group
        result.setdefault(group, []).append(body)
    return result
