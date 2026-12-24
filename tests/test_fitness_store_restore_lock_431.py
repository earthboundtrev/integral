"""Regression #431 — workout-store replace releases handles and retries share locks."""

from __future__ import annotations

import gc
import os
import sqlite3

import pytest

pytest.importorskip("cryptography")

from progression.fitness_store_io import (
    clear_all_memory_connections,
    configure_fitness_vault,
    get_vault_memory_connection,
    is_encrypted_fitness_envelope,
    migrate_plain_to_encrypted_if_needed,
    prepare_plain_sqlite_for_encrypt_migration,
    save_fitness_store_file,
)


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


def test_encrypted_save_survives_transient_replace_lock(tmp_path, monkeypatch):
    db_path = tmp_path / "fitness.db"
    passphrase = "vault-pass-431"
    _seed_plain(str(db_path))
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    assert migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)
    assert is_encrypted_fitness_envelope(str(db_path))
    before = db_path.read_bytes()

    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst, *args, **kwargs):
        src_s, dst_s = str(src), str(dst)
        if dst_s == str(db_path) and ".integral-enc-new" in src_s:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise PermissionError("share lock")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", flaky_replace)

    conn = get_vault_memory_connection(str(db_path))
    conn.execute("CREATE TABLE IF NOT EXISTS lock_probe(z INTEGER)")
    save_fitness_store_file(str(db_path), conn, encrypted=True, passphrase=passphrase)
    clear_all_memory_connections()

    assert attempts["count"] >= 1
    assert is_encrypted_fitness_envelope(str(db_path))
    assert db_path.read_bytes() != before


def test_migrate_encrypt_survives_transient_plain_rotate_lock(tmp_path, monkeypatch):
    src = tmp_path / "fitness.db"
    passphrase = "vault-pass-431b"
    _seed_plain(str(src))
    prepare_plain_sqlite_for_encrypt_migration(str(src))

    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(a, b, *args, **kwargs):
        a_s, b_s = str(a), str(b)
        if a_s == str(src) and "plain-install-hold" in b_s:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise PermissionError("share lock")
        return real_replace(a, b, *args, **kwargs)

    monkeypatch.setattr(os, "replace", flaky_replace)
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    assert migrate_plain_to_encrypted_if_needed(str(src), passphrase=passphrase)
    assert is_encrypted_fitness_envelope(str(src))
    assert attempts["count"] >= 1


def test_encrypted_save_restores_live_from_bak_when_staging_replace_fails(
    tmp_path, monkeypatch,
):
    db_path = tmp_path / "fitness.db"
    passphrase = "vault-pass-431c"
    _seed_plain(str(db_path))
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    assert migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)
    before = db_path.read_bytes()

    real_replace = os.replace

    def fail_staging_install(src, dst, *args, **kwargs):
        src_s, dst_s = str(src), str(dst)
        if dst_s == str(db_path) and ".integral-enc-new" in src_s:
            raise PermissionError("blocked staging")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", fail_staging_install)

    conn = get_vault_memory_connection(str(db_path))
    with pytest.raises(PermissionError):
        save_fitness_store_file(str(db_path), conn, encrypted=True, passphrase=passphrase)
    clear_all_memory_connections()

    assert db_path.is_file()
    assert db_path.read_bytes() == before
    assert is_encrypted_fitness_envelope(str(db_path))


def test_move_aside_releases_live_fitness_path(monkeypatch, tmp_path):
    from backup_dialog_ui import _move_unreadable_artifact_aside

    db_path = tmp_path / "fitness.db"
    _seed_plain(str(db_path))
    released: list[str] = []
    real_release = None

    def tracking_release(path: str) -> None:
        released.append(path)
        real_release(path)

    import progression.fitness_store_io as fsi

    real_release = fsi.release_fitness_store_path_for_disk_replace
    monkeypatch.setattr(fsi, "release_fitness_store_path_for_disk_replace", tracking_release)

    aside = _move_unreadable_artifact_aside(str(db_path))
    assert aside is not None
    assert str(db_path) in released