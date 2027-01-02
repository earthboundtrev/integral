"""Full-window startup panel when live journal is missing but encrypted backup exists (#364)."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

from vault import (
    MSG_MISSING_JOURNAL_RESTORE_FAILED,
    RESTORE_WRONG_PASSPHRASE_SENTINEL,
    format_encrypted_backup_saved_display,
    restore_missing_live_from_encrypted_backup,
    startup_should_offer_missing_journal_restore,
)

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

_BUSY_DELAY_MS = 180
_TITLE = "Your journal is missing"
_HINT = "Enter your journal passphrase to restore it."
_INLINE_WRONG = "Incorrect passphrase."
_BTN_RESTORE = "Restore backup"
_BTN_QUIT = "Quit"


def _body_text(data_path: str) -> str:
    bak_path = f"{data_path}.bak"
    when = format_encrypted_backup_saved_display(bak_path, include_days_ago=True)
    if when:
        return (
            f"Integral couldn't find your journal, but a backup from {when} is ready to restore. "
            "Restoring opens that journal with encryption on. The backup is kept."
        )
    return (
        "Integral couldn't find your journal, but an encrypted backup is ready to restore. "
        "Restoring opens that journal with encryption on. The backup is kept."
    )


def _success_text(data_path: str) -> str:
    bak_path = f"{data_path}.bak"
    when = format_encrypted_backup_saved_display(bak_path, include_days_ago=False)
    if when:
        return f"Your journal was restored from the {when} backup. Encryption is on."
    return "Your journal was restored. Encryption is on."


class MissingJournalRestorePanel:
    """Option A restore offer hosted on the main window (not a Toplevel)."""

    def __init__(self, tracker: PersonalDevelopmentTracker) -> None:
        self.tracker = tracker
        self.root = tracker.root
        self.data_path = tracker.data_path
        self._busy = False
        self._closed = False
        self._result: str | None = None

        tracker.apply_current_theme(force=True)

        self._frame = ttk.Frame(self.root, padding=(32, 28, 32, 24))
        self._frame.pack(fill=tk.BOTH, expand=True)

        self._title = ttk.Label(self._frame, text=_TITLE, style="Title.TLabel", wraplength=720)
        self._title.pack(anchor="w", pady=(0, 12))
        self._body = ttk.Label(self._frame, text=_body_text(self.data_path), wraplength=720, justify=tk.LEFT)
        self._body.pack(anchor="w", pady=(0, 8))
        self._hint = ttk.Label(self._frame, text=_HINT, style="Muted.TLabel", wraplength=720, justify=tk.LEFT)
        self._hint.pack(anchor="w", pady=(0, 20))

        self._pass_row = ttk.Frame(self._frame)
        ttk.Label(self._pass_row, text="Passphrase").grid(row=0, column=0, sticky="w")
        self._pass_entry = ttk.Entry(self._pass_row, show="*", width=32)
        self._pass_entry.grid(row=0, column=1, sticky="ew", padx=(12, 8))
        self._pass_row.columnconfigure(1, weight=1)
        self._show_var = tk.BooleanVar(value=False)
        self._show_btn = ttk.Checkbutton(
            self._pass_row,
            text="Show",
            variable=self._show_var,
            command=self._toggle_show,
        )
        self._show_btn.grid(row=0, column=2, sticky="e")
        self._pass_row.pack(fill=tk.X, pady=(0, 4))

        self._inline_error = ttk.Label(self._frame, text="", foreground="#b91c1c", wraplength=720)

        self._busy_row = ttk.Frame(self._frame, height=28)
        self._busy_row.pack_propagate(False)
        self._busy_label = ttk.Label(self._busy_row, text="")

        self._success_label = ttk.Label(self._frame, text="", wraplength=720, justify=tk.LEFT)

        self._buttons = ttk.Frame(self._frame)
        self._primary = ttk.Button(
            self._buttons,
            text=_BTN_RESTORE,
            style="Accent.TButton",
            command=self._submit_restore,
        )
        self._secondary = ttk.Button(self._buttons, text=_BTN_QUIT, command=self._quit)
        self._primary.pack(side=tk.RIGHT)
        self._secondary.pack(side=tk.RIGHT, padx=(0, 8))

        self._prev_close = self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self.root.bind("<Return>", self._on_return, add="+")
        self.root.bind("<Escape>", self._on_escape, add="+")

        self._inline_error.pack(anchor="w", pady=(4, 0))
        self._busy_row.pack(fill=tk.X, pady=(8, 0))
        self._buttons.pack(fill=tk.X, pady=(16, 0))
        self._pass_entry.focus_set()

    def _toggle_show(self) -> None:
        show = "" if self._show_var.get() else "*"
        self._pass_entry.configure(show=show)

    def _set_busy(self, active: bool, *, label: str = "") -> None:
        self._busy = active
        state = tk.DISABLED if active else tk.NORMAL
        for widget in (self._primary, self._secondary, self._pass_entry, self._show_btn):
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass
        if active and label:
            self._busy_label.configure(text=label)
            self._busy_label.pack(anchor="w")
        else:
            self._busy_label.pack_forget()

    def _submit_restore(self) -> None:
        if self._busy:
            return
        passphrase = self._pass_entry.get()
        if not passphrase:
            return
        self._inline_error.configure(text="")
        self._set_busy(True)
        self.root.after(_BUSY_DELAY_MS, lambda: self._start_restore_work(passphrase))

    def _start_restore_work(self, passphrase: str) -> None:
        self._busy_label.configure(text="Restoring...")
        self._busy_label.pack(anchor="w")
        self.root.after(1, lambda: self._run_restore(passphrase))

    def _run_restore(self, passphrase: str) -> None:
        ok, message = restore_missing_live_from_encrypted_backup(self.data_path, passphrase)
        if message == RESTORE_WRONG_PASSPHRASE_SENTINEL:
            self._set_busy(False)
            self._inline_error.configure(text=_INLINE_WRONG)
            return
        if not ok:
            self._set_busy(False)
            self._inline_error.configure(text=MSG_MISSING_JOURNAL_RESTORE_FAILED)
            return

        self.tracker.vault_passphrase = passphrase
        self.tracker.settings = {
            **self.tracker.settings,
            "encryption_enabled": True,
        }
        self._set_busy(False)
        self._title.pack_forget()
        self._body.pack_forget()
        self._hint.pack_forget()
        self._pass_row.pack_forget()
        self._inline_error.pack_forget()
        self._busy_row.pack_forget()
        self._buttons.pack_forget()
        self._success_label.configure(text=_success_text(self.data_path))
        self._success_label.pack(anchor="w")
        self.root.after(400, lambda: self._finish("continue"))

    def _quit(self) -> None:
        if self._busy:
            return
        self._finish("quit")

    def _on_return(self, event: tk.Event) -> str:
        if self._busy:
            return "break"
        self._submit_restore()
        return "break"

    def _on_escape(self, event: tk.Event) -> str:
        return "break"

    def _on_window_close(self) -> None:
        if self._busy:
            return
        self._finish("quit")

    def _finish(self, result: str) -> None:
        if self._closed:
            return
        self._closed = True
        self._result = result
        try:
            if hasattr(self, "_run_done"):
                self._run_done.set(True)
        except tk.TclError:
            pass
        try:
            self.root.unbind("<Return>")
            self.root.unbind("<Escape>")
        except tk.TclError:
            pass
        if self._prev_close is not None:
            self.root.protocol("WM_DELETE_WINDOW", self._prev_close)
        try:
            self._frame.destroy()
        except tk.TclError:
            pass

    def run(self) -> bool:
        self._run_done = tk.BooleanVar(self.root, value=False)

        def _poll() -> None:
            if self._closed or not self.root.winfo_exists():
                self._run_done.set(True)
                return
            try:
                self.root.update()
            except tk.TclError:
                self._run_done.set(True)
                return
            self.root.after(20, _poll)

        _poll()
        try:
            self.root.wait_variable(self._run_done)
        except tk.TclError:
            return False
        if self._result == "quit":
            return False
        return self._result == "continue"


def run_missing_journal_restore_if_needed(tracker: PersonalDevelopmentTracker) -> bool:
    """Show restore offer when required. Returns False when the user quit without restoring."""
    if not startup_should_offer_missing_journal_restore(tracker.data_path):
        return True
    panel = MissingJournalRestorePanel(tracker)
    return panel.run()