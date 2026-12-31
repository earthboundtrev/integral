"""Shared helpers for real-socket Ollama abort tests (#237, #546)."""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Any

from ollama_client import close_dedicated_ollama_client, reset_ollama_client_cache
from ollama_client import reset_ollama_request_gate_for_tests
from tests.conftest import join_named_daemon_threads


def wait_until(predicate, *, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def live_reader_threads() -> list[threading.Thread]:
    return [
        t
        for t in threading.enumerate()
        if t.name == "ollama-stream-read" and t.is_alive()
    ]


def short_first_token_timeout_seconds() -> float:
    if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1":
        return 2.0
    # Relaxed vs 0.15s — full Tk suites (8.6/9) need headroom (#237 / #546).
    return 0.75


def disconnect_wait_seconds() -> float:
    if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1":
        return 5.0
    return 2.0


def fd_count() -> int | None:
    if sys.platform == "win32":
        return None
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return None


def join_ollama_stream_reader_threads(*, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    for thread in list(threading.enumerate()):
        if thread.name != "ollama-stream-read" or not thread.is_alive():
            continue
        remaining = max(0.0, deadline - time.monotonic())
        if remaining > 0:
            thread.join(timeout=remaining)


def close_handle_dedicated_client(handle: Any | None) -> None:
    if handle is None:
        return
    client = getattr(handle, "stream_client", None)
    if client is not None:
        close_dedicated_ollama_client(client)


def drain_ollama_abort_workers(
    *,
    workers: list[threading.Thread] | None = None,
    handle_box: dict[str, Any] | None = None,
    readers_before: int | None = None,
    worker_join_timeout: float = 10.0,
) -> None:
    """Join chat workers, close dedicated clients, drain reader threads (#547)."""
    if workers:
        for worker in workers:
            if worker.is_alive():
                worker.join(timeout=worker_join_timeout)
    if handle_box is not None:
        close_handle_dedicated_client(handle_box.get("handle"))
    join_ollama_stream_reader_threads()
    join_named_daemon_threads(prefix="ollama-", timeout=3.0)
    if readers_before is not None:
        wait_until(
            lambda: len(live_reader_threads()) <= readers_before,
            timeout_s=3.0,
        )


def reset_ollama_gate_and_wait() -> None:
    from ollama_client import ollama_request_in_flight

    reset_ollama_client_cache()
    reset_ollama_request_gate_for_tests()
    wait_until(lambda: not ollama_request_in_flight(), timeout_s=5.0)


def teardown_ollama_socket_abort_module() -> None:
    drain_ollama_abort_workers()
    reset_ollama_request_gate_for_tests()
    reset_ollama_client_cache()