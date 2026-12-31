#!/usr/bin/env bash
# One-address probe: real nginx against the rendered hub config.
#
# Run INSIDE a container, right after site.yml has been applied for the hub (run.sh does
# this). The Python tests only string-match the nginx config for the Cloudflare Access
# "member" origin; this exercises the behaviour with the nginx that apt installed:
#
#   - nginx -t passes on the rendered config
#   - the two internal subrequest locations answer 404 to a direct request
#   - a Cloudflare-header request with no token, a garbage token, a forged signature, an
#     expired token or a wrong audience is `tunnel`, and gets 403 on a gated file route
#   - a client-sent X-Snaphouse-Origin or X-Snaphouse-Member changes nothing
#   - a plain LAN request is `home`
#   - a valid token (signed by a throwaway key the verifier is pointed at, so no production
#     setting changes) becomes `member`
#   - with the verifier stopped, a LAN request is still `home` and a Cloudflare-header
#     request is still `tunnel` and 403 on a gated file route
#
# The origin is read from a stand-in service on the homebody API port that echoes the
# X-Snaphouse-Origin header nginx sent it. The gated file route is /board-data.json.
# A "home" request needs a private source address, so requests go to the container's own
# eth0 address (curl to 127.0.0.1 would come from a loopback address, which the origin
# rule does not treat as the LAN).
set -euo pipefail

repo=/repo
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
harness="${here}/one_address_harness.py"

vars_json="$(python3 - <<'PY'
import json, yaml
v = yaml.safe_load(open("/repo/vars/all.yml"))
local = yaml.safe_load(open("/etc/snaphouse/local.yml"))
v.update({k: local[k] for k in ("access_team_domain", "access_aud")})
print(json.dumps({k: v[k] for k in ("access_port", "access_team_domain", "access_aud", "homebody_api_port")}))
PY
)"
getvar() { printf '%s' "${vars_json}" | python3 -c "import json,sys; print(json.load(sys.stdin)['$1'])"; }
access_port="$(getvar access_port)"
team="$(getvar access_team_domain)"
aud="$(getvar access_aud)"
api_port="$(getvar homebody_api_port)"

addr="$(python3 - <<'PY'
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.connect(("192.0.2.1", 9))
print(s.getsockname()[0])
PY
)"
case "${addr}" in
    10.* | 192.168.* | 172.1[6-9].* | 172.2[0-9].* | 172.3[01].*) ;;
    *) echo "!!! the container address ${addr} is not private, so a LAN request cannot be made" >&2; exit 1 ;;
esac
echo "==> one-address probe from ${addr}"

fail=0
check() { # description, expected, actual
    if [ "$2" = "$3" ]; then
        echo "ok   $1 (${3})"
    else
        echo "FAIL $1: expected ${2}, got ${3}" >&2
        fail=1
    fi
}
status() { curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$@"; }
origin() { curl -s --max-time 10 "$@"; }

echo "==> nginx -t on the rendered config"
nginx -t
if ! pgrep -x nginx >/dev/null; then nginx; else nginx -s reload; fi

# The gated file route needs a file to serve once the gate lets a request through.
mkdir -p /var/lib/snaphouse/public/boards
echo '{}' > /var/lib/snaphouse/public/boards/board-data.json

tokens=/tmp/one-address-tokens
rm -rf "${tokens}"
PYTHONPATH="${repo}/lib" python3 "${harness}" echo --port "${api_port}" &
echo_pid=$!
verifier_pid=""
trap 'kill "${echo_pid}" ${verifier_pid:+"${verifier_pid}"} 2>/dev/null || true' EXIT

PYTHONPATH="${repo}/lib" python3 "${harness}" verifier --port "${access_port}" \
    --team "${team}" --aud "${aud}" --tokens "${tokens}" &
verifier_pid=$!
for _ in $(seq 1 100); do
    [ -f "${tokens}/ready" ] && break
    sleep 0.2
done
[ -f "${tokens}/ready" ] || { echo "!!! the test verifier did not start" >&2; exit 1; }
for _ in $(seq 1 50); do
    curl -s -o /dev/null --max-time 2 "http://127.0.0.1:${access_port}/verify" && break
    sleep 0.2
done

url="http://${addr}"
good="$(cat "${tokens}/good.jwt")"
cf=(-H "Cf-Ray: 8a1b2c3d4e5f-AMS" -H "Cf-Connecting-Ip: 203.0.113.9")
api="${url}/api/homebody/x"
gate="${url}/board-data.json"

echo "==> the internal locations are not reachable"
check "direct /_snaphouse_member (LAN)" 404 "$(status "${url}/_snaphouse_member")"
check "direct /_snaphouse_gate (LAN)" 404 "$(status "${url}/_snaphouse_gate")"
check "direct /_snaphouse_member (tunnel headers)" 404 "$(status "${cf[@]}" "${url}/_snaphouse_member")"
check "direct /_snaphouse_gate (valid token)" 404 "$(status "${cf[@]}" -H "Cf-Access-Jwt-Assertion: ${good}" "${url}/_snaphouse_gate")"

echo "==> with the verifier running"
check "LAN request origin" home "$(origin "${api}")"
check "LAN request on a gated file" 200 "$(status "${gate}")"
check "tunnel headers, no token: origin" tunnel "$(origin "${cf[@]}" "${api}")"
check "tunnel headers, no token: gated file" 403 "$(status "${cf[@]}" "${gate}")"
check "garbage token: origin" tunnel "$(origin "${cf[@]}" -H "Cf-Access-Jwt-Assertion: not.a.token" "${api}")"
check "garbage token: gated file" 403 "$(status "${cf[@]}" -H "Cf-Access-Jwt-Assertion: not.a.token" "${gate}")"
for bad in forged expired wrong-aud; do
    tok="$(cat "${tokens}/${bad}.jwt")"
    check "${bad} token: origin" tunnel "$(origin "${cf[@]}" -H "Cf-Access-Jwt-Assertion: ${tok}" "${api}")"
    check "${bad} token: gated file" 403 "$(status "${cf[@]}" -H "Cf-Access-Jwt-Assertion: ${tok}" "${gate}")"
done
check "token alone, without the other Cloudflare headers: origin" member "$(origin -H "Cf-Access-Jwt-Assertion: ${good}" "${api}")"
check "valid token: origin" member "$(origin "${cf[@]}" -H "Cf-Access-Jwt-Assertion: ${good}" "${api}")"
check "valid token: gated file" 200 "$(status "${cf[@]}" -H "Cf-Access-Jwt-Assertion: ${good}" "${gate}")"
check "client-sent origin 'member' without a token" tunnel "$(origin "${cf[@]}" -H "X-Snaphouse-Origin: member" "${api}")"
check "client-sent origin 'home' with tunnel headers" tunnel "$(origin "${cf[@]}" -H "X-Snaphouse-Origin: home" "${api}")"
check "client-sent member flag without a token" tunnel "$(origin "${cf[@]}" -H "X-Snaphouse-Member: 1" "${api}")"
check "client-sent origin 'member' on the LAN" home "$(origin -H "X-Snaphouse-Origin: member" "${api}")"

echo "==> with the verifier stopped"
kill "${verifier_pid}"
wait "${verifier_pid}" 2>/dev/null || true
verifier_pid=""
check "LAN request origin" home "$(origin "${api}")"
check "LAN request on a gated file" 200 "$(status "${gate}")"
check "tunnel headers, no token: origin" tunnel "$(origin "${cf[@]}" "${api}")"
check "tunnel headers, no token: gated file" 403 "$(status "${cf[@]}" "${gate}")"
check "valid token, verifier down: origin" tunnel "$(origin "${cf[@]}" -H "Cf-Access-Jwt-Assertion: ${good}" "${api}")"
check "valid token, verifier down: gated file" 403 "$(status "${cf[@]}" -H "Cf-Access-Jwt-Assertion: ${good}" "${gate}")"

nginx -s stop || true
if [ "${fail}" -ne 0 ]; then
    echo "!!! the one-address probe failed" >&2
    exit 1
fi
echo "==> the one-address probe passed"
