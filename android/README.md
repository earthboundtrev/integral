# Integral Android spike (#389)

Throwaway **read-only** prototype: unlock a desktop `.integral-sync.enc` (INTGRBAK / PBKDF2 600k) and list day entries, todos, and workout sessions. Not the #396 product app.

## Requirements

- Android 8.0+ (**API 26+**)
- JDK **17** for builds
- Android SDK (CI uses `android-actions/setup-android`)

## Build

```bash
cd android
./gradlew assembleDebug
```

APK: `app/build/outputs/apk/debug/app-debug.apk`

## Sideload (Trevor / dev phone)

Enable **Install unknown apps** for your file manager or `adb`, then:

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

1. Open **Integral Spike**.
2. Choose an exported `.integral-sync.enc` from desktop (vault on; #386 export).
3. Enter the same passphrase as on desktop.
4. Browse read-only lists. **Lock** or kill the app — passphrase is required again.

## Tests (vectors)

Matches Python fixtures in `tests/fixtures/sync_v1/`:

```bash
./gradlew testDebugUnitTest
```

Fake rich bundles are **unit tests only** — do not ship test passphrases in release builds.

## Security notes

- `FLAG_SECURE`, backups disabled, Keystore-wrapped storage for the encrypted container
- No Play Services, telemetry, or network calls in the spike

## ADR

`docs/adr/011-android-kotlin-companion-spike.md`