"""Regression #326 — Replace/Keep bar question stays visible after dialog builder returns."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import pytest
import theme as app_theme

from fitness_ui import (
    REPLACE_QUEUED_SETS_QUESTION,
    ensure_fitness_seeded,
    open_new_session_dialog,
)
from progression.db import FitnessRepository
from tests.conftest import create_tk_root, pump_tk, pump_tk_until
from tests.test_repeat_session_259_regressions import _listbox_texts, _seed_push_vs_bridge

DEFAULT_LOG_DIALOG_WIDTH = 560


def _prepare_dialog(dialog: tk.Toplevel, root: tk.Misc | None = None) -> None:
    """Map a modal child when the test root is withdrawn (Windows CI)."""
    if root is not None:
        try:
            if str(root.state()) == "withdrawn":
                dialog.transient("")
        except tk.TclError:
            pass
    try:
        dialog.deiconify()
        dialog.lift()
    except tk.TclError:
        pass
    dialog.update_idletasks()
    try:
        dialog.update()
    except tk.TclError:
        pass
    if root is not None:
        try:
            root.update_idletasks()
            root.update()
        except tk.TclError:
            pass


def make_repo(tmp_path) -> FitnessRepository:
    return FitnessRepository(str(tmp_path / "fitness.db"))


def _replace_row(dialog: tk.Misc) -> ttk.Frame:
    btn = _replace_bar_button(dialog, "Replace")
    btn_row = btn.master
    if not isinstance(btn_row, ttk.Frame):
        raise AssertionError("Replace button parent is not a frame")
    row = btn_row.master
    if not isinstance(row, ttk.Frame):
        raise AssertionError("Replace button row parent is not replace_row")
    return row


def _replace_bar_button(dialog: tk.Misc, text: str) -> ttk.Button:
    stack = [dialog]
    while stack:
        widget = stack.pop()
        if isinstance(widget, ttk.Button) and widget.cget("text") == text:
            return widget
        try:
            stack.extend(widget.winfo_children())
        except tk.TclError:
            pass
    raise AssertionError(f"Replace/Keep bar button {text!r} not found")


def _replace_bar_question_label(dialog: tk.Misc) -> tk.Widget:
    row = _replace_row(dialog)
    for child in row.winfo_children():
        if isinstance(child, (tk.Label, ttk.Label)):
            return child
    raise AssertionError("Replace row has no question label")


def _show_replace_bar(dialog, tk_root, first_session: str, second_session: str) -> None:
    dialog._integral_repeat_session(first_session)
    pump_tk(tk_root, 20)
    dialog._integral_repeat_session(second_session)
    pump_tk(tk_root, 20)


def _apply_default_log_dialog_geometry(dialog: tk.Toplevel, tk_root) -> None:
    dialog.geometry(f"{DEFAULT_LOG_DIALOG_WIDTH}x720")
    _prepare_dialog(dialog, tk_root)


@pytest.fixture
def tk_root():
    root = create_tk_root()
    yield root
    try:
        for w in list(root.winfo_children()):
            try:
                w.destroy()
            except tk.TclError:
                pass
        root.destroy()
    except tk.TclError:
        pass


def test_replace_keep_question_non_empty_after_dialog_returned(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    push_id, bridge_id = _seed_push_vs_bridge(repo)
    theme = app_theme.get_theme(False)

    dialog = open_new_session_dialog(
        tk_root,
        repo,
        initial_date="2026-11-22",
        theme=theme,
    )
    pump_tk(tk_root, 40)
    _show_replace_bar(dialog, tk_root, push_id, bridge_id)

    lab = _replace_bar_question_label(dialog)
    displayed = str(lab.cget("text"))
    assert displayed == REPLACE_QUEUED_SETS_QUESTION
    assert displayed.strip()
    pump_tk(tk_root, 5)
    assert lab.winfo_reqwidth() > 10


def test_replace_bar_buttons_fit_at_default_dialog_width(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    push_id, bridge_id = _seed_push_vs_bridge(repo)
    theme = app_theme.get_theme(False)

    dialog = open_new_session_dialog(
        tk_root,
        repo,
        initial_date="2026-11-22",
        theme=theme,
    )
    pump_tk(tk_root, 40)
    _show_replace_bar(dialog, tk_root, push_id, bridge_id)
    _apply_default_log_dialog_geometry(dialog, tk_root)

    def _dialog_layout_settled() -> bool:
        _prepare_dialog(dialog, tk_root)
        dialog.update_idletasks()
        return dialog.winfo_width() >= DEFAULT_LOG_DIALOG_WIDTH - 40

    assert pump_tk_until(tk_root, _dialog_layout_settled, timeout_s=8.0)
    assert dialog.winfo_width() >= DEFAULT_LOG_DIALOG_WIDTH - 40

    replace_row = _replace_row(dialog)
    replace_row.update_idletasks()
    row_width = replace_row.winfo_width()
    assert row_width > 10
    row_right = replace_row.winfo_rootx() + row_width

    for label in ("Replace", "Keep current"):
        btn = _replace_bar_button(dialog, label)
        btn.update_idletasks()
        allocated = btn.winfo_width()
        requested = btn.winfo_reqwidth()
        assert allocated >= requested, (
            f"{label!r}: allocated {allocated}px < requested {requested}px"
        )
        btn_right = btn.winfo_rootx() + allocated
        assert btn_right <= row_right + 1, (
            f"{label!r} extends past replace_row ({btn_right} > {row_right})"
        )


def test_replace_bar_keep_current_retains_queued_sets(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    push_id, bridge_id = _seed_push_vs_bridge(repo)
    theme = app_theme.get_theme(False)

    dialog = open_new_session_dialog(
        tk_root,
        repo,
        initial_date="2026-11-22",
        theme=theme,
    )
    pump_tk(tk_root, 40)
    _show_replace_bar(dialog, tk_root, push_id, bridge_id)
    lines_before = _listbox_texts(dialog)

    _replace_bar_button(dialog, "Keep current").invoke()
    pump_tk(tk_root, 20)

    assert _listbox_texts(dialog) == lines_before
    assert not _replace_row_mapped(dialog)


def _replace_row_mapped(dialog: tk.Misc) -> bool:
    try:
        return bool(_replace_row(dialog).winfo_ismapped())
    except AssertionError:
        return False


def test_replace_bar_replace_swaps_queued_sets(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    push_id, bridge_id = _seed_push_vs_bridge(repo)
    theme = app_theme.get_theme(False)

    dialog = open_new_session_dialog(
        tk_root,
        repo,
        initial_date="2026-11-22",
        theme=theme,
    )
    pump_tk(tk_root, 40)
    _show_replace_bar(dialog, tk_root, push_id, bridge_id)

    _replace_bar_button(dialog, "Replace").invoke()
    pump_tk(tk_root, 20)

    lines = _listbox_texts(dialog)
    assert any("3x3" in line or "bridge" in line.lower() for line in lines)
    assert not any("9x9" in line for line in lines)