"""Vault-covered workout store (#392)."""

from __future__ import annotations

import gc
import hashlib
import json
import os
import sqlite3
import sys
import time

import pytest

pytest.importorskip("cryptography")

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import backup
import profiles
from progression.db import FitnessRepository, get_fitness_db_path
from progression.engine import record_performance
from progression.fitness_store_io import (
    PlaintextFitnessDowngradeRefusedError,
    clear_all_memory_connections,
    configure_fitness_vault,
    drop_memory_connection,
    fitness_vault_active,
    is_encrypted_fitness_envelope,
    is_plain_sqlite_file,
    migrate_plain_to_encrypted_if_needed,
    on_disk_fitness_is_encrypted,
    rewrap_fitness_envelope_passphrase,
)
from progression.seed_loader import seed_all_fitness
from vault import is_encrypted_file

pytest_plugins = ["tests.test_backup"]


@pytest.fixture(autouse=True)
def _reset_fitness_vault_session():
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    yield
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    clear_all_memory_connections()
    gc.collect()


def _fake_passphrase() -> str:
    return "test-vault-pass-392"


def _seed_fake_workout(db_path: str | None = None) -> FitnessRepository:
    repo = FitnessRepository(db_path=db_path)
    seed_all_fitness(repo)
    record_performance(repo, "cc1_push_01", {"sets": 3, "reps": 50}, session_id="fake-session-392a")
    record_performance(repo, "cc1_push_01", {"sets": 3, "reps": 50}, session_id="fake-session-392b")
    return repo


def test_plain_migration_writes_encrypted_envelope(temp_app):
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    repo = _seed_fake_workout(db_path)
    del repo
    assert is_plain_sqlite_file(db_path)

    configure_fitness_vault(encryption_enabled=True, passphrase=_fake_passphrase())
    assert migrate_plain_to_encrypted_if_needed(db_path, passphrase=_fake_passphrase())

    assert is_encrypted_fitness_envelope(db_path)
    assert not is_plain_sqlite_file(db_path)
    assert not os.path.exists(f"{db_path}.bak")
    for suffix in ("-wal", "-journal", "-shm", ".tmp"):
        assert not os.path.exists(db_path + suffix)


def test_rewrap_fitness_envelope_matches_new_passphrase(temp_app):
    """Simulates change-passphrase order: rewrap on disk before journal save (#392)."""
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    _seed_fake_workout(db_path)
    old_pass = _fake_passphrase()
    new_pass = "new-vault-pass-392"
    configure_fitness_vault(encryption_enabled=True, passphrase=old_pass)
    migrate_plain_to_encrypted_if_needed(db_path, passphrase=old_pass)

    rewrap_fitness_envelope_passphrase(
        db_path,
        old_passphrase=old_pass,
        new_passphrase=new_pass,
    )
    configure_fitness_vault(encryption_enabled=True, passphrase=new_pass)

    repo = FitnessRepository(db_path)
    progress = repo.get_user_progress("cc1_push_01")
    assert progress is not None
    assert progress.best_reps == 50
    assert is_encrypted_fitness_envelope(db_path)


def test_enable_save_encrypts_plain_fitness_without_prior_open(temp_app):
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    _seed_fake_workout(db_path)
    passphrase = _fake_passphrase()
    from progression.fitness_store_io import ensure_vault_fitness_on_disk_encrypted

    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    ensure_vault_fitness_on_disk_encrypted(db_path)
    assert is_encrypted_fitness_envelope(db_path)
    assert not is_plain_sqlite_file(db_path)


def test_vault_on_off_round_trip_preserves_workout(temp_app):
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    _seed_fake_workout(db_path)
    passphrase = _fake_passphrase()

    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    migrate_plain_to_encrypted_if_needed(db_path, passphrase=passphrase)

    repo = FitnessRepository(db_path)
    progress = repo.get_user_progress("cc1_push_01")
    assert progress is not None
    assert progress.best_reps == 50

    from progression.fitness_store_io import allow_plaintext_fitness_downgrade, persist_active_profile_fitness_store

    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    with allow_plaintext_fitness_downgrade():
        persist_active_profile_fitness_store(db_path, encrypted=False, passphrase=passphrase)

    assert is_plain_sqlite_file(db_path)
    plain_repo = FitnessRepository(db_path)
    plain_progress = plain_repo.get_user_progress("cc1_push_01")
    assert plain_progress is not None
    assert plain_progress.best_reps == 50


def test_plaintext_save_refuses_encrypted_workout_store(temp_app):
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    passphrase = _fake_passphrase()
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    _seed_fake_workout(db_path)

    from progression.fitness_store_io import get_vault_memory_connection, save_fitness_store_file

    conn = get_vault_memory_connection(db_path)
    with open(db_path, "rb") as handle:
        live_hash = hashlib.sha256(handle.read()).hexdigest()

    with pytest.raises(PlaintextFitnessDowngradeRefusedError):
        save_fitness_store_file(db_path, conn, encrypted=False, passphrase=None)

    with open(db_path, "rb") as handle:
        assert hashlib.sha256(handle.read()).hexdigest() == live_hash


def test_backup_zip_carries_encrypted_fitness_blob(temp_app, tmp_path):
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    passphrase = _fake_passphrase()
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    _seed_fake_workout(db_path)

    zip_path = str(tmp_path / "enc-fitness.zip")
    manifest = backup.export_backup(zip_path, profile_id="default")
    arc = "profiles/default/fitness.db"
    assert arc in manifest["files"]

    import zipfile

    with zipfile.ZipFile(zip_path) as zf:
        raw = zf.read(arc)
    payload = json.loads(raw.decode("utf-8"))
    assert payload.get("integral_encrypted") is True


def test_persist_on_commit_rolls_back_on_sql_error(temp_app):
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    passphrase = _fake_passphrase()
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    _seed_fake_workout(db_path)
    repo = FitnessRepository(db_path)
    before = repo.get_user_progress("cc1_push_01")
    assert before is not None
    before_reps = before.best_reps

    with pytest.raises(sqlite3.IntegrityError):
        with repo.connect() as conn:
            conn.execute(
                "INSERT INTO user_exercise_progress (exercise_id, best_reps) VALUES (?, ?)",
                ("cc1_push_01", 999),
            )

    after = repo.get_user_progress("cc1_push_01")
    assert after is not None
    assert after.best_reps == before_reps


def test_persist_on_commit_keeps_shared_vault_connection_open(temp_app):
    from progression.fitness_store_io import get_vault_memory_connection

    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    passphrase = _fake_passphrase()
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    _seed_fake_workout(db_path)
    shared = get_vault_memory_connection(db_path)
    repo = FitnessRepository(db_path)
    with repo.connect() as conn:
        conn.execute("SELECT 1").fetchone()
    shared.execute("SELECT 1").fetchone()


def test_log_workout_stays_within_performance_budget(temp_app):
    import sys

    budget_ms = 750 if sys.platform == "win32" else 200
    """Serialize + encrypt on fake fixture should stay well under save budget (PERFORMANCE.md)."""
    profiles.set_active_profile("default")
    db_path = get_fitness_db_path()
    passphrase = _fake_passphrase()
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    _seed_fake_workout(db_path)

    repo = FitnessRepository(db_path)
    record_performance(repo, "cc1_push_01", {"sets": 3, "reps": 50}, session_id="perf-392-warmup")
    start = time.perf_counter()
    record_performance(repo, "cc1_push_01", {"sets": 3, "reps": 50}, session_id="perf-392")
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert elapsed_ms < budget_ms, (
        f"vault workout save took {elapsed_ms:.1f}ms (budget {budget_ms}ms per PERFORMANCE.md)"
    )
    assert fitness_vault_active()
    assert on_disk_fitness_is_encrypted(db_path)
    assert is_encrypted_file(db_path)


def test_sweep_preserves_install_artifacts_when_live_fitness_db_missing(tmp_path):
    from progression.fitness_store_io import (
        _ENCRYPTED_STAGING_SUFFIX,
        sweep_fitness_migrate_backups,
    )

    staging = tmp_path / f"fitness.db{_ENCRYPTED_STAGING_SUFFIX}"
    staging.write_text("{}", encoding="utf-8")
    migrate_backup = tmp_path / "fitness.db.pre-vault-migrate-20200101-120000"
    migrate_backup.write_bytes(b"SQLite format 3\x00" + b"\x00" * 80 + b"backup")
    sweep_fitness_migrate_backups(str(tmp_path))
    assert staging.is_file()
    assert migrate_backup.is_file()


def test_sweep_restores_plain_fitness_db_from_install_hold_when_journal_plaintext(tmp_path):
    """Install-hold promotion matches #517: only when live journal is confirmed plaintext."""
    import gc
    import sqlite3

    from progression.fitness_store_io import sweep_fitness_migrate_backups
    from vault import save_data_file

    journal = tmp_path / "data.json"
    save_data_file(
        str(journal),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=False,
        passphrase=None,
    )

    hold = tmp_path / "fitness.db.plain-install-hold-1"
    mem = sqlite3.connect(":memory:")
    try:
        mem.execute("CREATE TABLE t(x INT)")
        disk = sqlite3.connect(str(hold))
        try:
            mem.backup(disk)
        finally:
            disk.close()
    finally:
        mem.close()
    gc.collect()
    live = tmp_path / "fitness.db"
    sweep_fitness_migrate_backups(str(tmp_path))
    assert live.is_file()
    assert sqlite3.connect(str(live)).execute("SELECT 1").fetchone()
    assert not hold.is_file()


def test_sweep_keeps_install_hold_when_journal_missing(tmp_path):
    """Main restored hold with no data.json; #517 keeps the hold file instead."""
    from progression.fitness_store_io import sweep_fitness_migrate_backups

    hold = tmp_path / "fitness.db.plain-install-hold-1"
    import sqlite3

    mem = sqlite3.connect(":memory:")
    mem.execute("CREATE TABLE t(x INT)")
    disk = sqlite3.connect(str(hold))
    mem.backup(disk)
    disk.close()
    mem.close()
    live = tmp_path / "fitness.db"
    assert not (tmp_path / "data.json").exists()

    sweep_fitness_migrate_backups(str(tmp_path))
    assert hold.is_file()
    assert not live.exists()