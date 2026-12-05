#!/usr/bin/env bash
# snaphouse-managed-check: self-update prunes this when the applied checkout drops it
# snaphouse music check, managed by Ansible (roles/hub_music). The hub runs the music
# service, which rewrites music-state.json at least once a minute, even while the Mac
# helper is offline (the Mac may legitimately be off, so the file's age is the test, not
# its content). This check proves the service is up and the file is fresh. Run by
# `snaphouse verify` from /etc/snaphouse/verify.d on a real machine.
#
# It reads the file directly. nginx refuses music-state.json to anything that is not a
# home Wi-Fi request, and a request from the hub itself reads as the tunnel, so curl
# would get a 403 by design.
#
# It retries for up to 45 seconds before failing: right after an apply the service may
# still be starting and writes its first document on its first pass. The window stays
# well under `snaphouse verify`'s 60 second per-check timeout.
set -euo pipefail

FILE=/var/lib/snaphouse/public/music/music-state.json
MAX_AGE_S=180

# Sets WHY to the first failing condition and returns 1, or returns 0 when all hold.
WHY=""
ready() {
    if ! systemctl is-active --quiet snaphouse-music.service; then
        WHY="snaphouse-music.service is not active"
        return 1
    fi
    if [ ! -f "${FILE}" ]; then
        WHY="music-state.json is missing"
        return 1
    fi
    local age
    age=$(( $(date +%s) - $(stat -c %Y "${FILE}") ))
    if [ "${age}" -gt "${MAX_AGE_S}" ]; then
        WHY="music-state.json is stale (${age} s old, limit ${MAX_AGE_S} s)"
        return 1
    fi
}

deadline=$(( $(date +%s) + 45 ))
while ! ready; do
    if [ "$(date +%s)" -ge "${deadline}" ]; then
        echo "music check failed: ${WHY}" >&2
        exit 1
    fi
    sleep 2
done
