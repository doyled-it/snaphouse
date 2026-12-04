# Mac feed

A small job for the owner's Mac. Every 2 minutes it reads the Claude usage limits (5 hours and the
week) and posts them to the hub, which shows them on the frame boards.
The numbers come from Orca first (its CLI, which already holds fresh ones, so nothing extra to set
up) and from gantry, read only, when Orca has nothing usable.
It is not part of any machine's Ansible apply. Python 3.9 or newer (the system `python3` is fine), no
packages.

## Before you install

1. On the hub, create the feed secret (it prints once, only on a terminal):

   ```
   snaphouse feed setup
   ```

   Lost it? `snaphouse feed rotate` makes a new one and the old one stops working.

2. On the Mac, create a gantry token that can only read usage:

   ```
   gantry token create --label "Mac feed" --kind addon --scopes usage:read
   ```

   The token prints once. Limits must be turned on in gantry (Settings, Agents), or the job has
   nothing to send and clears the block after three runs.

## Install

From a checkout of this repo, in a terminal on the Mac:

```
tools/mac-feed/install.sh
```

It asks for the hub address (default `http://house.local`), the feed secret (hidden), the gantry
address (default `http://127.0.0.1:7420`) and the gantry token (hidden). It saves them in
`~/Library/Application Support/snaphouse-mac-feed/config.json` (readable only by you), installs
`~/Library/LaunchAgents/local.snaphouse.mac-feed.plist` and loads it. The job runs from a private copy,
`~/Library/Application Support/snaphouse-mac-feed/macfeed.py`, so moving or deleting the checkout does not
affect it. To update the job after pulling a newer checkout, run `install.sh` again (answer `y` to keep the
saved config). The plist holds paths only, never a secret. Run it in a Terminal on the Mac itself (logged in
at the screen), not over ssh. It uses `/usr/bin/python3` when that is 3.9 or newer, otherwise the first
`python3` on your PATH that is, and refuses a python inside the checkout or a venv.

To change the hub address, gantry address, secret or token (for example after `snaphouse feed rotate`),
run `install.sh` again and answer `n` at "Keep it?", then type the new values.

A gantry address other than `localhost` or `127.0.0.1` must be listed in gantry's `GANTRY_ALLOWED_HOSTS`, or
gantry answers 421 (logged as `gantry status=421`). Plain `http` is accepted only for the home network
(`.local`, a single-word name, or a private or loopback address); anything else must be `https`.

## Check and remove

- Log: `~/Library/Logs/snaphouse-mac-feed.log` (at most 200 KB; times, status codes and counts only).
  `hub status=200` means the hub took the post. On the hub, `snaphouse feed status` shows the age of the last post.
- Run once by hand: `python3 tools/mac-feed/macfeed.py`
- Remove: `tools/mac-feed/uninstall.sh` (asks first; removes the agent, the installed copy, the config and the log).

## What the log lines mean

`orca ok limits=2` means the numbers came from Orca and gantry was not asked. `orca problem=<code>` means
Orca gave nothing usable and the job fell back to gantry: `missing` (Orca is not installed at
`/Applications/Orca.app`), `exit` (the command failed), `timeout`, `toobig`, `json` (a reply of an
unexpected shape), `status` (Orca's Claude numbers are not ok), `stale` (older than 15 minutes), or `empty`
(no limit with a usable percent and reset). The job reads only Orca's Claude limits, never its account
names or emails, and logs none of its text. Orca is only run for `account list --json`; nothing in it is
changed. A run counts as a failure only when both Orca and gantry give nothing.

`config problem=file-mode` (or `dir-mode`, `symlink`, `owner`, `invalid`, `missing`): the config is not safe or
not valid; fix with `chmod 600` on the file and `chmod 700` on its folder, or run `install.sh` again.
`gantry status=401` means the token is wrong or revoked, `403` means it lacks `usage:read`, `gantry data=unusable`
means limits are off or gantry had no fresh numbers. `hub status=403` means the secret is wrong (rotate and
reinstall), `404` means the hub has no feed secret yet, `429` means too many wrong secrets in a minute.
