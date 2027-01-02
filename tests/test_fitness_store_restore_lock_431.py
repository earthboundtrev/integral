"""Regression #431 — workout-store replace releases handles and retries share locks."""

from __future__ import annotations

import gc
import os
import sqlite3

import pytest

pytest.importorskip("cryptography")

from backup_dialog_ui import sweep_pre_restore_journal_snaps_at_startup
from progression.fitness_store_io import (
    _fitness_bak_recovery_deferred,
    _ordered_fitness_recovery_candidates,
    _recover_fitness_db_from_interrupted_save,
    _remove_mismatched_fitness_backup,
    _restore_workout_store_from_rotated_backup,
    _rotate_live_fitness_to_backup,
    clear_all_memory_connections,
    configure_fitness_vault,
    get_vault_memory_connection,
    is_encrypted_fitness_envelope,
    is_plain_sqlite_file,
    migrate_plain_to_encrypted_if_needed,
    prepare_plain_sqlite_for_encrypt_migration,
    save_fitness_store_file,
    sweep_fitness_save_artifacts_at_startup,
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


def _seed_plain_tag(path: os.PathLike[str] | str, tag: bytes) -> None:
    header = b"SQLite format 3\x00"
    with open(path, "wb") as handle:
        handle.write(header + b"\x00" * 80 + tag)


def _patch_journal_sweep_targets(monkeypatch, tmp_path) -> None:
    data_file = tmp_path / "data.json"
    if not data_file.exists():
        data_file.write_text("{}", encoding="utf-8")
    import vault

    monkeypatch.setattr(
        vault,
        "iter_journal_sweep_targets",
        lambda **kwargs: [(str(data_file), str(tmp_path))],
    )


def _run_startup_sweep_sequence() -> None:
    sweep_pre_restore_journal_snaps_at_startup()
    sweep_fitness_save_artifacts_at_startup()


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


def test_startup_recovers_missing_live_from_bak_preserves_workouts(tmp_path):
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    passphrase = "vault-pass-485-r1"
    _seed_plain(str(db_path))
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    assert migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)

    conn = get_vault_memory_connection(str(db_path))
    save_fitness_store_file(str(db_path), conn, encrypted=True, passphrase=passphrase)
    clear_all_memory_connections()
    live_snapshot = db_path.read_bytes()

    _rotate_live_fitness_to_backup(str(db_path), str(bak_path))
    assert not db_path.is_file()
    assert bak_path.is_file()

    assert _recover_fitness_db_from_interrupted_save(str(tmp_path))
    assert db_path.read_bytes() == live_snapshot
    assert is_encrypted_fitness_envelope(str(db_path))

    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    assert get_vault_memory_connection(str(db_path)) is not None


def test_sweep_fitness_save_artifacts_recovers_missing_live(tmp_path, monkeypatch):
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    passphrase = "vault-pass-485-sweep"
    _seed_plain(str(db_path))
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)
    clear_all_memory_connections()

    os.replace(db_path, bak_path)
    assert not db_path.exists()

    import profiles

    monkeypatch.setattr(
        profiles,
        "list_profiles",
        lambda: [{"id": "default"}],
    )
    monkeypatch.setattr(
        profiles,
        "require_safe_profile_id",
        lambda value: "default",
    )
    monkeypatch.setattr(
        profiles,
        "get_profile_dir",
        lambda _profile_id: str(tmp_path),
    )
    monkeypatch.setattr(profiles, "ensure_app_structure", lambda: None)

    sweep_fitness_save_artifacts_at_startup()
    assert db_path.is_file()
    assert is_encrypted_fitness_envelope(str(db_path))


def test_restore_backup_uses_atomic_copy_when_replace_blocked(tmp_path, monkeypatch):
    bak_path = tmp_path / "fitness.db.bak"
    live_path = tmp_path / "fitness.db"
    payload = b"SQLite format 3\x00" + b"\x00" * 80 + b"atomic-restore-485"
    bak_path.write_bytes(payload)

    real_replace = os.replace
    calls = {"bak_replace": 0}

    def selective_replace(src, dst, *args, **kwargs):
        src_s, dst_s = str(src), str(dst)
        if src_s == str(bak_path) and dst_s == str(live_path):
            calls["bak_replace"] += 1
            raise PermissionError("share lock")
        if ".copy-" in src_s and dst_s == str(live_path):
            return real_replace(src, dst, *args, **kwargs)
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", selective_replace)

    _restore_workout_store_from_rotated_backup(str(bak_path), str(live_path))
    assert calls["bak_replace"] >= 1
    assert live_path.read_bytes() == payload


def test_mismatched_backup_not_removed_while_live_missing(tmp_path):
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    _remove_mismatched_fitness_backup(str(db_path), encrypted=True)
    assert bak_path.is_file()


def _encrypted_journal_profile(tmp_path) -> str:
    journal = tmp_path / "data.json"
    save_data_file(
        str(journal),
        {"version": 2, "entries": {}, "settings": {}},
        encrypted=True,
        passphrase="journal-vault-485",
    )
    return str(tmp_path)


def test_recovery_prefers_encrypted_bak_over_plaintext_staging_when_vault_on(
    tmp_path,
):
    container = _encrypted_journal_profile(tmp_path)
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    staging_path = tmp_path / "fitness.db.integral-enc-new"
    passphrase = "vault-pass-485-r5a"

    _seed_plain(str(db_path))
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)
    clear_all_memory_connections()
    encrypted_snapshot = db_path.read_bytes()

    os.replace(db_path, bak_path)
    _seed_plain(staging_path)
    assert not db_path.exists()
    assert is_plain_sqlite_file(str(staging_path))
    assert is_encrypted_fitness_envelope(str(bak_path))

    assert _recover_fitness_db_from_interrupted_save(container)
    assert db_path.read_bytes() == encrypted_snapshot
    assert staging_path.is_file()
    assert is_plain_sqlite_file(str(staging_path))


def test_recovery_does_not_promote_plaintext_bak_when_vault_on(tmp_path):
    container = _encrypted_journal_profile(tmp_path)
    db_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    _seed_plain(str(bak_path))
    assert not db_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not db_path.exists()
    assert bak_path.is_file()
    assert is_plain_sqlite_file(str(bak_path))


def test_ordered_candidates_encrypted_bak_before_plaintext_staging(tmp_path):
    container = _encrypted_journal_profile(tmp_path)
    live_path = str(tmp_path / "fitness.db")
    staging = tmp_path / "fitness.db.integral-enc-new"
    bak = tmp_path / "fitness.db.bak"
    db_path = tmp_path / "fitness.db"
    passphrase = "vault-pass-485-r5-order"
    _seed_plain(str(db_path))
    prepare_plain_sqlite_for_encrypt_migration(str(db_path))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    migrate_plain_to_encrypted_if_needed(str(db_path), passphrase=passphrase)
    clear_all_memory_connections()
    os.replace(db_path, bak)
    _seed_plain(staging)

    ordered = _ordered_fitness_recovery_candidates(container, live_path)
    assert ordered == [str(bak)]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_recovery_rejects_symlink_candidates(tmp_path):
    container = str(tmp_path)
    live_path = tmp_path / "fitness.db"
    bak_path = tmp_path / "fitness.db.bak"
    real = tmp_path / "real-fitness.db.bak"
    _seed_plain(str(real))
    bak_path.symlink_to(real)
    assert not live_path.exists()

    assert _recover_fitness_db_from_interrupted_save(container) is False
    assert not live_path.exists()


def test_bak_recovery_deferred_while_pre_restore_snap_present_plain(tmp_path):
    live = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    snap = tmp_path / "fitness.db.pre-restore-snap"
    _seed_plain_tag(bak, b"stale-bak-workouts")
    _seed_plain_tag(snap, b"snap-newer-workouts")
    assert not live.exists()
    assert _fitness_bak_recovery_deferred(str(tmp_path), str(live))
    assert _recover_fitness_db_from_interrupted_save(str(tmp_path)) is False
    assert not live.exists()


def test_startup_sweep_restores_snap_not_stale_bak_plain(tmp_path, monkeypatch):
    live = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    snap = tmp_path / "fitness.db.pre-restore-snap"
    aside = tmp_path / "fitness.db.unreadable-test-aside"
    _seed_plain_tag(bak, b"stale-bak-workouts")
    _seed_plain_tag(snap, b"snap-newer-workouts")
    _seed_plain_tag(aside, b"interrupted-live")
    assert not live.exists()
    _patch_journal_sweep_targets(monkeypatch, tmp_path)

    _run_startup_sweep_sequence()

    assert live.is_file()
    assert b"snap-newer-workouts" in live.read_bytes()
    assert not snap.exists()


def test_startup_sweep_restores_snap_not_stale_bak_encrypted(tmp_path, monkeypatch):
    live = tmp_path / "fitness.db"
    bak = tmp_path / "fitness.db.bak"
    snap = tmp_path / "fitness.db.pre-restore-snap"
    passphrase = "vault-pass-snap-priority"
    _encrypted_journal_profile(tmp_path)
    _seed_plain(str(live))
    prepare_plain_sqlite_for_encrypt_migration(str(live))
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    migrate_plain_to_encrypted_if_needed(str(live), passphrase=passphrase)
    clear_all_memory_connections()
    os.replace(live, bak)
    assert is_encrypted_fitness_envelope(str(bak))
    _seed_plain_tag(snap, b"snap-newer-workouts-enc")
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    assert not live.exists()
    _patch_journal_sweep_targets(monkeypatch, tmp_path)

    _run_startup_sweep_sequence()

    assert live.is_file()
    assert b"snap-newer-workouts-enc" in live.read_bytes()
    assert not snap.exists()
    assert bak.is_file()
    assert is_encrypted_fitness_envelope(str(bak))