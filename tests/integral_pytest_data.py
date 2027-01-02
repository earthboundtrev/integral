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


def patch_journal_data_file(
    monkeypatch,
    journal_path: str | Path,
    *,
    data_dir_root: str | Path | None = None,
) -> str:
    """Point journal I/O at ``journal_path`` under an isolated data dir (#361)."""
    journal_path = Path(journal_path)
    data_dir = Path(data_dir_root) if data_dir_root is not None else journal_path.parent
    point_integral_data_dir(monkeypatch, data_dir)
    monkeypatch.setattr(paths, "data_file", lambda: str(journal_path))
    return str(journal_path)