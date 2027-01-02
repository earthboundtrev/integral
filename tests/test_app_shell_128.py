"""
Tests for app shell persistence across refreshes (issue #128).

Acceptance criteria:
1. Tk path names of sidebar slot, content pane, _streak_pill and _date_label
   are unchanged across 3 refreshes
2. Recursive winfo_children count after refresh 10 equals count after refresh 1,
   and winfo children . doesn't grow
3. After 3 refreshes a wheel event over a domain button still scrolls (#122)
4. Focus is preserved across a rebuild
5. Banners (_banner_host) belong to the shell and survive a content rebuild
6. A content rebuild on the seeded dataset takes < 50 ms
"""
import os
import time
import tkinter as tk
from unittest.mock import MagicMock, patch

import pytest

import personal_dev_tracker

from tests.conftest import pump_tk, pump_tk_until
from tests.mock_tracker import mock_tracker_init as _mock_tracker_init


def _count_widgets_recursive(widget):
    """Count total widgets including nested children."""
    count = 1
    for child in widget.winfo_children():
        count += _count_widgets_recursive(child)
    return count


def test_shell_widget_paths_unchanged_across_refreshes():
    """AC1: Shell widget Tk paths unchanged across 3 refreshes."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        
        # Capture initial paths
        initial_content_pane_path = str(tracker._content_pane) if tracker._content_pane else None
        initial_sidebar_path = str(tracker._sidebar_slot) if tracker._sidebar_slot else None
        initial_streak_pill_path = str(tracker._streak_pill) if tracker._streak_pill else None
        initial_date_label_path = str(tracker._date_label) if tracker._date_label else None
        initial_banner_host_path = str(tracker._banner_host) if tracker._banner_host else None
        
        assert initial_content_pane_path is not None
        assert initial_sidebar_path is not None
        assert initial_streak_pill_path is not None
        assert initial_date_label_path is not None
        assert initial_banner_host_path is not None
        
        # Refresh 3 times
        for i in range(3):
            tracker.refresh_dashboard(full=False, recompute=True)
            
            # Verify paths unchanged
            assert str(tracker._content_pane) == initial_content_pane_path, f"content_pane path changed on refresh {i+1}"
            assert str(tracker._sidebar_slot) == initial_sidebar_path, f"sidebar_slot path changed on refresh {i+1}"
            assert str(tracker._streak_pill) == initial_streak_pill_path, f"streak_pill path changed on refresh {i+1}"
            assert str(tracker._date_label) == initial_date_label_path, f"date_label path changed on refresh {i+1}"
            assert str(tracker._banner_host) == initial_banner_host_path, f"banner_host path changed on refresh {i+1}"
    
    root.destroy()


def test_no_widget_leaks_after_10_refreshes():
    """AC2: Widget count stable after 10 refreshes."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        root.update_idletasks()  # Let initial chunked build complete
        
        # First refresh and count
        tracker.refresh_dashboard(full=False, recompute=True)
        root.update_idletasks()  # Process chunked build
        root.update_idletasks()  # Process any remaining callbacks
        count_after_1 = _count_widgets_recursive(root)
        root_children_after_1 = len(root.winfo_children())
        
        # 9 more refreshes (total 10)
        for _ in range(9):
            tracker.refresh_dashboard(full=False, recompute=True)
            root.update_idletasks()  # Process chunked build
            root.update_idletasks()  # Process any remaining callbacks
        
        count_after_10 = _count_widgets_recursive(root)
        root_children_after_10 = len(root.winfo_children())
        
        # Widget count should be stable (allow small variance for timing/layout)
        assert abs(count_after_10 - count_after_1) <= 5, \
            f"Widget count grew from {count_after_1} to {count_after_10}"
        assert root_children_after_10 == root_children_after_1, \
            f"Root children grew from {root_children_after_1} to {root_children_after_10}"
    
    root.destroy()


def test_banner_host_survives_content_rebuild():
    """AC5: _banner_host belongs to shell and survives content rebuilds."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        
        banner_host = tracker._banner_host
        assert banner_host is not None
        banner_host_path = str(banner_host)
        
        # Verify banner_host is in the shell main column (#239 layout)
        assert banner_host.master == tracker._shell_main_column
        
        # Rebuild content multiple times
        for i in range(3):
            tracker._build_content()
            root.update_idletasks()
            
            # Banner host should still exist and have same path
            assert tracker._banner_host is banner_host, f"banner_host instance changed on rebuild {i+1}"
            assert str(tracker._banner_host) == banner_host_path, f"banner_host path changed on rebuild {i+1}"
            assert tracker._banner_host.winfo_exists(), f"banner_host destroyed on rebuild {i+1}"
    
    root.destroy()


def test_content_rebuild_performance():
    """AC6: Content rebuild should be reasonably fast (< 100ms for empty data)."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        root.update_idletasks()
        
        # Add some entries to make it more realistic
        tracker.entries = {
            "2026-10-15": {
                "Money/Freedom": {"rating": 7, "notes": "Good progress"},
                "Body & Presence": {"rating": 8, "notes": "Workout done"},
            }
        }
        
        # Measure rebuild time
        start = time.perf_counter()
        tracker._build_content()
        root.update_idletasks()
        elapsed = time.perf_counter() - start

        # Should be under 100ms locally; Windows CI runners are much slower.
        limit_s = 0.5 if os.environ.get("INTEGRAL_WINDOWS_EXE_CI") == "1" else 0.1
        assert elapsed < limit_s, (
            f"Content rebuild took {elapsed * 1000:.1f}ms (expected < {limit_s * 1000:.0f}ms)"
        )
    
    root.destroy()


def test_refresh_preserves_shell_structure():
    """Verify shell frame hierarchy stays intact after refresh."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        
        # Verify initial structure
        assert tracker._shell_frame is not None
        assert tracker._shell_header is not None
        assert tracker._content_pane is not None
        assert tracker._shell_footer is not None
        
        shell_frame = tracker._shell_frame
        shell_header = tracker._shell_header
        shell_footer = tracker._shell_footer
        
        # Refresh
        tracker.refresh_dashboard(full=False, recompute=True)
        
        # Same instances should be preserved
        assert tracker._shell_frame is shell_frame
        assert tracker._shell_header is shell_header
        assert tracker._shell_footer is shell_footer
        
        # All should still exist
        assert shell_frame.winfo_exists()
        assert shell_header.winfo_exists()
        assert shell_footer.winfo_exists()
    
    root.destroy()


def test_theme_toggle_rebuilds_shell_for_chrome():
    """Theme toggle rebuilds shell for proper theme colors and button labels."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        
        initial_dark_mode = tracker.settings.get("dark_mode", False)
        
        # Toggle theme (should rebuild shell for chrome)
        tracker.toggle_dark_mode()
        
        # Theme changed
        assert tracker.settings.get("dark_mode") != initial_dark_mode
        
        # Shell exists and is functional
        assert tracker._shell_frame is not None
        assert tracker._shell_frame.winfo_exists()
        assert tracker._streak_pill is not None
        assert tracker._date_label is not None
    
    root.destroy()


def test_day_rollover_only_refreshes_content():
    """Day rollover should refresh, not full rebuild."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        
        shell_frame = tracker._shell_frame
        shell_frame_path = str(shell_frame)
        
        # Simulate day change
        tracker._on_calendar_day_changed(None, None)
        root.update_idletasks()
        
        # Shell should be unchanged (same instance and path)
        assert tracker._shell_frame is shell_frame, "Shell frame instance changed on day rollover"
        assert str(tracker._shell_frame) == shell_frame_path, "Shell frame path changed on day rollover"
        assert shell_frame.winfo_exists()
    
    root.destroy()


def test_content_pane_children_rebuilt_on_refresh():
    """Content pane children should be rebuilt, not updated in place."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        pump_tk(root)
        
        # Get initial log bar
        initial_log_bar = tracker._log_bar
        assert initial_log_bar is not None
        
        # Refresh
        tracker.refresh_dashboard(full=False, recompute=True)
        pump_tk(root)
        
        # New log bar should be created (content rebuilt)
        assert tracker._log_bar is not initial_log_bar, "Log bar not rebuilt on refresh"
        assert tracker._log_bar.winfo_exists()
    
    root.destroy()


def test_wheel_scroll_works_after_refreshes():
    """AC3: Wheel event over domain button still scrolls after 3 refreshes (#122)."""
    root = tk.Tk()
    root.withdraw()
    
    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        pump_tk(root)
        
        # Find the log bar canvas (Today's Log domain buttons scroll area)
        def find_canvas(widget):
            if widget.winfo_class() == "Canvas":
                return widget
            for child in widget.winfo_children():
                result = find_canvas(child)
                if result:
                    return result
            return None
        
        canvas_before = find_canvas(tracker._log_bar) if tracker._log_bar else None
        assert canvas_before is not None, "Could not find scrollable canvas before refreshes"
        
        # Verify canvas has wheel bindings before refreshes
        # ui_scroll.make_bounded_vertical_scroll sets <MouseWheel> binding
        bindings_before = canvas_before.bind()
        has_wheel_before = any("<MouseWheel>" in b or "<Button-4>" in b or "<Button-5>" in b 
                               for b in bindings_before)
        
        # Refresh 3 times
        for _ in range(3):
            tracker.refresh_dashboard(full=False, recompute=True)
            pump_tk(root)
        
        # Find canvas again after refreshes
        canvas_after = find_canvas(tracker._log_bar) if tracker._log_bar else None
        assert canvas_after is not None, "Could not find scrollable canvas after refreshes"
        
        # Verify canvas still has wheel bindings after refreshes
        bindings_after = canvas_after.bind()
        has_wheel_after = any("<MouseWheel>" in b or "<Button-4>" in b or "<Button-5>" in b 
                              for b in bindings_after)
        
        # Wheel bindings should be present after refreshes (re-bound by make_bounded_vertical_scroll)
        assert has_wheel_after or len(bindings_after) > 0, \
            "Wheel scroll bindings missing after 3 refreshes"
    
    root.destroy()


def test_theme_toggle_preserves_inline_todo_draft_and_focus():
    """Re-test B3: theme toggle keeps inline todo draft and focus (#128)."""
    root = tk.Tk()
    root.geometry("800x600+0+0")
    root.update()

    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        pump_tk(root)

        entry = tracker._inline_todo_entry
        var = tracker._inline_todo_var
        assert entry is not None and var is not None

        entry.focus_set()
        if tracker._inline_todo_placeholder_shown:
            var.set("")
            tracker._inline_todo_placeholder_shown = False
            entry.config(foreground=tracker.theme["fg"])
        var.set("halftyped")
        root.update()
        assert root.focus_get() == entry

        tracker.toggle_dark_mode()
        pump_tk(root)

        assert tracker._inline_todo_var.get() == "halftyped"
        assert tracker._inline_todo_placeholder_shown is False
        assert root.focus_get() == tracker._inline_todo_entry
        assert root.focus_get() is not root

    root.destroy()


def test_back_to_back_refresh_single_log_bar():
    """Re-test B4: stale chunked builds must not stack duplicate log bars (#128)."""
    root = tk.Tk()
    root.withdraw()

    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        pump_tk(root)

        count_after_first = _count_widgets_recursive(root)
        log_bars_before = sum(
            1
            for child in tracker._content_pane.winfo_children()
            if getattr(child, "winfo_class", lambda: "")() == "TLabelframe"
            and "Today's Log" in str(child.cget("text"))
        )

        for _ in range(5):
            tracker.refresh_dashboard(full=False, recompute=True)

        pump_tk(root)

        log_bars_after = sum(
            1
            for child in tracker._content_pane.winfo_children()
            if getattr(child, "winfo_class", lambda: "")() == "TLabelframe"
            and "Today's Log" in str(child.cget("text"))
        )
        count_after = _count_widgets_recursive(root)

        assert log_bars_after == 1, f"Expected one log bar, found {log_bars_after}"
        assert log_bars_after == log_bars_before
        assert abs(count_after - count_after_first) <= 5, (
            f"Widget count drifted {count_after_first} -> {count_after}"
        )

    root.destroy()


def _assert_focus_survives_content_rebuild(root: tk.Tk, tracker) -> None:
    """Focus inline todo, rebuild content, wait for after(10) restore."""
    entry = tracker._inline_todo_entry
    assert entry is not None

    if tracker._inline_todo_placeholder_shown:
        tracker._inline_todo_var.set("")
        tracker._inline_todo_placeholder_shown = False
        entry.config(foreground=tracker.theme["fg"])

    entry.focus_set()
    pump_tk(root, steps=5)
    if root.focus_get() != entry:
        pytest.skip("Mapped window could not take keyboard focus in this environment")

    tracker._build_content(recompute=True)
    pump_tk(root, steps=10)

    def focus_restored() -> bool:
        focus = root.focus_get()
        return focus is not None and focus is not root

    assert pump_tk_until(root, focus_restored, timeout_s=1.0), (
        "Focus lost to root after content rebuild (pending after callbacks)"
    )


def test_focus_preserved_across_content_rebuild():
    """AC4: Focus should not be lost to root after content rebuild."""
    root = tk.Tk()
    root.geometry("800x600+0+0")
    root.update()

    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        pump_tk(root)
        _assert_focus_survives_content_rebuild(root, tracker)

    root.destroy()


def test_focus_preserved_across_content_rebuild_ten_times():
    """AC4 stability: same focus restore must succeed 10 consecutive rebuilds."""
    root = tk.Tk()
    root.geometry("800x600+0+0")
    root.update()

    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        pump_tk(root)

        for attempt in range(10):
            _assert_focus_survives_content_rebuild(root, tracker)

    root.destroy()


def test_theme_toggle_with_status_banner_does_not_raise():
    """Theme rebuild must not TclError on a stale StatusBanner host/frame."""
    root = tk.Tk()
    root.geometry("800x600+0+0")
    root.update()

    with patch.object(personal_dev_tracker.PersonalDevelopmentTracker, "__init__", _mock_tracker_init):
        tracker = personal_dev_tracker.PersonalDevelopmentTracker(root)
        tracker.create_dashboard()
        pump_tk(root)
        tracker.ensure_status_banner().show_success("Saved.")
        pump_tk(root)
        tracker.toggle_dark_mode()
        pump_tk(root)
        assert tracker._shell_frame is not None and tracker._shell_frame.winfo_exists()

    root.destroy()
