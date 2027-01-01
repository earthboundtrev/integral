"""Regression tests for docked Assistant chat (#239)."""

from __future__ import annotations

import json
import logging
import os
import zipfile
from unittest.mock import MagicMock, patch

import tkinter as tk

import pytest

import assistant_chat_store as chat_store
import backup
import paths
import personal_dev_tracker
from tests.conftest import await_flush_save, create_tk_root, join_named_daemon_threads, pump_tk
from tests.ollama_socket_abort_test_util import teardown_ollama_socket_abort_module

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")


@pytest.fixture(scope="module", autouse=True)
def _assistant_chat_module_ollama_teardown():
    yield
    teardown_ollama_socket_abort_module()

_MARKER = "unique-assistant-marker-239-xyzzy"


@pytest.fixture
def tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def _teardown_panel(panel, tk_root, *, pump_steps: int = 40) -> None:
    pump_tk(tk_root, steps=pump_steps)
    join_named_daemon_threads(timeout=8.0)
    teardown_ollama_socket_abort_module()
    panel.destroy()


def _save_chats(tracker, store: dict, *, encrypted: bool = False, passphrase: str | None = None) -> None:
    tracker.settings["encryption_enabled"] = encrypted
    if encrypted:
        tracker.vault_passphrase = passphrase or "test-pass"
    chat_store.save_store(
        tracker.data_path,
        store,
        encrypted=encrypted,
        passphrase=tracker.vault_passphrase,
    )


def test_second_turn_includes_first_exchange():
    store = chat_store.empty_store()
    conv_id = chat_store.get_active_conversation(store)["id"]
    chat_store.append_message(store, role="user", content="first", conversation_id=conv_id)
    chat_store.append_message(store, role="assistant", content="reply-one", conversation_id=conv_id)
    chat_store.append_message(store, role="user", content="second", conversation_id=conv_id)
    msgs = chat_store.model_messages_for_conversation(store, conv_id)
    assert msgs[0]["content"] == "first"
    assert msgs[-1]["content"] == "second"


def test_model_messages_capped_at_twenty():
    store = chat_store.empty_store()
    conv_id = chat_store.get_active_conversation(store)["id"]
    for i in range(25):
        chat_store.append_message(store, role="user", content=f"u{i}", conversation_id=conv_id)
        chat_store.append_message(store, role="assistant", content=f"a{i}", conversation_id=conv_id)
    msgs = chat_store.model_messages_for_conversation(store, conv_id)
    assert len(msgs) == 20
    assert msgs[0]["content"] == "u15"
    assert msgs[-1]["content"] == "a24"


def test_history_save_reload_plain(tk_root, monkeypatch):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    store = chat_store.empty_store()
    chat_store.append_message(store, role="user", content="hello")
    chat_store.append_message(store, role="assistant", content="hi back")
    _save_chats(tracker, store)
    reloaded = chat_store.load_store(tracker.data_path, None)
    conv = chat_store.get_active_conversation(reloaded)
    assert [m["content"] for m in conv["messages"]] == ["hello", "hi back"]


def test_encrypted_marker_not_on_disk(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    passphrase = "vault-pass-239"
    store = chat_store.empty_store()
    chat_store.append_message(store, role="user", content=_MARKER)
    _save_chats(tracker, store, encrypted=True, passphrase=passphrase)
    data_dir = os.path.dirname(paths.assistant_chats_file())
    hits = chat_store.scan_data_dir_for_plaintext_marker(data_dir, _MARKER)
    assert hits == []


def test_delete_conversation_removes_marker_from_live_and_bak(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    store = chat_store.empty_store()
    conv_id = chat_store.get_active_conversation(store)["id"]
    chat_store.append_message(store, role="user", content=_MARKER, conversation_id=conv_id)
    _save_chats(tracker, store)
    path = paths.assistant_chats_file()
    _save_chats(tracker, store)  # rotate .bak
    chat_store.delete_conversation(store, conv_id)
    assert conv_id not in store.get("conversations", {})
    chat_store.save_store(
        tracker.data_path,
        store,
        encrypted=False,
        passphrase=None,
        rotate_bak=True,
    )
    data_dir = os.path.dirname(path)
    assert _MARKER not in open(path, encoding="utf-8").read()
    bak = f"{path}.bak"
    if os.path.isfile(bak):
        assert _MARKER not in open(bak, encoding="utf-8").read()
    assert chat_store.scan_data_dir_for_plaintext_marker(data_dir, _MARKER) == []


def test_delete_all_clears_live_and_artifacts(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    store = chat_store.empty_store()
    chat_store.append_message(store, role="user", content=_MARKER)
    _save_chats(tracker, store)
    _save_chats(tracker, store)
    chat_store.delete_all_conversations(store)
    _save_chats(tracker, store)
    chat_store.purge_chat_artifacts(tracker.data_path)
    path = paths.assistant_chats_file()
    if os.path.isfile(path):
        assert _MARKER not in open(path, encoding="utf-8").read()
    assert store["conversations"] == {}


def test_new_chat_does_not_remove_old_conversation(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    store = chat_store.empty_store()
    first_id = chat_store.get_active_conversation(store)["id"]
    chat_store.append_message(store, role="user", content="keep-me")
    new_id = chat_store.start_new_conversation(store)
    assert new_id != first_id
    assert first_id in store["conversations"]
    assert store["conversations"][first_id]["messages"][0]["content"] == "keep-me"


def test_restore_reapplies_deletions(tk_root, tmp_path):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    live = chat_store.empty_store()
    cid = chat_store.get_active_conversation(live)["id"]
    chat_store.append_message(live, role="user", content="gone", conversation_id=cid)
    chat_store.delete_conversation(live, cid)
    _save_chats(tracker, live)

    backup_store = chat_store.empty_store()
    backup_store["conversations"][cid] = {
        "id": cid,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "messages": [
            {
                "id": "msg1",
                "role": "user",
                "content": "gone",
                "created_at": "2026-01-01T00:00:00",
            }
        ],
    }
    backup_store["active_conversation_id"] = cid
    staged = tmp_path / "assistant_chats.json"
    staged.write_text(json.dumps(backup_store), encoding="utf-8")
    chat_store.install_chats_from_backup(
        str(staged),
        tracker.data_path,
        None,
        encrypted=False,
    )
    merged = chat_store.load_store(tracker.data_path, None)
    assert cid not in merged.get("conversations", {})


def test_export_exclude_assistant_chats(tk_root, tmp_path):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    store = chat_store.empty_store()
    chat_store.append_message(store, role="user", content=_MARKER)
    _save_chats(tracker, store)
    dest = tmp_path / "backup.zip"
    backup.export_backup(str(dest), include_assistant_chats=False)
    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
        assert not any("assistant_chats.json" in n for n in names)


def test_assistant_chat_not_logged_at_info(caplog, tk_root):
    caplog.set_level(logging.INFO)
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    from assistant_panel import install_assistant_panel

    panel = install_assistant_panel(tracker)
    secret = "assistant-secret-log-check-239"
    with patch("assistant_panel.ollama_installed", return_value=True):
        with patch("assistant_panel.get_ollama_client", return_value=MagicMock()):
            with patch("assistant_panel.ensure_remote_host_confirmed"):
                with patch(
                    "assistant_panel.ollama_chat",
                    return_value={"message": {"content": "ok"}},
                ):
                    panel._begin_user_message(secret)
                    _teardown_panel(panel, tk_root)
    combined = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.INFO)
    assert secret not in combined


def test_stop_mid_stream_keeps_partial(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    from assistant_panel import install_assistant_panel

    panel = install_assistant_panel(tracker)
    panel.ensure_mounted()

    chunks = ["part "]

    def slow_chat(*_args, **kwargs):
        on_chunk = kwargs.get("on_chunk")
        if on_chunk:
            on_chunk("partial")
        import time

        time.sleep(0.05)
        return {"message": {"content": "full"}}

    with patch("assistant_panel.ollama_installed", return_value=True):
        with patch("assistant_panel.get_ollama_client", return_value=MagicMock()):
            with patch("assistant_panel.ensure_remote_host_confirmed"):
                with patch("assistant_panel.ollama_chat", side_effect=slow_chat):
                    panel._begin_user_message("question")
                    pump_tk(tk_root, steps=5)
                    panel._ui["_stream_partial"] = "partial"
                    panel._stop_stream()
                    _teardown_panel(panel, tk_root, pump_steps=30)
    conv = chat_store.get_active_conversation(panel.store)
    bodies = [m["content"] for m in conv["messages"]]
    assert "question" in bodies
    assert any("partial" in b for b in bodies)


def test_esc_stops_before_close(tk_root):
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    from assistant_panel import install_assistant_panel

    panel = install_assistant_panel(tracker)
    panel.store.setdefault("panel", {})["open"] = True
    panel.ensure_mounted()
    panel._busy = True
    panel._on_escape()
    assert panel._stopped is True
    assert panel.store["panel"]["open"] is True
    panel._busy = False
    panel._on_escape()
    assert panel.store["panel"]["open"] is False
    panel.destroy()