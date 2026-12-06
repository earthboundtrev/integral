"""Regression for #391 — vault encryption disclosure copy."""

from __future__ import annotations

import unittest

from vault import BACKUP_PLAINTEXT_EXPORT_WARNING, backup_dialog_intro, vault_encryption_disclosure


class EncryptionDisclosureCopy391Tests(unittest.TestCase):
    def test_vault_on_disclosure_names_journal_and_gaps(self) -> None:
        text = vault_encryption_disclosure(vault_on=True)
        self.assertIn("journal", text.lower())
        self.assertIn("encrypted", text.lower())
        self.assertIn("workout", text.lower())
        self.assertIn("body", text.lower())
        self.assertIn("plain zip", text.lower())

    def test_vault_off_disclosure_does_not_claim_encryption(self) -> None:
        text = vault_encryption_disclosure(vault_on=False)
        lower = text.lower()
        self.assertIn("off", lower)
        self.assertIn("nothing is encrypted", lower)
        self.assertNotIn("on —", lower)
        self.assertNotIn("journal file is encrypted", lower)

    def test_backup_dialog_intro_vault_on(self) -> None:
        text = backup_dialog_intro(vault_on=True)
        self.assertIn("journal file is encrypted", text)
        self.assertIn("workout", text.lower())
        self.assertIn("plain zip", text.lower())

    def test_backup_dialog_intro_vault_off(self) -> None:
        text = backup_dialog_intro(vault_on=False)
        self.assertIn("nothing is encrypted", text.lower())
        self.assertIn("workout", text.lower())

    def test_plaintext_export_warning_covers_workout_and_body(self) -> None:
        self.assertIn("workout", BACKUP_PLAINTEXT_EXPORT_WARNING.lower())
        self.assertIn("body", BACKUP_PLAINTEXT_EXPORT_WARNING.lower())


if __name__ == "__main__":
    unittest.main()