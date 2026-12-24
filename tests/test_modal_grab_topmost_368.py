"""Modal grab vs always-on-top modeless panels (#368)."""

from __future__ import annotations

import tkinter as tk

import integral_dialogs
import personal_dev_tracker
import quick_capture
from tests.conftest import create_tk_root, pump_tk, pump_tk_until
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file
from tests.test_onboarding_welcome_369 import (
    _boot_tracker,
    _find_button,
    _find_toplevel,
    _iter_toplevels,
    _qc_settings,
    _teardown_tracker_ui,
    _wait_for_welcome,
)

import pytest

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")


@pytest.fixture
def tk_root():
    root = create_tk_root(withdraw=True)
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def _qc_topmost_active(tracker, win: tk.Misc) -> bool:
    from ui_modal_grab import modeless_topmost_effective

    return modeless_topmost_effective(tracker, win)


def _wait_for_quick_capture(root: tk.Misc, *, expect: bool, timeout_s: float = 8.0) -> tk.Toplevel | None:
    def ready() -> bool:
        found = _find_toplevel(root, "Quick Capture") is not None
        return found if expect else not found

    pump_tk_until(root, ready, timeout_s=timeout_s)
    return _find_toplevel(root, "Quick Capture")


def _settings_with_qc_enabled(**extra) -> dict:
    settings = _qc_settings(onboarding_complete=extra.pop("onboarding_complete", True), **extra)
    settings = quick_capture.apply_quick_capture_settings(settings, {"enabled": True})
    return settings


def test_launch_stack_welcome_grab_drops_quick_capture_topmost(tk_root):
    _seed_data_file(
        _minimal_v2_payload(
            settings=_settings_with_qc_enabled(onboarding_complete=False),
        )
    )
    tracker = _boot_tracker(tk_root)
    welcome = _wait_for_welcome(tk_root, expect=True)
    qc = _wait_for_quick_capture(tk_root, expect=True)
    assert welcome is not None
    assert qc is not None

    pump_tk(tk_root, steps=30)
    assert tk_root.grab_current() == welcome
    assert not _qc_topmost_active(tracker, qc)

    welcome.destroy()
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Welcome to Integral") is None)
    pump_tk(tk_root, steps=20)
    assert tk_root.grab_current() is None
    assert _find_toplevel(tk_root, "Quick Capture") is not None
    assert _qc_topmost_active(tracker, qc)

    _teardown_tracker_ui(tracker, tk_root)


def test_quick_capture_plus_domain_log_drops_topmost_while_grab(tk_root):
    _seed_data_file(_minimal_v2_payload(settings=_settings_with_qc_enabled()))
    tracker = _boot_tracker(tk_root)
    qc = _wait_for_quick_capture(tk_root, expect=True)
    assert qc is not None
    pump_tk(tk_root, steps=20)
    assert _qc_topmost_active(tracker, qc)

    tracker.open_log_dialog("Body & Presence")
    pump_tk(tk_root, steps=15)
    log = _find_toplevel(tk_root, "Log: Body & Presence")
    assert log is not None
    assert tk_root.grab_current() == log
    assert not _qc_topmost_active(tracker, qc)

    log.destroy()
    pump_tk(tk_root, steps=15)
    assert tk_root.grab_current() is None
    assert qc.winfo_exists()
    assert _qc_topmost_active(tracker, qc)

    _teardown_tracker_ui(tracker, tk_root)


def test_quick_capture_plus_edit_categories_drops_topmost(tk_root):
    _seed_data_file(_minimal_v2_payload(settings=_settings_with_qc_enabled()))
    tracker = _boot_tracker(tk_root)
    qc = _wait_for_quick_capture(tk_root, expect=True)
    assert qc is not None
    pump_tk(tk_root, steps=20)

    tracker.show_settings()
    pump_tk(tk_root, steps=15)
    editor = _find_toplevel(tk_root, "Edit Categories")
    assert editor is not None
    assert tk_root.grab_current() == editor
    assert not _qc_topmost_active(tracker, qc)

    editor.destroy()
    pump_tk(tk_root, steps=15)
    assert tk_root.grab_current() is None
    assert _qc_topmost_active(tracker, qc)

    _teardown_tracker_ui(tracker, tk_root)


def test_nested_welcome_template_picker_restores_topmost_only_after_welcome(tk_root):
    _seed_data_file(
        _minimal_v2_payload(settings=_settings_with_qc_enabled(onboarding_complete=False))
    )
    tracker = _boot_tracker(tk_root)
    welcome = _wait_for_welcome(tk_root, expect=True)
    qc = _wait_for_quick_capture(tk_root, expect=True)
    assert welcome is not None and qc is not None
    assert not _qc_topmost_active(tracker, qc)

    template_btn = _find_button(welcome, "Start with a template…")
    assert template_btn is not None
    template_btn.invoke()
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Apply a template") is not None)
    picker = _find_toplevel(tk_root, "Apply a template")
    assert picker is not None
    assert tk_root.grab_current() == picker
    assert not _qc_topmost_active(tracker, qc)

    picker.destroy()
    pump_tk(tk_root, steps=20)
    assert _find_toplevel(tk_root, "Welcome to Integral") is not None
    assert tk_root.grab_current() == welcome
    assert not _qc_topmost_active(tracker, qc)

    welcome.destroy()
    pump_tk(tk_root, steps=20)
    assert tk_root.grab_current() is None
    assert _qc_topmost_active(tracker, qc)

    _teardown_tracker_ui(tracker, tk_root)