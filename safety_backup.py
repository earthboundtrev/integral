"""Automatic pre-restore safety copies under the app data directory (#271)."""

from __future__ import annotations

import errno
import json
import os
import shutil
from datetime import datetime
from typing import TYPE_CHECKING

import backup
import profile_journal_sync
import profiles
from vault import WrongPassphraseError

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

SAFETY_BACKUPS_DIRNAME = "Safety backups"
SAFETY_BACKUP_BASENAME_PREFIX = "before-restore-"
PRE_SYNC_BACKUP_DIR_PREFIX = "pre-sync-"
SAFETY_BACKUP_MAX_KEPT = 5
PRE_SYNC_BACKUP_MAX_KEPT = 5
PRE_SYNC_INCOMING_BASENAME = "incoming-sync-bundle.json"
PRE_SYNC_INCOMING_ENC_SUFFIX = ".incoming.enc"
PRE_SYNC_APPLIED_MARKER = "sync-apply-succeeded.marker"
PRE_SYNC_LAST_GOOD_RECORD = "last-good-pre-sync.txt"

UNLOCK_VAULT_FIRST_MSG = "Unlock the vault first, then restore."
SAFETY_COPY_FAILED_BANNER = (
    "Couldn't save a safety copy of your current data, so nothing was restored."
)
SAFETY_DETAILS_UNCHANGED = "Your current data was not changed"


class SafetyBackupError(Exception):
    """Pre-restore safety copy could not be written; restore must not proceed."""

    def __init__(self, user_detail: str) -> None:
        self.user_detail = user_detail
        super().__init__(user_detail)


def safety_backups_dir() -> str:
    path = os.path.join(profiles.get_app_dir(), SAFETY_BACKUPS_DIRNAME)
    os.makedirs(path, exist_ok=True)
    return path


def _safety_backup_filenames() -> list[str]:
    directory = safety_backups_dir()
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    allowed_suffixes = (backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX, ".zip")
    out: list[str] = []
    for name in names:
        if not name.startswith(SAFETY_BACKUP_BASENAME_PREFIX):
            continue
        if name.endswith(allowed_suffixes):
            out.append(name)
    return out


def _timestamp_basename(moment: datetime) -> str:
    return moment.strftime(f"{SAFETY_BACKUP_BASENAME_PREFIX}%Y%m%d-%H%M")


def _reserve_safety_backup_path(*, vault_on: bool, moment: datetime | None = None) -> str:
    moment = moment or datetime.now()
    base = _timestamp_basename(moment)
    ext = backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX if vault_on else ".zip"
    directory = safety_backups_dir()
    candidate = os.path.join(directory, base + ext)
    if not os.path.exists(candidate):
        return candidate
    for second in range(moment.second + 1, 60):
        alt = moment.replace(second=second)
        base_alt = _timestamp_basename(alt)
        candidate = os.path.join(directory, base_alt + ext)
        if not os.path.exists(candidate):
            return candidate
    suffix = 2
    while suffix < 1000:
        candidate = os.path.join(directory, f"{base}-{suffix}{ext}")
        if not os.path.exists(candidate):
            return candidate
        suffix += 1
    raise SafetyBackupError("A safety backup filename could not be allocated.")


def _user_friendly_write_error(exc: BaseException) -> str:
    if isinstance(exc, WrongPassphraseError):
        return "The vault passphrase in memory could not secure the safety copy."
    if isinstance(exc, profile_journal_sync.ProfileJournalSyncError):
        return "Your journal layout could not be prepared for a safety copy."
    if isinstance(exc, OSError):
        err = getattr(exc, "errno", None)
        if err in (errno.ENOSPC, errno.EDQUOT):
            return "There isn't enough free disk space to save the safety copy."
        if err in (errno.EACCES, errno.EPERM, errno.EROFS):
            return "The Safety backups folder isn't writable right now."
        return "The safety copy couldn't be written to disk."
    if isinstance(exc, ValueError):
        return "The safety copy didn't pass validation after being written."
    return "The safety copy couldn't be saved."


def _pre_sync_backup_dirs() -> list[str]:
    directory = safety_backups_dir()
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    out: list[str] = []
    for name in names:
        if not name.startswith(PRE_SYNC_BACKUP_DIR_PREFIX):
            continue
        full = os.path.join(directory, name)
        if os.path.isdir(full):
            out.append(full)
    return out


def _is_pre_sync_folder_good(folder: str) -> bool:
    return os.path.isfile(os.path.join(folder, PRE_SYNC_APPLIED_MARKER))


def _pre_sync_last_good_record_path() -> str:
    return os.path.join(safety_backups_dir(), PRE_SYNC_LAST_GOOD_RECORD)


def _parse_pre_sync_last_good_basename(text: str) -> str | None:
    """Return a safe pre-sync folder basename from sidecar text, or None."""
    if not text:
        return None
    line = text.splitlines()[0].strip()
    if not line or line != os.path.basename(line):
        return None
    if ".." in line or "/" in line or "\\" in line:
        return None
    if not line.startswith(PRE_SYNC_BACKUP_DIR_PREFIX):
        return None
    if len(line) <= len(PRE_SYNC_BACKUP_DIR_PREFIX):
        return None
    return line


def _folder_from_last_good_record() -> str | None:
    record_path = _pre_sync_last_good_record_path()
    try:
        with open(record_path, "rb") as handle:
            raw_bytes = handle.read()
    except OSError:
        return None
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None
    try:
        basename = _parse_pre_sync_last_good_basename(text)
    except (ValueError, TypeError):
        return None
    if not basename:
        return None
    folder = os.path.join(safety_backups_dir(), basename)
    if os.path.isdir(folder):
        return folder
    return None


def _last_good_pre_sync_folder() -> str | None:
    best_mtime = -1.0
    best_path: str | None = None
    for folder in _pre_sync_backup_dirs():
        if not _is_pre_sync_folder_good(folder):
            continue
        try:
            mtime = os.path.getmtime(folder)
        except OSError:
            continue
        if mtime > best_mtime:
            best_mtime = mtime
            best_path = folder
    if best_path:
        return best_path
    return _folder_from_last_good_record()


def _write_pre_sync_last_good_record(folder: str) -> None:
    basename = os.path.basename(folder)
    record_path = _pre_sync_last_good_record_path()
    partial = record_path + ".partial"
    with open(partial, "w", encoding="utf-8") as handle:
        handle.write(f"{basename}\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, record_path)


def mark_pre_sync_backup_good(folder: str) -> None:
    """Mark a pre-sync folder as a completed sync apply (#430)."""
    if not folder or not os.path.isdir(folder):
        return
    marker = os.path.join(folder, PRE_SYNC_APPLIED_MARKER)
    try:
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write("1\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        pass
    try:
        _write_pre_sync_last_good_record(folder)
    except OSError:
        pass


def prune_pre_sync_backups(*, keep: int = PRE_SYNC_BACKUP_MAX_KEPT) -> None:
    paths: list[tuple[float, str]] = []
    for folder in _pre_sync_backup_dirs():
        try:
            paths.append((os.path.getmtime(folder), folder))
        except OSError:
            continue
    if not paths:
        return
    paths.sort(key=lambda item: item[0], reverse=True)
    newest = paths[0][1]
    keep_set = {newest}
    last_good = _last_good_pre_sync_folder()
    # Only reserve a slot when the folder exists (markers or valid sidecar path).
    if last_good and os.path.isdir(last_good):
        keep_set.add(last_good)
    for _mtime, folder in paths:
        if folder in keep_set:
            continue
        keep_set.add(folder)
        if len(keep_set) >= keep:
            break
    for _mtime, folder in paths:
        if folder not in keep_set:
            try:
                shutil.rmtree(folder)
            except OSError:
                pass


def _reserve_pre_sync_folder(moment: datetime | None = None) -> str:
    moment = moment or datetime.now()
    base_name = moment.strftime(f"{PRE_SYNC_BACKUP_DIR_PREFIX}%Y%m%d-%H%M")
    directory = safety_backups_dir()
    candidate = os.path.join(directory, base_name)
    if not os.path.exists(candidate):
        os.makedirs(candidate, exist_ok=True)
        return candidate
    for second in range(moment.second + 1, 60):
        alt = moment.replace(second=second)
        name = alt.strftime(f"{PRE_SYNC_BACKUP_DIR_PREFIX}%Y%m%d-%H%M")
        candidate = os.path.join(directory, name)
        if not os.path.exists(candidate):
            os.makedirs(candidate, exist_ok=True)
            return candidate
    suffix = 2
    while suffix < 1000:
        candidate = os.path.join(directory, f"{base_name}-{suffix}")
        if not os.path.exists(candidate):
            os.makedirs(candidate, exist_ok=True)
            return candidate
        suffix += 1
    raise SafetyBackupError("A pre-sync backup folder could not be allocated.")


def write_pre_sync_safety_backup(
    *,
    tracker: PersonalDevelopmentTracker,
    vault_on: bool,
    passphrase: str | None,
    creative_root: str,
    incoming_sync_bytes: bytes,
    app_data_dir: str | None = None,
) -> str:
    """Verified local snapshot + unchanged incoming bundle before sync apply (#385)."""
    if vault_on and not (passphrase or "").strip():
        raise SafetyBackupError(
            "Unlock the vault before applying sync so the safety copy can be encrypted."
        )
    folder = _reserve_pre_sync_folder()
    ext = backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX if vault_on else ".zip"
    dest_path = os.path.join(folder, f"local-copy{ext}")
    incoming_path = os.path.join(folder, PRE_SYNC_INCOMING_BASENAME)
    partial = dest_path + ".partial"
    try:
        try:
            profile_journal_sync.sync_tracker_journal_to_active_profile(tracker.data_path)
        except profile_journal_sync.ProfileJournalSyncError as exc:
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        enc_passphrase = passphrase if vault_on else None
        try:
            backup.export_backup(
                dest_path,
                creative_root=creative_root,
                passphrase=enc_passphrase,
                app_data_dir=app_data_dir,
                include_assistant_chats=False,
            )
        except Exception as exc:  # noqa: BLE001
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        if not os.path.isfile(dest_path) or os.path.getsize(dest_path) <= 0:
            raise SafetyBackupError("The safety copy didn't pass validation after being written.")
        try:
            backup.validate_backup(dest_path, passphrase=enc_passphrase)
        except Exception as exc:  # noqa: BLE001
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        if vault_on and not backup.is_encrypted_backup_file(dest_path):
            raise SafetyBackupError("The safety copy didn't pass validation after being written.")
        try:
            if vault_on:
                import base64

                from vault import encrypt_payload

                incoming_path = os.path.join(folder, f"incoming-sync-bundle{PRE_SYNC_INCOMING_ENC_SUFFIX}")
                wrapped = encrypt_payload(
                    {
                        "format": "integral_pre_sync_incoming_v1",
                        "bundle_b64": base64.b64encode(incoming_sync_bytes).decode("ascii"),
                    },
                    passphrase or "",
                )
                with open(incoming_path, "w", encoding="utf-8") as handle:
                    json.dump(wrapped, handle, indent=2, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
            else:
                with open(incoming_path, "wb") as handle:
                    handle.write(incoming_sync_bytes)
                    handle.flush()
                    os.fsync(handle.fileno())
        except OSError as exc:
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        prune_pre_sync_backups()
        return folder
    except SafetyBackupError:
        for stray in (dest_path, partial, incoming_path):
            try:
                if os.path.isfile(stray):
                    os.remove(stray)
            except OSError:
                pass
        try:
            if os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
        except OSError:
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        for stray in (dest_path, partial, incoming_path):
            try:
                if os.path.isfile(stray):
                    os.remove(stray)
            except OSError:
                pass
        try:
            if os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
        except OSError:
            pass
        raise SafetyBackupError(_user_friendly_write_error(exc)) from exc


def prune_safety_backups(*, keep: int = SAFETY_BACKUP_MAX_KEPT) -> None:
    directory = safety_backups_dir()
    paths: list[tuple[float, str]] = []
    for name in _safety_backup_filenames():
        full = os.path.join(directory, name)
        try:
            paths.append((os.path.getmtime(full), full))
        except OSError:
            continue
    paths.sort(key=lambda item: item[0], reverse=True)
    for _mtime, path in paths[keep:]:
        try:
            os.remove(path)
        except OSError:
            pass


def write_pre_restore_safety_backup(
    *,
    tracker: PersonalDevelopmentTracker,
    vault_on: bool,
    passphrase: str | None,
    creative_root: str,
    app_data_dir: str | None = None,
) -> str:
    """Write and verify a safety backup; prune older copies on success."""
    if vault_on and not (passphrase or "").strip():
        raise SafetyBackupError(
            "Unlock the vault before restoring so the safety copy can be encrypted."
        )
    dest_path = _reserve_safety_backup_path(vault_on=vault_on)
    partial = dest_path + ".partial"
    try:
        try:
            profile_journal_sync.sync_tracker_journal_to_active_profile(tracker.data_path)
        except profile_journal_sync.ProfileJournalSyncError as exc:
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        enc_passphrase = passphrase if vault_on else None
        try:
            backup.export_backup(
                dest_path,
                creative_root=creative_root,
                passphrase=enc_passphrase,
                app_data_dir=app_data_dir,
                include_assistant_chats=False,
            )
        except Exception as exc:  # noqa: BLE001
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        if not os.path.isfile(dest_path) or os.path.getsize(dest_path) <= 0:
            raise SafetyBackupError("The safety copy didn't pass validation after being written.")
        try:
            backup.validate_backup(dest_path, passphrase=enc_passphrase)
        except Exception as exc:  # noqa: BLE001
            raise SafetyBackupError(_user_friendly_write_error(exc)) from exc
        if vault_on and not backup.is_encrypted_backup_file(dest_path):
            raise SafetyBackupError("The safety copy didn't pass validation after being written.")
        prune_safety_backups()
        return dest_path
    except SafetyBackupError:
        for stray in (dest_path, partial):
            try:
                if os.path.isfile(stray):
                    os.remove(stray)
            except OSError:
                pass
        raise
    except Exception as exc:  # noqa: BLE001
        for stray in (dest_path, partial):
            try:
                if os.path.isfile(stray):
                    os.remove(stray)
            except OSError:
                pass
        raise SafetyBackupError(_user_friendly_write_error(exc)) from exc


def safety_details_message(detail: str) -> str:
    detail = detail.strip()
    if not detail:
        detail = "The safety copy couldn't be saved."
    return f"{detail}\n\n{SAFETY_DETAILS_UNCHANGED}"


def middle_ellipsize_path(path: str, max_chars: int = 72) -> str:
    """Shorten long paths for banner text; keep drive/root and filename."""
    normalized = os.path.normpath(path)
    if len(normalized) <= max_chars:
        return normalized
    folder, name = os.path.split(normalized)
    if len(name) >= max_chars - 5:
        return "…" + name[-(max_chars - 1) :]
    room = max_chars - len(name) - 3
    if room < 8:
        return "…" + name
    head = folder[: room // 2]
    tail = folder[-(room - len(head)) :]
    return f"{head}…{tail}{os.sep}{name}"