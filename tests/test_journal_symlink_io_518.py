"""#518 — journal I/O must keep a working data.json symlink (save, recovery, restore)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from integral_io import atomic_copy_file, restore_backup_to_path
from tests.test_data_payload_registry_177 import _minimal_v2_payload
from vault import (
    encrypt_payload,
    is_encrypted_file,
    journal_storage_path,
    load_data_file,
    load_data_file_with_recovery,
    save_data_file,
)


def _symlink_supported() -> bool:
    if not hasattr(os, "symlink"):
        return False
    tmp = Path(os.environ.get("TEMP", "/tmp")) / "integral-symlink-probe-io"
    try:
        tmp.mkdir(parents=True, exist_ok=True)
        target = tmp / "probe.target"
        target.write_text("x", encoding="utf-8")
        link = tmp / "probe.link"
        if link.exists():
            link.unlink()
        os.symlink(str(target), str(link))
        link.unlink()
        return True
    except (OSError, NotImplementedError):
        return False


@pytest.fixture
def link_layout(tmp_path):
    return {
        "link": tmp_path / "profile" / "data.json",
        "target": tmp_path / "vault-store" / "data.json",
        "profile_dir": tmp_path / "profile",
    }


def _layout_with_working_link(layout: dict) -> None:
    layout["profile_dir"].mkdir(parents=True)
    layout["target"].parent.mkdir(parents=True, exist_ok=True)
    layout["target"].write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")
    os.symlink(str(layout["target"]), str(layout["link"]))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_save_keeps_symlink_and_writes_target(link_layout, encrypted):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    payload = _minimal_v2_payload()
    payload["entries"]["2099-01-01"] = {"Money/Freedom": {"rating": 8, "checklist": {}, "metrics": {}, "notes": "symlink-save"}}
    passphrase = "enc-save-518" if encrypted else None
    save_data_file(
        str(link),
        payload,
        encrypted=encrypted,
        passphrase=passphrase,
    )
    assert link.is_symlink()
    assert os.path.samefile(str(link), str(target))
    assert journal_storage_path(str(link)) == str(target)
    loaded = load_data_file(str(link), passphrase)
    assert loaded["entries"]["2099-01-01"]["Money/Freedom"]["rating"] == 8
    bak = Path(str(target) + ".bak")
    assert bak.is_file()
    assert not (link_layout["profile_dir"] / "data.json.bak").exists()


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_corrupt_recovery_restores_onto_target(link_layout, encrypted):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    passphrase = "rec-pass-518" if encrypted else None
    good = _minimal_v2_payload()
    good["entries"]["2099-02-01"] = {
        "Money/Freedom": {"rating": 5, "checklist": {}, "metrics": {}, "notes": "from-bak"}
    }
    if encrypted:
        good_blob = json.dumps(encrypt_payload(good, passphrase), indent=2)
    else:
        good_blob = json.dumps(good, indent=2)
    bak_path = Path(str(target) + ".bak")
    bak_path.write_text(good_blob, encoding="utf-8")
    target.write_text("{not-json", encoding="utf-8")

    loaded = load_data_file_with_recovery(
        str(link),
        passphrase,
        on_recovery_prompt=lambda _p, _t: True,
    )
    assert link.is_symlink()
    assert loaded["entries"]["2099-02-01"]["Money/Freedom"]["rating"] == 5
    if encrypted:
        assert is_encrypted_file(str(target))
    else:
        assert not is_encrypted_file(str(target))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_manual_restore_backup_to_path_keeps_symlink(link_layout, encrypted):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    passphrase = "manual-518" if encrypted else None
    payload = _minimal_v2_payload()
    payload["entries"]["2099-03-01"] = {
        "Money/Freedom": {"rating": 3, "checklist": {}, "metrics": {}, "notes": "manual-restore"}
    }
    if encrypted:
        backup = encrypt_payload(payload, passphrase)
    else:
        backup = payload
    restore_backup_to_path(backup, str(link), make_copy=False)
    assert link.is_symlink()
    loaded = load_data_file(str(link), passphrase)
    assert loaded["entries"]["2099-03-01"]["Money/Freedom"]["notes"] == "manual-restore"


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_atomic_copy_restore_keeps_symlink(link_layout):
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    snap = link_layout["profile_dir"] / "snap.json"
    snap.write_text(json.dumps({"version": 2, "entries": {}, "settings": {}, "snap": True}), encoding="utf-8")
    atomic_copy_file(str(snap), str(link))
    assert link.is_symlink()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data.get("snap") is True


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_folder_symlink_does_not_write_inside_target_directory(tmp_path):
    folder = tmp_path / "linked-folder"
    folder.mkdir()
    keeper = folder / "keeper.txt"
    keeper.write_text("untouched", encoding="utf-8")
    link = tmp_path / "data.json"
    os.symlink(str(folder), str(link), target_is_directory=True)
    save_data_file(str(link), _minimal_v2_payload(), encrypted=False, passphrase=None)
    assert keeper.read_text() == "untouched"
    assert not (folder / "data.json").exists()


def test_journal_storage_path_fake_symlink_on_windows(monkeypatch, tmp_path):
    link = tmp_path / "data.json"
    target = tmp_path / "real.json"
    target.write_text("{}", encoding="utf-8")

    def islink(path: str) -> bool:
        return os.path.normcase(path) == os.path.normcase(str(link))

    real_isfile = os.path.isfile

    def isfile(path: str) -> bool:
        if os.path.normcase(path) == os.path.normcase(str(link)):
            return True
        if os.path.normcase(path) == os.path.normcase(str(target)):
            return True
        return real_isfile(path)

    real_lexists = os.path.lexists
    real_realpath = os.path.realpath

    def lexists(path: str) -> bool:
        if os.path.normcase(path) == os.path.normcase(str(link)):
            return True
        return real_lexists(path)

    def realpath(path: str) -> str:
        if os.path.normcase(path) == os.path.normcase(str(link)):
            return str(target)
        return real_realpath(path)

    patches = (
        patch("os.path.islink", side_effect=islink),
        patch("os.path.isfile", side_effect=isfile),
        patch("os.path.lexists", side_effect=lexists),
        patch("os.path.realpath", side_effect=realpath),
    )
    with patches[0], patches[1], patches[2], patches[3]:
        assert journal_storage_path(str(link)) == str(target)

    payload = _minimal_v2_payload()
    payload["settings"]["marker"] = "fake-link-save"
    with patches[0], patches[1], patches[2], patches[3]:
        save_data_file(str(link), payload, encrypted=False, passphrase=None)
    assert json.loads(target.read_text(encoding="utf-8"))["settings"]["marker"] == "fake-link-save"