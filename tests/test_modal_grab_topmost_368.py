"""Modal grab vs always-on-top modeless panels (#368)."""

from __future__ import annotations

import tkinter as tk

import quick_capture
from tests.conftest import create_tk_root, pump_tk, pump_tk_until
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file
from tests.test_onboarding_welcome_369 import (
    _boot_tracker,
    _find_button,
    _find_toplevel,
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


def _tk_topmost(win: tk.Misc) -> bool:
    return bool(int(win.attributes("-topmost")))


def _topmost_readback_distinguishes(root: tk.Misc) -> bool:
    """True when ``-topmost`` false reads back differently from true (Windows; not all xvfb)."""
    probe = tk.Toplevel(root)
    try:
        probe.attributes("-topmost", True)
        root.update_idletasks()
        root.update()
        probe.attributes("-topmost", False)
        root.update_idletasks()
        root.update()
        return not _tk_topmost(probe)
    finally:
        try:
            probe.destroy()
        except tk.TclError:
            pass


def _assert_qc_topmost(
    tracker,
    root: tk.Misc,
    qc: tk.Misc,
    expected: bool,
    *,
    distinguish: bool,
    timeout_s: float = 3.0,
) -> None:
    from ui_modal_grab import modeless_topmost_effective

    def ready() -> bool:
        try:
            if not qc.winfo_exists():
                return False
        except tk.TclError:
            return False
        logical = modeless_topmost_effective(tracker, qc)
        attr = _tk_topmost(qc)
        if expected:
            if distinguish:
                return logical and attr
            return logical and not getattr(tracker, "_topmost_modeless_suppressed", True)
        if distinguish:
            return (not logical) and (not attr)
        return (not logical) and getattr(tracker, "_topmost_modeless_suppressed", False)

    assert pump_tk_until(root, ready, timeout_s=timeout_s), (
        f"QC topmost expected {expected} "
        f"(attr={_tk_topmost(qc) if qc.winfo_exists() else '?'}, "
        f"logical={modeless_topmost_effective(tracker, qc) if qc.winfo_exists() else '?'}, "
        f"suppressed={getattr(tracker, '_topmost_modeless_suppressed', '?')})"
    )


def _wait_for_quick_capture(
    tracker,
    root: tk.Misc,
    *,
    expect: bool,
    timeout_s: float = 8.0,
) -> tk.Toplevel | None:
    def ready() -> bool:
        qc = _find_toplevel(root, "Quick Capture")
        if expect:
            return qc is not None and qc in getattr(tracker, "_topmost_modeless_windows", set())
        return qc is None

    pump_tk_until(root, ready, timeout_s=timeout_s)
    return _find_toplevel(root, "Quick Capture")


def _settings_with_qc_enabled(**extra) -> dict:
    settings = _qc_settings(onboarding_complete=extra.pop("onboarding_complete", True), **extra)
    settings = quick_capture.apply_quick_capture_settings(settings, {"enabled": True})
    return settings


@pytest.fixture
def topmost_distinguishes(tk_root):
    return _topmost_readback_distinguishes(tk_root)


def test_launch_stack_welcome_grab_drops_quick_capture_topmost(tk_root, topmost_distinguishes):
    _seed_data_file(
        _minimal_v2_payload(
            settings=_settings_with_qc_enabled(onboarding_complete=False),
        )
    )
    tracker = _boot_tracker(tk_root)
    welcome = _wait_for_welcome(tk_root, expect=True)
    qc = _wait_for_quick_capture(tracker, tk_root, expect=True)
    pump_tk(tk_root, steps=15)
    assert welcome is not None
    assert qc is not None

    pump_tk(tk_root, steps=30)
    assert tk_root.grab_current() == welcome
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    welcome.destroy()
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Welcome to Integral") is None)
    pump_tk(tk_root, steps=20)
    assert tk_root.grab_current() is None
    assert _find_toplevel(tk_root, "Quick Capture") is not None
    _assert_qc_topmost(tracker, tk_root, qc, True, distinguish=topmost_distinguishes)

    _teardown_tracker_ui(tracker, tk_root)


def test_quick_capture_plus_domain_log_drops_topmost_while_grab(tk_root, topmost_distinguishes):
    _seed_data_file(_minimal_v2_payload(settings=_settings_with_qc_enabled()))
    tracker = _boot_tracker(tk_root)
    qc = _wait_for_quick_capture(tracker, tk_root, expect=True)
    assert qc is not None
    pump_tk(tk_root, steps=20)

    tracker.open_log_dialog("Body & Presence")
    pump_tk(tk_root, steps=15)
    log = _find_toplevel(tk_root, "Log: Body & Presence")
    assert log is not None
    assert tk_root.grab_current() == log
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    log.destroy()
    pump_tk(tk_root, steps=15)
    assert tk_root.grab_current() is None
    assert qc.winfo_exists()
    _assert_qc_topmost(tracker, tk_root, qc, True, distinguish=topmost_distinguishes)

    _teardown_tracker_ui(tracker, tk_root)


def test_quick_capture_plus_edit_categories_drops_topmost(tk_root, topmost_distinguishes):
    _seed_data_file(_minimal_v2_payload(settings=_settings_with_qc_enabled()))
    tracker = _boot_tracker(tk_root)
    qc = _wait_for_quick_capture(tracker, tk_root, expect=True)
    assert qc is not None

    tracker.show_settings()
    pump_tk(tk_root, steps=15)
    editor = _find_toplevel(tk_root, "Edit Categories")
    assert editor is not None
    assert tk_root.grab_current() == editor
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    editor.destroy()
    pump_tk(tk_root, steps=15)
    assert tk_root.grab_current() is None
    _assert_qc_topmost(tracker, tk_root, qc, True, distinguish=topmost_distinguishes)

    _teardown_tracker_ui(tracker, tk_root)


def test_quick_capture_plus_goto_drops_topmost(tk_root, topmost_distinguishes):
    from goto_ui import open_goto_palette

    _seed_data_file(_minimal_v2_payload(settings=_settings_with_qc_enabled()))
    tracker = _boot_tracker(tk_root)
    qc = _wait_for_quick_capture(tracker, tk_root, expect=True)
    assert qc is not None

    open_goto_palette(tracker)
    pump_tk(tk_root, steps=15)
    goto = _find_toplevel(tk_root, "Go to…")
    assert goto is not None
    assert tk_root.grab_current() == goto
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    goto.destroy()
    pump_tk(tk_root, steps=15)
    _assert_qc_topmost(tracker, tk_root, qc, True, distinguish=topmost_distinguishes)

    _teardown_tracker_ui(tracker, tk_root)


def test_quick_capture_plus_more_menu_drops_topmost(tk_root, topmost_distinguishes):
    from more_menu_ui import toggle_more_menu
    from tkinter import ttk

    _seed_data_file(_minimal_v2_payload(settings=_settings_with_qc_enabled()))
    tracker = _boot_tracker(tk_root)
    qc = _wait_for_quick_capture(tracker, tk_root, expect=True)
    assert qc is not None
    pump_tk(tk_root, steps=20)

    anchor = ttk.Button(tk_root, text="more-anchor")
    anchor.pack()
    pump_tk(tk_root, steps=5)
    toggle_more_menu(tracker, anchor)
    pump_tk(tk_root, steps=15)
    assert tracker._more_menu_popup is not None
    assert tracker._more_menu_popup._had_grab
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    tracker._more_menu_popup.close()
    pump_tk(tk_root, steps=15)
    _assert_qc_topmost(tracker, tk_root, qc, True, distinguish=topmost_distinguishes)

    _teardown_tracker_ui(tracker, tk_root)


def test_nested_welcome_template_picker_restores_topmost_only_after_welcome(tk_root, topmost_distinguishes):
    _seed_data_file(
        _minimal_v2_payload(settings=_settings_with_qc_enabled(onboarding_complete=False))
    )
    tracker = _boot_tracker(tk_root)
    welcome = _wait_for_welcome(tk_root, expect=True)
    qc = _wait_for_quick_capture(tracker, tk_root, expect=True)
    pump_tk(tk_root, steps=15)
    assert welcome is not None and qc is not None
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    template_btn = _find_button(welcome, "Start with a template…")
    assert template_btn is not None
    template_btn.invoke()
    pump_tk_until(tk_root, lambda: _find_toplevel(tk_root, "Apply a template") is not None)
    picker = _find_toplevel(tk_root, "Apply a template")
    assert picker is not None
    assert tk_root.grab_current() == picker
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    picker.destroy()
    pump_tk(tk_root, steps=20)
    assert _find_toplevel(tk_root, "Welcome to Integral") is not None
    assert tk_root.grab_current() == welcome
    _assert_qc_topmost(tracker, tk_root, qc, False, distinguish=topmost_distinguishes)

    welcome.destroy()
    pump_tk(tk_root, steps=20)
    assert tk_root.grab_current() is None
    _assert_qc_topmost(tracker, tk_root, qc, True, distinguish=topmost_distinguishes)

    _teardown_tracker_ui(tracker, tk_root)