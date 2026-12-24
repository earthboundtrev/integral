"""Sync pane phone pairing UI (#387). Tk only; transport in sync_net."""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any, Callable

import sync_file_io
import sync_net
import sync_pane_copy as copy
import sync_pairing_store as pairing_store
import ui_scroll
from theme import FONTS

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

_MATCH_CODE_FONT_SIZE = 26


def mount_phone_pairing(
    parent: tk.Misc,
    tracker: PersonalDevelopmentTracker,
    *,
    pane_state: dict[str, Any],
    on_paired_changed: Callable[[], None],
    panel_pack_before: tk.Misc | None = None,
) -> dict[str, Any]:
    """Phone row + pairing panels; stops listener on destroy."""
    theme = tracker.theme
    match_code_font = tkfont.Font(
        root=parent,
        family=FONTS["body"][0],
        size=_MATCH_CODE_FONT_SIZE,
        weight="bold",
    )
    listener = sync_net.shared_listener()
    ui: dict[str, Any] = {"mode": "summary", "selected_device_id": None}

    phone_section = ttk.Frame(parent)
    phone_section.pack(fill=tk.X, padx=20, pady=(4, 8))
    ttk.Label(phone_section, text="Phone", style="Muted.TLabel").pack(anchor="w")
    phone_summary_var = tk.StringVar(value=copy.NOT_PAIRED_YET)
    phone_summary_lbl = ttk.Label(
        phone_section, textvariable=phone_summary_var, wraplength=520
    )
    phone_cards_host = ttk.Frame(phone_section)

    pairing_frame = ttk.Frame(parent)
    confirm_frame = ttk.Frame(parent)

    phone_actions = ttk.Frame(parent)
    phone_actions.pack(fill=tk.X, padx=20, pady=(0, 4))
    connect_btn = ttk.Button(phone_actions, text=copy.CONNECT_PHONE_LABEL)

    invite_var = tk.StringVar(value="")
    countdown_var = tk.StringVar(value="")
    match_var = tk.StringVar(value="")
    confirm_name_var = tk.StringVar(value="")

    unpair_link: tk.Misc | None = None

    def bind_unpair_link(widget: tk.Misc) -> None:
        nonlocal unpair_link
        unpair_link = widget
        try:
            widget.configure(cursor="hand2")
        except tk.TclError:
            pass
        widget.bind("<Button-1>", lambda _e: unpair_selected())

    def _passphrase() -> str:
        return getattr(tracker, "vault_passphrase", None) or ""

    def _peer_card_text(peer: pairing_store.PairedPeer) -> tuple[str, str, str]:
        title = f"Phone: {peer.display_name}"
        device_line = (
            f"{copy.PAIRED_PHONE_DEVICE_LABEL}: "
            f"{pairing_store.format_short_fingerprint(peer.cert_fingerprint)}"
        )
        connected = copy.format_paired_connected_line(peer.pinned_at)
        return title, device_line, connected

    def _set_phone_summary_visible(visible: bool) -> None:
        if visible:
            phone_summary_lbl.pack(anchor="w", pady=(2, 0))
            phone_cards_host.pack_forget()
        else:
            phone_summary_lbl.pack_forget()
            phone_cards_host.pack(anchor="w", fill=tk.X, pady=(2, 0))

    def _select_peer(device_id: str | None) -> None:
        ui["selected_device_id"] = device_id
        peers = pairing_store.list_paired_peers()
        highlight = len(peers) > 1
        for child in phone_cards_host.winfo_children():
            if not isinstance(child, ttk.Frame):
                continue
            peer_id = getattr(child, "_integral_peer_id", None)
            try:
                if highlight and peer_id == device_id:
                    child.configure(style="Card.TFrame")
                else:
                    child.configure(style="Surface.TFrame")
            except tk.TclError:
                pass

    def _refresh_phone_status() -> None:
        peers = pairing_store.list_paired_peers()
        widgets = pane_state.get("widgets") or {}
        sync_now_btn = widgets.get("sync_now_btn")
        if sync_now_btn is not None:
            try:
                sync_now_btn.configure(state=tk.NORMAL if peers else tk.DISABLED)
            except tk.TclError:
                pass
        connect_btn.configure(state=tk.DISABLED if peers else tk.NORMAL)
        if peers:
            connect_btn.pack_forget()
        elif not connect_btn.winfo_ismapped():
            connect_btn.pack(side=tk.LEFT, padx=(0, 8))

        for child in phone_cards_host.winfo_children():
            child.destroy()

        if not peers:
            phone_summary_var.set(copy.NOT_PAIRED_YET)
            _set_phone_summary_visible(True)
            ui["selected_device_id"] = None
            if unpair_link is not None:
                try:
                    unpair_link.pack_forget()
                except tk.TclError:
                    pass
        else:
            _set_phone_summary_visible(False)
            selected = ui.get("selected_device_id")
            peer_ids = {p.device_id for p in peers}
            if selected not in peer_ids:
                selected = peers[0].device_id
            for peer in peers:
                card = ttk.Frame(phone_cards_host, style="Surface.TFrame", padding=10)
                card.pack(fill=tk.X, pady=(0, 6))
                card._integral_peer_id = peer.device_id  # noqa: SLF001 — test + selection
                title, device_line, connected = _peer_card_text(peer)
                title_lbl = ttk.Label(card, text=title, style="OnSurface.TLabel")
                title_lbl.pack(anchor="w")
                device_lbl = ttk.Label(card, text=device_line, style="OnSurfaceMuted.TLabel")
                device_lbl.pack(anchor="w")
                ttk.Label(card, text=connected, style="OnSurfaceMuted.TLabel").pack(anchor="w")
                if len(peers) > 1:

                    def _bind_select(widget: tk.Misc, pid: str) -> None:
                        widget.bind("<Button-1>", lambda _e, d=pid: _select_peer(d))

                    for widget in (card, title_lbl, device_lbl):
                        _bind_select(widget, peer.device_id)
            _select_peer(selected)
            if unpair_link is not None:
                try:
                    unpair_link.configure(text=copy.UNPAIR_THIS_PHONE_LABEL)
                    if not unpair_link.winfo_ismapped():
                        unpair_link.pack(side=tk.RIGHT, anchor="e", padx=(8, 0))
                except tk.TclError:
                    pass

        on_paired_changed()

    def _hide_panels() -> None:
        pairing_frame.pack_forget()
        confirm_frame.pack_forget()

    def _pack_panel(frame: tk.Misc) -> None:
        pack_kw: dict[str, Any] = {"fill": tk.X, "padx": 20, "pady": (0, 8)}
        if panel_pack_before is not None:
            frame.pack(before=panel_pack_before, **pack_kw)
        else:
            frame.pack(**pack_kw)

    def _scroll_panel_into_view(widget: tk.Misc) -> None:
        canvas = pane_state.get("scroll_canvas")
        content = pane_state.get("scroll_content")
        if canvas is None:
            return

        def _run() -> None:
            try:
                if not canvas.winfo_exists() or not widget.winfo_exists():
                    return
                if content is not None:
                    ui_scroll.refresh_scroll_region(canvas, content)
                ui_scroll.scroll_widget_into_view(
                    canvas, widget, content=content
                )
            except tk.TclError:
                pass

        _run()
        parent.after_idle(_run)

    def _stop_listener() -> None:
        listener.stop()
        invite_var.set("")
        countdown_var.set("")

    def _tick_countdown() -> None:
        if not listener.status.listener_active:
            return
        secs = listener.seconds_remaining()
        countdown_var.set(copy.LISTENER_COUNTDOWN.format(seconds=secs))
        if secs <= 0:
            _stop_listener()
            pane_state.get("result_var") and pane_state["result_var"].set(
                pairing_store.PAIRING_EXPIRED_MSG
            )
            return
        parent.after(1000, _tick_countdown)

    def _show_pairing_panel() -> None:
        _hide_panels()
        for child in pairing_frame.winfo_children():
            child.destroy()
        _pack_panel(pairing_frame)
        ttk.Label(pairing_frame, text=copy.PAIRING_CONNECT_TITLE, style="Title.TLabel").pack(
            anchor="w"
        )
        ttk.Label(pairing_frame, text=copy.PAIRING_ONE_TIME, style="Muted.TLabel").pack(anchor="w")
        for line in (copy.PAIRING_STEP_WIFI, copy.PAIRING_STEP_PHONE, copy.PAIRING_STEP_CODE):
            ttk.Label(pairing_frame, text=line, wraplength=560).pack(anchor="w", pady=(2, 0))
        ttk.Label(pairing_frame, text=copy.PAIRING_FALLBACK_LABEL, wraplength=560).pack(
            anchor="w", pady=(8, 0)
        )
        invite_entry = ttk.Entry(pairing_frame, textvariable=invite_var, width=72)
        invite_entry.pack(fill=tk.X, pady=4)

        def copy_invite() -> None:
            parent.clipboard_clear()
            parent.clipboard_append(invite_var.get())
            parent.update_idletasks()

        ttk.Button(pairing_frame, text="Copy", command=copy_invite).pack(anchor="w")
        ttk.Label(pairing_frame, text=copy.PAIRING_INVITE_NOTE, wraplength=560).pack(
            anchor="w", pady=(4, 0)
        )
        ttk.Label(pairing_frame, textvariable=countdown_var, wraplength=560).pack(anchor="w", pady=4)
        ttk.Label(pairing_frame, text=copy.PAIRING_WINDOWS_NOTE, wraplength=560).pack(anchor="w")
        row = ttk.Frame(pairing_frame)
        row.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(row, text="Cancel (Esc)", command=cancel_pairing).pack(side=tk.LEFT)
        _scroll_panel_into_view(pairing_frame)

    pending_match: dict[str, str] = {"code": ""}

    def _show_confirm_panel(pending: sync_net.PendingPairing) -> None:
        _hide_panels()
        for child in confirm_frame.winfo_children():
            child.destroy()
        _pack_panel(confirm_frame)
        confirm_name_var.set(pending.display_name)
        code_text = str(pending.match_code or "")
        pending_match["code"] = code_text
        match_var.set(code_text)
        ttk.Label(confirm_frame, text=copy.PAIRING_CONFIRM_TITLE, style="Title.TLabel").pack(
            anchor="w"
        )
        body = copy.PAIRING_CONFIRM_BODY.format(name=pending.display_name)
        ttk.Label(confirm_frame, text=body, wraplength=560).pack(anchor="w", pady=(4, 0))
        code_host = tk.Frame(
            confirm_frame,
            highlightbackground=theme.get("card_border", theme.get("border", "#CBD5E1")),
            highlightthickness=2,
            bd=0,
        )
        code_host.pack(anchor="w", pady=12)
        tk.Label(
            code_host,
            text=code_text,
            font=match_code_font,
            bg=theme.get("card_bg", theme.get("bg", "#FFFFFF")),
            fg=theme.get("fg", "#111827"),
            padx=16,
            pady=12,
        ).pack()
        actions = ttk.Frame(confirm_frame)
        actions.pack(fill=tk.X)
        ttk.Button(actions, text=copy.PAIRING_CONFIRM_YES, command=accept_pairing).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Button(actions, text=copy.PAIRING_CONFIRM_NO, command=reject_pairing).pack(side=tk.LEFT)
        _scroll_panel_into_view(confirm_frame)

    def _vault_ready() -> bool:
        try:
            sync_file_io.assert_sync_vault_ready(tracker)
            return True
        except sync_file_io.SyncFileRefused as exc:
            pane_state.get("result_var") and pane_state["result_var"].set(exc.user_message)
            return False

    def start_pairing() -> None:
        if not _vault_ready():
            return
        try:
            status = listener.start_pairing(_passphrase())
        except pairing_store.VaultRequiredError as exc:
            pane_state.get("result_var") and pane_state["result_var"].set(str(exc))
            return
        except pairing_store.PairingStoreError as exc:
            pane_state.get("result_var") and pane_state["result_var"].set(str(exc))
            return
        invite_var.set(status.invite_string)
        _show_pairing_panel()
        _tick_countdown()

    def cancel_pairing() -> None:
        _stop_listener()
        _hide_panels()
        _refresh_phone_status()

    def accept_pairing() -> None:
        match_code = pending_match.get("code") or "????-????"
        peer = listener.confirm_pending(accept=True)
        _stop_listener()
        _hide_panels()
        if peer is not None:
            pane_state.get("result_var") and pane_state["result_var"].set(
                copy.PAIRING_CONNECTED.format(name=peer.display_name, match_code=match_code)
            )
        _refresh_phone_status()

    def reject_pairing() -> None:
        listener.confirm_pending(accept=False)
        cancel_pairing()

    def on_pending_confirm(pending: sync_net.PendingPairing) -> None:
        parent.after(0, lambda: _show_confirm_panel(pending))

    listener.set_confirm_callback(on_pending_confirm)

    def _wifi_payload_handler(payload: bytes, _peer: pairing_store.PairedPeer) -> bool:
        passphrase = _passphrase()
        if not passphrase.strip():
            return False
        try:
            bundle, incoming_bytes = sync_file_io.read_sync_bundle_from_container_bytes(
                payload, passphrase
            )
        except sync_file_io.SyncFileRefused:
            return False
        from sync_merge import apply_bundle_merge_to_tracker

        try:
            outcome = apply_bundle_merge_to_tracker(
                tracker,
                bundle,
                incoming_sync_bytes=incoming_bytes,
            )
        except Exception:
            return False
        if outcome.result == "refused":
            return False
        try:
            tracker.load_data()
        except Exception:
            return False
        pane_state.get("result_var") and pane_state["result_var"].set(
            copy.format_import_result_line(outcome)
        )
        on_paired_changed()
        return True

    sync_net.set_sync_payload_handler(_wifi_payload_handler)

    def unpair_one(device_id: str) -> None:
        if not messagebox.askyesno(
            copy.UNPAIR_CONFIRM_TITLE,
            copy.UNPAIR_CONFIRM_BODY,
            parent=tracker.root,
            default=messagebox.NO,
        ):
            return
        pairing_store.unpair_peer(device_id)
        _refresh_phone_status()

    def unpair_selected() -> None:
        device_id = ui.get("selected_device_id")
        if not device_id:
            peers = pairing_store.list_paired_peers()
            if not peers:
                return
            device_id = peers[0].device_id
        unpair_one(device_id)

    connect_btn.configure(command=start_pairing)

    def on_destroy(_event: tk.Event) -> None:
        listener.set_confirm_callback(None)
        sync_net.set_sync_payload_handler(None)
        _stop_listener()

    parent.bind("<Destroy>", on_destroy, add="+")
    phone_summary_lbl.pack(anchor="w", pady=(2, 0))
    connect_btn.pack(side=tk.LEFT, padx=(0, 8))
    _refresh_phone_status()

    ui.update(
        {
            "start_pairing": start_pairing,
            "stop_listener": _stop_listener,
            "refresh": _refresh_phone_status,
            "bind_unpair_link": bind_unpair_link,
            "unpair_selected": unpair_selected,
            "pairing_code_font_size": _MATCH_CODE_FONT_SIZE,
            "pairing_code_font": match_code_font,
        }
    )
    return ui