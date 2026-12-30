"""Regression #517 — unknown journal state must not restore plaintext fitness.db.bak."""

from __future__ import annotations

import gc
import os
import sqlite3

import pytest

pytest.importorskip("cryptography")

from progression.fitness_store_io import (
    _ordered_fitness_recovery_candidates,
    _recover_fitness_db_from_interrupted_save,
    _remove_stale_plaintext_fitness_bak_at_startup,
    clear_all_memory_connections,
    configure_fitness_vault,
    ensure_vault_fitness_on_disk_encrypted,
    is_encrypted_fitness_envelope,
    is_plain_sqlite_file,
    message_for_skipped_plaintext_fitness_backup,
    migrate_plain_to_encrypted_if_needed,
    persist_vault_memory_connection,
    prepare_plain_sqlite_for_encrypt_migration,
)
from vault import save_data_file


def _seed_plain(path: str) -> None:
    mem = sqlite3.connect(":memory:")
    try:
        mem.execute("CREATE TABLE t(x INTEGER)")
        disk = sqlite3.connect(path)
        try:
            mem.backup(disk)
        finally:
            disk.close()
    finally:
        mem.close()
    gc.collect()


def _encrypted_journal_bak_only(tmp_path, *, passphrase: str = "journal-bak-517") -> str:
    journal = tmp_path / "data.json"
    assert not journal.exists()
    save_data_file(
        str(tmp_path / "data.json.bak"),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=True,
        passphrase=passphrase,
    )
    return str(tmp_path)


def _plaintext_journal(tmp_path) -> str:
    journal = tmp_path / "data.json"
    save_data_file(
        str(journal),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    return str(tmp_path)


def test_missing_journal_with_encrypted_bak_skips_plaintext_fitness_bak(tmp_path):
    container = _encrypted_journal_bak_only(tmp_path)
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not db_path.exists()
    assert bak_path.is_file()
    assert is_plain_sqlite_file(str(bak_path))


def test_corrupt_live_journal_skips_plaintext_fitness_bak(tmp_path):
    container = _encrypted_journal_bak_only(tmp_path)
    journal = tmp_path / "data.json"
    journal.write_bytes(b"not-json-or-sqlite")
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not db_path.exists()
    assert bak_path.is_file()


def test_unknown_journal_restores_encrypted_fitness_bak(tmp_path):
    container = _encrypted_journal_bak_only(tmp_path)
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    passphrase = "vault-pass-517-enc-bak"
    _seed_plain(str(db_path))
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)
    clear_all_memory_connections()
    encrypted_snapshot = db_path.read_bytes()
    os.replace(db_path, bak_path)
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is True
    assert db_path.read_bytes() == encrypted_snapshot
    assert is_encrypted_fitness_envelope(str(db_path))
    assert not bak_path.exists()


def test_confirmed_plaintext_journal_still_restores_plaintext_bak(tmp_path):
    container = _plaintext_journal(tmp_path)
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is True
    assert db_path.is_file()
    assert is_plain_sqlite_file(str(db_path))


def test_user_message_when_plaintext_bak_skipped_for_unknown_journal(tmp_path):
    container = _encrypted_journal_bak_only(tmp_path)
    bak_path = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak_path))
    msg = message_for_skipped_plaintext_fitness_backup(container)
    assert msg is not None
    assert "not deleted" in msg.lower()


def test_blocked_plaintext_bak_survives_empty_live_and_466_cleanup(tmp_path):
    container = _encrypted_journal_bak_only(tmp_path)
    live_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    passphrase = "vault-pass-517-persist-guard"
    _seed_plain(str(bak_path))
    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not live_path.exists()
    assert bak_path.is_file()

    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    ensure_vault_fitness_on_disk_encrypted(str(live_path))
    persist_vault_memory_connection(str(live_path))
    assert not live_path.exists()
    assert bak_path.is_file()

    _remove_stale_plaintext_fitness_bak_at_startup(container, str(live_path))
    assert bak_path.is_file()


def test_ordered_candidates_empty_when_only_plaintext_and_journal_unknown(tmp_path):
    container = _encrypted_journal_bak_only(tmp_path)
    live_path = str(tmp_path / "fitness.db")
    bak_path = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak_path))

    assert _ordered_fitness_recovery_candidates(container, live_path) == []