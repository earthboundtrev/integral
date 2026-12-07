"""First sync to a second device (#393).

Two separate INTEGRAL_DATA_DIR trees (not two profiles): empty destination,
destination with unique records, keep-both, pre-sync safety artifacts, and
interrupted install leaves live stores byte-identical.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import backup
import paths
import profiles
import safety_backup
import storage
import sync_atomic_apply
import sync_file_io
import sync_merge
import sync_pane_copy
import vault
from progression.db import FitnessRepository
from progression.fitness_store_io import configure_fitness_vault
from progression.seed_loader import seed_all_fitness
from progression.models import WorkoutSession
from tests.integral_pytest_data import point_integral_data_dir
from tests.test_data_payload_registry_177 import _minimal_v2_payload

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

_PASS = "first-sync-passphrase-12"
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge"


def _minimal_payload(entries: dict | None = None, *, todos: dict | None = None) -> dict:
    payload = _minimal_v2_payload(entries=entries or {})
    if todos is not None:
        payload["todos"] = todos
    payload["settings"]["encryption_enabled"] = True
    return payload


def _tracker_for_journal(journal_path: str, *, passphrase: str, payload: dict) -> SimpleNamespace:
    os.makedirs(os.path.dirname(journal_path), exist_ok=True)
    vault.save_data_file(journal_path, payload, encrypted=True, passphrase=passphrase)
    data = vault.load_data_file(journal_path, passphrase)
    return SimpleNamespace(
        data_path=journal_path,
        app_data_dir=profiles.get_app_dir(),
        entries=data.get("entries") or {},
        todos=data.get("todos") or {"items": []},
        settings=data.get("settings") or {"encryption_enabled": True, "fitness": {}},
        vault_passphrase=passphrase,
        sync_state=data.get("sync_state") or {},
        sync_conflicts=data.get("sync_conflicts") or {},
        milestones=data.get("milestones") or [],
        journal=data.get("journal") or {},
        creative_projects=data.get("creative_projects") or {},
        youtube_history=data.get("youtube_history") or {},
        day_plans=data.get("day_plans") or {},
        practices=data.get("practices") or {},
        program_state=data.get("program_state") or {},
        user_levels=data.get("user_levels") or {},
        categories=data.get("categories") or [],
        sessions=data.get("sessions") or [],
        programs=data.get("programs") or {},
        _journal_load_complete=True,
        _extra_top_level={},
        _fitness_state_dirty=False,
        wait_for_save_idle=lambda: True,
        cancel_pending_save=lambda: None,
    )


def _bind_tracker_payload(tracker: SimpleNamespace) -> None:
    def _payload(**_kwargs):
        return {
            "entries": tracker.entries,
            "todos": tracker.todos,
            "settings": tracker.settings,
            "sync_state": getattr(tracker, "sync_state", {}),
            "sync_conflicts": getattr(tracker, "sync_conflicts", {}),
            "milestones": tracker.milestones,
            "journal": tracker.journal,
            "creative_projects": tracker.creative_projects,
            "youtube_history": tracker.youtube_history,
            "day_plans": tracker.day_plans,
            "practices": tracker.practices,
            "program_state": tracker.program_state,
            "user_levels": tracker.user_levels,
            "categories": tracker.categories,
            "sessions": tracker.sessions,
            "programs": tracker.programs,
        }

    tracker._payload = _payload


def _fresh_device_tree(
    monkeypatch,
    tmp_path: Path,
    name: str,
    *,
    entries: dict | None = None,
    todos: dict | None = None,
) -> tuple[SimpleNamespace, str, str, FitnessRepository]:
    root = tmp_path / name
    point_integral_data_dir(monkeypatch, root)
    profiles.set_active_profile("default")
    profiles.ensure_app_structure()
    journal_path = paths.data_file()
    payload = _minimal_payload(entries, todos=todos)
    tracker = _tracker_for_journal(journal_path, passphrase=_PASS, payload=payload)
    _bind_tracker_payload(tracker)
    db_path = os.path.join(profiles.get_profile_dir(), "fitness.db")
    assert journal_path == os.path.join(profiles.get_app_dir(), storage.DATA_FILE_NAME)
    configure_fitness_vault(encryption_enabled=True, passphrase=_PASS)
    repo = FitnessRepository(db_path=db_path)
    repo.initialize()
    seed_all_fitness(repo)
    tracker.settings["fitness"] = {}
    return tracker, journal_path, db_path, repo


def _incoming_bytes_from_sync_file(path: str, passphrase: str) -> bytes:
    _, incoming_bytes = sync_file_io.read_sync_bundle_file(path, passphrase)
    return incoming_bytes


def _entries_in_pre_sync_local_copy(local_copy: str) -> dict:
    inner_zip = backup._unpack_encrypted_backup(open(local_copy, "rb").read(), _PASS)
    profile_id = profiles.get_active_profile_id() or "default"
    arc = f"profiles/{profile_id}/{storage.DATA_FILE_NAME}"
    with zipfile.ZipFile(io.BytesIO(inner_zip)) as zf:
        staged = zf.read(arc)
    with tempfile.TemporaryDirectory() as staging:
        staged_path = os.path.join(staging, storage.DATA_FILE_NAME)
        with open(staged_path, "wb") as handle:
            handle.write(staged)
        return vault.load_data_file(staged_path, _PASS).get("entries") or {}


def _assert_pre_sync_folder_has_incoming(
    folder: str,
    expected_incoming: bytes,
    *,
    expected_local_entries: dict | None = None,
) -> None:
    assert folder and os.path.isdir(folder)
    local_copy = None
    for name in os.listdir(folder):
        if name.startswith("local-copy"):
            local_copy = os.path.join(folder, name)
            break
    assert local_copy and os.path.isfile(local_copy)
    backup.validate_backup(local_copy, passphrase=_PASS)
    if expected_local_entries is not None:
        assert _entries_in_pre_sync_local_copy(local_copy) == expected_local_entries
    enc_incoming = os.path.join(
        folder, f"incoming-sync-bundle{safety_backup.PRE_SYNC_INCOMING_ENC_SUFFIX}"
    )
    assert os.path.isfile(enc_incoming)
    wrapped = vault.load_data_file(enc_incoming, _PASS)
    raw = base64.b64decode(str(wrapped.get("bundle_b64") or ""))
    assert raw == expected_incoming


@pytest.fixture
def device_a(tmp_path, monkeypatch):
    entries = {
        "2026-12-10": {
            "Emotional Wellbeing": {
                "rating": 8,
                "checklist": {},
                "metrics": {},
                "notes": "from-device-a",
            }
        },
        "2026-12-11": {
            "Body & Presence": {
                "rating": 6,
                "checklist": {},
                "metrics": {},
                "notes": "second-day-a",
            }
        },
    }
    todos = {
        "items": [
            {
                "id": "todo-a-1",
                "text": "Stretch",
                "done": False,
                "work_date": "2026-12-10",
                "category": "Body & Presence",
                "completed_at": "",
            }
        ]
    }
    tracker, journal, db_path, repo = _fresh_device_tree(
        monkeypatch, tmp_path, "integral-device-a", entries=entries, todos=todos
    )
    repo.add_workout_session(WorkoutSession(date="2026-12-10"))
    yield tracker, journal, db_path, repo
    configure_fitness_vault(encryption_enabled=False, passphrase=None)


def test_empty_destination_imports_all_v1_records(device_a, tmp_path, monkeypatch):
    """AC: empty second folder receives every exported day entry, todo, and workout."""
    tracker_a, _journal_a, _db_a, repo_a = device_a
    sync_path = str(tmp_path / "handoff.enc")
    sync_file_io.export_sync_file(sync_path, tracker_a, passphrase=_PASS, repo=repo_a)

    tracker_b, journal_b, db_b, repo_b = _fresh_device_tree(
        monkeypatch, tmp_path, "integral-device-b", entries={}, todos={"items": []}
    )
    before_b = hashlib.sha256(open(journal_b, "rb").read()).hexdigest()

    outcome = sync_file_io.import_sync_file(tracker_b, sync_path, passphrase=_PASS, repo=repo_b)
    assert outcome.result == "merged"
    assert not outcome.noop
    assert outcome.sync_conflicts_new == 0

    reloaded = vault.load_data_file(journal_b, _PASS)
    assert reloaded["entries"]["2026-12-10"]["Emotional Wellbeing"]["notes"] == "from-device-a"
    assert reloaded["entries"]["2026-12-11"]["Body & Presence"]["notes"] == "second-day-a"
    todo_texts = {item["text"] for item in (reloaded.get("todos") or {}).get("items") or []}
    assert "Stretch" in todo_texts
    sessions = repo_b.list_workout_sessions(limit=50)
    assert any(str(s.date) == "2026-12-10" for s in sessions)
    assert hashlib.sha256(open(journal_b, "rb").read()).hexdigest() != before_b

    line = sync_pane_copy.format_import_result_line(outcome)
    assert "changes applied" in line
    assert "conflict" not in line.lower()

    paths.assert_pytest_data_dir_is_temp(os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, ""))


def test_destination_keeps_unique_records_and_keep_both(device_a, tmp_path, monkeypatch):
    """AC: unique local rows stay; source rows merge in; same-day disagreement → keep-both."""
    tracker_a, _journal_a, _db_a, repo_a = device_a
    sync_path = str(tmp_path / "handoff.enc")
    sync_file_io.export_sync_file(sync_path, tracker_a, passphrase=_PASS, repo=repo_a)

    local_entries = {
        "2026-12-12": {
            "Creative/Mental Work": {
                "rating": 5,
                "checklist": {},
                "metrics": {},
                "notes": "only-on-b",
            }
        },
        "2026-12-10": {
            "Emotional Wellbeing": {
                "rating": 3,
                "checklist": {},
                "metrics": {},
                "notes": "b-side disagree",
            }
        },
    }
    local_todos = {
        "items": [
            {
                "id": "todo-b-only",
                "text": "Phone-only task",
                "done": False,
                "work_date": "2026-12-12",
                "category": "Creative/Mental Work",
                "completed_at": "",
            }
        ]
    }
    tracker_b, journal_b, db_b, repo_b = _fresh_device_tree(
        monkeypatch,
        tmp_path,
        "integral-device-b-unique",
        entries=local_entries,
        todos=local_todos,
    )

    outcome = sync_file_io.import_sync_file(tracker_b, sync_path, passphrase=_PASS, repo=repo_b)
    assert outcome.result == "merged"
    assert outcome.sync_conflicts_new >= 1

    data = vault.load_data_file(journal_b, _PASS)
    assert data["entries"]["2026-12-12"]["Creative/Mental Work"]["notes"] == "only-on-b"
    assert data["entries"]["2026-12-11"]["Body & Presence"]["notes"] == "second-day-a"
    todo_texts = {item["text"] for item in data["todos"]["items"]}
    assert "Phone-only task" in todo_texts
    assert "Stretch" in todo_texts

    disputed = data["entries"]["2026-12-10"]["Emotional Wellbeing"]
    assert disputed["notes"] == "b-side disagree"

    review_items = [
        item
        for item in (data.get("sync_conflicts") or {}).get("items") or []
        if str(item.get("status")) == "needs_review"
        and str(item.get("record_key") or "").startswith("day:2026-12-10:")
    ]
    assert len(review_items) == 1
    versions = review_items[0].get("versions") or []
    sources = {str(v.get("source")) for v in versions if isinstance(v, dict)}
    assert sync_merge.INCOMING_SOURCE_LABEL in sources
    assert sync_merge.LOCAL_SOURCE_LABEL in sources
    by_source = {
        str(v.get("source")): (v.get("payload") or {}) for v in versions if isinstance(v, dict)
    }
    assert by_source[sync_merge.LOCAL_SOURCE_LABEL].get("notes") == "b-side disagree"
    assert by_source[sync_merge.INCOMING_SOURCE_LABEL].get("notes") == "from-device-a"

    line = sync_pane_copy.format_import_result_line(outcome)
    assert "kept both" in line


def test_pre_sync_backup_on_disk_before_journal_changes(device_a, tmp_path, monkeypatch):
    """AC: verified pre-sync copy + unchanged incoming bundle exist before live writes."""
    tracker_a, _journal_a, _db_a, repo_a = device_a
    sync_path = str(tmp_path / "handoff.enc")
    sync_file_io.export_sync_file(sync_path, tracker_a, passphrase=_PASS, repo=repo_a)
    incoming_bytes = _incoming_bytes_from_sync_file(sync_path, _PASS)

    tracker_b, journal_b, _db_b, repo_b = _fresh_device_tree(
        monkeypatch,
        tmp_path,
        "integral-device-b-presync",
        entries={
            "2026-12-12": {
                "Creative/Mental Work": {
                    "rating": 4,
                    "checklist": {},
                    "metrics": {},
                    "notes": "presync-local-only",
                }
            }
        },
        todos={"items": []},
    )
    journal_before = open(journal_b, "rb").read()
    entries_before = vault.load_data_file(journal_b, _PASS).get("entries") or {}
    pre_sync_folder = {"path": ""}

    original_write = safety_backup.write_pre_sync_safety_backup

    def _record_pre_sync(**kwargs):
        folder = original_write(**kwargs)
        pre_sync_folder["path"] = folder
        return folder

    monkeypatch.setattr(safety_backup, "write_pre_sync_safety_backup", _record_pre_sync)

    def _install_hook(name: str) -> None:
        if name == "before-install":
            assert pre_sync_folder["path"]
            _assert_pre_sync_folder_has_incoming(
                pre_sync_folder["path"],
                incoming_bytes,
                expected_local_entries=entries_before,
            )
            assert open(journal_b, "rb").read() == journal_before

    monkeypatch.setattr(sync_atomic_apply, "_sync_install_hook", _install_hook)

    outcome = sync_file_io.import_sync_file(tracker_b, sync_path, passphrase=_PASS, repo=repo_b)
    assert outcome.result == "merged"
    _assert_pre_sync_folder_has_incoming(
        pre_sync_folder["path"],
        incoming_bytes,
        expected_local_entries=entries_before,
    )


def test_interrupted_first_sync_leaves_live_files_unchanged(device_a, tmp_path, monkeypatch):
    """AC: kill during install → journal + fitness.db byte-identical (#385)."""
    tracker_a, _journal_a, _db_a, repo_a = device_a
    sync_path = str(tmp_path / "handoff.enc")
    sync_file_io.export_sync_file(sync_path, tracker_a, passphrase=_PASS, repo=repo_a)

    tracker_b, journal_b, db_b, repo_b = _fresh_device_tree(
        monkeypatch, tmp_path, "integral-device-b-kill", entries={}, todos={"items": []}
    )
    before_journal = hashlib.sha256(open(journal_b, "rb").read()).hexdigest()
    before_db = hashlib.sha256(open(db_b, "rb").read()).hexdigest()

    sync_atomic_apply._SYNC_INSTALL_HOOK = "before-install"
    try:
        outcome = sync_file_io.import_sync_file(tracker_b, sync_path, passphrase=_PASS, repo=repo_b)
    finally:
        sync_atomic_apply._SYNC_INSTALL_HOOK = None

    assert outcome.result == "refused"
    assert outcome.reason == "install_failed"
    assert hashlib.sha256(open(journal_b, "rb").read()).hexdigest() == before_journal
    assert hashlib.sha256(open(db_b, "rb").read()).hexdigest() == before_db
    reloaded = vault.load_data_file(journal_b, _PASS)
    assert not reloaded.get("entries")


def test_empty_bundle_first_sync_is_noop(tmp_path, monkeypatch):
    """AC: empty bundle does not change a destination that already has data."""
    case = json.loads((FIXTURE_ROOT / "empty_bundle.json").read_text(encoding="utf-8"))
    entries = case["local"]["entries"]
    tracker, journal_path, db_path, repo = _fresh_device_tree(
        monkeypatch, tmp_path, "integral-empty-bundle", entries=entries
    )
    before = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    inner = sync_file_io.pack_sync_inner_zip(case["incoming_bundle"])
    packed = backup._pack_encrypted_backup(inner, _PASS)
    sync_path = str(tmp_path / "empty.enc")
    open(sync_path, "wb").write(packed)

    outcome = sync_file_io.import_sync_file(tracker, sync_path, passphrase=_PASS, repo=repo)
    assert outcome.result == "merged"
    assert outcome.noop is True
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before


def test_vector_empty_base_first_sync_end_to_end(tmp_path, monkeypatch):
    """Golden vector empty_base_first_sync through encrypted import."""
    case = json.loads((FIXTURE_ROOT / "empty_base_first_sync.json").read_text(encoding="utf-8"))
    tracker, journal_path, db_path, repo = _fresh_device_tree(
        monkeypatch, tmp_path, "integral-vector-empty", entries={}, todos={"items": []}
    )
    inner = sync_file_io.pack_sync_inner_zip(case["incoming_bundle"])
    packed = backup._pack_encrypted_backup(inner, _PASS)
    sync_path = str(tmp_path / "vector.enc")
    Path(sync_path).write_bytes(packed)

    outcome = sync_file_io.import_sync_file(tracker, sync_path, passphrase=_PASS, repo=repo)
    assert outcome.result == "merged"
    data = vault.load_data_file(journal_path, _PASS)
    expected_notes = case["expected"]["entries"]["2026-06-10"]["Body & Presence"]["notes"]
    assert data["entries"]["2026-06-10"]["Body & Presence"]["notes"] == expected_notes