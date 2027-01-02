"""Assistant foundation: timeouts, failure table, single-flight, privacy (#234)."""

from __future__ import annotations

import logging
import socket
import threading
import time
from unittest.mock import MagicMock, patch

import httpx
import pytest

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ollama_client import (
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_HOST,
    OLLAMA_CONNECT_TIMEOUT_SECONDS,
    OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS,
    OLLAMA_TURN_TIMEOUT_SECONDS,
    _consume_chat_stream,
    ollama_chat,
    ollama_request_slot,
    reset_ollama_client_cache,
    reset_ollama_request_gate_for_tests,
    start_ollama_daemon,
)
from tests.conftest import join_ollama_stream_reader_threads, patch_streaming_ollama_clients

_MOCK_STREAM_STOP = threading.Event()
from ollama_failures import (
    OllamaBusyError,
    OllamaConnectionLost,
    OllamaFailureKind,
    OllamaFirstTokenTimeout,
    OllamaTurnTimeout,
    classify_ollama_exception,
    ollama_failure_message,
    user_message_for_failure,
)


def _stopped_blocking_stream():
    """Mock chat stream blocked until ``_MOCK_STREAM_STOP`` (avoids leaked readers)."""
    while not _MOCK_STREAM_STOP.wait(0.02):
        pass
    return
    yield {"message": {"content": "never"}}  # pragma: no cover


@pytest.fixture
def ollama_test_reset():
    _MOCK_STREAM_STOP.clear()
    reset_ollama_client_cache()
    reset_ollama_request_gate_for_tests()
    yield
    _MOCK_STREAM_STOP.set()
    join_ollama_stream_reader_threads(timeout=2.0)
    reset_ollama_request_gate_for_tests()
    reset_ollama_client_cache()


def test_timeout_constants():
    assert OLLAMA_CONNECT_TIMEOUT_SECONDS == 5.0
    assert OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS == 60.0
    assert OLLAMA_TURN_TIMEOUT_SECONDS == 120.0


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (ImportError("ollama"), OllamaFailureKind.PACKAGE_MISSING),
        (httpx.ConnectError("fail", request=MagicMock()), OllamaFailureKind.NOT_RUNNING),
        (httpx.ConnectTimeout("fail", request=MagicMock()), OllamaFailureKind.NOT_RUNNING),
        (OllamaFirstTokenTimeout(), OllamaFailureKind.TIMED_OUT),
        (OllamaTurnTimeout(), OllamaFailureKind.TIMED_OUT),
        (OllamaBusyError(), OllamaFailureKind.BUSY),
        (OllamaConnectionLost(partial_text="partial"), OllamaFailureKind.CONNECTION_LOST),
    ],
)
def test_classify_ollama_exception_types(exc, kind):
    assert classify_ollama_exception(exc) == kind


def test_classify_response_error_404_model():
    try:
        from ollama import ResponseError
    except ImportError:
        pytest.skip("ollama package not installed")
    exc = ResponseError("missing", status_code=404)
    assert classify_ollama_exception(exc) == OllamaFailureKind.MODEL_MISSING
    message = user_message_for_failure(OllamaFailureKind.MODEL_MISSING, model="llama3.2:3b")
    assert "ollama pull" in message
    assert "llama3.2:3b" in message


def test_failure_messages_are_one_line_for_table_cases():
    for kind in (
        OllamaFailureKind.PACKAGE_MISSING,
        OllamaFailureKind.NOT_RUNNING,
        OllamaFailureKind.TIMED_OUT,
        OllamaFailureKind.BUSY,
        OllamaFailureKind.CONNECTION_LOST,
    ):
        line = user_message_for_failure(kind, model=DEFAULT_MODEL)
        assert "\n" not in line


def test_first_token_timeout_on_blocking_stream(monkeypatch):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", 0.05)

    def hang_stream():
        time.sleep(1.0)
        yield {"message": {"content": "late"}}

    with pytest.raises(OllamaFirstTokenTimeout):
        _consume_chat_stream(hang_stream(), turn_started=time.monotonic())


def test_ollama_chat_first_token_timeout_survives_stream_close(monkeypatch, ollama_test_reset):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", 0.05)

    hold = threading.Event()

    def hang_stream():
        hold.wait(5.0)
        yield {"message": {"content": "late"}}

    dedicated = MagicMock()
    dedicated.chat.side_effect = lambda **_kwargs: hang_stream()
    dedicated._client = MagicMock()
    shared = MagicMock()
    shared._client = MagicMock()
    monkeypatch.setattr(oc, "create_dedicated_ollama_client", lambda _host, **_kwargs: dedicated)

    with pytest.raises(OllamaFirstTokenTimeout) as err:
        ollama_chat(
            shared,
            host=DEFAULT_OLLAMA_HOST,
            model="m",
            messages=[{"role": "user", "content": "hi"}],
        )

    assert classify_ollama_exception(err.value) == OllamaFailureKind.TIMED_OUT
    assert user_message_for_failure(OllamaFailureKind.TIMED_OUT, model=DEFAULT_MODEL) == (
        "Timed out waiting for Ollama."
    )
    dedicated._client.close.assert_called()
    shared._client.close.assert_not_called()


def test_ollama_chat_first_token_returns_near_deadline_not_after_join(monkeypatch, ollama_test_reset):
    import ollama_client as oc

    deadline = 2.0
    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", deadline)

    dedicated = MagicMock()
    dedicated.chat.side_effect = lambda **_kwargs: _stopped_blocking_stream()
    dedicated._client = MagicMock()
    shared = MagicMock()
    shared._client = MagicMock()
    oc._client = shared  # type: ignore[attr-defined]
    oc._client_host = DEFAULT_OLLAMA_HOST  # type: ignore[attr-defined]
    monkeypatch.setattr(oc, "create_dedicated_ollama_client", lambda _host, **_kwargs: dedicated)

    started = time.monotonic()
    with pytest.raises(OllamaFirstTokenTimeout):
        ollama_chat(
            shared,
            host=DEFAULT_OLLAMA_HOST,
            model="m",
            messages=[{"role": "user", "content": "hi"}],
        )
    elapsed = time.monotonic() - started

    assert elapsed < deadline + 0.35
    assert oc._client is shared
    dedicated._client.close.assert_called()
    readers = [t for t in threading.enumerate() if t.name == "ollama-stream-read"]
    assert readers and readers[0].is_alive()
    _MOCK_STREAM_STOP.set()
    join_ollama_stream_reader_threads(timeout=2.0)


def test_fetch_insight_first_token_timeout_message_and_deadline(monkeypatch, ollama_test_reset):
    import ollama_client as oc
    from ai_insights import fetch_insight

    deadline = 2.0
    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", deadline)

    dedicated = MagicMock()
    dedicated.chat.side_effect = lambda **_kwargs: _stopped_blocking_stream()
    dedicated._client = MagicMock()

    started = time.monotonic()
    with patch("ai_insights.ollama_installed", return_value=True):
        with patch_streaming_ollama_clients(dedicated):
            with pytest.raises(RuntimeError, match="Timed out waiting for Ollama"):
                fetch_insight("ctx", model=DEFAULT_MODEL, host=DEFAULT_OLLAMA_HOST)
    elapsed = time.monotonic() - started
    assert elapsed < deadline + 0.35


def test_ollama_chat_after_first_token_timeout_recovers_client_cache(monkeypatch, ollama_test_reset):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", 0.05)

    def ok_stream():
        yield {"message": {"content": "recovered"}}

    dedicated_calls = {"n": 0}

    def dedicated_factory(_host: str, **_kwargs):
        dedicated_calls["n"] += 1
        dedicated = MagicMock(name=f"dedicated-{dedicated_calls['n']}")
        dedicated._client = MagicMock()
        if dedicated_calls["n"] == 1:
            dedicated.chat.side_effect = lambda **_kwargs: _stopped_blocking_stream()
        else:
            dedicated.chat.side_effect = lambda **_kwargs: ok_stream()
        return dedicated

    shared = MagicMock()
    shared._client = MagicMock()
    oc._client = shared  # type: ignore[attr-defined]
    oc._client_host = DEFAULT_OLLAMA_HOST  # type: ignore[attr-defined]
    monkeypatch.setattr(oc, "create_dedicated_ollama_client", dedicated_factory)

    with pytest.raises(OllamaFirstTokenTimeout):
        ollama_chat(
            shared,
            host=DEFAULT_OLLAMA_HOST,
            model="m",
            messages=[{"role": "user", "content": "hi"}],
        )

    result = ollama_chat(
        shared,
        host=DEFAULT_OLLAMA_HOST,
        model="m",
        messages=[{"role": "user", "content": "hi"}],
    )
    assert result["message"]["content"] == "recovered"
    assert oc._client is shared


def test_ollama_chat_turn_timeout_survives_generator_close(monkeypatch, ollama_test_reset):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", 30.0)
    monkeypatch.setattr(oc, "OLLAMA_TURN_TIMEOUT_SECONDS", 0.05)

    class BusyStream:
        def __iter__(self):
            return self

        def __next__(self):
            if not hasattr(self, "_sent"):
                self._sent = True
                return {"message": {"content": "tok"}}
            time.sleep(2.0)
            return {"message": {"content": "more"}}

        def close(self):
            raise ValueError("generator already executing")

    dedicated = MagicMock()
    dedicated.chat.side_effect = lambda **_kwargs: BusyStream()
    dedicated._client = MagicMock()
    shared = MagicMock()
    monkeypatch.setattr(oc, "create_dedicated_ollama_client", lambda _host, **_kwargs: dedicated)

    with pytest.raises(OllamaTurnTimeout) as err:
        ollama_chat(
            shared,
            host=DEFAULT_OLLAMA_HOST,
            model="m",
            messages=[{"role": "user", "content": "hi"}],
        )

    dedicated._client.close.assert_called()

    assert classify_ollama_exception(err.value) == OllamaFailureKind.TIMED_OUT
    wrapped = ollama_failure_message(err.value, model=DEFAULT_MODEL)
    assert wrapped == "Timed out waiting for Ollama."


def test_turn_timeout_on_blocking_stream(monkeypatch):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", 30.0)
    monkeypatch.setattr(oc, "OLLAMA_TURN_TIMEOUT_SECONDS", 0.05)

    def slow_stream():
        yield {"message": {"content": "tok"}}
        time.sleep(1.0)
        yield {"message": {"content": "more"}}

    with pytest.raises(OllamaTurnTimeout):
        _consume_chat_stream(slow_stream(), turn_started=time.monotonic())


def test_connection_lost_keeps_partial_text():
    def stream():
        yield {"message": {"content": "Hello"}}
        raise httpx.ReadError("gone", request=MagicMock())

    with pytest.raises(OllamaConnectionLost) as err:
        _consume_chat_stream(stream(), turn_started=time.monotonic())
    assert err.value.partial_text == "Hello"
    ui = ollama_failure_message(err.value, model=DEFAULT_MODEL)
    assert "Hello" in ui
    assert "Connection to Ollama lost" in ui


def test_connect_on_first_stream_chunk_maps_not_running(ollama_test_reset):
    def stream():
        raise httpx.ConnectError("refused", request=MagicMock())
        yield  # pragma: no cover

    with pytest.raises(httpx.ConnectError):
        _consume_chat_stream(stream(), turn_started=time.monotonic())

    with pytest.raises(RuntimeError, match="Ollama is not running"):
        from ai_insights import fetch_insight

        dedicated = MagicMock()
        dedicated.chat.side_effect = lambda **_kwargs: stream()
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(dedicated):
                fetch_insight("ctx", model=DEFAULT_MODEL, host=DEFAULT_OLLAMA_HOST)


def test_connect_failure_surfaces_quickly(ollama_test_reset, monkeypatch):
    import ollama_client as oc

    dedicated = MagicMock()
    dedicated.chat.side_effect = httpx.ConnectError("refused", request=MagicMock())
    monkeypatch.setattr(oc, "create_dedicated_ollama_client", lambda _host, **_kwargs: dedicated)
    with pytest.raises(httpx.ConnectError):
        ollama_chat(
            MagicMock(),
            host=DEFAULT_OLLAMA_HOST,
            model="m",
            messages=[{"role": "user", "content": "hi"}],
        )
    dedicated.chat.assert_called_once()


def test_single_flight_second_nonblocking_raises_busy(ollama_test_reset):
    with ollama_request_slot():
        with pytest.raises(OllamaBusyError):
            with ollama_request_slot(blocking=False):
                pass


def test_single_flight_serializes_two_callers(ollama_test_reset):
    order: list[int] = []
    barrier = threading.Barrier(2, timeout=5)

    def first():
        with ollama_request_slot():
            order.append(1)
            barrier.wait()
            time.sleep(0.05)
            order.append(2)

    def second():
        barrier.wait()
        with ollama_request_slot():
            order.append(3)

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert order == [1, 2, 3]


def test_ollama_workers_are_daemon():
    thread = start_ollama_daemon(lambda: None)
    assert thread.daemon is True


def test_mid_request_worker_is_daemon_and_join_returns():
    from tests.conftest import create_tk_root

    started = threading.Event()
    finished = threading.Event()

    def worker() -> None:
        started.set()
        time.sleep(5)
        finished.set()

    root = create_tk_root()
    thread = start_ollama_daemon(worker)
    assert thread.daemon is True
    started.wait(timeout=2.0)
    root.destroy()
    thread.join(timeout=2.0)
    assert not finished.is_set()


def test_fetch_insight_maps_connect_error_without_string_matching(ollama_test_reset, monkeypatch):
    from ai_insights import fetch_insight

    monkeypatch.setattr("ai_insights.ollama_installed", lambda: True)
    client = MagicMock()
    client.chat.side_effect = httpx.ConnectError("x", request=MagicMock())
    monkeypatch.setattr("ai_insights.get_ollama_client", lambda _host: client)

    with pytest.raises(RuntimeError, match="Ollama is not running"):
        fetch_insight("ctx", model=DEFAULT_MODEL, host=DEFAULT_OLLAMA_HOST)


def test_run_insight_async_reports_error_without_nameerror():
    from ai_insights import run_insight_async
    from tests.conftest import create_tk_root, pump_tk_until
    from tk_worker import close_bridge, get_bridge

    root = create_tk_root()

    get_bridge(root)
    errors: list[str] = []

    def boom(*_args, **_kwargs):
        raise RuntimeError("No recent data to analyze. Log a few days first.")

    def _inline_daemon(target, *, name=""):
        target()
        return threading.Thread(name=name)

    with patch("ai_insights.collect_recent_context", return_value="ctx"):
        with patch("ai_insights.fetch_insight", side_effect=boom):
            with patch("ai_insights.start_ollama_daemon", side_effect=_inline_daemon):
                run_insight_async(
                    root,
                    entries={},
                    categories={},
                    journal_data=None,
                    fitness_settings=None,
                    days=7,
                    kind="weekly_review",
                    model=DEFAULT_MODEL,
                    on_success=lambda _t: None,
                    on_error=errors.append,
                )

    assert pump_tk_until(root, lambda: bool(errors), timeout_s=2.0)
    assert errors == ["No recent data to analyze. Log a few days first."]
    close_bridge(root)
    root.destroy()


def test_assistant_path_does_not_log_journal_text_at_info(caplog, block_non_loopback_sockets):
    secret = "UNIQUE-JOURNAL-SECRET-234XYZZY"
    caplog.set_level(logging.INFO)
    from ai_insights import build_chat_messages, collect_recent_context, fetch_insight

    entries = {
        "2026-01-01": {
            "Body & Presence": {
                "rating": 8,
                "notes": secret,
                "checklist": {},
                "metrics": {},
            }
        }
    }
    categories = {"Body & Presence": {"checklist": [], "metrics": []}}
    journal_data = {
        "entries": [
            {
                "id": "j",
                "entry_date": "2026-01-01",
                "title": "Reflect",
                "body": secret,
                "written_at": "2026-01-01T12:00:00",
            }
        ]
    }
    ctx = collect_recent_context(entries, categories, journal_data=journal_data, days=7)
    build_chat_messages(ctx, kind="weekly_review", days=7)

    client = MagicMock()

    def _stream(*_args, **_kwargs):
        def gen():
            yield {"message": {"content": "ok"}}

        return gen()

    client.chat.side_effect = _stream
    with patch("ai_insights.ollama_installed", return_value=True):
        with patch_streaming_ollama_clients(client):
            fetch_insight(ctx, model=DEFAULT_MODEL, host=DEFAULT_OLLAMA_HOST)

    combined = " ".join(rec.getMessage() for rec in caplog.records if rec.levelno >= logging.INFO)
    assert secret not in combined


def test_personal_dev_tracker_imports_without_httpx():
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    script = """
import builtins
_real = builtins.__import__
def _guard(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "httpx" or (fromlist and "httpx" in fromlist):
        raise ImportError("simulated missing httpx")
    return _real(name, globals, locals, fromlist, level)
builtins.__import__ = _guard
import personal_dev_tracker
print("ok")
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "ok" in completed.stdout


def test_block_non_loopback_fixture_blocks_remote(block_non_loopback_sockets):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OSError, match="Network blocked"):
            sock.connect(("203.0.113.10", 11434))
    finally:
        sock.close()