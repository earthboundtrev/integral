"""Assistant panel layout, streaming UX, and startup regressions (#239)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import assistant_chat_store as chat_store
import personal_dev_tracker
from assistant_panel import (
    BLOCKED_SUBLINE_TEXT,
    AssistantPanelController,
    install_assistant_panel,
)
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


def test_header_controls_use_compact_labels(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    assert ctrl._ui["new_btn"].cget("text") == "+"
    assert ctrl._ui["more_btn"].cget("text") == "…"
    assert ctrl._ui["close_btn"].cget("text") == "×"
    ctrl.toggle(open=False)


def test_panel_width_and_main_column_at_1200x800(tk_root):
    tk_root.deiconify()
    tk_root.geometry("1200x800")
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    stored_w = chat_store.DEFAULT_PANEL_WIDTH
    ctrl.store.setdefault("panel", {})["width"] = stored_w
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=30)
    tk_root.update_idletasks()
    slot = ctrl._shell_slot
    main = tracker._shell_main_column
    assert slot is not None and main is not None
    assert not ctrl._drawer_mode
    assert int(slot.winfo_width()) == stored_w
    main_right = main.winfo_rootx() + main.winfo_width()
    slot_left = slot.winfo_rootx()
    assert main_right <= slot_left + 2
    ctrl.toggle(open=False)


def test_drawer_unmapped_when_closed_via_escape_close_and_toggle(tk_root):
    from assistant_panel import toggle_assistant_panel

    tk_root.deiconify()
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    tk_root.geometry("900x700")
    ctrl = install_assistant_panel(tracker)
    pump_tk(tk_root, steps=16)
    tk_root.update_idletasks()

    def assert_slot_hidden() -> None:
        pump_tk(tk_root, steps=6)
        slot = ctrl._shell_slot
        assert slot is not None
        assert not slot.winfo_ismapped()

    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=12)
    assert ctrl._drawer_mode
    assert ctrl._shell_slot.winfo_ismapped()

    ctrl._ui["close_btn"].invoke()
    assert not ctrl.store.get("panel", {}).get("open")
    assert_slot_hidden()

    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    ctrl._on_escape()
    assert not ctrl.store.get("panel", {}).get("open")
    assert_slot_hidden()

    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    toggle_assistant_panel(tracker)
    assert not ctrl.store.get("panel", {}).get("open")
    assert_slot_hidden()


def test_header_buttons_inside_panel_at_280px_width(tk_root):
    tk_root.deiconify()
    tk_root.geometry("1200x800")
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    min_w = 280
    ctrl.store.setdefault("panel", {})["width"] = min_w
    ctrl.toggle(open=True)
    if ctrl._shell_slot is not None:
        ctrl._shell_slot.configure(width=min_w)
    ctrl._apply_visibility()
    pump_tk(tk_root, steps=28)
    tk_root.update_idletasks()
    slot = ctrl._shell_slot
    assert slot is not None
    panel_right = slot.winfo_rootx() + slot.winfo_width()
    for key in ("new_btn", "more_btn", "close_btn"):
        btn = ctrl._ui[key]
        assert btn.winfo_width() >= 8, f"{key} width {btn.winfo_width()}"
        btn_right = btn.winfo_rootx() + btn.winfo_width()
        assert btn_right <= panel_right + 2, f"{key} past panel edge"
    ctrl.toggle(open=False)


def test_recovery_start_fresh_button_shows_full_label(tk_root):
    tk_root.deiconify()
    tk_root.geometry("1200x800")
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.store.setdefault("panel", {})["width"] = chat_store.DEFAULT_PANEL_WIDTH
    ctrl.toggle(open=True)
    ctrl._show_chat_recovery_options(tracker.data_path)
    pump_tk(tk_root, steps=24)
    tk_root.update_idletasks()
    fresh = ctrl._ui.get("recovery_start_fresh_btn")
    assert fresh is not None
    assert fresh.cget("text") == "Start fresh…"
    assert fresh.winfo_reqwidth() > 60
    ctrl.toggle(open=False)


def test_streaming_reply_token_count_one_after_each_chunk(tk_root):
    import tkinter as tk

    from assistant_panel import STREAM_REPLY_MARK

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=6)
    transcript = ctrl._ui["transcript"]
    transcript.configure(state=tk.NORMAL, width=12, wrap=tk.WORD)
    user_tag, _ = ctrl._ui.get("tags", ("assistant_user", "assistant_bot"))
    transcript.insert("1.0", "user line\n", (user_tag,))
    transcript.configure(state=tk.DISABLED)
    chunks = [
        "ALPHA",
        "ALPHA BRAVO",
        "ALPHA BRAVO CHARLIE",
        "ALPHA BRAVO CHARLIE DELTA",
    ]
    wrapped = ["ALPHA " * 15, "ALPHA BRAVO " * 15, "ALPHA BRAVO CHARLIE " * 15, "ALPHA BRAVO CHARLIE DELTA " * 15]
    for chunk, wrapped_chunk in zip(chunks, wrapped):
        ctrl._append_streaming_assistant(wrapped_chunk.strip())
        reply = transcript.get(STREAM_REPLY_MARK, "end-1c").strip()
        assert reply == wrapped_chunk.strip()
        assert reply.count("ALPHA") == 15, f"step {chunk!r}: got {reply.count('ALPHA')} ALPHAs"
    ctrl.toggle(open=False)


def test_stop_then_escape_closes_panel_and_enter_can_send(tk_root, monkeypatch):
    monkeypatch.setattr("assistant_panel.ollama_installed", lambda: True)
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    send = ctrl._ui["send_btn"]
    ctrl._busy = True
    ctrl._set_stop_mode()
    ctrl._ui["_stream_partial"] = "stopped text"
    ctrl._stop_stream()
    pump_tk(tk_root, steps=4)
    assert send.cget("text") == "Send"
    assert not ctrl._busy
    ctrl.store.setdefault("panel", {})["open"] = True
    send.focus_set()
    pump_tk(tk_root, steps=2)
    ctrl._on_escape()
    pump_tk(tk_root, steps=4)
    assert not ctrl.store.get("panel", {}).get("open")
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=4)
    started: list[bool] = []

    def fake_start() -> None:
        started.append(True)

    monkeypatch.setattr(ctrl, "_start_stream_turn", fake_start)
    inp = ctrl._ui["input"]
    inp.insert("1.0", "hello again")
    ctrl._send_current_input()
    assert started == [True]
    assert not ctrl._busy


def test_second_stop_after_new_send_releases_busy(tk_root, monkeypatch):
    monkeypatch.setattr("assistant_panel.ollama_installed", lambda: True)
    monkeypatch.setattr("assistant_panel.start_ollama_daemon", lambda *_a, **_k: None)
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=6)
    ctrl._busy = True
    ctrl._set_stop_mode()
    ctrl._stop_stream()
    assert not ctrl._busy
    ctrl._start_stream_turn()
    assert not ctrl._ui.get("_stream_frozen")
    assert not ctrl._ui.get("_stop_controls_released")
    ctrl._stop_stream()
    assert not ctrl._busy
    ctrl.toggle(open=False)


def test_start_fresh_keeps_panel_open_in_store(tk_root, monkeypatch):
    from vault import save_data_file

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    save_data_file(
        tracker.data_path,
        {"entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    ctrl = install_assistant_panel(tracker)
    ctrl.store.setdefault("panel", {})["open"] = True
    ctrl.store["panel"]["width"] = chat_store.DEFAULT_PANEL_WIDTH
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_store,
        "start_fresh_chat_preserving_corrupt",
        lambda *a, **k: chat_store.empty_store(),
    )
    ctrl._show_chat_recovery_options(tracker.data_path)
    fresh = ctrl._ui["recovery_start_fresh_btn"]
    fresh.invoke()
    pump_tk(tk_root, steps=6)
    assert ctrl.store.get("panel", {}).get("open") is True
    ctrl.toggle(open=False)


def test_corrupt_chat_shows_recovery_ui_and_recovery_subline(tk_root, monkeypatch):
    import paths
    from vault import save_data_file

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    journal = tracker.data_path
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=False, passphrase=None)
    chat = paths.assistant_chats_path_for_journal(journal)
    with open(chat, "w", encoding="utf-8") as handle:
        handle.write("{corrupt-chat")
    with open(f"{chat}.bak", "w", encoding="utf-8") as handle:
        handle.write("{bad-bak")
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno",
        lambda *a, **k: False,
    )
    tracker._assistant_panel = None
    ctrl = install_assistant_panel(tracker)
    assert ctrl._chat_saves_blocked
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=10)
    assert ctrl._ui["confirm_host"].winfo_children()
    sub = ctrl._ui["sub_line"].cget("text")
    assert sub == BLOCKED_SUBLINE_TEXT
    assert str(ctrl._ui["send_btn"].cget("state")) == "disabled"
    ctrl.toggle(open=False)


def test_send_disabled_when_chat_saves_blocked(tk_root, monkeypatch):
    monkeypatch.setattr("assistant_panel.ollama_installed", lambda: True)
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    ctrl = install_assistant_panel(tracker)
    ctrl.toggle(open=True)
    pump_tk(tk_root, steps=8)
    chat_store.mark_chat_load_blocked(tracker.data_path)
    ctrl._chat_saves_blocked = True
    ctrl._sync_header_line()
    assert str(ctrl._ui["send_btn"].cget("state")) == "disabled"
    started: list[bool] = []

    def fake_start() -> None:
        started.append(True)

    monkeypatch.setattr(ctrl, "_start_stream_turn", fake_start)
    ctrl._ui["input"].insert("1.0", "blocked send")
    ctrl._send_current_input()
    assert started == []
    ctrl.toggle(open=False)


def test_flush_before_quit_persists_partial_reply(tk_root):
    from vault import save_data_file

    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    save_data_file(
        tracker.data_path,
        {"entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    ctrl = install_assistant_panel(tracker)
    chat_store.append_message(ctrl.store, role="user", content="user-on-quit")
    ctrl.persist()
    ctrl._busy = True
    ctrl._ui["_stream_partial"] = "partial-on-quit"
    ctrl.flush_before_quit()
    reloaded = chat_store.load_store(tracker.data_path, None)
    conv = chat_store.get_active_conversation(reloaded)
    bodies = [m.get("content", "") for m in conv.get("messages") or []]
    assert "user-on-quit" in bodies
    assert any("partial-on-quit" in b for b in bodies)