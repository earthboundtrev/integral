# Spec Backlog

Implement **in order** unless a spec declares otherwise. Human sets `approved` → agent implements → review harness verifies AC → `done`.

## Phase 1 (MVP) — implement in this order

| Order | Spec | Status | Title |
|-------|------|--------|-------|
| 1 | [005-storage-and-seed](phase-1/005-storage-and-seed.md) | done | Storage + default categories |
| 2 | [001-dashboard](phase-1/001-dashboard.md) | done | Main dashboard |
| 3 | [002-daily-logging](phase-1/002-daily-logging.md) | done | Daily log dialog |
| 4 | [003-graphs-summaries](phase-1/003-graphs-summaries.md) | done | Graphs & Summaries |
| 5 | [004-history](phase-1/004-history.md) | done | Full history |
| 6 | [006-settings-placeholder](phase-1/006-settings-placeholder.md) | done | Settings placeholder |

## Infra

| Spec | Status | Title |
|------|--------|-------|
| [001-standalone-exe](infra/001-standalone-exe.md) | done | Windows EXE (local-first) |

## Sync (multi-device — ADR-010, epic #397)

Implement **in this order:** data spec → container spec → desktop `sync_state` (#383) → merge (#384–#385) → export/import (#386).

| Order | Spec | Status | Title |
|-------|------|--------|-------|
| 1 | [sync-v1](sync-v1.md) | approved | Sync records, merge rules, vectors (#380) |
| 2 | [sync-container-v1](sync-container-v1.md) | approved | INTGRBAK sync file (#382) |

## Phase 2 (Fitness DAG)

| Spec | Status | Title |
|------|--------|-------|
| [001-fitness-dag-core](phase-2/001-fitness-dag-core.md) | done | DAG entities + SQLite |
| [002-mastery-unlock](phase-2/002-mastery-unlock.md) | done | Mastery evaluator + unlock engine |
| [003-seed-cc1-push](phase-2/003-seed-cc1-push.md) | done | CC1 push seed (pilot) |
| [004-workout-logging](phase-2/004-workout-logging.md) | done | Workout logging UI |
| [005-skill-tree-ui](phase-2/005-skill-tree-ui.md) | done | Fitness skill tree visualization |
| [006-expand-seeds](phase-2/006-expand-seeds.md) | done | All book seeds (91 exercises) |
| [007-body-composition](phase-2/007-body-composition.md) | done | Body composition logging |
| [008-workout-sessions](phase-2/008-workout-sessions.md) | done | Workout session history |
| [009-skill-tree-v2](phase-2/009-skill-tree-v2.md) | done | Skill tree filters + click-to-log |
| [010-expand-cc2-seeds](phase-2/010-expand-cc2-seeds.md) | done | Full CC2 progression seeds ([#28](https://github.com/earthboundtrev/integral/issues/28)) |
| [011-strong-medicine-seeds](phase-2/011-strong-medicine-seeds.md) | done | Strong Medicine progression seeds ([#30](https://github.com/earthboundtrev/integral/issues/30)) |

## Phase 3 (Cross-domain)

| Spec | Status | Title |
|------|--------|-------|
| [001-radar-recommendations](phase-3/001-radar-recommendations.md) | done | Life balance radar + recommendations |
| [002-creative-projects-library](phase-3/002-creative-projects-library.md) | done | Creative writing projects library + storage ([#1](https://github.com/earthboundtrev/integral/issues/1)) |
| [003-creative-writing-windows](phase-3/003-creative-writing-windows.md) | done | Inspiration + manuscript windows ([#2](https://github.com/earthboundtrev/integral/issues/2)) |
| [004-creativity-writing-integration](phase-3/004-creativity-writing-integration.md) | done | Tie writing to Creative/Mental Work ([#3](https://github.com/earthboundtrev/integral/issues/3)) |
| [005-deep-work-mode](phase-3/005-deep-work-mode.md) | done | Deep Work Mode timer + focus UI ([#4](https://github.com/earthboundtrev/integral/issues/4)) |
| [006-notification-residency](phase-3/006-notification-residency.md) | done | Portable reminder residency ([#15](https://github.com/earthboundtrev/integral/issues/15)) |
| [007-streak-any-engagement](phase-3/007-streak-any-engagement.md) | done | Engagement streak: life + journal + fitness ([#18](https://github.com/earthboundtrev/integral/issues/18)) |
| [008-journal-gap-repair](phase-3/008-journal-gap-repair.md) | done | Human gap repair via backdated journal ([#19](https://github.com/earthboundtrev/integral/issues/19)) |
| [009-journal-cross-links](phase-3/009-journal-cross-links.md) | done | Journal entry cross-links ([#21](https://github.com/earthboundtrev/integral/issues/21)) |
| [010-journal-rich-formatting](phase-3/010-journal-rich-formatting.md) | done | Journal markdown-lite formatting ([#24](https://github.com/earthboundtrev/integral/issues/24)) |
| [011-cross-entity-links](phase-3/011-cross-entity-links.md) | done | Cross-entity links domain/fitness/project ([#25](https://github.com/earthboundtrev/integral/issues/25)) |
| [012-journal-backlinks](phase-3/012-journal-backlinks.md) | done | Journal backlinks panel ([#26](https://github.com/earthboundtrev/integral/issues/26)) |
| [013-os-protocol-handler](phase-3/013-os-protocol-handler.md) | done | Windows `integral://` OS deep links ([#22](https://github.com/earthboundtrev/integral/issues/22)) |
| [014-quick-capture-mode](phase-3/014-quick-capture-mode.md) | done | Quick Capture — link → day entry + journal quick-start ([#32](https://github.com/earthboundtrev/integral/issues/32)) |
| [015-quick-capture-day-todos](phase-3/015-quick-capture-day-todos.md) | done | Quick Capture todos + schedule + finish→log + quick-log + focus shield ([#34](https://github.com/earthboundtrev/integral/issues/34)) |
| [028-youtube-takeout-import](phase-3/028-youtube-takeout-import.md) | done | YouTube watch history via Google Takeout import ([#82](https://github.com/earthboundtrev/integral/issues/82)) |

Implement writing stack in order **302 → 303 → 304**. **305** may proceed in parallel (soft dependency on 302/303 for optional writing launch).

## How to Add a Feature

1. Tell agent: "Write spec for [feature]" → uses `harness-spec-author`
2. Review spec, set `status: approved`
3. Tell agent: "Implement SPEC-NNN" → uses `harness-implement`
4. Tell agent: "Verify SPEC-NNN" → uses `harness-review`

You never write code.
