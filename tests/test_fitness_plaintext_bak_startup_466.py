"""Regression #466 — startup removes stale plaintext fitness.db.bak when vault is on."""

from __future__ import annotations

import os
import shutil

import pytest

pytest.importorskip("cryptography")

from progression.fitness_store_io import (
    _preserved_plaintext_fitness_backup_present,
    _remove_stale_plaintext_fitness_bak_at_startup,
    clear_all_memory_connections,
    configure_fitness_vault,
    get_vault_memory_connection,
    is_encrypted_fitness_envelope,
    is_plain_sqlite_file,
    migrate_plain_to_encrypted_if_needed,
    passphrase_unlocks_encrypted_fitness_db,
    prepare_plain_sqlite_for_encrypt_migration,
    sweep_fitness_migrate_backups,
)
import gc
import sqlite3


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


def _seed_plain_tag(path: os.PathLike[str] | str, tag: bytes) -> None:
    header = b"SQLite format 3\x00"
    with open(path, "wb") as handle:
        handle.write(header + b"\x00" * 80 + tag)


def _encrypt_plain_db(db_path, passphrase: str) -> None:
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    assert migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)
    clear_all_memory_connections()
    assert is_encrypted_fitness_envelope(str(db_path))


def _leave_plain_bak_after_interrupt(db_path, plain_source) -> None:
    bak_path = f"{db_path}.bak"
    shutil.copy2(str(plain_source), bak_path)


def _assert_encrypted_opens(db_path, passphrase: str) -> None:
    assert passphrase_unlocks_encrypted_fitness_db(str(db_path), passphrase)
    conn = get_vault_memory_connection(str(db_path))
    conn.execute("SELECT 1")
    clear_all_memory_connections()


def test_startup_removes_plain_bak_after_interrupted_migration(tmp_path):
    _encrypted_journal_profile(tmp_path)
    db_path = tmp_path / "fitness.db"
    passphrase = "vault-pass-466-migrate"
    _seed_plain(str(db_path))
    plain_snapshot = db_path.read_bytes()
    _encrypt_plain_db(db_path, passphrase)

    plain_hold = tmp_path / "plain-copy.sqlite"
    plain_hold.write_bytes(plain_snapshot)
    _leave_plain_bak_after_interrupt(db_path, plain_hold)
    assert (tmp_path / "fitness.db.bak").is_file()
    assert is_plain_sqlite_file(str(tmp_path / "fitness.db.bak"))

    sweep_fitness_migrate_backups(str(tmp_path))

    assert not (tmp_path / "fitness.db.bak").exists()
    _assert_encrypted_opens(db_path, passphrase)


def test_startup_removes_plain_bak_after_interrupted_encrypted_save(tmp_path):
    _encrypted_journal_profile(tmp_path)
    db_path = tmp_path / "fitness.db"
    passphrase = "vault-pass-466-save"
    _seed_plain(str(db_path))
    plain_snapshot = db_path.read_bytes()
    _encrypt_plain_db(db_path, passphrase)

    plain_hold = tmp_path / "plain-copy.sqlite"
    plain_hold.write_bytes(plain_snapshot)
    _leave_plain_bak_after_interrupt(db_path, plain_hold)

    sweep_fitness_migrate_backups(str(tmp_path))

    assert not (tmp_path / "fitness.db.bak").exists()
    _assert_encrypted_opens(db_path, passphrase)


def _encrypted_journal_profile(tmp_path) -> str:
    from vault import save_data_file

    journal = tmp_path / "data.json"
    save_data_file(
        str(journal),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=True,
        passphrase="journal-vault-466",
    )
    return str(tmp_path)


def test_plain_bak_kept_when_live_missing(tmp_path):
    container = _encrypted_journal_profile(tmp_path)
    bak = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak))
    assert not (tmp_path / "fitness.db").exists()
    sweep_fitness_migrate_backups(container)
    assert not (tmp_path / "fitness.db").exists()
    assert _preserved_plaintext_fitness_backup_present(str(tmp_path / "fitness.db"))


def test_plain_bak_kept_when_live_still_plain(tmp_path):
    db_path = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    _seed_plain(str(db_path))
    _seed_plain(str(bak))
    configure_fitness_vault(encryption_enabled=True, passphrase="unused")
    sweep_fitness_migrate_backups(str(tmp_path))
    assert bak.is_file()


def test_encrypted_bak_not_removed_by_startup_cleanup(tmp_path):
    db_path = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    passphrase = "vault-pass-466-enc-bak"
    _seed_plain(str(db_path))
    _encrypt_plain_db(db_path, passphrase)
    shutil.copy2(db_path, bak)
    assert is_encrypted_fitness_envelope(str(bak))

    sweep_fitness_migrate_backups(str(tmp_path))

    assert bak.is_file()
    assert is_encrypted_fitness_envelope(str(bak))


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_plain_bak_symlink_not_removed(tmp_path):
    _encrypted_journal_profile(tmp_path)
    db_path = tmp_path / "fitness.db"
    passphrase = "vault-pass-466-symlink"
    _seed_plain(str(db_path))
    _encrypt_plain_db(db_path, passphrase)
    real = tmp_path / "real-plain.bak"
    _seed_plain(str(real))
    bak = tmp_path / "fitness.db.bak"
    if bak.exists():
        bak.unlink()
    bak.symlink_to(real)

    _remove_stale_plaintext_fitness_bak_at_startup(str(tmp_path), str(db_path))

    assert bak.is_symlink()
    assert real.is_file()


def test_plain_bak_kept_when_pre_restore_snap_present(tmp_path):
    live = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    snap = tmp_path / "fitness.db.pre-restore-snap"
    passphrase = "vault-pass-466-snap"
    _seed_plain(str(live))
    _encrypt_plain_db(live, passphrase)
    _seed_plain(str(bak))
    _seed_plain_tag(snap, b"snap-waiting")

    sweep_fitness_migrate_backups(str(tmp_path))

    assert bak.is_file()
    assert is_plain_sqlite_file(str(bak))


def test_vault_off_plain_bak_unchanged(tmp_path):
    db_path = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    _seed_plain(str(db_path))
    _seed_plain(str(bak))
    configure_fitness_vault(encryption_enabled=False, passphrase=None)

    sweep_fitness_migrate_backups(str(tmp_path))

    assert bak.is_file()
    assert is_plain_sqlite_file(str(bak))


def test_sweep_tolerates_non_utf8_corrupt_bak_beside_encrypted_live(tmp_path):
    db_path = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    passphrase = "vault-pass-466-corrupt-bak"
    _seed_plain(str(db_path))
    _encrypt_plain_db(db_path, passphrase)
    bak.write_bytes(b"\xff\xfe\x00\x01corrupt")

    sweep_fitness_migrate_backups(str(tmp_path))

    assert bak.is_file()
    assert bak.read_bytes() == b"\xff\xfe\x00\x01corrupt"
    assert not is_plain_sqlite_file(str(bak))
    _assert_encrypted_opens(db_path, passphrase)