"""Persisted assistant chat history (per profile, vault-aware) — #239."""

from __future__ import annotations

import copy
import os
import uuid
from datetime import datetime
from typing import Any, Callable

from paths import assistant_chats_path_for_journal

CHAT_STORE_SCHEMA_VERSION = 1
MAX_MODEL_MESSAGES = 20
DEFAULT_PANEL_WIDTH = 380

_ROLE_USER = "user"
_ROLE_ASSISTANT = "assistant"


def empty_store() -> dict[str, Any]:
    return {
        "schema_version": CHAT_STORE_SCHEMA_VERSION,
        "active_conversation_id": None,
        "deleted_conversation_ids": [],
        "conversations": {},
        "panel": {"open": False, "width": DEFAULT_PANEL_WIDTH},
    }


def new_conversation_id() -> str:
    return uuid.uuid4().hex[:16]


def new_message_id() -> str:
    return uuid.uuid4().hex[:12]


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def normalize_message(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    role = str(raw.get("role", "")).strip()
    if role not in (_ROLE_USER, _ROLE_ASSISTANT):
        return None
    content = str(raw.get("content", ""))
    if not content.strip() and role == _ROLE_USER:
        return None
    created = str(raw.get("created_at") or datetime.now().isoformat(timespec="seconds"))
    return {
        "id": str(raw.get("id") or new_message_id()),
        "role": role,
        "content": content,
        "created_at": created,
    }


def normalize_conversation(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("id", "")).strip()
    if not cid:
        return None
    messages: list[dict[str, Any]] = []
    for item in raw.get("messages") or []:
        msg = normalize_message(item)
        if msg is not None:
            messages.append(msg)
    created = str(raw.get("created_at") or datetime.now().isoformat(timespec="seconds"))
    updated = str(raw.get("updated_at") or created)
    return {
        "id": cid,
        "created_at": created,
        "updated_at": updated,
        "messages": messages,
    }


def normalize_store(stored: dict[str, Any] | None) -> dict[str, Any]:
    base = empty_store()
    if not stored:
        return base
    conversations: dict[str, dict[str, Any]] = {}
    raw_conversations = stored.get("conversations")
    if isinstance(raw_conversations, dict):
        for key, value in raw_conversations.items():
            conv = normalize_conversation(value if isinstance(value, dict) else None)
            if conv is not None:
                conversations[conv["id"]] = conv
    elif isinstance(raw_conversations, list):
        for value in raw_conversations:
            conv = normalize_conversation(value if isinstance(value, dict) else None)
            if conv is not None:
                conversations[conv["id"]] = conv

    deleted: list[str] = []
    for item in stored.get("deleted_conversation_ids") or []:
        text = str(item).strip()
        if text:
            deleted.append(text)
    deleted_set = frozenset(deleted)
    conversations = {cid: conv for cid, conv in conversations.items() if cid not in deleted_set}

    active = stored.get("active_conversation_id")
    active_id = str(active).strip() if active else None
    if active_id and active_id not in conversations:
        active_id = None
    if active_id is None and conversations:
        active_id = max(
            conversations.values(),
            key=lambda c: c.get("updated_at", ""),
        )["id"]

    panel_raw = stored.get("panel") if isinstance(stored.get("panel"), dict) else {}
    width = panel_raw.get("width", DEFAULT_PANEL_WIDTH)
    try:
        width_int = int(width)
    except (TypeError, ValueError):
        width_int = DEFAULT_PANEL_WIDTH
    width_int = max(280, min(560, width_int))
    panel_open = bool(panel_raw.get("open"))

    base["conversations"] = conversations
    base["deleted_conversation_ids"] = sorted(deleted_set)
    base["active_conversation_id"] = active_id
    base["panel"] = {"open": panel_open, "width": width_int}
    return base


def conversation_count_and_earliest(store: dict[str, Any]) -> tuple[int, str | None]:
    convs = list((store.get("conversations") or {}).values())
    if not convs:
        return 0, None
    dates: list[datetime] = []
    for conv in convs:
        for key in ("created_at", "updated_at"):
            parsed = _parse_iso(str(conv.get(key, "")))
            if parsed is not None:
                dates.append(parsed)
                break
    earliest = min(dates).date().isoformat() if dates else None
    return len(convs), earliest


def get_active_conversation(store: dict[str, Any]) -> dict[str, Any]:
    cid = store.get("active_conversation_id")
    convs = store.get("conversations") or {}
    if cid and cid in convs:
        return convs[cid]
    new_id = new_conversation_id()
    now = datetime.now().isoformat(timespec="seconds")
    conv = {"id": new_id, "created_at": now, "updated_at": now, "messages": []}
    convs[new_id] = conv
    store["conversations"] = convs
    store["active_conversation_id"] = new_id
    return conv


def start_new_conversation(store: dict[str, Any]) -> str:
    conv = get_active_conversation(store)
    if conv.get("messages"):
        new_id = new_conversation_id()
        now = datetime.now().isoformat(timespec="seconds")
        store.setdefault("conversations", {})[new_id] = {
            "id": new_id,
            "created_at": now,
            "updated_at": now,
            "messages": [],
        }
        store["active_conversation_id"] = new_id
        return new_id
    return conv["id"]


def append_message(
    store: dict[str, Any],
    *,
    role: str,
    content: str,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    cid = conversation_id or store.get("active_conversation_id")
    if not cid:
        cid = get_active_conversation(store)["id"]
    convs = store.setdefault("conversations", {})
    conv = convs.get(cid) or get_active_conversation(store)
    now = datetime.now().isoformat(timespec="seconds")
    msg = {
        "id": new_message_id(),
        "role": role,
        "content": content,
        "created_at": now,
    }
    conv.setdefault("messages", []).append(msg)
    conv["updated_at"] = now
    convs[conv["id"]] = conv
    store["active_conversation_id"] = conv["id"]
    return msg


def delete_conversation(store: dict[str, Any], conversation_id: str) -> None:
    convs = store.setdefault("conversations", {})
    if conversation_id in convs:
        del convs[conversation_id]
    deleted = set(store.get("deleted_conversation_ids") or [])
    deleted.add(conversation_id)
    store["deleted_conversation_ids"] = sorted(deleted)
    active = store.get("active_conversation_id")
    if active == conversation_id:
        store["active_conversation_id"] = None
        if convs:
            store["active_conversation_id"] = max(
                convs.values(),
                key=lambda c: c.get("updated_at", ""),
            )["id"]


def delete_all_conversations(store: dict[str, Any]) -> None:
    for cid in list((store.get("conversations") or {}).keys()):
        delete_conversation(store, cid)
    store["conversations"] = {}
    store["active_conversation_id"] = None


def model_messages_for_conversation(store: dict[str, Any], conversation_id: str) -> list[dict[str, str]]:
    conv = (store.get("conversations") or {}).get(conversation_id)
    if not conv:
        return []
    msgs = conv.get("messages") or []
    tail = msgs[-MAX_MODEL_MESSAGES:]
    return [{"role": m["role"], "content": m["content"]} for m in tail]


def merge_store_after_restore(
    current: dict[str, Any],
    restored: dict[str, Any],
) -> dict[str, Any]:
    """Re-apply tombstones from the live store onto an older backup (#239)."""
    merged = normalize_store(copy.deepcopy(restored))
    deleted = set(current.get("deleted_conversation_ids") or []) | set(
        merged.get("deleted_conversation_ids") or []
    )
    merged["deleted_conversation_ids"] = sorted(deleted)
    convs = merged.get("conversations") or {}
    for cid in deleted:
        convs.pop(cid, None)
    merged["conversations"] = convs
    active = merged.get("active_conversation_id")
    if active and active not in convs:
        merged["active_conversation_id"] = None
        if convs:
            merged["active_conversation_id"] = max(
                convs.values(),
                key=lambda c: c.get("updated_at", ""),
            )["id"]
    panel = current.get("panel") if isinstance(current.get("panel"), dict) else {}
    if panel:
        merged["panel"] = {
            "open": bool(panel.get("open")),
            "width": int(panel.get("width", DEFAULT_PANEL_WIDTH)),
        }
    return merged


def _recovery_prompt_factory(
    on_prompt: Callable[[str, str], bool] | None,
) -> Callable[[str, str], bool] | None:
    if on_prompt is None:
        return None

    def _inner(bak_path: str, bak_timestamp: str) -> bool:
        return on_prompt(bak_path, bak_timestamp)

    return _inner


def load_store(
    journal_path: str,
    passphrase: str | None,
    *,
    on_recovery_prompt: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    from vault import (
        VaultPassphraseError,
        load_data_file_with_recovery,
    )

    path = assistant_chats_path_for_journal(journal_path)
    if not os.path.isfile(path):
        return empty_store()
    try:
        raw = load_data_file_with_recovery(
            path,
            passphrase,
            on_recovery_prompt=_recovery_prompt_factory(on_recovery_prompt),
            on_both_corrupt_prompt=lambda: False,
        )
    except VaultPassphraseError:
        raise
    except ValueError:
        return empty_store()
    return normalize_store(raw)


def save_store(
    journal_path: str,
    store: dict[str, Any],
    *,
    encrypted: bool,
    passphrase: str | None,
    allow_plaintext_downgrade: bool = False,
    rotate_bak: bool = False,
) -> None:
    from vault import allow_plaintext_journal_downgrade, save_data_file

    path = assistant_chats_path_for_journal(journal_path)
    payload = normalize_store(store)
    ctx = (
        allow_plaintext_journal_downgrade()
        if allow_plaintext_downgrade
        else __import__("contextlib").nullcontext()
    )
    with ctx:
        save_data_file(path, payload, encrypted=encrypted, passphrase=passphrase)
        if rotate_bak:
            save_data_file(path, payload, encrypted=encrypted, passphrase=passphrase)


def purge_chat_artifacts(journal_path: str) -> None:
    """Remove assistant chat ``.tmp`` / mismatched ``.bak`` after delete-all (#239)."""
    from vault import (
        confirmed_live_journal_encrypted,
        is_encrypted_file,
        retry_journal_save_artifact_cleanup,
        try_remove_leftover_save_temp,
    )

    path = assistant_chats_path_for_journal(journal_path)
    retry_journal_save_artifact_cleanup(path)
    try_remove_leftover_save_temp(path)
    live_encrypted = confirmed_live_journal_encrypted(path)
    if live_encrypted is None:
        return
    for suffix in (".bak",):
        bak = f"{path}{suffix}"
        if not os.path.isfile(bak):
            continue
        if live_encrypted and not is_encrypted_file(bak):
            try:
                os.remove(bak)
            except OSError:
                pass
        if not live_encrypted and is_encrypted_file(bak):
            try:
                os.remove(bak)
            except OSError:
                pass


def install_chats_from_backup(
    staged_path: str,
    journal_path: str,
    passphrase: str | None,
    *,
    encrypted: bool,
    current_store: dict[str, Any] | None = None,
) -> None:
    """Merge restored chat data with live tombstones (#239)."""
    from vault import load_data_file

    if current_store is None:
        chats_path = assistant_chats_path_for_journal(journal_path)
        if os.path.isfile(chats_path):
            try:
                current_store = load_store(journal_path, passphrase)
            except Exception:  # noqa: BLE001
                current_store = empty_store()
        else:
            current_store = empty_store()
    try:
        restored_raw = load_data_file(staged_path, passphrase)
    except Exception:  # noqa: BLE001
        with open(staged_path, encoding="utf-8") as handle:
            import json

            restored_raw = json.load(handle)
    merged = merge_store_after_restore(current_store, normalize_store(restored_raw))
    save_store(
        journal_path,
        merged,
        encrypted=encrypted,
        passphrase=passphrase,
    )


def reencrypt_plaintext_chats(journal_path: str, passphrase: str | None) -> bool:
    """Encrypt a plaintext assistant sidecar (vault on). Returns False on failure."""
    from vault import is_encrypted_file

    if not passphrase:
        return False
    path = assistant_chats_path_for_journal(journal_path)
    if not os.path.isfile(path) or is_encrypted_file(path):
        return True
    try:
        store = load_store(journal_path, None)
        save_store(journal_path, store, encrypted=True, passphrase=passphrase)
    except Exception:  # noqa: BLE001
        return False
    return is_encrypted_file(path)


def assistant_has_plaintext_artifacts(journal_path: str) -> bool:
    """True when assistant chats or their .bak is plaintext while vault expects encryption."""
    from vault import is_encrypted_file

    path = assistant_chats_path_for_journal(journal_path)
    for candidate in (path, f"{path}.bak", f"{path}.tmp"):
        if os.path.isfile(candidate) and not is_encrypted_file(candidate):
            return True
    return False


def scan_data_dir_for_plaintext_marker(data_dir: str, marker: str) -> list[str]:
    """Return relative paths under *data_dir* that contain *marker* (tests)."""
    hits: list[str] = []
    if not marker or not os.path.isdir(data_dir):
        return hits
    for dirpath, _dirnames, filenames in os.walk(data_dir):
        for name in filenames:
            if name.endswith((".pyc", ".pyo")):
                continue
            abs_path = os.path.join(dirpath, name)
            try:
                with open(abs_path, "rb") as handle:
                    blob = handle.read()
            except OSError:
                continue
            try:
                text = blob.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if marker in text:
                rel = os.path.relpath(abs_path, data_dir).replace("\\", "/")
                hits.append(rel)
    return hits