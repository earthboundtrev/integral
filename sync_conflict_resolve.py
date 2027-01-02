"""Apply kept-both review resolutions to journal state (#390). No Tk imports."""

from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass
from typing import Any, Callable

import safety_backup
import sync_pane_copy
import sync_hash
import sync_pairing_store as pairing_store
import sync_review_copy as review_copy
import sync_state
from entry_payload import merge_entry_updates
from sync_merge import INCOMING_SOURCE_LABEL, LOCAL_SOURCE_LABEL

_RECORD_DAY = re.compile(r"^day:(?P<date>\d{4}-\d{2}-\d{2}):(?P<category>.+)$")
_RECORD_TODO = re.compile(r"^todo:(?P<todo_id>.+)$")


@dataclass(frozen=True)
class RatingChoice:
    computer: int
    phone: int
    default_rating: int
    default_label: str


@dataclass(frozen=True)
class RatingRowUi:
    matched: bool
    default_rating: int
    plain_text: str = ""
    radios: tuple[tuple[int, str], ...] = ()


def needs_review_items(sync_conflicts: dict[str, Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in (sync_conflicts or {}).get("items") or []:
        if not isinstance(raw, dict):
            continue
        if str(raw.get("status") or "") == "needs_review":
            out.append(raw)
    return out


def version_payload(item: dict[str, Any], source: str) -> dict[str, Any] | None:
    for ver in item.get("versions") or []:
        if not isinstance(ver, dict):
            continue
        if str(ver.get("source") or "").strip() == source:
            payload = ver.get("payload")
            return dict(payload) if isinstance(payload, dict) else None
    return None


def parse_day_record_key(record_key: str) -> tuple[str, str] | None:
    match = _RECORD_DAY.match(str(record_key or "").strip())
    if not match:
        return None
    return match.group("date"), match.group("category")


def parse_todo_record_key(record_key: str) -> str | None:
    match = _RECORD_TODO.match(str(record_key or "").strip())
    if not match:
        return None
    return match.group("todo_id")


def display_edited_suffix(
    *,
    source: str,
    sync_state: dict[str, Any] | None,
    item: dict[str, Any] | None = None,
) -> str:
    if source == INCOMING_SOURCE_LABEL:
        if review_copy.item_is_stale_older_review(item):
            return review_copy.EDITED_DURING_SYNC
        ts = sync_pane_copy.latest_last_sync_at(sync_state)
        if ts:
            local = sync_pane_copy.format_sync_instant_for_display(ts)
            if local:
                return f"synced {local}"
    return review_copy.EDITED_DURING_SYNC


def side_heading(
    *,
    source: str,
    sync_state: dict[str, Any] | None,
    item: dict[str, Any] | None = None,
) -> str:
    if source == LOCAL_SOURCE_LABEL:
        prefix = review_copy.SIDE_COMPUTER_PREFIX
    else:
        prefix = review_copy.incoming_side_prefix(item)
    edited = display_edited_suffix(source=source, sync_state=sync_state, item=item)
    return f"{prefix} · {edited}"


_CANONICAL_ENTRY_KEYS = frozenset({"rating", "checklist", "metrics", "notes"})


def _core_entry_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "rating": int(payload.get("rating") or 0),
        "checklist": dict(payload.get("checklist") or {}),
        "metrics": dict(payload.get("metrics") or {}),
        "notes": str(payload.get("notes") or ""),
    }


def entry_from_day_payload_replace(
    payload: dict[str, Any],
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep-one: take chosen side's canonical fields; preserve extra journal keys."""
    entry = _core_entry_from_payload(payload)
    if isinstance(existing, dict):
        for key, value in existing.items():
            if key not in _CANONICAL_ENTRY_KEYS:
                entry[key] = value
    return entry


def entry_from_day_payload_merge(
    payload: dict[str, Any],
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep-both: merge chosen fields onto the live entry."""
    updates = _core_entry_from_payload(payload)
    return merge_entry_updates(existing, updates)


def join_notes_keep_both(*, computer_notes: str, phone_notes: str) -> str:
    parts: list[str] = []
    comp = computer_notes.strip()
    phone = phone_notes.strip()
    if comp:
        parts.append(f"{review_copy.SOURCE_LINE_COMPUTER}\n{comp}")
    if phone:
        parts.append(f"{review_copy.SOURCE_LINE_PHONE}\n{phone}")
    return "\n\n".join(parts)


def rating_choice_for_item(item: dict[str, Any]) -> RatingChoice | None:
    if str(item.get("kind") or "") != "day_entry":
        return None
    local = version_payload(item, LOCAL_SOURCE_LABEL)
    incoming = version_payload(item, INCOMING_SOURCE_LABEL)
    if local is None or incoming is None:
        return None
    computer = int(local.get("rating") or 0)
    phone = int(incoming.get("rating") or 0)
    if computer == phone:
        return RatingChoice(
            computer=computer,
            phone=phone,
            default_rating=computer,
            default_label="same on both",
        )
    # Display-only default label: phone/incoming wins when ratings disagree.
    default = phone
    default_label = "from sync file" if review_copy.item_is_stale_older_review(item) else "newer"
    return RatingChoice(
        computer=computer,
        phone=phone,
        default_rating=default,
        default_label=default_label,
    )


def incoming_rating_side_label(item: dict[str, Any]) -> str:
    """Side word for the incoming rating radio (never ``phone`` for a computer peer)."""
    if review_copy.item_is_stale_older_review(item):
        return "sync file"
    peer_id = str(item.get("incoming_exporter_device_id") or "").strip()
    if not peer_id:
        return "phone"
    kind = str(item.get("incoming_peer_kind") or "").strip().lower()
    name = str(item.get("incoming_exporter_display_name") or "").strip()
    if kind == "phone":
        return "phone"
    if kind == "computer":
        return name or "other computer"
    if name:
        return name
    if peer_id:
        try:
            for peer in pairing_store.list_paired_peers():
                if peer.device_id == peer_id:
                    return "phone"
        except pairing_store.PairingStoreError:
            pass
        return "other computer"
    return "phone"


def rating_row_ui_for_item(item: dict[str, Any]) -> RatingRowUi | None:
    choice = rating_choice_for_item(item)
    if choice is None:
        return None
    if choice.computer == choice.phone:
        return RatingRowUi(
            matched=True,
            default_rating=choice.computer,
            plain_text=review_copy.format_rating_same_line(choice.computer),
        )
    computer_opt, incoming_opt = review_copy.rating_radio_option_labels(
        computer=choice.computer,
        incoming=choice.phone,
        incoming_side=incoming_rating_side_label(item),
        default_rating=choice.default_rating,
        default_label=choice.default_label,
    )
    return RatingRowUi(
        matched=False,
        default_rating=choice.default_rating,
        radios=(computer_opt, incoming_opt),
    )


def incoming_sync_bundle_retained() -> bool:
    folder = sync_pane_copy.newest_pre_sync_folder_basename()
    if not folder:
        return False
    base = os.path.join(safety_backup.safety_backups_dir(), folder)
    plain = os.path.join(base, safety_backup.PRE_SYNC_INCOMING_BASENAME)
    if os.path.isfile(plain) and os.path.getsize(plain) > 0:
        return True
    enc = os.path.join(base, f"incoming-sync-bundle{safety_backup.PRE_SYNC_INCOMING_ENC_SUFFIX}")
    return os.path.isfile(enc) and os.path.getsize(enc) > 0


def mark_item_resolved(sync_conflicts: dict[str, Any], conflict_id: str) -> dict[str, Any]:
    normalized = sync_state.normalize_sync_conflicts(sync_conflicts)
    kept: list[dict[str, Any]] = []
    for item in normalized.get("items") or []:
        if str(item.get("conflict_id") or "") == conflict_id:
            updated = dict(item)
            updated["status"] = "resolved"
            kept.append(updated)
        else:
            kept.append(dict(item))
    return {"items": kept}


def remove_resolved_from_queue(sync_conflicts: dict[str, Any]) -> dict[str, Any]:
    normalized = sync_state.normalize_sync_conflicts(sync_conflicts)
    items = [
        dict(item)
        for item in normalized.get("items") or []
        if str(item.get("status") or "") == "needs_review"
    ]
    return {"items": items}


@dataclass
class TrackerUndoSnapshot:
    entries: dict[str, Any]
    todos: dict[str, Any]
    sync_conflicts: dict[str, Any]
    sync_state: dict[str, Any]
    workout_view: dict[str, Any] | None = None

    @classmethod
    def capture(cls, tracker: Any, *, include_workouts: bool = False) -> TrackerUndoSnapshot:
        workout_view = _read_workout_view_if_requested(include_workouts)
        return cls(
            entries=copy.deepcopy(getattr(tracker, "entries", {})),
            todos=copy.deepcopy(getattr(tracker, "todos", {})),
            sync_conflicts=copy.deepcopy(getattr(tracker, "sync_conflicts", {})),
            sync_state=copy.deepcopy(getattr(tracker, "sync_state", {})),
            workout_view=workout_view,
        )

    def restore(self, tracker: Any) -> None:
        tracker.entries = copy.deepcopy(self.entries)
        tracker.todos = copy.deepcopy(self.todos)
        tracker.sync_conflicts = copy.deepcopy(self.sync_conflicts)
        tracker.sync_state = copy.deepcopy(self.sync_state)
        if self.workout_view is not None:
            _apply_workout_view(self.workout_view)


def _read_workout_view_if_requested(include: bool) -> dict[str, Any] | None:
    if not include:
        return None
    try:
        from progression.db import FitnessRepository, get_fitness_db_path
        from sync_workout_store import read_workout_sync_view

        repo = FitnessRepository(db_path=get_fitness_db_path())
        return read_workout_sync_view(repo)
    except Exception:
        return None


def _apply_workout_view(view: dict[str, Any]) -> None:
    from progression.db import FitnessRepository, get_fitness_db_path
    from sync_workout_store import apply_merged_workout_view

    repo = FitnessRepository(db_path=get_fitness_db_path())
    apply_merged_workout_view(repo, view)


def _finish_resolve(tracker: Any, item: dict[str, Any], conflict_id: str) -> None:
    tracker.sync_conflicts = mark_item_resolved(getattr(tracker, "sync_conflicts", {}), conflict_id)


def resolve_hand_edit_day_entry(tracker: Any, date: str, category: str) -> bool:
    """After a successful log save, clear a matching needs-review item (#390)."""
    record_key = sync_hash.day_entry_record_key(date, category)
    changed = False
    items_out: list[dict[str, Any]] = []
    for raw in (getattr(tracker, "sync_conflicts", {}) or {}).get("items") or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        if (
            str(item.get("status") or "") == "needs_review"
            and str(item.get("record_key") or "") == record_key
            and str(item.get("kind") or "") == "day_entry"
        ):
            item["status"] = "resolved"
            changed = True
        items_out.append(item)
    if changed:
        tracker.sync_conflicts = {"items": items_out}
    return changed


def _apply_day_entry(
    tracker: Any,
    *,
    date: str,
    category: str,
    entry: dict[str, Any],
) -> None:
    if date not in tracker.entries:
        tracker.entries[date] = {}
    tracker.entries[date][category] = copy.deepcopy(entry)


def _apply_todo_item(tracker: Any, todo_id: str, item: dict[str, Any]) -> None:
    import todos as todos_mod

    todos = todos_mod.normalize_todos(getattr(tracker, "todos", {}))
    items = [dict(row) for row in todos.get("items") or [] if str(row.get("id")) != todo_id]
    items.append(copy.deepcopy(item))
    tracker.todos = {"items": items}


def resolve_keep_both_day(
    tracker: Any,
    item: dict[str, Any],
    *,
    chosen_rating: int,
) -> None:
    record_key = str(item.get("record_key") or "")
    parsed = parse_day_record_key(record_key)
    if parsed is None:
        raise ValueError("Not a day entry record.")
    date, category = parsed
    local = version_payload(item, LOCAL_SOURCE_LABEL)
    incoming = version_payload(item, INCOMING_SOURCE_LABEL)
    if local is None or incoming is None:
        raise ValueError("Missing versions for keep-both.")
    existing = (tracker.entries.get(date) or {}).get(category)
    merged = entry_from_day_payload_merge(local, existing if isinstance(existing, dict) else None)
    merged["notes"] = join_notes_keep_both(
        computer_notes=str(local.get("notes") or ""),
        phone_notes=str(incoming.get("notes") or ""),
    )
    merged["rating"] = int(chosen_rating)
    _apply_day_entry(tracker, date=date, category=category, entry=merged)
    conflict_id = str(item.get("conflict_id") or "")
    _finish_resolve(tracker, item, conflict_id)


def resolve_keep_one_side(
    tracker: Any,
    item: dict[str, Any],
    *,
    side: str,
) -> bool:
    """Returns True when fitness DB was mutated (undo must restore workout view)."""
    source = LOCAL_SOURCE_LABEL if side == "computer" else INCOMING_SOURCE_LABEL
    payload = version_payload(item, source)
    if payload is None:
        raise ValueError("Missing version payload.")
    kind = str(item.get("kind") or "")
    record_key = str(item.get("record_key") or "")
    include_workouts = False
    if kind == "day_entry":
        parsed = parse_day_record_key(record_key)
        if parsed is None:
            raise ValueError("Invalid day record key.")
        date, category = parsed
        existing = (tracker.entries.get(date) or {}).get(category)
        entry = entry_from_day_payload_replace(payload, existing if isinstance(existing, dict) else None)
        _apply_day_entry(tracker, date=date, category=category, entry=entry)
    elif kind == "todo":
        todo_id = parse_todo_record_key(record_key)
        if todo_id is None:
            raise ValueError("Invalid todo record key.")
        import todos as todos_mod

        normalized = todos_mod.normalize_todos({"items": [payload]}).get("items") or []
        if not normalized:
            raise ValueError("Todo payload invalid.")
        _apply_todo_item(tracker, todo_id, normalized[0])
    else:
        include_workouts = True
        _apply_workout_payload(tracker, kind=kind, payload=payload)
    conflict_id = str(item.get("conflict_id") or "")
    _finish_resolve(tracker, item, conflict_id)
    return include_workouts


def _apply_workout_payload(tracker: Any, *, kind: str, payload: dict[str, Any]) -> None:
    from progression.db import FitnessRepository, get_fitness_db_path
    from sync_workout_store import apply_merged_workout_view, read_workout_sync_view

    repo = FitnessRepository(db_path=get_fitness_db_path())
    view = read_workout_sync_view(repo)
    sessions = dict(view.get("workout_sessions") or {})
    sets = dict(view.get("workout_sets") or {})
    exercises = dict(view.get("exercises") or {})
    record_id = str(payload.get("id") or "")
    if kind == "workout_session":
        sessions[record_id] = dict(payload)
    elif kind == "workout_set":
        sets[record_id] = dict(payload)
    elif kind == "exercise":
        exercises[record_id] = dict(payload)
    else:
        raise ValueError(f"Unsupported workout kind: {kind}")
    merged = {
        "workout_sessions": sessions,
        "workout_sets": sets,
        "exercises": exercises,
    }
    apply_merged_workout_view(repo, merged)


def item_summary_label(item: dict[str, Any]) -> str:
    kind = str(item.get("kind") or "")
    record_key = str(item.get("record_key") or "")
    if kind == "day_entry":
        parsed = parse_day_record_key(record_key)
        if parsed:
            return f"{parsed[1]} · {parsed[0]}"
    return record_key

