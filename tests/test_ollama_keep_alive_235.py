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