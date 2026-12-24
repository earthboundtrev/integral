"""Encrypted sync file export/import (INTGRBAK container, SPEC-SYNC-002 / #386). No Tk imports."""

from __future__ import annotations

import io
import json
import os
import zipfile
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import backup
import profiles
import sync_merge
import sync_state as sync_state_mod
import todos as todos_mod
import zip_import_safety
from backup import WrongPassphraseError
from sync_merge import MergeResult, SyncMergeRefused
from sync_workout_store import read_workout_sync_view, sync_view_session_maps

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

SYNC_BUNDLE_ZIP_MEMBER = "sync_bundle.json"
SYNC_FILE_DEFAULT_SUFFIX = ".integral-sync.enc"

SYNC_VAULT_OFF_MSG = (
    "Turn on journal encryption in Data & Security before exporting or importing a sync file."
)
SYNC_VAULT_LOCKED_MSG = "Unlock the vault before exporting or importing a sync file."
SYNC_STRENGTH_NOTE = (
    "Anyone who gets this file can try to open it. Its strength depends on your passphrase, "
    "especially on a USB stick or shared folder."
)
SYNC_WRONG_FILE_MSG = (
    "This file isn't a valid Integral sync file. "
    "Export a new sync file on your other device, then try again."
)
SYNC_WRONG_PASSPHRASE_MSG = (
    "That passphrase didn't open this sync file. "
    "Type the passphrase from the device that made the file, then try again."
)

SYNC_LOCAL_DEVICE_ID_KEY = "sync_local_device_id"
SYNC_EXPORT_SEQ_KEY = "sync_export_seq"

_SYNC_EXPORT_HOOK: str | None = None


class SyncFileRefused(Exception):
    """Sync file export/import refused before writing live data."""

    def __init__(self, reason: str, user_message: str) -> None:
        self.reason = reason
        self.user_message = user_message
        super().__init__(user_message)


def next_sync_export_seq() -> int:
    """Monotonic export counter for this install (config.json)."""
    config = profiles.load_config()
    current = int(config.get(SYNC_EXPORT_SEQ_KEY) or 0)
    nxt = current + 1
    config[SYNC_EXPORT_SEQ_KEY] = nxt
    profiles.save_config(config)
    return nxt


def ensure_sync_local_device_id() -> str:
    """Stable random UUID per app install (config.json)."""
    import uuid

    config = profiles.load_config()
    existing = str(config.get(SYNC_LOCAL_DEVICE_ID_KEY) or "").strip()
    if existing:
        return existing
    device_id = str(uuid.uuid4())
    config[SYNC_LOCAL_DEVICE_ID_KEY] = device_id
    profiles.save_config(config)
    return device_id


def assert_sync_vault_ready(tracker: PersonalDevelopmentTracker) -> None:
    """Refuse when journal loading, vault off (#394), or vault locked."""
    if not getattr(tracker, "_journal_load_complete", False):
        raise SyncFileRefused(
            "journal_loading",
            "Your journal is still loading. Try again in a moment.",
        )
    if not bool(getattr(tracker, "settings", {}).get("encryption_enabled")):
        raise SyncFileRefused("vault_off", SYNC_VAULT_OFF_MSG)
    if not (getattr(tracker, "vault_passphrase", None) or "").strip():
        raise SyncFileRefused("vault_locked", SYNC_VAULT_LOCKED_MSG)


def _exporter_display_name_for_this_computer() -> str:
    import platform

    name = (platform.node() or "").strip()
    return name[:120] if name else ""


def build_sync_bundle_from_tracker(
    tracker: PersonalDevelopmentTracker,
    workout_view: dict[str, Any],
) -> dict[str, Any]:
    device_id = ensure_sync_local_device_id()
    exported_at = (
        datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    )
    day_entries: list[dict[str, Any]] = []
    for date in sorted((getattr(tracker, "entries", None) or {}).keys()):
        cats = (tracker.entries or {}).get(date)
        if not isinstance(cats, dict):
            continue
        for category in sorted(cats.keys()):
            entry = cats.get(category)
            if not isinstance(entry, dict):
                continue
            day_entries.append(
                {
                    "date": str(date),
                    "category": str(category),
                    "rating": entry.get("rating", 0),
                    "checklist": dict(entry.get("checklist") or {}),
                    "metrics": dict(entry.get("metrics") or {}),
                    "notes": str(entry.get("notes") or ""),
                }
            )
    todos_list = list(todos_mod.list_items(getattr(tracker, "todos", None) or {}))
    sessions, sets_map, exercises = sync_view_session_maps(workout_view)
    bundle: dict[str, Any] = {
        "bundle_format_version": sync_merge.BUNDLE_FORMAT_VERSION,
        "bundle_kind": sync_merge.BUNDLE_KIND,
        "exporter_device_id": device_id,
        "exporter_peer_kind": "computer",
        "exported_at": exported_at,
        "export_seq": next_sync_export_seq(),
        "day_entries": day_entries,
        "todos": todos_list,
        "workout_sessions": [sessions[sid] for sid in sorted(sessions)],
        "workout_sets": [sets_map[sid] for sid in sorted(sets_map)],
        "exercises": [exercises[eid] for eid in sorted(exercises)],
    }
    display_name = _exporter_display_name_for_this_computer()
    if display_name:
        bundle[sync_merge.BUNDLE_EXPORTER_DISPLAY_NAME_KEY] = display_name
    sync_merge.validate_incoming_bundle(bundle)
    return bundle


def pack_sync_inner_zip(bundle: dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            SYNC_BUNDLE_ZIP_MEMBER,
            json.dumps(bundle, separators=(",", ":"), ensure_ascii=False),
        )
    return buf.getvalue()


def _sync_export_hook(name: str) -> None:
    if _SYNC_EXPORT_HOOK == name:
        raise OSError(f"sync-export-hook:{name}")


def _read_bounded_file(path: str) -> bytes:
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise SyncFileRefused("unreadable_file", SYNC_WRONG_FILE_MSG) from exc
    if size <= 0:
        raise SyncFileRefused("empty_file", SYNC_WRONG_FILE_MSG)
    if size > backup.ENCRYPTED_BACKUP_MAX_CONTAINER_BYTES:
        raise SyncFileRefused("oversized_file", SYNC_WRONG_FILE_MSG)
    with open(path, "rb") as handle:
        raw = handle.read(size + 1)
    if len(raw) > backup.ENCRYPTED_BACKUP_MAX_CONTAINER_BYTES:
        raise SyncFileRefused("oversized_file", SYNC_WRONG_FILE_MSG)
    return raw


def decrypt_sync_container(data: bytes, passphrase: str) -> bytes:
    normalized = backup.normalize_backup_passphrase(passphrase)
    if not normalized.strip():
        raise SyncFileRefused("passphrase_required", "Passphrase is required.")
    try:
        return backup._unpack_encrypted_backup(data, normalized)
    except WrongPassphraseError as exc:
        raise SyncFileRefused("wrong_passphrase", SYNC_WRONG_PASSPHRASE_MSG) from exc
    except ValueError as exc:
        raise SyncFileRefused("invalid_container", SYNC_WRONG_FILE_MSG) from exc


def parse_sync_inner_zip(zip_bytes: bytes) -> dict[str, Any]:
    if not zipfile.is_zipfile(io.BytesIO(zip_bytes)):
        raise SyncFileRefused("not_a_zip", SYNC_WRONG_FILE_MSG)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        budget = zip_import_safety.prepare_zip_import(zf)
        members = [name for name in zf.namelist() if name and not name.endswith("/")]
        zip_import_safety.validate_zip_member_count(members)
        if backup.MANIFEST_NAME in members or "config.json" in members:
            raise SyncFileRefused("full_backup", "This file is a full backup, not a sync file.")
        if SYNC_BUNDLE_ZIP_MEMBER not in members:
            raise SyncFileRefused("missing_bundle", SYNC_WRONG_FILE_MSG)
        extras = [name for name in members if name != SYNC_BUNDLE_ZIP_MEMBER]
        if extras:
            raise SyncFileRefused("extra_members", SYNC_WRONG_FILE_MSG)
        for name in members:
            backup._validate_backup_zip_member(name)
            zip_import_safety.check_zip_info(zf.getinfo(name))
        try:
            raw = zip_import_safety.read_zip_member_bytes(zf, SYNC_BUNDLE_ZIP_MEMBER, budget)
        except (zip_import_safety.ZipImportLimitError, ValueError) as exc:
            raise SyncFileRefused("bad_zip", SYNC_WRONG_FILE_MSG) from exc
    try:
        bundle = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncFileRefused("bad_bundle_json", SYNC_WRONG_FILE_MSG) from exc
    try:
        sync_merge.validate_incoming_bundle(bundle)
    except SyncMergeRefused as exc:
        raise SyncFileRefused(exc.reason, exc.user_message or SYNC_WRONG_FILE_MSG) from exc
    return bundle


def read_sync_bundle_from_container_bytes(
    container: bytes,
    passphrase: str,
) -> tuple[dict[str, Any], bytes]:
    """Decrypt in-memory INTGRBAK sync container (Wi‑Fi / tests)."""
    if len(container) <= 0:
        raise SyncFileRefused("empty_file", SYNC_WRONG_FILE_MSG)
    if len(container) > backup.ENCRYPTED_BACKUP_MAX_CONTAINER_BYTES:
        raise SyncFileRefused("oversized_file", SYNC_WRONG_FILE_MSG)
    if not backup.is_encrypted_backup_blob(container[: len(backup.ENCRYPTED_BACKUP_MAGIC)]):
        raise SyncFileRefused("invalid_container", SYNC_WRONG_FILE_MSG)
    inner_zip = decrypt_sync_container(container, passphrase)
    bundle = parse_sync_inner_zip(inner_zip)
    incoming_bytes = json.dumps(
        bundle,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return bundle, incoming_bytes


def read_sync_bundle_file(path: str, passphrase: str) -> tuple[dict[str, Any], bytes]:
    """Decrypt sync file and return bundle dict plus canonical bundle bytes for safety copies."""
    container = _read_bounded_file(path)
    inner_zip = decrypt_sync_container(container, passphrase)
    bundle = parse_sync_inner_zip(inner_zip)
    incoming_bytes = json.dumps(
        bundle,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return bundle, incoming_bytes


def export_sync_file(
    dest_path: str,
    tracker: PersonalDevelopmentTracker,
    *,
    passphrase: str,
    repo: Any | None = None,
) -> dict[str, Any]:
    assert_sync_vault_ready(tracker)
    from fitness_ui import get_profile_repo

    fitness_repo = repo or get_profile_repo(getattr(tracker, "settings", {}).get("fitness"))
    fitness_repo.initialize()
    workout_view = read_workout_sync_view(fitness_repo)
    bundle = build_sync_bundle_from_tracker(tracker, workout_view)
    inner_zip = pack_sync_inner_zip(bundle)
    normalized = backup.normalize_backup_passphrase(passphrase)
    if not normalized.strip():
        raise SyncFileRefused("passphrase_required", "Passphrase is required.")
    packed = backup._pack_encrypted_backup(inner_zip, normalized)
    _sync_export_hook("before-atomic-write")
    backup._atomic_write_bytes(dest_path, packed)
    return bundle


def import_sync_file(
    tracker: PersonalDevelopmentTracker,
    path: str,
    *,
    passphrase: str,
    confirm_record_drop: bool = False,
    repo: Any | None = None,
) -> MergeResult:
    assert_sync_vault_ready(tracker)
    bundle, incoming_bytes = read_sync_bundle_file(path, passphrase)
    try:
        return sync_merge.apply_bundle_merge_to_tracker(
            tracker,
            bundle,
            confirm_record_drop=confirm_record_drop,
            repo=repo,
            incoming_sync_bytes=incoming_bytes,
        )
    except SyncMergeRefused as exc:
        return MergeResult(
            result="refused",
            reason=exc.reason,
            user_message=exc.user_message,
        )


def is_sync_encrypted_file(path: str) -> bool:
    return backup.is_encrypted_backup_file(path)


def peer_replay_is_noop(tracker: PersonalDevelopmentTracker, bundle: dict[str, Any]) -> bool:
    """True when re-importing the same bundle would not change journal state."""
    peer_id = str(bundle.get("exporter_device_id") or "").strip()
    base_hashes = sync_state_mod.peer_hashes(getattr(tracker, "sync_state", {}), peer_id)
    base_snapshots = sync_state_mod.peer_snapshots(getattr(tracker, "sync_state", {}), peer_id)
    from fitness_ui import get_profile_repo

    repo = get_profile_repo(getattr(tracker, "settings", {}).get("fitness"))
    repo.initialize()
    workout_view = read_workout_sync_view(repo)
    local = {
        "entries": getattr(tracker, "entries", {}),
        "todos": getattr(tracker, "todos", {}),
        **workout_view,
    }
    from sync_workout_store import catalog_seed_exercise_ids, is_custom_sync_exercise

    seed_ids = set(catalog_seed_exercise_ids())
    seed_ids.update(
        ex.id for ex in repo.list_exercises() if not is_custom_sync_exercise(ex)
    )
    outcome = sync_merge.merge_sync_bundle(
        local,
        base_hashes,
        base_snapshots,
        bundle,
        existing_sync_state=getattr(tracker, "sync_state", {}),
        existing_sync_conflicts=getattr(tracker, "sync_conflicts", {}),
        seed_exercise_ids=seed_ids,
    )
    return bool(outcome.noop)