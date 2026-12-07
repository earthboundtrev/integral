"""#382: INTGRBAK sync container vectors (SPEC-SYNC-002)."""

from __future__ import annotations

import base64
import io
import json
import struct
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

import backup
from cryptography.fernet import Fernet, InvalidToken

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


def test_unpadded_fernet_token_fails_desktop_unpack():
    """Android must emit padded urlsafe tokens (Python cryptography.fernet)."""
    vector = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    salt = bytes.fromhex(vector["salt_hex"])
    inner = _inner_zip_bytes(vector["inner_sync_bundle"])
    passphrase = vector["passphrase"]
    iterations = backup.ENCRYPTED_BACKUP_KDF_ITERATIONS
    key = backup._derive_backup_key(passphrase, salt, iterations)
    stripped: bytes | None = None
    token: bytes = b""
    for pad_byte in range(256):
        probe = inner + bytes([pad_byte])
        token = Fernet(key).encrypt(probe)
        raw = base64.urlsafe_b64decode(token)
        candidate = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=").encode("ascii")
        if candidate != token:
            stripped = candidate
            break
    if stripped is None:
        pytest.skip("could not synthesize unpadded Fernet token for this vector")
    assert len(stripped) % 4 != 0
    header = b"".join(
        [
            backup.ENCRYPTED_BACKUP_MAGIC,
            bytes([backup.ENCRYPTED_BACKUP_FORMAT_VERSION]),
            struct.pack(">I", iterations),
            bytes([len(salt)]),
            salt,
            struct.pack(">Q", len(stripped)),
        ]
    )
    unpadded_packed = header + stripped

    with pytest.raises(backup.WrongPassphraseError):
        backup._unpack_encrypted_backup(unpadded_packed, passphrase)

    with pytest.raises(InvalidToken):
        Fernet(key).decrypt(stripped)


def test_sync_inner_zip_is_not_full_backup(tmp_path):
    vector = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    inner_path = tmp_path / "inner.zip"
    inner_path.write_bytes(_inner_zip_bytes(vector["inner_sync_bundle"]))

    with pytest.raises(ValueError, match="manifest"):
        backup.validate_backup(str(inner_path))