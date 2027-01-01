"""Export, import, and backup for Integral data."""

from __future__ import annotations

import csv
import json
import os
import shutil
import tempfile
from datetime import datetime
from typing import Any

import paths
import profiles
import zip_import_safety

# Import the save lock to serialize restore with saves
from vault import _save_lock


def _journal_restore_dest(target_path: str) -> str:
    if os.path.basename(target_path) == "data.json":
        from vault import journal_storage_path

        return journal_storage_path(target_path)
    return target_path


def _atomic_json_write(data: dict, target_path: str) -> None:
    """Atomically write JSON to target_path using temp file + fsync + os.replace.
    
    Shares the same lock as vault.save_data_file to prevent race with background saves.
    """
    import paths
    from vault import assert_journal_link_snapshot_unchanged, capture_journal_link_snapshot

    paths.guard_journal_write_path(target_path)
    with _save_lock:
        link_snapshot = capture_journal_link_snapshot(target_path)
        write_path = _journal_restore_dest(target_path)
        os.makedirs(os.path.dirname(write_path) or ".", exist_ok=True)
        temp_path = f"{write_path}.tmp"
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        assert_journal_link_snapshot_unchanged(
            target_path, link_snapshot, expected_storage_path=write_path
        )
        os.replace(temp_path, write_path)


def atomic_copy_file(
    src: str,
    dest: str,
    *,
    journal_link_snapshot: tuple[str, str] | None = None,
) -> None:
    """Atomically copy file from src to dest using temp + fsync + os.replace.
    
    For one-time migrations and bootstraps. Uses save lock for JSON files.
    """
    # Use lock for .json files to serialize with saves
    if dest.endswith(".json"):
        import paths
        from vault import (
            JournalLinkChangedError,
            assert_journal_link_snapshot_unchanged,
            capture_journal_link_snapshot,
        )

        paths.guard_journal_write_path(dest)
        with _save_lock:
            link_snapshot = journal_link_snapshot or capture_journal_link_snapshot(dest)
            write_dest = _journal_restore_dest(dest)
            os.makedirs(os.path.dirname(write_dest) or ".", exist_ok=True)
            temp_path = f"{write_dest}.tmp"
            try:
                shutil.copy2(src, temp_path)
                with open(temp_path, "r+b") as f:
                    f.flush()
                    os.fsync(f.fileno())
                assert_journal_link_snapshot_unchanged(
                    dest, link_snapshot, expected_storage_path=write_dest
                )
                os.replace(temp_path, write_dest)
            except JournalLinkChangedError:
                if os.path.lexists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass
                raise
        return

    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    temp_path = f"{dest}.tmp"
    shutil.copy2(src, temp_path)
    with open(temp_path, "r+b") as f:
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp_path, dest)


def export_life_entries_csv(entries: dict, categories: dict, path: str) -> int:
    rows_written = 0
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["date", "category", "rating", "checklist_done", "checklist_total", "metrics", "notes"]
        )
        for date_str in sorted(entries.keys()):
            for category, entry in entries[date_str].items():
                checklist = entry.get("checklist", {})
                done = sum(1 for value in checklist.values() if value)
                total = len(checklist)
                metrics = json.dumps(entry.get("metrics", {}), ensure_ascii=False)
                writer.writerow(
                    [
                        date_str,
                        category,
                        entry.get("rating", ""),
                        done,
                        total,
                        metrics,
                        entry.get("notes", ""),
                    ]
                )
                rows_written += 1
    return rows_written


def export_fitness_sessions_csv(sessions: list[dict], programs: dict[str, dict], path: str) -> int:
    rows_written = 0
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "date",
                "program",
                "movement",
                "step",
                "reps_per_set",
                "hold_seconds",
                "height_cm",
                "form_quality",
                "target_reps",
                "reps_per_rite",
                "session_rpe",
                "duration_min",
                "session_notes",
                "log_notes",
            ]
        )
        for session in sorted(sessions, key=lambda item: item.get("date", "")):
            program = programs.get(session.get("program_id", ""), {})
            program_name = program.get("name", session.get("program_id", ""))
            for log in session.get("movement_logs", []):
                writer.writerow(
                    [
                        session.get("date", ""),
                        program_name,
                        log.get("movement_name") or log.get("chain_name") or log.get("movement_key", ""),
                        log.get("step", ""),
                        "/".join(str(value) for value in log.get("reps_per_set", [])),
                        log.get("hold_seconds", ""),
                        log.get("height_cm", ""),
                        log.get("form_quality", ""),
                        log.get("target_reps", ""),
                        json.dumps(log.get("reps_per_rite", {}), ensure_ascii=False),
                        session.get("session_rpe", ""),
                        session.get("duration_min", ""),
                        session.get("notes", ""),
                        log.get("notes", ""),
                    ]
                )
                rows_written += 1
    return rows_written


def export_milestones_csv(milestones: list[dict], path: str) -> int:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "year",
                "quarter",
                "title",
                "status",
                "notes",
                "completed_date",
                "domain",
                "progress",
            ],
            extrasaction="ignore",
        )
        writer.writeheader()
        for item in milestones:
            writer.writerow(item)
    return len(milestones)


def export_journal_csv(journal: dict, path: str) -> int:
    from journal import export_rows

    rows = export_rows(journal)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["entry_date", "written_at", "prompt", "title", "body", "backdate_reason"],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return len(rows)


def export_youtube_history_csv(youtube_history: dict | None, path: str) -> int:
    """Export imported Takeout watches. Returns rows written (0 if empty)."""
    from youtube_takeout import normalize_youtube_history

    store = normalize_youtube_history(youtube_history)
    events = store.get("events") or []
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["watched_at", "title", "channel", "url", "source", "id"],
        )
        writer.writeheader()
        for event in events:
            writer.writerow(
                {
                    "watched_at": event.get("watched_at", ""),
                    "title": event.get("title", ""),
                    "channel": event.get("channel", ""),
                    "url": event.get("url", ""),
                    "source": event.get("source", ""),
                    "id": event.get("id", ""),
                }
            )
    return len(events)


def backup_payload(payload: dict) -> dict:
    return {
        **payload,
        "backup_exported_at": datetime.now().isoformat(timespec="seconds"),
        "backup_app": "Integral",
    }


def write_backup(payload: dict, path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(backup_payload(payload), handle, indent=2, ensure_ascii=False)


def load_backup(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("Backup file is not a valid JSON object.")
    return data


def restore_backup_to_path(backup: dict, target_path: str, *, make_copy: bool = True) -> None:
    """Atomically restore backup to target_path.
    
    Uses atomic write with save lock to prevent race with background saves.
    """
    if make_copy and os.path.exists(target_path):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(target_path, f"{target_path}.bak-{stamp}")
    clean = {key: value for key, value in backup.items() if not str(key).startswith("backup_")}
    _atomic_json_write(clean, target_path)


FULL_BACKUP_KIND = "integral_full"
FULL_BACKUP_VERSION = 1


def _iter_creative_files(creative_root: str) -> list[tuple[str, str]]:
    """Return (absolute_path, arcname) pairs under creative_root."""
    if not creative_root or not os.path.isdir(creative_root):
        return []
    pairs: list[tuple[str, str]] = []
    for dirpath, _dirnames, filenames in os.walk(creative_root):
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, creative_root).replace("\\", "/")
            pairs.append((abs_path, f"creative/{rel}"))
    return pairs


def export_creative_documents_zip(creative_root: str, path: str) -> int:
    """Zip inspiration/manuscript files for CSV Export. Returns file count."""
    import zipfile

    pairs = _iter_creative_files(creative_root)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for abs_path, arcname in pairs:
            zf.write(abs_path, arcname)
        zf.writestr(
            "README.txt",
            "Integral creative writing documents.\n"
            "For a full restore (index + files + life data), use Backup → Export Backup (zip).\n",
        )
    return len(pairs)


def write_full_backup(
    payload: dict,
    path: str,
    *,
    creative_root: str | None = None,
    fitness_db_path: str | None = None,
    assistant_chats_path: str | None = None,
    include_assistant_chats: bool = True,
) -> dict[str, Any]:
    """Write a full-fidelity zip: data.json + creative/ + optional fitness.db."""
    import zipfile

    from paths import creative_projects_dir

    creative_root = creative_root if creative_root is not None else creative_projects_dir()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    creative_files = _iter_creative_files(creative_root)
    has_fitness = bool(fitness_db_path and os.path.isfile(fitness_db_path))
    manifest = {
        "backup_kind": FULL_BACKUP_KIND,
        "backup_version": FULL_BACKUP_VERSION,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "backup_app": "Integral",
        "has_creative": bool(creative_files),
        "has_fitness": has_fitness,
        "creative_file_count": len(creative_files),
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "data.json",
            json.dumps(backup_payload(payload), indent=2, ensure_ascii=False),
        )
        for abs_path, arcname in creative_files:
            zf.write(abs_path, arcname)
        if has_fitness:
            zf.write(fitness_db_path, "fitness.db")
        if include_assistant_chats and assistant_chats_path and os.path.isfile(assistant_chats_path):
            paths.guard_assistant_chats_write_path(assistant_chats_path)
            zf.write(assistant_chats_path, paths.ASSISTANT_CHATS_FILE_NAME)
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
    return manifest


def is_full_backup_zip(path: str) -> bool:
    import zipfile

    if not path.lower().endswith(".zip"):
        return False
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "manifest.json" in names and "data.json" in names:
                budget = zip_import_safety.prepare_zip_import(zf)
                manifest = json.loads(
                    zip_import_safety.read_zip_member_bytes(zf, "manifest.json", budget).decode(
                        "utf-8"
                    )
                )
                return manifest.get("backup_kind") == FULL_BACKUP_KIND
            # Accept zip that simply has data.json + creative/ (forward-compatible).
            return "data.json" in names
    except zip_import_safety.ZipImportLimitError:
        # Shape looks like a full backup; restore_full_backup will reject with a clear error.
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
                return "data.json" in names and "config.json" not in names
        except OSError:
            return False
    except (OSError, zipfile.BadZipFile, json.JSONDecodeError, ValueError):
        return False


def _install_tree_from_staging(staging_root: str, dest_root: str) -> int:
    if not os.path.isdir(staging_root):
        return 0
    installed = 0
    for dirpath, _dirnames, filenames in os.walk(staging_root):
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, staging_root).replace("\\", "/")
            dest = os.path.join(dest_root, *rel.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(abs_path, dest)
            installed += 1
    return installed


def restore_full_backup(
    path: str,
    target_data_path: str,
    *,
    creative_root: str | None = None,
    fitness_db_path: str | None = None,
    make_copy: bool = True,
    vault_passphrase: str | None = None,
) -> dict[str, Any]:
    """Restore a full zip backup (data.json + creative/ + optional fitness.db)."""
    import zipfile

    from paths import creative_projects_dir

    creative_root = creative_root if creative_root is not None else creative_projects_dir()
    with zipfile.ZipFile(path, "r") as zf:
        budget = zip_import_safety.prepare_zip_import(zf)
        names = zf.namelist()
        if "data.json" not in names:
            raise ValueError("Full backup missing data.json")

        zip_import_safety.validate_full_backup_namelist(names)

        manifest: dict[str, Any] = {}
        if "manifest.json" in names:
            try:
                manifest = json.loads(
                    zip_import_safety.read_zip_member_bytes(zf, "manifest.json", budget).decode(
                        "utf-8"
                    )
                )
            except json.JSONDecodeError:
                manifest = {}
        if isinstance(manifest, dict):
            profiles.validate_manifest_profile_ids(manifest)

        with tempfile.TemporaryDirectory() as staging:
            staging_data = os.path.join(staging, "data.json")
            zip_import_safety.copy_zip_member_to_file(zf, "data.json", staging_data, budget)

            staging_creative = os.path.join(staging, "creative")
            os.makedirs(staging_creative, exist_ok=True)
            for name in names:
                if not name.startswith("creative/") or name.endswith("/"):
                    continue
                rel = name[len("creative/") :]
                dest = os.path.join(staging_creative, *rel.split("/"))
                zip_import_safety.copy_zip_member_to_file(zf, name, dest, budget)

            staging_fitness: str | None = None
            if fitness_db_path and "fitness.db" in names:
                staging_fitness = os.path.join(staging, "fitness.db")
                zip_import_safety.copy_zip_member_to_file(zf, "fitness.db", staging_fitness, budget)

            staging_chats: str | None = None
            if paths.ASSISTANT_CHATS_FILE_NAME in names:
                staging_chats = os.path.join(staging, paths.ASSISTANT_CHATS_FILE_NAME)
                zip_import_safety.copy_zip_member_to_file(
                    zf, paths.ASSISTANT_CHATS_FILE_NAME, staging_chats, budget
                )

            with open(staging_data, encoding="utf-8") as handle:
                payload = json.load(handle)
            if not isinstance(payload, dict):
                raise ValueError("Backup data.json is not a valid object.")

            chats_path = paths.assistant_chats_path_for_journal(target_data_path)
            journal_rollback: str | None = None
            chats_rollback: str | None = None
            if os.path.isfile(target_data_path):
                journal_rollback = tempfile.mkstemp(suffix=".journal-rollback")[1]
                shutil.copy2(target_data_path, journal_rollback)
            if os.path.isfile(chats_path):
                chats_rollback = tempfile.mkstemp(suffix=".chats-rollback")[1]
                shutil.copy2(chats_path, chats_rollback)

            try:
                restore_backup_to_path(payload, target_data_path, make_copy=make_copy)

                os.makedirs(creative_root, exist_ok=True)
                restored_docs = _install_tree_from_staging(staging_creative, creative_root)

                fitness_restored = False
                if staging_fitness and fitness_db_path:
                    os.makedirs(os.path.dirname(fitness_db_path) or ".", exist_ok=True)
                    if make_copy and os.path.exists(fitness_db_path):
                        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                        shutil.copy2(fitness_db_path, f"{fitness_db_path}.bak-{stamp}")
                    shutil.copy2(staging_fitness, fitness_db_path)
                    fitness_restored = True

                chats_restored = False
                if staging_chats:
                    from vault import confirmed_live_journal_encrypted

                    from assistant_chat_store import install_chats_from_backup

                    journal_encrypted = confirmed_live_journal_encrypted(target_data_path)
                    install_chats_from_backup(
                        staging_chats,
                        target_data_path,
                        vault_passphrase,
                        encrypted=bool(journal_encrypted),
                    )
                    chats_restored = True
            except Exception:
                if journal_rollback and os.path.isfile(journal_rollback):
                    if os.path.isfile(target_data_path):
                        atomic_copy_file(journal_rollback, target_data_path)
                    else:
                        shutil.copy2(journal_rollback, target_data_path)
                elif journal_rollback is None and os.path.isfile(target_data_path):
                    try:
                        os.remove(target_data_path)
                    except OSError:
                        pass
                if chats_rollback and os.path.isfile(chats_rollback):
                    if os.path.isfile(chats_path):
                        atomic_copy_file(chats_rollback, chats_path)
                    else:
                        shutil.copy2(chats_rollback, chats_path)
                elif chats_rollback is None and os.path.isfile(chats_path):
                    try:
                        os.remove(chats_path)
                    except OSError:
                        pass
                raise
            finally:
                for snap in (journal_rollback, chats_rollback):
                    if snap and os.path.isfile(snap):
                        try:
                            os.remove(snap)
                        except OSError:
                            pass

        manifest["restored_creative_files"] = restored_docs
        manifest["restored_fitness"] = fitness_restored
        manifest["restored_assistant_chats"] = chats_restored
        return manifest


def restore_backup_file(
    path: str,
    target_data_path: str,
    *,
    creative_root: str | None = None,
    fitness_db_path: str | None = None,
    make_copy: bool = True,
    vault_passphrase: str | None = None,
) -> dict[str, Any]:
    """Restore from full zip or legacy JSON. Returns a small result dict."""
    if is_full_backup_zip(path):
        return restore_full_backup(
            path,
            target_data_path,
            creative_root=creative_root,
            fitness_db_path=fitness_db_path,
            make_copy=make_copy,
            vault_passphrase=vault_passphrase,
        )
    backup = load_backup(path)
    restore_backup_to_path(backup, target_data_path, make_copy=make_copy)
    return {
        "backup_kind": "legacy_json",
        "restored_creative_files": 0,
        "restored_fitness": False,
        "warning": (
            "JSON backup restores the library index only — writing documents under "
            "creative/ are not included. Prefer a full .zip backup next time."
        ),
    }
