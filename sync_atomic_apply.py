"""Atomic journal + workout-store apply for sync (#385). No Tk imports."""

from __future__ import annotations

import copy
import json
import os
import shutil
from typing import Any, TYPE_CHECKING

import paths
import safety_backup
import sync_state as sync_state_mod
from sync_merge import MergeResult
from sync_workout_store import read_workout_sync_view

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


def _snapshot_tracker(tracker: PersonalDevelopmentTracker) -> dict[str, Any]:
    return {
        "entries": copy.deepcopy(getattr(tracker, "entries", {})),
        "todos": copy.deepcopy(getattr(tracker, "todos", {})),
        "sync_state": copy.deepcopy(getattr(tracker, "sync_state", {})),
        "sync_conflicts": copy.deepcopy(getattr(tracker, "sync_conflicts", {})),
    }


def _restore_tracker(tracker: PersonalDevelopmentTracker, snap: dict[str, Any]) -> None:
    tracker.entries = snap["entries"]
    tracker.todos = snap["todos"]
    tracker.sync_state = snap["sync_state"]
    tracker.sync_conflicts = snap["sync_conflicts"]


def _state_unchanged(tracker: PersonalDevelopmentTracker, outcome: MergeResult) -> bool:
    return (
        sync_state_mod.normalize_sync_state(getattr(tracker, "sync_state", {}))
        == sync_state_mod.normalize_sync_state(outcome.sync_state)
        and sync_state_mod.normalize_sync_conflicts(getattr(tracker, "sync_conflicts", {}))
        == sync_state_mod.normalize_sync_conflicts(outcome.sync_conflicts)
    )


def _workouts_unchanged(repo: Any, outcome: MergeResult) -> bool:
    local_view = read_workout_sync_view(repo)
    return (
        local_view["workout_sessions"] == outcome.workout_sessions
        and local_view["workout_sets"] == outcome.workout_sets
        and local_view["exercises"] == outcome.exercises
    )


def _journal_payload_with_outcome(
    tracker: PersonalDevelopmentTracker,
    outcome: MergeResult,
) -> dict[str, Any]:
    """Build save payload for merged outcome without leaving the live tracker mutated."""
    prior = _snapshot_tracker(tracker)
    tracker.entries = outcome.entries
    tracker.todos = outcome.todos
    tracker.sync_state = outcome.sync_state
    tracker.sync_conflicts = outcome.sync_conflicts
    try:
        return tracker._payload()
    finally:
        _restore_tracker(tracker, prior)


def _apply_outcome_to_tracker(tracker: PersonalDevelopmentTracker, outcome: MergeResult) -> None:
    tracker.entries = outcome.entries
    tracker.todos = outcome.todos
    tracker.sync_state = outcome.sync_state
    tracker.sync_conflicts = outcome.sync_conflicts


def _refresh_tracker_after_workout_apply(
    tracker: PersonalDevelopmentTracker,
    outcome: MergeResult,
) -> None:
    invalidate_counts = getattr(tracker, "_invalidate_session_counts", None)
    if callable(invalidate_counts):
        invalidate_counts()
    invalidate_caches = getattr(tracker, "_invalidate_caches", None)
    if callable(invalidate_caches):
        invalidate_caches()
    if hasattr(tracker, "_fitness_state_dirty"):
        tracker._fitness_state_dirty = True
    try:
        from progression.sessions import bridge_fitness_to_daily_entries

        dates = {
            str(session.get("date") or "")
            for session in outcome.workout_sessions.values()
            if session.get("date")
        }
        for date in sorted(dates):
            bridge_fitness_to_daily_entries(tracker.entries, date)
    except Exception:
        pass


def _stage_journal_payload(
    tracker: PersonalDevelopmentTracker,
    staged_journal: str,
    *,
    journal_path: str,
    encrypted: bool,
    passphrase: str | None,
    payload: dict[str, Any] | None = None,
) -> None:
    import json

    from vault import (
        PlaintextJournalDowngradeRefusedError,
        _assert_plaintext_save_allowed,
        _existing_salt,
        encrypt_payload,
    )

    if payload is None:
        payload = tracker._payload()
    paths.guard_journal_write_path(journal_path)
    _assert_plaintext_save_allowed(journal_path, encrypted=encrypted)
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


def atomic_apply_sync_merge(
    tracker: PersonalDevelopmentTracker,
    outcome: MergeResult,
    incoming_bundle: dict[str, Any],
    *,
    repo: Any,
    confirm_record_drop: bool = False,
    incoming_sync_bytes: bytes | None = None,
) -> MergeResult:
    """Pre-sync backup, then all-or-nothing staged fitness.db + journal replace."""
    import backup
    from progression.seed_loader import seed_all_fitness
    from sync_journal_intro import SyncJournalIntroductionError, guard_sync_keys_introduction_write
    from sync_workout_store import apply_merged_workout_view
    from vault import PlaintextJournalDowngradeRefusedError

    if outcome.result != "merged":
        return outcome

    if outcome.noop and _state_unchanged(tracker, outcome):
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
    incoming_bytes = incoming_sync_bytes if incoming_sync_bytes is not None else _bundle_on_disk_bytes(
        incoming_bundle
    )
    pre_sync_folder = ""
    try:
        pre_sync_folder = safety_backup.write_pre_sync_safety_backup(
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

    merged_payload = _journal_payload_with_outcome(tracker, outcome)
    try:
        guard_sync_keys_introduction_write(
            tracker,
            journal_path,
            merged_payload,
            app_data_dir=getattr(tracker, "app_data_dir", None),
        )
    except SyncJournalIntroductionError as exc:
        return MergeResult(
            result="refused",
            reason="sync_intro_refused",
            user_message=exc.user_message,
        )
    except safety_backup.SafetyBackupError as exc:
        return MergeResult(
            result="refused",
            reason="pre_sync_backup_failed",
            user_message=safety_backup.safety_details_message(exc.user_detail),
        )

    workouts_unchanged = _workouts_unchanged(repo, outcome)
    ledger = backup._create_replace_aside_ledger()
    staged_journal = os.path.join(ledger.root, "staged-journal.json")
    staged_fitness = os.path.join(ledger.root, "staged-fitness.db")
    merged_workout = {
        "workout_sessions": outcome.workout_sessions,
        "workout_sets": outcome.workout_sets,
        "exercises": outcome.exercises,
    }

    try:
        _stage_journal_payload(
            tracker,
            staged_journal,
            journal_path=journal_path,
            encrypted=encrypted,
            passphrase=passphrase if encrypted else None,
            payload=merged_payload,
        )
    except (PlaintextJournalDowngradeRefusedError, OSError, ValueError) as exc:
        ledger.rollback()
        msg = getattr(exc, "user_message", None) or "Sync could not be saved. Your data was not changed."
        return MergeResult(result="refused", reason="save_failed", user_message=msg)

    try:
        if not workouts_unchanged:
            from progression import fitness_store_io as fsi

            def _apply_merged_workouts(staged_repo: Any) -> None:
                staged_repo.initialize()
                seed_all_fitness(staged_repo)
                seed_ids = {ex.id for ex in staged_repo.list_exercises()}
                apply_merged_workout_view(
                    staged_repo,
                    merged_workout,
                    progress_seed_exercise_ids=seed_ids,
                )

            if encrypted and passphrase:
                prior_vault_on = fsi.fitness_vault_active()
                prior_passphrase = fsi.fitness_vault_passphrase()
                fsi.configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
                try:
                    fsi.build_vault_sync_staged_fitness(
                        live_path=fitness_path,
                        staged_path=staged_fitness,
                        passphrase=passphrase,
                        apply_merged=_apply_merged_workouts,
                    )
                finally:
                    fsi.configure_fitness_vault(
                        encryption_enabled=prior_vault_on,
                        passphrase=prior_passphrase,
                    )
            else:
                prior_vault_on = fsi.fitness_vault_active()
                prior_passphrase = fsi.fitness_vault_passphrase()
                fsi.configure_fitness_vault(encryption_enabled=False, passphrase=None)
                try:
                    if os.path.isfile(fitness_path):
                        if fsi.is_encrypted_fitness_envelope(fitness_path):
                            fsi.export_plain_sqlite_copy(
                                fitness_path,
                                staged_fitness,
                                passphrase=passphrase if encrypted else None,
                            )
                        else:
                            shutil.copy2(fitness_path, staged_fitness)
                    else:
                        from progression.db import FitnessRepository

                        FitnessRepository(db_path=staged_fitness).initialize()
                    from progression.db import FitnessRepository

                    staged_repo = FitnessRepository(db_path=staged_fitness)
                    _apply_merged_workouts(staged_repo)
                    del staged_repo
                finally:
                    fsi.configure_fitness_vault(
                        encryption_enabled=prior_vault_on,
                        passphrase=prior_passphrase,
                    )

        import profiles

        _sync_install_hook("before-install")
        if not workouts_unchanged:
            import gc

            from progression import fitness_store_io as fitness_store_io

            fitness_store_io.drop_memory_connection(fitness_path)
            fitness_store_io.clear_all_memory_connections()
            gc.collect()
            profiles._remove_writable_fitness_sidecars(fitness_path)  # noqa: SLF001
            backup._atomic_install_staged_file(  # noqa: SLF001
                staged_fitness,
                fitness_path,
                ledger,
                "live-replaced/fitness.db",
            )
            profiles._remove_writable_fitness_sidecars(fitness_path)  # noqa: SLF001
        backup._atomic_install_staged_file(  # noqa: SLF001
            staged_journal,
            journal_path,
            ledger,
            "live-replaced/data.json",
        )
        _sync_install_hook("after-install")
        try:
            ledger.commit()
        except Exception:
            if ledger.is_finished():
                # Crash between install and mark is accepted; folder may stay unmarked.
                safety_backup.mark_pre_sync_backup_good(pre_sync_folder)
                _apply_outcome_to_tracker(tracker, outcome)
                _refresh_tracker_after_workout_apply(tracker, outcome)
                return outcome
            ledger.rollback()
            return MergeResult(
                result="refused",
                reason="install_failed",
                user_message="Sync could not finish. Your data was not changed.",
            )
        # Crash between install and mark is accepted; folder may stay unmarked.
        safety_backup.mark_pre_sync_backup_good(pre_sync_folder)
        _apply_outcome_to_tracker(tracker, outcome)
        _refresh_tracker_after_workout_apply(tracker, outcome)
        return outcome
    except OSError as exc:
        from progression.sessions import is_fitness_db_lock_error

        if not ledger.is_finished():
            ledger.rollback()
        if is_fitness_db_lock_error(exc):
            return MergeResult(
                result="refused",
                reason="fitness_db_locked",
                user_message=(
                    "Close Integral or other apps using your workout data and try sync again."
                ),
            )
        return MergeResult(
            result="refused",
            reason="install_failed",
            user_message="Sync could not finish. Your data was not changed.",
        )
    except Exception:
        if not ledger.is_finished():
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