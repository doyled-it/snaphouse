# Board data service and calendar reader (H3) plan

Spec: `docs/superpowers/specs/2026-11-30-frame-boards-design.md` (section 2, security items, Settled).
One PR, no page and no frame code. Each task is test first.

1. Gap default 5 (`boardspec.GAP_DEFAULT`), contract text, tests, the boardspec fixture.
2. `icscal.py`: parser (unfold, DTSTART/DTEND/DURATION, TZID, all-day, RRULE, EXDATE, RECURRENCE-ID,
   color), caps, never raises; then the host allowlist and redirect-checked fetch.
3. `boarddata.py`: one builder function per block, atomic writer, unchanged-document rule.
4. `boards.py`: calendar store (0600/0700), staleness and backoff, loopback API with the home
   origin rule, worker loop.
5. Role `hub_boards`, `boards_port`, nginx (origin rule, `/board-data.json`), unit, verify check,
   role tests and the `homebody_bootstrap` pairing test.
6. Docs: design item 10, contract, AGENTS.md (outbound and the service section).
