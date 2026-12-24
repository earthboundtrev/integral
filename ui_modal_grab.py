"""Coordinate modal grabs with always-on-top modeless panels (#368)."""

from __future__ import annotations

import tkinter as tk
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker


def _exists(widget: tk.Misc) -> bool:
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:
        return False


def register_topmost_modeless(tracker: PersonalDevelopmentTracker, window: tk.Misc) -> None:
    """Track a modeless Toplevel that should use ``-topmost`` when no modal grab is active."""
    windows: set[tk.Misc] = getattr(tracker, "_topmost_modeless_windows", set())
    windows.add(window)
    tracker._topmost_modeless_windows = windows
    apply_modeless_topmost_state(tracker, window)


def unregister_topmost_modeless(tracker: PersonalDevelopmentTracker, window: tk.Misc) -> None:
    windows: set[tk.Misc] = getattr(tracker, "_topmost_modeless_windows", set())
    windows.discard(window)
    tracker._topmost_modeless_windows = windows


def modeless_topmost_effective(tracker: PersonalDevelopmentTracker, window: tk.Misc) -> bool:
    """Whether a registered modeless panel should behave as always-on-top now (#368 tests)."""
    if window not in getattr(tracker, "_topmost_modeless_windows", set()):
        return False
    return not getattr(tracker, "_topmost_modeless_suppressed", False)


def modal_grabs_active(tracker: PersonalDevelopmentTracker) -> bool:
    stack: list[tuple[tk.Misc, tk.Misc | None]] = getattr(tracker, "_modal_grab_stack", [])
    if stack:
        return True
    try:
        return tracker.root.grab_current() is not None
    except tk.TclError:
        return False


def apply_modeless_topmost_state(tracker: PersonalDevelopmentTracker, window: tk.Misc) -> None:
    want_topmost = not modal_grabs_active(tracker)
    try:
        window.attributes("-topmost", want_topmost)
    except tk.TclError:
        pass


def suspend_topmost_modeless(tracker: PersonalDevelopmentTracker) -> None:
    tracker._topmost_modeless_suppressed = True
    for window in list(getattr(tracker, "_topmost_modeless_windows", set())):
        if not _exists(window):
            continue
        try:
            window.attributes("-topmost", False)
        except tk.TclError:
            pass


def resume_topmost_modeless(tracker: PersonalDevelopmentTracker) -> None:
    tracker._topmost_modeless_suppressed = False
    for window in list(getattr(tracker, "_topmost_modeless_windows", set())):
        if _exists(window):
            apply_modeless_topmost_state(tracker, window)


def _lift_and_focus(window: tk.Misc) -> None:
    try:
        window.lift()
        window.focus_force()
    except tk.TclError:
        pass


def _apply_grab(window: tk.Misc) -> None:
    try:
        window.grab_set()
    except tk.TclError:
        pass


def acquire_modal_grab(
    tracker: PersonalDevelopmentTracker,
    window: tk.Misc,
    *,
    parent: tk.Misc | None = None,
) -> None:
    """Take a modal grab and keep modeless ``-topmost`` panels below the active dialog."""
    stack: list[tuple[tk.Misc, tk.Misc | None]] = getattr(tracker, "_modal_grab_stack", [])
    tracker._modal_grab_stack = stack

    already = any(entry[0] is window for entry in stack)
    if not already:
        if not stack:
            suspend_topmost_modeless(tracker)
        stack.append((window, parent))

    _apply_grab(window)
    _lift_and_focus(window)
    _ensure_destroy_hook(tracker, window)


def release_modal_grab_for(tracker: PersonalDevelopmentTracker, window: tk.Misc) -> None:
    """Drop one modal from the stack and restore parent grab or modeless topmost."""
    stack: list[tuple[tk.Misc, tk.Misc | None]] = list(getattr(tracker, "_modal_grab_stack", []))
    if not stack:
        return

    new_stack: list[tuple[tk.Misc, tk.Misc | None]] = []
    removed = False
    for entry in stack:
        if entry[0] is window:
            removed = True
            continue
        if _exists(entry[0]):
            new_stack.append(entry)

    if not removed:
        return

    tracker._modal_grab_stack = new_stack
    if new_stack:
        top_window, _parent = new_stack[-1]
        if _exists(top_window):
            _apply_grab(top_window)
            _lift_and_focus(top_window)
    else:
        try:
            tracker.root.grab_release()
        except tk.TclError:
            pass
        resume_topmost_modeless(tracker)


def _ensure_destroy_hook(tracker: PersonalDevelopmentTracker, window: tk.Misc) -> None:
    if getattr(window, "_integral_modal_grab_hook", False):
        return
    window._integral_modal_grab_hook = True

    def on_destroy(event: tk.Event) -> None:
        if event.widget is not window:
            return
        release_modal_grab_for(tracker, window)

    window.bind("<Destroy>", on_destroy, add="+")


def modal_grab_set(
    tracker: PersonalDevelopmentTracker,
    window: tk.Misc,
    *,
    parent: tk.Misc | None = None,
) -> None:
    """Drop-in replacement for ``window.grab_set()`` on Integral modal dialogs."""
    acquire_modal_grab(tracker, window, parent=parent)