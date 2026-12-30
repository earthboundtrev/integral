"""Startup order: workout restore message after sync creates empty live db (#517)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

import personal_dev_tracker
import profiles
from progression.db import get_fitness_db_path
from progression.fitness_store_io import clear_workout_backup_restore_failed_flags
from tests.conftest import create_tk_root
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file

pytest_plugins = ["tests.test_backup"]
pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")


@pytest.fixture
def tk_root():
    root = create_tk_root(withdraw=True)
    yield root
    try:
        root.destroy()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _reset_restore_flags():
    clear_workout_backup_restore_failed_flags()
    yield
    clear_workout_backup_restore_failed_flags()


def test_load_data_shows_failed_restore_after_sync_materializes_live_db(
    tk_root, temp_app, monkeypatch
):
    warnings: list[tuple[str, str]] = []

    def record_warning(title, msg, **kwargs):
        warnings.append((title, msg))

    monkeypatch.setattr(personal_dev_tracker.messagebox, "showwarning", record_warning)
    monkeypatch.setattr(
        "missing_journal_restore_ui.run_missing_journal_restore_if_needed",
        lambda tracker: True,
    )
    monkeypatch.setattr(
        "vault_off_warning_ui.run_vault_off_startup_warning_if_needed",
        lambda tracker: True,
    )

    profiles.set_active_profile("default")
    _seed_data_file(_minimal_v2_payload())
    profile_dir = os.path.dirname(get_fitness_db_path())
    bak_path = Path(profile_dir) / "fitness.db.bak"
    bak_path.write_bytes(b"not-a-sqlite-backup")
    live_path = Path(profile_dir) / "fitness.db"
    assert not live_path.exists()

    personal_dev_tracker.PersonalDevelopmentTracker(tk_root)

    assert live_path.is_file()
    assert bak_path.is_file()
    workout_warnings = [
        msg for title, msg in warnings if title == "Workout store"
    ]
    assert any("could not be restored" in msg.lower() for msg in workout_warnings)