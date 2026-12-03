"""Regression tests for #361 — pytest must not overwrite live Integral journal data."""

from __future__ import annotations

import json
import os
from pathlib import Path

import paths
import personal_dev_tracker
import pytest
from vault import save_data_file


def test_pytest_session_uses_throwaway_data_dir() -> None:
    assert paths.running_under_pytest()
    data_dir = os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, "")
    assert data_dir
    paths.assert_pytest_data_dir_is_temp(data_dir)
    assert paths.data_file().startswith(os.path.realpath(data_dir))


def test_data_file_resolves_after_bootstrap_not_import_snapshot() -> None:
    journal = paths.data_file()
    allowed_root = os.environ[paths.INTEGRAL_DATA_DIR_ENV]
    assert paths._is_allowed_pytest_journal_dir(os.path.dirname(journal))
    assert personal_dev_tracker.data_file() == journal


def test_save_refuses_journal_outside_pytest_data_dir() -> None:
    outside = Path(__file__).resolve().parent.parent / "data" / "_361_guard_outside"
    outside.mkdir(parents=True, exist_ok=True)
    journal = outside / "data.json"
    journal.write_text("{}", encoding="utf-8")
    bak = outside / "data.json.bak"
    bak.write_bytes(b"encrypted-bak")
    before_journal = journal.read_bytes()
    before_bak = bak.read_bytes()
    try:
        with pytest.raises(ValueError, match="isolated test data folder"):
            save_data_file(str(journal), {"entries": {}}, encrypted=False, passphrase=None)

        assert journal.read_bytes() == before_journal
        assert bak.read_bytes() == before_bak
    finally:
        journal.unlink(missing_ok=True)
        bak.unlink(missing_ok=True)
        if outside.exists():
            outside.rmdir()


def test_save_refuses_symlink_escape_to_outside_tree(tmp_path: Path) -> None:
    outside = Path(__file__).resolve().parent.parent / "data" / "_361_guard_link"
    outside.mkdir(parents=True, exist_ok=True)
    real_journal = outside / "data.json"
    real_journal.write_text("{}", encoding="utf-8")
    link = tmp_path / "data.json"
    link.symlink_to(real_journal)
    try:
        with pytest.raises(ValueError, match="isolated test data folder"):
            save_data_file(str(link), {"entries": {}}, encrypted=False, passphrase=None)
        assert real_journal.read_text(encoding="utf-8") == "{}"
    finally:
        real_journal.unlink(missing_ok=True)
        if outside.exists():
            outside.rmdir()


def test_save_allows_journal_under_pytest_data_dir() -> None:
    journal = paths.data_file()
    os.makedirs(os.path.dirname(journal), exist_ok=True)
    payload = {"entries": {}, "settings": {"dark_mode": False}}
    save_data_file(journal, payload, encrypted=False, passphrase=None)
    with open(journal, encoding="utf-8") as handle:
        reloaded = json.load(handle)
    assert reloaded["entries"] == {}