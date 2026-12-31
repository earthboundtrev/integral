"""Optional encryption at rest for Integral journal data."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import sys
import threading
from typing import Any, Iterator

try:
    from cryptography.fernet import Fernet, InvalidToken
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    CRYPTO_AVAILABLE = True
except ImportError:
    CRYPTO_AVAILABLE = False
    InvalidToken = None  # type: ignore[misc, assignment]


ENVELOPE_VERSION = 1
_derived_key_cache: dict[tuple[str, bytes], bytes] = {}
_save_lock = threading.Lock()

_LEFTOVER_SAVE_TEMP_WARNING = (
    "Could not remove a leftover save temp file; will retry on the next save."
)
_MISMATCHED_JOURNAL_BACKUP_WARNING = (
    "Could not remove a mismatched journal backup file; will retry on the next save."
)
_STARTUP_DEFER_BACKUP_CLEANUP_WARNING = (
    "Journal backup cleanup was deferred because the live journal could not be verified."
)
_SWEEP_PATH_SKIPPED_WARNING = (
    "Journal cleanup was skipped for a profile path that could not be verified."
)
_JOURNAL_BASENAME = "data.json"


class VaultPassphraseError(Exception):
    """Passphrase missing or incorrect — not file corruption."""


class PassphraseRequiredError(VaultPassphraseError):
    """Encrypted journal requires a passphrase."""


class WrongPassphraseError(VaultPassphraseError):
    """Decryption failed because the passphrase does not match."""


class PlaintextJournalDowngradeRefusedError(Exception):
    """A plaintext save was blocked to keep encrypted journal files unchanged."""

    def __init__(self) -> None:
        super().__init__("Could not save your data.")


class JournalLinkChangedError(Exception):
    """Symlinked data.json moved before a save or recovery could finish."""

    def __init__(self) -> None:
        super().__init__(
            "Your journal link changed before the operation could finish. Try again."
        )


class _DanglingLinkBecameWorkingRetry(Exception):
    """Symlink target appeared mid-save; retry the whole save once."""


_plaintext_downgrade_allow_depth = threading.local()


@contextlib.contextmanager
def allow_plaintext_journal_downgrade() -> Iterator[None]:
    """Allow replacing encrypted journal artifacts with a plaintext save (explicit user paths only)."""
    depth = getattr(_plaintext_downgrade_allow_depth, "value", 0)
    _plaintext_downgrade_allow_depth.value = depth + 1
    try:
        yield
    finally:
        _plaintext_downgrade_allow_depth.value = depth


def plaintext_journal_downgrade_allowed() -> bool:
    return getattr(_plaintext_downgrade_allow_depth, "value", 0) > 0


def peek_plaintext_journal_settings(data_path: str) -> dict[str, Any]:
    """Read ``settings`` from a readable plaintext journal without decrypting."""
    if not _is_readable_plaintext_journal(data_path):
        return {"dark_mode": False}
    try:
        with open(data_path, encoding="utf-8") as handle:
            raw = json.load(handle)
        if isinstance(raw, dict):
            settings = raw.get("settings")
            if isinstance(settings, dict):
                return dict(settings)
    except (json.JSONDecodeError, OSError, TypeError):
        pass
    return {"dark_mode": False}


def _profile_id_for_data_path(data_path: str) -> str | None:
    import profiles

    if os.path.basename(data_path) != _JOURNAL_BASENAME:
        return None
    import paths

    if os.path.normcase(os.path.normpath(data_path)) == os.path.normcase(
        os.path.normpath(paths.data_file())
    ):
        return profiles.read_active_profile_id()
    profile_dir = os.path.dirname(data_path)
    pid = os.path.basename(profile_dir)
    try:
        return profiles.require_safe_profile_id(pid)
    except ValueError:
        return None


def _preserve_encrypted_bak_for_vault_marker(data_path: str) -> bool:
    """True when mismatched encrypted .bak must be kept (#366)."""
    import profiles

    profile_id = _profile_id_for_data_path(data_path)
    if not profile_id or not profiles.journal_vault_marker_expects_warning(profile_id):
        return False
    bak_path = f"{data_path}.bak"
    if not os.path.exists(bak_path) or not is_encrypted_file(bak_path):
        return False
    live_format = confirmed_live_journal_encrypted(data_path)
    if live_format is True:
        return False
    return live_format is False or live_format is None


def vault_encryption_disclosure(*, vault_on: bool) -> str:
    """User-facing summary of what the vault encrypts (#391)."""
    if vault_on:
        return (
            "ON — your journal and workout store are encrypted on this computer. "
            "A plain zip backup is not encrypted; use Encrypt with passphrase for backups."
        )
    return (
        "OFF — nothing is encrypted at rest on this computer, "
        "including your journal and workout and body data."
    )


BACKUP_PLAINTEXT_EXPORT_WARNING = (
    "This backup won't be encrypted. Anyone with the file can read your journal, "
    "workout and body data, and other data in the zip."
)


def backup_dialog_intro(*, vault_on: bool) -> str:
    """Opening copy for Backup & Restore (#391)."""
    if vault_on:
        scope = (
            "With the vault on, your journal and workout store are encrypted on this computer. "
            "A plain zip backup is not encrypted; choose Encrypt with passphrase for an "
            "encrypted backup file."
        )
    else:
        scope = (
            "Nothing is encrypted at rest on this computer, including your journal and "
            "workout and body data. A plain zip backup is not encrypted. Encrypted backups "
            "use a separate .integral-backup.enc container."
        )
    return (
        f"{scope}\n\n"
        "Full backup zip from Export includes life data, creative manuscripts, and fitness.db "
        "when present.\n\n"
        "Restore replaces current data. Your current data is saved automatically before apply."
    )


def _plaintext_save_would_harm_encrypted_artifacts(path: str) -> bool:
    """True when a plaintext save would replace encrypted on-disk journal artifacts."""
    storage = journal_storage_path(path)
    for candidate in (path, storage):
        if os.path.exists(candidate) and is_encrypted_file(candidate):
            return True
    if os.path.basename(path) == _JOURNAL_BASENAME:
        for bak_path in _journal_bak_candidates(path):
            if os.path.exists(bak_path) and is_encrypted_file(bak_path):
                return True
    else:
        bak_path = f"{path}.bak"
        if os.path.exists(bak_path) and is_encrypted_file(bak_path):
            return True
    return False


def _assert_plaintext_save_allowed(path: str, *, encrypted: bool) -> None:
    if encrypted:
        return
    if plaintext_journal_downgrade_allowed():
        return
    if _plaintext_save_would_harm_encrypted_artifacts(path):
        raise PlaintextJournalDowngradeRefusedError()


def _is_readable_plaintext_journal(path: str) -> bool:
    if not os.path.exists(path):
        return False
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return isinstance(data, dict) and not data.get("integral_encrypted")
    except (json.JSONDecodeError, OSError, TypeError):
        return False


def _live_journal_present_for_startup(data_path: str) -> bool:
    """True when ``data.json`` resolves to a regular file, including via symlink (#518)."""
    return os.path.isfile(data_path)


def _journal_path_follows_link(link_path: str) -> bool:
    if os.path.basename(link_path) != _JOURNAL_BASENAME:
        return False
    if not os.path.lexists(link_path):
        return False
    if os.path.islink(link_path):
        return True
    if sys.platform == "win32":
        is_junction = getattr(os.path, "isjunction", None)
        if is_junction is not None and is_junction(link_path):
            return True
    return False


def _journal_file_symlink(link_path: str) -> bool:
    """True for symlinks/junctions that are not directory links (incl. dangling file links)."""
    if not _journal_path_follows_link(link_path):
        return False
    try:
        resolved = os.path.realpath(link_path)
    except OSError:
        return False
    return not os.path.isdir(resolved)


def journal_storage_path(link_path: str) -> str:
    """Directory for journal bytes (``.tmp`` / ``.bak`` / replace) while keeping a symlink.

    When ``link_path`` is a symlink to a regular journal file, use the resolved target path
  so ``os.replace`` never replaces the link inode. ``os.path.realpath`` also follows
  Windows junctions and OneDrive-style reparse points that behave as directory links.

    Dangling symlinks, symlinks to directories, plain missing paths, and regular files keep
    ``link_path`` (no write-through that would create a missing symlink target).
    """
    if os.path.basename(link_path) != _JOURNAL_BASENAME:
        return link_path
    if not os.path.lexists(link_path):
        return link_path
    follows_link = os.path.islink(link_path)
    if not follows_link and sys.platform == "win32":
        is_junction = getattr(os.path, "isjunction", None)
        if is_junction is not None and is_junction(link_path):
            follows_link = True
    if follows_link:
        try:
            resolved = os.path.realpath(link_path)
        except OSError:
            return link_path
        if os.path.isdir(resolved):
            return link_path
        if not os.path.isfile(resolved):
            return link_path
        return resolved
    return link_path


def _journal_bak_candidates(link_path: str) -> tuple[str, ...]:
    storage = journal_storage_path(link_path)
    if storage == link_path:
        return (f"{link_path}.bak",)
    return (f"{storage}.bak", f"{link_path}.bak")


def _resolve_existing_journal_bak(link_path: str) -> str | None:
    for candidate in _journal_bak_candidates(link_path):
        if os.path.isfile(candidate) and not os.path.islink(candidate):
            return candidate
    return None


def encrypted_journal_envelope_path(data_path: str) -> str | None:
    """Return the path to an encrypted journal envelope (main file or .bak)."""
    storage = journal_storage_path(data_path)
    paths_to_check = [data_path]
    if storage != data_path:
        paths_to_check.append(storage)
    for live in paths_to_check:
        if not os.path.exists(live):
            continue
        if is_encrypted_file(live):
            return live
        if _is_readable_plaintext_journal(live):
            return None
    if os.path.basename(data_path) == _JOURNAL_BASENAME:
        for bak_path in _journal_bak_candidates(data_path):
            if os.path.islink(bak_path):
                continue
            if is_encrypted_file(bak_path):
                return bak_path
        return None
    bak_path = f"{data_path}.bak"
    if is_encrypted_file(bak_path):
        return bak_path
    return None


def capture_journal_link_snapshot(link_path: str) -> tuple[str, str] | None:
    """Record a ``data.json`` symlink identity for later recheck, including dangling links (#518)."""
    if not _journal_file_symlink(link_path):
        return None
    try:
        link_abs = os.path.normcase(os.path.abspath(link_path))
        target_real = os.path.normcase(os.path.realpath(link_path))
        return (link_abs, target_real)
    except OSError:
        return None


def _relocate_journal_temp_if_needed(temp_path: str, storage_path: str) -> str:
    new_temp = f"{storage_path}.tmp"
    if os.path.normcase(os.path.abspath(new_temp)) == os.path.normcase(os.path.abspath(temp_path)):
        return temp_path
    if os.path.exists(temp_path):
        os.replace(temp_path, new_temp)
    return new_temp


def assert_journal_link_snapshot_unchanged(
    link_path: str,
    snapshot: tuple[str, str] | None,
    *,
    expected_storage_path: str | None = None,
) -> None:
    if snapshot is None:
        return
    try:
        link_abs = os.path.normcase(os.path.abspath(link_path))
        target_real = os.path.normcase(os.path.realpath(link_path))
    except OSError:
        raise JournalLinkChangedError() from None
    if link_abs != snapshot[0] or target_real != snapshot[1]:
        raise JournalLinkChangedError()
    if expected_storage_path is not None:
        if os.path.normcase(os.path.abspath(expected_storage_path)) != snapshot[1]:
            raise JournalLinkChangedError()


def startup_should_offer_missing_journal_restore(data_path: str) -> bool:
    """True when live ``data.json`` is absent but an encrypted ``data.json.bak`` exists (#364)."""
    if os.path.basename(data_path) != _JOURNAL_BASENAME:
        return False
    if _live_journal_present_for_startup(data_path):
        return False
    for bak_path in _journal_bak_candidates(data_path):
        if os.path.islink(bak_path):
            continue
        if is_encrypted_file(bak_path):
            return True
    return False


def format_encrypted_backup_saved_display(bak_path: str, *, include_days_ago: bool = False) -> str | None:
    """Local date/time label for an encrypted backup file (mtime), or None when unknown."""
    from datetime import date, datetime, timezone

    try:
        st = os.stat(bak_path)
    except OSError:
        return None
    local = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).astimezone()
    try:
        time_part = local.strftime("%-I:%M %p")
    except ValueError:
        time_part = local.strftime("%I:%M %p").lstrip("0")
    try:
        date_part = local.strftime("%b %-d, %Y")
    except ValueError:
        date_part = local.strftime("%b %d, %Y")
    display = f"{date_part} at {time_part}"
    if include_days_ago:
        days = (date.today() - local.date()).days
        if days >= 1:
            display += f" ({days} days ago)"
    return display


MSG_MISSING_JOURNAL_RESTORE_FAILED = (
    "The backup couldn't be restored. Nothing was changed. Your backup is still there."
)
RESTORE_WRONG_PASSPHRASE_SENTINEL = "wrong_passphrase"


def restore_missing_live_from_encrypted_backup(data_path: str, passphrase: str) -> tuple[bool, str]:
    """Verify passphrase and promote encrypted ``.bak`` to live without modifying the backup (#364)."""
    if not startup_should_offer_missing_journal_restore(data_path):
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
    if not CRYPTO_AVAILABLE:
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
    bak_path = None
    for candidate in _journal_bak_candidates(data_path):
        if os.path.islink(candidate):
            continue
        if is_encrypted_file(candidate):
            bak_path = candidate
            break
    if bak_path is None:
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
    try:
        with open(bak_path, encoding="utf-8") as handle:
            envelope = json.load(handle)
        if not isinstance(envelope, dict) or not envelope.get("integral_encrypted"):
            return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
        decrypt_payload(envelope, passphrase)
    except WrongPassphraseError:
        return False, RESTORE_WRONG_PASSPHRASE_SENTINEL
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED

    if not _fitness_passphrase_ok_for_reenable(passphrase):
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED

    try:
        bak_bytes = open(bak_path, "rb").read()
    except OSError:
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED

    from integral_io import atomic_copy_file

    try:
        if os.path.lexists(data_path):
            if os.path.islink(data_path):
                if os.path.isfile(data_path):
                    return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
                try:
                    os.unlink(data_path)
                except OSError:
                    return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
            elif os.path.isfile(data_path):
                return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
        atomic_copy_file(bak_path, data_path)
        if not is_encrypted_file(data_path):
            raise OSError("live_not_encrypted")
    except Exception:
        if os.path.lexists(data_path) and not os.path.islink(data_path):
            try:
                os.remove(data_path)
            except OSError:
                pass
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED

    try:
        if open(bak_path, "rb").read() != bak_bytes:
            return False, MSG_MISSING_JOURNAL_RESTORE_FAILED
    except OSError:
        return False, MSG_MISSING_JOURNAL_RESTORE_FAILED

    try:
        _finalize_missing_journal_restore(data_path, passphrase)
    except Exception:
        _logger().warning("missing_journal_restore_finalize_failed")
    return True, ""


def _finalize_missing_journal_restore(data_path: str, passphrase: str) -> None:
    from progression.fitness_store_io import configure_fitness_vault, sync_fitness_store_after_journal_reenable

    import profiles

    profiles.set_journal_vault_marker(profiles.read_active_profile_id(), on=True)
    configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
    try:
        sync_fitness_store_after_journal_reenable(passphrase)
    except Exception:
        _logger().warning("missing_journal_restore_fitness_sync_failed")


def _logger():
    from integral_logging import get_logger

    return get_logger()


def save_temp_path(data_path: str) -> str:
    return f"{data_path}.tmp"


def _is_same_or_within(child: str, parent_dir: str) -> bool:
    """True when ``child`` resolves to ``parent_dir`` or a path inside it."""
    try:
        parent = os.path.normcase(os.path.realpath(parent_dir))
        target = os.path.normcase(os.path.realpath(child))
    except OSError:
        return False
    if target == parent:
        return True
    return target.startswith(parent + os.sep)


def _artifact_paths_for_journal(data_path: str) -> tuple[str, str, str]:
    return (data_path, save_temp_path(data_path), f"{data_path}.bak")


def _journal_artifacts_contained(data_path: str, container_dir: str) -> bool:
    if os.path.basename(data_path) != _JOURNAL_BASENAME:
        return False
    for artifact in _artifact_paths_for_journal(data_path):
        if os.path.lexists(artifact) and not _is_same_or_within(artifact, container_dir):
            return False
    if not _is_same_or_within(data_path, container_dir):
        return False
    temp_name = f"{_JOURNAL_BASENAME}.tmp"
    bak_name = f"{_JOURNAL_BASENAME}.bak"
    for artifact in _artifact_paths_for_journal(data_path):
        base = os.path.basename(artifact)
        if base not in (_JOURNAL_BASENAME, temp_name, bak_name):
            return False
    return True


def confirmed_live_journal_encrypted(data_path: str) -> bool | None:
    """Return the on-disk encryption mode when the primary journal is readable; else None."""
    if not os.path.isfile(data_path):
        return None
    if is_encrypted_file(data_path):
        return True
    if _is_readable_plaintext_journal(data_path):
        return False
    return None


def effective_journal_encryption_state(data_path: str) -> bool | None:
    """Journal encryption mode for startup gating when live ``data.json`` may be absent (#517)."""
    state = confirmed_live_journal_encrypted(data_path)
    if state is not None:
        return state
    if os.path.lexists(data_path):
        return None
    if os.path.basename(data_path) == _JOURNAL_BASENAME:
        for bak_path in _journal_bak_candidates(data_path):
            if os.path.islink(bak_path) or not os.path.isfile(bak_path):
                continue
            if is_encrypted_file(bak_path):
                return True
            if _is_readable_plaintext_journal(bak_path):
                return False
        return None
    bak_path = f"{data_path}.bak"
    if not os.path.isfile(bak_path) or os.path.islink(bak_path):
        return None
    if is_encrypted_file(bak_path):
        return True
    if _is_readable_plaintext_journal(bak_path):
        return False
    return None


def journal_confirms_plaintext_on_disk(data_path: str) -> bool:
    """True only when live ``data.json`` is readable and not vault-encrypted."""
    return confirmed_live_journal_encrypted(data_path) is False


def plaintext_fitness_recovery_permitted(data_path: str) -> bool:
    """Whether startup may promote a plaintext ``fitness.db.bak`` (#517).

    Encrypted-journal and unknown-journal states block plaintext workout recovery;
    callers keep skipped plaintext backups on disk.
    """
    return effective_journal_encryption_state(data_path) is False


def try_remove_leftover_save_temp(data_path: str, *, container_dir: str | None = None) -> bool:
    """Remove ``data.json.tmp`` in the same folder as ``data_path`` if present."""
    if container_dir is not None and not _journal_artifacts_contained(data_path, container_dir):
        _logger().warning(_SWEEP_PATH_SKIPPED_WARNING)
        return False
    storage_path = (
        journal_storage_path(data_path)
        if os.path.basename(data_path) == _JOURNAL_BASENAME
        else data_path
    )
    temp_path = f"{storage_path}.tmp"
    if os.path.basename(data_path) == _JOURNAL_BASENAME and not temp_path.endswith(
        f"{_JOURNAL_BASENAME}.tmp"
    ):
        return False
    if not os.path.exists(temp_path):
        return True
    try:
        os.remove(temp_path)
        return True
    except OSError:
        _logger().warning(_LEFTOVER_SAVE_TEMP_WARNING)
        return False


def _journal_backup_paths(data_path: str) -> tuple[str, ...]:
    if os.path.basename(data_path) == _JOURNAL_BASENAME:
        return _journal_bak_candidates(data_path)
    return (f"{data_path}.bak",)


def _remove_mismatched_journal_backup(data_path: str, *, encrypted: bool) -> bool:
    """Delete ``data.json.bak`` copies whose envelope format differs from the live journal."""
    ok = True
    link_bak = f"{data_path}.bak"
    for bak_path in _journal_backup_paths(data_path):
        if os.path.basename(bak_path) != f"{_JOURNAL_BASENAME}.bak":
            continue
        if not os.path.exists(bak_path):
            continue
        if (
            _preserve_encrypted_bak_for_vault_marker(data_path)
            and not plaintext_journal_downgrade_allowed()
            and os.path.normcase(os.path.abspath(bak_path))
            == os.path.normcase(os.path.abspath(link_bak))
        ):
            continue
        bak_encrypted = is_encrypted_file(bak_path)
        mismatch = (encrypted and not bak_encrypted) or (not encrypted and bak_encrypted)
        if not mismatch:
            continue
        try:
            os.remove(bak_path)
        except OSError:
            _logger().warning(_MISMATCHED_JOURNAL_BACKUP_WARNING)
            ok = False
    return ok


def journal_has_plaintext_artifacts(data_path: str) -> bool:
    """True when the live journal or any candidate ``.bak`` is plaintext on disk."""
    if os.path.isfile(data_path) and not is_encrypted_file(data_path):
        return True
    for bak_path in _journal_backup_paths(data_path):
        if os.path.isfile(bak_path) and not is_encrypted_file(bak_path):
            return True
    return False


def drop_opposite_format_journal_backup(path: str, *, encrypted: bool) -> None:
    """Remove a .bak that does not match the on-disk journal format after a successful save."""
    _remove_mismatched_journal_backup(path, encrypted=encrypted)


def drop_mismatched_journal_backup_after_journal_open(data_path: str) -> None:
    """Remove a format-mismatched .bak after the live journal has been opened."""
    with _save_lock:
        live_format = confirmed_live_journal_encrypted(data_path)
        if live_format is None:
            return
        _remove_mismatched_journal_backup(data_path, encrypted=live_format)


def _drop_mismatched_backups_on_validated_journal_paths() -> None:
    for data_path in _validated_journal_sweep_data_paths():
        live_format = confirmed_live_journal_encrypted(data_path)
        if live_format is None:
            continue
        _remove_mismatched_journal_backup(data_path, encrypted=live_format)


def drop_mismatched_journal_backups_after_journal_open() -> None:
    """Drop mismatched ``.bak`` files on every validated journal path after open."""
    with _save_lock:
        _drop_mismatched_backups_on_validated_journal_paths()


def retry_journal_save_artifact_cleanup(data_path: str) -> None:
    """Retry removing a leftover save temp for one journal path (pre-save only)."""
    try_remove_leftover_save_temp(data_path)


def iter_journal_sweep_targets(*, prepare_layout: bool = True) -> list[tuple[str, str]]:
    """Return ``(data.json path, owning profile directory)`` pairs for startup sweeps."""
    import paths
    import profiles

    if prepare_layout:
        profiles.ensure_app_structure()
    profiles_root = profiles.get_profiles_root()
    seen: set[str] = set()
    out: list[tuple[str, str]] = []

    def _append(data_path: str, container_dir: str) -> None:
        key = os.path.normcase(os.path.normpath(data_path))
        if key in seen:
            return
        seen.add(key)
        out.append((data_path, container_dir))

    root_data = paths.data_file()
    root_container = os.path.dirname(root_data) or "."
    _append(root_data, root_container)

    if prepare_layout:
        profile_rows = profiles.list_profiles()
    else:
        profile_rows: list[dict[str, Any]] = []
        config_path = profiles.get_config_path()
        if os.path.isfile(config_path):
            try:
                with open(config_path, encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    raw_profiles = loaded.get("profiles")
                    if isinstance(raw_profiles, list):
                        profile_rows = [p for p in raw_profiles if isinstance(p, dict)]
            except (json.JSONDecodeError, OSError, TypeError, UnicodeDecodeError):
                profile_rows = []

    for profile in profile_rows:
        try:
            profile_id = profiles.require_safe_profile_id(profile.get("id"))
        except ValueError:
            _logger().warning(_SWEEP_PATH_SKIPPED_WARNING)
            continue
        profile_dir = profiles.get_profile_dir(profile_id)
        if not _is_same_or_within(profile_dir, profiles_root):
            _logger().warning(_SWEEP_PATH_SKIPPED_WARNING)
            continue
        data_path = os.path.join(profile_dir, _JOURNAL_BASENAME)
        _append(data_path, profile_dir)
    return out


def _validated_journal_sweep_data_paths() -> list[str]:
    """Journal ``data.json`` paths that pass container validation (issue #275-style paths)."""
    paths_out: list[str] = []
    for data_path, container_dir in iter_journal_sweep_targets(prepare_layout=False):
        if _journal_artifacts_contained(data_path, container_dir):
            paths_out.append(data_path)
    return paths_out


def sweep_journal_save_artifacts_at_startup() -> None:
    """Remove leftover save temps before the first save (defer .bak cleanup until open)."""
    for data_path, container_dir in iter_journal_sweep_targets():
        if not _journal_artifacts_contained(data_path, container_dir):
            _logger().warning(_SWEEP_PATH_SKIPPED_WARNING)
            continue
        try_remove_leftover_save_temp(data_path, container_dir=container_dir)
        if confirmed_live_journal_encrypted(data_path) is None:
            bak_path = f"{data_path}.bak"
            if os.path.lexists(bak_path):
                _logger().warning(_STARTUP_DEFER_BACKUP_CLEANUP_WARNING)


def is_encrypted_file(path: str) -> bool:
    if not os.path.exists(path):
        return False
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return isinstance(data, dict) and data.get("integral_encrypted") is True
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, OSError):
        return False


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Install cryptography: pip install cryptography")
    cache_key = (passphrase, salt)
    cached = _derived_key_cache.get(cache_key)
    if cached is not None:
        return cached
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=390_000,
    )
    key = base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))
    _derived_key_cache[cache_key] = key
    return key


def _existing_salt(path: str) -> bytes | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and data.get("integral_encrypted") and data.get("salt"):
            return base64.b64decode(data["salt"])
    except (json.JSONDecodeError, OSError, ValueError):
        return None
    return None


def encrypt_payload(
    payload: dict[str, Any],
    passphrase: str,
    *,
    salt: bytes | None = None,
) -> dict[str, Any]:
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Install cryptography: pip install cryptography")
    if salt is None:
        salt = os.urandom(16)
    key = _derive_key(passphrase, salt)
    token = Fernet(key).encrypt(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {
        "integral_encrypted": True,
        "envelope_version": ENVELOPE_VERSION,
        "salt": base64.b64encode(salt).decode("ascii"),
        "ciphertext": token.decode("ascii"),
    }


def decrypt_payload(envelope: dict[str, Any], passphrase: str) -> dict[str, Any]:
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Install cryptography: pip install cryptography")
    if not envelope.get("integral_encrypted"):
        raise ValueError("File is not an Integral encrypted envelope.")
    salt = base64.b64decode(envelope["salt"])
    key = _derive_key(passphrase, salt)
    try:
        raw = Fernet(key).decrypt(envelope["ciphertext"].encode("ascii"))
    except InvalidToken:
        raise WrongPassphraseError("Incorrect passphrase for encrypted journal.") from None
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Decrypted payload is invalid.")
    return data


def load_data_file(path: str, passphrase: str | None) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        raw = json.load(handle)
    if isinstance(raw, dict) and raw.get("integral_encrypted"):
        if not passphrase:
            raise PassphraseRequiredError("Passphrase required for encrypted journal.")
        return decrypt_payload(raw, passphrase)
    return raw


def load_data_file_with_recovery(
    path: str, 
    passphrase: str | None,
    *,
    on_recovery_prompt=None,
    on_both_corrupt_prompt=None
) -> dict[str, Any]:
    """Load data.json with automatic recovery from .bak if corrupt.
    
    If data.json fails to load or parse:
    1. Try to load from data.json.bak
    2. If .bak is valid, prompt to restore it (via callback)
    3. If both are corrupt, prompt to preserve and start empty
    
    Args:
        path: Path to data.json
        passphrase: Vault passphrase if encrypted
        on_recovery_prompt: Callable(bak_path, bak_timestamp_str) -> bool
            Returns True to restore from backup, False to abort
        on_both_corrupt_prompt: Callable() -> bool
            Returns True to preserve corrupt file and start empty, False to abort
    
    Returns:
        Loaded data dict (or empty dict if starting fresh)
        
    Raises:
        ValueError: If user declines recovery and no valid data exists
    """
    import logging
    import shutil
    from datetime import datetime
    
    # Try to load the main file
    try:
        return load_data_file(path, passphrase)
    except VaultPassphraseError:
        raise
    except PermissionError:
        raise
    except (json.JSONDecodeError, ValueError) as e:
        logging.error(f"Failed to load {path}: {e}")
        
        bak_candidates = (
            _journal_bak_candidates(path)
            if os.path.basename(path) == _JOURNAL_BASENAME
            else (f"{path}.bak",)
        )
        bak_path = None
        bak_data = None
        bak_timestamp = None

        for candidate in bak_candidates:
            if not os.path.isfile(candidate) or os.path.islink(candidate):
                continue
            try:
                bak_data = load_data_file(candidate, passphrase)
                bak_stat = os.stat(candidate)
                bak_timestamp = datetime.fromtimestamp(bak_stat.st_mtime).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                bak_path = candidate
                break
            except VaultPassphraseError:
                raise
            except PermissionError:
                raise
            except (json.JSONDecodeError, ValueError) as bak_e:
                logging.error(f"Backup {candidate} is also corrupt: {bak_e}")
                continue

        # If backup is valid, offer to restore it
        if bak_data is not None and bak_path is not None:
            link_snapshot = capture_journal_link_snapshot(path)
            if on_recovery_prompt is None or on_recovery_prompt(bak_path, bak_timestamp):
                corrupt_path = f"{path}.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
                corrupt_src = journal_storage_path(path)
                if not os.path.exists(corrupt_src):
                    corrupt_src = path
                if os.path.exists(corrupt_src):
                    shutil.copy2(corrupt_src, corrupt_path)
                    logging.info(f"Preserved corrupt file as {corrupt_path}")

                from integral_io import atomic_copy_file

                try:
                    atomic_copy_file(
                        bak_path,
                        path,
                        journal_link_snapshot=link_snapshot,
                    )
                except JournalLinkChangedError:
                    write_dest = journal_storage_path(path)
                    leftover = f"{write_dest}.tmp"
                    if os.path.lexists(leftover):
                        try:
                            os.remove(leftover)
                        except OSError:
                            pass
                    raise
                logging.info(f"Restored from backup: {bak_path}")
                return bak_data
            else:
                raise ValueError("User declined recovery from backup")
        
        # Both files are corrupt - offer to start empty
        if on_both_corrupt_prompt is None or on_both_corrupt_prompt():
            # Preserve corrupt file
            corrupt_path = f"{path}.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            if os.path.exists(path):
                shutil.copy2(path, corrupt_path)
                logging.info(f"Preserved corrupt file as {corrupt_path}")
            
            # Start with empty data
            logging.warning("Starting with empty data after corruption")
            return {}
        else:
            raise ValueError("User declined to start with empty data")



def _post_save_mismatch_cleanup(saved_path: str, *, encrypted: bool) -> None:
    if encrypted:
        _remove_mismatched_journal_backup(saved_path, encrypted=True)
        _drop_mismatched_backups_on_validated_journal_paths()
        return
    if plaintext_journal_downgrade_allowed():
        _remove_mismatched_journal_backup(saved_path, encrypted=False)
        return
    for data_path in _validated_journal_sweep_data_paths():
        if _preserve_encrypted_bak_for_vault_marker(data_path):
            continue
        bak_path = f"{data_path}.bak"
        if os.path.exists(bak_path) and is_encrypted_file(bak_path):
            continue
        live_format = confirmed_live_journal_encrypted(data_path)
        if live_format is None:
            continue
        _remove_mismatched_journal_backup(data_path, encrypted=live_format)


def save_data_file(path: str, payload: dict[str, Any], *, encrypted: bool, passphrase: str | None) -> None:
    """Atomically save data.json with backup rotation.
    
    Write to temp file, fsync, then os.replace. Before replacing, rotate the
    current good data.json to data.json.bak. Use a lock to serialize saves.
    """
    import paths

    paths.guard_journal_write_path(path)
    for dangling_attempt in range(2):
        try:
            _save_data_file_locked(path, payload, encrypted=encrypted, passphrase=passphrase)
            break
        except _DanglingLinkBecameWorkingRetry:
            if dangling_attempt == 1:
                raise JournalLinkChangedError() from None
            continue
    with _save_lock:
        _post_save_mismatch_cleanup(path, encrypted=encrypted)


def _save_data_file_locked(
    path: str,
    payload: dict[str, Any],
    *,
    encrypted: bool,
    passphrase: str | None,
) -> None:
    with _save_lock:
        file_symlink = _journal_file_symlink(path)
        link_snapshot = capture_journal_link_snapshot(path) if file_symlink else None
        storage_path = journal_storage_path(path)
        started_dangling = file_symlink and storage_path == path
        pinned_target: str | None = None
        if file_symlink and storage_path != path:
            pinned_target = storage_path
        _assert_plaintext_save_allowed(path, encrypted=encrypted)
        retry_journal_save_artifact_cleanup(path)
        os.makedirs(os.path.dirname(storage_path) or ".", exist_ok=True)
        if encrypted:
            if not passphrase:
                raise PassphraseRequiredError("Passphrase required to save encrypted journal.")
            salt = _existing_salt(path)
            to_write = encrypt_payload(payload, passphrase, salt=salt)
        else:
            to_write = payload

        def _abort_if_dangling_became_working() -> None:
            if started_dangling and journal_storage_path(path) != path:
                raise _DanglingLinkBecameWorkingRetry()

        def _refresh_symlink_storage() -> None:
            nonlocal storage_path, pinned_target, bak_path, temp_path
            if not file_symlink:
                return
            assert_journal_link_snapshot_unchanged(path, link_snapshot)
            active = journal_storage_path(path)
            if active != path:
                pinned_target = active
            if pinned_target is not None:
                storage_path = pinned_target
            bak_path = f"{storage_path}.bak"
            temp_path = _relocate_journal_temp_if_needed(temp_path, storage_path)

        temp_path = f"{storage_path}.tmp"
        bak_path = f"{storage_path}.bak"
        rotated = False
        try:
            if file_symlink:
                assert_journal_link_snapshot_unchanged(path, link_snapshot)
                active = journal_storage_path(path)
                if active != path:
                    pinned_target = active
                if pinned_target is not None:
                    storage_path = pinned_target
                    temp_path = _relocate_journal_temp_if_needed(temp_path, storage_path)
                    bak_path = f"{storage_path}.bak"
            with open(temp_path, "w", encoding="utf-8") as handle:
                json.dump(to_write, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())

            if file_symlink:
                _refresh_symlink_storage()

            if os.path.exists(storage_path):
                if file_symlink:
                    _abort_if_dangling_became_working()
                if os.path.exists(bak_path):
                    os.remove(bak_path)
                if file_symlink:
                    _refresh_symlink_storage()
                os.replace(storage_path, bak_path)
                rotated = True

            if file_symlink:
                _abort_if_dangling_became_working()
                _refresh_symlink_storage()
            os.replace(temp_path, storage_path)
            try_remove_leftover_save_temp(path)
        except _DanglingLinkBecameWorkingRetry:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    _logger().warning(_LEFTOVER_SAVE_TEMP_WARNING)
            if rotated and os.path.exists(bak_path) and not os.path.exists(storage_path):
                try:
                    os.replace(bak_path, storage_path)
                except OSError:
                    pass
            raise
        except Exception:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    _logger().warning(_LEFTOVER_SAVE_TEMP_WARNING)
            if rotated and os.path.exists(bak_path) and not os.path.exists(storage_path):
                try:
                    os.replace(bak_path, storage_path)
                except OSError:
                    pass
            raise


def startup_should_show_vault_off_warning(data_path: str) -> bool:
    """True when Option A warning should block startup (#366)."""
    import profiles

    if not profiles.journal_vault_marker_expects_warning():
        return False
    if encrypted_journal_envelope_path(data_path) is not None:
        return False
    return True


def _next_nonexistent_journal_sibling(path: str) -> str:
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


def move_encrypted_journal_backup_aside(data_path: str) -> str | None:
    """Move an encrypted ``data.json.bak`` aside; return aside path if moved."""
    bak_path = f"{data_path}.bak"
    if not os.path.exists(bak_path) or not is_encrypted_file(bak_path):
        return None
    aside = _next_nonexistent_journal_sibling(f"{bak_path}.encrypted-held")
    os.replace(bak_path, aside)
    _logger().info("journal_bak_set_aside")
    return aside


def _encrypt_plaintext_bak_if_present(data_path: str, passphrase: str) -> None:
    bak_path = f"{data_path}.bak"
    if not os.path.isfile(bak_path) or is_encrypted_file(bak_path):
        return
    payload = load_data_file(bak_path, None)
    salt = _existing_salt(data_path)
    envelope = encrypt_payload(payload, passphrase, salt=salt)
    temp_path = f"{bak_path}.encrypt-tmp-{os.getpid()}"
    try:
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(envelope, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, bak_path)
    finally:
        if os.path.lexists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def _remove_plaintext_journal_artifacts(data_path: str) -> None:
    for artifact in (save_temp_path(data_path), f"{data_path}.bak.plain"):
        if os.path.lexists(artifact):
            try:
                os.remove(artifact)
            except OSError:
                pass


_MSG_REENABLE_UNCHANGED = (
    "The journal couldn't be encrypted. Nothing was changed. Your journal is still unencrypted."
)
_MSG_REENABLE_POST_WRITE = (
    "Your journal is encrypted, but backup or setup did not finish. "
    "Try Turn encryption back on again or restart the app."
)
_MSG_REENABLE_WRONG_PASSPHRASE = (
    "That passphrase didn't work for your encrypted journal."
)
_MSG_REENABLE_FITNESS_PASSPHRASE = (
    "Your workout database is still encrypted with your previous passphrase. "
    "Enter your previous passphrase so both files stay in sync."
)


def _fitness_passphrase_ok_for_reenable(passphrase: str) -> bool:
    from progression.db import get_fitness_db_path
    from progression.fitness_store_io import (
        active_profile_encrypted_fitness_db_present,
        passphrase_unlocks_encrypted_fitness_db,
    )

    if not active_profile_encrypted_fitness_db_present():
        return True
    fitness_path = get_fitness_db_path()
    return passphrase_unlocks_encrypted_fitness_db(fitness_path, passphrase)


def _finalize_reenable_after_live_encrypted(data_path: str, passphrase: str) -> None:
    """Encrypt plaintext .bak, sweep temps, and set vault marker after live file is encrypted."""
    from progression.fitness_store_io import sync_fitness_store_after_journal_reenable

    _encrypt_plaintext_bak_if_present(data_path, passphrase)
    _remove_plaintext_journal_artifacts(data_path)
    import profiles

    profiles.set_journal_vault_marker(profiles.read_active_profile_id(), on=True)
    sync_fitness_store_after_journal_reenable(passphrase)


def reenable_journal_encryption(data_path: str, passphrase: str) -> tuple[bool, str]:
    """Encrypt plaintext live journal (+ plaintext .bak). Returns ``(ok, user_message)``."""
    if not CRYPTO_AVAILABLE:
        return False, "Install cryptography first."
    if is_encrypted_file(data_path):
        try:
            load_data_file(data_path, passphrase)
        except WrongPassphraseError:
            return False, _MSG_REENABLE_WRONG_PASSPHRASE
        except (PassphraseRequiredError, ValueError, OSError):
            return False, _MSG_REENABLE_WRONG_PASSPHRASE
        if not _fitness_passphrase_ok_for_reenable(passphrase):
            return False, _MSG_REENABLE_FITNESS_PASSPHRASE
        try:
            _finalize_reenable_after_live_encrypted(data_path, passphrase)
            return True, ""
        except Exception:
            _logger().warning("journal_reenable_finalize_failed")
            return False, _MSG_REENABLE_POST_WRITE
    if not _is_readable_plaintext_journal(data_path):
        return False, _MSG_REENABLE_UNCHANGED
    if not _fitness_passphrase_ok_for_reenable(passphrase):
        return False, _MSG_REENABLE_FITNESS_PASSPHRASE
    aside_path: str | None = None
    live_encrypted = False
    try:
        payload = load_data_file(data_path, None)
        if not isinstance(payload, dict):
            raise ValueError("invalid journal")
        payload.setdefault("settings", {})
        if not isinstance(payload["settings"], dict):
            payload["settings"] = {}
        payload["settings"]["encryption_enabled"] = True
        aside_path = move_encrypted_journal_backup_aside(data_path)
        save_data_file(data_path, payload, encrypted=True, passphrase=passphrase)
        if not is_encrypted_file(data_path):
            raise OSError("verify_failed")
        live_encrypted = True
        _finalize_reenable_after_live_encrypted(data_path, passphrase)
        return True, ""
    except Exception:
        if live_encrypted:
            _logger().warning("journal_reenable_post_write_failed")
            return False, _MSG_REENABLE_POST_WRITE
        if aside_path and not os.path.exists(f"{data_path}.bak"):
            try:
                os.replace(aside_path, f"{data_path}.bak")
            except OSError:
                _logger().warning("journal_bak_aside_rollback_failed")
        _logger().warning("journal_reenable_failed")
        return False, _MSG_REENABLE_UNCHANGED


def record_keep_encryption_off_choice(data_path: str) -> None:
    """Persist user acknowledgment to keep encryption off; preserve encrypted .bak aside."""
    import profiles
    from progression.db import get_fitness_db_path
    from progression.fitness_store_io import (
        clear_all_memory_connections,
        configure_fitness_vault,
        move_encrypted_fitness_db_aside,
    )

    profile_id = profiles.get_active_profile_id()
    if not _is_readable_plaintext_journal(data_path):
        raise ValueError("journal_not_plaintext")
    fitness_aside = move_encrypted_fitness_db_aside(get_fitness_db_path())
    aside_path = move_encrypted_journal_backup_aside(data_path)
    payload = load_data_file(data_path, None)
    if not isinstance(payload, dict):
        payload = {}
    payload.setdefault("settings", {})
    if not isinstance(payload["settings"], dict):
        payload["settings"] = {}
    payload["settings"]["encryption_enabled"] = False
    try:
        with allow_plaintext_journal_downgrade():
            save_data_file(data_path, payload, encrypted=False, passphrase=None)
    except Exception:
        if aside_path and not os.path.exists(f"{data_path}.bak"):
            try:
                os.replace(aside_path, f"{data_path}.bak")
            except OSError:
                _logger().warning("journal_bak_aside_rollback_failed")
        if fitness_aside and not os.path.isfile(get_fitness_db_path()):
            try:
                os.replace(fitness_aside, get_fitness_db_path())
            except OSError:
                _logger().warning("fitness_db_aside_rollback_failed")
        raise
    profiles.set_journal_vault_marker(profile_id, on=False)
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    clear_all_memory_connections()
