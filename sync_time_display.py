"""Format sync timestamps for UI (local timezone). No Tk imports."""

from __future__ import annotations

from datetime import datetime, timezone


def _local_wall_time(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.astimezone()


def format_sync_instant_local(iso_text: str | None) -> str | None:
    """User-facing local date/time from canonical ISO UTC (Z or offset)."""
    original = str(iso_text or "").strip()
    if not original:
        return None
    try:
        raw = original
        if raw.endswith("Z"):
            raw = f"{raw[:-1]}+00:00"
        dt = datetime.fromisoformat(raw)
        local = _local_wall_time(dt)
        try:
            return local.strftime("%b %-d, %Y %-I:%M %p")
        except ValueError:
            return local.strftime("%b %d, %Y %I:%M %p")
    except (ValueError, OverflowError, OSError):
        return original