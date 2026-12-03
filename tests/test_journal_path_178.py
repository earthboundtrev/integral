"""Regression: backup and storage use live ``paths.data_file()``, not profile copies (#178)."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile

import backup
import paths
import profiles
import storage
from tests.test_backup import temp_app  # noqa: F401


def _md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_export_import_uses_live_journal_not_profile_copy(temp_app, tmp_path):
    app_dir = temp_app["app_dir"]
    stale_copy = os.path.join(app_dir, "profiles", "default", "data.json")
    os.makedirs(os.path.dirname(stale_copy), exist_ok=True)
    with open(stale_copy, "w", encoding="utf-8") as handle:
        json.dump({"entries": {"1900-01-01": {"marker": "stale"}}, "categories": {}}, handle)
    stale_md5_before = _md5(stale_copy)

    live = paths.data_file()
    profiles.set_active_profile("default")
    data = storage.load()
    data["entries"]["2026-12-03"] = {
        "Body & Presence": {"rating": 7, "checklist": {}, "metrics": {}, "notes": "live entry"}
    }
    storage.save(data)

    zip_path = str(tmp_path / "live-journal.zip")
    backup.export_backup(zip_path, profile_id="default")
    with zipfile.ZipFile(zip_path) as zf:
        archived = json.loads(zf.read("profiles/default/data.json"))
    assert archived["entries"]["2026-12-03"]["Body & Presence"]["notes"] == "live entry"
    assert "1900-01-01" not in archived.get("entries", {})

    storage.save(storage.empty_data())
    backup.import_backup(zip_path, merge_profiles=True)
    restored = storage.load()
    assert restored["entries"]["2026-12-03"]["Body & Presence"]["notes"] == "live entry"
    assert _md5(stale_copy) == stale_md5_before


def test_storage_get_data_path_is_live_journal(temp_app):
    assert os.path.normcase(storage.get_data_path()) == os.path.normcase(paths.data_file())


def test_profile_journal_path_matches_live_journal(temp_app):
    import profile_journal_sync

    assert os.path.normcase(profile_journal_sync.active_profile_journal_path()) == os.path.normcase(
        paths.data_file()
    )