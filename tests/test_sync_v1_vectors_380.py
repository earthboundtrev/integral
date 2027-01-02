"""#380: sync merge/refusal fixtures match SPEC-SYNC-001 schema."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import sync_hash

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "merge"

REQUIRED_CASE_KEYS = frozenset(
    {
        "case_id",
        "description",
        "base",
        "base_record_hashes",
        "local",
        "incoming_bundle",
        "expected",
    }
)

BUNDLE_KEYS = frozenset(
    {
        "bundle_format_version",
        "bundle_kind",
        "exporter_device_id",
        "exported_at",
        "day_entries",
        "todos",
        "workout_sessions",
        "workout_sets",
        "exercises",
    }
)


def _load_cases() -> list[Path]:
    return sorted(FIXTURE_ROOT.glob("*.json"))


@pytest.mark.parametrize("path", _load_cases(), ids=lambda p: p.stem)
def test_merge_fixture_schema(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = REQUIRED_CASE_KEYS - data.keys()
    assert not missing, f"{path.name} missing keys: {missing}"

    bundle = data["incoming_bundle"]
    assert bundle.get("bundle_kind") == "integral_sync_v1"
    assert BUNDLE_KEYS <= bundle.keys()

    expected = data["expected"]
    assert expected["result"] in {"merged", "refused"}
    if expected["result"] == "refused":
        assert expected.get("reason")
    else:
        assert "sync_conflicts_new" in expected

    computed = sync_hash.hashes_for_base_state(data["base"])
    assert data["base_record_hashes"] == computed, (
        f"{path.name}: base_record_hashes do not match canonical hashes of base snapshot"
    )


def test_merge_fixture_catalog_covers_core_cases():
    ids = {json.loads(p.read_text(encoding="utf-8"))["case_id"] for p in _load_cases()}
    required = {
        "no_change",
        "one_sided_edit",
        "notes_append_both_sides",
        "notes_same_line_conflict",
        "rating_disagreement",
        "empty_bundle",
        "unknown_bundle_version",
        "day_missing_not_delete",
        "todo_delete_vs_edited",
        "todo_delete_vs_unedited",
        "both_new_same_day_category",
        "duplicate_todo_id_in_bundle",
        "empty_base_first_sync",
        "replayed_bundle_noop",
        "clock_skew_ignored",
        "workout_session_delete_vs_unedited",
        "workout_session_local_delete_incoming_edit_keeps_sets",
        "workout_session_local_delete_restore_sets_from_base",
        "workout_set_with_custom_exercise",
        "workout_set_missing_exercise_refused",
        "duplicate_custom_exercise_same_on_both",
    }
    assert required <= ids