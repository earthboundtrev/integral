"""Desktop sync merge engine for day entries and todos (#384)."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import paths
import sync_merge
import sync_state
import todos as todos_mod

pytestmark = pytest.mark.usefixtures("_stub_tk_messageboxes")

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge"


def _load_cases() -> list[dict]:
    cases = []
    for path in sorted(FIXTURE_ROOT.glob("*.json")):
        cases.append(json.loads(path.read_text(encoding="utf-8")))
    return cases


def _entries_equal(actual: dict, expected: dict) -> bool:
    return actual == expected


def _todos_equal(actual: dict | None, expected: dict | None) -> bool:
    if expected is None:
        return True
    return todos_mod.normalize_todos(actual or {}) == todos_mod.normalize_todos(expected)


@pytest.mark.parametrize("case", _load_cases(), ids=lambda c: c["case_id"])
def test_merge_vector(case: dict):
    outcome = sync_merge.merge_from_fixture_case(case)
    expected = case["expected"]
    if expected["result"] == "refused":
        assert outcome.result == "refused"
        assert outcome.reason == expected.get("reason")
        return
    assert outcome.result == "merged"
    if "entries" in expected:
        assert outcome.entries == expected["entries"]
    if "todos" in expected:
        assert _todos_equal(outcome.todos, expected["todos"])
    assert outcome.sync_conflicts_new == expected.get("sync_conflicts_new", 0)
    if expected.get("noop"):
        assert outcome.noop is True
    if "workout_sessions" in expected:
        assert outcome.workout_sessions == expected["workout_sessions"]
    if "workout_sets" in expected:
        assert outcome.workout_sets == expected["workout_sets"]
    if "exercises" in expected:
        assert outcome.exercises == expected["exercises"]
    conflict_meta = expected.get("conflict")
    if conflict_meta:
        items = outcome.sync_conflicts.get("items") or []
        match = [it for it in items if it.get("record_key") == conflict_meta["record_key"]]
        assert len(match) == 1
        sources = sorted(v["source"] for v in match[0].get("versions") or [])
        assert sources == sorted(conflict_meta["sources"])


SYMMETRIC_CASES = frozenset(
    {
        "notes_same_line_conflict",
        "rating_disagreement",
        "both_new_same_day_category",
        "notes_append_both_sides",
    }
)


@pytest.mark.parametrize(
    "case_id",
    sorted(SYMMETRIC_CASES),
)
def test_merge_symmetric_conflict_ids(case_id: str):
    case = json.loads((FIXTURE_ROOT / f"{case_id}.json").read_text(encoding="utf-8"))
    forward = sync_merge.merge_from_fixture_case(case)

    swapped_local = {
        "entries": _bundle_entries_as_local(case["incoming_bundle"]),
        "todos": {"items": list(case["incoming_bundle"].get("todos") or [])},
    }
    swapped_bundle = dict(case["local"])
    swapped_bundle = _local_to_bundle(case["local"], case["incoming_bundle"])
    snapshots = sync_state.build_record_snapshots_from_journal(case["base"])
    reverse = sync_merge.merge_sync_bundle(
        swapped_local,
        case.get("base_record_hashes") or {},
        snapshots,
        swapped_bundle,
        local_label=sync_merge.INCOMING_SOURCE_LABEL,
        incoming_label=sync_merge.LOCAL_SOURCE_LABEL,
    )
    assert forward.result == "merged" and reverse.result == "merged"
    f_ids = sorted(
        it.get("conflict_id") for it in (forward.sync_conflicts.get("items") or []) if it.get("conflict_id")
    )
    r_ids = sorted(
        it.get("conflict_id") for it in (reverse.sync_conflicts.get("items") or []) if it.get("conflict_id")
    )
    assert f_ids == r_ids


def _bundle_entries_as_local(bundle: dict) -> dict:
    entries: dict = {}
    for row in bundle.get("day_entries") or []:
        date = str(row["date"])
        category = str(row["category"])
        entries.setdefault(date, {})[category] = {
            "rating": row.get("rating", 0),
            "checklist": row.get("checklist") or {},
            "metrics": row.get("metrics") or {},
            "notes": row.get("notes") or "",
        }
    return entries


def _local_to_bundle(local: dict, template: dict) -> dict:
    bundle = dict(template)
    day_entries = []
    for date, cats in (local.get("entries") or {}).items():
        for category, entry in (cats or {}).items():
            day_entries.append(
                {
                    "date": date,
                    "category": category,
                    "rating": entry.get("rating", 0),
                    "checklist": entry.get("checklist") or {},
                    "metrics": entry.get("metrics") or {},
                    "notes": entry.get("notes") or "",
                }
            )
    bundle["day_entries"] = day_entries
    bundle["todos"] = list(todos_mod.list_items(local.get("todos") or {}))
    return bundle


def test_assert_merge_ready_refuses_when_vault_locked():
    tracker = SimpleNamespace(
        settings={"encryption_enabled": True},
        vault_passphrase=None,
        _journal_load_complete=True,
    )
    with pytest.raises(sync_merge.SyncMergeRefused, match="Unlock the vault"):
        sync_merge.assert_merge_ready_for_apply(tracker)


def test_assert_merge_ready_refuses_when_journal_loading():
    tracker = SimpleNamespace(
        settings={"encryption_enabled": False},
        vault_passphrase=None,
        _journal_load_complete=False,
    )
    with pytest.raises(sync_merge.SyncMergeRefused, match="still loading"):
        sync_merge.assert_merge_ready_for_apply(tracker)


def test_record_drop_refused_without_confirmation():
    case = json.loads((FIXTURE_ROOT / "todo_delete_vs_unedited.json").read_text(encoding="utf-8"))
    peer_id = case["incoming_bundle"]["exporter_device_id"]
    sync_st = sync_state.with_peer_hashes(
        sync_state.empty_sync_state(),
        peer_id,
        case["base_record_hashes"],
        record_snapshots=sync_state.build_record_snapshots_from_journal(case["base"]),
    )
    tracker = SimpleNamespace(
        entries=case["local"].get("entries", {}),
        todos=case["local"].get("todos", {}),
        sync_state=sync_st,
        sync_conflicts=sync_state.empty_sync_conflicts(),
        settings={"encryption_enabled": False, "fitness": {}},
        vault_passphrase=None,
        _journal_load_complete=True,
        _payload=lambda: {},
        cancel_pending_save=lambda: None,
        wait_for_save_idle=lambda **kwargs: True,
    )
    mock_repo = SimpleNamespace(
        initialize=lambda: None,
        list_exercises=lambda: [],
        list_workout_sessions=lambda limit=0: [],
        list_workout_sets=lambda _sid: [],
    )
    drop_outcome = sync_merge.MergeResult(
        result="merged",
        entries={},
        todos={"items": []},
        workout_sessions={},
        workout_sets={},
        exercises={},
        sync_conflicts=sync_state.empty_sync_conflicts(),
        sync_state=sync_st,
        noop=False,
    )
    with patch("sync_workout_store.catalog_seed_exercise_ids", return_value=set()), patch(
        "sync_merge.merge_sync_bundle",
        return_value=drop_outcome,
    ), patch("sync_atomic_apply.atomic_apply_sync_merge") as atomic_apply:
        applied = sync_merge.apply_bundle_merge_to_tracker(
            tracker,
            case["incoming_bundle"],
            repo=mock_repo,
        )
        atomic_apply.assert_not_called()
    assert applied.result == "refused"
    assert applied.reason == "record_count_drop"


def test_pytest_journal_canary_after_merge_suite():
    paths.assert_pytest_data_dir_is_temp(os.environ.get(paths.INTEGRAL_DATA_DIR_ENV, ""))


def test_partial_bundle_does_not_revert_merged_notes():
    case = json.loads((FIXTURE_ROOT / "notes_append_both_sides.json").read_text(encoding="utf-8"))
    first = sync_merge.merge_from_fixture_case(case)
    bundle = copy.deepcopy(case["incoming_bundle"])
    bundle["todos"] = [
        {
            "id": "phone-new",
            "text": "Added later on phone",
            "done": False,
            "work_date": "2026-06-03",
            "category": "Creative/Mental Work",
            "completed_at": "",
        }
    ]
    second = sync_merge.merge_sync_bundle(
        {"entries": first.entries, "todos": first.todos},
        sync_state.peer_hashes(first.sync_state, bundle["exporter_device_id"]),
        sync_state.peer_snapshots(first.sync_state, bundle["exporter_device_id"]),
        bundle,
        existing_sync_state=first.sync_state,
        existing_sync_conflicts=first.sync_conflicts,
    )
    notes = second.entries["2026-06-03"]["Creative/Mental Work"]["notes"]
    assert "line from computer" in notes
    assert "line from phone" in notes


def test_refuse_truncated_bundle():
    with pytest.raises(sync_merge.SyncMergeRefused):
        sync_merge.validate_incoming_bundle({"bundle_kind": "integral_sync_v1"})


def test_two_integral_data_dir_folders_isolated(tmp_path, monkeypatch):
    from tests.integral_pytest_data import point_integral_data_dir

    paths.reset_ephemeral_pytest_journal_write_roots()
    dir_a = tmp_path / "data-a"
    dir_b = tmp_path / "data-b"
    dir_a.mkdir()
    dir_b.mkdir()
    point_integral_data_dir(monkeypatch, dir_a)
    paths.register_pytest_journal_write_root(str(tmp_path / "root-a"))
    path_a = paths.data_file()
    os.makedirs(os.path.dirname(path_a), exist_ok=True)
    with open(path_a, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"marker": "a"}))
    bytes_a = open(path_a, "rb").read()

    point_integral_data_dir(monkeypatch, dir_b)
    paths.register_pytest_journal_write_root(str(tmp_path / "root-b"))
    path_b = paths.data_file()
    os.makedirs(os.path.dirname(path_b), exist_ok=True)
    with open(path_b, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"marker": "b"}))

    point_integral_data_dir(monkeypatch, dir_a)
    assert open(path_a, "rb").read() == bytes_a


def test_replayed_phone_bundle_noop_after_merge():
    case = json.loads((FIXTURE_ROOT / "notes_append_both_sides.json").read_text(encoding="utf-8"))
    first = sync_merge.merge_from_fixture_case(case)
    assert first.result == "merged"
    assert first.sync_conflicts_new == 0
    second = sync_merge.merge_sync_bundle(
        {"entries": first.entries, "todos": first.todos},
        sync_state.peer_hashes(first.sync_state, case["incoming_bundle"]["exporter_device_id"]),
        sync_state.peer_snapshots(first.sync_state, case["incoming_bundle"]["exporter_device_id"]),
        case["incoming_bundle"],
        existing_sync_state=first.sync_state,
        existing_sync_conflicts=first.sync_conflicts,
    )
    assert second.entries == first.entries
    notes = second.entries["2026-06-03"]["Creative/Mental Work"]["notes"]
    assert "line from computer" in notes