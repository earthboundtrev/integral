"""Profile and full-app backup export/import (zip archives).

Includes profile artifacts (data.json, fitness.db) plus app-level creative/
document sidecars so Writing Projects manuscripts round-trip with the archive.

Optional passphrase encryption writes a non-zip container (magic header + Fernet
ciphertext). Plain zip backups are unchanged for backward compatibility.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import struct
import tempfile
import unicodedata
import zipfile
from contextlib import contextmanager
from datetime import datetime
from dataclasses import dataclass, field
from typing import Iterator

import paths
import profiles
import storage
import zip_import_safety

from vault import CRYPTO_AVAILABLE, PassphraseRequiredError, WrongPassphraseError

if CRYPTO_AVAILABLE:
    import base64

    from cryptography.fernet import Fernet, InvalidToken
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
else:
    InvalidToken = None  # type: ignore[misc, assignment]
    Fernet = None  # type: ignore[misc, assignment]

BACKUP_VERSION = 1
MANIFEST_NAME = "manifest.json"
PROFILE_ARTIFACTS = ("data.json", "fitness.db", paths.ASSISTANT_CHATS_FILE_NAME)
CREATIVE_PREFIX = "creative/"


def _read_backup_config(*, app_data_dir: str | None) -> dict:
    if app_data_dir is None:
        return profiles.read_config()
    config_path = os.path.join(app_data_dir, profiles.CONFIG_FILE_NAME)
    if not os.path.isfile(config_path):
        return profiles.default_config()
    with open(config_path, encoding="utf-8") as handle:
        config = json.load(handle)
    config.setdefault("active_profile_id", profiles.DEFAULT_PROFILE_ID)
    config.setdefault("profiles", profiles.default_config()["profiles"])
    return config


def _backup_active_profile_id(*, app_data_dir: str | None = None) -> str:
    return _read_backup_config(app_data_dir=app_data_dir)["active_profile_id"]


def _is_active_profile_id(profile_id: str, *, app_data_dir: str | None = None) -> bool:
    safe_id = profiles.require_safe_profile_id(profile_id)
    return safe_id == _backup_active_profile_id(app_data_dir=app_data_dir)


def _require_backup_active_profile_id(
    *,
    manifest: dict | None = None,
    imported_config: dict | None = None,
) -> str:
    """Resolve journal owner from backup metadata; refuse silent fallback."""
    for source in (manifest, imported_config):
        if not source:
            continue
        raw = source.get("active_profile_id")
        if raw is not None and str(raw).strip():
            return profiles.require_safe_profile_id(str(raw).strip())
    raise ValueError("Backup is missing active_profile_id in manifest or config.")


def _journal_owner_profile_id(
    *,
    manifest: dict | None = None,
    imported_config: dict | None = None,
) -> str:
    """Profile whose data.json targets the live journal for this backup operation."""
    return _require_backup_active_profile_id(manifest=manifest, imported_config=imported_config)


def _export_journal_path(profile_id: str, *, app_data_dir: str | None = None) -> str | None:
    """Live journal for backup export (#178); only the active profile has journal data."""
    if not _is_active_profile_id(profile_id, app_data_dir=app_data_dir):
        return None
    if app_data_dir is None:
        return paths.data_file()
    return os.path.join(app_data_dir, storage.DATA_FILE_NAME)


def _import_journal_path(profile_id: str, journal_owner_id: str) -> str | None:
    """Live journal restore target — only the backup's journal owner (#178)."""
    safe_id = profiles.require_safe_profile_id(profile_id)
    if safe_id != journal_owner_id:
        return None
    return paths.data_file()


def _profiles_root_for(*, app_data_dir: str | None) -> str:
    if app_data_dir is None:
        return profiles.get_profiles_root()
    return os.path.join(app_data_dir, profiles.PROFILES_DIR_NAME)


def _live_fitness_db_path(profile_id: str, *, app_data_dir: str | None = None) -> str:
    from progression.db import FITNESS_DB_NAME

    safe_id = profiles.require_safe_profile_id(profile_id)
    return os.path.join(_profiles_root_for(app_data_dir=app_data_dir), safe_id, FITNESS_DB_NAME)


def _import_artifact_path(
    profile_id: str,
    filename: str,
    *,
    journal_owner_id: str,
) -> str | None:
    if filename == storage.DATA_FILE_NAME:
        return _import_journal_path(profile_id, journal_owner_id)
    if filename == paths.ASSISTANT_CHATS_FILE_NAME:
        journal = _import_journal_path(profile_id, journal_owner_id)
        if journal is None:
            return None
        return paths.assistant_chats_path_for_journal(journal)
    if filename == "fitness.db":
        return _live_fitness_db_path(profile_id)
    return None


ENCRYPTED_BACKUP_MAGIC = b"INTGRBAK"
ENCRYPTED_BACKUP_FORMAT_VERSION = 1
ENCRYPTED_BACKUP_KDF_ITERATIONS = 600_000
ENCRYPTED_BACKUP_KDF_ITERATIONS_MIN = 600_000
ENCRYPTED_BACKUP_KDF_ITERATIONS_MAX = 2_000_000
ENCRYPTED_BACKUP_SALT_BYTES = 16
ENCRYPTED_BACKUP_MAX_CONTAINER_BYTES = 512 * 1024 * 1024
ENCRYPTED_BACKUP_DEFAULT_SUFFIX = ".integral-backup.enc"
BACKUP_IMPORT_STAGING_DIRNAME = ".backup-import-staging"
BACKUP_REPLACE_ASIDE_DIRNAME = ".backup-replace-aside"
REPLACE_PENDING_MARKER_BASENAME = ".backup-replace-pending.json"
REPLACE_LEDGER_STATE_FILENAME = "ledger-state.json"
REPLACE_CONFIG_BEFORE_FILENAME = "config-before.json"
REPLACE_LEDGER_MANIFEST_KEY = "_replace_aside_ledger"
REPLACE_LEDGER_STATUS_ACTIVE = "active"
REPLACE_LEDGER_STATUS_ROLLED_BACK = "rolled_back"
REPLACE_LEDGER_STATUS_COMMITTED = "committed"
_REPLACE_MARKER_VERSION = 1
_REPLACE_TEST_HOOK: str | None = None
_REPLACE_TEST_INSTALL_COUNT = 0


def _replace_test_hook(name: str) -> None:
    global _REPLACE_TEST_HOOK
    if _REPLACE_TEST_HOOK == name:
        raise OSError(f"replace-test-hook:{name}")


def normalize_backup_passphrase(passphrase: str) -> str:
    """Normalize passphrase for stable UTF-8 key derivation (NFC)."""
    return unicodedata.normalize("NFC", passphrase)


def is_encrypted_backup_file(path: str) -> bool:
    """True when the file begins with the encrypted backup magic (not a zip)."""
    return is_encrypted_backup_blob(_read_file_prefix(path, len(ENCRYPTED_BACKUP_MAGIC)))


def is_encrypted_backup_blob(prefix: bytes) -> bool:
    return len(prefix) >= len(ENCRYPTED_BACKUP_MAGIC) and prefix[: len(ENCRYPTED_BACKUP_MAGIC)] == ENCRYPTED_BACKUP_MAGIC


def _read_file_prefix(path: str, nbytes: int) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read(nbytes)
    except OSError:
        return b""


def _require_crypto() -> None:
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Install cryptography: pip install cryptography")


def _coerce_kdf_iterations(iterations: int) -> int:
    if iterations < ENCRYPTED_BACKUP_KDF_ITERATIONS_MIN:
        raise ValueError("Encrypted backup uses unsupported KDF parameters.")
    if iterations > ENCRYPTED_BACKUP_KDF_ITERATIONS_MAX:
        raise ValueError("Encrypted backup uses unsupported KDF parameters.")
    return iterations


def _derive_backup_key(passphrase: str, salt: bytes, iterations: int) -> bytes:
    _require_crypto()
    iterations = _coerce_kdf_iterations(iterations)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _pack_encrypted_backup(zip_bytes: bytes, passphrase: str) -> bytes:
    _require_crypto()
    salt = os.urandom(ENCRYPTED_BACKUP_SALT_BYTES)
    iterations = ENCRYPTED_BACKUP_KDF_ITERATIONS
    key = _derive_backup_key(passphrase, salt, iterations)
    token = Fernet(key).encrypt(zip_bytes)
    header = b"".join(
        [
            ENCRYPTED_BACKUP_MAGIC,
            bytes([ENCRYPTED_BACKUP_FORMAT_VERSION]),
            struct.pack(">I", ENCRYPTED_BACKUP_KDF_ITERATIONS),
            bytes([len(salt)]),
            salt,
            struct.pack(">Q", len(token)),
        ]
    )
    return header + token


def _unpack_encrypted_backup(data: bytes, passphrase: str) -> bytes:
    _require_crypto()
    header_floor = len(ENCRYPTED_BACKUP_MAGIC) + 1 + 4 + 1 + 1 + 8
    if len(data) < header_floor:
        raise ValueError("Not a valid Integral backup file.")
    if data[: len(ENCRYPTED_BACKUP_MAGIC)] != ENCRYPTED_BACKUP_MAGIC:
        raise ValueError("Not a valid Integral backup file.")
    pos = len(ENCRYPTED_BACKUP_MAGIC)
    if data[pos] != ENCRYPTED_BACKUP_FORMAT_VERSION:
        raise ValueError(f"Unsupported encrypted backup version: {data[pos]}")
    pos += 1
    (iterations,) = struct.unpack_from(">I", data, pos)
    pos += 4
    salt_len = data[pos]
    pos += 1
    if salt_len <= 0 or salt_len > 64:
        raise ValueError("Encrypted backup header is invalid.")
    if pos + salt_len + 8 > len(data):
        raise ValueError("Encrypted backup header is invalid.")
    salt = data[pos : pos + salt_len]
    pos += salt_len
    (ct_len,) = struct.unpack_from(">Q", data, pos)
    pos += 8
    if ct_len <= 0 or pos + ct_len != len(data):
        raise ValueError("Encrypted backup header is invalid.")
    token = data[pos : pos + ct_len]
    key = _derive_backup_key(passphrase, salt, iterations)
    try:
        return Fernet(key).decrypt(token)
    except InvalidToken:
        raise WrongPassphraseError("That passphrase didn't work for this backup.") from None


def _atomic_write_bytes(dest_path: str, payload: bytes) -> None:
    directory = os.path.dirname(os.path.abspath(dest_path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=directory,
        prefix=".integral-backup-",
        suffix=".partial",
    )
    closed = False
    try:
        with os.fdopen(fd, "wb") as handle:
            closed = True
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, dest_path)
    except Exception:
        if not closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _read_encrypted_backup_file(path: str, passphrase: str) -> bytes:
    size = os.path.getsize(path)
    if size > ENCRYPTED_BACKUP_MAX_CONTAINER_BYTES:
        raise ValueError("Encrypted backup file is too large to import safely.")
    with open(path, "rb") as handle:
        raw = handle.read(size + 1)
    if len(raw) > ENCRYPTED_BACKUP_MAX_CONTAINER_BYTES:
        raise ValueError("Encrypted backup file is too large to import safely.")
    return _unpack_encrypted_backup(raw, passphrase)


@contextmanager
def _backup_zipfile(path: str, passphrase: str | None = None) -> Iterator[zipfile.ZipFile]:
    if is_encrypted_backup_file(path):
        if passphrase is None:
            raise PassphraseRequiredError("Passphrase required for encrypted backup.")
        normalized = normalize_backup_passphrase(passphrase)
        if not normalized.strip():
            raise ValueError("Passphrase required for encrypted backup.")
        zip_bytes = _read_encrypted_backup_file(path, normalized)
        if not zipfile.is_zipfile(io.BytesIO(zip_bytes)):
            raise ValueError("Backup payload is not a valid zip archive.")
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    else:
        if passphrase is not None:
            normalized = normalize_backup_passphrase(passphrase)
            if normalized.strip():
                raise ValueError("Passphrase not accepted for an unencrypted backup.")
        zf = zipfile.ZipFile(path, "r")
    try:
        yield zf
    finally:
        zf.close()


def _validate_backup_zip_member(name: str) -> None:
    """Reject unsafe zip entry names before backup import."""
    normalized = name.replace("\\", "/")
    if ":" in normalized:
        raise ValueError(f"Backup archive contains an unsafe path: {name!r}")
    zip_import_safety.require_safe_zip_member_path(name)


def _staging_path_contained_in_app_dir(path: str) -> bool:
    try:
        app_dir = profiles.get_app_dir()
        path_real = os.path.normcase(os.path.realpath(path))
        app_real = os.path.normcase(os.path.realpath(app_dir))
        sep = os.path.normcase(os.sep)
        return path_real == app_real or path_real.startswith(app_real + sep)
    except OSError:
        return False


def _replace_aside_parent_dir() -> str:
    return os.path.join(profiles.get_app_dir(), BACKUP_REPLACE_ASIDE_DIRNAME)


def _validate_replace_live_path(live_path: str) -> None:
    if not _staging_path_contained_in_app_dir(live_path):
        raise ValueError(f"Replace ledger live path outside app data: {live_path!r}")


def _validate_replace_aside_path(aside_path: str, ledger_root: str) -> None:
    if not _staging_path_contained_in_app_dir(aside_path):
        raise ValueError(f"Replace ledger aside path outside app data: {aside_path!r}")
    _assert_path_within_root(aside_path, ledger_root)


def _clear_ledger_state_file(ledger_root: str) -> None:
    state_path = os.path.join(ledger_root, REPLACE_LEDGER_STATE_FILENAME)
    if os.path.lexists(state_path):
        try:
            os.remove(state_path)
        except OSError:
            pass


def _cleanup_config_import_temp_files() -> None:
    config_path = profiles.get_config_path()
    parent = os.path.dirname(config_path) or profiles.get_app_dir()
    if not os.path.isdir(parent):
        return
    prefix = os.path.basename(config_path) + ".import-"
    for name in os.listdir(parent):
        if not name.startswith(prefix):
            continue
        try:
            os.remove(os.path.join(parent, name))
        except OSError:
            pass


def _remove_replace_aside_run_dir(run_dir: str) -> None:
    if not _staging_path_contained_in_app_dir(run_dir):
        return
    parent = os.path.join(profiles.get_app_dir(), BACKUP_REPLACE_ASIDE_DIRNAME)
    run_real = os.path.normcase(os.path.realpath(run_dir))
    parent_real = os.path.normcase(os.path.realpath(parent))
    sep = os.path.normcase(os.sep)
    if run_real != parent_real and not run_real.startswith(parent_real + sep):
        return
    if os.path.isdir(run_dir):
        try:
            shutil.rmtree(run_dir, ignore_errors=True)
        except OSError:
            pass


def _sweep_stale_replace_aside_runs() -> None:
    parent = os.path.join(profiles.get_app_dir(), BACKUP_REPLACE_ASIDE_DIRNAME)
    if not os.path.isdir(parent):
        return
    for name in os.listdir(parent):
        run_dir = os.path.join(parent, name)
        if not os.path.isdir(run_dir):
            continue
        if not _staging_path_contained_in_app_dir(run_dir):
            continue
        state_path = os.path.join(run_dir, REPLACE_LEDGER_STATE_FILENAME)
        if not os.path.isfile(state_path):
            _remove_replace_aside_run_dir(run_dir)
            continue
        try:
            with open(state_path, encoding="utf-8") as handle:
                payload = json.load(handle)
            raw_status = payload.get("status")
            if raw_status in (
                REPLACE_LEDGER_STATUS_ROLLED_BACK,
                REPLACE_LEDGER_STATUS_COMMITTED,
            ):
                _remove_replace_aside_run_dir(run_dir)
        except (json.JSONDecodeError, OSError, TypeError):
            continue


def _remove_import_staging_dir(staging: str) -> None:
    if not os.path.isdir(staging):
        return
    if not _staging_path_contained_in_app_dir(staging):
        return
    shutil.rmtree(staging, ignore_errors=True)


def _remove_empty_staging_parent(parent: str) -> None:
    if not os.path.isdir(parent) or any(os.scandir(parent)):
        return
    if not _staging_path_contained_in_app_dir(parent):
        return
    try:
        os.rmdir(parent)
    except OSError:
        pass


@contextmanager
def _backup_import_staging() -> Iterator[str]:
    """Stage backup extracts under the app data directory; always removed after use."""
    from profile_journal_sync import _refuse_link

    _refuse_link(profiles.get_app_dir())
    os.makedirs(profiles.get_app_dir(), exist_ok=True)
    parent = os.path.join(profiles.get_app_dir(), BACKUP_IMPORT_STAGING_DIRNAME)
    os.makedirs(parent, exist_ok=True)
    staging = os.path.join(parent, f"run-{os.getpid()}-{os.urandom(4).hex()}")
    os.makedirs(staging, exist_ok=True)
    try:
        yield staging
    finally:
        _remove_import_staging_dir(staging)
        _remove_empty_staging_parent(parent)


def _manifest_profile_ids(manifest: dict) -> list[str]:
    return profiles.validate_manifest_profile_ids(manifest)


def _write_fitness_db_to_zip(
    zf: zipfile.ZipFile,
    fitness_path: str,
    arc_fitness: str,
    *,
    snapshot: bool = False,
) -> None:
    """Write fitness.db into a backup zip (optional SQLite backup snapshot)."""
    from progression.fitness_store_io import is_encrypted_fitness_envelope

    _assert_fitness_db_exportable(fitness_path)
    if is_encrypted_fitness_envelope(fitness_path):
        zf.write(fitness_path, arc_fitness)
        return
    if not snapshot:
        zf.write(fitness_path, arc_fitness)
        return
    import sqlite3

    tmp_path = f"{fitness_path}.export-snap-{os.getpid()}-{os.urandom(4).hex()}"
    source = sqlite3.connect(fitness_path, timeout=10.0)
    try:
        snap = sqlite3.connect(tmp_path)
        try:
            source.backup(snap)
        finally:
            snap.close()
        zf.write(tmp_path, arc_fitness)
    finally:
        source.close()
        try:
            if os.path.isfile(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass


def _write_profile_files(
    zf: zipfile.ZipFile,
    profile_id: str,
    *,
    app_data_dir: str | None = None,
    fitness_snapshot: bool = False,
    include_assistant_chats: bool = True,
) -> list[str]:
    included: list[str] = []
    live_journal = _export_journal_path(profile_id, app_data_dir=app_data_dir)
    if live_journal:
        arc_data = f"profiles/{profile_id}/{storage.DATA_FILE_NAME}"
        if os.path.isfile(live_journal):
            zf.write(live_journal, arc_data)
        else:
            zf.writestr(
                arc_data,
                json.dumps(storage.empty_data(), indent=2, ensure_ascii=False),
            )
        included.append(arc_data)

    fitness_path = _live_fitness_db_path(profile_id, app_data_dir=app_data_dir)
    if os.path.isfile(fitness_path):
        arc_fitness = f"profiles/{profile_id}/fitness.db"
        _write_fitness_db_to_zip(
            zf,
            fitness_path,
            arc_fitness,
            snapshot=fitness_snapshot,
        )
        included.append(arc_fitness)
    if include_assistant_chats and live_journal:
        chats_path = paths.assistant_chats_path_for_journal(live_journal)
        arc_chats = f"profiles/{profile_id}/{paths.ASSISTANT_CHATS_FILE_NAME}"
        if os.path.isfile(chats_path):
            paths.guard_assistant_chats_write_path(chats_path)
            zf.write(chats_path, arc_chats)
            included.append(arc_chats)
    return included


def _write_creative_files(zf: zipfile.ZipFile, creative_root: str | None = None) -> list[str]:
    root = creative_root if creative_root is not None else paths.creative_projects_dir()
    if not root or not os.path.isdir(root):
        return []
    included: list[str] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, root).replace("\\", "/")
            if not rel or ".." in rel.split("/"):
                continue
            arcname = f"{CREATIVE_PREFIX}{rel}"
            zf.write(abs_path, arcname)
            included.append(arcname)
    return included


def _populate_backup_zip(
    zf: zipfile.ZipFile,
    *,
    profile_id: str | None,
    creative_root: str | None,
    app_data_dir: str | None = None,
    fitness_snapshot: bool = False,
    include_assistant_chats: bool = True,
) -> dict:
    config = _read_backup_config(app_data_dir=app_data_dir)
    profile_ids = [profile_id] if profile_id else [p["id"] for p in config["profiles"]]

    manifest = {
        "backup_version": BACKUP_VERSION,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "profiles": profile_ids,
        "active_profile_id": config.get("active_profile_id"),
        "files": [],
        "creative_file_count": 0,
    }

    zf.writestr("config.json", json.dumps(config, indent=2, ensure_ascii=False))
    for pid in profile_ids:
        manifest["files"].extend(
            _write_profile_files(
                zf,
                pid,
                app_data_dir=app_data_dir,
                fitness_snapshot=fitness_snapshot,
                include_assistant_chats=include_assistant_chats,
            )
        )
    creative_files = _write_creative_files(zf, creative_root=creative_root)
    manifest["files"].extend(creative_files)
    manifest["creative_file_count"] = len(creative_files)
    zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, ensure_ascii=False))
    return manifest


def _restore_creative_files(
    zf: zipfile.ZipFile,
    creative_root: str,
    budget: zip_import_safety.ZipImportBudget,
) -> int:
    os.makedirs(creative_root, exist_ok=True)
    restored = 0
    for name in zf.namelist():
        _validate_backup_zip_member(name)
        normalized = name.replace("\\", "/")
        if not normalized.startswith(CREATIVE_PREFIX) or normalized.endswith("/"):
            continue
        rel = normalized[len(CREATIVE_PREFIX) :]
        dest = os.path.join(creative_root, *rel.split("/"))
        _assert_path_within_root(dest, creative_root)
        zip_import_safety.copy_zip_member_to_file(zf, name, dest, budget)
        restored += 1
    return restored


def _assert_path_within_root(dest_path: str, root: str) -> None:
    dest_real = os.path.normcase(os.path.realpath(dest_path))
    root_real = os.path.normcase(os.path.realpath(root))
    sep = os.path.normcase(os.sep)
    if dest_real != root_real and not dest_real.startswith(root_real + sep):
        raise ValueError("Backup archive contains an unsafe path.")


def _assert_fitness_db_exportable(fitness_path: str) -> None:
    from progression.sessions import is_fitness_db_lock_error

    try:
        with open(fitness_path, "rb") as handle:
            handle.read(1)
    except OSError as exc:
        if is_fitness_db_lock_error(exc):
            raise ValueError(
                "Could not read the fitness database for backup. Close other apps using it and try again."
            ) from exc
        raise


def _atomic_merge_install_file(staged_src: str, dest: str) -> None:
    """Merge-mode install: temp file + os.replace; refuse symlinks at destination."""
    from profile_journal_sync import (
        ProfileJournalSyncError,
        _refuse_link,
        _refuse_unsafe_journal_link,
    )

    if not os.path.isfile(staged_src):
        return
    journal_link_path = dest if os.path.basename(dest) == storage.DATA_FILE_NAME else None
    write_dest = dest
    if journal_link_path is not None:
        import paths
        from vault import journal_storage_path

        paths.guard_journal_write_path(journal_link_path)
        resolved = journal_storage_path(journal_link_path)
        if resolved != journal_link_path and os.path.isfile(journal_link_path):
            write_dest = resolved
    else:
        _refuse_link(dest)
    dest = write_dest
    _ensure_parent_dir(dest)
    temp_path = f"{dest}.import-{os.getpid()}-{os.urandom(4).hex()}"

    def _discard_import_temp() -> None:
        if os.path.lexists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

    try:
        shutil.copy2(staged_src, temp_path)
        if journal_link_path is not None:
            from vault import (
                _save_lock,
                assert_journal_link_snapshot_unchanged,
                capture_journal_link_snapshot,
                journal_storage_path,
            )

            resolved = journal_storage_path(journal_link_path)
            if not (resolved != journal_link_path and os.path.isfile(journal_link_path)):
                try:
                    _refuse_unsafe_journal_link(journal_link_path)
                except ProfileJournalSyncError:
                    _discard_import_temp()
                    raise
            link_snapshot = capture_journal_link_snapshot(journal_link_path)
            with _save_lock:
                assert_journal_link_snapshot_unchanged(
                    journal_link_path,
                    link_snapshot,
                    expected_storage_path=dest,
                )
                os.replace(temp_path, dest)
        else:
            os.replace(temp_path, dest)
    except ProfileJournalSyncError:
        _discard_import_temp()
        raise
    except OSError as exc:
        _discard_import_temp()
        from progression.sessions import is_fitness_db_lock_error

        if is_fitness_db_lock_error(exc):
            raise ValueError(
                "Could not replace a profile file during restore. "
                "Close Integral or other apps using your data and try again."
            ) from exc
        raise


def _install_profile_artifacts(
    staging_profiles: str,
    profile_id: str,
    *,
    journal_owner_id: str,
    vault_passphrase: str | None = None,
) -> None:
    safe_id = profiles.require_safe_profile_id(profile_id)
    staged_dir = os.path.join(staging_profiles, safe_id)
    if not os.path.isdir(staged_dir):
        return
    for filename in PROFILE_ARTIFACTS:
        src = os.path.join(staged_dir, filename)
        if not os.path.isfile(src):
            continue
        dest = _import_artifact_path(safe_id, filename, journal_owner_id=journal_owner_id)
        if dest is None:
            continue
        if filename == paths.ASSISTANT_CHATS_FILE_NAME:
            journal_dest = _import_artifact_path(
                safe_id, storage.DATA_FILE_NAME, journal_owner_id=journal_owner_id
            )
            if journal_dest is None:
                continue
            from assistant_chat_store import install_chats_from_backup
            from vault import confirmed_live_journal_encrypted

            journal_encrypted = confirmed_live_journal_encrypted(journal_dest)
            install_chats_from_backup(
                src,
                journal_dest,
                vault_passphrase,
                encrypted=bool(journal_encrypted),
            )
            continue
        if filename == storage.DATA_FILE_NAME:
            paths.guard_journal_write_path(dest)
        _atomic_merge_install_file(src, dest)


@dataclass
class ReplaceAsideLedger:
    root: str
    config_before: dict | None = None
    ops: list[tuple[str, ...]] = field(default_factory=list)
    status: str = REPLACE_LEDGER_STATUS_ACTIVE

    def _validate_op_paths(self, op: tuple[str, ...]) -> None:
        kind = op[0]
        if kind in ("aside", "aside_intent"):
            _validate_replace_aside_path(op[1], self.root)
            _validate_replace_live_path(op[2])
        elif kind == "install":
            _validate_replace_live_path(op[1])

    def _aside_live_map(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for op in self.ops:
            if op[0] in ("aside", "aside_intent"):
                mapping[op[2]] = op[1]
        return mapping

    def record_aside_intent(self, aside_path: str, live_path: str, *, is_dir: bool = False) -> None:
        _validate_replace_aside_path(aside_path, self.root)
        _validate_replace_live_path(live_path)
        self.ops.append(("aside_intent", aside_path, live_path, "1" if is_dir else "0"))
        self._persist_state()

    def record_aside(self, aside_path: str, live_path: str, *, is_dir: bool = False) -> None:
        _validate_replace_aside_path(aside_path, self.root)
        _validate_replace_live_path(live_path)
        for index in range(len(self.ops) - 1, -1, -1):
            op = self.ops[index]
            if (
                op[0] == "aside_intent"
                and op[1] == aside_path
                and op[2] == live_path
            ):
                self.ops[index] = ("aside", aside_path, live_path, op[3])
                self._persist_state()
                return
        self.ops.append(("aside", aside_path, live_path, "1" if is_dir else "0"))
        self._persist_state()

    def record_install(self, live_path: str) -> None:
        _validate_replace_live_path(live_path)
        self.ops.append(("install", live_path))
        self._persist_state()

    def is_finished(self) -> bool:
        return self.status in (REPLACE_LEDGER_STATUS_ROLLED_BACK, REPLACE_LEDGER_STATUS_COMMITTED)

    def _persist_state(self) -> None:
        if self.status != REPLACE_LEDGER_STATUS_ACTIVE:
            return
        state_path = os.path.join(self.root, REPLACE_LEDGER_STATE_FILENAME)
        payload = {
            "version": _REPLACE_MARKER_VERSION,
            "status": self.status,
            "ops": [list(op) for op in self.ops],
        }
        _ensure_parent_dir(state_path)
        temp = f"{state_path}.tmp-{os.getpid()}"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, state_path)
        if self.config_before is not None:
            snap = os.path.join(self.root, REPLACE_CONFIG_BEFORE_FILENAME)
            temp_cfg = f"{snap}.tmp-{os.getpid()}"
            with open(temp_cfg, "w", encoding="utf-8") as handle:
                json.dump(self.config_before, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_cfg, snap)

    def _mark_finished(self, status: str) -> None:
        self.status = status
        _clear_ledger_state_file(self.root)

    def rollback(self) -> bool:
        """Best-effort rollback; returns True when fully restored, False if leftovers remain."""
        if self.is_finished():
            return True
        aside_for_live = self._aside_live_map()
        incomplete = False
        for op in reversed(self.ops):
            try:
                self._validate_op_paths(op)
                kind = op[0]
                if kind == "install":
                    live_path = op[1]
                    paired_aside = aside_for_live.get(live_path)
                    if paired_aside is not None:
                        if not os.path.lexists(paired_aside):
                            incomplete = True
                            continue
                    if os.path.isfile(live_path):
                        os.remove(live_path)
                    elif os.path.isdir(live_path) and not os.path.islink(live_path):
                        try:
                            os.rmdir(live_path)
                        except OSError:
                            incomplete = True
                elif kind == "aside_intent":
                    aside_path, live_path = op[1], op[2]
                    if not os.path.lexists(aside_path):
                        continue
                    if os.path.lexists(live_path):
                        incomplete = True
                        continue
                    is_dir = op[3] == "1"
                    parent = os.path.dirname(live_path)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    os.replace(aside_path, live_path)
                elif kind == "aside":
                    aside_path = op[1]
                    live_path = op[2]
                    is_dir = op[3] == "1"
                    if not os.path.lexists(aside_path):
                        continue
                    parent = os.path.dirname(live_path)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    if os.path.lexists(live_path):
                        if os.path.isfile(live_path):
                            os.remove(live_path)
                        elif os.path.isdir(live_path):
                            incomplete = True
                            continue
                    os.replace(aside_path, live_path)
            except (OSError, ValueError):
                incomplete = True
        if self.config_before is not None:
            try:
                profiles.save_config(self.config_before)
            except OSError:
                incomplete = True
        if incomplete:
            _write_replace_pending_marker(self.root)
            return False
        _cleanup_config_import_temp_files()
        self._mark_finished(REPLACE_LEDGER_STATUS_ROLLED_BACK)
        try:
            _clear_replace_pending_marker()
        except OSError:
            pass
        return True

    def commit(self) -> None:
        if not _staging_path_contained_in_app_dir(self.root):
            raise OSError("Refusing to remove aside ledger outside app data directory.")
        self._mark_finished(REPLACE_LEDGER_STATUS_COMMITTED)
        _clear_replace_pending_marker()
        shutil.rmtree(self.root)


def _replace_pending_marker_path() -> str:
    return os.path.join(profiles.get_app_dir(), REPLACE_PENDING_MARKER_BASENAME)


def _write_replace_pending_marker(aside_root: str) -> None:
    marker_path = _replace_pending_marker_path()
    payload = {
        "version": _REPLACE_MARKER_VERSION,
        "aside_root": os.path.abspath(aside_root),
    }
    _ensure_parent_dir(marker_path)
    temp = f"{marker_path}.tmp-{os.getpid()}"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, marker_path)


def _clear_replace_pending_marker() -> None:
    marker_path = _replace_pending_marker_path()
    if os.path.lexists(marker_path):
        try:
            os.remove(marker_path)
        except OSError as exc:
            raise OSError(f"Could not clear replace pending marker: {marker_path!r}") from exc


def _load_ledger_from_aside_root(aside_root: str) -> ReplaceAsideLedger | None:
    state_path = os.path.join(aside_root, REPLACE_LEDGER_STATE_FILENAME)
    if not os.path.isfile(state_path):
        return None
    try:
        with open(state_path, encoding="utf-8") as handle:
            payload = json.load(handle)
        raw_status = payload.get("status")
        if raw_status in (REPLACE_LEDGER_STATUS_ROLLED_BACK, REPLACE_LEDGER_STATUS_COMMITTED):
            return None
        raw_ops = payload.get("ops")
        if not isinstance(raw_ops, list):
            return None
        ops = [tuple(str(item) for item in entry) for entry in raw_ops if isinstance(entry, list)]
        status = (
            raw_status
            if isinstance(raw_status, str) and raw_status
            else REPLACE_LEDGER_STATUS_ACTIVE
        )
        if status != REPLACE_LEDGER_STATUS_ACTIVE:
            return None
        ledger = ReplaceAsideLedger(root=aside_root, ops=ops, status=status)
        cfg_path = os.path.join(aside_root, REPLACE_CONFIG_BEFORE_FILENAME)
        if os.path.isfile(cfg_path):
            with open(cfg_path, encoding="utf-8") as handle:
                ledger.config_before = json.load(handle)
        return ledger
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        return None


def sweep_replace_aside_pending_at_startup() -> None:
    """Finish interrupted exact-replace imports using aside ledger state."""
    profiles.ensure_app_structure()
    app_dir = profiles.get_app_dir()
    marker_path = _replace_pending_marker_path()
    aside_roots: list[str] = []
    if os.path.isfile(marker_path):
        try:
            with open(marker_path, encoding="utf-8") as handle:
                payload = json.load(handle)
            raw_root = payload.get("aside_root")
            if isinstance(raw_root, str) and raw_root.strip():
                aside_roots.append(os.path.abspath(raw_root.strip()))
        except (json.JSONDecodeError, OSError, TypeError):
            pass
    parent = os.path.join(app_dir, BACKUP_REPLACE_ASIDE_DIRNAME)
    if os.path.isdir(parent):
        for name in os.listdir(parent):
            run_dir = os.path.join(parent, name)
            if os.path.isdir(run_dir) and run_dir not in aside_roots:
                state = os.path.join(run_dir, REPLACE_LEDGER_STATE_FILENAME)
                if os.path.isfile(state):
                    aside_roots.append(run_dir)
    seen: set[str] = set()
    for aside_root in aside_roots:
        norm = os.path.normcase(os.path.abspath(aside_root))
        if norm in seen or not _staging_path_contained_in_app_dir(aside_root):
            continue
        seen.add(norm)
        ledger = _load_ledger_from_aside_root(aside_root)
        if ledger is None or ledger.is_finished():
            continue
        if ledger.rollback():
            _remove_replace_aside_run_dir(aside_root)
            try:
                _clear_replace_pending_marker()
            except OSError:
                pass
    _cleanup_config_import_temp_files()
    _sweep_stale_replace_aside_runs()


def commit_replace_aside_ledger(ledger: ReplaceAsideLedger) -> None:
    ledger.commit()


def rollback_replace_aside_ledger(ledger: ReplaceAsideLedger | None) -> None:
    if ledger is None:
        return
    ledger.rollback()


def replace_import_recovery_pending() -> bool:
    return os.path.isfile(_replace_pending_marker_path())


def _create_replace_aside_ledger() -> ReplaceAsideLedger:
    profiles.ensure_app_structure()
    parent = os.path.join(profiles.get_app_dir(), BACKUP_REPLACE_ASIDE_DIRNAME)
    os.makedirs(parent, exist_ok=True)
    root = os.path.join(parent, f"run-{os.getpid()}-{os.urandom(4).hex()}")
    os.makedirs(root, exist_ok=True)
    if not _staging_path_contained_in_app_dir(root):
        raise OSError("Aside ledger path is outside the app data directory.")
    return ReplaceAsideLedger(root=root)


def _aside_path_for_key(ledger: ReplaceAsideLedger, key: str) -> str:
    normalized = key.replace("\\", "/").lstrip("/")
    if ".." in normalized.split("/"):
        raise ValueError(f"Unsafe aside key: {key!r}")
    dest = os.path.join(ledger.root, *normalized.split("/"))
    _assert_path_within_root(dest, ledger.root)
    return dest


def _ensure_parent_dir(path: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def _move_live_path_to_aside(
    live_path: str, aside_path: str, ledger: ReplaceAsideLedger, *, is_dir: bool = False
) -> None:
    _ensure_parent_dir(aside_path)
    if os.path.lexists(aside_path):
        raise OSError(f"Aside path already exists: {aside_path!r}")
    ledger.record_aside_intent(aside_path, live_path, is_dir=is_dir)
    os.replace(live_path, aside_path)
    ledger.record_aside(aside_path, live_path, is_dir=is_dir)


def _atomic_install_staged_file(
    staged_src: str,
    dest: str,
    ledger: ReplaceAsideLedger,
    aside_key: str,
) -> None:
    if not os.path.isfile(staged_src):
        raise OSError(f"Staged file missing: {staged_src!r}")
    if os.path.lexists(dest):
        aside_path = _aside_path_for_key(ledger, aside_key)
        _move_live_path_to_aside(dest, aside_path, ledger)
    _ensure_parent_dir(dest)
    temp_path = f"{dest}.import-{os.getpid()}-{os.urandom(4).hex()}"
    shutil.copy2(staged_src, temp_path)
    try:
        os.replace(temp_path, dest)
    except OSError:
        if os.path.isfile(temp_path):
            os.remove(temp_path)
        raise
    ledger.record_install(dest)
    global _REPLACE_TEST_INSTALL_COUNT
    _REPLACE_TEST_INSTALL_COUNT += 1
    _replace_test_hook(f"install-{_REPLACE_TEST_INSTALL_COUNT}")


def _aside_config_profile_dirs(
    config_profile_ids: set[str],
    backup_profile_ids: set[str],
    ledger: ReplaceAsideLedger,
) -> None:
    removed_parent = os.path.join(ledger.root, "profiles-removed")
    os.makedirs(removed_parent, exist_ok=True)
    for pid in config_profile_ids - backup_profile_ids:
        safe_id = profiles.require_safe_profile_id(pid)
        profile_dir = profiles.get_profile_dir(safe_id)
        if not os.path.isdir(profile_dir):
            continue
        aside_path = os.path.join(removed_parent, safe_id)
        if os.path.lexists(aside_path):
            raise OSError(f"Aside profile path already exists: {aside_path!r}")
        ledger.record_aside_intent(aside_path, profile_dir, is_dir=True)
        os.replace(profile_dir, aside_path)
        ledger.record_aside(aside_path, profile_dir, is_dir=True)


def _staging_creative_relative_paths(staging_creative: str) -> set[str]:
    if not os.path.isdir(staging_creative):
        return set()
    rels: set[str] = set()
    for dirpath, _dirnames, filenames in os.walk(staging_creative):
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, staging_creative).replace("\\", "/")
            if rel and ".." not in rel.split("/"):
                rels.add(rel)
    return rels


def _aside_creative_orphans(
    creative_root: str,
    backup_rels: set[str],
    ledger: ReplaceAsideLedger,
) -> None:
    if not os.path.isdir(creative_root):
        return
    for dirpath, _dirnames, filenames in os.walk(creative_root):
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, creative_root).replace("\\", "/")
            if not rel or ".." in rel.split("/"):
                continue
            if rel in backup_rels:
                continue
            aside_path = _aside_path_for_key(ledger, f"creative-removed/{rel}")
            _move_live_path_to_aside(abs_path, aside_path, ledger)


def _replace_profile_artifacts_from_staging(
    staging_profiles: str,
    profile_id: str,
    ledger: ReplaceAsideLedger,
    *,
    journal_owner_id: str,
    vault_passphrase: str | None = None,
) -> None:
    safe_id = profiles.require_safe_profile_id(profile_id)
    staged_dir = os.path.join(staging_profiles, safe_id)
    if not os.path.isdir(staged_dir):
        return
    for filename in PROFILE_ARTIFACTS:
        staged_src = os.path.join(staged_dir, filename)
        if not os.path.isfile(staged_src):
            continue
        dest = _import_artifact_path(safe_id, filename, journal_owner_id=journal_owner_id)
        if dest is None:
            continue
        if filename == paths.ASSISTANT_CHATS_FILE_NAME:
            journal_dest = _import_artifact_path(
                safe_id, storage.DATA_FILE_NAME, journal_owner_id=journal_owner_id
            )
            if journal_dest is None:
                continue
            from assistant_chat_store import empty_store, install_chats_from_backup, load_store
            from vault import confirmed_live_journal_encrypted

            current = empty_store()
            if os.path.isfile(dest):
                try:
                    current = load_store(journal_dest, vault_passphrase)
                except Exception:  # noqa: BLE001
                    current = empty_store()
            aside_key = f"live-replaced/{safe_id}/{filename}"
            if os.path.isfile(dest):
                aside_path = _aside_path_for_key(ledger, aside_key)
                _move_live_path_to_aside(dest, aside_path, ledger)
            journal_encrypted = confirmed_live_journal_encrypted(journal_dest)
            install_chats_from_backup(
                staged_src,
                journal_dest,
                vault_passphrase,
                encrypted=bool(journal_encrypted),
                current_store=current,
            )
            continue
        if filename == storage.DATA_FILE_NAME:
            paths.guard_journal_write_path(dest)
        aside_key = f"live-replaced/{safe_id}/{filename}"
        _atomic_install_staged_file(staged_src, dest, ledger, aside_key)


def _install_creative_tree_replace(
    staging_creative: str,
    creative_root: str,
    ledger: ReplaceAsideLedger,
) -> int:
    if not os.path.isdir(staging_creative):
        return 0
    installed = 0
    for dirpath, _dirnames, filenames in os.walk(staging_creative):
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, staging_creative).replace("\\", "/")
            if not rel or ".." in rel.split("/"):
                continue
            dest = os.path.join(creative_root, *rel.split("/"))
            aside_key = f"creative-replaced/{rel}"
            _atomic_install_staged_file(abs_path, dest, ledger, aside_key)
            installed += 1
    return installed


def _atomic_replace_config(imported_config: dict, ledger: ReplaceAsideLedger) -> None:
    config_path = profiles.get_config_path()
    temp_path = f"{config_path}.import-{os.getpid()}-{os.urandom(4).hex()}"
    _ensure_parent_dir(config_path)
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(imported_config, handle, indent=2, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    if os.path.lexists(config_path):
        aside_path = _aside_path_for_key(ledger, "config-replaced/config.json")
        _move_live_path_to_aside(config_path, aside_path, ledger)
    _replace_test_hook("after-config-aside")
    ledger.record_install(config_path)
    os.replace(temp_path, config_path)


def _apply_replace_app_state(
    *,
    staging_profiles: str,
    staging_creative: str,
    creative_dest: str,
    backup_profile_ids: list[str],
    imported_config: dict,
    journal_owner_id: str,
    vault_passphrase: str | None = None,
) -> tuple[int, ReplaceAsideLedger]:
    config_before = profiles.load_config()
    ledger = _create_replace_aside_ledger()
    ledger.config_before = config_before
    ledger._persist_state()
    config_profile_ids = {
        profiles.require_safe_profile_id(p["id"])
        for p in config_before.get("profiles", [])
        if isinstance(p, dict)
    }
    backup_ids = {profiles.require_safe_profile_id(pid) for pid in backup_profile_ids}
    backup_creative_rels = _staging_creative_relative_paths(staging_creative)
    try:
        _aside_config_profile_dirs(config_profile_ids, backup_ids, ledger)
        _replace_test_hook("after-aside-profiles")
        _aside_creative_orphans(creative_dest, backup_creative_rels, ledger)
        _replace_test_hook("after-aside-creative")
        for pid in backup_profile_ids:
            _replace_profile_artifacts_from_staging(
                staging_profiles,
                pid,
                ledger,
                journal_owner_id=journal_owner_id,
                vault_passphrase=vault_passphrase,
            )
        _replace_test_hook("after-profile-artifacts")
        restored_docs = _install_creative_tree_replace(staging_creative, creative_dest, ledger)
        _replace_test_hook("after-creative-install")
        _atomic_replace_config(imported_config, ledger)
        _replace_test_hook("after-config-replace")
    except Exception:
        ledger.rollback()
        raise
    return restored_docs, ledger


def _install_creative_tree(staging_creative: str, creative_root: str) -> int:
    if not os.path.isdir(staging_creative):
        return 0
    installed = 0
    for dirpath, _dirnames, filenames in os.walk(staging_creative):
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, staging_creative).replace("\\", "/")
            dest = os.path.join(creative_root, *rel.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(abs_path, dest)
            installed += 1
    return installed


def export_backup(
    dest_path: str,
    profile_id: str | None = None,
    *,
    creative_root: str | None = None,
    passphrase: str | None = None,
    app_data_dir: str | None = None,
    fitness_snapshot: bool | None = None,
    include_assistant_chats: bool = True,
) -> dict:
    """Write a zip backup. One profile if profile_id set, else all profiles.

    When ``passphrase`` is set, the zip is built in memory and written as an
    encrypted container (not readable as a zip file). No plaintext zip is left on disk.

    ``fitness_snapshot`` defaults to true when ``app_data_dir`` is set (async intro
  safety copies pin the data root and may run beside live SQLite writers).
    """
    use_fitness_snapshot = (
        fitness_snapshot if fitness_snapshot is not None else app_data_dir is not None
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest = _populate_backup_zip(
            zf,
            profile_id=profile_id,
            creative_root=creative_root,
            app_data_dir=app_data_dir,
            fitness_snapshot=use_fitness_snapshot,
            include_assistant_chats=include_assistant_chats,
        )
    zip_bytes = buffer.getvalue()

    if passphrase is not None:
        normalized = normalize_backup_passphrase(passphrase)
        if not normalized.strip():
            raise ValueError("Passphrase required for encrypted backup.")
        payload = _pack_encrypted_backup(zip_bytes, normalized)
        _atomic_write_bytes(dest_path, payload)
        manifest = {**manifest, "encrypted": True}
    else:
        _atomic_write_bytes(dest_path, zip_bytes)
        manifest = {**manifest, "encrypted": False}

    return manifest


def validate_backup(zip_path: str, *, passphrase: str | None = None) -> dict:
    """Verify backup structure. Raises ValueError if invalid."""
    with _backup_zipfile(zip_path, passphrase) as zf:
        budget = zip_import_safety.prepare_zip_import(zf)
        names = set(zf.namelist())
        for member in names:
            _validate_backup_zip_member(member)
        if MANIFEST_NAME not in names:
            raise ValueError("Backup missing manifest.json")
        if "config.json" not in names:
            raise ValueError("Backup missing config.json")

        manifest = json.loads(
            zip_import_safety.read_zip_member_bytes(zf, MANIFEST_NAME, budget).decode("utf-8")
        )
        if manifest.get("backup_version") != BACKUP_VERSION:
            raise ValueError(f"Unsupported backup version: {manifest.get('backup_version')}")

        profile_ids = _manifest_profile_ids(manifest)
        zip_import_safety.validate_profile_backup_namelist(
            list(names),
            profile_ids=profile_ids,
            profile_filenames=PROFILE_ARTIFACTS,
        )

        imported_config = json.loads(
            zip_import_safety.read_zip_member_bytes(zf, "config.json", budget).decode("utf-8")
        )
        journal_pid = _require_backup_active_profile_id(
            manifest=manifest,
            imported_config=imported_config,
        )
        if journal_pid in profile_ids:
            data_arc = f"profiles/{journal_pid}/{storage.DATA_FILE_NAME}"
            if data_arc not in names:
                raise ValueError(f"Backup missing required file: {data_arc}")

        return manifest


def import_backup(
    zip_path: str,
    merge_profiles: bool = True,
    *,
    creative_root: str | None = None,
    passphrase: str | None = None,
    replace_app_state: bool = False,
    vault_passphrase: str | None = None,
) -> dict:
    """Restore profiles and creative documents from a validated backup zip."""
    if replace_app_state and merge_profiles:
        raise ValueError("replace_app_state requires merge_profiles=False")
    manifest = validate_backup(zip_path, passphrase=passphrase)
    config_path = profiles.get_config_path()
    had_on_disk_config = os.path.isfile(config_path)
    creative_dest = creative_root if creative_root is not None else paths.creative_projects_dir()
    backup_profile_ids = _manifest_profile_ids(manifest)

    with _backup_zipfile(zip_path, passphrase) as zf:
        budget = zip_import_safety.prepare_zip_import(zf)
        imported_config = json.loads(
            zip_import_safety.read_zip_member_bytes(zf, "config.json", budget).decode("utf-8")
        )
        journal_owner_id = _journal_owner_profile_id(
            manifest=manifest,
            imported_config=imported_config,
        )

        with _backup_import_staging() as staging:
            staging_profiles = os.path.join(staging, "profiles")
            staging_creative = os.path.join(staging, CREATIVE_PREFIX.rstrip("/"))
            os.makedirs(staging_profiles, exist_ok=True)

            for pid in backup_profile_ids:
                prefix = f"profiles/{pid}/"
                staged_profile = os.path.join(staging_profiles, pid)
                os.makedirs(staged_profile, exist_ok=True)
                for name in zf.namelist():
                    _validate_backup_zip_member(name)
                    if not name.startswith(prefix) or name.endswith("/"):
                        continue
                    filename = name[len(prefix) :]
                    if filename not in PROFILE_ARTIFACTS:
                        continue
                    target = os.path.join(staged_profile, filename)
                    _assert_path_within_root(target, staged_profile)
                    zip_import_safety.copy_zip_member_to_file(zf, name, target, budget)

            _restore_creative_files(zf, staging_creative, budget)

            replace_ledger: ReplaceAsideLedger | None = None
            if replace_app_state:
                restored_docs, replace_ledger = _apply_replace_app_state(
                    staging_profiles=staging_profiles,
                    staging_creative=staging_creative,
                    creative_dest=creative_dest,
                    backup_profile_ids=backup_profile_ids,
                    imported_config=imported_config,
                    journal_owner_id=journal_owner_id,
                    vault_passphrase=vault_passphrase,
                )
            else:
                for pid in backup_profile_ids:
                    _install_profile_artifacts(
                        staging_profiles,
                        pid,
                        journal_owner_id=journal_owner_id,
                        vault_passphrase=vault_passphrase,
                    )
                restored_docs = _install_creative_tree(staging_creative, creative_dest)

        manifest = {**manifest, "restored_creative_files": restored_docs}
        if replace_ledger is not None:
            manifest[REPLACE_LEDGER_MANIFEST_KEY] = replace_ledger

        if not replace_app_state:
            if merge_profiles:
                if had_on_disk_config:
                    current = profiles.read_config()
                    existing_ids = {p["id"] for p in current["profiles"]}
                    for profile in imported_config.get("profiles", []):
                        if not isinstance(profile, dict):
                            continue
                        pid = profiles.require_safe_profile_id(profile.get("id"))
                        profile = {**profile, "id": pid}
                        if pid not in existing_ids:
                            current["profiles"].append(profile)
                    profiles.save_config(current)
            else:
                profiles.save_config(imported_config)

    return manifest


def list_backup_contents(zip_path: str, *, passphrase: str | None = None) -> dict:
    """Human-readable summary of a backup file."""
    manifest = validate_backup(zip_path, passphrase=passphrase)
    with _backup_zipfile(zip_path, passphrase) as zf:
        return {
            "manifest": manifest,
            "files": sorted(zf.namelist()),
            "encrypted": is_encrypted_backup_file(zip_path),
        }
