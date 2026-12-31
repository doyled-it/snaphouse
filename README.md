# snaphouse

Synced whole-house audio on Snapcast: a ZimaBlade hub and two Raspberry Pis that play the same music in three rooms, configured by Ansible and kept current from this repo.

The design is in `docs/superpowers/specs/2026-11-06-snaphouse-design.md`.

## Bootstrapping a machine

On a freshly flashed machine, clone this repo and run `sudo ./bootstrap.sh`. It
installs the tools, writes the local settings file, runs the first apply, and
turns on the self-update timer.

The first run opens `/etc/snaphouse/local.yml` in `$EDITOR` (vi by default), so run
it from a terminal. Without one (for example `ssh host sudo ./bootstrap.sh` without
`-t`), it writes the file, stops before the first apply, and asks you to edit the
file and run it again.

A machine selects its config by hostname, so it must already be named after its
inventory key in `vars/hosts.yml` (`house`, `office`, or `nightstand`). When you
repurpose a machine that still carries another name (the ZimaBlade shipped as
`casaos`), name it during bootstrap:

```
sudo ./bootstrap.sh --host office
```

`--host` validates the name against `vars/hosts.yml`, then sets the hostname
(and the `127.0.1.1` line in `/etc/hosts`) before the first apply. It is
idempotent: run it again and a matching hostname is left untouched. Without
`--host`, the current hostname is used unchanged.

## The room picker

The hub serves a room-picker page on the LAN: one on/off toggle and a volume
slider per room, what is playing, and a per-machine health line. It also has a
Frame screen that mirrors the piece a frame is showing and lists what came before
it. With more than one frame (the nightstand and the office), a switcher at the
top of the Frame screen chooses which frame to look at and control; a frame whose
mirror is missing (offline, or not yet installed) is marked, and the other frame
is unaffected. Its Back, Next, pin, and art history all act on the chosen frame,
and Settings carries a per-frame quiet-hours section alongside the shared
settings. The hub republishes each frame's art history same-origin, so a frame's
section appears only once it has shown something. On the 7-inch touch panel the
same page lays out in two columns in landscape (now playing beside the rooms),
chosen by a media query. Open it in any browser on the home network.

Open it at `http://house.local/`. On Android this works once the browser has the
local network permission (see below); if a phone or app still cannot resolve
`.local` names, use the hub's IP address instead, and give the hub a fixed address
with a DHCP reservation on the router so that bookmark keeps working. The address
is the household's, so it is not written down in this repo. The
page itself fetches only same-origin paths, so once it loads it needs no further
name resolution from the phone: the hub polls every machine for the health line.

If the page will not load on a phone even by IP address ("Unable to connect"),
check these, in this order:

- **Android's per-app local network permission.** Recent Android versions block
  apps, browsers included, from reaching devices on the home network until
  allowed: Settings, Apps, the browser, Permissions, then "Nearby devices" or
  "Local network", set to Allow.
- **A VPN with a kill switch.** It can block local traffic. Turn on the VPN
  app's "allow LAN connections" option (and reconnect the VPN), or make sure
  Android's own "Block connections without VPN" is off. The same applies to a
  laptop: if nothing on the home network answers, check its VPN first.
- **HTTPS-only browser modes.** The page is plain `http` on the LAN. Type the
  `http://` address explicitly and accept the browser's "not secure" prompt once.

## The control panel

One of the machines is a wall or counter control panel: a Raspberry Pi 3 with the
official 7 inch touch display, running the room picker full screen so you can
toggle rooms and set volume without a phone. It boots straight into the picker.
There is no login and no desktop: a single-app compositor (cage) runs Chromium in
kiosk mode on the hub's page, and the service restarts it if it ever exits. After
a power cut the panel comes back on its own, waits for the hub to answer before
opening the page (so it never flashes an error), and shows the picker once the hub
is up, even if that takes a moment.

The screen dims during the quiet hours and wakes to full on a touch, returning to
the low level after a minute idle; during the day it stays full. The backlight
levels, the idle timeout, and the quiet-hours window are in `vars/all.yml`
(`panel_backlight`). The tap that wakes a dimmed screen only wakes it: while the
screen is dim the backlight service holds an exclusive grab on the touchscreen, so
the page never sees that tap. It lights the screen at once, swallows the touch
until the finger lifts, then lets go, so the next tap works the page as usual. It
never holds the touchscreen while the screen is at full brightness.

The panel's card boots in a Pi 3 or a Pi 5. A Pi 3 detects the 7 inch display
itself; for a Pi 5 the role writes a `[pi5]` section into `/boot/firmware/config.txt`
naming the `vc4-kms-dsi-7inch` overlay, which other boards ignore. On a Pi 5, use
the 22-way to 15-way display cable in the port labelled CAM/DISP 0 (or set
`panel_pi5_dsi_port: 1` in the role vars for CAM/DISP 1).

The hub address the panel opens is the one piece of per-home config it needs, and
like every other address it stays out of the repo: set `panel_url` in the
machine's untracked `/etc/snaphouse/local.yml` (see `local.example.yml`). Left
unset, the panel uses the hub's `http://house.local/` mDNS name; set it to the
hub's reserved IP if `.local` is not usable at boot on this network. If the
display is mounted turned, set `panel_rotation` (0, 90, 180, or 270) for that host
in `vars/hosts.yml`; it rotates the picture and the touch together, so a tap lands
where it looks.

## Bluetooth

The hub receives audio from a phone over Bluetooth through a long-range Realtek USB adapter
(an RTL8761BU, TP-Link UB500 Plus class) on a short USB extension cable. It was chosen for range
to the balcony: the extension lets the adapter sit clear of the hub's case and cabling. The
`bluetooth` role installs `firmware-realtek` (from Debian's `non-free-firmware` component,
which it enables in the apt sources if needed) wherever a receive adapter is configured;
without that firmware the adapter stays down.

To swap adapters, plug in the new one, set `bt_receive_adapter` in the untracked
`/etc/snaphouse/local.yml` to its address (see `local.example.yml`), let the next update apply,
then pair the phone to it (below). A different chipset may need a different firmware package.

The receive adapter advertises itself to phones as the house stream name ("House"). To use a
household-specific Bluetooth name instead, set `bt_receive_alias` in the untracked
`/etc/snaphouse/local.yml` (see `local.example.yml`). It is optional, an empty value means the
default, and it changes the Bluetooth name only: AirPlay and the stream names stay as they are.

### Pairing a phone

A phone pairs once before it can stream. Open the room-picker Settings on the hub and tap
"Pair a phone": the hub becomes discoverable and pairable for 120 seconds. Then open Bluetooth
on the phone, tap Pair new device, choose the house speaker, and tap Pair; you can stay on the
phone and come back to the page when it is done. The hub accepts the first phone that asks
(there is no code to compare on the page, because switching to the browser dismisses Android's
own pairing dialog), declines any later request in the same window, trusts the new phone so it
reconnects on its own, and closes the window. The page then shows who paired, or that nobody did
before the window closed. The window always closes again (on a time out, a stop, or a service
restart), so the hub is never left discoverable.

`snaphouse pair phone` does the same thing from a terminal on the hub, but keeps the numeric
comparison: it shows the code and asks you to confirm it at the keyboard. Both share one window driver, which runs the whole thing in a single long-lived
`bluetoothctl` session: the pairing agent that makes pairing allowed stays registered for the
whole window. An earlier version set pairable in a throwaway session and then started a separate
agent, and with BlueZ's `AlwaysPairable=false` the adapter dropped bondable the moment that
first session's agent went away, so every phone was refused with "Pairing Not Allowed" (Android
showed "incorrect PIN"). The web side is served by the `snaphouse-pairing` service, a loopback
HTTP API nginx proxies on the hub at `/api/pair/`; it runs on the hub only (the host with a
`bt_receive_adapter` set) and is LAN-only, like every other hub service. The phone's and the
adapter's addresses are never logged.

## Now playing

The hub runs a small service, `snaphouse-nowplaying`, that is the single source of
now-playing data for the whole house. It follows the House stream through snapserver
and publishes two files the room-picker page and the bedside frame both read:
`now-playing.json` (the current track, with a ticking progress bar driven by a position
anchor) and `play-history.json` (the last 50 plays). For a track that arrives without
cover art, such as from Bluetooth, it looks one up from public catalogues (Apple's podcast
search, Open Library, MusicBrainz and the Cover Art Archive) in the background, carrying
only the track, show, book, or artist names. Both files are served same-origin on the LAN,
so the page and the frame never resolve another machine's name to show what is playing.

## Managing the art

The bedside frame rotates through an art library the hub keeps at `/srv/snaphouse/art`,
shared over SMB so you can drop images in from a computer. A second hub service,
`snaphouse-artadmin`, lets you manage that library and the rotation from the room-picker page
instead: upload photos or artwork, sort them into folders and choose which folders rotate,
delete a piece (recoverable from a trash folder for 30 days), set how often the frame changes,
and skip to the next piece, go back, or show a chosen one now. It runs on loopback behind
nginx, every change needs a request only the page can make, and uploads are stripped of all
metadata (so a photo's location never leaves your phone). The service publishes a library
index and a small control file the page and the frame both read, kept current within a minute
even when you add files over the share directly.

## Part of a multi-repo system

`snaphouse` is one of several repos. A feature usually spans repos; before calling
one done, cover its full cross-repo surface (API contract, config/env, deploy,
docs). Start cross-repo work from the hub repo with the siblings cloned. See the
hub's `docs/cross-repo-features.md` and `CONTRIBUTING.md`.

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE). The bundled Instrument Sans fonts keep their own license, the SIL Open Font License 1.1 (`roles/room_picker/files/site/fonts/OFL.txt`).
