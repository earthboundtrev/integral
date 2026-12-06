# ADR-010: Opt-In Private Device-to-Device Sync and Android Companion

**Status:** Accepted  
**Date:** 2026-12-06  
**Deciders:** Product owner  
**Supersedes:** Partial carve-out of ADR-002 network rules (ADR-002 amended to reference this ADR)

## Context

Integral is local-first: user data stays on the machine, with no mandatory cloud account (ADR-002, ADR-008). The product owner wants:

1. An **optional Android companion** (native Kotlin, sideloaded APK) for capture, workouts, today's log, and sync—without a Play Store account requirement or third-party hosting of journal data.
2. **Private device-to-device sync** between the owner's own devices (Windows desktop and Android phone), with **no account, no cloud, and no third-party server** holding plaintext or ciphertext payloads.

Historical docs listed **cloud sync / online accounts** and **mobile native apps** as non-goals. That blocked a coherent implementation plan while `docs/ROADMAP.md` Phase C already described optional encrypted multi-device sync. This ADR reconciles those positions without abandoning local-first defaults.

**Approved delivery order (epic #397):**

| Option | Description | v1 priority |
|--------|-------------|-------------|
| **B — Encrypted file / USB copy** | Export a sync bundle, move by any file path, import on the other device. Same merge engine as Wi‑Fi. | **First** |
| **A — Direct Wi‑Fi (paired once)** | User-started listener on LAN; QR + long-string pairing; mutual authentication per Security design. | **After** file path and Android spike |

Syncthing-style folder sync of live databases is **out of scope** (unsafe for mid-write journal and SQLite files).

Implementation details live in approved specs (`docs/specs/sync-v1.md`, `docs/specs/sync-container-v1.md`) per ADR-007. GitHub epic: **#397**.

## Decision

### Hard rules (product)

1. **No account, no cloud, no third-party server** holds user data. Sync must work if every outside service disappears.
2. **Encrypted at rest** on phone and desktop with the same passphrase / vault model when the desktop vault is on (#394).
3. **Never silently overwrite journal records.** Real conflicts keep **both** versions until the user resolves on desktop (keep-both default in v1).
4. **Verified pre-sync backup** on disk before the first change to live journal or workout store; incoming sync file kept unchanged under Safety backups when specified in the sync spec.
5. **$0** — no paid sync service required.
6. **Opt-in, off by default.** Everyday logging (Quick Capture, workouts, ratings) never waits on the network.
7. **No telemetry, crash reporters, analytics or ad SDKs, Google Play Services, or update checks** in the Android app or sync transport code.
8. **Logs never contain** journal text, passphrases, pairing secrets, or device keys.
9. Phone **never receives** the desktop `fitness.db` file—only workout **records** inside the encrypted sync bundle.
10. **v1 sync scope:** day entries, todos, workout sessions and sets, and custom exercises needed by those sets. Pins and most settings are **out of v1**.

### Policy carve-out (network)

- **Core flows remain offline:** daily logging, storage, and chart flows **MUST NOT** open network connections or listeners (ADR-002 unchanged for core).
- **Device-to-device sync** is allowed only when:
  - The user explicitly starts export, import, pairing, or sync; and
  - Implementation lives in dedicated sync modules (see Agent rules); and
  - Wi‑Fi listeners are **time-boxed** (stopped when the user leaves sync UI, finishes a transfer, or a configured timeout elapses).
- **Cloud sync, online accounts, and vendor-hosted data** remain **non-goals**.

### Android companion

- **Native Kotlin** (Jetpack Compose or Views), sideloaded self-signed APK. **BeeWare** is fallback only if the Kotlin spike (#389) fails—not a parallel v1 stack.
- **Desktop remains Python + Tkinter** (ADR-001)—no Tk on Android.
- Shared cross-platform discipline: **spec + JSON test vectors**, not ad hoc file copying of `data.json`.

### Temporary exceptions (documented elsewhere)

| Exception | Module | Remediation |
|-----------|--------|-------------|
| YouTube oEmbed title fetch on paste | `quick_capture.py` (`fetch_youtube_title`) | Standalone opt-in ticket **#398** removes the exception |
| Optional local AI (Ollama) | `ai_insights.py` | User-triggered only; not core logging; unchanged |

## Consequences

**Positive**

- Clear agent contract for epic #397 and child tickets without violating ADR-007.
- Desktop-first and local-default positioning preserved; sync is additive.
- Android and Windows can converge on one merge spec.

**Negative**

- Two platforms to maintain (Windows exe + Android APK).
- Security review required for pairing, containers, and merge install paths.
- Docs and specs must stay aligned when v1 scope expands (journal on phone, etc.).

## Agent Rules

- **MUST** implement sync merge, export/import, and Wi‑Fi transport only per **approved specs** in `docs/specs/sync-v1.md` and `docs/specs/sync-container-v1.md`.
- **MUST NOT** add cloud accounts, mandatory sync, telemetry, or third-party sync SDKs in core or sync paths.
- **MUST NOT** open sockets or network listeners outside **`sync_net.py`** (and tests). UI modules call into sync modules; they do not listen.
- **`sync_net.py`** (when present) is the **only** module permitted to call `socket` APIs for sync listeners/clients. Keep it free of Tkinter imports.
- **MUST** keep Quick Capture YouTube lookup documented until **#398** lands; do not add new outbound HTTP in logging/storage/chart modules without a new ADR + spec.
- **MUST** register `sync_state` / `sync_conflicts` through `data_payload_registry.py` when implementing desktop sync state (#383).
- **MUST** run `tests/test_sync_network_policy_381.py` in CI; it enforces the listener module rule.