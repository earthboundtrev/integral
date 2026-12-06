<<<<<<< HEAD
"""Canonical content hashing for device-to-device sync (SPEC-SYNC-001). No Tk imports."""
=======
"""Canonical record hashing for device-to-device sync (SPEC-SYNC-001, #383)."""
>>>>>>> e8e9e74 (feat(sync): sync_state hashing and journal keys (#383))

from __future__ import annotations

import hashlib
import json
from typing import Any


<<<<<<< HEAD
def _canonical_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def content_hash(obj: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_bytes(obj)).hexdigest()


def record_key_day_entry(date: str, category: str) -> str:
    return f"day:{date}:{category}"


def record_key_todo(todo_id: str) -> str:
    return f"todo:{todo_id}"


def canonical_day_entry(date: str, category: str, entry: dict[str, Any]) -> dict[str, Any]:
    checklist = entry.get("checklist") if isinstance(entry.get("checklist"), dict) else {}
    metrics = entry.get("metrics") if isinstance(entry.get("metrics"), dict) else {}
    rating = entry.get("rating")
    if rating is None:
        rating = 0
    return {
        "category": category,
        "checklist": {k: checklist[k] for k in sorted(checklist)},
        "date": date,
        "metrics": {k: metrics[k] for k in sorted(metrics)},
        "notes": str(entry.get("notes") or ""),
        "rating": int(rating),
    }


def canonical_todo(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "category": str(item.get("category") or ""),
        "completed_at": str(item.get("completed_at") or ""),
        "done": bool(item.get("done", False)),
        "id": str(item["id"]),
        "text": str(item.get("text") or ""),
        "work_date": str(item.get("work_date") or ""),
    }


def hashes_for_base_state(base: dict[str, Any]) -> dict[str, str]:
    """Build record_key → content_hash for entries/todos present in a base snapshot."""
    out: dict[str, str] = {}
    entries = base.get("entries") if isinstance(base.get("entries"), dict) else {}
    for date, cats in entries.items():
        if not isinstance(cats, dict):
            continue
        for category, entry in cats.items():
            if not isinstance(entry, dict):
                continue
            key = record_key_day_entry(str(date), str(category))
            out[key] = content_hash(canonical_day_entry(str(date), str(category), entry))
    todos = base.get("todos") if isinstance(base.get("todos"), dict) else {}
    for item in todos.get("items") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        key = record_key_todo(str(item["id"]))
        out[key] = content_hash(canonical_todo(item))
    return out
=======
def canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def content_hash(canonical_obj: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(canonical_obj)).hexdigest()


def day_entry_record_key(date: str, category: str) -> str:
    return f"day:{date}:{category}"


def todo_record_key(todo_id: str) -> str:
    return f"todo:{todo_id}"


def session_record_key(session_id: str) -> str:
    return f"session:{session_id}"


def set_record_key(set_id: str) -> str:
    return f"set:{set_id}"


def exercise_record_key(exercise_id: str) -> str:
    return f"exercise:{exercise_id}"


def _normalized_day_entry_fields(entry: dict[str, Any] | None) -> dict[str, Any]:
    raw = entry if isinstance(entry, dict) else {}
    rating = raw.get("rating", 0)
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = 0
    checklist = raw.get("checklist")
    metrics = raw.get("metrics")
    notes = raw.get("notes")
    return {
        "rating": rating,
        "checklist": dict(checklist) if isinstance(checklist, dict) else {},
        "metrics": dict(metrics) if isinstance(metrics, dict) else {},
        "notes": str(notes) if notes is not None else "",
    }


def canonical_day_entry(date: str, category: str, entry: dict[str, Any] | None) -> dict[str, Any]:
    fields = _normalized_day_entry_fields(entry)
    return {
        "category": category,
        "date": date,
        **fields,
    }


def hash_day_entry(date: str, category: str, entry: dict[str, Any] | None) -> str:
    return content_hash(canonical_day_entry(date, category, entry))


def canonical_todo_item(item: dict[str, Any]) -> dict[str, Any]:
    import todos as todos_mod

    normalized = todos_mod.normalize_todos({"items": [item]}).get("items") or []
    if not normalized:
        raise ValueError("Todo item could not be normalized.")
    return dict(normalized[0])


def hash_todo_item(item: dict[str, Any]) -> str:
    canonical = canonical_todo_item(item)
    return content_hash(canonical)


def canonical_workout_session(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(session.get("id") or ""),
        "date": str(session.get("date") or ""),
        "notes": str(session.get("notes") or ""),
        "duration_minutes": session.get("duration_minutes"),
        "body_weight_kg": session.get("body_weight_kg"),
        "created_at": session.get("created_at"),
    }


def hash_workout_session(session: dict[str, Any]) -> str:
    return content_hash(canonical_workout_session(session))


def canonical_workout_set(workout_set: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(workout_set.get("id") or ""),
        "session_id": str(workout_set.get("session_id") or ""),
        "exercise_id": str(workout_set.get("exercise_id") or ""),
        "sets": workout_set.get("sets"),
        "reps": workout_set.get("reps"),
        "hold_seconds": workout_set.get("hold_seconds"),
        "weight_kg": workout_set.get("weight_kg"),
        "form_quality": workout_set.get("form_quality"),
        "ordinal": workout_set.get("ordinal"),
        "created_at": workout_set.get("created_at"),
    }


def hash_workout_set(workout_set: dict[str, Any]) -> str:
    return content_hash(canonical_workout_set(workout_set))
>>>>>>> e8e9e74 (feat(sync): sync_state hashing and journal keys (#383))
