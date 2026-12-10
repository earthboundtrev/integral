"""Format sync timestamps for UI (local timezone). No Tk imports."""

from __future__ import annotations

from datetime import datetime, timezone


def format_sync_instant_local(iso_text: str | None) -> str | None:
    """User-facing local date/time from canonical ISO UTC (Z or offset)."""
    raw = str(iso_text or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = f"{raw[:-1]}+00:00"
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    local = dt.astimezone()
    try:
        return local.strftime("%b %-d, %Y %-I:%M %p")
    except ValueError:
        return local.strftime("%b %d, %Y %I:%M %p")