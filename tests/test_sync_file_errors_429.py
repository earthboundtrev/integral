"""Sync import error copy (#429) — sync wording, backup restore unchanged."""

from __future__ import annotations

import pytest

pytest.importorskip("cryptography", reason="cryptography required for vault tests")

import backup
import sync_file_io
from backup import WrongPassphraseError

pytest_plugins = ("tests.test_encrypted_sync_file_386",)

_PASS = "sync-file-passphrase-12"


def test_sync_invalid_container_exact_message():
    garbage = b"not-a-sync-container"
    with pytest.raises(sync_file_io.SyncFileRefused) as raised:
        sync_file_io.decrypt_sync_container(garbage, "test-passphrase")
    assert raised.value.reason == "invalid_container"
    assert raised.value.user_message == sync_file_io.SYNC_WRONG_FILE_MSG
    assert "backup" not in raised.value.user_message.lower()


def test_sync_wrong_passphrase_exact_message(vault_on_profile, tmp_path):
    tracker, _journal, _db, repo = vault_on_profile
    out = str(tmp_path / "bundle.enc")
    sync_file_io.export_sync_file(out, tracker, passphrase=_PASS, repo=repo)
    with pytest.raises(sync_file_io.SyncFileRefused) as raised:
        sync_file_io.read_sync_bundle_file(out, "wrong-passphrase-xx")
    assert raised.value.reason == "wrong_passphrase"
    assert raised.value.user_message == sync_file_io.SYNC_WRONG_PASSPHRASE_MSG
    assert "backup" not in raised.value.user_message.lower()


def test_backup_unpack_still_uses_backup_wording():
    with pytest.raises(ValueError, match="Not a valid Integral backup file"):
        backup._unpack_encrypted_backup(b"short", "pass")
    backup_msg = "That passphrase didn't work for this backup."
    assert WrongPassphraseError(backup_msg).args[0] == backup_msg
    assert sync_file_io.SYNC_WRONG_PASSPHRASE_MSG != backup_msg