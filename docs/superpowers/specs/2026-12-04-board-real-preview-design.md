# Board real preview: design

Date: 2026-12-04. Status: approved. Epic `frame`, item `board-real-preview`.
Builds on `2026-11-30-frame-boards-design.md` (settled item "preview is a close HTML copy",
which this replaces) and on the investigation in the frame-boards notes (`preview-plan.md`,
approach 1, approved by the owner on 2026-12-04).

## Problem

The Edit board preview is a hand-drawn stand-in (`board-preview-model.js`,
`board-preview.js`) fed invented values. After the first real board the owner said it
"doesn't look right": 24 hour times, clipped "9:40" and "41°", sample events. The Frame
page's "what's showing" preview is the real `frame.png`, so it looks right. A second
JS port of the PIL layout would drift again, so the fix is to show the real render.

## Goal

The editor preview is the real render of the board being edited, drawn by the frame's own
renderer from the hub's live data, with the tapped slot outlined on top. Nothing in it is
invented. The wall panel never edits boards, so it is out of scope.

## Approach

The hub renders the draft. A new loopback service draws it with a pinned copy of
nightstand's render library and the hub's own `board-data.json`, and returns a PNG. The
page shows the PNG in an `<img>` and draws the slot outline in CSS. The frames are not
involved: a draft never reaches a panel, and no frame loop changes.

Rejected (see the plan): render on the frame (5 to 15 s per change, new frame loop path,
risks disturbing the panel); pre-rendered tiles composed in the page (about 40 images, wrong
dither phase at the seams, still needs a rerender for options).

## Where the renderer comes from, with no version skew

Three pieces, each with one owner.

1. **One entry point in nightstand.** `nightstand.preview.render_preview(draft, board_data,
   forecast, now, tz)` is pure: no config file, no disk, no network. It reuses the frame's
   own functions, not copies: `boards.shown.shown_value` for each slot, `screens.board.render_board`
   for the image, `palette.simulate_panel` for the muted look. To make that true the view-building
   loop in `app._board_views` (the part that does not need `previous`) moves into
   `nightstand/boards/views.py` and `app.py` calls it. This is a behavior-preserving move,
   pinned by a test that the preview and the frame's own path give identical pixels for the same
   inputs. It also exposes `forecast_url(latitude, longitude, timezone)` so the Open-Meteo query
   string lives in one place, and `render_revision()`, a SHA-256 over the render-relevant
   source files and fonts.
2. **A pin in snaphouse.** `pyproject.toml` gains `nightstand @ git+https://github.com/doyled-it/nightstand@<sha>`
   in the `hub` extra, so only the hub installs it (the Pis never do, `test_venv_extras.py`
   extends to pin this) and `uv.lock` holds the commit and hash. Bumping the renderer is
   `uv lock --upgrade-package nightstand`. The repo is public and the hub already reaches
   GitHub, so there is no credential and no new egress for the install. The fonts ship in the
   wheel (`force-include` in nightstand's `pyproject.toml`), so the hub draws with the same
   Inter files the frames do.
3. **Drift is caught three ways.**
   - A byte-copied contract fixture, the repo's usual pattern: nightstand's
     `tests/fixtures/preview-contract/` (a draft, a `board-data.json`, a forecast, a clock, and the
     expected PNG) is copied to snaphouse's `tests/python/fixtures/board-preview/`. Both repos
     render it with their own test and compare with the existing area-based tolerance. A pin bump
     that changes the look fails the hub test until the copy is refreshed.
   - A rule in both `AGENTS.md` files: a nightstand PR that changes a golden image gets a
     paired snaphouse PR that bumps the pin and refreshes the fixture copy.
   - A scheduled CI job in snaphouse (`tools/check-render-pin.py`, weekly and on demand, not a
     required check) compares `render_revision()` at the pinned commit with nightstand `main`. A
     pin behind only on non-render files passes; one behind on render files turns the job red. It
     does not run in the hub's verify, because a verify failure rolls the hub back.

The response carries the pinned short commit so a screenshot says which renderer drew it.

## The service

`snaphouse-board-preview`, a new loopback HTTP service on `board_preview_port` (pinned in
`vars/all.yml`, shared by the unit and nginx), code in `lib/snaphouse/boardpreview.py`, role
`hub_boards` (hub only, same test that a host with it also has `homebody_bootstrap` and `web`).
It is separate from `snaphouse-boards` so a render never competes with calendar fetching or
the printer reader, and so the Pillow import stays out of the process that holds the secrets.

- **Account and rights.** Its own system user `boardpreview` with no home. It cannot enter
  `/var/lib/snaphouse/boards` (0700, the calendar links and printer secrets). It reads two
  world-readable files: `/var/lib/snaphouse/public/boards/board-data.json` and the published
  `frame-control.json` (for the weather city). It has no `ReadWritePaths` at all and writes
  nothing to disk. systemd hardening matches `snaphouse-boards`, plus `MemoryMax=256M` and
  `CPUQuota=50%`.
- **Endpoint.** `POST /api/board-preview`, `X-Snaphouse: 1`, JSON body, `image/png` reply.
  nginx: exact-match location, `X-Snaphouse-Origin $snaphouse_origin` always overwritten,
  `client_max_body_size 4k`, `proxy_read_timeout 10s`. The origin-map test that covers the other boards locations is extended to this one.
- **Origin rule: home only.** The reply image carries calendar titles and the garage and
  printer state, which is exactly what `board-data.json` refuses to send to the tunnel. So a
  tunnel request, or a missing header, is a 403 with "Live preview only works on the home Wi-Fi."
  and the page shows the sample stand-in instead (see Editor).
- **Request.** `{"layout": "<layout>", "slots": [{"block": "<block>", "options": {...}} | null, ...]}`.
  It is validated by a draft form of `boardspec.validate_board` (same layout, fit and option rules,
  no name or id), so a hostile or malformed draft is a 400 with the hub's own sentence and costs no
  render.
- **Reply.** 200 `image/png` (palette mode, about 10 to 30 KB), `Cache-Control: no-store`, and an
  `X-Board-Preview` header of ASCII JSON: `{"renderer": "<short sha>", "at": "<iso>", "slots":
  ["live" | "stale" | "none", ...]}`. The page uses `slots` to say, for example, "Weather has no
  data right now." under the picture. Errors are JSON `{"error": "<sentence>"}`.

### Limits and abuse caps

| What | Cap |
|---|---|
| Body | 4 KB, `Content-Length` required, whole body within 5 s, repeated JSON keys refused |
| Draft | at most 8 slots, option values only what `validate_options` accepts, JSON depth under 6 |
| Concurrency | one render at a time; a second waits at most 2 s, then 503 "Busy. Try again in a moment." |
| Rate | a global token bucket of 6 renders a second with a burst of 12, then 429 (the page debounces to about 3 a second) |
| Cache | the last 32 images keyed by a hash of (canonical draft, data version, 15 minute clock bucket); a hit costs no render |
| Work per render | fixed 800x480 canvas, fixed fonts; `render_board` never raises (a failing tile draws its stale look) |
| Logs | counts, status classes and elapsed time only. Never a board name, option, event title or value |
| Render time | target under 500 ms on the hub (about 150 ms measured on a Mac); measured on the real hub before release, and the caps above are tuned from it |

## Data used for each block

The preview shows what the frame would draw right now. Staleness is judged exactly as the frame
does, by the same nightstand code on the same envelopes, so a stale tile looks stale here too.

| Block | Source on the hub |
|---|---|
| time | the render time floored to 15 minutes in the house zone (`/etc/localtime`, as the boards service reads it) |
| calendar, temp (indoor), garage, litter, printer, claude | the block's envelope in `board-data.json`, read from disk per request (an mtime-checked read is enough) |
| weather | an Open-Meteo forecast for the shared `weather_location` in `frame-control.json`, cached in memory for 15 minutes, fetched only when a draft has a weather slot (see Decisions) |

**A block with no data.** The same look as the frame: the tile under a yellow strip reading
"<Block>: stale" over "No data", or its last value frozen with "no data since 9:12". A
calendar with no calendars linked reads "No calendars yet", live. When the weather location is not
set on the hub, the weather tile reads "No data" (the frame may fall back to its own local config,
which the hub cannot see; the reply's `slots` array says `none` and the page explains it). When
`board-data.json` is missing or unreadable every data block draws its no-data look and the status
is 200: an empty house should still show the layout.

## Editor wiring

- `board-preview-live-model.js` (pure, tests in `tests/js/board-preview-live-model.test.js`): the
  request body from a draft, a stable draft key, the states `idle`, `loading` (keeps the last
  image, dimmed), `ready`, `unavailable`, the slot-state sentences from the header, and the rule
  that picks live or stand-in from a status (200 live; 403 tunnel; 404 or network error or 5xx
  stand-in; 429 and 503 retry once after 1 s, then stand-in).
- `board-preview-live.js`: owns the `<img>`, a 300 ms debounce on any draft change, an
  `AbortController` that cancels a stale request, a sequence guard so an old answer never replaces
  a newer one, one blob URL at a time (revoked on replace and on leave), and a 5 s request timeout.
  Injected transport and clock, like `boards-flows.js`.
- **Outline.** An absolutely placed element over the image at the tapped slot's rectangle in
  percent of 800x480 (`board-layouts.js`, already pinned to the hub table). Tapping the image
  hit-tests those rectangles and calls the existing `onPick`, so slot selection behaves as before.
  The outline never enters the image, so the picture is exactly what a frame would draw.
- **Refresh.** The draft change, a layout change and a slot change re-request. While the editor
  shows, the same draft is re-requested every 60 s through `page-timers.js` (so the tile data
  and the 15 minute clock move on, and it sleeps while the tab is hidden). A save or a discard
  does not need a special case.
- **Fallback.** On any "unavailable" state the existing stand-in draws, relabelled
  "Sample preview. Live data is not available right now." (or "Live preview only works on the home
  Wi-Fi." for a 403). The "Preview this state" printer chooser is stand-in only; it is hidden while
  the live image shows, since the live preview uses the printer as it really is.
- **Copy.** Live note: "This is how <frame> will draw it now, with the house's live data."
  UI copy never says hub, API, render, PNG or Pillow. The image has an `alt` that lists the slots
  and their blocks.
- The wall panel does not load any of this (`rooms.js` skips the editor in panel mode already).

## Decisions (approved 2026-12-04)

All five were approved as recommended on 2026-12-04. The owner approved decision 1, the new
outbound access, directly; decisions 2 to 5 were accepted by level 1. The outbound host goes
into the `AGENTS.md` outbound list in the same PR that adds the fetch.

1. **New outbound access: the hub reaches `api.open-meteo.com`** (HTTPS GET, no key, one request
   per 15 minutes at most, only while a draft with a weather slot is being edited, carrying only
   the city-centre coordinates the frames already send to the same host). Recommended: yes. The
   alternative is a Weather tile that always reads "No data" in the preview, which is not the real
   render. The service enforces the host by exact match, https only, no redirects, 5 s deadline,
   64 KB cap, and `AGENTS.md`'s outbound list gains the host.
2. **New hub dependencies.** The `nightstand` git pin brings `httpx` and its small pure-Python
   dependencies into the hub venv (nightstand declares `httpx`; the render path imports it at
   module load). Recommended: accept. No native build, nothing runs from them in the preview
   service. The alternative (making nightstand's `httpx` an extra and changing the frames' installer)
   touches the frames' install path, which is worse.
3. **A behavior-preserving move in the frame's code** (`app._board_views` to `boards/views.py`),
   so the preview calls the frame's own function. Recommended: yes, as its own nightstand PR
   with the equality test, deployed to the frames like any merge. It changes no frame behavior;
   the owner decides whether they want the frames redeployed for it.
4. **Muted panel look** (what "what's showing" shows) rather than the six pure colors.
   Recommended: muted.
5. **Home Wi-Fi only** for the live image (privacy of calendar titles), with the stand-in on the
   tunnel. Recommended: as written; it follows the existing `board-data.json` rule.

## Cross-repo surface

| Slice | Repo | Work |
|---|---|---|
| Entry point, view builder move, `forecast_url`, `render_revision`, contract fixture, tests, AGENTS "Preview entry" | nightstand | PR N: `feat(preview)` |
| Pin, `boardpreview.py`, role tasks, unit, nginx location, port var, `verify.d/board_preview.sh` (unit active and a built-in `--selftest` render, since a loopback request counts as the tunnel), venv-extras test, role test, contract fixture copy, pin-check tool and scheduled job, `cross-repo-features.md` "Board preview", AGENTS outbound list and section | snaphouse | PR H: `feat(boards)` |
| Live preview model, live preview module, editor wiring, outline, stand-in relabel, tests, AGENTS "Boards page" update, screenshots | snaphouse (page) | PR P: `feat(page)` |
| Frames, panel, homebody | none | N/A (the frames run only the frame-side refactor, identical behavior) |

Order: N merges first (H pins its commit), H second, P last. The page falls back to the stand-in
on a 404, so P can merge before the hub is deployed. The hub and the frames are deployed by level
1 on the owner's word; nothing here deploys itself.

## Tests that carry the design

- nightstand: preview equals the frame path for the same inputs, for every block and layout;
  `render_preview` touches no disk or network (both monkeypatched to fail); stale and no-data tiles match the frame's; the contract fixture renders within tolerance.
- hub: the origin and guard rules (tunnel 403, missing header 403, no `X-Snaphouse` 403); the body,
  depth, key and slot caps; the rate bucket and the single-flight 503 with an injected clock; the cache
  key changes when the data or the 15 minute bucket changes and not otherwise; the forecast host
  allowlist and cache with an injected fetcher; a canary title and a canary board name appear in no
  log line; the unit has no `ReadWritePaths`, its own user, and no access to the boards directory; the
  contract fixture renders within tolerance.
- page: debounce, abort, stale-answer drop, blob revoke, fallback mapping, outline rectangles for
  every layout, tap-to-pick hit test, and the 60 s refresh registered with `page-timers.js`.
