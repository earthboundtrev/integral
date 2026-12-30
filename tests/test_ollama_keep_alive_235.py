"""Assistant keep_alive on every chat and session warm-up on first panel visibility (#235)."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch

import httpx
import pytest

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ai_insights import (
    fetch_insight,
    mount_insight_panel,
    notify_assistant_panel_visible,
    reset_assistant_warmup_for_tests,
)
from ollama_client import (
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_HOST,
    DEFAULT_KEEP_ALIVE,
    normalize_assistant_settings,
    reset_ollama_request_gate_for_tests,
)
from ollama_failures import OllamaFailureKind, user_message_for_failure
from tests.conftest import create_tk_root


@pytest.fixture(autouse=True)
def _reset_warmup_gate():
    reset_assistant_warmup_for_tests()
    reset_ollama_request_gate_for_tests()
    yield
    reset_assistant_warmup_for_tests()
    reset_ollama_request_gate_for_tests()


def _sync_ollama_daemon(target, *, name="ollama-worker"):
    target()
    placeholder = threading.Thread(target=lambda: None, daemon=True, name=name)
    return placeholder


def _immediate_after(root):
    def after(_ms, callback):
        callback()
        return "after-id"

    root.after = after  # type: ignore[method-assign]


def test_warmup_passes_keep_alive_from_settings():
    settings = normalize_assistant_settings(
        {"assistant": {"keep_alive": "45m", "model": DEFAULT_MODEL, "host": DEFAULT_OLLAMA_HOST}}
    )
    chat_calls: list[dict] = []

    def _stream(**kwargs):
        chat_calls.append(kwargs)
        yield {"message": {"content": "ok"}}

    client = MagicMock()
    client.chat.side_effect = _stream

    root = create_tk_root()
    _immediate_after(root)
    statuses: list[str] = []

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.get_ollama_client", return_value=client):
            with patch("ai_insights.start_ollama_daemon", side_effect=_sync_ollama_daemon):
                notify_assistant_panel_visible(
                    root,
                    settings=settings,
                    set_status=statuses.append,
                )

    assert statuses == ["Ready."]
    assert len(chat_calls) == 1
    assert chat_calls[0]["keep_alive"] == "45m"
    root.destroy()


def test_five_visibility_signals_start_one_warmup():
    settings = normalize_assistant_settings({"assistant": {}})
    calls = {"n": 0}

    def counting_sync_daemon(target, *, name="ollama-worker"):
        calls["n"] += 1
        target()

    root = create_tk_root()
    _immediate_after(root)

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.start_ollama_daemon", side_effect=counting_sync_daemon):
            with patch("ai_insights.ollama_chat", return_value={"message": {"content": "x"}}):
                for _ in range(5):
                    notify_assistant_panel_visible(root, settings=settings, set_status=lambda _m: None)

    assert calls["n"] == 1
    root.destroy()


def test_no_warmup_when_remote_host_unconfirmed():
    settings = normalize_assistant_settings(
        {
            "assistant": {
                "host": "http://192.168.50.2:11434",
                "model": DEFAULT_MODEL,
                "confirmed_remote_hosts": [],
            }
        }
    )
    calls: list[dict] = []

    def capture_daemon(target, *, name="ollama-worker"):
        calls.append({"name": name})

        def run() -> None:
            target()

        t = threading.Thread(target=run, daemon=True, name=name)
        t.start()
        return t

    root = create_tk_root()
    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.start_ollama_daemon", side_effect=capture_daemon):
            notify_assistant_panel_visible(root, settings=settings, set_status=lambda _m: None)
            root.update()

    assert calls == []
    root.destroy()


def _find_insight_status_label(parent):
    from tkinter import ttk

    def _walk(widget) -> object | None:
        for child in widget.winfo_children():
            if isinstance(child, ttk.Label) and getattr(child, "_status_var", None) is not None:
                return child
            found = _walk(child)
            if found is not None:
                return found
        return None

    return _walk(parent)


def _label_visible_text(label) -> str:
    """What the status label displays (PR #501 / Windows CI pattern)."""
    import tkinter as tk

    try:
        var_name = str(label.cget("textvariable"))
    except tk.TclError:
        var_name = ""
    if var_name:
        try:
            return str(label.getvar(var_name))
        except tk.TclError:
            pass
    try:
        label.update_idletasks()
    except tk.TclError:
        pass
    try:
        text = str(label.cget("text"))
        if text.strip():
            return text
    except tk.TclError:
        pass
    return ""


def _panel_status_text(parent) -> str:
    label = _find_insight_status_label(parent)
    if label is None:
        return ""
    return _label_visible_text(label)


def _assert_visible_panel_status(parent, expected: str) -> None:
    label = _find_insight_status_label(parent)
    assert label is not None, "insight status label missing"
    visible = _label_visible_text(label)
    pinned = getattr(label, "_status_var", None)
    pinned_text = str(pinned.get()) if pinned is not None else ""
    assert visible == expected, (
        f"status label visible text {visible!r} != {expected!r} "
        f"(pinned.get()={pinned_text!r})"
    )


def test_panel_model_list_connect_failure_status_within_five_seconds(monkeypatch):
    """Model list holds the single-flight slot; status must update on list failure, not after warm-up."""
    import ollama_client as oc
    import tkinter as tk
    from tkinter import ttk

    from theme import get_theme

    connect_seconds = 2.0
    monkeypatch.setattr(oc, "OLLAMA_CONNECT_TIMEOUT_SECONDS", connect_seconds)

    client = MagicMock()
    list_started = threading.Event()

    def list_hangs():
        list_started.set()
        time.sleep(connect_seconds + 0.05)
        raise httpx.ConnectTimeout("timeout", request=MagicMock())

    client.list.side_effect = list_hangs

    def _chat_stream(**_kwargs):
        yield {"message": {"content": "x"}}

    client.chat.side_effect = _chat_stream

    root = create_tk_root()
    _immediate_after(root)
    body = ttk.Frame(root)
    body.pack(fill=tk.BOTH, expand=True)
    expected = user_message_for_failure(OllamaFailureKind.NOT_RUNNING, model=DEFAULT_MODEL)

    def model_list_sync_warm_async(target, *, name="ollama-worker"):
        if name == "ollama-model-list":
            target()
            placeholder = threading.Thread(target=lambda: None, daemon=True, name=name)
            return placeholder
        worker = threading.Thread(target=target, daemon=True, name=name)
        worker.start()
        return worker

    started = time.monotonic()
    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.get_ollama_client", return_value=client):
            with patch("ai_insights.start_ollama_daemon", side_effect=model_list_sync_warm_async):
                mount_insight_panel(
                    body,
                    get_theme(False),
                    entries={},
                    categories={},
                    app_settings={
                        "assistant": {
                            "host": DEFAULT_OLLAMA_HOST,
                            "model": DEFAULT_MODEL,
                        }
                    },
                    visibility_warmup="signal",
                )
                body.trigger_visibility_warmup()
                assert list_started.wait(timeout=1.0)

                saw = False
                elapsed = 0.0
                while time.monotonic() - started < 5.5:
                    root.update()
                    time.sleep(0.02)
                    if _panel_status_text(body) == expected:
                        saw = True
                        elapsed = time.monotonic() - started
                        break

    assert saw, f"expected {expected!r}, got visible {_panel_status_text(body)!r}"
    _assert_visible_panel_status(body, expected)
    assert elapsed < 5.5
    assert elapsed < connect_seconds + 1.0
    root.destroy()


def test_model_list_ollama_connection_error_sets_not_running_status():
    import tkinter as tk
    from tkinter import ttk

    from theme import get_theme

    root = create_tk_root()
    _immediate_after(root)
    body = ttk.Frame(root)
    body.pack(fill=tk.BOTH, expand=True)
    expected = user_message_for_failure(OllamaFailureKind.NOT_RUNNING, model=DEFAULT_MODEL)

    client = MagicMock()
    client.list.side_effect = ConnectionError(
        "Failed to connect to Ollama. Please check that Ollama is downloaded, running and accessible."
    )

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.get_ollama_client", return_value=client):
            with patch("ai_insights.start_ollama_daemon", side_effect=_sync_ollama_daemon):
                mount_insight_panel(
                    body,
                    get_theme(False),
                    entries={},
                    categories={},
                    app_settings={"assistant": {"host": DEFAULT_OLLAMA_HOST}},
                )

    _assert_visible_panel_status(body, expected)
    root.destroy()


def test_warmup_ollama_not_running_updates_status_within_five_seconds():
    settings = normalize_assistant_settings({"assistant": {}})
    root = create_tk_root()
    _immediate_after(root)
    statuses: list[str] = []

    client = MagicMock()
    client.chat.side_effect = httpx.ConnectError("refused", request=MagicMock())

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.get_ollama_client", return_value=client):
            started = time.monotonic()
            with patch("ai_insights.start_ollama_daemon", side_effect=_sync_ollama_daemon):
                notify_assistant_panel_visible(root, settings=settings, set_status=statuses.append)

    assert statuses
    assert time.monotonic() - started < 5.5
    assert statuses[0] == user_message_for_failure(OllamaFailureKind.NOT_RUNNING, model=DEFAULT_MODEL)
    root.destroy()


def test_warmup_model_missing_no_auto_pull():
    settings = normalize_assistant_settings({"assistant": {"model": "llama3.2:3b"}})
    root = create_tk_root()
    _immediate_after(root)
    statuses: list[str] = []

    try:
        from ollama import ResponseError
    except ImportError:
        pytest.skip("ollama package not installed")

    client = MagicMock()
    client.chat.side_effect = ResponseError("missing", status_code=404)

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.get_ollama_client", return_value=client):
            with patch("ai_insights.start_ollama_daemon", side_effect=_sync_ollama_daemon):
                notify_assistant_panel_visible(root, settings=settings, set_status=statuses.append)

    assert "ollama pull" in statuses[0]
    assert "llama3.2:3b" in statuses[0]
    root.destroy()


def test_mount_without_signal_has_no_trigger():
    import tkinter as tk
    from tkinter import ttk

    from theme import get_theme

    root = create_tk_root()
    frame = ttk.Frame(root)
    mount_insight_panel(
        frame,
        get_theme(False),
        entries={},
        categories={},
        app_settings={"assistant": {"host": DEFAULT_OLLAMA_HOST}},
    )
    assert not hasattr(frame, "trigger_visibility_warmup")
    root.destroy()


def test_dialog_signal_triggers_at_most_one_warmup():
    from tkinter import ttk

    from theme import get_theme

    root = create_tk_root()
    body = ttk.Frame(root)
    warmup_calls = {"n": 0}

    def counting_sync_daemon(target, *, name="ollama-worker"):
        if name == "ollama-warmup":
            warmup_calls["n"] += 1
        target()

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.ollama_chat", return_value={"message": {"content": "ok"}}):
            with patch("ai_insights.get_ollama_client", return_value=MagicMock()):
                with patch("ai_insights.list_installed_models", return_value=[]):
                    with patch("ai_insights.start_ollama_daemon", side_effect=counting_sync_daemon):
                        mount_insight_panel(
                            body,
                            get_theme(False),
                            entries={},
                            categories={},
                            app_settings={"assistant": {"host": DEFAULT_OLLAMA_HOST}},
                            visibility_warmup="signal",
                        )
                        trigger = body.trigger_visibility_warmup
                        for _ in range(5):
                            trigger()

    assert warmup_calls["n"] == 1
    root.destroy()


def test_warmup_does_not_overwrite_status_while_insight_busy():
    settings = normalize_assistant_settings({"assistant": {}})
    statuses: list[str] = []

    root = create_tk_root()
    _immediate_after(root)

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.ollama_chat", return_value={"message": {"content": "ok"}}):
            with patch("ai_insights.start_ollama_daemon", side_effect=_sync_ollama_daemon):
                notify_assistant_panel_visible(
                    root,
                    settings=settings,
                    set_status=statuses.append,
                    may_update_status=lambda: False,
                )

    assert statuses == []
    root.destroy()


def test_fetch_insight_includes_default_keep_alive():
    client = MagicMock()

    def _stream(**kwargs):
        yield {"message": {"content": "hi"}}

    client.chat.side_effect = _stream

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.get_ollama_client", return_value=client):
            fetch_insight("ctx", model=DEFAULT_MODEL, host=DEFAULT_OLLAMA_HOST)

    assert client.chat.call_args.kwargs["keep_alive"] == DEFAULT_KEEP_ALIVE