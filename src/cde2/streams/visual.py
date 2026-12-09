"""Visual metadata shared by the REBOUND and Rail streamers."""
from __future__ import annotations

import re
from typing import Any


VISUAL_GEOMETRIES = {"sphere", "box", "cone", "cylinder", "capsule", "disk"}
VISUAL_ORIENTATION_MODES = {"velocity", "velocity_reverse", "orbit_normal", "orbit_normal_reverse", "euler"}
VISUAL_FORWARD_AXES = {"+x", "-x", "+y", "-y", "+z", "-z"}
VISUAL_DIMENSION_KEYS = ("radius", "width", "height", "depth", "thickness")


def stream_visual(args, index, raw, radius):
    cache = getattr(args, "_stream_visuals", None)
    if cache is None:
        cache = args._stream_visuals = {}
    saved = cache.get(index)
    if saved is None or saved[0] is not raw or saved[1] != radius:
        saved = cache[index] = (raw, radius, normalize_visual(raw, radius))
    return saved[2]


def _positive_float(value: Any, fallback: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0.0 else fallback


def normalize_visual(value: Any, radius: float) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    geometry = str(source.get("geometry") or source.get("type") or "sphere").strip().lower()
    if geometry not in VISUAL_GEOMETRIES:
        geometry = "sphere"

    default_radius = max(float(radius or 0.0), 1.0e-9)
    dims_source = source.get("dimensions") if isinstance(source.get("dimensions"), dict) else source
    dimensions: dict[str, float] = {}
    for key in VISUAL_DIMENSION_KEYS:
        if key in dims_source:
            dimensions[key] = _positive_float(dims_source.get(key), default_radius)

    if geometry == "sphere":
        dimensions = {"radius": dimensions.get("radius", default_radius)}
    elif geometry == "box":
        edge = default_radius * 2.0
        dimensions = {
            "width": dimensions.get("width", edge),
            "height": dimensions.get("height", edge),
            "depth": dimensions.get("depth", edge),
        }
    elif geometry in {"cone", "cylinder", "capsule"}:
        dimensions = {
            "radius": dimensions.get("radius", default_radius),
            "height": dimensions.get("height", default_radius * 4.0),
        }
    elif geometry == "disk":
        dimensions = {
            "radius": dimensions.get("radius", default_radius),
            "thickness": dimensions.get("thickness", default_radius * 0.2),
        }

    orientation_source = source.get("orientation") if isinstance(source.get("orientation"), dict) else {}
    mode = str(orientation_source.get("mode") or source.get("orientation_mode") or "velocity").strip().lower()
    if mode not in VISUAL_ORIENTATION_MODES:
        mode = "velocity"
    axis = str(
        orientation_source.get("forward_axis")
        or orientation_source.get("forwardAxis")
        or source.get("forward_axis")
        or source.get("forwardAxis")
        or ("-z" if geometry == "cone" else "+z")
    ).strip().lower()
    if axis not in VISUAL_FORWARD_AXES:
        axis = "-z" if geometry == "cone" else "+z"
    orientation = {"mode": mode, "forward_axis": axis}
    for key in ("yaw", "pitch", "roll"):
        try:
            orientation[key] = float(orientation_source.get(key, source.get(key, 0.0)))
        except (TypeError, ValueError):
            orientation[key] = 0.0

    visual = {"geometry": geometry, "dimensions": dimensions, "orientation": orientation}
    icon_size = source.get("icon_size_px")
    if isinstance(icon_size, (int, float)) and not isinstance(icon_size, bool) and 4 <= icon_size <= 96:
        visual["icon_size_px"] = icon_size
    for key in ("geometry_color", "orbit_color"):
        color = source.get(key)
        if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            visual[key] = color.lower()
    return visual


def visual_result(command, idx=None, body_id=None, visual=None):
    packet = {"type": "body_visuals", "ok": visual is not None, "bodies": []}
    if "request_id" in command:
        packet["request_id"] = command["request_id"]
    if visual is None:
        packet["error"] = "Body not found"
    else:
        packet["bodies"].append({"idx": idx, "body_id": body_id, "visual": visual})
    return packet
