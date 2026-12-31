"""Regression #518 — working data.json symlinks must not trigger missing-journal restore."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_data_payload_registry_177 import _minimal_v2_payload
from vault import (
    _live_journal_present_for_startup,
    effective_journal_encryption_state,
    encrypt_payload,
    is_encrypted_file,
    restore_missing_live_from_encrypted_backup,
    save_data_file,
    startup_should_offer_missing_journal_restore,
)


def _symlink_supported() -> bool:
    if not hasattr(os, "symlink"):
        return False
    tmp = Path(os.environ.get("TEMP", "/tmp")) / "integral-symlink-probe"
    try:
        tmp.mkdir(parents=True, exist_ok=True)
        link = tmp / "probe.link"
        target = tmp / "probe.target"
        target.write_text("x", encoding="utf-8")
        if link.exists():
            link.unlink()
        os.symlink(str(target), str(link))
        link.unlink()
        return True
    except (OSError, NotImplementedError):
        return False


def _write_encrypted_bak(journal: Path, *, passphrase: str = "bak-pass-518") -> bytes:
    pytest.importorskip("cryptography")
    payload = _minimal_v2_payload()
    payload.setdefault("settings", {})["encryption_enabled"] = True
    bak = journal.with_suffix(".json.bak")
    bak.write_text(
        json.dumps(encrypt_payload(payload, passphrase), indent=2),
        encoding="utf-8",
    )
    return bak.read_bytes()


def _seed_encrypted_bak(journal: Path, *, passphrase: str = "bak-pass-518") -> bytes:
    bak_bytes = _write_encrypted_bak(journal, passphrase=passphrase)
    if journal.exists() or journal.is_symlink():
        journal.unlink()
    return bak_bytes


def _seed_encrypted_bak_only(journal: Path, *, passphrase: str = "bak-pass-518") -> bytes:
    """Encrypted ``.bak`` beside an existing live path (symlink-safe)."""
    return _write_encrypted_bak(journal, passphrase=passphrase)


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_working_symlink_plaintext_journal_not_missing(tmp_path):
    journal = tmp_path / "data.json"
    _seed_encrypted_bak(journal)
    real = tmp_path / "live" / "data.json"
    real.parent.mkdir(parents=True)
    save_data_file(str(real), _minimal_v2_payload(), encrypted=False, passphrase=None)
    os.symlink(str(real), str(journal))

    assert _live_journal_present_for_startup(str(journal))
    assert not startup_should_offer_missing_journal_restore(str(journal))
    assert effective_journal_encryption_state(str(journal)) is False


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_working_symlink_encrypted_journal_not_missing(tmp_path):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    real = tmp_path / "vault" / "data.json"
    real.parent.mkdir(parents=True)
    passphrase = "enc-live-518"
    _seed_encrypted_bak(journal, passphrase="bak-other-518")
    save_data_file(
        str(real),
        _minimal_v2_payload(),
        encrypted=True,
        passphrase=passphrase,
    )
    os.symlink(str(real), str(journal))

    assert _live_journal_present_for_startup(str(journal))
    assert not startup_should_offer_missing_journal_restore(str(journal))
    assert effective_journal_encryption_state(str(journal)) is True
    assert is_encrypted_file(str(journal))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_dangling_symlink_offers_restore_when_encrypted_bak_exists(tmp_path):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _seed_encrypted_bak(journal)
    os.symlink(str(tmp_path / "missing-target.json"), str(journal))

    assert not _live_journal_present_for_startup(str(journal))
    assert startup_should_offer_missing_journal_restore(str(journal))
    assert effective_journal_encryption_state(str(journal)) is None


def test_plain_missing_file_offers_restore_when_encrypted_bak_exists(tmp_path):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    _seed_encrypted_bak(journal)

    assert not journal.exists()
    assert not _live_journal_present_for_startup(str(journal))
    assert startup_should_offer_missing_journal_restore(str(journal))


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_restore_does_not_replace_working_symlink(tmp_path):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    real = tmp_path / "outside" / "data.json"
    real.parent.mkdir(parents=True)
    save_data_file(str(real), _minimal_v2_payload(), encrypted=False, passphrase=None)
    os.symlink(str(real), str(journal))
    bak_bytes = _seed_encrypted_bak_only(journal)
    live_before = real.read_bytes()

    ok, _msg = restore_missing_live_from_encrypted_backup(str(journal), "any-pass")
    assert not ok
    assert journal.is_symlink()
    assert os.path.samefile(str(journal), str(real))
    assert real.read_bytes() == live_before
    assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes


@pytest.mark.skipif(not _symlink_supported(), reason="symlinks unsupported in this environment")
def test_restore_replaces_dangling_symlink_from_backup(tmp_path):
    pytest.importorskip("cryptography")
    journal = tmp_path / "data.json"
    passphrase = "restore-dangle-518"
    _seed_encrypted_bak(journal, passphrase=passphrase)
    bak_bytes = journal.with_suffix(".json.bak").read_bytes()
    os.symlink(str(tmp_path / "gone.json"), str(journal))

    ok, msg = restore_missing_live_from_encrypted_backup(str(journal), passphrase)
    assert ok, msg
    assert not journal.is_symlink()
    assert is_encrypted_file(str(journal))
    assert journal.with_suffix(".json.bak").read_bytes() == bak_bytes


def test_live_journal_present_logic_with_fake_symlink(monkeypatch, tmp_path):
    """Cover #518 symlink rules on hosts that cannot create symlinks (Windows CI)."""
    journal = tmp_path / "data.json"
    real = tmp_path / "real.json"
    real.write_text(json.dumps(_minimal_v2_payload()), encoding="utf-8")

    calls: dict[str, list[str]] = {"islink": [], "isfile": [], "lexists": []}

    def lexists(path: str) -> bool:
        calls["lexists"].append(path)
        if os.path.normcase(path) == os.path.normcase(str(journal)):
            return True
        return os.path.lexists(path)

    def islink(path: str) -> bool:
        calls["islink"].append(path)
        return os.path.normcase(path) == os.path.normcase(str(journal))

    def isfile(path: str) -> bool:
        calls["isfile"].append(path)
        if os.path.normcase(path) == os.path.normcase(str(journal)):
            return True
        return os.path.isfile(path)

    with patch("os.path.lexists", side_effect=lexists), patch(
        "os.path.islink", side_effect=islink
    ), patch("os.path.isfile", side_effect=isfile):
        assert _live_journal_present_for_startup(str(journal))
        assert not startup_should_offer_missing_journal_restore(str(journal))

    broken_calls: dict[str, list[str]] = {"isfile": []}

    def isfile_broken(path: str) -> bool:
        broken_calls["isfile"].append(path)
        if os.path.normcase(path) == os.path.normcase(str(journal)):
            return False
        return os.path.isfile(path)

    pytest.importorskip("cryptography")
    _write_encrypted_bak(journal)
    with patch("os.path.lexists", side_effect=lexists), patch(
        "os.path.islink", side_effect=islink
    ), patch("os.path.isfile", side_effect=isfile_broken):
        assert not _live_journal_present_for_startup(str(journal))
        assert startup_should_offer_missing_journal_restore(str(journal))