"""In-pane kept-both review UI for More → Sync (#390)."""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import scrolledtext, ttk
from typing import TYPE_CHECKING, Any, Callable

import sync_conflict_resolve as resolve
import sync_review_copy as review_copy
from sync_merge import INCOMING_SOURCE_LABEL, LOCAL_SOURCE_LABEL
from theme import style_text_widget
SHELL_CONTENT_SYNC = "sync"

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

logger = logging.getLogger(__name__)


def refresh_needs_review_banner(
    *,
    review_banner: ttk.Frame,
    review_banner_lbl: ttk.Label,
    review_btn: ttk.Button,
    sync_conflicts: dict[str, Any] | None,
) -> None:
    items = resolve.needs_review_items(sync_conflicts)
    count = len(items)
    if count > 0:
        review_banner_lbl.configure(text=review_copy.needs_review_banner_text(count, items=items))
        review_btn.configure(state=tk.NORMAL)
        if not review_banner.winfo_ismapped():
            review_banner.pack(fill=tk.X, padx=20, pady=(0, 8))
    else:
        if review_banner.winfo_ismapped():
            review_banner.pack_forget()


def mount_sync_review(
    parent: tk.Misc,
    tracker: PersonalDevelopmentTracker,
    *,
    main_body: ttk.Frame,
    pane_state: dict[str, Any],
    on_queue_changed: Callable[[], None],
) -> dict[str, Any]:
    """Review pane stacked in the Sync screen (hidden until Review)."""
    theme = tracker.theme
    review_root = ttk.Frame(parent)
    state: dict[str, Any] = {
        "review_root": review_root,
        "confirm_mode": None,
        "current_item": None,
        "rating_var": None,
    }

    header = ttk.Frame(review_root)
    header.pack(fill=tk.X, padx=20, pady=(8, 4))
    title_lbl = ttk.Label(header, text=review_copy.REVIEW_PANE_TITLE, style="Title.TLabel")
    title_lbl.pack(anchor="w")
    subtitle_lbl = ttk.Label(header, text=review_copy.REVIEW_PANE_SUBTITLE, wraplength=640)
    subtitle_lbl.pack(anchor="w", pady=(4, 8))
    state["title_lbl"] = title_lbl
    state["subtitle_lbl"] = subtitle_lbl

    queue_var = tk.StringVar(value="")
    queue_lbl = ttk.Label(header, textvariable=queue_var, style="Muted.TLabel", wraplength=640)
    queue_lbl.pack(anchor="w", pady=(0, 4))

    columns = ttk.Frame(review_root)
    columns.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 8))
    columns.columnconfigure(0, weight=1)
    columns.columnconfigure(1, weight=1)

    left_card = ttk.Labelframe(columns, text="")
    left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
    right_card = ttk.Labelframe(columns, text="")
    right_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

    def _styled_notes(parent_card: ttk.Labelframe) -> scrolledtext.ScrolledText:
        widget = scrolledtext.ScrolledText(parent_card, height=14, width=1, wrap=tk.WORD)
        style_text_widget(widget, theme)
        widget.configure(state=tk.DISABLED)
        return widget

    left_notes = _styled_notes(left_card)
    left_notes.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
    right_notes = _styled_notes(right_card)
    right_notes.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

    rating_frame = ttk.Frame(review_root)
    rating_lbl = ttk.Label(rating_frame, text=review_copy.RATING_PICKER_LABEL, wraplength=520)
    rating_lbl.pack(anchor="w", padx=20, pady=(4, 2))
    rating_var = tk.IntVar(value=0)
    state["rating_var"] = rating_var
    rating_row = ttk.Frame(rating_frame)
    rating_row.pack(anchor="w", padx=20, pady=(0, 8))

    confirm_frame = ttk.Frame(review_root)
    confirm_title = ttk.Label(confirm_frame, text=review_copy.CONFIRM_KEEP_ONE_TITLE, style="Title.TLabel")
    confirm_title.pack(anchor="w", padx=20, pady=(8, 4))
    confirm_body = ttk.Label(confirm_frame, wraplength=560)
    confirm_body.pack(anchor="w", padx=20, pady=(0, 12))

    actions = ttk.Frame(review_root)
    actions.pack(fill=tk.X, padx=20, pady=(8, 16))
    btn_keep_both = ttk.Button(actions, text=review_copy.KEEP_BOTH_LABEL, style="Accent.TButton")
    btn_keep_both.pack(side=tk.LEFT, padx=(0, 8))
    btn_keep_computer = ttk.Button(actions, text=review_copy.KEEP_COMPUTER_LABEL)
    btn_keep_computer.pack(side=tk.LEFT, padx=(0, 8))
    btn_keep_phone = ttk.Button(actions, text=review_copy.KEEP_PHONE_LABEL)
    btn_keep_phone.pack(side=tk.LEFT, padx=(0, 8))
    btn_edit = ttk.Button(actions, text=review_copy.EDIT_BY_HAND_LABEL)
    btn_edit.pack(side=tk.LEFT, padx=(0, 8))
    btn_later = ttk.Button(actions, text=review_copy.DECIDE_LATER_LABEL)
    btn_later.pack(side=tk.LEFT)

    confirm_actions = ttk.Frame(confirm_frame)
    confirm_keep_both = ttk.Button(
        confirm_actions,
        text=review_copy.CONFIRM_KEEP_BOTH_INSTEAD_LABEL,
    )
    confirm_keep_both.pack(side=tk.LEFT, padx=(20, 8), pady=(0, 16))
    confirm_proceed = ttk.Button(confirm_actions, text="Continue")
    confirm_proceed.pack(side=tk.LEFT, pady=(0, 16))
    confirm_cancel = ttk.Button(confirm_actions, text=review_copy.BACK_TO_COMPARE_LABEL)
    confirm_cancel.pack(side=tk.LEFT, padx=(8, 0), pady=(0, 16))

    def _set_notes(widget: scrolledtext.ScrolledText, text: str) -> None:
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        widget.insert("1.0", text)
        widget.configure(state=tk.DISABLED)

    def _show_review_body(*, show_rating: bool = False) -> None:
        confirm_frame.pack_forget()
        columns.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 8))
        rating_frame.pack_forget()
        if show_rating:
            if actions.winfo_ismapped():
                rating_frame.pack(fill=tk.X, before=actions)
            else:
                actions.pack(fill=tk.X, padx=20, pady=(8, 16))
                rating_frame.pack(fill=tk.X, before=actions)
        if not actions.winfo_ismapped():
            actions.pack(fill=tk.X, padx=20, pady=(8, 16))
        state["confirm_mode"] = None

    def _show_confirm_body(*, side: str) -> None:
        state["confirm_mode"] = side
        columns.pack_forget()
        rating_frame.pack_forget()
        actions.pack_forget()
        body = (
            review_copy.CONFIRM_REMOVE_PHONE_BODY
            if side == "computer"
            else review_copy.CONFIRM_REMOVE_COMPUTER_BODY
        )
        if resolve.incoming_sync_bundle_retained():
            body += review_copy.BACKUP_STILL_AVAILABLE
        confirm_body.configure(text=body)
        confirm_frame.pack(fill=tk.BOTH, expand=True)
        confirm_actions.pack(fill=tk.X)
        if not state.get("save_busy"):
            for btn in (confirm_keep_both, confirm_proceed, confirm_cancel):
                try:
                    btn.configure(state=tk.NORMAL)
                except tk.TclError:
                    pass
        try:
            confirm_keep_both.focus_set()
        except tk.TclError:
            pass

    def _exit_review() -> None:
        _unbind_review_keys()
        review_root.pack_forget()
        main_body.pack(fill=tk.BOTH, expand=True)
        _show_review_body(show_rating=False)

    def _after_journal_write() -> None:
        if hasattr(tracker, "_invalidate_caches"):
            try:
                tracker._invalidate_caches()
            except Exception:
                pass

    review_action_buttons = (
        btn_keep_both,
        btn_keep_computer,
        btn_keep_phone,
        btn_edit,
        btn_later,
        confirm_keep_both,
        confirm_proceed,
        confirm_cancel,
    )
    state["save_busy"] = False

    def _restore_review_action_button_states() -> None:
        item = state.get("current_item")
        is_day = isinstance(item, dict) and str(item.get("kind") or "") == "day_entry"
        try:
            btn_keep_both.configure(state=tk.NORMAL if is_day else tk.DISABLED)
        except tk.TclError:
            pass
        for btn in (btn_keep_computer, btn_keep_phone, btn_edit, btn_later):
            try:
                btn.configure(state=tk.NORMAL)
            except tk.TclError:
                pass
        for btn in (confirm_keep_both, confirm_proceed, confirm_cancel):
            try:
                btn.configure(state=tk.NORMAL)
            except tk.TclError:
                pass

    def _set_review_save_busy(active: bool) -> None:
        state["save_busy"] = active
        if active:
            for btn in review_action_buttons:
                try:
                    btn.configure(state=tk.DISABLED)
                except tk.TclError:
                    pass
            return
        _restore_review_action_button_states()

    def _load_current_item() -> None:
        items = resolve.needs_review_items(getattr(tracker, "sync_conflicts", None))
        if not items:
            _exit_review()
            return
        item = items[0]
        state["current_item"] = item
        title_lbl = state.get("title_lbl")
        subtitle_lbl = state.get("subtitle_lbl")
        if isinstance(title_lbl, ttk.Label):
            title_lbl.configure(text=review_copy.review_pane_title(item))
        if isinstance(subtitle_lbl, ttk.Label):
            subtitle_lbl.configure(text=review_copy.review_pane_subtitle(item))
        summary = resolve.item_summary_label(item)
        if len(items) > 1:
            queue_var.set(f"Reviewing 1 of {len(items)} — {summary}")
        else:
            queue_var.set(summary)
        sync_state = getattr(tracker, "sync_state", None)
        left_card.configure(
            text=resolve.side_heading(source=LOCAL_SOURCE_LABEL, sync_state=sync_state, item=item)
        )
        right_card.configure(
            text=resolve.side_heading(source=INCOMING_SOURCE_LABEL, sync_state=sync_state, item=item)
        )
        local = resolve.version_payload(item, LOCAL_SOURCE_LABEL) or {}
        incoming = resolve.version_payload(item, INCOMING_SOURCE_LABEL) or {}
        left_text = str(local.get("notes") or "")
        right_text = str(incoming.get("notes") or "")
        if str(item.get("kind") or "") != "day_entry":
            left_text = _format_generic_payload(local)
            right_text = _format_generic_payload(incoming)
        _set_notes(left_notes, left_text)
        _set_notes(right_notes, right_text)
        for child in rating_row.winfo_children():
            child.destroy()
        is_day = str(item.get("kind") or "") == "day_entry"
        if not state.get("save_busy"):
            _restore_review_action_button_states()
        row_ui = resolve.rating_row_ui_for_item(item)
        if row_ui is not None:
            rating_var.set(row_ui.default_rating)
            if row_ui.matched:
                ttk.Label(rating_row, text=row_ui.plain_text).pack(side=tk.LEFT)
            else:
                for index, (value, label) in enumerate(row_ui.radios):
                    padx = (12, 0) if index else (0, 0)
                    ttk.Radiobutton(
                        rating_row,
                        text=label,
                        variable=rating_var,
                        value=value,
                    ).pack(side=tk.LEFT, padx=padx)
        _show_review_body(show_rating=row_ui is not None)

    def _review_keys_allowed() -> bool:
        if getattr(tracker, "_shell_content_mode", "") != SHELL_CONTENT_SYNC:
            return False
        if not state.get("review_active"):
            return False
        rr = state.get("review_root")
        return rr is not None and rr.winfo_exists() and rr.winfo_ismapped()

    def _review_key_return(_event=None) -> str | None:
        if not _review_keys_allowed():
            return None
        on_keep_both()
        return "break"

    def _review_key_escape(_event=None) -> str | None:
        if not _review_keys_allowed():
            return None
        if state.get("confirm_mode"):
            on_confirm_escape()
        else:
            on_decide_later()
        return "break"

    def _bind_review_keys() -> None:
        state["review_active"] = True
        top = tracker.root
        if not state.get("_keys_bound"):
            top.bind_all("<Return>", _review_key_return, add="+")
            top.bind_all("<Escape>", _review_key_escape, add="+")
            state["_keys_bound"] = True

    def _unbind_review_keys() -> None:
        state["review_active"] = False

    def _open_review() -> None:
        items = resolve.needs_review_items(getattr(tracker, "sync_conflicts", None))
        if not items:
            on_queue_changed()
            return
        main_body.pack_forget()
        review_root.pack(fill=tk.BOTH, expand=True)
        _bind_review_keys()
        _load_current_item()
        try:
            btn_keep_both.focus_set()
        except tk.TclError:
            pass

    def _apply_keep_both() -> None:
        if state.get("save_busy"):
            return
        item = state.get("current_item")
        if not isinstance(item, dict):
            return
        if str(item.get("kind") or "") != "day_entry":
            return
        rating = int(rating_var.get())
        snapshot = resolve.TrackerUndoSnapshot.capture(tracker, include_workouts=False)
        try:
            resolve.resolve_keep_both_day(tracker, item, chosen_rating=rating)
        except ValueError:
            tracker.ensure_status_banner().show_error("This item could not be joined.")
            return

        _set_review_save_busy(True)

        def on_saved(ok: bool, _err: BaseException | None) -> None:
            try:
                if not ok:
                    snapshot.restore(tracker)
                    tracker.ensure_status_banner().show_error("Could not save your choice.")
                    return
                _after_journal_write()
                on_queue_changed()
                tracker.ensure_status_banner().show_success(
                    review_copy.kept_both_success_message(rating=rating),
                    undo_label="Undo",
                    undo_callback=lambda: _undo_keep(snapshot),
                    closable=True,
                    auto_hide_ms=0,
                )
            finally:
                _set_review_save_busy(False)
                _load_current_item()

        tracker.save_data(flush=True, on_complete=on_saved)

    def _undo_keep(snap: resolve.TrackerUndoSnapshot) -> None:
        if state.get("save_busy"):
            return
        snap.restore(tracker)
        _set_review_save_busy(True)

        def on_saved(ok: bool, _err: BaseException | None) -> None:
            try:
                if not ok:
                    tracker.ensure_status_banner().show_error("Undo could not save.")
                    return
                _after_journal_write()
                on_queue_changed()
            finally:
                _set_review_save_busy(False)
                _load_current_item()

        tracker.save_data(flush=True, on_complete=on_saved)

    def _apply_keep_one(*, side: str) -> None:
        if state.get("save_busy"):
            return
        item = state.get("current_item")
        if not isinstance(item, dict):
            return
        kind = str(item.get("kind") or "")
        include_workouts = kind not in ("day_entry", "todo")
        snapshot = resolve.TrackerUndoSnapshot.capture(tracker, include_workouts=include_workouts)
        try:
            resolve.resolve_keep_one_side(tracker, item, side=side)
        except ValueError:
            tracker.ensure_status_banner().show_error("This item could not be updated.")
            return

        _set_review_save_busy(True)

        def on_saved(ok: bool, _err: BaseException | None) -> None:
            try:
                if not ok:
                    snapshot.restore(tracker)
                    tracker.ensure_status_banner().show_error("Could not save your choice.")
                    return
                _after_journal_write()
                on_queue_changed()
                tracker.ensure_status_banner().show_success(
                    review_copy.kept_one_success_message(side=side),
                    undo_label="Undo",
                    undo_callback=lambda: _undo_keep(snapshot),
                    closable=True,
                    auto_hide_ms=0,
                )
            finally:
                _set_review_save_busy(False)
                _load_current_item()

        tracker.save_data(flush=True, on_complete=on_saved)

    def _cancel_keep_one_confirm() -> None:
        item = state.get("current_item")
        show_rating = False
        if isinstance(item, dict) and str(item.get("kind") or "") == "day_entry":
            show_rating = resolve.rating_choice_for_item(item) is not None
        _show_review_body(show_rating=show_rating)

    def on_keep_both(_event=None) -> str:
        item = state.get("current_item")
        if (
            state.get("confirm_mode")
            and isinstance(item, dict)
            and str(item.get("kind") or "") != "day_entry"
        ):
            _cancel_keep_one_confirm()
            return "break"
        _apply_keep_both()
        return "break"

    def on_edit_hand() -> None:
        item = state.get("current_item")
        if not isinstance(item, dict):
            return
        parsed = resolve.parse_day_record_key(str(item.get("record_key") or ""))
        if parsed is None:
            tracker.ensure_status_banner().show_info("Open the record in its usual screen to edit.")
            return
        date, category = parsed
        record_key = str(item.get("record_key") or "")
        tracker._sync_review_hand_edit_key = record_key

        def _hand_edit_closed(saved: bool) -> None:
            if not saved and getattr(tracker, "_sync_review_hand_edit_key", None) == record_key:
                tracker._sync_review_hand_edit_key = None

        _exit_review()
        tracker.open_log_dialog(category, date_str=date, on_closed=_hand_edit_closed)

    def on_confirm_escape(_event=None) -> str:
        if state.get("confirm_mode"):
            item = state.get("current_item")
            if isinstance(item, dict) and str(item.get("kind") or "") == "day_entry":
                _apply_keep_both()
            else:
                _cancel_keep_one_confirm()
            return "break"
        return on_decide_later(_event)

    def on_decide_later(_event=None) -> str:
        if state.get("confirm_mode"):
            _cancel_keep_one_confirm()
        else:
            _exit_review()
        return "break"

    btn_keep_both.configure(command=on_keep_both)
    btn_keep_computer.configure(command=lambda: _show_confirm_body(side="computer"))
    btn_keep_phone.configure(command=lambda: _show_confirm_body(side="phone"))
    btn_edit.configure(command=on_edit_hand)
    btn_later.configure(command=on_decide_later)
    confirm_keep_both.configure(command=on_keep_both)
    confirm_proceed.configure(
        command=lambda: _apply_keep_one(side=str(state.get("confirm_mode") or "computer"))
    )
    confirm_cancel.configure(command=on_decide_later)

    state["open_review"] = _open_review
    return state


def _format_generic_payload(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    for key in sorted(payload.keys()):
        lines.append(f"{key}: {payload.get(key)}")
    return "\n".join(lines)