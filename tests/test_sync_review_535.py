"""Sync review advances after keep computer version (#535)."""

from __future__ import annotations

import copy
import logging
import tkinter as tk
from tkinter import ttk

import pytest
import sync_conflict_resolve as resolve
import sync_review_copy as review_copy
import sync_review_ui as review_ui
from sync_merge import INCOMING_SOURCE_LABEL, LOCAL_SOURCE_LABEL
from theme import get_theme


def _day_conflict(
    conflict_id: str,
    *,
    date: str,
    category: str,
    computer_notes: str,
    phone_notes: str,
    computer_rating: int = 5,
    phone_rating: int = 6,
) -> dict:
    return {
        "conflict_id": conflict_id,
        "record_key": f"day:{date}:{category}",
        "kind": "day_entry",
        "status": "needs_review",
        "versions": [
            {
                "source": LOCAL_SOURCE_LABEL,
                "content_hash": "1",
                "payload": {
                    "date": date,
                    "category": category,
                    "rating": computer_rating,
                    "checklist": {},
                    "metrics": {},
                    "notes": computer_notes,
                },
            },
            {
                "source": INCOMING_SOURCE_LABEL,
                "content_hash": "2",
                "payload": {
                    "date": date,
                    "category": category,
                    "rating": phone_rating,
                    "checklist": {},
                    "metrics": {},
                    "notes": phone_notes,
                },
            },
        ],
    }


def _collect_buttons(widget: tk.Misc) -> list[ttk.Button]:
    found: list[ttk.Button] = []
    for child in widget.winfo_children():
        if isinstance(child, ttk.Button):
            found.append(child)
        found.extend(_collect_buttons(child))
    return found


def _click_button_text(root: tk.Misc, text: str) -> None:
    for btn in _collect_buttons(root):
        if btn.cget("text") == text:
            btn.invoke()
            root.update_idletasks()
            root.update()
            return
    raise AssertionError(f"button {text!r} not found")


def _confirm_view_visible(root: tk.Misc) -> bool:
    for btn in _collect_buttons(root):
        if btn.cget("text") == "Continue":
            try:
                return bool(btn.winfo_viewable())
            except tk.TclError:
                return False
    return False


def _assert_comparison_view(state: dict[str, object], root: tk.Misc) -> None:
    assert state.get("confirm_mode") is None
    assert not _confirm_view_visible(root)
    labels = {btn.cget("text") for btn in _collect_buttons(root)}
    assert review_copy.KEEP_COMPUTER_LABEL in labels


class _ReviewTrackerStub:
    def __init__(self, root: tk.Tk, sync_items: list[dict]) -> None:
        self.root = root
        self.theme = get_theme(False)
        self.entries: dict = {
            "2026-06-04": {"Body & Presence": {"rating": 5, "notes": "local one"}},
            "2026-06-05": {"Body & Presence": {"rating": 7, "notes": "local two"}},
        }
        self.sync_state: dict = {}
        self.sync_conflicts: dict = {"items": copy.deepcopy(sync_items)}
        self.todos: dict = {"items": []}
        self._shell_content_mode = "sync"
        self._status_banner = None
        self.save_call_count = 0

    def ensure_status_banner(self):
        if self._status_banner is None:

            class _Banner:
                def show_error(self, *_a, **_k):
                    return None

                def show_success(self, *_a, **_k):
                    return None

                def show_info(self, *_a, **_k):
                    return None

            self._status_banner = _Banner()
        return self._status_banner


@pytest.fixture
def two_day_review_env():
    root = tk.Tk()
    root.withdraw()
    parent = ttk.Frame(root)
    parent.pack(fill=tk.BOTH, expand=True)
    main_body = ttk.Frame(parent)
    main_body.pack(fill=tk.BOTH, expand=True)

    items = [
        _day_conflict(
            "c1",
            date="2026-06-04",
            category="Body & Presence",
            computer_notes="keep computer one",
            phone_notes="phone one",
        ),
        _day_conflict(
            "c2",
            date="2026-06-05",
            category="Body & Presence",
            computer_notes="keep computer two",
            phone_notes="phone two",
        ),
    ]
    tracker = _ReviewTrackerStub(root, items)

    def save_data(*, flush=False, on_complete=None, **kwargs) -> None:
        tracker.save_call_count += 1
        if on_complete is not None:
            on_complete(True, None)
        root.update_idletasks()
        root.update()

    tracker.save_data = save_data  # type: ignore[method-assign]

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


def test_keep_computer_advances_to_next_day_entry(caplog, two_day_review_env):
    caplog.set_level(logging.WARNING)
    root, tracker, state = two_day_review_env

    state["open_review"]()
    root.update()
    _assert_comparison_view(state, root)

    _click_button_text(root, review_copy.KEEP_COMPUTER_LABEL)
    assert state.get("confirm_mode") == "computer"
    _click_button_text(root, "Continue")

    assert tracker.save_call_count == 1
    assert not state.get("save_busy")
    _assert_comparison_view(state, root)
    assert len(resolve.needs_review_items(tracker.sync_conflicts)) == 1
    current = state.get("current_item")
    assert isinstance(current, dict)
    assert current.get("conflict_id") == "c2"
    assert "Save completion callback failed" not in caplog.text
    assert "window isn't packed" not in caplog.text


def test_keep_computer_last_item_exits_review(two_day_review_env):
    root, tracker, state = two_day_review_env
    tracker.sync_conflicts = {
        "items": [
            _day_conflict(
                "only",
                date="2026-06-04",
                category="Body & Presence",
                computer_notes="solo",
                phone_notes="phone solo",
            )
        ]
    }

    review_root = state["review_root"]
    state["open_review"]()
    root.update()

    _click_button_text(root, review_copy.KEEP_COMPUTER_LABEL)
    _click_button_text(root, "Continue")

    assert tracker.save_call_count == 1
    assert state.get("confirm_mode") is None
    assert not review_root.winfo_ismapped()
    assert len(resolve.needs_review_items(tracker.sync_conflicts)) == 0