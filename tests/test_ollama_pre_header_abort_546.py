"""Pre-response-header socket teardown for streaming Ollama chat (#546)."""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import time
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ollama_client import (
    OllamaCancelled,
    OllamaConnectionLost,
    OllamaFirstTokenTimeout,
    _ChatStreamHandle,
    _consume_chat_stream,
    _shutdown_response_socket,
    abort_ollama_chat_stream,
    get_ollama_client,
    ollama_chat,
)
import ollama_client as oc
from tests.ollama_socket_abort_test_util import (
    disconnect_wait_seconds,
    drain_ollama_abort_workers,
    fd_count,
    live_reader_threads,
    reset_ollama_gate_and_wait,
    short_first_token_timeout_seconds,
    teardown_ollama_socket_abort_module,
    wait_until,
)
from ollama_client import reset_ollama_request_gate_for_tests


class _PreHeaderStallServer:
    """Loopback HTTP server that reads the request then holds off response headers."""

    def __init__(self) -> None:
        self._listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listen.bind(("127.0.0.1", 0))
        self._listen.listen(8)
        self.port = self._listen.getsockname()[1]
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.request_received_at: float | None = None
        self.disconnect_at: float | None = None
        self._thread = threading.Thread(
            target=self._accept_loop, name="pre-header-server", daemon=True
        )
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self._listen.close()
        self._thread.join(timeout=2.0)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            self._listen.settimeout(0.25)
            try:
                conn, _addr = self._listen.accept()
            except OSError:
                continue
            threading.Thread(
                target=self._handle,
                args=(conn,),
                name="pre-header-conn",
                daemon=True,
            ).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            with self._lock:
                self.request_received_at = time.monotonic()
            conn.settimeout(0.25)
            while not self._stop.is_set():
                try:
                    data = conn.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    with self._lock:
                        if self.disconnect_at is None:
                            self.disconnect_at = time.monotonic()
                    return
                if not data:
                    with self._lock:
                        if self.disconnect_at is None:
                            self.disconnect_at = time.monotonic()
                    return
        except OSError:
            with self._lock:
                if self.disconnect_at is None:
                    self.disconnect_at = time.monotonic()
        finally:
            with contextlib.suppress(OSError):
                conn.close()


@pytest.fixture(autouse=True)
def _ollama_gate_reset():
    reset_ollama_gate_and_wait()
    yield
    teardown_ollama_socket_abort_module()


def _chat_until_error(
    host: str,
    *,
    handle_box: dict[str, Any],
    error_box: dict[str, BaseException | None],
) -> None:
    shared = get_ollama_client(host)

    def on_open(_stream: Any, _client: Any, handle: Any) -> None:
        handle_box["handle"] = handle

    try:
        ollama_chat(
            shared,
            host=host,
            model="test-model",
            messages=[{"role": "user", "content": "hi"}],
            on_stream_open=on_open,
        )
    except BaseException as exc:  # noqa: BLE001
        error_box["exc"] = exc


def test_pre_header_stop_and_timeout_disconnect_within_two_seconds(monkeypatch):
    monkeypatch.setattr(
        oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", short_first_token_timeout_seconds()
    )
    join_budget = max(20.0, short_first_token_timeout_seconds() * 8.0)
    baseline_fds = fd_count()
    iterations = 3 if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1" else 10

    for _ in range(iterations):
        readers_before = len(live_reader_threads())
        server = _PreHeaderStallServer()
        workers: list[threading.Thread] = []
        handle_box: dict[str, Any] = {}
        error_box: dict[str, BaseException | None] = {"exc": None}
        try:
            worker = threading.Thread(
                target=_chat_until_error,
                kwargs={
                    "host": server.base_url,
                    "handle_box": handle_box,
                    "error_box": error_box,
                },
                daemon=True,
                name="ollama-pre-header-chat",
            )
            workers.append(worker)
            worker.start()
            assert wait_until(
                lambda: (
                    handle_box.get("handle") is not None
                    and handle_box["handle"].network_stream is not None
                ),
                timeout_s=join_budget,
            )
            handle = handle_box["handle"]
            assert handle.http_response is None
            stop_at = time.monotonic()
            abort_ollama_chat_stream(
                None, handle.stream_client, stream_handle=handle
            )
            disc_wait = disconnect_wait_seconds()
            assert wait_until(lambda: server.disconnect_at is not None, timeout_s=disc_wait)
            assert server.disconnect_at is not None
            slack_s = 0.5 if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1" else 0.0
            assert server.disconnect_at - stop_at < disc_wait + slack_s
            worker.join(timeout=join_budget)
            assert not worker.is_alive()
            assert wait_until(
                lambda: len(live_reader_threads()) <= readers_before,
                timeout_s=3.0,
            )

            server.disconnect_at = None
            handle_box.clear()
            error_box["exc"] = None
            worker2 = threading.Thread(
                target=_chat_until_error,
                kwargs={
                    "host": server.base_url,
                    "handle_box": handle_box,
                    "error_box": error_box,
                },
                daemon=True,
                name="ollama-pre-header-chat",
            )
            workers.append(worker2)
            worker2.start()
            worker2.join(timeout=join_budget)
            assert isinstance(error_box["exc"], OllamaFirstTokenTimeout)
            assert wait_until(
                lambda: server.disconnect_at is not None,
                timeout_s=disconnect_wait_seconds(),
            )
            drain_ollama_abort_workers(
                workers=workers,
                handle_box=handle_box,
                readers_before=readers_before,
                worker_join_timeout=join_budget,
            )
            assert len(live_reader_threads()) == readers_before
        finally:
            drain_ollama_abort_workers(
                workers=workers,
                handle_box=handle_box,
                readers_before=readers_before,
                worker_join_timeout=join_budget,
            )
            server.close()

    if baseline_fds is not None:
        assert fd_count() - baseline_fds <= 8


def test_abort_attribute_error_closes_dedicated_client(monkeypatch):
    handle = _ChatStreamHandle(stream_client=MagicMock())
    dedicated = MagicMock()
    dedicated._client = MagicMock()
    handle.stream_client = dedicated

    def _boom(_response: Any) -> bool:
        raise AttributeError("simulated httpx change")

    handle.http_response = MagicMock()
    monkeypatch.setattr(oc, "_shutdown_response_socket", _boom)
    assert abort_ollama_chat_stream(None, dedicated, stream_handle=handle) is False
    dedicated._client.close.assert_called_once()


def test_abort_returns_false_when_response_close_fails_no_socket():
    handle = _ChatStreamHandle(stream_client=None)
    response = MagicMock()
    response.extensions = {}
    response.close = MagicMock(side_effect=RuntimeError("close failed"))
    handle.http_response = response
    dedicated = MagicMock()
    dedicated._client = MagicMock()
    dedicated._client.close = MagicMock(return_value=None)
    assert abort_ollama_chat_stream(None, dedicated, stream_handle=handle) is False


def test_abort_returns_false_when_no_socket_and_client_close_fails():
    dedicated = MagicMock()
    dedicated._client = MagicMock()
    dedicated._client.close = MagicMock(side_effect=RuntimeError("nope"))
    assert abort_ollama_chat_stream(None, dedicated) is False


def test_stop_after_headers_connection_loss_is_cancelled():
    cancel = threading.Event()
    cancel.set()
    req = httpx.Request("POST", "http://127.0.0.1/api/chat")

    class _BrokenIter:
        def __iter__(self):
            return self

        def __next__(self):
            raise httpx.ReadError("connection lost", request=req)

    with pytest.raises(OllamaCancelled):
        _consume_chat_stream(
            _BrokenIter(),
            turn_started=time.monotonic(),
            cancel_event=cancel,
        )

    cancel.clear()
    with pytest.raises(OllamaConnectionLost):
        _consume_chat_stream(
            _BrokenIter(),
            turn_started=time.monotonic(),
            cancel_event=None,
        )


def test_shutdown_response_socket_attribute_error_returns_false():
    response = MagicMock()
    type(response).extensions = property(lambda _self: (_ for _ in ()).throw(AttributeError))
    assert _shutdown_response_socket(response) is False


class _OneLineChatServer:
    """Returns a single NDJSON chunk then closes."""

    def __init__(self) -> None:
        self._listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listen.bind(("127.0.0.1", 0))
        self._listen.listen(4)
        self._listen.settimeout(8.0)
        self.port = self._listen.getsockname()[1]
        self.body = (
            b'{"message":{"role":"assistant","content":"follow-ok"},"done":true}\n'
        )
        self._accept_ready = threading.Event()
        self._done = threading.Event()
        threading.Thread(target=self._once, daemon=True).start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _once(self) -> None:
        self._accept_ready.set()
        try:
            conn, _ = self._listen.accept()
        except OSError:
            return
        try:
            conn.settimeout(5.0)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            conn.sendall(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/x-ndjson\r\n"
                b"Content-Length: "
                + str(len(self.body)).encode()
                + b"\r\n"
                b"Connection: close\r\n"
                b"\r\n"
                + self.body
            )
            self._done.set()
        finally:
            with contextlib.suppress(OSError):
                conn.close()
            with contextlib.suppress(OSError):
                self._listen.close()


def test_shared_client_works_after_pre_header_abort(monkeypatch):
    monkeypatch.setattr(
        oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", short_first_token_timeout_seconds()
    )
    join_budget = max(20.0, short_first_token_timeout_seconds() * 8.0)
    stall = _PreHeaderStallServer()
    workers: list[threading.Thread] = []
    handle_box: dict[str, Any] = {}
    error_box: dict[str, BaseException | None] = {"exc": None}
    try:
        worker = threading.Thread(
            target=_chat_until_error,
            kwargs={
                "host": stall.base_url,
                "handle_box": handle_box,
                "error_box": error_box,
            },
            daemon=True,
            name="ollama-pre-header-chat",
        )
        workers.append(worker)
        worker.start()
        assert wait_until(
            lambda: handle_box.get("handle") is not None
            and handle_box["handle"].network_stream is not None,
            timeout_s=join_budget,
        )
        handle = handle_box["handle"]
        abort_ollama_chat_stream(
            None, handle.stream_client, stream_handle=handle
        )
        worker.join(timeout=join_budget)
    finally:
        drain_ollama_abort_workers(
            workers=workers,
            handle_box=handle_box,
            worker_join_timeout=join_budget,
        )
        stall.close()

    from ollama_client import reset_ollama_client_cache

    reset_ollama_gate_and_wait()
    last_exc: BaseException | None = None
    for attempt in range(2):
        quick = _OneLineChatServer()
        try:
            assert wait_until(lambda: quick._accept_ready.is_set(), timeout_s=3.0)
            reset_ollama_client_cache()
            shared = get_ollama_client(quick.base_url)
            out = ollama_chat(
                shared,
                host=quick.base_url,
                model="m",
                messages=[{"role": "user", "content": "x"}],
            )
            assert "follow-ok" in (out.get("message") or {}).get("content", "")
            break
        except (OllamaConnectionLost, OllamaFirstTokenTimeout) as exc:
            last_exc = exc
            if attempt == 1:
                raise
            reset_ollama_request_gate_for_tests()
        finally:
            with contextlib.suppress(OSError):
                quick._listen.close()
    else:
        if last_exc is not None:
            raise last_exc
    teardown_ollama_socket_abort_module()