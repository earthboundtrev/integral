"""Startup category merge must not save before load finishes (#363)."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import paths
import personal_dev_tracker
from tests.conftest import create_tk_root, pump_tk
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file
from vault import is_encrypted_file, load_data_file

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

_FAKE_ENTRIES = {
    "2026-12-01": {
        "Body & Presence": {"rating": 8, "checklist": {}, "metrics": {}, "notes": "keep-me"}
    }
}


def _qc_backfill_settings(*, encryption_enabled: bool = False) -> dict:
    return {
        "dark_mode": False,
        "onboarding_complete": True,
        "encryption_enabled": encryption_enabled,
        "quick_capture": {"todo_done_entries_backfilled": True},
    }


def _drift_stored_categories() -> dict:
    """Non-empty categories missing at least one current default checklist item."""
    stub = SimpleNamespace()
    defaults = personal_dev_tracker.PersonalDevelopmentTracker.get_default_categories(stub)
    body = defaults["Body & Presence"]
    return {
        "Money/Freedom": {"checklist": [], "metrics": []},
        "Body & Presence": {
            "checklist": body["checklist"][:1],
            "metrics": body["metrics"],
        },
    }


def _wait_for_deferred_save(tk_root, tracker) -> None:
    pump_tk(tk_root, steps=40)
    tracker._drain_save_completion_queue()
    assert tracker.wait_for_save_idle(timeout_s=5.0), "deferred save did not finish"
    pump_tk(tk_root, steps=10)


@pytest.fixture
def tk_root():
    root = create_tk_root(withdraw=True)
    yield root
    try:
        root.destroy()
    except Exception:
        pass


def test_merge_does_not_schedule_debounced_save_before_entries_assigned(tk_root, monkeypatch):
    """Regression: mid-load merge must not debounce-save an empty payload."""
    debounced_while_entries_empty = 0
    real_save = personal_dev_tracker.PersonalDevelopmentTracker.save_data

    def wrapped_save(self, *args, **kwargs):
        nonlocal debounced_while_entries_empty
        if not kwargs.get("flush") and not self.entries:
            debounced_while_entries_empty += 1
        return real_save(self, *args, **kwargs)

    monkeypatch.setattr(personal_dev_tracker.PersonalDevelopmentTracker, "save_data", wrapped_save)

    payload = _minimal_v2_payload(
        categories=_drift_stored_categories(),
        entries=_FAKE_ENTRIES,
        settings=_qc_backfill_settings(),
    )
    _seed_data_file(payload)

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert tracker.entries == _FAKE_ENTRIES
    _wait_for_deferred_save(tk_root, tracker)
    assert debounced_while_entries_empty == 0

    reloaded = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert reloaded["entries"] == _FAKE_ENTRIES
    assert reloaded["settings"].get("onboarding_complete") is True


def test_encrypted_journal_category_drift_keeps_entries(tk_root):
    passphrase = "startup-merge-363"
    payload = _minimal_v2_payload(
        categories=_drift_stored_categories(),
        entries=_FAKE_ENTRIES,
        settings=_qc_backfill_settings(encryption_enabled=True),
    )
    data_path = _seed_data_file(payload, encrypted=True, passphrase=passphrase)

    def _unlock(tracker):
        tracker.vault_passphrase = passphrase
        return True

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)

    assert tracker.entries == _FAKE_ENTRIES
    _wait_for_deferred_save(tk_root, tracker)

    assert is_encrypted_file(data_path)
    reloaded = load_data_file(data_path, passphrase)
    assert reloaded["entries"] == _FAKE_ENTRIES
    assert reloaded["settings"].get("encryption_enabled") is True


def test_plaintext_category_drift_persists_merge_and_entries(tk_root):
    payload = _minimal_v2_payload(
        categories=_drift_stored_categories(),
        entries=_FAKE_ENTRIES,
        settings=_qc_backfill_settings(),
    )
    _seed_data_file(payload)

    defaults = personal_dev_tracker.PersonalDevelopmentTracker.get_default_categories(SimpleNamespace())
    expected_item = "Prioritized sleep or recovery"
    assert expected_item in defaults["Body & Presence"]["checklist"]

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert expected_item in tracker.categories["Body & Presence"]["checklist"]
    _wait_for_deferred_save(tk_root, tracker)

    reloaded = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert reloaded["entries"] == _FAKE_ENTRIES
    assert reloaded["settings"].get("onboarding_complete") is True
    assert expected_item in reloaded["categories"]["Body & Presence"]["checklist"]


def test_no_category_drift_does_not_merge_save(tk_root, monkeypatch):
    flush_calls = 0
    real_save = personal_dev_tracker.PersonalDevelopmentTracker.save_data

    def wrapped_save(self, *args, **kwargs):
        nonlocal flush_calls
        if kwargs.get("flush"):
            flush_calls += 1
        return real_save(self, *args, **kwargs)

    monkeypatch.setattr(personal_dev_tracker.PersonalDevelopmentTracker, "save_data", wrapped_save)

    payload = _minimal_v2_payload(
        categories={},
        entries=_FAKE_ENTRIES,
        settings=_qc_backfill_settings(),
    )
    _seed_data_file(payload)

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    _wait_for_deferred_save(tk_root, tracker)

    assert flush_calls == 0
    reloaded = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert reloaded["entries"] == _FAKE_ENTRIES
    assert reloaded["settings"].get("onboarding_complete") is True


def test_matching_categories_no_startup_flush(tk_root, monkeypatch):
    stub = SimpleNamespace()
    full_defaults = personal_dev_tracker.PersonalDevelopmentTracker.get_default_categories(stub)
    flush_calls = 0
    real_save = personal_dev_tracker.PersonalDevelopmentTracker.save_data

    def wrapped_save(self, *args, **kwargs):
        nonlocal flush_calls
        if kwargs.get("flush"):
            flush_calls += 1
        return real_save(self, *args, **kwargs)

    monkeypatch.setattr(personal_dev_tracker.PersonalDevelopmentTracker, "save_data", wrapped_save)

    payload = _minimal_v2_payload(
        categories=full_defaults,
        entries=_FAKE_ENTRIES,
        settings=_qc_backfill_settings(),
    )
    _seed_data_file(payload)

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    _wait_for_deferred_save(tk_root, tracker)
    assert flush_calls == 0