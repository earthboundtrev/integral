"""Regression #517 — unknown journal state must not restore plaintext fitness.db.bak."""

from __future__ import annotations

import gc
import os
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

import paths
import profiles
from progression.fitness_store_io import (
    _ordered_fitness_recovery_candidates,
    _preserved_plaintext_fitness_backup_present,
    _recover_fitness_db_from_interrupted_save,
    _remove_stale_plaintext_fitness_bak_at_startup,
    _quarantine_skipped_plaintext_fitness_bak,
    _try_recover_fitness_db_from_install_hold,
    clear_all_memory_connections,
    clear_workout_backup_restore_failed_flags,
    configure_fitness_vault,
    consume_workout_backup_restore_failed_message,
    ensure_vault_fitness_on_disk_encrypted,
    get_vault_memory_connection,
    is_encrypted_fitness_envelope,
    is_plain_sqlite_file,
    message_for_failed_plaintext_fitness_backup_restore,
    message_for_skipped_plaintext_fitness_backup,
    migrate_plain_to_encrypted_if_needed,
    persist_vault_memory_connection,
    prepare_plain_sqlite_for_encrypt_migration,
    sweep_fitness_migrate_backups,
)
from progression.sessions import sync_fitness_sessions_to_entries
from vault import save_data_file


@pytest.fixture(autouse=True)
def _reset_workout_restore_flags():
    clear_workout_backup_restore_failed_flags()
    yield
    clear_workout_backup_restore_failed_flags()


@pytest.fixture
def profile_layout(tmp_path, monkeypatch):
    """App data root with ``data.json`` at root and workouts under ``profiles/default/``."""
    app_dir = tmp_path / "integral-app-517"
    app_dir.mkdir()
    monkeypatch.setenv(paths.INTEGRAL_DATA_DIR_ENV, str(app_dir))
    paths.register_pytest_journal_write_root(str(app_dir), session=False)
    profiles.ensure_app_structure()
    container = profiles.get_profile_dir()
    return {
        "app_dir": app_dir,
        "journal": app_dir / "data.json",
        "journal_bak": app_dir / "data.json.bak",
        "container": Path(container),
    }


def _live_db(layout: dict) -> Path:
    return layout["container"] / "fitness.db"


def _bak_db(layout: dict) -> Path:
    return layout["container"] / "fitness.db.bak"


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


def _encrypted_journal_bak_only(layout: dict, *, passphrase: str = "journal-bak-517") -> str:
    assert not layout["journal"].exists()
    save_data_file(
        str(layout["journal_bak"]),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=True,
        passphrase=passphrase,
    )
    return str(layout["container"])


def _plaintext_journal_at_root(layout: dict) -> str:
    save_data_file(
        str(layout["journal"]),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    return str(layout["container"])


def test_missing_journal_with_encrypted_bak_skips_plaintext_fitness_bak(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    bak_path = _bak_db(profile_layout)
    db_path = _live_db(profile_layout)
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not db_path.exists()
    assert bak_path.is_file()
    assert is_plain_sqlite_file(str(bak_path))


def test_corrupt_live_journal_skips_plaintext_fitness_bak(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    profile_layout["journal"].write_bytes(b"not-json-or-sqlite")
    bak_path = _bak_db(profile_layout)
    db_path = _live_db(profile_layout)
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not db_path.exists()
    assert bak_path.is_file()


def test_corrupt_live_journal_plaintext_journal_bak_does_not_restore_fitness_bak(
    profile_layout,
):
    """Unreadable live journal must not be inferred from a readable plaintext ``data.json.bak``."""
    save_data_file(
        str(profile_layout["journal_bak"]),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    profile_layout["journal"].write_bytes(b"not-json-or-sqlite")
    container = str(profile_layout["container"])
    fitness_bak = _bak_db(profile_layout)
    db_path = _live_db(profile_layout)
    _seed_plain(str(fitness_bak))
    assert profile_layout["journal_bak"].is_file()
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not db_path.exists()
    assert fitness_bak.is_file()
    assert profile_layout["journal_bak"].is_file()


def test_journal_directory_does_not_fallback_to_plaintext_bak(profile_layout):
    save_data_file(
        str(profile_layout["journal_bak"]),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    profile_layout["journal"].mkdir()
    container = str(profile_layout["container"])
    fitness_bak = _bak_db(profile_layout)
    _seed_plain(str(fitness_bak))
    assert not _live_db(profile_layout).exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert fitness_bak.is_file()
    assert not _live_db(profile_layout).exists()


@pytest.mark.skipif(
    not hasattr(os, "symlink"),
    reason="platform does not support symlinks",
)
def test_dangling_journal_symlink_does_not_fallback_to_plaintext_bak(profile_layout):
    save_data_file(
        str(profile_layout["journal_bak"]),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    profile_layout["journal"].symlink_to(
        profile_layout["app_dir"] / "missing-journal-target.json"
    )
    container = str(profile_layout["container"])
    fitness_bak = _bak_db(profile_layout)
    _seed_plain(str(fitness_bak))

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert fitness_bak.is_file()
    assert not _live_db(profile_layout).exists()


def test_quick_check_leaves_no_wal_shm_beside_backup(profile_layout):
    from progression.fitness_store_io import _plain_sqlite_passes_quick_check

    container = _plaintext_journal_at_root(profile_layout)
    bak_path = _bak_db(profile_layout)
    _seed_plain(str(bak_path))
    assert _plain_sqlite_passes_quick_check(str(bak_path))
    assert not bak_path.with_name(bak_path.name + "-wal").exists()
    assert not bak_path.with_name(bak_path.name + "-shm").exists()
    assert _recover_fitness_db_from_interrupted_save(container) is True


def test_missing_journal_plaintext_bak_allows_fitness_restore(profile_layout):
    save_data_file(
        str(profile_layout["journal_bak"]),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )
    assert not profile_layout["journal"].exists()
    container = str(profile_layout["container"])
    fitness_bak = _bak_db(profile_layout)
    db_path = _live_db(profile_layout)
    _seed_plain(str(fitness_bak))

    assert _recover_fitness_db_from_interrupted_save(container) is True
    assert db_path.is_file()
    assert is_plain_sqlite_file(str(db_path))


def test_unknown_journal_restores_encrypted_fitness_bak(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    db_path = _live_db(profile_layout)
    bak_path = _bak_db(profile_layout)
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


def test_vault_off_plaintext_journal_restores_plaintext_bak_in_profile_layout(profile_layout):
    container = _plaintext_journal_at_root(profile_layout)
    db_path = _live_db(profile_layout)
    bak_path = _bak_db(profile_layout)
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is True
    assert db_path.is_file()
    assert is_plain_sqlite_file(str(db_path))


def test_user_message_when_plaintext_bak_skipped_for_unknown_journal(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    _seed_plain(str(_bak_db(profile_layout)))
    msg = message_for_skipped_plaintext_fitness_backup(container)
    assert msg is not None
    assert "saved encrypted" in msg.lower()
    assert "not deleted" in msg.lower()


def test_missing_live_journal_shows_skipped_workout_message_with_encrypted_journal_bak(
    profile_layout,
):
    container = _encrypted_journal_bak_only(profile_layout)
    sweep_fitness_migrate_backups(container)
    _seed_plain(str(_bak_db(profile_layout)))
    msg = message_for_skipped_plaintext_fitness_backup(container)
    assert msg is not None


def test_blocked_plaintext_bak_survives_empty_live_and_466_cleanup(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    live_path = _live_db(profile_layout)
    bak_path = _bak_db(profile_layout)
    passphrase = "vault-pass-517-persist-guard"
    _seed_plain(str(bak_path))
    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not live_path.exists()
    assert bak_path.is_file()
    _quarantine_skipped_plaintext_fitness_bak(container, str(live_path))

    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    conn = get_vault_memory_connection(str(live_path))
    conn.execute("CREATE TABLE t(x INTEGER)")
    ensure_vault_fitness_on_disk_encrypted(str(live_path))
    persist_vault_memory_connection(str(live_path))
    assert live_path.is_file()
    assert is_encrypted_fitness_envelope(str(live_path))
    assert _preserved_plaintext_fitness_backup_present(str(live_path))

    _remove_stale_plaintext_fitness_bak_at_startup(container, str(live_path))
    assert _preserved_plaintext_fitness_backup_present(str(live_path))


def test_workout_survives_restart_with_blocked_plain_bak_and_encrypted_journal(profile_layout):
    journal_pass = "journal-live-517"
    fitness_pass = "fitness-vault-517-restart"
    save_data_file(
        str(profile_layout["journal"]),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=True,
        passphrase=journal_pass,
    )
    container = str(profile_layout["container"])
    bak_path = _bak_db(profile_layout)
    live_path = _live_db(profile_layout)
    _seed_plain(str(bak_path))
    assert not live_path.exists()
    _quarantine_skipped_plaintext_fitness_bak(container, str(live_path))
    assert _preserved_plaintext_fitness_backup_present(str(live_path))

    configure_fitness_vault(encryption_enabled=True, passphrase=fitness_pass)
    conn = get_vault_memory_connection(str(live_path))
    conn.execute("CREATE TABLE workout_marker(marker TEXT)")
    conn.execute("INSERT INTO workout_marker VALUES ('logged-517')")
    persist_vault_memory_connection(str(live_path))
    clear_all_memory_connections()

    assert live_path.is_file()
    assert is_encrypted_fitness_envelope(str(live_path))
    assert _preserved_plaintext_fitness_backup_present(str(live_path))

    configure_fitness_vault(encryption_enabled=True, passphrase=fitness_pass)
    conn2 = get_vault_memory_connection(str(live_path))
    row = conn2.execute("SELECT marker FROM workout_marker").fetchone()
    assert row is not None
    assert row[0] == "logged-517"
    clear_all_memory_connections()


def test_install_hold_skipped_when_journal_not_confirmed_plaintext(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    hold_path = profile_layout["container"] / "fitness.db.plain-install-hold-517"
    live_path = _live_db(profile_layout)
    _seed_plain(str(hold_path))
    assert not live_path.exists()

    _try_recover_fitness_db_from_install_hold(container)
    assert not live_path.exists()
    assert hold_path.is_file()
    assert is_plain_sqlite_file(str(hold_path))


def test_install_hold_kept_after_sweep_when_journal_not_plaintext(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    hold_path = profile_layout["container"] / "fitness.db.plain-install-hold-517b"
    live_path = _live_db(profile_layout)
    _seed_plain(str(hold_path))
    fitness_pass = "fitness-vault-pass-517"
    configure_fitness_vault(encryption_enabled=True, passphrase=fitness_pass)
    conn = get_vault_memory_connection(str(live_path))
    conn.execute("CREATE TABLE t(x INT)")
    persist_vault_memory_connection(str(live_path))
    clear_all_memory_connections()

    sweep_fitness_migrate_backups(container)
    assert hold_path.is_file()
    assert is_encrypted_fitness_envelope(str(live_path))


def test_unknown_journal_keeps_both_install_hold_and_plain_bak(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    hold_path = profile_layout["container"] / "fitness.db.plain-install-hold-both"
    bak_path = _bak_db(profile_layout)
    live_path = _live_db(profile_layout)
    _seed_plain(str(hold_path))
    _seed_plain(str(bak_path))

    sweep_fitness_migrate_backups(container)

    assert not live_path.exists()
    assert hold_path.is_file()
    assert _preserved_plaintext_fitness_backup_present(str(live_path))
    assert _ordered_fitness_recovery_candidates(container, str(live_path)) == []


def test_corrupt_plain_fitness_bak_shows_restore_failed_message(profile_layout):
    container = _plaintext_journal_at_root(profile_layout)
    live_path = _live_db(profile_layout)
    bak_path = _bak_db(profile_layout)
    bak_path.write_bytes(b"not-a-sqlite-file")
    assert not live_path.exists()

    sweep_fitness_migrate_backups(container)
    assert not live_path.exists()
    sync_fitness_sessions_to_entries({})
    assert live_path.is_file()
    msg = consume_workout_backup_restore_failed_message(container)
    assert msg is not None
    assert "could not be restored" in msg.lower()
    assert bak_path.is_file()


def test_damaged_sqlite_body_bak_not_promoted(profile_layout):
    container = _plaintext_journal_at_root(profile_layout)
    live_path = _live_db(profile_layout)
    bak_path = _bak_db(profile_layout)
    bak_path.write_bytes(b"SQLite format 3\x00" + b"\x00" * 96 + b"truncated")
    assert not live_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert bak_path.is_file()
    sync_fitness_sessions_to_entries({})
    assert live_path.is_file()
    msg = consume_workout_backup_restore_failed_message(container)
    assert msg is not None
    assert "could not be restored" in msg.lower()


def test_ordered_candidates_empty_when_only_plaintext_and_journal_unknown(profile_layout):
    container = _encrypted_journal_bak_only(profile_layout)
    live_path = str(_live_db(profile_layout))
    bak_path = _bak_db(profile_layout)
    _seed_plain(str(bak_path))

    assert _ordered_fitness_recovery_candidates(container, live_path) == []