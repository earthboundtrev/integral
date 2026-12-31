"""Pytest hooks and autouse fixtures for Integral tests."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

from tests import pytest_bootstrap  # noqa: F401 — INTEGRAL_DATA_DIR before app imports (#361)

from tests.tcl_tk_env import ensure_windows_ci_tcl_tk_env, install_tk_constructor_guard

ensure_windows_ci_tcl_tk_env()

import tkinter as tk

install_tk_constructor_guard()
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest


@contextmanager
def patch_streaming_ollama_clients(dedicated: MagicMock) -> Iterator[MagicMock]:
    """Route list/warm-up through a shared mock; streaming chat through *dedicated*."""
    shared = MagicMock(name="shared-ollama-client")
    with patch("ai_insights.get_ollama_client", return_value=shared), patch(
        "ollama_client.create_dedicated_ollama_client", return_value=dedicated
    ):
        yield shared


def create_tk_root(*, withdraw: bool = True) -> tk.Tk:
    """Create a Tk root with Windows CI Tcl/Tk paths applied."""
    last_err: tk.TclError | None = None
    trials = 5 if (sys.platform == "win32" and os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1") else 1
    for _ in range(trials):
        ensure_windows_ci_tcl_tk_env()
        try:
            root = tk.Tk()
            if withdraw:
                root.withdraw()
            return root
        except tk.TclError as exc:
            last_err = exc
            import time

            time.sleep(0.25)
    assert last_err is not None
    raise last_err


def pump_tk(root: tk.Misc, steps: int = 25) -> None:
    """Process pending Tk events (chunked dashboard builds use after_idle)."""
    for _ in range(steps):
        try:
            root.update_idletasks()
            root.update()
        except tk.TclError:
            break


def await_flush_save(
    tracker,
    root: tk.Misc,
    *,
    timeout_s: float = 10.0,
    **save_kwargs,
) -> None:
    """Run ``save_data(flush=True)`` and wait for the background journal write (#97)."""
    import personal_dev_tracker as pdt_mod

    tracker.save_data(flush=True, **save_kwargs)
    assert tracker.wait_for_save_idle(timeout_s=timeout_s), "journal save did not finish"
    tracker._drain_save_completion_queue()
    assert pdt_mod.wait_for_background_saves_idle(timeout_s=timeout_s)
    pump_tk(root, steps=15)


def pump_tk_until(
    root: tk.Misc,
    predicate,
    *,
    timeout_s: float = 1.0,
    step_s: float = 0.01,
) -> bool:
    """Pump Tk until ``predicate()`` is true or ``timeout_s`` elapses.

    Uses short sleeps so ``after(ms)`` callbacks (e.g. focus restore) can run.
    """
    import time

    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            root.update_idletasks()
            root.update()
        except tk.TclError:
            break
        if predicate():
            return True
        time.sleep(step_s)
    try:
        root.update_idletasks()
        root.update()
    except tk.TclError:
        pass
    return bool(predicate())


def join_named_daemon_threads(*, prefix: str = "ollama-", timeout: float = 2.0) -> None:
    """Join background Ollama workers before ``root.destroy()`` (AI Insight tests, #547)."""
    import os
    import threading
    import time

    if os.environ.get("INTEGRAL_WINDOWS_EXE_CI"):
        timeout = max(timeout, 8.0)
    deadline = time.monotonic() + timeout
    for thread in list(threading.enumerate()):
        if thread is threading.current_thread():
            continue
        if not thread.name.startswith(prefix):
            continue
        remaining = max(0.0, deadline - time.monotonic())
        if thread.is_alive() and remaining > 0:
            thread.join(timeout=remaining)


def join_ollama_stream_reader_threads(*, timeout: float = 3.0) -> None:
    """Join ``ollama-stream-read`` daemons so Tk GC cannot fault mid-suite (#546)."""
    import os
    import threading
    import time

    if os.environ.get("INTEGRAL_WINDOWS_EXE_CI"):
        timeout = max(timeout, 8.0)
    deadline = time.monotonic() + timeout
    for thread in list(threading.enumerate()):
        if thread.name != "ollama-stream-read" or not thread.is_alive():
            continue
        remaining = max(0.0, deadline - time.monotonic())
        if remaining > 0:
            thread.join(timeout=remaining)


@pytest.fixture(autouse=True)
def _drain_ollama_reader_threads_after_test() -> Iterator[None]:
    """Drain stray Ollama stream readers between tests (pairs with #547 worker join)."""
    yield
    join_ollama_stream_reader_threads()
    join_named_daemon_threads()
    if os.environ.get("INTEGRAL_WINDOWS_EXE_CI"):
        import gc

        gc.collect()


@pytest.fixture(autouse=True)
def _windows_ci_tcl_tk_env_each_test() -> Iterator[None]:
    """Re-apply Tcl/Tk paths before every test (ttk import runs in-test)."""
    ensure_windows_ci_tcl_tk_env()
    yield
    ensure_windows_ci_tcl_tk_env()


@pytest.fixture(scope="session", autouse=True)
def _register_tempfile_mkdtemp_for_journal_writes() -> Iterator[None]:
    """Register unittest-style mkdtemp folders for journal save allowlist (#361)."""
    import paths

    original_mkdtemp = tempfile.mkdtemp

    def _mkdtemp(*args, **kwargs):
        created = original_mkdtemp(*args, **kwargs)
        paths.register_pytest_journal_write_root(created)
        return created

    tempfile.mkdtemp = _mkdtemp  # type: ignore[method-assign]
    yield
    tempfile.mkdtemp = original_mkdtemp  # type: ignore[method-assign]


@pytest.fixture(scope="session", autouse=True)
def _session_standin_default_home(tmp_path_factory, pytestconfig) -> Iterator[Path]:
    """Fake default HOME/APPDATA with dummy Integral data — must stay untouched (#361)."""
    import paths

    saved_home = os.environ.get("HOME")
    saved_appdata = os.environ.get("APPDATA")
    saved_standin_journal = os.environ.get(paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV)

    standin_home = tmp_path_factory.mktemp("standin-default-home")
    if sys.platform == "win32":
        integral_dir = standin_home / "AppData" / "Roaming" / "Integral"
        os.environ["APPDATA"] = str(standin_home / "AppData" / "Roaming")
    else:
        integral_dir = standin_home / ".integral"
    _seed_stand_in_integral_tree(integral_dir)
    os.environ[paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV] = str(integral_dir / "data.json")
    os.environ["HOME"] = str(standin_home)
    pytestconfig._integral_standin_home = standin_home  # type: ignore[attr-defined]
    pytestconfig._integral_standin_checksums_before = _sha256_tree(standin_home)  # type: ignore[attr-defined]
    yield standin_home

    if saved_home is not None:
        os.environ["HOME"] = saved_home
    else:
        os.environ.pop("HOME", None)
    if saved_appdata is not None:
        os.environ["APPDATA"] = saved_appdata
    else:
        os.environ.pop("APPDATA", None)
    if saved_standin_journal is not None:
        os.environ[paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV] = saved_standin_journal
    else:
        os.environ.pop(paths.INTEGRAL_PYTEST_STANDIN_JOURNAL_ENV, None)


@pytest.fixture(autouse=True)
def _per_test_integral_data_dir(tmp_path, monkeypatch) -> Iterator[None]:
    """Fresh ``INTEGRAL_DATA_DIR`` per test so journal state cannot leak (#361)."""
    import paths
    from tests.integral_pytest_data import point_integral_data_dir

    paths.reset_ephemeral_pytest_journal_write_roots()
    data_root = tmp_path / "integral-data"
    data_root.mkdir(exist_ok=True)
    point_integral_data_dir(monkeypatch, data_root)
    paths.register_pytest_journal_write_root(str(tmp_path))
    yield


@pytest.fixture(autouse=True)
def _reset_fitness_vault_module_state(_per_test_integral_data_dir: None) -> Iterator[None]:
    from progression.fitness_store_io import clear_all_memory_connections, configure_fitness_vault

    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    clear_all_memory_connections()
    yield
    configure_fitness_vault(encryption_enabled=False, passphrase=None)
    clear_all_memory_connections()


@pytest.fixture(autouse=True)
def _drain_background_journal_saves(_per_test_integral_data_dir: None) -> Iterator[None]:
    """Prevent async journal saves from bleeding into the next test (#383 / #134)."""
    yield
    import personal_dev_tracker

    assert personal_dev_tracker.finalize_all_tracker_saves_for_pytest(
        timeout_s=30.0
    ), "background journal save still running after test"


@pytest.fixture(autouse=True)
def _isolated_user_data_home(tmp_path, monkeypatch):
    """Never touch the developer's real home directory during pytest (#89)."""
    import paths

    paths.register_pytest_journal_write_root(str(tmp_path))
    home = tmp_path / "pytest-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    if sys.platform == "win32":
        appdata = tmp_path / "AppData" / "Roaming"
        appdata.mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(appdata))


@pytest.fixture(autouse=True)
def _reset_global_restore_busy_state() -> Iterator[None]:
    """Prevent restore/undo busy counters from leaking across tests (#271)."""
    import backup
    import backup_dialog_ui

    backup._REPLACE_TEST_HOOK = None
    backup._REPLACE_TEST_INSTALL_COUNT = 0
    backup_dialog_ui.reset_restore_operation_depth_for_tests()
    yield
    backup._REPLACE_TEST_HOOK = None
    backup._REPLACE_TEST_INSTALL_COUNT = 0
    backup_dialog_ui.reset_restore_operation_depth_for_tests()
    if getattr(backup_dialog_ui, "_restore_operation_trackers", None):
        backup_dialog_ui._restore_operation_trackers.clear()


@pytest.fixture(autouse=True)
def _stub_tk_messageboxes(request: pytest.FixtureRequest) -> Iterator[None]:
    """Prevent blocking messagebox modals from hanging headless pytest runs."""
    if request.node.get_closest_marker("allow_tk_messagebox"):
        yield
        return

    calls: list[tuple[str, tuple, dict]] = []

    def _record(name: str, *args, **kwargs):
        calls.append((name, args, kwargs))
        return None

    with (
        patch(
            "tkinter.messagebox.showerror",
            side_effect=lambda *a, **k: _record("showerror", *a, **k),
        ),
        patch(
            "tkinter.messagebox.showwarning",
            side_effect=lambda *a, **k: _record("showwarning", *a, **k),
        ),
        patch(
            "tkinter.messagebox.showinfo",
            side_effect=lambda *a, **k: _record("showinfo", *a, **k),
        ),
        patch(
            "tkinter.messagebox.askyesno",
            side_effect=lambda *a, **k: _record("askyesno", *a, **k) or False,
        ),
        patch(
            "tkinter.messagebox.askokcancel",
            side_effect=lambda *a, **k: _record("askokcancel", *a, **k) or False,
        ),
        patch(
            "tkinter.messagebox.askquestion",
            side_effect=lambda *a, **k: _record("askquestion", *a, **k) or "no",
        ),
    ):
        request.node._integral_messagebox_calls = calls  # type: ignore[attr-defined]
        yield


def _sha256_tree(root: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    if not root.exists():
        return digests
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            digests[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


def _seed_stand_in_integral_tree(integral_dir: Path) -> None:
    integral_dir.mkdir(parents=True, exist_ok=True)
    (integral_dir / "config.json").write_text("{}", encoding="utf-8")
    (integral_dir / "data.json").write_text('{"entries":{}}', encoding="utf-8")
    (integral_dir / "data.json.bak").write_bytes(b"fake-bak")
    (integral_dir / "profiles" / "default").mkdir(parents=True, exist_ok=True)
    (integral_dir / "fitness.db").write_bytes(b"SQLite format 3\x00")
    (integral_dir / "logs").mkdir(exist_ok=True)
    (integral_dir / "logs" / "integral.log").write_text("log", encoding="utf-8")
    (integral_dir / "backups").mkdir(exist_ok=True)
    (integral_dir / "backups" / "backup.zip").write_bytes(b"PK\x03\x04")


def _diff_tree_checksums(before: dict[str, str], after: dict[str, str]) -> list[str]:
    changed: list[str] = []
    for key in sorted(set(before) | set(after)):
        b = before.get(key)
        a = after.get(key)
        if b == a:
            continue
        if key not in before:
            changed.append(f"+{key}")
        elif key not in after:
            changed.append(f"-{key}")
        else:
            changed.append(f"~{key}")
    return changed


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    standin = session.config._integral_standin_home  # type: ignore[attr-defined]
    if standin is None:
        return
    before = session.config._integral_standin_checksums_before  # type: ignore[attr-defined]
    after = _sha256_tree(standin)
    changed = _diff_tree_checksums(before, after)
    assert not changed, f"Stand-in default Integral data modified: {changed}"


def pytest_configure(config: pytest.Config) -> None:
    ensure_windows_ci_tcl_tk_env()
    install_tk_constructor_guard()
    import paths

    paths.assert_pytest_data_dir_is_temp(os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, ""))
    config._integral_standin_home = None  # type: ignore[attr-defined]
    config.addinivalue_line(
        "markers",
        "allow_tk_messagebox: do not stub tkinter.messagebox for this test",
    )


@pytest.fixture
def block_non_loopback_sockets(monkeypatch) -> Iterator[None]:
    """Block outbound sockets except the configured loopback Ollama host (#234)."""
    import socket

    from ollama_client import DEFAULT_OLLAMA_HOST, hostname_from_host_url

    allowed = {
        hostname_from_host_url(DEFAULT_OLLAMA_HOST),
        "127.0.0.1",
        "localhost",
        "::1",
    }
    original_connect = socket.socket.connect

    def guarded_connect(self, address, *args, **kwargs):  # type: ignore[no-untyped-def]
        host = address[0] if isinstance(address, tuple) else str(address)
        normalized = host.strip("[]").lower()
        if normalized not in allowed:
            raise OSError(101, "Network blocked by pytest fixture", host)
        return original_connect(self, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    yield


def pytest_sessionstart(session: pytest.Session) -> None:
    ensure_windows_ci_tcl_tk_env()
    install_tk_constructor_guard()
    import paths

    paths.assert_pytest_data_dir_is_temp(os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, ""))


# GitHub Actions windows-latest: Tk focus / clamp geometry differs from dev machines.
# NEEDS-WINDOWS (real machine, INTEGRAL_WINDOWS_EXE_CI unset): docs/WINDOWS_PR_BUILD_CHECKLIST.md
_GHA_WINDOWS_EXE_SKIP_NODEIDS = frozenset(
    {
        "tests/test_workout_pr_117.py::TestExerciseHistoryPerformance::test_heavy_dataset_page_fetch_under_100ms",
        "tests/test_app_shell_128.py::test_theme_toggle_preserves_inline_todo_draft_and_focus",
        "tests/test_journal_ui_131.py::test_journal_escape_from_focused_child_cancels_and_closes",
        "tests/test_journal_ui_99.py::TestJournalWindowLayout::test_header_wraplength_fits_minimum_window_width",
        "tests/test_more_menu_130.py::test_esc_closes_and_returns_focus_to_anchor",
        "tests/test_more_menu_130.py::test_popup_x_clamped_to_root_window",
        "tests/test_more_menu_130.py::test_home_end_move_focus",
    }
)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") != "1" or sys.platform != "win32":
        return
    reason = (
        "Tk focus/layout differs on GitHub Actions windows-latest "
        "(NEEDS-WINDOWS: docs/WINDOWS_PR_BUILD_CHECKLIST.md)"
    )
    skip = pytest.mark.skip(reason=reason)
    for item in items:
        if item.nodeid in _GHA_WINDOWS_EXE_SKIP_NODEIDS:
            item.add_marker(skip)
