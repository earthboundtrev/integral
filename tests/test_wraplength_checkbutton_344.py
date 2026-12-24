"""Regression tests for ttk checkbox wraplength crash (#344)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import tkinter as tk
from tkinter import ttk

import fitness_programs
import theme as app_theme
from fitness_ui import ensure_fitness_seeded, list_exercise_rows, open_placement_dialog
from graphs import GraphWindow, MIN_DASHBOARD_COUNT
from progression.db import FitnessRepository
from tests.conftest import create_tk_root, pump_tk, pump_tk_until


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def tk_root():
    root = create_tk_root()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def _sample_categories() -> dict:
    names = [
        "Money/Freedom",
        "Body & Presence",
        "Burnout Prevention & Energy Management",
        "Creative/Mental Work",
        "Family/Logistics",
        "Search Practice",
        "Spiritual Development",
        "Emotional Wellbeing",
    ]
    return {name: {} for name in names}


def _find_toplevels(root: tk.Misc) -> list[tk.Toplevel]:
    out: list[tk.Toplevel] = []
    for child in root.winfo_children():
        if isinstance(child, tk.Toplevel):
            out.append(child)
            out.extend(_find_toplevels(child))
    return out


def _collect_checkbuttons(widget: tk.Misc) -> list[ttk.Checkbutton]:
    found: list[ttk.Checkbutton] = []
    for child in widget.winfo_children():
        if isinstance(child, ttk.Checkbutton):
            found.append(child)
        found.extend(_collect_checkbuttons(child))
    return found


def _checkbox_value(chk: ttk.Checkbutton) -> bool:
    var = getattr(chk, "_integral_boolean_var", None)
    if var is not None:
        return bool(var.get())
    name = str(chk.cget("variable"))
    return bool(chk.tk.getboolean(chk.tk.globalgetvar(name)))


def _prepare_dialog(dialog: tk.Toplevel, root: tk.Misc | None = None) -> None:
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


def _click_label(lbl: ttk.Label, root: tk.Misc) -> None:
    lbl.update_idletasks()
    x = max(1, lbl.winfo_width() // 2)
    y = max(1, lbl.winfo_height() // 2)
    lbl.event_generate("<ButtonRelease-1>", x=x, y=y)
    pump_tk(root, 30)


def _wraplength(label: ttk.Label) -> int:
    return int(label.cget("wraplength") or 0)


def _assert_wraplength_tracks_dialog_width(
    root: tk.Misc,
    dialog: tk.Toplevel,
    label: ttk.Label,
    *,
    widths: tuple[int, ...] = (560, 480, 760, 560),
    height: int = 480,
) -> None:
    """wraplength narrows and widens with dialog geometry; never stuck at single-line width."""
    wraps: list[int] = []
    for width in widths:
        dialog.geometry(f"{width}x{height}")
        _prepare_dialog(dialog, root)

        use_label_box = getattr(label, "_integral_wrap_from_label_width", False)

        def _layout_settled(target: int = width) -> bool:
            dialog.update_idletasks()
            label.update_idletasks()
            dlg_w = dialog.winfo_width()
            lbl_w = label.winfo_width()
            cnt_w = label.master.winfo_width()
            wrap = _wraplength(label)
            if wrap <= 0 or wrap >= 1500:
                return False
            if use_label_box:
                return lbl_w > 20 and wrap <= lbl_w + 4
            if dlg_w > 50:
                return dlg_w >= target - 80 and wrap <= dlg_w + 8
            return cnt_w > 50 and wrap <= cnt_w + 8

        pump_tk_until(root, _layout_settled, timeout_s=5.0)
        label.update_idletasks()
        wrap = _wraplength(label)
        dlg_w = dialog.winfo_width()
        lbl_w = label.winfo_width()
        cnt_w = label.master.winfo_width()
        if use_label_box:
            bound = lbl_w
        else:
            bound = max(dlg_w, cnt_w)
        assert bound > 50, "dialog layout did not settle"
        assert wrap <= bound + 8
        assert wrap < 1500, f"wraplength stuck at full-line width ({wrap}) at dialog {width}px"
        wraps.append(wrap)

    assert wraps[1] < wraps[0], "narrowing 560->480 did not shrink wraplength"
    assert wraps[2] > wraps[1], "widening 480->760 did not grow wraplength"
    assert wraps[3] > wraps[1], "restore 560 did not grow above narrowed width"
    assert wraps[3] >= wraps[0] - 40, "return to 560 should recover most of initial wraplength"


def _collect_labels(widget: tk.Misc) -> list[ttk.Label]:
    found: list[ttk.Label] = []
    for child in widget.winfo_children():
        if isinstance(child, ttk.Label):
            found.append(child)
        found.extend(_collect_labels(child))
    return found


def test_no_wraplength_on_ttk_checkable_widgets() -> None:
    offenders: list[str] = []
    for path in sorted(REPO_ROOT.rglob("*.py")):
        if "node_modules" in path.parts or path.parts[0].startswith("."):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = None
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                if func.value.id == "ttk" and func.attr in ("Checkbutton", "Radiobutton"):
                    name = func.attr
            if name is None:
                continue
            for kw in node.keywords:
                if kw.arg == "wraplength":
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} ttk.{name}")
    assert offenders == []


class TestDashboardCustomizerDialog:
    def test_opens_with_wrapped_checkboxes(self, tk_root) -> None:
        theme = app_theme.get_theme(False)
        app_theme.apply_theme(tk_root, theme)
        host = tk.Toplevel(tk_root)
        host.withdraw()
        categories = _sample_categories()
        gw = GraphWindow(
            tk_root,
            entries={},
            categories=categories,
            theme=theme,
            app_settings={},
            host=host,
        )
        gw._open_dashboard_customizer()
        pump_tk(tk_root, 40)

        dialogs = [w for w in _find_toplevels(tk_root) if w.winfo_exists() and w.title() == "Customize dashboard panels"]
        assert len(dialogs) == 1
        dialog = dialogs[0]
        _prepare_dialog(dialog, tk_root)

        checks = _collect_checkbuttons(dialog)
        assert len(checks) >= MIN_DASHBOARD_COUNT
        for chk in checks:
            assert not (chk.cget("text") or "").strip()

        labels = [lbl for lbl in _collect_labels(dialog) if (lbl.cget("text") or "").strip()]
        assert len(labels) >= MIN_DASHBOARD_COUNT + 1

        first_chk = next(chk for chk in checks if _checkbox_value(chk))
        assert _checkbox_value(first_chk)
        first_chk.invoke()
        pump_tk(tk_root, 25)
        assert not _checkbox_value(first_chk)

        intro = next(lbl for lbl in labels if "Pick" in lbl.cget("text"))
        dialog.geometry("520x620")
        _prepare_dialog(dialog, tk_root)
        _assert_wraplength_tracks_dialog_width(
            tk_root, dialog, intro, widths=(520, 440, 600, 520), height=620
        )

        row_lbl = next(w for w in first_chk.master.winfo_children() if isinstance(w, ttk.Label))
        pump_tk_until(tk_root, lambda: row_lbl.winfo_width() > 20, timeout_s=2.0)
        assert _wraplength(row_lbl) <= row_lbl.winfo_width() + 1

        was_selected = _checkbox_value(first_chk)
        _click_label(row_lbl, tk_root)
        assert _checkbox_value(first_chk) != was_selected

        dialog.destroy()
        host.destroy()

    def test_checkbox_vars_work_after_extra_tk_root(self, tk_root) -> None:
        """BooleanVar must use dialog master when another Tk is _default_root (#344)."""
        orphan = tk.Tk()
        orphan.withdraw()
        try:
            theme = app_theme.get_theme(False)
            app_theme.apply_theme(tk_root, theme)
            host = tk.Toplevel(tk_root)
            host.withdraw()
            gw = GraphWindow(
                tk_root,
                entries={},
                categories=_sample_categories(),
                theme=theme,
                app_settings={},
                host=host,
            )
            gw._open_dashboard_customizer()
            pump_tk(tk_root, 40)
            dialog = next(
                w
                for w in _find_toplevels(tk_root)
                if w.winfo_exists() and w.title() == "Customize dashboard panels"
            )
            _prepare_dialog(dialog, tk_root)
            checks = _collect_checkbuttons(dialog)
            assert checks
            assert any(_checkbox_value(chk) for chk in checks)
            dialog.destroy()
            host.destroy()
        finally:
            orphan.destroy()

    def test_wrapped_checkbox_wraplength_within_label_at_scaled_dpi(self, tk_root) -> None:
        theme = app_theme.get_theme(False)
        app_theme.apply_theme(tk_root, theme)
        host = tk.Toplevel(tk_root)
        host.withdraw()
        try:
            for scaling in (1.0, 2.0):
                tk_root.tk.call("tk", "scaling", scaling)
                gw = GraphWindow(
                    tk_root,
                    entries={},
                    categories=_sample_categories(),
                    theme=theme,
                    app_settings={},
                    host=host,
                )
                gw._open_dashboard_customizer()
                pump_tk(tk_root, 40)
                dialog = next(
                    w
                    for w in _find_toplevels(tk_root)
                    if w.winfo_exists() and w.title() == "Customize dashboard panels"
                )
                _prepare_dialog(dialog, tk_root)
                for chk in _collect_checkbuttons(dialog):
                    row_lbl = next(
                        w for w in chk.master.winfo_children() if isinstance(w, ttk.Label)
                    )
                    pump_tk_until(tk_root, lambda lbl=row_lbl: lbl.winfo_width() > 20, timeout_s=3.0)
                    assert int(row_lbl.cget("wraplength")) <= row_lbl.winfo_width() + 1
                dialog.destroy()
        finally:
            tk_root.tk.call("tk", "scaling", 1.0)
            host.destroy()


class TestPlacementDialog:
    def test_opens_confirm_checkbox_and_dynamic_wrap(self, tk_root, tmp_path) -> None:
        theme = app_theme.get_theme(False)
        app_theme.apply_theme(tk_root, theme)
        repo = FitnessRepository(str(tmp_path / "fitness.db"))
        ensure_fitness_seeded(repo)
        rows = list_exercise_rows(repo)
        hierarchy = fitness_programs.build_program_hierarchy(rows)
        cc1 = next(book for book in hierarchy if book["title"] == "CC1")
        program = next(p for p in cc1["programs"] if p["title"] == "Push")
        settings: dict = {"placements": {}}

        open_placement_dialog(
            tk_root,
            program=program,
            repo=repo,
            settings=settings,
            on_fitness_settings_changed=None,
            refresh_list=lambda: None,
        )
        pump_tk(tk_root, 40)

        dialogs = [
            w
            for w in _find_toplevels(tk_root)
            if w.winfo_exists() and w.title().startswith("Set Starting Step")
        ]
        assert len(dialogs) == 1
        dialog = dialogs[0]
        dialog.geometry("560x480")
        _prepare_dialog(dialog, tk_root)
        pump_tk_until(
            tk_root,
            lambda: all(
                int(lbl.winfo_width()) > 1
                for lbl in _collect_labels(dialog)
                if (lbl.cget("text") or "").strip()
            ),
            timeout_s=2.0,
        )

        checks = _collect_checkbuttons(dialog)
        assert len(checks) == 1
        confirm = checks[0]
        assert not _checkbox_value(confirm)

        confirm_lbl = next(
            lbl
            for lbl in _collect_labels(dialog)
            if "prior training experience" in (lbl.cget("text") or "")
        )
        _click_label(confirm_lbl, tk_root)
        pump_tk_until(tk_root, lambda: _checkbox_value(confirm), timeout_s=2.0)
        assert _checkbox_value(confirm)

        confirm.invoke()
        pump_tk(tk_root, 25)
        assert not _checkbox_value(confirm)

        warning = next(lbl for lbl in _collect_labels(dialog) if lbl.cget("style") == "Muted.TLabel")
        _assert_wraplength_tracks_dialog_width(tk_root, dialog, warning)

        dialog.destroy()

    def test_placement_vars_work_after_extra_tk_root(self, tk_root, tmp_path) -> None:
        orphan = tk.Tk()
        orphan.withdraw()
        try:
            theme = app_theme.get_theme(False)
            app_theme.apply_theme(tk_root, theme)
            repo = FitnessRepository(str(tmp_path / "fitness.db"))
            ensure_fitness_seeded(repo)
            rows = list_exercise_rows(repo)
            hierarchy = fitness_programs.build_program_hierarchy(rows)
            cc1 = next(book for book in hierarchy if book["title"] == "CC1")
            program = next(p for p in cc1["programs"] if p["title"] == "Push")
            open_placement_dialog(
                tk_root,
                program=program,
                repo=repo,
                settings={"placements": {}},
                on_fitness_settings_changed=None,
                refresh_list=lambda: None,
            )
            pump_tk(tk_root, 40)
            dialog = next(
                w
                for w in _find_toplevels(tk_root)
                if w.winfo_exists() and w.title().startswith("Set Starting Step")
            )
            confirm = _collect_checkbuttons(dialog)[0]
            assert not _checkbox_value(confirm)
            dialog.destroy()
        finally:
            orphan.destroy()