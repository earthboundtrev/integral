# Integral Android companion (#396, #416, #395)

Local-first **Integral** phone app: Capture, Workout, Today's log, and Sync. Encrypted on-device vault; export/import `.integral-sync.enc` files compatible with desktop (#386); optional Wi-Fi sync after one-time pairing by pasting the long pairing string from the desktop Sync pane (desktop QR display not built yet; #387 / #416).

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
3. **Sync** → pair once with desktop by pasting the **long pairing string** from **More → Sync** on Windows (the desktop QR box is placeholder text only; the phone **Scan QR** button has nothing to scan for now), confirm the **match code**, then for Wi-Fi sync press **Sync now** on the desktop, enter the **IP:port** it shows on the phone, and tap **Sync now (Wi-Fi)**. **Export / Import** encrypted sync files still works without the network.
4. Kill and reopen → passphrase again; slow unlock shows **Unlocking your data…**

## Permissions

| Permission | Why |
|------------|-----|
| `INTERNET` | User-initiated pairing and Wi-Fi sync only (no background network) |
| `CAMERA` | Reserved for future desktop QR pairing; today pairing uses paste only (Scan QR has no code to read until the desktop shows a real QR) |

## Tests

```bash
./gradlew testDebugUnitTest
./scripts/check_forbidden_deps.sh
```

Vectors align with `tests/fixtures/sync_v1/` and Python `INTGRBAK` (600k PBKDF2).

## Security (#395)

- `allowBackup=false`, full backup / device-transfer rules exclude all domains
- `FLAG_SECURE` on all windows
- Idle lock: **screen off** locks immediately; **background** locks after **60 seconds**
- Passphrase never stored; Keystore-wrapped vault blob only
- Pinned desktop certs and phone TLS keys encrypted under vault passphrase (no plain key files)
- No Play Services, Firebase, telemetry, or analytics SDKs (CI `scripts/check_forbidden_deps.sh`)
- Kept-both merge review: desktop only — phone shows copy to open **More → Sync** on computer when needed

## Spike history

Read-only Kotlin spike: ADR `docs/adr/011-android-kotlin-companion-spike.md` (#389). This tree is the product v1 app (#396).