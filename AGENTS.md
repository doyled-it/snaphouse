# AGENTS.md

Guidance for coding agents working in `snaphouse`. Read this before making
changes. It is the short version; the full design is in
`docs/superpowers/specs/2026-11-06-snaphouse-design.md` and the cross-repo
contracts are in `docs/cross-repo-features.md`.

## What this repo is

Synced whole-house audio on Snapcast across three rooms: a ZimaBlade hub
(`house`, living room) and two Raspberry Pis (`office`, `nightstand`).
The repo is the whole system written down. Each machine applies this repo to
itself with Ansible in pull mode: a systemd timer fetches `main`, runs
`site.yml` with `connection: local`, runs `snaphouse verify`, and falls back to
the last-good commit if the apply or verify fails.

## The hard rules

- **No identifying data in the repo, ever.** No MAC or IP addresses, Wi-Fi
  details, usernames, real names, or home location. These live only in the
  untracked `/etc/snaphouse/local.yml` (shape shown by `local.example.yml`). The
  same rule covers web requests and search queries made while working here: do
  not put the household's details into them. `tests/python/test_hosts.py`
  enforces the no-MAC, no-private-IP part on `vars/` and `local.example.yml`.
- **No em dashes** in code, comments, docs, commit messages, or UI text.
- **No inbound access from the internet, except one tunnel.** No port forwards
  and no cloud-hosted control. The single exception is one Cloudflare Tunnel
  behind Cloudflare Access (approved users only). It
  may reach only the web server on the hub, never another port or machine. The one
  planned exception, once the Forgejo issue in the homelab repo lands: Forgejo's SSH on the
  LAN (port 2222) is reached remotely with `cloudflared access ssh` behind Access. It is
  the single exception to the web-server-only rule. Forgejo's web hostname still goes
  tunnel to nginx on port 80 and never to a Docker port. What a
  tunnel request may do is decided by the `X-Snaphouse-Origin` header (`home` or
  `tunnel`) that nginx sets on `/api/homebody/` and always overwrites; a missing
  header means tunnel (`roles/homebody_bootstrap`, contract in
  `docs/cross-repo-features.md`). A third value, `member`, means a tunnel request whose
  Cloudflare Access token the hub verified itself (see "One address for the house page" below);
  every origin consumer treats `member` like `home` except the garage door (remote rules) and
  counting a phone (`home` only). Outbound is limited per machine (GitHub, OS mirrors,
  NTP; the hub (`house`) also reaches the now-playing cover-lookup catalogues:
  `itunes.apple.com` and the `*.mzstatic.com` artwork CDN (podcasts, and music
  covers, which Apple answers before MusicBrainz), `musicbrainz.org`,
  `coverartarchive.org` and the `archive.org` hosts it and Open Library covers
  redirect to, `openlibrary.org`, `covers.openlibrary.org`; the hub also reaches
  `geocoding-api.open-meteo.com` to resolve a typed weather city to coordinates;
  the hub's board preview service also fetches a forecast from `api.open-meteo.com` (GET, keyless, at most one
  fetch per 15 minutes, only while a draft with a weather slot is previewed, city-centre coordinates only);
  the hub's homebody Matter controller (python-matter-server) also fetches the
  Matter PAA root certificates from the CSA Distributed Compliance Ledger
  (`on.dcl.csa-iot.org`) and GitHub (`api.github.com` and
  `raw.githubusercontent.com`, the project-chip development certificates);
  the hub also fetches the Access team's public signing keys from
  its `cloudflareaccess.com` team domain (GET `/cdn-cgi/access/certs`, https, no redirects,
  at most once an hour);
  the hub also pulls its pinned AirPlay 2 receiver image from Docker Hub
  (`registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`);
  the hub also reaches the garage door board on the LAN (TCP 6053) and
  the ntfy server (named only in local config);
  the hub also pulls trivy's vulnerability database from `ghcr.io` (and its blob host
  `pkg-containers.githubusercontent.com`) for the weekly scan, and every Debian machine's `debsecan` reads Debian's
  security tracker at `security-tracker.debian.org` (GET, https, once a week);
  homebody's litter module also reaches Whisker for the litter box account:
  `ub.prod.iothings.site`, `pet-profile.iothings.site` and Cognito's sign-in endpoint
  `cognito-idp.us-east-1.amazonaws.com`;
  the hub's boards service also fetches the owner's private calendar links from
  `calendar.google.com` and `calendar.proton.me` only (allowlisted in code, https, at most 3
  redirects and only to those two hosts);
  the hub's printer reader also reaches the Bambu printer on the LAN, TCP 8883 only (listen-only
  MQTT over TLS; the address is a private or link-local one named only in
  `/var/lib/snaphouse/boards/printer.json`);
  plus nightstand's list on the `nightstand` host). Lookup requests carry only
  track, show, book, artist, or typed place names and a User-Agent naming the
  public repo.
- **TDD.** Write the failing test, watch it fail, implement, watch it pass. Run
  the focused test while iterating and the full suite before committing.

## Layout

```
ansible.cfg            local-only defaults
site.yml               the one play; applies snaphouse_hosts[snaphouse_host].roles in order
vars/hosts.yml         per host: roles, room_label, host_id, output, latency_ms
vars/all.yml           shared settings (update cadence, reboot times, stream names)
local.example.yml      documented placeholders for /etc/snaphouse/local.yml
bootstrap.sh           first run on a fresh machine (root); --host <key> names it first
bin/snaphouse          CLI: pair | verify | status | update
lib/snaphouse/         Python behind the CLI (status, update, pairing, metadata, ...)
roles/<name>/          one role per capability; empty roles are filled task by task
tests/python/          pytest (uv)
tests/js/              node --test (room picker model)
tests/container/run.sh container apply of site.yml for every host
.github/workflows/ci.yml
```

## How a machine selects its config

`site.yml` targets `localhost`. `snaphouse_host` defaults to the machine's
hostname and can be overridden with `-e snaphouse_host=<name>` (the container
check does this to exercise every host). The chosen host's `roles` list comes
from `snaphouse_hosts[snaphouse_host]` in `vars/hosts.yml` (the top-level key is
`snaphouse_hosts`, not `hosts`, because `hosts` is an Ansible reserved keyword)
and is applied in order; the first three are always `common`, `web`,
`selfupdate`. Tag every hardware task `hardware` and every service start or
restart `service`, so the container check can skip them.

Because selection is by hostname, a machine must already be named after its
inventory key before the first apply. A repurposed machine still carrying
another name (the ZimaBlade shipped as `casaos`) is named with
`bootstrap.sh --host <key>`, which validates the key against `vars/hosts.yml`
and sets the hostname before applying.

## Frames and the `frame_hardware` flag

A frame host is one whose `roles` include `nightstand_bootstrap` (currently
`nightstand` and `office`). The hub lists every such host in its frame inventory,
so the room-picker page shows it as a frame and the house-status timer
republishes it under `/frames/<id>/` (offline until a real frame answers).

Whether a frame host actually installs the nightstand frame app is a separate,
per-host boolean: `frame_hardware` in `vars/hosts.yml`. `nightstand_bootstrap`
installs nothing (no clone, no installer, no service, no verify check, just a
debug line) where `frame_hardware` is `false`. This keeps a frame host's
self-update from running nightstand's installer before the display is wired: a
host can be in the frame list first and gain its hardware later (the office Pi 5
ran its audio with `frame_hardware: false` until its Inky was attached). When the
display is attached, flip that host's `frame_hardware` to `true` in a one-line PR;
its next self-update then clones and installs the frame app.

## Per-frame art settings

`art-control.json` keeps `settings` (shared `rotate_minutes`, `folders_enabled`, `min_aspect`,
`ente_seen`) and gains `frames: {"<frame id>": {rotate_minutes, folders_enabled}}`
(`lib/snaphouse/artlib.py`, contract in `docs/cross-repo-features.md`, "Art control file"). A frame
has an entry only after its first per-frame write (`POST /api/art/settings` with `frame`, or
`/api/art/folder/enable` with `frame`), which copies the shared values first; before that it follows
shared, and the hub publishes no entry for it. The shared keys are always written as before so older
frames keep working. A new Ente album is appended to shared and to every existing entry once
(`_reconcile_ente`, guarded by `ente_seen`), rename and folder delete update every entry, and
`min_aspect` is refused with a `frame`. Opening a folder from Gallery home always starts at page one (`galleryRoute`'s
`fromHome`), and a folder switch 404 whose sentence is "There is no frame with that id." reads "That frame is not set up
any more. Reload the page." instead of a removed folder (`frameArtError`). The art index lists `folders[].frames` (frame id to that
frame's switch, only for frames with an entry). Tests: `test_artlib.py`, `test_artadmin.py`.

## The AirPlay 2 receiver is a pinned container

The hub's AirPlay input is the official `mikebrady/shairport-sync` image (5.x,
AirPlay 2 with NQPTP), pinned by tag and digest in `vars/all.yml`
(`shairport_image_*`), run by `snaphouse-airplay-in.service` as `docker run --rm`
with host networking and `--device /dev/snd`. It replaces Debian's AirPlay 1
shairport-sync package, which the `hub_input` role removes. It plays into
`hw:Loopback,0,1` directly at 44100 S16_LE stereo (the container has no host ALSA
config, so there is no plug device) and writes the same metadata pipe,
`/run/snaphouse/airplay-metadata`, that `airplay_meta.py` reads. RTSP is on 7000
(`airplay_rtsp_port`); the verify check probes it.

**Never run the image with the host D-Bus mounted unless `ENABLE_AVAHI=0`.** With
it unset, its startup launches its own `dbus-daemon`, which destroyed the host's
system bus socket (issue #138). The unit sets `ENABLE_AVAHI=0` and mounts the
host's `/run/dbus` and `/run/avahi-daemon` (at both `/run` and `/var/run`) so the
image advertises through the host's avahi; `tests/python/test_hub_input.py` pins
the pairing. The docker install and image pull are tagged `hardware`/`service`, so
the container apply skips them. To bump the image, change the tag and digest
together.

## Snapserver inputs hold through speech pauses

The two alsa sources in `roles/hub_input/templates/snapserver.conf.j2` (AirPlay
and Bluetooth) set `idle_threshold` from `snapserver_idle_threshold_ms` in
`vars/all.yml` (10000 ms). snapserver's 100 ms default reads the digital silence
between spoken sentences as the stream stopping, which flaps the House meta
stream and chops every room during audiobooks and podcasts (issue #90). Ten
seconds keeps speech pauses as playing while a real stop still goes idle;
`tests/python/test_hub_input.py` pins the parameter on both sources.

## Bluetooth signal log

While a phone plays into the hub over Bluetooth, `snaphouse-bt-signal.service` (`lib/snaphouse/btsignal.py`, unit
installed by `hub_input`, check in `hub_input.sh`) logs the link quality, so a dropout can be told apart as range or
interference (the 2026-12-14 cut-out left no record). It is read only: it never touches the audio path, buffers or
snapserver. It reads `bt_receive_adapter` from `local.yml`, lists that adapter's connected devices with
`bluetoothctl devices Connected` every 10 s, and while one is connected samples it every 5 s with
`btmgmt --index N conn-info <addr>` (N from `resolve_adapter`). Formats were checked against the BlueZ 5.66 source
(Debian 12; Debian 13's BlueZ 5.82 is expected to print the same, not yet checked on the device). With nothing connected it does one `bluetoothctl` run every 10 s and nothing else. It runs as root (the
mgmt socket needs CAP_NET_ADMIN), boxed in by systemd (`ProtectSystem=strict`, no writable paths).

Journal lines (tag `snaphouse-bt-signal`; the phone's alias is logged, its address never is):

```
bt-signal: start device="Pixel"
bt-signal: sample device="Pixel" rssi=-62 tx_power=4 max_tx_power=12
bt-signal: end device="Pixel" samples=120 rssi_min=-80 rssi_median=-65 rssi_max=-50
```

`rssi=unavailable` means `btmgmt` failed that time; a value the kernel does not know (127) reads `unknown`. The `end`
line counts only usable RSSI samples (`samples=0` when none). Read the last hour with
`journalctl -t snaphouse-bt-signal --since "-1h"`. Tests: `tests/python/test_btsignal.py`.

## Phone pairing runs in one long-lived bluetoothctl session

The inbound pairing window (`run_pairing_window` in `lib/snaphouse/pairing.py`)
runs the whole open in ONE long-lived `bluetoothctl` process: it registers the
DisplayYesNo agent, makes it the default, and only then (in that same session)
selects the receive adapter and turns pairable and discoverable on. With BlueZ
`AlwaysPairable=false`, setting pairable in a throwaway session and then spawning
a separate agent dropped bondable the moment that first session's agent went
away, and every phone got "Pairing Not Allowed (0x18)" (issue #128). Keep the
agent and the pairable/discoverable state in the same process; do not split them.
`test_pairing.py::test_open_commands_all_go_to_one_session_with_pairable_after_default_agent`
is the regression pin, and the bluez-side `discoverable-timeout` is set to the
window length so the adapter stops advertising even if the process dies (BlueZ 5.66
has no `pairable-timeout` command in the main menu, so pairable is closed by the
cleanup only).

Nothing is sent until bluetoothctl has connected to bluetoothd (issue #176): while
it prints "Waiting to connect to bluetoothd..." it silently drops every command, so
no default agent was set and bluetoothd declined each phone's passkey ("incorrect
PIN"). `run_pairing_window` starts the reader first, waits (bounded by
`READY_TIMEOUT`) for "Agent registered", sends `agent` and `default-agent`, then
waits for "Default agent request successful" before selecting the adapter and
turning pairable/discoverable on. "Agent is already registered" is fine. If either
line never arrives it raises `PairingNotReady` (the web service reports "Pairing
failed.", the CLI exits non-zero) and the finally still closes the adapter.

The web half is the `snaphouse-pairing` service (`lib/snaphouse/pairservice.py`,
`roles/hub_pairing`): a stdlib loopback HTTP API nginx proxies at `/api/pair/`,
on the hub only (a non-empty `bt_receive_adapter`). It is a separate service from
the art admin one because pairing needs BlueZ rights (register an agent, set
adapter properties) that the `art` user must not have; the stock Debian BlueZ
D-Bus policy grants those to root only, so the pairing service runs as root and is
hardened by systemd instead. The port is pinned in `vars/all.yml` (`pairing_port`),
shared by the unit and the nginx proxy. A window opened over the web accepts the
FIRST pairing request itself and declines later ones (the person pairing is the one
holding the phone, and Android drops its dialog when they switch to the browser to
read a code), trusts the device, and closes; the state is never `confirm`, and
`POST /api/pair/confirm` always answers 409. The CLI keeps its interactive confirm.
The page side is `roles/room_picker/files/site/pair-controller.js` (the view in
`rooms.js` is a thin renderer over it): every request has a deadline, a poll never
waits for a POST in flight, and a poll answered after an action is dropped, so one
stalled request can never freeze the buttons until a reload
(`tests/js/pair-controller.test.js`). The room-picker nginx `location /` sends
`Cache-Control: no-cache` so the HTML and its ES modules always load as one set.
Never log or return the phone's or the adapter's address; the phone's name is
returned only on the LAN page.

## Bluetooth devices list and stale pairings

Settings also lists the phones paired to the hub (`lib/snaphouse/pairdevices.py`,
served by the pairing service at `GET /api/pair/devices`, with guarded
`POST /api/pair/devices/disconnect` and `/forget`). Each device's `id` is an HMAC
of its address under a per-host secret in `/var/lib/snaphouse/pairing` (mode 0700,
the only path the otherwise read-only unit may write), so no address is ever
returned or logged; `last_connected` is stored there by id, sampled on each
request and every 30 s. The page side is `devices-controller.js` over the
`rooms-model.js` helpers, with the pairing section's deadlines and visibility
rule; forgetting asks inline first, then reminds the owner to forget the speaker
on the phone too. In a pairing window, a phone the hub already had paired that
fails authentication (the phone forgot the speaker, the hub kept the key) has its
stale pairing removed once so its next try in the same window succeeds
(`_make_line_handler` in `pairing.py`).

## One address for the house page

The house's public address behaves the same at home and away for people signed in
through Cloudflare Access (design: `docs/superpowers/specs/2026-12-09-one-address-design.md`,
contract in `docs/cross-repo-features.md`, "Request origin"). A phone with a VPN on
reaches the hub through the tunnel even at home, so the hub now verifies the Access token itself.

- **Verifier.** `snaphouse-access` (`lib/snaphouse/accessverify.py`, role `hub_access`, hub only,
  port `access_port` 8788) is a stdlib loopback service. RS256 only, the whole encoded message is
  compared, `iss`, `aud` and `exp` required, 60 s of skew. The team domain and the AUD tag
  (`access_team_domain`, `access_aud`) live only in the hub's untracked `/etc/snaphouse/local.yml` (placeholders in
  `local.example.yml`), never in the repo; the allow list of people lives only in Cloudflare, so the repo holds no
  email. `site.yml` runs `roles/hub_access/tasks/preflight.yml` in `pre_tasks` for any host with `hub_access`: a missing or
  malformed key fails the apply before any role runs (the hub keeps the last good commit; the message names the key and
  never prints a value), and the verifier refuses to start on a malformed one. `tests/python/test_access_role.py` fails if a
  real-looking team domain or a 64 hex `access_aud` appears in `vars/` or the example. Keys are cached 1 h, refetched on an unknown `kid` at most once a minute, kept up
  to 24 h when a refresh fails, then it fails closed. No token and no claim is logged.
- **nginx.** `$snaphouse_origin_base` is the old home-or-tunnel rule. `$snaphouse_origin` is
  `member` only when the base is `tunnel` and `$snaphouse_member` is `1`, which comes from the
  verifier's reply through `auth_request_set` and never from a client header. Every location that
  forwards the origin includes `snippets/snaphouse-member.conf` (the subrequest); file locations
  that used a rewrite-phase `if` include `snippets/snaphouse-gate.conf` instead, because `if` runs
  before `auth_request`. A verifier outage leaves the flag empty: the LAN stays `home`, the tunnel
  stays `tunnel`. `tests/python/test_access_role.py` pins all of it.
- **Consumers.** `artadmin`, `boardpreview`, `musicservice`, `boards` and homebody accept `home` or
  `member`. A new origin consumer must do the same and must sit behind the member snippet.
- **Role order.** `hub_access` installs everything nginx needs for the gate (the origin map, both snippets, the
  internal locations) and sits right after `selfupdate`, before every role that includes them. A role's nginx
  reload fails if its config includes a file a later role installs, and the container apply cannot see it (a fresh
  container runs no nginx), so `tests/python/test_role_order.py` walks each host's roles and fails if any nginx
  include target is installed after a role that could reload with it.

## Health banner, speaker banner and "Not set up yet"

Two banners sit above every tab. The speaker banner ("Can't reach the speakers
right now. Retrying.") shows while the audio server cannot be read and disables
every room control, "Everything off" included, until the next good status read.
The health banner ("A part of the house isn't responding...") never names a
machine. `health-model.js` (`classifyMachines`, `healthMessage`, `speakerBanner`,
tests in `tests/js/health-model.test.js`) holds the rules: a machine whose status
is unreadable is troubled, and so is one whose `verify` is not `pass` or whose
commit is not `main_commit`. The one exception is a machine the inventory marks
`installed: false` in `vars/hosts.yml` that has no status: it is listed in
Settings under "Not set up yet" and raises nothing.

"Never reported" comes from the inventory, not from the page's memory. The
house-status targets file carries each host's `installed` flag and
`snaphouse.housestatus` copies it onto its `machines[]` entry in
`house-status.json`, so a machine that dies stays flagged after every reload.
Flip `installed` to true (or delete it) in a one-line PR when the host is built,
like `frame_hardware`. Settings holds Phones only (pair, paired phones) plus that
list. UI copy never says snapserver, pairing service, hub or a host name outside
Settings.

## Page navigation

The room-picker page has no drawer. A `<nav aria-label="Pages">` of tabs
(Listen, Frame, Gallery, Climate, Garage, Litter, Settings) is fixed to the bottom on a phone
and becomes a vertical left rail in the 800x480 kiosk media query. The URL hash
is the screen: `#listen` (home), `#frame` and `#frame/<id>`, `#gallery`, `#gallery/folder/<name>`
(one folder's grid) and `#gallery/<id>` (the viewer),
`#climate`, `#garage`, `#litter`, `#settings`. `#art` and `#art/...` (including `#art/folder/<name>`) are aliases of `#gallery`. The
rules are pure in `nav-model.js` (`resolveScreen`, `visibleTabs`,
`frameTabVisible`, tests in `tests/js/nav-model.test.js`); `rooms.js` applies
them on load and on `hashchange`, and rewrites the hash with `replaceState`
when it was an alias or a hidden screen, so Back never lands on it. The current
tab carries `aria-current="page"`.

Frame content is, top to bottom: the frame switcher (two or more frames), the
mirror, Back / Next, **Keep showing this** (one tap pins the current image until
unpinned via `keepShowingBody`, then the button reads Unpin and an unpin gives an
Undo toast through `repinBody`; "For how long..." opens the full what and how-long
choice; the whole control is gone without `frame-control.json`), the art history,
then the autosaving frame settings. A history row opens the Gallery viewer at
`#gallery/<id>` with `viewerState(..., "history")` (state `viewerKind`): the same
Show on the frame, Keep it there, Move to folder (the viewer follows the new id)
and Move to trash (with an Undo toast; there is no history-only removal), and the
title links to the catalogue page when the piece has one; Back returns to the Frame
tab. While the frame shows now playing the pin button reads "Keep showing art",
since the pin always holds art.

Frame is hidden until the frame-control document lists frames or a frame mirror
(`frame.json`) answers. Climate is shown while the hub's `/homebody.json` answers with a
document the page can parse (`climateTabVisible` in `nav-model.js`, the same shape as
`frameTabVisible`: yes until the first read finishes, so a `#climate` deep link is not
rewritten while it loads) and hidden when the file is missing or malformed. If it
disappears while the tab is open, `rooms.js` calls `applyHash` and the page returns to Listen.

## Frame change feedback

A tap on Next, Back or Show on the frame (the Frames screen, the gallery viewer, the
panel) gives feedback at once and then follows the change to the end. The rules are pure
in `frame-change-model.js` (`startChange`, `advance`, `viewOf`, `settled`, `progressOf`,
`inFlight`; tests in `tests/js/frame-change-model.test.js`); `rooms.js`
(`sendFrameCommand`, `changeTick`, `renderChange`) only sends, polls and draws, and the
panel draws the same view from `host.frameChange()`.

States: Sending to the frame (at once), Changing to the title (when the republished
`frame.json` has `pending.seq` equal to the command's seq; Show on the frame starts here
with the known picture), Up next with what the frame shows instead (`waiting`), "could not
show it" (`failed`), then Now showing for 3 s when `applied_seq >= seq`. Nothing confirming in
90 s ends in "did not confirm the change". The seq comes from the `POST /api/art/command`
reply; confirmation is by seq only, never by comparing clocks. A frame that does not write
`pending` or `applied_seq` yet always takes the 90 s path. A second tap restarts the flow
with its own seq. Titles and thumbnails come from the art index (the page loads it if the
Frames screen has none); an unknown id reads "the next picture" with no thumbnail.

The page reads the one frame's `frame.json` every 2 s only while a change is in flight
(`FAST_POLL_MS`, registered with `page-timers.js`, so it sleeps while hidden), and never
fetches `frame.png` itself: the mirror image URL changes only when `updated_at` does.

The hub half is `snaphouse-frame-follow.path` (watching the public `art-control.json`) and
the one-shot `snaphouse-frame-follow.service` (`lib/snaphouse/framefollow.py`, in the
`room_picker` role next to the house-status poller, same account and same hardened fetch
and write helpers). It republishes the commanded frame (every frame when the command has
none) every 2 s until `applied_seq` reaches the seq or 90 s pass from the latest command,
fetching `frame.png` only when `updated_at` changed, and keeps the last handled seq in
`/var/lib/snaphouse/frame-follow/` so a settings-only rewrite of `art-control.json` exits at
once. `select_frame_meta` passes `pending` and `applied_seq` only when each is valid and
drops a bad one alone. Panel sizes: change text 22 px, thumbnail 72 px, buttons stay 72 px
or more. UI copy never says hub, follower or seq.

## Climate tab

Climate is the page half of the homebody thermostat automation (contract in
`docs/cross-repo-features.md`, homebody section). The rules are pure in
`climate-model.js` (`parseClimate` returns null for anything that is not a version 1
document, and keeps every null the contract allows; `peopleLines`, `thermostatView`,
`lastChangeText`, `overrideText`, `checkSettings`, `settingsBody`; tests in
`tests/js/climate-model.test.js`); `rooms.js` only draws and wires. It shows who is
home (Home, Away or Not sure yet, with "seen 3 min ago"), the thermostat now in whole
degrees F ("Can't reach the thermostat" when `reachable` is false, "Checking the
thermostat" when it is null, the R4 amendment), the last automatic change with its
reason, and an override line when `override` is true. UI copy never says homebody,
Matter or API.

Counting this phone: the page asks `GET /api/homebody/people/this-device` when the tab
opens and after every add or remove, and `parseThisDevice` returns null for a 404 or a
malformed reply, so a hub without the endpoint shows no controls. `deviceLine` picks the
line: "Count this phone as home" (opens a name field; `checkName` mirrors homebody's
`clean_name` before posting), "This phone counts as <name>.", or "To count a phone, open
this page on home Wi-Fi." (a tunnel or off-network request). People the owner added carry
`removable`; their rows get a Remove button that asks inline first. Both POSTs
(`/api/homebody/people/add` and `/remove`, `X-Snaphouse: 1`) return the full status
document, which goes through `applyClimate`. The nginx `/api/homebody/` block sets
`X-Real-IP $remote_addr` so homebody can resolve the phone's Wi-Fi address; adding works
on the home Wi-Fi only, and the page never shows an address.

The document is polled every 15 s while Climate shows and once a minute from other
tabs (so the tab can appear), through `page-timers.js`. The automation switch and the
three numbers (comfort, away, away delay in minutes, steppers with typing) save
through one `autosave-queue.js` queue: the switch at once, numbers after 600 ms or on
blur, `POST /api/homebody/settings` with `X-Snaphouse: 1`, only the keys that differ.
The 200 reply is the full status document and is rendered. A value out of range, or a
comfort at or above away, is refused inline before any write and its field is left
alone by polls until fixed. Rendering never overwrites a field the queue holds
pending, saving or failed.

## Garage tab

Garage is the page half of homebody's garage module (contract in
`docs/cross-repo-features.md`, garage sections). The rules are pure in `garage-model.js`
(`parseGarageText` returns null for a missing or unusable `garage` block, which hides the tab;
`garageView`, `intentOutcome`, `commandOutcome`, `errorLine`, `checkSetting`, `settingsBody`,
`recentLine`, `pollMs`, `afterCommandPoll`; tests in `tests/js/garage-model.test.js`, against a
byte copy of homebody's sample in `tests/js/fixtures/homebody-garage.json`); `rooms.js` only draws
and wires. `garageTabVisible` in `nav-model.js` mirrors `climateTabVisible`, and `#garage` falls
back to Listen while the tab is hidden. The tab order is Listen, Frame, Gallery, Climate, Garage,
Settings, and on a 360 px phone the labels shorten with an ellipsis rather than wrap.

The card shows the door word with how long, one Open or Close button, the link line, the alert
settings (the two minute values through one `autosave-queue.js` queue, refused inline outside their
range; "Allow open and close from away" is the shared switch) and the Recent list. UNKNOWN is shown
whenever the link is down, with "Last seen N min ago (was closed)"; the page never shows closed unless
the link is live. A tap posts `garage/intent`; only the reply's `confirm_required` decides whether a
second tap (an inline "Open the garage door? Open / Cancel", with "You are away. This moves the door."
above it) is needed before `garage/command`. The command is sent once, never retried. A refused or
failed request shows the hub's own error sentence (`errorLine`); a timeout always shows "No movement
seen yet. Check the card before trying again." After a command the page polls every 2 s for up to 15 s. Whatever starts a movement (this page, another phone or the wall button), the page also reads the document every 1 s while the door is opening or closing, for at most 30 s per movement (`movementPoll`), so the percentage follows the door; homebody publishes position steps at most once a second.
Both POSTs carry `X-Snaphouse: 1`. UI copy never says ESPHome, board, ntfy, API or homebody.
The wall panel is the one exception to the hub-decided confirm: its button is always two taps (see Panel layout), and its second tap sends the command straight away.

## Litter tab

The litter box (a Whisker Litter-Robot 5) is homebody's litter module; this is the page half. The contract (the
`litter` key of `/homebody.json`, the three `/api/homebody/litter/` endpoints, error codes, origin rules) is in
`docs/cross-repo-features.md`, and `tests/js/fixtures/homebody-litter.json` is a byte copy of homebody's sample that
`tests/js/litter-fixture.test.js` pins. The module is off until the hub's local config enables it, and the `litter`
key is then `null`. No routing change was needed: `/api/homebody/` is a prefix match.

The rules are pure in `litter-model.js` (`parseLitterText` returns null for a missing, null or unusable block, which
hides the tab; a signed-out block still parses so the tab can say "Sign in under Settings"; `litterView`,
`settingsFromDoc`, `changedCommands`, `commandBody`, `commandOutcome`, `errorLine`, `signInBody`, `checkSignIn`,
`signInOutcome`, `sparkline`, `pollMs`, `afterCommandPoll`; tests in `tests/js/litter-model.test.js` against the
fixture). `litter-card.js` draws the static markup in `index.html` (`#screen-litter`, `#litter-signin`) and runs the
flows; `rooms.js` only keeps `state.litter`, polls it (every 15 s while the Litter tab shows and once a minute
elsewhere, through `page-timers.js`; `litterTabVisible` and `litterPollShown` in `nav-model.js` and
`desktop-model.js`) and passes the card its hooks. `#litter` falls back to Listen while the tab is hidden. The tab
sits between Garage and Settings on the phone bar and the desktop rail.

The card (phone and desktop; desktop is two columns like Garage): the state word colored by tone (ok green, busy
accent, warn yellow, offline grey) with an online dot, Waste drawer and Litter bars (the drawer bar turns yellow
from 90 percent), a facts line (last clean, cycles today, wait), Clean now and Empty drawer reset, then Robot
settings (night light Auto/On/Off, brightness, Panel lock, Sleep mode with its window, wait time 3/7/15/25/30,
volume), Cats (latest weight, a trend sparkline only from two readings, last visit) and Recent. Offline (Whisker
unreachable, or the robot offline) shows a grey "Offline", "Last seen N min ago" and disables every control; signed
out shows "Not signed in" with one line, "Sign in under Settings", and a link to Settings. Sleep mode is read-only
when `sleep.toggle_ok` is false (the schedule differs by day; the window reads "varies by day").

Times: an offline robot reads "Offline since <time>" from the robot's own `litter.robot.last_seen` (just "Offline"
when it is null); the hub link's `link.last_seen` only feeds the "Last seen N min ago" line when the link is down.
Last clean, each cat's last visit, Recent and the home chip use `eventTime` in `litter-model.js`: `HH:MM` today,
"Yesterday HH:MM", then "Thu 26 Nov, 00:08", in the viewer's local time.

Commands: Clean now and Empty drawer reset ask once more inline ("Start a clean cycle? Start / Cancel", "Reset the
drawer gauge? Reset / Cancel"), then `POST /api/homebody/litter/command` exactly once, never retried; the page then
reads the document every 2 s for up to 25 s or until the robot's part of it changes. The six robot settings send on
change through one `autosave-queue.js` queue (chips and switches at once, sliders after 600 ms or on release), each
as its own command. A refusal (any error but 504) puts the control back to what the hub holds and shows the hub's
own sentence; a 504 never claims success: the control keeps the new value, marked pending, until the next poll shows
it or 25 s pass. A change the hub accepted is held over a stale reply document, so the control never flickers back.
A slider follows the document unless a finger is on it. UI copy never says Litter-Robot, homebody or API. Whisker
may appear only in the sentences homebody sends (shown as written, for example "Whisker did not accept that
sign-in") and in the Settings sign-in section, where the owner needs to know it is the Whisker account.

Settings has a "Litter box" section (shown while the module is on): email and password fields (`type=password`,
`autocomplete` username and current-password), Sign in, and Sign out when signed in, with the line that sign-in
works from the house Wi-Fi only (always shown, and the server's 403 from the tunnel gets that sentence too). The
password is read into one local variable, sent once in the `POST litter/sign-in` body (`signInBody` is the only
place that builds it, and nothing else in the page can be handed it), and both fields are cleared in a `finally`
whatever the answer. It is never put in storage, the URL, a log or any DOM text, and `signInOutcome` drops a reply
sentence that contains it. `tests/js/page-imports.test.js` and `tests/js/litter-model.test.js` pin these rules.

Panel: its own rail item (Music, Climate, Garage, Litter, More) and route `#litter` (`panel-litter.js`, rules in
`panel-litter-model.js`, following the garage screen). The main screen is the box now on the left (state word, last
clean and cycles, Drawer and Litter bars, Clean now and Empty reset) and cats and recent on the right with a Settings
button to `#litter-settings`, a second screen with the robot settings in four tiles (night light with brightness
steps, wait time with volume steps, Panel lock, Sleep). It fits 800x480 without scrolling. The two buttons are
two-tap like the garage button (the first tap arms for 4 s and reads "Tap to clean" or "Tap to reset", the second
sends straight away, never a third tap). There is no keyboard, so sign-in is not offered: a signed-out box says
"Sign in from your phone under Settings". Buttons are at least 52 px, text at least 20 px.

## Boards page (Frame tab) and Calendars (Settings)

The page half of frame boards (hub config in "Boards (hub config)", contract in `docs/cross-repo-features.md`,
"Frame control file"). No new tab: Boards live on the Frame tab and show only while `frame-control.json` has a
`boards` key (`parseFrameControl` returns `boards`, `boardsAvailable`, and per frame `schedule`, `gap`, and a pin
that may be `what: "board"` with `board`). Pure rules: `boards-model.js` (layout and fit tables, limits,
`slotChoices`, `changeLayout`, `checkBoard`, `checkEntry`/`checkSchedule` with the hub's overlap, midnight spill and
alternation rules and sentences, `checkGap`, request bodies, `usageOf`, `deleteWarning`), pinned to
`tests/python/fixtures/boardspec-table.json` by `tests/js/boards-model.test.js` (the schedule cases copy the hub's
`test_framecontrol.py` overlap table; change both together). `board-layouts.js` holds the slot rectangles on the
800x480 stage (`board-layouts.test.js` pins their sizes to the same table). `board-preview-model.js` and
`board-preview.js` draw a close copy of a board from invented sample values, never real data. Flows with injected
transport: `boards-flows.js` (`saveBoard`, `deleteBoard`, `addEntry`, `removeEntry` with Undo, `pinBoard`,
`createGapSaver` on `autosave-queue.js`). Drawing: `boards-card.js` (board list, Show now and Pin, schedule, gap) and
`boards-editor.js`; `rooms.js` only supplies the transport, the chosen frame and `syncFrameView`.

- **Editor hash.** `#frame/<id>/boards/<board|new>` (`frameView`, `boardEditorHash` in `nav-model.js`; ids use the hub
  pattern, anything else is the Frame tab; a frame the page does not know is rewritten to the selected frame by
  `normalizeEditorHash`). `#screen-frame[data-view="editor"]` hides the other Frame sections. A poll of
  the frame-control document never redraws an open editor. Save is explicit (a new board must not be created per
  keystroke); a new board has no id and the hub makes one.
- **Unsaved changes.** Every way out of the editor (the Boards link, a tab, another frame, the browser's Back) is a hash
  change, so `onHashChange` asks `guardLeave` first: with changes pending only the editor's own hash passes, the address
  goes back to the editor and an inline "Discard changes? Discard / Keep editing" appears (`askLeave`). While the draft is
  dirty a `beforeunload` warning is on. Discard drops the draft; nothing is lost until the owner says so.
- **Calendar read.** The editor reads the calendar list once per open (`createCalendarLoader`); a failure (the tunnel, no
  network) is remembered and only "Try again" reads again.
- **Live preview.** The editor shows the picture a frame would draw, from the hub's own renderer, with the house's
  live data (design: `docs/superpowers/specs/2026-12-04-board-real-preview-design.md`). Pure rules:
  `board-preview-live-model.js` (`liveBody`, `draftKey`, `outcomeOf`, `slotNotes`, `standInLabel`, `DEBOUNCE_MS` 300,
  `REFRESH_MS` 60000, `TIMEOUT_MS` 5000); the loader is `board-preview-live.js` (`createLivePreview`: debounce, one
  abortable request, a sequence guard bumped in `request()` as well as on fire, so an answer that lands inside the
  debounce of a newer edit is dropped; one blob URL at a time, one retry after 1 s for a 429 or 503). `rooms.js` supplies
  `liveTransport` (`POST /api/board-preview` with `X-Snaphouse: 1`; a non-200 answer is returned as data, never thrown;
  a 400 carries the hub's `error` sentence; a 200 must be `image/png` by both `Content-Type` and the blob's type
  (`isPng`), else it is returned as status 415, which reads as unavailable) and registers the 60 s refresh with
  `page-timers.js` (not in panel mode); `boardEditor.refresh()` does nothing while the editor is closed. A request goes
  out only when the draft's `draftKey` changes (a name edit or tapping another slot asks for nothing), and never for a
  draft `checkBoard` already refuses (checked with a placeholder name, since the name is not drawn): the stand-in shows
  "Sample preview. " plus that sentence. **Snapshot:** the picture on screen carries a deep copy of the layout and
  slots it was requested with (`snapshot` in the loader's `loading` and `ready` states). The outline, the tap hit-test,
  the `alt` text and `slotNotes` all read that copy, never `ed.draft`, so an in-place edit or a layout switch while a
  picture is loading or stale cannot misplace them; while the snapshot's layout differs from the draft's, the outline
  is hidden and taps are ignored until the new picture arrives. **Outline:** `#be-outline` sits over
  `#be-live-img` at the chosen slot's rectangle in percent of the stage (`slotOutline` in `board-layouts.js`), never in
  the picture; tapping the picture hit-tests the same rectangles (`slotAt`, a tap in a gap or margin picks nothing)
  and picks that slot. While a new picture loads the old one stays, dimmed to 60 percent. The note reads "This is how
  <frame> will draw it now, with the house's live data." plus one sentence per slot without data ("Weather has no data
  right now.") or with old data ("Weather data is out of date."); the image `alt` lists every slot and its block.
  **Stand-in:** on a 404, a 5xx, a network error, a timeout, a non-PNG answer, an image that will not decode (the
  `error` event on the live image calls `broken()`) or a second 429 or 503 the existing drawing returns, relabelled
  "Sample preview. Live data is not available right now.", and on a 403 (the tunnel) "Live preview only works on the
  home Wi-Fi.". A 400 (a draft the hub refuses) is the `invalid` outcome: the label is "Sample preview. " plus the
  hub's own sentence, and neither it nor a page-side refusal is re-sent by the 60 s refresh until the draft key
  changes. None of these raises a toast or an error line. "Preview this state" (printer) is stand-in only and hidden
  while the live picture shows. Leaving the editor stops the loader and revokes the blob URL. Without a `transport`
  the editor behaves as before. Tests:
  `board-preview-live-model.test.js`, `board-preview-live.test.js`, `boards-editor-live.test.js`.
- **Slots.** Each slot offers only blocks that fit its size; a small slot says calendar needs a large or wide slot.
  Changing layout keeps blocks that still fit. The printer slot offers "Whichever is printing" (the page has no printer
  list yet); calendar slots list the linked calendars by provider and date, or all of them.
- **Schedule and gap.** The page checks an entry before sending and shows the hub's own sentence for a refusal. The whole
  schedule is replaced on every write and the gap is omitted unless the gap changes, so `createScheduleWriter` runs the
  writes for one frame one at a time, each built from the reply of the one before (another frame never waits). Remove
  acts at once with an Undo toast whose Undo puts the entry back beside anything added since (`reinsert`). The gap steps
  5 to 60 and saves through one autosave queue per frame ("Saved", Retry); a gap above an entry's alternation is refused
  in place by `checkGap` and the stepper keeps its value. Polls patch the pickers and the schedule list by signature and
  never rebuild a focused one.
- **Show now and Pin.** `show_board` goes through `sendFrameCommand` like Next and Back (`startChange` takes a `label`
  for the board's name). A frame without board support never confirms, so the 90 s message reads "The frame did not
  confirm the board. It may be busy, offline, or not updated for boards yet." Pin holds a board until unpinned
  (`pinBoardBody`); Unpin uses the existing control. The hold text says 10 minutes. The optimistic "Sent" line
  (`createShowNowText`) ends when the frame answers: a timeout or failure leaves its own text up, a confirmation or the
  end of the hold clears it.
- **Delete.** A board that a schedule or a pin uses cannot be deleted (the hub answers 409, nothing cascades), so the page
  says where it is used and sends nothing. An unused board asks inline first and has no Undo.
- **Calendars (Settings).** `calendars-model.js` and `calendars-card.js`, shown while the hub knows boards and the
  calendars route answers. A row shows only the provider and the date added ("Google, added 30 Nov"), with Remove (inline
  confirm) and a color override. The link field is `type=password` with `autocomplete="new-password"` and sits in a plain
  `div`, not a `<form>`: Chrome ignores `autocomplete="off"` on a password field, and a submitted form with a password
  field invites its "Save password?" offer, which would keep the link. A button and the Enter key add the calendar
  instead (`tests/js/boards-wiring.test.js` pins the markup; the Chrome behavior itself is for the owner to confirm the
  first time a calendar is added). The link is read into one
  variable, sent once through `addBody` (the only builder), and the field is cleared in a `finally` whatever the answer. It
  is never put in storage, the URL, a log or any text, and an error sentence that contains it is dropped. A 403 (the
  tunnel) shows the hub's sentence, or "Calendars can only be used from the home Wi-Fi.". The error from the owner's last
  action stays until their next one (the minute's refresh does not clear it). A write that cannot reach the house says
  "Could not reach the house. Try again."
- **Claude usage line.** `GET /api/boards/feed/status` once a minute while Settings shows (`FEED_POLL_MS`, registered with
  `page-timers.js`). Under 10 minutes old is green, older or never posted is yellow, and a 404 or a malformed reply (a hub
  without the route) reads "not set up"; a 403 (the tunnel) reads "Claude usage can only be checked from the home Wi-Fi.".
- The wall panel does not draw any of this (its Boards subset is its own screen); `rooms.js` skips the cards in panel mode.
  UI copy never says hub, API, seq, ICS or MQTT.

## The Bluetooth name is published as a static file

The `room_picker` role templates `/var/lib/snaphouse/room-picker/bluetooth.json`
(`{"name": ...}`) from `bt_receive_alias`, falling back to `house_stream_name`,
the same expression the `bluetooth` role uses for the adapter alias. The alias
lives only in `/etc/snaphouse/local.yml`; the repo carries a commented
placeholder. The page treats a missing or malformed file as "no name".

## Listen: Only here, Everything off, and Undo

Each room row on Listen shows its name, a state label (`54%`, `Off`, or `Not
responding`, from `roomState` in `listen-model.js`), an "Only here" chip, the
switch, and the slider always visible beneath. An unreachable room has its
controls disabled and says so in words. Dragging an off room's slider sends the
unmute first and the volume second, and the row flips to on.

"Only here" turns the chosen room on and every other reachable room off;
"Everything off" (in the header, disabled when nothing is on) turns every
reachable room off. Both send only rooms that are not already right, through the
same `setRoomPower` path as the switch (group unmute first when the room's group
is muted, then `toggleRequest`). Volumes are never touched.

Undo versus confirm: a reversible action (Only here, Everything off, move to
trash, move to folder, unpin) acts at once and shows an 8 s Undo toast; a
destructive one (empty the trash, forget a phone, delete a folder that still has
images) asks first and has no Undo. Undo for the two bulk actions replays the
per-room on/off snapshot taken before the action (`snapshotRooms`, `undoPlan` in
`undo.js`), so volumes you changed in between stay as they are. With nothing
playing, the now-playing strip shows how to start something, naming the
Bluetooth speaker from `bluetooth.json` when the hub published one.

## Per-frame gallery and frame art (page)

Gallery home (`#gallery`) opens with "On the frames now": one card per frame (its mirror picture, the
title from that frame's art history, "changes in N min" from the mirror's `updated_at` plus the
frame's own interval, its rotating folders as links, and a "Folders and timing" link to `#frame/<id>`),
then "Folders": one row per folder with its picture count and a pill per frame that rotates it
(`folders[].frames`; a frame with no entry follows the shared switch). No new timer: the pictures come
from the mirrors the Frame tab already polls, and the other frames' history is read in that same 30 s
pass only while Gallery shows (`refreshFrame`). A folder row opens that folder's grid at
`#gallery/folder/<encoded name>` (`galleryFolderHash`, `folderFromHash` in `gallery-viewer.js`; a piece
hash encodes its id as one segment, so it never reads as a folder; a folder that is gone falls back to
`#gallery`). `galleryRoute` decides what a Gallery hash means: a piece hash (the viewer) leaves the folder
and page alone so Back lands on the same page at the same scroll, and a folder hash resets the page only for
a different folder (Show in library keeps the piece's page). The folder view has Back to Gallery and the
folder name above its card, then a "Rotating on Bedroom and Office" line and the grid with its pager; upload, Manage folders and the trash sit on Gallery home. The old
folder select is gone.

The Frame tab's art card ("<Frame> art", its own card after the mirror controls) sets the chosen frame's folders (chips, Ente albums
included) and "Change picture every" (all eight intervals as a segmented control). The rules are pure
in `frame-art-model.js` (`effectiveArt`, `folderChips`, `seedFor`, `writePlan`, `nowView`,
`frameArtError`, tests in `tests/js/frame-art-model.test.js`); `rooms.js` only draws and wires.
`parseArtControl` reads `frames` and `perFrame` (true when the document has a `frames` key; an older hub has none,
so every frame shows the shared values) and
`parseArtIndex` reads `folders[].frames`. One autosave queue per frame; a chip or interval writes at
once as `POST /api/art/folder/enable` `{frame, name, enabled}` or `POST /api/art/settings`
`{frame, rotate_minutes}`, only the changed key, so the hub seeds the frame's entry on the first write.
When `perFrame` is false the same requests go out without `frame` (shared settings). Chips and segments are
patched in place (`patchToggles`), so a tap never drops keyboard focus; the save status, Retry and the hub's
sentence follow the chosen frame. A queue
that is pending, saving or failed is skipped by renders and polls. A 404 (a folder removed meanwhile)
on a folder switch shows the hub's own sentence, reads the library again and drops that key; a 404 on the
settings write (an unknown frame) is a failure with Retry and re-reads the frame list (`runPlan`). Per-frame art settings are
phone and desktop only; the wall panel's Gallery is unchanged.

## Gallery grid and viewer

One folder's grid (reached from Gallery home, see above) has the pager; upload with its
target-folder select, a "Manage folders" disclosure, and the trash sit on Gallery home. A tile
is one button that opens the viewer, an in-tab view addressed by
`#gallery/<encoded id>` (`#art/<id>` aliases to it; `resolveScreen` keeps the
piece). Opening pushes a hash entry, so Back closes the viewer and the grid comes
back at the scroll position taken at the tap; stepping (buttons, arrow keys, a
swipe) uses `replaceState`, so Back is still one step. The pure rules are in
`gallery-viewer.js` (`viewerState`, `stepIndex`, `swipeDirection`, hash helpers,
tests in `tests/js/gallery-viewer.test.js`); the frame history reuses `viewerState` with
source `"history"`. Actions: Show on the frame (landscape only), Keep it there
(show, then pin art until unpinned), Move to folder and Move to trash (both
advance the frame first when it is showing the piece, and give an Undo toast).
There is no hub API to empty the trash, so there is no "Empty trash" button; the
hub purges after 30 days. Deleting a folder that still has pictures asks inline,
then moves each picture to the trash before removing the (now empty) folder.
Folders with `source: "ente"` (Ente albums, read-only on the hub) show their `title`, a
sync line from the index's `ente_sync` (`enteSyncLabel`), and keep the rotation switch.
The page hides Rename, Remove, upload, per-piece Move and Move to trash for them
(`isReadOnlyFolder`, `isReadOnlyPiece`); the hub's 409 is the real guard. A tall Ente
piece rotates and can be shown, unlike a tall art piece.

**Frame crop on the page** (design: `docs/superpowers/specs/2026-11-25-frame-crop-design.md`; hub
half in "Frame crop (hub)"). The pure rules are `crop-model.js` (tests in
`tests/js/crop-model.test.js`, `crop-index.test.js`); `crop-overlay.js`, `crop-editor.js` and
`rooms.js` only draw and wire.

- **Overlay and labels.** The viewer shows the whole picture (contain) inside `#viewer-frame`, a wrapper
  exactly as big as the picture, so the effective box (`crop`, else `auto_crop`) is placed in percent of it,
  with an outline, a light dim outside it and a label from `cropLabel`: "Your crop" for a saved crop,
  "Automatic", "Automatic · not on the frames until cropped" for an uncropped non-Ente portrait (the
  rotation rule still leaves it out), and plain "Automatic" for an Ente portrait (it rotates anyway). No
  box yet (the thumbnail pass has not reached the piece) draws no overlay. The frame history viewer
  gets the same overlay and buttons (`historyViewerItem` carries `crop`, `autoCrop` and `landscape`).
- **Rendered size, not index size.** Everything that needs the picture's shape (the 5:3 height, the
  minimum, the editor's clamps) takes the loaded `<img>`'s `naturalWidth` and `naturalHeight`, never the
  index `width` and `height`, which are as stored and can differ from the upright grid for an EXIF-tagged
  SMB file. Fractions are always of the upright picture.
- **Editor.** Edit crop opens `crop-editor.js` on the same picture (the picture never moves; the preview and
  buttons appear under it). A 5:3 box with four corner handles: drag inside to move, drag a corner to
  resize with the opposite corner fixed and the aspect locked (the larger of the two pointer pulls wins),
  always inside the picture and never under the minimum. Pointer events with `touch-action: none` on the
  frame, so a drag never scrolls the page or swipes the gallery; handles sit inside the corners with a 44 px
  target (less on a very small box so it can still be moved). Keys: arrows move 1 percent, Shift with arrows
  resizes about the centre, Enter saves, Escape cancels; the gallery's arrow keys and swipe are off while it
  is open. Save, Cancel and Automatic (removes the saved crop, hidden when there is none) post
  `POST /api/art/crop` through `postApi` (`cropRequest`); a refusal shows the service's own sentence with the
  button reading Retry; a save reads the library again so the grid, overlay and label follow at once and
  toasts "Saved". Ente pieces can be cropped (the crop is a note, never a write to Ente).
- **Minimum size** is the hub's rule (`MIN_BOX_PIXELS` 400 of the upright width, or the largest box that fits
  a small picture). `tests/js/crop-model.test.js` and `tests/python/test_framecrop.py` carry the same example
  table; change both together.
- **Preview.** Drawn in the page, no new endpoint: the box region is drawn onto a canvas at 800x480 and
  Floyd-Steinberg dithered to the six panel colors (`crop-preview.js`, pure, tests in
  `tests/js/crop-preview.test.js`). The colors are copied from nightstand's `palette.py` `PANEL` (never
  imported); retune them there and here together. While a handle is dragged it runs at 200x120 in one
  `requestAnimationFrame`, and the full 800x480 (about 20 ms) runs 160 ms after the last move.
- **Thumbnails.** A grid tile shows the frame's view: the effective box applied by CSS background size and
  position over the existing 320 px thumbnail (`tileCropStyle`), in a 5:3 tile; a saved crop adds a Cropped
  badge. A piece with neither box, or no thumbnail yet, shows the whole thumbnail as before.
  `libraryTileSignature` includes `crop` and `autoCrop`, so a crop change replaces only that tile. Limit: a
  tight crop of a 320 px thumbnail is upscaled in the tile (a box a quarter of the width is soft on a 2x
  screen); a hub-side cropped thumbnail would fix it if it ever matters.
- **Buttons and picker.** The viewer's frame buttons read "Show now on <frame>" (rotation carries on) and
  "Pin to <frame>" (stays until you unpin it), each with its one-line hint, naming the chosen frame
  (`frameButtons`). Beside them a Frame select (two or more frames, `framePickerView`) reads and writes
  `state.selectedFrame` through `selectFrame`, the same selection the Frame tab uses, so changing either
  changes both. A tall piece with a saved crop is offered Show now and Pin (`viewerState` unblocks it on
  `crop`, matching the hub's `landscape`).

## Polling sleeps while hidden, lists patch in place

Every polling interval in `rooms.js` registers with `page-timers.js`; the
`visibilitychange` handler pauses them all while the tab is hidden and resumes them
(then refreshes once) on return. The socket and its reconnect are separate. The
devices list and the art grid patch by key (`keyed-list.js`): each row carries a
signature of everything that affects its DOM, so only a changed row is replaced and
a poll that changes nothing leaves focus, hover and thumbnails alone. The now-playing
progress fill is a full-width element moved by `scaleX` in one `requestAnimationFrame`
loop that runs only while a track is playing and the tab is visible; the time text is
written only when the whole second changes. Tests: `tests/js/page-timers.test.js`,
`tests/js/keyed-list.test.js`.

## Settings save themselves

There are no Save buttons. Each settings object gets one autosave queue
(`autosave-queue.js`, tests in `tests/js/autosave-queue.test.js`): the shared
frame settings (now-playing kinds, morning weather, weather city), each frame's
quiet hours (one queue per frame), and each frame's art (folders and interval, one queue per frame). Rules: a field change
merges into the latest known object, so two quick edits make one write; at most
one write is in flight per object and an edit made meanwhile waits, then the next
write carries the latest merged object (latest wins); switches and chips write at
once (`{ delayMs: 0 }`), text and time fields after 600 ms or on blur; a failed
write keeps its patch and Retry re-sends it merged with newer edits; `seed` takes
the hub's document without writing and never drops an unsent patch. The page
shows "Saved" next to the setting for 1.5 s and "Couldn't save. Retry" on failure,
and writes only the keys that differ from what the hub holds (so an unchanged
weather city is not geocoded again). A bad 24-hour time is explained inline and
never written. Rendering from the hub's document skips a queue that is pending,
saving or failed, and never overwrites the field being typed in.

All frame settings live on the Frame tab (below the mirror, pin and history), not
in Settings. Quiet hours is one control per frame: a switch and two times; the
frame follows the shared window until it has an override, and the override is
written through the per-frame path (the shared window alone on the old
single-frame contract). The shared window is a hub default that
the page does not edit; a frame with its own hours shows a "Use the default hours"
link that writes `quiet_hours: null` through the same queue. "Saved" and Retry
attach to the groups a write actually carried, and pending edits flush when the
tab is hidden or the page is left.

## Volume slider

Each room's volume is a custom `div role="slider"` (`volume-slider.js`), not an
`<input type=range>`, so it follows the finger and never snaps back. The rules
live in `volume-controller.js`, the pure part (no DOM, clock and transport
injected), pinned by `tests/js/volume-controller.test.js`: at most one write per
100 ms with a trailing send of the final value, at most one request in flight per
room (the WebSocket path is fire-and-forget, so it holds the slot for the
100 ms gap only; the HTTP fallback returns its promise from `sendControl`, so it
holds the slot until the promise settles), status for a room is ignored while it is dragged, and after release the
user's value is held until the hub reports within 1 of it or 2 s pass. Fill and
thumb move once per animation frame from a cached track width: the fill by `clip-path: inset()` (a scaled fill rasterizes once and shows blocky stripes on Android), the thumb by the `translate` property (never `transform`, which the held `scale: 1.2` would stretch past the track end).
Haptics (`haptics.js`, Android `navigator.vibrate`, feature-detected) fire only
from pointer, key and tap handlers, never from a status update.

Snapserver sends its change notifications to every control connection except the one
that made the change, so a page never hears about its own write. When the WebSocket
answers a control request (a reply with an `id` and no `server`), `rooms.js` asks for
`Server.GetStatus` through `status-refresher.js` (pure, `tests/js/status-refresher.test.js`):
at most one status request in flight (one unanswered for 5 s counts as lost, and an error reply to it frees the slot), plus one trailing request after it answers, so a
drag costs two at most. This is what keeps the panel's room columns, which read
`state.rooms`, in step with a tap or drag on the panel itself (the HTTP fallback always
did this after each request).

## mDNS advertises IPv4 only

The `common` role sets `use-ipv6=no` ([server]) and `publish-aaaa-on-ipv4=no`
([publish]) in `/etc/avahi/avahi-daemon.conf` on every host, so `.local` names
resolve to IPv4 only. A phone VPN (for example Proton with Allow LAN
connections) exempts private IPv4 ranges from the tunnel but not global IPv6, so
a name that also carried a global IPv6 address would be tried over IPv6 first and
sent into the tunnel: the IP worked but `house.local` did not. The `avahi_mdns`
verify check pins both settings on device.

## Wi-Fi power saving is off

The `common` role writes `/etc/NetworkManager/conf.d/snaphouse-wifi-powersave.conf`
(`wifi.powersave = 2`, disable) where NetworkManager is present, reloads it by
handler, and switches the running `wlan0` off once with `iw` when it was on.
NetworkManager's default leaves power saving on, which makes the radio doze
between packets and underruns the Wi-Fi rooms (issue #140). The `wifi_powersave.sh`
verify check fails if `iw` reports it on, and passes where there is no `wlan0`.

## Persistent journal and the Wi-Fi watchdog

Every machine keeps its journal on disk (`common` role: a journald drop-in with
`Storage=persistent` and `SystemMaxUse=64M`, `/var/log/journal` created, journald
restarted and flushed by the `Apply the persistent journal` handler, check
`journal_persistent.sh`). Before this the Pis kept it in memory, so a Wi-Fi loss
that lasted until a power cycle left nothing to read (issue #178).

Machines with a `wlan0` and a NetworkManager Wi-Fi connection profile (`nmcli -g
TYPE connection show` lists `802-11-wireless`; the wired hub has no wlan0) also get
`snaphouse-wifi-watchdog.timer`, one check a minute running
`lib/snaphouse/wifiwatchdog.py` with system `/usr/bin/python3` (stdlib only, so a
broken venv cannot disable recovery). `wifi_watchdog.sh` uses the same gate as the
role, so verify cannot fail where nothing was installed. No default route is down.
A failed gateway ping is down only when the fallback also fails: wlan0 reported
connected by NetworkManager (`GENERAL.STATE` 100) and the gateway neighbour entry
on wlan0 REACHABLE or STALE with an lladdr counts as up. Never mDNS or the hub,
which reboots nightly. Down 5 minutes in a row restarts the Wi-Fi link once
(`nmcli radio wifi` off and on, a rescan, then `nmcli device connect wlan0`; the
rescan gives a fresh scan list after the radio returns, and the explicit connect is
needed because NetworkManager stops autoconnecting after its retries run out; each
command is logged with its return code). Still down 10 minutes after that restart
reboots, but only when uptime is at least an hour, so there is at most one
watchdog reboot an hour. Timing uses CLOCK_BOOTTIME, never the wall clock: the Pis
have no RTC and the clock is stale until NTP syncs, which cannot happen while Wi-Fi
is dead. The running state is under `/run/snaphouse-wifi-watchdog` (a preserved
RuntimeDirectory), so any reboot starts clean; only a `last-reboot` stamp (for the
log) persists in `/var/lib/snaphouse/wifi-watchdog/`. The gateway answering clears
the counters. Each step logs with the `wifi-watchdog:` tag (`journalctl -t
snaphouse-wifi-watchdog`). Thresholds are `wifi_watchdog` in `vars/all.yml`.
`iw` and `iputils-ping` are base packages, and `wifi_powersave.sh` fails with a
clear message when `iw` is missing instead of passing silently.

## Verify checks and self-update pruning

A role installs an on-device check by copying or templating it to
`/etc/snaphouse/verify.d/<name>`, and every shipped check carries the
`snaphouse-managed-check` marker comment near the top. On a fallback the
self-update wrapper prunes marked checks the applied checkout no longer installs
(`lib/snaphouse/update.py`), so a rolled-back commit does not keep failing on a
check only the newer, failed commit shipped.

For that pruning to be safe, install each check with one static `dest` line:
`dest: /etc/snaphouse/verify.d/<name>`, bare or quoted, with no loop item, no
variable, and no templated path. The pruner reads the expected set from those
`dest` lines across the host's roles (both `.yml` and `.yaml` task files). A
dest it cannot read as a static name makes it skip pruning for that run rather
than risk deleting a check, and `tests/python/test_update_prune.py` fails CI if a
shipped check (any `roles/*/files/verify.d/*` or any verify-check template) is not
captured by the derivation, so a new install shape is caught in review, not in
the field.

## Cover color

The page color follows the now-playing cover. `cover-color.js` is pure at its core
(`extractHues` turns canvas pixels into `{h1, h2, chroma}` via OKLab, ignoring
transparent, near-black, near-white and near-grey pixels); only `loadCoverHues`
(a 32x32 canvas, same-origin `/cover/...` so `getImageData` is allowed) and
`swapImage` (preload and `decode()`, then set `src`, so the image never blanks)
touch the DOM. `applyCoverColor` writes `--h`, `--h2` and `--k` on the root, and
every token in `style.css` is OKLCH derived from them. The default hue is 255
(slate blue). A greyscale or missing cover returns the defaults with chroma 0, so
`--k` (`0.15 + 0.85 * chroma`) scales chroma down to near-neutral instead of
picking a random hue. `@property` registers the three variables so the hue eases
over 1.4 s; browsers without `@property` change hue instantly, and reduced motion
turns the easing off. In `rooms.js`, `followCover` guards out-of-order results with
a token. The frame mirror image only preloads through `swapImage`; the now-playing
cover is the single source of color. The page tokens are unchanged by the screensaver
colors below. `cover-follow.js` (`createCoverFollower`, tests in `tests/js/cover-follow.test.js`)
holds the follow rule `rooms.js` uses: the page tint resets to the defaults when the track clears,
but the screensaver keeps the hues of the last cover it had (it stays on the default hues, 255 to
285, until the first cover since the page loaded). The token still drops an out of order result,
including one that lands after a clear. Tests: `tests/js/cover-color.test.js`.

## Panel screensaver

The wall panel shows a slow Aurora canvas over the room picker when idle (design:
`docs/superpowers/specs/2026-11-22-panel-screensaver-design.md`). It is panel-only:
the panel role appends `?panel=1&pid=<id>&ss=<1|0>&lp=<port>&idle=<s>&nidle=<s>&qs=HH:MM&qe=HH:MM`
to `panel_url` in `snaphouse-kiosk.env.j2` (query before any `#fragment`, merged with an existing
query, always present, `ss=0` when the screensaver is off), from `panel_screensaver` and
`panel_backlight` in `vars/all.yml`. `idle` and `nidle` are both `panel_screensaver.day_idle_s`
(one wait for day and night). They are now only the fallback for the panel's own settings from the hub
(see Panel settings); the page reads them once at load, so a changed env file restarts the kiosk. `rooms.js` fetches
`screensaver.js` by dynamic `import()` only when `panel=1` is present, so phones create
no overlay, canvas, timer or rAF loop (`tests/js/rooms-screensaver-wiring.test.js`).

**Styles and rotation** (design: `docs/superpowers/specs/2026-11-24-panel-screensavers-design.md`, a
five-PR epic). Aurora is one style among a registry. `style-list.js` (pure) holds the twelve fixed ids
and names in registry order (`aurora, facts, quotes, covers, clock, sky, planets, moon, flow, contours,
life, harmonograph`), `SHIPPED_IDS` (the styles with a module on the page: all twelve), the
same pick validation the hub applies (`checkStyles`), `togglePick` (the last picked shipped style cannot
be turned off), `nextPick`, `shippedPicks` (ids with no module are skipped; with none shipped, Aurora)
and `stylesLabel`. `style-registry.js` maps a shipped id to a factory taking `{ doc, win, now,
setTimeout, clearTimeout, random }` and returning `{ node, start(), stop(), setHues(h), setNight(bool) }`
(`aurora-style.js` wraps `aurora.js`, look unchanged; a test pins that `SHIPPED_IDS` and the factories
agree). To ship a style, add its id to `SHIPPED_IDS`, its factory to the registry, and its tests; its tile
then appears in the Styles grid. The overlay keeps one layer per style (`.saver-layer` in `.saver-stage`),
made when first needed. Each start shows the next pick after the last one shown (in memory; a reload
starts at the first pick); every `screensaver_change_min` minutes it crossfades about 3 s to the next
pick, the same by day and night, and the old layer stops when the fade ends. Preview never moves the
pointer or the timer. While the ambient Now Playing view or a hidden page covers it, every style stops;
when the ambient view ends the same style returns (pointer unchanged) and the timer restarts. A style
gets `setNight(true)` during quiet hours and is told again when the hour passes while it runs. Screensaver colors are
richer than the page tokens: `tintColor` (`aurora-math.js`, used by Aurora, Flow field, Contours, Game of
Life and Harmonograph) gives OKLCH chroma `0.19 * max(0.8, chromaScale(chroma))`, so a grey or missing
cover and the default hues are still a visible colour, and spreads the two album hues at least
`MIN_SPREAD` (110) degrees apart (the shorter way from h1 to h2 is kept, equal hues spread upward, a
wider spread is left alone). Night keeps its lower lightness. The screensaver keeps the last cover's
hues after the track clears (see Cover color). Of the styles, Aurora, Flow, Contours, Life,
Harmonograph and the Covers fallback Aurora follow `setHues`; Weird facts and Quotes take only `h1`
for their glow; the Clock, Night sky, Planets, Moon and the Covers mosaic ignore it; the ambient Now
Playing view tints from the page's `--h`. Canvas
styles cap at 60 fps (Aurora, Flow field, Contours, Game of Life and Harmonograph, each in one named constant: `AURORA_MAX_FPS`, `FLOW.maxFps`, `CONTOURS.maxFps`, `LIFE.maxFps`, `HARMONO.maxFps`; motion is time based, so a lower cap only coarsens it); the Clock is DOM text.

**Clock style.** `clock-style.js` over `clock-model.js` (`clockText`, `msToNextMinute`, `moveDue`,
`pickSpot`): a large thin 12-hour time without AM/PM, the date below, in the panel's local time, redrawn
once at each whole minute (one timer, none while stopped) and moved to a new spot every
`MOVE_EVERY_MIN` (4) minutes (the spot change glides over 6 s). It has no box behind it: the text sits straight on the black overlay. At night it is smaller, dim warm grey on black.

**Weird facts and Quotes styles.** `reader-style.js` (the two factories, `createFactsStyle` and
`createQuotesStyle`) over `reader-model.js` (`createDeck`, `holdMs`, `textSize`, `pickPlace`, `parseEntries`; tests in
`tests/js/reader-model.test.js` and `reader-style.test.js`): one entry at a time on a dark blue field with a faint slow glow
(`.saver-reader` in `style.css`, tinted by the album hue), moved to a new place for each entry and faded over 1.6 s.
A fact is held about 60 s (up to 90 s when long) under a small "Weird fact" label; a quote is held 45 to 90 s by length with
the author below in a smaller size, never under 28 px. The order is a shuffled deck: no repeat until the list is used up,
a reshuffle never starts with the entry that ended the last round, and two quotes by one author never follow each other.
At night the field is black, the text dim warm grey, and the label and glow are gone. DOM text and an opacity transition
only; no timer while stopped. The page fetches `facts.json` or `quotes.json` (same origin, in the site directory) the first
time the style starts, so a phone never loads them; a failed fetch shows nothing and retries every 30 s while running.

The lists are data and need care, because a false fact or a misattributed quote is the worst failure here.
`facts.json` is `[{ "text", "source" }]` (at least 150 entries, text at most 160 characters in our own words, `source` an
https Wikipedia page the claim was checked against, one fact per page, no topic mostly animals). `quotes.json` is
`[{ "text", "author", "source", "sourceUrl" }]` (at least 120 entries, text at most 220 characters, at least 12 authors, no
author above 12 percent). Quote text must match the cited source word for word, trimmed only to an excerpt on a clean
break, and may come only from the sourced section of the author's Wikiquote page or from the primary text (never from a
"Misattributed", "Disputed", "Attributed" or "Quotes about" section). `source` names the work, speech or interview and its
year (and the translation where one applies); for the Buddha it is a named Dhammapada verse in the public-domain
Muller translation. `sourceUrl` is where it was checked and the page ignores it. If an entry cannot be verified, drop it.
No em dashes or en dashes in any entry. `tests/js/reader-data.test.js` pins the shape, limits, counts and spread.

**Generative styles** (Flow field `flow`, Contours `contours`, Game of Life `life`, Harmonograph `harmonograph`). Each is a
pure model plus a thin style built on `canvas-style.js`, the shared shell: it makes a small canvas that CSS scales up, runs
one rAF loop capped at the style's fps (no loop at all while stopped; the page hiding stops the style), crossfades the album
hues over 3 s and eases a night mix (0 day, 1 night) over 3 s, so an hour passing never pops (`setNight` before the first
frame snaps). A style gives `{ width, height, fps(night), make }` and `make` returns a painter `{ frame(dt, { hues, hueVersion,
night }) }`; the 2d context and painter are made on the first start. `dt` is the real gap since the last drawn frame, capped
at 0.25 s. Colors come from `gen-color.js` (`buildColors`, `rgba`, on aurora's `tintColor`) as short tables rebuilt only when
`hueVersion` or the night mix changes, never per thread or per cell. Noise is `noise-math.js` (`hash3`, `noise3`, `fbm3`,
value noise with time as the third axis). Tests: `tests/js/{noise-math,flow-model,contours-model,life-model,harmonograph-model,canvas-style}.test.js`.

- **Flow field** (`flow-model.js`, `flow-style.js`): 320x192 canvas, 60 fps, 600 threads by day and 220 at night in typed
  arrays. Each thread moves 16 canvas px a second along `flowAngle` (`fbm3 * 4 pi`); the field drifts at 0.015 time units a
  second; a thread restarts elsewhere when it leaves the canvas or at 0.24 chance a second. Trails are the canvas faded by a
  black rect each frame with only this frame's segments stroked (`trailFade`: 0.07 day, 0.12 night
  at a 30 fps frame gap, rescaled by the real `dt` so trails last the same seconds at 60 fps; stroke alpha
  `trailAlpha`: 0.9 by day, 0.32 at night; colors at `trailLightness`: 0.84 by day, 0.5 at night), batched into one stroke per
  color bin (12). Night: fewer, fainter, darker threads.
- **Contours** (`contours-model.js`, `contours-style.js`): 400x240 canvas, 60 fps (the field moves slowly, and `t` advances by `dt`), a 51x31 grid of
  8 px cells over `fbm3`. `marchLevel` is marching squares with linear interpolation; the two saddle cells join their high
  corners only when the cell average is above the level. Eight levels, every fourth heavier (`levelView`); at night the odd
  levels fade out (weight `1 - night`), leaving four dimmer lines on black.
- **Game of Life** (`life-model.js`, `life-style.js`): 320x192 canvas of 4 px cells, 80x48 torus, redrawn at 60 fps, a step every 0.5 s (1.5 s at night, eased; `createStepper` counts
  steps from frame gaps and carries the remainder, so the pace is the same at any rate). A dying cell leaves a ghost that decays by `exp(-1.2 t)` drawn in 48 levels (`LIFE.ghostLevels`), and a newborn cell fades in over 0.35 s (`LIFE.birthS`, per-cell `birth` state in the model, 12 alpha levels from a table rebuilt only when the hues or the night mix change).
  `step()` reports a stall and adds a 20x18 patch at 30 percent density when the state hash repeats (`still`, or a `cycle` of
  up to 12 states), the population stays within 6 for 40 steps (`flat`), or it falls under 60 (`low`). Cells are colored by
  age; night is dim.
- **Harmonograph** (`harmonograph-model.js`, `harmonograph-style.js`): 400x240 canvas, 60 fps. `createHarmonograph` is the phase
  clock: draw 60 s, hold 20 s, fade 6 s, then a new random figure (`newFigure`: two pendulums per axis with ratios from small
  integers plus a hair of detune, damping 0.0045 to 0.0075; it ends where the envelope falls to 6 percent). Only the new
  stretch of line is drawn each frame and nothing during the hold; the fade is a black rect with alpha set so it reaches 2 percent
  in `fadeS`. Night: line alpha 0.3 instead of 0.6.

**Album cover mosaic** (`covers`, `covers-model.js`, `covers-style.js`; the hub half is "The cover collection"
below). Six columns of square covers (800x480 canvas, 8 px gaps, 6 px corners) scrolling up about 1 px a second, half
that at night; every 20 to 40 s one visible tile crossfades (2.5 s) to another cover. The page reads `cover-archive.json`
when the style starts and every 10 minutes while it runs, and the covers are the color (album hues are ignored).
No cover is ever on the grid twice: the grid holds every row (visible, partly visible and one buffer row), and a new
bottom row, a swap or a replacement for a failed image only picks covers not on the grid or fading (`createGrid`,
`pickCovers`; the tests run hundreds of recycles and swaps in a pool of 16). `chooseLayout` takes the most columns (6
down to 3) whose grid plus 2 spare the collection fills, so a small collection gets fewer, larger columns; under
`MIN_COVERS` (14, the three column grid plus spare) the style shows Aurora itself (its own `createAuroraStyle`
inside `.saver-covers`, `is-aurora`) and switches to the mosaic when a refresh brings enough. Columns never change
while it runs, and a refresh only grows the pool, so nothing jumps. Cost: a timer, never a rAF loop (a redraw every
250 ms by day, 500 ms at night, 16 ms, about 60 fps, while a crossfade runs); images decode off the hot path (`img.decode()`), only the
ones on the grid are kept, and a cover that fails to load leaves the pool. Night is CSS on the canvas (brightness and
saturation down) with a radial shade to black at the edges. Tests: `tests/js/covers-{model,style}.test.js`.

**Sky styles** (Night sky `sky`, Planets `planets`, Moon `moon`; design: `docs/superpowers/specs/2026-11-24-panel-screensavers-design.md`).
Same shape as the generative styles: a pure model plus a thin style on `canvas-style.js`, tested in
`tests/js/{sky-model,planets-model,moon-model,night-styles,moon-data}.test.js`. All three read the panel's own
wall clock (`env.now()`, local time, no location) and take the quiet-hours night through `setNight`. `stop()` now
clears the shell's `started` flag, so a night change while stopped snaps instead of easing.

- **Night sky** (`sky-model.js`, `sky-style.js`): 400x240 canvas scaled up. 1400 stars from a seeded random (stable
  field, size and brightness varied, about 8 percent warm or cool tinted) on a ring around a pole 130 px above the
  screen, turning 15 degrees an hour from the clock (`rotationAt`, so a restart never resets the sky). About one star
  in seven is on screen. Redraws at 5 fps (the stars move about 0.02 px a second), 60 fps only while a shooting star
  crosses; a star every 90 to 270 s by day and 600 to 1200 s at night, about a second long. Night: black sky, 650
  stars at 55 percent alpha in warm grey, shooting star alpha 0.4.
- **Planets** (`planets-model.js`, `planets-style.js`): 800x480 canvas at 1 fps (8 fps only during the night fade).
  Mean longitude at J2000 plus the JPL mean rate (Standish, "Keplerian Elements for Approximate Positions of the Major
  Planets", valid 1800 to 2050) plus the equation of centre to e cubed; heliocentric ecliptic, J2000 equinox, so
  precession since 2000 (about 0.4 degree) is ignored. Checked against astropy's built-in ephemeris on six dates: worst
  error 0.33 degree (Mercury), the others under 0.2. Rings 46 px apart from 46 px, tilted to 0.42, not to scale.
  `placeLabels` puts each name right, left, above or below its dot (and the corners) so no name overlaps another name,
  a dot or the edge; a 120 year sweep in the test pins it. The whole composition (sun, rings, dots, names, date) drifts
  on two slow sines (`driftAt`: 20 and 14 px, 420 and 310 s periods) against burn-in, and a day sweep keeps it on screen. Night: names off, rings and dots dimmed to half.
- **Moon** (`moon-model.js`, `moon-style.js`, `moon.jpg`, `MOON-CREDIT.md`): 800x480 canvas at 2 fps, and a frame
  draws only when the drift pixel, the phase pixel, the text or the night mix changed. The phase is the mean synodic
  month (29.530588 days) from the new moon of 2000-01-06 18:14 UTC; the real moon is up to about 14 hours off the mean,
  so phase can be half a day out (published new and full moons are within 0.7 day in the test). Waxing is lit on the
  right, waning on the left (northern hemisphere); libration and rise and set are out of scope. The photo is shaded per
  pixel (`shadeAt`: the sun's direction against the sphere normal through a smoothstep, so the terminator is soft; the
  dark side keeps 7 percent as earthshine) onto an offscreen canvas once per phase pixel, then drawn additively so the
  photo's black corners add nothing to the backdrop stars. The composition drifts on two slow sines (15 and 10.7 minute
  periods, 30 and 18 px), the text block following it. Night: photo at 45 percent, dim warm grey text.
  `moon.jpg` is the full-moon frame of NASA SVS 4236, rendered from Lunar Reconnaissance Orbiter data (not a camera
  photograph), cropped and resized to 600x600 (about 75 KB). It is the only third-party image in the repo; its source,
  credit and license wording are in `roles/room_picker/files/site/MOON-CREDIT.md`, and `moon-data.test.js` pins the file
  (under 150 KB, 600 px) and the note. The page loads it from its own directory; nothing is fetched at runtime.

The mockup ran these sped up; the real speeds are the ones above. Per-frame math measured on a laptop (no canvas drawing):
flow 58 us a frame, contours 240 us, life 22 us a step, harmonograph under 1 us; the browser's drawing is the real cost, so
the CPU budget (about 25 percent of one core on the Pi 5) is measured on the panel. The remedy order if one is over:
lower the style's one fps constant (60, then 45, then 30; night uses the same rate as day, so it never costs more), then a smaller canvas, then a shader (back to the coordinator first).

Modules in `roles/room_picker/files/site/`: `aurora-math.js` (pure colors, hue mixing,
ribbon curves), `aurora.js` (canvas drawing, 200 px wide, one rAF loop capped at `AURORA_MAX_FPS` (60),
3 s hue crossfade, no loop while stopped), `screensaver-model.js` (parameter parsing,
quiet-hours and idle rules, browser local time), `screensaver.js` (the overlay). Hues come
from `followCover` in `rooms.js`; with nothing playing the chroma is 0 and the tint uses
`chromaScale`, so it stays a faint blue-grey. The overlay swallows every pointer, touch and
key event while up and for 400 ms after the last one, so the first tap (with its pointerup
and click) only dismisses. The idle rule is re-checked once a minute: at 22:00 a panel idle
for 60 s or more shows at once; an overlay already up stays up at 06:00.

The wake-tap grab follows the live setting (see Panel settings): the daemon grabs input only while
the screen is dimmed to the night level with the screensaver off, so with the screensaver on one tap
wakes the screen and dismisses the overlay. The evdev grab from #184 stays for a panel with the
screensaver off. `panel_backlight.grab_wake_tap: true` becomes `--force-grab` (grab whenever the night
dim shows); the role no longer passes `--no-grab`. `dim_pct` is
tuned separately on the live panel, never in a screensaver change. Pass mark on the board at
the 60 fps cap: at most 20 percent total CPU on the Pi 3, 10 percent on the Pi 5.

## The cover collection

The hub keeps a collection of distinct MUSIC covers for the Album cover mosaic (`lib/snaphouse/coverarchive.py`,
fed by the now-playing service). Images are in `/var/lib/snaphouse/public/cover/archive/`, one file per picture named
by the SHA-256 of its bytes (`<hash>.jpg` or `.png`, so the same picture is stored once), served at
`/cover/archive/<name>` by the existing `/cover/` location. The index is
`/var/lib/snaphouse/public/nowplaying/cover-archive.json`, served at `/cover-archive.json` (nginx exact match, `no-cache`)
beside `play-history.json`: `{"covers": [{"url", "album", "artist", "added_at"}]}`, newest first, written atomically
and reloaded at start.

A cover joins when the current track's cover is found, by lookup or from the phone's own art (`Service._archive_current`,
once per cover, album and artist). It is skipped when its bytes are already held or a cover with the same normalized
album and artist is (casefolded, punctuation and whitespace collapsed, as the lookup does), and when the kind is known to
be a podcast or audiobook (`artlookup.route`). A track with an unknown kind is included. The file must be a JPEG or PNG
by its magic bytes and at most 4 MB; the source is only ever a `/cover/...` file that resolves inside the cover directory
(no `..`, no symlink out), and names from metadata are trimmed text, never paths. The cap is 1000; the oldest added entry
and its file go first. The collection is independent of the 50-play history and its covers pruning.

On first start with an empty collection it seeds from the history covers (with their album and artist, skipping known
podcasts and audiobooks and their lookup originals) and then every file in `cover/lookup` and `cover/history`; a
cached cover whose kind cannot be told is included with empty album and artist and is deduplicated by bytes only, and
its date is the file time. Nothing of the collection is committed: tests build tiny images from bytes. No new network
access: the collection only copies files the service already holds. The unit gains no write path (it has none to
restrict, it runs as `snapserver`, who owns `cover/`); the `metadata` role creates `cover/archive` (`snapserver`,
0755), the restart digest list includes `coverarchive.py`, and the on-device `nowplaying.sh` check reads the index.

## Panel layout

The wall panel (800x480, kiosk URL `?panel=1`) gets its own layout from the same page
(design: `docs/superpowers/specs/2026-11-23-panel-layout-design.md`, plan beside it). `rooms.js`
fetches `panel.js` by dynamic `import()` only when `panel=1` is present (the screensaver's gate), so
a phone never gets `html[data-panel]`, `panel.css` or any panel node
(`tests/js/rooms-panel-wiring.test.js`). `panel.js` builds the shell (a 96 px rail of Music, Climate,
Garage, Litter, More; a 48 px status strip) and the screens: `panel-music.js`, `panel-climate.js`,
`panel-garage.js`, `panel-litter.js`, `panel-more.js` (More, Frames, Gallery, Bluetooth, House health). The phone chrome is
hidden under `html[data-panel]`; `panel-dom.js` holds the DOM helpers. Bluetooth and House health move the
page's own pairing, devices and health sections into the panel, so their controllers are unchanged.

Decisions are pure and tested: `panel-model.js` (routes, rail, strip, now-playing bar, room columns,
climate cards), `panel-garage-model.js` (fill, button, arm), `panel-gallery-model.js` (More tiles, Gallery
pager, show buttons). Routes on the panel: `#listen` (Music), `#climate`, `#garage`, `#litter` (and `#litter-settings`, the robot settings, which keep Litter lit on the rail and have their own Back to Litter), `#more`, and More's
sub-screens `#frame`, `#frame/<id>`, `#gallery`, `#gallery/<id>`, `#settings` (Bluetooth), `#health`; a hash
the panel does not show falls back to `#listen`. While the panel is up, `rooms.js` skips its own
`applyHash`, tells the page which screen is showing through the `setScreen` hook (so the existing polling
rules follow), and polls climate and garage at their fast rates from every screen so the strip stays live.

Sizes live in `panel.css`, every rule under `html[data-panel]` (`tests/js/panel-css.test.js`): no text under
20 px except the rail labels (17 px) and More tile lines (19 px), targets at least 72 px. The existing
`@media (min-width: 720px) and (max-height: 540px)` block in `style.css` stays for phones held sideways.
Music has a now-playing bar and one column per room (a vertical fill that takes taps and drags in steps of
5, plus and minus, On/Off); Only here, Everything off and play history are phone only. `columnFit` flags a
room count where a column would leave under 60 px of fill (four rooms fit, a fifth does not); the page keeps
text sizes and the builder is told, not shrunk.

More is a 2 by 3 grid: Frames, Gallery, Bluetooth, House health, Screen and Screensaver (the last two only
when the kiosk URL carries a `pid`, see Panel settings; `moreTiles` takes a `settings` input and leaves them
out when it is null). More's tile line stays "All good" or "N need attention", but the House health screen lists every machine with a status (`healthRows` in `health-model.js`: OK, Needs attention with the short reason, or Not set up yet; problems first).

Switching screens crossfades for 150 ms (`SCREEN_FADE_MS`, `screenFade` in `panel-model.js`): `panel.js` puts
`p-screen-in` on the new screen and keeps the old one up as `p-screen-out`, absolutely placed with
`pointer-events: none`, so a tap lands on the new screen at once and nothing waits for the fade. Reduced motion
turns it off. Phones get none of it. The `panel` role also installs `grim`, so a change can be checked on the
real screen with a Wayland screenshot.

The panel's gallery viewer draws the same crop overlay and label (`crop-overlay.js`, read-only) but has no
Edit crop button and never loads `crop-editor.js` or `crop-preview.js` (`tests/js/rooms-crop-wiring.test.js`);
cropping is for phones and desktops. Its label text is 20 px.

Garage on the panel: the fill is how closed the door is, from `position` when it is a number (also while
stopped), else full when closed, empty when open, and a fixed 15 s sweep while opening or closing
(`TRAVEL_MS`). A down link or unknown state shows no fill, UNKNOWN with "Last seen", and a disabled button.
The first tap arms the button for 4 s (amber, "Tap to open" or "Tap to close"); the second posts
`garage/intent` and, if the reply says `confirm_required`, sends `garage/command` at once
(`onGarageTap(action, true)`): never a third tap, one send, the 2 s polling after it. Phones keep the
hub-decided confirm.

**Boards on the panel** (More > Frames > Boards; the page half is "Boards page (Frame tab)" above). The Frames
screen gets a fourth button, Boards, and `#frame/<id>/boards` is the screen `boards` (`resolvePanelScreen`; strip Back
returns to Frames through `backTarget`, and with two or more frames the strip title reads "Boards: <frame>"). Tap a
board to choose it (a tap alone never sends anything), then **Pin to <frame>** (`pin.what == "board"`, until unpinned,
through `pinBoard` and `pinBoardBody`), **Show now on <frame>** (`show_board` through the page's `sendFrameCommand`, so
`host.frameChange()`, the 90 s path for a frame that does not confirm and the plain copy all apply) or **Unpin from
<frame>** (the existing unpin request). Rules are pure in `panel-boards-model.js`: `boardsView` takes `now` and reads
the pin through the page's `pinSummary`, so a timed pin says "Pinned: Desk day until 9:50", a forever pin "until you
unpin", and an expired one is no pin. Pin and Show now are off until a board is chosen, Pin is off for the board
already pinned forever (on for a timed pin, so it can be made permanent), and Unpin is on for any live pin (a picture
pin too; choosing a board then says pinning it replaces what is pinned there). `showNowText` keeps the "Sent. Office
shows it within about 25 seconds, held until 9:50." line up while the frame changes (a failure or timeout says its own
words); the Sent line is cleared by a Pin, an Unpin and when the board change settles. `boardsRouteVisible` keeps the
route until the first frame read finishes. Tests: `tests/js/panel-boards-model.test.js` and, under a fake DOM,
`tests/js/panel-boards.test.js` (a row tap sends nothing, Pin posts once, a busy screen ignores a second tap, errors
show in the line, rows keep their nodes and scroll). The section is hidden (no Boards button, the route falls back to
Frames) when `frame-control.json` is missing, has no `boards` key, does not list the frame, or the frame's mirror is
offline. Thumbnails are `board-preview.js` from invented sample values. A row is a `div role="button"` (its preview is
made of divs, which a `button` may not hold) kept by board id across list changes. The panel's Unpin calls
`unpinFrame({ undo: false })`: no Undo toast (it sat on the Pin button and captured the tap) and a refusal shows in the
status line. Sizes (`html[data-panel]`, pinned by `tests/js/panel-css.test.js`, which computes the row height from the
CSS): rows 92 px (thumbnail 112 px wide), buttons 76 px, text at least 20 px, the status line one or two lines. Three
boards fit 800x480 with a one-line status (412 of 422 px); a two-line status or more than three boards scroll the list
inside itself, never the page. `panel.js` imports `panel-boards.js`; `rooms.js` only adds host hooks (`boardsInfo`,
`showBoard`, `post`, `refreshControl`, `unpin`, `clock`, `now`) and never imports it
(`tests/js/rooms-panel-wiring.test.js`). The panel never edits a board, a schedule, the gap or a calendar; phones and
desktops do those.

## Desktop layout

At 1100 px wide and over the same page becomes a desktop dashboard (design:
`docs/superpowers/specs/2026-11-25-desktop-layout-design.md`); under 1100 px nothing changes. The
shell (rail, floating banners, two-column screens) is below, then Home.

Detection is `desktop-model.js` (pure, `tests/js/desktop-model.test.js`): `DESKTOP_QUERY`
(`(min-width: 1100px)`) and `isDesktop({ matches, panel })`. `rooms.js` (`wireDesktop`,
`applyDesktop`) sets `html[data-desktop]` from a `matchMedia` change listener, so resizing across
1100 px switches with no reload. `?panel=1` never enters desktop mode and registers no listener.
`desktop.css` is linked with `media="(min-width: 1100px)"`, every rule scoped by
`html:not([data-panel])` (`tests/js/desktop-wiring.test.js` pins this), and it resets what the
sideways-phone block (`min-width: 720px` and `max-height: 540px`) would change, so a short desktop
window gets the desktop shell, never the sideways layout.

Shell: the `<nav id="tabs">` becomes a 200 px left rail (restyle only; `nav-model.js`, `syncTabs`
and `aria-current` are unchanged). `applyDesktop` moves the House title and `#everything-off` into
the rail (title first, then Everything off, then the destinations) and back to the top bar below
1100 px; ids and listeners are untouched. Everything off shows on every screen at desktop width
(`everythingOffHidden(screen, desktop)`); the phone keeps Listen only. The health and speaker banners
float over the top of the main area and the Undo toast floats at the bottom centre of it, none of
them changing layout height; the speaker banner still disables the room controls.

Other screens are up to 1200 px wide with CSS grid on the existing nodes: Climate (people and
thermostat left, automatic changes right), Garage (door left, settings and Recent right), Settings
(pairing left, paired phones and Not set up yet right), Frame (mirror and controls left, history and
settings right) and Gallery (the grid fills the width with larger tiles).

Polling: climate (15 s), garage (5 s) and litter (15 s) use their "shown" rate while their own tab shows, and also
while Listen shows at desktop width, because Home's chips read them (`climatePollShown`,
`garagePollShown`, `litterPollShown`). Both stay registered with `page-timers.js`, so they sleep while the tab is hidden.
Entering desktop width on Listen refreshes both once.

**Home (Listen at desktop width).** A status strip across the top, then a left zone (about 60%) of
the Now playing hero over the mixer, and Play history (about 40%) on the right. Nothing new is
fetched. The strip is `#home-strip`, drawn by `desktop-home.js` (keyed patch) from `statusChips`
in `desktop-status-model.js` (pure, `tests/js/desktop-status-model.test.js`) over the parsed climate
and garage documents; `renderHomeStrip` in `rooms.js` runs after each poll and when desktop mode
changes, and draws nothing on a phone or the panel. Chips: who is home (the names, "Away" or "Not
sure who is home"), the thermostat (`thermostatView`: "68°, cooling to 74°", ", held" on override,
"Can't reach the thermostat", "Checking the thermostat"), and the garage ("Closed for 12 h 3 min").
Each is a link to `#climate` or `#garage` and is absent when its tab is hidden. Color: yellow when
the garage is open, opening or closing, or every person reads Not sure yet; red when the garage
reports an obstruction or lockout or its link is down; nothing else colors a chip. A fourth chip, the
litter box ("Litter ready, drawer 72%, visit 13:58"), follows the garage chip and links to `#litter`; it is
yellow for a full drawer (or any state wanting a look: fault, paused) and red when the box is offline, and is
absent when signed out, without a robot, or with its tab hidden (`litterChip` in `desktop-status-model.js`).

The hero keeps one height in every state, `--art + 2 * --pad`, where `--art` is
`clamp(200px, min(35vh, 22vw), 480px)` (about 420 px at 1200 px tall). The existing `#np` nodes
and ids are restyled in place (`#np` is `display: contents` inside the `#now-playing` grid). Nothing
playing: a CSS music tile and the how-to line beside it. Paused: art dimmed, "Paused" and Play.
`heroTransport` (`desktop-model.js`) decides the transport: buttons only for a Bluetooth track
with a player (`controllable`), `#np-airplay` ("Control from the phone") for AirPlay, nothing for a
Bluetooth track without one; the phone keeps its own rule. A missing album shows the artist alone
and a missing ends time shows nothing.

The mixer is one `li.room` card per room: name, a large percentage ("Off" or "Not responding" when
so), the fader, the switch, then Only here (its slot is held, hidden, so the switches stay level).
`volume-slider.js` takes `orientation` and `setOrientation`: vertical sets `aria-orientation`,
reads the pointer's y (top is 100; `slider-model.js` `pointerValue`, tests in
`tests/js/slider-model.test.js`), paints the fill with `clip-path` and the thumb with `translate`
(up from the bottom), and keeps the same keys (arrows 2, Page 10, Home/End) and the same
`volume-controller.js` rules. `applyDesktop` switches every card's slider when the window crosses
1100 px, so a resize needs no reload; the phone keeps horizontal sliders. Play history keeps its
card when empty ("Nothing played yet.") and scrolls inside it.

Fit: with a window at least 760 px tall (a nested `@media (min-height: 760px)` in `desktop.css`)
Home is exactly one viewport, the two zones end on the same bottom edge and nothing scrolls on the
page. Shorter windows scroll the page instead of crushing the faders (the mixer keeps 460 px).
Room and hero sizes scale with `vh` so 1100x760 still fits.

The Music section ("Play from the Mac") sits in the right column beside the hero, exactly as tall as the hero
(`--art + 2 * --pad`), so no row of the Home grid changes size and Home stays one viewport. It scrolls inside
itself with the search field pinned (`position: sticky`); Play history keeps the row beside the mixer. An open
album, playlist or artist page spans the Home frame and scrolls inside it. `desktop-wiring.test.js` pins that no
music rule touches `body` or `main`.

## Panel settings

The owner changes the panel's screen settings on the panel itself (design:
`docs/superpowers/specs/2026-11-23-panel-settings-design.md`, plan beside it in `plans/`). More has two
tiles, **Screen** (`#screen`: Brightness, Night dim, Night starts, Night ends) and **Screensaver**
(`#screensaver`: On or Off with Preview, Starts after, Styles, Change every, Brightness). Settings are per panel, stored on
the hub, and the values in `vars/all.yml` (`panel_backlight`, `panel_screensaver`, new
`panel_screensaver.brightness_pct: 40`) are only the defaults a panel uses until someone changes them.

**Hub.** `lib/snaphouse/panelsettings.py` (pure, stdlib) validates and stores; `artadmin.py` serves
`POST /api/panel/settings` (`X-Snaphouse: 1`, body `{"panel": "<id>", ...changed keys}`, reply
`{"panel", "settings"}`) and publishes `/panel-settings.json`
(`{"version": 1, "panels": {"<id>": {full settings}}}`, defaults filled in, nginx `no-cache`, served by
`roles/art_share/files/art.conf`). Keys in an entry: `brightness_pct` (20 to 100, step 5), `night_dim_pct`
(0 to 100, step 5), `night_start` and `night_end` (`"HH:MM"`, 30 minute steps, never equal),
`screensaver_on`, `screensaver_wait_s` (30, 60, 120, 300 or 600), `screensaver_styles` (a non-empty list of the twelve fixed style ids, registry order, no
duplicates; default `["aurora"]`), `screensaver_change_min` (0 for off, 5, 15, 30 or 60; default 15),
`screensaver_pct` (5 to 100, step 5). Strict types (a bool or float is not an int); a bad write stores
nothing. An older stored `screensaver_style` reads as a one-item `screensaver_styles` when the list is
absent and is never written again (`screensaver_style` is no longer a key). Unknown panel is 404. Panel ids come from the inventory (hosts whose roles include `panel`, one
`--panel` flag each in the artadmin unit, like the frame list); the defaults are passed as `--panel-*`
flags from the vars. **Origin rule:** the nginx `location /api/panel/` sets `X-Snaphouse-Origin` from the
`$snaphouse_origin` map (`hub_access`'s `homebody-origin.conf`, so a host with `art_share` must also have `hub_access` before it and
`homebody_bootstrap`; tests pin it) and the service refuses a write unless the header is `home` (403,
a missing header counts as the tunnel). Any device on the home network may change any panel.

**Page.** `panel.js` creates the store (`panel-settings-controller.js`: reads `/panel-settings.json` at load
and every 30 s, one `autosave-queue.js` queue with `{ delayMs: 0 }`, only the changed keys posted, a poll
never overwrites a pending, saving or failed queue), draws the two screens (`panel-settings.js`, a thin
renderer) and tells `rooms.js` through `host.settingsChanged`, which calls `screensaver.setSettings`
(replayed if the module loads later). The rules are pure in `panel-settings-model.js` (`parsePanelSettings`,
`checkPatch`, `stepPct`, `stepTime` which skips the other night time, `tileLines`, `barView`). The kiosk URL
values are the fallback (`settingsFromParams`) when the document is missing, malformed or has no entry for
`pid`; with no `pid` the page cannot save, so the two tiles and routes are hidden (`visible.settings`).
"Saved" and "Couldn't save. Retry" use `saveStatus`. The Screensaver page's Styles row reads "Aurora" for
one pick or "6 styles" for several and opens the Styles screen (`#screensaver-styles`, a More sub-screen
routed like Screensaver); the "Change every" row (Off, 5, 15, 30, 60 min) shows only with two or more
styles picked. Preview runs the real style full screen (ending on a click, or after 15 s) and asks the
daemon to hold the screensaver brightness: on the Screensaver page it shows the next style in rotation
(`host.nextStyle`), on the Styles screen the style last tapped (`tappedPreviewId`, the first pick if none).
`screensaver.js` takes its wait (one for day and night), hours and on/off from the settings; turning it
off closes an open overlay without the Now playing jump, and with it off nothing shows, the ambient view
included.

**Backlight daemon** (`lib/snaphouse/backlight.py`, flags `--panel-id`, `--settings-url`,
`--settings-cache`, `--local-port`, `--allow-origin`, `--screensaver`, `--screensaver-pct`,
`--force-grab`; the startup flags stay the fallback). One thread (`poll_loop`) reads now-playing and the
settings every 10 s (`SettingsWatch`: per-key validation in `parse_settings_entry`, the last good entry
cached atomically in `/var/lib/snaphouse/backlight/settings.json` and used at start, so an unreachable or
rebooting hub never changes the screen). The combined rule is `Settings.target_pct`: before the wait it is
Brightness; after it, music (playing or paused under 5 minutes) gives the screensaver brightness with the
screensaver on and Brightness with it off (no night dim either way); no music gives the night dim by night
and, by day, the screensaver brightness (on) or Brightness (off). A touch returns to Brightness. The wake
tap grab holds only while night-dimmed with the screensaver off (`grab_wanted`). **Local API:** on
`127.0.0.1` only, `backlight_local_port` (8784) in `vars/all.yml`, passed to the page as `lp`:
`POST /preview {"pct": 0..100, "seconds": 0..15}` (3 s for a brightness tap, 15 s for the screensaver
preview, 0 cancels, capped at 15) and `POST /refresh` (read the settings now). Because the page is served
from the hub, the daemon answers the browser's CORS and Private Network Access preflight
(`Access-Control-Allow-Private-Network: true`) for the hub origin only (`--allow-origin`, from
`panel_url`); another `Origin` gets 403, no `Origin` (a local tool) is allowed. The page ignores a failed
local call; the 10 s read still applies the change. The two threads nudge the main loop through a
self-pipe in `_ActivityClock` so a preview or a saved change shows at once.

## Panel Now playing, resume and the music screensaver

Design: `docs/superpowers/specs/2026-11-23-panel-now-playing-design.md`. The panel's Music tab
leads with Now playing while there is a track (playing, or paused and resumable): a 300 px
cover, title, artist, progress with times, previous / play-pause / next (92 px tall) and a
Rooms button naming the rooms that are on. Rooms is the existing bar plus room columns; a tap
on the bar's art or title goes back, and 30 s on Rooms without a touch goes back on its own.
Paused reads "Paused on <phone>" (the connected phone from the Bluetooth devices list, or just
"Paused"), the art dimmed, Play in place of Pause. AirPlay shows "Control from the phone"; a
Bluetooth track with no player shows no transport. The panel's idle line ends after "connect
over Bluetooth" (`panelHowTo`); phones keep `howToText`. Rules are pure in `now-model.js`
(`nowView`, `pausedClock`, `ambientWanted`, `nextMusicView`, `roomsButtonLabel`, `returnDue`;
tests in `tests/js/now-model.test.js`); `panel-music.js` only draws and wires.

Resume is a hub rule. `nowplaying.py` keeps a paused Bluetooth track past the 600 s hold while
the House stream's properties carry `canControl` (the phone's player is present, from
`avrcp_meta.py`) and publishes it under a top-level `resume` block with `track` null, so the
nightstand frame sees exactly the document it saw before; the hold still clears AirPlay and a
Bluetooth track whose player went away. `controllable` is added to `track` and `resume`. The
`controllable` for a Bluetooth track is the House stream's `canControl` OR the Bluetooth stream's own: snapserver switches House to AirPlay when Bluetooth goes idle on a pause, and AirPlay reports `canControl` false while the phone's player still exists (issue #225).
page's `parseNowPlayingDoc` reads `resume` only when `track` is empty and marks it `held`. A hub
restart forgets a paused track (known limit, no persistence).

The screensaver follows the music at any hour: while a track plays, or was paused under 5
minutes ago, the overlay is the ambient Now Playing view (cover 340 px, title 40 px, artist
28 px, a thin progress line, background tinted by the cover hues); otherwise the Aurora, which
never runs while the ambient view is up. "Paused under 5 minutes" is each device's own clock
from the moment it first sees the track paused (`pausedClock`), never a hub timestamp, so a
kiosk restart during a pause restarts the count. The first touch only dismisses and lands on
Now playing (`#listen`, `showNow`) when there is a track.

The progress bars (the Now playing bar, the Rooms bar and the ambient line) glide between the once a second
updates: `data-glide="1"` on the fill turns on a 1 s linear transform transition (`panel.css`, off under reduced
motion). `progressGlide` in `now-model.js` decides: it sets `data-glide="0"` (no transition) for the first reading, a new track
(`trackKey`), a position that goes backwards, or a forward jump over `GLIDE_JUMP_S` (3 s).

While the same rule holds (`MusicWatch` in `backlight.py`, stdlib only) the night dim is skipped and the
backlight sits at the screensaver brightness (Brightness when the screensaver is off), no longer at full:
see the combined rule under Panel settings. The unit gets `SNAPHOUSE_HUB_ORIGIN` from `panel_url` (the
kiosk's own fallback `http://house.local` when unset) and passes `--now-playing-url`; a daemon
thread reads `now-playing.json` every 10 s (`track`, else the paused `resume` block), keeps its
last answer for 2 minutes after reads fail, then dims as before. With no URL the daemon behaves
as it did.

## Frame crop (hub)

Each picture can carry a saved 5:3 crop box that the frames cut instead of guessing (design:
`docs/superpowers/specs/2026-11-25-frame-crop-design.md`; contract in `docs/cross-repo-features.md`,
"Frame crop"). This section is the hub half; the frame and the page are separate PRs.

`lib/snaphouse/framecrop.py` is pure. `validate_crop` takes a box and the UPRIGHT picture size:
finite real numbers only (a bool or a string is not one), all in [0, 1], inside the picture, at least
400 px wide in picture pixels (or the largest box that fits, for a picture too small for that), aspect
within 1 percent of 5:3 and then `h` snapped to the exact value. `auto_window` and `auto_crop` are a
port of the window choice in nightstand's `detail_crop` (not the dither): they return the box as
fractions of the picture. `tests/python/test_framecrop.py` pins the port with a golden table: pictures
generated in the test (no photos), expected windows recorded by running nightstand's `detail_crop` on
them once (the file says how to regenerate). If nightstand's algorithm ever changes, regenerate the
table and bump `AUTO_CROP_VERSION` in `artlib.py` so cached boxes recompute.

`Library.set_crop` (served by `POST /api/art/crop`, `X-Snaphouse` guard only) stores `crops.json`
beside the control state file (`/var/lib/snaphouse/artadmin/`), `{"version": 1, "crops": {id: box}}`,
atomic, written under the admin lock like every other library write. Move, trash, restore and folder
rename re-key it after the file has moved (a failed move leaves the crop on the old id). It is never a
write to a picture, so Ente pieces can be cropped; their crops are keyed by Ente id and survive
re-syncs. `scan` prunes a crop whose picture is gone, judged by directory listings (art files, trash
files, the Ente album listing) and never by the rendition cache, and skips Ente ids while the mirror
root is unreadable. A rename over SMB is outside the API: the new name starts automatic and the old
crop is pruned (accepted, not fixed).

The index gains `crop` and `auto_crop` on every piece, and `landscape` is true for a piece with a
crop. `auto_crop` is computed in `_ensure_thumbnail` (the thumbnail pass) and cached as
`<thumbnail stem>.crop.json` in the thumbnail directory, pruned with its thumbnail; a thumbnail from
before this feature gets its cache on the next pass. Tests: `tests/python/test_framecrop.py`,
and the crop sections of `test_artlib.py` and `test_artadmin.py`.

## Boards (hub config)

Frame boards are configured on the hub and published inside `frame-control.json`; nothing
renders them and no data source feeds them yet (design:
`docs/superpowers/specs/2026-11-30-frame-boards-design.md`, contract in
`docs/cross-repo-features.md`, "Frame control file"). `lib/snaphouse/boardspec.py` is pure:
`LAYOUTS` (five, each an ordered list of slot sizes `large|wide|small`), `BLOCKS`, `BLOCK_FITS`
(calendar fits large and wide only), the option validators and `validate_board`. The nightstand
repo byte-copies `tests/python/fixtures/boardspec-table.json`; `test_boardspec.py` pins it, and
`SNAPHOUSE_REGEN_BOARDSPEC=1` rewrites it after a deliberate change (change the contract table
and nightstand in the same PR set).

`FrameControl` (`framecontrol.py`) stores `boards` (cap 12) and, per frame, `schedule` (cap 14)
and `gap_minutes` (5 to 60 step 5, default 5) in the same private state file and under the same
admin lock as the pin. The published document always carries all three keys. Rules live in
`_clean_schedule`: entries on one frame never overlap (per day, a window that wraps midnight
belongs to its start day and spills into the next), an alternation with art is 5 to 240 step 5
and never shorter than the gap, and a schedule is checked together with the gap it is saved
with. A board cannot be deleted while a schedule entry or a pin uses it (409, no cascade); a
pin whose board vanished from the state file reads as no pin and bumps `seq`. Writes are
`/api/frame/boards/save`, `/api/frame/boards/delete` and `/api/frame/schedule`, plus
`what: "board"` on `/api/frame/pin` and `show_board` on `/api/art/command` (a board and a
frame, both required; the hub sets `hold_until` ten minutes after issue). They carry the
`X-Snaphouse: 1` guard only, since they hold no personal data. Every refusal is a short
sentence the page shows as written.

## Boards data service

The hub's `snaphouse-boards` service (`lib/snaphouse/boards.py`, `boarddata.py`, `icscal.py`, role
`hub_boards`, hub only) keeps the owner's private calendar links and publishes `board-data.json`, the one
file the frames read for board blocks (design: `docs/superpowers/specs/2026-11-30-frame-boards-design.md`,
contract in `docs/cross-repo-features.md`, "Board data file"). It is a stdlib loopback HTTP service on
`boards_port` (8785, `vars/all.yml`, shared by the unit and nginx) behind `location /api/boards/`, run by
its own `boards` system user, hardened by systemd (`ProtectSystem=strict`, writable only
`/var/lib/snaphouse/boards` and `/var/lib/snaphouse/public/boards`, `UMask=0077`, no capabilities).

- **Secrets.** The links are in `/var/lib/snaphouse/boards/calendars.json`, mode 0600 in a 0700
  directory, written atomically (the service tightens the directory on start). A link is never logged,
  never in an error body, never returned by any route, and never in the repo or a test fixture (tests use
  an invented link with a canary fragment and assert it appears nowhere). Event titles are never logged;
  log lines carry calendar ids, counts, a fixed failure code and an HTTP status class.
- **Origin rule.** Every route, reads included, and `/board-data.json` need `X-Snaphouse-Origin: home`
  (nginx sets it from homebody's `$snaphouse_origin` map and always overwrites it; a missing header means
  the tunnel and gets 403). A host with `hub_boards` must also have `homebody_bootstrap` and `web`
  (`tests/python/test_boards_role.py`). Writes also need `X-Snaphouse: 1`. There is no per-frame key:
  frames are on the LAN.
- **Fetching.** `icscal.check_link` accepts only `https` links whose host is exactly `calendar.google.com`
  or `calendar.proton.me` (port 443, no userinfo); a stored link is re-checked on every load. At most 3
  redirects, each re-checked against the same two hosts; no cookies; User-Agent naming the public repo;
  10 s total deadline over DNS, connect (shared across the resolved addresses), TLS, headers and body (a
  watchdog shuts the socket down and each read gets only the time left, so a drip feed ends at the deadline); 2 MB body cap. Every 5 minutes per calendar, staggered by 20 s, with backoff
  (60 s doubling to 300 s) after a failure; the last good parse is kept and the calendar is flagged `stale`
  after 30 minutes without a good fetch. One calendar failing never delays another or blanks the document.
- **Parser caps.** `icscal.parse_calendar` never raises: 2 MB, 5000 events, 200 occurrences per rule,
  titles cleaned to one line of at most 120 characters. Expansion work is charged for what is actually
  examined (every candidate day in a period, BYSETPOS and BYMONTH included): each rule gets its own
  `EVENT_BUDGET` (20000 steps) inside a calendar-wide `STEP_BUDGET` (400000), and a rule that starts after
  that is spent still gets a small `FLOOR_BUDGET`, so a hostile rule cannot starve the events after it
  (`ParsedCalendar.steps` reports the work done, `truncated` says a rule ran out and the poll logs
  `budget=hit`). A rule line over `MAX_RULE_CHARS` (2000) is unsupported, BYDAY, BYMONTHDAY, BYMONTH and
  BYSETPOS are reduced to their distinct values, their sets are built once per rule and the BYSETPOS length
  is charged every period. A COUNT rule with no BY filters jumps to the window arithmetically. The line scan
  keeps reading past 5000 events (within `SCAN_DEADLINE_S`) but stores only an event that carries a rule or
  a RECURRENCE-ID, or whose dates reach the window (at most 5000 of each kind), so a calendar full of old
  one-offs never hides today's events. A rule that runs out of budget shows the occurrences found so far; DTSTART is always the first occurrence and counts toward COUNT, whether or not the rule would pick
  it (RFC 5545). It reads only today and tomorrow in the house zone (`/etc/localtime`). Unsupported rule
  parts leave the first instance only; `RDATE` is ignored. Calendar colors come from
  `X-APPLE-CALENDAR-COLOR` or `COLOR`, with an owner override (`color_source`). At most 6 calendars: one
  number, `boardspec.CALENDARS_MAX`, which `boards.MAX_CALENDARS` reuses (ids are never reused, so a board
  may name a removed id; readers ignore ids that are not linked). The duplicate check compares a normalized form (host case, trailing slash and query order do not
  matter; it never logs or returns a link) and runs with the store under one lock, so two requests for one
  link store it once.
- **The document.** `boarddata.build_document` has one builder per block (`BUILDERS`); a failing builder
  blanks only its own block. Indoor, garage and litter are copied (tile fields only, no cat names or
  weights) from homebody's own `homebody.json`, read from disk and re-read when its mtime changes (polled
  every 5 s); `printer` comes from the Bambu reader and `claude` from the Mac feed ("Boards feed" below). The
  file is written atomically with mode 0644 and left alone while the blocks are unchanged, apart from a
  refreshed `generated_at` at most once a minute.
- **nginx.** `boards.conf` also answers 404 to `location ^~ /boards/`, so the public boards directory is never
  served by path (it sits under the web root) even on a host without room_picker.
- **Verify.** `board_data.sh` checks the unit is active and the file is fresh. It reads the file and does
  not curl it, because a request from the hub itself reads as the tunnel and gets 403 by design.

## Board preview

The hub draws an unsaved board draft the way the frame would, from live data, for the Boards editor (design:
`docs/superpowers/specs/2026-12-04-board-real-preview-design.md`, contract in `docs/cross-repo-features.md`,
"Board preview"). `snaphouse-board-preview` (`lib/snaphouse/boardpreview.py`, role `hub_boards`, hub only) is a
stdlib loopback HTTP service on `board_preview_port` (8787, `vars/all.yml`, shared by the unit and nginx) behind
`location = /api/board-preview`. It must not import `snaphouse.boards`, so the secrets module is never linked into
it. The drawing is nightstand's `render_preview`, installed from a git sha in the `hub` extra of `pyproject.toml`.

- **Account and rights.** Its own `boardpreview` user and group, not in the `boards` group. It reads two world
  readable files (`board-data.json` and `frame-control.json`) and the venv under `/opt/snaphouse`, and writes
  nothing: the unit has no `ReadWritePaths`, `ProtectSystem=strict`, `UMask=0077`, no capabilities, `MemoryMax=256M`
  and `CPUQuota=50%`. It never reads the private boards state (calendar links, printer or feed secrets).
- **Origin and guard.** `X-Snaphouse-Origin` must be exactly `home` (nginx sets it from homebody's
  `$snaphouse_origin` map and always overwrites it; a missing header means the tunnel and gets 403) and
  `X-Snaphouse: 1` is required. Both are checked before the body is read. A host with `hub_boards` must already have
  `homebody_bootstrap`, as for the boards service.
- **Limits.** Body 4 KB with a required `Content-Length` and a 5 s read deadline, at most 8 slots, JSON depth at most
  5, repeated keys refused. One render at a time (a second waits at most 2 s, then 503). One global bucket of 6
  renders per second with a burst of 12, then 429. An image cache of 32 keyed by the canonical draft, the
  `board-data.json` version, the 15 minute clock bucket (with its UTC offset) and the forecast version, so a data
  change or a bucket roll never serves an old picture and two drafts never mix. Tests: `test_boardpreview.py`.
- **Forecast.** Fetched only when the draft has a weather slot, from exactly `api.open-meteo.com` (https, no redirects,
  5 s deadline, 64 KB cap), held 15 minutes in memory (60 s after a failure), one fetch at a time, so at most one
  fetch per 15 minutes. The coordinates and time zone come only from the published `weather_location` (a city
  centre the owner chose), never from the draft. The fetch is a keyless GET and sends only those coordinates and a
  User-Agent naming the public repo.
- **No logging of values.** Log lines carry counts, status codes, cache hit or miss, byte counts and timings. Never a
  board name, option, event title, value, forecast or coordinate; an error reply is a fixed sentence or a boardspec
  sentence and never echoes the input; a 500 logs the exception class name only.
- **Pin and drift.** The nightstand sha in `pyproject.toml` and `uv.lock` is the renderer. The byte-copied contract
  fixture `tests/python/fixtures/board-preview/` (nightstand's `tests/fixtures/preview-contract/`) is checked by
  `test_board_preview_contract.py` (at most 3 percent of pixels differ). A nightstand PR that changes a golden is
  followed by a pin bump PR here: edit the sha, `uv lock --upgrade-package nightstand`, re-copy the fixture.
  `tools/check-render-pin.py` (stdlib; run with `uv run --no-project --with pillow --with httpx python3 tools/check-render-pin.py`) compares
  the pinned commit's `render_revision()` with nightstand main and exits 1 when the pin is behind.
- **Verify.** `board_preview.sh` checks the unit is active and runs the service's own `--selftest` (a time-only
  draft rendered with the installed code; no network, nothing written). It does not curl the route, because a request
  from the hub itself reads as the tunnel and gets 403 by design. A host that does not apply `hub_boards` has no
  check.
- **Files.** `lib/snaphouse/boardpreview.py`, `roles/hub_boards/templates/snaphouse-board-preview.service.j2`, the
  `/api/board-preview` block in `roles/hub_boards/templates/boards.conf.j2`, `roles/hub_boards/files/verify.d/board_preview.sh`.
  Tests: `test_boardpreview.py`, `test_board_preview_role.py`, `test_board_preview_contract.py`,
  `test_check_render_pin.py`.

## Boards feed

The Mac posts Claude usage to the hub (`POST /api/boards/feed`, `lib/snaphouse/claudefeed.py`, handled by the boards
service; contract in `docs/cross-repo-features.md`, "Board data file", *Claude*). The Mac job is "Mac feed" below.

- **Secret.** `/var/lib/snaphouse/boards/feed-secret`, 64 hex characters, mode 0600 in the 0700 boards directory, owned
  by the service user. It is sent in `X-Snaphouse-Feed` and compared with `hmac.compare_digest`; a missing and a wrong
  secret get the same 403. It is never logged, never returned by any route, never in the repo or a test fixture (tests
  use an invented canary). A file that is missing, loose, a link or malformed reads as "not set up" and the endpoint
  answers 404, never a default. The service re-reads it on each request, so `rotate` needs no restart.
- **CLI** (`snaphouse feed`, root, hub): `setup` creates the secret and prints it once, `rotate` replaces it and prints
  the new one once, `status` says whether a secret exists and the age of the last post. Setup and rotate refuse unless
  stdout is a terminal, so the secret never reaches a pipe or a log. There is no `show`; a lost secret is rotated. The
  file is written with `write_private` (mode 0600 from the first byte, `fchown` on the open descriptor, never by path).
- **Limits.** Home origin only (403 for the tunnel or a missing header, before the secret is looked at). After 5 wrong
  secrets within a minute the endpoint answers 429 for the rest of that minute, even to the right secret (one global
  counter; the cost is that a LAN client can hold the feed off a minute at a time). A request with no secret header gets the same 403 but is never counted, so a web page cannot lock the Mac out. A reset time outside 2000 to 2100 (UTC) is a 400, and a repeated JSON key is a 400. The body is at most 4 KB,
  `Content-Length` is required, and the whole body must arrive within 5 s. nginx has its own 4k cap on the exact
  `/api/boards/feed` location.
- **Stored.** Only the last accepted document, in `claude.json` (0600, atomic), so a restart keeps it. Logs carry counts and
  status codes ("feed post accepted limits=2"), never the secret, a percentage or a reset time. No outbound network change.

## Mac feed

`tools/mac-feed/` is the Mac half of the Claude block. It is not an Ansible role and no machine applies it; the owner
installs it by hand on the Mac (`tools/mac-feed/README.md`). `macfeed.py` is stdlib only and runs on Python 3.9 (the
system Python), once every 120 s under a launchd agent (`StartInterval`, `RunAtLoad`, `ProcessType Background`, no
`KeepAlive`, so no respawn storm; it always exits 0).

- **Reads gantry, read only.** `POST <gantry>/api/actions/usage.limits` with `{}` and an addon token that has only the
  scope `usage:read` (`gantry token create --kind addon --scopes usage:read`). Only the Claude agent with status `ok` counts;
  `five_hour` becomes `five_hour` ("5 hours") and `seven_day` becomes `weekly` ("Week"); other buckets are ignored.
  Percent is rounded to a whole number and the reset time is converted to UTC. The reply is validated strictly (a bool is
  not a number, NaN and Infinity are refused, a repeated key is refused, 64 KB cap). A recognized bucket whose reset
  time is null or unusable is skipped (gantry sends null for a window with no usage) and its sibling still posts; a
  failure counts only when no bucket survives.
- **Posts to the hub.** `POST <hub>/api/boards/feed` with `X-Snaphouse-Feed`, no redirects, no proxy. Each request has
  a hard 10 s deadline in all (`signal.setitimer`, the job is single threaded), so a peer that drips bytes cannot hold a
  run. Plain `http` is accepted only for `.local`, single-label, loopback, private or link-local hosts; any other host
  needs `https` (`lan_host`, `check_url`).
  No usable gantry data (limits off, scope missing, service down, bad reply) posts nothing for the first two runs in a
  row and `{"claude": null}` from the third, then every run until gantry recovers (the count is in `state.json`). A hub
  4xx or 5xx or a network error is logged by status or kind and never changes that count.
- **Secrets.** Hub address, feed secret and gantry token live only in
  `~/Library/Application Support/snaphouse-mac-feed/config.json` (0600 in a 0700 directory), written by
  `install.sh` from hidden prompts inside `macfeed.py install-config`, so they never pass through the shell, argv, the
  environment, the plist or the repo. The job opens the file with `O_NOFOLLOW`, checks the mode, type and owner by `fstat`
  and refuses to run on a loose file or directory (logging only the problem code). The log,
  `~/Library/Logs/snaphouse-mac-feed.log` (0600, at most 200 KB, trimmed in place), holds timestamps, status codes, kinds
  and counts only: never a percentage, a name, an address, the token or the secret. Tests use a canary for each.
- **Install and remove.** `tools/mac-feed/install.sh` needs a GUI login session (it says so over ssh), picks
  `/usr/bin/python3` when 3.9 or newer, else the first suitable `python3` on PATH, and refuses one inside the checkout
  or a venv (`python_problem`). It prompts, writes the config, copies `macfeed.py` into the 0700 app directory (the plist
  runs that copy, so removing or switching the checkout changes nothing; run `install.sh` again to update it), renders
  the plist with absolute paths and runs `launchctl bootstrap` (retried once after 2 s). `uninstall.sh` asks first and
  removes the agent, the copy, the config and the log. Both are safe to run again. Never run them from an agent session;
  the secret is typed by the owner. Create the feed secret on the hub with `snaphouse feed setup`; after
  `snaphouse feed rotate`, run `install.sh` again and answer `n` at "Keep it?" to type the new one. A gantry address
  other than `localhost` or `127.0.0.1` must be in gantry's `GANTRY_ALLOWED_HOSTS` (else `gantry status=421`).
- **Tests.** `tests/python/test_macfeed.py` (injected clock and HTTP, invented values, no network); `shellcheck` covers
  `tools/mac-feed/*.sh` in CI. No change to the hub's outbound list: the Mac posts to the hub, and gantry is on the Mac.

## Printer reader

The hub reads a Bambu Lab printer (left in cloud mode, no printer setting is ever changed) for the
board's printer block (design: `docs/superpowers/specs/2026-11-30-frame-boards-design.md`, settled item
9; contract in `docs/cross-repo-features.md`, "Board data file"). It is subscribe only. `lib/snaphouse/mqttmini.py`
is a stdlib MQTT 3.1.1 client over `ssl` that can write exactly five packets (CONNECT, SUBSCRIBE at QoS 0
to one topic, PINGREQ, DISCONNECT, and PUBACK for a QoS 1 message). There is no function that builds a
PUBLISH, and `encode_packet` refuses type 3 and every type outside `ALLOWED_OUT`; `tests/python/test_mqttmini.py`
pins that and records every byte sent to a fake broker. The parser caps a body at 256 KB, a topic at 256
bytes, a length at four bytes, refuses QoS 2 and any packet type a listener should not get, and raises only
`MqttError` (a fuzz test pins it). Reconnects back off from 5 s to 5 min with jitter.

`lib/snaphouse/bambu.py` is the reader. It connects to the printer's TCP 8883 (a constant, not a setting) as
user `bblp` with the LAN access code as the password and reads `device/<serial>/report`. The address must be
in 10/8, 172.16/12, 192.168/16, 169.254/16, fc00::/7 or fe80::/10 (`lan_address_ok`, an explicit list: not
`is_private`, which also admits 6to4, mapped and reserved ranges), checked at every connect and by `setup`.

- **Secrets.** Host, serial and access code live only in `/var/lib/snaphouse/boards/printer.json`, mode 0600 in
  the 0700 boards directory, owned by the `boards` user. The reader refuses to run on a looser mode and logs only
  a fixed code (`file-mode`, `dir-mode`, `invalid`, `unreadable`). None of the three values and no job name is
  ever logged, printed, put in an error text or in `board-data.json` (tests use canaries). The job name is not
  written to the state file either.
- **Certificate pin.** The printer's certificate is self-signed. The leaf's SHA-256 is stored on the first
  connect in `printer-cert.sha256` (0600), after the printer has accepted the login and the subscription, so a
  wrong device is never pinned. A different certificate is refused right after the handshake and
  before CONNECT, so the access code never reaches it; the log says `printer certificate changed, not connecting`
  with the first 8 hex characters of each fingerprint. `snaphouse printer forget-cert` removes the pin
  (`setup` also removes it when the address or serial changes).
- **Delta reports.** Bambu sends partial reports and a subscribe-only client cannot ask for a full one
  (`pushall` is a publish), so `PrinterState` merges fields as they arrive and a field is unknown until seen.
  Finished and Failed stay until the next print starts and show how long ago. `printer-state.json` (0600, no
  job name) keeps them and the last `gcode_state`, so the nightly reboot does not blank the block: a persisted
  Finished or Failed shows at once, a persisted IDLE shows idle at once (unless progress deltas say a print
  began while the hub was down, then it is unknown), and a persisted RUNNING, PREPARE or PAUSE shows printing
  or paused only once a delta that can only belong to a print (`mc_percent` 1 to 99, or `mc_remaining_time`
  above 0; a settling 100 percent or 0 minutes does not count) arrives after the restart. The same test lets a
  print that began while the hub was down replace a persisted Finished or Failed. A restored idle or printing
  state whose saved time (refreshed every 5 minutes while the link is up) is over a day old is unknown until a
  live report; Finished and Failed are kept however old. Before any of that, `data` is null.
- **Online and as_of.** `online` means the link is alive, not that a report came lately: an idle printer sends
  no reports for hours. Any completed packet (a report or a PINGRESP, answered every 30 s) is a heartbeat;
  `online` is true while the last one is under 120 s old (30 s after the link drops, so a quick reconnect does
  not flap), and the block's `as_of` is the last heartbeat (republished at most once a minute), so a printer
  that is switched off drops the link, reads `online: false` and goes stale after `stale_after_s`. Bytes of a
  packet that never completes do not count, and neither does a refused login: the CONNACK is read before the
  subscription is confirmed, so only a confirmed session produces heartbeats. A refused login logs and prints
  "the printer refused the connection (check the access code)" (never the code).
- **Urgent.** A move into FAILED, or a first nonzero `print_error` while printing, sets `urgent:
  "print_failed"` for 10 minutes. `print_error` 50348044 (`PRINT_ERROR_CANCELLED`, "task cancelled") is the
  owner's own cancel: the state still reads `failed`, but it is never urgent (confirm on a real printer).
- **Service.** `snaphouse-boards` starts the reader in a thread when `printer.json` exists and stops it when it
  goes; absent means `printer.data: null` and no log noise. The block is republished when a shown value changes
  (percent in 1 percent steps) and its `as_of` moves at most once a minute otherwise; a changed
  `printer.json` (mtime or inode) restarts the reader, so `setup` takes effect without a service restart (the old
  thread is waited for first, so two readers never write the pin and state together). A reader failure never
  touches the calendar or other blocks. The unit sets no IP filter (systemd cannot filter by port); the port
  and address rules are enforced in code.
- **CLI** (`snaphouse printer`, root, on the hub): `setup` (refuses without a terminal, because getpass would
  echo; hidden prompts, shapes checked, writes the file, restarts nothing, and tells the owner to run
  `snaphouse printer probe`), `probe` (one-shot, read only: waits up to 60 s and prints only field names, state,
  percent, minutes left, whether the certificate was pinned, and `data flowing (the printer's mode was not
  changed)` or `no data received`), `forget-cert`, `status`. Root never changes ownership by path inside the
  service-owned directory (the service user could swap a symlink in): files are created 0600 and `fchown`ed on
  the open descriptor (`write_private`), the config and the pin are opened with `O_NOFOLLOW | O_NONBLOCK` and
  must be regular files (a FIFO planted there cannot hang a root command). The role has no task on the printer
  files at all, and every task that names the two service-owned directories is a `file`, `stat`, `copy` or
  `template` with `follow: false` (or the account with `create_home: false`); a test scans the whole task text,
  so a `command`, `shell`, `lineinfile`, `recurse` or a path in a variable fails it. Hidden prompts go through an injectable `getpass` in tests.
- **Verify.** `board_data.sh` also checks, when `printer.json` exists, that the files are private and the
  document carries a printer block. It never checks the block's age: a quiet printer must not fail an update.

## Music from the Mac

Apple Music from the house page (design: `docs/superpowers/specs/2026-12-04-apple-music-hub-design.md`, contract in
`docs/cross-repo-features.md`, "Music (hub service and Mac helper)"). Hard rules for anyone changing it:

- **Home only.** Every music route and file is `home` origin only, reads included; the tunnel never reaches the library.
  The index is personal data: no title, artist or playlist name in a log, an error body, a test fixture or a report (tests
  use invented titles).
- **The Mac calls the hub.** Nothing listens on the Mac mini (it is also the owner's work machine). The helper uploads an
  index and covers, long-polls for commands (25 s) and reports state. No new outbound access from the hub.
- **No wake, no queueing for later.** The Mac is kept awake. When the helper is not polling the hub refuses a command at
  once ("The Mac is not responding."); a command never plays minutes after it was pressed.
- **No playlist in the owner's library.** The helper keeps the Play next queue itself and starts the next item when the
  current one ends (never while repeat is on).
- **Helper identity.** A small signed Swift host with its own bundle id is the launchd program and spawns the stdlib Python
  helper; macOS grants Media Library and Automation to that identity only. It is rebuilt only when its source changes.
  Scripts sent to Music are built from validated 16 hex character ids, never from titles.
- **Secret.** Separate from the Claude feed secret, created and rotated with `snaphouse music setup | rotate | status`,
  shown once on a terminal, compared in constant time, with a wrong-secret limit. Never run the Mac installer from an agent
  session.
- **Page rules** live in `music-model.js` (pure); `music-card.js` only draws. The page asks first when a phone is playing
  and turns on the living room when every room is off; the hub decides neither.

## Weekly maintenance window

Every Debian host applies the `maint` role (after `selfupdate`; on the hub after `hub_contract`, which makes the hook
directories). `snaphouse maint run` (`lib/snaphouse/maint.py`, a systemd timer, Tuesday, slots in `maint_slots`: office
02:00, nightstand 02:20, panel 02:40, house 03:00) upgrades every apt origin once a week. Contract in
`docs/cross-repo-features.md`, "Maintenance window and hooks". It ships disabled: `maint_enabled: false` installs the units
and `/etc/snaphouse/maint.json` but leaves the timer stopped. Rules for anyone changing it:

- **The window logic is pure and injected.** `run_window` and `verify_after_boot` take a clock, an apt runner, hooks, a
  notifier and a `Paths` object, so tests use `tests/python/maint_fakes.py` and temp dirs. Nothing in a test touches apt,
  systemd or the network. Never run the window, `snaphouse maint run` or the installer on a real machine from an agent
  session; `--dry-run` is for the owner.
- **One lock for every apply.** The window takes `/run/lock/house-apply.lock` itself (polling, up to `lock_wait_s`), and every
  host's self-update unit runs under `flock` on the same file. A window starts before that host's daily unattended-upgrades
  reboot and cancels it with `shutdown -c` when it reboots itself.
- **Rollback is one shot, from saved copies.** Repos drop old versions after `apt-get update`, so the apt cache is not a
  rollback source. Before upgrading, the window runs `apt-get -s dist-upgrade` and saves the `.deb` of every package it
  would replace under `/var/lib/snaphouse/maint/rollback/<date>/` (copied from `/var/cache/apt/archives` when still there,
  else rebuilt with `dpkg-repack`, which the `maint` role installs; the last two windows are kept). The pre-window versions
  are also in `pre-<date>.txt`. `verify-after-boot` takes the same apply lock (waiting up to `lock_wait_s`, else it alerts "needs the owner" and tries nothing) before it runs apt or dpkg, checks `apt-get -s install` for conflicts, then reinstalls the saved files
  with `dpkg -i` once. The `rollback-done` stamp stops a loop, and a package with no saved copy is named in the alert
  (partial rollback). Post-boot hooks alert and never roll back.
- **The apt cache is cleaned after a good upgrade.** The window runs `apt-get clean` once `dist-upgrade` succeeds (never on an abort path), since the rollback copies were saved before it. `--dry-run` waits up to 10 s for the lock and says when it is busy. A missed start or a lock timeout also sends a log record.
- **Within a release only.** The window runs plain `apt-get dist-upgrade` over the sources the host already has (there is no
  origin list to maintain; daily unattended-upgrades keeps its own Security-only pattern). It never edits apt sources or the
  codename, and it stops with an alert before upgrading when `apt-get -s dist-upgrade` shows any `Remv`. The file
  `/var/lib/snaphouse/maint/paused` makes the window do nothing. On the hub `docker.io`, `containerd`, `runc`,
  `docker-compose-plugin` and `docker-buildx-plugin` are held with `apt-mark hold` for the window and released in a
  `finally` (a package the owner already held stays held).
- **ntfy never blocks.** `lib/snaphouse/notify.py` never raises, spools up to 50 messages (title, body, priority and topic
  key only, never the URL or token) and flushes them on the next send. URL, token and topics live only in the untracked
  `local.yml`. A log record carries counts and a host name, never a package version or a hook name.
- **Watch and scan share the switch.** `snaphouse watch run` (`lib/snaphouse/watch.py`, `snaphouse-watch.timer`, every
  10 minutes) and `snaphouse scan run` (`lib/snaphouse/scan.py`, `snaphouse-scan.timer`, Monday 12:00 local) ship disabled
  and start with `maint_enabled`. Both exit 0 whatever happens and never fail a machine; ntfy trouble never matters.
  - *Watch.* Root filesystem over 85 percent alerts once a calendar day while over. Memory: with
    `/proc/pressure/memory`, `some avg60` above 20; without it (the Pis' kernels have PSI off) MemAvailable under 10
    percent of MemTotal, or under 25 percent with swap use over 50 percent (swap alone is not a trigger: a Pi's small swap sits
    above half with RAM free). Three bad samples in a row alert once for the episode and the first
    good sample sends a recovery note. State `/var/lib/snaphouse/watch.json` (0600, atomic; a corrupt file is reset). A
    send that did not go out is not remembered, so the next run retries; but when ntfy is configured (`notify.configured()`)
    notify has spooled it, so it counts as delivered and an outage yields one spooled alert, not one per run. An alert or recovery also leaves a `watch` record on the log topic.
  - *Scan.* `debsecan --suite <codename> --only-fixed --format summary`, kept to lines saying "high urgency" (the
    `packages` format has no urgency), plus on the hub `trivy image --quiet --ignore-unfixed --severity HIGH,CRITICAL
    --format json --db-repository ghcr.io/aquasecurity/trivy-db:2 --skip-version-check` for each distinct image `docker ps`
    lists (the pinned DB repository keeps ghcr.io the only database host; trivy's default tries `mirror.gcr.io` first). Only findings absent from last week's
    `/var/lib/snaphouse/scan.json` (0600, atomic) alert, at high priority, cut at 30 lines. A tool that fails keeps its
    source's old findings and sends one default priority "scan incomplete" notice. Every run leaves a `scan` record with
    `cve_high`. Limit stated, not hidden: Debian's tracker has no entry for Raspberry Pi Foundation packages.
  - *Pins.* `debsecan` comes from apt on every host. trivy is a GitHub release pinned by `trivy_version` and
    `trivy_sha256` (per arch) in `vars/all.yml`, installed on the hub only and skipped when the version matches. Bump the
    version and both sums together from the release's `trivy_<version>_checksums.txt`.
  - Tests: `test_watch.py`, `test_scan.py`, `test_maint_scan_role.py` (fake runners, canned debsecan and trivy output).
- **The hub always says it rebooted** ("the app needs unlocking"), because a reboot locks an app the owner unlocks by hand.
- **A new check** installs with the usual static `dest` and the `snaphouse-managed-check` marker (`maint.sh`).
  `tests/container/maint.sh` probes the real apply for each host.

## Hub contract v1 (homelab seam)

The `hub_contract` role (hub only, right after `selfupdate`; `site.yml` installs its reload script in a pre_task, because selfupdate flushes web's pending nginx reload mid-play) installs a versioned seam for the separate homelab repo
(contract in `docs/cross-repo-features.md`, "Hub contract v1"): `/etc/snaphouse/contract` (`house_contract=2`),
an empty `/etc/nginx/homelab.d/` that `conf.d/homelab-include.conf` includes at http level, and
`/usr/local/sbin/house-nginx-reload`, the only way to reload nginx on the hub. Every hub reload handler calls it
(`snaphouse_hub_contract`, set in `site.yml`, picks the script or the plain service reload, so the Pis are unchanged)
and treats exit 3 (a broken homelab drop-in was quarantined, nginx reloaded) as success; exit 1 means the break is
ours and nothing changed. Every host's `snaphouse-update.service` (the Pis too, since the maintenance window) runs under `flock` on `/run/lock/house-apply.lock`
(`SuccessExitStatus=75`, `TimeoutStartSec=40min`, `HOUSE_APPLY_LOCK_HELD=1` so the script does not retake the lock).
A new nginx reload handler needs the same two-handler shape; `tests/python/test_hub_reload_wiring.py` fails without it.

**Reserved ports.** `9100-9199` belongs to homelab (9100 is its status listener). Ports 53 and 2222 are also reserved
for homelab. Snaphouse never takes a port in that block or those two; pick the next free one below it.

## Renovate

`renovate.json` and `.github/workflows/renovate.yml` open dependency bump PRs once a week (the workflow runs Monday
12:00 UTC and on `gh workflow run renovate.yml`; the config's own window is before 06:00 Monday Pacific). It covers the
GitHub Actions in `.github/workflows`, the `pyproject.toml` ranges, `uv.lock` (lockFileMaintenance) and the AirPlay image
in `vars/all.yml` through a regex manager that moves `shairport_image_tag` and `shairport_image_digest` together. The three
variable lines must stay adjacent and in that order, or the pattern stops matching (`tests/python/test_renovate.py`).

- **Merge policy.** Patch updates automerge as a PR only after CI passes (`platformAutomerge` off, 3 day minimum release age).
  Minor, major and lock file maintenance PRs carry `needs-owner` and never automerge. Vulnerability alert PRs carry `security`,
  skip the release age and never automerge. At most 2 PRs an hour and 5 open. Renovate creates its labels itself.
- **Never proposed.** Docker engine packages (held by the weekly window), cloudflared, and the checksum coupled pins (uv,
  snapcast, ente CLI, trivy), which stay manual. The nightstand git sha in `pyproject.toml` belongs to the render pin flow
  (`render-pin.yml`), so Renovate ignores it.
- **Inert until the token exists.** The owner types the secret in person: `gh secret set RENOVATE_TOKEN` with a fine-grained
  personal access token for this repository (contents, pull requests, issues and workflows read and write, metadata read).
  Without it the job logs "RENOVATE_TOKEN is not set" and exits 0. Agents never create, read or print the token.
- **Security PRs are not pushed to ntfy from Actions** (the ntfy token is not stored in GitHub). The Mac weekly summary
  surfaces PRs labelled `security`.
- The Renovate action is pinned to a full commit sha with its release tag in a comment; bump both together.

## Tooling

- Python: `uv run pytest tests/python`. Dev deps (pytest, pyyaml) are in
  `pyproject.toml`; `uv.lock` is committed.
- Python package management is always uv, on the machines too. Never install
  Python libraries with apt (`python3-*`) or pip. The `common` role installs a
  pinned uv from GitHub (`uv_version` in `vars/all.yml`); on-device Python runs
  from a uv-synced venv off `pyproject.toml`/`uv.lock` (`uv sync --frozen
  --no-dev`), with runtime deps kept separate from the dev group. Stdlib-only
  modules (like `lib/snaphouse/status.py`) need no venv.
- JavaScript: `node --test tests/js` (plain ES modules, no build step).
- Ansible: `ansible-playbook --syntax-check site.yml`, and `ansible-lint`.
- Shell: `shellcheck`.
- Container apply: `tests/container/run.sh` (needs docker).

CI runs all of the above on every pull request. `main` is protected; changes
land by PR with CI green.

## Cross-repo

`snaphouse` is the hub of a two-repo system; `nightstand` (the bedside e-ink
frame on the `nightstand` host) consumes snapserver's API and the art share. The seams
and pinned contracts (status file schema, art listing, the art index and control files,
`/jsonrpc` proxy) are in `docs/cross-repo-features.md`. A change to a seam updates that
file and both repos' docs in the same PR set. The pull-request template carries the
completeness checklist.
