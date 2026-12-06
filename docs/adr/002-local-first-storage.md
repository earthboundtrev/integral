# ADR-002: Local-First Storage

**Status:** Accepted  
**Date:** 2026-06-27

## Context

Personal development data is sensitive. App must work offline.

## Decision

All user data lives under `~/.personal_dev_tracker/`. No **cloud** sync, online accounts, or telemetry in core features. **Opt-in device-to-device sync** between the user's own machines (encrypted file or paired LAN) is allowed per [ADR-010](010-private-device-sync.md)—still no third-party server and off by default.

## Paths

| Phase | Path | Contents |
|-------|------|----------|
| 1 | `data.json` | categories + daily entries |
| 2+ | `fitness.db` | exercises, edges, progress, workouts |
| 2+ | `photos/` | progress photos (filesystem refs in DB) |

## Agent Rules

- MUST NOT add network calls to core logging, storage, or chart flows
- MUST NOT send user notes/metrics to external services without new ADR + opt-in spec
- Device-to-device sync listeners/clients: **only** in `sync_net.py`, user-started and time-boxed — see [ADR-010](010-private-device-sync.md)
- Documented temporary exception: Quick Capture YouTube oEmbed in `quick_capture.py` until issue **#398**
