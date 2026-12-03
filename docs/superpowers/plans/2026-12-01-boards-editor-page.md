# Boards editor page (P2) plan

Design: `docs/superpowers/specs/2026-11-30-frame-boards-design.md` section 3 and 5, settled items 1 to 10.
Look: the approved gate U mockup (structure, copy and states are followed as mocked).

Shape: pure models with injected clock and transport, thin renderers, one wiring seam in `rooms.js`.

| Task | Files | Tests |
|---|---|---|
| 1. Board rules | `boards-model.js`, `board-layouts.js` | `boards-model.test.js`, `board-layouts.test.js` (pinned to `boardspec-table.json`) |
| 2. Preview | `board-preview-model.js`, `board-preview.js` | `board-preview-model.test.js` |
| 3. Frame tab Boards: list, schedule, gap, Show now, pin | `boards-card.js`, `index.html`, `style.css` | `boards-card.test.js` (flows), `frame-control.test.js` |
| 4. Editor (`#frame/<id>/boards/<board>`) | `boards-editor.js`, `nav-model.js` | `nav-model.test.js`, editor flow tests |
| 5. Calendars and feed status in Settings | `calendars-model.js`, `calendars-card.js` | `calendars-model.test.js`, canary link never stored |
| 6. P1 nits | `gallery-viewer.js`, `rooms.js`, `frame-art-model.js` | `gallery-viewer.test.js`, `frame-art-model.test.js` |
| 7. Wiring, docs, screenshots | `rooms.js`, `AGENTS.md` | `page-imports`, wiring tests, panel untouched |

Rules mirrored from the hub (`framecontrol.py`): schedule at most 14, one overlap check per day with midnight spill,
alternation 5 to 240 step 5 and not under the gap, gap 5 to 60 step 5 default 5. Hub sentences are shown as written.
The feed status route ships in PR #230; a 404 or a malformed reply reads as "not set up".
