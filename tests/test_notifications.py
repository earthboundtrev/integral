from datetime import date, datetime

import subprocess
import sys

import pytest

from notifications import (
    due_reminders,
    mark_logged_once,
    normalize_notification_settings,
    plan_reminder_delivery,
    record_sent_reminders,
    reminder_suppressed_keys,
    reset_reminder_state,
    show_windows_notification,
)


def test_normalize_notification_settings_adds_defaults():
    settings = normalize_notification_settings({"dark_mode": True})
    assert settings["dark_mode"] is True
    assert settings["notifications"]["enabled"] is True
    assert settings["notifications"]["reminder_times"] == ["09:00", "12:00", "15:00", "18:00"]
    assert settings["notifications"]["start_with_windows"] is False
    assert settings["notifications"]["minimize_on_close"] is False


def test_due_reminders_late_open_shows_at_most_one_daytime():
    settings = normalize_notification_settings({})
    now = datetime(2026, 7, 6, 16, 30)
    pending = due_reminders(settings, now=now, logged_today=False)
    keys = [item[0] for item in pending]
    assert keys == ["15:00"]
    suppressed = reminder_suppressed_keys(settings, now=now, logged_today=False)
    assert suppressed == ["09:00", "12:00"]


def test_due_reminders_single_slot_when_only_one_is_due():
    settings = normalize_notification_settings({})
    now = datetime(2026, 7, 6, 9, 5)
    pending = due_reminders(settings, now=now, logged_today=False)
    keys = [item[0] for item in pending]
    assert keys == ["09:00"]
    assert reminder_suppressed_keys(settings, now=now, logged_today=False) == []


def test_due_reminders_each_slot_through_the_day_when_marked_sent():
    """Open all day: one reminder per slot as each time passes and prior slots are sent."""
    settings = normalize_notification_settings({})
    settings = record_sent_reminders(settings, ["09:00", "12:00"], today=date(2026, 7, 6))
    now = datetime(2026, 7, 6, 15, 5)
    pending = due_reminders(settings, now=now, logged_today=False)
    assert [item[0] for item in pending] == ["15:00"]


def test_due_reminders_overnight_quiet_hours():
    settings = normalize_notification_settings({})
    for hour in (22, 30), (23, 30):
        now = datetime(2026, 7, 6, hour[0], hour[1])
        assert due_reminders(settings, now=now, logged_today=False) == []
        assert due_reminders(settings, now=now, logged_today=True) == []


def test_due_reminders_evening_window_when_not_logged():
    settings = normalize_notification_settings({})
    now = datetime(2026, 7, 6, 21, 30)
    pending = due_reminders(settings, now=now, logged_today=False)
    keys = [item[0] for item in pending]
    assert keys == ["end:21:00"]
    suppressed = reminder_suppressed_keys(settings, now=now, logged_today=False)
    assert suppressed == ["09:00", "12:00", "15:00", "18:00"]


def test_due_reminders_after_first_log_only_end_of_day_in_evening_window():
    settings = mark_logged_once(normalize_notification_settings({}), today=date(2026, 7, 6))
    now = datetime(2026, 7, 6, 15, 30)
    pending = due_reminders(settings, now=now, logged_today=True)
    assert pending == []

    evening = datetime(2026, 7, 6, 21, 5)
    pending = due_reminders(settings, now=evening, logged_today=True)
    assert len(pending) == 1
    assert pending[0][0] == "end:21:00"

    after_evening = datetime(2026, 7, 6, 22, 5)
    assert due_reminders(settings, now=after_evening, logged_today=True) == []


def test_due_reminders_after_first_log_nothing_when_already_logged_same_session():
    settings = mark_logged_once(normalize_notification_settings({}), today=date(2026, 7, 6))
    now = datetime(2026, 7, 6, 10, 0)
    assert due_reminders(settings, now=now, logged_today=True) == []


def test_skipped_slots_recorded_prevent_next_tick_burst():
    settings = normalize_notification_settings({})
    now = datetime(2026, 7, 6, 16, 30)
    to_show, suppressed = plan_reminder_delivery(settings, now=now, logged_today=False)
    assert [item[0] for item in to_show] == ["15:00"]
    updated = record_sent_reminders(settings, ["15:00", *suppressed], today=date(2026, 7, 6))
    later = datetime(2026, 7, 6, 16, 31)
    again = due_reminders(updated, now=later, logged_today=False)
    assert again == []


def test_record_sent_reminders_after_single_slot_sent():
    settings = normalize_notification_settings({})
    updated = record_sent_reminders(settings, ["09:00"], today=date(2026, 7, 6))
    again = due_reminders(updated, now=datetime(2026, 7, 6, 15, 30), logged_today=False)
    keys = [item[0] for item in again]
    assert "09:00" not in keys
    assert keys == ["15:00"]


def test_reset_reminder_state_clears_day():
    settings = record_sent_reminders(
        mark_logged_once(normalize_notification_settings({}), today=date(2026, 7, 6)),
        ["09:00"],
        today=date(2026, 7, 6),
    )
    reset = reset_reminder_state(settings, today=date(2026, 7, 7))
    state = reset["notifications"]["reminder_state"]
    assert state["date"] == "2026-07-07"
    assert state["sent_keys"] == []
    assert state["logged_once"] is False


def test_reminder_copy_is_non_punitive():
    from notifications import LOGGED_ONCE_MESSAGE, NOT_LOGGED_MESSAGES

    joined = " ".join(NOT_LOGGED_MESSAGES).lower()
    assert "waiting" not in joined
    assert "slip by" not in joined
    assert "finish logging everything" not in LOGGED_ONCE_MESSAGE.lower()
    assert "only if you want" in LOGGED_ONCE_MESSAGE.lower() or "you're done" in LOGGED_ONCE_MESSAGE.lower()


@pytest.mark.skipif(sys.platform != "win32", reason="tests Windows-specific notification behavior")
def test_show_windows_notification_hides_subprocess_console(monkeypatch):
    calls: list[tuple[list[str], dict]] = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))

        class Result:
            returncode = 0

        return Result()

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert show_windows_notification("Integral", "Test message") is True
    assert calls
    command, kwargs = calls[0]
    assert command[0].endswith("powershell.exe")
    assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert kwargs["stdin"] == subprocess.DEVNULL