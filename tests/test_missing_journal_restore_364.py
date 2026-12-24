"""Missing live journal + encrypted backup restore panel (#364)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
import tkinter as tk
from tkinter import ttk

import paths
import personal_dev_tracker
import profiles
from profiles import JOURNAL_VAULT_MARKER_KEY
from tests.conftest import pump_tk, pump_tk_until
from tests.integral_pytest_data import patch_journal_data_file, point_integral_data_dir
from tests.test_data_payload_registry_177 import _minimal_v2_payload
from vault import (
    encrypt_payload,
    format_encrypted_backup_saved_display,
    is_encrypted_file,
    restore_missing_live_from_encrypted_backup,
    save_data_file,
    startup_should_offer_missing_journal_restore,
)


def _walk_widgets(parent: tk.Misc):
    yield parent
    for child in parent.winfo_children():
        yield from _walk_widgets(child)


def _label_texts(root: tk.Misc) -> list[str]:
    texts: list[str] = []
    for widget in _walk_widgets(root):
        if isinstance(widget, (ttk.Label, tk.Label)):
            try:
                texts.append(str(widget.cget("text")))
            except tk.TclError:
                pass
    return texts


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


def _find_entry(root: tk.Misc) -> ttk.Entry:
    for widget in _walk_widgets(root):
        if isinstance(widget, ttk.Entry):
            return widget
    raise AssertionError("passphrase entry not found")


def _write_config(app_dir: Path, *, active: str = "default", profile_markers: dict | None = None) -> None:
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
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")


def _patch_app(monkeypatch, tmp_path: Path, journal_path: Path, *, markers=None) -> Path:
    app_dir = tmp_path / "app"
    _write_config(app_dir, profile_markers=markers or {})
    point_integral_data_dir(monkeypatch, app_dir)
    monkeypatch.setattr(paths, "user_data_dir", lambda: str(app_dir))
    monkeypatch.setattr(profiles, "get_app_dir", lambda: str(app_dir))
    patch_journal_data_file(monkeypatch, journal_path, data_dir_root=app_dir)
    profiles.ensure_app_structure()
    return app_dir


def _seed_encrypted_backup(
    journal: Path,
    *,
    passphrase: str,
    payload: dict | None = None,
    marker: bool | None = None,
) -> bytes:
    payload = payload or _minimal_v2_payload()
    payload.setdefault("settings", {})
    payload["settings"]["encryption_enabled"] = True
    payload["entries"]["2026-06-01"] = {
        "Body & Presence": {"rating": 9, "checklist": {}, "metrics": {}, "notes": "restored-marker"}
    }
    bak = journal.with_suffix(".json.bak")
    envelope = encrypt_payload(payload, passphrase)
    bak.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    if journal.exists():
        journal.unlink()
    return bak.read_bytes()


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


def test_startup_should_offer_when_missing_live_encrypted_bak(tmp_path):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _seed_encrypted_backup(journal, passphrase="test-pass-364")
    assert startup_should_offer_missing_journal_restore(str(journal))
    assert not startup_should_offer_missing_journal_restore(str(tmp_path / "other.json"))


def test_startup_should_not_offer_plaintext_bak_regression_102(tmp_path):
    journal = tmp_path / "data.json"
    bak = tmp_path / "data.json.bak"
    bak.write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")
    assert not startup_should_offer_missing_journal_restore(str(journal))


def test_format_backup_display_includes_days_ago(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    bak_bytes = _seed_encrypted_backup(journal, passphrase="x")
    bak = journal.with_suffix(".json.bak")
    import time

    old = time.time() - (3 * 86400)
    os.utime(bak, (old, old))
    display = format_encrypted_backup_saved_display(str(bak), include_days_ago=True)
    assert display is not None
    assert "(3 days ago)" in display
    assert bak.read_bytes() == bak_bytes


def test_restore_unit_wrong_passphrase_leaves_backup(tmp_path):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    bak_bytes = _seed_encrypted_backup(journal, passphrase="right-pass")
    ok, msg = restore_missing_live_from_encrypted_backup(str(journal), "wrong-pass")
    assert not ok
    assert not journal.exists()
    assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes


def test_restore_unit_success_keeps_backup_byte_identical(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    app_dir = tmp_path / "app"
    journal = app_dir / "profiles" / "default" / "data.json"
    journal.parent.mkdir(parents=True)
    _patch_app(monkeypatch, tmp_path, journal)
    passphrase = "restore-unit-364"
    bak_bytes = _seed_encrypted_backup(journal, passphrase=passphrase)
    ok, msg = restore_missing_live_from_encrypted_backup(str(journal), passphrase)
    assert ok, msg
    assert is_encrypted_file(str(journal))
    assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes


def test_panel_exact_copy_with_date(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    _seed_encrypted_backup(journal, passphrase="panel-pass")

    import missing_journal_restore_ui as mj_ui

    seen: dict[str, bool] = {"shown": False}
    orig_init = mj_ui.MissingJournalRestorePanel.__init__

    def _hook(self, tracker) -> None:
        seen["shown"] = True
        orig_init(self, tracker)

    def _quit(self) -> bool:
        texts = _label_texts(tk_root)
        assert any(t == "Your journal is missing" for t in texts)
        assert any(
            "Integral couldn't find your journal, but a backup from" in t
            and "is ready to restore." in t
            for t in texts
        )
        assert any(t == "Enter your journal passphrase to restore it." for t in texts)
        self._finish("quit")
        return False

    with patch.object(mj_ui.MissingJournalRestorePanel, "__init__", _hook):
        with patch.object(mj_ui.MissingJournalRestorePanel, "run", _quit):
            personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert seen["shown"]


def test_panel_exact_copy_without_date(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    _seed_encrypted_backup(journal, passphrase="panel-pass")
    bak = journal.with_suffix(".json.bak")
    with patch("missing_journal_restore_ui.format_encrypted_backup_saved_display", return_value=None):
        import missing_journal_restore_ui as mj_ui

        def _quit(self) -> bool:
            texts = _label_texts(tk_root)
            assert any(
                t
                == (
                    "Integral couldn't find your journal, but an encrypted backup is ready to restore. "
                    "Restoring opens that journal with encryption on. The backup is kept."
                )
                for t in texts
            )
            self._finish("quit")
            return False

        with patch.object(mj_ui.MissingJournalRestorePanel, "run", _quit):
            personal_dev_tracker.PersonalDevelopmentTracker(tk_root)


def test_wrong_passphrase_inline_no_live_file(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    bak_bytes = _seed_encrypted_backup(journal, passphrase="good-pass")

    import missing_journal_restore_ui as mj_ui

    def _run(self) -> bool:
        pump_tk_until(tk_root, lambda: _find_entry(tk_root) is not None)
        entry = _find_entry(tk_root)
        entry.insert(0, "bad-pass")
        _click_button(tk_root, "Restore backup")
        pump_tk_until(tk_root, lambda: any("Incorrect passphrase." in t for t in _label_texts(tk_root)))
        assert not journal.exists()
        assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes
        self._finish("quit")
        return False

    with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
        personal_dev_tracker.PersonalDevelopmentTracker(tk_root)


def test_esc_noop(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    _seed_encrypted_backup(journal, passphrase="esc-pass")

    import missing_journal_restore_ui as mj_ui

    def _run(self) -> bool:
        pump_tk_until(tk_root, lambda: _find_entry(tk_root) is not None)
        tk_root.event_generate("<Escape>")
        pump_tk(tk_root, steps=3)
        assert any("Your journal is missing" in t for t in _label_texts(tk_root))
        self._finish("quit")
        return False

    with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
        personal_dev_tracker.PersonalDevelopmentTracker(tk_root)


def test_quit_leaves_backup_restart_shows_panel(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    bak_bytes = _seed_encrypted_backup(journal, passphrase="quit-pass")

    for _ in range(2):
        root = tk.Tk()
        root.withdraw()
        try:
            import missing_journal_restore_ui as mj_ui

            quit_first = {"done": False}

            def _run(self) -> bool:
                pump_tk_until(root, lambda: _find_entry(root) is not None)
                if not quit_first["done"]:
                    quit_first["done"] = True
                    _click_button(root, "Quit")
                    return False
                self._finish("quit")
                return False

            with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
                personal_dev_tracker.PersonalDevelopmentTracker(root)
            pump_tk(root, steps=3)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass
    assert not journal.exists()
    assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes


def test_restore_success_opens_encrypted_journal(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal, markers={"default": None})
    passphrase = "full-restore-364"
    bak_bytes = _seed_encrypted_backup(journal, passphrase=passphrase)
    assert not profiles.journal_vault_marker_expects_warning()

    import missing_journal_restore_ui as mj_ui

    def _run(self) -> bool:
        pump_tk_until(tk_root, lambda: _find_entry(tk_root) is not None)
        _find_entry(tk_root).insert(0, passphrase)
        _click_button(tk_root, "Restore backup")
        pump_tk_until(
            tk_root,
            lambda: any("Your journal was restored" in t for t in _label_texts(tk_root)),
        )
        pump_tk(tk_root, steps=25)
        return True

    with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
        with patch("personal_dev_tracker.show_onboarding", lambda _self: None):
            tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    pump_tk(tk_root, steps=10)
    assert is_encrypted_file(str(journal))
    assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes
    assert tracker.entries.get("2026-06-01", {}).get("Body & Presence", {}).get("notes") == "restored-marker"
    assert profiles.journal_vault_marker_state("default") == "on"
    assert tracker._dashboard_ready or tracker._shell_frame is not None


def test_restore_with_encrypted_fitness_db(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    passphrase = "fitness-restore-364"
    _seed_encrypted_backup(journal, passphrase=passphrase)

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

    import missing_journal_restore_ui as mj_ui

    def _run(self) -> bool:
        pump_tk_until(tk_root, lambda: _find_entry(tk_root) is not None)
        _find_entry(tk_root).insert(0, passphrase)
        _click_button(tk_root, "Restore backup")
        pump_tk_until(tk_root, lambda: any("Encryption is on." in t for t in _label_texts(tk_root)))
        pump_tk(tk_root, steps=25)
        return True

    with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
        with patch("personal_dev_tracker.show_onboarding", lambda _self: None):
            tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    pump_tk(tk_root, steps=5)
    from progression.fitness_store_io import fitness_vault_active

    assert fitness_vault_active()
    FitnessRepository(db_path=db_path).initialize()
    clear_all_memory_connections()


def test_restore_failure_leaves_unchanged(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    bak_bytes = _seed_encrypted_backup(journal, passphrase="fail-pass")

    import missing_journal_restore_ui as mj_ui

    def _run(self) -> bool:
        from vault import MSG_MISSING_JOURNAL_RESTORE_FAILED

        pump_tk_until(tk_root, lambda: _find_entry(tk_root) is not None)
        _find_entry(tk_root).insert(0, "fail-pass")
        with patch(
            "missing_journal_restore_ui.restore_missing_live_from_encrypted_backup",
            return_value=(False, MSG_MISSING_JOURNAL_RESTORE_FAILED),
        ):
            _click_button(tk_root, "Restore backup")
            pump_tk_until(
                tk_root,
                lambda: any("The backup couldn't be restored." in t for t in _label_texts(tk_root)),
                timeout_s=3,
            )
        assert not journal.exists()
        assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes
        self._finish("quit")
        return False

    with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
        personal_dev_tracker.PersonalDevelopmentTracker(tk_root)


def test_plaintext_bak_still_allows_empty_start(tmp_path, monkeypatch, tk_root):
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    bak = journal.with_suffix(".json.bak")
    bak.write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")

    with patch("personal_dev_tracker.show_onboarding", lambda _self: None):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    pump_tk(tk_root, steps=5)
    assert journal.is_file()
    assert bak.is_file()
    assert tracker.entries == {} or tracker.settings.get("onboarding_complete") is False


def test_unlock_modal_skipped_when_restore_panel_used(tmp_path, monkeypatch, tk_root):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _patch_app(monkeypatch, tmp_path, journal)
    passphrase = "no-unlock-modal"
    _seed_encrypted_backup(journal, passphrase=passphrase)

    unlock_calls: list[int] = []

    def _unlock(_tracker):
        unlock_calls.append(1)
        return True

    import missing_journal_restore_ui as mj_ui

    def _run(self) -> bool:
        pump_tk_until(tk_root, lambda: _find_entry(tk_root) is not None, timeout_s=3)
        _find_entry(tk_root).insert(0, passphrase)
        _click_button(tk_root, "Restore backup")
        pump_tk_until(
            tk_root,
            lambda: any("Encryption is on." in t for t in _label_texts(tk_root)),
            timeout_s=3,
        )
        pump_tk(tk_root, steps=25)
        return True

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock):
        with patch.object(mj_ui.MissingJournalRestorePanel, "run", _run):
            with patch("personal_dev_tracker.show_onboarding", lambda _self: None):
                personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert unlock_calls == []
    assert is_encrypted_file(str(journal))