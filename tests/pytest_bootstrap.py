"""Configure isolated Integral data paths before any application imports (#361).

Imported at the top of ``tests/conftest.py`` so ``INTEGRAL_DATA_DIR`` is set while
pytest collects test modules that import ``personal_dev_tracker``.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

from paths import INTEGRAL_DATA_DIR_ENV, INTEGRAL_PYTEST_ACTIVE_ENV, assert_pytest_data_dir_is_temp

_SESSION_DATA_DIR: str | None = None


def _ensure_session_data_dir() -> str:
    global _SESSION_DATA_DIR
    if _SESSION_DATA_DIR is not None:
        return _SESSION_DATA_DIR

    os.environ[INTEGRAL_PYTEST_ACTIVE_ENV] = "1"
    existing = os.environ.get(INTEGRAL_DATA_DIR_ENV, "").strip()
    if existing:
        assert_pytest_data_dir_is_temp(existing)
        _SESSION_DATA_DIR = existing
        return _SESSION_DATA_DIR

    created = tempfile.mkdtemp(prefix="integral-pytest-data-")
    os.environ[INTEGRAL_DATA_DIR_ENV] = created
    _SESSION_DATA_DIR = created
    from paths import register_pytest_journal_write_root

    register_pytest_journal_write_root(created)
    atexit.register(lambda: shutil.rmtree(created, ignore_errors=True))
    return created


_ensure_session_data_dir()