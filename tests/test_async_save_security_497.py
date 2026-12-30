"""Security review regressions for async flush saves (PR #497)."""

from __future__ import annotations

import json
import queue
import threading
import time
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import backup_dialog_ui
import paths
import personal_dev_tracker
import safety_backup
from backup_dialog_ui import apply_undo_from_safety_backup
from tests.conftest import await_flush_save, pump_tk
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file


@pytest.fixture
def tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def test_save_data_flush_and_wait_refuses_during_restore(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    backup_dialog_ui.begin_restore_operation(tracker)
    try:
        t0 = time.perf_counter()
        ok, err = tracker.save_data_flush_and_wait(timeout_s=0.5)
        elapsed = time.perf_counter() - t0
    finally:
        backup_dialog_ui.end_restore_operation(replay_queued_saves=False)
    assert not ok
    assert err is not None
    assert elapsed < 1.0


def test_apply_undo_aborts_when_pre_restore_flush_fails(tk_root, tmp_path, monkeypatch):
    import backup

    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    safety_path = str(tmp_path / "safety.integral-backup.enc")
    backup.export_backup(safety_path, profile_id="default")

    imported = {"called": False}

    def fail_import(*_a, **_k):
        imported["called"] = True
        return {}

    monkeypatch.setattr(backup, "import_backup", fail_import)
    banner = tracker.ensure_status_banner()

    with patch.object(
        tracker,
        "save_data_flush_and_wait",
        return_value=(False, OSError("disk full")),
    ):
        apply_undo_from_safety_backup(tracker, safety_path)

    assert imported["called"] is False
    assert banner._kind == "error"


def test_chained_sync_flush_completes_quickly_and_writes_pending(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    real_save = personal_dev_tracker.save_data_file
    release = threading.Event()
    started = threading.Event()
    writes: list[dict] = []

    def gated_save(path, payload, *, encrypted, passphrase):
        writes.append(payload)
        started.set()
        assert release.wait(timeout=5.0)
        return real_save(path, payload, encrypted=encrypted, passphrase=passphrase)

    marker_key = "security_review_chain_497"
    tracker.settings[marker_key] = "first"
    with patch("personal_dev_tracker.save_data_file", side_effect=gated_save):
        tracker.save_data(flush=True)
        assert started.wait(timeout=2.0)
        tracker.settings[marker_key] = "chained"
        tracker._pending_save_payload = tracker._payload()
        release.set()
        t0 = time.perf_counter()
        ok, err = tracker._flush_save(sync=True)
        elapsed = time.perf_counter() - t0
        pump_tk(tk_root, steps=15)
        tracker._drain_save_completion_queue()

    assert elapsed < 1.0, f"sync chained flush took {elapsed:.2f}s"
    assert ok is True
    assert err is None
    on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert on_disk["settings"].get(marker_key) == "chained"


def test_chained_sync_flush_propagates_write_error(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    tracker.settings["chain_err_497"] = "pending"
    tracker._pending_save_payload = tracker._payload()

    with patch("personal_dev_tracker.save_data_file", side_effect=OSError("fail chained")):
        ok, err = tracker._flush_save(sync=True)

    assert ok is False
    assert err is not None


def test_orphan_disk_save_result_clears_busy_without_flight_metadata():
    """Worker completion must not leave ``_save_write_in_progress`` stuck (#97)."""
    idle = threading.Event()
    stub = SimpleNamespace(
        _disk_save_result_queue=queue.Queue(),
        _disk_save_flight_registry={},
        _disk_save_flight_payload=None,
        _disk_save_flight_callbacks=None,
        _save_write_in_progress=True,
        _save_idle_event=idle,
        _pending_save_payload=None,
        _finish_calls=[],
    )

    def pop_flight(flight_id: int):
        return None

    stub._pop_disk_save_flight = pop_flight

    def finish(ok, err, callbacks, *, payload, sync):
        stub._finish_calls.append((ok, err, payload, sync))
        return None

    stub._finish_in_flight_save_on_main = finish
    stub._disk_save_result_queue.put((999, True, None))

    personal_dev_tracker.PersonalDevelopmentTracker._drain_disk_save_results(stub)

    assert stub._save_write_in_progress is False
    assert idle.is_set()
    assert stub._finish_calls == []