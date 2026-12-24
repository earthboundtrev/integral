"""Wrapped ttk checkbox rows and dialog wraplength helpers (#344)."""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from tkinter import ttk

_INDICATOR_ONLY_STYLE = "IndicatorOnly.TCheckbutton"
_style_roots: set[int] = set()


def _ensure_indicator_only_style(root: tk.Misc) -> str:
    key = root.winfo_toplevel().winfo_id()
    if key in _style_roots:
        return _INDICATOR_ONLY_STYLE
    style = ttk.Style(root)
    style.layout(_INDICATOR_ONLY_STYLE, style.layout("TCheckbutton"))
    # width=0 clips indicator state on Windows clam; minimal width keeps indicator-only UX.
    style.configure(
        _INDICATOR_ONLY_STYLE,
        width=2 if sys.platform == "win32" else 0,
        padding=(0, 0, 0, 0),
    )
    _style_roots.add(key)
    return _INDICATOR_ONLY_STYLE


def _pack_horizontal_inset(widget: tk.Misc) -> int:
    try:
        padx = widget.pack_info().get("padx", 0)
    except tk.TclError:
        return 0
    if isinstance(padx, str):
        parts = padx.split()
        if len(parts) == 2:
            return int(parts[0]) + int(parts[1])
        if len(parts) == 1:
            return int(parts[0]) * 2
        return 0
    if isinstance(padx, (tuple, list)):
        return int(padx[0]) + int(padx[-1])
    return int(padx) * 2


def bind_label_wraplength(
    *labels: ttk.Label,
    min_wrap: int = 120,
    width_margin: int = 2,
) -> Callable[[tk.Event | None], None]:
    """Keep each label's wraplength in sync with its parent's width (dialog grow/shrink)."""
    label_list = list(labels)
    _syncing: set[str] = set()

    def _sync_one(label: ttk.Label, _event: tk.Event | None = None) -> None:
        key = str(label)
        if key in _syncing:
            return
        use_label_width = getattr(label, "_integral_wrap_from_label_width", False)
        top = label.winfo_toplevel()
        top.update_idletasks()
        top_w = top.winfo_width()
        scroll_chrome = 42
        top_cap = max(min_wrap, top_w - scroll_chrome) if top_w > 1 else None

        if use_label_width:
            label.update_idletasks()
            width = label.winfo_width()
            if width <= 1:
                row = label.master
                row.update_idletasks()
                chk_w = 0
                for child in row.winfo_children():
                    if isinstance(child, ttk.Checkbutton):
                        chk_w = max(chk_w, child.winfo_width())
                width = max(0, row.winfo_width() - chk_w - 6)
        else:
            container = label.master
            container.update_idletasks()
            width = container.winfo_width()
            if top_cap is not None:
                if width <= 1:
                    width = top_cap
                else:
                    width = min(width, top_cap)

        if top_cap is not None and width > top_cap:
            width = top_cap
        if width <= 1:
            return
        inset = 0 if use_label_width else _pack_horizontal_inset(label)
        wrap = max(min_wrap, width - inset - width_margin)
        try:
            current = int(label.cget("wraplength") or 0)
        except (tk.TclError, ValueError):
            current = 0
        if current == wrap:
            return
        _syncing.add(key)
        try:
            label.configure(wraplength=wrap)
        except tk.TclError:
            pass
        finally:
            label.after_idle(lambda k=key: _syncing.discard(k))

    def sync_all(_event: tk.Event | None = None) -> None:
        for label in label_list:
            _sync_one(label)

    containers: list[tk.Misc] = []
    seen: set[str] = set()
    for label in label_list:
        if getattr(label, "_integral_wrap_from_label_width", False):
            row = label.master
            label.bind("<Configure>", lambda e, lbl=label: _sync_one(lbl, e), add="+")
            row.bind("<Configure>", lambda e, fn=sync_all: fn(e), add="+")
        else:
            container = label.master
            key = str(container)
            if key not in seen:
                seen.add(key)
                containers.append(container)
        label.after_idle(lambda lbl=label: _sync_one(lbl))

    for container in containers:
        container.bind("<Configure>", lambda e, fn=sync_all: fn(e), add="+")
        container.after_idle(sync_all)

    for top in {label.winfo_toplevel() for label in label_list}:
        top.bind("<Configure>", lambda e, fn=sync_all: fn(e), add="+")
        top.after_idle(sync_all)

    return sync_all


def bind_dialog_wraplength(
    dialog: tk.Misc,
    labels: Iterable[ttk.Label],
    *,
    horizontal_margin: int = 32,
    min_wrap: int = 200,
) -> Callable[[tk.Event | None], None]:
    """Legacy helper — prefer ``bind_label_wraplength`` for accurate insets (#344)."""
    del dialog, horizontal_margin
    return bind_label_wraplength(*labels, min_wrap=min_wrap)


@contextmanager
def guarded_dialog_build(dialog: tk.Toplevel, *, modal_grab: bool):
    """Destroy dialog and release grab if building modal content raises."""
    try:
        yield
    except Exception:
        if modal_grab:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
        try:
            dialog.destroy()
        except tk.TclError:
            pass
        raise


def create_wrapped_checkbutton_row(
    parent: tk.Misc,
    *,
    text: str,
    variable: tk.BooleanVar,
    label_style: str | None = None,
) -> tuple[ttk.Frame, ttk.Checkbutton, ttk.Label]:
    """
    Indicator-only ttk checkbutton beside a wrapping label that toggles on click.

    The checkbutton keeps focus, Tab, and Space; the label is not a tab stop.
    Row hover drives the checkbutton ``active`` state for accent outline (#338).
    """
    chk_style = _ensure_indicator_only_style(parent)
    row = ttk.Frame(parent)

    chk = ttk.Checkbutton(row, variable=variable, style=chk_style)
    chk._integral_boolean_var = variable  # noqa: SLF001 — tests read linked BooleanVar (#344)
    chk.pack(side=tk.LEFT, anchor=tk.N)

    lbl_kwargs: dict = {"text": text, "justify": tk.LEFT, "takefocus": 0, "wraplength": 1}
    if label_style:
        lbl_kwargs["style"] = label_style
    lbl = ttk.Label(row, **lbl_kwargs)
    setattr(lbl, "_integral_wrap_from_label_width", True)
    lbl.pack(side=tk.LEFT, fill=tk.X, expand=True, anchor=tk.W, padx=(6, 0))

    def _activate_indicator(_event: tk.Event | None = None) -> None:
        try:
            chk.state(["active"])
        except tk.TclError:
            pass

    def _deactivate_indicator(_event: tk.Event | None = None) -> None:
        try:
            focused = chk.focus_get()
        except (tk.TclError, KeyError):
            focused = None
        if focused is not chk:
            try:
                chk.state(["!active"])
            except tk.TclError:
                pass

    def _toggle_from_label(_event: tk.Event | None = None) -> str:
        if chk.instate(["disabled"]):
            return "break"
        chk.focus_set()
        variable.set(not variable.get())
        return "break"

    def _toggle_from_row(event: tk.Event) -> str | None:
        if event.widget is chk:
            return None
        return _toggle_from_label(event)

    for widget in (row, lbl, chk):
        widget.bind("<Enter>", _activate_indicator, add="+")
        widget.bind("<Leave>", _deactivate_indicator, add="+")

    # ButtonRelease-1: reliable label activation on Windows ttk.
    lbl.bind("<ButtonRelease-1>", _toggle_from_label, add="+")
    row.bind("<ButtonRelease-1>", _toggle_from_row, add="+")

    return row, chk, lbl