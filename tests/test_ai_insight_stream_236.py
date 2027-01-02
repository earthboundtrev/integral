"""AI Insight streaming into the panel (#236)."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from unittest.mock import MagicMock, patch

import httpx
import pytest
import tkinter as tk

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ai_insights import (
    INSIGHT_CONNECTION_BANNER,
    INSIGHT_JUMP_LATEST_LABEL,
    INSIGHT_STATUS_WRITING,
    INSIGHT_THINKING_LINE,
    mount_insight_panel,
    reset_assistant_warmup_for_tests,
    run_insight_async,
)
from busy_indicator import HEARTBEAT_MAX_GAP_MS, measure_event_loop_gaps
from ollama_client import (
    DEFAULT_MODEL,
    OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS,
    reset_ollama_client_cache,
    reset_ollama_request_gate_for_tests,
)
from ollama_failures import OllamaConnectionLost
from tests.conftest import create_tk_root, patch_streaming_ollama_clients, pump_tk_until
from theme import get_theme
from tk_worker import close_bridge, get_bridge


@pytest.fixture(autouse=True)
def ollama_test_reset():
    reset_ollama_client_cache()
    reset_ollama_request_gate_for_tests()
    reset_assistant_warmup_for_tests()
    yield
    from ollama_client import ollama_request_in_flight

    deadline = time.monotonic() + 3.0
    while ollama_request_in_flight() and time.monotonic() < deadline:
        time.sleep(0.05)
    reset_ollama_request_gate_for_tests()
    reset_ollama_client_cache()
    reset_assistant_warmup_for_tests()


@pytest.fixture(autouse=True)
def fast_insight_context():
    """Avoid slow fitness/profile work on insight worker threads during UI stream tests."""
    with patch("ai_insights.collect_recent_context", return_value="ctx"):
        yield


def _inline_ollama_daemon(target, *, name=""):
    if name == "ollama-model-list":
        return threading.Thread(name=name)
    target()
    return threading.Thread(name=name)


def _bg_ollama_daemon(target, *, name=""):
    if name == "ollama-model-list":
        return threading.Thread(name=name)
    thread = threading.Thread(target=target, daemon=True, name=name)
    thread.start()
    return thread


def _invoke_insight(root: tk.Misc, run_btn: tk.Widget) -> None:
    run_btn.invoke()
    root.update_idletasks()
    root.update()


def _descendants(widget: tk.Misc):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _panel_context(root: tk.Tk) -> tuple[tk.Widget, tk.Button, tk.Text]:
    frame = tk.Frame(root)
    frame.pack(fill=tk.BOTH, expand=True)
    today = datetime.now().date().isoformat()
    entries = {
        today: {
            "Body & Presence": {
                "rating": 7,
                "notes": "walk",
                "checklist": {},
                "metrics": {},
            }
        }
    }
    categories = {"Body & Presence": {"checklist": [], "metrics": []}}
    with patch("ai_insights.ollama_installed", return_value=True):
        with patch("ai_insights.list_installed_models", return_value=["llama3.2:3b"]):
            with patch("ai_insights.start_ollama_daemon", side_effect=_inline_ollama_daemon):
                run_btn = mount_insight_panel(
                        frame,
                        get_theme(False),
                        entries=entries,
                        categories=categories,
                        app_settings={
                            "assistant": {
                                "host": "http://127.0.0.1:11434",
                                "model": DEFAULT_MODEL,
                            }
                        },
                )
    result = next(w for w in _descendants(frame) if isinstance(w, tk.Text))
    return frame, run_btn, result


def _status_var_for_panel(frame: tk.Widget) -> tk.StringVar:
    return getattr(frame, "_insight_status_var")


def _insight_run_finished(run_btn: tk.Widget) -> bool:
    return str(run_btn.cget("text")) == "Get AI Insight" and str(run_btn.cget("state")) == "normal"


def _find_status_label(frame: tk.Widget) -> tk.Widget | None:
    for w in _descendants(frame):
        if getattr(w, "_status_var", None) is not None:
            return w
    return None


def test_stream_five_chunks_in_order(ollama_test_reset):
    chunks = ["alpha ", "beta ", "gamma ", "delta ", "epsilon"]
    expected = "".join(chunks)

    def _stream(**_kwargs):
        def gen():
            for piece in chunks:
                yield {"message": {"content": piece}}

        return gen()

    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)
        client = MagicMock()
        client.chat.side_effect = _stream
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_inline_ollama_daemon):
                    run_btn.invoke()
                    root.update_idletasks()
                    root.update()
                    assert pump_tk_until(
                        root,
                        lambda: _insight_run_finished(run_btn),
                        timeout_s=4.0,
                    )
        body = result.get("1.0", tk.END).strip()
        assert body == expected
        status = _status_var_for_panel(frame).get()
        assert status == "Done."
    finally:
        close_bridge(root)
        root.destroy()


def test_connection_lost_after_two_chunks_shows_banner(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)

        def _stream(**_kwargs):
            def gen():
                yield {"message": {"content": "one "}}
                yield {"message": {"content": "two "}}
                raise httpx.ReadError("gone", request=MagicMock())

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    _invoke_insight(root, run_btn)
                    assert pump_tk_until(
                        root,
                        lambda: INSIGHT_CONNECTION_BANNER in _banner_text(frame),
                        timeout_s=4.0,
                    )
        body = result.get("1.0", tk.END)
        assert "one two" in body
        assert INSIGHT_THINKING_LINE not in body
        assert _insight_run_finished(run_btn)
        status_label = _find_status_label(frame)
        assert status_label is not None
        assert not status_label.winfo_ismapped()
    finally:
        close_bridge(root)
        root.destroy()


def _banner_text(frame: tk.Widget) -> str:
    parts: list[str] = []
    for w in _descendants(frame):
        if isinstance(w, tk.Label) and w.cget("text"):
            parts.append(str(w.cget("text")))
    return "\n".join(parts)


def test_first_token_timeout_shows_timed_out_message(monkeypatch, ollama_test_reset):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS", 0.08)
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)

        release = threading.Event()

        def _hang(**_kwargs):
            def gen():
                release.wait(3.0)
                yield {"message": {"content": "late"}}

            return gen()

        client = MagicMock()
        client.chat.side_effect = _hang
        client._client = MagicMock()
        client._client.close.side_effect = lambda: release.set()
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    _invoke_insight(root, run_btn)
                    assert pump_tk_until(
                        root,
                        lambda: "Timed out waiting for Ollama" in _banner_text(frame),
                        timeout_s=6.0,
                    )
        assert not result.get("1.0", tk.END).strip()
        assert _insight_run_finished(run_btn)
        from ollama_client import ollama_request_in_flight

        assert pump_tk_until(root, lambda: not ollama_request_in_flight(), timeout_s=5.0)
    finally:
        release.set()
        close_bridge(root)
        root.destroy()


def test_scrolled_up_shows_jump_link_and_scrolls_back(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)
        result.configure(height=6)
        root.update_idletasks()
        pieces = ["word "] * 80
        expected = "".join(pieces)

        def _stream(**_kwargs):
            def gen():
                for piece in pieces:
                    yield {"message": {"content": piece}}
                    time.sleep(0.008)

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream

        def _start_scroll(_event=None) -> None:
            try:
                result.yview_moveto(0.0)
            except tk.TclError:
                pass

        result.bind("<Button-1>", _start_scroll, add="+")

        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    _invoke_insight(root, run_btn)
                    assert pump_tk_until(
                        root,
                        lambda: len(result.get("1.0", tk.END)) > 40,
                        timeout_s=4.0,
                    )
                    _start_scroll()
                    try:
                        result.event_generate("<Button-5>")
                    except tk.TclError:
                        pass
                    root.update_idletasks()
                    root.update()
                    assert pump_tk_until(
                        root,
                        lambda: any(
                            INSIGHT_JUMP_LATEST_LABEL in str(w.cget("text"))
                            for w in _descendants(frame)
                            if isinstance(w, (tk.Label, tk.Button))
                        ),
                        timeout_s=6.0,
                    )
                    jump = getattr(frame, "_insight_jump_link", None)
                    assert jump is not None
                    jump.invoke()
                    overlay = jump.master
                    assert pump_tk_until(
                        root,
                        lambda: not overlay.winfo_ismapped(),
                        timeout_s=2.0,
                    )
                    assert pump_tk_until(
                        root,
                        lambda: _insight_run_finished(run_btn),
                        timeout_s=8.0,
                    )
        assert result.get("1.0", tk.END).strip() == expected.strip()
    finally:
        close_bridge(root)
        root.destroy()


def test_streaming_keeps_main_loop_responsive(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, _result = _panel_context(root)

        def _stream(**_kwargs):
            def gen():
                for i in range(24):
                    yield {"message": {"content": f"t{i} "}}
                    time.sleep(0.012)

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    _invoke_insight(root, run_btn)
                    gaps = measure_event_loop_gaps(root, 0.55, tick_ms=10)
        long_gaps = [g for g in gaps if g > HEARTBEAT_MAX_GAP_MS + 15]
        assert not long_gaps, f"streaming stalled Tk loop: {long_gaps[:5]}"
    finally:
        close_bridge(root)
        root.destroy()


def test_thinking_line_after_delay_replaced_by_chunk(monkeypatch, ollama_test_reset):
    import ai_insights as mod

    monkeypatch.setattr(mod, "INSIGHT_STREAM_THINKING_DELAY_MS", 40)
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)
        second_chunk_gate = threading.Event()

        def _stream(**_kwargs):
            def gen():
                time.sleep(0.25)
                yield {"message": {"content": "Hello"}}
                second_chunk_gate.wait(timeout=3.0)
                yield {"message": {"content": "!"}}

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    saw_thinking: list[bool] = []

                    def _saw_thinking_once() -> bool:
                        if INSIGHT_THINKING_LINE in result.get("1.0", tk.END):
                            saw_thinking.append(True)
                        return bool(saw_thinking)

                    _invoke_insight(root, run_btn)
                    assert pump_tk_until(root, _saw_thinking_once, timeout_s=4.0)

                    def _first_chunk_without_thinking() -> bool:
                        body = result.get("1.0", tk.END)
                        return (
                            "Hello" in body
                            and INSIGHT_THINKING_LINE not in body
                            and str(run_btn.cget("text")) == "Stop"
                        )

                    assert pump_tk_until(root, _first_chunk_without_thinking, timeout_s=4.0)
                    second_chunk_gate.set()
                    assert pump_tk_until(
                        root,
                        lambda: _insight_run_finished(run_btn),
                        timeout_s=4.0,
                    )
                    assert INSIGHT_THINKING_LINE not in result.get("1.0", tk.END)
    finally:
        close_bridge(root)
        root.destroy()


def test_turn_timeout_after_partial_keeps_text_in_banner(monkeypatch, ollama_test_reset):
    import ollama_client as oc

    monkeypatch.setattr(oc, "OLLAMA_TURN_TIMEOUT_SECONDS", 0.2)
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)

        def _stream(**_kwargs):
            def gen():
                yield {"message": {"content": "partial "}}
                time.sleep(0.45)
                yield {"message": {"content": "more"}}

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream
        client._client = MagicMock()
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    _invoke_insight(root, run_btn)
                    assert pump_tk_until(
                        root,
                        lambda: "Timed out waiting for Ollama" in _banner_text(frame),
                        timeout_s=8.0,
                    )
        body = result.get("1.0", tk.END)
        assert "partial " in body
        assert "more" not in body
        assert INSIGHT_THINKING_LINE not in body
        assert _insight_run_finished(run_btn)
    finally:
        close_bridge(root)
        root.destroy()


def test_run_insight_async_connection_lost_callback(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    partials: list[str] = []

    def worker() -> None:
        raise OllamaConnectionLost(partial_text="part")

    with patch("ai_insights.collect_recent_context", return_value="ctx"):
        with patch(
            "ai_insights.fetch_insight",
            side_effect=OllamaConnectionLost(partial_text="part"),
        ):
            with patch("ai_insights.start_ollama_daemon", side_effect=_inline_ollama_daemon):
                run_insight_async(
                    root,
                    entries={},
                    categories={},
                    journal_data=None,
                    fitness_settings=None,
                    days=7,
                    kind="weekly_review",
                    model=DEFAULT_MODEL,
                    on_chunk=None,
                    on_connection_lost=partials.append,
                    on_success=lambda _t: None,
                    on_error=lambda _m: pytest.fail("unexpected error"),
                )
    assert pump_tk_until(root, lambda: bool(partials), timeout_s=2.0)
    assert partials == ["part"]
    close_bridge(root)
    root.destroy()


def test_writing_status_while_stream_active(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, _result = _panel_context(root)
        gate = threading.Event()

        def _stream(**_kwargs):
            def gen():
                yield {"message": {"content": "x"}}
                gate.wait(timeout=2.0)
                yield {"message": {"content": "y"}}

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream

        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    _invoke_insight(root, run_btn)
                    assert pump_tk_until(
                        root,
                        lambda: _status_var_for_panel(frame).get() == INSIGHT_STATUS_WRITING,
                        timeout_s=2.0,
                    )
                    assert str(run_btn.cget("text")) == "Stop"
                    gate.set()
                    assert pump_tk_until(
                        root,
                        lambda: _insight_run_finished(run_btn),
                        timeout_s=8.0,
                    )
    finally:
        close_bridge(root)
        root.destroy()


def test_timeout_constant_still_sixty_seconds():
    assert OLLAMA_FIRST_TOKEN_TIMEOUT_SECONDS == 60.0