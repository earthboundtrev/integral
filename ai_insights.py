"""Lightweight local AI insights via Ollama (optional dependency)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Literal

import journal
from ollama_failures import (
    OllamaCancelled,
    OllamaConnectionLost,
    OllamaEmptyResponse,
    OllamaFailureKind,
    is_connect_failure,
    ollama_failure_message,
    ollama_failure_runtime_error,
    user_message_for_failure,
)
from ollama_client import (
    DEFAULT_KEEP_ALIVE,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_HOST,
    abort_ollama_chat_stream,
    apply_assistant_settings,
    ensure_remote_host_confirmed,
    get_ollama_client,
    insight_header_lines,
    list_installed_models,
    normalize_assistant_settings,
    ollama_chat,
    remote_confirmation_message,
    remote_host_requires_confirmation,
    start_ollama_daemon,
)
from theme import style_text_widget
from tk_worker import DeliveryGate, get_bridge, post_to_ui, ui_bridge_active

INSIGHT_STREAM_THINKING_DELAY_MS = 180
INSIGHT_STATUS_WRITING = "Writing insight… (Esc or Stop to end)"
INSIGHT_STATUS_STOPPED = "Stopped. Partial answer kept."
INSIGHT_STOP_BTN_TEXT = "Stop"
INSIGHT_THINKING_LINE = "Thinking…"
INSIGHT_JUMP_LATEST_LABEL = "Jump to latest ↓"
INSIGHT_CONNECTION_BANNER = (
    "Connection to Ollama lost. The partial answer is kept below."
)
INSIGHT_THINKING_TAG = "thinking"

MAX_NOTE_CHARS = 140
MAX_JOURNAL_EXCERPTS = 4
MAX_JOURNAL_CHARS = 200
MAX_FITNESS_LINES = 6

INSIGHT_KINDS: dict[str, dict[str, str | int]] = {
    "day_scanner": {
        "label": "Day Scanner",
        "default_days": 1,
        "system": (
            "You are a concise daily review coach for a holistic life tracker. "
            "Scan what was logged today across life domains, journal, and fitness. "
            "Name what is complete, what is missing, and one small action for tonight or tomorrow. "
            "3-5 short paragraphs maximum."
        ),
        "user_intro": (
            "This is a same-day scan of Integral data (18 life domains, journal, fitness). "
            "Summarize today honestly: wins, gaps, energy, and one practical next step. "
            "Do not invent data."
        ),
    },
    "weekly_review": {
        "label": "Weekly Review",
        "default_days": 7,
        "system": (
            "You are a wise, compassionate, concise life coach. Give practical, kind insights "
            "based only on the data provided. Keep responses to 4-8 short paragraphs. "
            "Focus on patterns, wins, gentle suggestions."
        ),
        "user_intro": (
            "Here is recent holistic life data from Integral (18 life domains, journal, fitness). "
            "Give me an honest review with 1-2 concrete next steps. Do not invent data."
        ),
    },
    "emotional_patterns": {
        "label": "Emotional Patterns",
        "default_days": 7,
        "system": (
            "You are a calm, observant coach focused on emotional wellbeing and energy. "
            "Spot patterns in mood, stress, and relational notes. Be kind and specific. "
            "4-6 short paragraphs maximum."
        ),
        "user_intro": (
            "Focus on emotional, relational, burnout, and journal signals in this data. "
            "Name patterns you see and one gentle experiment for the coming week."
        ),
    },
    "energy_burnout": {
        "label": "Energy & Burnout",
        "default_days": 7,
        "system": (
            "You are a burnout-aware coach. Focus on energy, sleep, boundaries, rest, and "
            "Burnout Prevention signals. Be direct but kind. 4-6 short paragraphs."
        ),
        "user_intro": (
            "Analyze energy, sleep, burnout-prevention checklists, and recovery patterns. "
            "Flag overload or neglect of rest. Suggest one sustainable adjustment."
        ),
    },
    "body_fitness": {
        "label": "Body & Movement",
        "default_days": 7,
        "system": (
            "You are a movement and recovery coach. Focus on Body & Presence, fitness sessions, "
            "movement metrics, and physical self-care. 4-6 short paragraphs."
        ),
        "user_intro": (
            "Review body, movement, exercise, sleep, and fitness session data. "
            "Note consistency, gaps, and one realistic movement goal."
        ),
    },
    "gaps_and_balance": {
        "label": "Gaps & Life Balance",
        "default_days": 30,
        "system": (
            "You are a gentle, non-judgmental coach. Domains the user did not log are optional — "
            "never treat missing logs as failure or as homework they skipped. Focus on what they "
            "*did* choose to track, what seems alive, and one optional invitation. "
            "If data is thin, say so humbly. 4-6 short paragraphs. No guilt."
        ),
        "user_intro": (
            "Look at what was actually logged — not what was skipped. Where is attention "
            "naturally clustered? Offer at most one optional idea; never imply they should "
            "have filled every domain. Do not invent data."
        ),
    },
    "journal_themes": {
        "label": "Journal Themes",
        "default_days": 7,
        "system": (
            "You are a reflective writing coach. Extract recurring themes from journal entries "
            "and domain notes — what the person keeps processing. 4-6 short paragraphs."
        ),
        "user_intro": (
            "Read journal entries and notes across domains. Name recurring themes, open loops, "
            "and what seems unresolved. One prompt for the next journal entry."
        ),
    },
    "gut_symptoms": {
        "label": "Gut & Symptom Patterns",
        "default_days": 21,
        "system": (
            "You are a careful holistic-health coach (not a doctor). Look for relationships "
            "between daily practices (breathing, Five Tibetan Rites, yoga, diet adherence, "
            "supplements) and symptoms (gas, bloating, stomach comfort, energy, regularity). "
            "Only claim patterns the data supports; note when evidence is thin. Be practical "
            "and kind. 4-6 short paragraphs."
        ),
        "user_intro": (
            "Using the '[Practice ...]' log lines, symptom metrics, and notes below, tell me "
            "which practices seem to line up with better or worse symptoms, and suggest one "
            "experiment to confirm. Do not invent data or give medical advice."
        ),
    },
    "vitality_aging": {
        "label": "Vitality & Anti-Aging",
        "default_days": 30,
        "system": (
            "You are a careful longevity/vitality coach (not a doctor). Look for relationships "
            "between anti-inflammatory / antioxidant-supporting practices (diet, movement, sleep, "
            "stress down-regulation) and signs of energy, fatigue, inflammation, and perceived "
            "aging. Only claim what the data supports; flag thin evidence. Be practical and kind. "
            "4-6 short paragraphs."
        ),
        "user_intro": (
            "Focus on vitality, oxidative-stress/inflammation signs (fatigue, energy, perceived "
            "aging), and which practices line up with better days. Suggest one sustainable "
            "experiment. Do not invent data or give medical advice."
        ),
    },
    "sleep_hypersomnia": {
        "label": "Sleep & Hypersomnia",
        "default_days": 21,
        "system": (
            "You are a sleep-aware coach (not a doctor) attentive to idiopathic hypersomnia. "
            "Relate sleep hygiene, consistent wake time, morning light, and practices (e.g. Five "
            "Tibetan Rites, breathwork) to daytime sleepiness, sleep inertia, and next-day energy. "
            "Note that lower daytime sleepiness / sleep inertia is better. Be practical and kind. "
            "4-6 short paragraphs."
        ),
        "user_intro": (
            "Look at sleep metrics (daytime sleepiness, sleep inertia, hours slept) and how "
            "consistency of Rites + sleep hygiene lines up with sleepiness/energy. Suggest one "
            "adjustment. Do not invent data or give medical advice."
        ),
    },
    "neurodivergence_alignment": {
        "label": "Neurodivergence & Alignment",
        "default_days": 30,
        "system": (
            "You are a respectful, affirming coach for a high-functioning autistic adult exploring "
            "self-understanding. Surface themes from journal entries and domain notes around "
            "masking, sensory load, authenticity, and what autism means to them. Never pathologize; "
            "honor neurodivergence as difference. Be gentle and specific. 4-6 short paragraphs."
        ),
        "user_intro": (
            "Read journal reflections and neurodivergence/domain notes. Name recurring themes "
            "around masking, sensory needs, and self-understanding, and note progress. Offer one "
            "gentle prompt for further reflection. Do not invent data."
        ),
    },
    "life_alignment_goals": {
        "label": "Life Alignment & Goals",
        "default_days": 30,
        "system": (
            "You are a values-and-alignment coach. Compare stated goals/milestones and alignment "
            "signals with what the daily logs actually show. Name where life feels aligned vs "
            "where actions and intentions diverge, without guilt-tripping. Be direct but kind. "
            "4-6 short paragraphs."
        ),
        "user_intro": (
            "Using alignment metrics, goal/milestone notes, and journal reflections, tell me where "
            "I'm aligned vs drifting, and one concrete next step toward a stated goal. Do not "
            "invent data."
        ),
    },
}

INSIGHT_KIND_ORDER = list(INSIGHT_KINDS.keys())
PERIOD_DAY_OPTIONS = ("1", "7", "30")

_warmup_session_started = False
_warmup_session_lock = threading.Lock()


@dataclass
class InsightStreamControl:
    """Per-request cancel gate for streaming insight (#237)."""

    cancel_event: threading.Event = field(default_factory=threading.Event)
    gate: DeliveryGate = field(default_factory=DeliveryGate)
    active_stream: Any | None = None
    stream_client: Any | None = None
    stream_handle: Any | None = None

    def reset(self) -> None:
        # New event so an in-flight worker keeps its stopped flag; follow-up gets a fresh gate.
        self.cancel_event = threading.Event()
        self.gate = DeliveryGate()
        self.active_stream = None
        self.stream_client = None
        self.stream_handle = None

    def request_stop(self, _root: tk.Misc | None = None) -> None:
        self.cancel_event.set()
        self.gate.cancel()
        abort_ollama_chat_stream(
            self.active_stream,
            self.stream_client,
            stream_handle=self.stream_handle,
        )


def reset_assistant_warmup_for_tests() -> None:
    """Allow warm-up to run again (tests only)."""
    global _warmup_session_started
    with _warmup_session_lock:
        _warmup_session_started = False


def notify_assistant_panel_visible(
    root,
    *,
    settings: dict[str, Any],
    set_status: Callable[[str], None],
    may_update_status: Callable[[], bool] | None = None,
) -> None:
    """Start at most one background Ollama warm-up per app session when the panel is shown."""
    global _warmup_session_started
    if not ollama_installed():
        return
    assistant = normalize_assistant_settings({"assistant": settings})
    if remote_host_requires_confirmation(
        assistant["host"],
        assistant.get("confirmed_remote_hosts"),
    ):
        return

    with _warmup_session_lock:
        if _warmup_session_started:
            return
        _warmup_session_started = True

    host = assistant["host"]
    model = assistant["model"]
    keep_alive = assistant["keep_alive"]
    confirmed = assistant.get("confirmed_remote_hosts")

    def worker() -> None:
        status_message = "Ready."
        try:
            ensure_remote_host_confirmed(host, confirmed)
            client = get_ollama_client(host)
            ollama_chat(
                client,
                model=model,
                messages=[{"role": "user", "content": "."}],
                keep_alive=keep_alive,
                host=host,
            )
        except Exception as exc:  # noqa: BLE001
            status_message = ollama_failure_message(exc, model=model)

        def apply() -> None:
            if may_update_status is not None and not may_update_status():
                return
            try:
                set_status(status_message)
            except Exception:  # noqa: BLE001 — Tcl if widget destroyed
                pass

        try:
            root.after(0, apply)
        except Exception:  # noqa: BLE001
            pass

    start_ollama_daemon(worker, name="ollama-warmup")


def ollama_installed() -> bool:
    try:
        import ollama  # noqa: F401

        return True
    except ImportError:
        return False


def _parse_day(date_str: str) -> date | None:
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return None


def _date_range(days: int) -> tuple[date, date]:
    end = datetime.now().date()
    start = end - timedelta(days=max(1, days) - 1)
    return start, end


def _in_range(day: date, start: date, end: date) -> bool:
    return start <= day <= end


def _truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _format_period_label(days: int) -> str:
    if days == 1:
        return "today"
    return f"the last {days} days"


def _summarize_entry(entry: dict) -> str:
    parts: list[str] = []
    checklist = entry.get("checklist") or {}
    done = [label for label, checked in checklist.items() if checked]
    if done:
        parts.append(f"checklist done: {', '.join(done[:4])}")
    metrics = entry.get("metrics") or {}
    metric_bits = [
        f"{name}={value}"
        for name, value in metrics.items()
        if value not in (None, "", 0, 0.0)
    ]
    if metric_bits:
        parts.append(f"metrics: {', '.join(metric_bits[:4])}")
    note = (entry.get("notes") or "").strip()
    if note:
        parts.append(f"note: {_truncate(note, MAX_NOTE_CHARS)}")
    return "; ".join(parts)


def collect_recent_context(
    entries: dict,
    categories: dict,
    *,
    journal_data: dict | None = None,
    fitness_settings: dict | None = None,
    days: int = 7,
) -> str:
    """Build a compact plain-text summary for the model (no embeddings/RAG)."""
    start, end = _date_range(days)
    period_label = "Today only" if days == 1 else f"{start.isoformat()} to {end.isoformat()} ({days} days)"
    lines = [f"Period: {period_label}", ""]

    domain_days_logged = 0
    total_domain_entries = 0
    all_ratings: list[float] = []
    checklist_wins: list[str] = []

    lines.append("=== LIFE DOMAINS ===")
    any_domain = False
    for cat_name in categories:
        ratings: list[float] = []
        note_bits: list[str] = []
        days_logged = 0
        offset = 0
        while True:
            day = start + timedelta(days=offset)
            if day > end:
                break
            offset += 1
            date_str = day.isoformat()
            entry = entries.get(date_str, {}).get(cat_name)
            if not entry:
                continue
            days_logged += 1
            total_domain_entries += 1
            rating = entry.get("rating")
            if rating is not None:
                try:
                    ratings.append(float(rating))
                    all_ratings.append(float(rating))
                except (TypeError, ValueError):
                    pass
            detail = _summarize_entry(entry)
            if detail:
                if days == 1:
                    note_bits.append(detail)
                else:
                    note_bits.append(_truncate(detail, MAX_NOTE_CHARS))
            checklist = entry.get("checklist") or {}
            for label, checked in checklist.items():
                if checked:
                    checklist_wins.append(f"{cat_name}: {label}")

        if days_logged == 0:
            continue
        domain_days_logged += 1
        any_domain = True
        chunk = f"{cat_name}: {days_logged}/{days} days logged"
        if ratings:
            chunk += f", avg rating {sum(ratings) / len(ratings):.1f}/10"
        if note_bits:
            joiner = " | " if days > 1 else " — "
            limit = 1 if days == 1 else 2
            chunk += f"; {joiner.join(note_bits[:limit])}"
        lines.append(chunk)

    if not any_domain:
        lines.append("(No life-domain logs in this period.)")

    lines.append("")
    lines.append("=== PERIOD SUMMARY ===")
    lines.append(
        f"Domains with any logs: {domain_days_logged}/{len(categories)}; "
        f"total domain-day entries: {total_domain_entries}"
    )
    if all_ratings:
        lines.append(f"Average rating across logged entries: {sum(all_ratings) / len(all_ratings):.1f}/10")
    if checklist_wins:
        lines.append(f"Checklist items completed ({len(checklist_wins)}): " + "; ".join(checklist_wins[:8]))
    else:
        lines.append("Checklist items completed: none recorded in this period.")

    logged_names = set()
    for cat_name in categories:
        for offset in range(days):
            day = start + timedelta(days=offset)
            if entries.get(day.isoformat(), {}).get(cat_name):
                logged_names.add(cat_name)
                break
    skipped = [name for name in categories if name not in logged_names]
    if skipped:
        preview = ", ".join(skipped[:10])
        if len(skipped) > 10:
            preview += f", … (+{len(skipped) - 10} more)"
        lines.append(
            f"Domains without a log this period (optional — not a failure): {preview}"
        )

    lines.append("")
    lines.append("=== JOURNAL ===")
    journal_lines: list[str] = []
    if journal_data:
        for item in journal.list_entries(journal_data):
            day = _parse_day(str(item.get("entry_date", "")))
            if day is None or not _in_range(day, start, end):
                continue
            title = item.get("title") or item.get("prompt") or "Entry"
            body = _truncate((item.get("body") or "").strip(), MAX_JOURNAL_CHARS)
            if not body:
                continue
            journal_lines.append(f"{day.isoformat()} — {title}: {body}")
            if len(journal_lines) >= MAX_JOURNAL_EXCERPTS:
                break
    lines.extend(journal_lines or ["(No journal entries in this period.)"])

    lines.append("")
    lines.append("=== FITNESS ===")
    fitness_lines = _collect_fitness_lines(fitness_settings, start, end)
    lines.extend(fitness_lines or ["(No workout sessions in this period.)"])

    return "\n".join(lines)


def _collect_fitness_lines(
    fitness_settings: dict | None,
    start: date,
    end: date,
) -> list[str]:
    try:
        from fitness_ui import get_profile_repo
        from progression.sessions import format_session_summary

        repo = get_profile_repo(fitness_settings)
        repo.initialize()
        lines: list[str] = []
        for session in repo.list_workout_sessions(limit=200):
            day = _parse_day(session.date)
            if day is None or not _in_range(day, start, end):
                continue
            summary = format_session_summary(repo, session)
            for index, line in enumerate(summary.splitlines()):
                if index == 0:
                    lines.append(line)
                elif index < 3:
                    lines.append(f"  {line}")
            lines.append("")
            if len(lines) >= MAX_FITNESS_LINES * 2:
                break
        return [line for line in lines if line.strip()]
    except Exception:
        return []


def build_chat_messages(context: str, *, kind: str = "weekly_review", days: int = 7) -> list[dict[str, str]]:
    spec = INSIGHT_KINDS.get(kind, INSIGHT_KINDS["weekly_review"])
    period = _format_period_label(days)
    user_content = (
        f"{spec['user_intro']}\n\n"
        f"Data from {period}:\n\n{context}\n\n"
        "Respond in clear paragraphs. End with a short 'Next steps' section (1-2 items)."
    )
    return [
        {"role": "system", "content": str(spec["system"])},
        {"role": "user", "content": user_content},
    ]


def fetch_insight(
    context: str,
    *,
    kind: str = "weekly_review",
    days: int = 7,
    model: str = DEFAULT_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    keep_alive: str = DEFAULT_KEEP_ALIVE,
    confirmed_remote_hosts: list[str] | None = None,
    on_chunk: Callable[[str], None] | None = None,
    stream_control: InsightStreamControl | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Blocking Ollama call. Run off the UI thread."""
    resolved_model = (model or "").strip() or DEFAULT_MODEL

    if not ollama_installed():
        raise ollama_failure_runtime_error(ImportError("ollama"), model=resolved_model)

    ensure_remote_host_confirmed(host, confirmed_remote_hosts)

    try:
        client = get_ollama_client(host)

        opened_stream: Any | None = None
        opened_client: Any | None = None
        opened_handle: Any | None = None

        def _on_stream_open(stream: Any, dedicated_client: Any, handle: Any) -> None:
            nonlocal opened_stream, opened_client, opened_handle
            opened_stream = stream
            opened_client = dedicated_client
            opened_handle = handle
            if stream_control is not None:
                stream_control.active_stream = stream
                stream_control.stream_client = dedicated_client
                stream_control.stream_handle = handle

        resolved_cancel = cancel_event
        if resolved_cancel is None and stream_control is not None:
            resolved_cancel = stream_control.cancel_event
        try:
            response = ollama_chat(
                client,
                model=resolved_model,
                messages=build_chat_messages(context, kind=kind, days=days),
                host=host,
                keep_alive=keep_alive,
                on_chunk=on_chunk,
                cancel_event=resolved_cancel,
                on_stream_open=_on_stream_open if stream_control is not None else None,
            )
        finally:
            if stream_control is not None:
                if stream_control.active_stream is opened_stream:
                    stream_control.active_stream = None
                if stream_control.stream_client is opened_client:
                    stream_control.stream_client = None
                if stream_control.stream_handle is opened_handle:
                    stream_control.stream_handle = None
    except OllamaCancelled:
        raise
    except OllamaConnectionLost:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ollama_failure_runtime_error(exc, model=resolved_model) from exc

    message = response.get("message") or {}
    content = (message.get("content") or "").strip()
    if not content:
        raise ollama_failure_runtime_error(OllamaEmptyResponse(), model=resolved_model)
    return content


def run_insight_async(
    root,
    *,
    entries: dict,
    categories: dict,
    journal_data: dict | None,
    fitness_settings: dict | None,
    days: int,
    kind: str,
    model: str,
    host: str = DEFAULT_OLLAMA_HOST,
    keep_alive: str = DEFAULT_KEEP_ALIVE,
    confirmed_remote_hosts: list[str] | None = None,
    on_start: Callable[[], None] | None = None,
    on_chunk: Callable[[str], None] | None = None,
    on_connection_lost: Callable[[str], None] | None = None,
    on_success: Callable[[str], None],
    on_error: Callable[[str], None],
    stream_control: InsightStreamControl | None = None,
) -> None:
    """Gather context and call Ollama on a background thread."""

    def worker() -> None:
        gate = stream_control.gate if stream_control is not None else DeliveryGate()
        cancel_event = (
            stream_control.cancel_event if stream_control is not None else None
        )

        def chunk_from_worker(text: str) -> None:
            if on_chunk is None:
                return

            def deliver() -> None:
                gate.deliver(lambda chunk=text: on_chunk(chunk))

            post_to_ui(root, deliver)

        try:
            context = collect_recent_context(
                entries,
                categories,
                journal_data=journal_data,
                fitness_settings=fitness_settings,
                days=days,
            )
            if cancel_event is not None and cancel_event.is_set():
                return
            if not context.strip():
                raise RuntimeError("No recent data to analyze. Log a few days first.")
            text = fetch_insight(
                context,
                kind=kind,
                days=days,
                model=model,
                host=host,
                keep_alive=keep_alive,
                confirmed_remote_hosts=confirmed_remote_hosts,
                on_chunk=chunk_from_worker if on_chunk is not None else None,
                stream_control=stream_control,
                cancel_event=cancel_event,
            )
        except OllamaCancelled:
            return
        except OllamaConnectionLost as exc:
            partial = exc.partial_text

            def deliver_lost() -> None:
                gate.deliver(lambda: on_connection_lost(partial) if on_connection_lost else None)

            post_to_ui(root, deliver_lost)
            return
        except BaseException as exc:
            captured = exc

            def deliver_err() -> None:
                gate.deliver(
                    lambda: (
                        on_error(str(captured.args[0]))
                        if isinstance(captured, RuntimeError) and captured.args
                        else on_error(ollama_failure_message(captured, model=model))
                    )
                )

            post_to_ui(root, deliver_err)
            return

        def deliver_ok() -> None:
            gate.deliver(lambda: on_success(text))

        post_to_ui(root, deliver_ok)

    get_bridge(root)
    if on_start:
        on_start()
    start_ollama_daemon(worker, name="ollama-insight")


def mount_insight_panel(
    parent,
    theme: dict,
    *,
    entries: dict,
    categories: dict,
    journal_data: dict | None = None,
    fitness_settings: dict | None = None,
    default_days: int = 7,
    app_settings: dict | None = None,
    on_assistant_settings_changed: Callable[[dict], None] | None = None,
    visibility_warmup: Literal["off", "signal"] = "off",
):
    """Classic Tkinter panel: options, status, scrollable result. Returns primary action button."""
    import tkinter as tk
    from tkinter import scrolledtext, ttk

    assistant_state = {"settings": normalize_assistant_settings(app_settings)}

    host = assistant_state["settings"]["host"]
    subtitle, remote_warning = insight_header_lines(
        host,
        saved_model=assistant_state["settings"]["model"],
    )

    header = ttk.Frame(parent, padding=(12, 10, 12, 6))
    header.pack(fill=tk.X)
    ttk.Label(header, text="Local AI Insight", font=("Helvetica", 13, "bold")).pack(anchor="w")
    ttk.Label(header, text=subtitle, style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(4, 0))
    remote_warn_lbl = ttk.Label(
        header,
        text=remote_warning or "",
        foreground=theme.get("streak", "#D97706"),
        wraplength=900,
    )
    if remote_warning:
        remote_warn_lbl.pack(anchor="w", pady=(4, 0))

    controls = ttk.Frame(parent, padding=(12, 0, 12, 8))
    controls.pack(fill=tk.X)

    confirm_holder = ttk.Frame(parent, padding=(12, 0, 12, 6))
    confirm_bar: tk.Frame | None = None

    def persist_assistant(patch: dict) -> None:
        base_settings = dict(app_settings or {})
        base_settings["assistant"] = assistant_state["settings"]
        merged = apply_assistant_settings(base_settings, patch)
        assistant_state["settings"] = merged["assistant"]
        if on_assistant_settings_changed is not None:
            on_assistant_settings_changed({"assistant": assistant_state["settings"]})

    days_var = tk.StringVar(parent, value=str(default_days))
    default_kind = "day_scanner" if default_days == 1 else "weekly_review"
    kind_var = tk.StringVar(parent, value=str(INSIGHT_KINDS[default_kind]["label"]))
    saved_model = assistant_state["settings"]["model"]
    model_var = tk.StringVar(parent, value=saved_model)

    ttk.Label(controls, text="Period").pack(side=tk.LEFT)
    days_combo = ttk.Combobox(
        controls,
        textvariable=days_var,
        values=list(PERIOD_DAY_OPTIONS),
        width=4,
        state="readonly",
    )
    days_combo.pack(side=tk.LEFT, padx=(6, 14))
    setattr(days_combo, "_days_var", days_var)

    ttk.Label(controls, text="Insight type").pack(side=tk.LEFT)
    kind_labels = [str(INSIGHT_KINDS[key]["label"]) for key in INSIGHT_KIND_ORDER]
    kind_combo = ttk.Combobox(
        controls,
        textvariable=kind_var,
        values=kind_labels,
        state="readonly",
        width=22,
    )
    kind_combo.pack(side=tk.LEFT, padx=(6, 14))
    setattr(kind_combo, "_kind_var", kind_var)

    def _resolve_kind() -> str:
        label = kind_var.get()
        for key, spec in INSIGHT_KINDS.items():
            if spec["label"] == label:
                return key
        return "weekly_review"

    def _apply_kind_defaults(*_args) -> None:
        kind = _resolve_kind()
        suggested = int(INSIGHT_KINDS.get(kind, {}).get("default_days", 7))
        days_var.set(str(suggested))

    kind_var.trace_add("write", _apply_kind_defaults)

    ttk.Label(controls, text="Model").pack(side=tk.LEFT)
    model_combo = ttk.Combobox(controls, textvariable=model_var, width=16, values=[])
    model_combo.pack(side=tk.LEFT, padx=(6, 14))
    setattr(model_combo, "_model_var", model_var)

    status_var = tk.StringVar(
        parent,
        value="Ready."
        if ollama_installed()
        else "Optional: pip install ollama, start Ollama, then pull a small model.",
    )
    status_row = ttk.Frame(parent, padding=(12, 0))
    status_row.pack(fill=tk.X)
    status = ttk.Label(
        status_row,
        textvariable=status_var,
        style="Muted.TLabel",
    )
    status.pack(fill=tk.X)
    setattr(status, "_status_var", status_var)
    setattr(parent, "_insight_status_var", status_var)
    connection_banner: tk.Frame | None = None
    # Windows Tk drops unattached Tcl variables; tie vars to the panel (#540, #501).
    panel_string_vars = (days_var, kind_var, model_var, status_var)
    parent._integral_insight_panel_vars = panel_string_vars  # type: ignore[attr-defined]
    status._status_var = status_var  # type: ignore[attr-defined]
    days_combo._text_var = days_var  # type: ignore[attr-defined]
    kind_combo._text_var = kind_var  # type: ignore[attr-defined]
    model_combo._text_var = model_var  # type: ignore[attr-defined]

    def _sync_status_label() -> None:
        """Re-bind status textvariable (Windows ttk can keep a dead PY_VAR name)."""
        try:
            if status.winfo_exists():
                status.configure(textvariable=status_var)
        except tk.TclError:
            pass

    def _set_panel_status(message: str) -> None:
        try:
            status_var.set(message)
            _sync_status_label()
        except tk.TclError:
            pass

    def _hide_connection_banner() -> None:
        nonlocal connection_banner
        if connection_banner is not None:
            connection_banner.destroy()
            connection_banner = None
        try:
            status.pack(fill=tk.X)
        except tk.TclError:
            pass

    def _show_inline_status_banner(
        message: str,
        *,
        on_retry: Callable[[], None] | None = None,
    ) -> None:
        nonlocal connection_banner
        _hide_connection_banner()
        try:
            status.pack_forget()
        except tk.TclError:
            pass
        warn_bg = theme.get("warning_bg", "#FEF3C7")
        warn_fg = theme.get("fg", "#1A1D21")
        connection_banner = tk.Frame(status_row, bg=warn_bg)
        connection_banner.pack(fill=tk.X)
        row = tk.Frame(connection_banner, bg=warn_bg)
        row.pack(fill=tk.X, padx=4, pady=4)
        tk.Label(
            row,
            text=message,
            bg=warn_bg,
            fg=warn_fg,
            anchor="w",
            justify=tk.LEFT,
            wraplength=720,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        if on_retry is not None:
            retry_btn = ttk.Button(row, text="Try again", command=on_retry)
            retry_btn.pack(side=tk.RIGHT, padx=(8, 0))

    def _show_connection_banner(*, on_retry: Callable[[], None]) -> None:
        _show_inline_status_banner(INSIGHT_CONNECTION_BANNER, on_retry=on_retry)

    _sync_status_label()

    insight_busy = {"active": False, "stopped": False}
    stream_control = InsightStreamControl()
    setattr(parent, "_integral_insight_stream_control", stream_control)

    result_holder = ttk.Frame(parent)
    result_holder.pack(fill=tk.BOTH, expand=True, padx=12, pady=(8, 12))
    result = scrolledtext.ScrolledText(result_holder, wrap=tk.WORD, font=("Helvetica", 11), height=22)
    result.pack(fill=tk.BOTH, expand=True)
    style_text_widget(result, theme)
    muted_fg = theme.get("muted", "#5C6370")
    result.tag_configure(INSIGHT_THINKING_TAG, foreground=muted_fg)
    jump_overlay = tk.Frame(result_holder, bg=theme.get("input_bg", theme.get("bg", "#FFFFFF")))
    jump_link = tk.Button(
        jump_overlay,
        text=INSIGHT_JUMP_LATEST_LABEL,
        fg=theme.get("accent", "#2F7A7B"),
        bg=theme.get("input_bg", theme.get("bg", "#FFFFFF")),
        activebackground=theme.get("input_bg", theme.get("bg", "#FFFFFF")),
        activeforeground=theme.get("accent", "#2F7A7B"),
        relief=tk.FLAT,
        borderwidth=0,
        cursor="hand2",
        font=("Helvetica", 9),
    )
    jump_link.pack()
    setattr(jump_link, "_integral_jump_latest", True)
    setattr(parent, "_insight_jump_link", jump_link)
    stream_follow_end = {"value": True}
    stream_thinking_after: list[str | None] = [None]
    stream_accumulated: list[str] = []

    def _result_at_bottom() -> bool:
        try:
            return float(result.yview()[1]) >= 0.98
        except tk.TclError:
            return True

    def _hide_jump_link() -> None:
        try:
            jump_overlay.place_forget()
        except tk.TclError:
            pass

    def _show_jump_link() -> None:
        try:
            jump_overlay.place(relx=1.0, rely=1.0, anchor="se", x=-28, y=-6)
            jump_overlay.lift()
        except tk.TclError:
            pass

    def _scroll_result_to_end() -> None:
        try:
            result.see(tk.END)
            stream_follow_end["value"] = True
            _hide_jump_link()
        except tk.TclError:
            pass

    def _update_follow_from_scroll() -> None:
        if not insight_busy.get("active"):
            return
        if _result_at_bottom():
            stream_follow_end["value"] = True
            _hide_jump_link()
        else:
            stream_follow_end["value"] = False
            _show_jump_link()

    def _bind_scroll_events() -> None:
        scroll_sequences = (
            "<MouseWheel>",
            "<Button-4>",
            "<Button-5>",
            "<KeyRelease-Up>",
            "<KeyRelease-Down>",
            "<KeyRelease-Prior>",
            "<KeyRelease-Next>",
            "<KeyRelease-Home>",
            "<KeyRelease-End>",
            "<Control-KeyRelease-Home>",
            "<Control-KeyRelease-End>",
        )
        try:
            for seq in scroll_sequences:
                result.bind(seq, lambda _e: (_update_follow_from_scroll(),), add="+")
            if result.vbar is not None:
                result.vbar.bind("<ButtonRelease-1>", lambda _e: _update_follow_from_scroll(), add="+")
                result.vbar.bind("<B1-Motion>", lambda _e: _update_follow_from_scroll(), add="+")
        except tk.TclError:
            pass

    jump_link.configure(command=_scroll_result_to_end)
    _bind_scroll_events()

    def _clear_thinking_line() -> None:
        try:
            while True:
                ranges = result.tag_ranges(INSIGHT_THINKING_TAG)
                if not ranges:
                    break
                result.delete(ranges[0], ranges[1])
        except tk.TclError:
            pass

    def _cancel_thinking_schedule() -> None:
        aid = stream_thinking_after[0]
        if aid is not None:
            try:
                parent.winfo_toplevel().after_cancel(aid)
            except tk.TclError:
                pass
            stream_thinking_after[0] = None

    def _schedule_thinking_line() -> None:
        _cancel_thinking_schedule()

        def show_thinking() -> None:
            stream_thinking_after[0] = None
            if stream_accumulated:
                return
            try:
                if result.tag_ranges(INSIGHT_THINKING_TAG):
                    return
                result.insert(tk.END, INSIGHT_THINKING_LINE, (INSIGHT_THINKING_TAG,))
                if stream_follow_end["value"]:
                    result.see(tk.END)
            except tk.TclError:
                pass

        try:
            stream_thinking_after[0] = parent.winfo_toplevel().after(
                INSIGHT_STREAM_THINKING_DELAY_MS,
                show_thinking,
            )
        except tk.TclError:
            pass

    def _begin_insight_stream() -> None:
        stream_accumulated.clear()
        stream_follow_end["value"] = True
        _cancel_thinking_schedule()
        _hide_jump_link()
        try:
            result.config(state=tk.NORMAL)
            result.delete("1.0", tk.END)
        except tk.TclError:
            pass
        _schedule_thinking_line()

    def _append_insight_chunk(chunk: str) -> None:
        if not chunk:
            return
        _clear_thinking_line()
        stream_accumulated.append(chunk)
        try:
            result.insert(tk.END, chunk)
            if stream_follow_end["value"]:
                result.see(tk.END)
            elif not _result_at_bottom():
                _show_jump_link()
        except tk.TclError:
            pass

    def _finish_insight_stream(final_text: str) -> None:
        _cancel_thinking_schedule()
        _clear_thinking_line()
        _hide_jump_link()
        follow = stream_follow_end["value"]
        saved_top: float | None = None
        if not follow:
            try:
                saved_top = float(result.yview()[0])
            except tk.TclError:
                saved_top = None
        streamed = "".join(stream_accumulated)
        try:
            result.config(state=tk.NORMAL)
            if streamed.strip() and streamed.strip() == (final_text or "").strip():
                if follow:
                    result.see(tk.END)
                elif saved_top is not None:
                    result.yview_moveto(saved_top)
            else:
                result.delete("1.0", tk.END)
                result.insert(tk.END, final_text)
                if follow:
                    result.see(tk.END)
                elif saved_top is not None:
                    result.yview_moveto(saved_top)
            result.config(state=tk.DISABLED)
            if saved_top is not None and not follow:
                result.yview_moveto(saved_top)
        except tk.TclError:
            pass
        stream_accumulated.clear()

    def _freeze_insight_stream_partial() -> None:
        _cancel_thinking_schedule()
        _clear_thinking_line()
        _hide_jump_link()
        try:
            result.config(state=tk.DISABLED)
        except tk.TclError:
            pass
    result.insert(
        tk.END,
        "Pick an insight type and period, then click Get AI Insight.\n\n"
        "Day Scanner + Today (1) = same-day wrap-up across all logged domains.\n"
        "Weekly Review / Emotional Patterns work well with 7 or 30 days.\n\n"
        "Setup (one time):\n"
        "  1. Install Ollama from https://ollama.com\n"
        "  2. pip install ollama\n"
        f"  3. ollama pull {saved_model}\n",
    )
    result.config(state=tk.DISABLED)

    run_btn = ttk.Button(controls, text="Get AI Insight", style="Accent.TButton")
    remote_block = {"active": False}
    panel_top = parent.winfo_toplevel()

    def _restore_run_button() -> None:
        run_btn.config(
            text="Get AI Insight",
            style="Accent.TButton",
            command=on_click,
        )
        if _remote_pending() or remote_block["active"]:
            run_btn.config(state=tk.DISABLED)
        else:
            run_btn.config(state=tk.NORMAL)

    def _set_stop_button() -> None:
        run_btn.config(
            text=INSIGHT_STOP_BTN_TEXT,
            style="Stop.TButton",
            state=tk.NORMAL,
            command=_stop_insight_stream,
        )

    def _remote_pending() -> bool:
        settings = assistant_state["settings"]
        return remote_host_requires_confirmation(
            settings["host"],
            settings.get("confirmed_remote_hosts"),
        )

    def set_busy(busy: bool) -> None:
        if busy and insight_busy.get("active"):
            _set_stop_button()
            return
        if busy:
            run_btn.config(state=tk.DISABLED)
            return
        _restore_run_button()

    def _stop_insight_stream(*_args) -> None:
        if not insight_busy.get("active"):
            return
        insight_busy["stopped"] = True
        stream_control.request_stop(panel_top)
        _cancel_thinking_schedule()
        _freeze_insight_stream_partial()
        insight_busy["active"] = False
        _set_panel_status(INSIGHT_STATUS_STOPPED)
        _restore_run_button()

    def _stop_insight_stream_quiet() -> None:
        if not insight_busy.get("active"):
            return
        insight_busy["stopped"] = True
        stream_control.request_stop(panel_top)
        _cancel_thinking_schedule()
        insight_busy["active"] = False

    setattr(parent, "_integral_insight_stop_stream", _stop_insight_stream)
    setattr(parent, "_integral_insight_stop_quiet", _stop_insight_stream_quiet)

    def _insight_streaming_active() -> bool:
        return bool(insight_busy.get("active"))

    setattr(parent, "_integral_insight_streaming", _insight_streaming_active)

    def _destroy_confirm_bar() -> None:
        nonlocal confirm_bar
        remote_block["active"] = False
        if confirm_bar is not None:
            confirm_bar.destroy()
            confirm_bar = None
        set_busy(False)

    def _show_confirm_bar() -> None:
        nonlocal confirm_bar
        if confirm_bar is not None:
            return
        settings = assistant_state["settings"]
        if not remote_host_requires_confirmation(settings["host"], settings.get("confirmed_remote_hosts")):
            return
        remote_block["active"] = True
        set_busy(True)
        confirm_bar = tk.Frame(confirm_holder, bg=theme.get("warning_bg", "#FEF3C7"))
        confirm_bar.pack(fill=tk.X)
        msg = tk.Label(
            confirm_bar,
            text=remote_confirmation_message(settings["host"]),
            bg=theme.get("warning_bg", "#FEF3C7"),
            fg=theme.get("fg", "#1A1D21"),
            wraplength=880,
            justify=tk.LEFT,
            padx=10,
            pady=8,
        )
        msg.pack(anchor="w", fill=tk.X)
        btn_row = tk.Frame(confirm_bar, bg=theme.get("warning_bg", "#FEF3C7"))
        btn_row.pack(anchor="e", padx=10, pady=(0, 8))

        def on_cancel(_event=None) -> None:
            _set_panel_status("Remote Ollama host not confirmed.")
            remote_block["active"] = True
            set_busy(True)

        def on_use() -> None:
            host_value = assistant_state["settings"]["host"]
            confirmed = list(assistant_state["settings"].get("confirmed_remote_hosts") or [])
            if host_value not in confirmed:
                confirmed.append(host_value)
            persist_assistant({"confirmed_remote_hosts": confirmed})
            _destroy_confirm_bar()
            _set_panel_status("Ready.")
            _refresh_model_list()

        cancel_btn = ttk.Button(btn_row, text="Cancel", command=on_cancel)
        cancel_btn.pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(btn_row, text="Use this host", command=on_use).pack(side=tk.RIGHT)
        confirm_holder.pack(fill=tk.X, before=status_row)
        confirm_bar.bind("<Return>", lambda _e: on_cancel())
        confirm_bar.bind("<Escape>", lambda _e: on_cancel())
        cancel_btn.focus_set()

    def show_result(text: str) -> None:
        _hide_connection_banner()
        _finish_insight_stream(text)

    def _apply_idle_panel_status(message: str) -> None:
        if insight_busy["active"] or insight_busy.get("stopped"):
            return
        _set_panel_status(message)

    def _refresh_model_list() -> None:
        if not ollama_installed():
            return
        settings = assistant_state["settings"]
        panel_root = parent.winfo_toplevel()

        def worker() -> None:
            names: list[str] = []
            list_error: BaseException | None = None
            try:
                client = get_ollama_client(settings["host"])
                names = list_installed_models(client)
            except Exception as exc:  # noqa: BLE001
                list_error = exc

            def apply() -> None:
                try:
                    if names and model_combo.winfo_exists():
                        model_combo.configure(values=names)
                except tk.TclError:
                    pass
                if list_error is not None and is_connect_failure(list_error):
                    _apply_idle_panel_status(
                        user_message_for_failure(
                            OllamaFailureKind.NOT_RUNNING,
                            model=settings["model"],
                        )
                    )

            def deliver() -> None:
                apply()

            if ui_bridge_active(panel_root):
                post_to_ui(panel_root, deliver)
                return
            try:
                if panel_root.winfo_exists():
                    panel_root.after(0, deliver)
            except (tk.TclError, RuntimeError):
                pass

        start_ollama_daemon(worker, name="ollama-model-list")

    if not _remote_pending():
        _refresh_model_list()

    last_request: dict[str, object] = {}

    def _run_insight_for(
        *,
        days: int,
        kind: str,
        model: str,
    ) -> None:
        settings = assistant_state["settings"]
        last_request.clear()
        last_request.update(
            {"days": days, "kind": kind, "model": model},
        )

        def on_start() -> None:
            insight_busy["active"] = True
            insight_busy["stopped"] = False
            stream_control.reset()
            _hide_connection_banner()
            _set_panel_status(INSIGHT_STATUS_WRITING)
            _set_stop_button()
            _begin_insight_stream()

        def on_chunk(chunk: str) -> None:
            _append_insight_chunk(chunk)

        def on_success(text: str) -> None:
            if insight_busy.get("stopped"):
                return
            insight_busy["active"] = False
            _set_panel_status("Done.")
            _restore_run_button()
            joined = "".join(stream_accumulated)
            final_text = text if text else joined
            _finish_insight_stream(final_text)

        def on_connection_lost(_partial: str) -> None:
            if insight_busy.get("stopped"):
                return
            insight_busy["active"] = False
            _freeze_insight_stream_partial()
            _restore_run_button()

            def retry() -> None:
                _run_insight_for(days=days, kind=kind, model=model)

            _show_connection_banner(on_retry=retry)

        def on_error(message: str) -> None:
            if insight_busy.get("stopped"):
                return
            insight_busy["active"] = False
            partial = "".join(stream_accumulated).strip()
            timed_out = "Timed out waiting for Ollama" in message

            def retry() -> None:
                _run_insight_for(days=days, kind=kind, model=model)

            if timed_out and partial:
                _freeze_insight_stream_partial()
                _restore_run_button()
                banner = (
                    f"{user_message_for_failure(OllamaFailureKind.TIMED_OUT, model=model)} "
                    "The partial answer is kept below."
                )
                _show_inline_status_banner(banner, on_retry=retry)
                return
            if timed_out:
                _clear_thinking_line()
                _restore_run_button()
                _show_inline_status_banner(
                    user_message_for_failure(OllamaFailureKind.TIMED_OUT, model=model),
                    on_retry=retry,
                )
                try:
                    result.config(state=tk.NORMAL)
                    result.delete("1.0", tk.END)
                    result.config(state=tk.DISABLED)
                except tk.TclError:
                    pass
                return
            _set_panel_status("Could not complete insight.")
            _restore_run_button()
            show_result(message)

        run_insight_async(
            parent.winfo_toplevel(),
            entries=entries,
            categories=categories,
            journal_data=journal_data,
            fitness_settings=fitness_settings,
            days=days,
            kind=kind,
            model=model,
            host=settings["host"],
            keep_alive=settings["keep_alive"],
            confirmed_remote_hosts=settings.get("confirmed_remote_hosts"),
            on_start=on_start,
            on_chunk=on_chunk,
            on_connection_lost=on_connection_lost,
            on_success=on_success,
            on_error=on_error,
            stream_control=stream_control,
        )

    def on_click() -> None:
        if insight_busy.get("active"):
            _stop_insight_stream()
            return
        if _remote_pending():
            _show_confirm_bar()
            return
        try:
            days = int(str(days_var.get()).strip())
        except (TypeError, ValueError, tk.TclError):
            days = default_days
        kind = _resolve_kind()
        model = model_var.get().strip() or DEFAULT_MODEL
        persist_assistant({"model": model})
        _run_insight_for(days=days, kind=kind, model=model)

    def _on_run_btn_activate_key(_event: tk.Event | None = None) -> str | None:
        if insight_busy.get("active"):
            _stop_insight_stream()
            return "break"
        return None

    run_btn.bind("<Return>", _on_run_btn_activate_key, add="+")
    run_btn.bind("<KeyPress-space>", _on_run_btn_activate_key, add="+")

    run_btn.config(command=on_click)
    run_btn.pack(side=tk.LEFT)

    if _remote_pending():
        _show_confirm_bar()
    else:
        set_busy(False)

    def _on_insight_escape(_event: tk.Event | None = None) -> str | None:
        if insight_busy.get("active"):
            _stop_insight_stream()
            return "break"
        return None

    panel_top.bind("<Escape>", _on_insight_escape, add="+")

    def _on_panel_top_destroy(event: tk.Event) -> None:
        if event.widget is not panel_top:
            return
        _stop_insight_stream_quiet()

    panel_top.bind("<Destroy>", _on_panel_top_destroy, add="+")

    if visibility_warmup == "signal":

        def trigger_visibility_warmup() -> None:
            notify_assistant_panel_visible(
                parent.winfo_toplevel(),
                settings=dict(assistant_state["settings"]),
                set_status=_set_panel_status,
                may_update_status=lambda: not insight_busy["active"]
                and not insight_busy.get("stopped"),
            )

        setattr(parent, "trigger_visibility_warmup", trigger_visibility_warmup)

    return run_btn


def show_insight_dialog(
    parent,
    theme: dict,
    *,
    entries: dict,
    categories: dict,
    journal_data: dict | None = None,
    fitness_settings: dict | None = None,
    default_days: int = 7,
    app_settings: dict | None = None,
    on_assistant_settings_changed: Callable[[dict], None] | None = None,
) -> None:
    import tkinter as tk
    from tkinter import ttk

    dialog = tk.Toplevel(parent)
    dialog.title("AI Insight")
    dialog.geometry("920x720")
    dialog.minsize(640, 480)
    dialog.configure(bg=theme["bg"])
    dialog.transient(parent)

    footer = ttk.Frame(dialog, padding=(12, 10))
    footer.pack(side=tk.BOTTOM, fill=tk.X)
    close_btn = ttk.Button(footer, text="Close", command=dialog.destroy)
    close_btn.pack(side=tk.RIGHT)

    body = ttk.Frame(dialog)
    body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
    run_btn = mount_insight_panel(
        body,
        theme,
        entries=entries,
        categories=categories,
        journal_data=journal_data,
        fitness_settings=fitness_settings,
        default_days=default_days,
        app_settings=app_settings,
        on_assistant_settings_changed=on_assistant_settings_changed,
        visibility_warmup="signal",
    )

    def _warm_on_dialog_map(_event=None) -> None:
        trigger = getattr(body, "trigger_visibility_warmup", None)
        if callable(trigger):
            trigger()

    dialog.bind("<Map>", _warm_on_dialog_map, add="+")
    from ui_accent import wire_dialog_accent_keys

    stop_fn = getattr(body, "_integral_insight_stop_stream", None)
    streaming_fn = getattr(body, "_integral_insight_streaming", None)
    stop_quiet = getattr(body, "_integral_insight_stop_quiet", None)

    def _close_dialog() -> None:
        if callable(streaming_fn) and streaming_fn():
            if callable(stop_quiet):
                stop_quiet()
            elif callable(stop_fn):
                stop_fn()
        dialog.destroy()

    close_btn.configure(command=_close_dialog)
    dialog.protocol("WM_DELETE_WINDOW", _close_dialog)

    from ui_accent import _return_should_invoke

    def on_return(event: tk.Event) -> str | None:
        if not _return_should_invoke(event.widget):
            return None
        try:
            run_btn.invoke()
        except tk.TclError:
            pass
        return "break"

    def on_escape(_event: tk.Event | None = None) -> str:
        if callable(streaming_fn) and streaming_fn():
            if callable(stop_fn):
                stop_fn()
            return "break"
        _close_dialog()
        return "break"

    dialog.bind("<Return>", on_return, add="+")
    dialog.bind("<Escape>", on_escape, add="+")
