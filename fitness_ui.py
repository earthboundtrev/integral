"""Fitness progression UI and testable helpers."""

from __future__ import annotations

from datetime import datetime

import storage
from progression.db import FitnessRepository
from progression.engine import (
    LOCK_FINISH_FALLBACK,
    exercise_log_allowed,
    first_unmet_prerequisite_finish_phrase,
    record_performance,
)
from progression.seed_loader import seed_all_fitness
from progression.sessions import (
    bridge_fitness_to_daily_entries,
    create_workout_session,
    find_latest_session_for_repeat,
    fitness_db_file_label,
    format_session_summary,
    is_fitness_db_lock_error,
    link_session_to_body_presence,
    prefill_from_latest_session,
    prefill_from_session,
    snapshot_body_presence_entry,
    snapshot_exercise_progress,
    snapshot_exercise_progress_for_session,
    sync_fitness_sessions_to_entries,
    undo_workout_session_log,
)

_seeded_db_paths: set[str] = set()


def get_profile_repo(fitness_settings: dict | None = None) -> FitnessRepository:
    return FitnessRepository(fitness_settings=fitness_settings)


def ensure_fitness_seeded(repo: FitnessRepository | None = None, fitness_settings: dict | None = None) -> bool:
    import fitness_programs
    from progression.placement import apply_stored_placements

    repo = repo or get_profile_repo(fitness_settings)
    repo.initialize()
    before = len(repo.list_exercises())
    seed_all_fitness(repo)
    fitness_programs.ensure_entry_points_available(repo)
    if fitness_settings:
        apply_stored_placements(repo, fitness_settings)
    after = len(repo.list_exercises())
    _seeded_db_paths.add(repo.db_path)
    return after > before


def list_exercise_rows(
    repo: FitnessRepository,
    source_book: str | None = None,
    family: str | None = None,
) -> list[dict]:
    rows = []
    for exercise in repo.list_exercises():
        if source_book and exercise.source_book != source_book:
            continue
        if family and exercise.family != family:
            continue
        progress = repo.get_user_progress(exercise.id)
        status = progress.status if progress else "locked"
        step = exercise.metadata.get("step", "")
        rows.append(
            {
                "id": exercise.id,
                "name": exercise.name,
                "step": step,
                "status": status,
                "criteria": exercise.mastery_criteria,
                "source_book": exercise.source_book,
                "family": exercise.family,
            }
        )
    rows.sort(
        key=lambda r: (
            r["source_book"],
            r["family"],
            r["step"] if r["step"] != "" else 999,
            r["name"],
        )
    )
    return rows


def format_exercise_picker_label(row: dict) -> str:
    """Disambiguate exercises in search results (book, family, step)."""
    name = row.get("name", "")
    details: list[str] = []
    if row.get("source_book"):
        details.append(str(row["source_book"]))
    if row.get("family"):
        details.append(str(row["family"]))
    step = row.get("step")
    if step not in (None, ""):
        details.append(f"step {step}")
    if details:
        return f"{name} ({' · '.join(details)})"
    return name


def refresh_pending_set_lock_metadata(
    repo: FitnessRepository,
    pending_sets: list[dict],
    *,
    fitness_settings: dict | None = None,
) -> None:
    """Attach ``log_allowed`` / ``lock_finish_phrase`` for queued set display and save."""
    for item in pending_sets:
        exercise_id = item.get("exercise_id", "")
        if exercise_log_allowed(repo, exercise_id, fitness_settings=fitness_settings):
            item.pop("log_allowed", None)
            item.pop("lock_finish_phrase", None)
        else:
            item["log_allowed"] = False
            phrase = first_unmet_prerequisite_finish_phrase(
                repo, exercise_id, fitness_settings=fitness_settings
            )
            item["lock_finish_phrase"] = phrase if phrase is not None else ""


def partition_pending_sets_for_save(
    repo: FitnessRepository,
    pending_sets: list[dict],
    *,
    fitness_settings: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    allowed: list[dict] = []
    locked: list[dict] = []
    for item in pending_sets:
        exercise_id = item.get("exercise_id", "")
        if exercise_log_allowed(repo, exercise_id, fitness_settings=fitness_settings):
            allowed.append(item)
        else:
            locked.append(item)
    return allowed, locked


def format_pending_set_line(item: dict) -> str:
    """One-line preview for a queued set in Log Exercise Session."""
    label = item.get("label") or item.get("name") or "Exercise"
    if item.get("exercise_note"):
        label = f"{label} ({item['exercise_note']})"
    sets = item.get("sets", 0)
    reps = item.get("reps", 0)
    extras: list[str] = []
    if item.get("hold_seconds"):
        extras.append(f"{item['hold_seconds']}s hold")
    if item.get("weight_kg"):
        extras.append(f"{item['weight_kg']} kg")
    base = f"{label}: {sets}x{reps}"
    if extras:
        base = f"{base} ({', '.join(str(x) for x in extras)})"
    if item.get("log_allowed") is False:
        phrase = item.get("lock_finish_phrase")
        if phrase:
            lock_line = f"Locked: {phrase}"
        else:
            lock_line = LOCK_FINISH_FALLBACK
        return f"{lock_line} — {base}"
    return base


def format_save_locked_confirm_body(
    locked_items: list[dict],
    allowed_count: int,
) -> str:
    parts: list[str] = []
    for item in locked_items:
        name = item.get("name") or item.get("label") or "Exercise"
        phrase = item.get("lock_finish_phrase") or ""
        if phrase:
            finish = phrase[0].upper() + phrase[1:]
        else:
            finish = LOCK_FINISH_FALLBACK
        parts.append(f"{name} is locked. {finish}, then it can be saved.")
    body = " ".join(parts)
    if allowed_count == 1:
        body += " The other exercise will be saved now as a new session."
    else:
        body += f" The other {allowed_count} will be saved now as a new session."
    return body


def format_partial_save_success_suffix(left_out: list[dict]) -> str:
    parts: list[str] = []
    for item in left_out:
        name = item.get("name") or item.get("label") or "Exercise"
        phrase = item.get("lock_finish_phrase") or ""
        if phrase:
            parts.append(f"{name} was left out: {phrase}.")
        else:
            parts.append(f"{name} was left out: {LOCK_FINISH_FALLBACK}.")
    return " ".join(parts)


def enrich_prefill_pending_items(
    repo: FitnessRepository,
    items: list[dict],
) -> list[dict]:
    """Attach picker labels for prefilled queued sets."""
    if not items:
        return items
    rows_by_id = {r["id"]: r for r in list_exercise_rows(repo)}
    enriched: list[dict] = []
    for item in items:
        copy_item = dict(item)
        row = rows_by_id.get(copy_item.get("exercise_id", ""))
        if row:
            copy_item["label"] = format_exercise_picker_label(row)
            copy_item["name"] = row["name"]
        enriched.append(copy_item)
    return enriched


def copy_previous_pending_set_item(
    pending_sets: list[dict],
    *,
    picker_row: dict | None,
    sets_var,
    reps_var,
    hold_var,
    set_weight_var,
    copy_previous: bool = False,
) -> dict | None:
    """
    Build the next queued set.

    With ``copy_previous=True`` (+ Set), duplicate the last row with ``sets``=1.
    Otherwise queue from the picker and metric fields (Add / Enter / double-click).
    """
    if copy_previous:
        if not pending_sets:
            return None
        prev = pending_sets[-1]
        item: dict = {
            "exercise_id": prev["exercise_id"],
            "name": prev.get("name", ""),
            "label": prev.get("label") or prev.get("name", ""),
            "sets": 1,
            "reps": prev.get("reps", 0),
        }
        if prev.get("hold_seconds"):
            item["hold_seconds"] = prev["hold_seconds"]
        if prev.get("weight_kg"):
            item["weight_kg"] = prev["weight_kg"]
        return item
    if picker_row is None:
        return None
    item = {
        "exercise_id": picker_row["id"],
        "name": picker_row["name"],
        "label": format_exercise_picker_label(picker_row),
        "sets": sets_var.get(),
        "reps": reps_var.get(),
    }
    if hold_var.get() > 0:
        item["hold_seconds"] = hold_var.get()
    if set_weight_var.get() > 0:
        item["weight_kg"] = set_weight_var.get()
    return item


def remove_pending_set_at(pending_sets: list[dict], index: int) -> bool:
    """Remove one queued set by index. Returns True if removed."""
    if 0 <= index < len(pending_sets):
        pending_sets.pop(index)
        return True
    return False


def mount_live_exercise_search(
    parent,
    rows: list[dict],
    *,
    height: int = 8,
    focus: bool = True,
    on_selection_change=None,
    theme=None,
) -> dict:
    """Search-as-you-type exercise picker; filters on every keystroke."""
    import tkinter as tk
    from tkinter import ttk

    import fitness_programs
    import theme as app_theme
    import ui_scroll

    if theme is None:
        theme = app_theme.get_theme(False)

    container = ttk.Frame(parent)
    search_var = tk.StringVar(value="")
    status_var = tk.StringVar(value="")

    search_row = ttk.Frame(container)
    search_row.pack(fill=tk.X, pady=(0, 4))
    ttk.Label(search_row, text="Search:").pack(side=tk.LEFT, padx=(0, 6))
    search_entry = ttk.Entry(search_row, textvariable=search_var)
    search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
    ttk.Button(search_row, text="Clear", command=lambda: search_var.set("")).pack(side=tk.LEFT)

    list_frame = ttk.Frame(container)
    list_frame.pack(fill=tk.BOTH, expand=True)
    listbox = tk.Listbox(list_frame, height=height, activestyle="dotbox", exportselection=False)
    app_theme.style_listbox(listbox, theme)
    scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=listbox.yview)
    listbox.configure(yscrollcommand=scrollbar.set)
    listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
    ui_scroll.bind_mousewheel(listbox, listbox.yview)

    ttk.Label(container, textvariable=status_var, style="Muted.TLabel").pack(anchor="w", pady=(4, 0))

    filtered_rows: list[dict] = []
    require_explicit_selection = False
    last_notified_id: str | None = object()  # type: ignore[assignment]

    def notify_selection(*, force: bool = False) -> None:
        nonlocal last_notified_id
        if on_selection_change is None:
            return
        row = get_selected_row()
        eid = row["id"] if row else None
        if not force and eid == last_notified_id:
            return
        last_notified_id = eid
        on_selection_change(row)

    def refresh(*_args) -> None:
        nonlocal filtered_rows
        query = search_var.get()
        filtered_rows = fitness_programs.filter_rows_by_search(rows, query)
        listbox.delete(0, tk.END)
        for row in filtered_rows:
            listbox.insert(tk.END, format_exercise_picker_label(row))
        total = len(rows)
        count = len(filtered_rows)
        if query.strip():
            status_var.set(
                f"{count} match{'es' if count != 1 else ''} of {total} — click a row or double-click to pick"
            )
        else:
            status_var.set(f"{total} exercises — type to filter instantly")
        if filtered_rows and not require_explicit_selection:
            listbox.selection_set(0)
            listbox.activate(0)
            listbox.see(0)
        notify_selection()

    def get_selected_row() -> dict | None:
        selection = listbox.curselection()
        if not selection:
            if require_explicit_selection:
                return None
            if len(filtered_rows) == 1:
                return filtered_rows[0]
            return None
        index = int(selection[0])
        if 0 <= index < len(filtered_rows):
            return filtered_rows[index]
        return None

    def clear_selection() -> None:
        nonlocal require_explicit_selection
        require_explicit_selection = True
        listbox.selection_clear(0, tk.END)
        notify_selection(force=True)

    def mark_explicit_pick(_event=None) -> None:
        nonlocal require_explicit_selection
        if listbox.curselection():
            require_explicit_selection = False
        notify_selection()

    def focus_results(_event=None):
        if not filtered_rows:
            return
        listbox.focus_set()
        if require_explicit_selection:
            return
        listbox.selection_set(0)
        listbox.activate(0)

    search_var.trace_add("write", refresh)
    search_entry.bind("<Down>", focus_results)
    search_entry.bind("<Return>", lambda _e: focus_results())
    listbox.bind("<<ListboxSelect>>", mark_explicit_pick)
    refresh()
    if focus:
        search_entry.focus_set()

    return {
        "container": container,
        "search_var": search_var,
        "search_entry": search_entry,
        "listbox": listbox,
        "get_selected_row": get_selected_row,
        "clear_selection": clear_selection,
        "refresh": refresh,
    }


def mount_recent_exercise_carousel(
    parent,
    repo: FitnessRepository,
    *,
    as_of_getter=None,
    draft_getter=None,
    compare_session_id_ref: dict | None = None,
    window_days: int = 7,
    padding=(0, 0),
) -> dict:
    """
    Mid-log volume strip vs last log (#78), with click-through history carousel.

    ``window_days`` retained for API compat; history detail is not week-limited.
    """
    import tkinter as tk
    from tkinter import ttk

    from progression.recent_compare import (
        DEFAULT_HISTORY_LIMIT,
        aggregate_exercise_sets,
        compare_to_prior,
        exercise_history_snapshots,
        format_snapshot_card,
        format_volume,
        is_valid_as_of,
        progress_cues_for_snapshots,
        snapshot_from_draft,
        snapshot_from_pending_items,
    )

    _ = window_days
    frame = ttk.LabelFrame(
        parent,
        text="Volume vs last log",
        padding=8,
    )
    if padding != (0, 0):
        frame.pack(fill=tk.X, padx=padding[0], pady=padding[1])
    else:
        frame.pack(fill=tk.X, pady=(0, 8))

    draft_var = tk.StringVar(value="Select an exercise to compare volume.")
    cue_var = tk.StringVar(value="")
    state: dict = {
        "exercise_id": "",
        "history": [],
        "prior": None,
        "draft": None,
        "cue": None,
    }

    ttk.Label(
        frame,
        textvariable=draft_var,
        wraplength=420,
        justify=tk.LEFT,
    ).pack(anchor="w")
    cue_row = ttk.Frame(frame)
    cue_row.pack(fill=tk.X, pady=(6, 0))
    cue_btn = ttk.Button(cue_row, textvariable=cue_var, command=lambda: None)
    cue_btn.pack(side=tk.LEFT)

    def _read_as_of() -> str | None:
        if not callable(as_of_getter):
            return None
        try:
            return (as_of_getter() or "").strip() or None
        except Exception:
            return None

    def _read_draft():
        if not callable(draft_getter):
            return {}
        try:
            raw = draft_getter() or {}
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _refresh_cue_only() -> None:
        eid = state.get("exercise_id") or ""
        if not eid:
            return
        as_of = _read_as_of()
        if as_of and not is_valid_as_of(as_of):
            draft_var.set("Finish the session date to compare volume.")
            cue_var.set("")
            try:
                cue_btn.configure(state=tk.DISABLED)
            except tk.TclError:
                pass
            return
        draft = _read_draft()
        if draft.get("pending_items") is not None:
            snap = snapshot_from_pending_items(
                list(draft.get("pending_items") or []),
                date_str=as_of or "",
            )
        else:
            snap = snapshot_from_draft(
                sets=draft.get("sets"),
                reps=draft.get("reps"),
                weight_kg=draft.get("weight_kg"),
                hold_seconds=draft.get("hold_seconds"),
                date_str=as_of or "",
            )
        state["draft"] = snap
        prior = state.get("prior")
        if snap.volume is not None:
            draft_var.set(f"Today volume: {format_volume(snap.volume, snap.volume_kind)}")
        elif draft.get("pending_items"):
            draft_var.set("Open details to compare prior sessions.")
            cue_var.set("Open details")
            state["cue"] = None
            try:
                cue_btn.configure(state=(tk.NORMAL if state.get("history") else tk.DISABLED))
            except tk.TclError:
                pass
            return
        else:
            draft_var.set("Enter sets × reps (and weight if used) to compare volume.")
        cue = compare_to_prior(snap, prior)
        state["cue"] = cue
        if cue.label:
            cue_var.set(f"{cue.label}  ·  details")
        else:
            cue_var.set("No comparison yet")
        has_history = bool(state.get("history"))
        try:
            cue_btn.configure(state=(tk.NORMAL if has_history else tk.DISABLED))
        except tk.TclError:
            pass

    def _open_history_detail() -> None:
        history = list(state.get("history") or [])
        if not history:
            return
        dlg = tk.Toplevel(frame.winfo_toplevel())
        dlg.title("Volume history")
        dlg.transient(frame.winfo_toplevel())
        dlg.geometry("420x240")
        body = ttk.Frame(dlg, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        idx_var = tk.StringVar(value="")
        card_var = tk.StringVar(value="")
        hist_cue_var = tk.StringVar(value="")
        cues = progress_cues_for_snapshots(history)
        detail_state = {"index": 0}

        def render() -> None:
            i = detail_state["index"]
            idx_var.set(f"{i + 1} / {len(history)}")
            card_var.set(format_snapshot_card(history[i]))
            hist_cue_var.set(cues[i].label if i < len(cues) else "")

        def prev_card() -> None:
            detail_state["index"] = (detail_state["index"] - 1) % len(history)
            render()

        def next_card() -> None:
            detail_state["index"] = (detail_state["index"] + 1) % len(history)
            render()

        nav = ttk.Frame(body)
        nav.pack(fill=tk.X)
        ttk.Button(nav, text="←", width=3, command=prev_card).pack(side=tk.LEFT)
        ttk.Label(nav, textvariable=idx_var).pack(side=tk.LEFT, padx=8)
        ttk.Button(nav, text="→", width=3, command=next_card).pack(side=tk.LEFT)
        ttk.Label(body, textvariable=card_var, wraplength=380, justify=tk.LEFT).pack(
            anchor="w", pady=(10, 4)
        )
        ttk.Label(body, textvariable=hist_cue_var, style="Muted.TLabel").pack(anchor="w")
        ttk.Button(body, text="Close", command=dlg.destroy).pack(anchor="e", pady=(12, 0))
        dlg.bind("<Left>", lambda _e: prev_card())
        dlg.bind("<Right>", lambda _e: next_card())
        render()

    cue_btn.configure(command=_open_history_detail)

    def load_exercise(exercise_id: str | None) -> None:
        eid = (exercise_id or "").strip()
        as_of = _read_as_of()
        state["exercise_id"] = eid
        if not eid:
            state["history"] = []
            state["prior"] = None
            draft_var.set("Select an exercise to compare volume.")
            cue_var.set("")
            try:
                cue_btn.configure(state=tk.DISABLED)
            except tk.TclError:
                pass
            return
        if as_of and not is_valid_as_of(as_of):
            draft_var.set("Finish the session date to compare volume.")
            cue_var.set("")
            state["history"] = []
            state["prior"] = None
            try:
                cue_btn.configure(state=tk.DISABLED)
            except tk.TclError:
                pass
            return
        history = exercise_history_snapshots(
            repo, eid, as_of=as_of, limit=DEFAULT_HISTORY_LIMIT
        )
        state["history"] = history
        compare_id = (compare_session_id_ref or {}).get("id")
        prior = None
        if compare_id:
            get_session = getattr(repo, "get_workout_session", None)
            session = get_session(compare_id) if callable(get_session) else None
            if session is not None:
                sets = [
                    s
                    for s in repo.list_workout_sets(compare_id)
                    if (s.exercise_id or "") == eid
                ]
                prior = aggregate_exercise_sets(session, sets)
        if prior is None:
            prior = history[0] if history else None
        state["prior"] = prior
        _refresh_cue_only()

    return {
        "frame": frame,
        "load_exercise": load_exercise,
        "reload": lambda: load_exercise(state.get("exercise_id")),
        "refresh_draft": _refresh_cue_only,
        "prev": lambda: None,
        "next": lambda: None,
    }


def submit_performance(
    repo: FitnessRepository,
    exercise_id: str,
    performance: dict,
    *,
    fitness_settings: dict | None = None,
    session_id: str | None = None,
) -> dict:
    progress = record_performance(
        repo,
        exercise_id,
        performance,
        fitness_settings=fitness_settings,
        session_id=session_id,
    )
    exercise = repo.get_exercise(exercise_id)
    return {
        "exercise_id": exercise_id,
        "exercise_name": exercise.name if exercise else exercise_id,
        "status": progress.status,
        "achieved_at": progress.achieved_at,
    }


def open_log_dialog_for_exercise(
    parent,
    repo,
    exercise_id,
    on_saved=None,
    on_session_saved=None,
    *,
    session_date: str | None = None,
    fitness_settings: dict | None = None,
    theme=None,
    tracker=None,
):
    import tkinter as tk
    from tkinter import messagebox, scrolledtext, ttk

    import theme as app_theme
    import ui_scroll
    from progression.advancement import format_advancement_hint
    from progression.engine import exercise_log_allowed
    from progression.sessions import create_workout_session
    from progression.video_catalog import get_exercise_video, open_exercise_video
    from status_banner import _widget_exists, attach_banner_to_main

    exercise = repo.get_exercise(exercise_id)
    if exercise is None:
        return

    if theme is None:
        theme = app_theme.get_theme(False)

    settings = fitness_settings or getattr(repo, "fitness_settings", None) or {}
    if not exercise_log_allowed(repo, exercise_id, fitness_settings=settings):
        messagebox.showwarning(
            "Step locked",
            "Complete earlier steps before logging this one.\n\n"
            "If you already have training history, use Set Starting Step or turn on "
            "progression overrides in Fitness Settings.",
            parent=parent,
        )
        return

    dialog = tk.Toplevel(parent)
    dialog.title(f"Log: {exercise.name}")
    dialog.geometry("460x620")
    dialog.minsize(420, 480)
    dialog.transient(parent)
    if tracker is not None:
        from ui_modal_grab import modal_grab_set

        modal_grab_set(tracker, dialog, parent=parent)
    else:
        dialog.grab_set()
    dialog.configure(bg=theme["bg"])

    footer = ttk.Frame(dialog, padding=10)
    footer.pack(side=tk.BOTTOM, fill=tk.X)
    ttk.Separator(footer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 8))
    footer_btns = ttk.Frame(footer)
    footer_btns.pack(fill=tk.X)

    outer, inner, _canvas = ui_scroll.make_scrollable_frame(
        dialog, theme=theme, chrome_bg=theme["bg"]
    )
    outer.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

    ttk.Label(inner, text=exercise.name, font=("Helvetica", 12, "bold")).pack(pady=8, padx=12)

    date_var = tk.StringVar(value=session_date or datetime.now().strftime("%Y-%m-%d"))
    date_row = ttk.Frame(inner, padding=(12, 0))
    date_row.pack(fill=tk.X)
    ttk.Label(date_row, text="Session date:", width=12).pack(side=tk.LEFT)
    ttk.Entry(date_row, textvariable=date_var, width=14).pack(side=tk.LEFT)

    crit = ", ".join(f"{k}={v}" for k, v in exercise.mastery_criteria.items())
    ttk.Label(inner, text=f"Progression standard: {crit}", wraplength=380).pack(pady=4, padx=12)
    hint = format_advancement_hint(repo, exercise, fitness_settings=settings)
    if hint:
        ttk.Label(inner, text=hint, wraplength=380, style="Muted.TLabel").pack(pady=(0, 6), padx=12)

    seed_key = exercise.metadata.get("seed_key", exercise.id)
    video = get_exercise_video(
        seed_key,
        exercise.source_book,
        exercise.family,
        exercise.name,
    )
    if video and video.get("url"):
        video_row = ttk.Frame(inner, padding=(12, 0))
        video_row.pack(fill=tk.X)
        ttk.Label(
            video_row,
            text=f"Demo: {video.get('source', 'Reference')}",
            wraplength=250,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(
            video_row,
            text="Open Video",
            command=lambda: open_exercise_video(video),
        ).pack(side=tk.RIGHT)

    fields = ttk.Frame(inner, padding=10)
    fields.pack(fill=tk.X)

    sets_var = tk.IntVar(value=3)
    reps_var = tk.IntVar(value=5)
    hold_var = tk.DoubleVar(value=0.0)
    weight_var = tk.DoubleVar(value=0.0)
    form_var = tk.IntVar(value=8)

    for label, var in [("Sets", sets_var), ("Reps", reps_var)]:
        row = ttk.Frame(fields)
        row.pack(fill=tk.X, pady=3)
        ttk.Label(row, text=f"{label}:", width=12).pack(side=tk.LEFT)
        ttk.Spinbox(row, from_=0, to=999, textvariable=var, width=8).pack(side=tk.LEFT)

    for label, var in [("Hold (sec)", hold_var), ("Weight (kg)", weight_var)]:
        row = ttk.Frame(fields)
        row.pack(fill=tk.X, pady=3)
        ttk.Label(row, text=f"{label}:", width=12).pack(side=tk.LEFT)
        ttk.Entry(row, textvariable=var, width=10).pack(side=tk.LEFT)

    form_row = ttk.Frame(fields)
    form_row.pack(fill=tk.X, pady=3)
    ttk.Label(form_row, text="Form quality:", width=12).pack(side=tk.LEFT)
    ttk.Spinbox(form_row, from_=1, to=10, textvariable=form_var, width=8).pack(side=tk.LEFT)
    ttk.Label(form_row, text="(1–10, 7+ to count toward unlock)", style="Muted.TLabel").pack(
        side=tk.LEFT, padx=(8, 0)
    )

    def _draft_values() -> dict:
        return {
            "sets": sets_var.get(),
            "reps": reps_var.get(),
            "weight_kg": weight_var.get() if weight_var.get() > 0 else None,
            "hold_seconds": hold_var.get() if hold_var.get() > 0 else None,
        }

    carousel_host = ttk.Frame(inner, padding=(12, 0))
    carousel_host.pack(fill=tk.X, pady=(4, 0))
    carousel = mount_recent_exercise_carousel(
        carousel_host,
        repo,
        as_of_getter=lambda: date_var.get(),
        draft_getter=_draft_values,
    )
    carousel["load_exercise"](exercise_id)
    date_var.trace_add("write", lambda *_a: carousel["reload"]())
    for _var in (sets_var, reps_var, hold_var, weight_var):
        _var.trace_add("write", lambda *_a: carousel["refresh_draft"]())

    ttk.Label(
        inner,
        text="Notes (form cues, how it felt, what to try next)",
        font=("Helvetica", 10, "bold"),
    ).pack(anchor="w", padx=12, pady=(8, 4))
    notes_text = scrolledtext.ScrolledText(inner, height=6, wrap=tk.WORD, font=("Helvetica", 10))
    notes_text.pack(fill=tk.X, padx=12, pady=(0, 12))

    def request_close() -> None:
        if getattr(dialog, "_integral_log_save_in_progress", False):
            return
        dialog.destroy()

    def save():
        if getattr(dialog, "_integral_log_save_in_progress", False):
            return
        item: dict = {
            "exercise_id": exercise_id,
            "sets": sets_var.get(),
            "reps": reps_var.get(),
        }
        if hold_var.get() > 0:
            item["hold_seconds"] = hold_var.get()
        if weight_var.get() > 0:
            item["weight_kg"] = weight_var.get()
        item["form_quality"] = form_var.get()
        notes = notes_text.get("1.0", tk.END).strip()
        session_date = date_var.get().strip()
        exercise_ids = [exercise_id]
        progress_before = snapshot_exercise_progress_for_session(repo, exercise_ids)
        if tracker is not None:
            body_before = snapshot_body_presence_entry(tracker.entries, session_date)
        else:
            stored = storage.load()
            body_before = snapshot_body_presence_entry(stored.get("entries", {}), session_date)
        main_banner = attach_banner_to_main(parent, theme, tracker=tracker)
        save_btn.config(state=tk.DISABLED)
        cancel_btn.config(state=tk.DISABLED)
        try:
            session = create_workout_session(
                repo,
                session_date,
                [item],
                notes=notes,
            )
        except ValueError as exc:
            if _widget_exists(dialog):
                save_btn.config(state=tk.NORMAL)
                cancel_btn.config(state=tk.NORMAL)
            messagebox.showwarning("Cannot log", str(exc), parent=dialog)
            return
        except Exception as exc:  # noqa: BLE001
            if _widget_exists(dialog):
                save_btn.config(state=tk.NORMAL)
                cancel_btn.config(state=tk.NORMAL)
            if is_fitness_db_lock_error(exc):
                main_banner.show_error(
                    f"Could not save workout: {exc}",
                    file_name=fitness_db_file_label(repo),
                )
            else:
                messagebox.showwarning("Cannot log", str(exc), parent=dialog)
            return

        session_id = session.id
        dialog._integral_log_save_in_progress = True

        def after_persist(ok: bool, err: BaseException | None) -> None:
            dialog._integral_log_save_in_progress = False
            if not ok:
                undo_workout_session_log(
                    repo,
                    session_id,
                    exercise_ids=exercise_ids,
                    progress_snapshots=progress_before,
                    entries=tracker.entries if tracker is not None else None,
                    body_presence_snapshot=body_before,
                    session_date=session_date,
                )
                if tracker is not None:
                    tracker._invalidate_caches()
                    tracker.refresh_dashboard()
                    tracker._refresh_workout_history_view()
                if _widget_exists(dialog):
                    save_btn.config(state=tk.NORMAL)
                    cancel_btn.config(state=tk.NORMAL)
                detail = str(err) if err else "Could not save your data."
                main_banner.show_error(f"Save failed: {detail}", file_name="data.json")
                return

            if _widget_exists(dialog):
                dialog.destroy()
            if on_saved:
                on_saved()
            progress = repo.get_user_progress(exercise_id)
            status = progress.status if progress else "logged"
            main_banner.show_success(f"{exercise.name}: {status}")

        if on_session_saved is not None:
            on_session_saved(session_date, on_complete=after_persist)
        else:
            try:
                data = storage.load()
                data = link_session_to_body_presence(data, session_date)
                storage.save(data)
            except Exception as exc:  # noqa: BLE001
                after_persist(False, exc)
            else:
                after_persist(True, None)

    save_btn = ttk.Button(footer_btns, text="Save Log", style="Accent.TButton", command=save)
    save_btn.pack(side=tk.LEFT, padx=(0, 8))
    cancel_btn = ttk.Button(footer_btns, text="Cancel", command=request_close)
    cancel_btn.pack(side=tk.LEFT)
    dialog.protocol("WM_DELETE_WINDOW", request_close)
    from ui_accent import wire_dialog_accent_keys

    wire_dialog_accent_keys(dialog, save_btn, cancel_btn=cancel_btn)


def repeat_session_into_log(
    parent,
    repo: FitnessRepository,
    session_id: str,
    *,
    tracker=None,
    fitness_settings: dict | None = None,
    theme=None,
    on_session_saved=None,
    on_after_save=None,
    initial_date: str | None = None,
):
    """Queue a past session on the log form without opening a second Toplevel (#259)."""
    import tkinter as tk

    import theme as app_theme

    if theme is None:
        theme = app_theme.get_theme(False)

    existing = None
    if tracker is not None:
        existing = getattr(tracker, "_log_exercise_dialog", None)
    if existing is not None:
        try:
            if existing.winfo_exists():
                existing.lift()
                existing.focus_force()
                repeat_fn = getattr(existing, "_integral_repeat_session", None)
                if callable(repeat_fn):
                    repeat_fn(session_id)
                return existing
        except tk.TclError:
            if tracker is not None:
                tracker._log_exercise_dialog = None

    target = initial_date or datetime.now().strftime("%Y-%m-%d")
    dialog = open_new_session_dialog(
        parent,
        repo,
        initial_date=target,
        prefill_session_id=session_id,
        on_session_saved=on_session_saved,
        on_after_save=on_after_save,
        fitness_settings=fitness_settings,
        theme=theme,
        tracker=tracker,
    )
    if tracker is not None:
        tracker._log_exercise_dialog = dialog

        def clear_log_dialog_ref(_event: tk.Event | None = None) -> None:
            if getattr(tracker, "_log_exercise_dialog", None) is dialog:
                tracker._log_exercise_dialog = None

        dialog.bind("<Destroy>", clear_log_dialog_ref, add="+")
    return dialog


REPLACE_QUEUED_SETS_QUESTION = "Replace queued sets with your last session?"


def open_new_session_dialog(
    parent,
    repo: FitnessRepository,
    *,
    initial_date: str | None = None,
    prefill_session_id: str | None = None,
    on_session_saved=None,
    on_after_save=None,
    fitness_settings: dict | None = None,
    theme=None,
    tracker=None,
):
    """Open the multi-exercise workout session logger (usable outside Fitness Hub)."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    import theme as app_theme
    import ui_scroll

    if theme is None:
        theme = app_theme.get_theme(False)

    workout_fitness_settings = fitness_settings or getattr(repo, "fitness_settings", None)

    if tracker is not None:
        existing = getattr(tracker, "_log_exercise_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_force()
                    if prefill_session_id:
                        repeat_fn = getattr(existing, "_integral_repeat_session", None)
                        if callable(repeat_fn):
                            repeat_fn(prefill_session_id)
                    return existing
            except tk.TclError:
                pass

    dialog = tk.Toplevel(parent)
    dialog.title("Log Exercise Session")
    dialog.geometry("560x720")
    dialog.minsize(500, 520)
    dialog.transient(parent)
    if tracker is not None:
        from ui_modal_grab import modal_grab_set

        modal_grab_set(tracker, dialog, parent=parent)
    else:
        dialog.grab_set()
    dialog.configure(bg=theme["bg"])

    btn_row = ttk.Frame(dialog, padding=10)
    btn_row.pack(side=tk.BOTTOM, fill=tk.X)
    repeat_row = ttk.Frame(dialog, padding=(10, 4))
    repeat_row.pack(side=tk.BOTTOM, fill=tk.X)
    save_session_btn = ttk.Button(btn_row, text="Save Session", style="Accent.TButton")

    from inline_validation import make_inline_error_label, set_field_error
    from status_banner import _widget_exists, attach_banner_to_main

    form_edited = {"value": False}
    compare_session_ref: dict = {"id": None}
    prefill_notes: list[str] = []
    repeat_prefill_loaded = {"value": False}
    confirm_state: dict = {"mode": None}
    pending_save_split: dict = {"allowed": [], "locked": []}

    def mark_edited(*_args) -> None:
        form_edited["value"] = True

    confirm_frame = ttk.Frame(dialog, padding=20)
    confirm_title = ttk.Label(confirm_frame, text="", font=("Helvetica", 12, "bold"))
    confirm_title.pack(anchor="w", pady=(0, 8))
    confirm_body = tk.Label(
        confirm_frame,
        text="",
        justify=tk.LEFT,
        bg=theme["bg"],
        fg=theme.get("text", "#111827"),
        wraplength=480,
        font=("Helvetica", 10),
    )
    confirm_body.pack(anchor="w", fill=tk.X, pady=(0, 16))
    confirm_btn_row = ttk.Frame(confirm_frame)
    confirm_btn_row.pack(anchor="w")

    def _hide_confirm_panel() -> None:
        confirm_state["mode"] = None
        confirm_frame.pack_forget()
        confirm_btn_row.pack_forget()
        for child in confirm_btn_row.winfo_children():
            child.destroy()
        outer.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        repeat_row.pack(side=tk.BOTTOM, fill=tk.X)
        btn_row.pack(side=tk.BOTTOM, fill=tk.X)

    def _show_confirm_panel(*, title: str, body: str, default_btn: ttk.Button) -> None:
        confirm_state["mode"] = "active"
        confirm_title.config(text=title)
        confirm_body.config(text=body)
        outer.pack_forget()
        repeat_row.pack_forget()
        btn_row.pack_forget()
        confirm_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        confirm_btn_row.pack(anchor="w")
        dialog.after_idle(lambda: default_btn.focus_set())

    def _confirm_escape_keep(_event: tk.Event | None = None) -> str | None:
        if confirm_state["mode"] != "active":
            return None
        primary = confirm_state.get("escape_action")
        if callable(primary):
            primary()
            return "break"
        return "break"

    dialog.protocol("WM_DELETE_WINDOW", lambda: request_close())

    outer, inner, _canvas = ui_scroll.make_scrollable_frame(
        dialog, theme=theme, chrome_bg=theme["bg"]
    )
    outer.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

    date_var = tk.StringVar(value=initial_date or datetime.now().strftime("%Y-%m-%d"))
    notes_var = tk.StringVar(value="")
    duration_var = tk.IntVar(value=45)
    weight_var = tk.DoubleVar(value=0.0)
    sets_var = tk.IntVar(value=3)
    reps_var = tk.IntVar(value=10)
    hold_var = tk.DoubleVar(value=0.0)
    set_weight_var = tk.DoubleVar(value=0.0)

    form = ttk.Frame(inner, padding=10)
    form.pack(fill=tk.X)
    form_error = make_inline_error_label(form, theme)
    form_error.pack(anchor="w", pady=(0, 4))
    for label, var in [
        ("Date", date_var),
        ("Notes", notes_var),
        ("Duration (min)", duration_var),
        ("Body weight (kg)", weight_var),
    ]:
        row = ttk.Frame(form)
        row.pack(fill=tk.X, pady=3)
        ttk.Label(row, text=f"{label}:", width=16).pack(side=tk.LEFT)
        ttk.Entry(row, textvariable=var, width=28).pack(side=tk.LEFT)
    for _var in (date_var, notes_var, duration_var, weight_var):
        _var.trace_add("write", mark_edited)

    ttk.Label(
        form,
        text=(
            "Search and pick an exercise, then Add for each movement (metrics below). "
            "+ Set copies the last queued row with sets=1 (same exercise). Save Session when done. "
            "Wrong pick? Choose another row, Clear selection, or Remove a queued set — no need to Cancel."
        ),
        wraplength=500,
    ).pack(anchor="w", pady=6)

    pending_sets: list[dict] = []
    picker_ref: dict = {}
    carousel_ref: dict = {}
    last_exercise_id: dict = {"id": ""}

    def session_draft() -> dict:
        from progression.recent_compare import compute_volume_score

        picker = picker_ref.get("picker")
        row = picker["get_selected_row"]() if picker else None
        eid = row["id"] if row else None
        items = [p for p in pending_sets if eid and p.get("exercise_id") == eid]
        form_item = {
            "exercise_id": eid,
            "sets": sets_var.get(),
            "reps": reps_var.get(),
            "weight_kg": set_weight_var.get() if set_weight_var.get() > 0 else None,
            "hold_seconds": hold_var.get() if hold_var.get() > 0 else None,
        }
        score, _kind = compute_volume_score(
            sets=form_item["sets"],
            reps=form_item["reps"],
            weight_kg=form_item["weight_kg"],
            hold_seconds=form_item["hold_seconds"],
        )
        if score is not None:
            def _key(item: dict) -> tuple:
                return (
                    item.get("sets"),
                    item.get("reps"),
                    item.get("weight_kg"),
                    item.get("hold_seconds"),
                )

            # Avoid double-counting after Add leaves the form unchanged.
            if not items or _key(form_item) != _key(items[-1]):
                items = list(items) + [form_item]
        if not items:
            return form_item
        return {"pending_items": items}

    set_frame = ttk.LabelFrame(form, text="Exercise & metrics", padding=8)
    set_frame.pack(fill=tk.BOTH, expand=True, pady=4)

    def on_exercise_picked(row) -> None:
        eid = row["id"] if row else ""
        if eid and eid != last_exercise_id["id"]:
            # Fresh defaults so the previous exercise's numbers are not reused.
            sets_var.set(3)
            reps_var.set(10)
            hold_var.set(0.0)
            set_weight_var.set(0.0)
            last_exercise_id["id"] = eid
        elif not eid:
            last_exercise_id["id"] = ""
        carousel = carousel_ref.get("carousel")
        if carousel is None:
            return
        carousel["load_exercise"](eid or None)
        carousel["refresh_draft"]()

    exercise_rows = list_exercise_rows(repo)
    picker = mount_live_exercise_search(
        set_frame,
        exercise_rows,
        height=9,
        on_selection_change=on_exercise_picked,
        theme=theme,
    )
    picker_ref["picker"] = picker
    picker["container"].pack(fill=tk.BOTH, expand=True, pady=(0, 8))

    carousel = mount_recent_exercise_carousel(
        form,
        repo,
        as_of_getter=lambda: date_var.get(),
        draft_getter=session_draft,
        compare_session_id_ref=compare_session_ref,
    )
    # Place volume strip above Add Set after both exist.
    carousel["frame"].pack_forget()
    carousel["frame"].pack(fill=tk.X, pady=(0, 8), before=set_frame)
    carousel_ref["carousel"] = carousel
    date_var.trace_add("write", lambda *_a: carousel["reload"]())
    for _var in (sets_var, reps_var, hold_var, set_weight_var):
        _var.trace_add("write", lambda *_a: carousel["refresh_draft"]())
    on_exercise_picked(picker["get_selected_row"]())

    metrics = ttk.Frame(set_frame)
    metrics.pack(fill=tk.X)
    metric_prefilled = {"active": False}
    prefill_bg = theme.get("accent_soft", theme.get("surface_alt", "#EEF0F3"))
    normal_field_bg = theme.get("field_bg", theme.get("text_bg", "#FFFFFF"))
    reps_spinbox: tk.Spinbox | None = None
    hold_entry: tk.Entry | None = None
    weight_entry: tk.Entry | None = None

    def apply_metric_prefill_style(prefilled: bool) -> None:
        metric_prefilled["active"] = prefilled
        bg = prefill_bg if prefilled else normal_field_bg
        for widget in (reps_spinbox, hold_entry, weight_entry):
            if widget is None:
                continue
            try:
                widget.configure(background=bg)
            except tk.TclError:
                pass

    metric_prefill_suppress = {"active": False}

    def clear_metric_prefill_style(*_args) -> None:
        if metric_prefill_suppress["active"]:
            return
        if metric_prefilled["active"]:
            apply_metric_prefill_style(False)

    for label, var in [("Sets", sets_var), ("Reps", reps_var)]:
        row = ttk.Frame(metrics)
        row.pack(fill=tk.X, pady=2)
        ttk.Label(row, text=f"{label}:", width=10).pack(side=tk.LEFT)
        spin = tk.Spinbox(row, from_=0, to=999, textvariable=var, width=8)
        spin.pack(side=tk.LEFT)
        if label == "Reps":
            reps_spinbox = spin
    for label, var in [("Hold (sec)", hold_var), ("Weight (kg)", set_weight_var)]:
        row = ttk.Frame(metrics)
        row.pack(fill=tk.X, pady=2)
        ttk.Label(row, text=f"{label}:", width=10).pack(side=tk.LEFT)
        entry = tk.Entry(row, textvariable=var, width=10)
        entry.pack(side=tk.LEFT)
        if label == "Hold (sec)":
            hold_entry = entry
        else:
            weight_entry = entry
    for _var in (sets_var, reps_var, hold_var, set_weight_var):
        _var.trace_add("write", clear_metric_prefill_style)
        _var.trace_add("write", mark_edited)

    queue_heading_row = ttk.Frame(form)
    queue_heading_row.pack(anchor="w", pady=(8, 2), fill=tk.X)
    ttk.Label(queue_heading_row, text="Queued sets (this session)").pack(side=tk.LEFT)
    from_session_hint = ttk.Label(
        queue_heading_row,
        text="From last session",
        style="Muted.TLabel",
    )

    def update_from_session_hint() -> None:
        has_prefilled = any(item.get("prefilled") for item in pending_sets)
        if has_prefilled:
            from_session_hint.pack(side=tk.LEFT, padx=(8, 0))
        else:
            from_session_hint.pack_forget()
            repeat_prefill_loaded["value"] = False

    preview = tk.Listbox(form, height=6, exportselection=False)
    app_theme.style_listbox(preview, theme)
    preview.pack(fill=tk.BOTH, expand=True, pady=(0, 4))
    ui_scroll.bind_mousewheel(preview, preview.yview)

    draft_btns = ttk.Frame(form)
    draft_btns.pack(fill=tk.X, pady=(0, 4))

    from ui_wrapped_checkbutton import bind_label_wraplength

    replace_row = ttk.Frame(form)
    replace_question_label = ttk.Label(
        replace_row,
        text=REPLACE_QUEUED_SETS_QUESTION,
        justify=tk.LEFT,
    )
    replace_question_label.pack(anchor="w", fill=tk.X)
    bind_label_wraplength(replace_question_label)
    replace_btn_row = ttk.Frame(replace_row)
    replace_btn_row.pack(anchor="w", fill=tk.X, pady=(4, 0))

    def rebuild_preview() -> None:
        refresh_pending_set_lock_metadata(
            repo, pending_sets, fitness_settings=workout_fitness_settings
        )
        preview.delete(0, tk.END)
        muted_fg = theme.get("muted", "#6B7280")
        for item in pending_sets:
            preview.insert(tk.END, format_pending_set_line(item))
            if item.get("log_allowed") is False:
                preview.itemconfig(tk.END, fg=muted_fg)
        update_from_session_hint()
        if pending_sets:
            copy_set_btn.config(state=tk.NORMAL)
        else:
            copy_set_btn.config(state=tk.DISABLED)

    def focus_reps_selected() -> None:
        if reps_spinbox is None:
            return
        try:
            reps_spinbox.focus_set()
            reps_spinbox.selection_range(0, tk.END)
        except tk.TclError:
            pass

    def add_set(*, from_enter: bool = False, copy_previous: bool = False):
        row = picker["get_selected_row"]()
        item = copy_previous_pending_set_item(
            pending_sets,
            picker_row=row,
            sets_var=sets_var,
            reps_var=reps_var,
            hold_var=hold_var,
            set_weight_var=set_weight_var,
            copy_previous=copy_previous,
        )
        if item is None:
            if copy_previous:
                set_field_error(
                    form_error,
                    "Queue at least one set with Add before using + Set.",
                )
            else:
                set_field_error(
                    form_error,
                    "Select an exercise from the search list before adding a set.",
                )
            try:
                picker["search_entry"].focus_set()
            except (KeyError, tk.TclError):
                pass
            return
        set_field_error(form_error, None)
        pending_sets.append(item)
        mark_edited()
        rebuild_preview()
        carousel["refresh_draft"]()
        if from_enter or pending_sets:
            focus_reps_selected()

    def on_metric_return(_event=None):
        add_set(from_enter=True)
        return "break"

    if hold_entry is not None:
        hold_entry.bind("<Return>", on_metric_return)
    if weight_entry is not None:
        weight_entry.bind("<Return>", on_metric_return)

    repeat_status = tk.StringVar(value="")
    pending_repeat: dict = {"session_id": None, "family": None}

    def _apply_prefill_items(
        items: list[dict],
        source_session,
        source_id: str | None,
        notes: list[str],
    ) -> None:
        pending_sets.clear()
        pending_sets.extend(items)
        compare_session_ref["id"] = source_id
        prefill_notes.clear()
        prefill_notes.extend(notes)
        combined_msg = "; ".join(notes) if notes else None
        if source_session is not None and source_session.notes:
            notes_var.set(source_session.notes)
        if source_session is not None:
            from progression.session_repeat import format_repeat_queued_note, session_type_label_for_id

            type_label = session_type_label_for_id(repo, source_session.id)
            repeat_status.set(
                format_repeat_queued_note(len(items), source_session, type_label)
            )
        if combined_msg:
            set_field_error(form_error, combined_msg)
        else:
            set_field_error(form_error, None)
        metric_prefill_suppress["active"] = True
        try:
            if items:
                first = items[0]
                sets_var.set(first.get("sets", 1))
                reps_var.set(first.get("reps", 10))
                hold_var.set(first.get("hold_seconds") or 0.0)
                set_weight_var.set(first.get("weight_kg") or 0.0)
        finally:
            metric_prefill_suppress["active"] = False
        repeat_prefill_loaded["value"] = bool(items)
        mark_edited()
        apply_metric_prefill_style(any(it.get("prefilled") for it in items))
        rebuild_preview()
        carousel["reload"]()
        if pending_sets:
            preview.selection_clear(0, tk.END)
            preview.selection_set(0)
            preview.see(0)
            preview.focus_set()

    def apply_session_prefill(
        *,
        session_id: str | None = None,
        family: str | None = None,
        force: bool = False,
    ) -> None:
        if session_id is None and not repeat_state["enabled"]:
            return
        if pending_sets and not force:
            pending_repeat["session_id"] = session_id
            pending_repeat["family"] = family
            replace_row.pack(fill=tk.X, pady=(0, 6), before=draft_btns)
            return
        replace_row.pack_forget()
        log_date = date_var.get().strip()
        source_session = None
        if session_id:
            items, source_session, notes = prefill_from_session(repo, session_id)
            source_id = session_id if items or source_session else None
        else:
            items, source_id, notes = prefill_from_latest_session(
                repo, exclude_date=log_date, family=family
            )
            if source_id:
                source_session = repo.get_workout_session(source_id)
        items = enrich_prefill_pending_items(repo, items)
        if not items:
            fam_key = (family or "").strip()
            if fam_key:
                from fitness_programs import format_family_label

                set_field_error(
                    form_error,
                    f"No {format_family_label(fam_key)} session to repeat yet.",
                )
            elif notes:
                set_field_error(form_error, "; ".join(notes))
            elif session_id is None:
                set_field_error(form_error, "No prior session to repeat.")
            return
        _apply_prefill_items(items, source_session, source_id, notes)

    def confirm_replace() -> None:
        replace_row.pack_forget()
        apply_session_prefill(
            session_id=pending_repeat.get("session_id"),
            family=pending_repeat.get("family"),
            force=True,
        )

    def dismiss_replace() -> None:
        replace_row.pack_forget()

    def _on_escape_replace_bar(_event=None):
        if confirm_state["mode"] == "active":
            return None
        try:
            if replace_row.winfo_ismapped():
                dismiss_replace()
                return "break"
        except tk.TclError:
            pass
        return None

    def _on_return_replace_bar(_event=None):
        if confirm_state["mode"] == "active":
            return None
        try:
            if replace_row.winfo_ismapped():
                confirm_replace()
                return "break"
        except tk.TclError:
            pass
        return None

    dialog.bind("<Escape>", _on_escape_replace_bar, add="+")
    dialog.bind("<Return>", _on_return_replace_bar, add="+")
    ttk.Button(replace_btn_row, text="Replace", command=confirm_replace).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(replace_btn_row, text="Keep current", command=dismiss_replace).pack(side=tk.LEFT)

    def remove_selected_set() -> None:
        selection = preview.curselection()
        if not selection:
            messagebox.showinfo(
                "Queued sets",
                "Select a queued set in the list, then Remove selected set.",
                parent=dialog,
            )
            return
        if remove_pending_set_at(pending_sets, int(selection[0])):
            mark_edited()
            for item in pending_sets:
                item.pop("prefilled", None)
            apply_metric_prefill_style(False)
            rebuild_preview()
            carousel["refresh_draft"]()

    def clear_exercise_selection() -> None:
        picker["clear_selection"]()
        picker["search_entry"].focus_set()

    picker["listbox"].bind("<Double-1>", lambda _e: add_set())
    preview.bind("<Delete>", lambda _e: remove_selected_set())

    ttk.Button(draft_btns, text="Remove selected set", command=remove_selected_set).pack(
        side=tk.LEFT
    )
    ttk.Button(
        draft_btns, text="Clear exercise selection", command=clear_exercise_selection
    ).pack(side=tk.LEFT, padx=6)

    def dismiss_discard_confirm() -> None:
        _hide_confirm_panel()

    def confirm_discard_workout() -> None:
        _hide_confirm_panel()
        dialog.destroy()

    def show_discard_confirm() -> None:
        if repeat_prefill_loaded["value"] and pending_sets:
            count = len(pending_sets)
            noun = "exercise" if count == 1 else "exercises"
            body = (
                f"The {count} {noun} loaded from your last session haven't been saved."
            )
        else:
            body = "You have unsaved changes. Discard this workout log?"
        keep_btn = ttk.Button(
            confirm_btn_row,
            text="Keep working",
            style="Accent.TButton",
            command=dismiss_discard_confirm,
        )
        discard_btn = ttk.Button(
            confirm_btn_row,
            text="Discard",
            command=confirm_discard_workout,
        )
        keep_btn.pack(side=tk.LEFT, padx=(0, 8))
        discard_btn.pack(side=tk.LEFT)
        confirm_state["escape_action"] = dismiss_discard_confirm
        _show_confirm_panel(
            title="Discard this workout?",
            body=body,
            default_btn=keep_btn,
        )

    def dismiss_save_locked_confirm() -> None:
        _hide_confirm_panel()

    def confirm_save_allowed_only() -> None:
        allowed = list(pending_save_split["allowed"])
        locked = list(pending_save_split["locked"])
        _hide_confirm_panel()
        _commit_workout_save(allowed, left_out=locked)

    def show_save_locked_confirm(allowed: list[dict], locked: list[dict]) -> None:
        pending_save_split["allowed"] = allowed
        pending_save_split["locked"] = locked
        total = len(allowed) + len(locked)
        body = format_save_locked_confirm_body(locked, len(allowed))
        back_btn = ttk.Button(
            confirm_btn_row,
            text="Back",
            command=dismiss_save_locked_confirm,
        )
        save_btn = ttk.Button(
            confirm_btn_row,
            text=f"Save {len(allowed)} exercises",
            style="Accent.TButton",
            command=confirm_save_allowed_only,
        )
        back_btn.pack(side=tk.LEFT, padx=(0, 8))
        save_btn.pack(side=tk.LEFT)
        confirm_state["escape_action"] = dismiss_save_locked_confirm
        _show_confirm_panel(
            title=f"Save {len(allowed)} of {total} exercises?",
            body=body,
            default_btn=back_btn,
        )

    def _commit_workout_save(items: list[dict], *, left_out: list[dict]) -> None:
        if getattr(dialog, "_integral_log_save_in_progress", False):
            return
        if not items:
            return
        set_field_error(form_error, None)
        session_date = date_var.get().strip()
        strips = (
            "prefilled",
            "exercise_note",
            "log_allowed",
            "lock_finish_phrase",
        )
        sets_payload = [
            {k: v for k, v in item.items() if k not in strips} for item in items
        ]
        exercise_ids = list(dict.fromkeys(item["exercise_id"] for item in sets_payload))
        progress_before = snapshot_exercise_progress_for_session(repo, exercise_ids)
        if tracker is not None:
            body_before = snapshot_body_presence_entry(tracker.entries, session_date)
        else:
            stored = storage.load()
            body_before = snapshot_body_presence_entry(stored.get("entries", {}), session_date)
        main_banner = attach_banner_to_main(parent, theme, tracker=tracker)
        save_session_btn.config(state=tk.DISABLED)
        cancel_session_btn.config(state=tk.DISABLED)

        try:
            session = create_workout_session(
                repo,
                session_date,
                sets_payload,
                notes=notes_var.get().strip(),
                duration_minutes=duration_var.get() or None,
                body_weight_kg=weight_var.get() if weight_var.get() > 0 else None,
            )
        except Exception as exc:  # noqa: BLE001
            if _widget_exists(dialog):
                save_session_btn.config(state=tk.NORMAL)
                cancel_session_btn.config(state=tk.NORMAL)
            if is_fitness_db_lock_error(exc):
                main_banner.show_error(
                    f"Could not save workout: {exc}",
                    file_name=fitness_db_file_label(repo),
                )
            else:
                set_field_error(form_error, str(exc))
            return

        session_id = session.id
        dialog._integral_log_save_in_progress = True

        def after_persist(ok: bool, err: BaseException | None) -> None:
            dialog._integral_log_save_in_progress = False
            if not ok:
                undo_workout_session_log(
                    repo,
                    session_id,
                    exercise_ids=exercise_ids,
                    progress_snapshots=progress_before,
                    entries=tracker.entries if tracker is not None else None,
                    body_presence_snapshot=body_before,
                    session_date=session_date,
                )
                if tracker is not None:
                    tracker._invalidate_caches()
                    tracker.refresh_dashboard()
                    tracker._refresh_workout_history_view()
                if _widget_exists(dialog):
                    save_session_btn.config(state=tk.NORMAL)
                    cancel_session_btn.config(state=tk.NORMAL)
                detail = str(err) if err else "Could not save your data."
                main_banner.show_error(f"Save failed: {detail}", file_name="data.json")
                return

            if _widget_exists(dialog):
                dialog.destroy()
            if on_after_save:
                on_after_save()
            if tracker is not None:
                tracker._refresh_workout_history_view()

            def undo_session() -> None:
                undo_workout_session_log(
                    repo,
                    session_id,
                    exercise_ids=exercise_ids,
                    progress_snapshots=progress_before,
                    entries=tracker.entries if tracker is not None else None,
                    body_presence_snapshot=body_before,
                    session_date=session_date,
                )
                if tracker is not None:
                    tracker._invalidate_caches()
                    tracker.refresh_dashboard()
                    tracker._refresh_workout_history_view()
                    tracker.save_data(recompute_fitness=True, flush=True)
                elif on_session_saved is None:
                    from progression.sessions import restore_body_presence_entry

                    data = storage.load()
                    entries = data.setdefault("entries", {})
                    restore_body_presence_entry(entries, session_date, body_before)
                    storage.save(data)

            saved_n = len(sets_payload)
            success_msg = f"Workout saved for {session_date}."
            if left_out:
                success_msg = (
                    f"Saved {saved_n} exercise{'s' if saved_n != 1 else ''}. "
                    f"{format_partial_save_success_suffix(left_out)}"
                )
            main_banner.show_success(
                success_msg,
                undo_label="Undo",
                undo_callback=undo_session,
                auto_hide_ms=0 if left_out else None,
                closable=bool(left_out),
            )

        if on_session_saved is not None:
            on_session_saved(session_date, on_complete=after_persist)
        else:
            try:
                data = storage.load()
                data = link_session_to_body_presence(data, session_date)
                storage.save(data)
            except Exception as exc:  # noqa: BLE001
                after_persist(False, exc)
            else:
                after_persist(True, None)

    def request_close() -> None:
        if getattr(dialog, "_integral_log_save_in_progress", False):
            return
        if confirm_state["mode"] == "active":
            escape_action = confirm_state.get("escape_action")
            if callable(escape_action):
                escape_action()
            return
        if not pending_sets:
            dialog.destroy()
            return
        if form_edited["value"]:
            show_discard_confirm()
            return
        dialog.destroy()

    def save_session():
        if getattr(dialog, "_integral_log_save_in_progress", False):
            return
        if confirm_state["mode"] == "active":
            return
        if not pending_sets:
            set_field_error(form_error, "Add at least one set before saving the session.")
            try:
                preview.focus_set()
            except tk.TclError:
                pass
            return
        refresh_pending_set_lock_metadata(
            repo, pending_sets, fitness_settings=workout_fitness_settings
        )
        allowed, locked = partition_pending_sets_for_save(
            repo, pending_sets, fitness_settings=workout_fitness_settings
        )
        if not allowed:
            set_field_error(
                form_error,
                "Every queued exercise is still locked. Remove locked rows or finish earlier steps.",
            )
            return
        if locked:
            show_save_locked_confirm(allowed, locked)
            return
        _commit_workout_save(pending_sets, left_out=[])

    repeat_state = {"enabled": find_latest_session_for_repeat(repo, exclude_date=date_var.get().strip()) is not None}

    from fitness_repeat_ui import (
        RecentSessionsOverlay,
        build_repeat_type_menu,
        default_last_overall_session_id,
        last_of_type_menu_entries,
        repeatable_rows,
    )
    from progression.session_repeat import format_date_display

    recent_overlay = RecentSessionsOverlay(
        dialog,
        theme,
        on_pick=lambda sid: apply_session_prefill(session_id=sid, force=False),
        on_close=lambda: None,
        default_session_id=default_last_overall_session_id(
            repo, exclude_date=date_var.get().strip()
        ),
    )

    def refresh_repeat_availability(*_args) -> None:
        log_date = date_var.get().strip()
        has_source = find_latest_session_for_repeat(repo, exclude_date=log_date) is not None
        repeat_state["enabled"] = has_source
        if has_source:
            repeat_btn.config(state=tk.NORMAL)
            caret_btn.config(state=tk.NORMAL)
            repeat_hint.set("")
            latest = find_latest_session_for_repeat(repo, exclude_date=log_date)
            if latest is not None:
                repeat_status.set(
                    f"No type selected. Alt+R uses {format_date_display(latest.date)}."
                )
        else:
            repeat_btn.config(state=tk.DISABLED)
            caret_btn.config(state=tk.DISABLED)
            repeat_hint.set("Log at least one workout on another day to enable Repeat.")
            repeat_status.set("")

    def open_recent_overlay() -> None:
        log_date = date_var.get().strip()
        rows = repeatable_rows(repo, log_date)
        if not rows:
            return
        default_id = default_last_overall_session_id(repo, exclude_date=log_date)
        recent_overlay._default_session_id = default_id  # noqa: SLF001
        recent_overlay.show(caret_btn, rows)

    def open_history_picker(family: str | None) -> None:
        from workout_history_ui import WorkoutHistoryView

        try:
            dialog.grab_release()
        except tk.TclError:
            pass

        hist = tk.Toplevel(dialog)
        hist.title("Workout History")
        hist.geometry("1000x600")
        hist.minsize(800, 500)
        hist.configure(bg=theme["bg"])
        hist.transient(dialog)

        def on_repeat_from_history(session_id: str) -> None:
            apply_session_prefill(session_id=session_id, force=False)

        history_view = WorkoutHistoryView(
            parent=hist,
            repo=repo,
            theme=theme,
            on_repeat_session=on_repeat_from_history,
            family_filter=family,
        )

        def on_close() -> None:
            history_view.destroy()
            hist.destroy()
            try:
                if dialog.winfo_exists():
                    if tracker is not None:
                        from ui_modal_grab import modal_grab_set

                        modal_grab_set(tracker, dialog, parent=parent)
                    else:
                        dialog.grab_set()
                    dialog.lift()
            except tk.TclError:
                pass

        hist.protocol("WM_DELETE_WINDOW", on_close)

    type_menu_holder: dict = {"menu": None}

    def refresh_type_menu() -> None:
        entries = last_of_type_menu_entries(repo, exclude_date=date_var.get().strip())
        menu = build_repeat_type_menu(
            dialog,
            entries,
            on_pick_session=lambda sid: apply_session_prefill(session_id=sid, force=False),
            on_pick_history=lambda: open_history_picker(None),
        )
        old = type_menu_holder.get("menu")
        if old is not None:
            try:
                old.destroy()
            except tk.TclError:
                pass
        type_menu_holder["menu"] = menu

    def show_type_menu(event) -> None:
        menu = type_menu_holder.get("menu")
        if menu is not None:
            menu.tk_popup(event.x_root, event.y_root)

    repeat_btn = ttk.Button(
        repeat_row,
        text="Repeat last session",
        command=lambda: apply_session_prefill(session_id=None, force=False),
        underline=0,
    )
    caret_btn = ttk.Button(repeat_row, text="▾", width=3, command=open_recent_overlay)
    repeat_hint = tk.StringVar(value="")
    if not repeat_state["enabled"]:
        repeat_btn.config(state=tk.DISABLED)
        caret_btn.config(state=tk.DISABLED)
        repeat_hint.set("Log at least one workout on another day to enable Repeat.")
    repeat_btn.pack(side=tk.LEFT, padx=(0, 2))
    caret_btn.pack(side=tk.LEFT, padx=(0, 8))
    caret_btn.bind("<Button-3>", show_type_menu)
    repeat_btn.bind("<Button-3>", show_type_menu)
    ttk.Label(repeat_row, textvariable=repeat_hint, style="Muted.TLabel").pack(
        side=tk.LEFT, padx=(0, 8)
    )
    ttk.Label(repeat_row, textvariable=repeat_status, style="Muted.TLabel").pack(
        side=tk.LEFT, padx=(0, 8)
    )
    refresh_type_menu()

    cancel_session_btn = ttk.Button(btn_row, text="Cancel", command=request_close)
    save_session_btn.config(command=save_session)
    add_exercise_btn = ttk.Button(
        btn_row, text="Add", command=lambda: add_set(copy_previous=False)
    )
    add_exercise_btn.pack(side=tk.LEFT, padx=(0, 4))
    copy_set_btn = ttk.Button(
        btn_row, text="+ Set", command=lambda: add_set(copy_previous=True)
    )
    copy_set_btn.pack(side=tk.LEFT)
    copy_set_btn.config(state=tk.DISABLED)
    save_session_btn.pack(side=tk.LEFT, padx=8)
    cancel_session_btn.pack(side=tk.LEFT)
    date_var.trace_add("write", refresh_repeat_availability)
    refresh_repeat_availability()
    from ui_accent import wire_escape_cancel

    wire_escape_cancel(dialog, cancel_btn=cancel_session_btn)

    def on_dialog_return(event: tk.Event) -> str | None:
        if confirm_state["mode"] == "active":
            escape_action = confirm_state.get("escape_action")
            if callable(escape_action):
                escape_action()
            return "break"
        replace_choose = _on_return_replace_bar()
        if replace_choose == "break":
            return "break"
        focus = event.widget
        if focus is not None:
            try:
                if focus.winfo_class() in ("Text", "ScrolledText", "Scrolledtext"):
                    return None
            except tk.TclError:
                pass
        try:
            save_session_btn.invoke()
        except tk.TclError:
            pass
        return "break"

    dialog.bind("<Return>", on_dialog_return, add="+")
    dialog.bind("<KP_Enter>", on_dialog_return, add="+")
    dialog.bind("<Escape>", _confirm_escape_keep, add="+")

    def on_ctrl_save(_event=None):
        save_session()
        return "break"

    dialog.bind("<Control-s>", on_ctrl_save, add="+")
    dialog.bind("<Control-S>", on_ctrl_save, add="+")
    dialog.bind("<Control-Return>", on_ctrl_save, add="+")
    dialog.bind(
        "<Alt-r>",
        lambda _e: (apply_session_prefill(session_id=None, force=False), "break"),
        add="+",
    )
    dialog.bind(
        "<Alt-R>",
        lambda _e: (apply_session_prefill(session_id=None, force=False), "break"),
        add="+",
    )

    dialog._integral_repeat_session = lambda session_id: apply_session_prefill(
        session_id=session_id, force=False
    )

    def _maybe_initial_prefill() -> None:
        if prefill_session_id:
            apply_session_prefill(session_id=prefill_session_id, force=False)

    dialog.after_idle(_maybe_initial_prefill)
    date_var.trace_add("write", lambda *_a: refresh_type_menu())

    if tracker is not None:
        tracker._log_exercise_dialog = dialog

        def clear_log_dialog_ref(_event: tk.Event | None = None) -> None:
            if getattr(tracker, "_log_exercise_dialog", None) is dialog:
                tracker._log_exercise_dialog = None

        dialog.bind("<Destroy>", clear_log_dialog_ref, add="+")

    return dialog


def open_placement_dialog(
    parent,
    *,
    program: dict,
    repo: FitnessRepository,
    settings: dict,
    on_fitness_settings_changed,
    refresh_list,
    tracker=None,
    grab_parent=None,
) -> tk.Toplevel:
    """Set Starting Step placement dialog (sequential CC-style programs)."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    import ui_scroll
    from progression.fitness_settings import PLACEMENT_WARNING
    from progression.placement import apply_program_placement, program_key
    from ui_wrapped_checkbutton import (
        bind_label_wraplength,
        create_wrapped_checkbutton_row,
        guarded_dialog_build,
    )

    dialog, inner, footer, _canvas, _refresh = ui_scroll.create_dialog_shell(
        parent,
        title=f"Set Starting Step — {program['title']}",
        geometry="560x480",
        minsize=(480, 360),
        grab=True,
        tracker=tracker,
        grab_parent=grab_parent or parent,
    )
    with guarded_dialog_build(dialog, modal_grab=True):
        warning = ttk.Label(
            inner, text=PLACEMENT_WARNING, style="Muted.TLabel", justify=tk.LEFT
        )
        warning.pack(anchor="w", fill=tk.X, padx=16, pady=(16, 12))

        step_values = [step.get("step") for step in program["steps"] if step.get("step")]
        current = next(
            (
                step.get("step")
                for step in program["steps"]
                if step.get("status") in {"available", "in_progress"}
            ),
            step_values[0] if step_values else 1,
        )
        step_var = tk.IntVar(master=dialog, value=current or 1)
        ttk.Label(inner, text="I am currently working at step:").pack(anchor="w", padx=16)
        ttk.Spinbox(
            inner,
            from_=min(step_values) if step_values else 1,
            to=max(step_values) if step_values else 10,
            textvariable=step_var,
            width=8,
        ).pack(anchor="w", padx=16, pady=6)

        confirm_var = tk.BooleanVar(master=dialog, value=False)
        _row, confirm_chk, confirm_lbl = create_wrapped_checkbutton_row(
            inner,
            text=(
                "I have prior training experience and understand the risks of skipping foundational work"
            ),
            variable=confirm_var,
        )
        _row.pack(anchor="w", fill=tk.X, padx=16, pady=12)

        bind_label_wraplength(warning, confirm_lbl)

        def apply_placement() -> None:
            if not confirm_var.get():
                messagebox.showwarning(
                    "Confirm experience",
                    "Please confirm you understand the risks before overriding placement.",
                    parent=dialog,
                )
                return
            target = int(step_var.get())
            apply_program_placement(repo, program["source_book"], program["family"], target)
            key = program_key(program["source_book"], program["family"])
            placements = dict(settings.get("placements") or {})
            placements[key] = target
            settings["placements"] = placements
            repo.fitness_settings = settings
            if on_fitness_settings_changed:
                on_fitness_settings_changed(settings)
            dialog.destroy()
            refresh_list()
            messagebox.showinfo(
                "Placement updated",
                f"Set {program['title']} to step {target}. Earlier steps marked complete; later steps stay locked.",
                parent=parent,
            )

        cancel_placement_btn = ttk.Button(footer, text="Cancel", command=dialog.destroy)
        cancel_placement_btn.pack(side=tk.RIGHT, padx=(8, 0))
        apply_btn = ttk.Button(
            footer, text="Apply Placement", style="Accent.TButton", command=apply_placement
        )
        apply_btn.pack(side=tk.RIGHT)
        from ui_accent import wire_dialog_accent_keys

        wire_dialog_accent_keys(dialog, apply_btn, cancel_btn=cancel_placement_btn)

    return dialog


def show_fitness_window(
    root,
    on_session_saved=None,
    theme=None,
    *,
    fitness_settings: dict | None = None,
    on_fitness_settings_changed=None,
    on_log_practice=None,
    tracker=None,
):
    import tkinter as tk
    from tkinter import messagebox, scrolledtext, ttk

    import body_composition_ui
    import fitness_programs
    import theme as app_theme
    import ui_scroll
    from progression.advancement import format_advancement_hint
    from progression.engine import exercise_log_allowed
    from progression.fitness_settings import (
        LOCK_BYPASS_WARNING,
        get_fitness_settings,
        progression_locks_enabled,
    )
    from progression.placement import is_sequential_program
    from progression.video_catalog import get_exercise_video, open_exercise_video

    settings = get_fitness_settings({"fitness": fitness_settings or {}})
    repo = get_profile_repo(settings)
    ensure_fitness_seeded(repo, settings)

    if theme is None:
        theme = app_theme.get_theme(False)

    win = tk.Toplevel(root)
    win.title("Fitness Hub")
    win.geometry("1100x720")
    win.minsize(800, 520)
    win.transient(root)
    win.configure(bg=theme["bg"])
    app_theme.apply_theme(win, theme)

    footer = ttk.Frame(win, padding=12)
    footer.pack(side=tk.BOTTOM, fill=tk.X)
    ttk.Separator(footer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 10))
    nav_host, btn_bar, _nav_canvas = ui_scroll.make_horizontal_scroll_row(
        footer,
        height=40,
        overflow_hint="Scroll for more →",
        theme=theme,
    )
    nav_host.pack(fill=tk.X)

    header = ttk.Frame(win, padding=(16, 14, 16, 8))
    header.pack(side=tk.TOP, fill=tk.X)
    ttk.Label(header, text="Fitness Hub", style="Title.TLabel").pack(anchor="w")
    ttk.Label(
        header,
        text="Expand a book (CC1, SS, …), then a program (Pull, Push, …), then pick a step.",
        style="Muted.TLabel",
        wraplength=900,
    ).pack(anchor="w", pady=(4, 0))

    filter_frame = ttk.LabelFrame(header, text="Search steps", padding=10, style="Card.TLabelframe")
    filter_frame.pack(fill=tk.X, pady=(10, 0))
    search_var = tk.StringVar(value="")

    search_row = ttk.Frame(filter_frame, style="Surface.TFrame")
    search_row.pack(fill=tk.X)
    search_entry = ttk.Entry(search_row, textvariable=search_var, font=app_theme.FONTS["body"])
    search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
    ttk.Button(search_row, text="Clear", command=lambda: search_var.set("")).pack(side=tk.LEFT)

    body = ttk.Panedwindow(win, orient=tk.HORIZONTAL)
    body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=(0, 4))

    list_frame = ttk.Frame(body, padding=(0, 0, 8, 0))
    body.add(list_frame, weight=3)

    tree = ttk.Treeview(list_frame, columns=("status", "criteria"), show="tree headings")
    tree.heading("#0", text="Book / Program / Step")
    tree.heading("status", text="Status")
    tree.heading("criteria", text="Mastery")
    tree.column("#0", width=360, stretch=True)
    tree.column("status", width=90, anchor="center")
    tree.column("criteria", width=180)
    tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    scroll = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side=tk.RIGHT, fill=tk.Y)
    ui_scroll.configure_treeview_scroll(tree)
    app_theme.configure_fitness_tree_tags(tree, theme)

    detail_frame = ttk.LabelFrame(body, text="Step Detail", padding=12, style="Card.TLabelframe")
    body.add(detail_frame, weight=2)

    detail_title = ttk.Label(
        detail_frame, text="Select a step", style="OnSurfaceSubheading.TLabel", wraplength=320
    )
    detail_title.pack(anchor="w")
    detail_meta = ttk.Label(detail_frame, text="", style="OnSurfaceMuted.TLabel", wraplength=320)
    detail_meta.pack(anchor="w", pady=4)
    detail_criteria = ttk.Label(detail_frame, text="", style="OnSurface.TLabel", wraplength=320)
    detail_criteria.pack(anchor="w", pady=4)
    detail_hint = ttk.Label(detail_frame, text="", style="OnSurfaceMuted.TLabel", wraplength=320)
    detail_hint.pack(anchor="w", pady=(0, 4))
    detail_video = ttk.Label(detail_frame, text="", style="OnSurfaceMuted.TLabel", wraplength=320)
    detail_video.pack(anchor="w", pady=(8, 4))

    detail_btn_row = ttk.Frame(detail_frame)
    detail_btn_row.pack(anchor="w", pady=8)
    video_btn = ttk.Button(detail_btn_row, text="Open Demo Video", state=tk.DISABLED)
    video_btn.pack(side=tk.LEFT)
    log_btn = ttk.Button(detail_btn_row, text="Log This Step", style="Accent.TButton", state=tk.DISABLED)
    log_btn.pack(side=tk.LEFT, padx=8)

    selected_video: dict[str, str] = {}
    step_rows: dict[str, dict] = {}

    def refresh_list():
        nonlocal selected_video, step_rows
        step_rows = {}
        for item in tree.get_children():
            tree.delete(item)

        rows = list_exercise_rows(repo)
        hierarchy = fitness_programs.build_program_hierarchy(rows, expand_current=False)
        hierarchy = fitness_programs.filter_program_hierarchy(hierarchy, search_var.get())

        for book in hierarchy:
            book_id = book["id"]
            tree.insert(
                "",
                tk.END,
                iid=book_id,
                text=book["title"],
                values=("", book.get("subtitle", book["summary"])),
                tags=("book",),
                open=book["expanded"],
            )
            for program in book["programs"]:
                parent_id = f"prog:{program['id']}"
                tree.insert(
                    book_id,
                    tk.END,
                    iid=parent_id,
                    text=program["title"],
                    values=("", program["summary"]),
                    tags=("program",),
                    open=program["expanded"],
                )
                for step in program["steps"]:
                    step = {**step, "is_current": step["id"] == program["current_step_id"]}
                    step_rows[step["id"]] = step
                    criteria = step["criteria"]
                    crit_text = ", ".join(f"{k}={v}" for k, v in criteria.items())
                    tags = [step["status"]]
                    if step["is_current"]:
                        tags.append("current")
                    tree.insert(
                        parent_id,
                        tk.END,
                        iid=step["id"],
                        text=fitness_programs.format_step_label(step),
                        values=(step["status"].replace("_", " "), crit_text),
                        tags=tuple(tags),
                    )

    def show_step_detail(step_id: str | None):
        nonlocal selected_video
        selected_video = {}
        video_btn.configure(state=tk.DISABLED)
        log_btn.configure(state=tk.DISABLED)

        if not step_id or step_id.startswith(("book:", "prog:")) or step_id not in step_rows:
            detail_title.configure(text="Select a step")
            detail_meta.configure(
                text="Expand CC1 (or another book), then a program like Pull, then click a step."
            )
            detail_criteria.configure(text="")
            detail_hint.configure(text="")
            detail_video.configure(text="")
            return

        step = step_rows[step_id]
        exercise = repo.get_exercise(step_id)
        detail_title.configure(text=step["name"])
        detail_meta.configure(
            text=f"{step['source_book']} · Step {step.get('step', '?')} · {step['status'].replace('_', ' ')}"
        )
        detail_criteria.configure(
            text="Progression standard: " + ", ".join(f"{k}={v}" for k, v in step["criteria"].items())
        )
        if exercise:
            detail_hint.configure(
                text=format_advancement_hint(repo, exercise, fitness_settings=settings)
            )
        else:
            detail_hint.configure(text="")

        seed_key = exercise.metadata.get("seed_key", step_id) if exercise else step_id
        video = get_exercise_video(
            seed_key,
            step["source_book"],
            step["family"],
            step["name"],
        )
        if video and video.get("url"):
            selected_video = video
            detail_video.configure(text=f"Reference: {video.get('source', 'Demo')}")
            video_btn.configure(state=tk.NORMAL)
        else:
            detail_video.configure(text="No demo video cataloged yet for this step.")

        can_log = exercise_log_allowed(repo, step_id, fitness_settings=settings)
        if can_log:
            log_btn.configure(state=tk.NORMAL)
        else:
            log_btn.configure(state=tk.DISABLED)
            if progression_locks_enabled(settings):
                detail_hint.configure(
                    text=(
                        (detail_hint.cget("text") + "\n\n") if detail_hint.cget("text") else ""
                    )
                    + "This step is locked until you meet the progression standard on earlier steps."
                )

    def on_tree_select(_event=None):
        selected = tree.selection()
        show_step_detail(selected[0] if selected else None)

    def open_selected_log():
        selected = tree.selection()
        if not selected or selected[0].startswith(("book:", "prog:")):
            messagebox.showinfo("Select Step", "Choose a step under a program to log.")
            return
        open_log_dialog_for_exercise(
            win,
            repo,
            selected[0],
            on_saved=refresh_list,
            on_session_saved=on_session_saved,
            fitness_settings=settings,
            theme=theme,
            tracker=tracker,
        )

    def open_selected_video():
        if selected_video:
            open_exercise_video(selected_video)

    tree.bind("<<TreeviewSelect>>", on_tree_select)
    tree.bind("<Double-1>", lambda _e: open_selected_log())

    video_btn.configure(command=open_selected_video)
    log_btn.configure(command=open_selected_log)

    def open_skill_tree():
        import skill_tree

        skill_tree.show_skill_tree_window(
            win,
            repo,
            on_session_saved=on_session_saved,
            fitness_settings=settings,
            theme=theme,
            tracker=tracker,
        )

    def open_fitness_settings():
        dialog, inner, footer, _canvas, _refresh = ui_scroll.create_dialog_shell(
            win,
            title="Fitness Settings",
            geometry="560x420",
            minsize=(480, 320),
            grab=True,
            tracker=tracker,
            grab_parent=win,
        )

        ttk.Label(inner, text=LOCK_BYPASS_WARNING, wraplength=500, style="Muted.TLabel").pack(
            anchor="w", padx=16, pady=(16, 12)
        )
        bypass_var = tk.BooleanVar(value=bool(settings.get("disable_progression_locks")))
        ttk.Checkbutton(
            inner,
            text="Allow logging any step (bypass progression locks)",
            variable=bypass_var,
        ).pack(anchor="w", padx=16)

        ttk.Separator(inner, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=16, pady=14)
        ttk.Label(
            inner,
            text="Sessions required at progression standard before the next CC-style step unlocks:",
            wraplength=500,
        ).pack(anchor="w", padx=16)
        sessions_var = tk.IntVar(value=int(settings.get("cc_sessions_for_advance", 2)))
        ttk.Spinbox(inner, from_=1, to=5, textvariable=sessions_var, width=6).pack(anchor="w", padx=16, pady=6)

        def save_settings():
            settings["disable_progression_locks"] = bool(bypass_var.get())
            settings["cc_sessions_for_advance"] = max(1, int(sessions_var.get()))
            repo.fitness_settings = settings
            if on_fitness_settings_changed:
                on_fitness_settings_changed(settings)
            dialog.destroy()
            refresh_list()

        cancel_settings_btn = ttk.Button(footer, text="Cancel", command=dialog.destroy)
        cancel_settings_btn.pack(side=tk.RIGHT, padx=(8, 0))
        save_settings_btn = ttk.Button(footer, text="Save", style="Accent.TButton", command=save_settings)
        save_settings_btn.pack(side=tk.RIGHT)
        from ui_accent import wire_dialog_accent_keys

        wire_dialog_accent_keys(dialog, save_settings_btn, cancel_btn=cancel_settings_btn)

    def open_placement_from_selection():
        selected = tree.selection()
        program = None
        if selected and selected[0].startswith("prog:"):
            prog_id = selected[0].removeprefix("prog:")
            for book in fitness_programs.build_program_hierarchy(list_exercise_rows(repo)):
                for item in book["programs"]:
                    if item["id"] == prog_id:
                        program = item
                        break
        elif selected and selected[0] in step_rows:
            step = step_rows[selected[0]]
            for book in fitness_programs.build_program_hierarchy(list_exercise_rows(repo)):
                for item in book["programs"]:
                    if item["source_book"] == step["source_book"] and item["family"] == step["family"]:
                        program = item
                        break

        if program is None:
            messagebox.showinfo(
                "Select a program",
                "Expand a book and select a program (e.g. CC1 → Pull) or a step within it.",
                parent=win,
            )
            return

        if not is_sequential_program(repo, program["source_book"], program["family"]):
            messagebox.showinfo(
                "Not a step ladder",
                "This program does not use sequential step locking — all movements stay available.",
                parent=win,
            )
            return

        open_placement_dialog(
            win,
            program=program,
            repo=repo,
            settings=settings,
            on_fitness_settings_changed=on_fitness_settings_changed,
            refresh_list=refresh_list,
            tracker=tracker,
            grab_parent=win,
        )

    def open_session_dialog():
        open_new_session_dialog(
            win,
            repo,
            on_session_saved=on_session_saved,
            on_after_save=refresh_list,
            fitness_settings=settings,
            theme=theme,
            tracker=tracker,
        )

    _workout_history_window = [None]  # Mutable to capture in closures
    
    def open_workout_history():
        from workout_history_ui import WorkoutHistoryView
        
        # Check if window already exists
        if _workout_history_window[0] and _workout_history_window[0].winfo_exists():
            _workout_history_window[0].lift()
            _workout_history_window[0].focus_set()
            return
        
        hist = tk.Toplevel(win)
        hist.title("Workout History")
        hist.geometry("1000x600")
        hist.minsize(800, 500)
        hist.configure(bg=theme["bg"])
        hist.transient(win)
        _workout_history_window[0] = hist
        
        def on_log_workout_with_refresh():
            open_session_dialog()
            # Refresh history after dialog closes
            hist.after(100, lambda: history_view.refresh() if hist.winfo_exists() else None)
        
        def on_repeat_session(session_id: str) -> None:
            repeat_session_into_log(
                win,
                repo,
                session_id,
                tracker=tracker,
                fitness_settings=settings,
                theme=theme,
                on_session_saved=on_session_saved,
                on_after_save=refresh_list,
            )

        history_view = WorkoutHistoryView(
            parent=hist,
            repo=repo,
            theme=theme,
            on_log_workout=on_log_workout_with_refresh,
            on_repeat_session=on_repeat_session,
        )
        
        def on_close():
            history_view.destroy()
            hist.destroy()
            _workout_history_window[0] = None
        
        hist._on_close_callback = on_close
        hist.protocol("WM_DELETE_WINDOW", on_close)

    search_var.trace_add("write", lambda *_args: refresh_list())
    search_entry.bind("<Return>", lambda _e: refresh_list())
    search_entry.focus_set()

    ttk.Button(btn_bar, text="Log Selected", command=open_selected_log).pack(
        side=tk.LEFT
    )
    ttk.Button(btn_bar, text="New Session", command=open_session_dialog).pack(side=tk.LEFT, padx=6)
    if on_log_practice is not None:
        ttk.Button(
            btn_bar, text="Log Daily Practice", command=lambda: on_log_practice(win)
        ).pack(side=tk.LEFT, padx=6)
    ttk.Button(btn_bar, text="Workout history", command=open_workout_history).pack(side=tk.LEFT, padx=6)
    ttk.Button(
        btn_bar,
        text="Body Composition",
        command=lambda: body_composition_ui.show_body_composition_window(win, repo, tracker=tracker),
    ).pack(side=tk.LEFT, padx=6)
    ttk.Button(btn_bar, text="Skill Tree", command=open_skill_tree).pack(side=tk.LEFT, padx=6)
    ttk.Button(btn_bar, text="Set Starting Step", command=open_placement_from_selection).pack(
        side=tk.LEFT, padx=6
    )
    ttk.Button(btn_bar, text="Fitness Settings", command=open_fitness_settings).pack(side=tk.LEFT, padx=6)
    ttk.Button(btn_bar, text="Refresh", command=refresh_list).pack(side=tk.LEFT, padx=6)

    refresh_list()
