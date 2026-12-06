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