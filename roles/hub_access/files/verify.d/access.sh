#!/usr/bin/env bash
# snaphouse-managed-check: self-update prunes this when the applied checkout drops it
# snaphouse Cloudflare Access verifier check, managed by Ansible (roles/hub_access). Proves the
# unit is active and answers on loopback: a request with no token must get 200 and no member
# mark. It never needs the network (no key fetch happens without a token), so an outage at
# Cloudflare cannot fail an update. Run by `snaphouse verify` on a real machine.
set -euo pipefail

if ! systemctl is-active --quiet snaphouse-access.service; then
    echo "snaphouse-access.service is not active" >&2
    exit 1
fi

port="$(sed -n 's/.*--port \([0-9]*\).*/\1/p' /etc/systemd/system/snaphouse-access.service | head -n1)"
reply="$(curl -fsS -D - -o /dev/null --max-time 5 "http://127.0.0.1:${port}/verify")"
if grep -qi '^x-snaphouse-member:' <<<"$reply"; then
    echo "the verifier marked a request with no token as a member" >&2
    exit 1
fi
