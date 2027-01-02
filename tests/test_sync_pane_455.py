"""Sync pane button states when peers already paired (#455)."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from unittest.mock import MagicMock

import pytest

import sync_pane_copy as copy
import sync_pairing_store as pairing_store
from sync_pane_ui import mount_sync_pane
from tests.conftest import create_tk_root
from theme import get_theme


def _walk_widgets(root: tk.Misc):
    for child in root.winfo_children():
        yield child
        yield from _walk_widgets(child)


def _find_button(parent: tk.Misc, text: str) -> ttk.Button | None:
    for widget in _walk_widgets(parent):
        if isinstance(widget, ttk.Button) and widget.cget("text") == text:
            return widget
    return None


def _fake_peer(passphrase: str) -> pairing_store.PairedPeer:
    cert_pem, _key_pem = pairing_store._generate_tls_identity()  # noqa: SLF001
    fp = pairing_store.cert_fingerprint_hex(cert_pem)
    return pairing_store.pin_peer(
        device_id="45500000-0000-0000-0000-000000000001",
        display_name="Example Pixel (fake)",
        cert_pem=cert_pem,
        cert_fingerprint=fp,
    )


@pytest.fixture
def sync_pane_env(tmp_path, monkeypatch):
    monkeypatch.setenv("INTEGRAL_DATA_DIR", str(tmp_path))
    passphrase = "test-vault-passphrase"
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
    pairing_store.unpair_all(passphrase)
    root.destroy()


def test_mount_with_paired_peer_enables_sync_now(sync_pane_env):
    tracker, parent, _root, passphrase = sync_pane_env
    _fake_peer(passphrase)
    state = mount_sync_pane(parent, tracker)
    sync_now = state["widgets"]["sync_now_btn"]
    connect = _find_button(parent, copy.CONNECT_PHONE_LABEL)
    assert connect is not None
    assert str(sync_now["state"]) == str(tk.NORMAL)
    assert str(connect["state"]) == str(tk.DISABLED)


def test_mount_without_peers_disables_sync_now_enables_connect(sync_pane_env):
    tracker, parent, _root, _passphrase = sync_pane_env
    state = mount_sync_pane(parent, tracker)
    sync_now = state["widgets"]["sync_now_btn"]
    connect = _find_button(parent, copy.CONNECT_PHONE_LABEL)
    assert connect is not None
    assert str(sync_now["state"]) == str(tk.DISABLED)
    assert str(connect["state"]) == str(tk.NORMAL)


def test_refresh_after_pair_and_unpair_updates_buttons(sync_pane_env):
    tracker, parent, _root, passphrase = sync_pane_env
    state = mount_sync_pane(parent, tracker)
    sync_now = state["widgets"]["sync_now_btn"]
    connect = _find_button(parent, copy.CONNECT_PHONE_LABEL)
    refresh = (state.get("pairing_state") or {}).get("refresh")
    assert callable(refresh)

    _fake_peer(passphrase)
    refresh()
    assert str(sync_now["state"]) == str(tk.NORMAL)
    assert str(connect["state"]) == str(tk.DISABLED)

    peers = pairing_store.list_paired_peers()
    assert len(peers) == 1
    pairing_store.unpair_peer(peers[0].device_id)
    refresh()
    assert str(sync_now["state"]) == str(tk.DISABLED)
    assert str(connect["state"]) == str(tk.NORMAL)