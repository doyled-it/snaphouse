#!/usr/bin/env bash
# snaphouse-managed-check: self-update prunes this when the applied checkout drops it
# snaphouse board data check, managed by Ansible (roles/hub_boards). The hub runs the
# boards service, which publishes board-data.json for the frames and rewrites it at
# least once a minute. This check proves the service is up and the file is fresh and
# well formed. Run by `snaphouse verify` from /etc/snaphouse/verify.d on a real machine.
#
# It reads the file directly. nginx refuses board-data.json to anything that is not a
# home Wi-Fi request, and a request from the hub itself reads as the tunnel, so curl
# would get a 403 by design.
#
# It retries for up to 45 seconds before failing: right after an apply the service may
# still be starting and writes its first document on its first pass. The window stays
# well under `snaphouse verify`'s 60 second per-check timeout. Nothing here prints any
# calendar value; only structure is checked.
set -euo pipefail

FILE=/var/lib/snaphouse/public/boards/board-data.json
MAX_AGE_S=180

ready() {
    systemctl is-active --quiet snaphouse-boards.service || return 1
    [ -f "${FILE}" ] || return 1
    local age
    age=$(( $(date +%s) - $(stat -c %Y "${FILE}") ))
    [ "${age}" -le "${MAX_AGE_S}" ] || return 1
    jq -e '.version == 1 and (.generated_at | type == "string") and (.blocks | type == "object")' \
        "${FILE}" >/dev/null 2>&1
}

deadline=$(( $(date +%s) + 45 ))
while ! ready; do
    if [ "$(date +%s)" -ge "${deadline}" ]; then
        echo "board data is missing, stale, or the boards service is not running" >&2
        systemctl is-active --quiet snaphouse-boards.service || echo "snaphouse-boards.service is not active" >&2
        exit 1
    fi
    sleep 2
done
