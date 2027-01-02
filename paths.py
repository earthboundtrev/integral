"""Resolve app paths for development vs PyInstaller frozen builds."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

APP_NAME = "Integral"
APP_SLUG = "Integral"
APP_VERSION = "0.3.11.5.6"

INTEGRAL_DATA_DIR_ENV = "INTEGRAL_DATA_DIR"
INTEGRAL_TEST_BUILD_ENV = "INTEGRAL_TEST_BUILD"
INTEGRAL_PYTEST_ACTIVE_ENV = "INTEGRAL_PYTEST_ACTIVE"
INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV = "INTEGRAL_PYTEST_STANDIN_JOURNAL"

_PYTEST_SESSION_WRITE_ROOTS: set[str] = set()
_PYTEST_EPHEMERAL_WRITE_ROOTS: set[str] = set()


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def ci_test_build_bundled() -> bool:
    """True when this frozen exe was built with the CI test-data marker bundled."""
    if not is_frozen():
        return False
    return os.path.isfile(os.path.join(bundle_dir(), "build", "ci_test_build.marker"))


def uses_test_data_store() -> bool:
    """Alternate data root (CI/pr builds or explicit override) — not production %APPDATA%\\Integral."""
    if os.environ.get(INTEGRAL_DATA_DIR_ENV, "").strip():
        return True
    if _env_flag(INTEGRAL_TEST_BUILD_ENV):
        return True
    return ci_test_build_bundled()


def show_test_build_window_marker() -> bool:
    """Window title should show TEST BUILD when a non-production data folder is active."""
    return uses_test_data_store()


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> str:
    if is_frozen():
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def bundle_root():
    from pathlib import Path

    return Path(bundle_dir())


def app_resource(*parts: str):
    return bundle_root().joinpath(*parts)


def user_data_dir() -> str:
    explicit = os.environ.get(INTEGRAL_DATA_DIR_ENV, "").strip()
    if explicit:
        return os.path.normpath(os.path.expanduser(explicit))

    slug = f"{APP_SLUG}-test" if uses_test_data_store() else APP_SLUG
    if sys.platform == "win32":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        return os.path.join(base, slug)
    return os.path.join(os.path.expanduser("~"), f".{slug.lower()}")


def data_file() -> str:
    """Primary journal path — always under the canonical user data folder (#89)."""
    return os.path.join(user_data_dir(), "data.json")


ASSISTANT_CHATS_FILE_NAME = "assistant_chats.json"


def assistant_chats_path_for_journal(journal_path: str | None = None) -> str:
    """Sidecar chat history path beside the resolved journal storage file (#239)."""
    from vault import journal_storage_path

    journal_path = journal_path or data_file()
    storage = journal_storage_path(journal_path)
    return os.path.join(os.path.dirname(storage) or ".", ASSISTANT_CHATS_FILE_NAME)


def assistant_chats_file() -> str:
    return assistant_chats_path_for_journal(data_file())


def guard_assistant_chats_write_path(path: str) -> None:
    """Refuse writes/exports when the live assistant chat file is a symlink/junction."""
    if os.path.basename(path) != ASSISTANT_CHATS_FILE_NAME:
        return
    if os.path.islink(path):
        raise OSError("Assistant chat storage path cannot be a symbolic link.")
    if sys.platform == "win32":
        is_junction = getattr(os.path, "isjunction", None)
        if is_junction is not None and is_junction(path):
            raise OSError("Assistant chat storage path cannot be a symbolic link.")


def running_under_pytest() -> bool:
    """True when the pytest session has marked the process as a test run (#361)."""
    return _env_flag(INTEGRAL_PYTEST_ACTIVE_ENV)


def _is_path_within_dir(path: str, parent_dir: str) -> bool:
    try:
        parent = os.path.normcase(os.path.realpath(parent_dir))
        target = os.path.normcase(os.path.realpath(path))
    except OSError:
        return False
    if target == parent:
        return True
    return target.startswith(parent + os.sep)


def assert_pytest_data_dir_is_temp(data_dir: str) -> None:
    """Fail fast when pytest is not pointed at a throwaway folder (#361)."""
    if not data_dir.strip():
        raise RuntimeError("INTEGRAL_DATA_DIR must be set during pytest.")
    resolved = os.path.realpath(data_dir)
    temp_root = os.path.realpath(tempfile.gettempdir())
    if _is_path_within_dir(resolved, temp_root):
        return
    raise RuntimeError(
        "INTEGRAL_DATA_DIR must be a throwaway temp directory during pytest."
    )


def _pytest_journal_write_roots() -> list[str]:
    roots: list[str] = []
    data_dir = os.environ.get(INTEGRAL_DATA_DIR_ENV, "").strip()
    if data_dir:
        roots.append(data_dir)
    roots.extend(_PYTEST_SESSION_WRITE_ROOTS)
    roots.extend(_PYTEST_EPHEMERAL_WRITE_ROOTS)
    return roots


def reset_ephemeral_pytest_journal_write_roots() -> None:
    """Clear per-test write roots (avoids unbounded env on Windows)."""
    _PYTEST_EPHEMERAL_WRITE_ROOTS.clear()


def register_pytest_journal_write_root(root: str, *, session: bool = False) -> None:
    """Register a temp root allowed for journal saves during pytest (#361)."""
    if not running_under_pytest():
        return
    root = root.strip()
    if not root:
        return
    try:
        resolved = os.path.realpath(root)
    except OSError:
        return
    temp_root = os.path.realpath(tempfile.gettempdir())
    if not _is_path_within_dir(resolved, temp_root):
        return
    target = _PYTEST_SESSION_WRITE_ROOTS if session else _PYTEST_EPHEMERAL_WRITE_ROOTS
    target.add(resolved)


def is_primary_journal_file(path: str) -> bool:
    """True when ``path`` names the main journal file (``data.json``)."""
    return os.path.basename(path) == "data.json"


def guard_journal_write_path(path: str) -> None:
    """Refuse live journal writes outside pytest temp data when under pytest."""
    if not is_primary_journal_file(path):
        return
    assert_journal_write_allowed_for_pytest(path)


def _is_standin_default_journal_dir(journal_dir: str) -> bool:
    standin_journal = os.environ.get(INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV, "").strip()
    if not standin_journal:
        return False
    try:
        standin_dir = os.path.dirname(os.path.realpath(standin_journal))
        resolved = os.path.realpath(journal_dir)
    except OSError:
        return False
    return _is_path_within_dir(resolved, standin_dir)


def _is_allowed_pytest_journal_dir(journal_dir: str) -> bool:
    if not journal_dir.strip():
        return False
    try:
        resolved = os.path.realpath(journal_dir)
    except OSError:
        return False
    if _is_standin_default_journal_dir(resolved):
        return False
    for root in _pytest_journal_write_roots():
        if _is_path_within_dir(resolved, root):
            return True
    temp_root = os.path.realpath(tempfile.gettempdir())
    return _is_path_within_dir(resolved, temp_root)


def assert_journal_write_allowed_for_pytest(journal_path: str) -> None:
    """Refuse journal writes outside pytest temp data (no I/O on rejection)."""
    if not running_under_pytest():
        return
    allowed_root = os.environ.get(INTEGRAL_DATA_DIR_ENV, "").strip()
    if not allowed_root:
        raise RuntimeError("INTEGRAL_DATA_DIR must be set during pytest.")
    assert_pytest_data_dir_is_temp(allowed_root)
    try:
        resolved_journal = os.path.realpath(journal_path)
    except OSError:
        raise ValueError("Refusing journal write outside isolated test data folder.") from None
    resolved_dir = os.path.dirname(resolved_journal) or "."
    if _is_allowed_pytest_journal_dir(resolved_dir):
        return
    raise ValueError("Refusing journal write outside isolated test data folder.")


def programs_dir() -> str:
    return os.path.join(bundle_dir(), "programs")


def icon_path() -> str | None:
    path = os.path.join(bundle_dir(), "assets", "icon.ico")
    return path if os.path.exists(path) else None


def creative_projects_dir() -> str:
    """On-disk folder for inspiration/manuscript text files (not in data.json)."""
    path = os.path.join(user_data_dir(), "creative")
    os.makedirs(path, exist_ok=True)
    return path


def log_dir() -> str:
    """Directory for integral.log (AppData when frozen, ./data/logs in dev)."""
    if is_frozen():
        path = os.path.join(user_data_dir(), "logs")
    else:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "logs")
    os.makedirs(path, exist_ok=True)
    return path


def app_log_file() -> str:
    return os.path.join(log_dir(), "integral.log")


def ensure_data_file() -> str:
    import user_data_migration

    user_data_migration.run_at_startup()
    path = data_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)

    if os.path.exists(path):
        return path

    if is_frozen():
        portable_next_to_exe = os.path.join(os.path.dirname(sys.executable), "data", "data.json")
        if os.path.exists(portable_next_to_exe):
            # Atomic copy for one-time bootstrap
            from integral_io import atomic_copy_file
            atomic_copy_file(portable_next_to_exe, path)

    return path
