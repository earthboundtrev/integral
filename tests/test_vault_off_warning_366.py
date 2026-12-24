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


def test_encrypted_bak_wins_unlock_not_warning(tmp_path, monkeypatch, tk_root):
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

    def _unlock(tracker):
        unlock_calls["n"] += 1
        tracker.vault_passphrase = "unlock-me"
        return True

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock), patch(
        "personal_dev_tracker.show_onboarding", lambda _self: None
    ):
        personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    pump_tk(tk_root, steps=5)

    assert unlock_calls["n"] == 1
    texts = [w.cget("text") for w in _walk_widgets(tk_root) if isinstance(w, ttk.Label)]
    assert not any("Encryption is off" in t for t in texts)
    assert journal.is_file()