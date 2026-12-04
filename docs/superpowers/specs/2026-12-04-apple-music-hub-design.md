# Apple Music from the house page: design

Status: approved by the owner, 2026-12-04. Roadmap item `apple-music-hub`.

## Intent

Anyone in the house can play music from the owner's Apple Music library on the house speakers, from the
house page in any browser (phones, the wall panel), with no phone involved. Today music reaches the
house only from someone's phone over Bluetooth or AirPlay, and the page can only control a phone's
Bluetooth playback. This feature also becomes the engine the later `wake-up` and `arrive-leave`
routines use to start music on their own.

## Goals

- Find music three ways: search by name (albums, artists, playlists); "Recent and favorites" up front
  (recently played albums, recently added albums, pinned playlists); a playlists list.
- Open an album or playlist and start it from the top, shuffled, or from a chosen track.
- Control while playing: back, play/pause, skip, shuffle, repeat, and "Play next" (queue an album or
  playlist after the current one), with an "Up next" line on the now-playing card.
- When the Mac is the source, the existing now-playing card's buttons control it (today an AirPlay
  source shows "Control from the phone").
- Works for anyone on the home network with no sign-in, like the rest of the house page.
- When the Mac cannot be reached, the page says so plainly instead of failing quietly.

## Non-goals

- The full Apple Music catalog (only what is in the owner's library, including Apple Music albums added
  to it). Catalog search would need a MusicKit key and is a separate item (`star-song` owns that key).
- Per-person libraries or accounts.
- Listening history and recaps (that is `listening-history`, next on the roadmap).
- Choosing rooms from the music screen: the existing room controls on Listen decide where it plays.

## Anti-goals (would make it a failure even if it works)

- Opening a listening port on the Mac mini, which is also the owner's work machine.
- Browsing that is slow or empty because the Mac is off, busy or unreachable.
- Exposing library control through the internet tunnel to people outside the house.
- Any Apple ID credential, token or personal data leaving the Mac other than the library index and
  cover thumbnails the page needs.

## Decisions (owner, 2026-12-04)

1. Who: anyone in the house; the Mac mini's Music app belongs to the house (the owner never plays
   music at the desk), so the helper may take it over whenever someone presses Play.
2. Finding: search, Recent and favorites, Playlists list.
3. Controls: shuffle and repeat, Play next / queue, pick a track, plus back, play/pause, skip.
4. Placement: Direction A. Music lives inside the Listen tab, under the rooms and now-playing card; no
   new tab. The wall panel shows it from its existing Music rail. The approved mockup is kept outside
   the repo; the plan carries what the builder needs from it.
5. Connection: the Mac calls the hub (approach 1 below).
6. Sleep: no wake. The Mac mini is kept awake, so there is no Wake-on-LAN. An unreachable Mac shows a
   clear message on the page.
7. A phone already playing: Play asks first ("A phone is playing. Play from the Mac instead?" with
   Play / Cancel); nobody is cut off by accident.
8. Wall panel: browse only (Recent and favorites, Playlists, album pages) with a line saying search is
   on your phone. No on-screen keyboard.
9. Every room off: Play turns on the living room and says so; otherwise rooms are left alone.

## Calls made by level 1 (the owner can overrule while reading)

- Card metadata: the hub's existing AirPlay metadata stays the source of title, artist, album, cover,
  position and play history. The helper adds only what AirPlay lacks (that the Mac is the source, so
  controls show; shuffle, repeat, Up next). The source is "Mac" while the helper reports playing and the
  House stream's active input is AirPlay.
- Tunnel: nothing. Every music route, reads included, is `home` only, like the boards service; the
  library index is personal data.
- Routines: no machine-callable interface for `wake-up` and `arrive-leave` in this item. Keep the command
  path reusable; the wake-up design defines its contract.
- Spike gate: if the spike shows the helper cannot tell when an album or playlist ends (so it cannot start
  the next queued item), stop and bring it back to the owner with what failed before cutting Play next.
- Spike gate: Music has no album object, so playing an album as a unit may need a playlist. If the spike
  shows an album cannot be started and kept in album order without adding a playlist to the library, stop
  and bring the choice back to the owner (a single helper-owned playlist, or one track at a time with a gap
  between tracks) before building it.

## Approaches considered

1. **The Mac calls the hub (chosen).** A helper on the Mac keeps an outbound connection to the hub,
   uploads a library index and cover thumbnails, reports player state, and receives commands. Nothing
   listens on the Mac. Browsing and search are served from the hub's copy, so they are fast and work
   while the Mac is off or busy; only playback needs the helper connected. Same trust pattern as the Claude usage
   feed (a shared secret known only to the hub and the Mac). Cost: a command channel on the hub.
2. **The hub calls the Mac.** A small web service on the Mac; the hub proxies page requests to it.
   Simpler, but opens a port on the work machine and browsing dies when the Mac is unreachable. Rejected by
   the owner.
3. **The page calls the Mac directly.** Every client would need the Mac's address, CORS and the tunnel
   break it. Rejected.

## How it works

**Mac helper** (new, in snaphouse `tools/`, installed like `tools/mac-feed`: a launchd agent in the
owner's login session, private config, install and uninstall scripts). Identity (owner, 2026-12-04): the
launchd program is a small signed Swift binary with its own bundle id, because macOS grants the Media
Library and Automation permissions to the process that holds an `NSAppleMusicUsageDescription`, and a
process launched under Orca or a bare `python3` is refused. The binary does only what needs that identity
(read the library, run Music scripts) and spawns the stdlib Python helper as its child, which holds the
rest (hub protocol, queue, diffing) and talks to it over a pipe, so the logic stays testable in CI.)

- Library index: read with Apple's read-only iTunesLibrary framework (fast), not AppleScript (slow on
  large libraries). Albums, artists, playlists (user playlists only, no smart system lists unless
  useful), tracks per album and playlist, date added, last played, persistent IDs. Covers as small
  thumbnails. Upload in full on first run, then only changes. The hub stores it.
- Control: AppleScript/JXA against Music: play an album or playlist (from the top, shuffled, or from a
  track), pause, play, next, previous, shuffle, repeat, and set the AirPlay output to the hub's "House"
  receiver only.
- Play next: Music's own Up Next is not scriptable, and the helper adds no playlist to the owner's
  library (owner decision, 2026-12-04). The helper keeps the queue itself, in memory and on the Mac's
  disk, and starts the next queued album or playlist when the current one ends. A short gap between items
  is accepted. The card's "Up next" line comes from the helper's queue.
- State: report now playing (track, album, artist, position, shuffle, repeat, up next) to the hub on
  change. The track title and cover also arrive through the hub's existing AirPlay metadata path; the
  card should not show two disagreeing sources.

**Hub** (snaphouse):

- A feed-style secret for the music helper (separate from the Claude feed secret), set up and rotated
  with the `snaphouse` CLI like `feed setup` / `feed rotate`.
- Endpoints for the helper: upload index and covers, report state, receive commands (long poll or
  websocket; builder's choice).
- Endpoints for the page: search, recent and favorites, playlists, album and playlist detail, covers,
  and commands. Commands are allowed only from `home` (the LAN); the tunnel gets read-only or nothing,
  following the existing `home` / `tunnel` rule in `docs/cross-repo-features.md`.
- Unreachable Mac: there is no wake. When a command arrives and the helper is not connected (or stops
  answering), the hub refuses it at once and the page shows a clear message ("The Mac is not
  responding" style). Nothing is queued for later, so a command never plays minutes after it was pressed.
- Pinned playlists (favorites) are a house setting stored on the hub, edited in Settings.

**Page** (snaphouse `roles/room_picker/files/site/`): the Listen tab gains the music section per the
mockup (search, Recent and favorites, Playlists, album page, Play next), and the now-playing card gains
real controls plus shuffle, repeat and Up next when the source is the Mac. The wall panel layout follows
the mockup's panel frame.

## Constraints

- Mac mini (Apple silicon, macOS 26) must be logged in; Music signed in with Sync Library on.
- macOS will ask once for Automation permission (helper controlling Music); the installer must make
  that prompt appear while the owner is at the Mac.
- The Mac mini is kept awake by the owner's setup; the feature does not wake it and does not need its
  hardware address.
- No new outbound access from the hub: the Mac posts to the hub.
- The hub is a small x86 board; index size and search must stay cheap (a few thousand albums).
- No em dashes in UI copy or docs. Icons from the page's existing icon set.

## Left to the builder

- Transport for commands (long poll or websocket), index format and storage on the hub, cover sizes.
- Exact handling of the AirPlay output when Music already plays elsewhere.
- How pinned playlists are chosen in Settings.
- Timeouts, retry and the exact wording of the unreachable-Mac and error messages (owner sees them in review).

## First step

A spike on the Mac before the plan is final: confirm iTunesLibrary reads the library (including added
Apple Music albums), that AppleScript can start an album from a track, set shuffle and repeat, select
only the "House" AirPlay device, and detect the end of an album or playlist so the helper can start the next queued item. Results go into
the plan.
