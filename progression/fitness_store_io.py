"""Encrypted on-disk fitness store (in-memory SQLite + vault envelope) — #392."""

from __future__ import annotations

import base64
import contextlib
import gc
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Iterator

from vault import (
    CRYPTO_AVAILABLE,
    PassphraseRequiredError,
    PlaintextJournalDowngradeRefusedError,
    WrongPassphraseError,
    _existing_salt,
    _save_lock,
    decrypt_payload,
    encrypt_payload,
    is_encrypted_file,
    plaintext_journal_downgrade_allowed,
)


def _journal_path_for_fitness_container(container_dir: str) -> str:
    import profiles

    return profiles.journal_path_for_profile_container(container_dir)

if TYPE_CHECKING:
    pass

_SQLITE_HEADER = b"SQLite format 3\x00"
_FITNESS_STORE_KIND = "integral_fitness_sqlite_v1"
_MIGRATE_BACKUP_SUFFIX = ".pre-vault-migrate-"
_ENCRYPTED_STAGING_SUFFIX = ".integral-enc-new"

_plaintext_downgrade_allow = threading.local()
_autopersist_suppress = threading.local()
_vault_encryption_enabled = False
_vault_passphrase: str | None = None
_memory_by_path: dict[str, sqlite3.Connection] = {}
_load_lock = threading.Lock()


class PlaintextFitnessDowngradeRefusedError(Exception):
    """Plaintext fitness write blocked while vault expects encrypted store."""

    def __init__(self) -> None:
        super().__init__("Could not save workout data.")


class FitnessStorePassphraseError(Exception):
    """Passphrase missing or incorrect for the workout store."""


class FitnessStoreLockError(OSError):
    """Workout store file is open elsewhere (Windows share lock)."""


def configure_fitness_vault(*, encryption_enabled: bool, passphrase: str | None) -> None:
    global _vault_encryption_enabled, _vault_passphrase
    _vault_encryption_enabled = bool(encryption_enabled)
    _vault_passphrase = passphrase


def fitness_vault_encryption_enabled() -> bool:
    return _vault_encryption_enabled


def fitness_vault_active() -> bool:
    """Vault encryption is on and this session has the passphrase."""
    return _vault_encryption_enabled and bool(_vault_passphrase)


def fitness_vault_passphrase() -> str | None:
    return _vault_passphrase


@contextlib.contextmanager
def allow_plaintext_fitness_downgrade() -> Iterator[None]:
    depth = getattr(_plaintext_downgrade_allow, "value", 0)
    _plaintext_downgrade_allow.value = depth + 1
    try:
        yield
    finally:
        _plaintext_downgrade_allow.value = depth


def plaintext_fitness_downgrade_allowed() -> bool:
    return getattr(_plaintext_downgrade_allow, "value", 0) > 0


@contextlib.contextmanager
def suppress_fitness_vault_autopersist() -> Iterator[None]:
    """Skip persist-on-commit while merging workouts in memory (#424)."""
    depth = getattr(_autopersist_suppress, "value", 0)
    _autopersist_suppress.value = depth + 1
    try:
        yield
    finally:
        _autopersist_suppress.value = depth


def fitness_vault_autopersist_suppressed() -> bool:
    return getattr(_autopersist_suppress, "value", 0) > 0


def is_plain_sqlite_file(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER
    except OSError:
        return False


_workout_backup_restore_failed: set[str] = set()


def _fitness_container_key(container_dir: str) -> str:
    return os.path.normcase(os.path.normpath(container_dir))


def clear_workout_backup_restore_failed_flags() -> None:
    """Test helper — reset startup restore-failure markers."""
    _workout_backup_restore_failed.clear()


def _mark_workout_backup_restore_failed(container_dir: str) -> None:
    _workout_backup_restore_failed.add(_fitness_container_key(container_dir))


def _sqlite_immutable_readonly_uri(db_path: str) -> str:
    from urllib.parse import quote

    path_for_uri = os.path.abspath(db_path).replace("\\", "/")
    if not path_for_uri.startswith("/") and len(path_for_uri) >= 2 and path_for_uri[1] == ":":
        path_for_uri = f"/{path_for_uri}"
    return f"file:{quote(path_for_uri, safe='/')}?mode=ro&immutable=1"


def _plain_sqlite_passes_quick_check(path: str) -> bool:
    if not is_plain_sqlite_file(path):
        return False
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(_sqlite_immutable_readonly_uri(path), uri=True, timeout=5.0)
        row = conn.execute("PRAGMA quick_check").fetchone()
        return bool(row) and str(row[0]).lower() == "ok"
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()


def _maybe_mark_failed_plaintext_fitness_backup_restore(
    container_dir: str,
    live_path: str,
) -> None:
    from vault import plaintext_fitness_recovery_permitted

    if os.path.isfile(live_path):
        return
    if _fitness_bak_recovery_deferred(container_dir, live_path):
        return
    journal_path = _journal_path_for_fitness_container(container_dir)
    if not plaintext_fitness_recovery_permitted(journal_path):
        return
    bak_path = f"{live_path}.bak"
    if not os.path.isfile(bak_path):
        return
    if _plain_sqlite_passes_quick_check(bak_path):
        return
    _mark_workout_backup_restore_failed(container_dir)


def is_encrypted_fitness_envelope(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    if is_plain_sqlite_file(path):
        return False
    return is_encrypted_file(path)


def on_disk_fitness_is_encrypted(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    if is_encrypted_fitness_envelope(path):
        return True
    if is_plain_sqlite_file(path):
        return False
    return False


def _fitness_artifact_paths(db_path: str) -> tuple[str, str, str]:
    return (db_path, f"{db_path}.tmp", f"{db_path}.bak")


def _assert_plain_fitness_save_allowed(path: str, *, encrypted: bool) -> None:
    if encrypted:
        return
    if plaintext_fitness_downgrade_allowed():
        return
    if is_encrypted_fitness_envelope(path):
        raise PlaintextFitnessDowngradeRefusedError()
    bak_path = f"{path}.bak"
    if os.path.exists(bak_path) and is_encrypted_fitness_envelope(bak_path):
        raise PlaintextFitnessDowngradeRefusedError()


def _remove_mismatched_fitness_backup(path: str, *, encrypted: bool) -> None:
    bak_path = f"{path}.bak"
    if not os.path.isfile(path):
        return
    if not os.path.exists(bak_path):
        return
    bak_encrypted = is_encrypted_fitness_envelope(bak_path)
    mismatch = (encrypted and not bak_encrypted) or (not encrypted and bak_encrypted)
    if not mismatch:
        return
    if encrypted and not bak_encrypted and _preserved_plaintext_fitness_backup_present(path):
        return
    try:
        os.remove(bak_path)
    except OSError:
        pass


def _is_fitness_migrate_artifact_name(name: str) -> bool:
    if not name.startswith("fitness.db"):
        return False
    markers = (
        ".pre-vault-migrate-",
        ".plain-install-hold-",
        ".migrate-plain-src-",
        _ENCRYPTED_STAGING_SUFFIX,
    )
    return any(marker in name for marker in markers)


def _fitness_migrate_artifact_safe_to_remove(
    name: str,
    *,
    live_encrypted: bool,
    allow_plain_recovery: bool,
) -> bool:
    """Whether a migrate/install leftover file may be deleted (#466, #517)."""
    if not _is_fitness_migrate_artifact_name(name):
        return False
    if not live_encrypted:
        return False
    if ".plain-install-hold-" in name and not allow_plain_recovery:
        return False
    return True


def _try_recover_fitness_db_from_install_hold(container_dir: str) -> None:
    from vault import plaintext_fitness_recovery_permitted

    journal_path = _journal_path_for_fitness_container(container_dir)
    if not plaintext_fitness_recovery_permitted(journal_path):
        return
    live_path = os.path.join(container_dir, "fitness.db")
    if os.path.isfile(live_path):
        return
    try:
        names = os.listdir(container_dir)
    except OSError:
        return
    for name in names:
        if ".plain-install-hold-" not in name:
            continue
        hold_path = os.path.join(container_dir, name)
        if not _plain_sqlite_passes_quick_check(hold_path):
            continue
        with contextlib.suppress(OSError):
            os.replace(hold_path, live_path)
        return


def _fitness_recovery_candidate_kind(path: str) -> str | None:
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    if is_encrypted_fitness_envelope(path):
        return "encrypted"
    if is_plain_sqlite_file(path):
        if not _plain_sqlite_passes_quick_check(path):
            return None
        return "plain"
    return None


def _ordered_fitness_recovery_candidates(
    container_dir: str,
    live_path: str,
) -> list[str]:
    from vault import plaintext_fitness_recovery_permitted

    journal_path = _journal_path_for_fitness_container(container_dir)
    allow_plain_recovery = plaintext_fitness_recovery_permitted(journal_path)
    staging_path = f"{live_path}{_ENCRYPTED_STAGING_SUFFIX}"
    bak_path = f"{live_path}.bak"
    ranked: list[tuple[tuple[int, int], str]] = []
    for path in (staging_path, bak_path):
        kind = _fitness_recovery_candidate_kind(path)
        if kind is None:
            continue
        if kind == "plain" and not allow_plain_recovery:
            continue
        prefer_encrypted = 0 if kind == "encrypted" else 1
        prefer_bak = 0 if path == bak_path else 1
        ranked.append(((prefer_encrypted, prefer_bak), path))
    ranked.sort(key=lambda item: item[0])
    return [path for _key, path in ranked]


_SKIPPED_PLAINTEXT_FITNESS_BAK_USER_MSG = (
    "Integral kept a plaintext workout backup because your journal is encrypted "
    "or Integral could not confirm whether it is encrypted. That backup was not "
    "restored. New workouts are saved encrypted; the older backup was not deleted."
)

_PLAINTEXT_FITNESS_BAK_HELD_TAG = ".plaintext-held"


def _plaintext_fitness_bak_preserve_on_disk(live_path: str) -> bool:
    """True when a plaintext ``.bak`` must not be promoted or deleted (#517)."""
    container_dir = os.path.dirname(live_path) or "."
    journal_path = _journal_path_for_fitness_container(container_dir)
    from vault import effective_journal_encryption_state

    journal_state = effective_journal_encryption_state(journal_path)
    bak_path = f"{live_path}.bak"
    if not (os.path.isfile(bak_path) and is_plain_sqlite_file(bak_path)):
        return False
    if journal_state is False:
        return False
    if os.path.isfile(live_path) and is_encrypted_fitness_envelope(live_path):
        return False
    return True


def _quarantine_skipped_plaintext_fitness_bak(container_dir: str, live_path: str) -> None:
    """Move a skipped plaintext ``.bak`` to a held name before encrypted live is created (#517)."""
    from vault import plaintext_fitness_recovery_permitted

    journal_path = _journal_path_for_fitness_container(container_dir)
    if plaintext_fitness_recovery_permitted(journal_path):
        return
    if os.path.isfile(live_path):
        return
    _relocate_plaintext_fitness_bak_for_encrypted_save(live_path, force=True)


def _relocate_plaintext_fitness_bak_for_encrypted_save(
    live_path: str,
    *,
    force: bool = False,
) -> None:
    """Move a preserved plaintext ``.bak`` aside before encrypted rotate/save touches it."""
    if not force and not _plaintext_fitness_bak_preserve_on_disk(live_path):
        return
    bak_path = f"{live_path}.bak"
    if not (os.path.isfile(bak_path) and is_plain_sqlite_file(bak_path)):
        return
    held_path = _next_nonexistent_fitness_sibling(f"{bak_path}{_PLAINTEXT_FITNESS_BAK_HELD_TAG}")
    os.replace(bak_path, held_path)


def _plain_fitness_bak_must_survive_encrypted_rotate(live_path: str) -> bool:
    """True when a plaintext ``.bak`` must not be removed during encrypted live rotation."""
    from vault import plaintext_fitness_recovery_permitted

    container_dir = os.path.dirname(live_path) or "."
    journal_path = _journal_path_for_fitness_container(container_dir)
    bak_path = f"{live_path}.bak"
    if not (os.path.isfile(bak_path) and is_plain_sqlite_file(bak_path)):
        return False
    if _preserved_plaintext_fitness_backup_present(live_path):
        return True
    if _fitness_bak_recovery_deferred(container_dir, live_path):
        return True
    if not plaintext_fitness_recovery_permitted(journal_path):
        return True
    return False


def _preserved_plaintext_fitness_backup_present(live_path: str) -> bool:
    if _plaintext_fitness_bak_preserve_on_disk(live_path):
        return True
    parent = os.path.dirname(live_path) or "."
    base = os.path.basename(live_path)
    prefix = f"{base}.bak{_PLAINTEXT_FITNESS_BAK_HELD_TAG}"
    try:
        for name in os.listdir(parent):
            if name.startswith(prefix):
                candidate = os.path.join(parent, name)
                if is_plain_sqlite_file(candidate):
                    return True
    except OSError:
        return False
    return False


def message_for_skipped_plaintext_fitness_backup(container_dir: str) -> str | None:
    """User-facing note when a plaintext ``.bak`` remains after startup recovery (#517)."""
    from vault import plaintext_fitness_recovery_permitted

    journal_path = _journal_path_for_fitness_container(container_dir)
    live_path = os.path.join(container_dir, "fitness.db")
    if plaintext_fitness_recovery_permitted(journal_path):
        return None
    if not _preserved_plaintext_fitness_backup_present(live_path):
        return None
    if not os.path.isfile(live_path) and _ordered_fitness_recovery_candidates(
        container_dir, live_path
    ):
        return None
    return _SKIPPED_PLAINTEXT_FITNESS_BAK_USER_MSG


_WORKOUTS_COULD_NOT_BE_RESTORED_MSG = (
    "Your workouts could not be restored from the backup. The backup file was left on disk."
)


def message_for_failed_plaintext_fitness_backup_restore(container_dir: str) -> str | None:
    """User-facing note when a plain ``.bak`` exists but could not be promoted (#517)."""
    key = _fitness_container_key(container_dir)
    if key in _workout_backup_restore_failed:
        return _WORKOUTS_COULD_NOT_BE_RESTORED_MSG
    from vault import plaintext_fitness_recovery_permitted

    journal_path = _journal_path_for_fitness_container(container_dir)
    if not plaintext_fitness_recovery_permitted(journal_path):
        return None
    live_path = os.path.join(container_dir, "fitness.db")
    if os.path.isfile(live_path):
        return None
    if _fitness_bak_recovery_deferred(container_dir, live_path):
        return None
    bak_path = f"{live_path}.bak"
    if not os.path.isfile(bak_path):
        return None
    if is_plain_sqlite_file(bak_path):
        return None
    return _WORKOUTS_COULD_NOT_BE_RESTORED_MSG


def consume_workout_backup_restore_failed_message(container_dir: str) -> str | None:
    """Return and clear the startup could-not-restore message when flagged."""
    msg = message_for_failed_plaintext_fitness_backup_restore(container_dir)
    if msg is None:
        return None
    key = _fitness_container_key(container_dir)
    if key in _workout_backup_restore_failed:
        _workout_backup_restore_failed.discard(key)
    return msg


_FITNESS_RESTORE_SNAP_SUFFIX = ".pre-restore-snap"
_FITNESS_ROLLBACK_MARKER_BASENAME = ".integral-restore-rollback-pending.json"


def _fitness_bak_recovery_deferred(container_dir: str, live_path: str) -> bool:
    """True when a restore snap or rollback marker must run before ``.bak`` recovery."""
    snap_path = f"{live_path}{_FITNESS_RESTORE_SNAP_SUFFIX}"
    if os.path.isfile(snap_path):
        return True
    marker_path = os.path.join(container_dir, _FITNESS_ROLLBACK_MARKER_BASENAME)
    if not os.path.isfile(marker_path):
        return False
    try:
        with open(marker_path, encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict):
            return True
        artifacts = payload.get("artifacts")
        if not isinstance(artifacts, list):
            return True
        return "fitness.db" in artifacts
    except (OSError, json.JSONDecodeError, TypeError):
        return True


def _recover_fitness_db_from_interrupted_save(container_dir: str) -> bool:
    """Restore missing live workout store from staging or ``.bak`` before open."""
    _try_recover_fitness_db_from_install_hold(container_dir)
    live_path = os.path.join(container_dir, "fitness.db")
    if os.path.isfile(live_path):
        return False
    if _fitness_bak_recovery_deferred(container_dir, live_path):
        return False
    for candidate in _ordered_fitness_recovery_candidates(container_dir, live_path):
        try:
            with _save_lock:
                release_fitness_store_path_for_disk_replace(live_path)
                _os_replace_with_lock_retry(candidate, live_path, lock_path=candidate)
            return True
        except OSError:
            continue
    _maybe_mark_failed_plaintext_fitness_backup_restore(container_dir, live_path)
    return False


def sweep_fitness_save_artifacts_at_startup() -> None:
    """Recover interrupted encrypted saves before any profile workout store opens."""
    import profiles

    profiles.ensure_app_structure()
    seen: set[str] = set()
    for row in profiles.list_profiles():
        try:
            profile_id = profiles.require_safe_profile_id(row.get("id"))
        except (ValueError, TypeError, AttributeError):
            continue
        container_dir = profiles.get_profile_dir(profile_id)
        key = os.path.normcase(os.path.normpath(container_dir))
        if key in seen:
            continue
        seen.add(key)
        _recover_fitness_db_from_interrupted_save(container_dir)
        live_path = os.path.join(container_dir, "fitness.db")
        _quarantine_skipped_plaintext_fitness_bak(container_dir, live_path)
        _remove_stale_plaintext_fitness_bak_at_startup(container_dir, live_path)


def _remove_stale_plaintext_fitness_bak_at_startup(container_dir: str, live_path: str) -> None:
    """Drop a plaintext ``.bak`` when the live workout store is already encrypted (#466)."""
    if _fitness_bak_recovery_deferred(container_dir, live_path):
        return
    if _plaintext_fitness_bak_preserve_on_disk(live_path):
        return
    if _preserved_plaintext_fitness_backup_present(live_path):
        return
    if not os.path.isfile(live_path) or not is_encrypted_fitness_envelope(live_path):
        return
    bak_path = f"{live_path}.bak"
    if os.path.islink(bak_path) or not os.path.isfile(bak_path):
        return
    if is_encrypted_fitness_envelope(bak_path):
        return
    if not is_plain_sqlite_file(bak_path):
        return
    with contextlib.suppress(OSError):
        os.remove(bak_path)


def sweep_fitness_migrate_backups(container_dir: str) -> None:
    """Remove leftover pre-vault / encrypt migrate copies in a profile folder."""
    _recover_fitness_db_from_interrupted_save(container_dir)
    live_path = os.path.join(container_dir, "fitness.db")
    _quarantine_skipped_plaintext_fitness_bak(container_dir, live_path)
    live_encrypted = os.path.isfile(live_path) and is_encrypted_fitness_envelope(live_path)
    from vault import plaintext_fitness_recovery_permitted

    journal_path = _journal_path_for_fitness_container(container_dir)
    allow_plain_recovery = plaintext_fitness_recovery_permitted(journal_path)
    try:
        names = os.listdir(container_dir)
    except OSError:
        return
    for name in names:
        if not _fitness_migrate_artifact_safe_to_remove(
            name,
            live_encrypted=live_encrypted,
            allow_plain_recovery=allow_plain_recovery,
        ):
            continue
        try:
            os.remove(os.path.join(container_dir, name))
        except OSError:
            pass
    _remove_stale_plaintext_fitness_bak_at_startup(container_dir, live_path)


def _remove_fitness_sqlite_sidecars(db_path: str) -> None:
    for suffix in ("-wal", "-journal", "-shm"):
        sidecar = f"{db_path}{suffix}"
        if os.path.lexists(sidecar):
            try:
                os.remove(sidecar)
            except OSError:
                pass


def _release_plain_sqlite_disk_lock(db_path: str) -> None:
    """Drop cached handles and checkpoint WAL before rotating a plain on-disk SQLite file."""
    drop_memory_connection(db_path)
    gc.collect()
    if not os.path.isfile(db_path) or not is_plain_sqlite_file(db_path):
        return
    probe: sqlite3.Connection | None = None
    try:
        probe = sqlite3.connect(db_path, timeout=5.0)
        with contextlib.suppress(sqlite3.Error):
            probe.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass
    finally:
        if probe is not None:
            with contextlib.suppress(sqlite3.Error):
                probe.close()
    gc.collect()
    _remove_fitness_sqlite_sidecars(db_path)


def release_fitness_store_path_for_disk_replace(path: str) -> None:
    """Drop cached handles before os.replace/remove on the workout store (Windows share locks)."""
    clear_all_memory_connections()
    gc.collect()
    if is_plain_sqlite_file(path):
        _release_plain_sqlite_disk_lock(path)
    elif sys.platform == "win32":
        time.sleep(0.05)


def prepare_plain_sqlite_for_encrypt_migration(db_path: str) -> None:
    """Release handles on a plain on-disk fitness store before encrypting it."""
    release_fitness_store_path_for_disk_replace(db_path)
    if sys.platform == "win32":
        time.sleep(0.05)


def _os_replace_with_lock_retry(
    src: str,
    dst: str,
    *,
    lock_path: str | None = None,
) -> None:
    from progression.sessions import is_fitness_db_lock_error

    path = lock_path or dst
    max_attempts = 12 if sys.platform == "win32" else 4
    last_exc: OSError | None = None
    for attempt in range(max_attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            last_exc = exc
            if not is_fitness_db_lock_error(exc) or attempt >= max_attempts - 1:
                raise
            release_fitness_store_path_for_disk_replace(path)
            time.sleep(0.03 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def _atomic_copy_to_path(src: str, dst: str) -> None:
    """Copy ``src`` to ``dst`` via a flushed temp file and ``os.replace``."""
    directory = os.path.dirname(dst) or "."
    os.makedirs(directory, exist_ok=True)
    temp_path = f"{dst}.copy-{os.getpid()}-{os.urandom(4).hex()}"
    try:
        with open(src, "rb") as reader:
            payload = reader.read()
        with open(temp_path, "wb") as writer:
            writer.write(payload)
            writer.flush()
            os.fsync(writer.fileno())
        _os_replace_with_lock_retry(temp_path, dst, lock_path=dst)
    finally:
        if os.path.lexists(temp_path):
            with contextlib.suppress(OSError):
                os.remove(temp_path)


def _restore_workout_store_from_rotated_backup(bak_path: str, live_path: str) -> None:
    """Put the pre-save live store back when staging install fails after rotate."""
    if not os.path.isfile(bak_path):
        return
    try:
        _os_replace_with_lock_retry(bak_path, live_path, lock_path=bak_path)
    except OSError:
        _atomic_copy_to_path(bak_path, live_path)


def _rotate_live_fitness_to_backup(live_path: str, bak_path: str) -> None:
    """Move the live workout store aside to bak_path with lock retries."""
    from progression.sessions import is_fitness_db_lock_error

    if os.path.exists(bak_path):
        _remove_path_with_lock_retry(bak_path)
    release_fitness_store_path_for_disk_replace(live_path)
    max_attempts = 12 if sys.platform == "win32" else 4
    last_exc: OSError | None = None
    for attempt in range(max_attempts):
        try:
            os.replace(live_path, bak_path)
            if is_plain_sqlite_file(bak_path):
                _remove_fitness_sqlite_sidecars(live_path)
            return
        except OSError as exc:
            last_exc = exc
            if not is_fitness_db_lock_error(exc) or attempt >= max_attempts - 1:
                raise
            release_fitness_store_path_for_disk_replace(live_path)
            time.sleep(0.03 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def _install_encrypted_envelope_over_plain(
    dest: str,
    enc_src: str,
    *,
    assume_plain_dest: bool = False,
) -> None:
    """Replace a plain on-disk SQLite file with an encrypted envelope (migrate / first encrypt)."""
    from progression.sessions import is_fitness_db_lock_error

    if not os.path.isfile(enc_src):
        raise FileNotFoundError(enc_src)
    release_fitness_store_path_for_disk_replace(dest)
    hold = f"{dest}.plain-install-hold-{os.getpid()}"
    hold_file: str | None = None
    max_attempts = 14 if sys.platform == "win32" else 4
    last_exc: OSError | None = None
    for attempt in range(max_attempts):
        hold_moved_this_attempt = False
        try:
            dest_plain = assume_plain_dest or (
                os.path.isfile(dest) and is_plain_sqlite_file(dest)
            )
            if dest_plain and os.path.isfile(dest):
                if os.path.lexists(hold):
                    os.remove(hold)
                os.replace(dest, hold)
                hold_moved_this_attempt = True
                hold_file = hold
                _remove_fitness_sqlite_sidecars(dest)
            os.replace(enc_src, dest)
            _remove_fitness_sqlite_sidecars(dest)
            if hold_file and os.path.isfile(hold_file):
                with contextlib.suppress(ValueError, OSError):
                    _remove_plain_install_hold(hold_file)
            return
        except OSError as exc:
            last_exc = exc
            if (
                hold_moved_this_attempt
                and os.path.isfile(enc_src)
                and not os.path.lexists(dest)
                and hold_file
                and os.path.isfile(hold_file)
            ):
                try:
                    os.replace(hold_file, dest)
                except OSError:
                    pass
                else:
                    if os.path.isfile(dest):
                        hold_file = None
            if not is_fitness_db_lock_error(exc) or attempt >= max_attempts - 1:
                break
            release_fitness_store_path_for_disk_replace(dest)
            time.sleep(0.05 * (attempt + 1))
    if (
        last_exc is not None
        and not os.path.lexists(dest)
        and hold_file
        and os.path.isfile(hold_file)
        and is_plain_sqlite_file(hold_file)
    ):
        with contextlib.suppress(OSError):
            os.replace(hold_file, dest)
    raise FitnessStoreLockError(
        "Could not install encrypted workout store because the plain database is still open elsewhere."
    ) from last_exc


def _remove_plain_install_hold(hold_path: str) -> None:
    from progression.sessions import is_fitness_db_lock_error

    if not hold_path or not os.path.isfile(hold_path):
        return
    max_attempts = 6 if sys.platform == "win32" else 2
    for attempt in range(max_attempts):
        try:
            os.remove(hold_path)
            _remove_fitness_sqlite_sidecars(hold_path)
            return
        except OSError as exc:
            if not is_fitness_db_lock_error(exc) or attempt >= max_attempts - 1:
                raise ValueError(
                    "Workout store plaintext hold file could not be removed after encrypting."
                ) from exc
            gc.collect()
            time.sleep(0.02 * (attempt + 1))


def _move_plain_sqlite_aside_for_install(path: str) -> str | None:
    """Move a plain SQLite file aside so an encrypted envelope can replace the path (Windows)."""
    from progression.sessions import is_fitness_db_lock_error

    if not is_plain_sqlite_file(path):
        return None
    hold = f"{path}.plain-install-hold-{os.getpid()}"
    max_attempts = 8 if sys.platform == "win32" else 3
    last_exc: OSError | None = None
    for attempt in range(max_attempts):
        try:
            if os.path.lexists(hold):
                os.remove(hold)
            os.replace(path, hold)
            _remove_fitness_sqlite_sidecars(path)
            return hold
        except OSError as exc:
            last_exc = exc
            if not is_fitness_db_lock_error(exc) or attempt >= max_attempts - 1:
                break
            _release_plain_sqlite_disk_lock(path)
            time.sleep(0.02 * (attempt + 1))
    if last_exc is not None and not is_fitness_db_lock_error(last_exc):
        raise last_exc
    return None


def _remove_path_with_lock_retry(path: str) -> None:
    from progression.sessions import is_fitness_db_lock_error

    clear_all_memory_connections()
    if is_plain_sqlite_file(path):
        _release_plain_sqlite_disk_lock(path)
    max_attempts = 12 if sys.platform == "win32" else 4
    last_exc: OSError | None = None
    for attempt in range(max_attempts):
        try:
            if os.path.lexists(path):
                os.remove(path)
            if is_plain_sqlite_file(path) or os.path.isfile(f"{path}-wal"):
                _remove_fitness_sqlite_sidecars(path)
            return
        except OSError as exc:
            last_exc = exc
            if not is_fitness_db_lock_error(exc) or attempt >= max_attempts - 1:
                raise
            if is_plain_sqlite_file(path):
                _release_plain_sqlite_disk_lock(path)
            else:
                clear_all_memory_connections()
                gc.collect()
            time.sleep(0.03 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def _rotate_plain_fitness_file_aside(path: str, bak_path: str) -> None:
    from progression.sessions import is_fitness_db_lock_error

    if os.path.exists(bak_path):
        os.remove(bak_path)
    _release_plain_sqlite_disk_lock(path)
    last_exc: OSError | None = None
    max_attempts = 6 if sys.platform == "win32" else 3
    for attempt in range(max_attempts):
        try:
            os.replace(path, bak_path)
            return
        except OSError as exc:
            last_exc = exc
            if not is_fitness_db_lock_error(exc) or attempt >= max_attempts - 1:
                raise
            _release_plain_sqlite_disk_lock(path)
            time.sleep(0.03 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def _connection_from_plain_file(path: str, *, timeout: float) -> sqlite3.Connection:
    src = sqlite3.connect(path, timeout=timeout)
    try:
        mem = sqlite3.connect(":memory:")
        src.backup(mem)
        mem.row_factory = sqlite3.Row
        mem.execute("PRAGMA foreign_keys = ON")
        return mem
    finally:
        src.close()


def _decrypt_fitness_envelope(path: str, passphrase: str) -> bytes:
    with open(path, encoding="utf-8") as handle:
        envelope = json.load(handle)
    if not isinstance(envelope, dict) or not envelope.get("integral_encrypted"):
        raise ValueError("Workout store is not encrypted.")
    try:
        inner = decrypt_payload(envelope, passphrase)
    except WrongPassphraseError as exc:
        raise FitnessStorePassphraseError("That passphrase didn't work for your vault.") from exc
    inner_kind = inner.get("store")
    if inner_kind != _FITNESS_STORE_KIND:
        raise ValueError("Workout store envelope is not recognized.")
    raw_b64 = inner.get("bytes_b64")
    if not isinstance(raw_b64, str):
        raise ValueError("Workout store payload is invalid.")
    return base64.b64decode(raw_b64)


def _memory_connection_from_blob(blob: bytes) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.deserialize(blob)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _serialize_connection(conn: sqlite3.Connection) -> bytes:
    return conn.serialize()


def _encrypt_fitness_blob(blob: bytes, passphrase: str, *, salt: bytes | None) -> dict[str, Any]:
    payload = {"store": _FITNESS_STORE_KIND, "bytes_b64": base64.b64encode(blob).decode("ascii")}
    return encrypt_payload(payload, passphrase, salt=salt)


def _release_conn_after_snapshot(conn: sqlite3.Connection, path: str) -> None:
    if _memory_by_path.get(path) is conn:
        drop_memory_connection(path)
    else:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_fitness_store_file(
    path: str,
    conn: sqlite3.Connection,
    *,
    encrypted: bool,
    passphrase: str | None,
) -> None:
    _assert_plain_fitness_save_allowed(path, encrypted=encrypted)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with _save_lock:
        if encrypted:
            if not passphrase:
                raise PassphraseRequiredError("Passphrase required to save encrypted workout store.")
            salt = _existing_salt(path)
            blob = _serialize_connection(conn)
            _release_conn_after_snapshot(conn, path)
            to_write = _encrypt_fitness_blob(blob, passphrase, salt=salt)
        else:
            _export_connection_to_plain_file(conn, path)
            _remove_fitness_sqlite_sidecars(path)
            return

        temp_path = f"{path}{_ENCRYPTED_STAGING_SUFFIX}"
        bak_path = f"{path}.bak"
        try:
            if os.path.exists(path):
                _relocate_plaintext_fitness_bak_for_encrypted_save(path)
            if os.path.lexists(temp_path):
                os.remove(temp_path)
            with open(temp_path, "w", encoding="utf-8") as handle:
                json.dump(to_write, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            if os.path.exists(path) and is_plain_sqlite_file(path):
                _install_encrypted_envelope_over_plain(
                    path, temp_path, assume_plain_dest=True
                )
            elif os.path.exists(path):
                if _plain_fitness_bak_must_survive_encrypted_rotate(path):
                    _relocate_plaintext_fitness_bak_for_encrypted_save(path, force=True)
                elif os.path.exists(bak_path):
                    _remove_path_with_lock_retry(bak_path)
                _atomic_copy_to_path(path, bak_path)
                _os_replace_with_lock_retry(temp_path, path, lock_path=path)
            else:
                _os_replace_with_lock_retry(temp_path, path, lock_path=path)
            _remove_fitness_sqlite_sidecars(path)
            if os.path.isfile(path):
                _remove_mismatched_fitness_backup(path, encrypted=True)
                if not _preserved_plaintext_fitness_backup_present(path):
                    with contextlib.suppress(OSError):
                        if os.path.exists(bak_path):
                            os.remove(bak_path)
        except Exception:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            if not os.path.lexists(path) and os.path.exists(bak_path):
                _restore_workout_store_from_rotated_backup(bak_path, path)
            raise


def _export_connection_to_plain_file(conn: sqlite3.Connection, dest_path: str) -> None:
    cached = _memory_by_path.get(dest_path)
    temp_path = f"{dest_path}.tmp"
    bak_path = f"{dest_path}.bak"
    rotated = False
    try:
        if os.path.exists(dest_path) and is_plain_sqlite_file(dest_path):
            probe = sqlite3.connect(dest_path)
            probe.close()
        out = sqlite3.connect(temp_path)
        try:
            conn.backup(out)
            out.commit()
        finally:
            out.close()
        _release_conn_after_snapshot(conn, dest_path)
        if os.path.exists(dest_path):
            _rotate_plain_fitness_file_aside(dest_path, bak_path)
            rotated = True
        os.replace(temp_path, dest_path)
        _remove_mismatched_fitness_backup(dest_path, encrypted=False)
    except Exception:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        if rotated and os.path.exists(bak_path) and not os.path.exists(dest_path):
            try:
                os.replace(bak_path, dest_path)
            except OSError:
                pass
        raise
    finally:
        _remove_fitness_sqlite_sidecars(dest_path)


def replace_plain_file_with_encrypted_envelope(path: str, *, passphrase: str) -> None:
    """Replace a plain SQLite workout file with an encrypted on-disk envelope."""
    conn = _connection_from_plain_file(path, timeout=10.0)
    try:
        save_fitness_store_file(path, conn, encrypted=True, passphrase=passphrase)
    finally:
        conn.close()


def export_plain_sqlite_copy(
    source_path: str,
    dest_path: str,
    *,
    passphrase: str | None,
) -> None:
    """Write a plain SQLite file from on-disk store (plain or encrypted envelope)."""
    if is_encrypted_fitness_envelope(source_path):
        if not passphrase:
            raise PassphraseRequiredError("Passphrase required for encrypted workout store.")
        blob = _decrypt_fitness_envelope(source_path, passphrase)
        conn = _memory_connection_from_blob(blob)
        try:
            _export_connection_to_plain_file(conn, dest_path)
        finally:
            conn.close()
        return
    if os.path.isfile(source_path):
        shutil.copy2(source_path, dest_path)
        return
    raise FileNotFoundError(source_path)


def _verified_migrate_backup_path(db_path: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{db_path}{_MIGRATE_BACKUP_SUFFIX}{stamp}"


def _verify_plain_sqlite(path: str) -> bool:
    if not is_plain_sqlite_file(path):
        return False
    conn = None
    try:
        conn = sqlite3.connect(path)
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return bool(row) and str(row[0]).lower() == "ok"
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            conn.close()


def migrate_plain_to_encrypted_if_needed(db_path: str, *, passphrase: str) -> bool:
    """Encrypt an existing plain SQLite workout store; verified backup first."""
    if not os.path.isfile(db_path):
        return False
    if is_encrypted_fitness_envelope(db_path):
        return False
    if not is_plain_sqlite_file(db_path):
        return False
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Install cryptography: pip install cryptography")

    clear_all_memory_connections()
    gc.collect()
    backup_path = _verified_migrate_backup_path(db_path)
    read_path = db_path
    staging_path = f"{db_path}.migrate-plain-src-{os.getpid()}"
    migrated_ok = False
    try:
        try:
            shutil.copy2(db_path, backup_path)
            shutil.copy2(db_path, staging_path)
            read_path = staging_path
        except OSError as exc:
            from progression.sessions import is_fitness_db_lock_error

            if is_fitness_db_lock_error(exc):
                raise FitnessStoreLockError(
                    "Could not encrypt the workout store because the file is open elsewhere. "
                    "Close other apps using it and try again."
                ) from exc
            raise
        if not _verify_plain_sqlite(backup_path):
            raise ValueError("Workout store backup verification failed; nothing was changed.")

        conn = _connection_from_plain_file(read_path, timeout=10.0)
        closed = False
        try:
            salt = _existing_salt(db_path)
            blob = _serialize_connection(conn)
            conn.close()
            closed = True
            drop_memory_connection(db_path)
            clear_all_memory_connections()
            gc.collect()
            to_write = _encrypt_fitness_blob(blob, passphrase, salt=salt)
            enc_path = f"{db_path}{_ENCRYPTED_STAGING_SUFFIX}"
            if os.path.lexists(enc_path):
                os.remove(enc_path)
            with open(enc_path, "w", encoding="utf-8") as handle:
                json.dump(to_write, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            bak_path = f"{db_path}.bak"
            if os.path.exists(bak_path):
                os.remove(bak_path)
            shutil.copy2(backup_path, bak_path)
            _install_encrypted_envelope_over_plain(
                db_path, enc_path, assume_plain_dest=True
            )
            _remove_mismatched_fitness_backup(db_path, encrypted=True)
            migrated_ok = True
        finally:
            if not closed:
                conn.close()
            drop_memory_connection(db_path)
            clear_all_memory_connections()
    except Exception:
        if os.path.isfile(backup_path):
            try:
                shutil.copy2(backup_path, db_path)
            except OSError:
                pass
        raise
    finally:
        if os.path.isfile(staging_path) and staging_path != db_path:
            with contextlib.suppress(OSError):
                os.remove(staging_path)
        if migrated_ok and os.path.isfile(backup_path):
            try:
                os.remove(backup_path)
            except OSError as exc:
                raise ValueError("Workout store migration backup could not be removed.") from exc
    return True


def drop_memory_connection(db_path: str) -> None:
    conn = _memory_by_path.pop(db_path, None)
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def clear_all_memory_connections() -> None:
    for path in list(_memory_by_path):
        drop_memory_connection(path)


def _next_nonexistent_fitness_sibling(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    if not ext:
        base = path
        ext = ""
    n = 1
    while True:
        candidate = f"{base}.aside-{n}{ext}"
        if not os.path.exists(candidate):
            return candidate
        n += 1


def move_encrypted_fitness_db_aside(db_path: str) -> str | None:
    """Move an encrypted on-disk ``fitness.db`` aside without overwriting an existing held file."""
    if os.path.islink(db_path):
        return None
    if not os.path.isfile(db_path) or not is_encrypted_fitness_envelope(db_path):
        return None
    aside = _next_nonexistent_fitness_sibling(f"{db_path}.encrypted-held")
    os.replace(db_path, aside)
    for suffix in ("-wal", "-shm", "-journal"):
        side = f"{db_path}{suffix}"
        if os.path.isfile(side) and not os.path.islink(side):
            with contextlib.suppress(OSError):
                os.remove(side)
    return aside


def active_profile_encrypted_fitness_db_present() -> bool:
    from progression.db import get_fitness_db_path

    path = get_fitness_db_path()
    if os.path.islink(path):
        return False
    return os.path.isfile(path) and is_encrypted_fitness_envelope(path)


def passphrase_unlocks_encrypted_fitness_db(db_path: str, passphrase: str) -> bool:
    if os.path.islink(db_path):
        return False
    return fitness_store_complete(db_path, passphrase=passphrase) is True


def sync_fitness_store_after_journal_reenable(passphrase: str) -> None:
    """Align workout store encryption with a re-enabled journal under the same passphrase."""
    from progression.db import get_fitness_db_path

    db_path = get_fitness_db_path()
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    if os.path.islink(db_path):
        return
    if is_encrypted_fitness_envelope(db_path):
        if not passphrase_unlocks_encrypted_fitness_db(db_path, passphrase):
            raise FitnessStorePassphraseError("Workout store passphrase mismatch.")
        drop_memory_connection(db_path)
        get_vault_memory_connection(db_path)
        return
    if is_plain_sqlite_file(db_path):
        migrate_plain_to_encrypted_if_needed(db_path, passphrase=passphrase)
        return


def get_vault_memory_connection(db_path: str, *, timeout: float = 5.0) -> sqlite3.Connection:
    if not fitness_vault_active():
        raise RuntimeError("Vault memory connection requested while vault is off.")
    passphrase = _vault_passphrase
    if not passphrase:
        raise FitnessStorePassphraseError("Unlock the vault first.")

    with _load_lock:
        existing = _memory_by_path.get(db_path)
        if existing is not None:
            return existing

        if is_encrypted_fitness_envelope(db_path):
            blob = _decrypt_fitness_envelope(db_path, passphrase)
            conn = _memory_connection_from_blob(blob)
        elif is_plain_sqlite_file(db_path):
            migrate_plain_to_encrypted_if_needed(db_path, passphrase=passphrase)
            blob = _decrypt_fitness_envelope(db_path, passphrase)
            conn = _memory_connection_from_blob(blob)
        elif not os.path.isfile(db_path):
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
        else:
            raise ValueError("Workout store on disk is not readable.")

        _memory_by_path[db_path] = conn
        return conn


def rewrap_fitness_envelope_passphrase(
    db_path: str,
    *,
    old_passphrase: str,
    new_passphrase: str,
) -> None:
    """Re-encrypt on-disk workout store after journal passphrase change (#392)."""
    if not os.path.isfile(db_path):
        return
    configure_fitness_vault(encryption_enabled=True, passphrase=old_passphrase)
    conn = _memory_by_path.get(db_path)
    if conn is None:
        if is_encrypted_fitness_envelope(db_path):
            blob = _decrypt_fitness_envelope(db_path, old_passphrase)
            conn = _memory_connection_from_blob(blob)
            _memory_by_path[db_path] = conn
        elif is_plain_sqlite_file(db_path):
            migrate_plain_to_encrypted_if_needed(db_path, passphrase=old_passphrase)
            if not is_encrypted_fitness_envelope(db_path):
                return
            conn = _memory_by_path.get(db_path)
            if conn is None:
                blob = _decrypt_fitness_envelope(db_path, old_passphrase)
                conn = _memory_connection_from_blob(blob)
                _memory_by_path[db_path] = conn
        else:
            return
    configure_fitness_vault(encryption_enabled=True, passphrase=new_passphrase)
    save_fitness_store_file(db_path, conn, encrypted=True, passphrase=new_passphrase)
    if is_encrypted_fitness_envelope(db_path):
        blob = _decrypt_fitness_envelope(db_path, new_passphrase)
        _memory_by_path[db_path] = _memory_connection_from_blob(blob)


def ensure_vault_fitness_on_disk_encrypted(db_path: str) -> None:
    """Load or migrate the workout store so the live file is an encrypted envelope."""
    if not fitness_vault_active():
        return
    passphrase = _vault_passphrase
    if not passphrase:
        raise FitnessStorePassphraseError("Unlock the vault first.")
    if is_encrypted_fitness_envelope(db_path):
        get_vault_memory_connection(db_path)
        return
    if is_plain_sqlite_file(db_path):
        migrate_plain_to_encrypted_if_needed(db_path, passphrase=passphrase)
        get_vault_memory_connection(db_path)
        return
    if not os.path.isfile(db_path):
        get_vault_memory_connection(db_path)
        persist_vault_memory_connection(db_path)


def persist_vault_memory_connection(db_path: str) -> None:
    if not fitness_vault_active():
        return
    passphrase = _vault_passphrase
    if not passphrase:
        raise FitnessStorePassphraseError("Unlock the vault first.")
    conn = _memory_by_path.get(db_path)
    if conn is None:
        ensure_vault_fitness_on_disk_encrypted(db_path)
        conn = _memory_by_path.get(db_path)
    if conn is None:
        return
    if not os.path.isfile(db_path):
        _quarantine_skipped_plaintext_fitness_bak(os.path.dirname(db_path) or ".", db_path)
    save_fitness_store_file(db_path, conn, encrypted=True, passphrase=passphrase)


def persist_active_profile_fitness_store(db_path: str, *, encrypted: bool, passphrase: str | None) -> None:
    """Flush in-memory store or no-op for plain file mode."""
    if fitness_vault_active() and encrypted:
        persist_vault_memory_connection(db_path)
        return
    conn = _memory_by_path.get(db_path)
    owned_conn: sqlite3.Connection | None = None
    if conn is None and on_disk_fitness_is_encrypted(db_path):
        if not passphrase:
            raise PassphraseRequiredError("Passphrase required for encrypted workout store.")
        conn = _memory_connection_from_blob(_decrypt_fitness_envelope(db_path, passphrase))
        owned_conn = conn
    if conn is None:
        return
    try:
        if encrypted and passphrase:
            save_fitness_store_file(db_path, conn, encrypted=True, passphrase=passphrase)
        elif plaintext_fitness_downgrade_allowed() or not on_disk_fitness_is_encrypted(db_path):
            with allow_plaintext_fitness_downgrade():
                save_fitness_store_file(db_path, conn, encrypted=False, passphrase=None)
        else:
            raise PlaintextFitnessDowngradeRefusedError()
    finally:
        if owned_conn is not None:
            owned_conn.close()
        if not (fitness_vault_active() and encrypted):
            drop_memory_connection(db_path)


def _prime_vault_merge_memory(staged_path: str, live_path: str, *, passphrase: str) -> sqlite3.Connection:
    """Load the live workout store in memory under ``staged_path`` (sync staging; #424)."""
    drop_memory_connection(staged_path)
    if is_encrypted_fitness_envelope(live_path):
        blob = _decrypt_fitness_envelope(live_path, passphrase)
        conn = _memory_connection_from_blob(blob)
    elif is_plain_sqlite_file(live_path):
        conn = _connection_from_plain_file(live_path, timeout=10.0)
    elif not os.path.isfile(live_path):
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
    else:
        raise ValueError("Workout store on disk is not readable.")
    _memory_by_path[staged_path] = conn
    return conn


def write_encrypted_fitness_envelope_file(
    dest_path: str,
    conn: sqlite3.Connection,
    *,
    passphrase: str,
    salt_source_path: str,
) -> None:
    """Write an encrypted fitness envelope without installing over the live workout path."""
    salt = _existing_salt(salt_source_path)
    blob = _serialize_connection(conn)
    to_write = _encrypt_fitness_blob(blob, passphrase, salt=salt)
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    temp_path = f"{dest_path}{_ENCRYPTED_STAGING_SUFFIX}"
    try:
        if os.path.lexists(temp_path):
            os.remove(temp_path)
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(to_write, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        if os.path.lexists(dest_path):
            os.remove(dest_path)
        os.replace(temp_path, dest_path)
        _remove_fitness_sqlite_sidecars(dest_path)
    except Exception:
        if os.path.exists(temp_path):
            with contextlib.suppress(OSError):
                os.remove(temp_path)
        raise


def build_vault_sync_staged_fitness(
    *,
    live_path: str,
    staged_path: str,
    passphrase: str,
    apply_merged: Callable[[Any], None],
) -> None:
    """Merge workouts in memory and stage only an encrypted envelope (#424)."""
    if not passphrase:
        raise PassphraseRequiredError("Passphrase required to stage encrypted workout store.")
    if not fitness_vault_active():
        configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    _prime_vault_merge_memory(staged_path, live_path, passphrase=passphrase)
    try:
        from progression.db import FitnessRepository

        repo = FitnessRepository(db_path=staged_path)
        repo.initialize()
        with suppress_fitness_vault_autopersist():
            apply_merged(repo)
        conn = _memory_by_path.get(staged_path)
        if conn is None:
            raise RuntimeError("Staged workout merge lost in-memory store.")
        write_encrypted_fitness_envelope_file(
            staged_path,
            conn,
            passphrase=passphrase,
            salt_source_path=live_path,
        )
    finally:
        drop_memory_connection(staged_path)


class PersistOnCommitConnection:
    """Wrap a SQLite connection to persist vault store after successful writes."""

    __slots__ = ("_changes_before", "_conn", "_db_path")

    def __init__(self, conn: sqlite3.Connection, db_path: str) -> None:
        self._conn = conn
        self._db_path = db_path
        self._changes_before = 0

    def __enter__(self) -> sqlite3.Connection:
        self._changes_before = self._conn.total_changes
        return self._conn

    def __exit__(self, exc_type, exc, tb) -> bool | None:
        if exc_type is not None:
            self._conn.rollback()
            return False
        self._conn.commit()
        if (
            fitness_vault_active()
            and not fitness_vault_autopersist_suppressed()
            and self._conn.total_changes > self._changes_before
        ):
            persist_vault_memory_connection(self._db_path)
        return False

    def close(self) -> None:
        """Shared in-memory connection must outlive short-lived UI holders."""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def open_sqlite_readonly(db_path: str, *, passphrase: str | None = None) -> sqlite3.Connection:
    """Open plain or encrypted fitness store read-only (for profile verification)."""
    if is_encrypted_fitness_envelope(db_path):
        if not passphrase:
            raise PassphraseRequiredError("Passphrase required for encrypted workout store.")
        blob = _decrypt_fitness_envelope(db_path, passphrase)
        conn = _memory_connection_from_blob(blob)
        return conn
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def fitness_store_complete(path: str, *, passphrase: str | None = None) -> bool | None:
    """True when workout store exists and is usable (plain SQLite or encrypted envelope)."""
    if not os.path.isfile(path):
        return None
    if is_encrypted_fitness_envelope(path):
        if not passphrase:
            return None
        try:
            blob = _decrypt_fitness_envelope(path, passphrase)
            conn = _memory_connection_from_blob(blob)
            row = conn.execute("PRAGMA integrity_check").fetchone()
            conn.close()
            return bool(row) and str(row[0]).lower() == "ok"
        except (FitnessStorePassphraseError, ValueError, sqlite3.Error):
            return None
    if is_plain_sqlite_file(path):
        return _verify_plain_sqlite(path)
    return None