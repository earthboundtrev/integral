"""Non-blocking flush saves for settings toggles and dialogs (#97)."""

from __future__ import annotations

import json
import os
import threading
import time
import tkinter as tk
from unittest.mock import patch

import pytest

import paths
import personal_dev_tracker
import quick_capture
from tests.conftest import await_flush_save, pump_tk, pump_tk_until
from tests.test_data_payload_registry_177 import _minimal_v2_payload, _seed_data_file
from vault import is_encrypted_file, load_data_file, save_data_file


@pytest.fixture
def tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def test_quick_capture_toggle_returns_before_slow_disk_write(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    real_save = personal_dev_tracker.save_data_file
    started = threading.Event()
    release = threading.Event()

    def slow_save(path, payload, *, encrypted, passphrase):
        started.set()
        assert release.wait(timeout=5.0)
        return real_save(path, payload, encrypted=encrypted, passphrase=passphrase)

    assert tracker.wait_for_save_idle(timeout_s=10.0)
    personal_dev_tracker.wait_for_background_saves_idle(timeout_s=10.0)
    pump_tk(tk_root, steps=10)
    tracker.settings = quick_capture.apply_quick_capture_settings(
        tracker.settings, {"enabled": False}
    )
    with patch("personal_dev_tracker.save_data_file", side_effect=slow_save):
        t0 = time.perf_counter()
        tracker.set_quick_capture_enabled(True, persist=True)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.1, f"toggle blocked UI thread for {elapsed:.3f}s"
        assert started.wait(timeout=2.0), "background save never started"
    release.set()
    assert tracker.wait_for_save_idle(timeout_s=5.0)
    assert quick_capture.is_quick_capture_enabled(tracker.settings)


def test_rapid_settings_toggles_coalesce_to_final_value(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert tracker.wait_for_save_idle(timeout_s=10.0)
    pump_tk(tk_root, steps=10)
    real_save = personal_dev_tracker.save_data_file
    concurrent = {"n": 0, "max": 0}
    lock = threading.Lock()

    def counting_save(path, payload, *, encrypted, passphrase):
        with lock:
            concurrent["n"] += 1
            concurrent["max"] = max(concurrent["max"], concurrent["n"])
        try:
            time.sleep(0.05)
            return real_save(path, payload, encrypted=encrypted, passphrase=passphrase)
        finally:
            with lock:
                concurrent["n"] -= 1

    final_dark_mode = False
    with patch("personal_dev_tracker.save_data_file", side_effect=counting_save):
        for i in range(12):
            final_dark_mode = bool(i % 2)
            tracker.settings["dark_mode"] = final_dark_mode
            tracker.save_data(flush=True)
        assert tracker.wait_for_save_idle(timeout_s=10.0)
        personal_dev_tracker.wait_for_background_saves_idle(timeout_s=10.0)
        pump_tk(tk_root, steps=20)

    assert concurrent["max"] == 1, "concurrent journal writes detected"
    pump_tk(tk_root, steps=10)
    on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert on_disk["settings"]["dark_mode"] is final_dark_mode


def test_save_error_banner_after_background_write_fails(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert tracker.wait_for_save_idle(timeout_s=10.0)
    pump_tk(tk_root, steps=10)
    with patch("personal_dev_tracker.save_data_file", side_effect=OSError("disk full")):
        tracker.settings["dark_mode"] = not tracker.settings.get("dark_mode", False)
        tracker.save_data(flush=True)
        pump_tk(tk_root, steps=5)
        assert pump_tk_until(
            tk_root,
            lambda: tracker._status_banner is not None
            and tracker._status_banner._kind == "error",
            timeout_s=3.0,
        )


def test_encrypted_flush_save_has_no_plaintext_journal_temp(tk_root, tmp_path):
    data_path = _seed_data_file(_minimal_v2_payload())
    passphrase = "vault-test-pass-12"
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    tracker.settings["encryption_enabled"] = True
    tracker.vault_passphrase = passphrase

    seen_plaintext_temps: list[str] = []
    real_open = open

    def watch_open(path, *args, **kwargs):
        handle = real_open(path, *args, **kwargs)
        path_s = str(path)
        if path_s.endswith(".tmp") and "data.json" in path_s:
            mode = kwargs.get("mode") or (args[0] if len(args) > 1 else "r")
            if "w" in str(mode):
                seen_plaintext_temps.append(path_s)
        return handle

    with patch("builtins.open", side_effect=watch_open):
        await_flush_save(tracker, tk_root)

    data_file = paths.data_file()
    assert is_encrypted_file(data_file)
    loaded = load_data_file(data_file, passphrase)
    assert loaded["schema_version"] == 2
    for temp_path in seen_plaintext_temps:
        if os.path.exists(temp_path):
            with open(temp_path, encoding="utf-8") as handle:
                head = handle.read(200)
            assert '"schema_version"' not in head
            assert '"entries"' not in head


def test_quit_path_still_flushes_synchronously(tk_root):
    _seed_data_file(_minimal_v2_payload())
    tracker = personal_dev_tracker.PersonalDevelopmentTracker(tk_root)
    assert tracker.wait_for_save_idle(timeout_s=10.0)
    pump_tk(tk_root, steps=10)
    marker = "quit-marker-97"
    tracker.settings["last_todo_category"] = marker
    tracker.save_data(flush=False)
    tracker.quit_app()
    on_disk = json.loads(open(paths.data_file(), encoding="utf-8").read())
    assert on_disk["settings"]["last_todo_category"] == marker