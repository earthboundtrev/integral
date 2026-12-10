"""Pre-sync retention: last good undo copy and newest folder (#430)."""

from __future__ import annotations

import os
from datetime import datetime
from unittest.mock import MagicMock

import pytest

import json
from pathlib import Path

import profiles
import safety_backup
import storage
import sync_atomic_apply
import sync_file_io
import sync_merge

pytest.importorskip("cryptography")

pytest_plugins = ("tests.test_encrypted_sync_file_386",)

from tests.test_backup import temp_app  # noqa: F401

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

_PASS = "sync-retention-passphrase-12"
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge"


def _make_pre_sync_folder(directory: str, name: str, *, good: bool = False) -> str:
    folder = os.path.join(directory, name)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "local-copy.zip"), "wb") as handle:
        handle.write(b"zip")
    with open(os.path.join(folder, safety_backup.PRE_SYNC_INCOMING_BASENAME), "wb") as handle:
        handle.write(b"{}")
    if good:
        safety_backup.mark_pre_sync_backup_good(folder)
    return folder


def test_prune_keeps_last_good_and_newest_over_cap(temp_app):
    directory = safety_backup.safety_backups_dir()
    good = _make_pre_sync_folder(
        directory,
        f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}good-undo",
        good=True,
    )
    os.utime(good, (1.0, 1.0))
    newer = []
    for index in range(safety_backup.PRE_SYNC_BACKUP_MAX_KEPT + 2):
        folder = _make_pre_sync_folder(
            directory,
            f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}fail{index}",
        )
        os.utime(folder, (index + 10.0, index + 10.0))
        newer.append(folder)
    safety_backup.prune_pre_sync_backups()
    remaining = set(safety_backup._pre_sync_backup_dirs())
    assert good in remaining
    assert newer[-1] in remaining
    incoming = os.path.join(newer[-1], safety_backup.PRE_SYNC_INCOMING_BASENAME)
    assert os.path.isfile(incoming)
    assert len(remaining) <= safety_backup.PRE_SYNC_BACKUP_MAX_KEPT + 1


def test_failed_pre_sync_writes_then_prune_keep_good(temp_app):
    profiles.set_active_profile("default")
    storage.save(storage.empty_data())
    tracker = MagicMock()
    tracker.data_path = os.path.join(profiles.get_profile_dir(), "data.json")
    creative_root = os.path.join(temp_app["app_dir"], "creative")
    os.makedirs(creative_root, exist_ok=True)
    incoming_bytes = b'{"bundle_kind":"integral_sync_v1"}'
    good_folder = safety_backup.write_pre_sync_safety_backup(
        tracker=tracker,
        vault_on=False,
        passphrase=None,
        creative_root=creative_root,
        incoming_sync_bytes=incoming_bytes,
        app_data_dir=temp_app["app_dir"],
    )
    safety_backup.mark_pre_sync_backup_good(good_folder)
    os.utime(good_folder, (1.0, 1.0))

    for index in range(safety_backup.PRE_SYNC_BACKUP_MAX_KEPT + 1):
        moment = datetime(2026, 3, 1, 12, index + 2, 0)
        folder = safety_backup._reserve_pre_sync_folder(moment=moment)
        with open(os.path.join(folder, "local-copy.zip"), "wb") as handle:
            handle.write(b"z")
        with open(os.path.join(folder, safety_backup.PRE_SYNC_INCOMING_BASENAME), "wb") as handle:
            handle.write(b"x")
        safety_backup.prune_pre_sync_backups()

    remaining = safety_backup._pre_sync_backup_dirs()
    assert good_folder in remaining
    remaining.sort(key=lambda path: os.path.getmtime(path), reverse=True)
    newest = remaining[0]
    assert os.path.isfile(
        os.path.join(newest, safety_backup.PRE_SYNC_INCOMING_BASENAME)
    ) or os.path.isfile(
        os.path.join(
            newest,
            f"incoming-sync-bundle{safety_backup.PRE_SYNC_INCOMING_ENC_SUFFIX}",
        )
    )


def test_decrypt_refusal_does_not_create_pre_sync_folder(vault_on_profile, tmp_path):
    tracker, _journal, _db, repo = vault_on_profile
    sync_path = str(tmp_path / "incoming.enc")
    sync_file_io.export_sync_file(sync_path, tracker, passphrase=_PASS, repo=repo)
    before = safety_backup._pre_sync_backup_dirs()
    with pytest.raises(sync_file_io.SyncFileRefused):
        sync_file_io.read_sync_bundle_file(sync_path, "not-the-sync-passphrase")
    assert safety_backup._pre_sync_backup_dirs() == before


def test_mark_good_writes_marker_only(temp_app, tmp_path):
    folder = tmp_path / "pre-sync-marker"
    folder.mkdir()
    safety_backup.mark_pre_sync_backup_good(str(folder))
    marker = folder / safety_backup.PRE_SYNC_APPLIED_MARKER
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8").strip() == "1"


def test_last_good_record_used_when_marker_missing(temp_app):
    directory = safety_backup.safety_backups_dir()
    folder = _make_pre_sync_folder(
        directory,
        f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}record-only",
    )
    os.utime(folder, (1.0, 1.0))
    safety_backup._write_pre_sync_last_good_record(folder)
    assert not safety_backup._is_pre_sync_folder_good(folder)
    for index in range(safety_backup.PRE_SYNC_BACKUP_MAX_KEPT + 2):
        newer = _make_pre_sync_folder(
            directory,
            f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}newer{index}",
        )
        os.utime(newer, (index + 20.0, index + 20.0))
    safety_backup.prune_pre_sync_backups()
    assert folder in safety_backup._pre_sync_backup_dirs()


def _workout_merge_tracker_and_outcome(temp_app):
    from progression.db import FitnessRepository
    from progression.seed_loader import seed_all_fitness
    from sync_workout_store import read_workout_sync_view
    from types import SimpleNamespace

    app_dir = temp_app["app_dir"]
    journal_path = os.path.join(profiles.get_profile_dir(), "data.json")
    db_path = os.path.join(profiles.get_profile_dir(), "fitness.db")
    os.makedirs(os.path.dirname(journal_path), exist_ok=True)
    with open(journal_path, "w", encoding="utf-8") as handle:
        json.dump({"entries": {}, "todos": {"items": []}, "settings": {}}, handle)

    repo = FitnessRepository(db_path=db_path)
    repo.initialize()
    seed_all_fitness(repo)

    case = json.loads(
        (FIXTURE_ROOT / "workout_set_with_custom_exercise.json").read_text(encoding="utf-8")
    )
    local = {**case["local"], **read_workout_sync_view(repo)}
    outcome = sync_merge.merge_sync_bundle(
        local,
        case.get("base_record_hashes") or {},
        {},
        case["incoming_bundle"],
        seed_exercise_ids={ex.id for ex in repo.list_exercises()},
    )
    assert outcome.result == "merged"

    tracker = SimpleNamespace(
        data_path=journal_path,
        app_data_dir=app_dir,
        entries={},
        todos={"items": []},
        settings={"encryption_enabled": False, "fitness": {}},
        vault_passphrase=None,
        sync_state={},
        sync_conflicts={},
        milestones=[],
        journal={},
        creative_projects={},
        youtube_history={},
        day_plans={},
        practices={},
        program_state={},
        user_levels={},
        categories={},
        sessions=[],
        programs={},
        _journal_load_complete=True,
        _extra_top_level={},
    )

    def _payload(**_kwargs):
        return {
            "entries": outcome.entries,
            "todos": outcome.todos,
            "sync_state": outcome.sync_state,
            "sync_conflicts": outcome.sync_conflicts,
            "settings": tracker.settings,
            "milestones": tracker.milestones,
        }

    tracker._payload = _payload
    return tracker, outcome, case, repo


def test_successful_atomic_apply_marks_pre_sync_folder(temp_app):
    tracker, outcome, case, repo = _workout_merge_tracker_and_outcome(temp_app)
    result = sync_atomic_apply.atomic_apply_sync_merge(
        tracker,
        outcome,
        case["incoming_bundle"],
        repo=repo,
    )
    assert result.result == "merged"
    folders = safety_backup._pre_sync_backup_dirs()
    assert len(folders) == 1
    assert safety_backup._is_pre_sync_folder_good(folders[0])
    assert safety_backup._folder_from_last_good_record() == folders[0]


def test_interrupted_atomic_apply_leaves_pre_sync_unmarked(temp_app):
    tracker, outcome, case, repo = _workout_merge_tracker_and_outcome(temp_app)
    sync_atomic_apply._SYNC_INSTALL_HOOK = "before-install"
    try:
        result = sync_atomic_apply.atomic_apply_sync_merge(
            tracker,
            outcome,
            case["incoming_bundle"],
            repo=repo,
        )
    finally:
        sync_atomic_apply._SYNC_INSTALL_HOOK = None
    assert result.result == "refused"
    folders = safety_backup._pre_sync_backup_dirs()
    assert len(folders) == 1
    assert not safety_backup._is_pre_sync_folder_good(folders[0])
    assert safety_backup._last_good_pre_sync_folder() is None


def _write_sidecar_raw(directory: str, payload: bytes) -> None:
    path = os.path.join(directory, safety_backup.PRE_SYNC_LAST_GOOD_RECORD)
    with open(path, "wb") as handle:
        handle.write(payload)


def test_invalid_utf8_sidecar_does_not_break_prune_or_sync(temp_app):
    directory = safety_backup.safety_backups_dir()
    _write_sidecar_raw(directory, b"\xff\xfe" + b"pre-sync-not-utf8\n")
    _make_pre_sync_folder(directory, f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}ok0")
    safety_backup.prune_pre_sync_backups()
    assert safety_backup._folder_from_last_good_record() is None
    assert safety_backup._last_good_pre_sync_folder() is None
    tracker, outcome, case, repo = _workout_merge_tracker_and_outcome(temp_app)
    result = sync_atomic_apply.atomic_apply_sync_merge(
        tracker,
        outcome,
        case["incoming_bundle"],
        repo=repo,
    )
    assert result.result == "merged"


@pytest.mark.parametrize(
    "payload",
    [
        b"../pre-sync-evil\n",
        b"pre-sync-ok/../../tmp\n",
        b"not-a-pre-sync-folder\n",
        b"/abs/pre-sync-nope\n",
    ],
)
def test_sidecar_non_basename_treated_as_no_record(temp_app, payload):
    directory = safety_backup.safety_backups_dir()
    _write_sidecar_raw(directory, payload)
    assert safety_backup._folder_from_last_good_record() is None


def test_missing_folder_sidecar_does_not_consume_keep_slot(temp_app):
    directory = safety_backup.safety_backups_dir()
    for index in range(safety_backup.PRE_SYNC_BACKUP_MAX_KEPT + 3):
        folder = _make_pre_sync_folder(
            directory,
            f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}slot{index}",
        )
        os.utime(folder, (index + 1.0, index + 1.0))
    _write_sidecar_raw(
        directory,
        f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}ghost-missing\n".encode("utf-8"),
    )
    safety_backup.prune_pre_sync_backups()
    remaining = safety_backup._pre_sync_backup_dirs()
    assert len(remaining) == safety_backup.PRE_SYNC_BACKUP_MAX_KEPT


def test_prune_still_leaves_before_restore_alone(temp_app):
    directory = safety_backup.safety_backups_dir()
    restore_zip = os.path.join(directory, "before-restore-keep430.zip")
    with open(restore_zip, "wb") as handle:
        handle.write(b"zip")
    for index in range(safety_backup.PRE_SYNC_BACKUP_MAX_KEPT + 3):
        _make_pre_sync_folder(
            directory,
            f"{safety_backup.PRE_SYNC_BACKUP_DIR_PREFIX}bulk{index}",
        )
    safety_backup.prune_pre_sync_backups()
    assert os.path.isfile(restore_zip)