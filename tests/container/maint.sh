#!/usr/bin/env bash
# Maintenance window probe, run INSIDE the container right after site.yml was applied for one
# host (run.sh does this for every host; the host key is the first argument).
#
# The window itself is tested with fakes in tests/python/test_maint*.py. This proves what only a
# real apply can: the units, the apt config and the settings file are installed with the right
# content for this host, the timer is NOT enabled (it ships disabled), the on-device check
# passes, and the installed code reads the settings and answers `status`. Nothing runs apt.
set -euo pipefail

host="${1:?usage: maint.sh <host key>}"
fail=0
check() { # description, expected, actual
    if [ "$2" = "$3" ]; then
        echo "ok   $1 (${3})"
    else
        echo "FAIL $1: expected ${2}, got ${3}" >&2
        fail=1
    fi
}
rc_of() { local rc=0; "$@" >/dev/null 2>&1 || rc=$?; echo "${rc}"; }

slot="$(python3 -c "import sys, yaml; print(yaml.safe_load(open('/repo/vars/all.yml'))['maint_slots'][sys.argv[1]])" "${host}")"
is_hub=false
if python3 -c "import sys, yaml; sys.exit(0 if 'hub_contract' in yaml.safe_load(open('/repo/vars/hosts.yml'))['snaphouse_hosts'][sys.argv[1]]['roles'] else 1)" "${host}"; then
    is_hub=true
fi

check "timer slot" "OnCalendar=Tue *-*-* ${slot}:00" "$(grep '^OnCalendar=' /etc/systemd/system/snaphouse-maint.timer)"
check "timer is not enabled" "0" "$(find /etc/systemd/system/timers.target.wants -name 'snaphouse-maint*' 2>/dev/null | wc -l | tr -d ' ')"
enabled="$(python3 -c "import yaml; print(str(yaml.safe_load(open('/repo/vars/all.yml'))['maint_enabled']).lower())")"
if [[ "${enabled}" == "true" ]]; then
    check "apt keeps debs" "1" "$(grep -c '^APT::Keep-Downloaded-Packages "true";' /etc/apt/apt.conf.d/53snaphouse-maint)"
else
    check "apt keeps no debs while disabled" "0" "$(test -e /etc/apt/apt.conf.d/53snaphouse-maint && echo 1 || echo 0)"
fi
check "settings say hub or not" "${is_hub}" "$(python3 -c "import json; print(str(json.load(open('/etc/snaphouse/maint.json'))['is_hub']).lower())")"
check "state dir mode" "700" "$(stat -c '%a' /var/lib/snaphouse/maint)"
check "verify check passes" "0" "$(rc_of bash /etc/snaphouse/verify.d/maint.sh)"
check "code reads the settings" "${is_hub}" "$(PYTHONPATH=/repo/lib python3 -c "
from pathlib import Path
from snaphouse import maint
print(str(maint.load_config(Path('/etc/snaphouse/maint.json')).is_hub).lower())")"
check "status answers" "0" "$(PYTHONPATH=/repo/lib rc_of python3 -m snaphouse.maint status)"

if [ "${is_hub}" = true ]; then
    check "hook dir pre-reboot" "755" "$(stat -c '%a' /etc/snaphouse/maint.d/pre-reboot.d)"
    check "hook dir post-boot" "755" "$(stat -c '%a' /etc/snaphouse/maint.d/post-boot.d)"
fi

exit "${fail}"
