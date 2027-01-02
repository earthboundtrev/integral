"""Configure isolated Integral data paths before any application imports (#361)."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import uuid

from paths import INTEGRAL_DATA_DIR_ENV, INTEGRAL_PYTEST_ACTIVE_ENV, assert_pytest_data_dir_is_temp

_SESSION_DATA_DIR: str | None = None


def _nested_session_dir_if_journal_present(data_dir: str) -> str:
    journal = os.path.join(data_dir, "data.json")
    if not os.path.isfile(journal):
        return data_dir
    nested = os.path.join(data_dir, f"pytest-session-{uuid.uuid4().hex[:12]}")
    os.makedirs(nested, exist_ok=True)
    return nested


def _ensure_session_data_dir() -> str:
    global _SESSION_DATA_DIR
    if _SESSION_DATA_DIR is not None:
        return _SESSION_DATA_DIR

    os.environ[INTEGRAL_PYTEST_ACTIVE_ENV] = "1"
    existing = os.environ.get(INTEGRAL_DATA_DIR_ENV, "").strip()
    if existing:
        assert_pytest_data_dir_is_temp(existing)
        session_dir = _nested_session_dir_if_journal_present(os.path.realpath(existing))
        os.environ[INTEGRAL_DATA_DIR_ENV] = session_dir
        _SESSION_DATA_DIR = session_dir
        import paths

        paths.register_pytest_journal_write_root(session_dir, session=True)
        return _SESSION_DATA_DIR

    created = tempfile.mkdtemp(prefix="integral-pytest-data-")
    os.environ[INTEGRAL_DATA_DIR_ENV] = created
    _SESSION_DATA_DIR = created
    atexit.register(lambda: shutil.rmtree(created, ignore_errors=True))
    import paths

    paths.register_pytest_journal_write_root(created, session=True)
    return created


_ensure_session_data_dir()