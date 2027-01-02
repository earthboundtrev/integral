"""Desktop Sync main-pane UI (#388)."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from unittest.mock import MagicMock

import pytest

import nav_items
import sync_pane_copy as copy
from more_menu_ui import MORE_GROUPS, build_more_menu_rows
from goto_ui import build_goto_destinations
from sync_pane_ui import SHELL_CONTENT_SYNC, mount_sync_pane, open_sync_pane
from sync_merge import MergeResult
from theme import get_theme


def test_nav_and_more_include_sync():
    ids = {item.id for item in nav_items.NAV_ITEMS}
    assert "sync" in ids
    data_items = [
        item["id"]
        for group in MORE_GROUPS
        if group["title"] == "DATA & SETTINGS"
        for item in group["items"]
    ]
    assert "sync" in data_items
    assert data_items.index("sync") == data_items.index("export") + 1


def test_format_import_result_lines():
    refused = MergeResult(
        result="refused",
        reason="pre_sync_backup_failed",
        user_message="Not enough disk space for a safety copy.",
    )
    assert "disk" in copy.format_import_result_line(refused).lower()
    noop = MergeResult(result="merged", noop=True)
    assert "matched" in copy.format_import_result_line(noop).lower()
    merged = MergeResult(result="merged", noop=False, sync_conflicts_new=2)
    line = copy.format_import_result_line(merged)
    assert "kept both" in line
    assert "conflict" not in line.lower()
    assert "error" not in line.lower()


def test_backup_note_copy():
    note = copy.backup_success_note("pre-sync-20251207-1405")
    assert "Backed up first" in note
    assert "Safety backups › pre-sync-20251207-1405" in note


def test_latest_last_sync_at_from_peers():
    state = {
        "peers": {
            "a": {"last_sync_at": "2025-12-01T10:00:00Z"},
            "b": {"last_sync_at": "2025-12-02T10:00:00Z"},
        }
    }
    assert copy.latest_last_sync_at(state) == "2025-12-02T10:00:00Z"


@pytest.fixture
def sync_pane_env():
    root = tk.Tk()
    root.withdraw()
    root.geometry("900x600")
    parent = ttk.Frame(root)
    parent.pack(fill=tk.BOTH, expand=True)
    tracker = MagicMock()
    tracker.root = root
    tracker.theme = get_theme(False)
    tracker.settings = {"encryption_enabled": True}
    tracker.sync_conflicts = {"items": []}
    tracker.data_path = "/tmp/unused/data.json"
    tracker.vault_passphrase = "test-passphrase-12"
    tracker._journal_load_complete = True
    tracker._shell_content_mode = "today"
    tracker._content_pane = parent
    tracker._dashboard_ready = True
    tracker._content_build_busy = None
    tracker.ensure_status_banner = MagicMock(return_value=MagicMock())
    tracker.show_backup = MagicMock()
    tracker.load_data = MagicMock()
    tracker.save_data = MagicMock()
    root.update_idletasks()
    yield tracker, parent, root
    root.destroy()


def test_mount_sync_pane_widgets(sync_pane_env):
    tracker, parent, _root = sync_pane_env
    state = mount_sync_pane(parent, tracker)
    widgets = state["widgets"]
    assert str(widgets["sync_now_btn"]["state"]) == str(tk.DISABLED)
    assert widgets["export_btn"]["state"] != str(tk.DISABLED)
    assert widgets["import_btn"]["state"] != str(tk.DISABLED)
    children = parent.winfo_children()
    assert len(children) >= 1


def test_open_sync_pane_sets_content_mode(sync_pane_env):
    tracker, parent, _root = sync_pane_env
    open_sync_pane(tracker)
    assert tracker._shell_content_mode == SHELL_CONTENT_SYNC
    assert len(parent.winfo_children()) >= 1


def test_goto_includes_sync():
    tracker = MagicMock()
    tracker.settings = {}
    tracker._deep_work_session = None
    tracker.categories = {}
    for name in (
        "show_streak_details",
        "refresh_dashboard",
        "show_guidance",
        "show_weekly_summary",
        "_show_ai_insight",
        "show_history",
        "show_search",
        "show_graphs",
        "show_journal",
        "show_writing_projects",
        "show_deep_work",
        "toggle_quick_capture",
        "show_plan_tomorrow",
        "show_log_exercise",
        "show_fitness_hub",
        "show_milestones",
        "show_export",
        "show_sync",
        "show_backup",
        "show_settings",
        "show_security",
        "toggle_dark_mode",
        "open_log_dialog",
        "show_reflect",
        "_raise_or_open",
    ):
        setattr(tracker, name, MagicMock())
    labels = [d["label"] for d in build_goto_destinations(tracker)]
    assert "Sync" in labels


def test_more_menu_row_has_sync():
    tracker = MagicMock()
    tracker.settings = {"dark_mode": False}
    tracker._deep_work_session = None
    tracker.show_sync = MagicMock()
    rows = build_more_menu_rows(tracker)
    sync_rows = [r for r in rows if r.item_id == "sync"]
    assert len(sync_rows) == 1
    assert sync_rows[0].label == "Sync"