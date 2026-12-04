#!/usr/bin/env bash
# snaphouse-managed-check: self-update prunes this when the applied checkout drops it
# snaphouse board preview check, managed by Ansible (roles/hub_boards). The hub runs the
# live board preview service. This check proves the unit is active and that the installed
# code can still draw a board (the service's own --selftest renders a time-only draft).
# Run by `snaphouse verify` from /etc/snaphouse/verify.d on a real machine.
#
# It cannot curl the route: a request from the hub itself reads as the tunnel and gets a 403
# by design. The selftest needs no network and writes nothing.
set -euo pipefail

if ! systemctl is-active --quiet snaphouse-board-preview.service; then
    echo "snaphouse-board-preview.service is not active" >&2
    exit 1
fi

if ! PYTHONPATH=/opt/snaphouse/lib PYTHONDONTWRITEBYTECODE=1 \
    /opt/snaphouse/.venv/bin/python -m snaphouse.boardpreview --selftest >/dev/null 2>&1; then
    echo "the board preview selftest failed" >&2
    exit 1
fi
