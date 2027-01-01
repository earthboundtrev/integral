"""Export, backup, milestones, vault, and onboarding dialogs for Integral."""

from __future__ import annotations

import json
import os
import zipfile
from datetime import datetime
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
import tkinter as tk
from typing import TYPE_CHECKING, Any, Callable

from integral_io import (
    export_creative_documents_zip,
    export_fitness_sessions_csv,
    export_journal_csv,
    export_life_entries_csv,
    export_milestones_csv,
    export_youtube_history_csv,
    restore_backup_file,
    write_full_backup,
)
from paths import APP_NAME, creative_projects_dir, data_file
import domain_templates
from milestones import current_quarter_label, merge_milestones, milestone_summary
from notifications import normalize_notification_settings, show_windows_notification
from theme import FONTS, style_listbox, style_text_widget
from vault import (
    CRYPTO_AVAILABLE,
    encrypt_payload,
    encrypted_journal_envelope_path,
    is_encrypted_file,
    vault_encryption_disclosure,
)
import autostart_windows
import protocol_windows
import quick_capture
import ui_scroll
import youtube_takeout

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

# Optional step list for tests (e.g. #255 passphrase change ordering).
_SECURITY_PASSPHRASE_CHANGE_ORDER_PROBE: list[str] | None = None


def _security_passphrase_change_order_probe(step: str) -> None:
    probe = _SECURITY_PASSPHRASE_CHANGE_ORDER_PROBE
    if probe is not None:
        probe.append(step)


def wait_for_tracker_save_idle(tracker: PersonalDevelopmentTracker, *, timeout_s: float = 8.0) -> bool:
    """Wait until async journal writes finish without busy-spinning the UI thread."""
    return tracker.wait_for_save_idle(timeout_s=timeout_s)


def _active_fitness_db_path(
    tracker: PersonalDevelopmentTracker, *, require_exists: bool = True
) -> str | None:
    try:
        from fitness_ui import get_profile_repo

        path = get_profile_repo(tracker.settings.get("fitness")).db_path
        if not path:
            return None
        if require_exists and not os.path.isfile(path):
            return None
        return path
    except Exception:
        return None


def show_export_dialog(tracker: PersonalDevelopmentTracker) -> None:
    folder = filedialog.askdirectory(title="Choose export folder")
    if not folder:
        return
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    life_path = os.path.join(folder, f"integral-life-{stamp}.csv")
    fitness_path = os.path.join(folder, f"integral-fitness-{stamp}.csv")
    milestone_path = os.path.join(folder, f"integral-milestones-{stamp}.csv")
    journal_path = os.path.join(folder, f"integral-journal-{stamp}.csv")
    creative_path = os.path.join(folder, f"integral-creative-{stamp}.zip")
    youtube_path = os.path.join(folder, f"integral-youtube-{stamp}.csv")
    try:
        life_rows = export_life_entries_csv(tracker.entries, tracker.categories, life_path)
        fitness_rows = export_fitness_sessions_csv(tracker.sessions, tracker.programs, fitness_path)
        milestone_rows = export_milestones_csv(tracker.milestones, milestone_path)
        journal_rows = export_journal_csv(tracker.journal, journal_path)
        creative_files = export_creative_documents_zip(creative_projects_dir(), creative_path)
        youtube_suffix = " YouTube history skipped."
        if getattr(tracker, "youtube_history", None) and (
            youtube_takeout.normalize_youtube_history(tracker.youtube_history).get("events")
        ):
            youtube_rows = export_youtube_history_csv(tracker.youtube_history, youtube_path)
            youtube_suffix = f" {youtube_rows} YouTube watches exported."
        tracker.ensure_status_banner().show_success(
            f"Export complete — {life_rows} life rows, {fitness_rows} fitness sessions, "
            f"{milestone_rows} milestones, {journal_rows} journal entries, "
            f"{creative_files} writing files saved under {folder}.{youtube_suffix} "
            "For full restore use Backup → Export Backup (zip)."
        )
    except OSError as exc:
        tracker.ensure_status_banner().show_error(f"Export failed: {exc}")


def show_backup_dialog(tracker: PersonalDevelopmentTracker) -> None:
    from backup_dialog_ui import show_backup_dialog as _open_backup_dialog

    _open_backup_dialog(tracker)


def show_milestones_dialog(tracker: PersonalDevelopmentTracker) -> None:
    window = tk.Toplevel(tracker.root)
    window.title("Quarterly Milestones")
    window.geometry("720x520")
    window.minsize(640, 420)
    window.configure(bg=tracker.theme["bg"])
    window.transient(tracker.root)

    year, quarter, label = current_quarter_label()

    buttons = ttk.Frame(window)
    buttons.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=12)
    add_btn = ttk.Button(buttons, text="Add")
    add_btn.pack(side=tk.LEFT)
    apply_btn = ttk.Button(buttons, text="Apply")
    apply_btn.pack(side=tk.LEFT, padx=8)
    save_btn = ttk.Button(buttons, text="Save & Close")
    save_btn.pack(side=tk.RIGHT)
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side=tk.RIGHT, padx=8)

    ttk.Label(window, text=f"{label} — track what matters this quarter", font=("Helvetica", 13, "bold")).pack(
        side=tk.TOP, anchor="w", padx=12, pady=12
    )

    body = ttk.Frame(window)
    body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=12)
    body.columnconfigure(0, weight=1)
    body.rowconfigure(0, weight=1)

    listbox = tk.Listbox(body, height=12, exportselection=False)
    listbox.grid(row=0, column=0, sticky="nsew")
    style_listbox(listbox, tracker.theme)

    editor = ttk.Frame(body)
    editor.grid(row=0, column=1, sticky="nsew", padx=(12, 0))
    editor.columnconfigure(0, weight=1)

    title_var = tk.StringVar()
    status_var = tk.StringVar(value="open")
    domain_var = tk.StringVar(value="")
    progress_var = tk.StringVar(value="0")
    notes_text = scrolledtext.ScrolledText(editor, height=8, wrap=tk.WORD)
    style_text_widget(notes_text, tracker.theme)

    domain_choices = [""] + list(tracker.categories.keys())

    ttk.Label(editor, text="Title").grid(row=0, column=0, sticky="w")
    ttk.Entry(editor, textvariable=title_var, width=40).grid(row=1, column=0, sticky="ew", pady=(0, 8))
    meta_row = ttk.Frame(editor)
    meta_row.grid(row=2, column=0, sticky="ew", pady=(0, 8))
    ttk.Label(meta_row, text="Status").pack(side=tk.LEFT)
    ttk.Combobox(
        meta_row, textvariable=status_var, values=["open", "in_progress", "done"],
        state="readonly", width=12,
    ).pack(side=tk.LEFT, padx=(4, 12))
    ttk.Label(meta_row, text="Progress %").pack(side=tk.LEFT)
    ttk.Spinbox(meta_row, from_=0, to=100, increment=5, textvariable=progress_var, width=5).pack(
        side=tk.LEFT, padx=4
    )
    ttk.Label(editor, text="Linked life domain").grid(row=3, column=0, sticky="w")
    ttk.Combobox(
        editor, textvariable=domain_var, values=domain_choices, state="readonly"
    ).grid(row=4, column=0, sticky="ew", pady=(0, 8))
    ttk.Label(editor, text="Notes (supports [[journal:…]] / [[domain:…]] links)").grid(
        row=5, column=0, sticky="w"
    )
    notes_text.grid(row=6, column=0, sticky="nsew")
    editor.rowconfigure(6, weight=1)

    working = list(tracker.milestones)

    def refresh_list(select_index: int | None = None) -> None:
        listbox.delete(0, tk.END)
        for item in working:
            status = item.get("status", "open")
            mark = "✓" if status == "done" else "○"
            progress = item.get("progress", 0)
            suffix = f" — {progress}%" if progress else ""
            domain = item.get("domain") or ""
            domain_tag = f" [{domain}]" if domain else ""
            listbox.insert(tk.END, f"{mark} {item.get('title', '')}{suffix}{domain_tag}")
        if select_index is not None and 0 <= select_index < len(working):
            listbox.selection_set(select_index)
            load_selected()

    def load_selected(*_args: object) -> None:
        selection = listbox.curselection()
        if not selection:
            return
        item = working[selection[0]]
        title_var.set(item.get("title", ""))
        status_var.set(item.get("status", "open"))
        domain_var.set(item.get("domain", "") or "")
        progress_var.set(str(item.get("progress", 0)))
        notes_text.delete("1.0", tk.END)
        notes_text.insert("1.0", item.get("notes", ""))

    def apply_editor() -> None:
        selection = listbox.curselection()
        if not selection:
            return
        item = working[selection[0]]
        item["title"] = title_var.get().strip() or item.get("title", "Untitled")
        item["status"] = status_var.get()
        item["domain"] = domain_var.get().strip()
        try:
            item["progress"] = max(0, min(100, int(float(progress_var.get() or 0))))
        except (TypeError, ValueError):
            item["progress"] = item.get("progress", 0)
        if item["status"] == "done":
            item["progress"] = 100
            if not item.get("completed_date"):
                item["completed_date"] = datetime.now().strftime("%Y-%m-%d")
        item["notes"] = notes_text.get("1.0", tk.END).strip()
        refresh_list(selection[0])

    def add_milestone() -> None:
        working.append(
            {
                "year": year,
                "quarter": quarter,
                "title": f"New milestone for {label}",
                "status": "open",
                "notes": "",
                "completed_date": "",
                "domain": "",
                "progress": 0,
            }
        )
        refresh_list(len(working) - 1)

    def save_all() -> None:
        apply_editor()
        tracker.milestones = working
        tracker._invalidate_caches()
        summary = milestone_summary(tracker.milestones)

        def on_saved(ok: bool, _err: BaseException | None) -> None:
            if ok:
                tracker.show_save_success_banner(summary)

        tracker.save_data(on_complete=on_saved)
        window.destroy()
        tracker.refresh_dashboard()

    listbox.bind("<<ListboxSelect>>", load_selected)

    add_btn.configure(command=add_milestone)
    apply_btn.configure(command=apply_editor)
    save_btn.configure(command=save_all)

    refresh_list(0 if working else None)


def show_security_dialog(tracker: PersonalDevelopmentTracker) -> None:
    window = tk.Toplevel(tracker.root)
    window.title("Data & Security")
    window.geometry("580x560")
    window.minsize(520, 480)
    window.configure(bg=tracker.theme["bg"])
    window.transient(tracker.root)

    outer, inner, _canvas = ui_scroll.make_scrollable_frame(
        window, theme=tracker.theme, chrome_bg=tracker.theme["bg"]
    )
    outer.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=8)

    encrypted = bool(tracker.settings.get("encryption_enabled"))
    ttk.Label(inner, text="Encryption at rest", font=("Helvetica", 13, "bold")).pack(anchor="w", padx=15, pady=(15, 4))
    ttk.Label(inner, text=vault_encryption_disclosure(vault_on=encrypted), wraplength=500).pack(
        anchor="w", padx=15
    )

    if not CRYPTO_AVAILABLE:
        ttk.Label(
            inner,
            text="Install cryptography for encryption: pip install cryptography",
            foreground=tracker.theme.get("accent", "#5B8DEF"),
            wraplength=500,
        ).pack(anchor="w", padx=15, pady=8)

    ttk.Label(
        inner,
        text="Passphrase is kept in memory for this session only. "
        "If you forget it, encrypted data cannot be recovered.",
        wraplength=500,
    ).pack(anchor="w", padx=15, pady=8)

    def _save_security_settings(*, allow_plaintext_downgrade: bool = False) -> BaseException | None:
        """Flush settings to disk; return an error when the write fails."""
        if not wait_for_tracker_save_idle(tracker):
            return OSError("Another save is still in progress. Try again in a moment.")
        ok, err = tracker.save_data_flush_and_wait(
            allow_plaintext_downgrade=allow_plaintext_downgrade,
        )
        if ok:
            return None
        return err or OSError("Could not save data.")

    enc_busy = {"active": False}
    enc_action_buttons: list[ttk.Button] = []

    def _set_enc_actions_enabled(enabled: bool) -> None:
        state = tk.NORMAL if enabled else tk.DISABLED
        for btn in enc_action_buttons:
            try:
                btn.configure(state=state)
            except tk.TclError:
                pass

    def _run_enc_action(action: Callable[[], None]) -> None:
        if enc_busy["active"]:
            return
        enc_busy["active"] = True
        _set_enc_actions_enabled(False)
        try:
            action()
        finally:
            enc_busy["active"] = False
            _set_enc_actions_enabled(True)

    def enable_encryption() -> None:
        if not CRYPTO_AVAILABLE:
            messagebox.showwarning("Unavailable", "Install cryptography first.")
            return
        passphrase = simpledialog.askstring("Set passphrase", "Choose a passphrase:", show="*", parent=window)
        if not passphrase:
            return
        confirm = simpledialog.askstring("Confirm", "Re-enter passphrase:", show="*", parent=window)
        if not confirm:
            return
        if passphrase != confirm:
            messagebox.showerror("Mismatch", "Passphrases do not match.")
            return
        if not wait_for_tracker_save_idle(tracker):
            messagebox.showerror(
                "Save in progress",
                "Another save is still in progress. Try again in a moment.",
            )
            return
        prev_enabled = bool(tracker.settings.get("encryption_enabled"))
        prev_passphrase = tracker.vault_passphrase
        try:
            tracker.vault_passphrase = passphrase
            tracker.settings["encryption_enabled"] = True
            save_err = _save_security_settings()
            if save_err is not None:
                tracker.settings["encryption_enabled"] = prev_enabled
                tracker.vault_passphrase = prev_passphrase
                from progression.fitness_store_io import configure_fitness_vault

                configure_fitness_vault(
                    encryption_enabled=bool(tracker.settings.get("encryption_enabled")),
                    passphrase=tracker.vault_passphrase,
                )
                messagebox.showerror("Failed", str(save_err))
                return
            import profiles as profiles_module

            profiles_module.set_journal_vault_marker(
                profiles_module.get_active_profile_id(),
                on=True,
            )
            from assistant_chat_store import enable_vault_encryption_for_assistant_chats

            enable_vault_encryption_for_assistant_chats(data_file(), passphrase)
            panel = getattr(tracker, "_assistant_panel", None)
            if panel is not None:
                panel.reload_for_journal(data_file())
            window.destroy()
            messagebox.showinfo("Enabled", "Vault encryption is now enabled for your journal and workout store.")
        except Exception as exc:  # noqa: BLE001
            tracker.settings["encryption_enabled"] = prev_enabled
            tracker.vault_passphrase = prev_passphrase
            from progression.fitness_store_io import configure_fitness_vault

            configure_fitness_vault(
                encryption_enabled=bool(tracker.settings.get("encryption_enabled")),
                passphrase=tracker.vault_passphrase,
            )
            messagebox.showerror("Failed", str(exc))

    def disable_encryption() -> None:
        prev_enabled = bool(tracker.settings.get("encryption_enabled"))
        prev_passphrase = tracker.vault_passphrase
        if encrypted:
            passphrase = simpledialog.askstring("Unlock", "Enter current passphrase:", show="*", parent=window)
            if not passphrase:
                return
            if not wait_for_tracker_save_idle(tracker):
                messagebox.showerror(
                    "Save in progress",
                    "Another save is still in progress. Try again in a moment.",
                )
                return
            tracker.vault_passphrase = passphrase
        elif not wait_for_tracker_save_idle(tracker):
            messagebox.showerror(
                "Save in progress",
                "Another save is still in progress. Try again in a moment.",
            )
            return
        import profiles as profiles_module

        try:
            profiles_module.set_journal_vault_marker(
                profiles_module.get_active_profile_id(),
                on=False,
            )
            tracker.settings["encryption_enabled"] = False
            save_err = _save_security_settings(allow_plaintext_downgrade=True)
            if save_err is not None:
                tracker.settings["encryption_enabled"] = prev_enabled
                tracker.vault_passphrase = prev_passphrase
                if prev_enabled:
                    profiles_module.set_journal_vault_marker(
                        profiles_module.get_active_profile_id(),
                        on=True,
                    )
                from progression.fitness_store_io import configure_fitness_vault

                configure_fitness_vault(
                    encryption_enabled=bool(tracker.settings.get("encryption_enabled")),
                    passphrase=tracker.vault_passphrase,
                )
                messagebox.showerror("Failed", str(save_err))
                return
            from assistant_chat_store import disable_vault_encryption_for_assistant_chats

            unlock = passphrase if encrypted else None
            disable_vault_encryption_for_assistant_chats(data_file(), unlock)
            tracker.vault_passphrase = None
            from progression.fitness_store_io import configure_fitness_vault

            configure_fitness_vault(encryption_enabled=False, passphrase=None)
            panel = getattr(tracker, "_assistant_panel", None)
            if panel is not None:
                panel.reload_for_journal(data_file())
            window.destroy()
            messagebox.showinfo("Disabled", "Vault is off. Journal and workout store saved without encryption.")
        except Exception as exc:  # noqa: BLE001
            tracker.settings["encryption_enabled"] = prev_enabled
            tracker.vault_passphrase = prev_passphrase
            if prev_enabled:
                try:
                    profiles_module.set_journal_vault_marker(
                        profiles_module.get_active_profile_id(),
                        on=True,
                    )
                except OSError:
                    pass
            from progression.fitness_store_io import configure_fitness_vault

            configure_fitness_vault(
                encryption_enabled=bool(tracker.settings.get("encryption_enabled")),
                passphrase=tracker.vault_passphrase,
            )
            messagebox.showerror("Failed", str(exc))

    def change_passphrase() -> None:
        if not encrypted:
            messagebox.showinfo("Not encrypted", "Enable encryption first.")
            return
        old = simpledialog.askstring("Current", "Current passphrase:", show="*", parent=window)
        if not old:
            return
        new = simpledialog.askstring("New", "New passphrase:", show="*", parent=window)
        if not new:
            return
        confirm = simpledialog.askstring("Confirm", "Confirm new passphrase:", show="*", parent=window)
        if not confirm:
            return
        if new != confirm:
            messagebox.showerror("Mismatch", "Passphrases do not match.")
            return
        if not wait_for_tracker_save_idle(tracker):
            messagebox.showerror(
                "Save in progress",
                "Another save is still in progress. Try again in a moment.",
            )
            return
        prev_passphrase = tracker.vault_passphrase
        unlock: str | None = None
        fitness_rewrapped = False

        def _restore_passphrase_after_failed_change() -> BaseException | None:
            rollback_err: BaseException | None = None
            restore_pass = prev_passphrase or unlock
            if fitness_rewrapped and restore_pass:
                try:
                    from progression.db import get_fitness_db_path
                    from progression.fitness_store_io import (
                        configure_fitness_vault,
                        rewrap_fitness_envelope_passphrase,
                    )

                    configure_fitness_vault(encryption_enabled=True, passphrase=new)
                    rewrap_fitness_envelope_passphrase(
                        get_fitness_db_path(),
                        old_passphrase=new,
                        new_passphrase=restore_pass,
                    )
                except Exception as exc:  # noqa: BLE001
                    rollback_err = exc
            tracker.vault_passphrase = prev_passphrase
            from progression.fitness_store_io import configure_fitness_vault

            configure_fitness_vault(
                encryption_enabled=True,
                passphrase=tracker.vault_passphrase,
            )
            return rollback_err

        try:
            payload = tracker._payload()
            encrypt_payload(payload, new)  # validate crypto works
            from progression.db import get_fitness_db_path
            from progression.fitness_store_io import (
                configure_fitness_vault,
                rewrap_fitness_envelope_passphrase,
            )

            unlock = old or prev_passphrase
            if unlock:
                configure_fitness_vault(encryption_enabled=True, passphrase=unlock)
                _security_passphrase_change_order_probe("rewrap")
                rewrap_fitness_envelope_passphrase(
                    get_fitness_db_path(),
                    old_passphrase=unlock,
                    new_passphrase=new,
                )
                fitness_rewrapped = True
            tracker.vault_passphrase = new
            configure_fitness_vault(encryption_enabled=True, passphrase=new)
            _security_passphrase_change_order_probe("journal_save")
            save_err = _save_security_settings()
            if save_err is not None:
                rollback_err = _restore_passphrase_after_failed_change()
                detail = str(save_err)
                if rollback_err is not None:
                    detail = (
                        f"{detail}\n\n"
                        "Workout data could not be restored to the previous passphrase. "
                        "Your journal still uses the old passphrase; contact support if "
                        f"workouts fail to open.\n({rollback_err})"
                    )
                messagebox.showerror("Failed", detail)
                return
            from assistant_chat_store import rewrap_assistant_chats_vault_passphrase

            try:
                rewrap_assistant_chats_vault_passphrase(data_file(), unlock, new)
            except Exception as chat_exc:  # noqa: BLE001
                tracker.vault_passphrase = unlock
                configure_fitness_vault(encryption_enabled=True, passphrase=unlock)
                save_err = _save_security_settings()
                detail = str(chat_exc)
                if save_err is not None:
                    detail = f"{detail}\n\nJournal could not be restored to the previous passphrase."
                messagebox.showerror("Failed", detail)
                return
            panel = getattr(tracker, "_assistant_panel", None)
            if panel is not None:
                panel.reload_for_journal(data_file())
            messagebox.showinfo("Updated", "Passphrase changed.")
        except Exception as exc:  # noqa: BLE001
            rollback_err = _restore_passphrase_after_failed_change()
            detail = str(exc)
            if rollback_err is not None:
                detail = (
                    f"{detail}\n\n"
                    "Workout data could not be restored to the previous passphrase. "
                    "Your journal still uses the old passphrase; contact support if "
                    f"workouts fail to open.\n({rollback_err})"
                )
            messagebox.showerror("Failed", detail)

    enc_buttons = ttk.Frame(inner)
    enc_buttons.pack(fill=tk.X, padx=15, pady=(8, 12))
    if not encrypted:
        enc_action_buttons.append(
            ttk.Button(
                enc_buttons,
                text="Enable encryption…",
                command=lambda: _run_enc_action(enable_encryption),
            )
        )
        enc_action_buttons[-1].pack(side=tk.LEFT)
    else:
        enc_action_buttons.append(
            ttk.Button(
                enc_buttons,
                text="Change passphrase…",
                command=lambda: _run_enc_action(change_passphrase),
            )
        )
        enc_action_buttons[-1].pack(side=tk.LEFT, padx=4)
        enc_action_buttons.append(
            ttk.Button(
                enc_buttons,
                text="Disable encryption…",
                command=lambda: _run_enc_action(disable_encryption),
            )
        )
        enc_action_buttons[-1].pack(side=tk.LEFT, padx=4)

    ttk.Separator(inner, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=15, pady=8)
    ttk.Label(inner, text="Assistant", font=("Helvetica", 13, "bold")).pack(
        anchor="w", padx=15, pady=(4, 4)
    )
    ttk.Label(
        inner,
        text="Chat history is saved per profile on this device. Deleting chat history does not "
        "remove copies in backups you exported earlier. Automatic safety copies taken before "
        "restore or sync do not include chat history.",
        wraplength=500,
        style="Muted.TLabel",
    ).pack(anchor="w", padx=15, pady=(0, 6))

    def open_assistant_delete_history() -> None:
        from assistant_panel import open_delete_all_confirm

        window.withdraw()
        open_delete_all_confirm(tracker)

        def restore_settings() -> None:
            try:
                if window.winfo_exists():
                    window.deiconify()
                    window.lift()
            except tk.TclError:
                pass

        tracker.root.after(200, restore_settings)

    ttk.Button(
        inner,
        text="Delete chat history…",
        command=open_assistant_delete_history,
    ).pack(anchor="w", padx=15, pady=(0, 8))

    ttk.Separator(inner, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=15, pady=8)
    ttk.Label(inner, text="Life-area logging", font=("Helvetica", 13, "bold")).pack(
        anchor="w", padx=15, pady=(4, 4)
    )
    show_guidance = tk.BooleanVar(value=not bool(tracker.settings.get("hide_post_log_guidance")))

    def on_guidance_toggle() -> None:
        tracker.settings["hide_post_log_guidance"] = not bool(show_guidance.get())
        tracker.save_data(flush=True)

    ttk.Checkbutton(
        inner,
        text="Show guidance tips after saving a life-area log",
        variable=show_guidance,
        command=on_guidance_toggle,
    ).pack(anchor="w", padx=15, pady=2)

    ttk.Separator(inner, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=15, pady=8)
    ttk.Label(inner, text="Reminders & background", font=("Helvetica", 13, "bold")).pack(
        anchor="w", padx=15, pady=(4, 4)
    )
    ttk.Label(
        inner,
        text="Windows toasts only fire while Integral is running. The portable zip is not an "
        "installed background service — enable the options below so reminders can keep working "
        "after you close the window or after you sign in.",
        wraplength=500,
        style="Muted.TLabel",
    ).pack(anchor="w", padx=15, pady=(0, 8))

    tracker.settings = normalize_notification_settings(tracker.settings)
    notes = tracker.settings["notifications"]
    if autostart_windows.is_supported():
        notes["start_with_windows"] = autostart_windows.is_enabled()
        tracker.settings["notifications"] = notes
    reminders_on = tk.BooleanVar(value=bool(notes.get("enabled", True)))
    minimize_on_close = tk.BooleanVar(value=bool(notes.get("minimize_on_close", False)))
    start_with_windows = tk.BooleanVar(value=bool(notes.get("start_with_windows", False)))

    def persist_notification_flags() -> None:
        tracker.settings = normalize_notification_settings(tracker.settings)
        tracker.settings["notifications"]["enabled"] = bool(reminders_on.get())
        tracker.settings["notifications"]["minimize_on_close"] = bool(minimize_on_close.get())
        tracker.settings["notifications"]["start_with_windows"] = bool(start_with_windows.get())
        tracker.save_data(flush=True)

    def on_reminders_toggle() -> None:
        persist_notification_flags()

    def on_minimize_toggle() -> None:
        persist_notification_flags()

    def on_autostart_toggle() -> None:
        if not autostart_windows.is_supported():
            start_with_windows.set(False)
            messagebox.showinfo("Start with Windows", "Only available on Windows.", parent=window)
            return
        try:
            autostart_windows.set_enabled(bool(start_with_windows.get()))
        except OSError as exc:
            start_with_windows.set(autostart_windows.is_enabled())
            messagebox.showerror("Start with Windows", str(exc), parent=window)
            return
        persist_notification_flags()

    ttk.Checkbutton(
        inner,
        text="Enable daily reminder toasts (while Integral is running)",
        variable=reminders_on,
        command=on_reminders_toggle,
    ).pack(anchor="w", padx=15, pady=2)
    ttk.Checkbutton(
        inner,
        text="Minimize to taskbar on close (keep reminders running)",
        variable=minimize_on_close,
        command=on_minimize_toggle,
    ).pack(anchor="w", padx=15, pady=2)
    autostart_cb = ttk.Checkbutton(
        inner,
        text="Start Integral with Windows",
        variable=start_with_windows,
        command=on_autostart_toggle,
    )
    autostart_cb.pack(anchor="w", padx=15, pady=2)
    if not autostart_windows.is_supported():
        autostart_cb.state(["disabled"])

    ttk.Label(
        inner, text="Practice reminders", font=("Helvetica", 12, "bold")
    ).pack(anchor="w", padx=15, pady=(10, 2))
    ttk.Label(
        inner,
        text="Nudges for specific routines (e.g. \"Five Tibetan Rites + 10 min breathing\"). "
        "Each fires once per day at its time while Integral is running.",
        wraplength=500,
        style="Muted.TLabel",
    ).pack(anchor="w", padx=15, pady=(0, 6))

    practice_list = ttk.Frame(inner)
    practice_list.pack(fill=tk.X, padx=15, pady=(0, 4))

    def refresh_practice_reminders() -> None:
        for child in practice_list.winfo_children():
            child.destroy()
        tracker.settings = normalize_notification_settings(tracker.settings)
        reminders = tracker.settings["notifications"].get("practice_reminders") or []
        if not reminders:
            ttk.Label(
                practice_list, text="No practice reminders yet.", style="Muted.TLabel"
            ).pack(anchor="w")
            return
        for index, reminder in enumerate(reminders):
            row = ttk.Frame(practice_list)
            row.pack(fill=tk.X, pady=1)
            state = "" if reminder.get("enabled", True) else " (off)"
            ttk.Label(
                row, text=f"{reminder['time']}  —  {reminder['label']}{state}"
            ).pack(side=tk.LEFT)
            ttk.Button(
                row,
                text="Remove",
                width=8,
                command=lambda i=index: remove_practice_reminder(i),
            ).pack(side=tk.RIGHT)

    def remove_practice_reminder(index: int) -> None:
        tracker.settings = normalize_notification_settings(tracker.settings)
        reminders = list(tracker.settings["notifications"].get("practice_reminders") or [])
        if 0 <= index < len(reminders):
            reminders.pop(index)
            tracker.settings["notifications"]["practice_reminders"] = reminders
            tracker.save_data(flush=True)
        refresh_practice_reminders()

    add_row = ttk.Frame(inner)
    add_row.pack(fill=tk.X, padx=15, pady=(2, 4))
    new_label = tk.StringVar()
    new_time = tk.StringVar(value="07:00")
    ttk.Entry(add_row, textvariable=new_label, width=32).pack(side=tk.LEFT)
    ttk.Label(add_row, text="at").pack(side=tk.LEFT, padx=4)
    ttk.Entry(add_row, textvariable=new_time, width=7).pack(side=tk.LEFT)

    def add_practice_reminder() -> None:
        label = new_label.get().strip()
        time_value = new_time.get().strip()
        if not label:
            messagebox.showinfo("Practice reminder", "Enter a practice name.", parent=window)
            return
        tracker.settings = normalize_notification_settings(tracker.settings)
        reminders = list(tracker.settings["notifications"].get("practice_reminders") or [])
        reminders.append({"label": label, "time": time_value, "enabled": True})
        tracker.settings["notifications"]["practice_reminders"] = reminders
        tracker.settings = normalize_notification_settings(tracker.settings)
        if not any(
            r["label"] == label for r in tracker.settings["notifications"]["practice_reminders"]
        ):
            messagebox.showinfo(
                "Practice reminder", "Use a valid time as HH:MM (24h).", parent=window
            )
            return
        tracker.save_data(flush=True)
        new_label.set("")
        refresh_practice_reminders()

    ttk.Button(add_row, text="Add", width=6, command=add_practice_reminder).pack(
        side=tk.LEFT, padx=6
    )
    refresh_practice_reminders()

    ttk.Separator(inner, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=15, pady=12)
    ttk.Label(inner, text="Quick Capture", font=("Helvetica", 13, "bold")).pack(
        anchor="w", padx=15, pady=(4, 4)
    )
    ttk.Label(
        inner,
        text="Optional always-on-top panel for parking links into a life domain or starting a "
        "journal thought while you browse. Off by default — when off, no overlay and no "
        "YouTube title lookups.",
        wraplength=500,
        style="Muted.TLabel",
    ).pack(anchor="w", padx=15, pady=(0, 8))

    tracker.settings = quick_capture.apply_quick_capture_settings(
        tracker.settings,
        quick_capture.normalize_quick_capture_settings(tracker.settings),
    )
    capture_on = tk.BooleanVar(value=quick_capture.is_quick_capture_enabled(tracker.settings))

    def on_quick_capture_toggle() -> None:
        tracker.set_quick_capture_enabled(bool(capture_on.get()), persist=True)

    ttk.Checkbutton(
        inner,
        text="Enable Quick Capture panel (always on top)",
        variable=capture_on,
        command=on_quick_capture_toggle,
    ).pack(anchor="w", padx=15, pady=2)

    ttk.Separator(inner, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=15, pady=12)
    ttk.Label(inner, text="OS deep links", font=("Helvetica", 13, "bold")).pack(
        anchor="w", padx=15, pady=(4, 4)
    )
    ttk.Label(
        inner,
        text="Register integral:// so links like integral://journal/{id} pasted in a browser, "
        "chat, or notes app open Integral to that journal entry. Uses your user account only (HKCU).",
        wraplength=500,
        style="Muted.TLabel",
    ).pack(anchor="w", padx=15, pady=(0, 8))

    protocol_on = tk.BooleanVar(
        value=bool(tracker.settings.get("os_protocol_enabled", protocol_windows.is_registered()))
    )
    if protocol_windows.is_supported():
        protocol_on.set(protocol_windows.is_registered())

    def on_protocol_toggle() -> None:
        if not protocol_windows.is_supported():
            protocol_on.set(False)
            messagebox.showinfo("OS deep links", "Only available on Windows.", parent=window)
            return
        try:
            protocol_windows.set_registered(bool(protocol_on.get()))
        except OSError as exc:
            protocol_on.set(protocol_windows.is_registered())
            messagebox.showerror("OS deep links", str(exc), parent=window)
            return
        tracker.settings["os_protocol_enabled"] = bool(protocol_on.get())
        tracker.save_data(flush=True)

    protocol_cb = ttk.Checkbutton(
        inner,
        text="Register integral:// protocol with Windows",
        variable=protocol_on,
        command=on_protocol_toggle,
    )
    protocol_cb.pack(anchor="w", padx=15, pady=2)
    if not protocol_windows.is_supported():
        protocol_cb.state(["disabled"])

    ttk.Separator(inner, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=15, pady=12)
    ttk.Label(inner, text="YouTube history (Takeout)", font=("Helvetica", 13, "bold")).pack(
        anchor="w", padx=15, pady=(4, 4)
    )
    ttk.Label(
        inner,
        text=(
            "Google does not let apps pull full watch history via API. Export free from "
            "takeout.google.com → deselect all → YouTube and YouTube Music → History (JSON) → "
            "download → import here. No API keys. Re-import merges and skips duplicates."
        ),
        wraplength=500,
        style="Muted.TLabel",
    ).pack(anchor="w", padx=15, pady=(0, 8))

    history = youtube_takeout.normalize_youtube_history(
        getattr(tracker, "youtube_history", None)
    )
    count = len(history.get("events") or [])
    yt_status = ttk.Label(
        inner,
        text=f"Imported watches: {count}"
        + (f"  ·  last import {history.get('last_import_at')}" if history.get("last_import_at") else ""),
        wraplength=500,
    )
    yt_status.pack(anchor="w", padx=15, pady=(0, 6))

    rollup_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(
        inner,
        text=(
            "Append daily watch summaries to Content / Art notes on days you already "
            "logged those domains (never creates new day logs or ratings)"
        ),
        variable=rollup_var,
    ).pack(anchor="w", padx=15, pady=2)

    def refresh_yt_status() -> None:
        store = youtube_takeout.normalize_youtube_history(tracker.youtube_history)
        n = len(store.get("events") or [])
        last = store.get("last_import_at") or ""
        yt_status.configure(
            text=f"Imported watches: {n}" + (f"  ·  last import {last}" if last else "")
        )

    def import_youtube_takeout() -> None:
        path = filedialog.askopenfilename(
            title="Choose Takeout watch-history.json or zip",
            filetypes=[
                ("Takeout JSON or zip", "*.json;*.zip"),
                ("JSON", "*.json"),
                ("Zip", "*.zip"),
                ("All files", "*.*"),
            ],
            parent=window,
        )
        if not path:
            return
        try:
            incoming, unparsed = youtube_takeout.load_events_from_path(path)
            before_ids = {e["id"] for e in tracker.youtube_history.get("events") or []}
            merged, stats = youtube_takeout.merge_events(
                tracker.youtube_history, incoming, unparsed=unparsed
            )
            tracker.youtube_history = merged
            if rollup_var.get():
                new_ids = {
                    e["id"]
                    for e in merged["events"]
                    if e["id"] not in before_ids
                }
                # Fresh imports annotate only touched days; re-import with rollup
                # refreshes summaries from the full stored history for already-logged days.
                only_ids = new_ids if stats["added"] else None
                tracker.entries = youtube_takeout.apply_day_note_rollup(
                    tracker.entries,
                    merged,
                    only_event_ids=only_ids,
                )
            tracker.save_data(flush=True)
            refresh_yt_status()
            if hasattr(tracker, "refresh_dashboard"):
                tracker.refresh_dashboard()
            messagebox.showinfo(
                "YouTube Takeout",
                f"Added {stats['added']}, skipped {stats['skipped']} duplicates, "
                f"unparsed {stats['unparsed']}.\n\n"
                "Tip: export History as JSON from Google Takeout when you want a refresh.",
                parent=window,
            )
        except (OSError, ValueError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
            messagebox.showerror("YouTube Takeout", str(exc), parent=window)

    def browse_youtube_history() -> None:
        show_youtube_history_dialog(tracker)

    yt_buttons = ttk.Frame(inner)
    yt_buttons.pack(fill=tk.X, padx=15, pady=(8, 4))
    ttk.Button(yt_buttons, text="Import YouTube Takeout…", command=import_youtube_takeout).pack(
        side=tk.LEFT
    )
    ttk.Button(yt_buttons, text="Browse history…", command=browse_youtube_history).pack(
        side=tk.LEFT, padx=8
    )

    def send_test() -> None:
        ok = show_windows_notification(APP_NAME, "Test notification from Integral — reminders are working.")
        if ok:
            messagebox.showinfo("Test notification", "Toast dispatched. If you did not see it, check Windows notification settings for Integral / PowerShell.", parent=window)
        else:
            messagebox.showwarning(
                "Test notification",
                "Could not send a Windows toast from this session (non-Windows or blocked).",
                parent=window,
            )

    rem_buttons = ttk.Frame(inner)
    rem_buttons.pack(fill=tk.X, padx=15, pady=(10, 8))
    ttk.Button(rem_buttons, text="Send test notification", command=send_test).pack(side=tk.LEFT)
    ttk.Button(
        rem_buttons,
        text="Quit Integral completely",
        command=lambda: (window.destroy(), tracker.quit_app()),
    ).pack(side=tk.LEFT, padx=8)

    footer = ttk.Frame(window, padding=(15, 8, 15, 12))
    footer.pack(side=tk.BOTTOM, fill=tk.X)
    close_btn = ttk.Button(footer, text="Close", command=window.destroy)
    close_btn.pack(side=tk.RIGHT)
    from ui_accent import wire_escape_cancel

    wire_escape_cancel(window, cancel_btn=close_btn)


def show_youtube_history_dialog(tracker: PersonalDevelopmentTracker) -> None:
    """Browse imported Takeout watches (recent first)."""
    window = tk.Toplevel(tracker.root)
    window.title("YouTube history")
    window.geometry("640x420")
    window.minsize(480, 320)
    window.configure(bg=tracker.theme["bg"])
    window.transient(tracker.root)

    ttk.Label(
        window,
        text="Imported from Google Takeout (local only). Music → Art rollups; other watches → Content.",
        wraplength=600,
        style="Muted.TLabel",
    ).pack(anchor="w", padx=12, pady=(12, 6))

    listbox = tk.Listbox(window, font=FONTS.get("body", ("Helvetica", 10)), height=16)
    style_listbox(listbox, tracker.theme)
    listbox.pack(fill=tk.BOTH, expand=True, padx=12, pady=6)

    events = youtube_takeout.recent_events(getattr(tracker, "youtube_history", None), limit=500)
    if not events:
        listbox.insert(tk.END, "(No watches imported yet — use Data & Security → Import YouTube Takeout…)")
    else:
        for event in events:
            when = str(event.get("watched_at") or "")[:19].replace("T", " ")
            source = event.get("source") or "youtube"
            channel = event.get("channel") or ""
            title = event.get("title") or "(untitled)"
            suffix = f" — {channel}" if channel else ""
            listbox.insert(tk.END, f"{when}  [{source}]  {title}{suffix}")

    footer = ttk.Frame(window, padding=(12, 8, 12, 12))
    footer.pack(side=tk.BOTTOM, fill=tk.X)
    ttk.Label(footer, text=f"{len(events)} shown (cap 500)").pack(side=tk.LEFT)
    ttk.Button(footer, text="Close", command=window.destroy).pack(side=tk.RIGHT)


def prompt_vault_unlock(tracker: PersonalDevelopmentTracker) -> bool:
    envelope_path = encrypted_journal_envelope_path(tracker.data_path)
    if envelope_path is None:
        return True
    for _attempt in range(3):
        passphrase = simpledialog.askstring(
            "Unlock Integral",
            "Enter your journal passphrase:",
            show="*",
            parent=tracker.root,
        )
        if passphrase is None:
            return False
        try:
            from vault import decrypt_payload

            with open(envelope_path, encoding="utf-8") as handle:
                envelope = json.load(handle)
            decrypt_payload(envelope, passphrase)
            tracker.vault_passphrase = passphrase
            return True
        except Exception:  # noqa: BLE001
            messagebox.showerror("Unlock failed", "Incorrect passphrase.")
    return False


def show_onboarding(
    tracker: PersonalDevelopmentTracker,
    on_done: Callable[[], None] | None = None,
    *,
    review_only: bool = False,
) -> None:
    window = tk.Toplevel(tracker.root)
    window.title("Welcome to Integral")
    window.geometry("640x580")
    window.minsize(480, 400)
    window.configure(bg=tracker.theme["bg"])
    window.transient(tracker.root)
    from ui_modal_grab import modal_grab_set

    modal_grab_set(tracker, window)

    footer = ttk.Frame(window, padding=(0, 16))
    footer.pack(side=tk.BOTTOM, fill=tk.X)

    ttk.Label(
        footer,
        text="Closing this window also finishes the welcome. You can read it again from More > Welcome.",
        style="Muted.TLabel",
        wraplength=580,
        justify=tk.LEFT,
    ).pack(side=tk.TOP, anchor="w", padx=20, pady=(0, 10))

    button_row = ttk.Frame(footer)
    button_row.pack(side=tk.TOP, fill=tk.X)

    ttk.Label(window, text="Tend every area of your life.", font=("Helvetica", 18, "bold")).pack(
        side=tk.TOP, anchor="w", padx=20, pady=(20, 8)
    )
    body = scrolledtext.ScrolledText(window, wrap=tk.WORD, font=("Helvetica", 11), height=14)
    style_text_widget(body, tracker.theme)
    body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=20, pady=8)
    body.insert(
        tk.END,
        "Integral is free, open-source software — your data stays on this machine.\n\n"
        "Integral offers optional depth across many life areas — financial, physical, mental, "
        "emotional, spiritual, relational, cultural, and what you take in (food, art, books, content).\n\n"
        "Daily logging (keep it light — never mandatory completeness):\n"
        "  • Pick any life area → 1–10 rating → Save. That's a complete honest day.\n"
        "  • You never need every category every day — unused domains stay quiet.\n"
        "  • Add checklist ticks, metrics, and notes only when you have energy.\n"
        "  • Skip freely. The tool works for you; you don't work for the tool.\n\n"
        "Overview shows a year-at-a-glance grid — click any day to explore.\n\n"
        "Fitness Hub includes reference tables from popular training books (CC, Tibetan Rites, "
        "Overcoming Gravity, and more). Integral is not sponsored by those authors — "
        "if you love a program, buy the book.\n\n"
        "Use Weekly Summary and Guidance for trends; Export and Backup in the footer when you want copies.\n",
    )
    body.config(state=tk.DISABLED)

    def finish(*, persist: bool = True) -> None:
        if persist and not review_only:
            tracker.settings["onboarding_complete"] = True
            tracker.save_data(flush=True)
        window.destroy()
        if on_done:
            on_done()

    def dismiss() -> None:
        finish(persist=not review_only)

    def start_with_template() -> None:
        show_template_picker(tracker, window)

    ttk.Button(button_row, text="Start with a template…", command=start_with_template).pack(
        side=tk.LEFT, padx=(20, 0)
    )
    get_started = ttk.Button(button_row, text="Get started", command=dismiss)
    get_started.pack(side=tk.RIGHT, padx=(0, 20))

    window.protocol("WM_DELETE_WINDOW", dismiss)

    from ui_accent import wire_escape_cancel

    wire_escape_cancel(window, cancel_command=dismiss)


def show_template_picker(
    tracker: PersonalDevelopmentTracker,
    parent: tk.Misc | None = None,
    *,
    on_apply: Callable[[str], None] | None = None,
) -> tk.Toplevel:
    """Pick and apply a pre-configured domain template.

    When ``on_apply`` is given the caller handles the merge (e.g. into an editor's working
    copy). Otherwise the template is applied directly to ``tracker.categories`` and saved.
    """
    parent = parent or tracker.root
    dlg = tk.Toplevel(parent)
    dlg.title("Apply a template")
    dlg.geometry("560x460")
    dlg.minsize(420, 360)
    dlg.configure(bg=tracker.theme["bg"])
    dlg.transient(parent)
    from ui_modal_grab import modal_grab_set

    modal_grab_set(tracker, dlg, parent=parent)

    ttk.Label(dlg, text="Apply a domain template", font=FONTS["heading"]).pack(
        anchor="w", padx=16, pady=(16, 4)
    )
    ttk.Label(
        dlg,
        text="Adds a coherent set of Life Domains. Existing domains are never overwritten.",
        style="Muted.TLabel",
        wraplength=500,
    ).pack(anchor="w", padx=16, pady=(0, 8))

    templates = domain_templates.list_templates()
    selected = tk.StringVar(value=templates[0]["id"] if templates else "")

    list_frame = ttk.Frame(dlg)
    list_frame.pack(fill=tk.BOTH, expand=True, padx=16, pady=8)
    for template in templates:
        ttk.Radiobutton(
            list_frame,
            text=f"{template['title']}  ({template['domain_count']} domains)",
            value=template["id"],
            variable=selected,
        ).pack(anchor="w", pady=(4, 0))
        ttk.Label(
            list_frame, text=template["description"], style="Muted.TLabel", wraplength=480
        ).pack(anchor="w", padx=24, pady=(0, 6))

    def apply_selected() -> None:
        template_id = selected.get()
        if not template_id:
            return
        if on_apply is not None:
            on_apply(template_id)
            dlg.destroy()
            return
        merged, added, skipped = domain_templates.apply_template(tracker.categories, template_id)
        tracker.categories = merged
        tracker._invalidate_caches()
        tracker.save_data()
        tracker.refresh_dashboard()
        dlg.destroy()
        message = f"Added {len(added)} domain(s)."
        if skipped:
            message += f" Skipped {len(skipped)} already present."
        messagebox.showinfo("Template applied", message, parent=parent)

    def close_picker_only() -> None:
        dlg.destroy()

    controls = ttk.Frame(dlg, padding=12)
    controls.pack(fill=tk.X, side=tk.BOTTOM)
    apply_btn = ttk.Button(controls, text="Apply", style="Accent.TButton", command=apply_selected)
    apply_btn.pack(side=tk.LEFT)
    cancel_btn = ttk.Button(controls, text="Cancel", command=close_picker_only)
    cancel_btn.pack(side=tk.RIGHT)
    dlg.protocol("WM_DELETE_WINDOW", close_picker_only)
    from ui_accent import wire_dialog_accent_keys

    wire_dialog_accent_keys(dlg, apply_btn, cancel_btn=cancel_btn)
    return dlg
