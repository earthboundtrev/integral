"""Three-way sync merge for day entries and todos (SPEC-SYNC-001 / #384). No Tk imports."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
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
    sync_conflicts: dict[str, Any] = field(default_factory=dict)
    sync_state: dict[str, Any] = field(default_factory=dict)
    sync_conflicts_new: int = 0
    noop: bool = False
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


def _count_records(entries: dict[str, Any], todos: dict[str, Any]) -> int:
    total = 0
    for date, cats in (entries or {}).items():
        if isinstance(cats, dict):
            total += len(cats)
    total += len(todos_mod.list_items(todos if isinstance(todos, dict) else {}))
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
    _check_duplicate_ids(bundle)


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


def incoming_record_hashes(bundle: dict[str, Any]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for date, cats in _incoming_day_map(bundle).items():
        for category, entry in cats.items():
            key = sync_hash.day_entry_record_key(date, category)
            hashes[key] = sync_hash.hash_day_entry(date, category, entry)
    for todo_id, item in _incoming_todo_map(bundle).items():
        key = sync_hash.todo_record_key(todo_id)
        hashes[key] = sync_hash.hash_todo_item(item)
    return hashes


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
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    local_hash = sync_hash.hash_todo_item(local_item) if local_item else None
    incoming_hash = sync_hash.hash_todo_item(incoming_item) if incoming_item else None

    if local_item is None and incoming_item is not None:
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
    local_entries = _deep_copy_entries(local.get("entries"))
    local_todos = _deep_copy_todos(local.get("todos"))
    incoming_days = _incoming_day_map(incoming_bundle)
    incoming_todos = _incoming_todo_map(incoming_bundle)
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

    if _bundle_is_empty(incoming_bundle):
        return MergeResult(
            result="merged",
            entries=local_entries,
            todos=local_todos,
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
                merged_todos_items.pop(todo_id, None)
            else:
                merged_todos_items[todo_id] = copy.deepcopy(local_item)
            continue
        if in_base and local_item is None and incoming_item is not None:
            if incoming_matches_base:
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
        )
        if merged_item is None:
            merged_todos_items.pop(todo_id, None)
        else:
            merged_todos_items[todo_id] = merged_item
        if conflict:
            new_conflicts.append(conflict)

    merged_todos = {"items": list(merged_todos_items.values())}
    prior = sync_state.normalize_sync_conflicts(existing_sync_conflicts)
    prior_ids = {str(it.get("conflict_id")) for it in prior.get("items", []) if isinstance(it, dict)}
    added = [c for c in new_conflicts if str(c.get("conflict_id")) not in prior_ids]
    all_items = list(prior.get("items", [])) + added
    merged_conflicts = {"items": all_items}

    merged_hashes = {
        **sync_state.build_day_entry_hash_map(merged_entries),
        **sync_state.build_todo_hash_map(merged_todos),
    }
    merged_snapshots = sync_state.build_record_snapshots_from_journal(
        {"entries": merged_entries, "todos": merged_todos}
    )
    state_in = existing_sync_state or sync_state.empty_sync_state()
    next_state = sync_state.with_peer_hashes(
        state_in,
        peer_id,
        merged_hashes,
        record_snapshots=merged_snapshots,
        last_incoming_record_hashes=incoming_hashes,
        last_sync_at=str(incoming_bundle.get("exported_at") or ""),
    )

    noop = (
        merged_entries == local_entries
        and todos_mod.normalize_todos(merged_todos) == todos_mod.normalize_todos(local_todos)
        and not added
    )

    return MergeResult(
        result="merged",
        entries=merged_entries,
        todos=merged_todos,
        sync_conflicts=merged_conflicts,
        sync_state=next_state,
        sync_conflicts_new=len(added),
        noop=noop,
    )


def merge_from_fixture_case(case: dict[str, Any]) -> MergeResult:
    base = case.get("base") or {}
    snapshots = sync_state.build_record_snapshots_from_journal(base)
    local = case.get("local") or {}
    return merge_sync_bundle(
        local,
        case.get("base_record_hashes") or {},
        snapshots,
        case.get("incoming_bundle") or {},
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
) -> MergeResult:
    assert_merge_ready_for_apply(tracker)
    peer_id = str(incoming_bundle.get("exporter_device_id") or "").strip()
    base_hashes = sync_state.peer_hashes(getattr(tracker, "sync_state", {}), peer_id)
    base_snapshots = sync_state.peer_snapshots(getattr(tracker, "sync_state", {}), peer_id)

    before_count = _count_records(getattr(tracker, "entries", {}), getattr(tracker, "todos", {}))
    local = {"entries": getattr(tracker, "entries", {}), "todos": getattr(tracker, "todos", {})}
    outcome = merge_sync_bundle(
        local,
        base_hashes,
        base_snapshots,
        incoming_bundle,
        existing_sync_state=getattr(tracker, "sync_state", {}),
        existing_sync_conflicts=getattr(tracker, "sync_conflicts", {}),
    )
    if outcome.result == "refused":
        return outcome

    after_count = _count_records(outcome.entries, outcome.todos)
    if after_count < before_count and not confirm_record_drop:
        return MergeResult(
            result="refused",
            reason="record_count_drop",
            user_message="Sync would remove records. Confirm before continuing.",
        )

    prior_entries = copy.deepcopy(getattr(tracker, "entries", {}))
    prior_todos = copy.deepcopy(getattr(tracker, "todos", {}))
    prior_state = copy.deepcopy(getattr(tracker, "sync_state", {}))
    prior_conflicts = copy.deepcopy(getattr(tracker, "sync_conflicts", {}))

    tracker.entries = outcome.entries
    tracker.todos = outcome.todos
    tracker.sync_state = outcome.sync_state
    tracker.sync_conflicts = outcome.sync_conflicts
    tracker.cancel_pending_save()
    import paths
    from sync_journal_intro import SyncJournalIntroductionError, guard_sync_keys_introduction_write
    from vault import PlaintextJournalDowngradeRefusedError

    if hasattr(tracker, "wait_for_save_idle"):
        tracker.wait_for_save_idle()

    save_outcome = {"ok": True, "error": None}

    def _on_save_complete(ok: bool, error: BaseException | None) -> None:
        save_outcome["ok"] = ok
        save_outcome["error"] = error

    try:
        tracker.save_data(
            flush=True,
            allow_plaintext_downgrade=False,
            on_complete=_on_save_complete,
        )
    except (SyncJournalIntroductionError, PlaintextJournalDowngradeRefusedError, OSError) as exc:
        save_outcome["ok"] = False
        save_outcome["error"] = exc

    if hasattr(tracker, "wait_for_save_idle"):
        tracker.wait_for_save_idle()

    if not save_outcome["ok"]:
        tracker.entries = prior_entries
        tracker.todos = prior_todos
        tracker.sync_state = prior_state
        tracker.sync_conflicts = prior_conflicts
        exc = save_outcome["error"]
        msg = getattr(exc, "user_message", None) if exc is not None else None
        if not msg:
            msg = "Sync could not be saved. Your journal was not changed."
        return MergeResult(result="refused", reason="save_failed", user_message=msg)
    return outcome