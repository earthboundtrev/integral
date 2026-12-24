"""Sync pane pairing / paired UI polish (#458)."""

from __future__ import annotations

import re

import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont
from unittest.mock import MagicMock

import pytest

import sync_net
import sync_pane_copy as copy
import sync_pairing_store as pairing_store
from sync_pane_ui import mount_sync_pane
from tests.conftest import create_tk_root, pump_tk
from theme import get_theme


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


def _configured_font_size_weight(font_spec) -> tuple[int, str]:
    """Configured point size and weight — not X11/Tk9 bitmap fallback metrics."""
    spec_text = str(font_spec)
    weight = "bold" if "bold" in spec_text.lower() else "normal"
    match = re.search(r"\s(\d{2,})\s", f" {spec_text} ")
    configured = int(match.group(1)) if match else None

    font_obj: tkfont.Font | None = None
    if isinstance(font_spec, tkfont.Font):
        font_obj = font_spec
    else:
        try:
            font_obj = tkfont.Font(font=font_spec)
        except RuntimeError:
            font_obj = None

    if font_obj is not None:
        resolved_size = int(font_obj.cget("size"))
        if weight != "bold":
            weight = font_obj.cget("weight")
        if configured is not None:
            if configured >= 20 and resolved_size < configured - 6:
                return configured, "bold" if "bold" in spec_text.lower() else weight
            return max(resolved_size, configured), weight
        return resolved_size, weight

    assert configured is not None, f"cannot parse font spec: {spec_text!r}"
    return configured, weight


def _count_labels_containing(parent: tk.Misc, fragment: str) -> int:
    count = 0
    for widget in _walk_widgets(parent):
        if not isinstance(widget, (ttk.Label, tk.Label)):
            continue
        try:
            text = widget.cget("text")
        except tk.TclError:
            continue
        if fragment in (text or ""):
            count += 1
    return count


def _fake_peer(passphrase: str, *, name: str = "Example Pixel (fake)") -> pairing_store.PairedPeer:
    cert_pem, _key_pem = pairing_store._generate_tls_identity()  # noqa: SLF001
    fp = pairing_store.cert_fingerprint_hex(cert_pem)
    return pairing_store.pin_peer(
        device_id="45800000-0000-0000-0000-000000000458",
        display_name=name,
        cert_pem=cert_pem,
        cert_fingerprint=fp,
    )


@pytest.fixture
def sync_pane_env(tmp_path, monkeypatch):
    monkeypatch.setenv("INTEGRAL_DATA_DIR", str(tmp_path))
    passphrase = "test-vault-passphrase-458"
    pairing_store.unpair_all(passphrase)

    root = create_tk_root()
    root.geometry("900x600")
    parent = ttk.Frame(root)
    parent.pack(fill=tk.BOTH, expand=True)
    tracker = MagicMock()
    tracker.root = root
    tracker.theme = get_theme(False)
    tracker.settings = {"encryption_enabled": True}
    tracker.sync_conflicts = {"items": []}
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
    root.update_idletasks()
    yield tracker, parent, root, passphrase
    sync_net.shared_listener().stop()
    pairing_store.unpair_all(passphrase)
    root.destroy()


def test_configured_font_size_weight_prefers_spec_over_bitmap_fallback():
    """Tk 9 can resolve fixed fonts to ~9pt while the label spec still names 26pt."""
    size, weight = _configured_font_size_weight("{Segoe UI} 26 bold")
    assert size == 26
    assert weight == "bold"


def test_unpair_link_hidden_when_not_paired(sync_pane_env):
    tracker, parent, root, _passphrase = sync_pane_env
    mount_sync_pane(parent, tracker)
    root.update_idletasks()
    unpair_link = _find_by_text(parent, copy.UNPAIR_THIS_PHONE_LABEL)
    assert unpair_link is not None
    assert not unpair_link.winfo_ismapped()


def test_pairing_panel_text_code_no_qr_placeholder(sync_pane_env, monkeypatch):
    tracker, parent, root, _passphrase = sync_pane_env
    listener = sync_net.shared_listener()
    fake_status = sync_net.ListenerStatus(
        invite_string="integral-pair-invite-458",
        listener_active=True,
        bind_host="127.0.0.1",
        port=50458,
    )
    monkeypatch.setattr(listener, "start_pairing", MagicMock(return_value=fake_status))
    monkeypatch.setattr(listener, "seconds_remaining", MagicMock(return_value=120))

    state = mount_sync_pane(parent, tracker)
    state["pairing_state"]["start_pairing"]()
    root.update_idletasks()

    assert _find_by_text(parent, copy.PAIRING_STEP_CODE) is not None
    assert (
        _find_by_text(parent, "[ QR code — use the long string below if you can't scan ]") is None
    )
    assert _find_by_text(parent, copy.PAIRING_FALLBACK_LABEL) is not None


def test_paired_phone_listed_once_with_unpair_link(sync_pane_env, monkeypatch):
    tracker, parent, root, passphrase = sync_pane_env
    peer = _fake_peer(passphrase)
    short_fp = pairing_store.format_short_fingerprint(peer.cert_fingerprint)

    mount_sync_pane(parent, tracker)
    root.update_idletasks()

    assert _find_by_text(parent, "Unpair all") is None
    assert _find_by_text(parent, "Unpair") is None
    unpair_link = _find_by_text(parent, copy.UNPAIR_THIS_PHONE_LABEL)
    assert unpair_link is not None
    assert unpair_link.winfo_ismapped()
    assert _count_labels_containing(parent, peer.display_name) == 1
    assert _count_labels_containing(parent, short_fp) == 1
    assert _find_by_text(parent, f"Phone: {peer.display_name}") is not None

    monkeypatch.setattr(
        "sync_pane_pairing_ui.messagebox.askyesno",
        lambda *_a, **_k: True,
    )
    unpair_link.event_generate("<Button-1>")
    pump_tk(root)
    assert not pairing_store.list_paired_peers()
    assert not unpair_link.winfo_ismapped()


def test_confirm_match_code_uses_large_font(sync_pane_env):
    tracker, parent, root, _passphrase = sync_pane_env
    listener = sync_net.shared_listener()
    pane_state = mount_sync_pane(parent, tracker)

    pending = sync_net.PendingPairing(
        device_id="phone-458",
        display_name="Match Code Phone",
        cert_pem="",
        cert_fingerprint="cafebabe",
        match_code="4584-5845",
    )
    assert listener._on_pending_confirm is not None  # noqa: SLF001
    listener._on_pending_confirm(pending)  # noqa: SLF001
    pump_tk(root, steps=40)

    assert _find_by_text(parent, copy.PAIRING_CONFIRM_TITLE) is not None
    match_lbl = _find_by_text(parent, pending.match_code)
    if match_lbl is None:
        for widget in _walk_widgets(parent):
            if not isinstance(widget, tk.Label):
                continue
            try:
                var_name = widget.cget("textvariable")
            except tk.TclError:
                continue
            if not var_name:
                continue
            value = str(root.tk.globalgetvar(var_name))
            if value == pending.match_code:
                match_lbl = widget
                break
    assert match_lbl is not None
    assert isinstance(match_lbl, tk.Label)
    pairing_state = pane_state.get("pairing_state") or {}
    min_size = int(pairing_state.get("pairing_code_font_size", 26))
    match_font = pairing_state.get("pairing_code_font")
    if match_font is not None:
        font_used = match_lbl.cget("font")
        assert str(font_used) == match_font.name
        expected_size, expected_weight = _configured_font_size_weight(match_font)
    else:
        expected_size, expected_weight = _configured_font_size_weight(match_lbl.cget("font"))
    assert expected_weight == "bold"
    assert expected_size >= 20
    assert expected_size >= min_size - 6