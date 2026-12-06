"""#382: INTGRBAK sync container vectors (SPEC-SYNC-002)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

import backup

FIXTURE_PATH = (
    Path(__file__).resolve().parent / "fixtures" / "sync_v1" / "container" / "crypto_roundtrip_001.json"
)


def _inner_zip_bytes(sync_bundle: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "sync_bundle.json",
            json.dumps(sync_bundle, separators=(",", ":"), ensure_ascii=False),
        )
    return buf.getvalue()


def test_crypto_roundtrip_vector():
    vector = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    salt = bytes.fromhex(vector["salt_hex"])
    inner = _inner_zip_bytes(vector["inner_sync_bundle"])
    passphrase = vector["passphrase"]

    with patch("backup.os.urandom", return_value=salt):
        packed = backup._pack_encrypted_backup(inner, passphrase)

    assert packed.startswith(backup.ENCRYPTED_BACKUP_MAGIC)
    unpacked = backup._unpack_encrypted_backup(packed, passphrase)
    assert unpacked == inner


def test_sync_inner_zip_is_not_full_backup(tmp_path):
    vector = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    inner_path = tmp_path / "inner.zip"
    inner_path.write_bytes(_inner_zip_bytes(vector["inner_sync_bundle"]))

    with pytest.raises(ValueError, match="manifest"):
        backup.validate_backup(str(inner_path))