"""Helpers for pointing pytest at isolated Integral data dirs (#361)."""

from __future__ import annotations

from pathlib import Path

import paths


def point_integral_data_dir(monkeypatch, root: str | Path) -> str:
    """Set ``INTEGRAL_DATA_DIR`` and register it for journal write allowlist."""
    resolved = str(Path(root).resolve())
    monkeypatch.setenv(paths.INTEGRAL_DATA_DIR_ENV, resolved)
    paths.register_pytest_journal_write_root(resolved)
    return resolved