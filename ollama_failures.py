"""Shared Ollama failure kinds and user-facing messages (#234)."""

from __future__ import annotations

from enum import Enum
from typing import Any


class OllamaFailureKind(str, Enum):
    PACKAGE_MISSING = "package_missing"
    NOT_RUNNING = "not_running"
    MODEL_MISSING = "model_missing"
    CONNECTION_LOST = "connection_lost"
    TIMED_OUT = "timed_out"
    BUSY = "busy"
    EMPTY_RESPONSE = "empty_response"
    UNKNOWN = "unknown"


class OllamaBusyError(Exception):
    """Another Ollama request is already in flight."""


class OllamaFirstTokenTimeout(Exception):
    """No model output within the first-token deadline."""


class OllamaTurnTimeout(Exception):
    """The full turn exceeded the turn deadline."""


class OllamaEmptyResponse(Exception):
    """Ollama completed the turn without usable text."""


class OllamaConnectionLost(Exception):
    """Server dropped mid-response; partial text may be available."""

    def __init__(self, message: str = "Connection to Ollama lost.", *, partial_text: str = "") -> None:
        super().__init__(message)
        self.partial_text = partial_text


class OllamaCancelled(Exception):
    """User stopped streaming; partial text may be available (#237)."""

    def __init__(self, *, partial_text: str = "") -> None:
        super().__init__("stopped")
        self.partial_text = partial_text


def _httpx_types() -> tuple[type[BaseException], ...]:
    try:
        import httpx
    except ImportError:
        return ()
    return (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
        httpx.ReadTimeout,
        httpx.ReadError,
        httpx.RemoteProtocolError,
        httpx.WriteError,
        httpx.CloseError,
    )


def _response_error(exc: Any):
    try:
        from ollama import ResponseError
    except ImportError:
        return None
    return exc if isinstance(exc, ResponseError) else None


def is_connect_failure(exc: BaseException) -> bool:
    httpx_types = _httpx_types()
    if httpx_types and isinstance(
        exc,
        (httpx_types[0], httpx_types[1], httpx_types[2]),  # Connect*, PoolTimeout
    ):
        return True
    if isinstance(exc, ConnectionError):
        # ollama.Client wraps httpx.ConnectError as builtin ConnectionError.
        return True
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in (111, 61, 10061):
        return True
    return False


def is_read_timeout(exc: BaseException) -> bool:
    httpx_types = _httpx_types()
    if not httpx_types:
        return False
    return isinstance(exc, httpx_types[3])


def is_stream_disconnect(exc: BaseException) -> bool:
    """Mid-stream transport loss after a connection was established."""
    httpx_types = _httpx_types()
    if not httpx_types:
        return False
    return isinstance(
        exc,
        (
            httpx_types[4],  # ReadError
            httpx_types[5],  # RemoteProtocolError
            httpx_types[6],  # WriteError
            httpx_types[7],  # CloseError
        ),
    )


def classify_ollama_exception(exc: BaseException) -> OllamaFailureKind:
    """Map an exception to a failure kind without inspecting exception text."""
    if isinstance(exc, ImportError):
        return OllamaFailureKind.PACKAGE_MISSING
    if isinstance(exc, OllamaBusyError):
        return OllamaFailureKind.BUSY
    if isinstance(exc, (OllamaFirstTokenTimeout, OllamaTurnTimeout)):
        return OllamaFailureKind.TIMED_OUT
    if isinstance(exc, OllamaConnectionLost):
        return OllamaFailureKind.CONNECTION_LOST
    if isinstance(exc, OllamaEmptyResponse):
        return OllamaFailureKind.EMPTY_RESPONSE

    response_error = _response_error(exc)
    if response_error is not None and getattr(response_error, "status_code", None) == 404:
        return OllamaFailureKind.MODEL_MISSING

    if is_connect_failure(exc):
        return OllamaFailureKind.NOT_RUNNING

    if is_read_timeout(exc):
        return OllamaFailureKind.TIMED_OUT

    if is_stream_disconnect(exc):
        return OllamaFailureKind.CONNECTION_LOST

    return OllamaFailureKind.UNKNOWN


def user_message_for_failure(kind: OllamaFailureKind, *, model: str) -> str:
    """Single-line user message for a failure kind (shared failure table)."""
    resolved = (model or "").strip() or "the model"
    if kind == OllamaFailureKind.PACKAGE_MISSING:
        return "Install the ollama Python package to use AI Insight."
    if kind == OllamaFailureKind.NOT_RUNNING:
        return "Ollama is not running."
    if kind == OllamaFailureKind.MODEL_MISSING:
        return f"Model {resolved} is not installed — run: ollama pull {resolved}"
    if kind == OllamaFailureKind.CONNECTION_LOST:
        return "Connection to Ollama lost."
    if kind == OllamaFailureKind.TIMED_OUT:
        return "Timed out waiting for Ollama."
    if kind == OllamaFailureKind.BUSY:
        return "Another Ollama request is still running."
    if kind == OllamaFailureKind.EMPTY_RESPONSE:
        return "Ollama returned an empty response. Try again."
    if kind == OllamaFailureKind.UNKNOWN:
        return "Could not reach Ollama. Try again."
    return "Could not reach Ollama. Try again."


def ollama_failure_message(exc: BaseException, *, model: str, partial_text: str = "") -> str:
    """User-facing message for *exc* (optional partial text prefix for mid-stream loss)."""
    kind = classify_ollama_exception(exc)
    line = user_message_for_failure(kind, model=model)
    partial = (partial_text or "").strip()
    if kind == OllamaFailureKind.CONNECTION_LOST and partial:
        return f"{partial}\n\n{line} Try again."
    if isinstance(exc, OllamaConnectionLost) and exc.partial_text.strip():
        partial = exc.partial_text.strip()
        return f"{partial}\n\n{line} Try again."
    return line


def ollama_failure_runtime_error(exc: BaseException, *, model: str, partial_text: str = "") -> RuntimeError:
    """Wrap *exc* as RuntimeError with a safe user message (no traceback in UI)."""
    wrapped = RuntimeError(ollama_failure_message(exc, model=model, partial_text=partial_text))
    wrapped.__cause__ = exc
    return wrapped