# Cross-repo feature guide

A feature in this system usually spans more than one repo. The seam between repos
(the API contract, shared config, deploy wiring, and each repo's docs) is where a
change ships "done" in one repo and never reaches users. This guide is the
checklist to stop that.

## Start here: run your agent from the hub

For cross-repo work, run your coding agent from the hub repo (`snaphouse`) with
the other repos checked out as siblings. If one is missing, clone it:

```
git clone git@github.com:doyled-it/snaphouse.git
git clone git@github.com:doyled-it/nightstand.git
```

## The repos and what they own

- **snaphouse**: whole-house audio and the machines it runs on. Owns the hub
  (`house`: snapserver, AirPlay and Bluetooth inputs, room-picker page, art share),
  the two Pi audio clients, base OS configuration on all three machines, and the first
  bootstrap of every device, including `nightstand`. Exposes snapserver's JSON-RPC and
  HTTP API on the LAN, and the art share.
- **nightstand**: the bedside e-ink frame on the `nightstand` host. Consumes snapserver's API and
  the art share. After its first install (run by the snaphouse bootstrap) it owns
  everything display-specific on that host: SPI/I2C, the `inky` library, its service,
  its self-update timer, and its art sync.

## The seams (where features leak)

- **Now-playing metadata (snaphouse produces, nightstand consumes).** snapserver JSON-RPC
  `Server.GetStatus` on the hub: the active stream's playback status and its metadata
  properties (title, artist, album, art URL when present), plus each client's mute state
  and name, which give "rooms playing". snaphouse must get AirPlay metadata and art, and
  Bluetooth AVRCP metadata, into those stream properties. The cover travels only as an
  `artUrl` (a `/cover/` URL, see below), never as inline `artData`: embedding the image
  bytes bloated the status to megabytes and stalled the audio reader (issue #38).
  nightstand keeps a recorded `Server.GetStatus` response as a test fixture; when the shape
  changes on the snaphouse side, re-record it (the fixture no longer carries `artData`, and
  `artUrl` now points at `/cover/<hash>.jpg`).
- **Now-playing cover art (snaphouse produces, nightstand consumes).** The hub downscales
  the active AirPlay cover to a small JPEG (<=600 px, under 150 KB) and serves it at
  `http://house.local/cover/<hash>.jpg`; the `artUrl` in the now-playing metadata above is
  that URL. This is distinct from the art share below: `/cover/` is the current track's
  cover from snapserver's stream, `/art/` is the images people drop in for the frame. For
  a track that arrives without a cover (Bluetooth, some apps), the hub's now-playing
  service resolves one from public catalogues and serves it under `/cover/lookup/`, with
  history thumbnails kept under `/cover/history/`; see the hub outbound list in the design.
- **Now-playing file (snaphouse produces, nightstand and the room-picker page consume).**
  The hub's `snaphouse-nowplaying` service is the single source of now-playing data: it
  follows the House stream over snapserver's control port and writes `now-playing.json` and
  `play-history.json` into the public web root, served same-origin by nginx. Consumers read
  those files rather than snapserver directly, because the files carry a position anchor
  (snapserver's properties have no timestamp) and a resolved cover for coverless tracks.
  The "Now-playing file" and "Play-history file" contracts below pin their shapes.
- **Art share (snaphouse produces, nightstand consumes).** One folder on the hub,
  `/srv/snaphouse/art`, exposed two ways on the LAN. People drop images in over a writable
  Samba share (`[art]`, one account whose password lives only in the hub's local settings).
  the `nightstand` host reads it over HTTP: nginx serves the same folder read-only at `/art/` with
  `autoindex on; autoindex_format json;`, the "Art listing" contract below. nightstand
  syncs that listing to a local cache on a timer.
- **Art rotation control (snaphouse produces, the room-picker page and nightstand consume).**
  The hub runs the `snaphouse-artadmin` service: a loopback HTTP API nginx proxies at
  `/api/art/` that the room-picker page calls to manage the library (upload, delete to a
  restorable trash, move, folders) and the rotation (interval, which folders rotate, and
  next/previous/show commands). Every write carries the `X-Snaphouse: 1` header a cross-site
  page cannot send, and uploads are capped at 25 MB per file and stripped of all metadata. The
  service publishes two same-origin documents the page and the frame read, `art-index.json`
  (the whole library: folders, pieces, trash, with thumbnails) and `art-control.json` (the
  rotation settings and the last command), rewriting both after every change and on a 60 s
  rescan so edits made over SMB show up too. The "Art index file" and "Art control file"
  contracts below pin their shapes. A rotation command carries an optional `frame`: with a frame
  id it applies only to that frame, with none (the compatible default) to every frame. For the
  frame's sync this supersedes the flat `/art/` listing (nightstand Task 4); the listing stays
  until then.
- **Frame control (snaphouse produces, the room-picker page and nightstand consume).** The
  same `snaphouse-artadmin` service owns the shared frame settings and each frame's own quiet
  hours and pin: which kinds of audio take the now-playing screen, the quiet-hours and
  morning-weather windows (shared), and, per frame, a quiet-hours override and a pin that holds
  that frame on the current art piece, the weather, or now playing. The page sets them over three
  write endpoints behind the same `X-Snaphouse: 1` guard (`/api/frame/settings`, with an optional
  `frame` for the per-frame keys; `/api/frame/pin` and `/api/frame/unpin`, each with a required
  `frame`), and the service publishes one same-origin document, `frame-control.json`, with a
  `frames` map keyed by the inventory frame ids, rewritten after every change and at startup. Each
  frame reads it each cycle and follows its own entry; a missing or malformed document falls back
  to local config and no pin (the page shows the settings as unknown rather than wrong). The
  "Frame control file" contract below pins its shape.
- **Art history (nightstand produces, snaphouse consumes).** Each frame host (one whose
  snaphouse roles include `nightstand_bootstrap`: `nightstand`, `office`) writes an
  art-history file each time it pushes the ART screen to the panel, served by snaphouse's
  nginx at `http://<frame>.local/nightstand/art-history.json` (the "Art history file"
  contract below). The hub's house-status timer fetches every frame's file with the same
  hardening as the status poll and republishes each same-origin per frame at
  `http://house.local/frames/<id>/art-history.json`, so the room-picker page shows what is
  on each frame without the browser resolving the frame's `.local` name. For one release the
  timer also keeps serving the nightstand's copy at the old single path
  `http://house.local/art-history.json`. A change to the file's shape updates the contract
  below and both repos in the same PR set.
- **Frame mirror (nightstand produces, snaphouse consumes).** After each push to the panel a
  frame writes the image it sent, passed through its panel simulation, as `frame.png`
  (800x480 PNG) plus `frame.json` (`{"updated_at", "screen"}`), served by snaphouse's nginx
  at `http://<frame>.local/nightstand/frame.png` and `/frame.json` (the "Frame mirror file"
  contract below). The hub's house-status timer republishes each frame's pair same-origin
  per frame at `http://house.local/frames/<id>/frame.png` and `/frame.json` (into a
  timer-owned subdir of the public root, never chowning the shared root), with the same
  hardening as the art-history poll: a size cap, a PNG-signature or JSON-shape check, an
  atomic write, and the last good copy kept when a fetch fails. For one release the timer
  also keeps serving the nightstand's copy at the old single paths
  `http://house.local/frame.png` and `/frame.json`. A missing file hides that frame's mirror
  on the page.
- **Device ownership on `nightstand`.** snaphouse bootstrap installs the OS base and
  audio, clones nightstand, and runs its installer once. Both repos self-update on their
  own timers. Neither repo's playbook or installer may change files the other owns.
- **Hub address.** nightstand reads the hub address from its local config, defaulting to
  `house.local` (mDNS). The hostname is set in snaphouse.
- **Docs.** Each repo's README and AGENTS.md describe its side of these seams. A change to
  a seam updates this file in the same PR set.

## Pinned contracts

**Machine status file.** Every machine serves `http://<host>.local/status.json`
(nginx, `Access-Control-Allow-Origin: *`). nightstand serves its own at
`http://nightstand.local/nightstand/status.json`. Same schema everywhere:

```json
{
  "host": "office",
  "repo": "snaphouse",
  "commit": "<sha running now>",
  "main_commit": "<sha of origin/main at last check>",
  "last_good": "<sha that last passed verify>",
  "verify": "pass",
  "checked_at": "2026-11-06T21:15:00-08:00"
}
```

`verify` is `"pass"` or `"fail"`. `last_good` may be `""` before a machine's first
successful verify; consumers treat an empty value as "no last-good commit yet". On a
brand-new machine the first apply briefly publishes a provisional document with
`verify: "fail"` and `last_good: ""` before its first real verify result replaces it,
so a freshly bootstrapping host shows as troubled for a few seconds; this is expected
and clears on the first passing verify. A machine
is healthy when `verify == "pass"` and `commit == main_commit`. snaphouse writes `/var/lib/snaphouse/public/status.json`;
nightstand writes `/var/lib/nightstand/public/status.json`, and snaphouse's nginx on
the `nightstand` host serves that directory at `/nightstand/`.

**Art listing.** The hub serves the art folder read-only at `http://house.local/art/`
with nginx `autoindex on; autoindex_format json;`. Each entry is
`{"name": str, "type": "file" | "directory", "mtime": str, "size": int}`. nightstand
mirrors files one level deep and ignores directories. Sidecar captions are files named
`<image file>.txt` (line 1 title, line 2 artist) in the same folder.

**Art history file.** nightstand produces, snaphouse consumes. Each frame host writes
`/var/lib/nightstand/public/art-history.json` atomically (0644) each time the ART screen
is actually pushed to its panel; snaphouse's nginx on that host serves it at
`http://<frame>.local/nightstand/art-history.json`. Shape:

```json
{
  "current": {
    "file": "aic-12345.jpg",
    "title": "A Still Life",
    "artist": "A Painter",
    "source_url": "https://www.artic.edu/artworks/12345",
    "shown_at": "2026-11-06T21:14:00-08:00"
  },
  "history": [ { "...": "Piece" } ]
}
```

`history` is newest first, at most 50 entries, and `current` is also `history[0]`
(`current` is `null` and `history` is `[]` when nothing has been shown). A `Piece` is
`{"file", "title", "artist": str|null, "source_url": str|null, "shown_at": ISO-8601 with
offset, "id": str|null}`. `file` is a bare image file name in the art share (no path
separators). `id` is the piece id relative to the art library root (at most one folder
deep, the same id as in the "Art index file"), added so the room-picker page can delete
the piece by id; it is `null` on older entries written before this field existed, and a
consumer falls back to `file`. `source_url` is an https URL to the museum object page, or
`null`; consumers drop a non-https value. Captions come from the sidecar `<image file>.txt`
files of the "Art listing" contract (line 1 title, line 2 artist, optional line 3 an https
source URL that is ignored unless it parses as https). The hub republishes a validated copy
of each frame's file same-origin per frame at `http://house.local/frames/<id>/art-history.json`
(`<id>` is the frame's inventory key, matching `^[a-z][a-z0-9-]{0,31}$` and validated before
any path is built), keeping only these fields (an `id` that is unsafe, a traversal, more than
one folder deep, prefixed with the reserved `Collection` folder, or whose last segment is not
the entry's `file` becomes `null`), capping history at 50, and keeping the last good copy when
a fetch fails. For one release it also republishes the nightstand's copy at the old single
path `http://house.local/art-history.json`.

**Frame mirror file.** nightstand produces, snaphouse consumes. After each push to the
panel a frame writes the image it sent (passed through its panel simulation) atomically
(0644) as `/var/lib/nightstand/public/frame.png`, an 800x480 PNG, plus
`/var/lib/nightstand/public/frame.json`; snaphouse's nginx on that host serves
them at `http://<frame>.local/nightstand/frame.png` and `/frame.json`. `frame.json`:

```json
{
  "updated_at": "2026-11-09T07:00:00-08:00",
  "screen": "art"
}
```

`updated_at` is an ISO-8601 stamp with offset of when the frame last drew; `screen` names
what is on the panel (`"art"`, `"now_playing"`, or another screen name), a non-empty
string. The hub's house-status timer republishes each frame's pair same-origin per frame at
`http://house.local/frames/<id>/frame.png` and `/frames/<id>/frame.json` (`<id>` validated
as above): the image fetch is capped at 2 MB and the body must start with the PNG signature,
`frame.json` is validated to exactly these two fields, both are written atomically into a
timer-owned subdir of the public root, and the last good copy is kept when a fetch fails or a
body is malformed. For one release it also republishes the nightstand's pair at the old
single paths `http://house.local/frame.png` and `/frame.json`. The room-picker page reads the
same-origin copies and hides a frame's mirror when either is missing.

**Frame change feedback (additive to the Frame mirror file).** `frame.json` may also carry two
optional fields, so the page can show a change in flight:

```json
{
  "updated_at": "2026-11-23T07:00:00-08:00",
  "screen": "art",
  "applied_seq": 12,
  "pending": {"seq": 13, "id": "art/example.jpg", "since": "2026-11-23T07:01:00-08:00",
              "state": "changing", "reason": null}
}
```

`pending` is written by the frame on the cycle it applies a next, previous or show command
addressed to it, before the e-ink push. `seq` is the command's seq, `id` the piece id the
rotation moved to, `since` an ISO stamp. `state` is `changing` (the frame will push this piece
now), `waiting` (the piece is next but the frame is not drawing art now; `reason` is one of
`music`, `game`, `pin`, `settling`, or the generic `screen` for any other scheduled
screen such as the morning weather) or `failed` (the push raised; `reason` null). The frame
clears `pending` on its next mirror write and replaces it when a newer command applies.
`applied_seq` is the seq of the latest command whose piece is on the panel, written on every
mirror write after a command push and absent until the first. Confirmation is by seq only
(`applied_seq >= seq`), never by comparing clocks.

The hub's validator keeps `pending` only when `seq` is a non-negative int, `id` passes the
piece-id check, `since` is a string of at most 40 characters, and `state` and `reason` are from
the lists above; otherwise it drops `pending` alone. `applied_seq` must be a non-negative int or
it is dropped. `POST /api/art/command` already replies `{"command": {"seq", "frame", ...}}`; the
page matches `pending.seq` and `applied_seq` against that seq. While a change is in flight, the
path unit `snaphouse-frame-follow.path` (watching `art-control.json`) starts the one-shot
`snaphouse-frame-follow.service`, which republishes the targeted frame's mirror every 2 s (every
frame when the command's `frame` is null) until `applied_seq` reaches the seq or 90 s pass from
the latest command, fetching `frame.png` only when `updated_at` changes. A frame without these
fields (not yet updated) simply never confirms, and the page ends in its 90 s "did not
confirm" message.

**Now-playing file.** snaphouse produces, nightstand and the room-picker page consume. The
hub's `snaphouse-nowplaying` service writes `/var/lib/snaphouse/public/nowplaying/now-playing.json`
atomically (0644); nginx serves it same-origin at `http://house.local/now-playing.json`. It
is whatever is on the House stream right now, from either input. Shape:

```json
{
  "updated_at": "2026-11-08T21:14:03-08:00",
  "track": {
    "title": "Episode 412: ...",
    "artist": "The Long Version",
    "album": "The Long Version",
    "kind": "long_form",
    "genre": ["Podcast"],
    "source": "bluetooth",
    "status": "playing",
    "duration": 3120.0,
    "position": 1390.0,
    "position_at": "2026-11-08T21:13:58-08:00",
    "started_at": "2026-11-08T20:50:48-08:00",
    "art_url": "/cover/3f2a....jpg",
    "podcast_id": 1200361736,
    "controllable": true
  },
  "resume": null,
  "rooms": ["Bedroom", "Office"]
}
```

`track` is `null` when nothing with a title is on House, and also once a track has been
paused (or the House stream idle) for 10 minutes; before that it stays with
`status: "paused"`. `controllable` (additive, boolean) is true for a Bluetooth track while
the phone's media player is present (the stream's `canControl`), false otherwise; the nightstand
frame ignores it. `resume` (additive, top level) is `null` except in one case: a paused
Bluetooth track whose phone player is still present once the 10 minute hold has passed. Then
`track` is `null` exactly as before (so the frame sees the same document it always did) and
`resume` carries the same shape as `track`, with `status: "paused"`. It clears when the phone's
player goes away, and a newer or resumed track returns to `track`. The nightstand frame ignores
`resume`; the room-picker page shows it as a paused track (the panel offers Play). A hub restart
forgets it. `status` is `"playing"` or `"paused"`; `source` is `"airplay"` or
`"bluetooth"`; `kind` is `"music"` or `"long_form"`. `genre` is a list of strings from
the stream metadata (the hub's additive field), or `null` when unknown; it is additive, and the
nightstand frame uses it with `kind` to derive the now-playing category for the kinds filter (the
room-picker page uses it to route the "Open in" sheet).
`artist`, `album`, `duration`, `position`, `position_at`, and `art_url` may each be `null`. `art_url` is always a
same-origin `/cover/...` path on the hub (or `null`), never an absolute or off-origin URL.
`podcast_id` is the matched show's iTunes `collectionId` (a positive integer), filled in
later like `art_url` once the podcast art lookup lands, or `null` for anything that is not a
matched podcast; it is additive and the nightstand frame ignores it (the room-picker page
uses it to open the show in Pocket Casts, `https://pca.st/itunes/<podcast_id>`, and on the
Apple Podcasts show page, `https://podcasts.apple.com/podcast/id<podcast_id>`).
`position` is the position at the moment the properties were emitted and `position_at` is
when the service received it, so a consumer ticks `position + (now - position_at)` while
playing and freezes it while paused. `rooms` is the connected, unmuted clients on the House
stream by display name; an empty list is allowed (the frame treats it as nothing playing,
the web page still shows the track). A missing, empty, or malformed file means nothing
playing: a consumer hides the card and never shows stale data.

**Play-history file.** snaphouse produces, the room-picker page consumes. The same service
writes `/var/lib/snaphouse/public/nowplaying/play-history.json` atomically (0644); nginx serves
it at `http://house.local/play-history.json`. Shape:

```json
{
  "plays": [
    {
      "title": "...", "artist": "...", "album": "...",
      "kind": "music", "genre": ["Rock"], "source": "airplay",
      "duration": 322.0, "started_at": "2026-11-08T21:01:10-08:00",
      "last_played_at": "2026-11-08T21:01:10-08:00",
      "art_url": "/cover/history/....jpg", "podcast_id": null
    }
  ]
}
```

Newest first, at most 50. A play is added once a track has been current for 30 seconds; a
track's identity is `(title, artist, album)`, so pausing and resuming the same track is one
play (not two), as is a mid-track service restart within the track's duration plus 10
minutes. `art_url` is a same-origin `/cover/history/...` path (a durable copy the service
keeps so it survives cover pruning) or `null`, and is filled in later if the cover lookup
finishes after the play was recorded. `genre` is a list of strings from the stream metadata,
or `null` when unknown; it is additive, so entries written before this field have no `genre`
key and stay valid (a consumer treats a missing `genre` as unknown). `podcast_id` is the
matched show's iTunes `collectionId` (a positive integer), filled in later like `art_url`
once the podcast art lookup lands, or `null` for anything that is not a matched podcast; it
is additive too (entries written before this field have no `podcast_id` key and stay valid)
and routes the room-picker page's "Open in" sheet to Pocket Casts and the Apple Podcasts
show page. `artist`, `album`, `duration`, `genre`, `art_url`, and `podcast_id` may be `null`.

`last_played_at` is additive (ISO-8601, when the newest session of the row began; equal to
`started_at` for a first play; older entries lack it and a consumer falls back to
`started_at`). Long-form items merge by identity: when a play is counted and an existing row
has the same `(title, artist, album)` and either the row or the new play has kind
`long_form`, the old row is removed and one merged row is inserted at the top. The merged
row keeps the first `started_at`, sets `last_played_at` to the newest session's start,
takes kind `long_form` (a short chapter is no longer filed as `music`), and takes the
newest non-null `art_url`, `genre`, `podcast_id` and `duration`. Music repeats stay separate
plays. On load the service collapses existing duplicates the same way and orders rows by
`last_played_at` (or `started_at`). The page treats a row as a book when `kind` is
`long_form`, `genre` names no podcast, and `podcast_id` is `null`.

**Art index file.** snaphouse produces, the room-picker page and nightstand consume. The
`snaphouse-artadmin` service writes `/var/lib/snaphouse/public/art/art-index.json` atomically
(0644); nginx serves it same-origin at `http://house.local/art-index.json`. It is the whole
library, published immediately (a metadata-only pass, so a large library is listed at once)
and rebuilt after every change and on a 60 s rescan. Thumbnails are generated in the
background and the index is republished as they land. Shape:

```json
{
  "generated_at": "2026-11-09T07:00:00-08:00",
  "ente_sync": {"state": "ok", "last_success": "2026-11-09T06:30:00-08:00", "error": null},
  "folders": [
    {"name": "Collection", "count": 172, "enabled": true, "builtin": true,
     "frames": {"office": true}},
    {"name": "Photos", "count": 12, "enabled": false, "builtin": false,
     "frames": {"office": true}},
    {"name": "ente-a1B2c3", "count": 40, "enabled": true, "builtin": false,
     "frames": {"office": false}, "source": "ente", "title": "Album One"}
  ],
  "pieces": [
    {
      "id": "Photos/beach.jpg", "folder": "Photos", "file": "beach.jpg",
      "title": "Beach", "artist": null, "source_url": null,
      "width": 4032, "height": 3024, "landscape": true,
      "crop": {"x": 0.1, "y": 0.05, "w": 0.6, "h": 0.6048},
      "auto_crop": {"x": 0.0, "y": 0.0, "w": 0.9921, "h": 1.0},
      "size": 2481234, "mtime": 1794125000,
      "thumb": "/art-thumbs/3f2a....jpg", "url": "/art/Photos/beach.jpg"
    },
    {
      "id": "ente-a1B2c3/9f8e7d.jpg", "folder": "ente-a1B2c3", "file": "9f8e7d.jpg",
      "title": "Album One", "artist": null, "source_url": null,
      "width": 1600, "height": 1067, "landscape": true,
      "crop": null, "auto_crop": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 0.9987},
      "size": 412345, "mtime": 1794125000,
      "thumb": "/art-thumbs/7c1d....jpg", "url": "/art/ente-a1B2c3/9f8e7d.jpg",
      "source": "ente"
    }
  ],
  "trash": [
    {"id": ".trash/2026-11-09T06-58-00/old.jpg", "original": "old.jpg",
     "deleted_at": "2026-11-09T06:58:00-08:00", "thumb": "/art-thumbs/....jpg"}
  ]
}
```

`folders[].enabled` is the shared switch. `folders[].frames` (additive) maps a frame id to that frame's
own switch for the folder, for every frame that has its own entry in the "Art control file" `frames`
map, and is `{}` when none does; a frame absent from the map follows `enabled`. The page reads it to
show which frames have a folder on.

`folders[].builtin` is true only for the reserved top-level `Collection`; a folder named
`Collection` cannot be created in any case. A piece `id` is its path relative to the library
root, at most one folder deep; `url` and `thumb` are percent-encoded per path segment, while
`id` is raw. `landscape` is true when the aspect is at least `settings.min_aspect` from the
"Art control file" (default 1.1, the frame's landscape rule); pieces below the cutoff stay
listed but do not rotate, except that a piece with a saved `crop` reports `landscape: true`
(informational: the frame decides eligibility from the crop it syncs, see "Frame crop"). `trash`
entries are restorable for 30 days.

`crop` and `auto_crop` are additive (an older consumer ignores them; a consumer must tolerate their
absence). Each is `{"x", "y", "w", "h"}` or `null`: the left, top, width and height of a 5:3 box
(the 800x480 panel's shape) as fractions of the UPRIGHT picture, that is after EXIF orientation is
applied (a file that still carries an orientation tag over SMB is measured upright; `width` and
`height` above are as stored). The box satisfies `w * W / (h * H) = 800 / 480` within rounding, with
every value in [0, 1], `x + w <= 1` and `y + h <= 1`. `crop` is the owner's saved box (`null` when
none). `auto_crop` is the automatic box: the hub's port of the window nightstand's `detail_crop`
picks today (scale to cover 800x480, slide along the overflowing axis toward the busiest edge
energy, centered when the picture is within 0.1 of 5:3). It is computed once per picture on the
thumbnail pass and cached beside the thumbnail, so it is `null` until that pass has reached the
piece (like `thumb`) and `null` for a picture that cannot be measured; Ente and museum pieces both
carry one. The box to show or cut is `crop` when set, else `auto_crop`. A crop is kept through a
move, a trash and restore, and an Ente re-sync; it is dropped when its picture is purged or no
longer exists.

Ente albums are additive and optional. A folder whose `name` starts with `ente-` (the reserved
prefix, matched case-insensitively) is an Ente Photos album mirrored read-only by the hub: its
`name` is `ente-` plus the album id, `source` is `"ente"` and `title` is the album's display
name (art folders carry neither key). Its pieces carry `"source": "ente"`, a `file` of
`<fileId>.jpg`, the album title as `title`, and a `url` under `/art/` that nginx serves from the
downscaled JPEG renditions (up to 1600 px on the long side), not the originals. Ente folders sort
after art folders, are never `builtin`, and a user-made art folder with the `ente-` prefix is
ignored by the scan. A metadata-only pass lists an Ente piece only once its rendition exists.
Top-level `ente_sync` is `{"state", "last_success", "error"}` with `state` one of `ok`,
`failing`, `not_set_up` or `unknown`; it is present only on a hub that has the Ente source
configured, and a consumer must tolerate its absence. The frame exempts `ente-` folders from
`min_aspect`: an Ente piece rotates and can be shown whatever its shape, with `landscape` still
reported as measured.
`thumb` (on a piece or a trash entry) is `null` until the background pass has generated that
thumbnail, so the index can be published before the thumbnails exist; a consumer must tolerate
a null `thumb` (show a placeholder and re-read later). Thumbnails are served by the same nginx
at `/art-thumbs/...`, 320 px on the long side.

**Art control file.** snaphouse produces, nightstand consumes (the room-picker page reads it
too, to show the current settings). The same service writes
`/var/lib/snaphouse/public/art/art-control.json` atomically (0644); nginx serves it at
`http://house.local/art-control.json`. The private copy it is rebuilt from persists at
`/var/lib/snaphouse/artadmin/art-control.json` (not served). Shape:

```json
{
  "settings": {"rotate_minutes": 60, "folders_enabled": ["Collection"], "min_aspect": 1.1,
               "ente_seen": []},
  "frames": {"office": {"rotate_minutes": 30, "folders_enabled": ["Collection", "Photos"]}},
  "command": {"seq": 7, "action": "next", "piece": null, "frame": null,
              "board": null, "hold_until": null,
              "issued_at": "2026-11-09T06:59:10-08:00"}
}
```

`settings.rotate_minutes` is one of 15, 30, 60, 120, 180, 360, 720, or 1440 (default 60).
`settings.folders_enabled` lists the folders in rotation by name; renaming a folder carries its
enabled state. `settings.min_aspect` is the landscape cutoff (a positive number, default 1.1):
a piece rotates only when its width/height reaches it, and the hub's `landscape` flag in the
"Art index file" uses the same value, so the hub is the single source of truth and the frame
follows it (its local config is only the fallback). `settings.ente_seen`
lists the `ente-` folder ids the hub has already seen: an `ente-` folder in the "Art index file"
that is not in `ente_seen` is appended to both `ente_seen` and `folders_enabled` once (a new
album starts on), and an id in `ente_seen` that the owner switched off stays off across rescans
and renames in Ente. The frame should treat `ente-` folders as exempt from `min_aspect`.
`frames` (additive) holds per-frame values: `{"<frame id>": {"rotate_minutes", "folders_enabled"}}`,
where `rotate_minutes` and `folders_enabled` mean the same as in `settings` (`min_aspect` and
`ente_seen` stay shared only). A frame reads its own entry when it has one and `settings` otherwise,
for both keys together. A stored entry for a frame that has left the inventory is kept but not published, in `frames` or in `folders[].frames`. The hub publishes an entry only for a frame that has had a per-frame write:
the entry is created on that frame's first write by copying the current shared `rotate_minutes` and
`folders_enabled`, so nothing changes for any frame until then, and the key is `{}` on a hub with
none. After seeding, shared writes no longer reach that frame. A new `ente-` folder is appended once
to the shared list and to every existing frame entry (an id already in `ente_seen` is never added
again, so a frame that switched an album off keeps it off across rescans and renames in Ente).
Renaming a folder carries its enabled state in every entry, and deleting a folder removes it from
every entry. Compatibility: `settings.rotate_minutes` and `settings.folders_enabled` are still
written and published exactly as before, with no key removed or renamed, so a frame that does not
know `frames` keeps following the shared values. The writes: `POST /api/art/settings` takes an
optional `frame` (a known frame id; unknown is a 404, malformed a 400). Without it the body is
`{"rotate_minutes"}` as before. With it the body takes `rotate_minutes` and/or `folders_enabled`
(a list of existing folder names; the same interval and folder rules as the shared writes, at least
one key required; a name that is not an existing folder is a 404 and nothing is stored, duplicates
are collapsed keeping the first, and an empty list is accepted and leaves the frame nothing to
rotate; the seeded entry leaves out shared names whose folder no longer exists) and the reply is `{"frame", "rotate_minutes", "folders_enabled"}` with that
frame's stored entry; `min_aspect` with a `frame` is a 400. `POST /api/art/folder/enable` takes the
same optional `frame` to switch one folder for that frame only.
`command` is `null` until the first
command; `action` is `next`, `previous`, or
`show` (`piece` is the id for `show`, otherwise `null`). `frame` scopes the command: a frame id
means only that frame acts on it, and `null` means every frame (the compatible default). A frame
acts on a command only when `frame` is absent or `null`, or equals its own id. `frame` is additive:
a command written before per-frame commands has no `frame` key and the hub republishes it as
`null`. The write `POST /api/art/command` takes `{"action", "piece"?, "frame"?}`, where `frame` is
a known frame id (an unknown id is a 404, a malformed id a 400) or absent for every frame. `seq`
only increases, so a frame acts on a `seq` greater than the last one it applied; a frame that
starts up and sees an existing command records its `seq` without replaying it.

*Show now (boards).* `action` may also be `show_board` (Show a board on a frame now). `board` is the
id of an existing board in the "Frame control file" `boards`, and `hold_until` is an ISO-8601 stamp
with offset that the hub sets to the issue time plus 10 minutes (`SHOW_NOW_HOLD_MINUTES`); the frame
holds that board until `hold_until`, then its schedule resumes. Both keys are always present and
`null` for every other action, and `null` on a command stored before they existed. The write takes
`{"action": "show_board", "board": "<id>", "frame": "<frame id>"}`: `board` and `frame` are both
required (`frame` may not be `null`, since a board is shown on one frame), `piece` must be absent,
an unknown board or frame is a 404, a malformed id or a missing field a 400. Every other action
refuses a `board` (400). The command bypasses the gap and quiet hours, as commands do. A frame that
does not know `show_board` reads an unknown action as no action (nightstand's `artcontrol._ACTIONS`
check leaves `action` as `None`), so an older frame shows nothing different. It does still record the
command's `seq` as applied, and it writes `applied_seq` only when the commanded piece is on the panel,
so an older frame never confirms a `show_board`. Until the frame ships board support, a reader of
`frame.json` (the page's change flow, the hub's frame follower) must expect the 90 s no-confirmation
path for `show_board`, or not start change feedback for it.

The page side of `frames` (the room-picker page, snaphouse): the Frame tab sets the chosen frame's folders and
interval, each write sending only the changed key with `frame` (`/api/art/folder/enable` or
`/api/art/settings`), so the first write seeds the entry; a 404 shows the hub's sentence and re-reads the index.
Gallery home lists each frame's rotating folders and, per folder, the frames from `folders[].frames`. A document
with no `frames` key (an older hub) shows the shared values and is written without `frame`. The wall panel does not
edit per-frame art.

**Frame crop (`POST /api/art/crop`).** The page writes, the hub stores and publishes, nightstand
reads. Body `{"id": "<piece id>", "crop": {"x", "y", "w", "h"} | null}`; a box saves, `null`
removes ("Automatic"). Same guard as the other art writes (`X-Snaphouse: 1`, no origin rule; nginx
already proxies `/api/art/`). Reply `{"id", "crop"}` with the stored box (`h` snapped to the exact
5:3 aspect, values rounded to six decimals) or `null`. Errors are `{"error": "<short sentence>"}`:
400 for a missing `id` or `crop`, a value that is not a finite number (a bool or a string is not
one), a value outside [0, 1], a box that leaves the picture, an aspect more than 1 percent off 5:3,
or a box smaller than 400 px of the upright picture's width (a picture too small for that only
accepts the largest box that fits); 404 for an unknown id (an Ente piece whose rendition does not
exist yet is unknown). Ente pieces can be cropped: the crop is a note in `crops.json` in the art
state directory (`/var/lib/snaphouse/artadmin/`, keyed by piece id), never a write to the Ente
mirror or cache, so the read-only 409 does not apply. After a save the service republishes the
index and wakes the thumbnail pass. `POST /api/art/command` with `show` accepts a piece that has a
crop whatever its aspect. A rename done over SMB is outside the API: the new name is a new piece
and starts automatic, and the old crop is pruned on the next scan.

The page side (the room-picker page, snaphouse): the Gallery viewer draws the effective box (`crop`, else
`auto_crop`) over the whole picture with the labels "Your crop", "Automatic" and, for an uncropped non-Ente
portrait, "Automatic · not on the frames until cropped". It measures the picture from the loaded image's
rendered size, never the index `width` and `height`, because the fractions are of the upright picture. Edit
crop (phones and desktops, not the wall panel) posts `{"id", "crop": {x, y, w, h} | null}` with
`X-Snaphouse: 1`, shows the service's own `error` sentence on a 400 or 404, and reads the index again after a
write. The page clamps to the same minimum as the hub (400 px of the upright width, or the largest box that
fits) so an editor box is never refused for size. Grid tiles show the effective box over the existing
thumbnail. The preview is drawn in the page (the box dithered to nightstand's six panel colors), so no
endpoint is involved. The viewer's frame picker shares the Frame tab's selection, and Show now and Pin are
offered for a tall piece that has a saved crop.

The frame side (nightstand, a later PR): cut the effective box (`crop` else `auto_crop`) from the
upright picture (apply `exif_transpose` first) and resize it to 800x480 with Lanczos before
dithering; fall back to its own `detail_crop` only when both are absent or invalid. Redraw the shown
piece on the next cycle, the way a command redraws, when its effective box changes. A piece with a
`crop` is eligible whatever its aspect or `min_aspect`; a folder whose rotation switch is off still
keeps its pieces out.

**Frame control file.** snaphouse produces, nightstand and the room-picker page consume. The
`snaphouse-artadmin` service writes `/var/lib/snaphouse/public/art/frame-control.json` atomically
(0644); nginx serves it same-origin at `http://house.local/frame-control.json`. The private copy
it is rebuilt from persists at `/var/lib/snaphouse/artadmin/frame-control.json` (not served). Shape:

```json
{
  "settings": {
    "now_playing_kinds": ["music"],
    "quiet_hours": {"start": "22:00", "end": "06:00"},
    "morning_weather": {"enabled": true,
                        "weekday": ["06:00", "08:30"],
                        "weekend": ["07:00", "09:00"]},
    "weather_location": {"name": "San Diego, California, United States",
                         "latitude": 32.72, "longitude": -117.16,
                         "timezone": "America/Los_Angeles"}
  },
  "boards": [
    {"id": "desk", "name": "Desk",
     "layout": "focus",
     "slots": [{"block": "calendar", "options": {"calendars": null}},
               {"block": "time", "options": {}}, null, null,
               {"block": "printer", "options": {"printer": null}}]}
  ],
  "frames": {
    "nightstand": {"quiet_hours": null, "pin": null, "schedule": [], "gap_minutes": 5},
    "office": {"quiet_hours": {"enabled": false}, "pin": null,
               "schedule": [{"id": "s1", "board": "desk", "days": ["mon", "tue", "wed", "thu", "fri"],
                             "start": "09:00", "end": "17:00", "alternate_art_minutes": null}],
               "gap_minutes": 5}
  }
}
```

`settings` is shared across every frame. `frames` lists exactly the inventory frame hosts (the
hosts whose roles include `nightstand_bootstrap`), so the room-picker page's frame switcher reads
the frame ids from it. Each frame carries its own `quiet_hours` override and its own `pin`, so
pinning or silencing one frame never moves another. A frame's `quiet_hours` is `null` (fall back
to the shared `settings.quiet_hours`), `{"enabled": false}` (that frame keeps no quiet hours), or
a window `{"start", "end"}` (an override). A frame id matches `^[a-z][a-z0-9-]{0,31}$`.

`now_playing_kinds` is a subset of `music`, `podcast`, `audiobook` (default `["music"]`): the
now-playing screen takes the frame only when the derived category is in it. `quiet_hours.start`
and `.end` are `HH:MM` and may wrap past midnight (22:00 to 06:00). `morning_weather` carries an
`enabled` flag and a `weekday` and `weekend` window, each `[start, end]` in `HH:MM` with start
before end. `weather_location` is `null` (no city set) or
`{"name", "latitude", "longitude", "timezone"}`: a display name, city-centre coordinates rounded
to two decimals (city level), and an IANA timezone name, resolved on the hub from a typed city
through Open-Meteo's keyless geocoding API (`geocoding-api.open-meteo.com`). The write takes
`{"weather_location": {"query": "San Diego, CA"}}` (the hub geocodes it) or
`{"weather_location": null}` (clears it); only the typed place name leaves the LAN. A bad city is a
400 and an unreachable geocoder a 502, each a JSON error. When it is present and valid the frame
uses it for the forecast; otherwise the frame falls back to its own local config. A frame's `pin`
(in `frames[<id>]`) is `null` or
`{"what": "art" | "weather" | "now_playing", "piece": id | null, "until": iso | null, "seq": n,
"set_at": iso}`. `piece` is the art id captured when an `art` pin was set (the piece then on that
frame, read from that frame's own republished `art-history.json` under `/frames/<id>/`), or `null`;
`until` is an ISO-8601 stamp with
offset, or `null` for "until unpinned". The "until tomorrow morning" choice resolves on the hub to
the next morning-window start for that day of the week. `seq` is per frame and increases on every
pin and unpin of that frame, so a frame can tell a change to its own pin and redraw once (a pin
change forces one redraw even in quiet hours).
The three write endpoints each carry the `X-Snaphouse: 1` guard, validate the frame id (an unknown
id is a 404, a malformed one a 400, so a write never reaches an arbitrary path), and return JSON
errors like the art API: `/api/frame/pin` with `{"frame", "what", "duration"}` (`duration` is `1h`,
`4h`, `morning`, or `forever`) and `/api/frame/unpin` with `{"frame"}` both take a required `frame`
and act on that frame alone; `/api/frame/settings` takes an optional `frame` (with it, a subset of
the per-frame keys, currently `quiet_hours`; without it, a subset of the shared `settings`). A
missing, stale, or malformed file means every frame keeps working on local config and no pin, and
the page shows the settings as unknown rather than wrong. A pinned art piece deleted from the
library while pinned makes that frame fall back to the schedule, no crash.

**Boards, schedules and the board pin (frame control file, additive).** snaphouse produces,
nightstand and the page consume; nothing renders from this yet and no data source is involved. The
pure tables live in `lib/snaphouse/boardspec.py`; nightstand byte-copies
`tests/python/fixtures/boardspec-table.json` (the layouts, the block fit table and the limits below),
which `tests/python/test_boardspec.py` pins.

*Boards.* The document gains a top-level `boards` (always present, `[]` when none): at most 12, each
`{"id", "name", "layout", "slots"}`. `id` matches `^[a-z][a-z0-9-]{0,31}$`; `name` is 1 to 40
characters, trimmed; `layout` is one of the five below; `slots` has exactly the layout's slot count,
in the layout's order, each `null` (empty) or `{"block", "options"}`. Unknown keys are refused, and
strict types apply (a bool is not an int or a string).

| layout | slots in order (size) |
|---|---|
| `focus` | large, small, small, small, small |
| `one-big-four` | large, small, small, small, small |
| `six` | small x 6 |
| `two-wide-four` | wide, wide, small, small, small, small |
| `dense` | large, small x 6 |

| block | fits | options |
|---|---|---|
| `time`, `weather`, `temp`, `garage`, `litter`, `claude` | large, wide, small | none (`{}`) |
| `calendar` | large, wide | `{"calendars": null \| [id, ...]}`: `null` is all linked calendars; ids match `^[a-z0-9-]{1,32}$`, 1 to 8, no duplicates |
| `printer` | large, wide, small | `{"printer": null \| id}`: `null` is whichever is printing; same id pattern |

A slot whose block does not fit its size is refused. A missing `options`, or `"options": null`, takes the block's default
(`{"calendars": null}`, `{"printer": null}`, or `{}`) for every block; the stored and published slot
always carries the full options object. A board name is trimmed and must be printable (no control
characters, newlines or tabs).

*Per frame.* Each `frames[<id>]` gains `schedule` (default `[]`, at most 14 entries) and `gap_minutes`
(default 5), always present, so a frame always sees both keys. An entry is
`{"id", "board", "days", "start", "end", "alternate_art_minutes"}`: `id` follows the board id
pattern and is unique within the frame (the hub assigns `s1`, `s2`, ... when a write leaves it out);
`board` is an existing board id; `days` is a non-empty list of `mon` to `sun` with no duplicates
(published in week order); `start` and `end` are `HH:MM` and differ; `alternate_art_minutes` is
`null` or 5 to 240 in steps of 5 and not less than the frame's `gap_minutes`. `gap_minutes` is 5 to
60 in steps of 5. A window with `end` before `start` wraps midnight: it belongs to its start day and
spills into the next (Sunday's into Monday). Entries on one frame must not overlap, compared per
day including the spill; windows that only touch (one ends when the next starts) are fine. An entry
that outlives its board cannot exist: the hub refuses to delete a board a schedule uses.

*Pin.* `what` may be `board`. The pin gains `board` (the board id, `null` for every other pin, and
for pins stored before it existed); `piece` is `null` for a board pin. `POST /api/frame/pin` takes
`{"frame", "what": "board", "board": "<id>", "duration"}`: `board` is required for `board` (an
unknown board is a 404, a missing or non-string one a 400) and refused for every other `what` (400).
If a pinned board is missing when the hub loads its state (a hand edit), the pin reads as no pin and
the frame's `seq` advances once, so the frame redraws.

*Writes.* All three carry the `X-Snaphouse: 1` guard and return `{"error": "<short sentence>"}` on
failure, like the other frame writes. They hold no personal data, so there is no home-origin rule.
- `POST /api/frame/boards/save` takes `{"board": {...}}`. With an `id` it creates or replaces that
  board; without one the hub assigns an id from the name (a slug, with `-2`, `-3` on a clash). A
  thirteenth board is a 409 ("There are already 12 boards. Delete one first."); anything invalid is a
  400 with a sentence (for example "The calendar block does not fit a small slot."). Reply
  `{"board"}` with the stored board.
- `POST /api/frame/boards/delete` takes `{"id"}`. 404 for an unknown board; 409 while a schedule
  entry or a pin uses it ("That board is used by a schedule. Remove it from the schedule first." or
  "That board is used by a pin. Unpin it first."); nothing cascades. Reply `{"id"}`.
- `POST /api/frame/schedule` takes `{"frame", "schedule": [...], "gap_minutes"?}` and replaces that
  frame's whole schedule (and the gap when given; leaving `gap_minutes` out keeps the stored gap, and
an explicit `null` is a 400). The new schedule
  is checked against the new gap together, so raising the gap above an existing alternation is
  refused. Unknown frame 404; a missing or malformed field 400. Reply `{"schedule", "gap_minutes"}`.
  Refusals the page can show as written: an overlap names both entries by board name and time (`"Desk"
  09:00 to 17:00 overlaps "Evening" 16:00 to 18:00.`); a too-short alternation says
  "Alternating with art every 5 minutes is shorter than the 10 minute gap. Use 10 or more, or
  shorten the gap."

*Frame side (a later nightstand PR).* Read `boards` and the frame's own `schedule` and
`gap_minutes`; treat missing keys as `[]` and 5. Inside a window the board is the screen; Show now
(`show_board` in the "Art control file") overrides the schedule until its `hold_until`.

**Board data file.** snaphouse produces, nightstand consumes (the page reads only the calendar
rows below, through the settings API). The hub's `snaphouse-boards` service (`hub_boards` role)
publishes `/var/lib/snaphouse/public/boards/board-data.json` (mode 0644, atomic: temp file in the
same directory, fsync, rename) and nginx serves it at `location = /board-data.json`
(`Cache-Control: no-cache`). It is the only thing a frame reads for board blocks (weather stays
fetched by the frame, the time block is the frame's clock). The frame reads it every 30 s while a
board is up, and not at all otherwise.

```json
{
  "version": 1,
  "generated_at": "2026-03-08T14:00:00Z",
  "blocks": {
    "calendar": {"as_of": "2026-03-08T13:58:00Z", "stale_after_s": 1800, "data": {
      "calendars": [{"id": "cal-1", "kind": "google", "color": "#336699", "stale": false}],
      "events": [{"calendar": "cal-1", "start": "2026-03-08T11:00:00-04:00",
                  "end": "2026-03-08T12:00:00-04:00", "title": "Example meeting", "all_day": false}]}},
    "indoor":  {"as_of": "2026-03-08T13:59:30Z", "stale_after_s": 600,
                "data": {"temp_f": 74.3, "target_f": 72.0, "mode": "cool"}},
    "garage":  {"as_of": "2026-03-08T13:59:30Z", "stale_after_s": 300, "data": {
      "state": "closed", "since": "2026-03-08T13:00:00Z", "since_approximate": false,
      "last_known_state": "closed", "position": 0, "link_up": true,
      "last_seen": "2026-03-08T13:59:20Z", "obstruction": false, "lockout": false}},
    "litter":  {"as_of": "2026-03-08T13:59:30Z", "stale_after_s": 900, "data": {
      "signed_in": true, "online": true, "state": "ready", "state_text": "Ready",
      "drawer_percent": 72, "drawer_full": false, "litter_percent": 91,
      "last_visit": "2026-03-08T13:22:20Z"}},
    "printer": {"as_of": null, "stale_after_s": 300, "data": null},
    "claude":  {"as_of": "2026-03-08T13:58:30Z", "stale_after_s": 600, "data": {"limits": [
      {"id": "five_hour", "label": "5 hours", "percent": 43, "resets_at": "2026-03-08T18:30:00Z"},
      {"id": "weekly", "label": "Week", "percent": 7, "resets_at": "2026-03-12T14:00:00Z"}]}}
  }
}
```

- Every block key is always present, each `{"as_of", "stale_after_s", "data"}`. `data` is null when
  the block's source is missing or unreadable, and that blanks that block alone. `as_of` is when the
  source last produced the value (UTC with a Z, or null); a reader treats a block as stale when
  `now - as_of > stale_after_s` or `as_of` is null with data present. Staleness is judged by the
  frame; a stale block keeps its last value under a marker (design, gate U).
- `claude` is filled by the Mac feed (below) and is `{"as_of": null, "stale_after_s": 600, "data": null}`
  until the first post; `printer` is filled by the hub's Bambu reader (below) and is `{"as_of": null,
  "stale_after_s": 300, "data": null}` while no printer is set up. A reader treats unknown keys inside `data` as absent.
- `generated_at` is rewritten at most once a minute when nothing else changed, so it proves the
  service is alive but is not a change signal; compare `blocks` for that.
- *Calendar.* `events` are the next events today and tomorrow in the house time zone (the hub's system
  zone) that have not ended, sorted by start then title, at most 12, merged across calendars, with
  times as ISO 8601 with offset (an all-day event starts at 00:00 and ends at 00:00 of the day after its
  last day). `title` is one clean line of at most 120 characters (control characters removed, `(no
  title)` when empty). `calendars` lists every linked calendar in id order with its effective `color`
  (`#rrggbb` or null: the owner's override, else the calendar's own `X-APPLE-CALENDAR-COLOR` or RFC 7986
  `COLOR`) and `stale` (true after 30 minutes without a good fetch; its last good events are still
  listed). With no calendars linked the block is `{"calendars": [], "events": []}` with `as_of` null.
  `as_of` is the newest good fetch. Recurrence is expanded for DAILY, WEEKLY, MONTHLY and YEARLY
  (INTERVAL, COUNT, UNTIL, BYDAY, BYMONTHDAY, BYMONTH, BYSETPOS, EXDATE, RECURRENCE-ID overrides);
  other rule parts, a rule line over 2000 characters, or a rule that exhausts its work budget show only the
  instances found so far (at least the first). Events are kept by what can matter: a one-off that does not
  reach today or tomorrow is dropped however many there are. DTSTART is always the first occurrence and counts toward
  COUNT, even when the rule would not pick it. A calendar id a board names that is not linked (ids are never
  reused, so a removed one can linger) is ignored by readers. At most 6 calendars, and a board's calendar
  option holds at most 6 ids (`calendars_max` in the boardspec table).
- *Claude (the Mac feed).* A Mac job posts `POST /api/boards/feed` (through nginx on the hub, home Wi-Fi
  only) every couple of minutes. Headers: `X-Snaphouse-Feed: <secret>` and `Content-Length` (required).
  Body, at most 4 KB, exactly `{"claude": {"limits": [{"id", "label", "percent", "resets_at"}, ...]}}` or
  `{"claude": null}`; any other top-level key is a 400, so a later block is a deliberate contract change.
  `id` is `five_hour` or `weekly`; `label` is `5 hours` or `Week` to match the id; `percent` is percent
  used, a real number from 0 to 100 (not a boolean, NaN or Infinity); `resets_at` is ISO 8601 with an
  offset (`Z` or `+hh:mm`) that falls between 2000 and 2100 in UTC; a repeated JSON key is refused; one or two limits, no duplicate ids. Every refusal is a fixed sentence and stores
  nothing: 400 bad body, 403 wrong or missing secret (same body for both) or not home origin, 404 feed not set
  up (no secret file), 405 wrong method, 408 body too slow (5 s), 411 no `Content-Length`, 413 over 4 KB, 429
  after 5 wrong secrets within a minute (until the minute ends). `200 {"ok": true}` when accepted.
  `{"claude": null}` clears the block: `data` is null and `as_of` is the post time.
  The block is `{"as_of": <post time>, "stale_after_s": 600, "data": {"limits": [...]}}` with `percent`
  rounded to a whole number and `resets_at` cut to the minute in UTC (`...T18:30:00Z`). The file is rewritten
  only when a shown value changes; an identical post moves `as_of` on at most once a minute, so a steady feed
  stays fresh without rewriting the file on every post. The last accepted document is kept (private file), so
  a hub restart keeps it with its old `as_of`, and it goes stale by age. A reader judges staleness from `as_of`.
  `GET /api/boards/feed/status` (home origin only, no secret header) answers `{"configured": bool,
  "last_post_age_s": int|null}`, the age of the last accepted post including a clear; no secret, no values.
  The secret is made by `snaphouse feed setup` on the hub and replaced by `snaphouse feed rotate`; it is
  printed once to a terminal for the Mac install.
  **Who posts.** The Mac job in `tools/mac-feed/` (launchd, every 120 s, `macfeed.py`), which reads gantry's
  `usage.limits` (the Claude agent, status `ok`, buckets `five_hour` and `seven_day`) and posts the mapping above. It
  posts a limit only with a usable percent and reset time (a bucket with a null or bad reset is skipped, so a
  good sibling still posts). When gantry gives nothing usable (limits off, scope missing,
  service down, bad reply) it posts nothing for the first two runs in a row and `{"claude": null}` from the third, and
  keeps posting null each run until gantry recovers; a first good run posts the limits again. A hub error never
  counts toward that rule. The block's staleness (`stale_after_s` 600) covers a Mac that is off or asleep.
- *Indoor, garage, litter.* Copied from `homebody.json` (the hub reads the file, never homebody's API)
  and republished within about 5 s of a change to it, using only the tile fields shown. `indoor` is the
  thermostat's `temperature_f`, `setpoint_f` and `mode`. `garage` is `door.state`, `since`,
  `since_approximate`, `last_known_state` and `position`, `link.connected` as `link_up` and
  `link.last_seen`, `obstruction` and `lockout`. `litter` is `signed_in`, the robot's `online`, `state`,
  `state_text`, `drawer_percent`, `drawer_full` and `litter_percent`, and `last_visit` (the newest cat
  visit); cat names, weights, settings and recent lists are never copied. A value of the wrong type
  becomes null; `garage.data` is null when there is no door state.
- *Printer.* Read live on the hub from a Bambu Lab printer on the LAN by a listen-only MQTT client (no
  PUBLISH is ever sent; see AGENTS.md, "Printer reader"). `data` is null when no printer is set up, or until
  the first `gcode_state` has been seen after a fresh start (Bambu sends only changed fields and a
  subscribe-only client cannot ask for a full report). Otherwise:
  `{"state": "idle"|"printing"|"paused"|"finished"|"failed", "percent": int|null, "minutes_left": int|null,
  "name": str|null, "finished_at": iso|null, "failed_at": iso|null, "online": bool, "urgent":
  "print_failed"|null}`. `percent` (0 to 100) and `minutes_left` are set only while `printing` or `paused`,
  and are null until the printer has reported them. `name` is the job name (at most 60 characters, extension
  removed), null when idle; it is personal data, so a frame shows it only on a large slot and never logs it.
  `finished` and `failed` stay until the next print starts (they never time out to idle) and carry
  `finished_at` or `failed_at` (UTC, Z) so a reader can show how long ago; the hub keeps both, and the last
  state, in a private state file, so a hub restart keeps them (an idle printer reads idle again at once; a
  print in progress reappears when its first progress update arrives). `online` is the link, not the report
  rate: an idle printer sends no report for hours, so `online` stays true while the connection answers its
  keepalive (false after about 2 minutes without any packet, or 30 s after the link drops). `as_of` is the last
  time the printer was heard from, keepalive replies included, moved on at most once a minute; a switched off
  printer stops advancing it and the usual `stale_after_s` 300 rule makes the block stale. `urgent` is
  `"print_failed"` for 10 minutes after a move into FAILED, or after `print_error` first turns nonzero during a
  print, and null otherwise; the frame treats it as an urgent event. A print the owner cancels also ends in
  `failed` (`print_error` 50348044) but never sets `urgent`. Republished when state, percent (1 percent
  steps; a frame buckets as it wishes), minutes left, name, `online` or `urgent` changes.
- *Origin rule.* `/board-data.json` and every `/api/boards/` route are for the home network only.
  nginx sets `X-Snaphouse-Origin` from homebody's `$snaphouse_origin` map; `/board-data.json` answers 403
  to anything but `home` (a missing header or the tunnel included), and there is no per-frame key. A
  frame on the home Wi-Fi reads it like `homebody.json`.

*Calendar settings API* (`/api/boards/calendars`, loopback service on `boards_port` 8785 behind nginx,
`client_max_body_size 64k`). Every request, `GET` included, needs `X-Snaphouse-Origin: home`, else 403
`{"error": "Calendars can only be used from the home Wi-Fi."}`; every `POST` also needs `X-Snaphouse: 1`
(403 `{"error": "That request is not allowed."}`) and a JSON object body (400 `{"error": "The request
body must be a JSON object."}`). Every reply is JSON; an error is `{"error": "<sentence>"}` shown as
written, and the calendar list never contains a link.

- `GET /api/boards/calendars` returns `[{"id", "kind": "google"|"proton", "added": "YYYY-MM-DD",
  "color": "#rrggbb"|null, "color_source": "calendar"|"owner"|null, "ok": bool, "last_ok": iso|null}]`
  in id order. `ok` is whether the latest fetch worked; `last_ok` is the last good one (UTC, Z).
- `POST /api/boards/calendars/add` `{"link", "color"?}`. The link must be `https` on exactly
  `calendar.google.com` or `calendar.proton.me` (port 443, no userinfo); the kind comes from the host and
  the id is `cal-N` (N counts up and is never reused). The service fetches it once (at most 10 s) and
  stores it only when the body is an iCalendar. At most 6 calendars. Reply: the full list.
  Refusals: 400 "Only private calendar links from Google Calendar or Proton Calendar work."; 400 "The
  color must look like #rrggbb."; 409 "Six calendars at most. Remove one first."; 409 "That calendar is
  already added." (the same link in another spelling counts); 422 "That link did not give a calendar. Check it and try again."; 502 one of "The
  calendar service did not give the calendar.", "The calendar service took too long.", "The calendar
  service could not be reached.", "The calendar is too large.", "The calendar link redirected somewhere it
  should not." Nothing is stored on a refusal.
- `POST /api/boards/calendars/remove` `{"id"}`. Reply: the full list. 404 "There is no such calendar."
- `POST /api/boards/calendars/color` `{"id", "color": "#rrggbb"|null}` (the key must be present). The
  owner's override; null falls back to the calendar's own color. Reply: the full list. 404 and 400 as above.
- Other paths 404, other methods 405.

*Fetch.* The 10 s limit is a total deadline over DNS, connect (shared across addresses), TLS, headers and body.

*Secrets.* The links live only in `/var/lib/snaphouse/boards/calendars.json` (mode 0600, directory 0700,
owned by the service user) and are never logged, returned, put in an error or copied into
`board-data.json`. Event titles appear only in `board-data.json` and are never logged. Outbound: HTTPS to
the two calendar hosts only, up to 3 redirects, each only to those hosts, no cookies, 2 MB cap.

**Board preview.** snaphouse produces, the page consumes; nightstand supplies the drawing code (design:
`docs/superpowers/specs/2026-12-04-board-real-preview-design.md`). The hub's `snaphouse-board-preview` service
(`hub_boards` role, hub only) draws an unsaved board draft the way the frame would, from the live
`board-data.json`, and answers a PNG. The drawing is nightstand's own `nightstand.preview.render_preview`,
installed from the pinned git commit in the hub extra of `pyproject.toml`; the hub never copies its drawing code.

- **Route.** `POST /api/board-preview` (nginx `location = /api/board-preview`, `client_max_body_size 4k`, 10 s
  proxy read timeout, to the loopback service on `board_preview_port`, 8787). Any other path is 404, any other
  method 405 with `Allow: POST`.
- **Request headers.** `X-Snaphouse-Origin` (set by nginx from the origin map, always overwritten) must be exactly
  `home`; `X-Snaphouse: 1` is the guard; `Content-Length` is required.
- **Request body.** `{"layout": "<layout key>", "slots": [null | {"block": "<block key>", "options": {...}}, ...]}`,
  exactly the draft shape of a board save without a name, validated by `boardspec.validate_draft` (the slot count
  must match the layout, a block must fit its slot, options follow the same validators as a save). Nothing is
  stored.
- **Reply.** 200 `image/png` (800x480, a small palette PNG) with `Cache-Control: no-store` and an
  `X-Board-Preview` header holding compact ASCII JSON `{"renderer": "<renderer id>", "at": "<ISO 8601 time with
  offset the picture is for>", "slots": ["live" | "stale" | "none", ...]}`, one state per slot in layout order. A
  slot is `none` when its data is missing or its source gave nothing (a weather slot with no usable forecast or
  no published location is `none`), `stale` when its block is older than its `stale_after_s`, else `live`. Every
  error is `{"error": "<sentence>"}` with `Cache-Control: no-store`, and the sentence is fixed text or the
  boardspec sentence, never an echo of the input.
- **Status codes.**

| Status | Meaning |
|---|---|
| 200 | the picture, with `X-Board-Preview` |
| 400 | not a valid draft: bad JSON, a repeated key, NaN or Infinity, nesting deeper than 5 levels ("That is not a valid board."); or a draft rule, with its boardspec sentence (more than 8 slots reads "A board has at most 8 slots.") |
| 403 | origin is not `home` ("Live preview only works on the home Wi-Fi."; a missing header counts as the tunnel), or the `X-Snaphouse: 1` guard is missing ("That request is not allowed.") |
| 404, 405 | other path; a method other than POST |
| 408 | the body did not arrive within 5 s ("The request took too long.") |
| 411 | no `Content-Length` ("A Content-Length is required.") |
| 413 | body over 4 KB ("That request is too large.") |
| 429 | over the global rate ("Too many previews. Try again in a moment.") |
| 500 | the drawing failed ("The preview could not be drawn.") |
| 503 | another render is running and did not finish within 2 s ("Busy. Try again in a moment.") |

- **Limits.**

| Limit | Value |
|---|---|
| Body | 4 KB, `Content-Length` required, all of it within 5 s |
| Slots | at most 8 |
| JSON depth | at most 5 levels (under 6) |
| Keys | a repeated key is refused |
| Renders | one at a time; a second waits at most 2 s, then 503 |
| Rate | one global bucket: 6 per second, burst 12, then 429 |
| Image cache | 32 pictures, keyed by the canonical draft, the `board-data.json` version (mtime, size, inode), the 15 minute clock bucket (with its UTC offset, so a DST change cannot collide) and the forecast version |
| Forecast | `api.open-meteo.com` only, https, no redirects, 5 s deadline, 64 KB cap, held 15 minutes (60 s after a failure) |

- **Weather.** Only a draft with a weather slot reads the published `weather_location` (from
  `frame-control.json` settings) and fetches a forecast, using that city's coordinates and time zone and
  nothing else. No weather slot means no forecast read and no network request. A missing or malformed location
  gives a `none` weather slot, not an error.
- **No data.** A missing, unreadable or non-object `board-data.json` still answers 200 with every data block in
  its no-data look. A draft of empty slots or only a `time` block answers a plain board with 200.
- **Origin rule.** Home origin only, checked before the body is read. The page never calls this route from the
  wall panel, and from the tunnel it gets the 403 sentence and shows its sample preview instead.
- **Logs.** Counts, status codes, cache hit or miss and timings only. Never a board name, option, event title,
  value, forecast or coordinate.

*Renderer pin and fixture.* `pyproject.toml` pins nightstand by git sha in the `hub` extra (and `uv.lock`
records it). Nightstand's `tests/fixtures/preview-contract/` (a draft, the board data, a forecast, the
time and zone, and the expected picture) is byte-copied here as `tests/python/fixtures/board-preview/`
(`draft.json`, `board-data.json`, `forecast.json`, `meta.json`, `expected.png`).
`tests/python/test_board_preview_contract.py` renders the draft through the hub's own service and compares it to
`expected.png` with the same area test nightstand uses: at most 3 percent of pixels may differ. The fixture holds
invented data only.

*Pin rule.* A nightstand PR that changes any of those goldens (or the files that decide how a board looks) is
followed by a snaphouse pin bump PR in the same sitting: edit the sha in `pyproject.toml`, run `uv lock
--upgrade-package nightstand`, and re-copy the fixture directory byte for byte. `tools/check-render-pin.py`
reports drift: it reads the pinned commit from `uv.lock`, fetches nightstand at that commit and at main, and
compares `nightstand.preview.render_revision()` of each (exit 0 same revision, 1 the pin is behind on render
files, 2 cannot tell). It is stdlib only and run with `uv run --no-project --with pillow --with httpx python3 tools/check-render-pin.py`.
Until the pin is bumped the hub draws what the pinned code draws, so a frame running newer code may differ.

**snapserver API.** `http://house.local/jsonrpc` is proxied by nginx on the hub to
snapserver's JSON-RPC (port 1780). Port 1780 itself stays reachable on the LAN for
Snapweb. The nightstand frame no longer calls snapserver directly for playback data: since the
now-playing work it reads the hub's `/now-playing.json` (and covers via each track's `art_url`),
the "Now-playing file" contract above.

**homebody status file and settings API.** `homebody` (a separate repo, run on the hub as
`homebody.service` by the `homebody_bootstrap` role) tracks who is home and sets the thermostat.
`homebody run` is one process: the daemon loop and the settings API. snaphouse owns the unit, the
nginx routes and the port pin (`homebody_api_port: 8783` in `vars/all.yml`); homebody owns the
document and the API behaviour.

*Status file.* The daemon writes `/var/lib/snaphouse/public/homebody/homebody.json` atomically
(temp file in the same dir, fsync, rename), mode 0644, after every tick and right after a settings
change. The directory is owned by the `homebody` user (0755); the shared public root is never
chowned. nginx serves it at `location = /homebody.json` (`default_type application/json`, same
headers as `/now-playing.json`). All keys are always present, null when unknown:

```json
{
  "version": 1,
  "updated": "2026-11-13T15:04:05Z",
  "enabled": true,
  "occupied": true,
  "people": [
    {"name": "Display Name", "state": "home", "last_seen": "2026-11-13T15:03:58Z", "via": "wifi"}
  ],
  "thermostat": {"reachable": true, "mode": "cool", "setpoint_f": 72.0, "temperature_f": 74.3},
  "override": false,
  "last_change": {"at": "2026-11-13T14:40:00Z", "setpoint_f": 72.0, "reason": "home"},
  "settings": {"comfort_f": 72, "away_f": 82, "away_minutes": 20}
}
```

- `occupied`: true, false, or null (unknown, for example right after boot or with no enabled people).
- `people`: enabled people only, display names from local config. `state` is `home`, `away` or
  `unknown`; `via` is `wifi`, `bluetooth` or null.
- `thermostat.mode`: lower-case Matter system mode name (`off`, `cool`, `heat`, `auto`, ...) or null.
  `thermostat.reachable` is null until homebody's first thermostat read after start, then true or
  false; readers treat null as "not known yet". False means the controller or thermostat could not be
  read, and the other thermostat fields are then the last known values or null.
- `last_change`: the last command homebody applied (not hand changes), or null; `reason` is `home`
  or `away`.
- `enabled`: automation on or off. Off still tracks and publishes presence but sends no thermostat
  commands. Turning it on acts on the current occupancy at the next tick (subject to pacing and the
  override rule).
- Timestamps are UTC ISO 8601 with a Z, whole seconds.

*Read by boards.* The hub's boards service (the "Board data file" above) reads this file from disk,
never homebody's API, to fill the `indoor`, `garage` and `litter` blocks of `board-data.json`. It
re-reads when the file's mtime changes (polled every 5 s) and copies only the tile fields listed there.
A field homebody adds is invisible to boards until the contract above names it.

*Settings API.* homebody listens on `127.0.0.1:8783` (its `[api] port`). nginx proxies
`location /api/homebody/` to it (`client_max_body_size 64k`). `POST /api/homebody/settings` takes a
JSON body with any subset of `enabled` (bool), `comfort_f` (int 60 to 85), `away_f` (int 65 to 90),
`away_minutes` (int 5 to 120); the merged result must keep `comfort_f` < `away_f`.

- The header `X-Snaphouse: 1` is required, else 403 `{"error": "..."}`. Non-JSON, unknown keys, wrong
  types or out-of-range values give 400 `{"error": "<plain sentence>"}`. Other paths 404, other
  methods 405.
- 200 returns the full status document (the same shape as `homebody.json`) after the change.
- Settings changed through the API persist in the daemon's state across restarts and override
  `local.toml`, which stays read-only to homebody.
- A changed `away_minutes` applies to the presence window from the next tick. A changed
  `comfort_f` or `away_f` with occupancy unchanged updates the target: homebody sends the new setpoint
  (paced, no override flagged for its own change), unless a hand-change override is active, which
  holds until the next transition.

*Request origin.* nginx sets `X-Snaphouse-Origin` on every request that reaches an origin
consumer (`/api/homebody/`, `/api/boards/`, `/api/board-preview`, `/api/music/`, `/api/panel/`)
with `proxy_set_header`, so a client-supplied value is always overwritten. The value is `home`,
`member` or `tunnel`; a missing header means `tunnel`.

- `home`: all four Cloudflare headers (`Cf-Connecting-Ip`, `Cf-Ray`,
  `Cf-Access-Authenticated-User-Email`, `Cf-Access-Jwt-Assertion`) are empty and the source
  address is in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7` or `fe80::/10`.
  The tunnel connector sits on the LAN (a separate machine), so its requests arrive from a
  private address exactly like a phone at home; the Cloudflare headers are the discriminator,
  and any one of them present means not `home`.
- `member`: a request that is not `home` and whose `Cf-Access-Jwt-Assertion` the hub verified
  (the `snaphouse-access` service, below). Cloudflare Access only issues a token to the people
  its policy allows, so the hub checks the token, never an email.
- `tunnel`: everything else, including a missing, expired, wrong-audience, wrong-issuer or
  badly signed token and a verifier or key fetch that is down. It fails closed.

The `geo` and `map` live at http level in `/etc/nginx/conf.d/homebody-origin.conf` (the
`homebody_bootstrap` role installs it): `$snaphouse_origin_base` is the home-or-tunnel rule and
`$snaphouse_origin` becomes `member` when the base is `tunnel` and `$snaphouse_member` is `1`.
`$snaphouse_member` is set by `auth_request_set` from the verifier's `X-Snaphouse-Member: 1`
reply header (never from a client header). Each location that forwards the origin includes
`snippets/snaphouse-member.conf`; file locations (`/board-data.json`, `/music-state.json`,
`/music-covers/`) include `snippets/snaphouse-gate.conf`, an `auth_request` that answers 403
unless the base is `home` or the token is valid (a rewrite-phase `if` runs before
`auth_request`, so it cannot be used). The Cloudflare Access headers pass through to homebody
untouched.

*Access verifier (`snaphouse-access`).* A loopback service on `access_port` (8788, hub only).
`GET /verify` always answers 200, with `X-Snaphouse-Member: 1` only for a valid token;
`GET /gate` answers 204 for `X-Snaphouse-Origin-Base: home` or a valid token, else 403. A
token is valid when it is at most 8 KB, `alg` is exactly `RS256`, its `kid` is in the team's key
set (`https://<team domain>/cdn-cgi/access/certs`), the signature checks, `iss` equals
`https://<team domain>`, `aud` (string or list) holds the application's AUD tag, `exp` is present
and not past, and `nbf`, when present, is not ahead (60 s of skew). The team domain and AUD tag
come from the hub's untracked `/etc/snaphouse/local.yml` (`access_team_domain`, `access_aud`),
never from the repo. `site.yml` checks both (shape only) in `pre_tasks` before any role runs; a
missing or malformed value stops the apply with a message naming the key, and the verifier
itself refuses to start with a malformed value. No other repo reads either key.

*Who gets what.* Every consumer treats `member` like `home`: snaphouse `artadmin` (panel
settings), `boardpreview`, `musicservice`, `boards` (calendars, feed status, feed post) and
homebody. Exceptions in homebody: the garage door command from `member` keeps today's remote
rules (remote control must be on; the confirm step; the hourly limit; a note is sent), enabling
remote control stays `home` only, and a bare `tunnel` request can no longer command the door
(it used to pass on an unverified `Cf-Access-Authenticated-User-Email` header); counting a phone
as home stays `home` only because it needs the phone's LAN address. The email header is now
used only to label who did something (a short tag, never the address). Deploy order: snaphouse
first or together, since an older homebody still reads `member` as `tunnel` and keeps working
through the email check, while a new homebody refuses `tunnel` door commands.

*Garage door status additions.* `door.last_known_state` (string or null, additive; the status
`version` stays 1) holds the last state seen before the link dropped, so the page can show
"Last seen N min ago (was closed)" while `door.state` is `unknown`.

*Garage door (the `garage` key).* `homebody.json` carries one extra key, `garage`, which is
`null` when the garage module is off (the page then hides the Garage tab). Every key is always
present, null when unknown; timestamps are UTC whole seconds; `door.state` is `unknown` whenever
`link.connected` is false, and the page never shows `closed` unless the link is live. `status.version`
stays 1. The shape:

```json
"garage": {
  "link": {"connected": true, "last_seen": "2026-11-14T18:02:11Z"},
  "door": {
    "state": "closed",
    "since": "2026-11-14T17:40:03Z",
    "since_approximate": false,
    "position": 0,
    "last_known_state": "closed"
  },
  "obstruction": false,
  "lockout": false,
  "light": false,
  "settings": {"left_open_minutes": 15, "away_open_grace_minutes": 5, "alerts": true, "remote": true},
  "recent": [
    {"at": "2026-11-14T17:40:03Z", "event": "closed", "origin": "home", "who": null}
  ]
}
```

`door.state` is one of `closed`, `open`, `opening`, `closing`, `stopped`, `unknown`. `position` is
0 to 100 or null. `recent` holds the last 10 door changes; `who` is null for a home command and, for a
tunnel command, a label from local config or a short tag, never an email or address.

*Garage endpoints.* All POST, JSON bodies, 64 KB cap, `X-Snaphouse: 1` required, served by the same
loopback API:

- `POST /api/homebody/garage/intent` takes `{"action": "open" | "close"}` and returns
  `{"nonce", "expires_in", "confirm_required"}` (the nonce lives 30 s and is single use). The page
  decides whether a second tap is needed from `confirm_required` alone, never from its own guess about
  where it is.
- `POST /api/homebody/garage/command` takes `{"action", "nonce"}` and returns the full status document.
  A command is a request for an end state, not a toggle: `open` when already open is a 200 no-op. It is
  never retried, by the hub or the page; nothing moves a door without a person's tap.
- `POST /api/homebody/settings` takes `garage_left_open_minutes` (0 to 240, 0 turns the alert off),
  `garage_away_open_grace_minutes` (0 to 15), `garage_alerts` (bool) and `garage_remote` (bool, default
  off; turning it on is refused from the tunnel, turning it off is allowed from anywhere).

Errors carry a plain `{"error": "<sentence>"}` the page shows as written:

| Status | Meaning |
|---|---|
| 400 | bad action, or a nonce that is spent, expired or unknown ("That request expired. Start again.") |
| 403 | missing guard header, remote control off, tunnel request without the Access marker, or remote enabling of remote control |
| 409 | obstruction reported, state unknown, or the door already moving the other way |
| 423 | the opener's remote lockout is on |
| 429 | rate limit |
| 503 | the opener link is down |
| 504 | the opener did not confirm movement ("No movement seen yet. Check the card before trying again.") |

After a command the page shows "Sent. Waiting for the door." and reads `homebody.json` every 2 s for up
to 15 s. The page reads the document every 5 s while the Garage tab shows and once a minute elsewhere.

*Garage sample fixture.* The sample document lives in homebody's `tests/fixtures/garage_status_sample.json`,
with a byte copy at `tests/js/fixtures/homebody-garage.json` in this repo. The two must change together:
homebody's test builds the document from the real code and compares it with its sample, and this
repo's `garage-model.test.js` and `site-assets.test.js` read the copy.

*Litter box (the `litter` key).* `homebody.json` carries one more key, `litter`, which is `null` when the
module is off (the page then hides the litter card). The module is off until the hub's local config enables
it. `status.version` stays 1. Every key is always present, null when unknown; timestamps are UTC whole
seconds (`...Z`). The robot's serial and name are never published. The shape is the sample fixture below (the JSON here is abridged from it):

```json
"litter": {
  "signed_in": true,
  "link": {"ok": true, "last_seen": "2026-11-25T21:13:00Z", "error": null},
  "robot": {
    "model": "Litter-Robot 5", "online": true, "state": "ready", "state_text": "Ready",
    "drawer_percent": 72, "drawer_full": false, "litter_percent": 91, "cat_detected": false,
    "last_clean": "2026-11-25T20:24:00Z", "cycles_today": 2, "wait_minutes": 7,
    "night_light": {"mode": "auto", "brightness": 60},
    "panel_lock": false,
    "sleep": {"on": true, "start": "23:00", "end": "07:00", "varies": false, "toggle_ok": true},
    "volume": 40
  },
  "cats": [
    {"id": "pet-1", "name": "Tabby", "weight_lb": 11.4,
     "weights": [{"at": "2026-11-25T20:24:00Z", "lb": 11.4}], "last_visit": "2026-11-25T20:22:20Z"}
  ],
  "recent": [
    {"at": "2026-11-25T20:24:00Z", "event": "clean", "label": "Clean", "cat": null}
  ]
}
```

- `signed_in` is false when no Whisker session is held (never signed in, signed out, or Whisker refused the
  stored credentials). The page then offers sign-in and shows no robot controls.
- `link.ok` is false while Whisker cannot be reached; the robot values stay as last read, with `link.last_seen`
  (UTC, null before the first read) and `link.error` (a plain sentence or null). `robot` is null when the
  account has no Litter-Robot 5, and the link error says so.
- `robot.state` is one of `ready`, `cleaning`, `cat_detected`, `drawer_full`, `paused`, `fault`, `offline`,
  `unknown`; `state_text` is the sentence to show. `drawer_percent` and `litter_percent` are 0 to 100.
  `cycles_today` counts completed cycles since midnight in the robot's timezone. `last_clean` is UTC or null.
- `wait_minutes` and `volume` (0 to 100) are null as a whole, and `night_light.mode` (`on`, `off` or `auto`)
  and `night_light.brightness` (0 to 100) are null individually, when the robot's settings block is missing from
  what Whisker sent (an offline robot). `night_light` itself is always an object.
- `sleep` is `{on, start, end, varies, toggle_ok}`. `start` and `end` are the shared window of the enabled days
  as local 24-hour `HH:MM`. They are null when sleep is off for every day, when the enabled days do not share one
  window (`varies` is then true), and when there is no schedule at all (`on` is then null too). `toggle_ok` is
  true only when all seven days share one enabled flag. When it is false the page shows the schedule read-only,
  because `sleep_mode` is refused with 409.
- `cats[].weight_lb` is the latest reading in pounds (null with none); `weights` are the readings, oldest first
  (up to 50), as `{at, lb}`; `last_visit` is UTC or null. A profile weight is never shown as a reading.
- `recent` holds the last 10 events, newest first: `event` is `clean`, `visit`, `interrupted` or `other`,
  `label` is the word to show, and `cat` is the Whisker pet id of the visit (usually a `cats[].id`, but the pet list may lack it) and null otherwise.

*Litter endpoints.* All POST, JSON bodies, 64 KB body cap (nginx and homebody), `X-Snaphouse: 1` required, served
by the same loopback API as the garage. Each call has a 25 s cap in homebody; nginx's default
`proxy_read_timeout` (60 s) is longer, so no nginx change is needed.

- `POST /api/homebody/litter/sign-in` takes `{"email", "password"}`. Home origin only. Answers `{"robot": bool}`
  (whether a Litter-Robot 5 was found). The password exists only in this request and is never stored or logged;
  only Whisker's token set is kept on the hub. The page sends it once and clears the field.
- `POST /api/homebody/litter/sign-out` takes no value. Home origin only. Answers the full status document.
- `POST /api/homebody/litter/command` takes `{"action", "value"}` and answers the full status document once
  Whisker accepts it (the next poll is made due at once). Nothing is retried, by the hub or the page.

| `action` | `value` |
|---|---|
| `clean` | none |
| `reset_drawer` | none |
| `night_light_mode` | `"on"`, `"off"` or `"auto"` |
| `night_light_brightness` | integer 0 to 100 |
| `panel_lock` | bool |
| `sleep_mode` | bool (switches the schedule on or off, keeps the schedule) |
| `wait_time` | integer, one of 3, 7, 15, 25, 30 (minutes) |
| `volume` | integer 0 to 100 |

Values are validated exactly: a bool is never accepted where an integer is wanted, and a value sent with
`clean` or `reset_drawer` is refused. Errors carry a plain `{"error": "<sentence>"}` the page shows as written:

| Status | Meaning |
|---|---|
| 200 | done (a command answers the status document) |
| 400 | invalid action or value; a sign-in with a missing or over-long email or password ("Enter the Whisker email and password.") |
| 401 | sign-in refused ("Whisker did not accept that sign-in"), or the stored sign-in lapsed (the page offers sign-in again) |
| 403 | missing guard header; sign-in or sign-out from the tunnel; a tunnel command without the Access email header |
| 404, 405 | unknown litter path; a method other than POST |
| 409 | signed out; the box is offline (also while `link.ok` is false or `robot` is null); `sleep_mode` while sleep differs by day ("Sleep mode differs by day ...") or when the robot has no schedule to switch |
| 413 | body over 64 KB ("The request is too large.") |
| 429 | over 5 sign-in attempts in 10 minutes, or over 10 commands a minute (all origins) |
| 500 | the hub could not keep the sign-in (the token file could not be saved) ("The hub could not keep the sign-in.") |
| 502 | Whisker refused the command, or could not be reached ("Whisker could not be reached.") |
| 504 | Whisker did not confirm in time; the control stays pending until the next poll settles it |

*Litter origin rules.* The origin is the same `X-Snaphouse-Origin` value described above; the existing
`/api/homebody/` nginx block already routes the litter paths, so there is no routing change. Sign-in and
sign-out are `home` only, so the Whisker password is never typed through the tunnel. Commands are allowed from
the tunnel, but a request marked `tunnel` must carry `Cf-Access-Authenticated-User-Email` (only a four
character HMAC tag of it is kept, in homebody's audit log). Sign-in, sign-out and commands are audited with
origin, actor tag and result, never an email, address or password.

*Litter page polling.* Suggested pace, following the garage pattern: read `homebody.json` every 15 s while the
litter card shows and once a minute elsewhere, and after a command every 2 s for up to 25 s (the command cap)
or until the document changes. homebody itself polls Whisker every 30 s (the robot and activity) and every
15 minutes (pets), but a command makes the next poll due at once.

*Litter page half (snaphouse).* The Litter tab (phone, desktop and panel), the desktop Home chip and the Settings
sign-in read this contract only through `litter-model.js` (`parseLitterText` for the block, `commandBody` for the
command table, `signInBody` for sign-in). The page sends a command once and never retries it, shows the hub's
`error` sentence as written for a refusal, treats 504 as pending until the next poll settles it, puts the control
back on any other error, and clears both sign-in fields after every sign-in request. It polls at the pace above and
needs no new field: any change to the block's shape or the command table updates the fixture, `litter-model.js`
and its tests together. UI copy never says Litter-Robot, homebody or API; Whisker appears only in homebody's own
sentences and in the Settings sign-in section.

*Litter sample fixture.* The sample document lives in homebody's `tests/fixtures/litter_status_sample.json`,
with a byte copy at `tests/js/fixtures/homebody-litter.json` in this repo. The two must change together:
homebody's test builds the document from the real code and compares it with its sample, and this repo's
`litter-fixture.test.js` pins the key sets of the copy.

With no enabled people in `local.toml`, occupancy stays unknown and nothing is ever commanded. The
hub's `homebody-update` path restarts `homebody-matter homebody`, the same unit names the role
installs. The on-device check `homebody_status.sh` needs the unit active and `/homebody.json` served
as a JSON object (it retries 45 s for the first write, then fails naming the missing part).

## Hub contract v1 (snaphouse and homelab)

Design: section 6 of the homelab-as-code design (the homelab repo is the consumer; snaphouse never reads its
files). The hub (`house`) applies the `hub_contract` role right after `selfupdate` (its reload script is installed earlier, by a `site.yml` pre_task), and installs a small
versioned seam so homelab can add whole nginx `server {}` blocks without touching snaphouse's config. Pis do
not apply it. The change is inert while `homelab.d` is empty: the include matches no file and every reload is
the same test and reload as before.

Files:

- `/etc/snaphouse/contract` holds `house_contract=2` (`house_contract_version` in `vars/all.yml`). Homelab's
  preflight needs the file present and the number at least 1 for nginx drop-ins and at least 2 for the
  maintenance hooks below. Version 2 only adds the hook directories; every v1 file is unchanged.
- `/etc/nginx/homelab.d/`, root-owned 0755, empty by default. Homelab owns every file in it, one
  `<service>.conf` per service, each holding only complete `server {}` blocks keyed by `server_name` on port 80,
  with upstream names prefixed `homelab_`. A drop-in includes nothing from outside its own file and never uses
  `$snaphouse_*` variables or snaphouse snippets (the lesson of snaphouse #249 and #250).
- `/etc/nginx/conf.d/homelab-include.conf` is the single line `include /etc/nginx/homelab.d/*.conf;`. Debian
  includes `conf.d` at http level, which is why a drop-in may be a whole server block.
- `/usr/local/sbin/house-nginx-reload` is the only way anyone reloads nginx on the hub. Every snaphouse nginx
  reload handler on the hub calls it; the Pis keep the plain service reload.
- `/etc/snaphouse/maint.d/pre-reboot.d/` and `/etc/snaphouse/maint.d/post-boot.d/` (contract v2, root-owned 0755,
  empty by default; see "Maintenance window and hooks" below). Homelab owns every file in them.
- `/etc/snaphouse/verify.d/hub_contract.sh` checks that the files and directories above exist.

Reload exit codes (part of the contract):

| Code | Meaning |
|---|---|
| 0 | `nginx -t` passed and nginx was reloaded. |
| 3 | `nginx -t` failed only because of `homelab.d`. Its `*.conf` files were moved to `/var/lib/homelab/quarantine/<timestamp>/`, nginx then tested clean and was reloaded. Callers treat 3 as success and report it. |
| 1 | The config is broken for a reason outside `homelab.d`, the reload itself failed, or the lock could not be taken. Nothing changed: anything moved aside is put back. |

Order inside the script: take the lock, `nginx -t`; on failure move the drop-ins aside, `nginx -t` again; a pass
means quarantine, reload, exit 3; a fail means restore, exit 1. Snaphouse's updater treats 3 as success, so a
homelab fault cannot stop the house audio updater.

Lock: `/run/lock/house-apply.lock`. Since the maintenance window every host's `snaphouse-update.service` (not only the hub's) runs
`flock --timeout 1200 --conflict-exit-code 75 /run/lock/house-apply.lock /usr/bin/env HOUSE_APPLY_LOCK_HELD=1
/opt/snaphouse/bin/snaphouse update`, with `SuccessExitStatus=75` (a tick that waited 20 minutes is a clean
skip) and `TimeoutStartSec=40min`. `HOUSE_APPLY_LOCK_HELD=1` tells the script the caller already holds the lock;
without it the script takes the lock itself, so a hand run waits its turn. The homelab updater and the weekly
maintenance window use the same lock (the window takes it itself, in Python, and waits up to 30 minutes).

## Maintenance window and hooks (contract v2, snaphouse and homelab)

Design: `orchestration-notes/maint-windows/design.md` in the smart-home notes. Every Debian host (`house`,
`office`, `nightstand`, `panel`) applies the `maint` role. One night a week a systemd timer runs
`snaphouse maint run` (`lib/snaphouse/maint.py`): it takes `/run/lock/house-apply.lock`, snapshots the installed
versions to `/var/lib/snaphouse/maint/pre-<date>.txt`, runs `apt-get update` and `dist-upgrade --force-confold` over every
source the host already has, within its release (never editing sources; a simulated `Remv` stops the window with an alert; the file `/var/lib/snaphouse/maint/paused` skips it; the Docker engine stack is held for the window on the hub), reboots once when `/run/reboot-required` is set, and reports to ntfy
(`lib/snaphouse/notify.py`). After the reboot `snaphouse-maint-verify.service` runs `snaphouse maint verify-after-boot`:
it waits for the host to settle, runs `snaphouse verify` and the post-boot hooks, and when the checks fail it reinstalls
the replaced package versions with `dpkg -i` once and reboots once. The files come from `/var/lib/snaphouse/maint/rollback/<date>/`,
saved before the upgrade from `apt-get -s dist-upgrade` (the cached `.deb`, else `dpkg-repack`; the last two windows are kept),
because repos drop old versions after `apt-get update`. A stamp
(`rollback-done`) stops a second rollback; the next failure alerts that the owner is needed.

The role ships disabled (`maint_enabled: false` in `vars/all.yml`): units and settings (`/etc/snaphouse/maint.json`)
are installed, and the timer is stopped and disabled. The apt config that keeps downloaded debs
(`/etc/apt/apt.conf.d/53snaphouse-maint`) exists only while `maint_enabled` is true; disabled, the role removes it so the
daily security updates do not pile up cached packages. Slots (`maint_slots`, Tuesday, `Persistent=false`): office 02:00, nightstand 02:20, panel 02:40, house
03:00, each before that host's daily reboot. Hard stop 05:00 (`maint_hard_stop`): a window that starts later is skipped
with an alert. Daily unattended-upgrades is unchanged (Debian-Security only), and a window cancels its own pending
daily reboot with `shutdown -c` before it reboots itself.

Hooks (the hub only, directories made by `hub_contract`; homelab drops executables in them, snaphouse never does):

| Directory | When | Exit codes |
|---|---|---|
| `/etc/snaphouse/maint.d/pre-reboot.d/` | before the window reboots the hub, in name order | 0 go. 75 means busy: the reboot waits and the hooks run again until `maint_reboot_defer_until` (04:30), then the reboot is skipped and an alert is sent. Any other nonzero is logged and ignored. |
| `/etc/snaphouse/maint.d/post-boot.d/` | after the hub is back and its own checks ran | Nonzero alerts. It never triggers a rollback. |

The hub always sends "hub rebooted, the app needs unlocking" after a window reboot. A hook that hangs is killed after its
timeout and counts as an ordinary failure.

ntfy (settings only in the untracked `/etc/snaphouse/local.yml`: `ntfy_url`, `ntfy_token`, `ntfy_alert_topic` default
`homelab-alerts`, `ntfy_log_topic` default `house-maint`). Alerts go to the alert topic. One record per window, scan or
watch goes to the log topic at priority min:

```json
{"v": 1, "host": "office", "kind": "maint", "ts": "2026-12-29T02:14:03Z", "ok": true, "upgraded": 12,
 "rebooted": true, "rolled_back": false, "cve_high": 0, "disk_pct": 41}
```

`kind` is `maint`, `scan` or `watch`; `host` is the machine's own name. A send that cannot reach ntfy goes to a spool
(`/var/lib/snaphouse/notify-spool`, 50 messages, never the URL or token) and is flushed on the next send. The caller
never fails because of ntfy.

Watch and scan records. `snaphouse-watch.timer` (every 10 minutes) and `snaphouse-scan.timer` (Monday 12:00) ship
disabled with the window (`maint_enabled`). A `watch` record is sent only when a disk or memory alert or recovery goes
out (`ok` false for an alert, true for a recovery, `disk_pct` the reading); a `scan` record goes out every run
(`ok` false when a tool failed, `cve_high` the number of open high urgency findings, `disk_pct` 0). The other fields
keep their values from the `maint` record (`upgraded` 0, both booleans false). Alerts: disk over 85 percent (high, once
a day), sustained memory trouble (high, once per episode, then a default priority recovery), new high severity scan
findings (high), "scan incomplete" (default). The homelab summary may read the `scan` and `watch` records like any
other. Scan covers Debian packages through `debsecan` (no data for Raspberry Pi packages) and, on the hub, running
container images through `trivy`.

Tests: `test_notify.py`, `test_maint.py`, `test_maint_rollback.py`, `test_maint_role.py`, `test_watch.py`, `test_scan.py`, `test_maint_scan_role.py`, and `tests/container/maint.sh`
(real apply per host, run by `run.sh`).

Reserved ports: `9100-9199` belong to homelab (9100 is its status listener, serving its own `/status.json` and
`/targets.json`, never snaphouse's). Ports 53 (DNS) and 2222 (Forgejo SSH on the LAN) are also reserved for
homelab. Snaphouse's own ports stay below that block (see `vars/all.yml`, 8781 to 8788 and 7000).

Tests: `test_hub_contract_role.py`, `test_house_nginx_reload.py` (fake nginx), `test_hub_reload_wiring.py`,
`test_role_order.py`, and `tests/container/hub_contract.sh` (real nginx and flock, run by `run.sh` for the hub).
Rollback is reverting the change; the hub self-updates back. The files the role installed stay on disk until
removed by hand, which is harmless.

## Music (hub service and Mac helper)

Design: `docs/superpowers/specs/2026-12-04-apple-music-hub-design.md`. Apple Music from the house page: a helper on the Mac
mini (signed Swift host plus a stdlib Python child) uploads a library index and covers to the hub, long-polls the hub for
commands and reports player state. The hub service `snaphouse-music` (role `hub_music`, hub only) stores the index, answers
browse and search from its own copy, relays commands and refuses them at once when the helper is not polling. Nothing
listens on the Mac. There is no wake: the Mac is kept awake, and an unreachable Mac shows a clear message.

**Origin.** Every route below, reads and static files included, needs `X-Snaphouse-Origin: home` (nginx sets it from the
homebody `$snaphouse_origin` map and always overwrites it; a missing header means the tunnel and gets 403
`{"error": "Music can only be used from the home Wi-Fi.", "code": "home_only"}`). Page writes also need
`X-Snaphouse: 1`. Helper routes need `X-Snaphouse-Music: <secret>`; a missing and a wrong secret get the same 403, no
secret file on the hub reads as not set up and answers 404, and after 5 wrong secrets within a minute every helper route
answers 429 for the rest of that minute (a request with no secret header is never counted).

**Ids.** Music persistent IDs, 16 uppercase hex characters (`^[0-9A-F]{16}$`). Albums and playlists share the id space; the
route says which. A `cover` is `/music-covers/<hash>.jpg` or null.

- `Album` = `{"id", "title", "artist", "year": int|null, "cover": str|null, "added": iso|null, "played": iso|null}`.
- `Playlist` = `{"id", "name", "track_count": int, "cover": str|null, "pinned": bool}`.
- `Track` = `{"id", "n": int, "title", "artist", "seconds": int}`.

**Page routes** (GET reads; POST writes carry `X-Snaphouse: 1`):

| Route | Reply |
|---|---|
| `GET /api/music/status` | `{"helper": {"online": bool, "last_seen_s": int or null}, "indexed": bool, "rev": int}` |
| `GET /api/music/home` | `{"recent_played": [Album], "recent_added": [Album], "pinned": [Playlist]}`, each at most 20 |
| `GET /api/music/search?q=<text>` | `{"albums": [Album], "artists": [{"id", "name", "album_count"}], "playlists": [Playlist]}`, each at most 24. `q` is trimmed, at most 80 characters, matched literally, case and accent insensitive, every token a word prefix. Empty gives three empty lists. |
| `GET /api/music/playlists` | `{"playlists": [Playlist]}` |
| `GET /api/music/albums/<id>` and `GET /api/music/playlists/<id>` | `{"id", "title", "subtitle", "cover", "tracks": [Track]}`; unknown id is 404 |
| `GET /api/music/artists/<id>` | `{"name", "albums": [Album]}` |
| `POST /api/music/pinned` `{"ids": [str]}` | `{"pinned": [Playlist]}`; at most 12, playlist ids only, else 400 |
| `POST /api/music/command` | waits at most 8 s for the helper's ack, then `200 {"ok": true}` or `{"error": "<sentence>", "code": "<code>"}` |
| `GET /music-state.json` | the state document below; `Cache-Control: no-cache` |
| `GET /music-covers/<hash>.jpg` | the cover; `Cache-Control: public, max-age=86400` |

Command bodies: `{"action": "play", "kind": "album"|"playlist", "id", "track": id|null, "shuffle": bool}`,
`{"action": "play_next", "kind", "id"}`, `{"action": "pause"|"resume"|"next"|"previous"|"clear_queue"}`,
`{"action": "shuffle", "on": bool}`, `{"action": "repeat", "mode": "off"|"all"|"one"}`. One command is pending at a
time; a newer one replaces it and the older request gets 409 `superseded`, which the page ignores.

Command errors (sentence is shown as written; the code never is): 503 `helper_offline` "The Mac is not responding.",
504 `helper_timeout` "The Mac did not answer. Try again.", 409 `not_found` "That is no longer in the library.", 409
`output_missing` "The house speakers are not available to the Mac.", 409 `mac_busy` "The Mac could not do that right
now.", 400 `bad_request`, 403 `home_only`.

**State document** (`music-state.json`, written by the hub from the helper's last state post):
`{"version": 1, "online": bool, "updated_at": iso, "playing": bool, "paused": bool, "shuffle": bool, "repeat":
"off"|"all"|"one", "track": {"id": str|null, "position_s": number, "duration_s": number}|null, "context": {"kind", "id"}|null,
"up_next": [{"kind", "id", "label"}]}`. `online` is true while the last poll is under 45 s old; when false every other
field is cleared. The page treats the source as the Mac when `online && playing` and `now-playing.json` has `source` `airplay`;
title, artist, cover, position and play history still come from the AirPlay metadata path, which is unchanged.

**Helper routes** (secret header):

| Route | Notes |
|---|---|
| `GET /api/music/helper/poll?after=<seq>` | holds up to 25 s, `{"commands": [{"seq": int, <command body>}]}`; each poll refreshes `last_seen_s` |
| `POST /api/music/helper/ack` `{"seq", "ok": bool, "code": str or null}` | the code is one of the command error codes above |
| `POST /api/music/helper/state` | the state document's fields without `version`, `online`, `updated_at`; at most 16 KB |
| `GET /api/music/helper/rev` | `{"rev": int}` |
| `POST /api/music/helper/index` | `{"mode": "full"|"delta", "base_rev": int|null, "albums": [IndexAlbum], "removed_albums": [id], "playlists": [IndexPlaylist], "removed_playlists": [id]}` gives `{"rev": int}`; a delta whose `base_rev` is not the hub's rev gets 409 `resync`; at most 32 MB |
| `PUT /api/music/helper/cover/<hash>` | JPEG at most 200 KB; `<hash>` is 40 hex, the SHA-1 of the body, checked by the hub |

**Other errors.** Every refusal is `{"error": "<sentence>", "code": "<code>"}`: 400 `bad_request` (a malformed or oversize
body, a missing `Content-Length`, a body that arrives too slowly; the sentence names the problem and never echoes the
body), 403 `forbidden` "That request is not allowed." (a missing or wrong helper secret, the same body for both, and a
missing `X-Snaphouse: 1` on a page write), 404 `not_found` "Not found." (an unknown route or id), 404 `not_set_up` "Music
is not set up." (a helper route while no secret exists on the hub), 405 `method_not_allowed` "That method is not allowed
here.", 429 `limited` "Too many tries. Wait a minute." and 500 `error` "Something went wrong.". The page shows the
sentence and never the code.

**Helper timing.** The hub marks the Mac offline after 45 s without a poll, and a full index upload can take up to 120 s,
so the helper must keep polling while it uploads a large index (the poll runs on its own thread, never queued behind the
upload). It uploads covers before the index and never in parallel with it, so an index never names a cover the hub has
not stored; the hub deletes cover files no index entry names once an index is accepted.

`IndexAlbum` = `Album` plus `"cover_hash": str|null` and `"tracks": [Track]`. `IndexPlaylist` = `Playlist` without `pinned`,
plus `"cover_hash"` and `"tracks": [Track]`. Pinned playlists are a house setting stored on the hub (`pinned.json`), never in
the index.

**Privacy.** The index is personal data. It lives in `/var/lib/snaphouse/music/` (0700, the `music` user); covers are
served from `/var/lib/snaphouse/public/music/covers/`. Logs and error bodies carry counts, ids, status codes and the fixed
codes above, never a title, an artist, a playlist name or the secret. The secret is separate from the Claude feed secret and
is created with `snaphouse music setup` (shown once, on a terminal), replaced with `snaphouse music rotate`.

**Mac helper.** `tools/mac-music/`, installed by the owner by hand (never from an agent session). The launchd program is a
small signed Swift host (bundle id `app.snaphouse.music-host`) that reads the library with iTunesLibrary and runs Music
scripts, and spawns the Python helper as its child over a pipe. The host is rebuilt only when its source changes, because an
ad hoc signature is tied to the binary and a rebuild asks the owner to allow it again. Play next is a queue the helper
keeps itself (no playlist is added to the owner's library): it starts the next queued item when the current one ends,
which never happens while repeat is on.

## Feature type to surface

| Change | snaphouse | nightstand |
|---|---|---|
| New audio source or metadata field | stream config, metadata into stream properties, room picker if shown there | parser, fixture, screen if shown |
| New screen using house data | API already exposes it? If not, add it | screen module, rule, fixture, preview |
| New screen using outside data only | N/A | screen module, rule, fixture, preview |
| Art share change | share config, this doc | sync config |
| New device or hostname change | inventory, bootstrap, this doc | hub address default if the hub moved |

## Definition of done (cross-repo)

A cross-repo feature is done only when every slice of its surface has landed and
is documented. At design, list the surface per repo; at finish, verify each slice
(or mark N/A); a deferred slice must be stated and tracked, never silently missing.
The request-template checklist in each repo enforces this. The
`cross-repo-completeness` skill automates the check.
