"""Workout store read/apply for device sync (#385). No Tk imports."""

from __future__ import annotations

import json
from typing import Any, TYPE_CHECKING

from progression.models import Exercise, WorkoutSession, WorkoutSet
from sync_hash import _normalize_sync_number

if TYPE_CHECKING:
    from progression.db import FitnessRepository

CUSTOM_SOURCE_BOOK = "custom"


def catalog_seed_exercise_ids() -> set[str]:
    """Book exercise ids from bundled seed JSON — no SQLite writes."""
    from progression.seed_loader import list_seed_files, load_seed_file

    ids: set[str] = set()
    for filename in list_seed_files():
        if filename == "cross_links.json":
            continue
        payload = load_seed_file(filename)
        for item in payload.get("exercises") or []:
            if isinstance(item, dict) and item.get("key"):
                ids.add(str(item["key"]))
    return ids


def is_custom_sync_exercise(exercise: Exercise | dict[str, Any]) -> bool:
    if isinstance(exercise, Exercise):
        return (exercise.source_book or "").strip().lower() == CUSTOM_SOURCE_BOOK
    return str(exercise.get("source_book") or "").strip().lower() == CUSTOM_SOURCE_BOOK


def session_to_sync_dict(session: WorkoutSession) -> dict[str, Any]:
    return {
        "id": session.id,
        "date": session.date,
        "notes": session.notes or "",
        "duration_minutes": _normalize_sync_number(session.duration_minutes),
        "body_weight_kg": _normalize_sync_number(session.body_weight_kg),
        "created_at": session.created_at,
    }


def set_to_sync_dict(workout_set: WorkoutSet) -> dict[str, Any]:
    return {
        "id": workout_set.id,
        "session_id": workout_set.session_id,
        "exercise_id": workout_set.exercise_id,
        "sets": _normalize_sync_number(workout_set.sets),
        "reps": _normalize_sync_number(workout_set.reps),
        "hold_seconds": _normalize_sync_number(workout_set.hold_seconds),
        "weight_kg": _normalize_sync_number(workout_set.weight_kg),
        "form_quality": _normalize_sync_number(workout_set.form_quality),
        "ordinal": _normalize_sync_number(workout_set.ordinal),
        "created_at": workout_set.created_at,
    }


def exercise_to_sync_dict(exercise: Exercise) -> dict[str, Any]:
    return {
        "id": exercise.id,
        "name": exercise.name,
        "source_book": exercise.source_book,
        "family": exercise.family,
        "mastery_criteria": dict(exercise.mastery_criteria or {}),
        "metadata": dict(exercise.metadata or {}),
    }


def read_workout_sync_view(repo: FitnessRepository) -> dict[str, Any]:
    """Sessions, sets, and custom exercises for three-way merge."""
    repo.initialize()
    sessions: dict[str, dict[str, Any]] = {}
    for session in repo.list_workout_sessions(limit=100_000):
        sessions[str(session.id)] = session_to_sync_dict(session)
    sets: dict[str, dict[str, Any]] = {}
    for session_id in sessions:
        for workout_set in repo.list_workout_sets(session_id):
            sets[str(workout_set.id)] = set_to_sync_dict(workout_set)
    exercises: dict[str, dict[str, Any]] = {}
    for exercise in repo.list_exercises():
        if is_custom_sync_exercise(exercise):
            exercises[str(exercise.id)] = exercise_to_sync_dict(exercise)
    return {
        "workout_sessions": sessions,
        "workout_sets": sets,
        "exercises": exercises,
    }


def sync_view_session_maps(view: dict[str, Any]) -> tuple[dict[str, dict], dict[str, dict], dict[str, dict]]:
    sessions_in = view.get("workout_sessions")
    sets_in = view.get("workout_sets")
    exercises_in = view.get("exercises")
    sessions: dict[str, dict[str, Any]] = {}
    if isinstance(sessions_in, dict):
        for sid, row in sessions_in.items():
            if isinstance(row, dict):
                sessions[str(sid)] = dict(row)
    elif isinstance(sessions_in, list):
        for row in sessions_in:
            if isinstance(row, dict) and row.get("id"):
                sessions[str(row["id"])] = dict(row)
    sets: dict[str, dict[str, Any]] = {}
    if isinstance(sets_in, dict):
        for sid, row in sets_in.items():
            if isinstance(row, dict):
                sets[str(sid)] = dict(row)
    elif isinstance(sets_in, list):
        for row in sets_in:
            if isinstance(row, dict) and row.get("id"):
                sets[str(row["id"])] = dict(row)
    exercises: dict[str, dict[str, Any]] = {}
    if isinstance(exercises_in, dict):
        for eid, row in exercises_in.items():
            if isinstance(row, dict):
                exercises[str(eid)] = dict(row)
    elif isinstance(exercises_in, list):
        for row in exercises_in:
            if isinstance(row, dict) and row.get("id"):
                exercises[str(row["id"])] = dict(row)
    return sessions, sets, exercises


def count_sync_workout_records(view: dict[str, Any]) -> int:
    sessions, sets, exercises = sync_view_session_maps(view)
    return len(sessions) + len(sets) + len(exercises)


def _apply_merged_workout_in_conn(
    conn,
    repo: FitnessRepository,
    merged: dict[str, Any],
    *,
    progress_seed_exercise_ids: set[str] | None = None,
) -> set[str]:
    merged_sessions, merged_sets, merged_exercises = sync_view_session_maps(merged)
    affected_exercises: set[str] = set(progress_seed_exercise_ids or ())
    existing_sessions = {
        str(row["id"]) for row in conn.execute("SELECT id FROM workout_sessions").fetchall()
    }
    for sid in existing_sessions - set(merged_sessions):
        conn.execute("DELETE FROM workout_sets WHERE session_id = ?", (sid,))
        conn.execute("DELETE FROM workout_sessions WHERE id = ?", (sid,))
    existing_custom = {
        str(row["id"])
        for row in conn.execute(
            """
            SELECT id FROM exercises
            WHERE deleted_at IS NULL AND lower(source_book) = 'custom'
            """
        ).fetchall()
    }
    for eid in existing_custom - set(merged_exercises):
        conn.execute(
            "UPDATE exercises SET deleted_at = datetime('now') WHERE id = ?",
            (eid,),
        )
    for row in merged_exercises.values():
        conn.execute(
            """
            INSERT INTO exercises (
                id, name, source_book, family, mastery_criteria, metadata, deleted_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                source_book = excluded.source_book,
                family = excluded.family,
                mastery_criteria = excluded.mastery_criteria,
                metadata = excluded.metadata,
                deleted_at = NULL
            """,
            (
                row.get("id"),
                row.get("name") or "",
                row.get("source_book") or CUSTOM_SOURCE_BOOK,
                row.get("family") or "",
                json.dumps(row.get("mastery_criteria") or {}, sort_keys=True),
                json.dumps(row.get("metadata") or {}, sort_keys=True),
            ),
        )
        affected_exercises.add(str(row.get("id")))
    for row in merged_sessions.values():
        conn.execute(
            """
            INSERT INTO workout_sessions (
                id, date, notes, duration_minutes, body_weight_kg, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                date = excluded.date,
                notes = excluded.notes,
                duration_minutes = excluded.duration_minutes,
                body_weight_kg = excluded.body_weight_kg,
                created_at = excluded.created_at
            """,
            (
                row.get("id"),
                row.get("date"),
                row.get("notes") or "",
                row.get("duration_minutes"),
                row.get("body_weight_kg"),
                row.get("created_at"),
            ),
        )
    existing_sets = {
        str(row["id"]) for row in conn.execute("SELECT id FROM workout_sets").fetchall()
    }
    for sid in existing_sets - set(merged_sets):
        conn.execute("DELETE FROM workout_sets WHERE id = ?", (sid,))
    for row in merged_sets.values():
        conn.execute(
            """
            INSERT INTO workout_sets (
                id, session_id, exercise_id, sets, reps, hold_seconds,
                weight_kg, form_quality, ordinal, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                session_id = excluded.session_id,
                exercise_id = excluded.exercise_id,
                sets = excluded.sets,
                reps = excluded.reps,
                hold_seconds = excluded.hold_seconds,
                weight_kg = excluded.weight_kg,
                form_quality = excluded.form_quality,
                ordinal = excluded.ordinal,
                created_at = excluded.created_at
            """,
            (
                row.get("id"),
                row.get("session_id"),
                row.get("exercise_id"),
                row.get("sets"),
                row.get("reps"),
                row.get("hold_seconds"),
                row.get("weight_kg"),
                row.get("form_quality"),
                row.get("ordinal"),
                row.get("created_at"),
            ),
        )
        eid = str(row.get("exercise_id") or "")
        if eid:
            affected_exercises.add(eid)
    for exercise_id in affected_exercises:
        repo._recompute_progress_bests_in_conn(conn, exercise_id)
    return affected_exercises


def apply_merged_workout_view(
    repo: FitnessRepository,
    merged: dict[str, Any],
    *,
    progress_seed_exercise_ids: set[str] | None = None,
) -> set[str]:
    """Apply merged sync view in one SQLite transaction."""
    repo.initialize()
    with repo.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            affected = _apply_merged_workout_in_conn(
                conn,
                repo,
                merged,
                progress_seed_exercise_ids=progress_seed_exercise_ids,
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return affected