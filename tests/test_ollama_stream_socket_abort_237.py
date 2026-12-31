"""Real-socket abort for streaming Ollama chat (#237)."""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ollama_client import (
    OllamaFirstTokenTimeout,
    _ChatStreamHandle,
    _capture_http_response,
    abort_ollama_chat_stream,
    close_dedicated_ollama_client,
    create_dedicated_ollama_client,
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


def test_abort_shutdown_path_disconnects_stall_server_ten_cycles():
    """Exercise capture + socket shutdown (same path as ``ollama_chat`` stop/timeout)."""
    baseline_fds = fd_count()

    for _ in range(10):
        readers_before = len(live_reader_threads())
        server = _StallChatServer()
        dedicated = create_dedicated_ollama_client(server.base_url)
        handle = _ChatStreamHandle(stream_client=dedicated)
        blocker: dict[str, threading.Thread | None] = {"t": None}
        try:
            with _capture_http_response(dedicated._client, handle):
                with dedicated._client.stream(
                    "POST",
                    "/api/chat",
                    json={"model": "m", "messages": [{"role": "user", "content": "x"}], "stream": True},
                ) as response:

                    def _block_read() -> None:
                        with contextlib.suppress(Exception):
                            response.read()

                    blocker["t"] = threading.Thread(target=_block_read, daemon=True)
                    blocker["t"].start()
                    assert wait_until(lambda: server.headers_sent_at is not None, timeout_s=8.0)
                    assert handle.http_response is not None
                    stop_at = time.monotonic()
                    assert abort_ollama_chat_stream(
                        None, dedicated, stream_handle=handle
                    )
                    disc_wait = disconnect_wait_seconds()
                    assert wait_until(lambda: server.disconnect_at is not None, timeout_s=disc_wait)
                    assert server.disconnect_at is not None
                    assert server.disconnect_at - stop_at < disc_wait
            thread = blocker["t"]
            if thread is not None:
                thread.join(timeout=3.0)
            assert wait_until(
                lambda: len(live_reader_threads()) <= readers_before,
                timeout_s=3.0,
            )
            assert len(live_reader_threads()) == readers_before
        finally:
            close_dedicated_ollama_client(dedicated)
            drain_ollama_abort_workers(readers_before=readers_before)
            server.close()

    if baseline_fds is not None:
        assert fd_count() - baseline_fds <= 4


def _chat_until_response(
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


def test_ollama_chat_stop_and_first_token_timeout_on_stall_server(monkeypatch):
    monkeypatch.setattr(
        oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", short_first_token_timeout_seconds()
    )
    first_token = short_first_token_timeout_seconds()
    join_budget = max(12.0, first_token * 6.0)

    for _ in range(10):
        readers_before = len(live_reader_threads())
        server = _StallChatServer()
        workers: list[threading.Thread] = []
        handle_box: dict[str, Any] = {}
        error_box: dict[str, BaseException | None] = {"exc": None}
        try:
            worker = threading.Thread(
                target=_chat_until_response,
                kwargs={
                    "host": server.base_url,
                    "handle_box": handle_box,
                    "error_box": error_box,
                },
                daemon=True,
                name="ollama-stall-chat",
            )
            workers.append(worker)
            worker.start()
            assert wait_until(
                lambda: (
                    handle_box.get("handle") is not None
                    and handle_box["handle"].http_response is not None
                )
                or error_box.get("exc") is not None,
                timeout_s=join_budget,
            )
            if error_box.get("exc") is not None:
                raise AssertionError(f"chat failed before connect: {error_box['exc']!r}")
            handle = handle_box["handle"]
            stop_at = time.monotonic()
            # Stream generator may be inside ``next()``; ``close()`` can fail while socket abort works.
            abort_ollama_chat_stream(
                handle.stream, handle.stream_client, stream_handle=handle
            )
            disc_wait = disconnect_wait_seconds()
            assert wait_until(lambda: server.disconnect_at is not None, timeout_s=disc_wait)
            assert server.disconnect_at - stop_at < disc_wait
            worker.join(timeout=join_budget)
            assert not worker.is_alive()

            server.disconnect_at = None
            handle_box.clear()
            error_box["exc"] = None
            worker2 = threading.Thread(
                target=_chat_until_response,
                kwargs={
                    "host": server.base_url,
                    "handle_box": handle_box,
                    "error_box": error_box,
                },
                daemon=True,
                name="ollama-stall-chat",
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