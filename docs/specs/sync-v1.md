---
id: SPEC-SYNC-001
title: Device-to-device sync data v1
phase: sync
status: approved
prd_refs: [PRD §7, ADR-010]
adr_refs: [ADR-002, ADR-010, ADR-007]
issue_refs: [#380, #397]
---

# SPEC-SYNC-001: Sync data v1

## 1. Target (Outcome)

Windows desktop and the Android companion merge **the same logical records** identically: day entries, capture todos, workout sessions, workout sets, and **custom** exercises referenced by those sets. Conflicts never silently drop user text; real disagreements surface as **keep-both** items for desktop review in v1. Pins, journal bodies, settings, `user_exercise_progress`, and `body_composition_logs` are **out of v1**.

**User story:** As someone who logs on phone and desktop, I want optional sync that keeps both copies when I edited the same day on both devices, so I never lose an honest entry.

## 2. Boundary (Scope)

### In scope

- Record identity, canonical hashing, three-way merge rules, `sync_state` / `sync_conflicts` journal keys, plaintext **bundle** JSON shape (inner payload before encryption — see `sync-container-v1.md`).
- Test vectors under `tests/fixtures/sync_v1/`.
- Notes line-merge and absence-from-base deletes for todos/workouts; **never auto-delete day entries** in v1.

### Out of scope

- Wi‑Fi transport (#387), UI (#388, #390, #396), encrypting `fitness.db` (#392), implementing merge code in this spec (tickets #383–#386).
- Tombstone records in `data.json`.
- Per-edit revision counters on entries.

### Files allowed to create/modify (this spec PR)

- `docs/specs/sync-v1.md`
- `docs/specs/sync-container-v1.md`
- `docs/DATA_MODEL.md` (link only)
- `docs/specs/README.md`
- `sync_hash.py` (canonical hashing helper shared by fixtures and #383)
- `tests/fixtures/sync_v1/**`
- `tests/test_sync_v1_vectors_380.py`
- `tests/test_sync_container_vectors_382.py`

### Dependencies

- [ADR-010](../adr/010-private-device-sync.md) accepted (#381).

## 3. Design

### Architecture

```mermaid
flowchart LR
  subgraph desktop [Desktop]
    J[data.json + sync_state]
    M[sync_merge.py]
    J --> M
  end
  subgraph wire [Encrypted file]
    C[INTGRBAK container]
    B[sync_bundle.json]
    C --> B
  end
  subgraph phone [Android]
    K[Kotlin merge same vectors]
  end
  M --> C
  C --> K
```

### Three-way model

At sync time each side has:

- **Local** current data.
- **Base** per peer: map `record_key → content_hash` from the last successful sync with that peer, stored in `sync_state` inside the encrypted journal.
- **Incoming** bundle from the other device.

Compare local and incoming hashes to base to classify each record as unchanged, one-sided add/edit, both-sided edit, or absence-from-base delete (todos/workouts only).

**Lost base:** treat base as empty for that peer → full compare; more keep-both; never infer deletes from emptiness alone.

### Record keys and identity

| Kind | Stable key | Identity |
|------|------------|----------|
| Day entry | `day:{YYYY-MM-DD}:{category}` | Tuple `(date, category)` — category is life-domain name string |
| Todo | `todo:{id}` | Existing todo `id` (hex string) |
| Workout session | `session:{id}` | UUID string |
| Workout set | `set:{id}` | UUID string |
| Exercise | `exercise:{id}` | UUID; **bundle includes only custom** exercises (not seeded book ids). Sets may reference seed ids by id |

Device ids in bundles and `sync_state` are random UUIDs. **MUST NOT** use hostname, MAC, or Android ID.

### Canonical JSON and content hash

Implementations **MUST** hash records using:

1. Build a canonical object per record type (below).
2. `canonical_bytes = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`
3. `content_hash = sha256(canonical_bytes).hexdigest()` (lowercase hex)

**Day entry canonical object:**

```json
{"category": "…", "date": "YYYY-MM-DD", "rating": 7, "checklist": {…}, "metrics": {…}, "notes": "…"}
```

- `checklist` and `metrics` object keys sorted lexicographically in output.
- Missing optional fields use normalized empty defaults: `rating` 0 if absent, `checklist` `{}`, `metrics` `{}`, `notes` `""`.

**Todo canonical object:** normalized todo item dict as stored in `todos.items[]` (fields: `id`, `text`, `done`, `work_date`, `category`, `completed_at`).

**Workout session canonical:** `id`, `date`, `notes`, `duration_minutes`, `body_weight_kg`, `created_at` (null if absent).

**Workout set canonical:** `id`, `session_id`, `exercise_id`, `sets`, `reps`, `hold_seconds`, `weight_kg`, `form_quality`, `ordinal`, `created_at`.

**Exercise canonical (custom only):** `id`, `name`, `source_book`, `family`, `mastery_criteria`, `metadata` (JSON objects with sorted keys).

### Journal keys

Registered top-level keys (implemented in #383):

**`sync_state`**

```json
{
  "format_version": 1,
  "peers": {
    "<peer_device_uuid>": {
      "record_hashes": { "<record_key>": "<content_hash>", … },
      "record_snapshots": { "<record_key>": { …canonical object… }, … },
      "last_incoming_record_hashes": { "<record_key>": "<content_hash>", … },
      "last_sync_at": "ISO-8601 max exported_at seen from this peer (UTC second precision; see merge rule 9)",
      "max_applied_export_seq": 42,
      "max_applied_export_epoch": 1730000000,
      "applied_bundle_digests": ["<sha256 of canonical bundle JSON>", "… up to 64 recent"]
    }
  }
}
```

**`sync_conflicts`** — items needing desktop review:

```json
{
  "items": [
    {
      "conflict_id": "<sha256 of sorted canonical pair>",
      "record_key": "day:2026-06-01:Body & Presence",
      "kind": "day_entry",
      "status": "needs_review",
      "chosen_rating": null,
      "versions": [
        {"source": "from phone", "content_hash": "…", "payload": {…}},
        {"source": "from computer", "content_hash": "…", "payload": {…}}
      ]
    }
  ]
}
```

- `record_snapshots` stores the **canonical merge objects** from the last successful sync with that peer (same shape as hashing inputs). `record_hashes` **MUST** equal `content_hash(snapshot)` for each key. Snapshots supply the **ancestor text** for line-based notes merge; hashes alone are not enough.
- `conflict_id` **MUST** be identical on both devices for the same disagreement.
- While unresolved, the **main slot** (e.g. `entries[date][category]`) keeps the **local** version so dashboard/streaks keep working until review (#390).
- Phone never hosts the review UI in v1; it may show a plain “Something needs a look on your computer.”

### Merge rules (v1)

1. **Empty bundle** → **no-op** when every record array is empty **and** the bundle carries no record payloads. A bundle with **some** records but **omitting** others still participates in absence-from-base delete rules (todos/workouts) and day-entry non-delete rules.
2. **Unknown or newer `bundle_format_version`** → refuse; no writes.
3. **Malformed / oversized JSON** → refuse.
4. **Add:** record on one side only (vs base) → take new record.
5. **One-sided edit:** hash changed on one side vs base → take changed side.
6. **Both-sided edit:** see notes rule and field rules below.
7. **Deletes:** **absence-from-base** only — record present in base, missing from one side’s current view. Apply delete to todos/workouts **only if** the other side still matches base. **Never auto-delete a day entry** in v1 (missing day entry on one side is **not** a delete on the other).
8. **No tombstones** in journal or bundle.
9. **Replay:** applying the same bundle twice → no-op (idempotent). Each export includes monotonic **`export_seq`**; importers store **`max_applied_export_seq`** and **`max_applied_export_epoch`** (canonical UTC second of `exported_at`) per peer as the **high-water mark**. **Paired devices** are trusted for ordering: only a device that holds the profile passphrase can produce a valid encrypted sync file, so an unusually large **`export_seq` jump** is accepted (no max-delta cap); any later bundle with a **lower** seq from that peer goes to keep-both review, never a silent overwrite. A **per-device counter reset** policy is follow-up work, not v1. Stale when `export_seq` ≤ max seq **or** (legacy, no `export_seq`) when canonical export epoch ≤ max epoch (ties included). If the peer has prior sync artifacts but **no usable** high-water mark (damaged state), treat imports as stale review rather than allowing silent overwrite. Never silently overwrite newer data: **keep-both** review for differing records, local kept in the main slot; absence-from-base deletes are blocked on stale imports. **`older_bundle` refuse** applies only to bundles **strictly older** than the peer HWM whose digest was already applied. Re-importing the bundle at the current HWM (same max seq or max legacy epoch) no-ops or merges normally — never `older_bundle`. A stale/keep-both apply must **not** overwrite the peer’s `last_incoming_record_hashes` or raise the HWM from the stale bundle. If stale **and** strictly older **and** digest already in `applied_bundle_digests` (64-entry cache, not authoritative), refuse `older_bundle`. `exported_at` is normalized to UTC `Z` for compare/digest. `export_seq` **greater** than max merges normally. Record-drop confirmation does not bypass stale/older guards. `last_sync_at` stores canonical max export time seen (UI may display local time).
10. **Symmetry:** `merge(A,B)` and `merge(B,A)` yield the same record set and conflict ids (given symmetric base handling).
11. **Clock skew:** `created_at` and merge winners never use wall clock. `last_sync_at` is also for sync UI display, **except** the same-device bundle-level `older_bundle` guard in rule 9 (scoped to `exporter_device_id`, not cross-peer winner picking). A backward exporter clock must not refuse a genuinely newer bundle from that device.
12. **Unknown fields** in bundle records: phone **ignores** on read and **preserves** on next export (forward-compatible).
13. **`user_exercise_progress`:** not synced; recompute after merge on each device.

### Notes rule (day entries)

Line-based three-way merge of `notes` against base:

- Split notes on `\n` (preserve order; no trailing newline normalization beyond stripping final empty line optional).
- Lines only on local → keep.
- Lines only on incoming → keep.
- Lines only in base removed on one side → line removed.
- **Same line text changed on both sides** → **keep-both** conflict (needs review), not auto-joined.
- Lines **added on both sides** (new lines not in base) → **auto-join** in deterministic order: sort by UTF-8 bytes of line text, then concatenate with `\n`.

**Rating / checklist / metrics disagreement** when both sides edited vs base → keep-both conflict; desktop review picks one rating (#390).

### Plaintext bundle (`sync_bundle.json`)

```json
{
  "bundle_format_version": 1,
  "bundle_kind": "integral_sync_v1",
  "exporter_device_id": "uuid",
  "exported_at": "2026-06-01T12:00:00Z",
  "export_seq": 42,
  "day_entries": [ { "date": "…", "category": "…", "rating": 1, … } ],
  "todos": [ { "id": "…", … } ],
  "workout_sessions": [ … ],
  "workout_sets": [ … ],
  "exercises": [ … ]
}
```

- Strict JSON; max bundle size **16 MiB** uncompressed (implementations refuse larger).
- **`exporter_device_id`**: non-empty string after trim; blank/whitespace → refuse malformed bundle (must not skip same-device replay guards).
- Optional **`export_seq`**: plain integer, `1 ≤ export_seq < 2**53` (reject bool, float, and out-of-range). **`exported_at`** must canonicalize to a finite UTC instant; overflow or unparseable time → refuse malformed bundle.
- No file paths in bundle.
- Same `bundle_kind` inside zip after decrypt; container spec in `sync-container-v1.md`.

### Write-safety invariants (apply path — #384–#386)

- Refuse if vault locked or load unfinished (#394).
- Refuse bundle that would drop total record count without explicit confirmation flag (desktop UI).
- #376 guard: encrypted journal must not be replaced by plaintext.

## 4. Acceptance Criteria (EARS)

| ID | Criterion |
|----|-----------|
| AC-1 | **When** vectors in `tests/fixtures/sync_v1/merge/` are validated, **the** schema **shall** match this spec. |
| AC-2 | **When** merge vectors include symmetric pairs, **the** expected outputs **shall** document identical conflict ids for both orders. |
| AC-3 | **If** a vector expects refusal, **then** `expected.result` **shall** be `refused` with a reason code. |
| AC-4 | **The** spec **shall** be linked from `docs/DATA_MODEL.md`. |

## 5. Verification (Proof)

| AC ID | Verification method |
|-------|---------------------|
| AC-1–AC-3 | `python -m pytest tests/test_sync_v1_vectors_380.py -q` |
| AC-4 | Manual: link present in DATA_MODEL.md |

## 6. Tasks (checklist)

1. [x] Author spec (this file).
2. [x] Add merge + refusal fixtures under `tests/fixtures/sync_v1/`.
3. [x] Add vector schema test module.
4. [x] Link from DATA_MODEL.md.

## 7. Revision history

| Date | Change |
|------|--------|
| 2026-12-06 | Initial approved spec for #380 |
| 2026-12-06 | Add `record_snapshots`; clarify empty bundle vs omission; `sync_hash.py` |
| 2026-12-06 | Expand merge fixture catalog (workout/symmetric pairs deferred to #384) |
| 2026-12-10 | #428: same-device older-bundle guard; peer `applied_bundle_digests`; `last_sync_at` is max peer export time |
| 2026-12-10 | #428 F-1: `export_seq` / `max_applied_export_seq`; stale out-of-order imports → keep-both review, not silent overwrite |
| 2026-12-10 | #428: canonical `exported_at`; `max_applied_export_epoch` HWM; digest cap auxiliary only; stale blocks record-drop bypass |
| 2026-12-10 | #428: incoming `export_seq` with peer missing max seq falls back to legacy epoch / `last_sync_at` HWM |
| 2026-12-10 | #428: `export_seq` must be int in `[1, 2**53)`; malformed counters/timestamps refused; damaged peer HWM → keep-both |
| 2026-12-10 | #428: stale apply preserves HWM/last_incoming; re-import at HWM never `older_bundle`; paired-device seq jump trusted |