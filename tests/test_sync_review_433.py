"""Sync review note box dark-mode tokens (issue #433)."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import scrolledtext, ttk
from unittest.mock import MagicMock

import pytest
import sync_review_ui as review_ui
from theme import DARK, LIGHT, get_theme, is_forbidden_chrome_background, reapply_text_widget_colors
from ui_accent import contrast_ratio

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SYNC_REVIEW_UI_SRC = (_REPO_ROOT / "sync_review_ui.py").read_text(encoding="utf-8")


def _note_text_widgets(review_root: tk.Misc) -> list[scrolledtext.ScrolledText]:
    found: list[scrolledtext.ScrolledText] = []

    def walk(widget: tk.Misc) -> None:
        for child in widget.winfo_children():
            if isinstance(child, scrolledtext.ScrolledText):
                found.append(child)
            walk(child)

    walk(review_root)
    return found


def _assert_note_tokens(widget: scrolledtext.ScrolledText, theme: dict, *, dark: bool) -> None:
    root = widget.winfo_toplevel()
    root.update_idletasks()
    bg = str(widget.cget("bg"))
    fg = str(widget.cget("fg"))
    border = str(widget.cget("highlightbackground"))
    assert bg == theme["text_bg"]
    assert fg == theme["text_fg"]
    assert border == theme["card_border"]
    assert contrast_ratio(fg, bg) >= 4.5
    if dark:
        assert bg not in ("#FFFFFF", "#ffffff", "white")
        assert is_forbidden_chrome_background(bg) is False


@pytest.fixture
def review_notes_env(monkeypatch, tmp_path):
    monkeypatch.setenv("INTEGRAL_DATA_DIR", str(tmp_path))
    root = tk.Tk()
    root.withdraw()
    parent = ttk.Frame(root)
    parent.pack(fill=tk.BOTH, expand=True)
    main_body = ttk.Frame(parent)
    main_body.pack(fill=tk.BOTH, expand=True)

    tracker = MagicMock()
    tracker.root = root
    tracker.theme = get_theme(True)
    tracker.sync_conflicts = {"items": []}
    tracker.sync_state = {}
    tracker._shell_content_mode = "sync"

    state = review_ui.mount_sync_review(
        parent,
        tracker,
        main_body=main_body,
        pane_state={},
        on_queue_changed=lambda: None,
    )
    root.update_idletasks()
    yield root, tracker, state
    root.destroy()


def test_sync_review_ui_has_no_card_bg_or_border_theme_keys():
    assert "card_bg" not in _SYNC_REVIEW_UI_SRC
    assert 'theme.get("border"' not in _SYNC_REVIEW_UI_SRC
    assert "get(\"border\"" not in _SYNC_REVIEW_UI_SRC


def test_dark_note_boxes_use_text_tokens(review_notes_env):
    root, tracker, state = review_notes_env
    theme = DARK
    notes = _note_text_widgets(state["review_root"])
    assert len(notes) == 2
    for widget in notes:
        _assert_note_tokens(widget, theme, dark=True)


def test_light_note_boxes_use_text_tokens(review_notes_env):
    root, tracker, state = review_notes_env
    tracker.theme = get_theme(False)
    for widget in _note_text_widgets(state["review_root"]):
        reapply_text_widget_colors(widget, tracker.theme)
    theme = LIGHT
    for widget in _note_text_widgets(state["review_root"]):
        _assert_note_tokens(widget, theme, dark=False)


def test_live_retheme_updates_mounted_note_widgets(review_notes_env):
    root, tracker, state = review_notes_env
    notes = _note_text_widgets(state["review_root"])
    assert len(notes) == 2

    tracker.theme = get_theme(False)
    for widget in notes:
        reapply_text_widget_colors(widget, tracker.theme)
    for widget in notes:
        _assert_note_tokens(widget, LIGHT, dark=False)

    tracker.theme = get_theme(True)
    for widget in notes:
        reapply_text_widget_colors(widget, tracker.theme)
    for widget in notes:
        _assert_note_tokens(widget, DARK, dark=True)