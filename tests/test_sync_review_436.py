"""Kept-both review rating radio labels (#436)."""

from __future__ import annotations

import copy
import tkinter as tk
from tkinter import ttk
from unittest.mock import MagicMock

import pytest
import sync_conflict_resolve as resolve
import sync_pairing_store as pairing_store
import sync_review_copy as review_copy
import sync_review_ui as review_ui
from sync_merge import INCOMING_SOURCE_LABEL, LOCAL_SOURCE_LABEL
from theme import get_theme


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


def test_merge_stamped_phone_exporter_id_without_pairing_still_phone(monkeypatch):
    """File/USB phone imports get exporter id stamped but may not be WiFi-paired."""
    item = _day_conflict(computer_rating=8, phone_rating=3)
    item["incoming_exporter_device_id"] = "phone-usb-export-uuid"

    monkeypatch.setattr(pairing_store, "list_paired_peers", lambda: [])

    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    assert row.radios[1] == (3, "3 phone, newer")


def test_pairing_store_unreadable_falls_back_to_phone(monkeypatch):
    item = _day_conflict(computer_rating=8, phone_rating=3)
    item["incoming_exporter_device_id"] = "any-id"

    def _broken():
        raise pairing_store.PairingStoreError("bad store")

    monkeypatch.setattr(pairing_store, "list_paired_peers", _broken)

    assert resolve.incoming_rating_side_label(item) == "phone"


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
    plain_labels = [lbl for lbl in _labels_in(review_root) if lbl.cget("text") == "7 (same on both)"]
    assert plain_labels and plain_labels[0].winfo_ismapped()


def test_matching_ratings_keep_both_stores_rating():
    tracker = _TrackerStub()
    item = _day_conflict(computer_rating=7, phone_rating=7)
    tracker.sync_conflicts = {"items": [copy.deepcopy(item)]}
    row = resolve.rating_row_ui_for_item(item)
    assert row is not None
    resolve.resolve_keep_both_day(tracker, item, chosen_rating=row.default_rating)
    assert tracker.entries["2026-06-04"]["Body & Presence"]["rating"] == 7