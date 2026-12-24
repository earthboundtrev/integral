"""Three-way sync merge for journal + workout records (SPEC-SYNC-001 / #384–#385). No Tk imports."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TYPE_CHECKING

import sync_hash
import sync_state
import todos as todos_mod

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker

BUNDLE_KIND = "integral_sync_v1"
BUNDLE_FORMAT_VERSION = 1
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
LOCAL_SOURCE_LABEL = "from computer"
INCOMING_SOURCE_LABEL = "from phone"
OLDER_PEER_BUNDLE_MSG = (
    "This sync file is older than the last one you applied from this device. "
    "Re-export from that device or choose a newer file."
)

BUNDLE_EXPORTER_PEER_KIND_KEY = "exporter_peer_kind"
BUNDLE_EXPORTER_DISPLAY_NAME_KEY = "exporter_display_name"
_EXPORTER_PEER_KINDS = frozenset({"phone", "computer"})

BUNDLE_REQUIRED_KEYS = frozenset(
    {
        "bundle_format_version",
        "bundle_kind",
        "exporter_device_id",
        "exported_at",
        "day_entries",
        "todos",
        "workout_sessions",
        "workout_sets",
        "exercises",
    }
)
MAX_EXPORT_SEQ = 1 << 53
_INVALID_EXPORT_COUNTER_MSG = "Sync bundle export counter is invalid."
_INVALID_EXPORT_TIME_MSG = "Sync bundle export time is invalid."
_INVALID_EXPORTER_DEVICE_MSG = "Sync bundle device identity is invalid."


class SyncMergeRefused(Exception):
    """Merge or apply refused before mutating live journal state."""

    def __init__(self, reason: str, user_message: str) -> None:
        self.reason = reason
        self.user_message = user_message
        super().__init__(user_message)


@dataclass
class MergeResult:
    result: str
    reason: str | None = None
    entries: dict[str, Any] = field(default_factory=dict)
    todos: dict[str, Any] = field(default_factory=dict)
    workout_sessions: dict[str, Any] = field(default_factory=dict)
    workout_sets: dict[str, Any] = field(default_factory=dict)
    exercises: dict[str, Any] = field(default_factory=dict)
    sync_conflicts: dict[str, Any] = field(default_factory=dict)
    sync_state: dict[str, Any] = field(default_factory=dict)
    sync_conflicts_new: int = 0
    noop: bool = False
    stale_peer_bundle: bool = False
    user_message: str | None = None


def _split_notes(text: str) -> list[str]:
    if not text:
        return []
    parts = str(text).split("\n")
    while parts and parts[-1] == "":
        parts.pop()
    return parts


def _join_notes(lines: list[str]) -> str:
    return "\n".join(lines)


def _conflict_id(hash_a: str, hash_b: str) -> str:
    pair = sorted([hash_a.lower(), hash_b.lower()])
    payload = f"{pair[0]}:{pair[1]}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _entry_from_bundle_row(row: dict[str, Any]) -> dict[str, Any]:
    checklist = row.get("checklist") if isinstance(row.get("checklist"), dict) else {}
    metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
    rating = row.get("rating")
    if rating is None:
        rating = 0
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = 0
    return {
        "rating": rating,
        "checklist": dict(checklist),
        "metrics": dict(metrics),
        "notes": str(row.get("notes") or ""),
    }


def _deep_copy_entries(entries: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(entries, dict):
        return {}
    return copy.deepcopy(entries)


def _deep_copy_todos(todos: dict[str, Any] | None) -> dict[str, Any]:
    normalized = todos_mod.normalize_todos(todos if isinstance(todos, dict) else {})
    return copy.deepcopy(normalized)


def _bundle_byte_size(bundle: dict[str, Any]) -> int:
    return len(
        json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )


def _count_records(entries: dict[str, Any], todos: dict[str, Any], workout_view: dict[str, Any] | None = None) -> int:
    total = 0
    for date, cats in (entries or {}).items():
        if isinstance(cats, dict):
            total += len(cats)
    total += len(todos_mod.list_items(todos if isinstance(todos, dict) else {}))
    if workout_view is not None:
        from sync_workout_store import count_sync_workout_records

        total += count_sync_workout_records(workout_view)
    return total


def validate_incoming_bundle(bundle: Any) -> None:
    if not isinstance(bundle, dict):
        raise SyncMergeRefused("malformed_bundle", "Sync file is not a valid bundle.")
    missing = BUNDLE_REQUIRED_KEYS - bundle.keys()
    if missing:
        raise SyncMergeRefused("malformed_bundle", "Sync bundle is missing required fields.")
    if bundle.get("bundle_kind") != BUNDLE_KIND:
        raise SyncMergeRefused("malformed_bundle", "Sync bundle type is not supported.")
    try:
        version = int(bundle.get("bundle_format_version"))
    except (TypeError, ValueError):
        raise SyncMergeRefused("unknown_bundle_format_version", "Sync bundle version is not supported.")
    if version != BUNDLE_FORMAT_VERSION:
        raise SyncMergeRefused("unknown_bundle_format_version", "Sync bundle version is not supported.")
    if _bundle_byte_size(bundle) > MAX_BUNDLE_BYTES:
        raise SyncMergeRefused("bundle_too_large", "Sync bundle is too large.")
    _validate_exporter_device_id_field(bundle)
    _validate_optional_exporter_metadata_fields(bundle)
    _validate_exported_at_field(bundle)
    if bundle.get("export_seq") is not None:
        parse_bundle_export_seq(bundle, malformed=True)
    _check_duplicate_ids(bundle)


def _validate_exporter_device_id_field(bundle: dict[str, Any]) -> None:
    raw = bundle.get("exporter_device_id")
    if not isinstance(raw, str) or not raw.strip():
        raise SyncMergeRefused("malformed_bundle", _INVALID_EXPORTER_DEVICE_MSG)


def _validate_optional_exporter_metadata_fields(bundle: dict[str, Any]) -> None:
    raw_kind = bundle.get(BUNDLE_EXPORTER_PEER_KIND_KEY)
    if raw_kind is not None:
        kind = str(raw_kind).strip().lower()
        if kind not in _EXPORTER_PEER_KINDS:
            raise SyncMergeRefused("malformed_bundle", "Sync bundle exporter peer kind is not supported.")
    raw_name = bundle.get(BUNDLE_EXPORTER_DISPLAY_NAME_KEY)
    if raw_name is not None and not isinstance(raw_name, str):
        raise SyncMergeRefused("malformed_bundle", "Sync bundle exporter display name is invalid.")
    if isinstance(raw_name, str) and len(raw_name.strip()) > 120:
        raise SyncMergeRefused("malformed_bundle", "Sync bundle exporter display name is too long.")


def peer_metadata_for_incoming_bundle(bundle: dict[str, Any]) -> dict[str, str]:
    """Non-secret exporter metadata stamped onto new keep-both conflict items."""
    peer_id = str(bundle.get("exporter_device_id") or "").strip()
    kind = str(bundle.get(BUNDLE_EXPORTER_PEER_KIND_KEY) or "").strip().lower()
    display = str(bundle.get(BUNDLE_EXPORTER_DISPLAY_NAME_KEY) or "").strip()
    if peer_id and kind not in _EXPORTER_PEER_KINDS:
        try:
            import sync_pairing_store as pairing_store

            for peer in pairing_store.list_paired_peers():
                if peer.device_id == peer_id:
                    kind = "phone"
                    break
        except pairing_store.PairingStoreError:
            pass
    if peer_id and kind not in _EXPORTER_PEER_KINDS:
        kind = "computer"
    out: dict[str, str] = {}
    if peer_id:
        out["incoming_exporter_device_id"] = peer_id
    if kind in _EXPORTER_PEER_KINDS:
        out["incoming_peer_kind"] = kind
    if display:
        out["incoming_exporter_display_name"] = display[:120]
    return out


def stamp_incoming_peer_metadata_on_conflicts(
    conflicts: list[dict[str, Any]],
    incoming_bundle: dict[str, Any],
    *,
    stale_peer_bundle: bool,
) -> None:
    meta = peer_metadata_for_incoming_bundle(incoming_bundle)
    for conflict in conflicts:
        if stale_peer_bundle:
            conflict["review_context"] = "stale_older_bundle"
        for key, value in meta.items():
            conflict[key] = value


def _check_duplicate_ids(bundle: dict[str, Any]) -> None:
    day_keys: set[str] = set()
    for row in bundle.get("day_entries") or []:
        if not isinstance(row, dict):
            raise SyncMergeRefused("malformed_bundle", "Sync bundle day entry is invalid.")
        key = f"{row.get('date')}:{row.get('category')}"
        if key in day_keys:
            raise SyncMergeRefused("duplicate_record_id", "Sync bundle lists the same record twice.")
        day_keys.add(key)
    todo_ids: set[str] = set()
    for row in bundle.get("todos") or []:
        if not isinstance(row, dict):
            raise SyncMergeRefused("malformed_bundle", "Sync bundle todo is invalid.")
        tid = str(row.get("id") or "")
        if not tid:
            continue
        if tid in todo_ids:
            raise SyncMergeRefused("duplicate_record_id", "Sync bundle lists the same record twice.")
        todo_ids.add(tid)
    for key, rows in (
        ("workout_sessions", "session"),
        ("workout_sets", "set"),
        ("exercises", "exercise"),
    ):
        seen: set[str] = set()
        for row in bundle.get(key) or []:
            if not isinstance(row, dict):
                raise SyncMergeRefused("malformed_bundle", "Sync bundle workout record is invalid.")
            rid = str(row.get("id") or "")
            if not rid:
                continue
            if rid in seen:
                raise SyncMergeRefused("duplicate_record_id", "Sync bundle lists the same record twice.")
            seen.add(rid)


def _bundle_is_empty(bundle: dict[str, Any]) -> bool:
    arrays = ("day_entries", "todos", "workout_sessions", "workout_sets", "exercises")
    return all(not (bundle.get(key) or []) for key in arrays)


def _incoming_day_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in bundle.get("day_entries") or []:
        if not isinstance(row, dict):
            continue
        date = str(row.get("date") or "")
        category = str(row.get("category") or "")
        if not date or not category:
            continue
        out.setdefault(date, {})[category] = _entry_from_bundle_row(row)
    return out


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


def _malformed_export_counter() -> SyncMergeRefused:
    return SyncMergeRefused("malformed_bundle", _INVALID_EXPORT_COUNTER_MSG)


def _malformed_export_time() -> SyncMergeRefused:
    return SyncMergeRefused("malformed_bundle", _INVALID_EXPORT_TIME_MSG)


def parse_bundle_export_seq(bundle: dict[str, Any], *, malformed: bool = False) -> int | None:
    """Return validated export_seq or None when absent; refuse malformed when flagged."""
    raw = bundle.get("export_seq")
    if raw is None:
        return None
    if isinstance(raw, bool) or isinstance(raw, float):
        if malformed:
            raise _malformed_export_counter()
        return None
    if not isinstance(raw, int):
        if malformed:
            raise _malformed_export_counter()
        return None
    if raw < 1 or raw >= MAX_EXPORT_SEQ:
        if malformed:
            raise _malformed_export_counter()
        return None
    return raw


def _validate_exported_at_field(bundle: dict[str, Any]) -> None:
    raw = bundle.get("exported_at")
    if not isinstance(raw, str) or not str(raw).strip():
        raise _malformed_export_time()
    try:
        epoch = bundle_export_epoch_seconds(bundle)
    except OverflowError:
        raise _malformed_export_time() from None
    if epoch is None:
        raise _malformed_export_time()


def canonical_exported_at_iso(bundle: dict[str, Any]) -> str:
    raw = str(bundle.get("exported_at") or "").strip()
    if not raw:
        return raw
    dt = _parse_sync_timestamp(raw)
    if dt is None:
        return raw
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def bundle_for_digest(bundle: dict[str, Any]) -> dict[str, Any]:
    canon = copy.deepcopy(bundle)
    canon["exported_at"] = canonical_exported_at_iso(bundle)
    return canon


def bundle_digest(bundle: dict[str, Any]) -> str:
    payload = json.dumps(
        bundle_for_digest(bundle),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def bundle_export_epoch_seconds(bundle: dict[str, Any]) -> int | None:
    dt = _parse_sync_timestamp(canonical_exported_at_iso(bundle))
    if dt is None:
        return None
    try:
        return _sync_instant_seconds(dt)
    except OverflowError:
        raise


def bundle_export_seq(bundle: dict[str, Any]) -> int | None:
    return parse_bundle_export_seq(bundle, malformed=False)


def _normalized_hash_map(raw: dict[str, str] | None) -> dict[str, str]:
    return {str(k): str(v).lower() for k, v in (raw or {}).items()}


def _peer_sync_blob(
    existing_sync_state: dict[str, Any] | None,
    peer_id: str,
) -> dict[str, Any] | None:
    state = sync_state.normalize_sync_state(existing_sync_state or {})
    peer = state.get("peers", {}).get(peer_id)
    return peer if isinstance(peer, dict) else None


def _peer_has_prior_sync_artifacts(existing_sync_state: dict[str, Any] | None, peer_id: str) -> bool:
    peer = _peer_sync_blob(existing_sync_state, peer_id)
    if not peer:
        return False
    if peer.get("record_hashes"):
        return True
    if peer.get("record_snapshots"):
        return True
    if peer.get("last_sync_at"):
        return True
    if peer.get("applied_bundle_digests"):
        return True
    if peer.get("max_applied_export_seq") is not None:
        return True
    if peer.get("max_applied_export_epoch") is not None:
        return True
    return False


def _peer_usable_export_high_water(existing_sync_state: dict[str, Any] | None, peer_id: str) -> bool:
    state = existing_sync_state or {}
    if sync_state.peer_max_applied_export_seq(state, peer_id) is not None:
        return True
    return _peer_legacy_export_epoch_high_water(state, peer_id) is not None


def _peer_import_fail_safe_stale(existing_sync_state: dict[str, Any] | None, peer_id: str) -> bool:
    """Damaged peer: sync history present but no comparable high-water mark."""
    return _peer_has_prior_sync_artifacts(existing_sync_state, peer_id) and not _peer_usable_export_high_water(
        existing_sync_state, peer_id
    )


def _peer_legacy_export_epoch_high_water(
    existing_sync_state: dict[str, Any] | None,
    peer_id: str,
) -> int | None:
    state = existing_sync_state or {}
    max_epoch = sync_state.peer_max_applied_export_epoch(state, peer_id)
    if max_epoch is not None:
        return max_epoch
    last_sync_at = sync_state.peer_last_sync_at(state, peer_id)
    if not last_sync_at:
        return None
    return bundle_export_epoch_seconds({"exported_at": last_sync_at})


def _peer_bundle_import_is_stale(
    incoming_bundle: dict[str, Any],
    *,
    existing_sync_state: dict[str, Any] | None,
    peer_id: str,
) -> tuple[bool, MergeResult | None]:
    """True when incoming export order is at or below the peer high-water mark."""
    incoming_seq = bundle_export_seq(incoming_bundle)
    max_seq = sync_state.peer_max_applied_export_seq(existing_sync_state or {}, peer_id)
    if incoming_seq is not None and max_seq is not None:
        return incoming_seq <= max_seq, None
    if incoming_seq is not None:
        max_epoch = _peer_legacy_export_epoch_high_water(existing_sync_state, peer_id)
        if max_epoch is None:
            if _peer_import_fail_safe_stale(existing_sync_state, peer_id):
                return True, None
            return False, None
        try:
            incoming_epoch = bundle_export_epoch_seconds(incoming_bundle)
        except OverflowError:
            return False, MergeResult(
                result="refused",
                reason="malformed_bundle",
                user_message=_INVALID_EXPORT_TIME_MSG,
            )
        if incoming_epoch is None:
            return False, MergeResult(
                result="refused",
                reason="older_bundle",
                user_message=OLDER_PEER_BUNDLE_MSG,
            )
        if incoming_epoch <= max_epoch:
            return True, None
        return False, None

    incoming_epoch = bundle_export_epoch_seconds(incoming_bundle)
    max_epoch = _peer_legacy_export_epoch_high_water(existing_sync_state, peer_id)
    if max_epoch is None:
        if _peer_import_fail_safe_stale(existing_sync_state, peer_id):
            return True, None
        return False, None
    if incoming_epoch is None:
        return False, MergeResult(
            result="refused",
            reason="older_bundle",
            user_message=OLDER_PEER_BUNDLE_MSG,
        )
    if incoming_epoch <= max_epoch:
        return True, None
    return False, None


def _peer_bundle_is_at_export_high_water(
    incoming_bundle: dict[str, Any],
    existing_sync_state: dict[str, Any] | None,
    peer_id: str,
) -> bool:
    """True when incoming matches the peer's current export seq or legacy epoch HWM."""
    state = existing_sync_state or {}
    incoming_seq = bundle_export_seq(incoming_bundle)
    max_seq = sync_state.peer_max_applied_export_seq(state, peer_id)
    if incoming_seq is not None and max_seq is not None:
        return incoming_seq == max_seq
    incoming_epoch = bundle_export_epoch_seconds(incoming_bundle)
    max_epoch = _peer_legacy_export_epoch_high_water(state, peer_id)
    if incoming_epoch is not None and max_epoch is not None:
        return incoming_epoch == max_epoch
    return False


def _peer_bundle_is_strictly_older_than_export_high_water(
    incoming_bundle: dict[str, Any],
    existing_sync_state: dict[str, Any] | None,
    peer_id: str,
) -> bool:
    state = existing_sync_state or {}
    incoming_seq = bundle_export_seq(incoming_bundle)
    max_seq = sync_state.peer_max_applied_export_seq(state, peer_id)
    if incoming_seq is not None and max_seq is not None:
        return incoming_seq < max_seq
    incoming_epoch = bundle_export_epoch_seconds(incoming_bundle)
    max_epoch = _peer_legacy_export_epoch_high_water(state, peer_id)
    if incoming_epoch is not None and max_epoch is not None:
        return incoming_epoch < max_epoch
    return False


def _peer_bundle_import_gate(
    incoming_bundle: dict[str, Any],
    *,
    existing_sync_state: dict[str, Any] | None,
    incoming_hashes: dict[str, str],
    last_incoming_hashes: dict[str, str],
) -> tuple[bool, MergeResult | None]:
    """Return (stale_peer_review, refusal). Allow path when (False, None)."""
    peer_id = str(incoming_bundle.get("exporter_device_id") or "").strip()
    if not peer_id:
        return False, None
    stale, refusal = _peer_bundle_import_is_stale(
        incoming_bundle, existing_sync_state=existing_sync_state, peer_id=peer_id
    )
    if refusal is not None:
        return False, refusal
    if not stale:
        return False, None
    digest = bundle_digest(incoming_bundle)
    seen = sync_state.peer_applied_bundle_digests(existing_sync_state or {}, peer_id)
    at_hwm = _peer_bundle_is_at_export_high_water(incoming_bundle, existing_sync_state, peer_id)
    if at_hwm and digest in seen:
        return False, None
    if digest in seen and _peer_bundle_is_strictly_older_than_export_high_water(
        incoming_bundle, existing_sync_state, peer_id
    ):
        return False, MergeResult(
            result="refused",
            reason="older_bundle",
            user_message=OLDER_PEER_BUNDLE_MSG,
        )
    return True, None


def incoming_record_hashes(bundle: dict[str, Any]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for date, cats in _incoming_day_map(bundle).items():
        for category, entry in cats.items():
            key = sync_hash.day_entry_record_key(date, category)
            hashes[key] = sync_hash.hash_day_entry(date, category, entry)
    for todo_id, item in _incoming_todo_map(bundle).items():
        key = sync_hash.todo_record_key(todo_id)
        hashes[key] = sync_hash.hash_todo_item(item)
    for sid, row in _incoming_workout_session_map(bundle).items():
        hashes[sync_hash.session_record_key(sid)] = sync_hash.hash_workout_session(row)
    for sid, row in _incoming_workout_set_map(bundle).items():
        hashes[sync_hash.set_record_key(sid)] = sync_hash.hash_workout_set(row)
    for eid, row in _incoming_custom_exercise_map(bundle).items():
        hashes[sync_hash.exercise_record_key(eid)] = sync_hash.hash_exercise(row)
    return hashes


def _incoming_workout_session_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in bundle.get("workout_sessions") or []:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("id") or "")
        if sid:
            out[sid] = dict(row)
    return out


def _incoming_workout_set_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in bundle.get("workout_sets") or []:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("id") or "")
        if sid:
            out[sid] = dict(row)
    return out


def _incoming_custom_exercise_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    from sync_workout_store import is_custom_sync_exercise

    out: dict[str, dict[str, Any]] = {}
    for row in bundle.get("exercises") or []:
        if not isinstance(row, dict):
            continue
        eid = str(row.get("id") or "")
        if eid and is_custom_sync_exercise(row):
            out[eid] = dict(row)
    return out


def _incoming_todo_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in bundle.get("todos") or []:
        if not isinstance(row, dict):
            continue
        tid = str(row.get("id") or "")
        if not tid:
            continue
        normalized = todos_mod.normalize_todos({"items": [row]})
        items = normalized.get("items") or []
        if items:
            out[tid] = dict(items[0])
    return out


def merge_notes_three_way(
    base_notes: str,
    local_notes: str,
    incoming_notes: str,
) -> tuple[str, bool]:
    """Line-based notes merge. Returns (merged_text, needs_keep_both_conflict)."""
    base_lines = _split_notes(base_notes)
    local_lines = _split_notes(local_notes)
    incoming_lines = _split_notes(incoming_notes)
    if local_notes == incoming_notes:
        return local_notes, False
    if local_notes == base_notes:
        return incoming_notes, False
    if incoming_notes == base_notes:
        return local_notes, False

    merged: list[str] = []
    conflict = False
    for i, base_line in enumerate(base_lines):
        ll = local_lines[i] if i < len(local_lines) else None
        il = incoming_lines[i] if i < len(incoming_lines) else None
        if ll == base_line and il == base_line:
            merged.append(base_line)
        elif ll == base_line and il != base_line:
            if il is not None:
                merged.append(il)
        elif il == base_line and ll != base_line:
            if ll is not None:
                merged.append(ll)
        elif ll == il and ll is not None:
            merged.append(ll)
        elif ll == base_line and il is None:
            continue
        elif il == base_line and ll is None:
            continue
        elif ll is None and il is None:
            continue
        else:
            conflict = True

    base_set = set(base_lines)
    local_only = [ln for ln in local_lines if ln not in base_set]
    incoming_only = [ln for ln in incoming_lines if ln not in base_set]
    new_lines = sorted(set(local_only) | set(incoming_only), key=lambda s: s.encode("utf-8"))
    merged.extend(new_lines)
    return _join_notes(merged), conflict


def _make_day_conflict_item(
    record_key: str,
    date: str,
    category: str,
    local_entry: dict[str, Any],
    incoming_entry: dict[str, Any],
    *,
    local_label: str,
    incoming_label: str,
) -> dict[str, Any]:
    local_canon = sync_hash.canonical_day_entry(date, category, local_entry)
    incoming_canon = sync_hash.canonical_day_entry(date, category, incoming_entry)
    local_hash = sync_hash.content_hash(local_canon)
    incoming_hash = sync_hash.content_hash(incoming_canon)
    return {
        "conflict_id": _conflict_id(local_hash, incoming_hash),
        "record_key": record_key,
        "kind": "day_entry",
        "status": "needs_review",
        "chosen_rating": None,
        "versions": [
            {"source": local_label, "content_hash": local_hash, "payload": local_canon},
            {"source": incoming_label, "content_hash": incoming_hash, "payload": incoming_canon},
        ],
    }


def _rating_or_structure_disagreement(
    local_entry: dict[str, Any],
    incoming_entry: dict[str, Any],
) -> bool:
    for key in ("rating", "checklist", "metrics"):
        if local_entry.get(key) != incoming_entry.get(key):
            return True
    return False


def _merge_day_entry_record(
    date: str,
    category: str,
    local_entry: dict[str, Any],
    incoming_entry: dict[str, Any],
    base_canon: dict[str, Any] | None,
    *,
    local_label: str,
    incoming_label: str,
    last_incoming_hash: str | None = None,
    stale_peer_bundle: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    record_key = sync_hash.day_entry_record_key(date, category)
    local_hash = sync_hash.hash_day_entry(date, category, local_entry)
    incoming_hash = sync_hash.hash_day_entry(date, category, incoming_entry)
    base_hash = (
        sync_hash.content_hash(base_canon)
        if base_canon
        else None
    )

    if base_hash and local_hash == base_hash and incoming_hash == base_hash:
        return copy.deepcopy(local_entry), None
    if (
        base_hash
        and local_hash == base_hash
        and last_incoming_hash
        and last_incoming_hash == incoming_hash
    ):
        return copy.deepcopy(local_entry), None
    if base_hash and local_hash == base_hash:
        if stale_peer_bundle and incoming_hash != local_hash:
            conflict_item = _make_day_conflict_item(
                record_key,
                date,
                category,
                local_entry,
                incoming_entry,
                local_label=local_label,
                incoming_label=incoming_label,
            )
            return copy.deepcopy(local_entry), conflict_item
        return copy.deepcopy(incoming_entry), None
    if base_hash and incoming_hash == base_hash:
        return copy.deepcopy(local_entry), None
    if not base_hash and local_hash == incoming_hash:
        return copy.deepcopy(local_entry), None

    base_notes = (base_canon or {}).get("notes", "") if base_canon else ""
    base_note_lines = _split_notes(str(base_notes))
    local_note_lines = _split_notes(str(local_entry.get("notes") or ""))
    incoming_note_lines = _split_notes(str(incoming_entry.get("notes") or ""))
    append_only = (
        len(base_note_lines) > 0
        and len(local_note_lines) >= len(base_note_lines)
        and len(incoming_note_lines) >= len(base_note_lines)
        and local_note_lines[: len(base_note_lines)] == base_note_lines
        and incoming_note_lines[: len(base_note_lines)] == base_note_lines
    )
    merged_notes, notes_conflict = merge_notes_three_way(
        str(base_notes),
        str(local_entry.get("notes") or ""),
        str(incoming_entry.get("notes") or ""),
    )
    if (
        base_hash
        and not append_only
        and local_note_lines != base_note_lines
        and incoming_note_lines != base_note_lines
    ):
        notes_conflict = True
    structure_conflict = _rating_or_structure_disagreement(local_entry, incoming_entry)
    if notes_conflict or structure_conflict or (not base_hash and local_hash != incoming_hash):
        conflict_item = _make_day_conflict_item(
            record_key,
            date,
            category,
            local_entry,
            incoming_entry,
            local_label=local_label,
            incoming_label=incoming_label,
        )
        return copy.deepcopy(local_entry), conflict_item

    merged = copy.deepcopy(local_entry)
    merged["notes"] = merged_notes
    return merged, None


def _merge_todo_record(
    todo_id: str,
    local_item: dict[str, Any] | None,
    incoming_item: dict[str, Any] | None,
    base_hash: str | None,
    *,
    local_label: str,
    incoming_label: str,
    last_incoming_hash: str | None = None,
    stale_peer_bundle: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    local_hash = sync_hash.hash_todo_item(local_item) if local_item else None
    incoming_hash = sync_hash.hash_todo_item(incoming_item) if incoming_item else None

    if local_item is None and incoming_item is not None:
        if stale_peer_bundle:
            record_key = sync_hash.todo_record_key(todo_id)
            conflict_item = {
                "conflict_id": _conflict_id("", incoming_hash or ""),
                "record_key": record_key,
                "kind": "todo",
                "status": "needs_review",
                "chosen_rating": None,
                "versions": [
                    {
                        "source": local_label,
                        "content_hash": "",
                        "payload": {},
                    },
                    {
                        "source": incoming_label,
                        "content_hash": incoming_hash,
                        "payload": sync_hash.canonical_todo_item(incoming_item),
                    },
                ],
            }
            return None, conflict_item
        return copy.deepcopy(incoming_item), None
    if incoming_item is None and local_item is not None:
        return copy.deepcopy(local_item), None
    if local_item is None and incoming_item is None:
        return None, None

    if base_hash and local_hash == base_hash and incoming_hash == base_hash:
        return copy.deepcopy(local_item), None
    if (
        base_hash
        and local_hash == base_hash
        and last_incoming_hash
        and last_incoming_hash == incoming_hash
    ):
        return copy.deepcopy(local_item), None
    if base_hash and local_hash == base_hash:
        if stale_peer_bundle and incoming_hash != local_hash:
            record_key = sync_hash.todo_record_key(todo_id)
            conflict_item = {
                "conflict_id": _conflict_id(local_hash or "", incoming_hash or ""),
                "record_key": record_key,
                "kind": "todo",
                "status": "needs_review",
                "chosen_rating": None,
                "versions": [
                    {
                        "source": local_label,
                        "content_hash": local_hash,
                        "payload": sync_hash.canonical_todo_item(local_item),
                    },
                    {
                        "source": incoming_label,
                        "content_hash": incoming_hash,
                        "payload": sync_hash.canonical_todo_item(incoming_item),
                    },
                ],
            }
            return copy.deepcopy(local_item), conflict_item
        return copy.deepcopy(incoming_item), None
    if base_hash and incoming_hash == base_hash:
        return copy.deepcopy(local_item), None
    if not base_hash and local_hash == incoming_hash:
        return copy.deepcopy(local_item), None

    record_key = sync_hash.todo_record_key(todo_id)
    local_canon = sync_hash.canonical_todo_item(local_item)
    incoming_canon = sync_hash.canonical_todo_item(incoming_item)
    conflict_item = {
        "conflict_id": _conflict_id(local_hash or "", incoming_hash or ""),
        "record_key": record_key,
        "kind": "todo",
        "status": "needs_review",
        "chosen_rating": None,
        "versions": [
            {"source": local_label, "content_hash": local_hash, "payload": local_canon},
            {"source": incoming_label, "content_hash": incoming_hash, "payload": incoming_canon},
        ],
    }
    return copy.deepcopy(local_item), conflict_item


def _make_scalar_conflict_item(
    *,
    record_key: str,
    kind: str,
    local_canon: dict[str, Any],
    incoming_canon: dict[str, Any],
    local_hash: str,
    incoming_hash: str,
    local_label: str,
    incoming_label: str,
) -> dict[str, Any]:
    return {
        "conflict_id": _conflict_id(local_hash, incoming_hash),
        "record_key": record_key,
        "kind": kind,
        "status": "needs_review",
        "chosen_rating": None,
        "versions": [
            {"source": local_label, "content_hash": local_hash, "payload": local_canon},
            {"source": incoming_label, "content_hash": incoming_hash, "payload": incoming_canon},
        ],
    }


def _merge_scalar_record(
    record_key: str,
    kind: str,
    local_item: dict[str, Any] | None,
    incoming_item: dict[str, Any] | None,
    *,
    base_hash: str | None,
    hash_local: Any,
    hash_incoming: Any,
    canon_local: Any,
    canon_incoming: Any,
    local_label: str,
    incoming_label: str,
    last_incoming_hash: str | None = None,
    stale_peer_bundle: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    local_hash = hash_local(local_item) if local_item else None
    incoming_hash = hash_incoming(incoming_item) if incoming_item else None

    if local_item is None and incoming_item is not None:
        if stale_peer_bundle:
            conflict_item = _make_scalar_conflict_item(
                record_key=record_key,
                kind=kind,
                local_canon={},
                incoming_canon=canon_incoming(incoming_item),
                local_hash="",
                incoming_hash=incoming_hash or "",
                local_label=local_label,
                incoming_label=incoming_label,
            )
            return None, conflict_item
        return copy.deepcopy(incoming_item), None
    if incoming_item is None and local_item is not None:
        return copy.deepcopy(local_item), None
    if local_item is None and incoming_item is None:
        return None, None

    if base_hash and local_hash == base_hash and incoming_hash == base_hash:
        return copy.deepcopy(local_item), None
    if (
        base_hash
        and local_hash == base_hash
        and last_incoming_hash
        and last_incoming_hash == incoming_hash
    ):
        return copy.deepcopy(local_item), None
    if base_hash and local_hash == base_hash:
        if stale_peer_bundle and incoming_hash != local_hash:
            conflict_item = _make_scalar_conflict_item(
                record_key=record_key,
                kind=kind,
                local_canon=canon_local(local_item),
                incoming_canon=canon_incoming(incoming_item),
                local_hash=local_hash or "",
                incoming_hash=incoming_hash or "",
                local_label=local_label,
                incoming_label=incoming_label,
            )
            return copy.deepcopy(local_item), conflict_item
        return copy.deepcopy(incoming_item), None
    if base_hash and incoming_hash == base_hash:
        return copy.deepcopy(local_item), None
    if not base_hash and local_hash == incoming_hash:
        return copy.deepcopy(local_item), None

    if local_hash != incoming_hash:
        conflict_item = _make_scalar_conflict_item(
            record_key=record_key,
            kind=kind,
            local_canon=canon_local(local_item),
            incoming_canon=canon_incoming(incoming_item),
            local_hash=local_hash or "",
            incoming_hash=incoming_hash or "",
            local_label=local_label,
            incoming_label=incoming_label,
        )
        return copy.deepcopy(local_item), conflict_item
    return copy.deepcopy(local_item), None


def _validate_merged_set_exercise_refs(
    merged_sets: dict[str, dict[str, Any]],
    merged_exercises: dict[str, dict[str, Any]],
    *,
    seed_exercise_ids: set[str] | None = None,
) -> None:
    seeds = seed_exercise_ids or set()
    custom_ids = set(merged_exercises)
    for row in merged_sets.values():
        eid = str(row.get("exercise_id") or "")
        if not eid:
            raise SyncMergeRefused(
                "malformed_bundle",
                "Sync bundle has a workout set without an exercise reference.",
            )
        if eid not in custom_ids and eid not in seeds:
            raise SyncMergeRefused(
                "missing_exercise_reference",
                "Sync bundle references an exercise that is not available on this device.",
            )


def _prune_orphan_workout_sets(
    merged_sessions: dict[str, dict[str, Any]],
    merged_sets: dict[str, dict[str, Any]],
    base_record_hashes: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Drop only base-matching sets left without a parent session after session delete."""
    session_ids = set(merged_sessions)
    hashes = base_record_hashes or {}
    kept: dict[str, dict[str, Any]] = {}
    for set_id, row in merged_sets.items():
        sid = str(row.get("session_id") or "")
        if sid in session_ids:
            kept[set_id] = row
            continue
        base_hash = hashes.get(f"set:{set_id}")
        if base_hash and sync_hash.hash_workout_set(row) == base_hash:
            continue
        kept[set_id] = row
    return kept


def _validate_merged_workout_consistency(
    merged_sessions: dict[str, dict[str, Any]],
    merged_sets: dict[str, dict[str, Any]],
    merged_exercises: dict[str, dict[str, Any]],
    *,
    seed_exercise_ids: set[str] | None = None,
) -> None:
    _validate_merged_set_exercise_refs(
        merged_sets,
        merged_exercises,
        seed_exercise_ids=seed_exercise_ids,
    )


def _restore_base_sets_for_incoming_restored_sessions(
    merged_sessions: dict[str, dict[str, Any]],
    merged_sets: dict[str, dict[str, Any]],
    base_hashes: dict[str, str],
    snapshots: dict[str, dict[str, Any]],
    incoming_restored_session_ids: set[str],
) -> None:
    """Reattach base-matching sets when both peers dropped them but incoming restored the session."""
    if not incoming_restored_session_ids or not snapshots:
        return
    for record_key, base_hash in base_hashes.items():
        if not record_key.startswith("set:"):
            continue
        set_id = record_key.split(":", 1)[1]
        if set_id in merged_sets:
            continue
        snap = snapshots.get(record_key)
        if not isinstance(snap, dict):
            continue
        sid = str(snap.get("session_id") or "")
        if sid not in incoming_restored_session_ids or sid not in merged_sessions:
            continue
        if sync_hash.hash_workout_set(snap) != base_hash:
            continue
        merged_sets[set_id] = copy.deepcopy(snap)


def _retain_exercises_referenced_by_sets(
    merged_sets: dict[str, dict[str, Any]],
    merged_exercises: dict[str, dict[str, Any]],
    *,
    local_exercises: dict[str, dict[str, Any]],
    incoming_exercises: dict[str, dict[str, Any]],
) -> None:
    for row in merged_sets.values():
        eid = str(row.get("exercise_id") or "")
        if not eid or eid in merged_exercises:
            continue
        if eid in local_exercises:
            merged_exercises[eid] = copy.deepcopy(local_exercises[eid])
        elif eid in incoming_exercises:
            merged_exercises[eid] = copy.deepcopy(incoming_exercises[eid])


def _drop_sets_with_missing_parent_session(
    merged_sessions: dict[str, dict[str, Any]],
    merged_sets: dict[str, dict[str, Any]],
    *,
    local_sets: dict[str, dict[str, Any]],
    incoming_sets: dict[str, dict[str, Any]],
    new_conflicts: list[dict[str, Any]],
    local_label: str,
    incoming_label: str,
) -> None:
    """Edited sets whose parent session was removed become conflicts, not whole-bundle refuse."""
    session_ids = set(merged_sessions)
    for set_id in sorted(list(merged_sets)):
        row = merged_sets[set_id]
        sid = str(row.get("session_id") or "")
        if sid and sid in session_ids:
            continue
        record_key = sync_hash.set_record_key(set_id)
        local_item = local_sets.get(set_id) or row
        incoming_item = incoming_sets.get(set_id)
        local_hash = sync_hash.hash_workout_set(local_item) if local_item else ""
        incoming_hash = (
            sync_hash.hash_workout_set(incoming_item) if incoming_item else ""
        )
        new_conflicts.append(
            _make_scalar_conflict_item(
                record_key=record_key,
                kind="workout_set",
                local_canon=sync_hash.canonical_workout_set(local_item),
                incoming_canon=sync_hash.canonical_workout_set(incoming_item or {}),
                local_hash=local_hash,
                incoming_hash=incoming_hash,
                local_label=local_label,
                incoming_label=incoming_label,
            )
        )
        merged_sets.pop(set_id, None)


def merge_sync_bundle(
    local: dict[str, Any],
    base_record_hashes: dict[str, str],
    base_record_snapshots: dict[str, dict[str, Any]] | None,
    incoming_bundle: dict[str, Any],
    *,
    existing_sync_state: dict[str, Any] | None = None,
    existing_sync_conflicts: dict[str, Any] | None = None,
    local_label: str = LOCAL_SOURCE_LABEL,
    incoming_label: str = INCOMING_SOURCE_LABEL,
    last_incoming_record_hashes: dict[str, str] | None = None,
    seed_exercise_ids: set[str] | None = None,
) -> MergeResult:
    try:
        validate_incoming_bundle(incoming_bundle)
    except SyncMergeRefused as exc:
        return MergeResult(
            result="refused",
            reason=exc.reason,
            user_message=exc.user_message,
        )

    peer_id = str(incoming_bundle.get("exporter_device_id") or "").strip()
    from sync_workout_store import sync_view_session_maps

    local_entries = _deep_copy_entries(local.get("entries"))
    local_todos = _deep_copy_todos(local.get("todos"))
    local_sessions, local_sets, local_exercises = sync_view_session_maps(local)
    local_sessions = {k: copy.deepcopy(v) for k, v in local_sessions.items()}
    local_sets = {k: copy.deepcopy(v) for k, v in local_sets.items()}
    local_exercises = {k: copy.deepcopy(v) for k, v in local_exercises.items()}
    incoming_days = _incoming_day_map(incoming_bundle)
    incoming_todos = _incoming_todo_map(incoming_bundle)
    incoming_sessions = _incoming_workout_session_map(incoming_bundle)
    incoming_sets = _incoming_workout_set_map(incoming_bundle)
    incoming_exercises = _incoming_custom_exercise_map(incoming_bundle)
    base_hashes = {k: v.lower() for k, v in (base_record_hashes or {}).items()}
    snapshots = dict(base_record_snapshots or {})
    if base_hashes and not snapshots:
        base_hashes = {}
        snapshots = {}

    incoming_hashes = incoming_record_hashes(incoming_bundle)
    last_incoming_hashes = {
        k: v.lower() for k, v in (last_incoming_record_hashes or {}).items()
    }
    if not last_incoming_hashes and existing_sync_state and peer_id:
        last_incoming_hashes = sync_state.peer_last_incoming_hashes(existing_sync_state, peer_id)

    last_inc_norm = _normalized_hash_map(last_incoming_hashes)
    incoming_norm = _normalized_hash_map(incoming_hashes)
    if last_inc_norm and incoming_norm == last_inc_norm:
        state_in = existing_sync_state or sync_state.empty_sync_state()
        noop_state = sync_state.with_peer_hashes(
            state_in,
            peer_id,
            sync_state.peer_hashes(state_in, peer_id),
            record_snapshots=sync_state.peer_snapshots(state_in, peer_id) or None,
            last_incoming_record_hashes=incoming_norm,
            last_sync_at=canonical_exported_at_iso(incoming_bundle),
            applied_bundle_digest=bundle_digest(incoming_bundle),
            applied_export_seq=bundle_export_seq(incoming_bundle),
            applied_export_epoch=bundle_export_epoch_seconds(incoming_bundle),
        )
        return MergeResult(
            result="merged",
            entries=local_entries,
            todos=local_todos,
            workout_sessions=local_sessions,
            workout_sets=local_sets,
            exercises=local_exercises,
            sync_conflicts=copy.deepcopy(existing_sync_conflicts or sync_state.empty_sync_conflicts()),
            sync_state=noop_state,
            sync_conflicts_new=0,
            noop=True,
        )

    stale_peer_bundle, import_refused = _peer_bundle_import_gate(
        incoming_bundle,
        existing_sync_state=existing_sync_state,
        incoming_hashes=incoming_hashes,
        last_incoming_hashes=last_incoming_hashes,
    )
    if import_refused is not None:
        return import_refused

    if _bundle_is_empty(incoming_bundle):
        return MergeResult(
            result="merged",
            entries=local_entries,
            todos=local_todos,
            workout_sessions=local_sessions,
            workout_sets=local_sets,
            exercises=local_exercises,
            sync_conflicts=copy.deepcopy(existing_sync_conflicts or sync_state.empty_sync_conflicts()),
            sync_state=copy.deepcopy(existing_sync_state or sync_state.empty_sync_state()),
            sync_conflicts_new=0,
            noop=True,
        )

    new_conflicts: list[dict[str, Any]] = []
    merged_entries = _deep_copy_entries(local_entries)
    merged_todos_items: dict[str, dict[str, Any]] = {
        str(it["id"]): dict(it) for it in todos_mod.list_items(local_todos)
    }

    all_day_keys: set[tuple[str, str]] = set()
    for date, cats in local_entries.items():
        if isinstance(cats, dict):
            for cat in cats:
                all_day_keys.add((str(date), str(cat)))
    for date, cats in incoming_days.items():
        for cat in cats:
            all_day_keys.add((str(date), str(cat)))
    for key in base_hashes:
        if sync_state.is_day_entry_record_key(key):
            _, date, category = key.split(":", 2)
            all_day_keys.add((date, category))

    for date, category in sorted(all_day_keys):
        record_key = sync_hash.day_entry_record_key(date, category)
        local_entry = (local_entries.get(date) or {}).get(category)
        incoming_entry = (incoming_days.get(date) or {}).get(category)
        base_canon = snapshots.get(record_key)
        base_hash = base_hashes.get(record_key)

        if local_entry is None and incoming_entry is None:
            continue
        if local_entry is None and incoming_entry is not None:
            if stale_peer_bundle:
                placeholder = {"rating": 0, "checklist": {}, "metrics": {}, "notes": ""}
                new_conflicts.append(
                    _make_day_conflict_item(
                        record_key,
                        date,
                        category,
                        placeholder,
                        incoming_entry,
                        local_label=local_label,
                        incoming_label=incoming_label,
                    )
                )
            else:
                merged_entries.setdefault(date, {})[category] = copy.deepcopy(incoming_entry)
            continue
        if incoming_entry is None and local_entry is not None:
            continue

        merged_entry, conflict = _merge_day_entry_record(
            date,
            category,
            local_entry,
            incoming_entry,
            base_canon,
            local_label=local_label,
            incoming_label=incoming_label,
            last_incoming_hash=last_incoming_hashes.get(record_key),
            stale_peer_bundle=stale_peer_bundle,
        )
        merged_entries.setdefault(date, {})[category] = merged_entry
        if conflict:
            new_conflicts.append(conflict)

    local_todo_map = {str(it["id"]): dict(it) for it in todos_mod.list_items(local_todos)}
    all_todo_ids: set[str] = set(local_todo_map) | set(incoming_todos) | {
        k.split(":", 1)[1] for k in base_hashes if k.startswith("todo:")
    }

    for todo_id in sorted(all_todo_ids):
        record_key = sync_hash.todo_record_key(todo_id)
        base_hash = base_hashes.get(record_key)
        local_item = local_todo_map.get(todo_id)
        incoming_item = incoming_todos.get(todo_id)
        in_base = base_hash is not None
        local_matches_base = base_hash is not None and local_item and sync_hash.hash_todo_item(local_item) == base_hash
        incoming_matches_base = (
            base_hash is not None and incoming_item and sync_hash.hash_todo_item(incoming_item) == base_hash
        )

        if in_base and incoming_item is None and local_item is not None:
            if local_matches_base:
                if stale_peer_bundle:
                    merged_todos_items[todo_id] = copy.deepcopy(local_item)
                else:
                    merged_todos_items.pop(todo_id, None)
            else:
                merged_todos_items[todo_id] = copy.deepcopy(local_item)
            continue
        if in_base and local_item is None and incoming_item is not None:
            if incoming_matches_base:
                continue
            if stale_peer_bundle:
                continue
            merged_todos_items[todo_id] = copy.deepcopy(incoming_item)
            continue

        merged_item, conflict = _merge_todo_record(
            todo_id,
            local_item,
            incoming_item,
            base_hash,
            local_label=local_label,
            incoming_label=incoming_label,
            last_incoming_hash=last_incoming_hashes.get(record_key),
            stale_peer_bundle=stale_peer_bundle,
        )
        if merged_item is None:
            merged_todos_items.pop(todo_id, None)
        else:
            merged_todos_items[todo_id] = merged_item
        if conflict:
            new_conflicts.append(conflict)

    merged_todos = {"items": list(merged_todos_items.values())}

    merged_sessions = {k: copy.deepcopy(v) for k, v in local_sessions.items()}
    merged_sets = {k: copy.deepcopy(v) for k, v in local_sets.items()}
    merged_exercises = {k: copy.deepcopy(v) for k, v in local_exercises.items()}

    session_ids_for_restore: set[str] = set(local_sessions) | set(incoming_sessions) | {
        k.split(":", 1)[1] for k in base_hashes if k.startswith("session:")
    }
    incoming_restored_session_ids: set[str] = set()
    for session_id in session_ids_for_restore:
        record_key = f"session:{session_id}"
        base_hash = base_hashes.get(record_key)
        if base_hash is None:
            continue
        local_item = local_sessions.get(session_id)
        incoming_item = incoming_sessions.get(session_id)
        if local_item is not None or incoming_item is None:
            continue
        if incoming_item and sync_hash.hash_workout_session(incoming_item) != base_hash:
            incoming_restored_session_ids.add(session_id)

    def _merge_id_map(
        kind: str,
        record_prefix: str,
        local_map: dict[str, dict[str, Any]],
        incoming_map: dict[str, dict[str, Any]],
        target_map: dict[str, dict[str, Any]],
        hash_fn: Any,
        canon_fn: Any,
        *,
        parent_session_map: dict[str, dict[str, Any]] | None = None,
        incoming_parent_map: dict[str, dict[str, Any]] | None = None,
        incoming_restored_session_ids: set[str] | None = None,
    ) -> None:
        all_ids: set[str] = set(local_map) | set(incoming_map) | {
            k.split(":", 1)[1]
            for k in base_hashes
            if k.startswith(f"{record_prefix}:")
        }
        for record_id in sorted(all_ids):
            record_key = f"{record_prefix}:{record_id}"
            base_hash = base_hashes.get(record_key)
            local_item = local_map.get(record_id)
            incoming_item = incoming_map.get(record_id)
            in_base = base_hash is not None
            local_matches_base = (
                base_hash is not None
                and local_item
                and hash_fn(local_item) == base_hash
            )
            incoming_matches_base = (
                base_hash is not None
                and incoming_item
                and hash_fn(incoming_item) == base_hash
            )
            if in_base and incoming_item is None and local_item is not None:
                if local_matches_base:
                    if stale_peer_bundle:
                        target_map[record_id] = copy.deepcopy(local_item)
                        continue
                    if parent_session_map is not None and incoming_parent_map is not None:
                        sid = str(local_item.get("session_id") or "")
                        if (
                            sid
                            and sid in parent_session_map
                            and sid not in incoming_parent_map
                        ):
                            continue
                        if (
                            sid
                            and incoming_restored_session_ids
                            and sid in incoming_restored_session_ids
                        ):
                            continue
                    target_map.pop(record_id, None)
                else:
                    target_map[record_id] = copy.deepcopy(local_item)
                continue
            if in_base and local_item is None and incoming_item is not None:
                if incoming_matches_base:
                    if (
                        record_prefix == "set"
                        and incoming_restored_session_ids
                        and str(incoming_item.get("session_id") or "")
                        in incoming_restored_session_ids
                    ):
                        target_map[record_id] = copy.deepcopy(incoming_item)
                    continue
                if stale_peer_bundle:
                    merged_item, conflict = _merge_scalar_record(
                        record_key,
                        kind,
                        None,
                        incoming_item,
                        base_hash=base_hash,
                        hash_local=hash_fn,
                        hash_incoming=hash_fn,
                        canon_local=canon_fn,
                        canon_incoming=canon_fn,
                        local_label=local_label,
                        incoming_label=incoming_label,
                        last_incoming_hash=last_incoming_hashes.get(record_key),
                        stale_peer_bundle=True,
                    )
                    if merged_item is None:
                        target_map.pop(record_id, None)
                    else:
                        target_map[record_id] = merged_item
                    if conflict:
                        new_conflicts.append(conflict)
                else:
                    target_map[record_id] = copy.deepcopy(incoming_item)
                continue
            merged_item, conflict = _merge_scalar_record(
                record_key,
                kind,
                local_item,
                incoming_item,
                base_hash=base_hash,
                hash_local=hash_fn,
                hash_incoming=hash_fn,
                canon_local=canon_fn,
                canon_incoming=canon_fn,
                local_label=local_label,
                incoming_label=incoming_label,
                last_incoming_hash=last_incoming_hashes.get(record_key),
                stale_peer_bundle=stale_peer_bundle,
            )
            if merged_item is None:
                target_map.pop(record_id, None)
            else:
                target_map[record_id] = merged_item
            if conflict:
                new_conflicts.append(conflict)

    _merge_id_map(
        "workout_session",
        "session",
        local_sessions,
        incoming_sessions,
        merged_sessions,
        sync_hash.hash_workout_session,
        sync_hash.canonical_workout_session,
    )
    _merge_id_map(
        "workout_set",
        "set",
        local_sets,
        incoming_sets,
        merged_sets,
        sync_hash.hash_workout_set,
        sync_hash.canonical_workout_set,
        parent_session_map=merged_sessions,
        incoming_parent_map=incoming_sessions,
        incoming_restored_session_ids=incoming_restored_session_ids,
    )
    _merge_id_map(
        "exercise",
        "exercise",
        local_exercises,
        incoming_exercises,
        merged_exercises,
        sync_hash.hash_exercise,
        sync_hash.canonical_exercise,
    )

    _restore_base_sets_for_incoming_restored_sessions(
        merged_sessions,
        merged_sets,
        base_hashes,
        snapshots,
        incoming_restored_session_ids,
    )

    merged_sets = _prune_orphan_workout_sets(
        merged_sessions,
        merged_sets,
        base_hashes,
    )
    _drop_sets_with_missing_parent_session(
        merged_sessions,
        merged_sets,
        local_sets=local_sets,
        incoming_sets=incoming_sets,
        new_conflicts=new_conflicts,
        local_label=local_label,
        incoming_label=incoming_label,
    )
    _retain_exercises_referenced_by_sets(
        merged_sets,
        merged_exercises,
        local_exercises=local_exercises,
        incoming_exercises=incoming_exercises,
    )

    try:
        _validate_merged_workout_consistency(
            merged_sessions,
            merged_sets,
            merged_exercises,
            seed_exercise_ids=seed_exercise_ids,
        )
    except SyncMergeRefused as exc:
        return MergeResult(
            result="refused",
            reason=exc.reason,
            user_message=exc.user_message,
        )

    prior = sync_state.normalize_sync_conflicts(existing_sync_conflicts)
    prior_ids = {str(it.get("conflict_id")) for it in prior.get("items", []) if isinstance(it, dict)}
    added = [c for c in new_conflicts if str(c.get("conflict_id")) not in prior_ids]
    stamp_incoming_peer_metadata_on_conflicts(
        added,
        incoming_bundle,
        stale_peer_bundle=stale_peer_bundle,
    )
    all_items = list(prior.get("items", [])) + added
    merged_conflicts = {"items": all_items}

    merged_hashes = {
        **sync_state.build_day_entry_hash_map(merged_entries),
        **sync_state.build_todo_hash_map(merged_todos),
        **sync_state.build_workout_session_hash_map(merged_sessions),
        **sync_state.build_workout_set_hash_map(merged_sets),
        **sync_state.build_custom_exercise_hash_map(merged_exercises),
    }
    merged_snapshots = sync_state.build_record_snapshots_from_merge_state(
        {
            "entries": merged_entries,
            "todos": merged_todos,
            "workout_sessions": merged_sessions,
            "workout_sets": merged_sets,
            "exercises": merged_exercises,
        }
    )
    state_in = existing_sync_state or sync_state.empty_sync_state()
    if stale_peer_bundle:
        prior_last_incoming = sync_state.peer_last_incoming_hashes(state_in, peer_id)
        next_state = sync_state.with_peer_hashes(
            state_in,
            peer_id,
            merged_hashes,
            record_snapshots=merged_snapshots,
            last_incoming_record_hashes=prior_last_incoming or None,
        )
    else:
        next_state = sync_state.with_peer_hashes(
            state_in,
            peer_id,
            merged_hashes,
            record_snapshots=merged_snapshots,
            last_incoming_record_hashes=incoming_hashes,
            last_sync_at=canonical_exported_at_iso(incoming_bundle),
            applied_bundle_digest=bundle_digest(incoming_bundle),
            applied_export_seq=bundle_export_seq(incoming_bundle),
            applied_export_epoch=bundle_export_epoch_seconds(incoming_bundle),
        )

    noop = (
        merged_entries == local_entries
        and todos_mod.normalize_todos(merged_todos) == todos_mod.normalize_todos(local_todos)
        and merged_sessions == local_sessions
        and merged_sets == local_sets
        and merged_exercises == local_exercises
        and not added
    )

    return MergeResult(
        result="merged",
        entries=merged_entries,
        todos=merged_todos,
        workout_sessions=merged_sessions,
        workout_sets=merged_sets,
        exercises=merged_exercises,
        sync_conflicts=merged_conflicts,
        sync_state=next_state,
        sync_conflicts_new=len(added),
        noop=noop,
        stale_peer_bundle=stale_peer_bundle,
    )


def merge_from_fixture_case(case: dict[str, Any], *, seed_exercise_ids: set[str] | None = None) -> MergeResult:
    base = case.get("base") or {}
    snapshots = sync_state.build_record_snapshots_from_merge_state(base)
    local = case.get("local") or {}
    seeds = set(seed_exercise_ids or ())
    seeds.update(str(x) for x in (case.get("seed_exercise_ids") or []))
    return merge_sync_bundle(
        local,
        case.get("base_record_hashes") or {},
        snapshots,
        case.get("incoming_bundle") or {},
        seed_exercise_ids=seeds,
    )


def assert_merge_ready_for_apply(tracker: PersonalDevelopmentTracker) -> None:
    if not getattr(tracker, "_journal_load_complete", False):
        raise SyncMergeRefused(
            "journal_loading",
            "Your journal is still loading. Try again in a moment.",
        )
    encrypted = bool(getattr(tracker, "settings", {}).get("encryption_enabled"))
    passphrase = getattr(tracker, "vault_passphrase", None)
    if encrypted and not (passphrase or "").strip():
        raise SyncMergeRefused(
            "vault_locked",
            "Unlock the vault before applying sync.",
        )


def apply_bundle_merge_to_tracker(
    tracker: PersonalDevelopmentTracker,
    incoming_bundle: dict[str, Any],
    *,
    confirm_record_drop: bool = False,
    repo: Any | None = None,
    incoming_sync_bytes: bytes | None = None,
) -> MergeResult:
    assert_merge_ready_for_apply(tracker)
    from fitness_ui import get_profile_repo
    from sync_workout_store import catalog_seed_exercise_ids, read_workout_sync_view

    from sync_workout_store import is_custom_sync_exercise

    fitness_repo = repo or get_profile_repo(getattr(tracker, "settings", {}).get("fitness"))
    fitness_repo.initialize()
    seed_ids = set(catalog_seed_exercise_ids())
    seed_ids.update(
        ex.id for ex in fitness_repo.list_exercises() if not is_custom_sync_exercise(ex)
    )

    if hasattr(tracker, "wait_for_save_idle"):
        if not tracker.wait_for_save_idle():
            return MergeResult(
                result="refused",
                reason="save_in_progress",
                user_message="A save is still in progress. Try sync again in a moment.",
            )

    workout_view = read_workout_sync_view(fitness_repo)

    peer_id = str(incoming_bundle.get("exporter_device_id") or "").strip()
    base_hashes = sync_state.peer_hashes(getattr(tracker, "sync_state", {}), peer_id)
    base_snapshots = sync_state.peer_snapshots(getattr(tracker, "sync_state", {}), peer_id)

    local = {
        "entries": getattr(tracker, "entries", {}),
        "todos": getattr(tracker, "todos", {}),
        **workout_view,
    }
    before_count = _count_records(local["entries"], local["todos"], workout_view)
    outcome = merge_sync_bundle(
        local,
        base_hashes,
        base_snapshots,
        incoming_bundle,
        existing_sync_state=getattr(tracker, "sync_state", {}),
        existing_sync_conflicts=getattr(tracker, "sync_conflicts", {}),
        seed_exercise_ids=seed_ids,
    )
    if outcome.result == "refused":
        return outcome

    after_view = {
        "workout_sessions": outcome.workout_sessions,
        "workout_sets": outcome.workout_sets,
        "exercises": outcome.exercises,
    }
    after_count = _count_records(outcome.entries, outcome.todos, after_view)
    if outcome.stale_peer_bundle and after_count < before_count:
        return MergeResult(
            result="refused",
            reason="older_bundle",
            user_message=OLDER_PEER_BUNDLE_MSG,
        )
    if after_count < before_count and not confirm_record_drop:
        return MergeResult(
            result="refused",
            reason="record_count_drop",
            user_message="Sync would remove records. Confirm before continuing.",
        )

    if hasattr(tracker, "cancel_pending_save"):
        tracker.cancel_pending_save()

    from sync_atomic_apply import atomic_apply_sync_merge

    return atomic_apply_sync_merge(
        tracker,
        outcome,
        incoming_bundle,
        repo=fitness_repo,
        confirm_record_drop=confirm_record_drop,
        incoming_sync_bytes=incoming_sync_bytes,
    )