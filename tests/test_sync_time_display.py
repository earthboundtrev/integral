"""sync_time_display formatting (#428)."""

from __future__ import annotations

from unittest.mock import patch

import sync_time_display


def test_format_sync_instant_local_overflow_returns_raw():
    iso = "2026-06-10T12:00:00Z"
    with patch.object(sync_time_display, "_local_wall_time", side_effect=OverflowError):
        assert sync_time_display.format_sync_instant_local(iso) == iso