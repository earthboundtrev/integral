# ADR-011: Android companion — Kotlin spike (#389)

**Status:** Accepted (spike)  
**Date:** 2026-12-07  
**Deciders:** Product owner, Lead Dev  
**Context:** Epic #397 · Unblocks #396 product app

## Decision

**Primary stack:** native **Kotlin** Android app, **minSdk 26** (Android 8.0+; covers Trevor's Galaxy A11 on Android 10–12), **Jetpack Compose** UI for the spike, sideloaded debug/release APK (no Play Store).

**Fallback rule (unchanged from ADR-010):** **BeeWare** is contingency only if this spike records a **hard blocker** (e.g. INTGRBAK unlock cannot match desktop within security budget on target hardware). No parallel v1 stacks.

## Spike outcomes (prototype in `android/`)

| Item | Choice |
|------|--------|
| Crypto | JVM `PBKDF2WithHmacSHA256` (600k) + Fernet decrypt — matches `backup.py` / #382 vectors |
| Sync payload | INTGRBAK → zip → `sync_bundle.json` (read-only list) |
| At rest | Keystore-wrapped AES-GCM over **encrypted container bytes**; no plaintext bundle on disk |
| Session | `FLAG_SECURE`, `allowBackup=false`, data extraction rules exclude all domains |
| Network / SDKs | No Play Services, telemetry, crash reporters, analytics, ads, or update checks |

## Measurements (Trevor hand-check — Galaxy A11)

Recorded in app-private prefs (`SpikeMetrics`) and filled after on-device run. **Not shown in user-facing UI.**

| Metric | Recorded value | Trevor "snappy enough?" |
|--------|----------------|-------------------------|
| Install size (debug APK) | _pending device measure_ | — |
| Cold start (ms) | _pending_ | _pending yes/no_ |
| Unlock → list (ms), PBKDF2 600k | _pending_ | _pending yes/no_ |

If unlock is perceptible, UI shows **"Unlocking your data…"** (no timing numbers in copy).

**Do not weaken KDF** for speed.

## Merge / vectors

- #380 / #382 JSON vectors: JVM unit tests under `android/app/src/test/`.
- Full **merge engine** on Android: **out of spike** — follow #395 / sync spec on desktop; ADR notes gap explicitly.

## Follow-up tickets (product app)

| Issue | Scope |
|-------|--------|
| #396 | Full Android companion UI (Capture, Today, etc.) |
| #395 | Sync hardening, conflict UX, Wi‑Fi path |
| Epic #397 | Remaining sync + Android roadmap slices |
| (Capture / Workout / Today / Sync / idle lock) | Sized in epic #397; implement after spike sign-off |

## Verification

- `./gradlew assembleDebug` (CI: `.github/workflows/android.yml`)
- Trevor: sideload APK, open `.integral-sync.enc`, fake test vectors, kill app, reopen → passphrase again (Samsung Galaxy A11).