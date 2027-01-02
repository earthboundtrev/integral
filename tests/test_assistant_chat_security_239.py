"""Security regressions for assistant chat vault, backup, and recovery (#239)."""

from __future__ import annotations

import json
import os
import zipfile
from unittest.mock import MagicMock

import pytest

import assistant_chat_store as chat_store
import backup
import integral_io
import paths
from vault import encrypt_payload, is_encrypted_file, save_data_file

_PASS = "vault-pass-239-security"
_NEW_PASS = "new-vault-pass-239"


def _chat_path(journal: str) -> str:
    return paths.assistant_chats_path_for_journal(journal)


def _seed_store(journal: str, marker: str = "security-chat-marker") -> None:
    store = chat_store.empty_store()
    conv = chat_store.get_active_conversation(store)
    chat_store.append_message(store, role="user", content=marker, conversation_id=conv["id"])
    chat_store.save_store(journal, store, encrypted=False, passphrase=None)


def test_enable_vault_encryption_removes_plaintext_artifacts(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=False, passphrase=None)
    _seed_store(journal)
    chat = _chat_path(journal)
    with open(f"{chat}.bak", "w", encoding="utf-8") as handle:
        json.dump(chat_store.empty_store(), handle)

    chat_store.enable_vault_encryption_for_assistant_chats(journal, _PASS)

    assert is_encrypted_file(chat)
    for artifact in chat_store.iter_chat_artifact_paths(journal):
        if os.path.isfile(artifact):
            assert is_encrypted_file(artifact)


def test_rewrap_passphrase_keeps_history(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {"encryption_enabled": True}}, encrypted=True, passphrase=_PASS)
    _seed_store(journal)
    chat_store.enable_vault_encryption_for_assistant_chats(journal, _PASS)
    marker = "rewrap-marker"
    store = chat_store.load_store(journal, _PASS)
    conv = chat_store.get_active_conversation(store)
    chat_store.append_message(store, role="user", content=marker, conversation_id=conv["id"])
    chat_store.save_store(journal, store, encrypted=True, passphrase=_PASS, rotate_bak=True)

    chat_store.rewrap_assistant_chats_vault_passphrase(journal, _PASS, _NEW_PASS)
    reloaded = chat_store.load_store(journal, _NEW_PASS)
    conv2 = chat_store.get_active_conversation(reloaded)
    msgs = conv2.get("messages") or []
    assert any(marker in m.get("content", "") for m in msgs)
    assert is_encrypted_file(f"{_chat_path(journal)}.bak")


def test_disable_vault_decrypts_chat(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=True, passphrase=_PASS)
    _seed_store(journal)
    chat_store.enable_vault_encryption_for_assistant_chats(journal, _PASS)
    marker = "decrypt-marker"
    store = chat_store.load_store(journal, _PASS)
    conv = chat_store.get_active_conversation(store)
    chat_store.append_message(store, role="user", content=marker, conversation_id=conv["id"])
    chat_store.save_store(journal, store, encrypted=True, passphrase=_PASS)

    chat_store.disable_vault_encryption_for_assistant_chats(journal, _PASS)
    plain = chat_store.load_store(journal, None)
    conv3 = chat_store.get_active_conversation(plain)
    assert any(marker in m.get("content", "") for m in conv3.get("messages") or [])
    assert not is_encrypted_file(_chat_path(journal))
    chat_store.save_store(journal, plain, encrypted=False, passphrase=None)


def test_purge_removes_held_and_bak_copies(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=False, passphrase=None)
    chat = _chat_path(journal)
    _seed_store(journal)
    held = f"{chat}.bak.encrypted-held"
    with open(f"{chat}.bak", "w", encoding="utf-8") as handle:
        json.dump(chat_store.empty_store(), handle)
    with open(held, "w", encoding="utf-8") as handle:
        handle.write("held-copy")

    chat_store.purge_chat_artifacts(journal)
    assert not os.path.isfile(f"{chat}.bak")
    assert not os.path.isfile(held)


def test_corrupt_chat_without_backup_blocks_save(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=False, passphrase=None)
    chat = _chat_path(journal)
    with open(chat, "w", encoding="utf-8") as handle:
        handle.write("{not-valid")
    with open(f"{chat}.bak", "w", encoding="utf-8") as handle:
        handle.write("{also-bad")

    with pytest.raises(chat_store.ChatLoadBlockedError):
        chat_store.load_store(journal, None, on_both_corrupt_prompt=lambda: False)

    assert chat_store.chat_saves_blocked(journal)
    with pytest.raises(chat_store.ChatLoadBlockedError):
        chat_store.save_store(journal, chat_store.empty_store(), encrypted=False, passphrase=None)


def test_import_artifact_path_resolves_chat_destination(tmp_path, monkeypatch):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=False, passphrase=None)
    profile_id = "main"
    monkeypatch.setattr(paths, "data_file", lambda: journal)

    dest = backup._import_artifact_path(
        profile_id,
        paths.ASSISTANT_CHATS_FILE_NAME,
        journal_owner_id=profile_id,
    )
    assert dest == _chat_path(journal)


def test_full_restore_rolls_back_journal_when_chat_install_fails(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {"d": {}}, "settings": {}}, encrypted=False, passphrase=None)
    _seed_store(journal, marker="before-restore")
    creative = tmp_path / "creative"
    creative.mkdir()

    zip_path = tmp_path / "full.zip"
    integral_io.write_full_backup(
        {"entries": {"x": {}}, "settings": {}},
        str(zip_path),
        creative_root=str(creative),
        assistant_chats_path=_chat_path(journal),
    )
    # Encrypt chat member in zip only; vault stays off so install must fail.
    staged = tmp_path / "staged-chat"
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extract(paths.ASSISTANT_CHATS_FILE_NAME, tmp_path)
    raw_chat = tmp_path / paths.ASSISTANT_CHATS_FILE_NAME
    enc = encrypt_payload(json.loads(raw_chat.read_text(encoding="utf-8")), _PASS)
    staged.write_text(json.dumps(enc), encoding="utf-8")
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(zip_path, "r") as zin:
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                payload = zin.read(info.filename)
                if info.filename == paths.ASSISTANT_CHATS_FILE_NAME:
                    payload = staged.read_bytes()
                zout.writestr(info, payload)
    zip_path.write_bytes(buffer.getvalue())

    before_journal = json.loads(open(journal, encoding="utf-8").read())
    with pytest.raises(ValueError, match="vault"):
        integral_io.restore_full_backup(
            str(zip_path),
            journal,
            creative_root=str(creative),
            make_copy=False,
            vault_passphrase=None,
        )
    after_journal = json.loads(open(journal, encoding="utf-8").read())
    assert after_journal == before_journal
    reloaded = chat_store.load_store(journal, None)
    conv = chat_store.get_active_conversation(reloaded)
    assert any("before-restore" in m.get("content", "") for m in conv.get("messages") or [])


def test_symlink_chat_path_refused_on_save_and_export(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=False, passphrase=None)
    real = tmp_path / "real-chats.json"
    real.write_text("{}", encoding="utf-8")
    chat = _chat_path(journal)
    if os.path.lexists(chat):
        os.remove(chat)
    os.symlink(real, chat)

    with pytest.raises(OSError, match="symbolic link"):
        chat_store.save_store(journal, chat_store.empty_store(), encrypted=False, passphrase=None)

    out_zip = tmp_path / "out.zip"
    with pytest.raises(OSError, match="symbolic link"):
        integral_io.write_full_backup(
            {"entries": {}, "settings": {}},
            str(out_zip),
            assistant_chats_path=chat,
        )


def test_assistant_chats_restore_passphrase_uses_backup_when_vault_off(tmp_path):
    from backup_dialog_ui import _assistant_chats_restore_passphrase

    tracker = MagicMock()
    tracker.settings = {"encryption_enabled": False}
    tracker.vault_passphrase = None
    assert _assistant_chats_restore_passphrase(tracker, "twelve-char-backup") == "twelve-char-backup"


def test_encrypted_chat_backup_install_with_backup_passphrase_encrypted_journal(tmp_path):
    journal = str(tmp_path / "data.json")
    save_data_file(
        journal,
        {"entries": {}, "settings": {}},
        encrypted=True,
        passphrase=_PASS,
    )
    marker = "restore-chat-marker"
    backup_store = chat_store.empty_store()
    chat_store.append_message(backup_store, role="user", content=marker)
    staged = tmp_path / "assistant_chats.json"
    save_data_file(str(staged), backup_store, encrypted=True, passphrase=_PASS)
    chat_store.install_chats_from_backup(
        str(staged),
        journal,
        _PASS,
        encrypted=True,
    )
    loaded = chat_store.load_store(journal, _PASS)
    conv = chat_store.get_active_conversation(loaded)
    assert any(marker in m.get("content", "") for m in conv.get("messages") or [])


def test_panel_persist_surfaces_save_errors(tmp_path):
    import assistant_panel

    journal = str(tmp_path / "data.json")
    save_data_file(journal, {"entries": {}, "settings": {}}, encrypted=False, passphrase=None)
    tracker = MagicMock()
    tracker.data_path = journal
    tracker.settings = {"encryption_enabled": False}
    tracker.vault_passphrase = None
    tracker.theme = {}
    panel = assistant_panel.AssistantPanelController(tracker)
    panel.store = chat_store.empty_store()
    panel._ui = {"status_var": MagicMock()}
    chat_store.mark_chat_load_blocked(journal)
    panel.persist()
    panel._ui["status_var"].set.assert_called()