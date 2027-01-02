"""Desktop sync_state, content hashing, and journal key round-trip (#383)."""

from __future__ import annotations

import hashlib
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import paths
import sync_hash
import sync_journal_intro
import sync_state
import vault
from data_payload_registry import hydrate_registered_from_migrated
from tests.test_data_payload_registry_177 import _minimal_v2_payload
from vault import is_encrypted_file, load_data_file

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")


def _payload_without_sync_keys(**extra) -> dict:
    payload = _minimal_v2_payload(**extra)
    payload.pop("sync_state", None)
    payload.pop("sync_conflicts", None)
    return payload


def test_day_entry_hash_stable_and_notes_change():
    date, cat = "2026-06-10", "Body & Presence"
    entry_a = {"rating": 7, "checklist": {}, "metrics": {}, "notes": "alpha"}
    entry_b = {**entry_a, "notes": "beta"}
    h1 = sync_hash.hash_day_entry(date, cat, entry_a)
    h2 = sync_hash.hash_day_entry(date, cat, entry_a)
    h3 = sync_hash.hash_day_entry(date, cat, entry_b)
    assert h1 == h2
    assert h1 != h3


def test_day_entry_identity_same_date_category():
    key = sync_hash.day_entry_record_key("2026-06-11", "Money/Freedom")
    assert key == "day:2026-06-11:Money/Freedom"


def test_absence_from_base_skips_day_delete_semantics():
    base = {sync_hash.day_entry_record_key("2026-06-12", "Body & Presence"): "abc" * 21 + "a"}
    view = {}
    absent = sync_state.record_in_base_not_in_view(base, view)
    assert sync_hash.day_entry_record_key("2026-06-12", "Body & Presence") in absent
    assert all(sync_state.is_day_entry_record_key(k) for k in absent)


def test_hydrate_registry_loads_empty_sync_keys_when_absent():
    migrated = _payload_without_sync_keys()
    tracker = SimpleNamespace()
    hydrate_registered_from_migrated(tracker, migrated)
    assert tracker.sync_state == sync_state.empty_sync_state()
    assert tracker.sync_conflicts == sync_state.empty_sync_conflicts()


def test_save_adds_sync_keys_without_mutating_entry_bodies():
    entries = {
        "2026-06-13": {
            "Emotional Wellbeing": {
                "rating": 6,
                "checklist": {"breathe": True},
                "metrics": {},
                "notes": "hold",
            }
        }
    }
    path = paths.data_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    first = _payload_without_sync_keys(entries=entries)
    vault.save_data_file(path, first, encrypted=False, passphrase=None)
    before = json.loads(open(path, encoding="utf-8").read())["entries"]

    second = dict(first)
    second["sync_state"] = sync_state.empty_sync_state()
    second["sync_conflicts"] = sync_state.empty_sync_conflicts()
    stub = SimpleNamespace(
        settings={"encryption_enabled": False},
        vault_passphrase=None,
        _journal_load_complete=True,
    )
    with patch.object(sync_journal_intro.safety_backup, "write_pre_restore_safety_backup", return_value="/tmp/safety"):
        sync_journal_intro.guard_sync_keys_introduction_write(stub, path, second)
    vault.save_data_file(path, second, encrypted=False, passphrase=None)

    after = json.loads(open(path, encoding="utf-8").read())
    assert after["entries"] == before == entries
    assert after["sync_state"]["format_version"] == 1
    assert after["sync_conflicts"] == {"items": []}


def test_sync_keys_round_trip_encrypted_vault():
    passphrase = "sync-state-383-pass"
    path = paths.data_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = _minimal_v2_payload(
        entries={
            "2026-06-14": {
                "Body & Presence": {
                    "rating": 5,
                    "checklist": {},
                    "metrics": {},
                    "notes": "enc",
                }
            }
        },
        settings={
            "dark_mode": False,
            "onboarding_complete": True,
            "encryption_enabled": True,
        },
    )
    payload["sync_state"] = {
        "format_version": 1,
        "peers": {"peer-a": {"record_hashes": {"day:2026-06-14:Body & Presence": "a" * 64}}},
    }
    vault.save_data_file(path, payload, encrypted=True, passphrase=passphrase)

    reloaded = load_data_file(path, passphrase)
    assert reloaded["sync_state"]["peers"]["peer-a"]["record_hashes"]["day:2026-06-14:Body & Presence"] == "a" * 64
    assert is_encrypted_file(path)

    payload["sync_state"]["peers"]["peer-a"]["record_hashes"]["todo:ff00ee"] = "b" * 64
    vault.save_data_file(path, payload, encrypted=True, passphrase=passphrase)
    again = load_data_file(path, passphrase)
    assert again["sync_state"]["peers"]["peer-a"]["record_hashes"]["todo:ff00ee"] == "b" * 64


def test_intro_skipped_when_journal_file_not_created_yet():
    path = paths.data_file()
    if os.path.isfile(path):
        os.remove(path)
    tracker = SimpleNamespace(
        settings={"encryption_enabled": False},
        vault_passphrase=None,
        _journal_load_complete=True,
    )
    payload = {**_payload_without_sync_keys(), "sync_state": sync_state.empty_sync_state()}
    with patch.object(
        sync_journal_intro.safety_backup,
        "write_pre_restore_safety_backup",
    ) as mock_backup:
        sync_journal_intro.guard_sync_keys_introduction_write(tracker, path, payload)
        mock_backup.assert_not_called()


def test_intro_refuses_when_journal_still_loading():
    path = paths.data_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    vault.save_data_file(path, _payload_without_sync_keys(), encrypted=False, passphrase=None)
    tracker = SimpleNamespace(
        settings={"encryption_enabled": False},
        vault_passphrase=None,
        _journal_load_complete=False,
    )
    with pytest.raises(sync_journal_intro.SyncJournalIntroductionError, match="still loading"):
        sync_journal_intro.guard_sync_keys_introduction_write(
            tracker,
            path,
            {**_payload_without_sync_keys(), "sync_state": sync_state.empty_sync_state()},
        )


def test_exercise_hash_stable_and_name_change():
    ex_a = {
        "id": "ex-383-custom",
        "name": "Custom Row",
        "source_book": "custom",
        "family": "pull",
        "mastery_criteria": {"reps": 10},
        "metadata": {"step": 1},
    }
    ex_b = {**ex_a, "name": "Renamed Row"}
    h1 = sync_hash.hash_exercise(ex_a)
    h2 = sync_hash.hash_exercise(ex_a)
    h3 = sync_hash.hash_exercise(ex_b)
    assert h1 == h2
    assert h1 != h3
    assert sync_hash.exercise_record_key("ex-383-custom") == "exercise:ex-383-custom"


def test_disk_check_treats_passphrase_mismatch_as_skip_intro():
    passphrase = "disk-pass-a"
    path = paths.data_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    vault.save_data_file(path, _payload_without_sync_keys(), encrypted=True, passphrase=passphrase)
    assert sync_journal_intro.journal_on_disk_has_sync_keys(path, passphrase=passphrase) is False
    assert sync_journal_intro.journal_on_disk_has_sync_keys(path, passphrase="disk-pass-b") is True


def test_intro_refuses_when_vault_locked():
    path = paths.data_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    vault.save_data_file(path, _payload_without_sync_keys(), encrypted=True, passphrase="locked-383-pass")
    tracker = SimpleNamespace(
        settings={"encryption_enabled": True},
        vault_passphrase=None,
        _journal_load_complete=True,
    )
    with pytest.raises(sync_journal_intro.SyncJournalIntroductionError, match="Unlock the vault"):
        sync_journal_intro.guard_sync_keys_introduction_write(
            tracker,
            path,
            {**_payload_without_sync_keys(), "sync_state": sync_state.empty_sync_state()},
        )


def test_mid_write_failure_keeps_journal_bytes():
    path = paths.data_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    first = _payload_without_sync_keys(
        entries={
            "2026-06-15": {
                "Body & Presence": {
                    "rating": 3,
                    "checklist": {},
                    "metrics": {},
                    "notes": "bytes",
                }
            }
        }
    )
    vault.save_data_file(path, first, encrypted=False, passphrase=None)
    before_hash = hashlib.sha256(open(path, "rb").read()).hexdigest()

    second = dict(first)
    second["sync_state"] = sync_state.empty_sync_state()
    stub = SimpleNamespace(settings={"encryption_enabled": False}, vault_passphrase=None, _journal_load_complete=True)

    def _boom(*_args, **_kwargs):
        raise OSError("test-hook:mid-write")

    with (
        patch.object(sync_journal_intro.safety_backup, "write_pre_restore_safety_backup", return_value="/tmp/safety"),
        patch.object(vault, "save_data_file", side_effect=_boom),
    ):
        sync_journal_intro.guard_sync_keys_introduction_write(stub, path, second)
        with pytest.raises(OSError, match="test-hook"):
            vault.save_data_file(path, second, encrypted=False, passphrase=None)

    after_hash = hashlib.sha256(open(path, "rb").read()).hexdigest()
    assert before_hash == after_hash


def test_pytest_data_dir_canary():
    paths.assert_pytest_data_dir_is_temp(os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, ""))