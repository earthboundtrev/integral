"""Sync pane phone pairing UI (#387). Tk only; transport in sync_net."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any, Callable

import sync_file_io
import sync_net
import sync_pane_copy as copy
import sync_pairing_store as pairing_store
import ui_scroll

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker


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
    listener = sync_net.shared_listener()
    ui: dict[str, Any] = {"mode": "summary"}

    def _phone_status_text() -> str:
        peers = pairing_store.list_paired_peers()
        if not peers:
            return copy.NOT_PAIRED_YET
        lines = [
            f"{p.display_name} · {pairing_store.format_short_fingerprint(p.cert_fingerprint)}"
            for p in peers
        ]
        return "\n".join(lines)

    phone_row = ttk.Frame(parent)
    phone_row.pack(fill=tk.X, padx=20, pady=(4, 8))
    ttk.Label(phone_row, text="Phone", style="Muted.TLabel").pack(anchor="w")
    phone_status_var = tk.StringVar(value=_phone_status_text())
    ttk.Label(phone_row, textvariable=phone_status_var, wraplength=520).pack(
        anchor="w", pady=(2, 0)
    )

    pairing_frame = ttk.Frame(parent)
    confirm_frame = ttk.Frame(parent)
    peer_list_frame = ttk.Frame(parent)

    phone_actions = ttk.Frame(parent)
    phone_actions.pack(fill=tk.X, padx=20, pady=(0, 4))
    connect_btn = ttk.Button(phone_actions, text=copy.CONNECT_PHONE_LABEL)
    connect_btn.pack(side=tk.LEFT, padx=(0, 8))
    unpair_all_btn = ttk.Button(phone_actions, text=copy.UNPAIR_ALL_LABEL)
    unpair_all_btn.pack(side=tk.LEFT)
    peer_actions = ttk.Frame(parent)
    peer_actions.pack(fill=tk.X, padx=20, pady=(0, 4))

    invite_var = tk.StringVar(value="")
    countdown_var = tk.StringVar(value="")
    match_var = tk.StringVar(value="")
    confirm_name_var = tk.StringVar(value="")

    def _passphrase() -> str:
        return getattr(tracker, "vault_passphrase", None) or ""

    def _refresh_phone_status() -> None:
        phone_status_var.set(_phone_status_text())
        peers = pairing_store.list_paired_peers()
        widgets = pane_state.get("widgets") or {}
        sync_now_btn = widgets.get("sync_now_btn")
        if sync_now_btn is not None:
            try:
                sync_now_btn.configure(state=tk.NORMAL if peers else tk.DISABLED)
            except tk.TclError:
                pass
        connect_btn.configure(state=tk.DISABLED if peers else tk.NORMAL)
        unpair_all_btn.configure(state=tk.NORMAL if peers else tk.DISABLED)
        for child in peer_actions.winfo_children():
            child.destroy()
        for peer in peers:
            row = ttk.Frame(peer_actions)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(
                row,
                text=f"{peer.display_name} · {pairing_store.format_short_fingerprint(peer.cert_fingerprint)}",
            ).pack(side=tk.LEFT)
            ttk.Button(
                row,
                text="Unpair",
                command=lambda pid=peer.device_id: unpair_one(pid),
            ).pack(side=tk.RIGHT)
        on_paired_changed()

    def _hide_panels() -> None:
        pairing_frame.pack_forget()
        confirm_frame.pack_forget()
        peer_list_frame.pack_forget()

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
        _pack_panel(pairing_frame)
        ttk.Label(pairing_frame, text=copy.PAIRING_CONNECT_TITLE, style="Title.TLabel").pack(
            anchor="w"
        )
        ttk.Label(pairing_frame, text=copy.PAIRING_ONE_TIME, style="Muted.TLabel").pack(anchor="w")
        for line in (copy.PAIRING_STEP_WIFI, copy.PAIRING_STEP_PHONE, copy.PAIRING_STEP_QR):
            ttk.Label(pairing_frame, text=line, wraplength=560).pack(anchor="w", pady=(2, 0))
        qr_box = ttk.Label(
            pairing_frame,
            text="[ QR code — use the long string below if you can't scan ]",
            relief="solid",
            padding=8,
        )
        qr_box.pack(anchor="w", pady=8)
        ttk.Label(pairing_frame, text=copy.PAIRING_FALLBACK_LABEL, wraplength=560).pack(anchor="w")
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
        _pack_panel(confirm_frame)
        confirm_name_var.set(pending.display_name)
        pending_match["code"] = pending.match_code
        match_var.set(pending.match_code)
        ttk.Label(confirm_frame, text=copy.PAIRING_CONFIRM_TITLE, style="Title.TLabel").pack(
            anchor="w"
        )
        body = copy.PAIRING_CONFIRM_BODY.format(name=pending.display_name)
        ttk.Label(confirm_frame, text=body, wraplength=560).pack(anchor="w", pady=(4, 0))
        ttk.Label(
            confirm_frame,
            text=match_var.get(),
            font=(theme.get("font_family", "Segoe UI"), 14, "bold"),
        ).pack(anchor="w", pady=8)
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

    def unpair_all() -> None:
        if not pairing_store.list_paired_peers():
            return
        if not messagebox.askyesno(
            copy.UNPAIR_CONFIRM_TITLE,
            copy.UNPAIR_CONFIRM_BODY,
            parent=tracker.root,
            default=messagebox.NO,
        ):
            return
        if not _vault_ready():
            return
        pairing_store.unpair_all(_passphrase())
        _refresh_phone_status()

    connect_btn.configure(command=start_pairing)
    unpair_all_btn.configure(command=unpair_all)

    def on_destroy(_event: tk.Event) -> None:
        listener.set_confirm_callback(None)
        sync_net.set_sync_payload_handler(None)
        _stop_listener()

    parent.bind("<Destroy>", on_destroy, add="+")
    _refresh_phone_status()

    ui.update(
        {
            "start_pairing": start_pairing,
            "stop_listener": _stop_listener,
            "refresh": _refresh_phone_status,
        }
    )
    return ui