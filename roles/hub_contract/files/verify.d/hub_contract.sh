#!/usr/bin/env bash
# snaphouse-managed-check: self-update prunes this when the applied checkout drops it
# snaphouse hub contract check, managed by Ansible (roles/hub_contract). Proves the files
# the homelab repo's preflight looks for are in place: the contract file, the drop-in dir and
# the reload script. It reads only local files and never touches nginx.
set -euo pipefail

if ! grep -qx 'house_contract=1' /etc/snaphouse/contract 2>/dev/null; then
    echo "/etc/snaphouse/contract is missing or does not say house_contract=1" >&2
    exit 1
fi
if [ ! -d /etc/nginx/homelab.d ]; then
    echo "/etc/nginx/homelab.d is missing" >&2
    exit 1
fi
if [ ! -x /usr/local/sbin/house-nginx-reload ]; then
    echo "/usr/local/sbin/house-nginx-reload is missing or not executable" >&2
    exit 1
fi
