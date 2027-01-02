"""More → Sync main-pane UI (#388). Export/import uses sync_file_io (#386)."""

from __future__ import annotations

import logging
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING, Any

import safety_backup
import sync_file_io
import sync_pane_copy as copy
import sync_pane_pairing_ui as pairing_ui
import sync_review_ui as review_ui
import ui_scroll
from backup_dialog_ui import (
    GENERIC_RESTORE_ERROR,
    begin_restore_operation,
    end_restore_operation,
    prepare_restore_apply,
    restore_operation_in_progress,
)
from backup_dialog_ui import _open_containing_folder
from busy_indicator import BusyIndicator, DEFAULT_DELAY_MS
from sync_merge import MergeResult
from vault import CRYPTO_AVAILABLE

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

logger = logging.getLogger(__name__)

SHELL_CONTENT_SYNC = "sync"
SHELL_CONTENT_TODAY = "today"


def _sync_user_error(exc: BaseException) -> str:
    if isinstance(exc, sync_file_io.SyncFileRefused):
        return exc.user_message
    return "Sync could not finish. Try again or check the application log."


def open_sync_pane(tracker: PersonalDevelopmentTracker) -> None:
    """Replace the main content pane with the Sync screen (no Toplevel)."""
    from backup_dialog_ui import restore_operation_in_progress
    from more_menu_ui import close_more_menu

    if restore_operation_in_progress():
        tracker.ensure_status_banner().show_error(
            "Wait for the current sync import to finish."
        )
        return
    close_more_menu(tracker)
    tracker._shell_content_mode = SHELL_CONTENT_SYNC
    if tracker._content_pane is None or not tracker._content_pane.winfo_exists():
        tracker.create_dashboard()
    prev_busy = getattr(tracker, "_content_build_busy", None)
    if prev_busy is not None:
        try:
            prev_busy.stop()
        except Exception:
            pass
        tracker._content_build_busy = None
    tracker._content_build_generation = getattr(tracker, "_content_build_generation", 0) + 1
    for child in tracker._content_pane.winfo_children():
        child.destroy()
    mount_sync_pane(tracker._content_pane, tracker)


def mount_sync_pane(parent: tk.Misc, tracker: PersonalDevelopmentTracker) -> dict[str, Any]:
    """Build Sync UI under parent; returns widget refs for tests."""
    theme = tracker.theme
    state: dict[str, Any] = {
        "import_busy": {"active": False},
        "export_busy": {"active": False},
        "cancel_import": {"requested": False},
        "last_export_at": None,
    }

    outer, content, canvas = ui_scroll.make_scrollable_frame(
        parent, theme=theme, chrome_bg=theme["bg"]
    )
    outer.pack(fill=tk.BOTH, expand=True)

    main_body = ttk.Frame(content)
    main_body.pack(fill=tk.BOTH, expand=True)

    ttk.Label(main_body, text=copy.SYNC_PANE_TITLE, style="Title.TLabel").pack(
        anchor="w", padx=20, pady=(16, 4)
    )
    ttk.Label(main_body, text=copy.SYNC_PANE_INTRO, wraplength=560).pack(
        anchor="w", padx=20, pady=(0, 12)
    )

    review_banner = ttk.Frame(main_body, style="Surface.TFrame")
    review_banner_row = ttk.Frame(review_banner)
    review_banner_row.pack(fill=tk.X, padx=12, pady=8)
    review_lbl = ttk.Label(
        review_banner_row,
        text=copy.needs_review_banner_text(getattr(tracker, "sync_conflicts", None)),
        wraplength=480,
        foreground=theme.get("warning_fg", theme.get("accent", "#2F7A7B")),
    )
    review_lbl.pack(side=tk.LEFT, anchor="w", fill=tk.X, expand=True)
    review_btn = ttk.Button(review_banner_row, text="Review")
    review_btn.pack(side=tk.RIGHT, padx=(8, 0))
    if copy.needs_review_banner_visible(getattr(tracker, "sync_conflicts", None)):
        review_banner.pack(fill=tk.X, padx=20, pady=(0, 8))
    state["review_banner"] = review_banner

    def _on_review_queue_changed() -> None:
        review_ui.refresh_needs_review_banner(
            review_banner=review_banner,
            review_banner_lbl=review_lbl,
            review_btn=review_btn,
            sync_conflicts=getattr(tracker, "sync_conflicts", None),
        )

    review_state = review_ui.mount_sync_review(
        content,
        tracker,
        main_body=main_body,
        pane_state=state,
        on_queue_changed=_on_review_queue_changed,
    )
    review_btn.configure(command=review_state["open_review"])
    state["review_state"] = review_state

    def _noop_paired_changed() -> None:
        pass

    actions = ttk.Frame(main_body)
    pairing_state = pairing_ui.mount_phone_pairing(
        main_body,
        tracker,
        pane_state=state,
        on_paired_changed=_noop_paired_changed,
        panel_pack_before=actions,
    )
    state["pairing_state"] = pairing_state
    state["scroll_canvas"] = canvas
    state["scroll_content"] = content
    actions.pack(fill=tk.X, padx=20, pady=(0, 8))
    sync_now_btn = ttk.Button(actions, text=copy.SYNC_NOW_LABEL, state=tk.DISABLED)
    sync_now_btn.pack(side=tk.LEFT, padx=(0, 8))
    export_btn = ttk.Button(actions, text=copy.EXPORT_FILE_LABEL)
    export_btn.pack(side=tk.LEFT, padx=(0, 8))
    import_btn = ttk.Button(actions, text=copy.IMPORT_FILE_LABEL)
    import_btn.pack(side=tk.LEFT)

    fallback = ttk.Label(main_body, text=copy.NO_PHONE_FALLBACK, wraplength=560)
    fallback.pack(anchor="w", padx=20, pady=(0, 12))

    last_sync_var = tk.StringVar(
        value=copy.format_last_sync_line(
            copy.latest_last_sync_at(getattr(tracker, "sync_state", None))
        )
    )
    ttk.Label(main_body, textvariable=last_sync_var, style="Muted.TLabel", wraplength=560).pack(
        anchor="w", padx=20, pady=(0, 4)
    )
    result_var = tk.StringVar(value="")
    result_lbl = ttk.Label(main_body, textvariable=result_var, wraplength=560)
    result_lbl.pack(anchor="w", padx=20, pady=(0, 8))
    state["result_var"] = result_var

    backup_frame = ttk.Frame(main_body)
    backup_note_var = tk.StringVar(value="")
    backup_note_lbl = ttk.Label(backup_frame, textvariable=backup_note_var, wraplength=560)
    backup_note_lbl.pack(side=tk.LEFT, anchor="w")
    open_folder_btn = ttk.Button(backup_frame, text="Open folder")
    open_folder_btn.pack(side=tk.LEFT, padx=(8, 0))
    restore_link = ttk.Button(backup_frame, text="How to restore")
    restore_link.pack(side=tk.LEFT, padx=(8, 0))
    state["backup_frame"] = backup_frame
    state["backup_folder_path"] = {"path": None}

    def _hide_backup_note() -> None:
        backup_frame.pack_forget()
        backup_note_var.set("")
        state["backup_folder_path"]["path"] = None

    def _show_backup_note(folder_path: str) -> None:
        base = os.path.basename(folder_path.rstrip(os.sep))
        backup_note_var.set(copy.backup_success_note(base))
        state["backup_folder_path"]["path"] = folder_path
        if not backup_frame.winfo_ismapped():
            backup_frame.pack(anchor="w", padx=20, pady=(0, 8))

    open_folder_btn.configure(
        command=lambda: _open_containing_folder(state["backup_folder_path"]["path"] or "")
    )
    restore_link.configure(command=tracker.show_backup)

    listener_var = tk.StringVar(value=copy.LISTENER_QUIET_LINE)
    listener_row = ttk.Frame(main_body)
    listener_row.pack(fill=tk.X, padx=20, pady=(8, 16))
    ttk.Label(
        listener_row,
        textvariable=listener_var,
        style="Muted.TLabel",
        wraplength=480,
    ).pack(side=tk.LEFT, anchor="w", fill=tk.X, expand=True)
    unpair_link = ttk.Label(
        listener_row,
        text=copy.UNPAIR_THIS_PHONE_LABEL,
        foreground=theme.get("link", "#2563EB"),
        cursor="hand2",
    )
    state["listener_var"] = listener_var
    bind_unpair = (state.get("pairing_state") or {}).get("bind_unpair_link")
    if callable(bind_unpair):
        bind_unpair(unpair_link)

    status_row = ttk.Frame(main_body)
    status_row.pack(fill=tk.X, padx=20, pady=(0, 8))
    sync_status_var = tk.StringVar(value="")
    sync_status_lbl = ttk.Label(status_row, textvariable=sync_status_var)
    sync_status_lbl.pack(side=tk.LEFT)
    cancel_btn = ttk.Button(status_row, text="Cancel", state=tk.DISABLED)
    cancel_btn.pack(side=tk.RIGHT)

    busy_host = ttk.Frame(main_body)
    indicator = BusyIndicator(
        busy_host,
        label=copy.SYNCING_LABEL,
        theme=theme,
        delay_ms=DEFAULT_DELAY_MS,
    )
    state["indicator"] = indicator

    def _show_sync_busy(label: str = copy.SYNCING_LABEL) -> None:
        try:
            busy_host.place(relx=0.5, rely=0.35, anchor=tk.CENTER)
        except tk.TclError:
            pass
        indicator.start(label)

    def _hide_sync_busy() -> None:
        indicator.stop()
        try:
            busy_host.place_forget()
        except tk.TclError:
            pass

    def set_actions_enabled(enabled: bool) -> None:
        blocked = restore_operation_in_progress()
        sync_state = tk.NORMAL if enabled and not blocked else tk.DISABLED
        try:
            export_btn.configure(state=sync_state)
            import_btn.configure(state=sync_state)
            cancel_btn.configure(
                state=tk.NORMAL
                if state["import_busy"]["active"] and not state["cancel_import"]["requested"]
                else tk.DISABLED
            )
        except tk.TclError:
            pass

    def on_cancel_import() -> None:
        if not state["import_busy"]["active"]:
            return
        state["cancel_import"]["requested"] = True
        indicator.request_cancel()
        sync_status_var.set("Cancelling…")
        cancel_btn.configure(state=tk.DISABLED)

    cancel_btn.configure(command=on_cancel_import)
    indicator._on_cancel = on_cancel_import  # noqa: SLF001 — Esc during import

    def _set_result(text: str) -> None:
        result_var.set(text)

    def _finish_import_busy(*, replay_queued_saves: bool = False) -> None:
        state["import_busy"]["active"] = False
        _hide_sync_busy()
        sync_status_var.set("")
        end_restore_operation(replay_queued_saves=replay_queued_saves)
        set_actions_enabled(True)

    def _after_import_success(outcome: MergeResult, import_path: str) -> None:
        if outcome.noop:
            _hide_backup_note()
        else:
            folder_base = copy.newest_pre_sync_folder_basename()
            if folder_base:
                folder_path = os.path.join(safety_backup.safety_backups_dir(), folder_base)
                _show_backup_note(folder_path)
            else:
                _hide_backup_note()
        _set_result(copy.format_import_result_line(outcome))
        last_sync_var.set(
            copy.format_last_sync_line(
                copy.latest_last_sync_at(getattr(tracker, "sync_state", None))
            )
        )
        _on_review_queue_changed()
        if messagebox.askyesno(
            "Delete sync file?",
            "Import succeeded. Delete the sync file from disk? "
            "(Only if you no longer need to copy it elsewhere.)",
            parent=tracker.root,
            default=messagebox.NO,
        ):
            try:
                os.remove(import_path)
            except OSError:
                tracker.ensure_status_banner().show_error(
                    "Sync applied, but the file could not be deleted."
                )

    def _run_import_worker(import_path: str, *, confirm_record_drop: bool) -> None:
        passphrase = getattr(tracker, "vault_passphrase", None) or ""

        def worker() -> None:
            try:
                if state["cancel_import"]["requested"]:
                    tracker.root.after(0, lambda: on_done_cancelled())
                    return
                bundle, incoming_bytes = sync_file_io.read_sync_bundle_file(import_path, passphrase)
                if state["cancel_import"]["requested"]:
                    tracker.root.after(0, lambda: on_done_cancelled())
                    return
                from sync_merge import apply_bundle_merge_to_tracker

                outcome = apply_bundle_merge_to_tracker(
                    tracker,
                    bundle,
                    confirm_record_drop=confirm_record_drop,
                    incoming_sync_bytes=incoming_bytes,
                )
                tracker.root.after(
                    0,
                    lambda o=outcome: on_sync_import_done(
                        None, o, import_path, confirm_record_drop, cancelled_before_apply=False
                    ),
                )
            except BaseException as exc:  # noqa: BLE001
                tracker.root.after(
                    0,
                    lambda e=exc: on_sync_import_done(
                        e, None, import_path, confirm_record_drop, cancelled_before_apply=False
                    ),
                )

        def on_done_cancelled() -> None:
            _finish_import_busy(replay_queued_saves=False)
            state["cancel_import"]["requested"] = False
            _set_result(copy.IMPORT_CANCELLED)
            _hide_backup_note()

        def on_sync_import_done(
            exc: BaseException | None,
            outcome: MergeResult | None,
            path: str,
            confirmed_drop: bool,
            *,
            cancelled_before_apply: bool,
        ) -> None:
            state["cancel_import"]["requested"] = False
            if cancelled_before_apply:
                _finish_import_busy(replay_queued_saves=False)
                _set_result(copy.IMPORT_CANCELLED)
                _hide_backup_note()
                return
            if exc is not None:
                _finish_import_busy(replay_queued_saves=False)
                _set_result(_sync_user_error(exc))
                _hide_backup_note()
                return
            if outcome is None:
                _finish_import_busy(replay_queued_saves=False)
                _set_result(copy.SYNC_STOPPED_NOTHING_CHANGED)
                return
            if outcome.result == "refused":
                if outcome.reason == "record_count_drop" and not confirmed_drop:
                    _finish_import_busy(replay_queued_saves=False)
                    if messagebox.askyesno(
                        "Sync would remove records",
                        f"{outcome.user_message or 'Continue anyway?'}",
                        parent=tracker.root,
                        default=messagebox.NO,
                    ):
                        if not prepare_restore_apply(tracker):
                            _set_result(copy.SYNC_STOPPED_NOTHING_CHANGED)
                            return
                        state["import_busy"]["active"] = True
                        state["cancel_import"]["requested"] = False
                        begin_restore_operation(tracker)
                        set_actions_enabled(False)
                        _show_sync_busy(copy.SYNCING_LABEL)
                        sync_status_var.set(copy.SYNCING_LABEL)
                        cancel_btn.configure(state=tk.NORMAL)
                        _run_import_worker(path, confirm_record_drop=True)
                    else:
                        _set_result(copy.SYNC_STOPPED_NOTHING_CHANGED)
                    return
                _finish_import_busy(replay_queued_saves=False)
                _set_result(outcome.user_message or copy.SYNC_STOPPED_NOTHING_CHANGED)
                _hide_backup_note()
                return
            _finish_import_busy(replay_queued_saves=False)
            try:
                tracker.load_data()
            except Exception:
                tracker.ensure_status_banner().show_error(GENERIC_RESTORE_ERROR)
                _set_result(
                    "Sync may have updated your data on disk, but this screen could not reload it. "
                    "Restart Integral."
                )
                return
            if hasattr(tracker, "_invalidate_caches"):
                try:
                    tracker._invalidate_caches()
                except Exception:
                    pass
            if hasattr(tracker, "_refresh_header_chrome"):
                try:
                    tracker._refresh_header_chrome()
                except Exception:
                    pass
            _after_import_success(outcome, path)

        threading.Thread(target=worker, daemon=True).start()

    def run_import() -> None:
        if state["import_busy"]["active"] or state["export_busy"]["active"]:
            return
        if restore_operation_in_progress():
            return
        if not CRYPTO_AVAILABLE:
            _set_result("Install cryptography to import sync files: pip install cryptography")
            return
        try:
            sync_file_io.assert_sync_vault_ready(tracker)
        except sync_file_io.SyncFileRefused as exc:
            _set_result(exc.user_message)
            return
        path = filedialog.askopenfilename(
            parent=tracker.root,
            title="Open encrypted sync file",
            filetypes=[
                ("Integral sync file", f"*{sync_file_io.SYNC_FILE_DEFAULT_SUFFIX}"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return
        if not prepare_restore_apply(tracker):
            _set_result(copy.SYNC_STOPPED_NOTHING_CHANGED)
            return
        state["import_busy"]["active"] = True
        state["cancel_import"]["requested"] = False
        begin_restore_operation(tracker)
        set_actions_enabled(False)
        _show_sync_busy(copy.SYNCING_LABEL)
        sync_status_var.set(copy.SYNCING_LABEL)
        cancel_btn.configure(state=tk.NORMAL)
        _hide_backup_note()
        _run_import_worker(path, confirm_record_drop=False)

    def run_export() -> None:
        if state["import_busy"]["active"] or state["export_busy"]["active"]:
            return
        if restore_operation_in_progress():
            return
        if not CRYPTO_AVAILABLE:
            _set_result("Install cryptography to export sync files: pip install cryptography")
            return
        try:
            sync_file_io.assert_sync_vault_ready(tracker)
        except sync_file_io.SyncFileRefused as exc:
            _set_result(exc.user_message)
            return
        passphrase = getattr(tracker, "vault_passphrase", None) or ""
        path = filedialog.asksaveasfilename(
            parent=tracker.root,
            title="Save encrypted sync file",
            defaultextension=sync_file_io.SYNC_FILE_DEFAULT_SUFFIX,
            filetypes=[
                ("Integral sync file", f"*{sync_file_io.SYNC_FILE_DEFAULT_SUFFIX}"),
                ("All files", "*.*"),
            ],
            initialfile=(
                f"integral-sync-{__import__('datetime').datetime.now().strftime('%Y%m%d')}"
                f"{sync_file_io.SYNC_FILE_DEFAULT_SUFFIX}"
            ),
        )
        if not path:
            return
        if not path.endswith(sync_file_io.SYNC_FILE_DEFAULT_SUFFIX):
            path = path + sync_file_io.SYNC_FILE_DEFAULT_SUFFIX
        if not prepare_restore_apply(tracker):
            _set_result(copy.SYNC_STOPPED_NOTHING_CHANGED)
            return
        state["export_busy"]["active"] = True
        set_actions_enabled(False)
        ok, _err = tracker.save_data_flush_and_wait()
        if not ok:
            state["export_busy"]["active"] = False
            set_actions_enabled(True)
            _set_result(copy.SYNC_STOPPED_NOTHING_CHANGED)
            return
        _show_sync_busy(copy.SYNCING_LABEL)
        sync_status_var.set(copy.SYNCING_LABEL)

        def worker() -> None:
            try:
                sync_file_io.export_sync_file(path, tracker, passphrase=passphrase)
                tracker.root.after(0, lambda: on_export_done(None, path))
            except BaseException as exc:  # noqa: BLE001
                tracker.root.after(0, lambda e=exc: on_export_done(e, path))

        def on_export_done(exc: BaseException | None, dest_path: str) -> None:
            state["export_busy"]["active"] = False
            _hide_sync_busy()
            sync_status_var.set("")
            set_actions_enabled(True)
            if exc is not None:
                _set_result(_sync_user_error(exc))
                return
            _hide_backup_note()
            _set_result(f"{copy.EXPORT_OK_PREFIX} {sync_file_io.SYNC_STRENGTH_NOTE}")
            tracker.ensure_status_banner().show_success(
                copy.EXPORT_OK_PREFIX,
                extra_actions=[("Open folder", lambda: _open_containing_folder(dest_path))],
            )

        threading.Thread(target=worker, daemon=True).start()

    def run_sync_now() -> None:
        if state["import_busy"]["active"] or state["export_busy"]["active"]:
            return
        pairing = state.get("pairing_state") or {}
        stop_listener = pairing.get("stop_listener")
        if not callable(stop_listener):
            return
        try:
            sync_file_io.assert_sync_vault_ready(tracker)
        except sync_file_io.SyncFileRefused as exc:
            _set_result(exc.user_message)
            return
        import sync_net

        try:
            status = sync_net.shared_listener().start_sync(
                getattr(tracker, "vault_passphrase", None) or ""
            )
        except sync_net.SyncNetError as exc:
            _set_result(exc.user_message)
            return
        listener_var.set(
            f"Listening on {status.bind_host}:{status.port} · "
            f"{sync_net.shared_listener().seconds_remaining()}s remaining"
        )
        sync_now_btn.configure(state=tk.DISABLED)

    import_btn.configure(command=run_import)
    export_btn.configure(command=run_export)
    sync_now_btn.configure(command=run_sync_now)

    def refresh_scroll() -> None:
        try:
            ui_scroll.refresh_scroll_region(canvas, content)
        except tk.TclError:
            pass

    parent.after_idle(refresh_scroll)
    state["widgets"] = {
        "export_btn": export_btn,
        "import_btn": import_btn,
        "sync_now_btn": sync_now_btn,
    }
    pairing = state.get("pairing_state") or {}
    refresh_peers = pairing.get("refresh")
    if callable(refresh_peers):
        refresh_peers()
    return state