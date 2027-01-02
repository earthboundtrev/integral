import ai_insights
from datetime import datetime, timedelta

from ai_insights import (
    DEFAULT_MODEL,
    INSIGHT_KIND_ORDER,
    INSIGHT_KINDS,
    build_chat_messages,
    collect_recent_context,
    ollama_installed,
    run_insight_async,
)


class _DeferredRoot:
    """Queues root.after callbacks, like Tk, and runs them after the worker returns."""

    def __init__(self):
        self.pending = []

    def after(self, _ms, fn):
        self.pending.append(fn)

    def run_pending(self):
        for fn in self.pending:
            fn()


def test_run_insight_async_error_callback_receives_message(monkeypatch):
    def failing_fetch(*_args, **_kwargs):
        raise RuntimeError("ollama unreachable")

    class _SyncThread:
        def __init__(self, target, daemon=None, name=None):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr(ai_insights, "fetch_insight", failing_fetch)
    monkeypatch.setattr(ai_insights.threading, "Thread", _SyncThread)
    # The fake root is not a Tk widget: skip the bridge and run UI callbacks inline.
    monkeypatch.setattr(ai_insights, "get_bridge", lambda _root: None)
    monkeypatch.setattr(ai_insights, "post_to_ui", lambda _root, callback: callback())

    today = datetime.now().date().strftime("%Y-%m-%d")
    entries = {today: {"Body & Presence": {"rating": 7, "checklist": {}, "metrics": {}, "notes": "x"}}}
    categories = {"Body & Presence": {"checklist": [], "metrics": []}}
    errors = []

    root = _DeferredRoot()
    run_insight_async(
        root,
        entries=entries,
        categories=categories,
        journal_data=None,
        fitness_settings=None,
        days=1,
        kind="day_scanner",
        model=DEFAULT_MODEL,
        on_success=lambda _r: errors.append("unexpected success"),
        on_error=errors.append,
    )
    root.run_pending()

    assert errors == ["ollama unreachable"]


def test_collect_recent_context_compact():
    today = datetime.now().date()
    date_str = today.strftime("%Y-%m-%d")
    entries = {
        date_str: {
            "Body & Presence": {
                "rating": 8,
                "notes": "Morning walk felt good.",
                "checklist": {},
                "metrics": {},
            },
            "Emotional Wellbeing": {
                "rating": 6,
                "notes": "A bit drained after meetings.",
                "checklist": {},
                "metrics": {},
            },
        }
    }
    categories = {
        "Body & Presence": {"checklist": [], "metrics": []},
        "Emotional Wellbeing": {"checklist": [], "metrics": []},
    }
    journal_data = {
        "entries": [
            {
                "id": "j1",
                "entry_date": date_str,
                "title": "Evening reflection",
                "body": "Grateful for small wins today.",
                "written_at": f"{date_str}T20:00:00",
            }
        ]
    }

    context = collect_recent_context(
        entries,
        categories,
        journal_data=journal_data,
        fitness_settings=None,
        days=7,
    )

    assert "Body & Presence" in context
    assert "avg rating 8.0/10" in context
    assert "Emotional Wellbeing" in context
    assert "Evening reflection" in context
    assert "JOURNAL" in context
    assert "PERIOD SUMMARY" in context
    assert len(context) < 5000


def test_collect_recent_context_today_only():
    today = datetime.now().date().strftime("%Y-%m-%d")
    entries = {
        today: {
            "Body & Presence": {
                "rating": 7,
                "checklist": {"Completed movement or exercise": True},
                "metrics": {"Sleep hours last night": 6},
                "notes": "",
            }
        }
    }
    categories = {"Body & Presence": {"checklist": [], "metrics": []}}

    context = collect_recent_context(entries, categories, days=1)

    assert "Today only" in context
    assert "checklist done" in context
    assert "Sleep hours last night=6" in context


def test_build_chat_messages_day_scanner():
    messages = build_chat_messages("sample context", kind="day_scanner", days=1)
    assert "daily review coach" in messages[0]["content"]
    assert "Data from today:" in messages[1]["content"]


def test_build_chat_messages_weekly_review():
    messages = build_chat_messages("sample context", kind="weekly_review", days=7)
    assert messages[0]["role"] == "system"
    assert "life coach" in messages[0]["content"]
    assert "sample context" in messages[1]["content"]
    assert "Next steps" in messages[1]["content"]


def test_ollama_optional():
    # App must import without ollama installed in CI
    assert isinstance(ollama_installed(), bool)
    assert DEFAULT_MODEL == "llama3.2:3b"
    assert "day_scanner" in INSIGHT_KINDS
    assert INSIGHT_KINDS["day_scanner"]["default_days"] == 1


def test_personal_insight_kinds_present_and_well_formed():
    new_kinds = [
        "vitality_aging",
        "sleep_hypersomnia",
        "neurodivergence_alignment",
        "life_alignment_goals",
    ]
    for kind in new_kinds:
        assert kind in INSIGHT_KINDS, kind
        assert kind in INSIGHT_KIND_ORDER
        spec = INSIGHT_KINDS[kind]
        for key in ("label", "default_days", "system", "user_intro"):
            assert spec.get(key), f"{kind} missing {key}"
        assert isinstance(spec["default_days"], int)


def test_personal_kinds_build_chat_messages_and_guardrails():
    messages = build_chat_messages("sample context", kind="sleep_hypersomnia", days=21)
    assert messages[0]["role"] == "system"
    assert "sample context" in messages[1]["content"]
    neuro = INSIGHT_KINDS["neurodivergence_alignment"]
    assert "not invent" in neuro["user_intro"].lower()
    assert "medical advice" in INSIGHT_KINDS["vitality_aging"]["user_intro"].lower()


def test_gaps_and_balance_prompt_avoids_neglect_framing():
    spec = INSIGHT_KINDS["gaps_and_balance"]
    blob = f"{spec['system']} {spec['user_intro']}".lower()
    assert "neglect" not in blob
    assert "guilt" in blob or "no guilt" in blob
    assert "optional" in blob
