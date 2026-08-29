"""Helpers for CDE2 absolute time metadata.

Runtime packets keep using relative seconds.  This module only normalizes the
optional absolute epoch used for display and GMAT UTCGregorian inputs.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import re
from typing import Any


MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_UTCGREGORIAN_RE = re.compile(
    r"^\s*(?P<day>\d{1,2})\s+"
    r"(?P<month>[A-Za-z]{3,9})\s+"
    r"(?P<year>\d{4})\s+"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2}):(?P<second>\d{2})"
    r"(?:\.(?P<fraction>\d{1,6}))?\s*(?:UTC)?\s*$",
    re.IGNORECASE,
)


def _fraction_to_microseconds(value: str | None) -> int:
    if not value:
        return 0
    return int((value + "000000")[:6])


def _parse_utcgregorian(value: str) -> datetime | None:
    match = _UTCGREGORIAN_RE.match(value)
    if not match:
        return None
    month_key = match.group("month").lower()
    month = MONTHS.get(month_key[:3] if month_key != "sept" else month_key)
    if month is None:
        raise ValueError(f"unknown UTCGregorian month: {match.group('month')!r}")
    try:
        return datetime(
            int(match.group("year")),
            month,
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            int(match.group("second")),
            _fraction_to_microseconds(match.group("fraction")),
            tzinfo=timezone.utc,
        )
    except ValueError as exc:
        raise ValueError(f"invalid UTCGregorian epoch {value!r}: {exc}") from exc


def _parse_iso_utc(value: str) -> datetime | None:
    raw = value.strip()
    if raw.upper().startswith("JD"):
        return None
    if raw.upper().endswith(" UTC"):
        raw = raw[:-4].strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    if "T" not in raw and " " in raw:
        raw = raw.replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_epoch(value: str) -> datetime:
    """Parse UTCGregorian or common UTC/ISO text into an aware UTC datetime."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("epoch is blank")
    parsed = _parse_utcgregorian(text)
    if parsed is not None:
        return parsed
    parsed = _parse_iso_utc(text)
    if parsed is not None:
        return parsed
    raise ValueError(f"unsupported epoch format: {value!r}")


def format_utcgregorian(value: datetime) -> str:
    """Format a UTC datetime as GMAT UTCGregorian with millisecond precision."""
    utc = value.astimezone(timezone.utc)
    milliseconds = utc.microsecond // 1000
    return (
        f"{utc.day:02d} {MONTH_LABELS[utc.month - 1]} {utc.year:04d} "
        f"{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}.{milliseconds:03d}"
    )


def normalize_utcgregorian(value: str) -> str:
    return format_utcgregorian(parse_epoch(value))


def time_basis_from_epoch(
    epoch: str,
    *,
    source: str | None = None,
    et_seconds_tdb: float | None = None,
    strict: bool = True,
) -> dict[str, Any] | None:
    """Build a canonical CDE2 time_basis object from a text epoch."""
    try:
        epoch_utcgregorian = normalize_utcgregorian(epoch)
    except ValueError:
        if strict:
            raise
        return None
    out: dict[str, Any] = {
        "type": "seconds_since_epoch",
        "unit": "s",
        "epoch_utcgregorian": epoch_utcgregorian,
    }
    if et_seconds_tdb is not None:
        et_value = float(et_seconds_tdb)
        if math.isfinite(et_value):
            out["epoch_et_seconds_tdb"] = et_value
    if source:
        out["source"] = source
    return out


def time_basis_from_metadata(
    packet: dict[str, Any] | None,
    *,
    override_epoch: str | None = None,
    source: str | None = None,
    strict_override: bool = True,
) -> dict[str, Any] | None:
    """Extract canonical time_basis from a metadata packet or explicit override."""
    data = packet if isinstance(packet, dict) else {}
    existing = data.get("time_basis")
    existing = existing if isinstance(existing, dict) else {}
    et_seconds = existing.get("epoch_et_seconds_tdb", data.get("et_start_seconds_tdb", data.get("et_seconds_tdb")))
    existing_source = str(existing.get("source") or source or data.get("source") or "").strip() or None

    if override_epoch and str(override_epoch).strip():
        return time_basis_from_epoch(
            str(override_epoch),
            source=existing_source,
            et_seconds_tdb=_optional_float(et_seconds),
            strict=strict_override,
        )

    epoch = existing.get("epoch_utcgregorian") or data.get("epoch_utcgregorian") or data.get("epoch")
    if not epoch:
        return None
    return time_basis_from_epoch(
        str(epoch),
        source=existing_source,
        et_seconds_tdb=_optional_float(et_seconds),
        strict=False,
    )


def utcgregorian_at(time_basis: dict[str, Any] | None, relative_seconds: float) -> str | None:
    """Return epoch + relative_seconds as UTCGregorian, or None if unavailable."""
    if not isinstance(time_basis, dict):
        return None
    epoch = time_basis.get("epoch_utcgregorian")
    if not epoch:
        return None
    try:
        dt = parse_epoch(str(epoch)) + timedelta(seconds=float(relative_seconds or 0.0))
    except (TypeError, ValueError, OverflowError):
        return None
    return format_utcgregorian(dt)


def _optional_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None
