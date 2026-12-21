"""User-facing copy for the desktop Sync pane (#388). No Tk imports."""

from __future__ import annotations

import os
from typing import Any

import safety_backup
from sync_merge import MergeResult

SYNC_PANE_TITLE = "Sync"
SYNC_PANE_INTRO = (
    "Move day entries, todos, and workout records between your computer and phone "
    "with encrypted sync files."
)
NO_PHONE_FALLBACK = (
    "No phone yet? Use Export file / Import file instead. "
    "If the code is wrong or has expired, nothing is shared."
)
LISTENER_QUIET_LINE = (
    "Integral only listens for your phone while this screen is open. "
    "No internet and no account are used."
)
PAIRING_CONNECT_TITLE = "Connect your phone"
PAIRING_ONE_TIME = "one time only"
PAIRING_STEP_WIFI = "1. Put your phone and this computer on the same Wi-Fi."
PAIRING_STEP_PHONE = (
    "2. On your phone: open Integral → Sync → Connect to your computer."
)
PAIRING_STEP_CODE = "3. Copy or type this pairing code on your phone:"
PAIRING_FALLBACK_LABEL = "Pairing code (one-time):"
PAIRING_INVITE_NOTE = (
    "Works once, expires in about 2 minutes. A copy is cleared when you leave this screen."
)
PAIRING_WAITING_STATUS = "Waiting for your phone… This expires in about {seconds} seconds."
PAIRING_WINDOWS_NOTE = (
    "If Windows asks about network access, choose Private networks and Allow. "
    "Integral only listens while this screen is open."
)
PAIRING_CONFIRM_TITLE = "Is this your phone?"
PAIRING_CONFIRM_BODY = (
    "A phone named {name} is trying to connect. Check that this match code is the same on "
    "your phone. If you don't recognize the phone, or the codes don't match, choose No."
)
PAIRING_CONFIRM_YES = "Yes, connect it"
PAIRING_CONFIRM_NO = "No, cancel"
PAIRING_CONNECTED = (
    "Connected to {name}. Match code {match_code}. You won't need to pair again."
)
UNPAIR_CONFIRM_TITLE = "Unpair this phone?"
UNPAIR_CONFIRM_BODY = (
    "Your data stays on both devices. They just stop syncing until you connect again."
)
UNPAIR_KEEP = "Keep connected"
UNPAIR_ACTION = "Unpair phone"
UNPAIR_THIS_PHONE_LABEL = "Unpair this phone"
NOT_PAIRED_YET = "Not paired yet"
CONNECT_PHONE_LABEL = "Connect a phone…"
PAIRED_PHONE_DEVICE_LABEL = "Device code"
PAIRED_PHONE_CONNECTED_LABEL = "Connected"
LISTENER_COUNTDOWN = "Listening… {seconds}s remaining"
SYNC_NOW_LABEL = "Sync now"
EXPORT_FILE_LABEL = "Export file…"
IMPORT_FILE_LABEL = "Import file…"
HOW_TO_RESTORE_PREFIX = "How to restore: "
HOW_TO_RESTORE_BODY = (
    "More → Backup → Restore, pick the pre-sync copy. "
    "Restoring replaces what is on this computer now and asks first."
)
def needs_review_banner_text(sync_conflicts: dict[str, Any] | None) -> str:
    from sync_review_copy import needs_review_banner_text as _text

    items = [
        dict(item)
        for item in (sync_conflicts or {}).get("items") or []
        if isinstance(item, dict) and str(item.get("status") or "") == "needs_review"
    ]
    return _text(_needs_review_count(sync_conflicts), items=items)
LAST_SYNC_NONE = "Last sync: none yet."
SYNCING_LABEL = "Syncing…"
SYNC_STOPPED_NOTHING_CHANGED = "Sync stopped before anything changed."
EXPORT_OK_PREFIX = "Sync file saved."
IMPORT_CANCELLED = "Import cancelled — nothing was changed."


def safety_backups_display_label(folder_basename: str) -> str:
    """UX path: Safety backups › pre-sync-<date-time>."""
    return f"Safety backups › {folder_basename}"


def backup_success_note(folder_basename: str) -> str:
    return (
        "Backed up first. A copy of your data was saved before this sync changed anything: "
        f"{safety_backups_display_label(folder_basename)}."
    )


def _needs_review_count(sync_conflicts: dict[str, Any] | None) -> int:
    items = (sync_conflicts or {}).get("items") or []
    count = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "") == "needs_review":
            count += 1
    return count


def needs_review_banner_visible(sync_conflicts: dict[str, Any] | None) -> bool:
    return _needs_review_count(sync_conflicts) > 0


def format_import_result_line(outcome: MergeResult) -> str:
    """Plain result line — never say conflict or error for keep-both."""
    if outcome.result == "refused":
        if outcome.reason in ("pre_sync_backup_failed", "vault_locked", "sync_intro_refused"):
            return outcome.user_message or SYNC_STOPPED_NOTHING_CHANGED
        return outcome.user_message or SYNC_STOPPED_NOTHING_CHANGED
    if outcome.noop:
        return "Nothing changed — your data already matched this file."
    parts: list[str] = ["From phone: changes applied"]
    if outcome.sync_conflicts_new > 0:
        n = outcome.sync_conflicts_new
        kept = "1 kept both" if n == 1 else f"{n} kept both"
        parts.append(kept)
    return " · ".join(parts)


def latest_last_sync_at(sync_state: dict[str, Any] | None) -> str | None:
    peers = (sync_state or {}).get("peers") or {}
    best: str | None = None
    if not isinstance(peers, dict):
        return None
    for peer_blob in peers.values():
        if not isinstance(peer_blob, dict):
            continue
        ts = str(peer_blob.get("last_sync_at") or "").strip()
        if not ts:
            continue
        if best is None or ts > best:
            best = ts
    return best


def format_sync_instant_for_display(iso_text: str | None) -> str | None:
    from sync_time_display import format_sync_instant_local

    return format_sync_instant_local(iso_text)


def format_paired_connected_line(pinned_at_iso: str | None) -> str:
    local = format_sync_instant_for_display(str(pinned_at_iso or "").strip() or None)
    if local:
        return f"{PAIRED_PHONE_CONNECTED_LABEL}: {local}"
    if pinned_at_iso:
        return f"{PAIRED_PHONE_CONNECTED_LABEL}: {pinned_at_iso}"
    return f"{PAIRED_PHONE_CONNECTED_LABEL}: —"


def format_last_sync_line(exported_at_iso: str | None) -> str:
    if not exported_at_iso:
        return LAST_SYNC_NONE
    local = format_sync_instant_for_display(str(exported_at_iso).strip())
    if local:
        return f"Last sync: {local}"
    text = str(exported_at_iso).strip()
    if not text:
        return LAST_SYNC_NONE
    return f"Last sync: {text}"


def newest_pre_sync_folder_basename() -> str | None:
    dirs = safety_backup._pre_sync_backup_dirs()
    if not dirs:
        return None
    dirs.sort(key=lambda path: os.path.getmtime(path), reverse=True)
    return os.path.basename(dirs[0])