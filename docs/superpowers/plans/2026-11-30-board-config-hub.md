# Board configuration (hub, no page): plan

Spec: `docs/superpowers/specs/2026-11-30-frame-boards-design.md` (section 1 and "Settled after
the builder check"). Scope: config only. Nothing renders and there is no data source.

1. `lib/snaphouse/boardspec.py` (pure): `LAYOUTS`, `BLOCKS`, `BLOCK_FITS`, option and board
   validators, `canonical_table()`. Test: `tests/python/test_boardspec.py` plus the golden
   `tests/python/fixtures/boardspec-table.json` that nightstand byte-copies.
2. `framecontrol.py`: `boards` (cap 12), per-frame `schedule` (cap 14) and `gap_minutes`;
   overlap and alternation rules; published in `document()`; old state loads. Pin `board`.
3. `artlib.Library.command`: action `show_board` with `board` and a hub-set `hold_until`
   (issue time plus 10 minutes); `board` and `hold_until` null for other actions.
4. `artadmin.py`: routes `/api/frame/boards/save`, `/api/frame/boards/delete`,
   `/api/frame/schedule`; `/api/frame/pin` takes `board`; `/api/art/command` takes `show_board`.
5. Contract docs (`docs/cross-repo-features.md`) and the AGENTS.md section "Boards (hub config)".

Each step is TDD: failing test, minimal code, passing test. Full suite once before the PR.
