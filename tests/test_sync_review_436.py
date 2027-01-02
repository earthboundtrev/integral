"""Kept-both review rating radio labels (#436)."""

from __future__ import annotations

import copy
import tkinter as tk
from tkinter import ttk
from unittest.mock import MagicMock

import pytest
import sync_conflict_resolve as resolve
import sync_merge
import sync_pairing_store as pairing_store
import sync_review_copy as review_copy
import sync_review_ui as review_ui
import sync_state
from sync_merge import INCOMING_SOURCE_LABEL, LOCAL_SOURCE_LABEL
from theme import get_theme

_MERGE_DATE = "2026-06-11"
_MERGE_CAT = "Spiritual Development"
_PHONE_EXPORTER = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_OTHER_COMPUTER_EXPORTER = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def _day_conflict(
    *,
    computer_notes: str = "c",
    phone_notes: str = "p",
    computer_rating: int,
    phone_rating: int,
) -> dict:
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


def test_phone_peer_differing_rating_radio_labels_and_default():
    item = _day_conflict(computer_rating=8, phone_rating=3)
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None and not row.matched
    assert row.default_rating == 3
    assert row.radios == (
        (8, "8 computer"),
        (3, "3 phone, newer"),
    )


def test_computer_newer_suffix_on_computer_radio_only():
    labels = review_copy.rating_radio_option_labels(
        computer=8,
        incoming=3,
        incoming_side="phone",
        default_rating=8,
        default_label="newer",
    )
    assert labels == ((8, "8 computer, newer"), (3, "3 phone"))


class _TrackerStub:
    def __init__(self) -> None:
        self.entries: dict = {"2026-06-04": {"Body & Presence": {"rating": 7, "notes": "local"}}}
        self.todos: dict = {"items": []}
        self.sync_conflicts: dict = {"items": []}
        self.sync_state: dict = {}


def test_keep_both_stores_selected_rating_from_default():
    tracker = _TrackerStub()
    item = _day_conflict(computer_rating=8, phone_rating=3)
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    resolve.resolve_keep_both_day(tracker, item, chosen_rating=3)
    entry = tracker.entries["2026-06-04"]["Body & Presence"]
    assert entry["rating"] == 3


def test_named_computer_peer_incoming_label_not_phone(monkeypatch):
    item = _day_conflict(computer_rating=8, phone_rating=3)
    item["incoming_exporter_device_id"] = "laptop-uuid-1"
    item["incoming_exporter_display_name"] = "Office Laptop"

    monkeypatch.setattr(pairing_store, "list_paired_peers", lambda: [])

    assert resolve.incoming_rating_side_label(item) == "Office Laptop"
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 Office Laptop, newer")
    assert "phone" not in row.radios[1][1].lower()


def test_unnamed_computer_peer_falls_back_to_other_computer(monkeypatch):
    item = _day_conflict(computer_rating=5, phone_rating=9)
    item["incoming_exporter_device_id"] = "unknown-desktop-uuid"
    item["incoming_peer_kind"] = "computer"

    monkeypatch.setattr(pairing_store, "list_paired_peers", lambda: [])

    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (9, "9 other computer, newer")
    assert "phone" not in row.radios[1][1]


def _day_entry(rating: int) -> dict:
    return {
        "rating": rating,
        "checklist": {},
        "metrics": {},
        "notes": "ok",
    }


def _merge_rating_disagreement_bundle(**overrides: object) -> dict:
    bundle = {
        "bundle_format_version": 1,
        "bundle_kind": "integral_sync_v1",
        "exporter_device_id": _OTHER_COMPUTER_EXPORTER,
        "exported_at": "2026-06-10T12:00:00Z",
        "day_entries": [
            {
                "date": _MERGE_DATE,
                "category": _MERGE_CAT,
                "rating": 3,
                "checklist": {},
                "metrics": {},
                "notes": "ok",
            }
        ],
        "todos": [],
        "workout_sessions": [],
        "workout_sets": [],
        "exercises": [],
    }
    bundle.update(overrides)
    return bundle


def _merge_rating_disagreement(bundle: dict) -> dict:
    base = {
        "entries": {_MERGE_DATE: {_MERGE_CAT: _day_entry(5)}},
        "todos": {"items": []},
    }
    local = {
        "entries": {_MERGE_DATE: {_MERGE_CAT: _day_entry(8)}},
        "todos": {"items": []},
    }
    snapshots = sync_state.build_record_snapshots_from_merge_state(base)
    hashes = sync_state.build_day_entry_hash_map(base["entries"])
    outcome = sync_merge.merge_sync_bundle(local, hashes, snapshots, bundle)
    assert outcome.sync_conflicts_new == 1
    item = outcome.sync_conflicts["items"][0]
    assert item["kind"] == "day_entry"
    return item


def test_merge_phone_metadata_labels_incoming_phone(monkeypatch):
    monkeypatch.setattr(pairing_store, "list_paired_peers", lambda: [])
    item = _merge_rating_disagreement(
        _merge_rating_disagreement_bundle(
            exporter_device_id=_PHONE_EXPORTER,
            exporter_peer_kind="phone",
        ),
    )
    assert item["incoming_peer_kind"] == "phone"
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 phone, newer")


def test_merge_paired_phone_infers_phone_kind(monkeypatch):
    monkeypatch.setattr(
        pairing_store,
        "list_paired_peers",
        lambda: [
            pairing_store.PairedPeer(
                device_id=_PHONE_EXPORTER,
                display_name="Pixel",
                cert_fingerprint="aa" * 32,
                cert_pem="pem",
                pinned_at="",
            )
        ],
    )
    item = _merge_rating_disagreement(
        _merge_rating_disagreement_bundle(exporter_device_id=_PHONE_EXPORTER),
    )
    assert item["incoming_peer_kind"] == "phone"
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 phone, newer")


def test_merge_other_computer_unnamed_labels_other_computer(monkeypatch):
    monkeypatch.setattr(pairing_store, "list_paired_peers", lambda: [])
    item = _merge_rating_disagreement(
        _merge_rating_disagreement_bundle(exporter_peer_kind="computer"),
    )
    assert item["incoming_peer_kind"] == "computer"
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 other computer, newer")
    assert "phone" not in row.radios[1][1].lower()


def test_merge_named_computer_uses_display_name(monkeypatch):
    monkeypatch.setattr(pairing_store, "list_paired_peers", lambda: [])
    item = _merge_rating_disagreement(
        _merge_rating_disagreement_bundle(
            exporter_peer_kind="computer",
            exporter_display_name="Office Laptop",
        ),
    )
    assert item["incoming_exporter_display_name"] == "Office Laptop"
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 Office Laptop, newer")


def test_stale_older_sync_file_label_not_duplicated():
    item = _day_conflict(computer_rating=8, phone_rating=3)
    item["review_context"] = review_copy.REVIEW_CONTEXT_STALE_OLDER
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 from sync file")
    assert "sync file, from sync file" not in row.radios[1][1]


def test_stale_without_exporter_id_uses_sync_file_side():
    item = _day_conflict(computer_rating=8, phone_rating=3)
    item["review_context"] = review_copy.REVIEW_CONTEXT_STALE_OLDER
    item.pop("incoming_exporter_device_id", None)
    assert resolve.incoming_rating_side_label(item) == "sync file"


def test_merge_stale_bundle_stamps_metadata_and_clean_sync_file_label(monkeypatch):
    newer = _merge_rating_disagreement_bundle(
        exporter_device_id=_OTHER_COMPUTER_EXPORTER,
        exporter_peer_kind="computer",
        exported_at="2026-06-10T12:00:02Z",
        export_seq=2,
    )
    base_local = {
        "entries": {_MERGE_DATE: {_MERGE_CAT: _day_entry(8)}},
        "todos": {"items": []},
    }
    snapshots = sync_state.build_record_snapshots_from_merge_state(
        {"entries": {_MERGE_DATE: {_MERGE_CAT: _day_entry(5)}}, "todos": {"items": []}}
    )
    base_entries = {_MERGE_DATE: {_MERGE_CAT: _day_entry(5)}}
    hashes = sync_state.build_day_entry_hash_map(base_entries)
    monkeypatch.setattr(pairing_store, "list_paired_peers", lambda: [])
    first = sync_merge.merge_sync_bundle(base_local, hashes, snapshots, newer)
    older = _merge_rating_disagreement_bundle(
        exporter_device_id=_OTHER_COMPUTER_EXPORTER,
        exporter_peer_kind="computer",
        exported_at="2026-06-10T12:00:00Z",
        export_seq=1,
        day_entries=[
            {
                "date": _MERGE_DATE,
                "category": _MERGE_CAT,
                "rating": 3,
                "checklist": {},
                "metrics": {},
                "notes": "older",
            }
        ],
    )
    second = sync_merge.merge_sync_bundle(
        {"entries": first.entries, "todos": first.todos},
        sync_state.peer_hashes(first.sync_state, _OTHER_COMPUTER_EXPORTER),
        sync_state.peer_snapshots(first.sync_state, _OTHER_COMPUTER_EXPORTER),
        older,
        existing_sync_state=first.sync_state,
    )
    assert second.stale_peer_bundle is True
    conflicts = [
        it
        for it in second.sync_conflicts.get("items") or []
        if it.get("kind") == "day_entry" and it.get("status") == "needs_review"
    ]
    assert conflicts
    item = conflicts[-1]
    assert item.get("review_context") == review_copy.REVIEW_CONTEXT_STALE_OLDER
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1][1] == "3 from sync file"


def test_paired_phone_device_still_uses_phone(monkeypatch):
    item = _day_conflict(computer_rating=8, phone_rating=3)
    item["incoming_exporter_device_id"] = "phone-device-1"

    monkeypatch.setattr(
        pairing_store,
        "list_paired_peers",
        lambda: [
            pairing_store.PairedPeer(
                device_id="phone-device-1",
                display_name="Pixel",
                cert_fingerprint="aa" * 32,
                cert_pem="pem",
                pinned_at="",
            )
        ],
    )

    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 phone, newer")


def test_matching_ratings_plain_text_no_radiobutton():
    item = _day_conflict(computer_rating=7, phone_rating=7)
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None and row.matched
    assert row.plain_text == "7 (same on both)"


@pytest.fixture
def review_ui_env(monkeypatch):
    root = tk.Tk()
    root.withdraw()
    parent = ttk.Frame(root)
    parent.pack(fill=tk.BOTH, expand=True)
    main_body = ttk.Frame(parent)
    main_body.pack(fill=tk.BOTH, expand=True)

    tracker = MagicMock()
    tracker.root = root
    tracker.theme = get_theme(False)
    tracker.sync_conflicts = {"items": []}
    tracker.sync_state = {}
    tracker._shell_content_mode = "sync"

    state = review_ui.mount_sync_review(
        parent,
        tracker,
        main_body=main_body,
        pane_state={},
        on_queue_changed=lambda: None,
    )
    root.update_idletasks()
    yield root, tracker, state
    root.destroy()


def _radiobuttons_in(widget: tk.Misc) -> list[ttk.Radiobutton]:
    found: list[ttk.Radiobutton] = []
    for child in widget.winfo_children():
        if isinstance(child, ttk.Radiobutton):
            found.append(child)
        found.extend(_radiobuttons_in(child))
    return found


def _labels_in(widget: tk.Misc) -> list[ttk.Label]:
    found: list[ttk.Label] = []
    for child in widget.winfo_children():
        if isinstance(child, ttk.Label):
            found.append(child)
        found.extend(_labels_in(child))
    return found


def test_ui_phone_peer_radios_value_matches_label(review_ui_env, monkeypatch):
    root, tracker, state = review_ui_env
    item = _day_conflict(computer_rating=8, phone_rating=3)
    tracker.sync_conflicts = {"items": [item]}

    state["open_review"]()
    root.update_idletasks()

    review_root = state["review_root"]
    radios = _radiobuttons_in(review_root)
    assert len(radios) == 2
    texts = {rb.cget("text"): int(rb.cget("value")) for rb in radios}
    assert texts["8 computer"] == 8
    assert texts["3 phone, newer"] == 3
    assert int(state["rating_var"].get()) == 3


def test_ui_matching_ratings_no_radiobutton(review_ui_env):
    root, tracker, state = review_ui_env
    item = _day_conflict(computer_rating=7, phone_rating=7)
    tracker.sync_conflicts = {"items": [item]}

    state["open_review"]()
    root.update_idletasks()

    review_root = state["review_root"]
    assert _radiobuttons_in(review_root) == []
    label_texts = [lbl.cget("text") for lbl in _labels_in(review_root)]
    assert "7 (same on both)" in label_texts


def test_matching_ratings_keep_both_stores_rating():
    tracker = _TrackerStub()
    item = _day_conflict(computer_rating=7, phone_rating=7)
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    resolve.resolve_keep_both_day(tracker, item, chosen_rating=row.default_rating)
    assert tracker.entries["2026-06-04"]["Body & Presence"]["rating"] == 7