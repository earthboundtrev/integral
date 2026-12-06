"""Atomic journal + workout-store apply for sync (#385). No Tk imports."""

from __future__ import annotations

import json
import os
import shutil
from typing import Any, TYPE_CHECKING

import paths
import safety_backup
from sync_merge import MergeResult

if TYPE_CHECKING:
    from personal_develop_tracker import PersonalDevelopmentTracker

_SYNC_INSTALL_HOOK: str | None = None


def _sync_install_hook(name: str) -> None:
    if _SYNC_INSTALL_HOOK == name:
        raise OSError(f"sync-install-hook:{name}")


def _bundle_on_disk_bytes(bundle: dict[str, Any]) -> bytes:
    return json.dumps(
        bundle,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def atomic_apply_sync_merge(
    tracker: PersonalDevelopmentTracker,
    outcome: MergeResult,
    incoming_bundle: dict[str, Any],
    *,
    repo: Any,
    confirm_record_drop: bool = False,
) -> MergeResult:
    """Pre-sync backup, then all-or-nothing staged fitness.db + journal replace."""
    import backup
    from fitness_ui import ensure_fitness_seeded
    from sync_workout_store import apply_merged_workout_view
    from vault import PlaintextJournalDowngradeRefusedError, encrypt_payload, _existing_salt

    if outcome.result != "merged":
        return outcome
    if outcome.noop:
        return outcome

    encrypted = bool(getattr(tracker, "settings", {}).get("encryption_enabled"))
    passphrase = getattr(tracker, "vault_passphrase", None)
    if encrypted and not (passphrase or "").strip():
        return MergeResult(
            result="refused",
            reason="vault_locked",
            user_message="Unlock the vault before applying sync.",
        )

    journal_path = tracker.data_path
    fitness_path = repo.db_path
    creative_root = os.path.join(os.path.dirname(journal_path), "creative")
    incoming_bytes = _bundle_on_disk_bytes(incoming_bundle)
    try:
        safety_backup.write_pre_sync_safety_backup(
            tracker=tracker,
            vault_on=encrypted,
            passphrase=passphrase if encrypted else None,
            creative_root=creative_root,
            incoming_sync_bytes=incoming_bytes,
            app_data_dir=getattr(tracker, "app_data_dir", None),
        )
    except safety_backup.SafetyBackupError as exc:
        return MergeResult(
            result="refused",
            reason="pre_sync_backup_failed",
            user_message=safety_backup.safety_details_message(exc.user_detail),
        )

    tracker.entries = outcome.entries
    tracker.todos = outcome.todos
    tracker.sync_state = outcome.sync_state
    tracker.sync_conflicts = outcome.sync_conflicts

    from data_payload_registry import build_known_top_level_payload
    from sync_journal_intro import SyncJournalIntroductionError, guard_sync_keys_introduction_write

    payload = build_known_top_level_payload(tracker)
    try:
        guard_sync_keys_introduction_write(
            tracker,
            journal_path,
            payload,
            app_data_dir=getattr(tracker, "app_data_dir", None),
        )
    except SyncJournalIntroductionError as exc:
        return MergeResult(
            result="refused",
            reason="sync_intro_refused",
            user_message=exc.user_message,
        )

    ledger = backup._create_replace_aside_ledger()
    staged_journal = os.path.join(ledger.root, "staged-journal.json")
    staged_fitness = os.path.join(ledger.root, "staged-fitness.db")
    merged_workout = {
        "workout_sessions": outcome.workout_sessions,
        "workout_sets": outcome.workout_sets,
        "exercises": outcome.exercises,
    }

    try:
        paths.guard_journal_write_path(journal_path)
        if encrypted:
            if not passphrase:
                raise PlaintextJournalDowngradeRefusedError("Passphrase required.")
            salt = _existing_salt(journal_path)
            to_write = encrypt_payload(payload, passphrase, salt=salt)
        else:
            to_write = payload
        with open(staged_journal, "w", encoding="utf-8") as handle:
            json.dump(to_write, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
    except (PlaintextJournalDowngradeRefusedError, OSError, ValueError) as exc:
        ledger.rollback()
        msg = getattr(exc, "user_message", None) or "Sync could not be saved. Your data was not changed."
        return MergeResult(result="refused", reason="save_failed", user_message=msg)

    try:
        if os.path.isfile(fitness_path):
            shutil.copy2(fitness_path, staged_fitness)
        else:
            from progression.db import FitnessRepository

            FitnessRepository(db_path=staged_fitness).initialize()
        from progression.db import FitnessRepository

        staged_repo = FitnessRepository(db_path=staged_fitness)
        ensure_fitness_seeded(staged_repo, getattr(tracker, "settings", {}).get("fitness"))
        seed_ids = {ex.id for ex in staged_repo.list_exercises()}
        apply_merged_workout_view(staged_repo, merged_workout, progress_seed_exercise_ids=seed_ids)
        del staged_repo

        _sync_install_hook("before-install")
        backup._atomic_install_staged_file(  # noqa: SLF001
            staged_fitness,
            fitness_path,
            ledger,
            "live-replaced/fitness.db",
        )
        backup._atomic_install_staged_file(  # noqa: SLF001
            staged_journal,
            journal_path,
            ledger,
            "live-replaced/data.json",
        )
        _sync_install_hook("after-install")
        ledger.commit()
        return outcome
    except OSError as exc:
        from progression.sessions import is_fitness_db_lock_error

        ledger.rollback()
        if is_fitness_db_lock_error(exc):
            return MergeResult(
                result="refused",
                reason="fitness_db_locked",
                user_message=(
                    "Close Integral or other apps using your workout data and try sync again."
                ),
            )
        if str(exc).startswith("sync-install-hook:"):
            return MergeResult(
                result="refused",
                reason="install_failed",
                user_message="Sync could not finish. Your data was not changed.",
            )
        return MergeResult(
            result="refused",
            reason="install_failed",
            user_message="Sync could not finish. Your data was not changed.",
        )
    except Exception:
        ledger.rollback()
        return MergeResult(
            result="refused",
            reason="install_failed",
            user_message="Sync could not finish. Your data was not changed.",
        )
    finally:
        for stray in (staged_journal, staged_fitness):
            try:
                if os.path.isfile(stray):
                    os.remove(stray)
            except OSError:
                pass