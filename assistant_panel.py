"""Docked Assistant chat panel (#239)."""

from __future__ import annotations

import copy
import threading
from typing import Any, Callable

import assistant_chat_store as chat_store
from ai_insights import (
    INSIGHT_KINDS,
    INSIGHT_KIND_ORDER,
    INSIGHT_STATUS_STOPPED,
    INSIGHT_STATUS_WRITING,
    INSIGHT_STOP_BTN_TEXT,
    InsightStreamControl,
    collect_recent_context,
    notify_assistant_panel_visible,
    ollama_installed,
)
from ollama_client import (
    DEFAULT_MODEL,
    abort_ollama_chat_stream,
    apply_assistant_settings,
    ensure_remote_host_confirmed,
    get_ollama_client,
    insight_header_lines,
    normalize_assistant_settings,
    ollama_chat,
    start_ollama_daemon,
)
from ollama_failures import (
    OllamaCancelled,
    OllamaConnectionLost,
    ollama_failure_message,
)
from theme import style_text_widget
from tk_worker import DeliveryGate, get_bridge, post_to_ui

DRAWER_BREAKPOINT_PX = 1000
MIN_MAIN_COLUMN_FOR_DOCK_PX = 640
ASSISTANT_TITLE = "Assistant"
STREAM_REPLY_MARK = "assistant_stream_reply"
BLOCKED_SUBLINE_TEXT = "Fix chat recovery before saving."
_MIN_PANEL_WIDTH_PX = 280

_HEADER_BTN_WIDTH = 2
_HEADER_BTN_PADX = (0, 2)

_LOCAL_COACH_SYSTEM = (
    "You are a concise, kind local assistant for Integral holistic life tracking. "
    "Answer based on the conversation and any context the user provides. "
    "Do not invent logged data. Keep replies practical and readable."
)


class AssistantPanelController:
    """Manages docked panel state, persistence hooks, and streaming."""

    def __init__(self, tracker: Any) -> None:
        self.tracker = tracker
        self.store: dict[str, Any] = chat_store.empty_store()
        self._shell_slot: Any = None
        self._overlay: Any = None
        self._panel_frame: Any = None
        self._ui: dict[str, Any] = {}
        self._stream = InsightStreamControl()
        self._busy = False
        self._stopped = False
        self._focus_before: Any = None
        self._drawer_mode = False
        self._destroyed = False
        self._chat_saves_blocked = False
        self._store_hydrated_from_disk = False

    def reload_for_journal(self, journal_path: str) -> None:
        passphrase = getattr(self.tracker, "vault_passphrase", None)
        self._chat_saves_blocked = False
        try:
            self.store = chat_store.load_store(
                journal_path,
                passphrase,
                on_recovery_prompt=self._prompt_restore_chat_from_backup,
                on_both_corrupt_prompt=lambda: False,
            )
        except chat_store.ChatLoadBlockedError:
            self._chat_saves_blocked = True
            self.store = chat_store.empty_store()
            self._set_status(
                "Chat history is damaged. Choose a recovery option before saving new messages."
            )
            self._show_chat_recovery_options(journal_path)
        except Exception:  # noqa: BLE001
            self.store = chat_store.empty_store()
        self._store_hydrated_from_disk = True
        if self._panel_frame is not None and self._panel_frame.winfo_exists():
            self._refresh_conversation_view()
            self._sync_header_line()

    def _prompt_restore_chat_from_backup(self, bak_path: str, bak_timestamp: str) -> bool:
        from tkinter import messagebox

        return messagebox.askyesno(
            "Restore chat backup?",
            (
                "Assistant chat history could not be loaded from the main file.\n\n"
                f"A backup from {bak_timestamp} is available.\n\n"
                "Restore chat history from that backup?"
            ),
            icon="warning",
            parent=self.tracker.root,
        )

    def flush_before_quit(self) -> None:
        if not self._store_hydrated_from_disk:
            return
        if not self._busy:
            try:
                self.persist()
            except Exception:  # noqa: BLE001
                pass
            return
        partial = self._ui.get("_stream_partial", "")
        if partial.strip() and not self._ui.get("_stop_partial_saved"):
            chat_store.append_message(self.store, role="assistant", content=partial)
        self._stream.request_stop(self.tracker.root)
        try:
            self.persist()
        except Exception:  # noqa: BLE001
            pass

    def persist(self, *, purge_after_delete_all: bool = False, rotate_bak: bool = False) -> None:
        encrypted = bool(self.tracker.settings.get("encryption_enabled"))
        passphrase = self.tracker.vault_passphrase
        path = self.tracker.data_path
        if getattr(self, "_chat_saves_blocked", False) or chat_store.chat_saves_blocked(path):
            self._set_status(
                "Chat history is damaged. Fix recovery before saving new messages."
            )
            return
        try:
            chat_store.save_store(
                path,
                self.store,
                encrypted=encrypted,
                passphrase=passphrase,
                rotate_bak=rotate_bak,
            )
        except (OSError, chat_store.ChatLoadBlockedError, ValueError) as exc:
            self._set_status(f"Could not save chat history: {exc}")
            return
        except Exception:  # noqa: BLE001
            self._set_status("Could not save chat history.")
            return
        if purge_after_delete_all:
            chat_store.purge_chat_artifacts(path)

    def _encryption_line(self) -> str:
        assistant = normalize_assistant_settings(self.tracker.settings)
        model = assistant.get("model") or DEFAULT_MODEL
        if self.tracker.settings.get("encryption_enabled"):
            return f"Local · {model} · saved encrypted"
        return f"Local · {model} · saved"

    def _panel_text_wraplength(self) -> int:
        width = int(self.store.get("panel", {}).get("width", chat_store.DEFAULT_PANEL_WIDTH))
        for widget in (self._ui.get("panel_body"), self._shell_slot):
            if widget is None:
                continue
            try:
                if not widget.winfo_exists():
                    continue
                measured = int(widget.winfo_width())
                if measured > 1:
                    width = measured
                    break
            except Exception:  # noqa: BLE001
                pass
        return max(160, width - 36)

    def _chat_saves_are_blocked(self) -> bool:
        path = getattr(self.tracker, "data_path", "") or ""
        return bool(
            getattr(self, "_chat_saves_blocked", False)
            or (path and chat_store.chat_saves_blocked(path))
        )

    def _sync_panel_wraplengths(self) -> None:
        wrap = self._panel_text_wraplength()
        sub = self._ui.get("sub_line")
        if sub is not None:
            try:
                sub.configure(wraplength=wrap)
            except Exception:  # noqa: BLE001
                pass
        confirm_lbl = self._ui.get("confirm_msg_lbl")
        if confirm_lbl is not None:
            try:
                if confirm_lbl.winfo_exists():
                    confirm_lbl.configure(wraplength=wrap)
            except Exception:  # noqa: BLE001
                pass

    def _update_send_available(self) -> None:
        btn = self._ui.get("send_btn")
        if btn is None or self._busy:
            return
        blocked = self._chat_saves_are_blocked()
        try:
            btn.configure(state="disabled" if blocked else "normal")
        except Exception:  # noqa: BLE001
            pass

    def _attach_header_tooltip(self, widget: Any, label: str) -> None:
        import tkinter as tk

        theme = self.tracker.theme
        tip_bg = theme.get("surface_alt", theme.get("bg", "#f5f5f5"))
        tip_fg = theme.get("fg", "#222")
        state: dict[str, tk.Toplevel | None] = {"win": None}

        def show(_event: tk.Event) -> None:
            if state["win"] is not None:
                return
            tip = tk.Toplevel(widget)
            tip.wm_overrideredirect(True)
            try:
                tip.attributes("-topmost", True)
            except tk.TclError:
                pass
            tk.Label(
                tip,
                text=label,
                bg=tip_bg,
                fg=tip_fg,
                relief=tk.SOLID,
                borderwidth=1,
                padx=6,
                pady=3,
            ).pack()
            tip.update_idletasks()
            x = widget.winfo_rootx() + 8
            y = widget.winfo_rooty() + widget.winfo_height() + 4
            tip.geometry(f"+{x}+{y}")
            state["win"] = tip

        def hide(_event: tk.Event) -> None:
            win = state.pop("win", None)
            if win is not None:
                try:
                    win.destroy()
                except tk.TclError:
                    pass

        widget.bind("<Enter>", show, add="+")
        widget.bind("<Leave>", hide, add="+")

    def _merge_panel_ui_state(self, prior_store: dict[str, Any]) -> None:
        prior_panel = prior_store.get("panel") or {}
        self.store.setdefault("panel", {})
        self.store["panel"]["open"] = bool(prior_panel.get("open"))
        width = prior_panel.get("width")
        if width is not None:
            try:
                self.store["panel"]["width"] = int(width)
            except (TypeError, ValueError):
                pass

    def ensure_mounted(self) -> None:
        if self._panel_frame is not None and self._panel_frame.winfo_exists():
            return
        self._build_panel()

    def toggle(self, open: bool | None = None) -> None:
        self.ensure_mounted()
        want_open = open if open is not None else not bool(self.store.get("panel", {}).get("open"))
        if not want_open and self._shell_slot is not None:
            try:
                width = int(self._shell_slot.winfo_width())
                if width >= 280:
                    self.store.setdefault("panel", {})["width"] = width
            except tk.TclError:
                pass
        self.store.setdefault("panel", {})["open"] = want_open
        self._apply_visibility()
        self.persist()
        if want_open:
            self._remember_focus()
            self._focus_input()
            notify_assistant_panel_visible(
                self.tracker.root,
                settings=dict(self.tracker.settings),
                set_status=lambda m: self._set_status(m),
            )
        else:
            self._restore_focus()

    def _remember_focus(self) -> None:
        try:
            self._focus_before = self.tracker.root.focus_get()
        except (KeyError, AttributeError):
            self._focus_before = None

    def _restore_focus(self) -> None:
        target = self._focus_before
        self._focus_before = None
        if target is None:
            return
        try:
            if target.winfo_exists():
                target.focus_set()
        except Exception:  # noqa: BLE001
            pass

    def _apply_visibility(self) -> None:
        open_panel = bool(self.store.get("panel", {}).get("open"))
        if not open_panel:
            if self._shell_slot is not None:
                try:
                    self._shell_slot.pack_forget()
                except Exception:  # noqa: BLE001
                    pass
            if self._overlay is not None:
                try:
                    self._overlay.place_forget()
                except Exception:  # noqa: BLE001
                    pass
            return
        self._update_layout_mode()
        if self._drawer_mode:
            if self._shell_slot is not None:
                try:
                    self._shell_slot.pack_forget()
                except Exception:  # noqa: BLE001
                    pass
            self._repack_main_column_full_width()
            self._place_drawer()
        else:
            if self._overlay is not None:
                try:
                    self._overlay.place_forget()
                except Exception:  # noqa: BLE001
                    pass
            if self._shell_slot is not None:
                try:
                    self._shell_slot.place_forget()
                except Exception:  # noqa: BLE001
                    pass
            width = max(
                _MIN_PANEL_WIDTH_PX,
                int(self.store.get("panel", {}).get("width", chat_store.DEFAULT_PANEL_WIDTH)),
            )
            main = getattr(self.tracker, "_shell_main_column", None)
            slot = self._shell_slot
            if slot is not None and main is not None:
                try:
                    main.pack_forget()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    slot.pack(side="right", fill="y", expand=False)
                    slot.pack_propagate(False)
                    slot.configure(width=width)
                    main.pack(side="left", fill="both", expand=True)
                except Exception:  # noqa: BLE001
                    pass
            elif slot is not None:
                try:
                    slot.pack(side="right", fill="y", expand=False)
                    slot.pack_propagate(False)
                    slot.configure(width=width)
                except Exception:  # noqa: BLE001
                    pass

    def _dock_has_room(self) -> bool:
        try:
            root_w = int(self.tracker.root.winfo_width())
        except Exception:  # noqa: BLE001
            return False
        panel_w = max(
            _MIN_PANEL_WIDTH_PX,
            int(self.store.get("panel", {}).get("width", chat_store.DEFAULT_PANEL_WIDTH)),
        )
        sidebar = getattr(self.tracker, "_sidebar_slot", None)
        try:
            sidebar_w = int(sidebar.winfo_width()) if sidebar is not None else 240
        except Exception:  # noqa: BLE001
            sidebar_w = 240
        if sidebar_w < 1:
            sidebar_w = 240
        return root_w >= sidebar_w + panel_w + MIN_MAIN_COLUMN_FOR_DOCK_PX

    def _repack_main_column_full_width(self) -> None:
        main = getattr(self.tracker, "_shell_main_column", None)
        if main is None:
            return
        try:
            main.pack_forget()
            main.pack(side="left", fill="both", expand=True)
        except Exception:  # noqa: BLE001
            pass

    def _update_layout_mode(self) -> None:
        try:
            w = int(self.tracker.root.winfo_width())
        except Exception:  # noqa: BLE001
            w = DRAWER_BREAKPOINT_PX
        open_panel = bool(self.store.get("panel", {}).get("open"))
        if w < DRAWER_BREAKPOINT_PX:
            self._drawer_mode = True
        elif open_panel and not self._dock_has_room():
            self._drawer_mode = True
        else:
            self._drawer_mode = False

    def _place_drawer_at(self, *, width: int | None = None) -> None:
        main = getattr(self.tracker, "_shell_main_column", None)
        slot = self._shell_slot
        if main is None or slot is None:
            return
        if width is None:
            width = int(self.store.get("panel", {}).get("width", chat_store.DEFAULT_PANEL_WIDTH))
        try:
            slot.place(in_=main, relx=1.0, rely=0, anchor="ne", relheight=1.0, width=width)
            slot.lift()
        except tk.TclError:
            pass

    def _place_drawer(self) -> None:
        self._place_drawer_at()

    def on_root_configure(self, _event: Any = None) -> None:
        if not self.store.get("panel", {}).get("open"):
            return
        prev = self._drawer_mode
        self._update_layout_mode()
        if prev != self._drawer_mode:
            self._apply_visibility()
        self._sync_panel_wraplengths()

    def _build_panel(self) -> None:
        import tkinter as tk
        from tkinter import scrolledtext, ttk

        theme = self.tracker.theme
        slot = getattr(self.tracker, "_assistant_slot", None)
        if slot is None:
            return
        self._shell_slot = slot

        overlay_bg = theme.get("overlay_scrim", "black")
        self._overlay = tk.Frame(slot.master, bg=overlay_bg, cursor="arrow")
        self._overlay.bind("<Button-1>", lambda _e: self.toggle(open=False))

        panel = ttk.Frame(slot, style="Card.TFrame")
        panel.pack(fill=tk.BOTH, expand=True)
        self._panel_frame = panel
        get_bridge(self.tracker.root)

        sash = tk.Frame(panel, width=6, bg=theme.get("border", "#D8DEE6"), cursor="sb_h_double_arrow")
        sash.pack(side=tk.LEFT, fill=tk.Y)
        self._ui["resize_sash"] = sash
        panel_body = ttk.Frame(panel)
        panel_body.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._ui["panel_body"] = panel_body

        drag_state: dict[str, int | None] = {"start_x": None, "start_w": None}

        def on_sash_press(event: tk.Event) -> None:
            drag_state["start_x"] = event.x_root
            try:
                drag_state["start_w"] = int(self._shell_slot.winfo_width()) if self._shell_slot else width_default()
            except tk.TclError:
                drag_state["start_w"] = chat_store.DEFAULT_PANEL_WIDTH

        def width_default() -> int:
            return int(self.store.get("panel", {}).get("width", chat_store.DEFAULT_PANEL_WIDTH))

        def on_sash_motion(event: tk.Event) -> None:
            if drag_state["start_x"] is None or drag_state["start_w"] is None or self._shell_slot is None:
                return
            delta = drag_state["start_x"] - event.x_root
            new_w = max(280, min(720, int(drag_state["start_w"]) + int(delta)))
            try:
                if self._drawer_mode:
                    self._place_drawer_at(width=new_w)
                else:
                    self._shell_slot.configure(width=new_w)
            except tk.TclError:
                pass

        def on_sash_release(_event: tk.Event) -> None:
            if self._shell_slot is None:
                drag_state["start_x"] = None
                return
            try:
                new_w = int(self._shell_slot.winfo_width())
                if new_w >= _MIN_PANEL_WIDTH_PX:
                    self.store.setdefault("panel", {})["width"] = new_w
                    self.persist()
                    prev_mode = self._drawer_mode
                    self._update_layout_mode()
                    if prev_mode != self._drawer_mode:
                        self._apply_visibility()
            except tk.TclError:
                pass
            drag_state["start_x"] = None

        sash.bind("<ButtonPress-1>", on_sash_press)
        sash.bind("<B1-Motion>", on_sash_motion)
        sash.bind("<ButtonRelease-1>", on_sash_release)

        header = ttk.Frame(panel_body, padding=(8, 6, 6, 4))
        header.pack(fill=tk.X)
        header.columnconfigure(0, weight=1)

        def new_chat() -> None:
            chat_store.start_new_conversation(self.store)
            self._refresh_conversation_view()
            self.persist()
            self._focus_input()

        btn_row = ttk.Frame(header)
        btn_row.grid(row=0, column=0, sticky="e")
        title_lbl = ttk.Label(header, text=ASSISTANT_TITLE, font=("Helvetica", 12, "bold"))
        title_lbl.grid(row=1, column=0, sticky="w", pady=(2, 0))
        new_btn = ttk.Button(btn_row, text="+", width=_HEADER_BTN_WIDTH, command=new_chat)
        menu_btn = ttk.Menubutton(btn_row, text="…", width=_HEADER_BTN_WIDTH)
        menu = tk.Menu(menu_btn, tearoff=0)
        menu_btn["menu"] = menu
        menu.add_command(label="Delete chat history…", command=self._show_delete_all_confirm)

        def _delete_this_conversation() -> None:
            self._show_delete_conversation_confirm()

        menu.add_command(label="Delete this conversation", command=_delete_this_conversation)
        close_btn = ttk.Button(
            btn_row,
            text="×",
            width=_HEADER_BTN_WIDTH,
            command=lambda: self.toggle(open=False),
        )
        for button in (new_btn, menu_btn, close_btn):
            button.pack(side=tk.LEFT, padx=_HEADER_BTN_PADX)
        self._attach_header_tooltip(new_btn, "New chat")
        self._attach_header_tooltip(menu_btn, "More")
        self._attach_header_tooltip(close_btn, "Close")
        self._ui["new_btn"] = new_btn
        self._ui["more_btn"] = menu_btn
        self._ui["close_btn"] = close_btn

        sub_line = ttk.Label(header, text=self._encryption_line(), style="Muted.TLabel")
        sub_line.grid(row=2, column=0, sticky="w", pady=(4, 0))
        self._ui["sub_line"] = sub_line

        confirm_host = ttk.Frame(panel_body)
        confirm_host.pack(fill=tk.X, padx=8)
        self._ui["confirm_host"] = confirm_host

        chips_host = ttk.Frame(panel_body, padding=(8, 4))
        chips_host.pack(fill=tk.X)
        self._ui["chips_host"] = chips_host
        self._build_quick_chips(chips_host, theme)

        transcript_outer = ttk.Frame(panel_body)
        transcript_outer.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 4))
        transcript = tk.Text(
            transcript_outer,
            wrap=tk.WORD,
            font=("Helvetica", 11),
            height=16,
            state=tk.DISABLED,
            cursor="arrow",
        )
        transcript.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)
        style_text_widget(transcript, theme)
        yscroll = ttk.Scrollbar(transcript_outer, command=transcript.yview)
        yscroll.pack(side=tk.RIGHT, fill=tk.Y)
        transcript.configure(yscrollcommand=yscroll.set)
        self._ui["transcript"] = transcript
        transcript.bind("<Escape>", self._on_escape, add="+")

        user_tag = "assistant_user"
        bot_tag = "assistant_bot"
        transcript.tag_configure(user_tag, justify="right", rmargin=12, lmargin1=48, lmargin2=48)
        transcript.tag_configure(bot_tag, justify="left", lmargin1=8, lmargin2=8, rmargin=48)

        input_row = ttk.Frame(panel_body, padding=(8, 4, 8, 8))
        input_row.pack(fill=tk.X)
        input_row.columnconfigure(0, weight=1)
        input_row.columnconfigure(1, weight=0)

        send_btn = ttk.Button(input_row, text="Send", style="Accent.TButton")
        send_btn.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self._ui["send_btn"] = send_btn

        input_box = scrolledtext.ScrolledText(
            input_row, height=3, width=1, wrap=tk.WORD, font=("Helvetica", 11)
        )
        input_box.grid(row=0, column=0, sticky="nsew")
        style_text_widget(input_box, theme)
        self._ui["input"] = input_box

        status_var = tk.StringVar(panel_body, value="Ready.")
        status_lbl = ttk.Label(panel, textvariable=status_var, style="Muted.TLabel", padding=(8, 0))
        status_lbl.pack(fill=tk.X, pady=(0, 6))
        self._ui["status_var"] = status_var

        def on_send_click() -> None:
            if self._busy:
                self._stop_stream()
                return
            self._send_current_input()

        send_btn.configure(command=on_send_click)

        def on_input_return(event: tk.Event) -> str | None:
            if event.state & 0x0001:  # Shift
                return None
            if self._busy:
                return "break"
            self._send_current_input()
            return "break"

        input_box.bind("<Return>", on_input_return)
        input_box.bind("<Shift-Return>", lambda _e: None)
        input_box.bind("<Escape>", self._on_escape, add="+")

        panel.bind("<Escape>", self._on_escape, add="+")
        overlay_inner = ttk.Frame(self._overlay, style="Card.TFrame")
        overlay_inner.place(relx=1.0, rely=0, relwidth=0.92, relheight=1, anchor="ne")
        overlay_inner.bind("<Button-1>", lambda _e: "break")
        # Re-parent panel content for drawer: duplicate mount uses slot only; overlay reuses slot child
        self._ui["tags"] = (user_tag, bot_tag)
        self._refresh_conversation_view()
        self.tracker.root.bind("<Configure>", self.on_root_configure, add="+")
        self._apply_visibility()
        if getattr(self, "_chat_saves_blocked", False):
            self._show_chat_recovery_options(self.tracker.data_path)
            self._sync_header_line()
        self._sync_panel_wraplengths()
        self._update_send_available()

    def _build_quick_chips(self, parent: Any, theme: dict) -> None:
        import tkinter as tk
        from tkinter import ttk

        for child in parent.winfo_children():
            child.destroy()
        row = ttk.Frame(parent)
        row.pack(fill=tk.X)
        for key in INSIGHT_KIND_ORDER:
            spec = INSIGHT_KINDS[key]
            label = str(spec["label"])

            def make_cmd(k: str = key) -> Callable[[], None]:
                return lambda: self._send_quick_prompt(k)

            chip = tk.Button(
                row,
                text=label,
                relief=tk.FLAT,
                bg=theme.get("field_bg", theme["surface"]),
                fg=theme.get("fg", "#1A1D21"),
                font=("Helvetica", 9),
                padx=6,
                pady=2,
                cursor="hand2",
                command=make_cmd(),
            )
            chip.pack(side=tk.LEFT, padx=(0, 4), pady=2)

    def _sync_header_line(self) -> None:
        lbl = self._ui.get("sub_line")
        if lbl is not None:
            try:
                if self._chat_saves_are_blocked():
                    lbl.configure(text=BLOCKED_SUBLINE_TEXT)
                else:
                    lbl.configure(text=self._encryption_line())
            except Exception:  # noqa: BLE001
                pass
        self._sync_panel_wraplengths()
        self._update_send_available()

    def _set_status(self, message: str) -> None:
        var = self._ui.get("status_var")
        if var is not None:
            try:
                var.set(message)
            except Exception:  # noqa: BLE001
                pass

    def _focus_input(self) -> None:
        box = self._ui.get("input")
        if box is not None:
            try:
                box.focus_set()
            except Exception:  # noqa: BLE001
                pass

    def _conversation_empty(self) -> bool:
        conv = chat_store.get_active_conversation(self.store)
        return not conv.get("messages")

    def _refresh_chips_visibility(self) -> None:
        host = self._ui.get("chips_host")
        if host is None:
            return
        try:
            if self._conversation_empty():
                host.pack(fill=tk.X, padx=8, before=self._ui["transcript"].master)
            else:
                host.pack_forget()
        except Exception:  # noqa: BLE001
            pass

    def _refresh_conversation_view(self) -> None:
        import tkinter as tk

        transcript = self._ui.get("transcript")
        if transcript is None:
            return
        if self._busy and not self._ui.get("_stream_frozen"):
            return
        user_tag, bot_tag = self._ui.get("tags", ("assistant_user", "assistant_bot"))
        conv = chat_store.get_active_conversation(self.store)
        try:
            transcript.configure(state=tk.NORMAL)
            transcript.delete("1.0", tk.END)
            self._clear_stream_transcript_mark()
            for msg in conv.get("messages") or []:
                tag = user_tag if msg["role"] == "user" else bot_tag
                body = msg["content"].rstrip() + "\n\n"
                transcript.insert(tk.END, body, (tag,))
                if msg["role"] == "assistant":
                    self._append_copy_button(transcript, msg["content"])
            transcript.configure(state=tk.DISABLED)
            transcript.see(tk.END)
        except tk.TclError:
            pass
        self._refresh_chips_visibility()

    def _append_copy_button(self, transcript: Any, text: str) -> None:
        import tkinter as tk

        row = tk.Frame(transcript, bg=transcript.cget("bg"))
        btn = tk.Button(
            row,
            text="Copy",
            relief=tk.FLAT,
            font=("Helvetica", 9),
            cursor="hand2",
            command=lambda: self.tracker.root.clipboard_clear()
            or self.tracker.root.clipboard_append(text),
        )
        btn.pack(anchor="w")
        transcript.window_create(tk.END, window=row)
        transcript.insert(tk.END, "\n")

    def _send_quick_prompt(self, kind: str) -> None:
        spec = INSIGHT_KINDS.get(kind) or INSIGHT_KINDS["weekly_review"]
        days = int(spec.get("default_days", 7))
        context = collect_recent_context(
            self.tracker.entries,
            self.tracker.categories,
            journal_data=self.tracker.journal,
            fitness_settings=(self.tracker.settings or {}).get("fitness"),
            days=days,
        )
        intro = str(spec.get("user_intro", ""))
        user_text = f"{intro}\n\n{context}".strip()
        self._begin_user_message(user_text)

    def _send_current_input(self) -> None:
        box = self._ui.get("input")
        if box is None:
            return
        try:
            text = box.get("1.0", "end-1c").strip()
        except Exception:  # noqa: BLE001
            return
        if not text:
            return
        self._begin_user_message(text)

    def _begin_user_message(self, text: str) -> None:
        if self._busy:
            return
        if self._chat_saves_are_blocked():
            self._set_status(BLOCKED_SUBLINE_TEXT)
            if self.store.get("panel", {}).get("open"):
                self._show_chat_recovery_options(self.tracker.data_path)
            self._update_send_available()
            return
        if not ollama_installed():
            self._set_status("Install ollama and start the Ollama app to chat.")
            return
        chat_store.append_message(self.store, role="user", content=text)
        self._refresh_conversation_view()
        box = self._ui.get("input")
        if box is not None:
            try:
                box.delete("1.0", "end")
            except Exception:  # noqa: BLE001
                pass
        self._start_stream_turn()

    def _set_stop_mode(self) -> None:
        btn = self._ui.get("send_btn")
        if btn is not None:
            btn.configure(text=INSIGHT_STOP_BTN_TEXT, style="Stop.TButton")

    def _set_send_mode(self) -> None:
        btn = self._ui.get("send_btn")
        if btn is not None:
            btn.configure(text="Send", style="Accent.TButton")
        self._update_send_available()

    def _clear_stream_transcript_mark(self) -> None:
        import tkinter as tk

        transcript = self._ui.get("transcript")
        if transcript is not None:
            try:
                if STREAM_REPLY_MARK in transcript.mark_names():
                    transcript.mark_unset(STREAM_REPLY_MARK)
            except tk.TclError:
                pass
        self._ui.pop("_stream_mark_active", None)

    def _finish_stream_ui(self, *, status: str | None = "Ready.") -> None:
        self._clear_stream_transcript_mark()
        self._ui.pop("_stream_frozen", None)
        self._ui.pop("_stop_partial_saved", None)
        self._ui.pop("_stop_controls_released", None)
        self._busy = False
        self._set_send_mode()
        if status is not None:
            self._set_status(status)

    def _release_stream_controls_after_stop(self) -> None:
        if self._ui.get("_stop_controls_released"):
            return
        self._ui["_stop_controls_released"] = True
        self._busy = False
        self._set_send_mode()
        self._set_status(INSIGHT_STATUS_STOPPED)

    def _stop_stream(self) -> None:
        if not self._busy:
            return
        self._stopped = True
        self._ui["_stream_frozen"] = True
        self._stream.request_stop(self.tracker.root)
        partial = self._ui.get("_stream_partial", "")
        if partial.strip() and not self._ui.get("_stop_partial_saved"):
            chat_store.append_message(self.store, role="assistant", content=partial)
            self.persist()
            self._refresh_conversation_view()
            self._ui["_stop_partial_saved"] = True
        self._release_stream_controls_after_stop()

    def _on_escape(self, _event: Any = None) -> str | None:
        if self._busy:
            self._stop_stream()
            return "break"
        if self.store.get("panel", {}).get("open"):
            self.toggle(open=False)
            return "break"
        return None

    def _start_stream_turn(self) -> None:
        self._busy = True
        self._stopped = False
        self._stream.reset()
        self._ui["_stream_partial"] = ""
        self._ui.pop("_stop_partial_saved", None)
        self._ui.pop("_stop_controls_released", None)
        self._ui.pop("_stream_frozen", None)
        self._ui.pop("_stream_mark_active", None)
        self._clear_stream_transcript_mark()
        self._set_status(INSIGHT_STATUS_WRITING)
        self._set_stop_mode()
        assistant = normalize_assistant_settings(self.tracker.settings)
        conv_id = self.store.get("active_conversation_id")
        history = chat_store.model_messages_for_conversation(self.store, conv_id or "")
        messages = [{"role": "system", "content": _LOCAL_COACH_SYSTEM}] + history
        root = self.tracker.root
        gate = self._stream.gate
        partial_holder: list[str] = []

        def append_chunk(chunk: str) -> None:
            partial_holder.append(chunk)
            combined = "".join(partial_holder)

            def deliver() -> None:
                def ui() -> None:
                    self._ui["_stream_partial"] = combined
                    self._append_streaming_assistant(combined)

                gate.deliver(ui)

            post_to_ui(root, deliver)

        def worker() -> None:
            text = ""
            try:
                ensure_remote_host_confirmed(
                    assistant["host"],
                    assistant.get("confirmed_remote_hosts"),
                )
                client = get_ollama_client(assistant["host"])

                opened_stream: Any = None
                opened_client: Any = None
                opened_handle: Any = None

                def on_open(stream: Any, dedicated: Any, handle: Any) -> None:
                    nonlocal opened_stream, opened_client, opened_handle
                    opened_stream = stream
                    opened_client = dedicated
                    opened_handle = handle
                    self._stream.active_stream = stream
                    self._stream.stream_client = dedicated
                    self._stream.stream_handle = handle

                response = ollama_chat(
                    client,
                    model=assistant["model"],
                    messages=messages,
                    host=assistant["host"],
                    keep_alive=assistant["keep_alive"],
                    on_chunk=append_chunk,
                    cancel_event=self._stream.cancel_event,
                    on_stream_open=on_open,
                )
                message = response.get("message") or {}
                text = (message.get("content") or "").strip() or "".join(partial_holder).strip()
            except OllamaCancelled:

                def on_cancelled() -> None:
                    def ui() -> None:
                        if self._stopped and self._ui.get("_stop_controls_released"):
                            self._clear_stream_transcript_mark()
                            self._ui.pop("_stream_frozen", None)
                            return
                        if self._stopped:
                            self._finish_stream_ui(status=None)
                        else:
                            self._finish_stream_ui(status="Ready.")

                    gate.deliver(ui)

                post_to_ui(root, on_cancelled)
                return
            except OllamaConnectionLost:
                text = "".join(partial_holder).strip()
            except Exception as exc:  # noqa: BLE001
                err = ollama_failure_message(exc, model=assistant["model"])

                def show_err() -> None:
                    def ui() -> None:
                        self._finish_stream_ui(status=None if self._stopped else err)

                    gate.deliver(ui)

                post_to_ui(root, show_err)
                return
            finally:
                self._stream.active_stream = None
                self._stream.stream_client = None
                self._stream.stream_handle = None

            final = text

            def finish() -> None:
                def ui() -> None:
                    if self._stopped or self._ui.get("_stop_partial_saved"):
                        if self._ui.get("_stop_controls_released"):
                            self._clear_stream_transcript_mark()
                            self._ui.pop("_stream_frozen", None)
                            self._ui.pop("_stop_partial_saved", None)
                            self._ui.pop("_stop_controls_released", None)
                            return
                        self._finish_stream_ui(status=None)
                        return
                    self._clear_stream_transcript_mark()
                    self._ui.pop("_stream_frozen", None)
                    self._busy = False
                    self._set_send_mode()
                    if final.strip():
                        chat_store.append_message(self.store, role="assistant", content=final)
                        self.persist()
                    self._refresh_conversation_view()
                    self._set_status("Ready.")

                gate.deliver(ui)

            post_to_ui(root, finish)

        start_ollama_daemon(worker, name="ollama-assistant-chat")

    def _append_streaming_assistant(self, text: str) -> None:
        import tkinter as tk

        if self._ui.get("_stream_frozen"):
            return
        transcript = self._ui.get("transcript")
        if transcript is None:
            return
        _, bot_tag = self._ui.get("tags", ("assistant_user", "assistant_bot"))
        try:
            transcript.configure(state=tk.NORMAL)
            if not self._ui.get("_stream_mark_active"):
                transcript.mark_set(STREAM_REPLY_MARK, "end-1c")
                transcript.mark_gravity(STREAM_REPLY_MARK, "left")
                self._ui["_stream_mark_active"] = True
            transcript.delete(STREAM_REPLY_MARK, "end-1c")
            transcript.insert("end-1c", text + "\n", (bot_tag,))
            transcript.configure(state=tk.DISABLED)
            transcript.see(tk.END)
        except tk.TclError:
            pass

    def _clear_confirm(self) -> None:
        host = self._ui.get("confirm_host")
        if host is not None:
            for child in host.winfo_children():
                child.destroy()
        self._ui.pop("confirm_msg_lbl", None)

    def _show_chat_recovery_options(self, journal_path: str) -> None:
        import tkinter as tk
        from tkinter import messagebox, ttk

        self._clear_confirm()
        host = self._ui.get("confirm_host")
        if host is None:
            return
        frame = ttk.Frame(host, padding=8)
        frame.pack(fill=tk.X)
        msg_lbl = ttk.Label(
            frame,
            text="Chat history could not be loaded. Restore from the backup copy or start fresh.",
            wraplength=self._panel_text_wraplength(),
        )
        msg_lbl.pack(anchor="w", pady=(0, 6))
        self._ui["confirm_msg_lbl"] = msg_lbl
        btn_col = ttk.Frame(frame)
        btn_col.pack(anchor="w", fill=tk.X)
        passphrase = getattr(self.tracker, "vault_passphrase", None)
        encrypted = bool(self.tracker.settings.get("encryption_enabled"))

        def do_restore() -> None:
            prior = copy.deepcopy(self.store)
            try:
                self.store = chat_store.recover_chat_from_backup(journal_path, passphrase)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Recovery failed", str(exc), parent=self.tracker.root)
                return
            self._merge_panel_ui_state(prior)
            self._chat_saves_blocked = False
            self._clear_confirm()
            self._refresh_conversation_view()
            self._sync_header_line()
            self._set_status("Chat history restored from backup.")
            self.persist()

        def do_start_fresh() -> None:
            if not messagebox.askyesno(
                "Start fresh?",
                "The damaged chat file will be kept as a .corrupt copy and a new empty history will be created.",
                icon="warning",
                parent=self.tracker.root,
            ):
                return
            prior = copy.deepcopy(self.store)
            try:
                self.store = chat_store.start_fresh_chat_preserving_corrupt(
                    journal_path,
                    encrypted=encrypted,
                    passphrase=passphrase,
                )
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Recovery failed", str(exc), parent=self.tracker.root)
                return
            self._merge_panel_ui_state(prior)
            self._chat_saves_blocked = False
            self._clear_confirm()
            self._refresh_conversation_view()
            self._sync_header_line()
            self._set_status("Started a fresh chat history.")
            self.persist()

        if chat_store.chat_backup_is_readable(journal_path, passphrase):
            ttk.Button(btn_col, text="Restore from backup", command=do_restore).pack(
                anchor="w", pady=(0, 4)
            )
        fresh_btn = ttk.Button(btn_col, text="Start fresh…", command=do_start_fresh)
        fresh_btn.pack(anchor="w")
        self._ui["recovery_start_fresh_btn"] = fresh_btn

    def _show_delete_conversation_confirm(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        conv = chat_store.get_active_conversation(self.store)
        if not conv.get("messages"):
            return
        self._clear_confirm()
        host = self._ui["confirm_host"]
        frame = ttk.Frame(host, padding=8)
        frame.pack(fill=tk.X)
        ttk.Label(frame, text="Delete this conversation?").pack(anchor="w", pady=(0, 6))
        row = ttk.Frame(frame)
        row.pack(anchor="w")
        cancel_btn = ttk.Button(row, text="Cancel", command=self._clear_confirm)

        def do_delete() -> None:
            cid = self.store.get("active_conversation_id")
            if cid:
                chat_store.delete_conversation(self.store, cid)
                self.persist(rotate_bak=True)
            self._refresh_conversation_view()
            self._clear_confirm()

        del_btn = ttk.Button(row, text="Delete", command=do_delete)
        del_btn.pack(side=tk.LEFT, padx=(0, 8))
        cancel_btn.pack(side=tk.LEFT)
        esc_cancel = lambda _e: (self._clear_confirm(), "break")
        frame.bind("<Escape>", esc_cancel)
        cancel_btn.bind("<Escape>", esc_cancel, add="+")
        del_btn.bind("<Escape>", esc_cancel, add="+")
        cancel_btn.focus_set()

    def _show_delete_all_confirm(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        self._clear_confirm()
        host = self._ui["confirm_host"]
        n, earliest = chat_store.conversation_count_and_earliest(self.store)
        theme = self.tracker.theme
        frame = ttk.Frame(host, padding=8)
        frame.pack(fill=tk.X)
        date_part = earliest or "unknown date"
        msg = (
            f"Delete {n} conversation{'s' if n != 1 else ''} since {date_part}? "
            "This can't be undone. Copies in backups you exported earlier are not deleted. "
            "Safety copies made before this update may still include chat until they are pruned."
        )
        msg_lbl = ttk.Label(frame, text=msg, wraplength=self._panel_text_wraplength())
        msg_lbl.pack(anchor="w", pady=(0, 6))
        self._ui["confirm_msg_lbl"] = msg_lbl
        entry = ttk.Entry(frame, width=24)
        entry.pack(anchor="w", pady=(0, 6))
        ttk.Label(frame, text="Type DELETE to confirm").pack(anchor="w")
        btn_row = ttk.Frame(frame)
        btn_row.pack(anchor="w", pady=(6, 0))
        delete_btn = ttk.Button(btn_row, text="Delete", style="Stop.TButton", state=tk.DISABLED)
        cancel_btn = ttk.Button(btn_row, text="Cancel", command=self._clear_confirm)

        def maybe_enable(_event: Any = None) -> None:
            try:
                ok = entry.get().strip() == "DELETE"
            except tk.TclError:
                ok = False
            delete_btn.configure(state=tk.NORMAL if ok else tk.DISABLED)

        entry.bind("<KeyRelease>", maybe_enable)

        def do_delete() -> None:
            chat_store.delete_all_conversations(self.store)
            self.persist(purge_after_delete_all=True, rotate_bak=True)
            self._refresh_conversation_view()
            self._clear_confirm()

        delete_btn.configure(command=do_delete)
        delete_btn.pack(side=tk.LEFT, padx=(0, 8))
        cancel_btn.pack(side=tk.LEFT)

        def export_first() -> None:
            self.tracker.show_export()

        link = ttk.Label(frame, text="Export first", cursor="hand2", style="Muted.TLabel")
        link.pack(anchor="w", pady=(6, 0))
        link.bind("<Escape>", lambda _e: (self._clear_confirm(), "break"))
        link.bind("<Button-1>", lambda _e: export_first())
        esc_cancel = lambda _e: (self._clear_confirm(), "break")
        frame.bind("<Escape>", esc_cancel)
        entry.bind("<Escape>", esc_cancel, add="+")
        cancel_btn.bind("<Escape>", esc_cancel, add="+")
        delete_btn.bind("<Escape>", esc_cancel, add="+")
        cancel_btn.focus_set()

    def destroy(self) -> None:
        self._destroyed = True
        self._stream.gate.cancel()
        if self._busy:
            self._stream.request_stop(self.tracker.root)


def install_assistant_panel(tracker: Any) -> AssistantPanelController:
    controller = AssistantPanelController(tracker)
    tracker._assistant_panel = controller
    controller.reload_for_journal(tracker.data_path)
    if controller.store.get("panel", {}).get("open"):
        controller.ensure_mounted()
        controller._apply_visibility()
    return controller


def toggle_assistant_panel(tracker: Any) -> None:
    ctrl = getattr(tracker, "_assistant_panel", None)
    if ctrl is None:
        ctrl = install_assistant_panel(tracker)
    ctrl.toggle()


def open_delete_all_confirm(tracker: Any) -> None:
    """Open the docked panel and show delete-all inline confirm (#239 Settings entry)."""
    ctrl = getattr(tracker, "_assistant_panel", None)
    if ctrl is None:
        ctrl = install_assistant_panel(tracker)
    if not ctrl.store.get("panel", {}).get("open"):
        ctrl.toggle(open=True)
    ctrl._show_delete_all_confirm()