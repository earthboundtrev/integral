---
id: SPEC-SYNC-002
title: Sync container v1 (INTGRBAK)
phase: sync
status: approved
prd_refs: [PRD §7, ADR-010]
adr_refs: [ADR-010, ADR-007]
issue_refs: [#382, #397]
---

# SPEC-SYNC-002: Sync container v1

## 1. Target (Outcome)

Sync bundles travel as **encrypted files** using the existing **`backup.py` `INTGRBAK`** container (PBKDF2-SHA256, **600,000** iterations default, iteration count in header). A recipient cannot confuse a **sync bundle** with a **full profile backup** (`import_backup`). Plaintext sync files are forbidden.

## 2. Boundary (Scope)

### In scope

- Wire format: outer `INTGRBAK` bytes + inner zip holding exactly one member `sync_bundle.json` (payload defined in `sync-v1.md`).
- Distinction from full backup zip (`manifest.json` + `backup_version`).
- Crypto test vectors with fixed passphrase/salt/plaintext.
- Reader bounds: same max container size as backup (`512 MiB`), inner zip via `zip_import_safety.py`.

### Out of scope

- New AES-GCM container format (v2+).
- Unifying vault PBKDF2 390k with backup 600k (#399).
- Implementing export/import (#386) in this spec PR.

### Files

Same as `sync-v1.md` boundary for #382 vectors.

### Dependencies

- `backup.py` `ENCRYPTED_BACKUP_*` constants (#136).
- ADR-010 (#381).

## 3. Design

### Outer container (reuse)

| Field | Value |
|-------|--------|
| Magic | `INTGRBAK` (8 bytes) |
| Format version | `1` (1 byte) |
| KDF iterations | `uint32` BE; writers use `600_000`; readers accept `600_000`–`2_000_000` |
| Salt length | `1` byte + salt |
| Ciphertext length | `uint64` BE |
| Ciphertext | Fernet token over **inner zip bytes** |

Key derivation matches `backup._derive_backup_key` (PBKDF2-HMAC-SHA256, 32 bytes, urlsafe base64 Fernet key). Passphrase normalized NFC (`normalize_backup_passphrase`).

### Inner zip (sync bundle)

| Member | Required |
|--------|----------|
| `sync_bundle.json` | Yes — JSON per `sync-v1.md` with `bundle_kind: "integral_sync_v1"` |

**MUST NOT** include `manifest.json` or `backup_version` profile tree. Full backup import **MUST** reject zips that only contain `sync_bundle.json`. Sync import **MUST** reject zips that look like profile backups.

### Distinction rules

| Check | Full backup | Sync bundle |
|-------|-------------|---------------|
| After decrypt, zip contains `manifest.json` with `backup_version` | Yes | **No** |
| After decrypt, zip contains `sync_bundle.json` with `bundle_kind` | **No** | Yes |
| `import_backup()` | Allowed when valid backup | **Refuse** |
| `sync_import()` (#386) | **Refuse** | Allowed when valid |

### Build discipline

- Construct bundle JSON in memory; zip in memory; encrypt to final file.
- **No plaintext** temp files on disk (same discipline as encrypted backup export).
- Offer to delete sync file after successful import (UX #386).

### Refusal cases (no writes, plain user message)

- Wrong magic, truncated file, empty file, tampered Fernet token, wrong passphrase.
- Unknown outer format version or KDF out of bounds.
- Inner zip not a zip; oversized; `sync_bundle.json` missing or wrong `bundle_kind`.
- Valid **full backup** presented to sync import.
- Valid **sync bundle** presented to `import_backup`.

### Strength note

User-facing copy: strength depends on passphrase if the file is copied to removable media.

## 4. Acceptance Criteria

| ID | Criterion |
|----|-----------|
| AC-1 | **When** crypto vector `tests/fixtures/sync_v1/container/crypto_roundtrip_001.json` runs, **pack → unpack** **shall** recover plaintext zip bytes. |
| AC-2 | **When** inner zip has only `sync_bundle.json`, **the** payload **shall not** validate as `backup.validate_backup`. |
| AC-3 | **The** spec **shall** document refusal matrix above. |

## 5. Verification

| AC ID | Method |
|-------|--------|
| AC-1–AC-2 | `python -m pytest tests/test_sync_container_vectors_382.py -q` |

## 6. Revision history

| Date | Change |
|------|--------|
| 2026-12-06 | Initial approved spec for #382 |