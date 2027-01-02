"""Regression: interactive journal saves stay single-flight without UI-thread join (#525)."""

from __future__ import annotations

import json
import threading
import time
import tkinter as tk
from unittest.mock import patch

import pytest

import paths
import personal_dev_tracker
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


class _JoinSpyThread(threading.Thread):
    """Real background thread that records ``join`` calls on any journal worker."""

    join_calls: list[float] = []
    active_journal_workers = 0
    max_active_journal_workers = 0
    _counter_lock = threading.Lock()

    def __init__(self, *args, **kwargs):  # noqa: ANN002, ANN003
        super().__init__(*args, **kwargs)
        self._journal_worker = False

    def start(self) -> None:
        if getattr(self, "_target", None) is _background_journal_disk_write_worker:
            self._journal_worker = True
            with self._counter_lock:
                _JoinSpyThread.active_journal_workers += 1
                _JoinSpyThread.max_active_journal_workers = max(
                    _JoinSpyThread.max_active_journal_workers,
                    _JoinSpyThread.active_journal_workers,
                )
        super().start()

    def run(self) -> None:
        try:
            super().run()
        finally:
            if self._journal_worker:
                with self._counter_lock:
                    _JoinSpyThread.active_journal_workers -= 1

    def join(self, timeout=None) -> None:  # noqa: ANN001
        if self._journal_worker and timeout is not None and float(timeout) > 0:
            _JoinSpyThread.join_calls.append(float(timeout))
        super().join(timeout=timeout)


_background_journal_disk_write_worker = (
    personal_dev_tracker._background_journal_disk_write_worker
)


def test_new_background_save_does_not_join_previous_worker(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    real_save = personal_dev_tracker.save_data_file
    release = threading.Event()
    started = threading.Event()

    def slow_save(path, payload, *, encrypted, passphrase):
        started.set()
        assert release.wait(timeout=5.0)
        return real_save(path, payload, encrypted=encrypted, passphrase=passphrase)

    _JoinSpyThread.join_calls = []
    marker = "save_525_join"
    tracker.settings[marker] = "first"

    with (
        patch("personal_dev_tracker.threading.Thread", _JoinSpyThread),
        patch("personal_dev_tracker.save_data_file", side_effect=slow_save),
    ):
        tracker.save_data(flush=True)
        assert started.wait(timeout=2.0)
        tracker.settings[marker] = "second"
        t0 = time.perf_counter()
        tracker.save_data(flush=True)
        elapsed = time.perf_counter() - t0
        pump_tk(tk_root, steps=5)
        release.set()
        assert tracker.wait_for_save_idle(timeout_s=10.0)
        pump_tk(tk_root, steps=10)

    assert elapsed < 0.5, f"second save blocked UI thread for {elapsed:.2f}s"
    assert _JoinSpyThread.join_calls == [], "UI thread must not join journal workers"
    on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert on_disk["settings"].get(marker) == "second"


def test_at_most_one_journal_worker_alive(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    real_save = personal_dev_tracker.save_data_file
    gate = threading.Event()
    started = threading.Event()
    write_index = {"n": 0}

    def gated_save(path, payload, *, encrypted, passphrase):
        write_index["n"] += 1
        if write_index["n"] == 1:
            started.set()
            assert gate.wait(timeout=5.0)
        return real_save(path, payload, encrypted=encrypted, passphrase=passphrase)

    _JoinSpyThread.max_active_journal_workers = 0
    _JoinSpyThread.active_journal_workers = 0

    with (
        patch("personal_dev_tracker.threading.Thread", _JoinSpyThread),
        patch("personal_dev_tracker.save_data_file", side_effect=gated_save),
    ):
        tracker.settings["flight_525"] = "a"
        tracker.save_data(flush=True)
        assert started.wait(timeout=2.0)
        tracker.settings["flight_525"] = "b"
        tracker.save_data(flush=True)
        tracker.settings["flight_525"] = "c"
        tracker.save_data(flush=True)
        assert _JoinSpyThread.max_active_journal_workers <= 1
        gate.set()
        assert tracker.wait_for_save_idle(timeout_s=10.0)
        pump_tk(tk_root, steps=15)

    on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert on_disk["settings"].get("flight_525") == "c"


def test_completion_matches_its_save_callbacks(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    real_save = personal_dev_tracker.save_data_file
    release = threading.Event()
    started = threading.Event()
    outcomes: list[tuple[str, bool, BaseException | None]] = []

    def slow_save(path, payload, *, encrypted, passphrase):
        started.set()
        assert release.wait(timeout=5.0)
        return real_save(path, payload, encrypted=encrypted, passphrase=passphrase)

    def on_first(ok, err):
        outcomes.append(("first", ok, err))

    def on_second(ok, err):
        outcomes.append(("second", ok, err))

    with patch("personal_dev_tracker.save_data_file", side_effect=slow_save):
        tracker.settings["cb_525"] = "first"
        tracker.save_data(flush=True, on_complete=on_first)
        assert started.wait(timeout=2.0)
        tracker.settings["cb_525"] = "second"
        tracker.save_data(flush=True, on_complete=on_second)
        release.set()
        assert tracker.wait_for_save_idle(timeout_s=10.0)
        pump_tk(tk_root, steps=15)

    assert outcomes == [("first", True, None), ("second", True, None)]
    on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert on_disk["settings"].get("cb_525") == "second"


def test_coalesced_save_reaches_disk_without_wait_for_idle(tk_root):
    """Pending payload must flush from poll alone after the worker exits (#525)."""
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    real_save = personal_dev_tracker.save_data_file
    release = threading.Event()
    started = threading.Event()

    def slow_save(path, payload, *, encrypted, passphrase):
        started.set()
        assert release.wait(timeout=5.0)
        return real_save(path, payload, encrypted=encrypted, passphrase=passphrase)

    marker = "poll_only_525"
    with patch("personal_dev_tracker.save_data_file", side_effect=slow_save):
        tracker.settings[marker] = "first"
        tracker.save_data(flush=True)
        assert started.wait(timeout=2.0)
        tracker.settings[marker] = "coalesced"
        tracker.save_data(flush=True)
        release.set()
        for _ in range(40):
            pump_tk(tk_root, steps=3)
            on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
            if on_disk["settings"].get(marker) == "coalesced":
                break
            time.sleep(0.05)

    on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert on_disk["settings"].get(marker) == "coalesced"


def test_failed_write_still_surfaces_error_banner(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    await_flush_save(tracker, tk_root)
    banner = tracker.ensure_status_banner()
    calls = {"n": 0}

    def fail_once(path, payload, *, encrypted, passphrase):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full 525")
        return personal_dev_tracker.save_data_file(
            path, payload, encrypted=encrypted, passphrase=passphrase
        )

    with patch("personal_dev_tracker.save_data_file", side_effect=fail_once):
        tracker.settings["err_525"] = "x"
        tracker.save_data(flush=True)
        assert tracker.wait_for_save_idle(timeout_s=10.0)
        pump_tk(tk_root, steps=10)

    assert banner._kind == "error"