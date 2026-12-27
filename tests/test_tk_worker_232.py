"""Tk worker bridge (#232)."""

from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import patch

import tkinter as tk

from busy_indicator import HEARTBEAT_MAX_GAP_MS, measure_event_loop_gaps
from tests.conftest import create_tk_root, pump_tk_until
from tk_worker import (
    TK_WORKER_POLL_MS,
    TkWorkerBridge,
    close_bridge,
    get_bridge,
    post_to_ui,
    run_async,
)


class TkWorkerBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = create_tk_root(withdraw=True)
        self.bridge = TkWorkerBridge(self.root)
        self.bridge.start()
        self.main_thread = threading.main_thread()

    def tearDown(self) -> None:
        close_bridge(self.root)
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_messages_delivered_in_order_on_tk_thread(self) -> None:
        order: list[int] = []
        threads_seen: list[int] = []
        posted = threading.Event()

        def worker() -> None:
            for value in range(5):
                self.bridge.post(
                    lambda v=value: (
                        threads_seen.append(threading.get_ident()),
                        order.append(v),
                    )
                )
            posted.set()

        threading.Thread(target=worker, daemon=True).start()
        self.assertTrue(posted.wait(timeout=2.0))
        self.assertTrue(
            pump_tk_until(
                self.root,
                lambda: order == list(range(5)),
                timeout_s=2.0,
            ),
            f"expected ordered delivery, got {order}",
        )
        self.assertTrue(threads_seen)
        self.assertTrue(
            all(tid == threading.get_ident() for tid in threads_seen),
            "callbacks must run on the Tk thread",
        )

    def test_worker_thread_never_invokes_tk_after(self) -> None:
        worker_thread_id: dict[str, int | None] = {"id": None}
        violations: list[str] = []

        root = self.root
        original_after = root.after

        def guarded_after(ms, func=None, *args):  # noqa: ANN001
            if threading.current_thread() is not self.main_thread:
                violations.append(
                    f"after called from {threading.current_thread().name}"
                )
            return original_after(ms, func, *args)

        done = threading.Event()

        def worker() -> None:
            worker_thread_id["id"] = threading.get_ident()
            self.bridge.post(lambda: done.set())

        with patch.object(root, "after", guarded_after):
            threading.Thread(target=worker, daemon=True).start()
            self.assertTrue(
                pump_tk_until(self.root, done.is_set, timeout_s=2.0),
                "worker message not delivered",
            )

        self.assertIsNotNone(worker_thread_id["id"])
        self.assertNotEqual(worker_thread_id["id"], threading.get_ident())
        self.assertFalse(violations, violations)

    def test_destroy_root_with_pending_messages_is_silent(self) -> None:
        errors: list[BaseException] = []
        root = create_tk_root(withdraw=True)
        bridge = get_bridge(root)

        def worker() -> None:
            try:
                for _ in range(20):
                    bridge.post(lambda: None)
                    time.sleep(0.005)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        time.sleep(0.05)
        poll_id = bridge.poll_after_id
        try:
            root.destroy()
        except tk.TclError:
            pass
        thread.join(timeout=2.0)
        self.assertFalse(errors)
        self.assertIsNone(bridge.poll_after_id)
        self.assertTrue(bridge.closed)
        if poll_id is not None:
            self.assertTrue(bridge.closed)

    def test_post_to_ui_from_worker_never_schedules_after(self) -> None:
        violations: list[str] = []
        original_after = self.root.after

        def guarded_after(ms, func=None, *args):  # noqa: ANN001
            if threading.current_thread() is not self.main_thread:
                violations.append("after")
            return original_after(ms, func, *args)

        done = threading.Event()
        get_bridge(self.root)

        def worker() -> None:
            post_to_ui(self.root, done.set)

        with patch.object(self.root, "after", guarded_after):
            threading.Thread(target=worker, daemon=True).start()
            self.assertTrue(
                pump_tk_until(self.root, done.is_set, timeout_s=2.0),
            )
        self.assertFalse(violations)

    def test_poll_interval_constant_and_loop_stays_responsive(self) -> None:
        self.assertEqual(TK_WORKER_POLL_MS, 30)
        bridge = get_bridge(self.root)

        def worker() -> None:
            for i in range(12):
                bridge.post(lambda _i=i: None)
                time.sleep(0.01)

        threading.Thread(target=worker, daemon=True).start()
        gaps = measure_event_loop_gaps(self.root, 0.45, tick_ms=10)
        long_gaps = [g for g in gaps if g > HEARTBEAT_MAX_GAP_MS + 15]
        self.assertFalse(
            long_gaps,
            f"tk worker polling stalled the loop: {long_gaps[:5]}",
        )


class RunAsyncModuleTests(unittest.TestCase):
    def test_run_async_failure_calls_on_error_on_tk_thread(self) -> None:
        root = create_tk_root(withdraw=True)
        self.addCleanup(lambda: (close_bridge(root), root.destroy()))
        errors: list[tuple[BaseException, int]] = []

        def fail() -> None:
            raise RuntimeError("worker failed")

        def on_error(exc: BaseException) -> None:
            errors.append((exc, threading.get_ident()))

        handle = run_async(root, fail, on_error=on_error)
        self.assertTrue(pump_tk_until(root, lambda: bool(errors), timeout_s=2.0))
        handle.thread.join(timeout=2.0)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0][0], RuntimeError)
        self.assertEqual(str(errors[0][0]), "worker failed")
        self.assertEqual(errors[0][1], threading.get_ident())

    def test_personal_dev_tracker_run_async_failure_calls_on_error(self) -> None:
        import personal_dev_tracker as pdt

        root = create_tk_root(withdraw=True)
        self.addCleanup(lambda: (close_bridge(root), root.destroy()))
        errors: list[BaseException] = []

        def fail() -> None:
            raise ValueError("pdt worker failed")

        handle = pdt.run_async(root, fail, on_error=errors.append)
        self.assertTrue(pump_tk_until(root, lambda: bool(errors), timeout_s=2.0))
        handle.thread.join(timeout=2.0)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ValueError)

    def test_failed_insight_panel_reenables_button_and_shows_error(self) -> None:
        from datetime import datetime
        from tkinter import ttk
        from unittest.mock import patch

        import ai_insights
        from theme import get_theme

        root = create_tk_root(withdraw=True)
        self.addCleanup(lambda: (close_bridge(root), root.destroy()))
        frame = ttk.Frame(root)
        frame.pack()
        root.update()

        today = datetime.now().date().strftime("%Y-%m-%d")
        entries = {
            today: {
                "Body & Presence": {
                    "rating": 7,
                    "notes": "Walk.",
                    "checklist": {},
                    "metrics": {},
                },
            },
        }
        categories = {"Body & Presence": {"checklist": [], "metrics": []}}
        status_updates: list[str] = []
        _orig_stringvar_set = tk.StringVar.set

        def _track_stringvar_set(self, value, *args, **kwargs):  # noqa: ANN001
            status_updates.append(str(value))
            return _orig_stringvar_set(self, value, *args, **kwargs)

        def _descendants(widget: tk.Misc):
            for child in widget.winfo_children():
                yield child
                yield from _descendants(child)

        result: tk.Text

        def _label_display_text(label: tk.Misc) -> str:
            pinned = getattr(label, "_status_var", None)
            if pinned is not None:
                try:
                    label.update_idletasks()
                except tk.TclError:
                    pass
                try:
                    text = str(label.cget("text"))
                    if text.strip():
                        return text
                except tk.TclError:
                    pass
            try:
                var_name = str(label.cget("textvariable"))
            except tk.TclError:
                var_name = ""
            if var_name:
                try:
                    return str(label.getvar(var_name))
                except tk.TclError:
                    pass
            try:
                label.update_idletasks()
            except tk.TclError:
                pass
            try:
                text = str(label.cget("text"))
                if text.strip():
                    return text
            except tk.TclError:
                pass
            return ""

        def _collect_label_rows() -> list[dict[str, str]]:
            rows: list[dict[str, str]] = []
            for w in _descendants(frame):
                if w.winfo_class() != "TLabel":
                    continue
                try:
                    var_name = str(w.cget("textvariable"))
                except tk.TclError:
                    var_name = ""
                try:
                    cget_text = str(w.cget("text"))
                except tk.TclError:
                    cget_text = ""
                if var_name:
                    try:
                        textvariable_value = str(w.getvar(var_name))
                    except tk.TclError as exc:
                        textvariable_value = f"<TclError: {exc}>"
                else:
                    textvariable_value = ""
                rows.append(
                    {
                        "cget_text": cget_text,
                        "textvariable": var_name,
                        "textvariable_value": textvariable_value,
                        "display": _label_display_text(w),
                    }
                )
            return rows

        def _find_status_label() -> tk.Misc | None:
            for w in _descendants(frame):
                if getattr(w, "_status_var", None) is not None:
                    return w
            return None

        def _status_label_diagnostics() -> dict[str, object]:
            label = _find_status_label()
            if label is None:
                return {"found": False}
            pinned_var = label._status_var
            rows = [row for row in _collect_label_rows() if row["textvariable"]]
            status_row = next(
                (
                    row
                    for row in rows
                    if row["textvariable"] == str(label.cget("textvariable"))
                ),
                {},
            )
            try:
                cget_text = str(label.cget("text"))
            except tk.TclError:
                cget_text = ""
            return {
                "found": True,
                "pinned_get": str(pinned_var.get()),
                "cget_text": cget_text,
                "row": status_row,
                "display": _label_display_text(label),
            }

        def _diagnostics() -> str:
            labels = _collect_label_rows()
            return (
                f"button_state={run_btn.cget('state')!r}\n"
                f"status_label={_status_label_diagnostics()!r}\n"
                f"status_updates={status_updates!r}\n"
                f"tlabels={labels!r}\n"
                f"result_text={result.get('1.0', tk.END)!r}"
            )

        def insight_failed_ui() -> bool:
            ok, _ = _insight_failure_checks()
            return ok

        def _insight_failure_checks() -> tuple[bool, list[str]]:
            failures: list[str] = []
            state = str(run_btn.cget("state"))
            if state.lower() != "normal":
                failures.append(f"button not normal: {state!r}")
            result_text = result.get("1.0", tk.END)
            if "connection refused" not in result_text:
                failures.append("result missing connection refused")
            status_label = _find_status_label()
            if status_label is None:
                failures.append("status label missing _status_var pin")
                return (False, failures)
            visible_status = _label_display_text(status_label)
            if "Could not complete insight." not in visible_status:
                failures.append(
                    "status label not showing failure text "
                    f"'Could not complete insight.' "
                    f"(status_label={_status_label_diagnostics()!r})"
                )
            if visible_status.startswith("Analyzing"):
                failures.append(
                    f"status label still analyzing ({visible_status!r})"
                )
            return (not failures, failures)

        import os

        timeout_s = 5.0 if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1" else 3.0

        with patch.object(tk.StringVar, "set", _track_stringvar_set):
            with patch("ai_insights.ollama_installed", return_value=True):
                with patch("ai_insights.list_installed_models", return_value=[]):
                    run_btn = ai_insights.mount_insight_panel(
                        frame,
                        get_theme(False),
                        entries=entries,
                        categories=categories,
                        app_settings={
                            "assistant": {
                                "host": "http://127.0.0.1:11434",
                                "model": "llama3.2:3b",
                            }
                        },
                    )
            texts = [w for w in _descendants(frame) if isinstance(w, tk.Text)]
            self.assertTrue(texts)
            result = texts[0]

            with patch("ai_insights.ollama_installed", return_value=True):
                with patch("ai_insights.list_installed_models", return_value=[]):
                    with patch(
                        "ai_insights.fetch_insight",
                        side_effect=RuntimeError(
                            "Ollama error: connection refused"
                        ),
                    ):
                        run_btn.invoke()
                        pumped = pump_tk_until(
                            root, insight_failed_ui, timeout_s=timeout_s
                        )
                        ok, failures = _insight_failure_checks()
                        if not pumped or not ok:
                            self.fail(
                                "insight failure should update status, show error, and "
                                f"re-enable the button; failures={failures!r}\n"
                                f"{_diagnostics()}"
                            )

    def test_personal_dev_tracker_run_async_delegates(self) -> None:
        import personal_dev_tracker as pdt

        root = create_tk_root(withdraw=True)
        self.addCleanup(lambda: (close_bridge(root), root.destroy()))
        seen: list[str] = []

        def work() -> str:
            return "ok"

        handle = pdt.run_async(root, work, on_success=lambda v: seen.append(v))
        self.assertTrue(
            pump_tk_until(root, lambda: seen == ["ok"], timeout_s=2.0),
        )
        handle.cancel()
        handle.thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()