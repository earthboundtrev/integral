"""Regression tests for startup vault-off warning (issue #366)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import tkinter as tk
from tkinter import ttk

import paths
import profiles
import personal_dev_tracker
from integral_dialogs import show_security_dialog
from profiles import JOURNAL_VAULT_MARKER_KEY
from tests.conftest import pump_tk, pump_tk_until
from tests.integral_pytest_data import patch_journal_data_file, point_integral_data_dir
from tests.test_data_payload_registry_177 import _minimal_v2_payload
from vault import (
    drop_mismatched_journal_backup_after_journal_open,
    encrypt_payload,
    is_encrypted_file,
    save_data_file,
    startup_should_show_vault_off_warning,
)


def _walk_widgets(parent: tk.Misc):
    yield parent
    for child in parent.winfo_children():
        yield from _walk_widgets(child)


def _click_button(root: tk.Misc, label_fragment: str) -> None:
    for widget in _walk_widgets(root):
        if widget.winfo_class() != "TButton":
            continue
        try:
            if label_fragment in str(widget.cget("text")):
                widget.invoke()
                return
        except tk.TclError:
            continue
    raise AssertionError(f"button containing {label_fragment!r} not found")


def _write_config(app_dir: Path, *, active: str = "default", profile_markers: dict[str, bool | str | None] | None = None) -> None:
    profile_markers = profile_markers or {}
    rows = []
    for pid, marker in profile_markers.items():
        row = {"id": pid, "name": pid.title()}
        if marker is not None:
            row[JOURNAL_VAULT_MARKER_KEY] = marker
        rows.append(row)
    if not rows:
        rows = [{"id": "default", "name": "Default"}]
    config = {"active_profile_id": active, "profiles": rows}
    if active not in {r["id"] for r in rows}:
        config["profiles"].append({"id": active, "name": active.title()})
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")


def _patch_app(monkeypatch, tmp_path: Path, journal_path: Path, *, active: str = "default", markers=None) -> Path:
    app_dir = tmp_path / "app"
    _write_config(app_dir, active=active, profile_markers=markers or {"default": True})
    point_integral_data_dir(monkeypatch, app_dir)
    monkeypatch.setattr(paths, "user_data_dir", lambda: str(app_dir))
    monkeypatch.setattr(profiles, "get_app_dir", lambda: str(app_dir))
    patch_journal_data_file(monkeypatch, journal_path, data_dir_root=app_dir)
    profiles.ensure_app_structure()
    return app_dir


def _plaintext_payload() -> dict:
    payload = _minimal_v2_payload()
    payload["settings"]["encryption_enabled"] = False
    return payload


def _seed_encrypted_fitness_db(passphrase: str) -> str:
    from progression.db import FitnessRepository, get_fitness_db_path
    from progression.fitness_store_io import (
        clear_all_memory_connections,
        configure_fitness_vault,
        is_encrypted_fitness_envelope,
        migrate_plain_to_encrypted_if_needed,
    )

    db_path = get_fitness_db_path()
    FitnessRepository(db_path=db_path).initialize()
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    migrate_plain_to_encrypted_if_needed(db_path, passphrase=passphrase)
    assert is_encrypted_fitness_envelope(db_path)
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    clear_all_memory_connections()
    return db_path


def _seed_plain_fitness_db() -> str:
    from progression.db import FitnessRepository, get_fitness_db_path
    from progression.fitness_store_io import is_plain_sqlite_file

    db_path = get_fitness_db_path()
    FitnessRepository(db_path=db_path).initialize()
    assert is_plain_sqlite_file(db_path)
    return db_path


def _fitness_held_paths(app_dir: Path) -> list[Path]:
    profile_dir = app_dir / "profiles" / "default"
    return sorted(profile_dir.glob("fitness.db.encrypted-held*"))


def _startup_tracker_twice(monkeypatch, journal: Path, *, passphrase: str | None = None) -> None:
    def _unlock(tracker):
        if passphrase:
            tracker.vault_passphrase = passphrase
        return True

    for _ in range(2):
        root = tk.Tk()
        root.withdraw()
        try:
            with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock):
                with patch("personal_dev_tracker.show_onboarding", lambda _self: None):
                    personal_dev_tracker.PersonalDevelopmentTracker(root)
            pump_tk(root, steps=5)
            texts = [w.cget("text") for w in _walk_widgets(root) if isinstance(w, ttk.Label)]
            assert not any("Encryption is off" in t for t in texts)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass


@pytest.fixture(autouse=True)
def _reset_fitness_vault_session():
    from progression.fitness_store_io import clear_all_memory_connections, configure_fitness_vault

    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    yield
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    clear_all_memory_connections()


@pytest.fixture
def tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def test_marker_disable_encryption_no_warning_on_next_start(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)

    passphrase = "disable-path-12"
    payload = _minimal_v2_payload()
    save_data_file(str(journal), payload, encrypted=True, passphrase=passphrase)

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=lambda t: setattr(t, "vault_passphrase", passphrase) or True), patch(
        "personal_dev_tracker.show_onboarding", lambda _self: None
    ):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    pump_tk(tk_root, steps=5)

    show_security_dialog(tracker)
    pump_tk(tk_root, steps=3)
    with patch("integral_dialogs.simpledialog.askstring", return_value=passphrase):
        _click_button(tk_root, "Disable encryption")
    pump_tk(tk_root, steps=5)

    assert profiles.journal_vault_marker_state("default") == "off"
    assert not startup_should_show_vault_off_warning(str(journal))


def test_marker_on_plaintext_journal_shows_panel_blocks_dashboard(tmp_path, monkeypatch, tk_root):
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)

    assert startup_should_show_vault_off_warning(str(journal))

    seen: dict[str, object] = {"panel": False}

    import vault_off_warning_ui as vow_ui

    orig_init = vow_ui.VaultOffStartupPanel.__init__

    def _hooked_init(panel_self, tracker) -> None:
        seen["panel"] = True
        orig_init(panel_self, tracker)

    def _quit_panel(panel_self) -> bool:
        texts = [w.cget("text") for w in _walk_widgets(tk_root) if isinstance(w, ttk.Label)]
        assert any("Encryption is off" in t for t in texts)
        panel_self._finish("quit")
        return False

    with patch("personal_dev_tracker.prompt_vault_unlock", return_value=True):
        with patch.object(vow_ui.VaultOffStartupPanel, "__init__", _hooked_init):
            with patch.object(vow_ui.VaultOffStartupPanel, "run", _quit_panel):
                personal_dev_tracker.PersonalDevelopmentTracker(tk_root)

    assert seen["panel"] is True


def test_turn_encryption_back_on_success(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)

    from vault import reenable_journal_encryption

    ok, message = reenable_journal_encryption(str(journal), "example-pass-12")
    assert ok, message
    assert is_encrypted_file(str(journal))
    assert profiles.journal_vault_marker_state("default") == "on"


def test_turn_encryption_back_on_failure_unchanged(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    original = journal.read_text(encoding="utf-8")

    from vault import reenable_journal_encryption

    with patch("vault.save_data_file", side_effect=OSError("boom")):
        ok, message = reenable_journal_encryption(str(journal), "example-pass-12")
    assert not ok
    assert "Nothing was changed" in message
    assert journal.read_text(encoding="utf-8") == original


def test_turn_encryption_post_write_failure_allows_retry(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)

    from vault import _MSG_REENABLE_POST_WRITE, reenable_journal_encryption

    with patch("vault._finalize_reenable_after_live_encrypted", side_effect=OSError("marker boom")):
        ok, message = reenable_journal_encryption(str(journal), "example-pass-12")
    assert not ok
    assert message == _MSG_REENABLE_POST_WRITE
    assert is_encrypted_file(str(journal))
    ok_retry, _ = reenable_journal_encryption(str(journal), "example-pass-12")
    assert ok_retry


def test_mismatched_bak_not_dropped_while_marker_on(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    bak = tmp_path / "data.json.bak"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), {"n": 1}, encrypted=False, passphrase=None)
    bak.write_text(json.dumps(encrypt_payload({"n": 0}, "secret")), encoding="utf-8")

    drop_mismatched_journal_backup_after_journal_open(str(journal))
    assert bak.is_file()


def test_keep_it_off_confirm_records_marker_and_preserves_encrypted_bak(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    bak = tmp_path / "data.json.bak"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    bak.write_text(json.dumps(encrypt_payload({"old": True}, "secret-bak")), encoding="utf-8")

    from vault import record_keep_encryption_off_choice

    record_keep_encryption_off_choice(str(journal))

    assert profiles.journal_vault_marker_state("default") == "off"
    assert list(tmp_path.glob("data.json.bak.encrypted-held*"))
    assert not startup_should_show_vault_off_warning(str(journal))


def test_keep_it_off_moves_encrypted_fitness_aside_and_starts_cleanly(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    bak = tmp_path / "data.json.bak"
    app_dir = _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    bak.write_text(json.dumps(encrypt_payload({"old": True}, "secret-bak")), encoding="utf-8")
    fitness_pass = "workout-held-pass"
    _seed_encrypted_fitness_db(fitness_pass)
    bak_before = bak.read_bytes()

    from vault import record_keep_encryption_off_choice

    record_keep_encryption_off_choice(str(journal))

    assert profiles.journal_vault_marker_state("default") == "off"
    assert _fitness_held_paths(app_dir)
    from progression.db import get_fitness_db_path
    from progression.fitness_store_io import is_encrypted_fitness_envelope

    assert not is_encrypted_fitness_envelope(get_fitness_db_path())
    held_baks = list(tmp_path.glob("data.json.bak.encrypted-held*"))
    assert held_baks and held_baks[0].read_bytes() == bak_before
    assert not startup_should_show_vault_off_warning(str(journal))
    _startup_tracker_twice(monkeypatch, journal)


def test_reenable_refuses_wrong_passphrase_when_fitness_encrypted(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    old_pass = "prev-workout-pass"
    db_path = _seed_encrypted_fitness_db(old_pass)
    original_journal = journal.read_text(encoding="utf-8")

    from progression.fitness_store_io import is_encrypted_fitness_envelope, passphrase_unlocks_encrypted_fitness_db
    from vault import _MSG_REENABLE_FITNESS_PASSPHRASE, reenable_journal_encryption

    ok, message = reenable_journal_encryption(str(journal), "brand-new-passphrase")
    assert not ok
    assert message == _MSG_REENABLE_FITNESS_PASSPHRASE
    assert journal.read_text(encoding="utf-8") == original_journal
    assert is_encrypted_fitness_envelope(db_path)
    assert passphrase_unlocks_encrypted_fitness_db(db_path, old_pass)


def test_reenable_previous_passphrase_when_fitness_encrypted(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    shared_pass = "shared-vault-passphrase"
    db_path = _seed_encrypted_fitness_db(shared_pass)

    from progression.fitness_store_io import is_encrypted_fitness_envelope
    from vault import reenable_journal_encryption

    ok, message = reenable_journal_encryption(str(journal), shared_pass)
    assert ok, message
    assert is_encrypted_file(str(journal))
    assert is_encrypted_fitness_envelope(db_path)
    assert profiles.journal_vault_marker_state("default") == "on"
    _startup_tracker_twice(monkeypatch, journal, passphrase=shared_pass)


def test_reenable_new_passphrase_when_fitness_plain(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    db_path = _seed_plain_fitness_db()
    new_pass = "fresh-journal-and-fitness"

    from progression.fitness_store_io import is_encrypted_fitness_envelope
    from vault import reenable_journal_encryption

    ok, message = reenable_journal_encryption(str(journal), new_pass)
    assert ok, message
    assert is_encrypted_file(str(journal))
    assert is_encrypted_fitness_envelope(db_path)
    _startup_tracker_twice(monkeypatch, journal, passphrase=new_pass)


def test_window_close_quits_without_recording(tmp_path, monkeypatch, tk_root):
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)

    import vault_off_warning_ui as vow_ui

    def _quit_run(panel_self) -> bool:
        panel_self._on_window_close()
        return False

    with patch("personal_dev_tracker.prompt_vault_unlock", return_value=True):
        with patch.object(vow_ui.VaultOffStartupPanel, "run", _quit_run):
            personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert profiles.journal_vault_marker_state("default") == "on"


def test_no_marker_plaintext_no_warning(tmp_path, monkeypatch):
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": None})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    assert not profiles.journal_vault_marker_expects_warning()
    assert not startup_should_show_vault_off_warning(str(journal))


@pytest.mark.parametrize(
    "config_body",
    [
        {"active_profile_id": "default", "profiles": "not-a-list"},
        {"active_profile_id": "default", "profiles": ["not-a-dict"]},
        {
            "active_profile_id": "ghost",
            "profiles": [{"id": "default", "name": "Default", JOURNAL_VAULT_MARKER_KEY: False}],
        },
    ],
)
def test_malformed_config_marker_shape_fails_closed(tmp_path, monkeypatch, config_body):
    journal = tmp_path / "data.json"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "config.json").write_text(json.dumps(config_body), encoding="utf-8")
    point_integral_data_dir(monkeypatch, app_dir)
    monkeypatch.setattr(paths, "user_data_dir", lambda: str(app_dir))
    monkeypatch.setattr(profiles, "get_app_dir", lambda: str(app_dir))
    patch_journal_data_file(monkeypatch, journal, data_dir_root=app_dir)
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    assert profiles.journal_vault_marker_state("default") == "unreadable"
    assert startup_should_show_vault_off_warning(str(journal))
    assert not (app_dir / "profiles").exists()


def test_disable_save_exception_restores_vault_marker(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    passphrase = "marker-on-exception"
    save_data_file(str(journal), _minimal_v2_payload(), encrypted=True, passphrase=passphrase)
    profiles.set_journal_vault_marker("default", on=True)

    def _unlock(tracker):
        tracker.vault_passphrase = passphrase
        return True

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock), patch(
        "personal_dev_tracker.show_onboarding", lambda _self: None
    ):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)

    with patch("integral_dialogs.simpledialog.askstring", return_value=passphrase):
        with patch("personal_dev_tracker.save_data_file", side_effect=RuntimeError("save exploded")):
            show_security_dialog(tracker)
            _click_button(tk_root, "Disable encryption")

    assert profiles.journal_vault_marker_state("default") == "on"
    assert is_encrypted_file(str(journal))


def test_reenable_wrong_passphrase_when_journal_already_encrypted(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    good = "correct-passphrase"
    save_data_file(str(journal), _minimal_v2_payload(), encrypted=True, passphrase=good)

    from vault import _MSG_REENABLE_WRONG_PASSPHRASE, reenable_journal_encryption

    ok, message = reenable_journal_encryption(str(journal), "wrong-passphrase")
    assert not ok
    assert message == _MSG_REENABLE_WRONG_PASSPHRASE
    ok_good, _ = reenable_journal_encryption(str(journal), good)
    assert ok_good


def test_non_utf8_config_treated_as_unreadable(tmp_path, monkeypatch):
    journal = tmp_path / "data.json"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "config.json").write_bytes(b"\xff\xfe not utf8")
    point_integral_data_dir(monkeypatch, app_dir)
    monkeypatch.setattr(paths, "user_data_dir", lambda: str(app_dir))
    monkeypatch.setattr(profiles, "get_app_dir", lambda: str(app_dir))
    patch_journal_data_file(monkeypatch, journal, data_dir_root=app_dir)

    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    assert profiles.journal_vault_marker_state("default") == "unreadable"
    assert startup_should_show_vault_off_warning(str(journal))


def test_reenable_retry_when_journal_already_encrypted(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    payload = _plaintext_payload()
    payload["settings"]["encryption_enabled"] = True
    save_data_file(str(journal), payload, encrypted=True, passphrase="retry-pass-12")
    assert is_encrypted_file(str(journal))

    from vault import reenable_journal_encryption

    ok, message = reenable_journal_encryption(str(journal), "retry-pass-12")
    assert ok, message
    assert profiles.journal_vault_marker_state("default") == "on"


def test_unreadable_marker_counts_as_vault_on(tmp_path, monkeypatch):
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": "not-a-bool"})
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    assert profiles.journal_vault_marker_state("default") == "unreadable"
    assert startup_should_show_vault_off_warning(str(journal))


def test_profile_b_does_not_warn_when_marker_only_on_a(tmp_path, monkeypatch):
    journal = tmp_path / "data.json"
    markers = {"alpha": True, "beta": None}
    _patch_app(monkeypatch, tmp_path, journal, active="beta", markers=markers)
    save_data_file(str(journal), _plaintext_payload(), encrypted=False, passphrase=None)
    assert profiles.journal_vault_marker_state("alpha") == "on"
    assert profiles.journal_vault_marker_state("beta") == "absent"
    assert not startup_should_show_vault_off_warning(str(journal))


def test_encrypted_bak_wins_restore_panel_not_warning(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    bak = tmp_path / "data.json.bak"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": True})
    if journal.is_file():
        journal.unlink()
    payload = _minimal_v2_payload()
    payload["settings"]["encryption_enabled"] = True
    bak.write_text(json.dumps(encrypt_payload(payload, "unlock-me")), encoding="utf-8")

    unlock_calls = {"n": 0}
    panel_seen = {"n": 0}

    def _unlock(tracker):
        unlock_calls["n"] += 1
        tracker.vault_passphrase = "unlock-me"
        return True

    import missing_journal_restore_ui as mj_ui

    def _run(self) -> bool:
        panel_seen["n"] += 1
        texts = [w.cget("text") for w in _walk_widgets(tk_root) if isinstance(w, ttk.Label)]
        assert any("Your journal is missing" in t for t in texts)
        self._finish("quit")
        return False

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock), patch(
        "personal_dev_tracker.show_onboarding", lambda _self: None
    ):
        with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
            personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    pump_tk(tk_root, steps=5)

    assert panel_seen["n"] == 1
    assert unlock_calls["n"] == 0
    assert not journal.is_file()