"""Full-window startup panel when encryption was turned off outside Data & Security (#366)."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

from progression.fitness_store_io import active_profile_encrypted_fitness_db_present
from vault import (
    peek_plaintext_journal_settings,
    reenable_journal_encryption,
    record_keep_encryption_off_choice,
    startup_should_show_vault_off_warning,
)

_ENCRYPT_INTRO_PLAIN = (
    "Use your previous passphrase, or choose a new one. This encrypts your journal and its backup."
)
_ENCRYPT_INTRO_FITNESS_ENCRYPTED = (
    "Enter your previous passphrase. This encrypts your journal and its backup and must match "
    "your encrypted workout store."
)

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

_BUSY_DELAY_MS = 180


class VaultOffStartupPanel:
    """Option A panel hosted directly on the main window (not a Toplevel)."""

    def __init__(self, tracker: PersonalDevelopmentTracker) -> None:
        self.tracker = tracker
        self.root = tracker.root
        self._state = "warning"
        self._busy = False
        self._closed = False
        self._result: str | None = None

        peek = peek_plaintext_journal_settings(tracker.data_path)
        tracker.settings = {**tracker.settings, **peek}
        tracker.apply_current_theme(force=True)

        self._frame = ttk.Frame(self.root, padding=(32, 28, 32, 24))
        self._frame.pack(fill=tk.BOTH, expand=True)

        self._title = ttk.Label(self._frame, text="", style="Title.TLabel", wraplength=720)
        self._title.pack(anchor="w", pady=(0, 12))
        self._body = ttk.Label(self._frame, text="", wraplength=720, justify=tk.LEFT)
        self._body.pack(anchor="w", pady=(0, 8))
        self._hint = ttk.Label(self._frame, text="", style="Muted.TLabel", wraplength=720, justify=tk.LEFT)
        self._hint.pack(anchor="w", pady=(0, 20))

        self._passphrase_block = ttk.Frame(self._frame)
        self._intro = ttk.Label(
            self._passphrase_block,
            text=_ENCRYPT_INTRO_PLAIN,
            wraplength=720,
            justify=tk.LEFT,
            style="Muted.TLabel",
        )
        self._pass_row = ttk.Frame(self._passphrase_block)
        self._confirm_row = ttk.Frame(self._passphrase_block)
        ttk.Label(self._pass_row, text="Passphrase").grid(row=0, column=0, sticky="w")
        ttk.Label(self._confirm_row, text="Confirm passphrase").grid(row=0, column=0, sticky="w")
        self._pass_entry = ttk.Entry(self._pass_row, show="*", width=32)
        self._confirm_entry = ttk.Entry(self._confirm_row, show="*", width=32)
        self._pass_entry.grid(row=0, column=1, sticky="ew", padx=(12, 8))
        self._confirm_entry.grid(row=0, column=1, sticky="ew", padx=(12, 8))
        self._pass_row.columnconfigure(1, weight=1)
        self._confirm_row.columnconfigure(1, weight=1)
        self._show_var = tk.BooleanVar(value=False)
        self._show_btn = ttk.Checkbutton(
            self._pass_row,
            text="Show",
            variable=self._show_var,
            command=self._toggle_show,
        )
        self._show_btn.grid(row=0, column=2, sticky="e")
        self._inline_error = ttk.Label(self._passphrase_block, text="", foreground="#b91c1c", wraplength=720)
        self._busy_row = ttk.Frame(self._passphrase_block, height=28)
        self._busy_row.pack_propagate(False)
        self._busy_label = ttk.Label(self._busy_row, text="")

        self._success_label = ttk.Label(self._frame, text="", wraplength=720, justify=tk.LEFT)

        self._busy_slot = ttk.Frame(self._frame, height=28)
        self._busy_slot.pack_propagate(False)

        self._buttons = ttk.Frame(self._frame)
        self._buttons.pack(fill=tk.X, pady=(16, 0))

        self._primary = ttk.Button(self._buttons, style="Accent.TButton", command=self._primary_action)
        self._secondary = ttk.Button(self._buttons, command=self._secondary_action)
        self._back_btn = ttk.Button(self._passphrase_block, text="Back", command=self._go_warning)

        self._prev_close = self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self.root.bind("<Return>", self._on_return, add="+")
        self.root.bind("<Escape>", self._on_escape, add="+")

        self._show_warning()

    def _toggle_show(self) -> None:
        show = "" if self._show_var.get() else "*"
        self._pass_entry.configure(show=show)
        self._confirm_entry.configure(show=show)

    def _set_busy(self, active: bool, *, label: str = "") -> None:
        self._busy = active
        state = tk.DISABLED if active else tk.NORMAL
        for widget in (
            self._primary,
            self._secondary,
            self._pass_entry,
            self._confirm_entry,
            self._show_btn,
            self._back_btn,
        ):
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass
        if active and label:
            self._busy_label.configure(text=label)
            self._busy_label.pack(anchor="w")
        else:
            self._busy_label.pack_forget()

    def _clear_passphrase_block(self) -> None:
        self._passphrase_block.pack_forget()
        self._inline_error.pack_forget()
        self._busy_row.pack_forget()
        self._back_btn.pack_forget()

    def _show_warning(self) -> None:
        self._state = "warning"
        self._clear_passphrase_block()
        self._success_label.pack_forget()
        self._title.configure(text="Encryption is off")
        self._body.configure(
            text=(
                "Your journal was encrypted last time, but it's now saved without encryption. "
                "This wasn't done from Data & Security."
            )
        )
        self._hint.configure(
            text=(
                "Keep it off leaves your journal unencrypted on this computer. "
                "You can turn encryption on later in Data & Security."
            )
        )
        self._primary.configure(text="Turn encryption back on", command=self._go_passphrase)
        self._secondary.configure(text="Keep it off", command=self._go_confirm)
        self._primary.pack(side=tk.RIGHT)
        self._secondary.pack(side=tk.RIGHT, padx=(0, 8))
        self._primary.focus_set()

    def _show_confirm(self) -> None:
        self._state = "confirm"
        self._clear_passphrase_block()
        self._success_label.pack_forget()
        self._title.configure(text="Keep encryption off?")
        self._body.configure(
            text=(
                "Your journal will stay unencrypted on this computer. Anyone who can open these files "
                "can read it. You can turn encryption on later in Data & Security."
            )
        )
        hint = "If an encrypted backup exists, it is kept."
        if active_profile_encrypted_fitness_db_present():
            hint += (
                " If your workout file is encrypted, it will be kept aside as fitness.db.encrypted-held "
                "so the app can open cleanly."
            )
        self._hint.configure(text=hint)
        self._primary.configure(text="Turn encryption back on", command=self._go_passphrase)
        self._secondary.configure(text="Keep it off", command=self._confirm_keep_off)
        self._primary.pack(side=tk.RIGHT)
        self._secondary.pack(side=tk.RIGHT, padx=(0, 8))
        self._primary.focus_set()

    def _show_passphrase(self) -> None:
        self._state = "passphrase"
        self._title.configure(text="Encryption is off")
        self._success_label.pack_forget()
        self._inline_error.configure(text="")
        self._pass_entry.delete(0, tk.END)
        self._confirm_entry.delete(0, tk.END)
        self._show_var.set(False)
        self._toggle_show()
        intro = (
            _ENCRYPT_INTRO_FITNESS_ENCRYPTED
            if active_profile_encrypted_fitness_db_present()
            else _ENCRYPT_INTRO_PLAIN
        )
        self._intro.configure(text=intro)
        self._intro.pack(anchor="w", pady=(0, 12))
        self._passphrase_block.pack(fill=tk.X)
        self._pass_row.pack(fill=tk.X, pady=(0, 8))
        self._confirm_row.pack(fill=tk.X, pady=(0, 4))
        self._inline_error.pack(anchor="w", pady=(4, 0))
        self._busy_row.pack(fill=tk.X, pady=(8, 0))
        self._back_btn.pack(anchor="w", pady=(12, 0))
        self._primary.configure(text="Turn encryption back on", command=self._submit_passphrase)
        self._secondary.pack_forget()
        self._primary.pack(side=tk.RIGHT)
        self._pass_entry.focus_set()

    def _go_warning(self) -> None:
        if self._busy:
            return
        self._show_warning()

    def _go_confirm(self) -> None:
        if self._busy:
            return
        self._show_confirm()

    def _go_passphrase(self) -> None:
        if self._busy:
            return
        self._show_passphrase()

    def _primary_action(self) -> None:
        if self._state == "warning":
            self._go_passphrase()
        elif self._state == "confirm":
            self._go_passphrase()
        elif self._state == "passphrase":
            self._submit_passphrase()

    def _secondary_action(self) -> None:
        if self._state == "warning":
            self._go_confirm()

    def _confirm_keep_off(self) -> None:
        if self._busy:
            return
        record_keep_encryption_off_choice(self.tracker.data_path)
        self._finish("continue")

    def _submit_passphrase(self) -> None:
        if self._busy:
            return
        p1 = self._pass_entry.get()
        p2 = self._confirm_entry.get()
        if not p1 or not p2:
            self._inline_error.configure(text="Enter and confirm your passphrase.")
            return
        if p1 != p2:
            self._inline_error.configure(text="Passphrases do not match.")
            return
        self._inline_error.configure(text="")
        self._set_busy(True, label="")
        self.root.after(_BUSY_DELAY_MS, lambda: self._start_encrypt_work(p1))

    def _start_encrypt_work(self, passphrase: str) -> None:
        self._busy_label.configure(text="Encrypting...")
        self._busy_label.pack(anchor="w")
        self.root.after(1, lambda: self._run_encrypt(passphrase))

    def _run_encrypt(self, passphrase: str) -> None:
        ok, message = reenable_journal_encryption(self.tracker.data_path, passphrase)
        if not ok:
            self._set_busy(False)
            self._inline_error.configure(text=message)
            return
        try:
            from assistant_chat_store import enable_vault_encryption_for_assistant_chats

            enable_vault_encryption_for_assistant_chats(self.tracker.data_path, passphrase)
        except Exception:
            self._set_busy(False)
            self._inline_error.configure(
                text=(
                    "Your journal is encrypted, but assistant chat encryption did not finish. "
                    "Try Turn encryption back on again or use Data & Security."
                )
            )
            return
        has_bak = _journal_has_backup_file(self.tracker.data_path)
        success = "Encryption is on. Your journal and its backup were encrypted."
        if not has_bak:
            success = "Encryption is on. Your journal was encrypted."
        self.tracker.vault_passphrase = passphrase
        self.tracker.settings["encryption_enabled"] = True
        from progression.fitness_store_io import configure_fitness_vault

        configure_fitness_vault(encryption_enabled=True, passphrase=passphrase)
        self._set_busy(False)
        self._clear_passphrase_block()
        self._title.pack_forget()
        self._body.pack_forget()
        self._hint.pack_forget()
        self._buttons.pack_forget()
        self._success_label.configure(text=success)
        self._success_label.pack(anchor="w")
        self.root.after(400, lambda: self._finish("continue"))

    def _on_return(self, event: tk.Event) -> str:
        if self._busy:
            return "break"
        if self._state in ("warning", "confirm"):
            self._primary_action()
            return "break"
        if self._state == "passphrase":
            self._submit_passphrase()
            return "break"
        return "break"

    def _on_escape(self, event: tk.Event) -> str:
        if self._busy:
            return "break"
        if self._state == "confirm":
            self._show_warning()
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
        """Block until the user continues or quits. Returns True to open the dashboard."""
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


def _journal_has_backup_file(data_path: str) -> bool:
    import os

    return os.path.isfile(f"{data_path}.bak")


def run_vault_off_startup_warning_if_needed(tracker: PersonalDevelopmentTracker) -> bool:
    """Show Option A when required. Returns False when startup should abort (window closed)."""
    if not startup_should_show_vault_off_warning(tracker.data_path):
        return True
    panel = VaultOffStartupPanel(tracker)
    return panel.run()