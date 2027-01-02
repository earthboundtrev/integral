"""Vault-on sync import keeps the workout store encrypted (#424)."""

from __future__ import annotations

import gc
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import profiles
import safety_backup
import storage
import sync_atomic_apply
import sync_file_io
import sync_merge
from progression.db import FitnessRepository
from progression.fitness_store_io import (
    clear_all_memory_connections,
    configure_fitness_vault,
    is_encrypted_fitness_envelope,
    is_plain_sqlite_file,
)
from progression.engine import record_performance
from progression.seed_loader import seed_all_fitness
from sync_workout_store import read_workout_sync_view
from tests.test_first_sync_393 import (
    _PASS,
    _bind_tracker_payload,
    _fresh_device_tree,
    _tracker_for_journal,
)
from tests.integral_pytest_data import point_integral_data_dir

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge"


def _plain_sqlite_under(root: str) -> list[str]:
    hits: list[str] = []
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            if is_plain_sqlite_file(path):
                hits.append(path)
    return hits


def _workout_change_merge(repo: FitnessRepository) -> sync_merge.MergeResult:
    case = json.loads(
        (FIXTURE_ROOT / "workout_set_with_custom_exercise.json").read_text(encoding="utf-8")
    )
    local = {**case["local"], **read_workout_sync_view(repo)}
    return sync_merge.merge_sync_bundle(
        local,
        case.get("base_record_hashes") or {},
        {},
        case["incoming_bundle"],
        seed_exercise_ids={ex.id for ex in repo.list_exercises()},
    )


@pytest.fixture(autouse=True)
def _reset_fitness_vault():
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    yield
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    clear_all_memory_connections()
    gc.collect()


def test_vault_on_sync_import_never_writes_plain_fitness(tmp_path, monkeypatch):
    """AC: no plain SQLite under app data during a vault-on workout sync import."""
    app_root = str(tmp_path / "integral-vault-import")
    point_integral_data_dir(monkeypatch, app_root)
    profiles.set_active_profile("default")
    journal_path = os.path.join(profiles.get_profile_dir(), storage.DATA_FILE_NAME)
    payload = {
        "entries": {},
        "todos": {"items": []},
        "settings": {"encryption_enabled": True, "fitness": {}},
        "sync_state": {},
    }
    tracker = _tracker_for_journal(journal_path, passphrase=_PASS, payload=payload)
    _bind_tracker_payload(tracker)
    db_path = os.path.join(profiles.get_profile_dir(), "fitness.db")
    configure_fitness_vault(encryption_enabled=True, passphrase=_PASS)
    repo = FitnessRepository(db_path=db_path)
    repo.initialize()
    seed_all_fitness(repo)
    assert is_encrypted_fitness_envelope(db_path)

    outcome = _workout_change_merge(repo)
    assert outcome.result == "merged"

    plain_exports: list[str] = []

    def _guard_export(source_path: str, dest_path: str, *, passphrase: str | None) -> None:
        plain_exports.append(dest_path)
        raise AssertionError("vault-on sync must not export plain workout SQLite")

    def _pre_sync_folder(**_kwargs):
        folder = tmp_path / "Safety backups" / "pre-sync-424"
        folder.mkdir(parents=True)
        return str(folder)

    monkeypatch.setattr(safety_backup, "write_pre_sync_safety_backup", _pre_sync_folder)

    from progression import fitness_store_io as fsi

    monkeypatch.setattr(fsi, "export_plain_sqlite_copy", _guard_export)

    observations: list[list[str]] = []

    def _hook(name: str) -> None:
        if name == "before-install":
            observations.append(_plain_sqlite_under(app_root))
            assert is_encrypted_fitness_envelope(db_path)
            assert not is_plain_sqlite_file(db_path)

    with patch.object(sync_atomic_apply, "_sync_install_hook", side_effect=_hook):
        result = sync_atomic_apply.atomic_apply_sync_merge(
            tracker,
            outcome,
            json.loads((FIXTURE_ROOT / "workout_set_with_custom_exercise.json").read_text())[
                "incoming_bundle"
            ],
            repo=repo,
        )

    assert result.result == "merged"
    assert not plain_exports
    assert not observations or not any(observations)
    assert is_encrypted_fitness_envelope(db_path)
    assert not _plain_sqlite_under(app_root)


def test_vault_on_mid_install_leaves_live_files_unchanged(tmp_path, monkeypatch):
    """AC: interrupted vault-on install keeps journal + encrypted fitness byte-identical."""
    tracker, journal_path, db_path, repo = _fresh_device_tree(
        monkeypatch, tmp_path, "device-b-kill-424", entries={}, todos={"items": []}
    )
    assert is_encrypted_fitness_envelope(db_path)
    outcome = _workout_change_merge(repo)
    assert outcome.result == "merged"
    before_db = hashlib.sha256(open(db_path, "rb").read()).hexdigest()
    before_journal = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()

    def _pre_sync_folder(**_kwargs):
        folder = tmp_path / "Safety backups" / "pre-sync-kill-424"
        folder.mkdir(parents=True)
        return str(folder)

    monkeypatch.setattr(safety_backup, "write_pre_sync_safety_backup", _pre_sync_folder)

    sync_atomic_apply._SYNC_INSTALL_HOOK = "before-install"
    try:
        result = sync_atomic_apply.atomic_apply_sync_merge(
            tracker,
            outcome,
            json.loads((FIXTURE_ROOT / "workout_set_with_custom_exercise.json").read_text())[
                "incoming_bundle"
            ],
            repo=repo,
        )
    finally:
        sync_atomic_apply._SYNC_INSTALL_HOOK = None

    assert result.result == "refused"
    assert result.reason == "install_failed"
    assert hashlib.sha256(open(db_path, "rb").read()).hexdigest() == before_db
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before_journal
    assert is_encrypted_fitness_envelope(db_path)
    app_root = profiles.get_app_dir()
    assert not _plain_sqlite_under(app_root)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-oriented db handle test")
def test_vault_on_end_to_end_sync_import_stays_encrypted(tmp_path, monkeypatch):
    """Smoke: encrypted sync file import keeps on-disk workout store encrypted."""
    tracker_a, _journal_a, _db_a, repo_a = _fresh_device_tree(
        monkeypatch, tmp_path, "device-a-424", entries={}, todos={"items": []}
    )
    record_performance(
        repo_a,
        "cc1_push_01",
        {"sets": 3, "reps": 50},
        session_id="sync-e2e-424-session",
    )
    sync_path = str(tmp_path / "handoff-424.enc")
    sync_file_io.export_sync_file(sync_path, tracker_a, passphrase=_PASS, repo=repo_a)

    tracker_b, journal_b, db_b, repo_b = _fresh_device_tree(
        monkeypatch,
        tmp_path,
        "device-b-424",
        entries={
            "2026-12-10": {
                "Emotional Wellbeing": {
                    "rating": 5,
                    "checklist": {},
                    "metrics": {},
                    "notes": "local",
                }
            }
        },
    )
    before_db = hashlib.sha256(open(db_b, "rb").read()).hexdigest()
    outcome = sync_file_io.import_sync_file(tracker_b, sync_path, passphrase=_PASS, repo=repo_b)
    assert outcome.result == "merged"
    assert is_encrypted_fitness_envelope(db_b)
    assert not is_plain_sqlite_file(db_b)
    assert hashlib.sha256(open(db_b, "rb").read()).hexdigest() != before_db