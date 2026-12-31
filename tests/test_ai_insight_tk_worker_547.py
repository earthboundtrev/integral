"""AI Insight worker threads must not touch Tk off the main thread (#547)."""

from __future__ import annotations

import os
import threading
import time
from unittest.mock import patch

import pytest
import tkinter as tk
from tkinter import ttk

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ai_insights import (
    mount_insight_panel,
    notify_assistant_panel_visible,
    reset_assistant_warmup_for_tests,
)
from ollama_client import DEFAULT_OLLAMA_HOST, normalize_assistant_settings
from tests.conftest import (
    create_tk_root,
    join_named_daemon_threads,
    pump_tk_until,
)
from theme import get_theme
from tk_worker import close_bridge, get_bridge, post_to_ui


@pytest.fixture(autouse=True)
def _reset_warmup() -> None:
    reset_assistant_warmup_for_tests()
    yield
    reset_assistant_warmup_for_tests()


def _guard_root_after(root: tk.Misc) -> list[str]:
    violations: list[str] = []
    main = threading.main_thread()
    original_after = root.after

    def guarded_after(ms, func=None, *args):  # noqa: ANN001
        if threading.current_thread() is not main:
            violations.append(threading.current_thread().name)
        return original_after(ms, func, *args)

    root.after = guarded_after  # type: ignore[method-assign]
    return violations


def test_warmup_worker_never_calls_tk_after():
    settings = normalize_assistant_settings({"assistant": {"host": DEFAULT_OLLAMA_HOST}})
    root = create_tk_root()
    get_bridge(root)
    violations = _guard_root_after(root)
    statuses: list[str] = []
    release = threading.Event()
    wait_s = 5.0 if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1" else 2.0
    pump_s = 6.0 if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1" else 2.0

    def slow_ollama_chat(*_args, **_kwargs):
        assert release.wait(timeout=wait_s)
        return {"message": {"content": "ok"}}

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.ollama_chat", side_effect=slow_ollama_chat):
            with patch("ai_insights.start_ollama_daemon") as start_mock:

                def start_bg(target, *, name="ollama-worker"):
                    thread = threading.Thread(target=target, daemon=True, name=name)
                    thread.start()
                    return thread

                start_mock.side_effect = start_bg
                notify_assistant_panel_visible(root, settings=settings, set_status=statuses.append)
                time.sleep(0.05)
                release.set()
                assert pump_tk_until(root, lambda: bool(statuses), timeout_s=pump_s)

    join_named_daemon_threads()
    assert not violations, f"worker invoked Tk after: {violations}"
    close_bridge(root)
    root.destroy()


def test_model_list_worker_never_calls_tk_after_while_blocked():
    block = threading.Event()
    root = create_tk_root()
    get_bridge(root)
    violations = _guard_root_after(root)

    def slow_list(*_args, **_kwargs):
        assert block.wait(timeout=2.0)
        return ["llama3.2:3b"]

    frame = ttk.Frame(root)
    frame.pack()
    root.update()

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.list_installed_models", side_effect=slow_list):
            mount_insight_panel(
                frame,
                get_theme(False),
                entries={},
                categories={},
                app_settings={"assistant": {"host": DEFAULT_OLLAMA_HOST}},
            )
            time.sleep(0.05)
            block.set()
            join_named_daemon_threads()

    pump_tk_until(root, lambda: True, timeout_s=0.5)
    assert not violations, f"model-list worker invoked Tk after: {violations}"
    close_bridge(root)
    join_named_daemon_threads()
    root.destroy()


def test_destroy_root_while_workers_blocked_is_silent():
    block = threading.Event()
    root = create_tk_root()
    get_bridge(root)
    thread_errors: list[BaseException] = []

    def slow_list(*_args, **_kwargs):
        try:
            assert block.wait(timeout=3.0)
        except BaseException as exc:  # noqa: BLE001
            thread_errors.append(exc)
        return []

    frame = ttk.Frame(root)
    frame.pack()
    root.update()

    warmup_release = threading.Event()

    def slow_ollama_chat(*_args, **_kwargs):
        assert warmup_release.wait(timeout=3.0)
        return {"message": {"content": "ok"}}

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.ollama_chat", side_effect=slow_ollama_chat):
            with patch("ai_insights.list_installed_models", side_effect=slow_list):
                mount_insight_panel(
                    frame,
                    get_theme(False),
                    entries={},
                    categories={},
                    app_settings={"assistant": {"host": DEFAULT_OLLAMA_HOST}},
                    visibility_warmup="signal",
                )
                trigger = getattr(frame, "trigger_visibility_warmup", None)
                if callable(trigger):
                    trigger()
                time.sleep(0.08)
                close_bridge(root)
                try:
                    root.destroy()
                except tk.TclError:
                    pass
                block.set()
                warmup_release.set()

    join_named_daemon_threads(timeout=3.0)
    assert not thread_errors


def test_late_ui_posts_after_destroy_are_dropped():
    root = create_tk_root()
    get_bridge(root)
    hits: list[str] = []

    frame = ttk.Frame(root)
    frame.pack()
    root.update()

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.list_installed_models", return_value=[]):
            mount_insight_panel(
                frame,
                get_theme(False),
                entries={},
                categories={},
                app_settings={"assistant": {"host": DEFAULT_OLLAMA_HOST}},
            )

    join_named_daemon_threads()
    close_bridge(root)
    root.destroy()
    post_to_ui(root, lambda: hits.append("late"))
    assert hits == []