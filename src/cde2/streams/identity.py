"""Shared stream body lookup and creation rules."""


def normalize_id(value):
    return str(value or "").strip().lower().replace(" ", "_")


def sanitize_body_id(value, fallback):
    raw = str(value or "").strip() or fallback
    cleaned = ("_" if char.isspace() else char for char in raw
               if char.isalnum() or char in "_.-" or char.isspace())
    return "".join(cleaned).strip("._-") or fallback
