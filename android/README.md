# Integral Android companion (#396, #416, #395)

Local-first **Integral** phone app: Capture, Workout, Today's log, Sync, and Settings (Reminders). Encrypted on-device vault; export/import `.integral-sync.enc` files compatible with desktop (#386); optional Wi-Fi sync after one-time pairing by pasting the long pairing string from the desktop Sync pane (desktop QR display not built yet; #387 / #416).

## Requirements

- **Phone:** Android 8.0+ (**API 26+**). Tested guidance targets phones such as the **Samsung Galaxy A11** (32-bit ARM); the debug APK has no ABI filter and installs on A11-class devices.
- **JDK 17–22** (AGP 8.7 needs 17+; Gradle 8.9 supports up to JDK 22).
- **Android SDK**, one of:
  - **Android Studio** (recommended on Windows): includes the Android SDK and a bundled **JDK 21**—use that JDK for Gradle, or
  - **Standalone SDK:** install [command-line tools](https://developer.android.com/studio#command-line-tools-only), set **`ANDROID_HOME`** (or **`sdk.dir`** in `android/local.properties`), and use JDK 17–22 on your `PATH`.
- **`adb`** (Android SDK **platform-tools**) for USB install, or copy the APK to the phone and open it with a file manager.

CI uses `android-actions/setup-android` (see [`.github/workflows/android.yml`](../.github/workflows/android.yml)).

## Phone prep (before install)

On the phone (e.g. Galaxy A11):

1. **Settings → About phone** → tap **Build number** seven times to enable **Developer options**.
2. **Settings → Developer options** → turn on **USB debugging** (and leave **USB debugging (Security settings)** on if your ROM shows it).
3. Connect USB to the PC; when prompted on the phone, tap **Allow USB debugging** (check **Always allow from this computer** if you use that PC often).
4. **If you install by copying the APK** (not `adb`): **Settings → Apps → [your file manager or browser] → Install unknown apps** → allow installs from that app (Android 8+ per-app setting).

## Build (sideload APK only)

Sideload **`app-debug.apk`** from a **debug** build. Do **not** use `assembleRelease`: the release build is **unsigned** and Android will refuse to install it.

**macOS / Linux**

```bash
cd android
./gradlew assembleDebug
```

APK: `app/build/outputs/apk/debug/app-debug.apk`

**Windows (PowerShell or Command Prompt)**

```bat
cd android
.\gradlew.bat assembleDebug
```

APK: `app\build\outputs\apk\debug\app-debug.apk`

The debug build installs as **`com.earthboundtrev.integral.spike.debug`** (`applicationIdSuffix = ".debug"`), so it can sit beside a future release install with a different package id.

**Optional — CI artifact (after [#445](https://github.com/earthboundtrev/integral/issues/445) lands):** a green **Android** workflow run on a trusted PR or `main` may publish `app-debug.apk` as a downloadable artifact (signed-in GitHub account with repo access). You still sideload that debug APK the same way; skip local Gradle if you use the artifact.

## Sideload

**USB (`adb`)**

macOS / Linux (from `android/`):

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Windows (from `android/`):

```bat
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

**Copy to phone:** transfer `app-debug.apk`, open it on the phone, confirm install (requires **Install unknown apps** for the app you used to open the file).

`app-debug.apk` is a **debuggable** build for **personal sideloading only**, not a Play Store or production release.

After sideloading, turn **USB debugging** off (and revoke **Install unknown apps** if you enabled it for sideloading).

## First run

1. First launch: choose a **passphrase** (encrypts local data).
2. After unlock, app opens on **Capture** (five bottom tabs). Tapping a **logging reminder** opens **Today** after the usual passphrase unlock.
3. **Settings → Reminders** — **Daily logging reminders** are on by default; toggle off to cancel alarms. On Android 13+, the first unlocked visit may ask once for notification permission. After you log anything that day (rating, capture, finished todo, or saved workout), remaining reminders for that local day are skipped; they resume the next morning.
4. **Sync** → pair once with desktop by pasting the **long pairing string** from **More → Sync** on Windows (the desktop QR box is placeholder text only; the phone **Scan QR** button has nothing to scan for now), confirm the **match code**, then for Wi-Fi sync press **Sync now** on the desktop, enter the **IP:port** it shows on the phone, and tap **Sync now (Wi-Fi)**. **Export / Import** encrypted sync files still works without the network.
5. Kill and reopen → passphrase again; slow unlock shows **Unlocking your data…**

## Permissions

| Permission | Why |
|------------|-----|
| `INTERNET` | User-initiated pairing and Wi-Fi sync only (no background network) |
| `CAMERA` | Reserved for future desktop QR pairing; today pairing uses paste only (Scan QR has no code to read until the desktop shows a real QR) |
| `RECEIVE_BOOT_COMPLETED` | Reschedule local logging reminders after reboot (no network) |
| `POST_NOTIFICATIONS` | Android 13+ optional runtime permission for gentle daytime logging reminders (default on; no personal data in notifications) |

## Tests

macOS / Linux:

```bash
./gradlew testDebugUnitTest
./scripts/check_forbidden_deps.sh
```

Windows:

```bat
.\gradlew.bat testDebugUnitTest
.\scripts\check_forbidden_deps.sh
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