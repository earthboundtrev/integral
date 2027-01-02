"""Backup & Restore dialog — encrypted export/import UI (#267, #268)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import unicodedata
import zipfile
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING, Callable, NamedTuple

import backup
import integral_io
import profile_journal_sync
import safety_backup
import sync_file_io
from busy_indicator import BusyIndicator, DEFAULT_DELAY_MS
from inline_validation import (
    focus_first_invalid,
    make_inline_error_label,
    set_field_error,
    wire_focusout_validation,
)
from paths import APP_VERSION, assistant_chats_file, creative_projects_dir
import ui_scroll
from ui_scroll import refresh_scroll_region
from vault import (
    BACKUP_PLAINTEXT_EXPORT_WARNING,
    CRYPTO_AVAILABLE,
    PassphraseRequiredError,
    WrongPassphraseError,
    _save_lock,
    backup_dialog_intro,
    is_encrypted_file,
    load_data_file,
    save_data_file,
)

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

BACKUP_WRONG_FILE_MSG = "This file isn't an Integral backup."
TYPED_PASSPHRASE_MIN_LEN = 12
MARKER_LOG_SCAN = "marker-backup-pass-267268"
GENERIC_BACKUP_ERROR = "Backup failed. Try again or check the application log."
GENERIC_RESTORE_ERROR = "Restore failed. Try again or check the application log."
GENERIC_RESTORE_SNAPSHOT_FAILED_MSG = (
    "Restore could not be prepared safely. Try again, or restart the application."
)
GENERIC_REENCRYPT_ERROR = (
    "Restore completed but could not secure your journal with encryption. "
    "Your previous journal file was kept."
)
VAULT_WRONG_PASSPHRASE_MSG = "That passphrase didn't work for your vault."
VAULT_PASSPHRASE_MISMATCH_MSG = "Passphrases don't match."
VAULT_UNLOCK_ENTRY_WIDTH = 24
_STARTUP_RESTORE_SNAP_DEFERRED_WARNING = (
    "A leftover restore safety copy could not be applied automatically."
)
GENERIC_RESTORE_PENDING_ROLLBACK_MSG = (
    "A previous restore recovery is still pending. Restart the app to finish recovery, "
    "then try restore again."
)
_ROLLBACK_PENDING_MARKER = ".integral-restore-rollback-pending.json"
_ROLLBACK_MARKER_VERSION = 1
_SQLITE_HEADER = b"SQLite format 3\x00"

_PATH_LIKE = re.compile(
    r"(?:/[A-Za-z0-9._\-]+)+|(?:[A-Za-z]:\\[^\s]+)|(?:~[^\s]+)"
)


def typed_passphrase_error(passphrase: str) -> str | None:
    if not passphrase.strip():
        return "Passphrase is required."
    if len(unicodedata.normalize("NFC", passphrase)) < TYPED_PASSPHRASE_MIN_LEN:
        return f"Passphrase must be at least {TYPED_PASSPHRASE_MIN_LEN} characters."
    return None


def resolve_export_passphrase(
    *,
    use_vault: bool,
    vault_unlocked: bool,
    vault_passphrase: str | None,
    typed_passphrase: str,
) -> str | None:
    if use_vault and vault_unlocked and vault_passphrase:
        return vault_passphrase
    return typed_passphrase


def _redact_banner_message(message: str) -> str:
    return _PATH_LIKE.sub("[…]", message).strip()


def _generic_error(exc: BaseException | None, *, context: str) -> str:
    if isinstance(exc, WrongPassphraseError):
        return str(exc)
    if isinstance(exc, PassphraseRequiredError):
        text = str(exc).strip()
        return text if text else "Passphrase required for encrypted backup."
    if exc is not None:
        text = _redact_banner_message(str(exc))
        if MARKER_LOG_SCAN in text or text:
            pass
    if context == "backup":
        return GENERIC_BACKUP_ERROR
    return GENERIC_RESTORE_ERROR


def _journal_snapshot_path(data_path: str) -> str:
    return f"{data_path}.pre-restore-snap"


def _snapshot_journal_if_present(data_path: str) -> str | None:
    return _snapshot_file_if_present(data_path)


def _remove_snapshot(snap: str | None) -> None:
    if snap and os.path.isfile(snap):
        try:
            os.remove(snap)
        except OSError:
            pass


def _pre_restore_snap_path(artifact_path: str) -> str:
    return f"{artifact_path}.pre-restore-snap"


def _restore_snap_contained(snap_path: str, data_path: str, container_dir: str) -> bool:
    expected = _journal_snapshot_path(data_path)
    if os.path.normcase(os.path.normpath(snap_path)) != os.path.normcase(os.path.normpath(expected)):
        return False
    if os.path.basename(data_path) != "data.json":
        return False
    try:
        parent = os.path.normcase(os.path.realpath(container_dir))
        target = os.path.normcase(os.path.realpath(snap_path))
    except OSError:
        return False
    if target == parent:
        return True
    return target.startswith(parent + os.sep)


def _startup_live_journal_transient_failure(data_path: str) -> bool:
    if not os.path.isfile(data_path):
        return False
    try:
        with open(data_path, "rb") as handle:
            handle.read(1)
    except PermissionError:
        return True
    except OSError:
        return False
    return False


def _restore_snap_is_readable(snap_path: str) -> bool:
    if is_encrypted_file(snap_path):
        return True
    try:
        with open(snap_path, encoding="utf-8") as handle:
            data = json.load(handle)
        return isinstance(data, dict) and not data.get("integral_encrypted")
    except (json.JSONDecodeError, OSError, TypeError):
        return False


def _unique_rolled_back_aside_path(live_path: str, stamp: str) -> str:
    base = f"{live_path}.rolled-back-{stamp}"
    aside = base
    n = 0
    while os.path.lexists(aside):
        n += 1
        aside = f"{base}-{n}"
    return aside


def _move_live_aside_for_marker_apply(live_path: str) -> str | None:
    if not os.path.isfile(live_path):
        return None
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    aside = _unique_rolled_back_aside_path(live_path, stamp)
    write_path = _journal_live_write_path(live_path)
    try:
        _replace_under_save_lock(write_path, aside, journal_link_path=live_path)
        return aside
    except OSError:
        return None


def _restore_live_from_rolled_back_aside(aside_path: str, live_path: str) -> None:
    try:
        _replace_under_save_lock(aside_path, live_path, journal_link_path=live_path)
    except OSError:
        pass


def _pending_rollback_marker_state(container_dir: str) -> tuple[str, set[str]]:
    """Return (status, artifact names). status: absent, valid, or unreadable."""
    marker_path = _rollback_pending_marker_path(container_dir)
    if not os.path.isfile(marker_path):
        return "absent", set()
    try:
        with open(marker_path, encoding="utf-8") as handle:
            payload = json.load(handle)
        raw = payload.get("artifacts")
        if not isinstance(raw, list):
            return "unreadable", set()
        names = {str(name) for name in raw if isinstance(name, str) and name}
        return "valid", names
    except (json.JSONDecodeError, OSError, TypeError):
        return "unreadable", set()


def _container_rollback_marker_blocks_activity(container_dir: str) -> bool:
    status, artifacts = _pending_rollback_marker_state(container_dir)
    return status == "unreadable" or bool(artifacts)


_restore_operation_depth = 0
_restore_operation_trackers: list[PersonalDevelopmentTracker | None] = []


def begin_restore_operation(tracker: PersonalDevelopmentTracker | None = None) -> None:
    global _restore_operation_depth
    _restore_operation_depth += 1
    _restore_operation_trackers.append(tracker)
    if tracker is not None:
        tracker.defer_saves_for_restore()


def end_restore_operation(*, replay_queued_saves: bool = False) -> None:
    global _restore_operation_depth
    tracker: PersonalDevelopmentTracker | None = None
    if _restore_operation_trackers:
        tracker = _restore_operation_trackers.pop()
    _restore_operation_depth = max(0, _restore_operation_depth - 1)
    if _restore_operation_depth == 0 and tracker is not None:
        if replay_queued_saves:
            tracker.flush_deferred_saves_after_restore()
        else:
            tracker.discard_deferred_saves_after_restore()


def restore_operation_in_progress() -> bool:
    return _restore_operation_depth > 0


def reset_restore_operation_depth_for_tests() -> None:
    """Reset global restore busy depth (pytest isolation)."""
    global _restore_operation_depth, _restore_operation_trackers
    _restore_operation_depth = 0
    _restore_operation_trackers.clear()


def restore_blocked_by_pending_rollback() -> bool:
    from vault import iter_journal_sweep_targets

    import backup

    if backup.replace_import_recovery_pending():
        return True
    for _data_path, container_dir in iter_journal_sweep_targets():
        if _container_rollback_marker_blocks_activity(container_dir):
            return True
    return False


def _guard_restore_against_pending_rollback(tracker: PersonalDevelopmentTracker) -> bool:
    if restore_blocked_by_pending_rollback():
        tracker.ensure_status_banner().show_error(GENERIC_RESTORE_PENDING_ROLLBACK_MSG)
        return False
    return True


def _unique_unreadable_aside_path(data_path: str, stamp: str) -> str:
    base = f"{data_path}.unreadable-{stamp}"
    aside = base
    n = 0
    while os.path.lexists(aside):
        n += 1
        aside = f"{base}-{n}"
    return aside


def _journal_live_write_path(live_path: str) -> str:
    if os.path.basename(live_path) == "data.json":
        from vault import journal_storage_path

        return journal_storage_path(live_path)
    return live_path


def _move_unreadable_journal_aside(data_path: str) -> str | None:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    aside = _unique_unreadable_aside_path(data_path, stamp)
    write_path = _journal_live_write_path(data_path)
    if write_path != data_path:
        try:
            with _save_lock:
                shutil.copy2(write_path, aside)
            return aside
        except OSError:
            return None
    try:
        _replace_under_save_lock(write_path, aside, journal_link_path=data_path)
        return aside
    except OSError:
        return None


def _restore_journal_from_aside(aside_path: str, data_path: str) -> None:
    write_path = _journal_live_write_path(data_path)
    if write_path != data_path:
        try:
            with _save_lock:
                shutil.copy2(aside_path, write_path)
        except OSError:
            pass
        return
    try:
        _replace_under_save_lock(aside_path, data_path, journal_link_path=data_path)
    except OSError:
        pass


def _log_startup_restore_snap_deferred() -> None:
    from integral_logging import get_logger

    get_logger().warning(_STARTUP_RESTORE_SNAP_DEFERRED_WARNING)


def _rollback_pending_marker_path(container_dir: str) -> str:
    return os.path.join(container_dir, _ROLLBACK_PENDING_MARKER)


def _read_pending_rollback_artifacts(container_dir: str) -> set[str]:
    status, artifacts = _pending_rollback_marker_state(container_dir)
    if status != "valid":
        return set()
    return artifacts


def _write_pending_rollback_artifacts(container_dir: str, basenames: set[str]) -> None:
    marker_path = _rollback_pending_marker_path(container_dir)
    if not basenames:
        if os.path.lexists(marker_path):
            try:
                os.remove(marker_path)
            except OSError:
                pass
        return
    payload = {
        "version": _ROLLBACK_MARKER_VERSION,
        "artifacts": sorted(basenames),
    }
    with _save_lock:
        os.makedirs(container_dir, exist_ok=True)
        temp_path = f"{marker_path}.tmp"
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, marker_path)


def _note_incomplete_rollback(live_path: str) -> None:
    try:
        container_dir = os.path.dirname(live_path) or "."
        status, pending = _pending_rollback_marker_state(container_dir)
        if status == "unreadable":
            _log_startup_restore_snap_deferred()
            return
        pending = set(pending)
        pending.add(os.path.basename(live_path))
        _write_pending_rollback_artifacts(container_dir, pending)
    except OSError:
        pass


def _artifact_has_pending_rollback(container_dir: str, basename: str) -> bool:
    status, artifacts = _pending_rollback_marker_state(container_dir)
    if status == "unreadable":
        return True
    return basename in artifacts


def _confirmed_live_fitness_encrypted(fitness_path: str) -> bool | None:
    """On-disk workout store mode when readable; None when missing or unknown."""
    from progression.fitness_store_io import (
        fitness_store_complete,
        fitness_vault_passphrase,
        is_encrypted_fitness_envelope,
        is_plain_sqlite_file,
    )

    if not os.path.isfile(fitness_path):
        return None
    if is_encrypted_fitness_envelope(fitness_path):
        return True
    if is_plain_sqlite_file(fitness_path):
        if fitness_store_complete(fitness_path, passphrase=fitness_vault_passphrase()) is True:
            return False
        return None
    return None


def _live_fitness_db_complete(fitness_path: str) -> bool | None:
    from progression.fitness_store_io import (
        fitness_store_complete,
        fitness_vault_passphrase,
        is_encrypted_fitness_envelope,
        is_plain_sqlite_file,
    )

    if not os.path.isfile(fitness_path):
        return None
    if is_encrypted_fitness_envelope(fitness_path) and not fitness_vault_passphrase():
        return None
    if is_plain_sqlite_file(fitness_path):
        verified = fitness_store_complete(fitness_path, passphrase=fitness_vault_passphrase())
        if verified is True:
            return True
        return True
    return fitness_store_complete(fitness_path, passphrase=fitness_vault_passphrase())


def _restore_fitness_snap_is_usable(snap_path: str) -> bool | None:
    """True when snap is usable; False when corrupt; None when encrypted and vault locked."""
    from progression.fitness_store_io import (
        fitness_vault_passphrase,
        is_encrypted_fitness_envelope,
    )

    if is_encrypted_fitness_envelope(snap_path) and not fitness_vault_passphrase():
        return None
    complete = _live_fitness_db_complete(snap_path)
    if complete is None:
        return None
    return complete is True


def _restore_snap_contained_for_artifact(
    snap_path: str,
    live_path: str,
    container_dir: str,
    *,
    basename: str,
) -> bool:
    expected = _pre_restore_snap_path(live_path)
    if os.path.normcase(os.path.normpath(snap_path)) != os.path.normcase(os.path.normpath(expected)):
        return False
    if os.path.basename(live_path) != basename:
        return False
    try:
        parent = os.path.normcase(os.path.realpath(container_dir))
        target = os.path.normcase(os.path.realpath(snap_path))
    except OSError:
        return False
    if target == parent:
        return True
    return target.startswith(parent + os.sep)


def _release_fitness_disk_handles(live_path: str) -> None:
    if os.path.basename(live_path) != "fitness.db":
        return
    from progression.fitness_store_io import release_fitness_store_path_for_disk_replace

    release_fitness_store_path_for_disk_replace(live_path)


def _replace_under_save_lock(src: str, dst: str, *, journal_link_path: str | None = None) -> None:
    from vault import assert_journal_link_snapshot_unchanged, capture_journal_link_snapshot

    link_path = journal_link_path
    if link_path is None and os.path.basename(dst) == "data.json":
        link_path = dst
    write_dst = dst
    expected_storage: str | None = None
    if link_path and os.path.basename(link_path) == "data.json":
        storage = _journal_live_write_path(link_path)
        expected_storage = storage
        if os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(link_path)):
            write_dst = storage
    with _save_lock:
        snapshot = capture_journal_link_snapshot(link_path) if link_path else None
        _release_fitness_disk_handles(src)
        _release_fitness_disk_handles(write_dst)
        if link_path:
            assert_journal_link_snapshot_unchanged(
                link_path, snapshot, expected_storage_path=expected_storage
            )
        os.replace(src, write_dst)


def _move_unreadable_artifact_aside(live_path: str) -> str | None:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    aside = _unique_unreadable_aside_path(live_path, stamp)
    try:
        _replace_under_save_lock(live_path, aside)
        return aside
    except OSError:
        return None


def _replace_snap_onto_live(snap_path: str, live_path: str) -> bool:
    import paths

    paths.guard_journal_write_path(live_path)
    try:
        _replace_under_save_lock(snap_path, live_path, journal_link_path=live_path)
        return True
    except OSError:
        return False


def _apply_pending_rollback_markers(
    targets: list[tuple[str, str]],
) -> None:
    seen_containers: set[str] = set()
    for _data_path, container_dir in targets:
        key = os.path.normcase(os.path.normpath(container_dir))
        if key in seen_containers:
            continue
        seen_containers.add(key)
        status, pending = _pending_rollback_marker_state(container_dir)
        if status == "unreadable":
            _log_startup_restore_snap_deferred()
            continue
        if not pending:
            continue
        remaining = set(pending)
        for basename in pending:
            live_path = os.path.join(container_dir, basename)
            snap_path = _pre_restore_snap_path(live_path)
            if not os.path.isfile(snap_path):
                remaining.discard(basename)
                continue
            if basename == "data.json" and not _restore_snap_is_readable(snap_path):
                continue
            if basename == "fitness.db":
                fitness_snap = _restore_fitness_snap_is_usable(snap_path)
                if fitness_snap is None:
                    _log_startup_restore_snap_deferred()
                    continue
                if not fitness_snap:
                    continue
            if basename not in ("data.json", "fitness.db"):
                remaining.discard(basename)
                continue
            if not _restore_snap_contained_for_artifact(
                snap_path, live_path, container_dir, basename=basename
            ):
                continue
            aside = _move_live_aside_for_marker_apply(live_path)
            if aside is None and os.path.isfile(live_path):
                _log_startup_restore_snap_deferred()
                continue
            if _replace_snap_onto_live(snap_path, live_path):
                remaining.discard(basename)
            else:
                if aside:
                    _restore_live_from_rolled_back_aside(aside, live_path)
                _log_startup_restore_snap_deferred()
        _write_pending_rollback_artifacts(container_dir, remaining)


def _sweep_journal_pre_restore_snap(data_path: str, container_dir: str) -> None:
    from vault import confirmed_live_journal_encrypted

    snap = _journal_snapshot_path(data_path)
    if not os.path.isfile(snap):
        return
    if not _restore_snap_contained(snap, data_path, container_dir):
        return
    if _artifact_has_pending_rollback(container_dir, "data.json"):
        return
    if confirmed_live_journal_encrypted(data_path) is not None:
        _remove_snapshot(snap)
        return
    if _startup_live_journal_transient_failure(data_path):
        _log_startup_restore_snap_deferred()
        return
    snap_usable = _restore_snap_is_readable(snap)
    live_present = os.path.isfile(data_path)
    if not live_present:
        if not snap_usable:
            _log_startup_restore_snap_deferred()
            return
        if not _replace_snap_onto_live(snap, data_path):
            _log_startup_restore_snap_deferred()
        return
    aside = _move_unreadable_journal_aside(data_path)
    if aside is None:
        _log_startup_restore_snap_deferred()
        return
    if not snap_usable:
        _restore_journal_from_aside(aside, data_path)
        _log_startup_restore_snap_deferred()
        return
    if not _replace_snap_onto_live(snap, data_path):
        _restore_journal_from_aside(aside, data_path)
        _log_startup_restore_snap_deferred()


def _sweep_fitness_pre_restore_snap(container_dir: str) -> None:
    fitness_path = os.path.join(container_dir, "fitness.db")
    snap = _pre_restore_snap_path(fitness_path)
    if not os.path.isfile(snap):
        return
    if not _restore_snap_contained_for_artifact(
        snap, fitness_path, container_dir, basename="fitness.db"
    ):
        return
    if _artifact_has_pending_rollback(container_dir, "fitness.db"):
        return
    live_format = _confirmed_live_fitness_encrypted(fitness_path)
    if live_format is True:
        from progression.fitness_store_io import fitness_vault_passphrase

        if not fitness_vault_passphrase():
            _log_startup_restore_snap_deferred()
            return
        live_complete = _live_fitness_db_complete(fitness_path)
        if live_complete is True:
            _remove_snapshot(snap)
            return
        # None with passphrase set means decrypt/open failed (corrupt), not locked — try snap.
    if _live_fitness_db_complete(fitness_path) is True:
        _remove_snapshot(snap)
        return
    if _startup_live_journal_transient_failure(fitness_path):
        _log_startup_restore_snap_deferred()
        return
    snap_usable = _restore_fitness_snap_is_usable(snap)
    if snap_usable is None:
        _log_startup_restore_snap_deferred()
        return
    live_present = os.path.isfile(fitness_path)
    if not live_present:
        if not snap_usable:
            _log_startup_restore_snap_deferred()
            return
        if not _replace_snap_onto_live(snap, fitness_path):
            _log_startup_restore_snap_deferred()
        return
    aside = _move_unreadable_artifact_aside(fitness_path)
    if aside is None:
        _log_startup_restore_snap_deferred()
        return
    if not snap_usable:
        try:
            _replace_under_save_lock(aside, fitness_path)
        except OSError:
            pass
        _log_startup_restore_snap_deferred()
        return
    if not _replace_snap_onto_live(snap, fitness_path):
        try:
            _replace_under_save_lock(aside, fitness_path)
        except OSError:
            pass
        _log_startup_restore_snap_deferred()


def sweep_pre_restore_journal_snaps_at_startup() -> None:
    """Recover or remove leftover restore safety copies from an interrupted apply."""
    from vault import iter_journal_sweep_targets

    targets = iter_journal_sweep_targets()
    _apply_pending_rollback_markers(targets)
    for data_path, container_dir in targets:
        _sweep_journal_pre_restore_snap(data_path, container_dir)
        _sweep_fitness_pre_restore_snap(container_dir)


def _snapshot_file_if_present(artifact_path: str | None) -> str | None:
    if not artifact_path:
        return None
    container_dir = os.path.dirname(artifact_path) or "."
    basename = os.path.basename(artifact_path)
    snap = _pre_restore_snap_path(artifact_path)
    if _artifact_has_pending_rollback(container_dir, basename) and os.path.isfile(snap):
        return snap
    if not os.path.isfile(artifact_path):
        return None
    try:
        copy_src = _journal_live_write_path(artifact_path)
        if not os.path.isfile(copy_src):
            copy_src = artifact_path
        with _save_lock:
            shutil.copy2(copy_src, snap)
        return snap
    except OSError:
        return None


def _rollback_file_from_snapshot(
    artifact_path: str,
    snap: str | None,
    *,
    existed_before: bool | None = None,
) -> bool:
    if existed_before is None:
        existed_before = bool(snap)
    if snap and os.path.isfile(snap):
        expected = _pre_restore_snap_path(artifact_path)
        if os.path.normcase(os.path.normpath(snap)) != os.path.normcase(os.path.normpath(expected)):
            return False
        journal_link = artifact_path if os.path.basename(artifact_path) == "data.json" else None
        for attempt in range(2):
            try:
                _replace_under_save_lock(
                    snap, artifact_path, journal_link_path=journal_link
                )
                return True
            except OSError:
                if attempt == 0:
                    continue
                _note_incomplete_rollback(artifact_path)
                return False
    if snap:
        return False
    if existed_before:
        return False
    try:
        with _save_lock:
            if os.path.lexists(artifact_path):
                os.remove(artifact_path)
    except OSError:
        return False
    return True


def _rollback_journal_from_snapshot(
    data_path: str,
    snap: str | None,
    *,
    existed_before: bool = False,
) -> bool:
    return _rollback_file_from_snapshot(data_path, snap, existed_before=existed_before)


FitnessRollbackEntry = tuple[str, str | None, bool]


def _snapshot_fitness_rollbacks_for_restore(
    tracker: PersonalDevelopmentTracker,
    profile_journal_path: str | None,
) -> list[FitnessRollbackEntry]:
    rollbacks: list[FitnessRollbackEntry] = []
    seen: set[str] = set()

    def _append(path: str | None) -> None:
        if not path:
            return
        key = os.path.normcase(os.path.normpath(path))
        if key in seen:
            return
        seen.add(key)
        existed = os.path.isfile(path)
        snap = _snapshot_file_if_present(path) if existed else None
        rollbacks.append((path, snap, existed))

    _append(_active_fitness_db_path(tracker, require_exists=False))
    if profile_journal_path:
        _append(os.path.join(os.path.dirname(profile_journal_path), "fitness.db"))
    return rollbacks


class RestoreSnapshotBundle(NamedTuple):
    journal_snap: str | None
    journal_existed: bool
    profile_snap: str | None
    profile_existed: bool
    profile_path: str | None
    fitness_rollbacks: list[FitnessRollbackEntry]

    def live_snapshot_incomplete(self) -> bool:
        if self.journal_existed and not self.journal_snap:
            return True
        if self.profile_existed and not self.profile_snap:
            return True
        for _path, snap, existed in self.fitness_rollbacks:
            if existed and not snap:
                return True
        return False


def _rollback_journal_baks_after_encrypted_restore(data_path: str) -> bool:
    """After rolling back an encrypted live journal, drop any plaintext .bak copies."""
    from vault import (
        _journal_backup_paths,
        _remove_mismatched_journal_backup,
        confirmed_live_journal_encrypted,
        is_encrypted_file,
    )

    if confirmed_live_journal_encrypted(data_path) is not True:
        return True
    if not _remove_mismatched_journal_backup(data_path, encrypted=True):
        return False
    for bak_path in _journal_backup_paths(data_path):
        if os.path.isfile(bak_path) and not is_encrypted_file(bak_path):
            return False
    return True


def _rollback_journal_copies(
    tracker_path: str,
    journal_snap: str | None,
    profile_snap: str | None,
    profile_path: str | None,
    *,
    fitness_rollbacks: list[FitnessRollbackEntry] | None = None,
    journal_existed: bool = False,
    profile_existed: bool = False,
) -> bool:
    ok = _rollback_file_from_snapshot(
        tracker_path, journal_snap, existed_before=journal_existed
    )
    if ok:
        ok = _rollback_journal_baks_after_encrypted_restore(tracker_path) and ok
    if profile_path:
        profile_ok = _rollback_file_from_snapshot(
            profile_path, profile_snap, existed_before=profile_existed
        )
        if profile_ok:
            profile_ok = _rollback_journal_baks_after_encrypted_restore(profile_path)
        ok = profile_ok and ok
    for fitness_path, fitness_snap, existed in fitness_rollbacks or []:
        ok = (
            _rollback_file_from_snapshot(
                fitness_path, fitness_snap, existed_before=existed
            )
            and ok
        )
    return ok


def _remove_restore_snapshots(
    journal_snap: str | None,
    profile_snap: str | None,
    fitness_rollbacks: list[FitnessRollbackEntry] | None,
) -> None:
    _remove_snapshot(journal_snap)
    _remove_snapshot(profile_snap)
    for _path, fitness_snap, _existed in fitness_rollbacks or []:
        _remove_snapshot(fitness_snap)


def _schedule_ui_callback(root: tk.Misc, callback: Callable[[], object]) -> None:
    try:
        root.after(0, callback)
    except (tk.TclError, RuntimeError):
        pass


def prepare_restore_apply(tracker: PersonalDevelopmentTracker) -> bool:
    """Cancel debounced saves and wait for any in-flight write before importing."""
    tracker.cancel_pending_save()
    return tracker.wait_for_save_idle()


def _restore_snapshots_for_vault(
    tracker: PersonalDevelopmentTracker,
) -> RestoreSnapshotBundle:
    profile_journal_sync.validate_layout_before_restore()
    journal_existed = os.path.isfile(tracker.data_path)
    journal_snap = (
        _snapshot_journal_if_present(tracker.data_path) if journal_existed else None
    )
    profile_path = profile_journal_sync.validated_active_profile_journal_path()
    if profile_path and _same_journal_path(tracker.data_path, profile_path):
        profile_path = None
    profile_existed = bool(profile_path and os.path.isfile(profile_path))
    profile_snap = (
        _snapshot_journal_if_present(profile_path)
        if profile_path and profile_existed
        else None
    )
    fitness_rollbacks = _snapshot_fitness_rollbacks_for_restore(tracker, profile_path)
    return RestoreSnapshotBundle(
        journal_snap=journal_snap,
        journal_existed=journal_existed,
        profile_snap=profile_snap,
        profile_existed=profile_existed,
        profile_path=profile_path,
        fitness_rollbacks=fitness_rollbacks,
    )


def _rollback_restore_snapshots(
    tracker: PersonalDevelopmentTracker,
    snapshots: RestoreSnapshotBundle,
) -> bool:
    return _rollback_journal_copies(
        tracker.data_path,
        snapshots.journal_snap,
        snapshots.profile_snap,
        _profile_journal_path_for_rollback(
            snapshots.profile_path, tracker_path=tracker.data_path
        ),
        fitness_rollbacks=snapshots.fitness_rollbacks,
        journal_existed=snapshots.journal_existed,
        profile_existed=snapshots.profile_existed,
    )


def _profile_journal_path_for_rollback(
    profile_journal_path: str | None,
    tracker_path: str | None = None,
) -> str | None:
    if profile_journal_path:
        return profile_journal_path
    fallback = profile_journal_sync.active_profile_journal_path_for_rollback()
    if (
        fallback
        and tracker_path
        and _same_journal_path(fallback, tracker_path)
    ):
        return None
    return fallback


def _journal_paths_after_restore(tracker: PersonalDevelopmentTracker) -> list[str]:
    paths = [tracker.data_path]
    try:
        profile_path = profile_journal_sync.resolved_active_profile_data_path()
    except profile_journal_sync.ProfileJournalSyncError:
        return paths
    if not _same_journal_path(tracker.data_path, profile_path):
        paths.append(profile_path)
    return paths


def _same_journal_path(path_a: str, path_b: str) -> bool:
    return os.path.normcase(os.path.abspath(path_a)) == os.path.normcase(os.path.abspath(path_b))


def vault_restore_needs_passphrase_confirmation(tracker: PersonalDevelopmentTracker) -> bool:
    """True when no on-disk journal copy can verify the vault passphrase via decryption."""
    from vault import _journal_bak_candidates

    for path in _journal_paths_after_restore(tracker):
        candidates = [path, *_journal_bak_candidates(path)]
        for candidate in candidates:
            if os.path.isfile(candidate) and is_encrypted_file(candidate):
                return False
    return True


def verify_vault_passphrase_for_restore(
    tracker: PersonalDevelopmentTracker,
    passphrase: str,
    *,
    confirm_passphrase: str | None = None,
) -> tuple[bool, str | None]:
    """Check vault passphrase against encrypted journal copies, or paired entry when all plaintext."""
    if not passphrase.strip():
        return False, "Passphrase is required."
    for path in _journal_paths_after_restore(tracker):
        for candidate in (path, f"{path}.bak"):
            if not os.path.isfile(candidate) or not is_encrypted_file(candidate):
                continue
            try:
                load_data_file(candidate, passphrase)
                return True, None
            except WrongPassphraseError:
                return False, VAULT_WRONG_PASSPHRASE_MSG
            except Exception:
                return False, GENERIC_RESTORE_ERROR
    if confirm_passphrase is None or not confirm_passphrase.strip():
        return False, "Confirm your passphrase."
    if passphrase != confirm_passphrase:
        return False, VAULT_PASSPHRASE_MISMATCH_MSG
    return True, None


def reencrypt_restored_journal_from_disk(tracker: PersonalDevelopmentTracker) -> tuple[bool, str | None]:
    """Re-encrypt on-disk plaintext journal copies (tracker + active profile). Returns (ok, user_message)."""
    if not _vault_active(tracker):
        return True, None
    paths = _journal_paths_after_restore(tracker)
    if not tracker.vault_passphrase:
        for path in paths:
            if os.path.isfile(path) and not is_encrypted_file(path):
                return False, GENERIC_REENCRYPT_ERROR
        return True, None
    passphrase = tracker.vault_passphrase
    targets: list[str] = []
    for path in paths:
        if not os.path.isfile(path):
            continue
        if is_encrypted_file(path):
            continue
        targets.append(path)
    try:
        from vault import (
            _remove_mismatched_journal_backup,
            journal_has_plaintext_artifacts,
        )

        for path in paths:
            if not _remove_mismatched_journal_backup(path, encrypted=True):
                return False, GENERIC_REENCRYPT_ERROR
        for path in targets:
            payload = load_data_file(path, None)
            save_data_file(path, payload, encrypted=True, passphrase=passphrase)
            if not _remove_mismatched_journal_backup(path, encrypted=True):
                return False, GENERIC_REENCRYPT_ERROR
            if not is_encrypted_file(path):
                return False, GENERIC_REENCRYPT_ERROR
    except Exception:
        return False, GENERIC_REENCRYPT_ERROR
    for path in paths:
        if not _remove_mismatched_journal_backup(path, encrypted=True):
            return False, GENERIC_REENCRYPT_ERROR
        if journal_has_plaintext_artifacts(path):
            return False, GENERIC_REENCRYPT_ERROR
    from assistant_chat_store import assistant_has_plaintext_artifacts, reencrypt_plaintext_chats

    for path in paths:
        if assistant_has_plaintext_artifacts(path):
            if not reencrypt_plaintext_chats(path, passphrase):
                return False, GENERIC_REENCRYPT_ERROR
    return True, None


def _format_restore_profile_count(count: int) -> str:
    noun = "profile" if count == 1 else "profiles"
    return f"{count} {noun}"


def _show_safety_copy_failed_banner(tracker: PersonalDevelopmentTracker, detail: str) -> None:
    def show_details() -> None:
        messagebox.showinfo(
            "Safety copy",
            safety_backup.safety_details_message(detail),
            parent=tracker.root,
        )

    tracker.ensure_status_banner().show_error(
        safety_backup.SAFETY_COPY_FAILED_BANNER,
        extra_actions=[("Details", show_details)],
    )


def _show_restore_success_banner(
    tracker: PersonalDevelopmentTracker,
    safety_path: str,
    *,
    vault_on: bool,
    undo_callback: Callable[[], None],
) -> None:
    display_path = safety_backup.middle_ellipsize_path(safety_path)
    tracker.ensure_status_banner().show_success(
        f"Restored. Your previous data was saved to {display_path}",
        subtitle="Protected by your vault passphrase." if vault_on else None,
        message_tooltip=safety_path,
        undo_label="Undo restore",
        undo_callback=undo_callback,
        extra_actions=[("Open folder", lambda: _open_containing_folder(safety_path))],
        auto_hide_ms=0,
        actions_below=True,
        closable=True,
        bind_escape=True,
        focusable_actions=True,
    )


def _complete_undo_restore_ui(
    tracker: PersonalDevelopmentTracker,
    snapshots: RestoreSnapshotBundle,
    undo_safety_path: str,
) -> None:
    _remove_restore_snapshots(
        snapshots.journal_snap,
        snapshots.profile_snap,
        snapshots.fitness_rollbacks,
    )
    tracker.cancel_pending_save()
    tracker.discard_deferred_saves_after_restore()
    tracker.load_data()
    tracker.create_dashboard()
    display_path = safety_backup.middle_ellipsize_path(undo_safety_path)
    vault_on = backup.is_encrypted_backup_file(undo_safety_path)
    tracker.ensure_status_banner().show_success(
        f"Undo complete. Your previous data is back. Current data saved to {display_path}",
        subtitle="Protected by your vault passphrase." if vault_on else None,
        message_tooltip=undo_safety_path,
        auto_hide_ms=0,
        closable=True,
        bind_escape=True,
    )


def _rollback_undo_restore_ui(
    tracker: PersonalDevelopmentTracker,
    snapshots: RestoreSnapshotBundle | None,
    *,
    error_message: str | None = None,
    safety_banner: bool = False,
    detail: str | None = None,
) -> None:
    if snapshots is not None:
        _rollback_restore_snapshots(tracker, snapshots)
    tracker.cancel_pending_save()
    try:
        tracker.load_data()
    except Exception:
        pass
    if safety_banner and detail is not None:
        _show_safety_copy_failed_banner(tracker, detail)
    elif error_message:
        tracker.ensure_status_banner().show_error(error_message)


def apply_undo_from_safety_backup(
    tracker: PersonalDevelopmentTracker,
    safety_path: str,
) -> None:
    if not _guard_restore_against_pending_rollback(tracker):
        return
    if restore_operation_in_progress():
        return
    passphrase: str | None = None
    if backup.is_encrypted_backup_file(safety_path):
        passphrase = getattr(tracker, "vault_passphrase", None)
        if not passphrase:
            tracker.ensure_status_banner().show_error(safety_backup.UNLOCK_VAULT_FIRST_MSG)
            return
    if not prepare_restore_apply(tracker):
        tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
        return
    try:
        ok, err = tracker.save_data_flush_and_wait()
        if not ok:
            detail = str(err or "The safety copy couldn't be saved.")
            raise safety_backup.SafetyBackupError(detail)
    except safety_backup.SafetyBackupError as exc:
        _show_safety_copy_failed_banner(tracker, exc.user_detail)
        return
    except Exception as exc:  # noqa: BLE001
        _show_safety_copy_failed_banner(
            tracker,
            safety_backup._user_friendly_write_error(exc),
        )
        return

    indicator: BusyIndicator | None = None
    try:
        begin_restore_operation(tracker)
        indicator = BusyIndicator(
            tracker.root,
            label="Working…",
            theme=tracker.theme,
            delay_ms=DEFAULT_DELAY_MS,
        )
        indicator.start()
    except BaseException:
        end_restore_operation()
        raise

    def worker() -> None:
        snapshots: RestoreSnapshotBundle | None = None
        undo_safety_path: str | None = None
        replace_ledger: backup.ReplaceAsideLedger | None = None
        ledger_committed = False
        ui_failure: Callable[[], None] | None = None
        try:
            undo_safety_path = safety_backup.write_pre_restore_safety_backup(
                tracker=tracker,
                vault_on=_vault_active(tracker),
                passphrase=tracker.vault_passphrase if _vault_active(tracker) else None,
                creative_root=creative_projects_dir(),
            )
            snapshots = _restore_snapshots_for_vault(tracker)
            if snapshots.live_snapshot_incomplete():
                raise RuntimeError(GENERIC_RESTORE_SNAPSHOT_FAILED_MSG)
            manifest = backup.import_backup(
                safety_path,
                merge_profiles=False,
                replace_app_state=True,
                creative_root=creative_projects_dir(),
                passphrase=passphrase,
                vault_passphrase=tracker.vault_passphrase,
            )
            replace_ledger = manifest.get(backup.REPLACE_LEDGER_MANIFEST_KEY)
            profile_journal_sync.sync_active_profile_journal_to_tracker(tracker.data_path)
            ok, msg = reencrypt_restored_journal_from_disk(tracker)
            if not ok:
                raise RuntimeError(msg or GENERIC_REENCRYPT_ERROR)
            if _vault_active(tracker) and not is_encrypted_file(tracker.data_path):
                raise RuntimeError(GENERIC_REENCRYPT_ERROR)
            if replace_ledger is not None:
                backup.commit_replace_aside_ledger(replace_ledger)
                ledger_committed = True
                manifest.pop(backup.REPLACE_LEDGER_MANIFEST_KEY, None)
            _schedule_ui_callback(
                tracker.root,
                lambda usp=undo_safety_path, snap=snapshots: _complete_undo_restore_ui(
                    tracker, snap, usp
                ),
            )
        except safety_backup.SafetyBackupError as exc:
            detail = exc.user_detail
            snap = snapshots

            def _ui_fail() -> None:
                _rollback_undo_restore_ui(tracker, snap, safety_banner=True, detail=detail)

            ui_failure = _ui_fail
        except profile_journal_sync.ProfileJournalSyncError:
            snap = snapshots

            def _ui_fail() -> None:
                _rollback_undo_restore_ui(tracker, snap, error_message=GENERIC_RESTORE_ERROR)

            ui_failure = _ui_fail
        except BaseException:
            snap = snapshots

            def _ui_fail() -> None:
                _rollback_undo_restore_ui(tracker, snap, error_message=GENERIC_RESTORE_ERROR)

            ui_failure = _ui_fail
        finally:
            if replace_ledger is not None and not ledger_committed:
                backup.rollback_replace_aside_ledger(replace_ledger)

            def _finish_undo_sequence() -> None:
                if ui_failure is not None:
                    ui_failure()
                if indicator is not None:
                    indicator.stop()
                end_restore_operation(replay_queued_saves=ui_failure is not None)

            _schedule_ui_callback(tracker.root, _finish_undo_sequence)

    threading.Thread(target=worker, daemon=True).start()


def _open_containing_folder(path: str) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    if not folder:
        return
    try:
        if sys.platform == "win32":
            os.startfile(folder)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", folder], check=False)
        else:
            subprocess.run(["xdg-open", folder], check=False)
    except OSError:
        pass


def _caps_lock_on() -> bool:
    try:
        if sys.platform == "win32":
            import ctypes

            return bool(ctypes.windll.user32.GetKeyState(0x14) & 1)
    except Exception:
        pass
    return False


def _journal_encrypted_on_disk(tracker: PersonalDevelopmentTracker) -> bool:
    try:
        return is_encrypted_file(tracker.data_path)
    except OSError:
        return False


def _assistant_chats_restore_passphrase(
    tracker: PersonalDevelopmentTracker,
    backup_passphrase: str | None,
) -> str | None:
    """Passphrase for assistant chat install during backup restore (#239)."""
    if _vault_unlocked(tracker) and getattr(tracker, "vault_passphrase", None):
        return tracker.vault_passphrase
    return backup_passphrase


def _vault_active(tracker: PersonalDevelopmentTracker) -> bool:
    return bool(tracker.settings.get("encryption_enabled")) or _journal_encrypted_on_disk(tracker)


def _vault_unlocked(tracker: PersonalDevelopmentTracker) -> bool:
    return _vault_active(tracker) and bool(getattr(tracker, "vault_passphrase", None))


def _format_backup_date(exported_at: str) -> str:
    try:
        dt = datetime.fromisoformat(exported_at)
        return f"{dt.strftime('%a %b')} {dt.day}, {dt.year}"
    except (TypeError, ValueError):
        return exported_at or "unknown date"


def _ensure_encrypted_suffix(path: str) -> str:
    suffix = backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX
    base = path.strip()
    if not base.lower().endswith(suffix.lower()):
        return base + suffix
    return base


def _active_fitness_db_path(tracker: PersonalDevelopmentTracker, *, require_exists: bool = True) -> str | None:
    try:
        from integral_dialogs import _active_fitness_db_path as _fn

        return _fn(tracker, require_exists=require_exists)
    except Exception:
        return None


def _is_profile_backup_zip(path: str) -> bool:
    if not zipfile.is_zipfile(path):
        return False
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            return "config.json" in names and any(name.startswith("profiles/") for name in names)
    except (OSError, zipfile.BadZipFile):
        return False


def _clear_entries(*entries: ttk.Entry) -> None:
    for entry in entries:
        try:
            entry.delete(0, tk.END)
        except tk.TclError:
            pass


def _safe_user_error(exc: BaseException, *, context: str = "backup") -> str:
    return _generic_error(exc, context=context)


def show_backup_dialog(tracker: PersonalDevelopmentTracker) -> None:
    window = tk.Toplevel(tracker.root)
    window.title("Backup & Restore")
    window.geometry("580x520")
    window.minsize(560, 420)
    window.configure(bg=tracker.theme["bg"])
    window.transient(tracker.root)

    footer = ttk.Frame(window)
    footer.pack(side=tk.BOTTOM, fill=tk.X)

    buttons = ttk.Frame(footer)
    buttons.pack(side=tk.BOTTOM, fill=tk.X, padx=15, pady=12)
    action_row = ttk.Frame(buttons)
    action_row.pack(fill=tk.X)
    close_row = ttk.Frame(buttons)
    close_row.pack(fill=tk.X, pady=(6, 0))

    scroll_outer, content, scroll_canvas = ui_scroll.make_scrollable_frame(
        window, theme=tracker.theme, chrome_bg=tracker.theme["bg"]
    )
    scroll_outer.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

    def refresh_dialog_scroll() -> None:
        try:
            refresh_scroll_region(scroll_canvas, content)
        except tk.TclError:
            pass

    def _show_backup_main_scroll() -> None:
        if not scroll_outer.winfo_ismapped():
            scroll_outer.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        window.after_idle(refresh_dialog_scroll)

    def _hide_backup_main_scroll() -> None:
        try:
            scroll_outer.pack_forget()
        except tk.TclError:
            pass

    export_busy = {"active": False}
    restore_busy = {"active": False}
    plaintext_bar_visible = {"visible": False}

    desc = ttk.Label(
        content,
        text=backup_dialog_intro(vault_on=_vault_active(tracker)),
        wraplength=520,
    )
    desc.pack(anchor="w", padx=15, pady=(12, 8))

    crypto_note = ttk.Label(
        content,
        text="",
        wraplength=520,
        foreground=tracker.theme.get("muted", "#6B7280"),
    )
    crypto_note.pack(anchor="w", padx=15)
    if not CRYPTO_AVAILABLE:
        crypto_note.config(
            text="Install cryptography to enable encrypted backups: pip install cryptography"
        )
    else:
        crypto_note.config(
            text=(
                f"Encrypted backups ({backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX}) can be restored here "
                f"with your passphrase (Integral {APP_VERSION})."
            )
        )

    sync_row = ttk.Frame(content)
    sync_row.pack(fill=tk.X, padx=15, pady=(4, 4))
    ttk.Label(
        sync_row,
        text=(
            "Sync file (encrypted): move day entries, todos, and workout records between your "
            "devices — not a full backup. Requires the vault to be on and unlocked."
        ),
        wraplength=520,
        foreground=tracker.theme.get("muted", "#6B7280"),
    ).pack(anchor="w", pady=(0, 6))
    sync_buttons = ttk.Frame(sync_row)
    sync_buttons.pack(anchor="w")

    options = ttk.Frame(content)
    options.pack(fill=tk.X, padx=15, pady=(8, 4))

    exclude_assistant_var = tk.BooleanVar(value=False)
    exclude_assistant_chk = ttk.Checkbutton(
        options,
        text="Exclude assistant chats",
        variable=exclude_assistant_var,
    )
    exclude_assistant_chk.pack(anchor="w", pady=(0, 4))

    encrypt_var = tk.BooleanVar(value=_vault_active(tracker) and CRYPTO_AVAILABLE)
    encrypt_chk = ttk.Checkbutton(options, text="&Encrypt with passphrase", variable=encrypt_var)
    if not CRYPTO_AVAILABLE:
        encrypt_chk.state(["disabled"])

    use_vault_var = tk.BooleanVar(value=_vault_unlocked(tracker))
    use_vault_chk = ttk.Checkbutton(
        options,
        text="Use my vault passphrase",
        variable=use_vault_var,
    )
    if not _vault_unlocked(tracker):
        use_vault_chk.state(["disabled"])

    pass_frame = ttk.Frame(content)
    pass_row = ttk.Frame(pass_frame)
    pass_row.pack(fill=tk.X, pady=(0, 6))
    ttk.Label(pass_row, text="Passphrase").pack(side=tk.LEFT)
    pass_entry = ttk.Entry(pass_row, show="*", width=36)
    pass_entry.pack(side=tk.LEFT, padx=(8, 0), fill=tk.X, expand=True)
    pass_show = tk.BooleanVar(value=False)

    def toggle_pass_visibility() -> None:
        pass_entry.configure(show="" if pass_show.get() else "*")
        confirm_entry.configure(show="" if pass_show.get() else "*")

    show_btn = ttk.Checkbutton(pass_row, text="Show", variable=pass_show, command=toggle_pass_visibility)

    confirm_row = ttk.Frame(pass_frame)
    confirm_row.pack(fill=tk.X, pady=(0, 6))
    ttk.Label(confirm_row, text="Confirm passphrase").pack(side=tk.LEFT)
    confirm_entry = ttk.Entry(confirm_row, show="*", width=36)
    confirm_entry.pack(side=tk.LEFT, padx=(8, 0), fill=tk.X, expand=True)

    warn_label = ttk.Label(
        pass_frame,
        text="⚠ If you lose this passphrase, the backup can't be restored.",
        wraplength=500,
        foreground=tracker.theme.get("muted", "#6B7280"),
    )
    warn_label.pack(anchor="w", pady=(0, 4))

    caps_hint = make_inline_error_label(pass_frame, tracker.theme)
    caps_hint.configure(fg=tracker.theme.get("muted", "#6B7280"))
    pass_err = make_inline_error_label(pass_frame, tracker.theme)
    confirm_err = make_inline_error_label(pass_frame, tracker.theme)
    suffix_hint = ttk.Label(
        pass_frame,
        text=f"Saved as *{backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX}",
        foreground=tracker.theme.get("muted", "#6B7280"),
    )

    vault_export_note = ttk.Label(
        pass_frame,
        text=(
            "If your journal was vault-encrypted at export, unlocking it after restore needs "
            "the vault passphrase from export time (may differ from this backup passphrase)."
        ),
        wraplength=500,
        foreground=tracker.theme.get("muted", "#6B7280"),
    )

    plaintext_bar = ttk.Frame(content)
    plaintext_msg = ttk.Label(
        plaintext_bar,
        text=BACKUP_PLAINTEXT_EXPORT_WARNING,
        wraplength=480,
    )
    plaintext_msg.pack(anchor="w", pady=(0, 8))
    plaintext_buttons = ttk.Frame(plaintext_bar)
    plaintext_buttons.pack(anchor="w")

    def hide_plaintext_bar() -> None:
        plaintext_bar.pack_forget()
        plaintext_bar_visible["visible"] = False
        window.after_idle(refresh_dialog_scroll)

    def show_plaintext_bar() -> None:
        hide_plaintext_bar()
        plaintext_bar.pack(fill=tk.X, padx=15, pady=(0, 8), after=options)
        plaintext_bar_visible["visible"] = True
        window.after_idle(refresh_dialog_scroll)

    restore_panel = ttk.Frame(footer)
    restore_pass_row = ttk.Frame(restore_panel)
    ttk.Label(restore_pass_row, text="Restore passphrase").pack(side=tk.LEFT)
    restore_pass_entry = ttk.Entry(restore_pass_row, show="*", width=24)
    restore_continue_btn = ttk.Button(restore_pass_row, text="Continue")
    restore_show = tk.BooleanVar(value=False)

    def toggle_restore_visibility() -> None:
        restore_pass_entry.configure(show="" if restore_show.get() else "*")

    restore_continue_btn.pack(side=tk.RIGHT)
    ttk.Checkbutton(restore_pass_row, text="Show", variable=restore_show, command=toggle_restore_visibility).pack(
        side=tk.RIGHT, padx=(8, 0)
    )
    restore_pass_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
    restore_caps = make_inline_error_label(restore_panel, tracker.theme)
    restore_caps.configure(fg=tracker.theme.get("muted", "#6B7280"))
    restore_err = make_inline_error_label(restore_panel, tracker.theme)
    restore_vault_note = ttk.Label(
        restore_panel,
        text=(
            "Journal inside the backup may use a different vault passphrase than the backup container."
        ),
        wraplength=500,
        foreground=tracker.theme.get("muted", "#6B7280"),
    )
    vault_unlock_row = ttk.Frame(restore_panel)
    vault_unlock_row.columnconfigure(1, weight=1)
    ttk.Label(vault_unlock_row, text="Vault passphrase").grid(row=0, column=0, sticky="w")
    vault_unlock_entry = ttk.Entry(vault_unlock_row, show="*", width=VAULT_UNLOCK_ENTRY_WIDTH)
    vault_unlock_show = tk.BooleanVar(value=False)

    def toggle_vault_unlock_visibility() -> None:
        show = "" if vault_unlock_show.get() else "*"
        vault_unlock_entry.configure(show=show)
        vault_confirm_entry.configure(show=show)

    vault_unlock_show_btn = ttk.Checkbutton(
        vault_unlock_row,
        text="Show",
        variable=vault_unlock_show,
        command=toggle_vault_unlock_visibility,
    )
    vault_unlock_entry.grid(row=0, column=1, sticky="ew", padx=(8, 8))
    vault_unlock_show_btn.grid(row=0, column=2, sticky="e", padx=(0, 0))
    vault_confirm_row = ttk.Frame(restore_panel)
    vault_confirm_row.columnconfigure(1, weight=1)
    ttk.Label(vault_confirm_row, text="Confirm vault passphrase").grid(row=0, column=0, sticky="w")
    vault_confirm_entry = ttk.Entry(vault_confirm_row, show="*", width=VAULT_UNLOCK_ENTRY_WIDTH)
    vault_confirm_entry.grid(row=0, column=1, sticky="ew", padx=(8, 8))
    vault_unlock_actions = ttk.Frame(restore_panel)
    vault_unlock_cancel_btn = ttk.Button(vault_unlock_actions, text="Back")
    vault_unlock_cancel_btn.pack(side=tk.LEFT, padx=(0, 8))
    vault_unlock_btn = ttk.Button(vault_unlock_actions, text="Continue")
    vault_unlock_btn.pack(side=tk.LEFT)
    vault_unlock_note = ttk.Label(
        restore_panel,
        text="Enter your vault passphrase before the restore can be applied.",
        wraplength=500,
        foreground=tracker.theme.get("muted", "#6B7280"),
    )

    def _layout_vault_unlock_show_toggle() -> None:
        vault_unlock_row.update_idletasks()
        row_width = max(vault_unlock_row.winfo_width(), vault_unlock_row.winfo_reqwidth())
        label_req = vault_unlock_row.grid_slaves(row=0, column=0)[0].winfo_reqwidth()
        show_req = vault_unlock_show_btn.winfo_reqwidth()
        min_entry = vault_unlock_entry.winfo_reqwidth()
        if row_width > 0 and row_width < label_req + min_entry + show_req + 24:
            vault_unlock_show_btn.grid_remove()
        else:
            vault_unlock_show_btn.grid(row=0, column=2, sticky="e", padx=(0, 0))

    confirm_bar = ttk.Frame(footer)
    confirm_label = ttk.Label(confirm_bar, text="", wraplength=500)
    confirm_label.pack(anchor="w", pady=(0, 4))
    confirm_saved_label = ttk.Label(
        confirm_bar,
        text="Your current data will be saved first.",
        wraplength=500,
    )
    confirm_saved_label.pack(anchor="w", pady=(0, 8))
    confirm_buttons = ttk.Frame(confirm_bar)

    encrypt_chk.pack(side=tk.LEFT)
    use_vault_chk.pack(side=tk.LEFT, padx=(12, 0))

    def layout_encrypt_fields() -> None:
        if encrypt_var.get() and CRYPTO_AVAILABLE:
            pass_frame.pack(fill=tk.X, padx=15, pady=(0, 4), after=options)
            warn_label.pack(anchor="w")
            pass_row.pack(fill=tk.X)
            show_btn.pack(side=tk.RIGHT, padx=(8, 0))
            confirm_row.pack(fill=tk.X)
            suffix_hint.pack(anchor="w", pady=(4, 0))
            if _vault_active(tracker):
                vault_export_note.pack(anchor="w", pady=(4, 0))
        else:
            pass_frame.pack_forget()
            vault_export_note.pack_forget()
        window.after_idle(refresh_dialog_scroll)

    def on_encrypt_toggle(*_args: object) -> None:
        if not encrypt_var.get():
            _clear_entries(pass_entry, confirm_entry)
            set_field_error(pass_err, None)
            set_field_error(confirm_err, None)
        layout_encrypt_fields()

    encrypt_var.trace_add("write", on_encrypt_toggle)
    layout_encrypt_fields()

    def update_caps_hints(*_args: object) -> None:
        if _caps_lock_on():
            set_field_error(caps_hint, "Caps Lock is on.")
            set_field_error(restore_caps, "Caps Lock is on.")
        else:
            set_field_error(caps_hint, None)
            set_field_error(restore_caps, None)

    pass_entry.bind("<KeyRelease>", lambda _e: update_caps_hints(), add="+")
    confirm_entry.bind("<KeyRelease>", lambda _e: update_caps_hints(), add="+")
    restore_pass_entry.bind("<KeyRelease>", lambda _e: update_caps_hints(), add="+")

    def resolve_export_passphrase_dialog() -> str | None:
        return resolve_export_passphrase(
            use_vault=use_vault_var.get(),
            vault_unlocked=_vault_unlocked(tracker),
            vault_passphrase=getattr(tracker, "vault_passphrase", None),
            typed_passphrase=pass_entry.get(),
        )

    def validate_export_passphrase() -> bool:
        if not encrypt_var.get():
            return True
        if use_vault_var.get() and _vault_unlocked(tracker):
            set_field_error(pass_err, None)
            set_field_error(confirm_err, None)
            return True
        pw = pass_entry.get()
        confirm = confirm_entry.get()
        errors: list[tuple[tk.Misc, tk.Label | None, str | None]] = []
        if not pw.strip():
            errors.append((pass_entry, pass_err, "Passphrase is required."))
        else:
            errors.append((pass_entry, pass_err, None))
        if not confirm.strip():
            errors.append((confirm_entry, confirm_err, "Confirm your passphrase."))
        elif pw != confirm:
            errors.append((confirm_entry, confirm_err, "Passphrases do not match."))
        else:
            errors.append((confirm_entry, confirm_err, None))
        min_err = typed_passphrase_error(pw) if pw.strip() else None
        if min_err and pw.strip():
            errors.append((pass_entry, pass_err, min_err))
        return not focus_first_invalid(errors)

    wire_focusout_validation(
        confirm_entry,
        lambda: (
            "Passphrases do not match."
            if pass_entry.get() != confirm_entry.get() and confirm_entry.get().strip()
            else None
        ),
        confirm_err,
    )

    export_btn = ttk.Button(action_row, text="Export &Backup…")
    export_btn.pack(side=tk.LEFT, padx=(0, 4))
    restore_btn = ttk.Button(action_row, text="&Restore from Backup…")
    restore_btn.pack(side=tk.LEFT, padx=4)
    sync_export_btn = ttk.Button(sync_buttons, text="Export sync file…")
    sync_export_btn.pack(side=tk.LEFT, padx=(0, 6))
    sync_import_btn = ttk.Button(sync_buttons, text="Import sync file…")
    sync_import_btn.pack(side=tk.LEFT)
    close_btn = ttk.Button(close_row, text="&Close")
    close_btn.pack(anchor=tk.E)

    busy_host = ttk.Frame(window)
    busy_host.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
    indicator = BusyIndicator(busy_host, label="Working…", theme=tracker.theme, delay_ms=DEFAULT_DELAY_MS)

    def set_buttons_enabled(export: bool, restore: bool) -> None:
        blocked = restore_operation_in_progress()
        try:
            export_btn.configure(
                state=tk.NORMAL if export and not blocked else tk.DISABLED
            )
            restore_btn.configure(
                state=tk.NORMAL if restore and not blocked else tk.DISABLED
            )
            sync_state = tk.NORMAL if export and restore and not blocked else tk.DISABLED
            sync_export_btn.configure(state=sync_state)
            sync_import_btn.configure(state=sync_state)
            close_allowed = (
                export
                and restore
                and not restore_busy["active"]
                and not export_busy["active"]
                and not blocked
            )
            close_btn.configure(state=tk.NORMAL if close_allowed else tk.DISABLED)
        except tk.TclError:
            pass

    restore_state: dict = {
        "path": None,
        "encrypted": False,
        "manifest": None,
        "passphrase": None,
        "pending_apply": None,
        "kind": "encrypted",
    }

    def clear_passphrase_widgets() -> None:
        _clear_entries(
            pass_entry, confirm_entry, restore_pass_entry, vault_unlock_entry, vault_confirm_entry
        )
        set_field_error(restore_err, None)

    def on_close() -> None:
        if restore_busy["active"] or export_busy["active"] or restore_operation_in_progress():
            return
        restore_state["passphrase"] = None
        clear_passphrase_widgets()
        window.destroy()

    close_btn.configure(command=on_close)
    window.protocol("WM_DELETE_WINDOW", on_close)

    def run_plain_export() -> None:
        path = filedialog.asksaveasfilename(
            parent=window,
            title="Save full backup",
            defaultextension=".zip",
            filetypes=[
                ("Integral full backup", "*.zip"),
                ("All files", "*.*"),
            ],
            initialfile=f"integral-backup-{datetime.now().strftime('%Y%m%d')}.zip",
        )
        if not path:
            return
        export_busy["active"] = True
        set_buttons_enabled(False, False)
        try:
            ok, err = tracker.save_data_flush_and_wait()
            if not ok:
                raise OSError(str(err or "Save failed"))
            manifest = integral_io.write_full_backup(  # noqa: SLF001
                tracker._payload(),
                path,
                creative_root=creative_projects_dir(),
                fitness_db_path=_active_fitness_db_path(tracker),
                assistant_chats_path=assistant_chats_file(),
                include_assistant_chats=not exclude_assistant_var.get(),
            )
            fitness_note = "with fitness DB" if manifest.get("has_fitness") else "no fitness DB"
            tracker.ensure_status_banner().show_success(
                f"Backup saved to {path} "
                f"({manifest.get('creative_file_count', 0)} creative files, {fitness_note})."
            )
            clear_passphrase_widgets()
        except OSError:
            tracker.ensure_status_banner().show_error(GENERIC_BACKUP_ERROR)
        finally:
            export_busy["active"] = False
            set_buttons_enabled(True, True)

    def _confirm_overwrite_encrypted(dest: str) -> bool:
        if not os.path.exists(dest):
            return True
        return messagebox.askyesno(
            "Replace file?",
            "A backup file already exists at this location. Replace it?",
            parent=window,
            default=messagebox.NO,
        )

    def run_encrypted_export() -> None:
        if not validate_export_passphrase():
            return
        passphrase = resolve_export_passphrase_dialog()
        if not passphrase:
            set_field_error(pass_err, "Passphrase is required.")
            return
        initial = f"integral-backup-{datetime.now().strftime('%Y%m%d')}{backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX}"
        path = filedialog.asksaveasfilename(
            parent=window,
            title="Save encrypted backup",
            defaultextension=backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX,
            filetypes=[
                ("Integral encrypted backup", f"*{backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX}"),
                ("All files", "*.*"),
            ],
            initialfile=initial,
        )
        if not path:
            return
        dest = _ensure_encrypted_suffix(path)
        if not _confirm_overwrite_encrypted(dest):
            return
        export_busy["active"] = True
        set_buttons_enabled(False, False)
        indicator.start()
        try:
            ok, err = tracker.save_data_flush_and_wait()
            if not ok:
                raise OSError(str(err or "Save failed"))
            profile_journal_sync.sync_tracker_journal_to_active_profile(tracker.data_path)
        except OSError:
            tracker.ensure_status_banner().show_error(GENERIC_BACKUP_ERROR)
            export_busy["active"] = False
            set_buttons_enabled(True, True)
            indicator.stop()
            return
        except profile_journal_sync.ProfileJournalSyncError:
            tracker.ensure_status_banner().show_error(GENERIC_BACKUP_ERROR)
            export_busy["active"] = False
            set_buttons_enabled(True, True)
            indicator.stop()
            return

        def worker() -> None:
            try:
                manifest = backup.export_backup(
                    dest,
                    creative_root=creative_projects_dir(),
                    passphrase=passphrase,
                    include_assistant_chats=not exclude_assistant_var.get(),
                )
                tracker.root.after(0, lambda m=manifest, d=dest: on_export_done(None, m, d))
            except BaseException as exc:  # noqa: BLE001
                tracker.root.after(0, lambda e=exc, d=dest: on_export_done(e, None, d))

        def on_export_done(exc: BaseException | None, manifest: dict | None, dest_path: str) -> None:
            export_busy["active"] = False
            indicator.stop()
            set_buttons_enabled(True, True)
            if exc is not None:
                tracker.ensure_status_banner().show_error(_safe_user_error(exc, context="backup"))
                return
            tracker.ensure_status_banner().show_success(
                "Backup saved (encrypted).",
                extra_actions=[("Open folder", lambda: _open_containing_folder(dest_path))],
            )
            encrypt_var.set(False)
            clear_passphrase_widgets()

        threading.Thread(target=worker, daemon=True).start()

    def _sync_user_error(exc: BaseException) -> str:
        if isinstance(exc, sync_file_io.SyncFileRefused):
            return exc.user_message
        return _safe_user_error(exc, context="backup")

    def run_sync_export() -> None:
        if export_busy["active"] or restore_busy["active"] or restore_operation_in_progress():
            return
        if not CRYPTO_AVAILABLE:
            tracker.ensure_status_banner().show_error(
                "Install cryptography to export sync files: pip install cryptography"
            )
            return
        try:
            sync_file_io.assert_sync_vault_ready(tracker)
        except sync_file_io.SyncFileRefused as exc:
            tracker.ensure_status_banner().show_error(exc.user_message)
            return
        passphrase = getattr(tracker, "vault_passphrase", None) or ""
        path = filedialog.asksaveasfilename(
            parent=window,
            title="Save encrypted sync file",
            defaultextension=sync_file_io.SYNC_FILE_DEFAULT_SUFFIX,
            filetypes=[
                (
                    "Integral sync file",
                    f"*{sync_file_io.SYNC_FILE_DEFAULT_SUFFIX}",
                ),
                ("All files", "*.*"),
            ],
            initialfile=f"integral-sync-{datetime.now().strftime('%Y%m%d')}{sync_file_io.SYNC_FILE_DEFAULT_SUFFIX}",
        )
        if not path:
            return
        if not path.endswith(sync_file_io.SYNC_FILE_DEFAULT_SUFFIX):
            path = path + sync_file_io.SYNC_FILE_DEFAULT_SUFFIX
        if not _confirm_overwrite_encrypted(path):
            return
        if not prepare_restore_apply(tracker):
            tracker.ensure_status_banner().show_error(GENERIC_BACKUP_ERROR)
            return
        export_busy["active"] = True
        set_buttons_enabled(False, False)
        indicator.start()
        ok, err = tracker.save_data_flush_and_wait()
        if not ok:
            tracker.ensure_status_banner().show_error(GENERIC_BACKUP_ERROR)
            export_busy["active"] = False
            set_buttons_enabled(True, True)
            indicator.stop()
            return

        def worker() -> None:
            try:
                sync_file_io.export_sync_file(path, tracker, passphrase=passphrase)
                tracker.root.after(0, lambda: on_sync_export_done(None, path))
            except BaseException as exc:  # noqa: BLE001
                tracker.root.after(0, lambda e=exc: on_sync_export_done(e, path))

        def on_sync_export_done(exc: BaseException | None, dest_path: str) -> None:
            export_busy["active"] = False
            indicator.stop()
            set_buttons_enabled(True, True)
            if exc is not None:
                tracker.ensure_status_banner().show_error(_sync_user_error(exc))
                return
            tracker.ensure_status_banner().show_success(
                f"Sync file saved. {sync_file_io.SYNC_STRENGTH_NOTE}",
                extra_actions=[("Open folder", lambda: _open_containing_folder(dest_path))],
            )

        threading.Thread(target=worker, daemon=True).start()

    def _finish_sync_import_busy() -> None:
        restore_busy["active"] = False
        indicator.stop()
        end_restore_operation(replay_queued_saves=True)
        set_buttons_enabled(True, True)

    def _present_sync_import_success(outcome: object, import_path: str) -> None:
        from sync_merge import MergeResult

        if not isinstance(outcome, MergeResult):
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
            return
        try:
            tracker.load_data()
        except Exception:
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
            return
        if getattr(tracker, "create_dashboard", None):
            try:
                tracker.create_dashboard()
            except Exception:
                pass
        msg = "Sync import applied."
        if outcome.noop:
            msg = "Sync import finished — your data already matched this file."
        if outcome.sync_conflicts_new:
            msg += f" {outcome.sync_conflicts_new} item(s) need review on your computer."
        tracker.ensure_status_banner().show_success(msg)
        if messagebox.askyesno(
            "Delete sync file?",
            "Import succeeded. Delete the sync file from disk? "
            "(Only if you no longer need to copy it elsewhere.)",
            parent=window,
            default=messagebox.NO,
        ):
            try:
                os.remove(import_path)
            except OSError:
                tracker.ensure_status_banner().show_error(
                    "Sync applied, but the file could not be deleted."
                )

    def _run_sync_import_worker(import_path: str, *, confirm_record_drop: bool) -> None:
        passphrase = getattr(tracker, "vault_passphrase", None) or ""

        def worker() -> None:
            try:
                outcome = sync_file_io.import_sync_file(
                    tracker,
                    import_path,
                    passphrase=passphrase,
                    confirm_record_drop=confirm_record_drop,
                )
                tracker.root.after(
                    0,
                    lambda o=outcome: on_sync_import_done(None, o, import_path, confirm_record_drop),
                )
            except BaseException as exc:  # noqa: BLE001
                tracker.root.after(
                    0,
                    lambda e=exc: on_sync_import_done(e, None, import_path, confirm_record_drop),
                )

        def on_sync_import_done(
            exc: BaseException | None,
            outcome: object | None,
            path: str,
            confirmed_drop: bool,
        ) -> None:
            _finish_sync_import_busy()
            if exc is not None:
                tracker.ensure_status_banner().show_error(_sync_user_error(exc))
                return
            from sync_merge import MergeResult

            if not isinstance(outcome, MergeResult):
                tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
                return
            if outcome.result == "refused":
                if outcome.reason == "record_count_drop" and not confirmed_drop:
                    if messagebox.askyesno(
                        "Sync would remove records",
                        f"{outcome.user_message or 'Continue anyway?'}",
                        parent=window,
                        default=messagebox.NO,
                    ):
                        if not prepare_restore_apply(tracker):
                            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
                            return
                        restore_busy["active"] = True
                        begin_restore_operation(tracker)
                        set_buttons_enabled(False, False)
                        indicator.start()
                        _run_sync_import_worker(path, confirm_record_drop=True)
                    return
                tracker.ensure_status_banner().show_error(
                    outcome.user_message or "Sync import was not applied."
                )
                return
            _present_sync_import_success(outcome, path)

        threading.Thread(target=worker, daemon=True).start()

    def run_sync_import() -> None:
        if export_busy["active"] or restore_busy["active"] or restore_operation_in_progress():
            return
        if not CRYPTO_AVAILABLE:
            tracker.ensure_status_banner().show_error(
                "Install cryptography to import sync files: pip install cryptography"
            )
            return
        try:
            sync_file_io.assert_sync_vault_ready(tracker)
        except sync_file_io.SyncFileRefused as exc:
            tracker.ensure_status_banner().show_error(exc.user_message)
            return
        path = filedialog.askopenfilename(
            parent=window,
            title="Open encrypted sync file",
            filetypes=[
                (
                    "Integral sync file",
                    f"*{sync_file_io.SYNC_FILE_DEFAULT_SUFFIX}",
                ),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return
        if not prepare_restore_apply(tracker):
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
            return
        restore_busy["active"] = True
        begin_restore_operation(tracker)
        set_buttons_enabled(False, False)
        indicator.start()
        _run_sync_import_worker(path, confirm_record_drop=False)

    sync_export_btn.configure(command=run_sync_export)
    sync_import_btn.configure(command=run_sync_import)

    def backup_now() -> None:
        if export_busy["active"] or restore_operation_in_progress():
            return
        if encrypt_var.get() and CRYPTO_AVAILABLE:
            run_encrypted_export()
            return
        if _vault_active(tracker) and CRYPTO_AVAILABLE:
            show_plaintext_bar()
            return
        run_plain_export()

    def encrypt_instead() -> None:
        hide_plaintext_bar()
        encrypt_var.set(True)
        layout_encrypt_fields()
        pass_entry.focus_set()

    def export_unencrypted() -> None:
        hide_plaintext_bar()
        run_plain_export()

    encrypt_instead_btn = ttk.Button(plaintext_buttons, text="Encr&ypt instead", command=encrypt_instead)
    encrypt_instead_btn.pack(side=tk.LEFT, padx=(0, 8))
    export_plain_btn = ttk.Button(plaintext_buttons, text="Export unencrypted", command=export_unencrypted)
    export_plain_btn.pack(side=tk.LEFT)

    def hide_restore_ui(*, restore_main_scroll: bool = True) -> None:
        restore_panel.pack_forget()
        confirm_bar.pack_forget()
        if restore_main_scroll:
            _show_backup_main_scroll()
        window.after_idle(refresh_dialog_scroll)

    def show_vault_unlock_ui() -> None:
        hide_restore_ui(restore_main_scroll=False)
        _hide_backup_main_scroll()
        restore_panel.pack(side=tk.BOTTOM, fill=tk.X, padx=15, pady=(4, 0), before=buttons)
        restore_pass_row.pack_forget()
        restore_vault_note.pack_forget()
        vault_unlock_note.pack(anchor="w", pady=(0, 4))
        vault_unlock_row.pack(fill=tk.X)
        if vault_restore_needs_passphrase_confirmation(tracker):
            vault_confirm_row.pack(fill=tk.X, pady=(6, 0))
            vault_unlock_note.config(
                text=(
                    "Enter your vault passphrase twice before the restore can be applied "
                    "(no encrypted journal on disk to verify against)."
                )
            )
        else:
            vault_confirm_row.pack_forget()
            vault_unlock_note.config(
                text="Enter your vault passphrase before the restore can be applied."
            )
        vault_unlock_actions.pack(anchor=tk.W, pady=(8, 0))
        _layout_vault_unlock_show_toggle()
        restore_caps.pack(anchor="w")
        restore_err.pack(anchor="w", fill=tk.X, pady=(2, 0))
        set_field_error(restore_err, None)
        _clear_entries(vault_unlock_entry, vault_confirm_entry)
        vault_unlock_entry.focus_set()
        window.after_idle(refresh_dialog_scroll)

    def _vault_ready_for_restore() -> bool:
        return not _vault_active(tracker) or _vault_unlocked(tracker)

    def _run_after_vault_unlock(
        apply_fn: Callable[[], None],
        *,
        pick_locked_hint: bool = False,
    ) -> None:
        if _vault_ready_for_restore():
            apply_fn()
            return
        restore_state["pending_apply"] = apply_fn
        show_vault_unlock_ui()
        if pick_locked_hint:
            set_field_error(restore_err, safety_backup.UNLOCK_VAULT_FIRST_MSG)

    def submit_vault_unlock_for_restore() -> None:
        if restore_busy["active"]:
            return
        pw = vault_unlock_entry.get()
        confirm = (
            vault_confirm_entry.get()
            if vault_restore_needs_passphrase_confirmation(tracker)
            else None
        )
        if not pw.strip():
            set_field_error(restore_err, "Passphrase is required.")
            return
        ok, msg = verify_vault_passphrase_for_restore(
            tracker, pw, confirm_passphrase=confirm
        )
        if not ok:
            set_field_error(restore_err, msg)
            try:
                vault_unlock_entry.select_range(0, tk.END)
                vault_unlock_entry.focus_set()
            except tk.TclError:
                pass
            return
        tracker.vault_passphrase = pw
        _clear_entries(vault_unlock_entry, vault_confirm_entry)
        set_field_error(restore_err, None)
        pending = restore_state.get("pending_apply")
        restore_state["pending_apply"] = None
        hide_restore_ui()
        if use_vault_chk.instate(["!disabled"]):
            use_vault_var.set(True)
        if pending:
            pending()

    def _vault_unlock_return(_event: tk.Event | None = None) -> str:
        submit_vault_unlock_for_restore()
        return "break"

    vault_unlock_btn.configure(command=submit_vault_unlock_for_restore)
    vault_unlock_entry.bind("<Return>", _vault_unlock_return, add="+")
    vault_unlock_entry.bind("<KeyPress-Return>", _vault_unlock_return, add="+")
    vault_unlock_entry.bind("<KeyRelease>", lambda _e: update_caps_hints(), add="+")
    vault_confirm_entry.bind("<Return>", _vault_unlock_return, add="+")
    vault_confirm_entry.bind("<KeyPress-Return>", _vault_unlock_return, add="+")
    vault_confirm_entry.bind("<KeyRelease>", lambda _e: update_caps_hints(), add="+")

    def show_restore_passphrase_ui() -> None:
        hide_restore_ui()
        restore_panel.pack(side=tk.BOTTOM, fill=tk.X, padx=15, pady=(4, 0), before=buttons)
        vault_unlock_note.pack_forget()
        vault_unlock_row.pack_forget()
        vault_confirm_row.pack_forget()
        vault_unlock_actions.pack_forget()
        restore_vault_note.pack(anchor="w", pady=(4, 0))
        restore_pass_row.pack(fill=tk.X)
        restore_pass_entry.focus_set()
        window.after_idle(refresh_dialog_scroll)

    def show_confirm_bar(manifest: dict) -> None:
        restore_panel.pack_forget()
        date_txt = _format_backup_date(str(manifest.get("exported_at", "")))
        profile_count = len(manifest.get("profiles") or [])
        profiles_txt = _format_restore_profile_count(profile_count)
        confirm_label.config(
            text=f"Replace your current data with the backup from {date_txt} ({profiles_txt})?"
        )
        confirm_saved_label.config(text="Your current data will be saved first.")
        confirm_bar.pack(side=tk.BOTTOM, fill=tk.X, padx=15, pady=(8, 0), before=buttons)
        confirm_buttons.pack(anchor="w")
        cancel_confirm_btn.focus_set()
        confirm_restore_btn.configure(takefocus=0)
        window.after_idle(refresh_dialog_scroll)

    def show_legacy_confirm_bar(path: str) -> None:
        restore_panel.pack_forget()
        confirm_label.config(
            text="Replace your current data with the selected backup file?"
        )
        confirm_saved_label.config(text="Your current data will be saved first.")
        confirm_bar.pack(side=tk.BOTTOM, fill=tk.X, padx=15, pady=(8, 0), before=buttons)
        confirm_buttons.pack(anchor="w")
        cancel_confirm_btn.focus_set()
        confirm_restore_btn.configure(takefocus=0)
        restore_state["path"] = path
        restore_state["kind"] = "legacy"
        window.after_idle(refresh_dialog_scroll)

    confirm_restore_btn = ttk.Button(confirm_buttons, text="Restore")
    cancel_confirm_btn = ttk.Button(confirm_buttons, text="Cancel")
    confirm_restore_btn.pack(side=tk.LEFT, padx=(0, 8))
    cancel_confirm_btn.pack(side=tk.LEFT)

    def _confirm_enter_cancels(_event: tk.Event | None = None) -> str:
        if confirm_bar.winfo_ismapped():
            cancel_restore_flow()
            return "break"
        return "break"

    confirm_bar.bind("<Return>", _confirm_enter_cancels, add="+")
    confirm_bar.bind("<KP_Enter>", _confirm_enter_cancels, add="+")
    cancel_confirm_btn.bind("<Return>", _confirm_enter_cancels, add="+")
    cancel_confirm_btn.bind("<KP_Enter>", _confirm_enter_cancels, add="+")

    def cancel_restore_flow() -> None:
        restore_state.update(path=None, encrypted=False, manifest=None, passphrase=None)
        hide_restore_ui()
        clear_passphrase_widgets()
        set_buttons_enabled(True, True)

    cancel_confirm_btn.configure(command=cancel_restore_flow)
    vault_unlock_cancel_btn.configure(command=cancel_restore_flow)

    def _complete_restore_after_import(
        *,
        snapshots: RestoreSnapshotBundle,
        sync_from_profile: bool = True,
        safety_path: str | None = None,
    ) -> bool:
        tracker.cancel_pending_save()
        try:
            if sync_from_profile:
                profile_journal_sync.sync_active_profile_journal_to_tracker(tracker.data_path)
            else:
                profile_journal_sync.sync_tracker_journal_to_active_profile(tracker.data_path)
        except profile_journal_sync.ProfileJournalSyncError:
            _rollback_restore_snapshots(tracker, snapshots)
            tracker.cancel_pending_save()
            try:
                tracker.load_data()
            except Exception:
                pass
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
            cancel_restore_flow()
            return False
        ok, msg = reencrypt_restored_journal_from_disk(tracker)
        if not ok:
            _rollback_restore_snapshots(tracker, snapshots)
            tracker.cancel_pending_save()
            try:
                tracker.load_data()
            except Exception:
                pass
            tracker.ensure_status_banner().show_error(msg or GENERIC_REENCRYPT_ERROR)
            cancel_restore_flow()
            return False
        if _vault_active(tracker) and not is_encrypted_file(tracker.data_path):
            _rollback_restore_snapshots(tracker, snapshots)
            tracker.cancel_pending_save()
            try:
                tracker.load_data()
            except Exception:
                pass
            tracker.ensure_status_banner().show_error(GENERIC_REENCRYPT_ERROR)
            cancel_restore_flow()
            return False
        _remove_restore_snapshots(
            snapshots.journal_snap,
            snapshots.profile_snap,
            snapshots.fitness_rollbacks,
        )
        tracker.cancel_pending_save()
        tracker.discard_deferred_saves_after_restore()
        tracker.load_data()
        tracker.create_dashboard()
        if safety_path:
            vault_on = backup.is_encrypted_backup_file(safety_path)
            _show_restore_success_banner(
                tracker,
                safety_path,
                vault_on=vault_on,
                undo_callback=lambda p=safety_path: apply_undo_from_safety_backup(tracker, p),
            )
        else:
            tracker.ensure_status_banner().show_success("Journal restored from backup.")
        cancel_restore_flow()
        window.destroy()
        return True

    def _begin_restored_apply(
        *,
        path: str,
        backup_passphrase: str | None,
        run_import: Callable[[], None],
        sync_from_profile: bool = True,
        on_wrong_passphrase: Callable[[str], None] | None = None,
    ) -> None:
        if not prepare_restore_apply(tracker):
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
            cancel_restore_flow()
            return
        try:
            snapshots = _restore_snapshots_for_vault(tracker)
        except profile_journal_sync.ProfileJournalSyncError:
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
            cancel_restore_flow()
            return
        if snapshots.live_snapshot_incomplete():
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_SNAPSHOT_FAILED_MSG)
            cancel_restore_flow()
            return
        try:
            ok, err = tracker.save_data_flush_and_wait()
            if not ok:
                raise SafetyBackupError(str(err or "The safety copy couldn't be saved."))
        except safety_backup.SafetyBackupError as exc:
            _show_safety_copy_failed_banner(tracker, exc.user_detail)
            restore_state["snapshots"] = None
            cancel_restore_flow()
            return
        except Exception as exc:  # noqa: BLE001
            _show_safety_copy_failed_banner(
                tracker,
                safety_backup._user_friendly_write_error(exc),
            )
            restore_state["snapshots"] = None
            cancel_restore_flow()
            return

        restore_state["snapshots"] = snapshots
        restore_busy["active"] = True
        begin_restore_operation(tracker)
        set_buttons_enabled(False, False)
        indicator.start()

        def on_safety_fail(detail: str) -> None:
            restore_busy["active"] = False
            indicator.stop()
            end_restore_operation(replay_queued_saves=True)
            set_buttons_enabled(True, True)
            snapshots_local = restore_state.get("snapshots")
            if snapshots_local is not None:
                _remove_restore_snapshots(
                    snapshots_local.journal_snap,
                    snapshots_local.profile_snap,
                    snapshots_local.fitness_rollbacks,
                )
            restore_state["snapshots"] = None
            _show_safety_copy_failed_banner(tracker, detail)

        def on_import_fail(exc: BaseException) -> None:
            restore_busy["active"] = False
            indicator.stop()
            end_restore_operation(replay_queued_saves=True)
            set_buttons_enabled(True, True)
            snapshots_local = restore_state.get("snapshots")
            if snapshots_local is not None:
                _rollback_restore_snapshots(tracker, snapshots_local)
            restore_state["snapshots"] = None
            msg = _safe_user_error(exc, context="restore")
            if isinstance(exc, WrongPassphraseError) and on_wrong_passphrase is not None:
                on_wrong_passphrase(msg)
                return
            tracker.ensure_status_banner().show_error(msg)
            cancel_restore_flow()

        def on_success(safety_path: str) -> None:
            restore_busy["active"] = False
            indicator.stop()
            snapshots_local = restore_state.get("snapshots")
            restore_state["snapshots"] = None
            try:
                if snapshots_local is None:
                    return
                _complete_restore_after_import(
                    snapshots=snapshots_local,
                    sync_from_profile=sync_from_profile,
                    safety_path=safety_path,
                )
            finally:
                end_restore_operation()
                set_buttons_enabled(True, True)

        def worker() -> None:
            try:
                safety_path = safety_backup.write_pre_restore_safety_backup(
                    tracker=tracker,
                    vault_on=_vault_active(tracker),
                    passphrase=tracker.vault_passphrase if _vault_active(tracker) else None,
                    creative_root=creative_projects_dir(),
                )
            except safety_backup.SafetyBackupError as exc:
                _schedule_ui_callback(tracker.root, lambda d=exc.user_detail: on_safety_fail(d))
                return
            try:
                run_import()
            except BaseException as exc:  # noqa: BLE001
                _schedule_ui_callback(tracker.root, lambda e=exc: on_import_fail(e))
                return
            _schedule_ui_callback(tracker.root, lambda sp=safety_path: on_success(sp))

        threading.Thread(target=worker, daemon=True).start()

    def _wrong_passphrase_restore_ui(msg: str) -> None:
        set_field_error(restore_err, msg)
        try:
            restore_pass_entry.select_range(0, tk.END)
            restore_pass_entry.focus_set()
        except tk.TclError:
            pass
        show_restore_passphrase_ui()
        confirm_bar.pack_forget()

    def apply_confirmed_restore() -> None:
        path = restore_state.get("path")
        if not path:
            return
        if not _guard_restore_against_pending_rollback(tracker):
            return
        kind = restore_state.get("kind") or "encrypted"

        def do_apply() -> None:
            if kind == "legacy":

                def run_import() -> None:
                    integral_io.restore_backup_file(
                        path,
                        tracker.data_path,
                        creative_root=creative_projects_dir(),
                        fitness_db_path=_active_fitness_db_path(tracker, require_exists=False),
                        make_copy=False,
                        vault_passphrase=tracker.vault_passphrase,
                    )

                _begin_restored_apply(
                    path=path,
                    backup_passphrase=None,
                    run_import=run_import,
                    sync_from_profile=False,
                )
                return
            if kind == "profile_zip":

                def run_import() -> None:
                    backup.import_backup(
                        path,
                        merge_profiles=True,
                        creative_root=creative_projects_dir(),
                        vault_passphrase=_assistant_chats_restore_passphrase(
                            tracker, restore_state.get("passphrase")
                        ),
                    )

                _begin_restored_apply(path=path, backup_passphrase=None, run_import=run_import)
                return
            passphrase = restore_state.get("passphrase")
            if not passphrase:
                return

            def run_import() -> None:
                backup.import_backup(
                    path,
                    merge_profiles=True,
                    creative_root=creative_projects_dir(),
                    passphrase=passphrase,
                    vault_passphrase=_assistant_chats_restore_passphrase(tracker, passphrase),
                )

            _begin_restored_apply(
                path=path,
                backup_passphrase=passphrase,
                run_import=run_import,
                on_wrong_passphrase=_wrong_passphrase_restore_ui,
            )

        _run_after_vault_unlock(do_apply)

    confirm_restore_btn.configure(command=apply_confirmed_restore)

    def try_decrypt_manifest(
        path: str,
        passphrase: str,
        on_done: Callable[[BaseException | None, dict | None], None],
    ) -> None:
        restore_busy["active"] = True
        set_buttons_enabled(False, False)
        indicator.start()

        def worker() -> None:
            try:
                manifest = backup.validate_backup(path, passphrase=passphrase)
                _schedule_ui_callback(tracker.root, lambda m=manifest: on_done(None, m))
            except BaseException as exc:  # noqa: BLE001
                _schedule_ui_callback(tracker.root, lambda e=exc: on_done(e, None))

        threading.Thread(target=worker, daemon=True).start()

    def finish_decrypt_preview(exc: BaseException | None, manifest: dict | None) -> None:
        restore_busy["active"] = False
        indicator.stop()
        set_buttons_enabled(True, True)
        if exc is not None:
            if isinstance(exc, WrongPassphraseError):
                set_field_error(restore_err, str(exc))
                show_restore_passphrase_ui()
                try:
                    restore_pass_entry.select_range(0, tk.END)
                    restore_pass_entry.focus_set()
                except tk.TclError:
                    pass
                return
            tracker.ensure_status_banner().show_error(BACKUP_WRONG_FILE_MSG)
            cancel_restore_flow()
            return
        if manifest:
            restore_state["manifest"] = manifest
            restore_state["kind"] = "encrypted"
            show_confirm_bar(manifest)

    def submit_restore_passphrase() -> None:
        path = restore_state.get("path")
        if not path:
            return
        if restore_busy["active"]:
            return
        pw = restore_pass_entry.get()
        if use_vault_var.get() and _vault_unlocked(tracker) and not pw.strip():
            pw = tracker.vault_passphrase or ""
        elif not use_vault_var.get():
            pw = restore_pass_entry.get()
        if not pw.strip():
            set_field_error(restore_err, "Passphrase is required.")
            return
        restore_state["passphrase"] = pw
        try_decrypt_manifest(path, pw, finish_decrypt_preview)

    def _restore_pass_return(_event: tk.Event | None = None) -> str:
        submit_restore_passphrase()
        return "break"

    restore_pass_entry.bind("<Return>", _restore_pass_return, add="+")
    restore_pass_entry.bind("<KeyPress-Return>", _restore_pass_return, add="+")
    restore_continue_btn.configure(command=submit_restore_passphrase)

    def legacy_restore(path: str) -> None:
        if not _guard_restore_against_pending_rollback(tracker):
            return

        def show_confirm() -> None:
            show_legacy_confirm_bar(path)

        _run_after_vault_unlock(show_confirm)

    def profile_zip_restore(path: str) -> None:
        if not _guard_restore_against_pending_rollback(tracker):
            return
        try:
            manifest = backup.validate_backup(path)
        except (OSError, ValueError):
            tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
            return
        restore_state["path"] = path
        restore_state["kind"] = "profile_zip"
        restore_state["manifest"] = manifest

        def show_confirm() -> None:
            show_confirm_bar(manifest)

        _run_after_vault_unlock(show_confirm)

    def _proceed_after_backup_pick() -> None:
        path = restore_state.get("path")
        if not path:
            return
        encrypted = bool(restore_state.get("encrypted"))
        if encrypted:
            if use_vault_var.get() and _vault_unlocked(tracker):
                restore_state["passphrase"] = tracker.vault_passphrase
                show_restore_passphrase_ui()
                try_decrypt_manifest(path, tracker.vault_passphrase, finish_decrypt_preview)
                return
            show_restore_passphrase_ui()
            if use_vault_var.get() and _vault_unlocked(tracker):
                submit_restore_passphrase()
            return

        if path.lower().endswith(".json") or integral_io.is_full_backup_zip(path):
            legacy_restore(path)
            return
        if _is_profile_backup_zip(path):
            profile_zip_restore(path)
            return

        tracker.ensure_status_banner().show_error(BACKUP_WRONG_FILE_MSG)

    def restore_now() -> None:
        if restore_busy["active"] or restore_operation_in_progress():
            return
        cancel_restore_flow()
        path = filedialog.askopenfilename(
            parent=window,
            title="Restore backup",
            filetypes=[
                ("Integral backups", f"*.zip *.json *{backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX}"),
                ("Encrypted backup", f"*{backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX}"),
                ("Full zip backup", "*.zip"),
                ("Legacy JSON backup", "*.json"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return

        encrypted = backup.is_encrypted_backup_file(path)
        restore_state["path"] = path
        restore_state["encrypted"] = encrypted

        if _vault_active(tracker) and not _vault_unlocked(tracker):
            _run_after_vault_unlock(
                _proceed_after_backup_pick,
                pick_locked_hint=True,
            )
            return

        _proceed_after_backup_pick()

    export_btn.configure(command=backup_now)
    restore_btn.configure(command=restore_now)

    def on_escape(_event: tk.Event | None = None) -> str:
        if restore_busy["active"] or export_busy["active"] or restore_operation_in_progress():
            return "break"
        if plaintext_bar_visible["visible"]:
            encrypt_instead()
            return "break"
        if confirm_bar.winfo_ismapped():
            cancel_restore_flow()
            return "break"
        try:
            if restore_panel.winfo_ismapped():
                cancel_restore_flow()
                return "break"
        except tk.TclError:
            pass
        on_close()
        return "break"

    window.bind("<Escape>", on_escape, add="+")
    export_btn.bind("<Return>", lambda _e: backup_now(), add="+")
    pass_entry.bind("<Return>", lambda _e: confirm_entry.focus_set(), add="+")
    confirm_entry.bind("<Return>", lambda _e: backup_now(), add="+")
