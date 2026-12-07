# Integral Android companion (#396)

Local-first **Integral** phone app: Capture, Workout, Today's log, and Sync. Encrypted on-device vault; export/import `.integral-sync.enc` files compatible with desktop (#386).

## Requirements

- Android 8.0+ (**API 26+**)
- JDK **17**
- Android SDK (CI: `android-actions/setup-android`)

## Build

```bash
cd android
./gradlew assembleDebug
```

APK: `app/build/outputs/apk/debug/app-debug.apk`

Release (unsigned debug-style artifact for sideload):

```bash
./gradlew assembleRelease
```

## Sideload

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

1. First launch: choose a **passphrase** (encrypts local data).
2. After unlock, app opens on **Capture** (four bottom tabs).
3. **Sync** → Export / Import encrypted sync files (same passphrase as desktop vault export when crossing devices).
4. **Pair this phone** is stubbed until #387 — use file export/import.
5. Kill and reopen → passphrase again; slow unlock shows **Unlocking your data…**

## Tests

```bash
./gradlew testDebugUnitTest
```

Vectors align with `tests/fixtures/sync_v1/` and Python `INTGRBAK` (600k PBKDF2).

## Security

- `FLAG_SECURE`, backups disabled, Keystore-wrapped vault blob
- No Play Services, telemetry, or network in v1
- Kept-both merge review: desktop only — phone shows copy to open **More → Sync** on computer when needed

## Spike history

Read-only Kotlin spike: ADR `docs/adr/011-android-kotlin-companion-spike.md` (#389). This tree is the product v1 app (#396).