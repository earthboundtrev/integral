"""Always-on-top Quick Capture panel (SPEC-314 + SPEC-315)."""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING

from busy_indicator import (
    BusyIndicator,
    DEFAULT_COOPERATIVE_BATCH_SIZE,
    cooperative_batch_steps,
    run_cooperative_steps,
)
import deep_work as dw
import focus_shield
from integral_logging import log_exception
import quick_capture
import todos
from today_build_errors import open_details_dialog
from category_picker import bind_category_typeahead, resolve_category_name
from theme import FONTS, style_canvas, style_text_widget
import ui_scroll
from ui_scroll import refresh_scroll_region

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

class _CooperativeStepIndicator:
    """run_cooperative_steps hook without covering the panel (#121 UX)."""

    cancel_requested = False

    def start(self, label: str | None = None) -> None:
        self.cancel_requested = False

    def stop(self) -> None:
        pass


QC_BUILD_ERROR_BANNER = "Quick Capture couldn't open, so it's been turned off."
QC_INTERRUPTED_NOTICE = (
    "Quick Capture didn't finish opening last time, so it's off for now."
)


def _show_quick_capture_build_error_banner(tracker: PersonalDevelopmentTracker) -> None:
    state = getattr(tracker, "_qc_build_error_state", None) or {}

    def try_again() -> None:
        tracker.set_quick_capture_enabled(True)

    def show_details() -> None:
        open_details_dialog(
            tracker.root,
            tracker.theme,
            state.get("log_path"),
            state.get("traceback_text"),
        )

    tracker.ensure_status_banner().show_error(
        QC_BUILD_ERROR_BANNER,
        extra_actions=[("Try again", try_again), ("Details", show_details)],
        focusable_actions=True,
    )


def _open_full_todos_list(tracker: PersonalDevelopmentTracker) -> None:
    tracker.set_quick_capture_enabled(False, persist=True)
    tracker._raise_or_open("today")
    entry = getattr(tracker, "_inline_todo_entry", None)
    if entry is not None:
        try:
            if entry.winfo_exists():
                entry.focus_set()
        except tk.TclError:
            pass


def _format_show_more_label(batch: int, hidden_in_section: int) -> str:
    if batch <= 0 or hidden_in_section <= 0:
        return ""
    return f"Show {batch} more ({hidden_in_section} left)"


def quick_capture_panel_is_open(tracker: PersonalDevelopmentTracker) -> bool:
    win = getattr(tracker, "_quick_capture_win", None)
    if win is None:
        return False
    try:
        if not win.winfo_exists():
            return False
    except tk.TclError:
        return False
    if getattr(win, "_qc_building", False):
        return False
    return True


def _make_show_more_row(parent, theme, *, text: str, on_activate) -> ttk.Frame:
    row = ttk.Frame(parent)
    row.pack(fill=tk.X, pady=(4, 2))
    accent = theme.get("accent", "#2F7A7B")
    link = tk.Label(
        row,
        text=text,
        fg=accent,
        bg=theme.get("bg", parent.cget("bg")),
        cursor="hand2",
        font=("Helvetica", 10, "underline"),
        takefocus=1,
    )
    link.pack(anchor="w")

    def activate(_event=None) -> None:
        on_activate()

    link.bind("<Button-1>", activate)
    link.bind("<Return>", activate)
    link.bind("<space>", activate)
    link.bind("<KP_Enter>", activate)
    row._qc_show_more_link = link  # type: ignore[attr-defined]
    return row


QUICK_LOG_CHOICES = (
    ("Life domain log…", "life"),
    ("Journal", "journal"),
    ("Log exercise", "exercise"),
    ("Log daily practice", "practice"),
    ("Fitness Hub", "fitness"),
    ("Body composition", "body"),
    ("Plan tomorrow", "plan"),
    ("Writing projects", "writing"),
)


def open_quick_capture_panel(tracker: PersonalDevelopmentTracker) -> tk.Toplevel:
    existing = getattr(tracker, "_quick_capture_win", None)
    if existing is not None:
        try:
            if existing.winfo_exists():
                if quick_capture.is_quick_capture_building(tracker.settings) and not getattr(
                    existing, "_qc_building", False
                ):
                    tracker.settings = quick_capture.commit_build_success(tracker.settings)
                    tracker.save_data(flush=True)
                existing.lift()
                # Don't steal focus when just refreshing lists
                if getattr(tracker, "_qc_should_focus", False):
                    existing.focus_force()
                tracker._qc_should_focus = False
                # Apply prefill text if set
                prefill = getattr(tracker, "_qc_prefill_text", "")
                if prefill:
                    todo_var = getattr(tracker, "_qc_todo_var", None)
                    if todo_var:
                        todo_var.set(prefill)
                    tracker._qc_prefill_text = ""
                # Trigger a refresh if the rebuild callback exists
                rebuild = getattr(tracker, "_qc_rebuild_todos", None)
                if rebuild:
                    rebuild()
                from ui_modal_grab import register_topmost_modeless

                register_topmost_modeless(tracker, existing)
                return existing
        except tk.TclError:
            pass

    theme = tracker.theme
    win = tk.Toplevel(tracker.root)
    tracker._quick_capture_win = win
    win.title("Quick Capture")
    win.geometry("420x720")
    win.configure(bg=theme["bg"])
    from ui_modal_grab import register_topmost_modeless

    register_topmost_modeless(tracker, win)
    win.resizable(True, True)

    def on_close() -> None:
        # Stop indicator if still running.
        if hasattr(win, '_busy_indicator'):
            win._busy_indicator.stop()
        tracker.set_quick_capture_enabled(False, persist=True)

    win.protocol("WM_DELETE_WINDOW", on_close)
    win._qc_building = True
    win._qc_visible_today_limit = quick_capture.QC_TODO_INITIAL_VISIBLE
    win._qc_visible_upcoming_limit = quick_capture.QC_TODO_INITIAL_VISIBLE

    # Show a delayed busy indicator during build (issue #120).
    # The indicator appears only if the build takes longer than 180 ms.
    busy_host = tk.Frame(win, bg=theme["bg"])
    busy_host.pack(fill=tk.BOTH, expand=True)

    indicator = BusyIndicator(busy_host, label="Loading Quick Capture…", theme=theme, on_cancel=on_close)
    win._busy_indicator = indicator
    indicator.start()

    def _finish_build() -> None:
        try:
            if not win.winfo_exists():
                return
        except tk.TclError:
            return
        tracker.settings = quick_capture.commit_build_success(tracker.settings)
        tracker.save_data(flush=True)
        indicator.stop()
        try:
            busy_host.destroy()
        except tk.TclError:
            pass
        if hasattr(win, "_busy_indicator"):
            delattr(win, "_busy_indicator")

    def _on_build_error(exc: BaseException) -> None:
        try:
            if win.winfo_exists():
                win._qc_building = False
                indicator.stop()
        except tk.TclError:
            pass
        log_path, tb_text = log_exception(exc, context="quick_capture_build")
        tracker._qc_build_error_state = {"log_path": log_path, "traceback_text": tb_text}
        tracker.settings = quick_capture.commit_build_failure(tracker.settings)
        tracker.save_data(flush=True)
        tracker._quick_capture_win = None
        try:
            win.destroy()
        except tk.TclError:
            pass
        _show_quick_capture_build_error_banner(tracker)
        raise exc

    def build_content() -> None:
        try:
            if not win.winfo_exists():
                return
        except tk.TclError:
            return

        qc = _QuickCaptureBuild(tracker, win, theme, on_close)
        build_steps: list = [
            qc._phase_shell,
            qc._phase_deep_work,
            qc._phase_todos,
            qc._phase_rest,
            lambda: qc.append_todo_phases(build_steps),
        ]
        run_cooperative_steps(
            win,
            indicator,
            build_steps,
            on_complete=_finish_build,
            on_step_error=_on_build_error,
        )

    win.after(1, build_content)

    return win


class _QuickCaptureBuild:
    """Cooperative Quick Capture body build (issue #120 / #135)."""

    def __init__(self, tracker, win, theme, on_close) -> None:
        self.tracker = tracker
        self.win = win
        self.theme = theme
        self.on_close = on_close
        self.pad = None
        self.inner = None
        self.canvas = None
        self.refresh_dw_timer = None
        self.rebuild_todo_lists = None
        self.today_list = None
        self.upcoming_list = None
        self._today_items: list = []
        self._upcoming_items: list = []
        self._today_ids: list = []
        self._upcoming_ids: list = []
        self._edit_categories: list = []

    def append_todo_phases(self, steps: list) -> None:
        """Append batched todo row steps after chrome phases (items known post-todos)."""
        steps.extend(
            [
                self._clear_todo_lists,
                *self._todo_row_batch_steps(),
                self._append_show_more_rows,
                self._finish_todo_lists,
                self._phase_finalize,
            ]
        )

    def _visible_limits(self) -> tuple[int, int]:
        win = self.win
        today_lim = int(
            getattr(win, "_qc_visible_today_limit", quick_capture.QC_TODO_INITIAL_VISIBLE)
        )
        upcoming_lim = int(
            getattr(win, "_qc_visible_upcoming_limit", quick_capture.QC_TODO_INITIAL_VISIBLE)
        )
        return today_lim, upcoming_lim

    def _rendered_slices(self) -> tuple[list, list, int, int]:
        today_n, upcoming_n = quick_capture.compute_rendered_todo_counts(
            today_count=len(self._today_items),
            upcoming_count=len(self._upcoming_items),
            visible_today_limit=self._visible_limits()[0],
            visible_upcoming_limit=self._visible_limits()[1],
        )
        return (
            self._today_items[:today_n],
            self._upcoming_items[:upcoming_n],
            today_n,
            upcoming_n,
        )

    def _set_suspend_scroll_refresh(self, suspended: bool) -> None:
        inner = self.inner
        if inner is None:
            return
        inner._suspend_configure_refresh = suspended
        if not suspended and self.canvas is not None:
            refresh = getattr(self.canvas, "_integral_refresh_wheel", None)
            if refresh:
                refresh()

    def _clear_todo_lists(self) -> None:
        self._set_suspend_scroll_refresh(True)
        for child in self.today_list.winfo_children():
            child.destroy()
        for child in self.upcoming_list.winfo_children():
            child.destroy()

    def _todo_row_batch_steps(self) -> tuple:
        win = self.win
        tracker = self.tracker
        today_slice, upcoming_slice, _, _ = self._rendered_slices()

        def today_batch(start: int, end: int) -> None:
            for item in today_slice[start:end]:
                _todo_row(
                    self.today_list,
                    tracker,
                    item,
                    self._persist_todos,
                    self.rebuild_todo_lists,
                    win,
                    sibling_ids=self._today_ids,
                    categories=self._edit_categories,
                )

        def upcoming_batch(start: int, end: int) -> None:
            for item in upcoming_slice[start:end]:
                _todo_row(
                    self.upcoming_list,
                    tracker,
                    item,
                    self._persist_todos,
                    self.rebuild_todo_lists,
                    win,
                    upcoming=True,
                    sibling_ids=self._upcoming_ids,
                    categories=self._edit_categories,
                )

        steps = cooperative_batch_steps(
            len(today_slice),
            DEFAULT_COOPERATIVE_BATCH_SIZE,
            today_batch,
        )
        steps.extend(
            cooperative_batch_steps(
                len(upcoming_slice),
                DEFAULT_COOPERATIVE_BATCH_SIZE,
                upcoming_batch,
            )
        )
        return tuple(steps)

    def _append_show_more_rows(self) -> None:
        win = self.win
        tracker = self.tracker
        theme = self.theme
        today_count = len(self._today_items)
        upcoming_count = len(self._upcoming_items)
        total = quick_capture.todo_list_total(today_count, upcoming_count)
        today_lim, upcoming_lim = self._visible_limits()
        today_render, upcoming_render = quick_capture.compute_rendered_todo_counts(
            today_count=today_count,
            upcoming_count=upcoming_count,
            visible_today_limit=today_lim,
            visible_upcoming_limit=upcoming_lim,
        )
        rendered_total = today_render + upcoming_render
        at_ceiling = rendered_total >= quick_capture.QC_TODO_MAX_VISIBLE_TOTAL and total > rendered_total

        if at_ceiling:
            total_fmt = f"{total:,}"
            text = (
                f"Showing {quick_capture.QC_TODO_MAX_VISIBLE_TOTAL} of {total_fmt}. "
                "Open the full Todos list"
            )

            def open_full() -> None:
                _open_full_todos_list(tracker)

            host = self.today_list if today_count else self.upcoming_list
            _make_show_more_row(host, theme, text=text, on_activate=open_full)
            return

        if today_render < today_count and rendered_total < quick_capture.QC_TODO_MAX_VISIBLE_TOTAL:
            hidden = today_count - today_render
            can_add = min(
                quick_capture.QC_TODO_SHOW_MORE_STEP,
                hidden,
                quick_capture.QC_TODO_MAX_VISIBLE_TOTAL - rendered_total,
            )
            if can_add > 0:
                label = _format_show_more_label(can_add, hidden)

                def show_more_today() -> None:
                    win._qc_after_rebuild_scroll = (
                        self.canvas.yview()[0] if self.canvas is not None else None
                    )
                    win._qc_after_rebuild_focus = ("today", today_render)
                    win._qc_visible_today_limit = today_lim + quick_capture.QC_TODO_SHOW_MORE_STEP
                    self.rebuild_todo_lists()

                _make_show_more_row(self.today_list, theme, text=label, on_activate=show_more_today)

        rendered_total = today_render + upcoming_render
        if upcoming_render < upcoming_count and rendered_total < quick_capture.QC_TODO_MAX_VISIBLE_TOTAL:
            hidden = upcoming_count - upcoming_render
            can_add = min(
                quick_capture.QC_TODO_SHOW_MORE_STEP,
                hidden,
                quick_capture.QC_TODO_MAX_VISIBLE_TOTAL - rendered_total,
            )
            if can_add > 0:
                label = _format_show_more_label(can_add, hidden)

                def show_more_upcoming() -> None:
                    win._qc_after_rebuild_scroll = (
                        self.canvas.yview()[0] if self.canvas is not None else None
                    )
                    win._qc_after_rebuild_focus = ("upcoming", upcoming_render)
                    win._qc_visible_upcoming_limit = (
                        upcoming_lim + quick_capture.QC_TODO_SHOW_MORE_STEP
                    )
                    self.rebuild_todo_lists()

                _make_show_more_row(self.upcoming_list, theme, text=label, on_activate=show_more_upcoming)

    def _finish_todo_lists(self, *, gen: int | None = None) -> None:
        win = self.win
        if gen is not None and getattr(win, "_qc_rebuild_gen", None) != gen:
            return
        if not self.today_list.winfo_children():
            ttk.Label(self.today_list, text="No todos for today.", style="Muted.TLabel").pack(
                anchor="w"
            )
        if not self.upcoming_list.winfo_children():
            ttk.Label(
                self.upcoming_list,
                text="Nothing scheduled ahead.",
                style="Muted.TLabel",
            ).pack(anchor="w")
        self._set_suspend_scroll_refresh(False)
        self.win.update_idletasks()
        refresh_scroll_region(self.canvas, self.inner)

    def _apply_post_rebuild_focus(self) -> None:
        win = self.win
        spec = getattr(win, "_qc_after_rebuild_focus", None)
        if not spec:
            return
        win._qc_after_rebuild_focus = None
        scroll_y = getattr(win, "_qc_after_rebuild_scroll", None)
        win._qc_after_rebuild_scroll = None
        section, row_index = spec
        parent = self.today_list if section == "today" else self.upcoming_list
        if self.canvas is not None and scroll_y is not None:
            try:
                self.canvas.yview_moveto(scroll_y)
            except tk.TclError:
                pass
        todo_rows = [
            child
            for child in parent.winfo_children()
            if not hasattr(child, "_qc_show_more_link")
        ]
        if row_index >= len(todo_rows):
            return
        row = todo_rows[row_index]
        try:
            for child in row.winfo_children():
                if isinstance(child, (ttk.Checkbutton, ttk.Button)):
                    child.focus_set()
                    return
            row.focus_set()
        except tk.TclError:
            pass

    def _schedule_cooperative_todo_rebuild(self) -> None:
        """Refresh todo rows in batches so the UI thread can process wheel input (#121)."""
        win = self.win
        if getattr(win, "_qc_building", False):
            return

        gen = getattr(win, "_qc_rebuild_gen", 0) + 1
        win._qc_rebuild_gen = gen
        win._qc_rebuild_running = True

        self._clear_todo_lists()
        tracker = self.tracker
        today = tracker.today_str()
        self._today_items = todos.items_for_day(tracker.todos, today)
        self._today_ids = [i["id"] for i in self._today_items]
        self._upcoming_items = todos.upcoming_items(tracker.todos, today)
        self._upcoming_ids = [i["id"] for i in self._upcoming_items]
        self._edit_categories = list(tracker.categories.keys())

        def guarded(step_fn):
            def run() -> None:
                if getattr(win, "_qc_rebuild_gen", None) != gen:
                    return
                step_fn()

            return run

        steps: list = [guarded(step) for step in self._todo_row_batch_steps()]
        steps.append(guarded(self._append_show_more_rows))
        steps.append(guarded(lambda: self._finish_todo_lists(gen=gen)))

        indicator = getattr(win, "_qc_rebuild_indicator", None)
        if indicator is None:
            indicator = _CooperativeStepIndicator()
            win._qc_rebuild_indicator = indicator

        def on_complete() -> None:
            if getattr(win, "_qc_rebuild_gen", None) != gen:
                return
            win._qc_rebuild_running = False
            indicator.stop()
            self._apply_post_rebuild_focus()

        indicator.start()
        run_cooperative_steps(win, indicator, steps, on_complete=on_complete)

    def _phase_finalize(self) -> None:
        self.win._qc_building = False
        self.refresh_dw_timer()
        self.win.update_idletasks()
        refresh_scroll_region(self.canvas, self.inner)
        self.canvas.yview_moveto(0)

    def _phase_shell(self) -> None:
        win = self.win
        theme = self.theme
        tracker = self.tracker
        on_close = self.on_close
        # Pin footer first so scroll body cannot eat the whole window.
        footer = ttk.Frame(win, padding=(12, 8))
        footer.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Button(footer, text="Turn off Quick Capture", command=on_close).pack(anchor="e")

        scroll_host = ttk.Frame(win)
        scroll_host.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        outer, self.inner, self.canvas = ui_scroll.make_scrollable_frame(
            scroll_host,
            theme=theme,
            chrome_bg=theme["bg"],
        )
        outer.pack(fill=tk.BOTH, expand=True)

        self.pad = ttk.Frame(self.inner, padding=12)
        self.pad.pack(fill=tk.X, expand=False)

        # FONTS key is "subheading" (not "subtitle") — wrong key crashed build after
        # caching the empty Toplevel, so later opens only lifted a blank shell.
        ttk.Label(self.pad, text="Quick Capture", font=FONTS["subheading"]).pack(anchor="w")
        ttk.Label(
            self.pad,
            text="Todos, links, journal, quick log, and Deep Work — off when you close this.",
            style="Muted.TLabel",
            wraplength=380,
        ).pack(anchor="w", pady=(2, 8))


    def _phase_deep_work(self) -> None:
        win = self.win
        theme = self.theme
        tracker = self.tracker
        on_close = self.on_close
        # --- Deep Work + focus shield ---
        dw_box = ttk.LabelFrame(self.pad, text="Deep Work + focus shield", padding=8)
        dw_box.pack(fill=tk.X, pady=(0, 10))
        dw_timer_var = tk.StringVar(value="Not running")
        ttk.Label(dw_box, textvariable=dw_timer_var, font=FONTS["subheading"]).pack(anchor="w")

        def refresh_dw_timer() -> None:
            session = getattr(tracker, "_deep_work_session", None)
            if session and session.running:
                dw_timer_var.set(f"Remaining {session.format_mmss()}")
            elif getattr(tracker, "_focus_shield", None) and tracker._focus_shield.active:
                dw_timer_var.set("Focus shield on (no timer)")
            else:
                dw_timer_var.set("Not running")
            try:
                if win.winfo_exists():
                    win.after(1000, refresh_dw_timer)
            except tk.TclError:
                pass

        def start_deep_work_flow() -> None:
            if tracker._deep_work_session and tracker._deep_work_session.running:
                messagebox.showinfo(
                    "Deep Work",
                    f"Already running — {tracker._deep_work_session.format_mmss()} left.",
                    parent=win,
                )
                return
            _show_deep_work_shield_dialog(tracker, parent=win)

        def end_deep_work() -> None:
            tracker.end_deep_work(completed=False)
            refresh_dw_timer()

        def extend_deep_work() -> None:
            tracker.extend_deep_work()
            refresh_dw_timer()

        dw_btns = ttk.Frame(dw_box)
        dw_btns.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(dw_btns, text="Start Deep Work…", command=start_deep_work_flow).pack(
            side=tk.LEFT
        )
        ttk.Button(dw_btns, text="+10 min", command=extend_deep_work).pack(side=tk.LEFT, padx=4)
        ttk.Button(dw_btns, text="End", command=end_deep_work).pack(side=tk.LEFT)
        self.refresh_dw_timer = refresh_dw_timer


    def _phase_todos(self) -> None:
        win = self.win
        theme = self.theme
        tracker = self.tracker
        on_close = self.on_close
        pad = self.pad
        canvas = self.canvas
        inner = self.inner
        # --- Today / Upcoming todos (collapsible) ---
        def _make_section(title: str, section_key: str) -> tk.Frame:
            box = ttk.Frame(self.pad)
            box.pack(fill=tk.X, expand=False, pady=(0, 10))
            body = tk.Frame(box, bg=theme["bg"])
            header_var = tk.StringVar()
            state = {"collapsed": quick_capture.is_section_collapsed(tracker.settings, section_key)}

            def render_header() -> None:
                header_var.set(f"{'▸' if state['collapsed'] else '▾'}  {title}")

            def apply_visibility() -> None:
                if state["collapsed"]:
                    body.pack_forget()
                else:
                    body.pack(fill=tk.X, expand=False, pady=(4, 0))
                win.update_idletasks()
                refresh_scroll_region(self.canvas, self.inner)

            def toggle(_event=None) -> None:
                state["collapsed"] = not state["collapsed"]
                tracker.settings = quick_capture.set_section_collapsed(
                    tracker.settings, section_key, state["collapsed"]
                )
                tracker.save_data(flush=True)
                render_header()
                apply_visibility()

            header = ttk.Label(box, textvariable=header_var, style="Subheading.TLabel", cursor="hand2")
            header.pack(fill=tk.X)
            header.bind("<Button-1>", toggle)
            render_header()
            apply_visibility()
            return body

        self.today_list = _make_section("Today’s todos", "today")
        self.upcoming_list = _make_section("Upcoming (scheduled)", "upcoming")

        add_frame = ttk.Frame(self.pad)
        add_frame.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(add_frame, text="New todo").pack(anchor="w")
        new_text = tk.StringVar()

        # Store todo StringVar for external prefill
        tracker._qc_todo_var = new_text

        # Pre-fill text if carried over from inline field
        prefill = getattr(tracker, "_qc_prefill_text", "")
        if prefill:
            new_text.set(prefill)
            tracker._qc_prefill_text = ""

        todo_entry = ttk.Entry(add_frame, textvariable=new_text)
        todo_entry.pack(fill=tk.X, pady=2)
        from inline_validation import focus_first_invalid, make_inline_error_label, set_field_error

        todo_error = make_inline_error_label(add_frame, theme)
        todo_error.pack(anchor="w")
        row = ttk.Frame(add_frame)
        row.pack(fill=tk.X, pady=2)
        cat_error = make_inline_error_label(row, theme)
        ttk.Label(row, text="Work date").pack(side=tk.LEFT)
        date_var = tk.StringVar(value=tracker.today_str())
        ttk.Entry(row, textvariable=date_var, width=12).pack(side=tk.LEFT, padx=6)
        ttk.Label(row, text="Category").pack(side=tk.LEFT, padx=(8, 0))
        cat_names = list(tracker.categories.keys())
        new_cat = tk.StringVar(value="")
        new_cat_combo = ttk.Combobox(row, textvariable=new_cat, width=22)
        new_cat_combo.pack(side=tk.LEFT, padx=4)
        bind_category_typeahead(new_cat_combo, cat_names, allow_blank=True)

        def persist_todos() -> None:
            tracker.todos = todos.normalize_todos(tracker.todos)
            tracker.save_data(flush=True)

        def rebuild_todo_lists() -> None:
            self._schedule_cooperative_todo_rebuild()

        win._qc_build = self
        self._persist_todos = persist_todos
        self.rebuild_todo_lists = rebuild_todo_lists
        tracker._qc_rebuild_todos = rebuild_todo_lists
        today = tracker.today_str()
        self._today_items = todos.items_for_day(tracker.todos, today)
        self._today_ids = [i["id"] for i in self._today_items]
        self._upcoming_items = todos.upcoming_items(tracker.todos, today)
        self._upcoming_ids = [i["id"] for i in self._upcoming_items]
        self._edit_categories = list(tracker.categories.keys())

        def add_todo() -> None:
            text = new_text.get().strip()
            MAX_TODO_LENGTH = 500
            text_err = None
            if not text:
                text_err = "Enter a todo."
            elif len(text) > MAX_TODO_LENGTH:
                text_err = f"Todo text is too long (max {MAX_TODO_LENGTH} characters)."

            category = resolve_category_name(
                new_cat.get(), list(tracker.categories.keys()), allow_blank=True
            )
            cat_err = None
            if category is None:
                cat_err = "Pick a category from the list (or leave blank)."

            work_date = date_var.get().strip() or tracker.today_str()
            add_err = None
            if not text_err and not cat_err:
                try:
                    tracker.todos = todos.add_todo(
                        tracker.todos,
                        text=text,
                        work_date=work_date,
                        category=category,
                    )
                    tracker.settings["last_todo_category"] = category
                except ValueError as exc:
                    add_err = str(exc)

            pairs = [
                (todo_entry, todo_error, text_err or add_err),
                (new_cat_combo, cat_error, cat_err if not text_err and not add_err else None),
            ]
            if focus_first_invalid(pairs):
                return

            set_field_error(todo_error, None)
            set_field_error(cat_error, None)
            persist_todos()
            new_text.set("")
            date_var.set(tracker.today_str())
            new_cat.set("")
            rebuild_todo_lists()

        ttk.Button(add_frame, text="Add todo", style="Accent.TButton", command=add_todo).pack(
            anchor="w", pady=(4, 0)
        )
        todo_entry.bind("<Return>", lambda _event: add_todo())


    def _phase_rest(self) -> None:
        win = self.win
        theme = self.theme
        tracker = self.tracker
        on_close = self.on_close
        pad = self.pad
        canvas = self.canvas
        inner = self.inner
        # --- Quick log launcher ---
        log_box = ttk.LabelFrame(self.pad, text="Quick log", padding=8)
        log_box.pack(fill=tk.X, pady=(0, 10))
        log_type = tk.StringVar(value=QUICK_LOG_CHOICES[0][0])
        ttk.Combobox(
            log_box,
            textvariable=log_type,
            values=[label for label, _ in QUICK_LOG_CHOICES],
            state="readonly",
        ).pack(fill=tk.X)
        log_cat = tk.StringVar(value=list(tracker.categories.keys())[0] if tracker.categories else "")
        ttk.Label(log_box, text="Life domain (when applicable)", style="Muted.TLabel").pack(
            anchor="w", pady=(6, 0)
        )
        log_cat_combo = ttk.Combobox(log_box, textvariable=log_cat)
        log_cat_combo.pack(fill=tk.X, pady=2)
        bind_category_typeahead(log_cat_combo, list(tracker.categories.keys()))

        def open_quick_log() -> None:
            label = log_type.get()
            kind = dict(QUICK_LOG_CHOICES).get(label, "")
            tracker.root.deiconify()
            tracker.root.lift()
            if kind == "life":
                cat = resolve_category_name(log_cat.get(), list(tracker.categories.keys()))
                if not cat:
                    messagebox.showinfo(
                        "Quick log",
                        "Pick a life domain from the list (type to filter, then select a match).",
                        parent=win,
                    )
                    return
                log_cat.set(cat)
                tracker.open_log_dialog(cat)
            elif kind == "journal":
                from journal_ui import show_journal_window

                show_journal_window(tracker, tracker.today_str())
            elif kind == "exercise":
                tracker.show_log_exercise()
            elif kind == "practice":
                tracker.show_log_practice()
            elif kind == "fitness":
                tracker.show_fitness_hub()
            elif kind == "body":
                tracker.show_fitness_hub()
                messagebox.showinfo(
                    "Body composition",
                    "Opened Fitness Hub — use Body Composition from there.",
                    parent=win,
                )
            elif kind == "plan":
                tracker.show_plan_tomorrow()
            elif kind == "writing":
                tracker.show_writing_projects()

        ttk.Button(log_box, text="Open", command=open_quick_log).pack(
            anchor="w", pady=(8, 0)
        )

        # --- Link capture (SPEC-314) ---
        link_box = ttk.LabelFrame(self.pad, text="Link → day entry", padding=8)
        link_box.pack(fill=tk.X, pady=(0, 10))
        url_var = tk.StringVar()
        title_var = tk.StringVar()
        link_cat = tk.StringVar(value=list(tracker.categories.keys())[0] if tracker.categories else "")
        ttk.Entry(link_box, textvariable=url_var).pack(fill=tk.X, pady=2)
        ttk.Entry(link_box, textvariable=title_var).pack(fill=tk.X, pady=2)
        link_cat_combo = ttk.Combobox(link_box, textvariable=link_cat)
        link_cat_combo.pack(fill=tk.X, pady=2)
        bind_category_typeahead(link_cat_combo, list(tracker.categories.keys()))
        link_status = tk.StringVar(value="")
        ttk.Label(link_box, textvariable=link_status, style="Muted.TLabel", wraplength=360).pack(anchor="w")

        def save_link() -> None:
            url = url_var.get().strip()
            category = resolve_category_name(link_cat.get(), list(tracker.categories.keys()))
            if not url or not quick_capture.looks_like_url(url):
                messagebox.showinfo("Quick Capture", "Paste an http(s) URL.", parent=win)
                return
            if not category:
                messagebox.showinfo(
                    "Quick Capture",
                    "Pick a category from the list (type to filter, then select a match).",
                    parent=win,
                )
                return
            link_cat.set(category)
            title = title_var.get().strip()
            if not title and quick_capture.is_youtube_url(url):
                fetched = quick_capture.fetch_youtube_title(url)
                if fetched:
                    title = fetched
                    title_var.set(fetched)
            quick_capture.merge_day_entry_starter(
                tracker.entries,
                date_str=tracker.today_str(),
                category=category,
                url=url,
                title=title,
            )
            tracker._invalidate_caches()
            tracker.save_data(flush=True)
            tracker.refresh_dashboard(full=False)
            link_status.set(f"Saved to {category}.")
            url_var.set("")
            title_var.set("")

        ttk.Button(link_box, text="Save link", command=save_link).pack(
            anchor="w", pady=(4, 0)
        )

        # --- Journal ---
        journal_box = ttk.LabelFrame(self.pad, text="Journal", padding=8)
        journal_box.pack(fill=tk.X, pady=(0, 10))
        seed_text = tk.Text(journal_box, height=3, wrap=tk.WORD, font=FONTS["body"])
        seed_text.pack(fill=tk.X)
        style_text_widget(seed_text, theme)

        def journal_now() -> None:
            seed = seed_text.get("1.0", "end-1c").strip()
            tracker.root.deiconify()
            tracker.root.lift()
            from journal_ui import show_journal_window

            show_journal_window(tracker, tracker.today_str(), seed=seed or None)
            seed_text.delete("1.0", tk.END)

        ttk.Button(journal_box, text="Journal now", command=journal_now).pack(
            anchor="w", pady=(6, 0)
        )


def _todo_row(
    parent, tracker, item, persist, rebuild, win,
    *, upcoming: bool = False, sibling_ids=None, categories=None,
) -> None:
    row = ttk.Frame(parent)
    row.pack(fill=tk.X, pady=2)
    done_var = tk.BooleanVar(value=bool(item["done"]))

    def on_toggle() -> None:
        was_done = bool(item["done"])
        now_done = bool(done_var.get())
        if now_done and not was_done:
            category = (item.get("category") or "").strip()
            if not category:
                # Need a life domain before this can count as day activity (#72).
                done_var.set(False)
                pick_open = getattr(win, "_todo_category_pick_open", None)
                if pick_open is None:
                    pick_open = set()
                    win._todo_category_pick_open = pick_open
                tid = item["id"]
                if tid in pick_open:
                    return
                pick_open.add(tid)

                def after_pick(chosen: str) -> None:
                    tracker.todos = todos.update_todo(
                        tracker.todos,
                        item["id"],
                        category=chosen,
                        done=True,
                    )
                    quick_capture.merge_todo_done_line(
                        tracker.entries,
                        date_str=tracker.today_str(),
                        category=chosen,
                        text=item["text"],
                        todo_id=item["id"],
                    )
                    tracker._invalidate_caches()
                    tracker.refresh_dashboard(full=False)
                    persist()
                    rebuild()

                _pick_category_for_todo_dialog(
                    tracker,
                    item,
                    categories or [],
                    after_pick,
                    win,
                    on_closed=lambda: pick_open.discard(tid),
                )
                return
            tracker.todos = todos.update_todo(tracker.todos, item["id"], done=True)
            quick_capture.merge_todo_done_line(
                tracker.entries,
                date_str=tracker.today_str(),
                category=category,
                text=item["text"],
                todo_id=item["id"],
            )
            tracker._invalidate_caches()
            tracker.refresh_dashboard(full=False)
            persist()
            rebuild()
            return

        tracker.todos = todos.update_todo(tracker.todos, item["id"], done=now_done)
        persist()
        rebuild()

    ttk.Checkbutton(row, variable=done_var, command=on_toggle).pack(side=tk.LEFT)

    def on_remove() -> None:
        tracker.todos = todos.remove_todo(tracker.todos, item["id"])
        persist()
        rebuild()

    def on_move(delta: int) -> None:
        tracker.todos = todos.move_todo(tracker.todos, item["id"], list(sibling_ids or []), delta)
        persist()
        rebuild()

    def on_edit() -> None:
        def after_save() -> None:
            persist()
            rebuild()

        _edit_todo_dialog(tracker, item, categories or [], after_save, win)

    # Right-side controls; pack right-to-left so the visual order is ↑ ↓ ✎ ✕.
    ttk.Button(row, text="✕", width=3, command=on_remove).pack(side=tk.RIGHT)
    ttk.Button(row, text="✎", width=3, command=on_edit).pack(side=tk.RIGHT)
    ttk.Button(row, text="↓", width=3, command=lambda: on_move(1)).pack(side=tk.RIGHT)
    ttk.Button(row, text="↑", width=3, command=lambda: on_move(-1)).pack(side=tk.RIGHT)

    label = item["text"]
    if upcoming:
        label = f"{item['work_date']} — {label}"
    elif item["work_date"] < tracker.today_str() and not item["done"]:
        label = f"(overdue {item['work_date']}) {label}"
    if item.get("category"):
        label = f"{label}  [{item['category']}]"
    ttk.Label(row, text=label, wraplength=200).pack(side=tk.LEFT, fill=tk.X, expand=True)


def _pick_category_for_todo_dialog(
    tracker, item, categories, on_picked, parent, *, on_closed=None
) -> None:
    """Ask for a life domain when completing a todo that has none (#72)."""
    theme = tracker.theme
    dlg = tk.Toplevel(parent)
    dlg.title("Choose life domain")
    dlg.configure(bg=theme["bg"])
    dlg.transient(parent)
    dlg.attributes("-topmost", True)
    dlg.geometry("400x200")
    closed = {"done": False}

    def _notify_closed() -> None:
        if closed["done"]:
            return
        closed["done"] = True
        if on_closed:
            on_closed()

    body = ttk.Frame(dlg, padding=12)
    body.pack(fill=tk.BOTH, expand=True)
    ttk.Label(
        body,
        text=(
            f"“{item.get('text') or 'Todo'}” needs a life domain so it can "
            "count as today’s activity (same idea as Link → day entry)."
        ),
        wraplength=360,
    ).pack(anchor="w", pady=(0, 8))
    ttk.Label(body, text="Life domain").pack(anchor="w")
    cat_var = tk.StringVar(value="")
    cat_combo = ttk.Combobox(body, textvariable=cat_var)
    cat_combo.pack(fill=tk.X, pady=(0, 10))
    bind_category_typeahead(cat_combo, list(categories or []), allow_blank=False)

    btns = ttk.Frame(body)
    btns.pack(fill=tk.X, pady=(8, 0))

    def cancel() -> None:
        _notify_closed()
        dlg.destroy()

    def confirm() -> None:
        category = resolve_category_name(
            cat_var.get(), list(categories or []), allow_blank=False
        )
        if not category:
            messagebox.showwarning(
                "Choose life domain",
                "Pick a life domain from the list.",
                parent=dlg,
            )
            return
        _notify_closed()
        dlg.destroy()
        on_picked(category)

    cancel_btn = ttk.Button(btns, text="Cancel", command=cancel)
    cancel_btn.pack(side=tk.RIGHT)
    complete_btn = ttk.Button(btns, text="Complete", style="Accent.TButton", command=confirm)
    complete_btn.pack(side=tk.RIGHT, padx=(0, 8))
    from ui_accent import wire_dialog_accent_keys

    wire_dialog_accent_keys(dlg, complete_btn, cancel_btn=cancel_btn)
    dlg.protocol("WM_DELETE_WINDOW", cancel)
    dlg.bind("<Destroy>", lambda e: _notify_closed() if e.widget is dlg else None)
    from ui_modal_grab import modal_grab_set

    modal_grab_set(tracker, dlg, parent=parent)
    cat_combo.focus_set()


def _edit_todo_dialog(tracker, item, categories, on_saved, parent) -> None:
    theme = tracker.theme
    dlg = tk.Toplevel(parent)
    dlg.title("Edit todo")
    dlg.configure(bg=theme["bg"])
    dlg.transient(parent)
    dlg.attributes("-topmost", True)
    dlg.geometry("380x250")

    body = ttk.Frame(dlg, padding=12)
    body.pack(fill=tk.BOTH, expand=True)

    ttk.Label(body, text="Text").pack(anchor="w")
    text_var = tk.StringVar(value=item["text"])
    ttk.Entry(body, textvariable=text_var).pack(fill=tk.X, pady=(0, 6))

    ttk.Label(body, text="Work date (YYYY-MM-DD)").pack(anchor="w")
    date_var = tk.StringVar(value=item["work_date"])
    ttk.Entry(body, textvariable=date_var, width=14).pack(anchor="w", pady=(0, 6))

    ttk.Label(body, text="Category").pack(anchor="w")
    cat_var = tk.StringVar(value=item.get("category", ""))
    cat_combo = ttk.Combobox(body, textvariable=cat_var)
    cat_combo.pack(fill=tk.X, pady=(0, 6))
    bind_category_typeahead(cat_combo, list(categories or []), allow_blank=True)

    def save() -> None:
        category = resolve_category_name(
            cat_var.get(), list(categories or []), allow_blank=True
        )
        if category is None:
            messagebox.showwarning(
                "Edit todo",
                "Pick a category from the list (or leave blank).",
                parent=dlg,
            )
            return
        try:
            tracker.todos = todos.update_todo(
                tracker.todos,
                item["id"],
                text=text_var.get().strip(),
                work_date=date_var.get().strip(),
                category=category,
            )
        except (ValueError, KeyError) as exc:
            messagebox.showwarning("Edit todo", str(exc), parent=dlg)
            return
        dlg.destroy()
        on_saved()

    footer = ttk.Frame(dlg, padding=12)
    footer.pack(fill=tk.X, side=tk.BOTTOM)
    save_btn = ttk.Button(footer, text="Save", style="Accent.TButton", command=save)
    save_btn.pack(side=tk.LEFT)
    cancel_btn = ttk.Button(footer, text="Cancel", command=dlg.destroy)
    cancel_btn.pack(side=tk.RIGHT)
    from ui_accent import wire_dialog_accent_keys

    wire_dialog_accent_keys(dlg, save_btn, cancel_btn=cancel_btn)


def _show_deep_work_shield_dialog(tracker: PersonalDevelopmentTracker, *, parent) -> None:
    """Start Deep Work with optional focus shield.

    Uses a pinned footer + scrollable body so a long app list cannot clip Start
    (#80). Same pattern as ``ui_scroll.create_dialog_shell`` / deep_work_ui.
    """
    theme = tracker.theme
    dlg, body, footer, canvas, refresh_scroll = ui_scroll.create_dialog_shell(
        parent,
        title="Start Deep Work",
        geometry="460x520",
        minsize=(420, 360),
        bg=theme["bg"],
        transient=True,
    )
    dlg.attributes("-topmost", True)
    style_canvas(canvas, theme)

    settings = dw.normalize_deep_work_settings(tracker.settings)
    minutes_var = tk.IntVar(value=int(settings["last_minutes"]))
    use_shield = tk.BooleanVar(value=focus_shield.is_supported())

    pad = ttk.Frame(body, padding=12)
    pad.pack(fill=tk.BOTH, expand=True)
    ttk.Label(pad, text="Duration (minutes)").pack(anchor="w")
    ttk.Spinbox(pad, from_=1, to=240, textvariable=minutes_var, width=8).pack(anchor="w", pady=4)

    shield_frame = ttk.LabelFrame(pad, text="Focus shield — minimize these apps", padding=8)
    shield_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
    ttk.Checkbutton(
        shield_frame,
        text="Enable focus shield (Windows)",
        variable=use_shield,
    ).pack(anchor="w")

    checks: list[tuple[tk.BooleanVar, focus_shield.WindowInfo]] = []
    list_host = ttk.Frame(shield_frame)
    list_host.pack(fill=tk.BOTH, expand=True, pady=6)
    if focus_shield.is_supported():
        windows = focus_shield.list_top_level_windows(exclude_pids={os.getpid()})
        # Limit list length for UI
        for info in windows[:40]:
            var = tk.BooleanVar(value=True)
            checks.append((var, info))
            ttk.Checkbutton(
                list_host,
                text=f"{info.process_name}: {info.title[:50]}",
                variable=var,
            ).pack(anchor="w")
        if not windows:
            ttk.Label(list_host, text="No other windows found.", style="Muted.TLabel").pack(anchor="w")
    else:
        use_shield.set(False)
        ttk.Label(
            list_host,
            text="Focus shield is Windows-only. Timer still works.",
            style="Muted.TLabel",
            wraplength=400,
        ).pack(anchor="w")

    def on_start() -> None:
        try:
            minutes = int(minutes_var.get())
        except (TypeError, ValueError, tk.TclError):
            messagebox.showwarning("Deep Work", "Enter a valid duration.", parent=dlg)
            return
        if minutes < 1:
            messagebox.showwarning("Deep Work", "Duration must be at least 1 minute.", parent=dlg)
            return
        tracker.settings = dw.apply_deep_work_settings(
            tracker.settings,
            {"last_minutes": minutes, "reduce_chrome": True},
        )
        tracker.save_data(flush=True)
        minimize = [info for var, info in checks if var.get()] if use_shield.get() else []
        dlg.destroy()
        tracker.start_deep_work(minutes, focus_minimize_windows=minimize or None)

    start_btn = ttk.Button(footer, text="Start", style="Accent.TButton", command=on_start)
    start_btn.pack(side=tk.LEFT)
    cancel_btn = ttk.Button(footer, text="Cancel", command=dlg.destroy)
    cancel_btn.pack(side=tk.RIGHT)
    from ui_accent import wire_dialog_accent_keys

    wire_dialog_accent_keys(dlg, start_btn, cancel_btn=cancel_btn)
    refresh_scroll()
    dlg.update_idletasks()


def close_quick_capture_panel(tracker: PersonalDevelopmentTracker) -> None:
    win = getattr(tracker, "_quick_capture_win", None)
    tracker._quick_capture_win = None
    if win is not None:
        from ui_modal_grab import unregister_topmost_modeless

        unregister_topmost_modeless(tracker, win)
    if win is None:
        return
    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass
