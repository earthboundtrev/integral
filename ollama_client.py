"""Shared Ollama client and assistant settings (#233).

All Ollama traffic uses an explicit host on ``ollama.Client`` — never ``OLLAMA_HOST``.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_KEEP_ALIVE = "30m"
DEFAULT_MODEL = "llama3.2:3b"
OLLAMA_TIMEOUT_SECONDS = 120.0

LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})

_client_host: str | None = None
_client: Any = None


def reset_ollama_client_cache() -> None:
    """Clear cached client (tests)."""
    global _client_host, _client
    _client_host = None
    _client = None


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
    _client = ollama.Client(host=normalized, timeout=OLLAMA_TIMEOUT_SECONDS)
    _client_host = normalized
    return _client


def list_installed_models(client) -> list[str]:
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
    keep_alive: str | float | None = None,
) -> dict:
    payload_keep = keep_alive if keep_alive is not None else DEFAULT_KEEP_ALIVE
    return client.chat(model=model, messages=messages, keep_alive=payload_keep)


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