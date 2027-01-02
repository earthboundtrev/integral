"""Refuse replaying an older sync file from the same device (#428)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import sync_merge
import sync_state
import vault
from tests.integral_pytest_data import point_integral_data_dir
from tests.test_first_sync_393 import (
    _PASS,
    _bind_tracker_payload,
    _tracker_for_journal,
)

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

DEVICE_A = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CAT = "Body & Presence"
DATE = "2026-06-01"
WORKOUT_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge" / "workout_set_with_custom_exercise.json"
)


def _bundle(
    *,
    exported_at: str,
    notes: str,
    todos: list | None = None,
    export_seq: int | None = None,
) -> dict:
    bundle = {
        "bundle_format_version": 1,
        "bundle_kind": "integral_sync_v1",
        "exporter_device_id": DEVICE_A,
        "exported_at": exported_at,
        "day_entries": [
            {
                "date": DATE,
                "category": CAT,
                "rating": 7,
                "checklist": {},
                "metrics": {},
                "notes": notes,
            }
        ],
        "todos": todos or [],
        "workout_sessions": [],
        "workout_sets": [],
        "exercises": [],
    }
    if export_seq is not None:
        bundle["export_seq"] = export_seq
    sync_merge.validate_incoming_bundle(bundle)
    return bundle


def _bundle_unvalidated(
    *,
    exported_at: str = "2026-06-10T12:00:00Z",
    notes: str = "x",
    export_seq: object | None = None,
    exporter_device_id: str = DEVICE_A,
) -> dict:
    bundle = {
        "bundle_format_version": 1,
        "bundle_kind": "integral_sync_v1",
        "exporter_device_id": exporter_device_id,
        "exported_at": exported_at,
        "day_entries": [
            {
                "date": DATE,
                "category": CAT,
                "rating": 7,
                "checklist": {},
                "metrics": {},
                "notes": notes,
            }
        ],
        "todos": [],
        "workout_sessions": [],
        "workout_sets": [],
        "exercises": [],
    }
    if export_seq is not None:
        bundle["export_seq"] = export_seq
    return bundle


def _empty_local() -> dict:
    return {
        "entries": {},
        "todos": {"items": []},
        "workout_sessions": {},
        "workout_sets": {},
        "exercises": {},
    }


def _local_from_notes(notes: str) -> dict:
    return {
        "entries": {DATE: {CAT: {"rating": 7, "checklist": {}, "metrics": {}, "notes": notes}}},
        "todos": {"items": []},
        "workout_sessions": {},
        "workout_sets": {},
        "exercises": {},
    }


def _merge(local: dict, incoming: dict, *, sync_state_in: dict | None = None) -> sync_merge.MergeResult:
    peer_id = incoming["exporter_device_id"]
    return sync_merge.merge_sync_bundle(
        local,
        sync_state.peer_hashes(sync_state_in or {}, peer_id),
        sync_state.peer_snapshots(sync_state_in or {}, peer_id),
        incoming,
        existing_sync_state=sync_state_in,
    )


def test_f2_then_f1_stale_then_f2_reimport_noops_not_older_refused():
    f2 = _bundle(exported_at="2026-06-10T12:00:02Z", notes="seq-two", export_seq=2)
    first = _merge(_empty_local(), f2)
    f1 = _bundle(exported_at="2026-06-10T12:00:00Z", notes="seq-one", export_seq=1)
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        f1,
        sync_state_in=first.sync_state,
    )
    assert second.stale_peer_bundle is True
    assert second.entries[DATE][CAT]["notes"] == "seq-two"
    third = _merge(
        {"entries": second.entries, "todos": second.todos},
        f2,
        sync_state_in=second.sync_state,
    )
    assert third.result == "merged"
    assert third.reason != "older_bundle"
    assert third.noop is True
    assert third.entries[DATE][CAT]["notes"] == "seq-two"


def test_newest_first_with_export_seq_keeps_newer_text():
    """F-1: newer export imported first; older seq must not overwrite silently."""
    newer = _bundle(exported_at="2026-06-10T12:00:02Z", notes="A newer", export_seq=2)
    first = _merge(_empty_local(), newer)
    older = _bundle(exported_at="2026-06-10T12:00:00Z", notes="A-day1", export_seq=1)
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        older,
        sync_state_in=first.sync_state,
    )
    assert second.result == "merged"
    assert second.entries[DATE][CAT]["notes"] == "A newer"
    assert second.sync_conflicts_new >= 1


def test_legacy_stale_new_digest_routes_to_review_not_overwrite():
    newer = _bundle(exported_at="2026-06-10T12:00:02Z", notes="newer")
    first = _merge(_empty_local(), newer)
    older = _bundle(exported_at="2026-06-10T12:00:00Z", notes="older")
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        older,
        sync_state_in=first.sync_state,
    )
    assert second.result == "merged"
    assert second.entries[DATE][CAT]["notes"] == "newer"
    assert second.sync_conflicts_new >= 1


def test_older_file_from_same_device_refused_after_newer_applied():
    a1 = _bundle(exported_at="2026-06-10T12:00:00Z", notes="A-day1", export_seq=1)
    first = _merge(_empty_local(), a1)
    assert first.result == "merged"
    assert first.entries[DATE][CAT]["notes"] == "A-day1"

    a2 = _bundle(exported_at="2026-06-10T12:00:01Z", notes="A newer", export_seq=2)
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        a2,
        sync_state_in=first.sync_state,
    )
    assert second.result == "merged"
    assert second.entries[DATE][CAT]["notes"] == "A newer"

    third = _merge(
        {"entries": second.entries, "todos": second.todos},
        a1,
        sync_state_in=second.sync_state,
    )
    assert third.result == "refused"
    assert third.reason == "older_bundle"
    assert second.entries[DATE][CAT]["notes"] == "A newer"


def test_same_bundle_second_import_noop():
    bundle = _bundle(exported_at="2026-06-10T12:00:00Z", notes="steady")
    first = _merge(_local_from_notes(""), bundle)
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        bundle,
        sync_state_in=first.sync_state,
    )
    assert second.result == "merged"
    assert second.noop is True
    assert second.entries == first.entries


def test_newer_file_from_same_device_still_merges():
    a1 = _bundle(exported_at="2026-06-10T12:00:00Z", notes="v1")
    first = _merge(_empty_local(), a1)
    a2 = _bundle(exported_at="2026-06-10T12:00:05Z", notes="v2")
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        a2,
        sync_state_in=first.sync_state,
    )
    assert second.result == "merged"
    assert second.noop is False
    assert second.entries[DATE][CAT]["notes"] == "v2"


def test_same_second_identical_noop_different_merges():
    same_ts = "2026-06-10T12:00:00Z"
    b1 = _bundle(exported_at=same_ts, notes="alpha")
    first = _merge(_empty_local(), b1)

    replay = _merge(
        {"entries": first.entries, "todos": first.todos},
        b1,
        sync_state_in=first.sync_state,
    )
    assert replay.noop is True

    b2 = _bundle(exported_at=same_ts, notes="alpha beta")
    merged = _merge(
        {"entries": first.entries, "todos": first.todos},
        b2,
        sync_state_in=first.sync_state,
    )
    assert merged.result == "merged"
    assert merged.noop is False
    assert merged.stale_peer_bundle is True
    assert merged.entries[DATE][CAT]["notes"] == "alpha"
    assert merged.sync_conflicts_new >= 1


def test_same_hash_reexport_later_then_middle_replay_refused():
    b1 = _bundle(exported_at="2026-06-10T12:00:00Z", notes="steady")
    first = _merge(_empty_local(), b1)
    b2 = _bundle(exported_at="2026-06-10T12:00:03Z", notes="steady")
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        b2,
        sync_state_in=first.sync_state,
    )
    assert second.noop is True
    c = _bundle(exported_at="2026-06-10T12:00:05Z", notes="steady newest")
    third = _merge(
        {"entries": second.entries, "todos": second.todos},
        c,
        sync_state_in=second.sync_state,
    )
    assert third.entries[DATE][CAT]["notes"] == "steady newest"
    replay = _merge(
        {"entries": third.entries, "todos": third.todos},
        b2,
        sync_state_in=third.sync_state,
    )
    assert replay.result == "refused"
    assert replay.reason == "older_bundle"
    assert third.entries[DATE][CAT]["notes"] == "steady newest"


def test_prefix_replay_of_longer_older_export_refused():
    long = _bundle(exported_at="2026-06-10T12:00:00Z", notes="Hello world extra")
    first = _merge(_empty_local(), long)
    short = _bundle(exported_at="2026-06-10T12:00:02Z", notes="Hello world")
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        short,
        sync_state_in=first.sync_state,
    )
    assert second.entries[DATE][CAT]["notes"] == "Hello world"
    third = _merge(
        {"entries": second.entries, "todos": second.todos},
        long,
        sync_state_in=second.sync_state,
    )
    assert third.result == "refused"
    assert third.reason == "older_bundle"


def test_same_utc_second_routes_different_content_to_stale_review():
    ts = "2026-06-10T12:00:00Z"
    first = _merge(_empty_local(), _bundle(exported_at=ts, notes="one"))
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        _bundle(exported_at="2026-06-10T12:00:00.050Z", notes="one two"),
        sync_state_in=first.sync_state,
    )
    assert second.result == "merged"
    assert second.stale_peer_bundle is True
    assert second.entries[DATE][CAT]["notes"] == "one"
    assert second.sync_conflicts_new >= 1


def test_backward_clock_newer_bundle_still_merges():
    a2 = _bundle(exported_at="2026-06-10T12:00:10Z", notes="A newer", export_seq=2)
    first = _merge(_empty_local(), a2)
    assert first.entries[DATE][CAT]["notes"] == "A newer"

    a3_clock_back = _bundle(
        exported_at="2026-06-10T12:00:01Z",
        notes="A newer and even more",
        export_seq=3,
    )
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        a3_clock_back,
        sync_state_in=first.sync_state,
    )
    assert second.result == "merged"
    assert second.reason != "older_bundle"
    assert second.entries[DATE][CAT]["notes"] == "A newer and even more"
    peer = second.sync_state["peers"][DEVICE_A]
    assert peer["last_sync_at"] == "2026-06-10T12:00:10Z"


def test_apply_refusal_leaves_encrypted_journal_unchanged(tmp_path, monkeypatch):
    point_integral_data_dir(monkeypatch, str(tmp_path / "data-root"))
    journal_path = str(tmp_path / "data-root" / "profiles" / "default" / "data.json")
    os.makedirs(os.path.dirname(journal_path), exist_ok=True)
    payload = {
        "entries": {},
        "todos": {"items": []},
        "settings": {"encryption_enabled": True, "fitness": {}},
        "sync_state": {},
    }
    tracker = _tracker_for_journal(journal_path, passphrase=_PASS, payload=payload)
    _bind_tracker_payload(tracker)

    a1 = _bundle(exported_at="2026-06-10T12:00:00Z", notes="A-day1", export_seq=1)
    a2 = _bundle(exported_at="2026-06-10T12:00:01Z", notes="A newer", export_seq=2)
    mid = sync_merge.apply_bundle_merge_to_tracker(tracker, a1)
    assert mid.result == "merged"
    tracker.entries = mid.entries
    tracker.sync_state = mid.sync_state
    second = sync_merge.apply_bundle_merge_to_tracker(tracker, a2)
    assert second.result == "merged"
    tracker.entries = second.entries
    tracker.sync_state = second.sync_state
    before = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()

    refused = sync_merge.apply_bundle_merge_to_tracker(tracker, a1)
    assert refused.result == "refused"
    assert refused.reason == "older_bundle"
    after = hashlib.sha256(open(journal_path, "rb").read()).hexdigest()
    assert after == before
    data = vault.load_data_file(journal_path, _PASS)
    assert data["entries"][DATE][CAT]["notes"] == "A newer"


def test_blank_exporter_device_id_refused_as_malformed():
    with pytest.raises(sync_merge.SyncMergeRefused) as exc:
        sync_merge.validate_incoming_bundle(_bundle_unvalidated(exporter_device_id="   "))
    assert exc.value.reason == "malformed_bundle"


def test_whitespace_exporter_device_id_merge_refused_not_older_bypass():
    newer = _merge(_empty_local(), _bundle(exported_at="2026-06-10T12:00:02Z", notes="keep", export_seq=2))
    older_bad_id = _bundle_unvalidated(
        exported_at="2026-06-10T12:00:00Z",
        notes="overwrite attempt",
        export_seq=1,
        exporter_device_id="\t",
    )
    out = _merge(
        {"entries": newer.entries, "todos": newer.todos},
        older_bad_id,
        sync_state_in=newer.sync_state,
    )
    assert out.result == "refused"
    assert out.reason == "malformed_bundle"
    assert newer.entries[DATE][CAT]["notes"] == "keep"


def test_malformed_export_seq_bool_refused():
    with pytest.raises(sync_merge.SyncMergeRefused) as exc:
        sync_merge.validate_incoming_bundle(_bundle_unvalidated(export_seq=True))
    assert exc.value.reason == "malformed_bundle"


def test_malformed_export_seq_float_inf_refused():
    with pytest.raises(sync_merge.SyncMergeRefused) as exc:
        sync_merge.validate_incoming_bundle(_bundle_unvalidated(export_seq=float("inf")))
    assert exc.value.reason == "malformed_bundle"


def test_malformed_export_seq_out_of_range_refused():
    with pytest.raises(sync_merge.SyncMergeRefused) as exc:
        sync_merge.validate_incoming_bundle(
            _bundle_unvalidated(export_seq=sync_merge.MAX_EXPORT_SEQ)
        )
    assert exc.value.reason == "malformed_bundle"


def test_malformed_exported_at_timestamp_overflow_refused(monkeypatch):
    def _overflow(_dt):
        raise OverflowError

    monkeypatch.setattr(sync_merge, "_sync_instant_seconds", _overflow)
    with pytest.raises(sync_merge.SyncMergeRefused) as exc:
        sync_merge.validate_incoming_bundle(_bundle_unvalidated(exported_at="2026-06-10T12:00:00Z"))
    assert exc.value.reason == "malformed_bundle"


def test_damaged_peer_missing_hwm_routes_to_review_not_overwrite():
    local = _local_from_notes("local wins")
    damaged = sync_state.with_peer_hashes(
        sync_state.empty_sync_state(),
        DEVICE_A,
        sync_state.build_day_entry_hash_map(local["entries"]),
        record_snapshots=sync_state.build_record_snapshots_from_journal(local),
    )
    assert sync_state.peer_max_applied_export_seq(damaged, DEVICE_A) is None
    assert sync_state.peer_last_sync_at(damaged, DEVICE_A) is None
    older = _bundle(exported_at="2026-06-10T12:00:00Z", notes="peer older", export_seq=1)
    out = _merge(local, older, sync_state_in=damaged)
    assert out.stale_peer_bundle is True
    assert out.entries[DATE][CAT]["notes"] == "local wins"
    assert out.sync_conflicts_new >= 1


def test_legacy_equal_export_epoch_treated_as_stale_review():
    first = _merge(_empty_local(), _bundle(exported_at="2026-06-10T12:00:00Z", notes="first"))
    same_time = _bundle(exported_at="2026-06-10T12:00:00Z", notes="same second different")
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        same_time,
        sync_state_in=first.sync_state,
    )
    assert second.stale_peer_bundle is True
    assert second.entries[DATE][CAT]["notes"] == "first"


def test_export_seq_stale_when_peer_lacks_max_seq_uses_legacy_hwm():
    """Post-upgrade peer has last_sync_at/epoch but no max_applied_export_seq yet."""
    newer_legacy = _bundle(exported_at="2026-06-10T12:00:02Z", notes="newer")
    first = _merge(_empty_local(), newer_legacy)
    assert sync_state.peer_max_applied_export_seq(first.sync_state, DEVICE_A) is None
    assert sync_state.peer_last_sync_at(first.sync_state, DEVICE_A) is not None

    older_with_seq = _bundle(
        exported_at="2026-06-10T12:00:00Z",
        notes="older",
        export_seq=1,
    )
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        older_with_seq,
        sync_state_in=first.sync_state,
    )
    assert second.stale_peer_bundle is True
    assert second.entries[DATE][CAT]["notes"] == "newer"


def test_case_a_never_applied_older_seq_flags_stale_review():
    newer = _merge(_empty_local(), _bundle(exported_at="2026-06-10T12:00:02Z", notes="keep", export_seq=2))
    older = _merge(
        {"entries": newer.entries, "todos": newer.todos},
        _bundle(exported_at="2026-06-10T12:00:00Z", notes="drop-me", export_seq=1),
        sync_state_in=newer.sync_state,
    )
    assert older.stale_peer_bundle is True
    assert older.entries[DATE][CAT]["notes"] == "keep"
    assert older.sync_conflicts_new >= 1


def test_case_b_stale_bundle_blocks_record_drop_even_with_confirm():
    case = json.loads(WORKOUT_FIXTURE.read_text(encoding="utf-8"))
    seeds = set(case.get("seed_exercise_ids") or [])
    incoming = dict(case["incoming_bundle"])
    incoming["exporter_device_id"] = DEVICE_A
    incoming["export_seq"] = 2
    incoming["exported_at"] = "2026-06-10T12:02:00Z"
    incoming["day_entries"] = [
        {
            "date": DATE,
            "category": CAT,
            "rating": 7,
            "checklist": {},
            "metrics": {},
            "notes": "with workout",
        }
    ]
    first = sync_merge.merge_sync_bundle(
        case["local"], {}, {}, incoming, seed_exercise_ids=seeds
    )
    assert first.workout_sessions
    older = dict(incoming)
    older["export_seq"] = 1
    older["exported_at"] = "2026-06-10T12:00:00Z"
    older["workout_sessions"] = []
    older["workout_sets"] = []
    older["exercises"] = []
    older["day_entries"] = [
        {
            "date": DATE,
            "category": CAT,
            "rating": 7,
            "checklist": {},
            "metrics": {},
            "notes": "older notes",
        }
    ]
    local = {
        **case["local"],
        "entries": first.entries,
        "workout_sessions": first.workout_sessions,
        "workout_sets": first.workout_sets,
        "exercises": first.exercises,
    }
    peer_id = DEVICE_A
    second = sync_merge.merge_sync_bundle(
        local,
        sync_state.peer_hashes(first.sync_state, peer_id),
        sync_state.peer_snapshots(first.sync_state, peer_id),
        older,
        existing_sync_state=first.sync_state,
        seed_exercise_ids=seeds,
    )
    assert second.stale_peer_bundle is True
    assert len(second.workout_sessions) == len(first.workout_sessions)
    assert second.entries[DATE][CAT]["notes"] == "with workout"
    assert second.sync_conflicts_new >= 1


def test_case_c_replay_lower_seq_after_backward_clock_keeps_newer_notes():
    mid = _merge(_empty_local(), _bundle(exported_at="2026-06-10T12:00:02Z", notes="v2", export_seq=2))
    top = _merge(
        {"entries": mid.entries, "todos": mid.todos},
        _bundle(exported_at="2026-06-10T12:00:01Z", notes="v3", export_seq=3),
        sync_state_in=mid.sync_state,
    )
    assert top.entries[DATE][CAT]["notes"] == "v3"
    replay = _merge(
        {"entries": top.entries, "todos": top.todos},
        _bundle(exported_at="2026-06-10T12:00:00Z", notes="v1", export_seq=1),
        sync_state_in=top.sync_state,
    )
    assert replay.entries[DATE][CAT]["notes"] == "v3"
    assert replay.stale_peer_bundle or replay.sync_conflicts_new >= 1


def test_case_d_high_water_survives_digest_cap_eviction():
    state = None
    local = _empty_local()
    for seq in range(1, 67):
        minute = seq % 60
        hour = 12 + seq // 60
        exported = f"2026-06-10T{hour:02d}:{minute:02d}:00Z"
        out = _merge(
            local,
            _bundle(exported_at=exported, notes=f"note-{seq}", export_seq=seq),
            sync_state_in=state,
        )
        local = {"entries": out.entries, "todos": out.todos}
        state = out.sync_state
    peer = state["peers"][DEVICE_A]
    assert peer["max_applied_export_seq"] == 66
    assert len(peer.get("applied_bundle_digests") or []) <= 64
    replay_first = _merge(
        local,
        _bundle(exported_at="2026-06-10T12:00:00Z", notes="note-1", export_seq=1),
        sync_state_in=state,
    )
    assert replay_first.entries[DATE][CAT]["notes"] == "note-66"
    assert replay_first.stale_peer_bundle or replay_first.result == "refused"


def test_case_e_exported_at_offset_spelling_does_not_bypass_guard():
    first = _merge(
        _empty_local(),
        _bundle(exported_at="2026-06-10T17:00:00Z", notes="aligned", export_seq=1),
    )
    respelled = _bundle(exported_at="2026-06-10T12:00:00-05:00", notes="aligned", export_seq=1)
    assert sync_merge.bundle_digest(_bundle(exported_at="2026-06-10T17:00:00Z", notes="aligned", export_seq=1)) == sync_merge.bundle_digest(
        respelled
    )
    second = _merge(
        {"entries": first.entries, "todos": first.todos},
        respelled,
        sync_state_in=first.sync_state,
    )
    assert second.noop is True or second.result == "refused"
    assert first.entries[DATE][CAT]["notes"] == "aligned"