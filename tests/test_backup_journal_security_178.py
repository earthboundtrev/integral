"""Backup/restore hardening regressions for #178 (no layout side effects, merge install)."""

from __future__ import annotations

import gc
import hashlib
import json
import os
import shutil
import stat
import sys

import pytest

import backup
import paths
import profiles
import storage
from progression.db import FitnessRepository, get_fitness_db_path
from progression.models import Exercise
from progression.sessions import create_workout_session
from tests.test_backup import temp_app  # noqa: F401


_BACKUP_SECRET = "twelve-char-pp"
_FORBIDDEN_MARKERS = (
    backup.REPLACE_PENDING_MARKER_BASENAME,
    ".integral-restore-rollback-pending.json",
)


def _md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _walk_artifact_paths(root: str) -> list[str]:
    paths_out: list[str] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            paths_out.append(os.path.join(dirpath, name))
    return paths_out


def _assert_no_stray_backup_artifacts(app_dir: str, *, secret: str) -> None:
    for path in _walk_artifact_paths(app_dir):
        base = os.path.basename(path)
        if base in _FORBIDDEN_MARKERS:
            pytest.fail(f"unexpected marker file: {base}")
        if base.startswith(".integral-backup-"):
            pytest.fail(f"unexpected backup temp file: {base}")
        if base.endswith((".partial", ".import")) or ".import-" in base:
            pytest.fail(f"unexpected import partial: {base}")
        try:
            blob = open(path, "rb").read()
        except OSError:
            continue
        if secret.encode("utf-8") in blob:
            pytest.fail("backup passphrase must not be written under the data folder")


def _strip_profile_layout(app_dir: str) -> None:
    config_path = profiles.get_config_path()
    profiles_root = profiles.get_profiles_root()
    if os.path.isfile(config_path):
        os.remove(config_path)
    if os.path.isdir(profiles_root):
        shutil.rmtree(profiles_root)


def test_export_restore_on_journal_only_layout_skips_config_and_profiles(temp_app, tmp_path):
    app_dir = temp_app["app_dir"]
    _strip_profile_layout(app_dir)
    storage.save(
        {
            **storage.empty_data(),
            "entries": {
                "2099-03-01": {
                    "Body & Presence": {"rating": 5, "checklist": {}, "metrics": {}, "notes": "fresh"},
                }
            },
        }
    )
    config_path = profiles.get_config_path()
    profiles_root = profiles.get_profiles_root()
    assert not os.path.isfile(config_path)
    assert not os.path.isdir(profiles_root)

    zip_path = str(tmp_path / "journal-only.zip")
    backup.export_backup(zip_path)
    assert not os.path.isfile(config_path)
    assert not os.path.isdir(profiles_root)

    backup.import_backup(zip_path, merge_profiles=True)
    assert not os.path.isfile(config_path)
    assert not os.path.isdir(profiles_root)
    assert storage.load()["entries"]["2099-03-01"]["Body & Presence"]["notes"] == "fresh"


def test_encrypted_export_restore_leaves_no_stray_artifacts(temp_app, tmp_path):
    storage.save(storage.empty_data())
    enc_path = str(tmp_path / f"enc{backup.ENCRYPTED_BACKUP_DEFAULT_SUFFIX}")
    backup.export_backup(enc_path, profile_id="default", passphrase=_BACKUP_SECRET)
    _assert_no_stray_backup_artifacts(temp_app["app_dir"], secret=_BACKUP_SECRET)
    backup.import_backup(enc_path, merge_profiles=True, passphrase=_BACKUP_SECRET)
    _assert_no_stray_backup_artifacts(temp_app["app_dir"], secret=_BACKUP_SECRET)


def test_locked_fitness_db_export_does_not_write_zip(temp_app, tmp_path):
    profiles.set_active_profile("default")
    db_path = backup._live_fitness_db_path("default")  # noqa: SLF001
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with open(db_path, "wb") as handle:
        handle.write(b"sqlite format 3\x00")
    zip_path = str(tmp_path / "blocked.zip")

    if sys.platform == "win32":
        import msvcrt

        size = max(os.path.getsize(db_path), 1)
        lock_handle = open(db_path, "r+b")
        try:
            msvcrt.locking(lock_handle.fileno(), msvcrt.LK_NBLCK, size)
            with pytest.raises(ValueError, match="[Ff]itness"):
                backup.export_backup(zip_path, profile_id="default")
            assert not os.path.exists(zip_path)
        finally:
            try:
                msvcrt.locking(lock_handle.fileno(), msvcrt.LK_UNLCK, size)
            except OSError:
                pass
            lock_handle.close()
    else:
        os.chmod(db_path, stat.S_IRUSR | stat.S_IWUSR)
        try:
            os.chmod(db_path, 0)
            with pytest.raises(ValueError, match="[Ff]itness"):
                backup.export_backup(zip_path, profile_id="default")
            assert not os.path.exists(zip_path)
        finally:
            os.chmod(db_path, stat.S_IRUSR | stat.S_IWUSR)


def _seed_default_fitness() -> str:
    db_path = get_fitness_db_path("default")
    repo = FitnessRepository(db_path=db_path)
    repo.initialize()
    ex_id = "cc1_push_01"
    if not repo.get_exercise(ex_id):
        repo.add_exercise(
            Exercise(
                id=ex_id,
                name="Wall Pushup",
                source_book="CC1",
                family="push",
                mastery_criteria={"sets": 1, "reps": 1},
            )
        )
    create_workout_session(repo, "2099-04-01", [{"exercise_id": ex_id, "sets": 1, "reps": 3}])
    del repo
    gc.collect()
    return _md5(db_path)


@pytest.mark.parametrize("merge_profiles", [True, False])
def test_two_profile_restore_fitness_db_md5_matches_live(
    temp_app, tmp_path, merge_profiles: bool
):
    profiles.create_profile("bee")
    profiles.set_active_profile("default")
    expected_md5 = _seed_default_fitness()
    live_db = get_fitness_db_path("default")

    zip_path = str(tmp_path / "with-fitness.zip")
    backup.export_backup(zip_path)

    with open(live_db, "ab") as handle:
        handle.write(b"tamper")
    assert _md5(live_db) != expected_md5

    backup.import_backup(zip_path, merge_profiles=merge_profiles)
    assert _md5(get_fitness_db_path("default")) == expected_md5


def test_validate_backup_rejects_missing_active_profile_id(temp_app, tmp_path):
    import zipfile

    zip_path = tmp_path / "no-active.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            backup.MANIFEST_NAME,
            json.dumps({"backup_version": backup.BACKUP_VERSION, "profiles": ["default"]}),
        )
        zf.writestr("config.json", json.dumps({"profiles": [{"id": "default", "name": "Default"}]}))
        zf.writestr("profiles/default/data.json", json.dumps(storage.empty_data()))
    with pytest.raises(ValueError, match="active_profile_id"):
        backup.validate_backup(str(zip_path))


def test_merge_install_removes_temp_on_replace_failure(temp_app, tmp_path, monkeypatch):
    profiles.set_active_profile("default")
    storage.save(storage.empty_data())
    zip_path = str(tmp_path / "roundtrip.zip")
    backup.export_backup(zip_path, profile_id="default")

    original_replace = os.replace

    def failing_replace(src: str, dest: str, *args, **kwargs):
        if dest == paths.data_file():
            raise PermissionError("test replace blocked")
        return original_replace(src, dest, *args, **kwargs)

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(ValueError, match="Could not replace"):
        backup.import_backup(zip_path, merge_profiles=True)

    app_dir = temp_app["app_dir"]
    leftovers = [
        name
        for name in os.listdir(app_dir)
        if name.startswith("data.json.import-")
    ]
    assert not leftovers