"""Regression tests for #361 — pytest must not overwrite live Integral journal data."""

from __future__ import annotations

import json
import os
from pathlib import Path

import integral_io
import paths
import personal_dev_tracker
import pytest
import storage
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
    assert personal_dev_tracker.DATA_FILE == journal


def test_save_refuses_journal_on_standin_default_folder() -> None:
    standin_journal = os.environ[paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV]
    journal = Path(standin_journal)
    before_journal = journal.read_bytes()
    bak = journal.with_suffix(".json.bak")
    before_bak = bak.read_bytes() if bak.is_file() else None

    with pytest.raises(ValueError, match="isolated test data folder"):
        save_data_file(str(journal), {"entries": {}}, encrypted=False, passphrase=None)

    assert journal.read_bytes() == before_journal
    if before_bak is not None:
        assert bak.read_bytes() == before_bak


def test_save_refuses_symlink_escape_to_standin_default(tmp_path: Path) -> None:
    standin_journal = Path(os.environ[paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV])
    before = standin_journal.read_text(encoding="utf-8")
    link = tmp_path / "data.json"
    link.symlink_to(standin_journal)
    with pytest.raises(ValueError, match="isolated test data folder"):
        save_data_file(str(link), {"entries": {}}, encrypted=False, passphrase=None)
    assert standin_journal.read_text(encoding="utf-8") == before


def test_save_allows_journal_under_pytest_data_dir() -> None:
    journal = paths.data_file()
    os.makedirs(os.path.dirname(journal), exist_ok=True)
    payload = {"entries": {}, "settings": {"dark_mode": False}}
    save_data_file(journal, payload, encrypted=False, passphrase=None)
    with open(journal, encoding="utf-8") as handle:
        reloaded = json.load(handle)
    assert reloaded["entries"] == {}


def test_integral_io_atomic_json_write_refuses_standin_default() -> None:
    standin_journal = os.environ[paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV]
    with pytest.raises(ValueError, match="isolated test data folder"):
        integral_io._atomic_json_write({"entries": {}}, standin_journal)


def test_storage_save_refuses_standin_default(tmp_path: Path) -> None:
    standin_journal = Path(os.environ[paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV])
    before = standin_journal.read_bytes()
    with pytest.raises(ValueError, match="isolated test data folder"):
        storage.save({"entries": {}}, str(standin_journal))
    assert standin_journal.read_bytes() == before


def test_register_write_root_does_not_append_os_environ() -> None:
    """Regression for Windows env length blow-up (CI run 47013933775)."""
    import tempfile

    before_len = len(os.environ)
    for _ in range(40):
        paths.register_pytest_journal_write_root(tempfile.mkdtemp())
    assert len(os.environ) == before_len