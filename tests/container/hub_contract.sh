#!/usr/bin/env bash
# Hub contract v1 probe: real nginx and real flock against house-nginx-reload.
#
# Run INSIDE a container, right after site.yml has been applied for the hub (run.sh does
# this). test_house_nginx_reload.py checks the script's logic against a fake nginx; this
# exercises it with the nginx apt installed:
#
#   - the contract file, homelab.d and the include conf are in place
#   - exit 0 with an empty homelab.d, and with a valid drop-in server block
#   - exit 3 when a drop-in is broken: the file is quarantined and nginx still serves
#   - exit 1 when the snaphouse config itself is broken: the drop-in stays where it was
#   - the apply lock: a held lock makes a caller that has not got it exit 1, and
#     HOUSE_APPLY_LOCK_HELD=1 skips it
#
# There is no systemd in the container, so a `systemctl` shim turns `reload nginx` into
# `nginx -s reload` against an nginx started here.
set -euo pipefail

script=/usr/local/sbin/house-nginx-reload
drop=/etc/nginx/homelab.d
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

check "contract file" "house_contract=2" "$(cat /etc/snaphouse/contract)"
check "include conf" "include /etc/nginx/homelab.d/*.conf;" "$(cat /etc/nginx/conf.d/homelab-include.conf)"
check "homelab.d is empty after the apply" "0" "$(find "${drop}" -type f | wc -l | tr -d ' ')"
check "verify check passes" "0" "$(rc_of bash /etc/snaphouse/verify.d/hub_contract.sh)"

shim=/tmp/shim-bin
mkdir -p "${shim}"
cat > "${shim}/systemctl" <<'SHIM'
#!/usr/bin/env bash
[ "$1 $2" = "reload nginx" ] && exec nginx -s reload
exit 1
SHIM
chmod +x "${shim}/systemctl"
export PATH="${shim}:${PATH}"
nginx
sleep 1

check "exit 0, empty homelab.d" "0" "$(rc_of "${script}")"

cat > "${drop}/forge.conf" <<'CONF'
server {
    listen 80;
    server_name forge.example.invalid;
    location / { return 200 "forge\n"; }
}
CONF
check "exit 0, valid drop-in" "0" "$(rc_of "${script}")"
# `nginx -s reload` only signals the master, so give the new workers a moment.
got=""
for _ in 1 2 3 4 5 6 7 8 9 10; do
    got="$(curl -fsS --max-time 5 -H 'Host: forge.example.invalid' http://127.0.0.1/ | tr -d '\n')"
    [ "${got}" = "forge" ] && break
    sleep 0.5
done
check "the drop-in server answers by name" "forge" "${got}"

echo "this is not nginx config;" > "${drop}/broken.conf"
check "exit 3, broken drop-in" "3" "$(rc_of "${script}")"
check "both drop-ins were quarantined" "2" "$(find /var/lib/homelab/quarantine -type f -name '*.conf' | wc -l | tr -d ' ')"
check "homelab.d is empty again" "0" "$(find "${drop}" -type f | wc -l | tr -d ' ')"
check "nginx still answers" "200" "$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1/ || true)"

echo "server { listen 80; server_name later.example.invalid; location / { return 200 \"later\"; } }" > "${drop}/later.conf"
echo "not_a_directive;" > /etc/nginx/conf.d/zz-broken.conf
check "exit 1, snaphouse config broken" "1" "$(rc_of "${script}")"
check "the drop-in was left in place" "yes" "$([ -f "${drop}/later.conf" ] && echo yes || echo no)"
rm -f /etc/nginx/conf.d/zz-broken.conf "${drop}/later.conf"
check "exit 0 again once repaired" "0" "$(rc_of "${script}")"

flock /run/lock/house-apply.lock sleep 6 &
holder=$!
sleep 1
check "exit 1 while the lock is held by someone else" "1" "$(rc_of env HOUSE_LOCK_TIMEOUT=1 "${script}")"
check "exit 0 when the caller says it holds the lock" "0" "$(rc_of env HOUSE_APPLY_LOCK_HELD=1 "${script}")"
wait "${holder}" || true
check "exit 0 once the lock is free" "0" "$(rc_of "${script}")"

nginx -s quit || true
exit "${fail}"
