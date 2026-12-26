"""First-time persistence of sync_state / sync_conflicts journal keys (#383)."""

from __future__ import annotations

import json
import os
from typing import Any, TYPE_CHECKING

import safety_backup
from vault import PassphraseRequiredError, WrongPassphraseError, load_data_file

if TYPE_CHECKING:
    from personal_dev_tracker import PersonalDevelopmentTracker


class SyncJournalIntroductionError(Exception):
    """Refused to add sync keys to the journal on disk."""

    def __init__(self, user_message: str) -> None:
        self.user_message = user_message
        super().__init__(user_message)


def journal_on_disk_has_sync_keys(path: str, *, passphrase: str | None) -> bool:
    if not os.path.isfile(path):
        return False
    try:
        data = load_data_file(path, passphrase)
    except WrongPassphraseError:
        # Passphrase rotation or stale unlock: skip first-key intro; full save rewrites journal.
        return True
    except (OSError, json.JSONDecodeError, PassphraseRequiredError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    return "sync_state" in data or "sync_conflicts" in data


def guard_sync_keys_introduction_write(
    tracker: PersonalDevelopmentTracker,
    path: str,
    payload: dict[str, Any],
    *,
    app_data_dir: str | None = None,
    encrypted: bool | None = None,
    passphrase: str | None = None,
) -> None:
    """Verified backup + guards before the first on-disk write of sync journal keys."""
    if "sync_state" not in payload and "sync_conflicts" not in payload:
        return
    if not os.path.isfile(path):
        # First journal create — nothing on disk to protect with a pre-restore backup.
        return
    unlock_pass = (
        passphrase if passphrase is not None else tracker.vault_passphrase
    )
    if journal_on_disk_has_sync_keys(path, passphrase=unlock_pass):
        return
    if not getattr(tracker, "_journal_load_complete", False):
        raise SyncJournalIntroductionError(
            "Your journal is still loading. Try again in a moment."
        )
    journal_encrypted = (
        encrypted
        if encrypted is not None
        else bool(tracker.settings.get("encryption_enabled"))
    )
    journal_passphrase = unlock_pass
    if journal_encrypted and not (journal_passphrase or "").strip():
        raise SyncJournalIntroductionError(
            "Unlock the vault before your journal can store sync metadata."
        )
    creative_root = os.path.join(
        os.path.dirname(path),
        "creative",
    )
    safety_backup.write_pre_restore_safety_backup(
        tracker=tracker,
        vault_on=journal_encrypted,
        passphrase=journal_passphrase if journal_encrypted else None,
        creative_root=creative_root,
        app_data_dir=app_data_dir,
    )