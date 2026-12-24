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


def _same_widget(a: tk.Misc | str | None, b: tk.Misc | None) -> bool:
    if a is None or b is None:
        return False
    if a is b:
        return True
    if isinstance(a, str):
        try:
            return a == str(b)
        except tk.TclError:
            return False
    if isinstance(a, tk.Misc):
        try:
            return str(a) == str(b)
        except tk.TclError:
            return False
    return False


def _grab_current(
    tracker: PersonalDevelopmentTracker,
    *,
    ignoring: tk.Misc | None = None,
) -> tk.Misc | str | None:
    try:
        current = tracker.root.grab_current()
    except tk.TclError:
        return None
    if current is None:
        return None
    if ignoring is not None and _same_widget(current, ignoring):
        return None
    return current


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
    """Logical always-on-top state (suppressed flag + registration)."""
    if window not in getattr(tracker, "_topmost_modeless_windows", set()):
        return False
    return not getattr(tracker, "_topmost_modeless_suppressed", False)


def modal_grabs_active(
    tracker: PersonalDevelopmentTracker,
    *,
    ignoring: tk.Misc | None = None,
) -> bool:
    stack: list[tuple[tk.Misc, tk.Misc | None]] = getattr(tracker, "_modal_grab_stack", [])
    for entry, _parent in stack:
        if not _exists(entry):
            continue
        if ignoring is not None and entry is ignoring:
            continue
        return True
    return _grab_current(tracker, ignoring=ignoring) is not None


def apply_modeless_topmost_state(
    tracker: PersonalDevelopmentTracker,
    window: tk.Misc,
    *,
    ignoring: tk.Misc | None = None,
) -> None:
    want_topmost = not modal_grabs_active(tracker, ignoring=ignoring)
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


def resume_topmost_modeless(
    tracker: PersonalDevelopmentTracker,
    *,
    ignoring: tk.Misc | None = None,
) -> None:
    if modal_grabs_active(tracker, ignoring=ignoring):
        return
    tracker._topmost_modeless_suppressed = False
    for window in list(getattr(tracker, "_topmost_modeless_windows", set())):
        if not _exists(window):
            continue
        try:
            window.attributes("-topmost", True)
        except tk.TclError:
            pass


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


def _release_grab(window: tk.Misc) -> None:
    try:
        if window.winfo_exists():
            window.grab_release()
    except tk.TclError:
        pass


def _schedule_topmost_resume_idle(
    tracker: PersonalDevelopmentTracker,
    *,
    ignoring: tk.Misc | None = None,
) -> None:
    after_id = getattr(tracker, "_modal_topmost_resume_after", None)
    if after_id is not None:
        try:
            tracker.root.after_cancel(after_id)
        except tk.TclError:
            pass

    def _resume_when_settled() -> None:
        tracker._modal_topmost_resume_after = None
        if getattr(tracker, "_modal_grab_stack", []):
            return
        ignore_widget = getattr(tracker, "_modal_topmost_ignore_widget", None)
        resume_topmost_modeless(tracker, ignoring=ignore_widget)

    tracker._modal_topmost_ignore_widget = ignoring
    tracker._modal_topmost_resume_cb = _resume_when_settled
    try:
        tracker._modal_topmost_resume_after = tracker.root.after_idle(tracker._modal_topmost_resume_cb)
    except tk.TclError:
        resume_topmost_modeless(tracker, ignoring=ignoring)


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

    _release_grab(window)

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
        resume_topmost_modeless(tracker, ignoring=window)
        _schedule_topmost_resume_idle(tracker, ignoring=window)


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