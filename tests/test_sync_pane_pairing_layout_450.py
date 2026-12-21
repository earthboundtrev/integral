"""Sync pane pairing panel layout (#450)."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from unittest.mock import MagicMock

import pytest

import sync_net
import sync_pane_copy as copy
import sync_pairing_store as pairing_store
from sync_pane_ui import mount_sync_pane
from tests.conftest import create_tk_root
from theme import get_theme


def _pump_tk(root: tk.Tk, *, rounds: int = 12) -> None:
    for _ in range(rounds):
        root.update()
        root.update_idletasks()


def _walk_widgets(root: tk.Misc):
    for child in root.winfo_children():
        yield child
        yield from _walk_widgets(child)


def _find_by_text(parent: tk.Misc, text: str):
    for widget in _walk_widgets(parent):
        try:
            if isinstance(widget, (ttk.Label, tk.Label)):
                if widget.cget("text") == text:
                    return widget
            if isinstance(widget, ttk.Button):
                if widget.cget("text") == text:
                    return widget
        except tk.TclError:
            continue
    return None


def _find_label_for_stringvar(parent: tk.Misc, var: tk.StringVar):
    """Match labels bound to a StringVar (portable across Tk hosts)."""
    var_keys = {str(var)}
    if getattr(var, "_name", None):
        var_keys.add(var._name)
    for widget in _walk_widgets(parent):
        if not isinstance(widget, (ttk.Label, tk.Label)):
            continue
        try:
            tv_name = widget.cget("textvariable")
        except tk.TclError:
            continue
        if tv_name in var_keys:
            return widget
    return None


def _content_viewport_px(canvas: tk.Canvas, content: tk.Misc) -> tuple[float, float]:
    canvas.update_idletasks()
    content.update_idletasks()
    bbox = canvas.bbox("all")
    if not bbox:
        return 0.0, 0.0
    content_h = max(bbox[3] - bbox[1], 1)
    view_top_frac, view_bottom_frac = canvas.yview()
    return view_top_frac * content_h, view_bottom_frac * content_h


def _widget_band_in_content(widget: tk.Misc, content: tk.Misc) -> tuple[float, float]:
    widget.update_idletasks()
    top = widget.winfo_rooty() - content.winfo_rooty()
    return top, top + widget.winfo_height()


def _intersects_viewport(widget: tk.Misc, canvas: tk.Canvas, content: tk.Misc) -> bool:
    w_top, w_bottom = _widget_band_in_content(widget, content)
    vis_top, vis_bottom = _content_viewport_px(canvas, content)
    return w_top < vis_bottom and w_bottom > vis_top


@pytest.fixture
def sync_layout_env(tmp_path, monkeypatch, request):
    size = getattr(request, "param", (900, 600))
    width, height = size
    monkeypatch.setenv("INTEGRAL_DATA_DIR", str(tmp_path))
    passphrase = "test-vault-passphrase-450"
    pairing_store.unpair_all(passphrase)

    # Mapped window so the scroll canvas gets a real viewport (withdrawn roots collapse to ~1px).
    root = create_tk_root(withdraw=False)
    root.geometry(f"{width}x{height}")
    parent = ttk.Frame(root)
    parent.pack(fill=tk.BOTH, expand=True)

    tracker = MagicMock()
    tracker.root = root
    tracker.theme = get_theme(False)
    tracker.settings = {"encryption_enabled": True}
    tracker.sync_conflicts = {"items": []}
    tracker.sync_state = None
    tracker.data_path = str(tmp_path / "data.json")
    tracker.vault_passphrase = passphrase
    tracker._journal_load_complete = True
    tracker._shell_content_mode = "today"
    tracker._content_pane = parent
    tracker._dashboard_ready = True
    tracker._content_build_busy = None
    tracker.ensure_status_banner = MagicMock(return_value=MagicMock())
    tracker.show_backup = MagicMock()
    tracker.load_data = MagicMock()
    tracker.save_data = MagicMock()

    listener = sync_net.shared_listener()
    fake_status = sync_net.ListenerStatus(
        invite_string="integral-pairing-layout-test-invite",
        listener_active=True,
        bind_host="127.0.0.1",
        port=50450,
    )
    monkeypatch.setattr(listener, "start_pairing", MagicMock(return_value=fake_status))
    monkeypatch.setattr(listener, "seconds_remaining", MagicMock(return_value=90))

    root.update_idletasks()
    yield {
        "tracker": tracker,
        "parent": parent,
        "root": root,
        "size": size,
        "listener": listener,
    }
    listener.stop()
    sync_net.set_sync_payload_handler(None)
    root.destroy()


@pytest.mark.parametrize("sync_layout_env", [(900, 600), (1200, 800)], indirect=True)
def test_connect_panel_visible_without_manual_scroll(sync_layout_env):
    tracker = sync_layout_env["tracker"]
    parent = sync_layout_env["parent"]
    root = sync_layout_env["root"]

    pane_state = mount_sync_pane(parent, tracker)
    canvas = pane_state["scroll_canvas"]
    content = pane_state["scroll_content"]
    pairing = pane_state["pairing_state"]
    pairing["start_pairing"]()

    _pump_tk(root)

    title = _find_by_text(parent, copy.PAIRING_CONNECT_TITLE)
    code_label = _find_by_text(parent, copy.PAIRING_FALLBACK_LABEL)
    assert title is not None
    assert code_label is not None
    assert _intersects_viewport(title, canvas, content)
    assert _intersects_viewport(code_label, canvas, content)
    assert _find_by_text(parent, copy.PAIRING_STEP_CODE) is not None
    assert (
        _find_by_text(parent, "[ QR code — use the long string below if you can't scan ]")
        is None
    )


@pytest.mark.parametrize("sync_layout_env", [(900, 600), (1200, 800)], indirect=True)
def test_confirm_panel_visible_without_manual_scroll(sync_layout_env):
    tracker = sync_layout_env["tracker"]
    parent = sync_layout_env["parent"]
    root = sync_layout_env["root"]
    listener = sync_layout_env["listener"]

    pane_state = mount_sync_pane(parent, tracker)
    canvas = pane_state["scroll_canvas"]
    content = pane_state["scroll_content"]

    pending = sync_net.PendingPairing(
        device_id="phone-layout-450",
        display_name="Layout Test Phone",
        cert_pem="",
        cert_fingerprint="deadbeef",
        match_code="4500-0450",
    )
    assert listener._on_pending_confirm is not None  # noqa: SLF001
    listener._on_pending_confirm(pending)  # noqa: SLF001

    _pump_tk(root)

    title = _find_by_text(parent, copy.PAIRING_CONFIRM_TITLE)
    yes_btn = _find_by_text(parent, copy.PAIRING_CONFIRM_YES)
    match_lbl = _find_by_text(parent, pending.match_code)
    assert title is not None
    assert yes_btn is not None
    assert match_lbl is not None
    assert _intersects_viewport(title, canvas, content)
    assert _intersects_viewport(match_lbl, canvas, content)
    assert _intersects_viewport(yes_btn, canvas, content)


@pytest.mark.parametrize("sync_layout_env", [(900, 600)], indirect=True)
def test_pairing_panel_not_below_listener_and_cancel(sync_layout_env):
    tracker = sync_layout_env["tracker"]
    parent = sync_layout_env["parent"]
    root = sync_layout_env["root"]

    pane_state = mount_sync_pane(parent, tracker)
    pairing = pane_state["pairing_state"]
    pairing["start_pairing"]()

    _pump_tk(root)

    title = _find_by_text(parent, copy.PAIRING_CONNECT_TITLE)
    listener_lbl = _find_label_for_stringvar(parent, pane_state["listener_var"])
    cancel_btn = _find_by_text(parent, "Cancel")
    assert title is not None
    assert listener_lbl is not None
    assert pane_state["listener_var"].get() == copy.LISTENER_QUIET_LINE
    assert cancel_btn is not None

    title_top, _ = _widget_band_in_content(title, pane_state["scroll_content"])
    listener_top, _ = _widget_band_in_content(listener_lbl, pane_state["scroll_content"])
    cancel_top, _ = _widget_band_in_content(cancel_btn, pane_state["scroll_content"])
    assert title_top < listener_top
    assert title_top < cancel_top