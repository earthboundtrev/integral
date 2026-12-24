"""Welcome / onboarding first-run behavior (#369)."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest
import tkinter as tk
from tkinter import ttk

import integral_dialogs
import paths
import personal_dev_tracker
from tests.conftest import create_tk_root, pump_tk, pump_tk_until
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file
from vault import is_encrypted_file, load_data_file

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

_FAKE_ENTRIES = {
    "2026-12-01": {
        "Body & Presence": {"rating": 8, "checklist": {}, "metrics": {}, "notes": "keep-me"}
    }
}


def _settings_on_disk() -> dict:
    raw = open(paths.data_file(), encoding="utf-8").read()
    if is_encrypted_file(paths.data_file()):
        raise AssertionError("use load_data_file for encrypted journals")
    return json.loads(raw)["settings"]


def _iter_toplevels(widget: tk.Misc):
    if isinstance(widget, tk.Toplevel):
        yield widget
    for child in widget.winfo_children():
        yield from _iter_toplevels(child)


def _find_toplevel(root: tk.Misc, title_fragment: str) -> tk.Toplevel | None:
    for child in _iter_toplevels(root):
        try:
            if child.winfo_exists() and title_fragment in child.wm_title():
                return child
        except tk.TclError:
            continue
    return None


def _invoke_bind(widget: tk.Misc, sequence: str) -> None:
    bind = widget.bind(sequence)
    if not bind:
        raise AssertionError(f"No binding for {sequence!r} on {widget!r}")
    inner = bind.split("[")[1].split("]")[0].split()[0]
    widget.tk.call(inner)
    widget.update_idletasks()
    widget.update()


def _find_button(parent: tk.Misc, label: str) -> ttk.Button | None:
    for widget in parent.winfo_children():
        if isinstance(widget, ttk.Button):
            try:
                if widget.cget("text") == label:
                    return widget
            except tk.TclError:
                pass
        found = _find_button(widget, label)
        if found is not None:
            return found
    return None


def _wait_for_welcome(root: tk.Misc, *, expect: bool, timeout_s: float = 5.0) -> tk.Toplevel | None:
    def ready() -> bool:
        found = _find_toplevel(root, "Welcome to Integral") is not None
        return found if expect else not found

    pump_tk_until(root, ready, timeout_s=timeout_s)
    return _find_toplevel(root, "Welcome to Integral")


def _qc_settings(*, onboarding_complete: bool, encryption_enabled: bool = False) -> dict:
    return {
        "dark_mode": False,
        "onboarding_complete": onboarding_complete,
        "encryption_enabled": encryption_enabled,
        "quick_capture": {"todo_done_entries_backfilled": True},
    }


def _boot_tracker(root: tk.Tk) -> personal_dev_tracker.PersonalDevelopmentTracker:
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
    pump_tk(root, steps=30)
    return tracker


def _teardown_tracker_ui(tracker: personal_dev_tracker.PersonalDevelopmentTracker, root: tk.Tk) -> None:
    personal_dev_tracker.wait_for_background_saves_idle(timeout_s=30.0)
    for top in list(_iter_toplevels(root)):
        try:
            top.destroy()
        except tk.TclError:
            pass
    pump_tk(root, steps=5)


@pytest.fixture
def tk_root():
    root = create_tk_root(withdraw=True)
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def test_onboarding_complete_true_skips_welcome(tk_root):
    _seed_data_file(
        _minimal_v2_payload(
            entries=_FAKE_ENTRIES,
            settings=_qc_settings(onboarding_complete=True),
        )
    )
    calls: list[object] = []

    def _spy(_tracker):
        calls.append(True)

    with patch("personal_dev_tracker.show_onboarding", side_effect=_spy):
        _boot_tracker(tk_root)
    assert calls == []
    assert _wait_for_welcome(tk_root, expect=False) is None


@pytest.mark.parametrize("drop_key", (False, True), ids=("false", "missing"))
def test_onboarding_false_or_missing_shows_welcome_with_entries(tk_root, drop_key: bool):
    settings = _qc_settings(onboarding_complete=False)
    if drop_key:
        settings.pop("onboarding_complete", None)
    _seed_data_file(_minimal_v2_payload(entries=_FAKE_ENTRIES, settings=settings))
    with patch("personal_dev_tracker.show_onboarding", wraps=integral_dialogs.show_onboarding) as wrapped:
        tracker = _boot_tracker(tk_root)
        assert wrapped.called
        welcome = _wait_for_welcome(tk_root, expect=True)
    assert welcome is not None
    welcome.destroy()
    _teardown_tracker_ui(tracker, tk_root)


@pytest.mark.parametrize("action", ("get_started", "close_x", "escape"))
def test_finish_paths_persist_onboarding_and_skip_next_launch(tk_root, action: str):
    _seed_data_file(
        _minimal_v2_payload(
            entries=_FAKE_ENTRIES,
            settings=_qc_settings(onboarding_complete=False),
        )
    )
    tracker = _boot_tracker(tk_root)
    welcome = _wait_for_welcome(tk_root, expect=True)
    assert welcome is not None

    if action == "get_started":
        btn = _find_button(welcome, "Get started")
        assert btn is not None
        btn.invoke()
    elif action == "close_x":
        cmd = welcome.protocol("WM_DELETE_WINDOW")
        assert cmd
        welcome.tk.call(cmd)
    else:
        _invoke_bind(welcome, "<Escape>")
        pump_tk(tk_root, steps=15)

    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Welcome to Integral") is None)
    personal_dev_tracker.wait_for_background_saves_idle(timeout_s=30.0)
    assert _settings_on_disk().get("onboarding_complete") is True

    _teardown_tracker_ui(tracker, tk_root)
    tk_root.destroy()

    tk_root2 = create_tk_root(withdraw=True)
    _boot_tracker(tk_root2)
    assert _wait_for_welcome(tk_root2, expect=False) is None
    tk_root2.destroy()


def test_template_picker_cancel_does_not_finish_welcome(tk_root):
    _seed_data_file(
        _minimal_v2_payload(settings=_qc_settings(onboarding_complete=False))
    )
    tracker = _boot_tracker(tk_root)
    welcome = _wait_for_welcome(tk_root, expect=True)
    assert welcome is not None

    template_btn = _find_button(welcome, "Start with a template…")
    assert template_btn is not None
    template_btn.invoke()
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Apply a template") is not None)
    picker = _find_toplevel(tk_root, "Apply a template")
    assert picker is not None

    _invoke_bind(picker, "<Escape>")
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Apply a template") is None)
    assert _find_toplevel(tk_root, "Welcome to Integral") is not None
    assert _settings_on_disk().get("onboarding_complete") is not True

    picker_btn = _find_button(welcome, "Start with a template…")
    assert picker_btn is not None
    picker_btn.invoke()
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Apply a template") is not None)
    picker = _find_toplevel(tk_root, "Apply a template")
    assert picker is not None
    close_cmd = picker.protocol("WM_DELETE_WINDOW")
    assert close_cmd
    picker.tk.call(close_cmd)
    pump_tk(tk_root, steps=15)
    assert _find_toplevel(tk_root, "Welcome to Integral") is not None
    assert _settings_on_disk().get("onboarding_complete") is not True
    welcome.destroy()
    tracker.root.destroy()


def test_more_welcome_does_not_reset_onboarding_flag(tk_root):
    _seed_data_file(
        _minimal_v2_payload(settings=_qc_settings(onboarding_complete=True))
    )
    tracker = _boot_tracker(tk_root)
    assert _wait_for_welcome(tk_root, expect=False) is None

    tracker.show_welcome()
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Welcome to Integral") is not None)
    welcome = _find_toplevel(tk_root, "Welcome to Integral")
    assert welcome is not None
    _invoke_bind(welcome, "<Escape>")
    pump_tk(tk_root, steps=10)
    assert _settings_on_disk().get("onboarding_complete") is True
    tracker.root.destroy()


def test_save_and_theme_do_not_clear_onboarding_complete(tk_root):
    _seed_data_file(
        _minimal_v2_payload(
            entries=_FAKE_ENTRIES,
            settings=_qc_settings(onboarding_complete=True),
        )
    )
    tracker = _boot_tracker(tk_root)
    tracker.save_data()
    personal_dev_tracker.wait_for_background_saves_idle(timeout_s=30.0)
    assert tracker.settings.get("onboarding_complete") is True

    tracker.toggle_dark_mode()
    pump_tk(tk_root, steps=20)
    assert tracker.settings.get("onboarding_complete") is True
    tracker.root.destroy()


def test_encrypted_journal_finishing_welcome_preserves_entries(tk_root):
    pytest.importorskip("cryptography", reason="cryptography required for vault tests")
    passphrase = "welcome-369-pass"
    payload = _minimal_v2_payload(
        entries=_FAKE_ENTRIES,
        settings=_qc_settings(onboarding_complete=False, encryption_enabled=True),
    )
    data_path = _seed_data_file(payload, encrypted=True, passphrase=passphrase)

    def _unlock(tracker):
        tracker.vault_passphrase = passphrase
        return True

    with patch("personal_dev_tracker.prompt_vault_unlock", side_effect=_unlock):
        tracker = _boot_tracker(tk_root)
    welcome = _wait_for_welcome(tk_root, expect=True)
    assert welcome is not None
    btn = _find_button(welcome, "Get started")
    assert btn is not None
    btn.invoke()
    personal_dev_tracker.wait_for_background_saves_idle(timeout_s=30.0)

    assert is_encrypted_file(data_path)
    reloaded = load_data_file(data_path, passphrase)
    assert reloaded["entries"] == _FAKE_ENTRIES
    assert reloaded["settings"].get("onboarding_complete") is True
    tracker.root.destroy()


def test_category_merge_startup_keeps_onboarding_complete_on_disk(tk_root):
    from tests.test_startup_category_merge_363 import _drift_stored_categories

    _seed_data_file(
        _minimal_v2_payload(
            categories=_drift_stored_categories(),
            entries=_FAKE_ENTRIES,
            settings=_qc_settings(onboarding_complete=True),
        )
    )
    tracker = _boot_tracker(tk_root)
    personal_dev_tracker.wait_for_background_saves_idle(timeout_s=30.0)
    pump_tk(tk_root, steps=20)
    assert json.loads(open(paths.data_file(), encoding="utf-8").read())["settings"].get(
        "onboarding_complete"
    ) is True
    tracker.root.destroy()