"""Assistant panel layout, streaming UX, and startup regressions (#239)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import assistant_chat_store as chat_store
import personal_dev_tracker
from assistant_panel import AssistantPanelController, install_assistant_panel
from ollama_client import DEFAULT_OLLAMA_HOST, normalize_assistant_settings
from tests.conftest import pump_tk
from vault import save_data_file


@pytest.fixture
def tk_root():
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    yield root
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


def test_assistant_host_read_from_tracker_settings():
    tracker = MagicMock()
    custom_host = "http://192.168.50.10:11434"
    tracker.settings = {"assistant": {"host": custom_host, "model": "llama3.2:3b"}}
    tracker.vault_passphrase = None
    ctrl = AssistantPanelController(tracker)
    assert normalize_assistant_settings(tracker.settings)["host"] == custom_host
    assert DEFAULT_OLLAMA_HOST not in normalize_assistant_settings(tracker.settings)["host"]
    ctrl._encryption_line()


def test_input_uses_narrow_width_and_send_visible(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    inp = ctrl._ui["input"]
    assert int(inp.cget("width")) == 1
    send = ctrl._ui["send_btn"]
    assert send.grid_info().get("column") == 1
    assert inp.grid_info().get("column") == 0
    ctrl.toggle(open=False)


def test_finish_stream_ui_clears_busy_after_stop():
    tracker = MagicMock()
    tracker.settings = {}
    tracker.data_path = "/tmp/unused/data.json"
    ctrl = AssistantPanelController(tracker)
    ctrl._busy = True
    ctrl._stopped = True
    ctrl._ui["_stream_frozen"] = True
    ctrl._ui["send_btn"] = MagicMock()
    ctrl._finish_stream_ui(status=None)
    assert not ctrl._busy
    assert ctrl._ui.get("_stream_frozen") is None


def test_install_restores_saved_open_panel(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    save_data_file(
        tracker.data_path,
        {"entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    store = chat_store.empty_store()
    store.setdefault("panel", {})["open"] = True
    chat_store.save_store(tracker.data_path, store, encrypted=False, passphrase=None)
    tracker._assistant_panel = None
    install_assistant_panel(tracker)
    pump_tk(tk_root, steps=12)
    panel = tracker._assistant_panel
    assert panel.store.get("panel", {}).get("open") is True
    assert panel._shell_slot is not None
    assert panel._panel_frame is not None and panel._panel_frame.winfo_exists()
    panel.toggle(open=False)


def test_header_menu_buttons_exist_when_open(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    header = ctrl._ui["panel_body"].winfo_children()[0]
    children = header.winfo_children()
    assert children
    ctrl._show_delete_all_confirm()
    assert ctrl._ui["confirm_host"].winfo_children()
    ctrl._clear_confirm()
    ctrl.toggle(open=False)