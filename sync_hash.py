"""Canonical content hashing for device-to-device sync (SPEC-SYNC-001). No Tk imports."""

from __future__ import annotations

import hashlib
import json
from typing import Any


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


def record_key_session(session_id: str) -> str:
    return f"session:{session_id}"


def record_key_set(set_id: str) -> str:
    return f"set:{set_id}"


def record_key_exercise(exercise_id: str) -> str:
    return f"exercise:{exercise_id}"


day_entry_record_key = record_key_day_entry
todo_record_key = record_key_todo
session_record_key = record_key_session
set_record_key = record_key_set
exercise_record_key = record_key_exercise


def canonical_day_entry(date: str, category: str, entry: dict[str, Any] | None) -> dict[str, Any]:
    raw = entry if isinstance(entry, dict) else {}
    checklist = raw.get("checklist") if isinstance(raw.get("checklist"), dict) else {}
    metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
    rating = raw.get("rating")
    if rating is None:
        rating = 0
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = 0
    return {
        "category": category,
        "checklist": {k: checklist[k] for k in sorted(checklist)},
        "date": date,
        "metrics": {k: metrics[k] for k in sorted(metrics)},
        "notes": str(raw.get("notes") or ""),
        "rating": rating,
    }


def hash_day_entry(date: str, category: str, entry: dict[str, Any] | None) -> str:
    return content_hash(canonical_day_entry(date, category, entry))


def _normalize_sync_number(value: Any) -> Any:
    """Coerce SQLite floats so ints hash the same as JSON whole numbers."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        return value
    return value


def canonical_todo(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "category": str(item.get("category") or ""),
        "completed_at": str(item.get("completed_at") or ""),
        "done": bool(item.get("done", False)),
        "id": str(item["id"]),
        "text": str(item.get("text") or ""),
        "work_date": str(item.get("work_date") or ""),
    }


def canonical_todo_item(item: dict[str, Any]) -> dict[str, Any]:
    import todos as todos_mod

    normalized = todos_mod.normalize_todos({"items": [item]}).get("items") or []
    if not normalized:
        raise ValueError("Todo item could not be normalized.")
    return canonical_todo(dict(normalized[0]))


def hash_todo_item(item: dict[str, Any]) -> str:
    return content_hash(canonical_todo_item(item))


def canonical_workout_session(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(session.get("id") or ""),
        "date": str(session.get("date") or ""),
        "notes": str(session.get("notes") or ""),
        "duration_minutes": _normalize_sync_number(session.get("duration_minutes")),
        "body_weight_kg": _normalize_sync_number(session.get("body_weight_kg")),
        "created_at": session.get("created_at"),
    }


def hash_workout_session(session: dict[str, Any]) -> str:
    return content_hash(canonical_workout_session(session))


def canonical_workout_set(workout_set: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(workout_set.get("id") or ""),
        "session_id": str(workout_set.get("session_id") or ""),
        "exercise_id": str(workout_set.get("exercise_id") or ""),
        "sets": _normalize_sync_number(workout_set.get("sets")),
        "reps": _normalize_sync_number(workout_set.get("reps")),
        "hold_seconds": _normalize_sync_number(workout_set.get("hold_seconds")),
        "weight_kg": _normalize_sync_number(workout_set.get("weight_kg")),
        "form_quality": _normalize_sync_number(workout_set.get("form_quality")),
        "ordinal": _normalize_sync_number(workout_set.get("ordinal")),
        "created_at": workout_set.get("created_at"),
    }


def hash_workout_set(workout_set: dict[str, Any]) -> str:
    return content_hash(canonical_workout_set(workout_set))


def canonical_exercise(exercise: dict[str, Any]) -> dict[str, Any]:
    mastery = exercise.get("mastery_criteria")
    metadata = exercise.get("metadata")
    return {
        "id": str(exercise.get("id") or ""),
        "name": str(exercise.get("name") or ""),
        "source_book": str(exercise.get("source_book") or ""),
        "family": str(exercise.get("family") or ""),
        "mastery_criteria": dict(mastery) if isinstance(mastery, dict) else {},
        "metadata": dict(metadata) if isinstance(metadata, dict) else {},
    }


def hash_exercise(exercise: dict[str, Any]) -> str:
    return content_hash(canonical_exercise(exercise))


def hashes_for_base_state(base: dict[str, Any]) -> dict[str, str]:
    """Build record_key → content_hash for merge base snapshots (journal + workouts)."""
    import todos as todos_mod
    from sync_workout_store import is_custom_sync_exercise, sync_view_session_maps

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
    for item in todos_mod.list_items(todos):
        todo_id = str(item.get("id") or "")
        if not todo_id:
            continue
        key = record_key_todo(todo_id)
        out[key] = hash_todo_item(item)
    sessions, sets, exercises = sync_view_session_maps(base)
    for sid, row in sessions.items():
        out[record_key_session(sid)] = hash_workout_session(row)
    for sid, row in sets.items():
        out[record_key_set(sid)] = hash_workout_set(row)
    for eid, row in exercises.items():
        if not is_custom_sync_exercise(row):
            continue
        out[record_key_exercise(eid)] = hash_exercise(row)
    return out