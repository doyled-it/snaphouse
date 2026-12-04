# Frame boards and per-frame gallery: design

Status: draft for owner approval (gate D). Date: 2026-11-30.

Labels: **Owner** marks a decision the owner made. **Proposed** marks a choice level 1 made and
the owner approved as part of the whole. **Builder's call** marks what the builder settles.

## Intent

The house has two e-ink frames (Bedroom on host `nightstand`, Office on host `office`), each an
Inky Impression 7.3" Spectra 6. Today they rotate art and can show weather, now playing and a
ballgame. The owner works at the Office desk most weekdays, runs personal Claude Code projects
and 3D prints, and wants the frame to become a glanceable status board at those times: a board
built from blocks they choose, shown when they choose, without the frame flashing all day.

Separately (roadmap `per-frame-gallery`), each frame should rotate its own art folders, and the
Gallery should show what each frame has up now. Both parts decide what a frame shows, so they are
designed together.

## How it works today

- nightstand `app.py` `run_once` runs every 10 s: it reads the hub's `art-control.json` and
  `frame-control.json`, `rules.decide` picks a screen (priority `morning, music, game, art`; a
  pin overrides, a live game still wins), `should_push` compares a redraw key, then it renders
  with PIL (`screens/*.py`, bundled Inter fonts, snapped to six colors) and pushes.
- Every push is a full refresh: about 25 s measured, visible flashing. The panel has no partial
  refresh, and black and white is no faster (owner asked twice; it is a property of the panel).
- `frame-control.json` has shared settings (now-playing kinds, quiet hours, morning weather,
  location) and per-frame `{quiet_hours, pin}`. `art-control.json` has shared `rotate_minutes`,
  `folders_enabled`, `min_aspect` and one targeted command.
- Quiet hours (default 22:00 to 06:00, per frame) hold all non-game redraws.
- The frame fetches weather itself (Open-Meteo, about every 30 min).
- The hub publishes `homebody.json` (presence, thermostat, garage, litter), `now-playing.json`
  and `house-status.json`. There is no calendar anywhere.
- The owner's `gantry` app on the Mac mini (core on `127.0.0.1:7420`, token auth) tracks 3D
  printer jobs and Claude Code usage limits.

## Goals

1. **Boards (Owner).** A board fills the whole frame and is made of blocks placed in a fixed
   layout. The owner picks a layout, then a block per slot.
2. **Blocks (Owner):** time and date; weather; temperature (indoor from the thermostat, outdoor
   from the weather); calendar (Google plus Proton); garage; litter box; 3D printer; Claude Code
   (5-hour and weekly limits, percent used and when each resets, **Owner**).
3. **Schedule (Proposed, approved).** Each frame has a list of entries: board, days of week, time
   window. Outside every window the frame shows art as today. An entry may alternate with art
   (for example 20 min board, 20 min art). The existing pin can hold a board.
4. **Few redraws (Owner: careful with updates).** A board redraws only when something it shows
   changes meaningfully, never more often than a minimum gap the owner sets (default 5 min).
   Two urgent events may break the gap: the garage opening and a print failing (**Proposed**).
   Quiet hours still hold.
5. **Honest time (Proposed).** The time block shows the date and "as of 9:40" (the render time),
   never a clock face that looks live.
6. **Per-frame gallery (roadmap).** Each frame has its own enabled folders and rotation interval.
   The Gallery home shows what each frame shows now; folders open into their contents.
7. Editing happens on the house page (phone and desktop) and the panel: boards, layouts, slots,
   schedule, gap. A "Show on <frame> now" button pushes a board once so the owner sees the real
   result.

## Non-goals

- Partial or fast refresh tricks, or a black-and-white mode. The panel cannot do it.
- A free-form grid editor or auto-arrange (owner chose fixed layouts).
- Now playing as a board block (it changes too often; the existing now-playing screen stays as is).
- New hardware.
- Writing to any calendar, the printer or gantry. Boards are read-only.
- Calendars other than Google and Proton in the first cut (the ICS reader would take any ICS link,
  but only these two are tested and documented).

## Anti-goals

- A frame that flashes noticeably more than today when no board is scheduled.
- A board showing stale data as if it were current. Each block shows its own staleness when its
  source is older than its limit (for example "printer: no data since 9:12").
- Calendar links, gantry tokens, event titles or printer job names reaching the repo, logs, or any
  request from outside the house. Calendar event titles are personal data.
- The Mac opening a new inbound port.
- One failing source (calendar down, Mac asleep) blanking or delaying the whole board.

## Constraints

- Public repos (snaphouse, nightstand): no names, emails, calendar links, tokens, IPs or serials in
  code, tests, fixtures or docs. Fixtures use invented values.
- Secrets live on the hub only: calendar ICS links (they act as passwords; Proton's carries a
  key) and the shared secret the Mac uses to post gantry data.
- Board data with event titles is served to the house only. nginx refuses it for tunnel requests
  (`X-Snaphouse-Origin` rule, as `/api/homebody/` does). The frames are on the LAN.
- Hub outbound: the two calendar hosts (`calendar.google.com`, `calendar.proton.me`) are added to
  snaphouse AGENTS.md's outbound list.
- No em dashes in code, comments, UI copy, docs or commits.

## Approaches

- **A. Frames draw the board (Owner chose).** The hub gathers block values into one document per
  frame; each frame renders the board with its existing screen system (PIL, palette, fonts,
  golden-image tests) and decides when to redraw. Fits the frame's "one module plus one rule"
  pattern; the editor preview is a close HTML copy plus "Show now".
- **B. Hub draws the image.** Exact preview and one renderer, but it moves drawing out of the
  frames and splits redraw logic between hub and frame. Rejected.
- **C. Render an HTML page headless to an image.** Needs a browser on the hub. Dropped as too heavy.

## Design

### 1. Board configuration (hub)

- Stored by the hub in its private artadmin state next to `frame-control.json`, and published to
  the frames inside `frame-control.json` (new keys `boards` and per-frame `schedule`, `gap_minutes`)
  so the frames keep one control document. **Builder's call:** exact field names, kept in the
  cross-repo contract.
- A board: `{id, name, layout, slots: [block or null]}`.
- **Layouts (Proposed):** a small fixed set, for example `one-big-four` (1 large plus 4 small),
  `six` (2 by 3 equal), `two-wide-four` (2 wide rows plus 4 small), `focus` (1 large plus a footer
  strip). **Builder's call:** the exact set (3 to 5), sized for 800 by 480 and legible from a desk.
- Each block type declares which slot sizes it fits (calendar needs large or wide; garage fits small).
  The editor only offers blocks that fit a slot.
- Schedule entry: `{board, days: [mon..sun], start, end, alternate_art_minutes: null | n}`. Entries
  on one frame must not overlap; the editor refuses an overlap.
- `gap_minutes` per frame, 5 to 60, default 5.
- Pin: the existing per-frame pin may name a board. A pinned board still obeys the gap.

### 2. Board data (hub)

A new hub service (`snaphouse-boards`, **Builder's call** on name) builds `board-data.json`: the
current display values for every block type in use, each with `as_of` and `stale_after`. Sources:

| Block | Source | Refresh |
|---|---|---|
| Time | the frame's clock at render | n/a |
| Weather, outdoor temp | the frame's existing Open-Meteo fetch | as today |
| Indoor temp | `homebody.json` thermostat | on change |
| Garage | `homebody.json` garage | on change |
| Litter | `homebody.json` litter | on change |
| Calendar | ICS links on the hub, merged | every 5 min |
| Printer | read-only Bambu reader on the hub (amendment 9) | on report, republished on change |
| Claude | posted by the Mac | about every 2 min |

- **Calendar:** the hub fetches each ICS link, expands recurring events for today and tomorrow, and
  publishes the next few events (start, end, title, all-day flag, which calendar). Titles are kept
  as text for the frame; nothing is logged. Times in the house time zone.
- **Mac feed (Proposed, amended by item 9):** a small launchd job on the Mac mini reads gantry's API with a read-only
  gantry token and posts `{claude: {...}}` (the printer moved to the hub, item 9) to the hub at
  `POST /api/boards/feed`, authenticated by a shared secret, home origin only. No inbound port on
  the Mac. If posts stop, the Claude block goes stale, nothing else.
  - Printer (superseded by item 9, now read on the hub): state (idle, printing, paused, failed, finished), percent, time left, job name.
  - Claude: 5-hour and weekly percent used, each reset time.
  - **Builder's call:** whether the job lives in this repo (like the star-song Mac command) or in
    gantry; it must not change gantry's behavior. Check which gantry actions expose the data.
- `board-data.json` is served on the LAN only (nginx origin rule) and is the only thing the frames
  read for blocks. Weather stays fetched by the frame.

### 3. Rendering and redraw rules (nightstand)

- A new `board` screen renders a board from the layout, slot list and block values, with one
  module per block type. Large text, high contrast, six colors only. Golden-image tests per layout
  and per block, using invented data.
- `rules.decide` gains the schedule: inside a window the board is the screen (with art alternation
  if set); a live game keeps priority as today (**Proposed**; the owner can say otherwise at gate U).
- **Redraw key:** each block reduces its value to a "shown value" that changes only when the change
  matters: calendar (the set of visible events, or the next event starting within 10 min), garage
  (open or closed), litter (state word, drawer in 10 percent steps), printer (state, percent in 10
  percent steps, time left in 15 min steps), Claude (each limit at its exact whole percent, reset
  time; owner decision 2026-12-04. A percent move within one color band waits until 15 minutes have
  passed since the frame's last push (or the gap, if longer) and rides along with any other redraw;
  band crossings, new reset times and data changes are not held),
  weather (existing bucket), indoor temp (whole degrees). **Builder's call:** exact steps.
- The frame pushes when the key changes and at least `gap_minutes` have passed since its last push,
  or immediately for the two urgent events. Window start and end always push (once the gap allows).
- A staleness change (a source going stale or coming back) counts as a shown-value change.

### 4. Per-frame gallery

- `art-control.json` moves `rotate_minutes` and `folders_enabled` to per-frame values, with the
  current shared values as each frame's starting point (a migration, no change in behavior on day
  one). `min_aspect` stays shared. Older frames keep reading the shared keys until updated
  (**Builder's call** on the compatibility window).
- The Gallery home shows each frame's current piece (from the hub's `/frames/<id>/` mirror) and
  its enabled folders; tapping a folder opens its contents. Per-frame folder and interval settings
  live in the Frame tab settings.

### 5. Page and panel

- Frame tab gains a **Boards** section: board list, new or edit board (layout picker, slot pickers
  with a close HTML preview at frame proportions), per-frame schedule list, gap setting, "Show on
  <frame> now".
- Settings gains **Calendars**: add a Google or Proton ICS link (stored on the hub, never shown
  again in full, only "Google, added 30 Nov"), remove. Adding is home Wi-Fi only.
- Settings shows the Mac feed status ("Printer and Claude data: last update 2 min ago").
- **Gate U:** a throwaway mockup of the Boards editor (phone, desktop, panel) and rendered sample
  boards at 800 by 480 before page or screen code.

## Security review items

- ICS links and the feed secret are stored root or service-user only, mode 0600, never logged,
  never returned by any API after saving.
- `board-data.json` and calendar settings refused from the tunnel; the feed endpoint refuses the
  tunnel and checks the secret in constant time; feed bodies are size-capped and schema-checked.
- Event titles and job names never logged on the hub or the frames.
- The gantry token used by the Mac job is read-only: an addon token with scope `usage:read` only
  (gantry `usage.limits`); `printer:read` is not needed (item 9).
- The Bambu LAN access code and serial are secrets: hub only, 0600, never logged, never in the repo,
  entered by the owner through a hidden-prompt launcher. The hub only subscribes to the printer's
  report topic and never publishes a command.

## Owner hands-on steps

1. Copy the Google calendar's "Secret address in iCal format" and Proton's "Share via link" (full
   view) link, and paste each into Settings, Calendars, on home Wi-Fi.
2. Approve the Mac job install (one command, run in an Orca terminal next to the session).
3. Build the first board and schedule at gate G.

## Settled after the builder check

Level 1's calls (marked so the owner can check them at approval):

1. **"All eight" means across the owner's boards**, not on one board. Layouts hold 4 to 8 slots;
   at least one dense layout (for example 1 large plus 6 small) lets a desk board carry most blocks.
   Outdoor temperature is part of the weather block; the temperature block is indoor.
2. **Inside a board window the board outranks the morning screen and now playing.** The owner
   scheduled it on purpose. A live game still wins, as today. Outside windows nothing changes.
3. **Gap, alternation and Show now.** The art alternation interval may not be shorter than the gap
   (the editor refuses it). "Show on <frame> now" is an explicit command: it bypasses the gap and
   quiet hours (as commands do today), uses the existing targeted command in `art-control.json`
   (new action `show_board`), and holds the board for 10 minutes, then the schedule resumes.
4. **Blocks take a few options.** Calendar: which of the linked calendars to show (default all,
   merged) and how many events fit (set by slot size). Printer: one named printer, or "whichever is
   printing" (default). Options live in the slot entry: `{block, options}`.
5. **Urgent means within about 3 minutes.** The Mac posts every 2 minutes; the hub republishes on
   each post and on every `homebody.json` change; the frame reads `board-data.json` every 30 s
   while a board is up. No push channel.
6. **The panel gets a subset:** choose a board to pin, Unpin and Show now. Building boards,
   schedules and the gap happen on the phone and desktop.
7. **Weather:** while any board with a weather block is scheduled on a frame, that frame fetches
   weather as the morning screen does, using the shared weather city. Weather staleness is judged on
   the frame.
8. **Plan order:** the plan may cover every PR, but page and screen code start only after gate U;
   the per-frame gallery hub and frame parts may start first.

9. **Printer source (Owner, 2026-11-30, amends the design).** The printer is a Bambu Lab and the
   block is live from day one: state, percent, time left, and the print-failed urgent event.
   Gantry has no live printer state (its jobs are slice jobs, `prints.list` is history), so the
   printer is read on the HUB by a read-only Bambu reader (the printer is on the LAN; no Mac
   involvement for printer data). The Mac feed carries Claude usage only. Subscribe only, never
   publish. The printer host rule goes in snaphouse AGENTS.md outbound (LAN, named only in local
   config). The access path (local MQTT or other) is settled in the H3 research below the owner's
   approval; the printer is not touched by the build.

10. **Refresh (Owner, 2026-11-30, supersedes the gap and redraw key parts of section 3).** Measured on
    the Office frame, a full redraw takes 30.5 s at NORMAL speed and a partial one takes as long, but
    only its region changes. So a tile redraws by partial refresh at NORMAL speed when that one
    block's shown value changes. The whole board redraws at window start and every 3 hours to clear
    ghosting. The default gap is 5 minutes per redraw, tile or full (range 5 to 60 step 5; stored
    values are kept). The time block's shown value changes every 15 minutes. When several tiles
    changed in one pass, one partial window covers them when its bounding box is at most 50 percent
    of the screen, else the frame does a full redraw. A calendar's color comes from its ICS
    (`X-APPLE-CALENDAR-COLOR` or RFC 7986 `COLOR`), with an owner override in the Calendars
    settings. The Claude tile is an orange-like red and yellow dither.

11. **Clock format (Owner, 2026-12-02).** Boards show times in 12 hour form with am/pm everywhere: the
    time block (`6:45 PM`), calendar rows (`1:30 PM`), the all-day strip and the stale strip
    (`no data since 9:12 AM`). Narrow tiles may draw a smaller AM/PM beside the digits, but a time is
    never truncated or left without am/pm. This supersedes the 24 hour calendar times chosen during
    the N3 review and the bare `6:45` of the first time block. The shown values are unchanged (the
    time block still changes every 15 minutes); only the rendering changes.
12. **A stale block keeps its last value (Owner, 2026-12-02, confirms gate U).** A stale tile draws
    its last value, frozen at the time of the last good data, under a yellow strip reading
    `<Block>: no data since <time>`; a block with no data at all reads "No data". Calendar with no
    calendars linked reads "No calendars yet" (live, not stale).

**LAN access (Owner, 2026-11-30):** home Wi-Fi access to `board-data.json` is fine, the same rule as
`homebody.json`; only the tunnel is refused. No per-frame key.

## Left to the builder

PR split and order (suggested: per-frame gallery first; then hub board config and data with the
calendar; then the nightstand board screen; then the Mac feed; then the page editor), field
names, layout set, exact redraw steps, block visual design within gate U, service names, ICS
parsing library (stdlib or a small reviewed dependency), and the compatibility window for older
frames.

## Done when

- The owner has a scheduled board on the Office frame showing all eight block types with real
  data, redrawing no more often than the gap except for the two urgent events.
- Each frame rotates its own folders; the Gallery home shows both frames' current pieces.
- Outside board windows, each frame behaves as today.
- Security review items pass; no personal data in either repo.
