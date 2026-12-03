"""Multi-profile backup must not overwrite live journal with placeholders (#178)."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile

import pytest

import backup
import paths
import profiles
import storage
from tests.test_backup import temp_app  # noqa: F401


def _file_md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _seed_live_marker(marker: str) -> None:
    data = storage.load()
    data["entries"]["2099-06-01"] = {
        "Body & Presence": {"rating": 8, "checklist": {}, "metrics": {}, "notes": marker}
    }
    storage.save(data)


def _live_entry_note() -> str:
    return storage.load()["entries"]["2099-06-01"]["Body & Presence"]["notes"]


@pytest.fixture
def default_and_bee(temp_app):
    profiles.create_profile("Bee")
    profiles.set_active_profile("default")
    yield temp_app


def test_export_all_omits_non_active_journal_arc(default_and_bee, tmp_path):
    _seed_live_marker("export-all-marker")
    zip_path = str(tmp_path / "all.zip")
    manifest = backup.export_backup(zip_path)
    assert set(manifest["profiles"]) == {"default", "bee"}
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "profiles/default/data.json" in names
        assert "profiles/bee/data.json" not in names


def test_restore_all_replace_leaves_live_journal_unchanged(default_and_bee, tmp_path):
    _seed_live_marker("before-replace-all")
    live_md5 = _file_md5(paths.data_file())
    zip_path = str(tmp_path / "all.zip")
    backup.export_backup(zip_path)
    backup.import_backup(zip_path, merge_profiles=False, replace_app_state=True)
    assert _file_md5(paths.data_file()) == live_md5
    assert _live_entry_note() == "before-replace-all"


def test_restore_all_merge_leaves_live_journal_unchanged(default_and_bee, tmp_path):
    _seed_live_marker("before-merge-all")
    live_md5 = _file_md5(paths.data_file())
    zip_path = str(tmp_path / "all.zip")
    backup.export_backup(zip_path)
    backup.import_backup(zip_path, merge_profiles=True)
    assert _file_md5(paths.data_file()) == live_md5
    assert _live_entry_note() == "before-merge-all"


def test_bee_only_backup_restore_does_not_touch_live_journal(default_and_bee, tmp_path):
    _seed_live_marker("stay-on-default")
    live_before = open(paths.data_file(), "rb").read()
    stale = os.path.join(profiles.get_profile_dir("bee"), "data.json")
    os.makedirs(os.path.dirname(stale), exist_ok=True)
    with open(stale, "w", encoding="utf-8") as handle:
        json.dump({"stale": True}, handle)
    stale_md5 = _file_md5(stale)

    zip_path = str(tmp_path / "bee-only.zip")
    backup.export_backup(zip_path, profile_id="bee")
    backup.import_backup(zip_path, merge_profiles=True)
    assert open(paths.data_file(), "rb").read() == live_before
    assert _live_entry_note() == "stay-on-default"
    assert _file_md5(stale) == stale_md5


def test_merge_restore_with_wrong_runtime_active_uses_backup_owner(default_and_bee, tmp_path):
    _seed_live_marker("owner-default")
    zip_path = str(tmp_path / "all.zip")
    backup.export_backup(zip_path)
    profiles.set_active_profile("bee")
    _seed_live_marker("bee-wrote-over-live")
    live_before_import = open(paths.data_file(), "rb").read()
    backup.import_backup(zip_path, merge_profiles=True)
    assert open(paths.data_file(), "rb").read() != live_before_import
    assert _live_entry_note() == "owner-default"


def test_legacy_zip_with_inactive_empty_journal_skipped(default_and_bee, tmp_path):
    """Older backups may contain placeholder data.json per profile; skip non-active on import."""
    _seed_live_marker("legacy-skip")
    config = profiles.load_config()
    zip_path = tmp_path / "legacy-multi-data.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("config.json", json.dumps(config))
        zf.writestr(
            backup.MANIFEST_NAME,
            json.dumps(
                {
                    "backup_version": backup.BACKUP_VERSION,
                    "profiles": ["default", "bee"],
                    "active_profile_id": "default",
                    "files": [
                        "profiles/default/data.json",
                        "profiles/bee/data.json",
                    ],
                }
            ),
        )
        live_text = open(paths.data_file(), encoding="utf-8").read()
        zf.writestr("profiles/default/data.json", live_text)
        zf.writestr(
            "profiles/bee/data.json",
            json.dumps(storage.empty_data(), indent=2),
        )
    live_before = open(paths.data_file(), "rb").read()
    backup.import_backup(str(zip_path), merge_profiles=True, replace_app_state=False)
    assert open(paths.data_file(), "rb").read() == live_before
    assert _live_entry_note() == "legacy-skip"