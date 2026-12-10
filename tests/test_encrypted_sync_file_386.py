"""Encrypted sync file export/import (#386)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import backup
import paths
import profiles
import storage
import sync_file_io
import sync_merge
import vault
from progression.db import FitnessRepository
from progression.fitness_store_io import configure_fitness_vault
from progression.seed_loader import seed_all_fitness
from tests.integral_pytest_data import point_integral_data_dir
from tests.test_data_payload_registry_177 import _minimal_v2_payload

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

_PASS = "sync-file-passphrase-12"
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge"


def _minimal_payload(entries: dict | None = None) -> dict:
    payload = _minimal_v2_payload(entries=entries or {})
    payload["settings"]["encryption_enabled"] = True
    return payload


def _tracker_for_paths(journal_path: str, *, passphrase: str, entries: dict | None = None):
    payload = _minimal_payload(entries)
    os.makedirs(os.path.dirname(journal_path), exist_ok=True)
    vault.save_data_file(journal_path, payload, encrypted=True, passphrase=passphrase)
    data = vault.load_data_file(journal_path, passphrase)
    return SimpleNamespace(
        data_path=journal_path,
        app_data_dir=os.path.dirname(os.path.dirname(journal_path)),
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


@pytest.fixture
def vault_on_profile(tmp_path, monkeypatch):
    point_integral_data_dir(monkeypatch, tmp_path / "integral-a")
    profiles.set_active_profile("default")
    journal_path = os.path.join(profiles.get_profile_dir(), storage.DATA_FILE_NAME)
    entries = {
        "2026-12-01": {
            "Emotional Wellbeing": {
                "rating": 7,
                "checklist": {},
                "metrics": {},
                "notes": "canary-export",
            }
        }
    }
    tracker = _tracker_for_paths(journal_path, passphrase=_PASS, entries=entries)
    _bind_tracker_payload(tracker)

    db_path = os.path.join(profiles.get_profile_dir(), "fitness.db")
    configure_fitness_vault(encryption_enabled=True, passphrase=_PASS)
    repo = FitnessRepository(db_path=db_path)
    repo.initialize()
    seed_all_fitness(repo)
    tracker.settings["fitness"] = {}
    yield tracker, journal_path, db_path, repo
    configure_fitness_vault(encryption_enabled=False, passphrase=None)


def test_export_not_plain_zip_or_json(vault_on_profile, tmp_path):
    tracker, _journal, _db, repo = vault_on_profile
    out = str(tmp_path / "device-a.sync.enc")
    sync_file_io.export_sync_file(out, tracker, passphrase=_PASS, repo=repo)
    assert not zipfile.is_zipfile(out)
    with open(out, "rb") as handle:
        head = handle.read(32)
    assert head.startswith(backup.ENCRYPTED_BACKUP_MAGIC)
    with pytest.raises((json.JSONDecodeError, UnicodeDecodeError)):
        json.loads(open(out, encoding="utf-8").read())


def test_wrong_passphrase_changes_nothing(vault_on_profile, tmp_path):
    tracker, journal_path, db_path, repo = vault_on_profile
    out = str(tmp_path / "bundle.enc")
    sync_file_io.export_sync_file(out, tracker, passphrase=_PASS, repo=repo)
    before_journal = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    before_db = hashlib.sha256(open(db_path, "rb").read()).hexdigest()
    tracker.entries["2026-12-02"] = {
        "Emotional Wellbeing": {"rating": 1, "checklist": {}, "metrics": {}, "notes": "local"}
    }
    with pytest.raises(sync_file_io.SyncFileRefused, match="didn't open this sync file"):
        sync_file_io.import_sync_file(tracker, out, passphrase="wrong-passphrase-xx", repo=repo)
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before_journal
    assert hashlib.sha256(open(db_path, "rb").read()).hexdigest() == before_db
    assert "2026-12-02" in tracker.entries


def test_vault_off_refused(vault_on_profile):
    tracker, *_rest = vault_on_profile
    tracker.settings["encryption_enabled"] = False
    with pytest.raises(sync_file_io.SyncFileRefused, match="Data & Security"):
        sync_file_io.assert_sync_vault_ready(tracker)


def test_vault_locked_refused(vault_on_profile):
    tracker, *_rest = vault_on_profile
    tracker.vault_passphrase = None
    with pytest.raises(sync_file_io.SyncFileRefused, match="Unlock the vault"):
        sync_file_io.assert_sync_vault_ready(tracker)


def test_export_sync_file_vault_off_writes_nothing(vault_on_profile, tmp_path):
    """#394: export path refuses before any sync file bytes are written."""
    tracker, journal_path, db_path, repo = vault_on_profile
    dest = tmp_path / "must-not-exist.enc"
    before_journal = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    before_db = hashlib.sha256(open(db_path, "rb").read()).hexdigest()
    tracker.settings["encryption_enabled"] = False
    with pytest.raises(sync_file_io.SyncFileRefused, match="Data & Security") as raised:
        sync_file_io.export_sync_file(str(dest), tracker, passphrase=_PASS, repo=repo)
    assert raised.value.reason == "vault_off"
    assert not dest.exists()
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before_journal
    assert hashlib.sha256(open(db_path, "rb").read()).hexdigest() == before_db


def test_export_sync_file_vault_locked_writes_nothing(vault_on_profile, tmp_path):
    tracker, journal_path, db_path, repo = vault_on_profile
    dest = tmp_path / "locked-no-export.enc"
    tracker.vault_passphrase = None
    with pytest.raises(sync_file_io.SyncFileRefused, match="Unlock the vault") as raised:
        sync_file_io.export_sync_file(str(dest), tracker, passphrase=_PASS, repo=repo)
    assert raised.value.reason == "vault_locked"
    assert not dest.exists()


def test_import_sync_file_vault_off_leaves_journal_unchanged(vault_on_profile, tmp_path):
    tracker, journal_path, db_path, repo = vault_on_profile
    sync_path = str(tmp_path / "good.enc")
    sync_file_io.export_sync_file(sync_path, tracker, passphrase=_PASS, repo=repo)
    before_journal = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    before_db = hashlib.sha256(open(db_path, "rb").read()).hexdigest()
    tracker.settings["encryption_enabled"] = False
    with pytest.raises(sync_file_io.SyncFileRefused, match="Data & Security"):
        sync_file_io.import_sync_file(tracker, sync_path, passphrase=_PASS, repo=repo)
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before_journal
    assert hashlib.sha256(open(db_path, "rb").read()).hexdigest() == before_db


def test_import_sync_file_vault_locked_leaves_journal_unchanged(vault_on_profile, tmp_path):
    tracker, journal_path, db_path, repo = vault_on_profile
    sync_path = str(tmp_path / "good.enc")
    sync_file_io.export_sync_file(sync_path, tracker, passphrase=_PASS, repo=repo)
    before_journal = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    tracker.vault_passphrase = None
    with pytest.raises(sync_file_io.SyncFileRefused, match="Unlock the vault"):
        sync_file_io.import_sync_file(tracker, sync_path, passphrase=_PASS, repo=repo)
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before_journal


def test_two_data_dirs_export_import_merge(tmp_path, monkeypatch, vault_on_profile):
    tracker_a, journal_a, db_a, repo_a = vault_on_profile
    sync_path = str(tmp_path / "handoff.enc")
    sync_file_io.export_sync_file(sync_path, tracker_a, passphrase=_PASS, repo=repo_a)

    dir_b = tmp_path / "integral-b"
    point_integral_data_dir(monkeypatch, dir_b)
    journal_b = os.path.join(profiles.get_profile_dir(), storage.DATA_FILE_NAME)
    db_b = os.path.join(profiles.get_profile_dir(), "fitness.db")
    tracker_b = _tracker_for_paths(journal_b, passphrase=_PASS, entries={})
    _bind_tracker_payload(tracker_b)
    configure_fitness_vault(encryption_enabled=True, passphrase=_PASS)
    repo_b = FitnessRepository(db_path=db_b)
    repo_b.initialize()
    seed_all_fitness(repo_b)
    tracker_b.settings["fitness"] = {}

    outcome = sync_file_io.import_sync_file(tracker_b, sync_path, passphrase=_PASS, repo=repo_b)
    assert outcome.result == "merged"
    notes = tracker_b.entries["2026-12-01"]["Emotional Wellbeing"]["notes"]
    assert notes == "canary-export"

    replay = sync_file_io.import_sync_file(tracker_b, sync_path, passphrase=_PASS, repo=repo_b)
    assert replay.result == "merged"
    assert replay.noop is True

    paths.assert_pytest_data_dir_is_temp(os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, ""))
    assert hashlib.sha256(open(journal_a, "rb").read()).hexdigest()
    assert os.path.isfile(db_b)


def test_rejects_full_backup_container(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"backup_version": backup.BACKUP_VERSION}))
        zf.writestr("config.json", "{}")
    inner = buf.getvalue()
    packed = backup._pack_encrypted_backup(inner, _PASS)
    path = tmp_path / "full.enc"
    path.write_bytes(packed)
    with pytest.raises(sync_file_io.SyncFileRefused, match="full backup"):
        sync_file_io.read_sync_bundle_file(str(path), _PASS)


def test_rejects_empty_and_truncated(tmp_path):
    empty = tmp_path / "empty.enc"
    empty.write_bytes(b"")
    with pytest.raises(sync_file_io.SyncFileRefused):
        sync_file_io.read_sync_bundle_file(str(empty), _PASS)

    case = json.loads((FIXTURE_ROOT / "empty_bundle.json").read_text(encoding="utf-8"))
    inner = sync_file_io.pack_sync_inner_zip(case["incoming_bundle"])
    packed = backup._pack_encrypted_backup(inner, _PASS)
    truncated = packed[: len(packed) // 2]
    bad = tmp_path / "trunc.enc"
    bad.write_bytes(truncated)
    with pytest.raises(sync_file_io.SyncFileRefused):
        sync_file_io.read_sync_bundle_file(str(bad), _PASS)


def test_export_hook_leaves_no_partial_dest(tmp_path, vault_on_profile):
    tracker, journal_path, db_path, repo = vault_on_profile
    dest = tmp_path / "partial.enc"
    before_journal = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    before_db = hashlib.sha256(open(db_path, "rb").read()).hexdigest()
    sync_file_io._SYNC_EXPORT_HOOK = "before-atomic-write"
    try:
        with pytest.raises(OSError, match="sync-export-hook"):
            sync_file_io.export_sync_file(str(dest), tracker, passphrase=_PASS, repo=repo)
    finally:
        sync_file_io._SYNC_EXPORT_HOOK = None
    assert not dest.exists()
    assert hashlib.sha256(open(journal_path, "rb").read()).hexdigest() == before_journal
    assert hashlib.sha256(open(db_path, "rb").read()).hexdigest() == before_db
    for name in os.listdir(tmp_path):
        assert ".partial" not in name


def test_import_with_open_fitness_db(tmp_path, vault_on_profile):
    """Import while SQLite handle is open (Windows CI scenario)."""
    tracker, journal_path, db_path, repo = vault_on_profile
    before = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    _ = repo.list_workout_sessions(limit=5)
    case = json.loads((FIXTURE_ROOT / "one_sided_edit_day_entry.json").read_text(encoding="utf-8"))
    inner = sync_file_io.pack_sync_inner_zip(case["incoming_bundle"])
    packed = backup._pack_encrypted_backup(inner, _PASS)
    path = tmp_path / "merge.enc"
    path.write_bytes(packed)
    outcome = sync_file_io.import_sync_file(tracker, str(path), passphrase=_PASS, repo=repo)
    assert outcome.result == "merged"
    after = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    assert after != before or outcome.noop


def test_inner_zip_has_no_fitness_db_member(vault_on_profile, tmp_path):
    tracker, _journal, _db, repo = vault_on_profile
    out = str(tmp_path / "scope.enc")
    sync_file_io.export_sync_file(out, tracker, passphrase=_PASS, repo=repo)
    inner = backup._unpack_encrypted_backup(open(out, "rb").read(), _PASS)
    with zipfile.ZipFile(io.BytesIO(inner), "r") as zf:
        assert zf.namelist() == [sync_file_io.SYNC_BUNDLE_ZIP_MEMBER]
        payload = json.loads(zf.read(sync_file_io.SYNC_BUNDLE_ZIP_MEMBER))
    assert "settings" not in payload
    assert payload.get("bundle_kind") == sync_merge.BUNDLE_KIND