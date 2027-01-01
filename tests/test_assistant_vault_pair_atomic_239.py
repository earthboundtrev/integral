"""All-or-nothing journal + assistant chat vault steps (#239)."""

from __future__ import annotations

import json
import os

import pytest

import assistant_chat_store as chat_store
from vault import is_encrypted_file, load_data_file, save_data_file

_OLD = "old-pair-pass-239"
_NEW = "new-pair-pass-239"
_JMARK = "journal-pair-marker-239"
_CMARK = "chat-pair-marker-239"
_FAULT_ENV = chat_store._VAULT_FAULT_ENV


def _journal(tmp_path) -> str:
    return str(tmp_path / "data.json")


def _chat(journal: str) -> str:
    from paths import assistant_chats_path_for_journal

    return assistant_chats_path_for_journal(journal)


def _seed_plain_pair(journal: str) -> None:
    save_data_file(
        journal,
        {"entries": {_JMARK: {}}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    store = chat_store.empty_store()
    conv = chat_store.get_active_conversation(store)
    chat_store.append_message(store, role="user", content=_CMARK, conversation_id=conv["id"])
    chat_store.save_store(journal, store, encrypted=False, passphrase=None)


def _seed_encrypted_pair(journal: str, passphrase: str) -> None:
    save_data_file(
        journal,
        {"entries": {_JMARK: {}}, "settings": {"encryption_enabled": True}},
        encrypted=True,
        passphrase=passphrase,
    )
    store = chat_store.empty_store()
    conv = chat_store.get_active_conversation(store)
    chat_store.append_message(store, role="user", content=_CMARK, conversation_id=conv["id"])
    chat_store.save_store(
        journal,
        store,
        encrypted=True,
        passphrase=passphrase,
        rotate_bak=True,
    )


def _assert_pair_plaintext_readable(journal: str) -> None:
    assert not is_encrypted_file(journal)
    chat = _chat(journal)
    assert not os.path.isfile(chat) or not is_encrypted_file(chat)
    assert chat_store.journal_and_chat_vault_states_match(journal)
    data = load_data_file(journal, None)
    assert _JMARK in data.get("entries", {})
    if os.path.isfile(chat):
        store = chat_store.load_store(journal, None)
        conv = chat_store.get_active_conversation(store)
        assert any(_CMARK in m.get("content", "") for m in conv.get("messages") or [])


def _assert_pair_encrypted_readable(journal: str, passphrase: str) -> None:
    assert is_encrypted_file(journal)
    chat = _chat(journal)
    assert os.path.isfile(chat) and is_encrypted_file(chat)
    assert not chat_store.assistant_has_plaintext_artifacts(journal)
    assert chat_store.journal_and_chat_vault_states_match(journal)
    data = load_data_file(journal, passphrase)
    assert _JMARK in data.get("entries", {})
    store = chat_store.load_store(journal, passphrase)
    conv = chat_store.get_active_conversation(store)
    assert any(_CMARK in m.get("content", "") for m in conv.get("messages") or [])


def _commit_journal_encrypted(journal: str, passphrase: str) -> None:
    save_data_file(
        journal,
        {"entries": {_JMARK: {}}, "settings": {"encryption_enabled": True}},
        encrypted=True,
        passphrase=passphrase,
    )


def _commit_journal_plain(journal: str) -> None:
    from vault import allow_plaintext_journal_downgrade

    with allow_plaintext_journal_downgrade():
        save_data_file(
            journal,
            {"entries": {_JMARK: {}}, "settings": {}},
            encrypted=False,
            passphrase=None,
        )


@pytest.mark.parametrize(
    "fault",
    ("enable_chat_live", "enable_chat_bak"),
)
def test_atomic_enable_rolls_back_on_chat_fault(tmp_path, fault, monkeypatch):
    journal = _journal(tmp_path)
    _seed_plain_pair(journal)
    monkeypatch.setenv(_FAULT_ENV, fault)
    with open(f"{_chat(journal)}.bak", "w", encoding="utf-8") as handle:
        handle.write(json.dumps(chat_store.empty_store()))
    with pytest.raises(OSError, match="aborted"):
        chat_store.atomic_enable_vault_encryption_pair(
            journal,
            _OLD,
            lambda: _commit_journal_encrypted(journal, _OLD),
        )
    _assert_pair_plaintext_readable(journal)


@pytest.mark.parametrize(
    "fault",
    ("rewrap_chat_live", "rewrap_chat_bak"),
)
def test_atomic_rewrap_rolls_back_on_chat_fault(tmp_path, fault, monkeypatch):
    journal = _journal(tmp_path)
    _seed_encrypted_pair(journal, _OLD)
    monkeypatch.setenv(_FAULT_ENV, fault)
    with pytest.raises(OSError, match="aborted"):
        chat_store.atomic_rewrap_vault_passphrase_pair(
            journal,
            _OLD,
            _NEW,
            lambda: _commit_journal_encrypted(journal, _NEW),
        )
    _assert_pair_encrypted_readable(journal, _OLD)


def test_atomic_disable_rolls_back_on_chat_fault(tmp_path, monkeypatch):
    journal = _journal(tmp_path)
    _seed_encrypted_pair(journal, _OLD)
    monkeypatch.setenv(_FAULT_ENV, "disable_chat")
    with pytest.raises(OSError, match="aborted"):
        chat_store.atomic_disable_vault_encryption_pair(
            journal,
            _OLD,
            lambda: _commit_journal_plain(journal),
        )
    _assert_pair_encrypted_readable(journal, _OLD)


def test_atomic_reenable_rolls_back_on_chat_fault(tmp_path, monkeypatch):
    from vault import reenable_journal_encryption

    journal = _journal(tmp_path)
    _seed_plain_pair(journal)
    monkeypatch.setenv(_FAULT_ENV, "enable_chat_live")
    ok, _message = chat_store.atomic_reenable_vault_encryption_pair(
        journal,
        _OLD,
        reenable_journal_encryption,
    )
    assert not ok
    _assert_pair_plaintext_readable(journal)


def test_recover_chat_from_backup_clears_block(tmp_path):
    journal = _journal(tmp_path)
    _seed_encrypted_pair(journal, _OLD)
    live = _chat(journal)
    corrupt = f"{live}.corrupt-test"
    os.replace(live, corrupt)
    with open(live, "w", encoding="utf-8") as handle:
        handle.write("{not-json")
    chat_store.mark_chat_load_blocked(journal)
    restored = chat_store.recover_chat_from_backup(journal, _OLD)
    assert chat_store.get_active_conversation(restored).get("messages")
    assert not chat_store.chat_saves_blocked(journal)
    assert os.path.isfile(live)