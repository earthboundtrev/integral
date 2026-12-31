"""Shared Ollama client and assistant settings (#233, #234).

All Ollama traffic uses an explicit host on ``ollama.Client`` — never ``OLLAMA_HOST``.
"""

from __future__ import annotations

import contextlib
import os
import queue
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from ollama_failures import (
    OllamaBusyError,
    OllamaCancelled,
    OllamaConnectionLost,
    OllamaFirstTokenTimeout,
    OllamaTurnTimeout,
    is_stream_disconnect,
)

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_KEEP_ALIVE = "30m"
DEFAULT_MODEL = "llama3.2:3b"

OLLAMA_CONNECT_TIMEOUT_SECONDS = 5.0
OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS = 60.0
OLLAMA_TURN_TIMEOUT_SECONDS = 120.0
# Backward-compatible alias for the whole-turn budget.
OLLAMA_TIMEOUT_SECONDS = OLLAMA_TURN_TIMEOUT_SECONDS
# After a timed-out read, do not block the caller waiting on the daemon reader.
_READER_JOIN_AFTER_ABORT_SECONDS = 0.05

LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})

_client_host: str | None = None
_client: Any = None

_request_lock = threading.Lock()
_request_depth = 0


def reset_ollama_client_cache() -> None:
    """Clear cached client (tests)."""
    global _client_host, _client
    _client_host = None
    _client = None


def reset_ollama_request_gate_for_tests() -> None:
    """Release the in-flight gate (tests only)."""
    global _request_depth
    with _request_lock:
        _request_depth = 0


@contextmanager
def ollama_request_slot(*, blocking: bool = True) -> Iterator[None]:
    """Ensure at most one Ollama HTTP transaction runs at a time (#234)."""
    global _request_depth
    acquired = _request_lock.acquire(blocking=blocking)
    if not acquired:
        raise OllamaBusyError()
    try:
        _request_depth += 1
        yield
    finally:
        _request_depth -= 1
        _request_lock.release()


def ollama_request_in_flight() -> bool:
    with _request_lock:
        return _request_depth > 0


def start_ollama_daemon(target: Callable[[], None], *, name: str = "ollama-worker") -> threading.Thread:
    """Run *target* on a daemon thread so process exit is not blocked (#234)."""
    thread = threading.Thread(target=target, daemon=True, name=name)
    thread.start()
    return thread


def validate_host_url(raw: str) -> tuple[str | None, str | None]:
    """Return ``(normalized_url, error)``. *error* is a short user-facing message."""
    text = (raw or "").strip()
    if not text:
        return None, "Host is required."
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        return None, "Host must start with http:// or https://."
    if not parsed.netloc:
        return None, "Host URL is incomplete."
    hostname = parsed.hostname
    if not hostname:
        return None, "Host URL must include a hostname."
    try:
        port = parsed.port
    except ValueError:
        return None, "Port must be between 1 and 65535."
    if port is not None and not (1 <= int(port) <= 65535):
        return None, "Port must be between 1 and 65535."
    path_ok = parsed.path in ("", "/")
    if not path_ok:
        return None, "Host URL must not include a path."
    normalized = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return normalized, None


def hostname_from_host_url(host: str) -> str:
    normalized, err = validate_host_url(host)
    if err or not normalized:
        raise ValueError(err or "Invalid host")
    parsed = urlparse(normalized)
    name = parsed.hostname or ""
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    return name.lower()


def is_loopback_host(host: str) -> bool:
    try:
        name = hostname_from_host_url(host)
    except ValueError:
        return False
    return name in LOOPBACK_HOSTNAMES


def coerce_host(raw: str | None, *, fallback: str = DEFAULT_OLLAMA_HOST) -> str:
    normalized, _err = validate_host_url(str(raw or "").strip())
    return normalized if normalized else fallback


def default_assistant_settings() -> dict:
    return {
        "model": DEFAULT_MODEL,
        "host": DEFAULT_OLLAMA_HOST,
        "keep_alive": DEFAULT_KEEP_ALIVE,
        "confirmed_remote_hosts": [],
    }


def normalize_assistant_settings(settings: dict | None) -> dict:
    base = default_assistant_settings()
    if not isinstance(settings, dict):
        return base
    raw = settings.get("assistant")
    if not isinstance(raw, dict):
        return base

    host = coerce_host(raw.get("host"), fallback=base["host"])

    model = str(raw.get("model", base["model"])).strip() or DEFAULT_MODEL

    keep_alive = str(raw.get("keep_alive", base["keep_alive"])).strip() or DEFAULT_KEEP_ALIVE

    confirmed: list[str] = []
    raw_confirmed = raw.get("confirmed_remote_hosts")
    if isinstance(raw_confirmed, list):
        seen: set[str] = set()
        for item in raw_confirmed:
            normalized, err = validate_host_url(str(item).strip())
            if err or not normalized or is_loopback_host(normalized):
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            confirmed.append(normalized)

    return {
        "model": model,
        "host": host,
        "keep_alive": keep_alive,
        "confirmed_remote_hosts": confirmed,
    }


def apply_assistant_settings(settings: dict | None, patch: dict | None = None) -> dict:
    out = dict(settings or {})
    current = normalize_assistant_settings(out)
    if isinstance(patch, dict):
        merged = {**current, **{k: v for k, v in patch.items() if v is not None}}
        if "host" in patch:
            new_host, err = validate_host_url(str(patch["host"]).strip())
            if err or not new_host:
                merged["host"] = current["host"]
            else:
                merged["host"] = new_host
        current = normalize_assistant_settings({"assistant": merged})
    out["assistant"] = current
    return out


def remote_host_requires_confirmation(host: str, confirmed_hosts: list[str] | None) -> bool:
    if is_loopback_host(host):
        return False
    normalized = coerce_host(host)
    confirmed = {coerce_host(h) for h in (confirmed_hosts or [])}
    return normalized not in confirmed


def ensure_remote_host_confirmed(host: str, confirmed_hosts: list[str] | None) -> None:
    if remote_host_requires_confirmation(host, confirmed_hosts):
        normalized = coerce_host(host)
        raise RuntimeError(
            f"Confirm sending data to Ollama at {normalized} before using AI Insight."
        )


def _httpx_timeout() -> Any:
    import httpx

    return httpx.Timeout(
        connect=OLLAMA_CONNECT_TIMEOUT_SECONDS,
        read=OLLAMA_TURN_TIMEOUT_SECONDS,
        write=OLLAMA_CONNECT_TIMEOUT_SECONDS,
        pool=OLLAMA_CONNECT_TIMEOUT_SECONDS,
    )


@dataclass
class _StreamReadSession:
    reader_thread: threading.Thread | None = None
    abandon_inflight: bool = False


@dataclass
class _ChatStreamHandle:
    """Tracks one streaming chat request (dedicated client + live httpx response)."""

    stream_client: Any
    stream: Any | None = None
    http_response: Any | None = None
    abort_pending: bool = False
    network_stream: Any | None = None
    abort_transport: Any | None = None


def _close_stream(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        with contextlib.suppress(Exception):
            close()


def create_dedicated_ollama_client(
    host: str,
    *,
    stream_handle: _ChatStreamHandle | None = None,
):
    """Per-request ``ollama.Client`` for one streaming chat (safe to close on stop/timeout)."""
    try:
        import ollama
    except ImportError as exc:
        raise ImportError("ollama") from exc
    normalized = coerce_host(host)
    kwargs: dict[str, Any] = {"timeout": _httpx_timeout()}
    if stream_handle is not None:
        kwargs["transport"] = _DedicatedAbortTransport(stream_handle)
    return ollama.Client(host=normalized, **kwargs)


def close_dedicated_ollama_client(client: Any) -> bool:
    """Close httpx for a dedicated streaming client without touching the shared cache."""
    return _abort_in_flight_http(client)


def _shutdown_network_stream(network_stream: Any) -> bool:
    """Interrupt a blocked read on an httpcore network stream (stop/timeout, #237, #546)."""
    if network_stream is None:
        return False
    socket_shutdown = False
    try:
        sock = network_stream.get_extra_info("socket")
    except AttributeError:
        return False
    if sock is not None:
        try:
            # SHUT_RDWR / Winsock SD_BOTH (2) — avoid importing socket per ADR-010.
            sock.shutdown(2)
            socket_shutdown = True
        except OSError:
            socket_shutdown = False
        try:
            sock.close()
            socket_shutdown = True
        except OSError:
            pass
    stream_closed = False
    close = getattr(network_stream, "close", None)
    if callable(close):
        try:
            close()
            stream_closed = True
        except Exception:
            stream_closed = False
    return socket_shutdown or stream_closed


def _shutdown_response_socket(response: Any) -> bool:
    """Interrupt a blocked socket read for this httpx response (stop/timeout, #237)."""
    if response is None:
        return False
    try:
        extensions = getattr(response, "extensions", None) or {}
        if not isinstance(extensions, dict):
            return False
        network = extensions.get("network_stream")
    except AttributeError:
        return False
    if network is not None and _shutdown_network_stream(network):
        return True
    response_closed = False
    try:
        response.close()
        response_closed = True
    except Exception:
        response_closed = False
    return response_closed


def _close_abort_transport(transport: Any) -> bool:
    close = getattr(transport, "close", None)
    if not callable(close):
        return False
    try:
        close()
        return True
    except Exception:
        return False


def _interrupt_chat_stream_handle(handle: _ChatStreamHandle | None) -> bool:
    if handle is None:
        return False
    if handle.http_response is not None:
        return _shutdown_response_socket(handle.http_response)
    if handle.network_stream is not None:
        return _shutdown_network_stream(handle.network_stream)
    handle.abort_pending = True
    if handle.abort_transport is not None:
        return _close_abort_transport(handle.abort_transport)
    return False


def abort_ollama_chat_stream(
    stream: Any,
    stream_client: Any | None = None,
    *,
    stream_handle: _ChatStreamHandle | None = None,
) -> bool:
    """End one in-flight chat stream without closing the shared cached ``ollama.Client``."""
    if stream is None and stream_client is None and stream_handle is None:
        return False

    handle = stream_handle
    response = handle.http_response if handle is not None else None
    if handle is not None and response is None:
        handle.abort_pending = True

    succeeded = False
    response_closed = True
    no_response_yet = handle is not None and handle.http_response is None
    try:
        if response is not None:
            response_closed = _shutdown_response_socket(response)
            if response_closed:
                succeeded = True
        if handle is not None and handle.network_stream is not None:
            if _shutdown_network_stream(handle.network_stream):
                succeeded = True
        if no_response_yet and handle is not None and handle.abort_transport is not None:
            if _close_abort_transport(handle.abort_transport):
                succeeded = True
    except AttributeError:
        if stream_client is not None:
            close_dedicated_ollama_client(stream_client)
        return False

    stream_close_failed = False
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            stream_close_failed = True

    if stream_client is not None:
        if close_dedicated_ollama_client(stream_client):
            succeeded = True

    if stream_close_failed:
        return False
    if handle is not None and handle.abort_transport is not None:
        if _close_abort_transport(handle.abort_transport):
            succeeded = True
    if response is not None and not response_closed:
        return False
    return succeeded


class _TrackingSyncBackend:
    """``httpcore`` network backend that records the live TCP stream on *handle*."""

    __slots__ = ("_handle", "_inner")

    def __init__(self, handle: _ChatStreamHandle) -> None:
        import httpcore

        self._handle = handle
        self._inner = httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any | None = None,
    ) -> Any:
        stream = self._inner.connect_tcp(
            host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        self._handle.network_stream = stream
        if self._handle.abort_pending:
            _shutdown_network_stream(stream)
        return stream

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any | None = None,
    ) -> Any:
        return self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class _DedicatedAbortTransport:
    """Per-request httpx transport: one pool, socket visible before response headers (#546)."""

    __slots__ = ("_handle", "_pool")

    def __init__(self, handle: _ChatStreamHandle) -> None:
        import httpcore

        self._handle = handle
        self._handle.abort_transport = self
        self._pool = httpcore.ConnectionPool(
            max_connections=1,
            max_keepalive_connections=0,
            network_backend=_TrackingSyncBackend(handle),
        )

    def __enter__(self) -> _DedicatedAbortTransport:
        self._pool.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        self._pool.__exit__(*exc)

    def handle_request(self, request: Any) -> Any:
        from httpx._models import Request, Response
        from httpx._transports.default import ResponseStream, map_httpcore_exceptions
        from httpx._types import SyncByteStream

        assert isinstance(request.stream, SyncByteStream)
        import httpcore

        req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        with map_httpcore_exceptions():
            resp = self._pool.handle_request(req)
        return Response(
            status_code=resp.status,
            headers=resp.headers,
            stream=ResponseStream(resp.stream),
            extensions=resp.extensions,
            request=request,
        )

    def close(self) -> None:
        self._pool.close()


class _CapturingHttpStream:
    """Wrap httpx ``stream()`` so we can shut down the in-flight socket on stop."""

    __slots__ = ("_cm", "_handle")

    def __init__(self, cm: Any, handle: _ChatStreamHandle) -> None:
        self._cm = cm
        self._handle = handle

    def __enter__(self) -> Any:
        response = self._cm.__enter__()
        self._handle.http_response = response
        if self._handle.abort_pending:
            _shutdown_response_socket(response)
        return response

    def __exit__(self, *exc: object) -> Any:
        return self._cm.__exit__(*exc)


@contextmanager
def _capture_http_response(http_client: Any, handle: _ChatStreamHandle):
    """Patch one httpx client's ``stream`` for the duration of a streaming ``chat``."""
    real_stream = http_client.stream

    def capturing_stream(*args: Any, **kwargs: Any) -> _CapturingHttpStream:
        return _CapturingHttpStream(real_stream(*args, **kwargs), handle)

    http_client.stream = capturing_stream  # type: ignore[method-assign]
    try:
        yield
    finally:
        http_client.stream = real_stream  # type: ignore[method-assign]


def _abort_in_flight_http(client: Any) -> bool:
    http = getattr(client, "_client", None)
    if http is None:
        return False
    try:
        http.close()
        return True
    except Exception:
        return False


def abort_ollama_in_flight_http(client: Any) -> bool:
    """Close the httpx client backing an in-flight stream (user stop, #237)."""
    global _client
    closed = _abort_in_flight_http(client)
    if closed and _client is client:
        reset_ollama_client_cache()
    return closed


def _finalize_ollama_stream(
    stream_client: Any,
    stream: Any,
    session: _StreamReadSession,
    stream_handle: _ChatStreamHandle | None = None,
) -> None:
    """Best-effort teardown without delaying timeout return to the caller."""
    reader = session.reader_thread
    if reader is not None and reader.is_alive():
        if session.abandon_inflight:
            abort_ollama_chat_stream(
                stream, stream_client, stream_handle=stream_handle
            )
            reader.join(timeout=_READER_JOIN_AFTER_ABORT_SECONDS)
        else:
            reader.join(timeout=_READER_JOIN_AFTER_ABORT_SECONDS)

    if reader is None or not reader.is_alive():
        abort_ollama_chat_stream(stream, stream_client, stream_handle=stream_handle)
    close_dedicated_ollama_client(stream_client)


def get_ollama_client(host: str):
    """Return a shared ``ollama.Client`` pinned to *host* (ignores ``OLLAMA_HOST``)."""
    global _client_host, _client
    normalized = coerce_host(host)
    if _client is not None and _client_host == normalized:
        return _client
    try:
        import ollama
    except ImportError as exc:
        raise ImportError("ollama") from exc
    # Explicit host pins the client; do not read OLLAMA_HOST from the environment.
    _ = os.environ.get("OLLAMA_HOST")
    _client = ollama.Client(host=normalized, timeout=_httpx_timeout())
    _client_host = normalized
    return _client


def _chunk_content(chunk: Any) -> str:
    if isinstance(chunk, dict):
        message = chunk.get("message") or {}
        return str(message.get("content") or "")
    message = getattr(chunk, "message", None)
    if message is None:
        return ""
    if isinstance(message, dict):
        return str(message.get("content") or "")
    return str(getattr(message, "content", None) or "")


_CANCEL_POLL_SECONDS = 0.05


def _timed_stream_next(
    iterator: Iterator[Any],
    timeout_seconds: float,
    *,
    got_token: bool,
    session: _StreamReadSession,
    cancel_event: threading.Event | None = None,
) -> Any:
    if timeout_seconds <= 0:
        raise OllamaTurnTimeout() if got_token else OllamaFirstTokenTimeout()
    if cancel_event is not None and cancel_event.is_set():
        session.abandon_inflight = True
        raise OllamaCancelled()

    result_queue: queue.Queue = queue.Queue(maxsize=1)

    def reader() -> None:
        try:
            result_queue.put(("chunk", next(iterator)))
        except StopIteration:
            result_queue.put(("stop", None))
        except BaseException as exc:
            result_queue.put(("error", exc))

    thread = threading.Thread(target=reader, daemon=True, name="ollama-stream-read")
    session.reader_thread = thread
    thread.start()
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                session.abandon_inflight = True
                raise OllamaCancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                session.abandon_inflight = True
                raise OllamaTurnTimeout() if got_token else OllamaFirstTokenTimeout()
            wait_slice = (
                min(remaining, _CANCEL_POLL_SECONDS)
                if cancel_event is not None
                else remaining
            )
            try:
                kind, payload = result_queue.get(timeout=wait_slice)
                break
            except queue.Empty:
                continue
    except OllamaCancelled:
        session.abandon_inflight = True
        raise

    if kind == "stop":
        raise StopIteration
    if kind == "error":
        assert isinstance(payload, BaseException)
        if (
            cancel_event is not None
            and cancel_event.is_set()
            and is_stream_disconnect(payload)
        ):
            session.abandon_inflight = True
            raise OllamaCancelled()
        raise payload
    return payload


def _consume_chat_stream(
    stream: Iterator[Any],
    *,
    turn_started: float,
    session: _StreamReadSession | None = None,
    on_chunk: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    chat_stream: Any | None = None,
    stream_client: Any | None = None,
    stream_handle: _ChatStreamHandle | None = None,
) -> str:
    from ollama_failures import is_connect_failure, is_read_timeout

    read_session = session or _StreamReadSession()
    parts: list[str] = []
    got_token = False
    first_token_deadline = turn_started + OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS
    turn_deadline = turn_started + OLLAMA_TURN_TIMEOUT_SECONDS

    iterator = iter(stream)
    while True:
        if cancel_event is not None and cancel_event.is_set():
            read_session.abandon_inflight = True
            abort_ollama_chat_stream(
                chat_stream, stream_client, stream_handle=stream_handle
            )
            raise OllamaCancelled(partial_text="".join(parts))

        now = time.monotonic()
        if now > turn_deadline:
            if read_session.reader_thread is not None and read_session.reader_thread.is_alive():
                read_session.abandon_inflight = True
            raise OllamaTurnTimeout()
        if not got_token and now > first_token_deadline:
            if read_session.reader_thread is not None and read_session.reader_thread.is_alive():
                read_session.abandon_inflight = True
                abort_ollama_chat_stream(
                    chat_stream, stream_client, stream_handle=stream_handle
                )
            raise OllamaFirstTokenTimeout()

        remaining_turn = turn_deadline - now
        remaining_first = first_token_deadline - now
        wait_seconds = remaining_turn if got_token else min(remaining_turn, remaining_first)

        try:
            chunk = _timed_stream_next(
                iterator,
                wait_seconds,
                got_token=got_token,
                session=read_session,
                cancel_event=cancel_event,
            )
        except OllamaCancelled:
            read_session.abandon_inflight = True
            abort_ollama_chat_stream(
                chat_stream, stream_client, stream_handle=stream_handle
            )
            raise OllamaCancelled(partial_text="".join(parts)) from None
        except OllamaFirstTokenTimeout:
            read_session.abandon_inflight = True
            abort_ollama_chat_stream(
                chat_stream, stream_client, stream_handle=stream_handle
            )
            raise
        except OllamaTurnTimeout:
            read_session.abandon_inflight = True
            abort_ollama_chat_stream(
                chat_stream, stream_client, stream_handle=stream_handle
            )
            raise
        except StopIteration:
            break
        except Exception as exc:  # noqa: BLE001
            partial = "".join(parts)
            if is_connect_failure(exc):
                raise
            if is_read_timeout(exc):
                read_session.abandon_inflight = True
                abort_ollama_chat_stream(
                    chat_stream, stream_client, stream_handle=stream_handle
                )
                raise OllamaTurnTimeout() if got_token else OllamaFirstTokenTimeout() from exc
            if is_stream_disconnect(exc):
                if cancel_event is not None and cancel_event.is_set():
                    raise OllamaCancelled(partial_text=partial) from None
                raise OllamaConnectionLost(partial_text=partial) from exc
            raise

        if cancel_event is not None and cancel_event.is_set():
            read_session.abandon_inflight = True
            abort_ollama_chat_stream(
                chat_stream, stream_client, stream_handle=stream_handle
            )
            raise OllamaCancelled(partial_text="".join(parts))

        content = _chunk_content(chunk)
        if content:
            got_token = True
            parts.append(content)
            if on_chunk is not None:
                on_chunk(content)

    if not got_token:
        if time.monotonic() - turn_started > OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS:
            if read_session.reader_thread is not None and read_session.reader_thread.is_alive():
                read_session.abandon_inflight = True
                abort_ollama_chat_stream(
                    chat_stream, stream_client, stream_handle=stream_handle
                )
            raise OllamaFirstTokenTimeout()
        return ""

    return "".join(parts)


def list_installed_models(client) -> list[str]:
    with ollama_request_slot():
        response = client.list()
    models = response.get("models") if isinstance(response, dict) else getattr(response, "models", None)
    names: list[str] = []
    if not models:
        return names
    for item in models:
        if isinstance(item, dict):
            name = item.get("name") or item.get("model")
        else:
            name = getattr(item, "name", None) or getattr(item, "model", None)
        if name:
            names.append(str(name))
    return names


def ollama_chat(
    client,
    *,
    model: str,
    messages: list[dict[str, str]],
    host: str | None = None,
    keep_alive: str | float | None = None,
    on_chunk: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    on_stream_open: Callable[..., None] | None = None,
) -> dict:
    payload_keep = keep_alive if keep_alive is not None else DEFAULT_KEEP_ALIVE
    turn_started = time.monotonic()
    read_session = _StreamReadSession()
    resolved_host = coerce_host(host) if host else (_client_host or DEFAULT_OLLAMA_HOST)
    stream_handle = _ChatStreamHandle(stream_client=None)
    stream_client = create_dedicated_ollama_client(
        resolved_host, stream_handle=stream_handle
    )
    stream_handle.stream_client = stream_client
    stream: Any | None = None
    content = ""
    with ollama_request_slot():
        with _capture_http_response(stream_client._client, stream_handle):
            try:
                stream = stream_client.chat(
                    model=model,
                    messages=messages,
                    keep_alive=payload_keep,
                    stream=True,
                )
                stream_handle.stream = stream
                if on_stream_open is not None:
                    on_stream_open(stream, stream_client, stream_handle)
            except BaseException:
                abort_ollama_chat_stream(
                    stream, stream_client, stream_handle=stream_handle
                )
                close_dedicated_ollama_client(stream_client)
                raise
            try:
                content = _consume_chat_stream(
                    stream,
                    turn_started=turn_started,
                    session=read_session,
                    on_chunk=on_chunk,
                    cancel_event=cancel_event,
                    chat_stream=stream,
                    stream_client=stream_client,
                    stream_handle=stream_handle,
                )
            except OllamaCancelled:
                raise
            except OllamaConnectionLost:
                raise
            except OllamaFirstTokenTimeout:
                raise
            except OllamaTurnTimeout:
                raise
            except Exception as exc:  # noqa: BLE001
                from ollama_failures import is_connect_failure

                if is_connect_failure(exc):
                    raise
                if is_stream_disconnect(exc):
                    raise OllamaConnectionLost(partial_text="") from exc
                raise
            finally:
                _finalize_ollama_stream(
                    stream_client, stream, read_session, stream_handle
                )
    return {"message": {"content": content}}


def insight_header_lines(host: str, *, saved_model: str) -> tuple[str, str | None]:
    """Return (subtitle, optional remote warning line)."""
    base = "Private coaching-style review via Ollama"
    if is_loopback_host(host):
        subtitle = f"{base} on this machine. No cloud, no embeddings."
        return subtitle, None
    normalized = coerce_host(host)
    subtitle = f"{base}. No cloud, no embeddings."
    warning = f"Using Ollama on {normalized} (not this computer)"
    return subtitle, warning


def remote_confirmation_message(host: str) -> str:
    normalized = coerce_host(host)
    return (
        f"Send AI requests to {normalized}? "
        "Your journal and logs will leave this computer."
    )