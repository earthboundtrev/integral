"""Regression tests for shared Ollama client and assistant settings (#233)."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from tests.conftest import patch_streaming_ollama_clients
from ollama_client import (
    reset_ollama_request_gate_for_tests,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_HOST,
    apply_assistant_settings,
    ensure_remote_host_confirmed,
    get_ollama_client,
    insight_header_lines,
    is_loopback_host,
    normalize_assistant_settings,
    ollama_chat,
    remote_host_requires_confirmation,
    reset_ollama_client_cache,
    validate_host_url,
)


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _reset_ollama_request_gate():
    reset_ollama_request_gate_for_tests()
    yield
    reset_ollama_request_gate_for_tests()


def _iter_python_sources() -> list[Path]:
    skip = {".git", "build", "dist", ".venv", "venv", "__pycache__"}
    paths: list[Path] = []
    for path in REPO_ROOT.rglob("*.py"):
        if any(part in skip for part in path.parts):
            continue
        paths.append(path)
    return paths


def _module_level_ollama_calls(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "ollama":
                    hits.append(f"{path.relative_to(REPO_ROOT)}: import ollama")
        elif isinstance(node, ast.ImportFrom) and node.module == "ollama":
            hits.append(f"{path.relative_to(REPO_ROOT)}: from ollama import ...")
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                if func.value.id == "ollama":
                    hits.append(f"{path.relative_to(REPO_ROOT)}: ollama.{func.attr}(...)")
    return hits


def test_no_module_level_ollama_api_usage():
    violations: list[str] = []
    for path in _iter_python_sources():
        violations.extend(_module_level_ollama_calls(path))
    assert violations == [], "Module-level ollama usage:\n" + "\n".join(violations)


@pytest.mark.parametrize(
    "host,expected",
    [
        ("http://127.0.0.1:11434", True),
        ("http://localhost:11434", True),
        ("http://[::1]:11434", True),
        ("http://192.168.1.10:11434", False),
        ("http://127.0.0.1.evil.com:11434", False),
        ("http://localhost.evil.com:11434", False),
        ("not-a-url", False),
    ],
)
def test_loopback_host_detection(host: str, expected: bool):
    assert is_loopback_host(host) is expected


def test_ollama_host_env_does_not_override_client_host(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "http://example.invalid:11434")
    reset_ollama_client_cache()
    captured: dict[str, str] = {}

    class FakeClient:
        def __init__(self, host=None, **kwargs):
            captured["host"] = host

    with patch.dict("sys.modules", {"ollama": MagicMock(Client=FakeClient)}):
        get_ollama_client(DEFAULT_OLLAMA_HOST)

    assert captured["host"] == DEFAULT_OLLAMA_HOST


def test_assistant_settings_defaults_and_persistence(tmp_path):
    unicode_dir = tmp_path / "prof ile 测试"
    unicode_dir.mkdir()
    settings_path = unicode_dir / "settings_fragment.json"

    settings = apply_assistant_settings({})
    assert settings["assistant"]["model"] == DEFAULT_MODEL
    assert settings["assistant"]["host"] == DEFAULT_OLLAMA_HOST
    assert settings["assistant"]["keep_alive"] == DEFAULT_KEEP_ALIVE

    updated = apply_assistant_settings(
        settings,
        {
            "model": "mistral:7b",
            "keep_alive": "45m",
            "host": "http://127.0.0.1:11434",
        },
    )
    settings_path.write_text(json.dumps(updated["assistant"], ensure_ascii=False), encoding="utf-8")
    loaded = json.loads(settings_path.read_text(encoding="utf-8"))
    roundtrip = apply_assistant_settings({"assistant": loaded})
    assert roundtrip["assistant"]["model"] == "mistral:7b"
    assert roundtrip["assistant"]["keep_alive"] == "45m"


def test_invalid_host_in_settings_keeps_default():
    normalized = normalize_assistant_settings(
        {"assistant": {"host": "ftp://bad", "model": "", "keep_alive": ""}}
    )
    assert normalized["host"] == DEFAULT_OLLAMA_HOST
    assert normalized["model"] == DEFAULT_MODEL
    assert normalized["keep_alive"] == DEFAULT_KEEP_ALIVE


def test_remote_host_requires_confirmation_blocks_requests():
    remote = "http://192.168.5.20:11434"
    assert remote_host_requires_confirmation(remote, []) is True
    with pytest.raises(RuntimeError, match="Confirm sending"):
        ensure_remote_host_confirmed(remote, [])
    assert remote_host_requires_confirmation(remote, [remote]) is False


def test_keep_alive_passed_to_ollama_chat(monkeypatch):
    import ollama_client as oc

    dedicated = MagicMock()

    def _stream(*_args, **_kwargs):
        yield {"message": {"content": "ok"}}

    dedicated.chat.side_effect = _stream
    monkeypatch.setattr(oc, "create_dedicated_ollama_client", lambda _host, **_kwargs: dedicated)
    ollama_chat(
        MagicMock(),
        host=DEFAULT_OLLAMA_HOST,
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        keep_alive="30m",
    )
    _args, kwargs = dedicated.chat.call_args
    assert kwargs["keep_alive"] == "30m"
    assert kwargs["stream"] is True


def test_insight_header_remote_warning():
    subtitle, warning = insight_header_lines("http://10.0.0.5:11434", saved_model="llama3.2:3b")
    assert "on this machine" not in subtitle
    assert warning is not None
    assert "10.0.0.5" in warning
    assert "not this computer" in warning


def test_validate_host_rejects_missing_scheme():
    host, err = validate_host_url("127.0.0.1:11434")
    assert host is None
    assert err


def test_validate_host_rejects_out_of_range_port():
    host, err = validate_host_url("http://127.0.0.1:99999")
    assert host is None
    assert err


def test_bad_port_in_settings_does_not_crash_normalize():
    normalized = normalize_assistant_settings({"assistant": {"host": "http://127.0.0.1:99999"}})
    assert normalized["host"] == DEFAULT_OLLAMA_HOST


def test_apply_assistant_settings_rejects_invalid_host_patch():
    base = apply_assistant_settings({"assistant": {"host": DEFAULT_OLLAMA_HOST}})
    updated = apply_assistant_settings(base, {"host": "not-a-valid-host"})
    assert updated["assistant"]["host"] == DEFAULT_OLLAMA_HOST


def test_ai_insight_panel_blocks_remote_until_confirmed():
    import tkinter as tk
    from tkinter import ttk

    import ai_insights
    from theme import get_theme

    root = tk.Tk()
    root.withdraw()
    frame = ttk.Frame(root)
    remote_host = "http://192.168.50.2:11434"
    run_btn = ai_insights.mount_insight_panel(
        frame,
        get_theme(False),
        entries={},
        categories={},
        app_settings={"assistant": {"host": remote_host, "model": "llama3.2:3b"}},
    )
    assert str(run_btn.cget("state")) == str(tk.DISABLED)
    root.destroy()


def test_fetch_insight_uses_client_not_module_chat(monkeypatch):
    from ai_insights import fetch_insight

    monkeypatch.setenv("OLLAMA_HOST", "http://example.invalid:11434")
    reset_ollama_client_cache()

    client = MagicMock()

    def _stream(*_args, **_kwargs):
        yield {"message": {"content": "Insight text"}}

    client.chat.side_effect = _stream

    with patch("ai_insights.ollama_installed", return_value=True):
        with patch_streaming_ollama_clients(client):
            text = fetch_insight("ctx", model="llama3.2:3b", host=DEFAULT_OLLAMA_HOST, keep_alive="30m")

    assert text == "Insight text"
    client.chat.assert_called_once()
    assert client.chat.call_args.kwargs["keep_alive"] == "30m"
    assert client.chat.call_args.kwargs["stream"] is True