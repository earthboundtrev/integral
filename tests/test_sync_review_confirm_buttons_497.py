"""Sync review confirm buttons stay enabled after async saves (#497)."""

from __future__ import annotations

import copy
import tkinter as tk
from tkinter import ttk
import pytest
import sync_conflict_resolve as resolve
import sync_review_copy as review_copy
import sync_review_ui as review_ui
from sync_merge import INCOMING_SOURCE_LABEL, LOCAL_SOURCE_LABEL
from theme import get_theme

_CONFIRM_LABELS = frozenset(
    {
        review_copy.CONFIRM_KEEP_BOTH_INSTEAD_LABEL,
        "Continue",
        review_copy.BACK_TO_COMPARE_LABEL,
    }
)


def _todo_conflict(
    conflict_id: str,
    todo_id: str,
    *,
    local_text: str,
    phone_text: str,
) -> dict:
    base = {
        "id": todo_id,
        "work_date": "2026-06-05",
        "category": "",
        "done": False,
        "completed_at": "",
    }
    return {
        "conflict_id": conflict_id,
        "record_key": f"todo:{todo_id}",
        "kind": "todo",
        "status": "needs_review",
        "versions": [
            {
                "source": LOCAL_SOURCE_LABEL,
                "content_hash": "1",
                "payload": {**base, "text": local_text},
            },
            {
                "source": INCOMING_SOURCE_LABEL,
                "content_hash": "2",
                "payload": {**base, "text": phone_text},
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


def _confirm_button_states(review_root: tk.Misc) -> dict[str, str]:
    states: dict[str, str] = {}
    for btn in _collect_buttons(review_root):
        label = btn.cget("text")
        if label in _CONFIRM_LABELS:
            states[label] = str(btn.cget("state"))
    return states


def _assert_confirm_buttons_normal(review_root: tk.Misc) -> None:
    states = _confirm_button_states(review_root)
    assert states.keys() == _CONFIRM_LABELS
    assert all(state == str(tk.NORMAL) for state in states.values())


class _ReviewTrackerStub:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.theme = get_theme(False)
        self.entries: dict = {}
        self.sync_state: dict = {}
        self.sync_conflicts: dict = {"items": []}
        self.todos = {
            "items": [
                {
                    "id": "todo-a",
                    "text": "local a",
                    "work_date": "2026-06-05",
                    "category": "",
                    "done": False,
                    "completed_at": "",
                },
                {
                    "id": "todo-b",
                    "text": "local b",
                    "work_date": "2026-06-06",
                    "category": "",
                    "done": False,
                    "completed_at": "",
                },
            ]
        }
        self._shell_content_mode = "sync"
        self._status_banner = None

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
def review_confirm_env():
    root = tk.Tk()
    root.withdraw()
    parent = ttk.Frame(root)
    parent.pack(fill=tk.BOTH, expand=True)
    main_body = ttk.Frame(parent)
    main_body.pack(fill=tk.BOTH, expand=True)

    tracker = _ReviewTrackerStub(root)

    save_outcomes: list[tuple[bool, BaseException | None]] = [(True, None)]

    def save_data(*, flush=False, on_complete=None, **kwargs) -> None:
        ok, err = save_outcomes.pop(0) if save_outcomes else (True, None)

        def finish() -> None:
            if on_complete is not None:
                on_complete(ok, err)
            root.update_idletasks()
            root.update()

        root.after(1, finish)

    tracker.save_data = save_data  # type: ignore[method-assign]

    item_one = _todo_conflict("c1", "todo-a", local_text="local a", phone_text="phone a")
    item_two = _todo_conflict("c2", "todo-b", local_text="local b", phone_text="phone b")
    tracker.sync_conflicts = {"items": [copy.deepcopy(item_one), copy.deepcopy(item_two)]}

    state = review_ui.mount_sync_review(
        parent,
        tracker,
        main_body=main_body,
        pane_state={},
        on_queue_changed=lambda: None,
    )
    root.update_idletasks()
    yield root, tracker, state, save_outcomes
    root.destroy()


def _resolve_first_item_keep_computer(root, state) -> tk.Misc:
    state["open_review"]()
    root.update_idletasks()
    root.update()
    review_root = state["review_root"]
    _click_button_text(root, review_copy.KEEP_COMPUTER_LABEL)
    _assert_confirm_buttons_normal(review_root)
    _click_button_text(root, "Continue")
    for _ in range(40):
        root.update_idletasks()
        root.update()
        if not state.get("save_busy"):
            break
    assert not state.get("save_busy")
    return review_root


def test_confirm_buttons_enabled_on_second_item_after_first_save_succeeds(review_confirm_env):
    root, tracker, state, save_outcomes = review_confirm_env
    del save_outcomes[:]
    save_outcomes.append((True, None))

    review_root = _resolve_first_item_keep_computer(root, state)
    assert len(resolve.needs_review_items(tracker.sync_conflicts)) == 1

    _click_button_text(root, review_copy.KEEP_COMPUTER_LABEL)
    _assert_confirm_buttons_normal(review_root)


def test_confirm_buttons_enabled_after_second_item_save_fails(review_confirm_env):
    root, _tracker, state, save_outcomes = review_confirm_env
    save_outcomes.clear()
    save_outcomes.extend([(True, None), (False, OSError("disk full"))])

    review_root = _resolve_first_item_keep_computer(root, state)

    _click_button_text(root, review_copy.KEEP_COMPUTER_LABEL)
    _assert_confirm_buttons_normal(review_root)
    _click_button_text(root, "Continue")
    for _ in range(40):
        root.update_idletasks()
        root.update()
        if not state.get("save_busy"):
            break

    _click_button_text(root, review_copy.KEEP_COMPUTER_LABEL)
    _assert_confirm_buttons_normal(review_root)