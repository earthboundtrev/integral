"""Journal sync_state / sync_conflicts shapes and peer hash maps (#383)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import sync_hash

SYNC_STATE_FORMAT_VERSION = 1


def empty_sync_state() -> dict[str, Any]:
    return {"format_version": SYNC_STATE_FORMAT_VERSION, "peers": {}}


def empty_sync_conflicts() -> dict[str, Any]:
    return {"items": []}


def normalize_sync_state(stored: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(stored, dict):
        return empty_sync_state()
    peers_in = stored.get("peers")
    if not isinstance(peers_in, dict):
        return empty_sync_state()
    peers_out: dict[str, Any] = {}
    for peer_id, peer_blob in peers_in.items():
        if not isinstance(peer_blob, dict):
            continue
        peer_key = str(peer_id).strip()
        if not peer_key:
            continue
        hashes_in = peer_blob.get("record_hashes")
        record_hashes: dict[str, str] = {}
        if isinstance(hashes_in, dict):
            for rkey, digest in hashes_in.items():
                key = str(rkey).strip()
                val = str(digest).strip().lower()
                if key and len(val) == 64:
                    record_hashes[key] = val
        snapshots_in = peer_blob.get("record_snapshots")
        record_snapshots: dict[str, Any] = {}
        if isinstance(snapshots_in, dict):
            for rkey, snap in snapshots_in.items():
                key = str(rkey).strip()
                if key and isinstance(snap, dict):
                    record_snapshots[key] = dict(snap)
        incoming_in = peer_blob.get("last_incoming_record_hashes")
        last_incoming: dict[str, str] = {}
        if isinstance(incoming_in, dict):
            for rkey, digest in incoming_in.items():
                key = str(rkey).strip()
                val = str(digest).strip().lower()
                if key and len(val) == 64:
                    last_incoming[key] = val
        last_sync_at = peer_blob.get("last_sync_at")
        peer_out: dict[str, Any] = {"record_hashes": record_hashes}
        if record_snapshots:
            peer_out["record_snapshots"] = record_snapshots
        if last_incoming:
            peer_out["last_incoming_record_hashes"] = last_incoming
        if isinstance(last_sync_at, str) and last_sync_at.strip():
            peer_out["last_sync_at"] = last_sync_at.strip()
        max_seq = peer_blob.get("max_applied_export_seq")
        if max_seq is not None:
            try:
                peer_out["max_applied_export_seq"] = int(max_seq)
            except (TypeError, ValueError):
                pass
        max_epoch = peer_blob.get("max_applied_export_epoch")
        if max_epoch is not None:
            try:
                peer_out["max_applied_export_epoch"] = int(max_epoch)
            except (TypeError, ValueError):
                pass
        digests_in = peer_blob.get("applied_bundle_digests")
        if isinstance(digests_in, list):
            digests_out = [str(d).lower() for d in digests_in if str(d).strip()]
            if digests_out:
                peer_out["applied_bundle_digests"] = digests_out[-64:]
        peers_out[peer_key] = peer_out
    fmt = stored.get("format_version", SYNC_STATE_FORMAT_VERSION)
    try:
        fmt_int = int(fmt)
    except (TypeError, ValueError):
        fmt_int = SYNC_STATE_FORMAT_VERSION
    return {"format_version": fmt_int, "peers": peers_out}


def normalize_sync_conflicts(stored: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(stored, dict):
        return empty_sync_conflicts()
    raw_items = stored.get("items")
    if not isinstance(raw_items, list):
        return empty_sync_conflicts()
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        if isinstance(raw, dict):
            items.append(dict(raw))
    return {"items": items}


def build_day_entry_hash_map(entries: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(entries, dict):
        return out
    for date, cats in entries.items():
        if not isinstance(cats, dict):
            continue
        for category, entry in cats.items():
            key = sync_hash.day_entry_record_key(str(date), str(category))
            out[key] = sync_hash.hash_day_entry(str(date), str(category), entry)
    return out


def build_workout_session_hash_map(sessions: dict[str, Any] | list | None) -> dict[str, str]:
    out: dict[str, str] = {}
    from sync_workout_store import sync_view_session_maps

    session_map, _, _ = sync_view_session_maps({"workout_sessions": sessions or {}})
    for sid, row in session_map.items():
        key = sync_hash.record_key_session(sid)
        out[key] = sync_hash.hash_workout_session(row)
    return out


def build_workout_set_hash_map(sets: dict[str, Any] | list | None) -> dict[str, str]:
    out: dict[str, str] = {}
    from sync_workout_store import sync_view_session_maps

    _, set_map, _ = sync_view_session_maps({"workout_sets": sets or {}})
    for sid, row in set_map.items():
        key = sync_hash.record_key_set(sid)
        out[key] = sync_hash.hash_workout_set(row)
    return out


def build_custom_exercise_hash_map(exercises: dict[str, Any] | list | None) -> dict[str, str]:
    out: dict[str, str] = {}
    from sync_workout_store import is_custom_sync_exercise, sync_view_session_maps

    _, _, exercise_map = sync_view_session_maps({"exercises": exercises or {}})
    for eid, row in exercise_map.items():
        if not is_custom_sync_exercise(row):
            continue
        key = sync_hash.record_key_exercise(eid)
        out[key] = sync_hash.hash_exercise(row)
    return out


def build_todo_hash_map(todos: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    import todos as todos_mod

    for item in todos_mod.list_items(todos if isinstance(todos, dict) else {}):
        todo_id = str(item.get("id") or "")
        if not todo_id:
            continue
        key = sync_hash.todo_record_key(todo_id)
        out[key] = sync_hash.hash_todo_item(item)
    return out


def peer_hashes(sync_state: dict[str, Any], peer_id: str) -> dict[str, str]:
    state = normalize_sync_state(sync_state)
    peer = state.get("peers", {}).get(peer_id)
    if not isinstance(peer, dict):
        return {}
    hashes = peer.get("record_hashes")
    return dict(hashes) if isinstance(hashes, dict) else {}


def with_peer_hashes(
    sync_state: dict[str, Any],
    peer_id: str,
    record_hashes: dict[str, str],
    *,
    record_snapshots: dict[str, dict[str, Any]] | None = None,
    last_incoming_record_hashes: dict[str, str] | None = None,
    last_sync_at: str | None = None,
    applied_bundle_digest: str | None = None,
    applied_export_seq: int | None = None,
    applied_export_epoch: int | None = None,
) -> dict[str, Any]:
    state = normalize_sync_state(sync_state)
    peers = dict(state.get("peers") or {})
    prior = peers.get(str(peer_id))
    prior = prior if isinstance(prior, dict) else {}
    peer_body: dict[str, Any] = {"record_hashes": dict(record_hashes)}
    if record_snapshots:
        peer_body["record_snapshots"] = {k: dict(v) for k, v in record_snapshots.items()}
    if last_incoming_record_hashes:
        peer_body["last_incoming_record_hashes"] = {
            k: v.lower() for k, v in last_incoming_record_hashes.items()
        }
    prior_sync_at = prior.get("last_sync_at") if isinstance(prior.get("last_sync_at"), str) else None
    chosen_sync_at = _max_sync_timestamp_iso(prior_sync_at, last_sync_at)
    if chosen_sync_at:
        peer_body["last_sync_at"] = chosen_sync_at
    digests: list[str] = []
    raw_digests = prior.get("applied_bundle_digests")
    if isinstance(raw_digests, list):
        digests.extend(str(d).lower() for d in raw_digests if str(d).strip())
    digest = str(applied_bundle_digest or "").strip().lower()
    if digest:
        if digest not in digests:
            digests.append(digest)
        peer_body["applied_bundle_digests"] = digests[-64:]
    elif digests:
        peer_body["applied_bundle_digests"] = digests[-64:]
    prior_max_raw = prior.get("max_applied_export_seq")
    try:
        prior_max = int(prior_max_raw) if prior_max_raw is not None else 0
    except (TypeError, ValueError):
        prior_max = 0
    if applied_export_seq is not None:
        try:
            seq_val = int(applied_export_seq)
        except (TypeError, ValueError):
            seq_val = 0
        if seq_val >= 1:
            peer_body["max_applied_export_seq"] = max(prior_max, seq_val)
    elif prior_max >= 1:
        peer_body["max_applied_export_seq"] = prior_max
    prior_epoch_raw = prior.get("max_applied_export_epoch")
    try:
        prior_epoch = int(prior_epoch_raw) if prior_epoch_raw is not None else 0
    except (TypeError, ValueError):
        prior_epoch = 0
    if applied_export_epoch is not None:
        peer_body["max_applied_export_epoch"] = max(prior_epoch, int(applied_export_epoch))
    elif prior_epoch >= 1:
        peer_body["max_applied_export_epoch"] = prior_epoch
    peers[str(peer_id)] = peer_body
    return {"format_version": SYNC_STATE_FORMAT_VERSION, "peers": peers}


def _parse_sync_timestamp(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _sync_instant_seconds(value: datetime) -> int:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def _max_sync_timestamp_iso(existing: str | None, incoming: str | None) -> str | None:
    best: str | None = None
    best_secs: int | None = None
    for raw in (existing, incoming):
        if not raw:
            continue
        parsed = _parse_sync_timestamp(raw)
        if parsed is None:
            continue
        secs = _sync_instant_seconds(parsed)
        if best_secs is None or secs > best_secs:
            best_secs = secs
            best = str(raw).strip()
    return best


def peer_max_applied_export_epoch(sync_state: dict[str, Any], peer_id: str) -> int | None:
    state = normalize_sync_state(sync_state)
    peer = state.get("peers", {}).get(peer_id)
    if not isinstance(peer, dict):
        return None
    raw = peer.get("max_applied_export_epoch")
    if raw is None:
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val >= 0 else None


def peer_max_applied_export_seq(sync_state: dict[str, Any], peer_id: str) -> int | None:
    state = normalize_sync_state(sync_state)
    peer = state.get("peers", {}).get(peer_id)
    if not isinstance(peer, dict):
        return None
    raw = peer.get("max_applied_export_seq")
    if raw is None:
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val >= 1 else None


def peer_applied_bundle_digests(sync_state: dict[str, Any], peer_id: str) -> set[str]:
    state = normalize_sync_state(sync_state)
    peer = state.get("peers", {}).get(peer_id)
    if not isinstance(peer, dict):
        return set()
    raw = peer.get("applied_bundle_digests")
    if not isinstance(raw, list):
        return set()
    return {str(d).lower() for d in raw if str(d).strip()}


def peer_last_sync_at(sync_state: dict[str, Any], peer_id: str) -> str | None:
    state = normalize_sync_state(sync_state)
    peer = state.get("peers", {}).get(peer_id)
    if not isinstance(peer, dict):
        return None
    raw = peer.get("last_sync_at")
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    return text or None


def peer_last_incoming_hashes(sync_state: dict[str, Any], peer_id: str) -> dict[str, str]:
    state = normalize_sync_state(sync_state)
    peer = state.get("peers", {}).get(peer_id)
    if not isinstance(peer, dict):
        return {}
    raw = peer.get("last_incoming_record_hashes")
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v).lower() for k, v in raw.items()}


def peer_snapshots(sync_state: dict[str, Any], peer_id: str) -> dict[str, dict[str, Any]]:
    state = normalize_sync_state(sync_state)
    peer = state.get("peers", {}).get(peer_id)
    if not isinstance(peer, dict):
        return {}
    snaps = peer.get("record_snapshots")
    if not isinstance(snaps, dict):
        return {}
    return {str(k): dict(v) for k, v in snaps.items() if isinstance(v, dict)}


def build_record_snapshots_from_merge_state(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Canonical snapshots for journal + workout merge inputs."""
    out = build_record_snapshots_from_journal(state)
    from sync_workout_store import is_custom_sync_exercise, sync_view_session_maps

    sessions, sets, exercises = sync_view_session_maps(state)
    for sid, row in sessions.items():
        key = sync_hash.record_key_session(sid)
        out[key] = sync_hash.canonical_workout_session(row)
    for sid, row in sets.items():
        key = sync_hash.record_key_set(sid)
        out[key] = sync_hash.canonical_workout_set(row)
    for eid, row in exercises.items():
        if not is_custom_sync_exercise(row):
            continue
        key = sync_hash.record_key_exercise(eid)
        out[key] = sync_hash.canonical_exercise(row)
    return out


def build_record_snapshots_from_journal(journal: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Canonical snapshot objects for day entries and todos in a journal fragment."""
    out: dict[str, dict[str, Any]] = {}
    entries = journal.get("entries") if isinstance(journal.get("entries"), dict) else {}
    for date, cats in entries.items():
        if not isinstance(cats, dict):
            continue
        for category, entry in cats.items():
            if not isinstance(entry, dict):
                continue
            key = sync_hash.day_entry_record_key(str(date), str(category))
            out[key] = sync_hash.canonical_day_entry(str(date), str(category), entry)
    import todos as todos_mod

    for item in todos_mod.list_items(journal.get("todos") if isinstance(journal.get("todos"), dict) else {}):
        todo_id = str(item.get("id") or "")
        if not todo_id:
            continue
        key = sync_hash.todo_record_key(todo_id)
        out[key] = sync_hash.canonical_todo_item(item)
    return out


def record_in_base_not_in_view(base_hashes: dict[str, str], view_hashes: dict[str, str]) -> set[str]:
    """Keys present in base snapshot but absent from current view (absence-from-base candidates)."""
    base_keys = set(base_hashes)
    view_keys = set(view_hashes)
    return base_keys - view_keys


def is_day_entry_record_key(record_key: str) -> bool:
    return record_key.startswith("day:")


def is_workout_record_key(record_key: str) -> bool:
    return (
        record_key.startswith("session:")
        or record_key.startswith("set:")
        or record_key.startswith("exercise:")
    )