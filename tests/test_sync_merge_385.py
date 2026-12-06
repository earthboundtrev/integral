"""Workout merge, pre-sync backup, and atomic apply (#385)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import safety_backup
import sync_atomic_apply
import sync_merge

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge"
WORKOUT_CASES = frozenset(
    {
        "workout_session_delete_vs_unedited",
        "workout_set_with_custom_exercise",
        "workout_set_missing_exercise_refused",
        "duplicate_custom_exercise_same_on_both",
    }
)


@pytest.mark.parametrize(
    "case_id",
    sorted(WORKOUT_CASES),
)
def test_workout_merge_vectors(case_id: str):
    case = json.loads((FIXTURE_ROOT / f"{case_id}.json").read_text(encoding="utf-8"))
    outcome = sync_merge.merge_from_fixture_case(case)
    expected = case["expected"]
    if expected["result"] == "refused":
        assert outcome.result == "refused"
        assert outcome.reason == expected.get("reason")
        return
    assert outcome.result == "merged"
    for key in ("workout_sessions", "workout_sets", "exercises"):
        if key in expected:
            assert getattr(outcome, key) == expected[key]
    if expected.get("noop"):
        assert outcome.noop is True


def test_mid_install_hook_leaves_live_files_unchanged(tmp_path, monkeypatch):
    """Simulated kill during install keeps journal + db byte-identical."""
    from progression.db import FitnessRepository
    from progression.seed_loader import seed_all_fitness
    from sync_workout_store import read_workout_sync_view

    db_path = str(tmp_path / "profiles" / "default" / "fitness.db")
    journal_path = str(tmp_path / "profiles" / "default" / "data.json")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    os.makedirs(os.path.dirname(journal_path), exist_ok=True)
    with open(journal_path, "w", encoding="utf-8") as handle:
        json.dump({"entries": {}, "todos": {"items": []}, "settings": {}}, handle)

    repo = FitnessRepository(db_path=db_path)
    repo.initialize()
    seed_all_fitness(repo)
    before_db = hashlib.sha256(open(db_path, "rb").read()).hexdigest()
    before_journal = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()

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
        app_data_dir=str(tmp_path),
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

    def _pre_sync_folder(**_kwargs):
        folder = tmp_path / "Safety backups" / "pre-sync-test"
        folder.mkdir(parents=True)
        return str(folder)

    sync_atomic_apply._SYNC_INSTALL_HOOK = "before-install"
    monkeypatch.setattr(safety_backup, "write_pre_sync_safety_backup", _pre_sync_folder)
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
    assert result.reason == "install_failed"
    assert tracker.entries == {}
    assert tracker.sync_state == {}

    assert hashlib.sha256(open(db_path, "rb").read()).hexdigest() == before_db
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before_journal
    for root, _dirs, files in os.walk(tmp_path):
        for name in files:
            assert ".import-" not in name
            assert not name.endswith(".partial")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-oriented db handle test")
def test_locked_fitness_db_refuses_apply_without_write():
    pytest.importorskip("msvcrt")