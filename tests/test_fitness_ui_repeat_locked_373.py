"""GitHub issue #373 — Repeat queue locked rows, partial save, discard confirm."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import tkinter as tk
from tkinter import ttk

import pytest
import theme as app_theme
from fitness_ui import (
    ensure_fitness_seeded,
    format_save_locked_confirm_body,
    open_new_session_dialog,
    partition_pending_sets_for_save,
    refresh_pending_set_lock_metadata,
)
from progression.db import FitnessRepository
from progression.engine import record_performance
from progression.sessions import create_workout_session, prefill_from_session
from tests.conftest import create_tk_root, pump_tk


def make_repo(tmp_path) -> FitnessRepository:
    return FitnessRepository(str(tmp_path / "fitness.db"))


def _insert_session_raw(repo: FitnessRepository, session_id: str, date: str, created_at: str) -> None:
    with repo.connect() as conn:
        conn.execute(
            """
            INSERT INTO workout_sessions (id, date, notes, duration_minutes, body_weight_kg, created_at)
            VALUES (?, ?, '', NULL, NULL, ?)
            """,
            (session_id, date, created_at),
        )
        conn.commit()


def _insert_set_raw(
    repo: FitnessRepository,
    session_id: str,
    exercise_id: str,
    *,
    sets: int = 3,
    reps: int = 10,
    ordinal: int = 0,
) -> None:
    with repo.connect() as conn:
        conn.execute(
            """
            INSERT INTO workout_sets (
                id, session_id, exercise_id, sets, reps, hold_seconds, weight_kg, form_quality, ordinal, created_at
            ) VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, ?, datetime('now'))
            """,
            (str(uuid4()), session_id, exercise_id, sets, reps, ordinal),
        )
        conn.commit()


def _master_push_step_one(repo: FitnessRepository) -> None:
    exercise = repo.get_exercise("cc1_push_01")
    assert exercise is not None
    reps = int(exercise.mastery_criteria.get("reps", 50))
    record_performance(
        repo,
        "cc1_push_01",
        {"sets": 3, "reps": reps},
        session_id=str(uuid4()),
    )


def _mixed_locked_source_session(repo: FitnessRepository) -> str:
    """Past session: allowed step 1 + later step still locked."""
    session_id = "sess-mixed-373"
    _insert_session_raw(repo, session_id, "2026-01-15", "2026-01-15T10:00:00+00:00")
    _insert_set_raw(repo, session_id, "cc1_push_01", sets=2, reps=8, ordinal=0)
    _insert_set_raw(repo, session_id, "cc1_push_04", sets=2, reps=6, ordinal=1)
    return session_id


def _iter_widgets(root: tk.Misc):
    stack = [root]
    while stack:
        widget = stack.pop()
        yield widget
        try:
            stack.extend(widget.winfo_children())
        except tk.TclError:
            pass


def _buttons_with_text(root: tk.Misc, text: str) -> list[ttk.Button]:
    found: list[ttk.Button] = []
    for widget in _iter_widgets(root):
        if not isinstance(widget, ttk.Button):
            continue
        try:
            if widget.cget("text") == text:
                found.append(widget)
        except tk.TclError:
            continue
    return found


def _labels_with_text(root: tk.Misc, substring: str) -> list[str]:
    texts: list[str] = []
    for widget in _iter_widgets(root):
        if not isinstance(widget, (ttk.Label, tk.Label)):
            continue
        try:
            value = widget.cget("text")
        except tk.TclError:
            continue
        if substring in str(value):
            texts.append(str(value))
    return texts


def _queue_exercise_from_search(dialog: tk.Misc, tk_root: tk.Misc, query: str) -> None:
    for widget in _iter_widgets(dialog):
        if not isinstance(widget, ttk.Entry):
            continue
        try:
            siblings = widget.master.winfo_children()
            if not siblings or not isinstance(siblings[0], ttk.Label):
                continue
            if siblings[0].cget("text") != "Search:":
                continue
            widget.delete(0, tk.END)
            widget.insert(0, query)
            break
        except tk.TclError:
            continue
    pump_tk(tk_root, 25)
    for widget in _iter_widgets(dialog):
        if not isinstance(widget, tk.Listbox):
            continue
        try:
            if int(widget.cget("height")) != 9:
                continue
            if widget.size() <= 0:
                continue
            widget.selection_set(0)
            widget.event_generate("<<ListboxSelect>>")
            break
        except tk.TclError:
            continue
    pump_tk(tk_root, 15)
    add_buttons = _buttons_with_text(dialog, "Add")
    assert add_buttons, "Add button not found for queue exercise"
    add_buttons[0].invoke()
    pump_tk(tk_root, 20)


def _listbox_lines(root: tk.Misc) -> list[str]:
    lines: list[str] = []
    for widget in _iter_widgets(root):
        if isinstance(widget, tk.Listbox):
            try:
                lines.extend(widget.get(0, tk.END))
            except tk.TclError:
                pass
    return lines


def _open_log_dialog(repo: FitnessRepository, tk_root: tk.Tk):
    theme = app_theme.get_theme(False)
    tracker = SimpleNamespace(
        _log_exercise_dialog=None,
        entries={},
        _invalidate_caches=lambda: None,
        refresh_dashboard=lambda: None,
        _refresh_workout_history_view=lambda: None,
    )
    dialog = open_new_session_dialog(
        tk_root,
        repo,
        initial_date="2026-03-01",
        theme=theme,
        tracker=tracker,
    )
    pump_tk(tk_root, 40)
    return dialog, tracker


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


def test_allowed_repeat_save_without_confirm(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    source_id = "sess-allowed"
    _insert_session_raw(repo, source_id, "2026-01-10", "2026-01-10T09:00:00+00:00")
    _insert_set_raw(repo, source_id, "cc1_push_01", sets=3, reps=10)
    before = len(repo.list_workout_sessions(limit=50))

    dialog, _tracker = _open_log_dialog(repo, tk_root)
    dialog._integral_repeat_session(source_id)
    pump_tk(tk_root, 20)
    assert any("From last session" in t for t in _labels_with_text(dialog, "From last session"))

    save_btns = _buttons_with_text(dialog, "Save Session")
    assert save_btns
    save_btns[0].invoke()
    pump_tk(tk_root, 40)

    assert _labels_with_text(dialog, "Save 1 of") == []
    after = [s for s in repo.list_workout_sessions(limit=50) if s.date == "2026-03-01"]
    assert len(after) == 1
    assert len(after[0].id and repo.list_workout_sets(after[0].id)) == 1
    assert before + 1 == len(repo.list_workout_sessions(limit=50))


def test_locked_repeat_shows_save_confirm_and_partial_save(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    _master_push_step_one(repo)
    source_id = _mixed_locked_source_session(repo)

    dialog, tracker = _open_log_dialog(repo, tk_root)
    dialog._integral_repeat_session(source_id)
    pump_tk(tk_root, 20)

    lines = _listbox_lines(dialog)
    assert any("Locked:" in line or "Locked until" in line for line in lines)

    _buttons_with_text(dialog, "Save Session")[0].invoke()
    pump_tk(tk_root, 20)
    titles = _labels_with_text(dialog, "Save 1 of 2")
    assert titles
    body = format_save_locked_confirm_body(
        partition_pending_sets_for_save(repo, prefill_from_session(repo, source_id)[0])[1],
        1,
    )
    assert body.split(".")[0] in " ".join(_labels_with_text(dialog, "is locked"))

    _buttons_with_text(dialog, "Back")[0].invoke()
    pump_tk(tk_root, 10)
    assert dialog.winfo_exists()
    assert len([s for s in repo.list_workout_sessions(limit=50) if s.date == "2026-03-01"]) == 0

    _buttons_with_text(dialog, "Save Session")[0].invoke()
    pump_tk(tk_root, 15)
    dialog.event_generate("<Return>")
    pump_tk(tk_root, 10)
    assert dialog.winfo_exists()
    assert len([s for s in repo.list_workout_sessions(limit=50) if s.date == "2026-03-01"]) == 0

    _buttons_with_text(dialog, "Save Session")[0].invoke()
    pump_tk(tk_root, 15)
    _buttons_with_text(dialog, "Save 1 exercises")[0].invoke()
    pump_tk(tk_root, 40)

    saved = [s for s in repo.list_workout_sessions(limit=50) if s.date == "2026-03-01"]
    assert len(saved) == 1
    sets = repo.list_workout_sets(saved[0].id)
    assert len(sets) == 1
    assert sets[0].exercise_id == "cc1_push_01"


def test_locked_plus_new_add_saves_both_allowed(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    _master_push_step_one(repo)
    source_id = _mixed_locked_source_session(repo)

    dialog, _ = _open_log_dialog(repo, tk_root)
    dialog._integral_repeat_session(source_id)
    pump_tk(tk_root, 20)
    _queue_exercise_from_search(dialog, tk_root, "bridge")
    pump_tk(tk_root, 15)
    lines = _listbox_lines(dialog)
    queued = [line for line in lines if "Bridge" in line or "bridge" in line.lower()]
    assert len(queued) >= 2

    _buttons_with_text(dialog, "Save Session")[0].invoke()
    pump_tk(tk_root, 15)
    save_btn = _buttons_with_text(dialog, "Save 2 exercises")
    assert save_btn, _labels_with_text(dialog, "Save 2 of")
    save_btn[0].invoke()
    pump_tk(tk_root, 40)

    saved = [s for s in repo.list_workout_sessions(limit=50) if s.date == "2026-03-01"]
    assert len(saved) == 1
    exercise_ids = {s.exercise_id for s in repo.list_workout_sets(saved[0].id)}
    assert "cc1_push_01" in exercise_ids
    assert "cc1_bridge_01" in exercise_ids
    assert "cc1_push_04" not in exercise_ids


def test_remove_locked_row_saves_without_confirm(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    _master_push_step_one(repo)
    source_id = _mixed_locked_source_session(repo)

    dialog, _ = _open_log_dialog(repo, tk_root)
    dialog._integral_repeat_session(source_id)
    pump_tk(tk_root, 20)

    lines = _listbox_lines(dialog)
    locked_index = next(i for i, line in enumerate(lines) if "Locked" in line)
    listboxes = [w for w in _iter_widgets(dialog) if isinstance(w, tk.Listbox)]
    preview = listboxes[0]
    preview.selection_clear(0, tk.END)
    preview.selection_set(locked_index)
    _buttons_with_text(dialog, "Remove selected set")[0].invoke()
    pump_tk(tk_root, 15)

    _buttons_with_text(dialog, "Save Session")[0].invoke()
    pump_tk(tk_root, 40)
    assert _labels_with_text(dialog, "Save 1 of") == []
    saved = [s for s in repo.list_workout_sessions(limit=50) if s.date == "2026-03-01"]
    assert len(saved) == 1


def test_repeat_then_close_shows_discard_panel(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    _insert_session_raw(repo, "hist", "2026-01-10", "2026-01-10T09:00:00+00:00")
    _insert_set_raw(repo, "hist", "cc1_push_01")

    dialog, _ = _open_log_dialog(repo, tk_root)
    dialog._integral_repeat_session("hist")
    pump_tk(tk_root, 20)

    with patch("tkinter.messagebox.askyesno") as ask:
        _buttons_with_text(dialog, "Cancel")[0].invoke()
        pump_tk(tk_root, 15)
        ask.assert_not_called()
    assert _labels_with_text(dialog, "Discard this workout?")
    assert dialog.winfo_exists()
    _buttons_with_text(dialog, "Keep working")[0].invoke()
    pump_tk(tk_root, 10)
    assert dialog.winfo_exists()
    assert _listbox_lines(dialog)

    _buttons_with_text(dialog, "Cancel")[0].invoke()
    pump_tk(tk_root, 10)
    _buttons_with_text(dialog, "Discard")[0].invoke()
    pump_tk(tk_root, 10)
    assert not dialog.winfo_exists()


def test_hand_queued_close_uses_same_panel(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    dialog, _ = _open_log_dialog(repo, tk_root)
    _queue_exercise_from_search(dialog, tk_root, "Wall Push")
    pump_tk(tk_root, 15)
    assert _listbox_lines(dialog)

    with patch("tkinter.messagebox.askyesno") as ask:
        _buttons_with_text(dialog, "Cancel")[0].invoke()
        pump_tk(tk_root, 10)
        ask.assert_not_called()
    assert _labels_with_text(dialog, "Discard this workout?")
    _buttons_with_text(dialog, "Keep working")[0].invoke()
    pump_tk(tk_root, 10)
    assert dialog.winfo_exists()


def test_replace_then_close_discard_panel(tmp_path, tk_root):
    repo = make_repo(tmp_path)
    ensure_fitness_seeded(repo)
    _seed_push_vs_bridge = _mixed_locked_source_session  # reuse mixed for queue content
    push_id = "hist-a"
    bridge_id = "hist-b"
    _insert_session_raw(repo, push_id, "2026-01-08", "2026-01-08T09:00:00+00:00")
    _insert_set_raw(repo, push_id, "cc1_push_01", sets=1, reps=5)
    _insert_session_raw(repo, bridge_id, "2026-01-09", "2026-01-09T09:00:00+00:00")
    _insert_set_raw(repo, bridge_id, "cc1_bridge_01", sets=2, reps=3)

    dialog, _ = _open_log_dialog(repo, tk_root)
    dialog._integral_repeat_session(push_id)
    pump_tk(tk_root, 15)
    dialog._integral_repeat_session(bridge_id)
    pump_tk(tk_root, 15)
    _buttons_with_text(dialog, "Replace")[0].invoke()
    pump_tk(tk_root, 15)

    with patch("tkinter.messagebox.askyesno") as ask:
        _buttons_with_text(dialog, "Cancel")[0].invoke()
        pump_tk(tk_root, 10)
        ask.assert_not_called()
    _buttons_with_text(dialog, "Keep working")[0].invoke()
    pump_tk(tk_root, 10)
    _buttons_with_text(dialog, "Cancel")[0].invoke()
    pump_tk(tk_root, 10)
    _buttons_with_text(dialog, "Discard")[0].invoke()
    pump_tk(tk_root, 10)
    assert not dialog.winfo_exists()