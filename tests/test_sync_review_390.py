"""Desktop kept-both review (#390)."""

from __future__ import annotations

import copy

import sync_conflict_resolve as resolve
import sync_pane_copy as pane_copy
import sync_review_copy as review_copy
from sync_merge import INCOMING_SOURCE_LABEL, LOCAL_SOURCE_LABEL


def _day_conflict(*, computer_notes: str, phone_notes: str, computer_rating: int = 5, phone_rating: int = 5):
    return {
        "conflict_id": "abc",
        "record_key": "day:2026-06-04:Body & Presence",
        "kind": "day_entry",
        "status": "needs_review",
        "versions": [
            {
                "source": LOCAL_SOURCE_LABEL,
                "content_hash": "1",
                "payload": {
                    "date": "2026-06-04",
                    "category": "Body & Presence",
                    "rating": computer_rating,
                    "checklist": {},
                    "metrics": {},
                    "notes": computer_notes,
                },
            },
            {
                "source": INCOMING_SOURCE_LABEL,
                "content_hash": "2",
                "payload": {
                    "date": "2026-06-04",
                    "category": "Body & Presence",
                    "rating": phone_rating,
                    "checklist": {},
                    "metrics": {},
                    "notes": phone_notes,
                },
            },
        ],
    }


def test_needs_review_banner_copy_single():
    text = review_copy.needs_review_banner_text(1)
    assert "1 item needs a look" in text
    assert "conflict" not in text.lower()


def test_stale_older_review_copy_and_headings():
    item = _day_conflict(computer_notes="keep", phone_notes="older", computer_rating=5, phone_rating=6)
    item["review_context"] = review_copy.REVIEW_CONTEXT_STALE_OLDER
    assert "older than one you already applied" in review_copy.review_pane_subtitle(item)
    assert review_copy.review_pane_title(item) == review_copy.REVIEW_PANE_TITLE_STALE_OLDER
    banner = review_copy.needs_review_banner_text(1, items=[item])
    assert "older than one already applied" in banner
    assert "both devices" not in banner
    heading = resolve.side_heading(
        source=INCOMING_SOURCE_LABEL,
        sync_state=None,
        item=item,
    )
    assert review_copy.SIDE_OLDER_SYNC_FILE_PREFIX in heading
    assert heading.count("older sync file") == 1
    assert heading.endswith(review_copy.EDITED_DURING_SYNC)
    choice = resolve.rating_choice_for_item(item)
    assert choice is not None
    assert choice.default_label == "from sync file"


def test_join_notes_keep_both_source_lines():
    joined = resolve.join_notes_keep_both(computer_notes="alpha", phone_notes="beta")
    assert review_copy.SOURCE_LINE_COMPUTER in joined
    assert review_copy.SOURCE_LINE_PHONE in joined
    assert joined.index(review_copy.SOURCE_LINE_COMPUTER) < joined.index(review_copy.SOURCE_LINE_PHONE)
    assert "alpha" in joined
    assert "beta" in joined


def test_rating_choice_defaults_to_phone_when_different():
    item = _day_conflict(computer_notes="a", phone_notes="b", computer_rating=7, phone_rating=8)
    choice = resolve.rating_choice_for_item(item)
    assert choice is not None
    assert choice.default_rating == 8
    assert choice.default_label == "newer"


class _TrackerStub:
    def __init__(self) -> None:
        self.entries: dict = {"2026-06-04": {"Body & Presence": {"rating": 7, "notes": "local only"}}}
        self.todos: dict = {"items": []}
        self.sync_conflicts: dict = {"items": []}


def test_resolve_keep_both_merges_notes_and_rating():
    tracker = _TrackerStub()
    item = _day_conflict(
        computer_notes="called mom",
        phone_notes="called dad",
        computer_rating=7,
        phone_rating=8,
    )
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    resolve.resolve_keep_both_day(tracker, item, chosen_rating=8)
    entry = tracker.entries["2026-06-04"]["Body & Presence"]
    assert "called mom" in entry["notes"]
    assert "called dad" in entry["notes"]
    assert entry["rating"] == 8
    remaining = resolve.needs_review_items(tracker.sync_conflicts)
    assert remaining == []


def test_resolve_keep_one_computer():
    tracker = _TrackerStub()
    item = _day_conflict(computer_notes="keep me", phone_notes="drop me")
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    resolve.resolve_keep_one_side(tracker, item, side="computer")
    entry = tracker.entries["2026-06-04"]["Body & Presence"]
    assert entry["notes"] == "keep me"
    assert not resolve.needs_review_items(tracker.sync_conflicts)


def test_pane_copy_banner_uses_review_wording():
    conflicts = {"items": [{"status": "needs_review"}]}
    text = pane_copy.needs_review_banner_text(conflicts)
    assert "needs a look" in text


def test_resolve_preserves_backdate_reason():
    tracker = _TrackerStub()
    tracker.entries["2026-06-04"]["Body & Presence"]["backdate_reason"] = "forgot"
    item = _day_conflict(computer_notes="keep me", phone_notes="drop me")
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    resolve.resolve_keep_one_side(tracker, item, side="computer")
    entry = tracker.entries["2026-06-04"]["Body & Presence"]
    assert entry.get("backdate_reason") == "forgot"


def test_keep_one_replaces_checklist_not_union():
    tracker = _TrackerStub()
    tracker.entries["2026-06-04"]["Body & Presence"]["checklist"] = {"computer": True}
    item = _day_conflict(computer_notes="c", phone_notes="p")
    item["versions"][0]["payload"]["checklist"] = {"computer": True}
    item["versions"][1]["payload"]["checklist"] = {"phone": True}
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    resolve.resolve_keep_one_side(tracker, item, side="phone")
    cl = tracker.entries["2026-06-04"]["Body & Presence"]["checklist"]
    assert cl == {"phone": True}
    assert "computer" not in cl


def test_hand_edit_clears_matching_review_item():
    tracker = _TrackerStub()
    item = _day_conflict(computer_notes="a", phone_notes="b")
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    assert resolve.resolve_hand_edit_day_entry(tracker, "2026-06-04", "Body & Presence")
    assert resolve.needs_review_items(tracker.sync_conflicts) == []