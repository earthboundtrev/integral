import json
import os
import tempfile

import pytest

import profiles
import storage


@pytest.fixture
def temp_app(monkeypatch):
    import os

    import paths

    app_dir = os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, "").strip()
    assert app_dir, "INTEGRAL_DATA_DIR must be set by pytest conftest"
    profiles_root = os.path.join(app_dir, "profiles")
    default_dir = os.path.join(profiles_root, "default")
    os.makedirs(default_dir, exist_ok=True)

    config = profiles.default_config()
    config_path = os.path.join(app_dir, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f)

    def profile_dir(profile_id=None):
        pid = profile_id or profiles.get_active_profile_id()
        path = os.path.join(profiles_root, pid)
        os.makedirs(path, exist_ok=True)
        return path

    monkeypatch.setattr(profiles, "get_app_dir", lambda: app_dir)
    monkeypatch.setattr(profiles, "get_profiles_root", lambda: profiles_root)
    monkeypatch.setattr(profiles, "get_config_path", lambda: config_path)
    monkeypatch.setattr(profiles, "get_profile_dir", profile_dir)

    yield {
        "app_dir": app_dir,
        "default_data": os.path.join(default_dir, "data.json"),
        "live_journal": paths.data_file(),
    }


def test_create_and_switch_profiles(temp_app):
    alice = profiles.create_profile("Alice")
    bob = profiles.create_profile("Bob")

    assert alice["id"] == "alice"
    assert bob["id"] == "bob"
    assert len(profiles.list_profiles()) == 3

    profiles.set_active_profile("alice")
    assert profiles.get_active_profile()["name"] == "Alice"


def test_live_journal_path_shared_across_profile_switch(temp_app):
    """Journal file is live ``paths.data_file()`` until per-profile storage ships (#178)."""
    profiles.set_active_profile("default")
    assert os.path.normcase(storage.get_data_path()) == os.path.normcase(temp_app["live_journal"])

    data = storage.load()
    data["entries"]["2026-06-27"] = {
        "Body & Presence": {"rating": 5, "checklist": {}, "metrics": {}, "notes": "default"}
    }
    storage.save(data)

    alice = profiles.create_profile("Alice")
    profiles.set_active_profile(alice["id"])
    assert os.path.normcase(storage.get_data_path()) == os.path.normcase(temp_app["live_journal"])
    reloaded = storage.load()
    assert reloaded["entries"]["2026-06-27"]["Body & Presence"]["rating"] == 5


def test_legacy_root_data_json_not_copied_to_profile_dir(temp_app, monkeypatch):
    """Live journal stays at app root; migration must not duplicate plaintext (#178)."""
    app_dir = temp_app["app_dir"]
    legacy_data = os.path.join(app_dir, "data.json")
    with open(legacy_data, "w", encoding="utf-8") as f:
        json.dump({"categories": storage.get_default_categories(), "entries": {"2026-06-01": {}}}, f)

    profiles.migrate_legacy_layout_if_needed()

    migrated_path = os.path.join(app_dir, "profiles", "default", "data.json")
    assert not os.path.exists(migrated_path)


def test_existing_profile_data_json_copy_left_untouched(temp_app):
    app_dir = temp_app["app_dir"]
    profile_copy = os.path.join(app_dir, "profiles", "default", "data.json")
    os.makedirs(os.path.dirname(profile_copy), exist_ok=True)
    with open(profile_copy, "w", encoding="utf-8") as f:
        json.dump({"entries": {"2099-01-01": {}}}, f)
    before = open(profile_copy, "rb").read()

    profiles.migrate_legacy_layout_if_needed()

    assert open(profile_copy, "rb").read() == before
