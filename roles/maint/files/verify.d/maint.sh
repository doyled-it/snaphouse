#!/usr/bin/env bash
# snaphouse-managed-check: self-update prunes this when the applied checkout drops it
# snaphouse maintenance window check, managed by Ansible (roles/maint). Proves the window's
# files are in place and, when the timer is enabled, that it is active. It never runs apt and
# never touches the network. The timer ships disabled, so "not enabled" is a pass.
set -euo pipefail

for unit in snaphouse-maint.service snaphouse-maint.timer snaphouse-maint-verify.service \
    snaphouse-watch.service snaphouse-watch.timer snaphouse-scan.service snaphouse-scan.timer; do
    if [ ! -f "/etc/systemd/system/${unit}" ]; then
        echo "/etc/systemd/system/${unit} is missing" >&2
        exit 1
    fi
done

if ! python3 -c 'import json,sys; json.load(open("/etc/snaphouse/maint.json"))' 2>/dev/null; then
    echo "/etc/snaphouse/maint.json is missing or not valid JSON" >&2
    exit 1
fi

if [ ! -d /var/lib/snaphouse/maint ]; then
    echo "/var/lib/snaphouse/maint is missing" >&2
    exit 1
fi

if command -v systemctl >/dev/null 2>&1 && systemctl is-enabled --quiet snaphouse-maint.timer 2>/dev/null; then
    if ! systemctl is-active --quiet snaphouse-maint.timer; then
        echo "snaphouse-maint.timer is enabled but not active" >&2
        exit 1
    fi
fi

# The weekly scan needs debsecan everywhere and trivy on the hub (maint.json says which host is the hub).
if ! command -v debsecan >/dev/null 2>&1; then
    echo "debsecan is not installed" >&2
    exit 1
fi
if python3 -c 'import json,sys; sys.exit(0 if json.load(open("/etc/snaphouse/maint.json")).get("is_hub") else 1)' 2>/dev/null; then
    if ! command -v trivy >/dev/null 2>&1; then
        echo "trivy is not installed" >&2
        exit 1
    fi
fi

for unit in snaphouse-watch.timer snaphouse-scan.timer; do
    if command -v systemctl >/dev/null 2>&1 && systemctl is-enabled --quiet "${unit}" 2>/dev/null; then
        if ! systemctl is-active --quiet "${unit}"; then
            echo "${unit} is enabled but not active" >&2
            exit 1
        fi
    fi
done
