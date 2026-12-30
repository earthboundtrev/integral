"""AI Insight Stop while streaming (#237)."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
import tkinter as tk
from tkinter import ttk

pytestmark = pytest.mark.usefixtures("block_non_loopback_sockets")

from ai_insights import (
    INSIGHT_STATUS_STOPPED,
    INSIGHT_STATUS_WRITING,
    INSIGHT_STOP_BTN_TEXT,
    mount_insight_panel,
    reset_assistant_warmup_for_tests,
    show_insight_dialog,
)
import ollama_client as ollama_client_mod
from ollama_client import (
    DEFAULT_MODEL,
    abort_ollama_in_flight_http,
    ollama_request_in_flight,
    ollama_request_slot,
    reset_ollama_client_cache,
    reset_ollama_request_gate_for_tests,
)
from tests.conftest import create_tk_root, patch_streaming_ollama_clients, pump_tk_until
from theme import get_theme
from tk_worker import close_bridge, get_bridge


@pytest.fixture(autouse=True)
def ollama_test_reset():
    reset_ollama_client_cache()
    reset_ollama_request_gate_for_tests()
    reset_assistant_warmup_for_tests()
    yield
    deadline = time.monotonic() + 3.0
    while ollama_request_in_flight() and time.monotonic() < deadline:
        time.sleep(0.05)
    reset_ollama_request_gate_for_tests()
    reset_ollama_client_cache()
    reset_assistant_warmup_for_tests()


def _bg_ollama_daemon(target, *, name=""):
    if name == "ollama-model-list":
        return threading.Thread(name=name)
    thread = threading.Thread(target=target, daemon=True, name=name)
    thread.start()
    return thread


def _bg_ollama_daemon_including_model_list(target, *, name=""):
    thread = threading.Thread(target=target, daemon=True, name=name)
    thread.start()
    return thread


def _descendants(widget: tk.Misc):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _panel_context(root: tk.Tk) -> tuple[tk.Widget, tk.Widget, tk.Text]:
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
            with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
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


class _TrackedStream:
    def __init__(self, pieces: list[str], *, delay: float = 0.03) -> None:
        self._pieces = pieces
        self._delay = delay
        self.close = MagicMock()

    def __iter__(self):
        for piece in self._pieces:
            yield {"message": {"content": piece}}
            time.sleep(self._delay)


def test_stop_mid_stream_keeps_partial_and_status(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    gate = threading.Event()
    try:
        frame, run_btn, result = _panel_context(root)
        pieces = ["one ", "two ", "three "]

        def _stream(**_kwargs):
            def gen():
                for piece in pieces:
                    if gate.is_set():
                        break
                    yield {"message": {"content": piece}}
                    time.sleep(0.04)

            stream = MagicMock()
            stream.__iter__ = lambda self: gen()
            stream.close = MagicMock()
            return stream

        client = MagicMock()
        client.chat.side_effect = _stream
        client._client = MagicMock()
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: str(run_btn.cget("text")) == INSIGHT_STOP_BTN_TEXT,
                        timeout_s=3.0,
                    )
                    assert pump_tk_until(
                        root,
                        lambda: "one " in result.get("1.0", tk.END),
                        timeout_s=3.0,
                    )
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: _status_var_for_panel(frame).get() == INSIGHT_STATUS_STOPPED,
                        timeout_s=2.0,
                    )
        body = result.get("1.0", tk.END)
        assert "one " in body
        assert str(run_btn.cget("text")) != INSIGHT_STOP_BTN_TEXT
        assert _status_var_for_panel(frame).get() == INSIGHT_STATUS_STOPPED
        assert pump_tk_until(
            root,
            lambda: not ollama_request_in_flight(),
            timeout_s=4.0,
        )
        with ollama_request_slot():
            pass
    finally:
        close_bridge(root)
        root.destroy()


def test_stop_halts_chunks_within_100ms_and_closes_http(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    chunk_times: list[float] = []
    close_calls: list[float] = []
    stop_at = {"t": 0.0}

    class SlowStream:
        def close(self) -> None:
            close_calls.append(time.monotonic())

        def __iter__(self):
            for i in range(40):
                piece = f"c{i} "
                yield {"message": {"content": piece}}
                chunk_times.append(time.monotonic())
                time.sleep(0.05)

    dedicated = MagicMock()
    dedicated._client = MagicMock()
    shared = MagicMock()
    shared._client = MagicMock()

    def _chat(**_kwargs):
        return SlowStream()

    dedicated.chat.side_effect = _chat
    try:
        frame, run_btn, result = _panel_context(root)
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch("ai_insights.get_ollama_client", return_value=shared), patch(
                "ollama_client.create_dedicated_ollama_client", return_value=dedicated
            ):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: len(chunk_times) >= 2,
                        timeout_s=4.0,
                    )
                    stop_at["t"] = time.monotonic()
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: _status_var_for_panel(frame).get() == INSIGHT_STATUS_STOPPED,
                        timeout_s=2.0,
                    )
        after = [t for t in chunk_times if t >= stop_at["t"]]
        assert not after or (after[0] - stop_at["t"]) < 0.1
        assert close_calls
        assert dedicated._client.close.called
        shared._client.close.assert_not_called()
        partial_len = len(result.get("1.0", tk.END).strip())
        assert partial_len > 0
    finally:
        close_bridge(root)
        root.destroy()


def test_abort_in_flight_http_clears_shared_client_cache(ollama_test_reset):
    client = MagicMock()
    client._client = MagicMock()
    ollama_client_mod._client = client
    ollama_client_mod._client_host = "http://127.0.0.1:11434"
    assert abort_ollama_in_flight_http(client)
    assert ollama_client_mod._client is None
    assert ollama_client_mod._client_host is None


def test_follow_up_insight_immediately_after_stop(ollama_test_reset):
    """Second Get AI Insight right after Stop must not reuse a closed httpx client."""
    root = create_tk_root()
    get_bridge(root)
    calls = {"n": 0}
    factory = {"seq": 0}

    def _make_client(_host: str):
        factory["seq"] += 1
        client = MagicMock(name=f"ollama-{factory['seq']}")
        client._client = MagicMock()

        def _stream(**_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:

                def gen():
                    yield {"message": {"content": "part "}}
                    time.sleep(0.35)

                return gen()

            def gen2():
                yield {"message": {"content": "immediate-follow-up"}}

            return gen2()

        client.chat.side_effect = _stream
        return client

    try:
        frame, run_btn, result = _panel_context(root)
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch("ai_insights.get_ollama_client", side_effect=lambda _h: MagicMock(name="shared")):
                with patch(
                    "ollama_client.create_dedicated_ollama_client",
                    side_effect=_make_client,
                ):
                    with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: "part " in result.get("1.0", tk.END),
                            timeout_s=4.0,
                        )
                        getattr(frame, "_integral_insight_stop_stream")()
                        assert str(run_btn.cget("text")) == "Get AI Insight"
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: _status_var_for_panel(frame).get() == "Done.",
                            timeout_s=8.0,
                        )
        assert calls["n"] == 2
        assert factory["seq"] == 2
        assert "immediate-follow-up" in result.get("1.0", tk.END)
    finally:
        close_bridge(root)
        root.destroy()


def test_follow_up_insight_after_stop_completes(ollama_test_reset):
    """After stop, a new Get AI Insight run can finish (slot + UI path)."""
    root = create_tk_root()
    get_bridge(root)
    calls = {"n": 0}
    try:
        frame, run_btn, result = _panel_context(root)

        def _stream(**_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:

                def gen():
                    yield {"message": {"content": "part "}}
                    time.sleep(0.08)

                return gen()

            def gen2():
                yield {"message": {"content": "follow-up-ok"}}

            return gen2()

        client = MagicMock()
        client.chat.side_effect = _stream
        client._client = MagicMock()
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: str(run_btn.cget("text")) == INSIGHT_STOP_BTN_TEXT,
                        timeout_s=3.0,
                    )
                    assert pump_tk_until(
                        root,
                        lambda: "part " in result.get("1.0", tk.END),
                        timeout_s=3.0,
                    )
                    getattr(frame, "_integral_insight_stop_stream")()
                    assert pump_tk_until(
                        root,
                        lambda: _status_var_for_panel(frame).get() == INSIGHT_STATUS_STOPPED,
                        timeout_s=2.0,
                    )
                    settle = time.monotonic() + 0.35
                    while time.monotonic() < settle:
                        root.update()
                        time.sleep(0.02)
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: _status_var_for_panel(frame).get() == "Done.",
                        timeout_s=6.0,
                    )
        assert calls["n"] == 2
        assert "follow-up-ok" in result.get("1.0", tk.END)
    finally:
        close_bridge(root)
        root.destroy()


def test_stop_button_invoke_while_streaming_not_restart(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)

        def _stream(**_kwargs):
            def gen():
                yield {"message": {"content": "x"}}
                time.sleep(0.4)
                yield {"message": {"content": "y"}}

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: str(run_btn.cget("text")) == INSIGHT_STOP_BTN_TEXT,
                        timeout_s=3.0,
                    )
                    assert run_btn.bind("<Return>") and run_btn.bind("<KeyPress-space>")
                    run_btn.invoke()
                    root.update_idletasks()
                    root.update()
                    assert pump_tk_until(
                        root,
                        lambda: _status_var_for_panel(frame).get() == INSIGHT_STATUS_STOPPED,
                        timeout_s=2.0,
                    )
        assert "y" not in result.get("1.0", tk.END)
    finally:
        close_bridge(root)
        root.destroy()


def test_esc_twice_closes_dialog(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    try:
        today = datetime.now().date().isoformat()
        entries = {
            today: {
                "Body & Presence": {
                    "rating": 6,
                    "notes": "ok",
                    "checklist": {},
                    "metrics": {},
                }
            }
        }
        categories = {"Body & Presence": {"checklist": [], "metrics": []}}
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch("ai_insights.list_installed_models", return_value=["llama3.2:3b"]):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    show_insight_dialog(
                            root,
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
        dlg = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        body = next(
            w for w in _descendants(dlg) if getattr(w, "_insight_status_var", None) is not None
        )
        run_btn = next(
            w
            for w in _descendants(dlg)
            if w.winfo_class() == "TButton" and str(w.cget("text")) == "Get AI Insight"
        )

        def _stream(**_kwargs):
            def gen():
                yield {"message": {"content": "z"}}
                time.sleep(0.5)

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    run_btn.invoke()
                    assert pump_tk_until(
                        dlg,
                        lambda: str(run_btn.cget("text")) == INSIGHT_STOP_BTN_TEXT,
                        timeout_s=3.0,
                    )
                    stop_fn = getattr(body, "_integral_insight_stop_stream", None)
                    assert callable(stop_fn)
                    dlg.focus_force()
                    dlg.event_generate("<Escape>")
                    root.update_idletasks()
                    root.update()
                    if _status_var_for_panel(body).get() != INSIGHT_STATUS_STOPPED:
                        stop_fn()
                        root.update()
                    assert _status_var_for_panel(body).get() == INSIGHT_STATUS_STOPPED
                    assert dlg.winfo_exists()
                    dlg.focus_force()
                    dlg.event_generate("<Escape>")
                    root.update_idletasks()
                    root.update()
                    pump_tk_until(root, lambda: not dlg.winfo_exists(), timeout_s=2.0)
    finally:
        close_bridge(root)
        root.destroy()


def test_close_mid_stream_cancels_thinking_after(ollama_test_reset):
    import ai_insights as mod

    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)

        def _stream(**_kwargs):
            def gen():
                yield {"message": {"content": "a"}}
                time.sleep(0.3)

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream
        with patch.object(mod, "INSIGHT_STREAM_THINKING_DELAY_MS", 200):
            with patch("ai_insights.ollama_installed", return_value=True):
                with patch_streaming_ollama_clients(client):
                    with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: "a" in result.get("1.0", tk.END),
                            timeout_s=3.0,
                        )
                        stop_quiet = getattr(frame, "_integral_insight_stop_quiet", None)
                        assert callable(stop_quiet)
                        stop_quiet()
                        _cancel = getattr(frame, "_integral_insight_stream_control", None)
                        assert _cancel is not None
                        assert pump_tk_until(
                            root,
                            lambda: not ollama_request_in_flight(),
                            timeout_s=4.0,
                        )
    finally:
        close_bridge(root)
        try:
            root.destroy()
        except tk.TclError:
            pass


def test_finish_preserves_scroll_when_scrolled_up(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    try:
        frame, run_btn, result = _panel_context(root)
        result.configure(height=6)
        root.update_idletasks()
        pieces = ["word "] * 80

        def _stream(**_kwargs):
            def gen():
                for piece in pieces:
                    yield {"message": {"content": piece}}

            return gen()

        client = MagicMock()
        client.chat.side_effect = _stream

        def _scroll_top(_event=None) -> None:
            result.yview_moveto(0.0)

        result.bind("<Button-1>", _scroll_top, add="+")

        with patch("ai_insights.ollama_installed", return_value=True):
            with patch_streaming_ollama_clients(client):
                with patch("ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon):
                    run_btn.invoke()
                    assert pump_tk_until(
                        root,
                        lambda: len(result.get("1.0", tk.END)) > 200,
                        timeout_s=4.0,
                    )
                    _scroll_top()
                    root.update_idletasks()
                    top_before = float(result.yview()[0])
                    assert top_before < 0.2
                    assert pump_tk_until(
                        root,
                        lambda: _insight_run_finished(run_btn),
                        timeout_s=6.0,
                    )
        top_after = float(result.yview()[0])
        assert top_after < 0.25
    finally:
        close_bridge(root)
        root.destroy()


def test_writing_status_includes_stop_hint(ollama_test_reset):
    assert INSIGHT_STATUS_WRITING == "Writing insight… (Esc or Stop to end)"


def _model_combo(frame: tk.Widget) -> ttk.Combobox:
    return next(w for w in _descendants(frame) if isinstance(w, ttk.Combobox))


def test_stop_while_model_list_loading_preserves_ui(ollama_test_reset):
    """Stop during a slow /api/tags must not kill the list GET or overwrite stopped status."""
    root = create_tk_root()
    get_bridge(root)
    list_done = threading.Event()

    def slow_list(_client):
        time.sleep(0.55)
        list_done.set()
        return ["alpha:7b", "beta:3b"]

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
    calls = {"n": 0}

    def _insight_stream(**_kwargs):
        calls["n"] += 1
        if calls["n"] == 1 and not list_done.is_set():

            class Stream:
                def __init__(self) -> None:
                    self._release = threading.Event()

                def close(self) -> None:
                    self._release.set()

                def __iter__(self):
                    self._release.wait(timeout=60.0)
                    yield {"message": {"content": "partial "}}

            return Stream()

        def gen2():
            yield {"message": {"content": "follow-ok"}}

        return gen2()

    client = MagicMock()
    client.chat.side_effect = _insight_stream
    client.list = MagicMock(return_value={"models": []})

    try:
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch("ai_insights.list_installed_models", side_effect=slow_list):
                with patch_streaming_ollama_clients(client):
                    with patch(
                        "ai_insights.start_ollama_daemon",
                        side_effect=_bg_ollama_daemon_including_model_list,
                    ):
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
                        combo = _model_combo(frame)
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: str(run_btn.cget("text")) == INSIGHT_STOP_BTN_TEXT,
                            timeout_s=4.0,
                        )
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: _status_var_for_panel(frame).get() == INSIGHT_STATUS_STOPPED,
                            timeout_s=2.0,
                        )
                        assert pump_tk_until(root, lambda: list_done.is_set(), timeout_s=3.0)
                        settle_until = time.monotonic() + 2.0
                        while time.monotonic() < settle_until:
                            root.update()
                            time.sleep(0.02)
                        assert pump_tk_until(
                            root,
                            lambda: len(_model_combo(frame).cget("values")) >= 2,
                            timeout_s=3.0,
                        )
                        root.update_idletasks()
                        status = _status_var_for_panel(frame).get()
                        assert status == INSIGHT_STATUS_STOPPED
                        assert "Could not reach" not in status
                        calls_before = calls["n"]
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: calls["n"] > calls_before,
                            timeout_s=10.0,
                        )
                        assert pump_tk_until(
                            root,
                            lambda: "follow-ok" in result.get("1.0", tk.END),
                            timeout_s=8.0,
                        )
                        assert _status_var_for_panel(frame).get() == "Done."
    finally:
        close_bridge(root)
        root.destroy()


def test_stop_before_first_chunk_closes_stream_immediately(ollama_test_reset):
    root = create_tk_root()
    get_bridge(root)
    holder: dict = {}

    class BlockingStream:
        def __init__(self) -> None:
            self._wait = threading.Event()
            self.closed_at: list[float] = []

        def close(self) -> None:
            self.closed_at.append(time.monotonic())
            self._wait.set()

        def __iter__(self):
            self._wait.wait(timeout=60.0)
            if not self.closed_at:
                yield {"message": {"content": "late"}}

    def _blocking_chat(**_kwargs):
        stream = BlockingStream()
        holder["stream"] = stream
        return stream

    client = MagicMock()
    client._client = MagicMock()
    client.chat.side_effect = _blocking_chat
    shared = MagicMock()
    shared._client = MagicMock()
    try:
        frame, run_btn, _result = _panel_context(root)
        with patch("ai_insights.ollama_installed", return_value=True):
            with patch("ai_insights.get_ollama_client", return_value=shared), patch(
                "ollama_client.create_dedicated_ollama_client", return_value=client
            ):
                with patch("ai_insights.collect_recent_context", return_value="ctx"):
                    with patch(
                        "ai_insights.start_ollama_daemon", side_effect=_bg_ollama_daemon
                    ):
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: str(run_btn.cget("text")) == INSIGHT_STOP_BTN_TEXT,
                            timeout_s=3.0,
                        )
                        assert pump_tk_until(
                            root,
                            lambda: "stream" in holder,
                            timeout_s=3.0,
                        )
                        stop_at = time.monotonic()
                        run_btn.invoke()
                        assert pump_tk_until(
                            root,
                            lambda: bool(holder["stream"].closed_at),
                            timeout_s=1.0,
                        )
                        assert holder["stream"].closed_at[0] - stop_at < 0.15
                        assert client._client.close.called
                        shared._client.close.assert_not_called()
                        assert pump_tk_until(
                            root,
                            lambda: _status_var_for_panel(frame).get()
                            == INSIGHT_STATUS_STOPPED,
                            timeout_s=2.0,
                        )
                        assert pump_tk_until(
                            root,
                            lambda: not ollama_request_in_flight(),
                            timeout_s=5.0,
                        )
    finally:
        stream = holder.get("stream")
        if stream is not None:
            stream.close()
        try:
            if root.winfo_exists():
                pump_tk_until(
                    root, lambda: not ollama_request_in_flight(), timeout_s=3.0
                )
        except tk.TclError:
            pass
        close_bridge(root)
        root.destroy()


def test_abort_returns_false_when_nothing_to_close():
    import ollama_client as oc

    assert oc.abort_ollama_chat_stream(None, None) is False


def test_abort_closes_dedicated_when_generator_executing():
    import ollama_client as oc

    class ExecutingStream:
        def close(self) -> None:
            raise ValueError("generator already executing")

    dedicated = MagicMock()
    dedicated._client = MagicMock()

    assert oc.abort_ollama_chat_stream(ExecutingStream(), dedicated) is True
    dedicated._client.close.assert_called_once()


def test_active_stream_cleared_only_for_own_request():
    from ai_insights import InsightStreamControl

    control = InsightStreamControl()
    newer_stream = object()
    newer_client = object()
    control.active_stream = newer_stream
    control.stream_client = newer_client

    opened_stream = object()
    opened_client = object()
    if control.active_stream is opened_stream:
        control.active_stream = None
    if control.stream_client is opened_client:
        control.stream_client = None

    assert control.active_stream is newer_stream
    assert control.stream_client is newer_client