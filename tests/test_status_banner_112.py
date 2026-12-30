"""Tests for status banners and save UX (#112)."""

from __future__ import annotations

import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from inline_validation import validate_rating_1_10
from status_banner import SUCCESS_HIDE_MS, StatusBanner


class TestInlineRatingValidation(unittest.TestCase):
    def test_rating_edge_cases(self):
        for bad in (0, 11, 95, -1, "", "abc"):
            self.assertIsNotNone(validate_rating_1_10(bad))
        for good in (1, 10, "1", "10"):
            self.assertIsNone(validate_rating_1_10(good))


class TestStatusBanner(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        host = tk.Frame(self.root)
        host.pack()
        theme = {
            "success_bg": "#ECFDF5",
            "success": "#047857",
            "error_bg": "#FEE2E2",
            "error": "#B91C1C",
            "warning_bg": "#FEF3C7",
            "fg": "#1A1D21",
            "card_border": "#D8DCE3",
        }
        self.banner = StatusBanner(host, theme)

    def tearDown(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_show_and_dismiss(self):
        self.banner.show_success("Saved.")
        self.root.update()
        self.assertIsNotNone(self.banner._frame)
        self.banner.dismiss()
        self.root.update()
        self.assertIsNone(self.banner._frame)

    def test_auto_hide_success(self):
        self.banner.show_success("Saved.")
        self.root.update()
        self.root.after(SUCCESS_HIDE_MS + 50, self.root.quit)
        self.root.mainloop()
        self.assertIsNone(self.banner._frame)

    def test_auto_hide_info_when_auto_hide_ms_set(self):
        self.banner.show_info("Finish or cancel editing first.", auto_hide_ms=80)
        self.root.update()
        self.assertIsNotNone(self.banner._frame)
        self.assertEqual(self.banner._kind, "info")
        self.root.after(150, self.root.quit)
        self.root.mainloop()
        self.assertIsNone(self.banner._frame)

    def test_info_without_auto_hide_ms_stays_until_dismissed(self):
        self.banner.show_info("Sticky note.")
        self.root.update()
        self.root.after(200, self.root.quit)
        self.root.mainloop()
        self.assertIsNotNone(self.banner._frame)

    def test_success_does_not_replace_error_until_dismissed(self):
        self.banner.show_error("Save failed.")
        self.root.update()
        self.banner.show_success("Saved.")
        self.root.update()
        self.assertEqual(self.banner._kind, "error")
        self.assertIsNotNone(self.banner._deferred_success)
        self.banner.dismiss()
        self.root.update()
        self.assertEqual(self.banner._kind, "success")

    def test_error_replaces_success(self):
        self.banner.show_success("Saved.")
        self.root.update()
        self.banner.show_error("Failed.")
        self.root.update()
        self.assertEqual(self.banner._kind, "error")

    def test_show_success_extra_actions(self):
        fired: list[str] = []

        def open_folder() -> None:
            fired.append("open")

        self.banner.show_success("Backed up.", extra_actions=[("Open folder", open_folder)])
        self.root.update()

        def walk(w):
            yield w
            for child in w.winfo_children():
                yield from walk(child)

        for widget in walk(self.banner._frame):
            if widget.winfo_class() == "TButton" and widget.cget("text") == "Open folder":
                widget.invoke()
                break
        self.root.update()
        self.assertEqual(fired, ["open"])

    def test_set_theme_ignores_destroyed_frame(self):
        theme2 = dict(self.banner._theme)
        theme2["success_bg"] = "#111111"
        self.banner.show_success("Saved.")
        self.root.update()
        self.assertIsNotNone(self.banner._frame)
        self.banner._frame.destroy()
        self.banner.set_theme(theme2)
        self.root.update()

    def _find_close_button(self, parent: tk.Misc):
        for child in parent.winfo_children():
            try:
                if str(child.cget("text")) == "✕":
                    return child
            except tk.TclError:
                pass
            found = self._find_close_button(child)
            if found is not None:
                return found
        return None

    def test_dismiss_error_while_hovering_close_allows_deferred_success_auto_hide(self):
        """Click ✕ with pointer over close — pause depth must reset so success auto-hides."""
        self.banner.show_error("Save failed.")
        self.root.update()
        self.banner.show_success("Saved.")
        self.root.update()
        self.assertEqual(self.banner._kind, "error")
        close_btn = self._find_close_button(self.banner._frame)
        self.assertIsNotNone(close_btn)
        close_btn.event_generate("<Enter>")
        self.root.update()
        self.assertGreater(self.banner._pause_depth, 0)
        close_btn.invoke()
        self.root.update()
        self.assertEqual(self.banner._kind, "success")
        self.assertEqual(self.banner._pause_depth, 0)
        self.root.after(SUCCESS_HIDE_MS + 50, self.root.quit)
        self.root.mainloop()
        self.assertIsNone(self.banner._frame)


class TestSavedMessageboxRemoved(unittest.TestCase):
    def test_no_saved_messagebox_in_fitness_ui(self):
        text = Path("fitness_ui.py").read_text(encoding="utf-8")
        self.assertNotIn('messagebox.showinfo("Saved"', text)
        self.assertNotIn('messagebox.showinfo("Logged"', text)

    def test_no_saved_messagebox_in_save_log(self):
        text = Path("personal_dev_tracker.py").read_text(encoding="utf-8")
        start = text.index("def save_log(")
        end = text.index("\n    def ", start + 1)
        block = text[start:end]
        self.assertNotIn("messagebox.showinfo", block)
        self.assertNotIn('messagebox.showwarning("Date"', block)


class TestSaveFailureBanner(unittest.TestCase):
    def test_save_failure_shows_error_banner(self):
        root = tk.Tk()
        root.withdraw()
        try:
            host = tk.Frame(root)
            host.pack()
            theme = {"error_bg": "#FEE2E2", "error": "#DC2626", "fg": "#111", "card_border": "#ccc"}
            banner = StatusBanner(host, theme)

            from personal_dev_tracker import PersonalDevelopmentTracker

            tracker = SimpleNamespace(
                root=root,
                theme=theme,
                _status_banner=banner,
                _save_after_callbacks=[],
                _save_write_in_progress=False,
                _pending_save_payload=None,
                ensure_status_banner=lambda: banner,
                _notify_save_complete=lambda ok, err: tracker._save_after_callbacks.clear(),
            )
            tracker._show_save_error_banner = lambda err: PersonalDevelopmentTracker._show_save_error_banner(
                tracker, err
            )
            PersonalDevelopmentTracker._finish_save(tracker, False, PermissionError("denied"))
            root.update()
            self.assertEqual(banner._kind, "error")
            self.assertIn("denied", banner._message_var.get())
        finally:
            root.destroy()

    def test_flush_save_monkeypatch_raises(self):
        root = tk.Tk()
        root.withdraw()
        try:
            from paths import data_file
            from personal_dev_tracker import PersonalDevelopmentTracker

            host = tk.Frame(root)
            host.pack()
            theme = {"error_bg": "#FEE2E2", "error": "#DC2626", "fg": "#111", "card_border": "#ccc"}
            banner = StatusBanner(host, theme)
            tracker = SimpleNamespace(
                root=root,
                theme=theme,
                settings={},
                vault_passphrase=None,
                _status_banner=banner,
                _save_after_callbacks=[],
                _save_write_in_progress=False,
                _save_after_id=None,
                _pending_save_payload={"entries": {}},
                ensure_status_banner=lambda: banner,
                _notify_save_complete=lambda ok, err: tracker._save_after_callbacks.clear(),
            )
            tracker._show_save_error_banner = lambda err: PersonalDevelopmentTracker._show_save_error_banner(
                tracker, err
            )
            tracker._invoke_save_callbacks = lambda cbs, ok, err: PersonalDevelopmentTracker._invoke_save_callbacks(
                tracker, cbs, ok, err
            )
            tracker._schedule_chained_flush = lambda sync=False: PersonalDevelopmentTracker._schedule_chained_flush(
                tracker, sync=sync
            )
            tracker._finish_in_flight_save_on_main = (
                lambda ok, err, cbs, *, payload, sync: PersonalDevelopmentTracker._finish_in_flight_save_on_main(
                    tracker, ok, err, cbs, payload=payload, sync=sync
                )
            )
            tracker._guard_journal_before_disk_write = lambda **_kw: None
            tracker._disk_save_worker_thread_is_alive = lambda: False
            tracker._journal_disk_save_worker_busy = (
                lambda: tracker._save_write_in_progress or tracker._disk_save_worker_thread_is_alive()
            )
            with (
                patch(
                    "progression.fitness_store_io.persist_active_profile_fitness_store",
                ),
                patch("personal_dev_tracker.save_data_file", side_effect=OSError("locked")) as mock_save,
            ):
                PersonalDevelopmentTracker._flush_save(tracker, sync=True)
            root.update()
            self.assertEqual(banner._kind, "error")
            self.assertIn("data.json", banner._message_var.get() or data_file())
            self.assertIsNone(tracker._pending_save_payload)
            self.assertEqual(mock_save.call_count, 1)
        finally:
            root.destroy()

    def test_flush_save_locked_does_not_recurse(self):
        root = tk.Tk()
        root.withdraw()
        try:
            from personal_dev_tracker import PersonalDevelopmentTracker

            host = tk.Frame(root)
            host.pack()
            theme = {"error_bg": "#FEE2E2", "error": "#DC2626", "fg": "#111", "card_border": "#ccc"}
            banner = StatusBanner(host, theme)
            tracker = SimpleNamespace(
                root=root,
                theme=theme,
                settings={},
                vault_passphrase=None,
                _status_banner=banner,
                _save_after_callbacks=[],
                _save_write_in_progress=False,
                _save_after_id=None,
                _pending_save_payload={"entries": {}},
                ensure_status_banner=lambda: banner,
            )
            tracker._show_save_error_banner = lambda err: PersonalDevelopmentTracker._show_save_error_banner(
                tracker, err
            )
            tracker._invoke_save_callbacks = lambda cbs, ok, err: PersonalDevelopmentTracker._invoke_save_callbacks(
                tracker, cbs, ok, err
            )
            tracker._schedule_chained_flush = lambda sync=False: PersonalDevelopmentTracker._schedule_chained_flush(
                tracker, sync=sync
            )
            tracker._finish_in_flight_save_on_main = (
                lambda ok, err, cbs, *, payload, sync: PersonalDevelopmentTracker._finish_in_flight_save_on_main(
                    tracker, ok, err, cbs, payload=payload, sync=sync
                )
            )
            tracker._guard_journal_before_disk_write = lambda **_kw: None
            banner_errors: list[str] = []

            def count_errors(err):
                banner_errors.append(str(err))
                PersonalDevelopmentTracker._show_save_error_banner(tracker, err)

            tracker._show_save_error_banner = count_errors
            tracker._disk_save_worker_thread_is_alive = lambda: False
            tracker._journal_disk_save_worker_busy = (
                lambda: tracker._save_write_in_progress or tracker._disk_save_worker_thread_is_alive()
            )
            with (
                patch(
                    "progression.fitness_store_io.persist_active_profile_fitness_store",
                ),
                patch("personal_dev_tracker.save_data_file", side_effect=OSError("locked")) as mock_save,
            ):
                PersonalDevelopmentTracker._flush_save(tracker, sync=True)
            self.assertEqual(mock_save.call_count, 1)
            self.assertEqual(len(banner_errors), 1)
            self.assertIsNone(tracker._pending_save_payload)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
