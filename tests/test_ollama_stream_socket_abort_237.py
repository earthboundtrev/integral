"""Real-socket abort for streaming Ollama chat (#237)."""

from __future__ import annotations

import contextlib
import os
import socket
import sys
import threading
import time
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ollama_client import (
    OllamaFirstTokenTimeout,
    abort_ollama_chat_stream,
    get_ollama_client,
    ollama_chat,
    reset_ollama_client_cache,
    reset_ollama_request_gate_for_tests,
)


class _StallChatServer:
    """Minimal loopback HTTP server: accept /api/chat, send headers, stall on body read."""

    def __init__(self) -> None:
        self._listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listen.bind(("127.0.0.1", 0))
        self._listen.listen(8)
        self.port = self._listen.getsockname()[1]
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.disconnect_at: float | None = None
        self.headers_sent_at: float | None = None
        self._thread = threading.Thread(target=self._accept_loop, name="stall-chat-server", daemon=True)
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
                name="stall-chat-conn",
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
            conn.sendall(
                b"HTTP/1.1 200 OK\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"Content-Type: application/x-ndjson\r\n"
                b"\r\n"
            )
            with self._lock:
                self.headers_sent_at = time.monotonic()
            while True:
                data = conn.recv(4096)
                if not data:
                    with self._lock:
                        self.disconnect_at = time.monotonic()
                    return
        except OSError:
            with self._lock:
                if self.disconnect_at is None:
                    self.disconnect_at = time.monotonic()
        finally:
            with contextlib.suppress(OSError):
                conn.close()


def _wait_until(predicate, *, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _live_reader_threads() -> list[threading.Thread]:
    return [
        t
        for t in threading.enumerate()
        if t.name == "ollama-stream-read" and t.is_alive()
    ]


def _fd_count() -> int | None:
    if sys.platform == "win32":
        return None
    try:
        return len(os.listdir("/proc/self/fd"))  # type: ignore[name-defined]
    except OSError:
        return None


@pytest.fixture(autouse=True)
def _ollama_gate_reset():
    reset_ollama_client_cache()
    reset_ollama_request_gate_for_tests()
    yield
    reset_ollama_request_gate_for_tests()
    reset_ollama_client_cache()


def _chat_until_response(
    host: str,
    *,
    cancel_event: threading.Event | None,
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
            cancel_event=cancel_event,
            on_stream_open=on_open,
        )
    except BaseException as exc:  # noqa: BLE001
        error_box["exc"] = exc


def test_stop_and_first_token_timeout_disconnect_stall_server_without_leaks(
    monkeypatch,
):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", 0.15)

    baseline_fds = _fd_count()
    connect_wait_s = 20.0 if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1" else 8.0

    for _ in range(10):
        readers_before = len(_live_reader_threads())
        server = _StallChatServer()
        try:
            handle_box: dict[str, Any] = {}
            error_box: dict[str, BaseException | None] = {"exc": None}
            cancel = threading.Event()
            worker = threading.Thread(
                target=_chat_until_response,
                kwargs={
                    "host": server.base_url,
                    "cancel_event": cancel,
                    "handle_box": handle_box,
                    "error_box": error_box,
                },
                name="chat-worker",
                daemon=True,
            )
            worker.start()
            assert _wait_until(
                lambda: handle_box.get("handle") is not None,
                timeout_s=connect_wait_s,
            )
            assert _wait_until(
                lambda: server.headers_sent_at is not None
                or (
                    handle_box.get("handle") is not None
                    and handle_box["handle"].http_response is not None
                ),
                timeout_s=connect_wait_s,
            )
            assert _wait_until(
                lambda: (
                    handle_box.get("handle") is not None
                    and handle_box["handle"].http_response is not None
                )
                or error_box.get("exc") is not None,
                timeout_s=connect_wait_s,
            )
            if error_box.get("exc") is not None:
                raise AssertionError(f"chat failed before connect: {error_box['exc']!r}")
            handle = handle_box["handle"]
            stop_at = time.monotonic()
            assert abort_ollama_chat_stream(
                handle.stream, handle.stream_client, stream_handle=handle
            )
            assert _wait_until(lambda: server.disconnect_at is not None, timeout_s=2.0)
            assert server.disconnect_at is not None
            assert server.disconnect_at - stop_at < 2.0
            worker.join(timeout=8.0)
            assert not worker.is_alive()
            assert _wait_until(
                lambda: len(_live_reader_threads()) <= readers_before,
                timeout_s=5.0,
            )
            assert len(_live_reader_threads()) == readers_before

            # First-token timeout path (same server pattern)
            server.disconnect_at = None
            handle_box.clear()
            error_box["exc"] = None
            worker2 = threading.Thread(
                target=_chat_until_response,
                kwargs={
                    "host": server.base_url,
                    "cancel_event": None,
                    "handle_box": handle_box,
                    "error_box": error_box,
                },
                daemon=True,
            )
            worker2.start()
            worker2.join(timeout=8.0)
            assert not worker2.is_alive()
            assert isinstance(error_box["exc"], OllamaFirstTokenTimeout)
            assert _wait_until(lambda: server.disconnect_at is not None, timeout_s=2.0)
            assert _wait_until(
                lambda: len(_live_reader_threads()) <= readers_before,
                timeout_s=5.0,
            )
            assert len(_live_reader_threads()) == readers_before
        finally:
            server.close()

    if baseline_fds is not None:
        assert _fd_count() - baseline_fds <= 4