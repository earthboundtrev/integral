"""Plaintext save guard for encrypted journal artifacts (#362)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import paths
import personal_dev_tracker
import storage
import vault
from tests.conftest import create_tk_root, pump_tk
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file
from tests.test_encryption_dialog_255 import _load_tracker_encrypted
from vault import (
    PassphraseRequiredError,
    PlaintextJournalDowngradeRefusedError,
    allow_plaintext_journal_downgrade,
    is_encrypted_file,
    load_data_file,
    load_data_file_with_recovery,
    save_data_file,
)

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")


@pytest.fixture
def tk_root():
    root = create_tk_root(withdraw=True)
    yield root
    try:
        root.destroy()
    except Exception:
        pass


def _file_sha256(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def test_plaintext_save_refuses_encrypted_live_file():
    passphrase = "fake-pass"
    payload = _minimal_v2_payload()
    data_path = _seed_data_file(payload, encrypted=True, passphrase=passphrase)
    live_hash = _file_sha256(data_path)

    with pytest.raises(PlaintextJournalDowngradeRefusedError):
        save_data_file(
            data_path,
            {**payload, "entries": {"2026-12-01": {"Body & Presence": {"rating": 5}}}},
            encrypted=False,
            passphrase=None,
        )

    assert _file_sha256(data_path) == live_hash


def test_plaintext_save_refuses_when_only_encrypted_bak_exists(tmp_path):
    data_file = tmp_path / "data.json"
    bak_file = tmp_path / "data.json.bak"
    save_data_file(str(bak_file), {"bak": 1}, encrypted=True, passphrase="secret")
    bak_hash = _file_sha256(str(bak_file))

    with pytest.raises(PlaintextJournalDowngradeRefusedError):
        save_data_file(str(data_file), _minimal_v2_payload(), encrypted=False, passphrase=None)

    assert _file_sha256(str(bak_file)) == bak_hash
    assert not os.path.exists(data_file)


def test_plaintext_save_refuses_plain_live_with_encrypted_bak(tmp_path):
    data_file = tmp_path / "data.json"
    bak_file = tmp_path / "data.json.bak"
    save_data_file(str(data_file), _minimal_v2_payload(), encrypted=False, passphrase=None)
    save_data_file(str(bak_file), {"older": True}, encrypted=True, passphrase="secret")
    live_hash = _file_sha256(str(data_file))
    bak_hash = _file_sha256(str(bak_file))

    with pytest.raises(PlaintextJournalDowngradeRefusedError):
        save_data_file(
            str(data_file),
            {**_minimal_v2_payload(), "entries": {"2026-12-01": {}}},
            encrypted=False,
            passphrase=None,
        )

    assert _file_sha256(str(data_file)) == live_hash
    assert _file_sha256(str(bak_file)) == bak_hash


def test_save_error_banner_omits_path_for_downgrade_refusal():
    from personal_dev_tracker import PersonalDevelopmentTracker

    captured: list[tuple[str, str | None]] = []

    class _Banner:
        def show_error(self, message, *, file_name=None, **kwargs):
            captured.append((message, file_name))

    tracker = SimpleNamespace(ensure_status_banner=lambda: _Banner())
    PersonalDevelopmentTracker._show_save_error_banner(tracker, PlaintextJournalDowngradeRefusedError())

    assert len(captured) == 1
    assert "Could not save your data." in captured[0][0]
    assert captured[0][1] is None


def test_disable_encryption_path_allows_plaintext_downgrade():
    passphrase = "disable-me"
    data_path = paths.data_file()
    payload = _minimal_v2_payload()
    _seed_data_file(payload, encrypted=True, passphrase=passphrase)
    on_disk = load_data_file(data_path, passphrase)
    on_disk["settings"]["encryption_enabled"] = False

    with allow_plaintext_journal_downgrade():
        save_data_file(data_path, on_disk, encrypted=False, passphrase=None)

    assert not is_encrypted_file(data_path)
    load_data_file(data_path, None)


def test_both_corrupt_start_empty_can_save_plaintext(tmp_path):
    data_file = tmp_path / "data.json"
    bak_file = tmp_path / "data.json.bak"
    save_data_file(str(data_file), {"live": True}, encrypted=True, passphrase="secret")
    live_encrypted = _file_sha256(str(data_file))
    with open(data_file, "w", encoding="utf-8") as handle:
        handle.write('{"integral_encrypted": true, "truncated')
    with open(bak_file, "w", encoding="utf-8") as handle:
        handle.write('{"also": "corrupt')

    loaded = load_data_file_with_recovery(
        str(data_file),
        "secret",
        on_recovery_prompt=lambda *_a, **_k: False,
        on_both_corrupt_prompt=lambda: True,
    )
    assert loaded == {}

    payload = _minimal_v2_payload()
    with allow_plaintext_journal_downgrade():
        save_data_file(str(data_file), payload, encrypted=False, passphrase=None)

    assert os.path.isfile(data_file)
    assert not is_encrypted_file(str(data_file))
    assert _file_sha256(str(data_file)) != live_encrypted
    with open(data_file, encoding="utf-8") as handle:
        saved = json.load(handle)
    assert saved["schema_version"] == payload["schema_version"]


def test_plaintext_matched_bak_still_rotates_when_encryption_off(tmp_path):
    data_file = tmp_path / "data.json"
    bak_file = tmp_path / "data.json.bak"
    p1 = _minimal_v2_payload()
    p2 = {**_minimal_v2_payload(), "entries": {"2026-12-01": {"Body & Presence": {"rating": 7}}}}
    save_data_file(str(data_file), p1, encrypted=False, passphrase=None)
    save_data_file(str(data_file), p2, encrypted=False, passphrase=None)

    assert os.path.isfile(bak_file)
    assert not is_encrypted_file(str(bak_file))
    with open(bak_file, encoding="utf-8") as handle:
        bak_json = json.load(handle)
    assert bak_json == p1


def test_tracker_refused_save_keeps_in_memory_edits(tk_root):
    from tests.conftest import pump_tk
    from tests.test_encryption_dialog_255 import _load_tracker_encrypted

    passphrase = "session-pass"
    data_path = paths.data_file()
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)

    tracker = _load_tracker_encrypted(tk_root, passphrase)
    assert tracker.wait_for_save_idle(), "load-time journal save did not finish"
    tracker._drain_save_completion_queue()
    pump_tk(tk_root, steps=5)
    live_hash = _file_sha256(data_path)
    tracker.settings["encryption_enabled"] = False
    tracker.vault_passphrase = None
    marker_day = "2099-01-01"
    tracker.entries[marker_day] = {"Body & Presence": {"rating": 9}}

    from tests.conftest import await_flush_save

    await_flush_save(tracker, tk_root)

    assert tracker.entries[marker_day]["Body & Presence"]["rating"] == 9
    assert _file_sha256(data_path) == live_hash
    assert tracker._pending_save_allow_plaintext_downgrade is False


def test_flush_deferred_replay_allow_false_refuses_encrypted_overwrite(tk_root):
    """F2: replaying a deferred save without the allow bit must not downgrade the journal."""
    import backup_dialog_ui

    passphrase = "replay-false"
    data_path = paths.data_file()
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)

    tracker = _load_tracker_encrypted(tk_root, passphrase)
    live_hash = _file_sha256(data_path)

    backup_dialog_ui.begin_restore_operation(tracker)
    try:
        tracker.settings["encryption_enabled"] = False
        tracker.vault_passphrase = None
        tracker.entries["2099-06-01"] = {"Body & Presence": {"rating": 2}}
        tracker.save_data(allow_plaintext_downgrade=False)
        assert tracker._restore_deferred_saves[-1][2] is False
    finally:
        backup_dialog_ui.end_restore_operation(replay_queued_saves=True)

    pump_tk(tk_root, steps=5)
    assert is_encrypted_file(data_path)
    assert _file_sha256(data_path) == live_hash
    assert tracker._pending_save_allow_plaintext_downgrade is False


def test_flush_deferred_replay_allow_true_permits_disable_style_downgrade(tk_root):
    """Companion: explicit allow on the deferred tuple may write plaintext (Disable-style)."""
    import backup_dialog_ui

    passphrase = "replay-true"
    data_path = paths.data_file()
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)

    tracker = _load_tracker_encrypted(tk_root, passphrase)
    assert is_encrypted_file(data_path)

    backup_dialog_ui.begin_restore_operation(tracker)
    try:
        tracker.settings["encryption_enabled"] = False
        tracker.vault_passphrase = None
        tracker.entries["2099-06-02"] = {"Body & Presence": {"rating": 3}}
        tracker.save_data(allow_plaintext_downgrade=True)
        assert tracker._restore_deferred_saves[-1][2] is True
    finally:
        backup_dialog_ui.end_restore_operation(replay_queued_saves=True)

    from tests.conftest import pump_tk_until

    assert pump_tk_until(tk_root, lambda: not is_encrypted_file(data_path), timeout_s=3.0)
    load_data_file(data_path, None)


def test_flush_deferred_allow_false_regression_fails_if_allow_forced_true(tk_root, monkeypatch):
    """Sanity: forcing allow=True on replay must downgrade — catches a broken F2 guard."""
    import backup_dialog_ui
    from personal_dev_tracker import PersonalDevelopmentTracker

    passphrase = "force-allow"
    data_path = paths.data_file()
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)

    tracker = _load_tracker_encrypted(tk_root, passphrase)
    live_hash = _file_sha256(data_path)

    original_flush = PersonalDevelopmentTracker.flush_deferred_saves_after_restore

    def flush_with_forced_allow(self):
        self._restore_deferred_saves = [
            (payload, callbacks, True, tracker._last_known_vault_passphrase)
            for payload, callbacks, _allow, _pass in self._restore_deferred_saves
        ]
        original_flush(self)

    monkeypatch.setattr(tracker, "flush_deferred_saves_after_restore", flush_with_forced_allow.__get__(tracker))

    backup_dialog_ui.begin_restore_operation(tracker)
    try:
        tracker.settings["encryption_enabled"] = False
        tracker.vault_passphrase = None
        tracker.save_data(allow_plaintext_downgrade=False)
    finally:
        backup_dialog_ui.end_restore_operation(replay_queued_saves=True)

    from tests.conftest import pump_tk_until

    assert pump_tk_until(tk_root, lambda: not is_encrypted_file(data_path), timeout_s=3.0)
    assert _file_sha256(data_path) != live_hash


def test_deferred_save_replay_does_not_reuse_downgrade_allow_flag(tk_root):
    import backup_dialog_ui
    from tests.conftest import pump_tk
    from tests.test_encryption_dialog_255 import _load_tracker_encrypted

    passphrase = "defer-pass"
    data_path = paths.data_file()
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)

    tracker = _load_tracker_encrypted(tk_root, passphrase)
    live_hash = _file_sha256(data_path)
    tracker._pending_save_payload = tracker._payload()
    tracker._pending_save_allow_plaintext_downgrade = True
    tracker._save_after_callbacks = []

    backup_dialog_ui.begin_restore_operation(tracker)
    try:
        tracker._flush_save(sync=False)
        assert tracker._restore_deferred_saves[-1][2] is True
        assert tracker._pending_save_allow_plaintext_downgrade is False
    finally:
        backup_dialog_ui.end_restore_operation(replay_queued_saves=False)

    tracker.settings["encryption_enabled"] = False
    tracker.vault_passphrase = None
    tracker.entries["2099-03-01"] = {"Body & Presence": {"rating": 6}}
    from tests.conftest import await_flush_save

    await_flush_save(tracker, tk_root)

    assert _file_sha256(data_path) == live_hash
    assert tracker._pending_save_allow_plaintext_downgrade is False


def test_disable_dialog_consumes_downgrade_allow_once(tk_root):
    from unittest.mock import patch

    from integral_dialogs import show_security_dialog
    from tests.conftest import pump_tk
    from tests.test_encryption_dialog_255 import _click_button, _load_tracker_encrypted

    passphrase = "disable-once"
    data_path = paths.data_file()
    tracker = _load_tracker_encrypted(tk_root, passphrase)

    calls: list[bool] = []
    original = vault.save_data_file

    def recording_save(path, payload, *, encrypted, passphrase=None):
        calls.append(vault.plaintext_journal_downgrade_allowed())
        return original(path, payload, encrypted=encrypted, passphrase=passphrase)

    with patch("integral_dialogs.simpledialog.askstring", return_value=passphrase):
        with patch("personal_dev_tracker.save_data_file", side_effect=recording_save):
            show_security_dialog(tracker)
            _click_button(tk_root, "Disable encryption")
            pump_tk(tk_root, steps=8)

    assert calls == [True]
    assert not is_encrypted_file(data_path)
    assert tracker._pending_save_allow_plaintext_downgrade is False
    assert not tracker.settings.get("encryption_enabled")


def test_both_corrupt_start_empty_declined_raises(tmp_path):
    data_file = tmp_path / "data.json"
    bak_file = tmp_path / "data.json.bak"
    with open(data_file, "w", encoding="utf-8") as handle:
        handle.write('{"truncated":')
    with open(bak_file, "w", encoding="utf-8") as handle:
        handle.write('{"also": "corrupt')

    with pytest.raises(ValueError, match="declined to start with empty"):
        load_data_file_with_recovery(
            str(data_file),
            None,
            on_recovery_prompt=lambda *_a, **_k: False,
            on_both_corrupt_prompt=lambda: False,
        )


def test_both_corrupt_start_empty_accepted_via_tracker_load(tk_root):
    from unittest.mock import patch

    passphrase = "corrupt-start"
    data_path = paths.data_file()
    save_data_file(
        data_path,
        _minimal_v2_payload(),
        encrypted=True,
        passphrase=passphrase,
    )
    with open(data_path, "w", encoding="utf-8") as handle:
        handle.write('{"integral_encrypted": true, "bad')
    bak_path = f"{data_path}.bak"
    with open(bak_path, "w", encoding="utf-8") as handle:
        handle.write('{"also": "bad')

    def _unlock(tracker):
        tracker.vault_passphrase = passphrase
        return True

    def _accept_start_empty(*_a, **_k):
        return True

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock):
        with patch("personal_dev_tracker.messagebox.askyesno", side_effect=_accept_start_empty):
            tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)

    pump_tk(tk_root, steps=8)
    assert not is_encrypted_file(data_path)
    load_data_file(data_path, None)


def test_quit_save_failed_prompt_defaults_to_stay_open(tk_root):
    passphrase = "quit-default"
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)
    tracker = _load_tracker_encrypted(tk_root, passphrase)

    from unittest.mock import patch

    import tkinter.messagebox as mb

    captured: dict = {}

    def record_ask(*_args, **kwargs):
        captured.update(kwargs)
        return False

    with patch.object(tracker, "_flush_save", return_value=(False, PlaintextJournalDowngradeRefusedError())):
        with patch("personal_dev_tracker.messagebox.askyesno", side_effect=record_ask):
            tracker.quit_app()

    assert captured.get("default") == mb.NO


def test_quit_app_prompt_decline_keeps_window(tk_root):
    passphrase = "quit-no"
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)
    tracker = _load_tracker_encrypted(tk_root, passphrase)
    scheduler_after = tracker._reminder_scheduler._after_id if tracker._reminder_scheduler else None

    from unittest.mock import patch

    with patch.object(
        tracker,
        "_flush_save",
        return_value=(False, PlaintextJournalDowngradeRefusedError()),
    ):
        with patch("personal_dev_tracker.messagebox.askyesno", return_value=False):
            tracker.quit_app()

    assert tk_root.winfo_exists()
    if tracker._reminder_scheduler is not None:
        assert tracker._reminder_scheduler._after_id is not None
        if scheduler_after is not None:
            assert tracker._reminder_scheduler._after_id == scheduler_after


def test_quit_app_prompt_accept_destroys_window(tk_root):
    passphrase = "quit-yes"
    _seed_data_file(_minimal_v2_payload(), encrypted=True, passphrase=passphrase)
    tracker = _load_tracker_encrypted(tk_root, passphrase)

    from unittest.mock import patch

    with patch.object(
        tracker,
        "_flush_save",
        return_value=(False, PlaintextJournalDowngradeRefusedError()),
    ):
        with patch("personal_dev_tracker.messagebox.askyesno", return_value=True):
            tracker.quit_app()

    import tkinter as tk

    try:
        exists = bool(tk_root.winfo_exists())
    except tk.TclError:
        exists = False
    assert not exists


def test_storage_save_does_not_plaintext_over_encrypted_live(tmp_path):
    data_file = tmp_path / "data.json"
    paths.register_pytest_journal_write_root(str(tmp_path))
    save_data_file(
        str(data_file),
        _minimal_v2_payload(),
        encrypted=True,
        passphrase="storage-secret",
    )
    live_hash = _file_sha256(str(data_file))
    plain_payload = load_data_file(str(data_file), "storage-secret")
    plain_payload.setdefault("settings", {})["encryption_enabled"] = False

    with pytest.raises(PassphraseRequiredError):
        storage.save(plain_payload, str(data_file))

    assert is_encrypted_file(str(data_file))
    assert _file_sha256(str(data_file)) == live_hash