"""#518 — journal I/O must keep a working data.json symlink (save, recovery, restore)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from integral_io import atomic_copy_file, restore_backup_to_path
from tests.test_backup import temp_app  # noqa: F401
from tests.test_data_payload_registry_177 import _minimal_v2_payload
from vault import (
    PlaintextJournalDowngradeRefusedError,
    JournalLinkChangedError,
    encrypt_payload,
    encrypted_journal_envelope_path,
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
    if encrypted:
        if bak.exists():
            assert is_encrypted_file(str(bak))
    else:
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


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_plaintext_save_refuses_encrypted_bak_beside_target(link_layout):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    target.write_text("{corrupt", encoding="utf-8")
    bak_path = Path(str(target) + ".bak")
    save_data_file(str(bak_path), {"secret": 1}, encrypted=True, passphrase="bak-side-518")
    with pytest.raises(PlaintextJournalDowngradeRefusedError):
        save_data_file(str(link), _minimal_v2_payload(), encrypted=False, passphrase=None)
    assert link.is_symlink()
    assert is_encrypted_file(str(bak_path))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_encrypted_envelope_detects_encrypted_bak_beside_target(link_layout):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    good = _minimal_v2_payload()
    Path(str(target) + ".bak").write_text(
        json.dumps(encrypt_payload(good, "env-bak-518"), indent=2),
        encoding="utf-8",
    )
    target.write_text("{bad-json", encoding="utf-8")
    assert encrypted_journal_envelope_path(str(link)) == str(Path(str(target) + ".bak"))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_plaintext_bak_beside_target_not_treated_as_unlock_envelope(link_layout):
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    Path(str(target) + ".bak").write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")
    target.write_text("{bad-json", encoding="utf-8")
    assert encrypted_journal_envelope_path(str(link)) is None


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_corrupt_recovery_refuses_changed_symlink(link_layout):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    other_target = link_layout["target"].parent / "other.json"
    other_target.write_text("{}", encoding="utf-8")
    passphrase = "chg-rec-518"
    good = _minimal_v2_payload()
    Path(str(target) + ".bak").write_text(
        json.dumps(encrypt_payload(good, passphrase), indent=2),
        encoding="utf-8",
    )
    target.write_text("{corrupt", encoding="utf-8")

    def prompt(_p, _t):
        link.unlink()
        os.symlink(str(other_target), str(link))
        return True

    with pytest.raises(JournalLinkChangedError):
        load_data_file_with_recovery(
            str(link),
            passphrase,
            on_recovery_prompt=prompt,
        )


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_save_refuses_changed_symlink_before_replace(link_layout, monkeypatch):
    import vault

    _layout_with_working_link(link_layout)
    link = link_layout["link"]
    calls = {"n": 0}
    real_assert = vault.assert_journal_link_snapshot_unchanged

    def counting_assert(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] > 1:
            raise JournalLinkChangedError()
        return real_assert(*args, **kwargs)

    monkeypatch.setattr(vault, "assert_journal_link_snapshot_unchanged", counting_assert)
    with pytest.raises(JournalLinkChangedError):
        save_data_file(str(link), _minimal_v2_payload(), encrypted=False, passphrase=None)


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_startup_snap_restore_keeps_symlink(link_layout, tmp_path):
    from backup_dialog_ui import _replace_snap_onto_live

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    snap = link_layout["profile_dir"] / "data.json.pre-restore-snap"
    snap.write_text(json.dumps({"snap": True, "version": 2, "entries": {}, "settings": {}}), encoding="utf-8")
    assert _replace_snap_onto_live(str(snap), str(link))
    assert link.is_symlink()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data.get("snap") is True


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_rollback_snap_restore_keeps_symlink(link_layout):
    from backup_dialog_ui import _rollback_journal_from_snapshot

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    snap = link_layout["profile_dir"] / "data.json.pre-restore-snap"
    snap.write_text(json.dumps({"rolled": True, "version": 2, "entries": {}, "settings": {}}), encoding="utf-8")
    target.write_text("{}", encoding="utf-8")
    assert _rollback_journal_from_snapshot(str(link), str(snap), existed_before=True)
    assert link.is_symlink()
    assert json.loads(target.read_text(encoding="utf-8")).get("rolled") is True


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_working_journal_symlink_passes_unsafe_link_check(link_layout):
    import profile_journal_sync

    _layout_with_working_link(link_layout)
    profile_journal_sync._refuse_unsafe_journal_link(str(link_layout["link"]))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_merge_install_restores_onto_symlink_target(link_layout, tmp_path, encrypted):
    pytest.importorskip("cryptography")
    import backup

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    payload = _minimal_v2_payload()
    payload["entries"]["2099-04-01"] = {
        "Money/Freedom": {"rating": 4, "checklist": {}, "metrics": {}, "notes": "merge-install"}
    }
    if encrypted:
        staged = tmp_path / "staged.enc.json"
        staged.write_text(json.dumps(encrypt_payload(payload, "merge-518")), encoding="utf-8")
    else:
        staged = tmp_path / "staged.json"
        staged.write_text(json.dumps(payload), encoding="utf-8")
    backup._atomic_merge_install_file(str(staged), str(link))
    assert link.is_symlink()
    loaded = load_data_file(str(link), "merge-518" if encrypted else None)
    assert loaded["entries"]["2099-04-01"]["Money/Freedom"]["notes"] == "merge-install"


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_dangling_journal_symlink_blocks_restore_validate(tmp_path):
    import profile_journal_sync
    from profile_journal_sync import ProfileJournalSyncError

    link = tmp_path / "data.json"
    os.symlink(str(tmp_path / "missing.json"), str(link))
    with pytest.raises(ProfileJournalSyncError):
        profile_journal_sync._refuse_unsafe_journal_link(str(link))


def _dangling_journal_layout(tmp_path) -> tuple[Path, Path]:
    missing = tmp_path / "outside-vault" / "data.json"
    profile = tmp_path / "profile"
    profile.mkdir(parents=True)
    link = profile / "data.json"
    os.symlink(str(missing), str(link))
    return link, missing


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_dangling_save_does_not_create_symlink_target(tmp_path):
    link, missing = _dangling_journal_layout(tmp_path)
    assert not missing.parent.exists()
    assert journal_storage_path(str(link)) == str(link)
    save_data_file(str(link), _minimal_v2_payload(), encrypted=False, passphrase=None)
    assert not missing.exists()
    assert not missing.parent.exists()


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_dangling_corrupt_recovery_does_not_create_target(tmp_path, encrypted):
    pytest.importorskip("cryptography")
    link, missing = _dangling_journal_layout(tmp_path)
    passphrase = "dang-rec-518" if encrypted else None
    good = _minimal_v2_payload()
    bak = link.parent / "data.json.bak"
    if encrypted:
        bak.write_text(json.dumps(encrypt_payload(good, passphrase)), encoding="utf-8")
    else:
        bak.write_text(json.dumps(good), encoding="utf-8")
    with pytest.raises((FileNotFoundError, OSError, ValueError)):
        load_data_file_with_recovery(
            str(link),
            passphrase,
            on_recovery_prompt=lambda _p, _t: True,
        )
    assert not missing.exists()
    assert not missing.parent.exists()


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_dangling_manual_merge_restore_refused(tmp_path, encrypted):
    pytest.importorskip("cryptography")
    import backup
    from profile_journal_sync import ProfileJournalSyncError

    link, missing = _dangling_journal_layout(tmp_path)
    payload = _minimal_v2_payload()
    staged = tmp_path / "staged.json"
    if encrypted:
        staged.write_text(json.dumps(encrypt_payload(payload, "dang-merge-518")), encoding="utf-8")
    else:
        staged.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProfileJournalSyncError):
        backup._atomic_merge_install_file(str(staged), str(link))
    assert not missing.exists()
    assert not missing.parent.exists()
    assert not list(link.parent.glob("data.json.import-*"))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_startup_snap_sweep_keeps_link_on_corrupt_target(link_layout):
    from backup_dialog_ui import _sweep_journal_pre_restore_snap

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    corrupt_marker = "{definitely-not-json"
    target.write_text(corrupt_marker, encoding="utf-8")
    snap = link_layout["profile_dir"] / "data.json.pre-restore-snap"
    snap.write_text(
        json.dumps({"sweep": True, "version": 2, "entries": {}, "settings": {}}),
        encoding="utf-8",
    )
    _sweep_journal_pre_restore_snap(str(link), str(link_layout["profile_dir"]))
    assert link.is_symlink()
    assert os.path.samefile(str(link), str(target))
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data.get("sweep") is True


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_startup_snap_sweep_unusable_snap_restores_target_copy(link_layout):
    from backup_dialog_ui import _sweep_journal_pre_restore_snap

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    corrupt_marker = "{still-corrupt-after-sweep"
    target.write_text(corrupt_marker, encoding="utf-8")
    snap = link_layout["profile_dir"] / "data.json.pre-restore-snap"
    snap.write_text("{unusable-snap", encoding="utf-8")
    _sweep_journal_pre_restore_snap(str(link), str(link_layout["profile_dir"]))
    assert link.is_symlink()
    assert target.read_text(encoding="utf-8") == corrupt_marker


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_save_rechecks_symlink_when_target_appears_during_save(link_layout, monkeypatch):
    import vault

    link, target = link_layout["link"], link_layout["target"]
    link_layout["profile_dir"].mkdir(parents=True)
    if link.exists():
        link.unlink()
    if target.exists():
        target.unlink()
    os.symlink(str(target), str(link))
    real_assert = vault.assert_journal_link_snapshot_unchanged

    def assert_creates_target(*args, **kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text('{"placeholder": true}', encoding="utf-8")
        return real_assert(*args, **kwargs)

    monkeypatch.setattr(vault, "assert_journal_link_snapshot_unchanged", assert_creates_target)
    payload = _minimal_v2_payload()
    payload["settings"]["appeared"] = True
    save_data_file(str(link), payload, encrypted=False, passphrase=None)
    assert link.is_symlink()
    assert target.is_file()
    assert json.loads(target.read_text(encoding="utf-8"))["settings"]["appeared"] is True


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_recovery_link_change_removes_temp_beside_new_target(link_layout):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    other = target.parent / "other.json"
    other.write_text("{}", encoding="utf-8")
    good = _minimal_v2_payload()
    Path(str(target) + ".bak").write_text(
        json.dumps(encrypt_payload(good, "temp-clean-518"), indent=2),
        encoding="utf-8",
    )
    target.write_text("{corrupt", encoding="utf-8")

    def repoint_link(_p, _t):
        link.unlink()
        os.symlink(str(other), str(link))
        return True

    with pytest.raises(JournalLinkChangedError):
        load_data_file_with_recovery(
            str(link),
            "temp-clean-518",
            on_recovery_prompt=repoint_link,
        )
    assert not Path(str(other) + ".tmp").exists()


def _replace_journal_with_symlink(journal_path: str, target: Path) -> str | None:
    """Swap live journal for a symlink; return prior replacement hint for teardown."""
    prior: str | None = None
    if os.path.lexists(journal_path):
        if os.path.islink(journal_path):
            os.unlink(journal_path)
        else:
            prior = f"{journal_path}.symlink-test-bak"
            os.replace(journal_path, prior)
    os.symlink(str(target), journal_path)
    return prior


def _restore_journal_from_hint(journal_path: str, prior: str | None) -> None:
    if os.path.lexists(journal_path):
        if os.path.islink(journal_path):
            os.unlink(journal_path)
        else:
            os.remove(journal_path)
    if prior and os.path.lexists(prior):
        os.replace(prior, journal_path)


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_external_target_journal_link_passes_layout_validation(
    temp_app, tmp_path, encrypted
):
    pytest.importorskip("cryptography")
    import paths
    import profile_journal_sync

    outside = tmp_path / "outside-data-root"
    outside.mkdir()
    target = outside / "data.json"
    payload = _minimal_v2_payload()
    if encrypted:
        target.write_text(
            json.dumps(encrypt_payload(payload, "layout-out-518")),
            encoding="utf-8",
        )
    else:
        target.write_text(json.dumps(payload), encoding="utf-8")
    journal = paths.data_file()
    prior = _replace_journal_with_symlink(journal, target)
    try:
        profile_journal_sync.validate_layout_before_restore()
    finally:
        _restore_journal_from_hint(journal, prior)


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_chained_journal_link_passes_layout_validation(temp_app, tmp_path, encrypted):
    pytest.importorskip("cryptography")
    import paths
    import profile_journal_sync

    outside = tmp_path / "vault-final"
    outside.mkdir()
    final = outside / "data.json"
    hop = tmp_path / "hop.json"
    payload = _minimal_v2_payload()
    if encrypted:
        blob = json.dumps(encrypt_payload(payload, "chain-518"), indent=2)
    else:
        blob = json.dumps(payload, indent=2)
    final.write_text(blob, encoding="utf-8")
    os.symlink(str(final), str(hop))
    journal = paths.data_file()
    prior = _replace_journal_with_symlink(journal, hop)
    try:
        profile_journal_sync.validate_layout_before_restore()
    finally:
        _restore_journal_from_hint(journal, prior)


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
@pytest.mark.parametrize("encrypted", [False, True])
def test_recovery_falls_back_to_link_bak_when_target_bak_corrupt(link_layout, encrypted):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    passphrase = "fallback-bak-518" if encrypted else None
    good = _minimal_v2_payload()
    good["entries"]["2099-05-01"] = {
        "Money/Freedom": {"rating": 9, "checklist": {}, "metrics": {}, "notes": "from-link-bak"}
    }
    if encrypted:
        good_blob = json.dumps(encrypt_payload(good, passphrase), indent=2)
    else:
        good_blob = json.dumps(good, indent=2)
    Path(str(target) + ".bak").write_text("{corrupt-target-bak", encoding="utf-8")
    (link_layout["profile_dir"] / "data.json.bak").write_text(good_blob, encoding="utf-8")
    target.write_text("{corrupt-live", encoding="utf-8")
    prompted: list[str] = []

    def on_prompt(bak_path: str, _ts: str) -> bool:
        prompted.append(bak_path)
        return True

    loaded = load_data_file_with_recovery(
        str(link),
        passphrase,
        on_recovery_prompt=on_prompt,
        on_both_corrupt_prompt=lambda: False,
    )
    assert prompted == [str(link_layout["profile_dir"] / "data.json.bak")]
    assert loaded["entries"]["2099-05-01"]["Money/Freedom"]["notes"] == "from-link-bak"
    assert link.is_symlink()


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_encrypted_save_removes_plaintext_bak_beside_target(link_layout):
    pytest.importorskip("cryptography")
    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    plain = _minimal_v2_payload()
    plain["entries"]["2099-06-01"] = {
        "Money/Freedom": {"rating": 2, "checklist": {}, "metrics": {}, "notes": "plain-live"}
    }
    target.write_text(json.dumps(plain), encoding="utf-8")
    save_data_file(
        str(link),
        {**plain, "entries": {"2099-06-02": plain["entries"]["2099-06-01"]}},
        encrypted=True,
        passphrase="bak-clean-518",
    )
    target_bak = Path(str(target) + ".bak")
    assert is_encrypted_file(str(target))
    assert link.is_symlink()
    assert not target_bak.exists() or is_encrypted_file(str(target_bak))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_encrypted_save_removes_plaintext_bak_nonlinked(tmp_path):
    pytest.importorskip("cryptography")
    data = tmp_path / "data.json"
    plain = _minimal_v2_payload()
    data.write_text(json.dumps(plain), encoding="utf-8")
    save_data_file(
        str(data),
        {**plain, "settings": {"rotated": True}},
        encrypted=True,
        passphrase="nonlink-bak-518",
    )
    bak = tmp_path / "data.json.bak"
    assert is_encrypted_file(str(data))
    assert not bak.exists() or is_encrypted_file(str(bak))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_reencrypt_restored_clears_plaintext_target_bak(link_layout):
    pytest.importorskip("cryptography")
    from unittest.mock import MagicMock

    from backup_dialog_ui import reencrypt_restored_journal_from_disk

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    plain = _minimal_v2_payload()
    target.write_text(json.dumps(plain), encoding="utf-8")
    tracker = MagicMock()
    tracker.settings = {"encryption_enabled": True}
    tracker.vault_passphrase = "reenc-link-518"
    tracker.data_path = str(link)
    ok, msg = reencrypt_restored_journal_from_disk(tracker)
    assert ok is True, msg
    assert link.is_symlink()
    assert is_encrypted_file(str(target))
    target_bak = Path(str(target) + ".bak")
    assert not target_bak.exists() or is_encrypted_file(str(target_bak))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_dangling_to_working_mid_save_retries_once(tmp_path, monkeypatch):
    import vault as vault_mod

    link, missing = _dangling_journal_layout(tmp_path)
    calls = {"n": 0}
    real_jsp = vault_mod.journal_storage_path

    def journal_storage_path_hook(path: str) -> str:
        calls["n"] += 1
        if calls["n"] == 6:
            missing.parent.mkdir(parents=True, exist_ok=True)
            if not missing.exists():
                missing.write_text('{"boot": true}', encoding="utf-8")
        return real_jsp(path)

    monkeypatch.setattr(vault_mod, "journal_storage_path", journal_storage_path_hook)
    payload = _minimal_v2_payload()
    payload["settings"]["dangling_retry"] = True
    save_data_file(str(link), payload, encrypted=False, passphrase=None)
    assert link.is_symlink()
    assert missing.is_file()
    assert json.loads(missing.read_text(encoding="utf-8"))["settings"]["dangling_retry"] is True


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_dangling_to_working_twice_refuses_save(tmp_path, monkeypatch):
    import vault as vault_mod

    link, _missing = _dangling_journal_layout(tmp_path)
    real_locked = vault_mod._save_data_file_locked
    attempts = {"n": 0}

    def locked_hook(*args, **kwargs):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise vault_mod._DanglingLinkBecameWorkingRetry()
        return real_locked(*args, **kwargs)

    monkeypatch.setattr(vault_mod, "_save_data_file_locked", locked_hook)
    with pytest.raises(JournalLinkChangedError):
        save_data_file(str(link), _minimal_v2_payload(), encrypted=False, passphrase=None)
    assert attempts["n"] == 2


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_dangling_becomes_working_at_rotate_then_final_write(tmp_path, monkeypatch):
    """Target appears before rotate (retry), then save completes at the final write."""
    import vault as vault_mod

    link, missing = _dangling_journal_layout(tmp_path)
    phase: list[str] = []
    real_jsp = vault_mod.journal_storage_path
    real_locked = vault_mod._save_data_file_locked

    def locked_spy(path, payload, *, encrypted, passphrase):
        attempt_storage = vault_mod.journal_storage_path(path)
        result = real_locked(path, payload, encrypted=encrypted, passphrase=passphrase)
        phase.append(
            "done"
            if vault_mod.journal_storage_path(path) != path
            else "link-only"
        )
        return result

    calls = {"n": 0}

    def jsp_hook(path: str) -> str:
        calls["n"] += 1
        if calls["n"] == 8 and not missing.exists():
            phase.append("pre-rotate")
            missing.parent.mkdir(parents=True, exist_ok=True)
            missing.write_text('{"stage": "rotate"}', encoding="utf-8")
        if calls["n"] >= 16 and missing.exists():
            phase.append("pre-final")
        return real_jsp(path)

    monkeypatch.setattr(vault_mod, "journal_storage_path", jsp_hook)
    monkeypatch.setattr(vault_mod, "_save_data_file_locked", locked_spy)
    payload = _minimal_v2_payload()
    payload["settings"]["hooked"] = True
    save_data_file(str(link), payload, encrypted=False, passphrase=None)
    assert link.is_symlink()
    assert "pre-rotate" in phase and "pre-final" in phase
    assert json.loads(missing.read_text(encoding="utf-8"))["settings"]["hooked"] is True


def _layout_with_custom_target_link(tmp_path) -> tuple[Path, Path]:
    profile = tmp_path / "profile"
    profile.mkdir(parents=True)
    target = tmp_path / "offsite" / "secrets.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")
    link = profile / "data.json"
    os.symlink(str(target), str(link))
    return link, target


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_encrypted_bak_beside_custom_target_never_deleted(link_layout, monkeypatch):
    pytest.importorskip("cryptography")
    link, target = _layout_with_custom_target_link(link_layout["profile_dir"].parent)
    target_bak = Path(str(target) + ".bak")
    target_bak.write_text(
        json.dumps(encrypt_payload(_minimal_v2_payload(), "cust-bak-518")),
        encoding="utf-8",
    )
    from vault import _remove_mismatched_journal_backup

    target.write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")
    assert _remove_mismatched_journal_backup(str(link), encrypted=False)
    assert is_encrypted_file(str(target_bak))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_encrypted_save_removes_plaintext_bak_beside_custom_target(tmp_path):
    pytest.importorskip("cryptography")
    link, target = _layout_with_custom_target_link(tmp_path)
    plain = _minimal_v2_payload()
    target.write_text(json.dumps(plain), encoding="utf-8")
    custom_bak = Path(str(target) + ".bak")
    custom_bak.write_text(json.dumps(plain), encoding="utf-8")
    save_data_file(
        str(link),
        {**plain, "settings": {"rotated": True}},
        encrypted=True,
        passphrase="custom-target-518",
    )
    assert is_encrypted_file(str(target))
    assert not custom_bak.exists() or is_encrypted_file(str(custom_bak))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_reencrypt_scrubs_plaintext_bak_when_live_already_encrypted(link_layout):
    pytest.importorskip("cryptography")
    from unittest.mock import MagicMock

    from backup_dialog_ui import reencrypt_restored_journal_from_disk

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    save_data_file(
        str(link),
        _minimal_v2_payload(),
        encrypted=True,
        passphrase="live-enc-518",
    )
    Path(str(target) + ".bak").write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")
    tracker = MagicMock()
    tracker.settings = {"encryption_enabled": True}
    tracker.vault_passphrase = "live-enc-518"
    tracker.data_path = str(link)
    ok, msg = reencrypt_restored_journal_from_disk(tracker)
    assert ok is True, msg
    target_bak = Path(str(target) + ".bak")
    assert not target_bak.is_file()


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_reencrypt_fails_when_plaintext_bak_cannot_be_removed(link_layout, monkeypatch):
    pytest.importorskip("cryptography")
    from unittest.mock import MagicMock

    from backup_dialog_ui import GENERIC_REENCRYPT_ERROR, reencrypt_restored_journal_from_disk

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    save_data_file(
        str(link),
        _minimal_v2_payload(),
        encrypted=True,
        passphrase="bak-block-518",
    )
    bak = Path(str(target) + ".bak")
    bak.write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")
    real_remove = os.remove

    def guarded_remove(path: str, *args, **kwargs) -> None:
        if os.path.normcase(path) == os.path.normcase(str(bak)):
            raise OSError("Permission denied")
        real_remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "remove", guarded_remove)
    tracker = MagicMock()
    tracker.settings = {"encryption_enabled": True}
    tracker.vault_passphrase = "bak-block-518"
    tracker.data_path = str(link)
    ok, msg = reencrypt_restored_journal_from_disk(tracker)
    assert ok is False
    assert msg == GENERIC_REENCRYPT_ERROR
    assert bak.is_file()


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_rollback_clears_plaintext_journal_bak(link_layout):
    pytest.importorskip("cryptography")
    from backup_dialog_ui import _rollback_journal_copies, _snapshot_journal_if_present

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    plain = _minimal_v2_payload()
    save_data_file(str(link), plain, encrypted=True, passphrase="rollback-518")
    snap = _snapshot_journal_if_present(str(link))
    assert snap
    target_bak = Path(str(target) + ".bak")
    target_bak.write_text(json.dumps(plain), encoding="utf-8")
    target.write_text(json.dumps({"tampered": True}), encoding="utf-8")
    assert _rollback_journal_copies(
        str(link),
        snap,
        None,
        None,
        journal_existed=True,
    )
    assert is_encrypted_file(str(target))
    assert not target_bak.is_file()


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_encrypted_target_bak_kept_when_marker_and_live_plaintext(link_layout, monkeypatch):
    pytest.importorskip("cryptography")
    import profiles

    _layout_with_working_link(link_layout)
    link, target = link_layout["link"], link_layout["target"]
    plain = _minimal_v2_payload()
    target.write_text(json.dumps(plain), encoding="utf-8")
    target_bak = Path(str(target) + ".bak")
    target_bak.write_text(
        json.dumps(encrypt_payload(plain, "marker-target-bak")),
        encoding="utf-8",
    )
    link_bak = link_layout["profile_dir"] / "data.json.bak"
    link_bak.write_text(
        json.dumps(encrypt_payload(plain, "marker-link-bak")),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        profiles,
        "journal_vault_marker_expects_warning",
        lambda _pid: True,
    )
    from vault import _remove_mismatched_journal_backup

    assert _remove_mismatched_journal_backup(str(link), encrypted=False)
    assert is_encrypted_file(str(target_bak))
    assert is_encrypted_file(str(link_bak))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_dangling_target_appears_after_final_refresh_retries(tmp_path, monkeypatch):
    import vault as vault_mod

    link, missing = _dangling_journal_layout(tmp_path)
    locked_calls = {"n": 0}
    real_locked = vault_mod._save_data_file_locked

    def locked_wrap(*args, **kwargs):
        locked_calls["n"] += 1
        return real_locked(*args, **kwargs)

    jsp_calls = {"n": 0}
    real_jsp = vault_mod.journal_storage_path

    def jsp_hook(path: str) -> str:
        jsp_calls["n"] += 1
        if locked_calls["n"] == 1 and jsp_calls["n"] == 9 and not missing.exists():
            missing.parent.mkdir(parents=True, exist_ok=True)
            missing.write_text('{"after_final_refresh": true}', encoding="utf-8")
        return real_jsp(path)

    monkeypatch.setattr(vault_mod, "journal_storage_path", jsp_hook)
    monkeypatch.setattr(vault_mod, "_save_data_file_locked", locked_wrap)
    payload = _minimal_v2_payload()
    payload["settings"]["late_target"] = True
    save_data_file(str(link), payload, encrypted=False, passphrase=None)
    assert locked_calls["n"] >= 2, "expected dangling→working retry after final refresh"
    assert link.is_symlink()
    assert json.loads(missing.read_text(encoding="utf-8"))["settings"]["late_target"] is True