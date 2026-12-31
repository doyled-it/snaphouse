#!/usr/bin/env bash
# Container apply check.
#
# Runs site.yml once per host from vars/hosts.yml inside a Debian
# container (bookworm by default, or SNAPHOUSE_TEST_IMAGE such as debian:trixie), the way a real machine applies it (connection: local), with a
# placeholder local.yml and the hardware and service tasks skipped. In this
# scaffold the roles are empty, so every host must apply cleanly and fast. As
# roles grow, this is the CI gate that proves the container-testable parts work.
#
# Every host also gets tests/container/maint.sh (the weekly window, shipped disabled).
# The host with hub_contract also gets tests/container/hub_contract.sh (house-nginx-reload).
# The host with the hub_access role also gets tests/container/one_address.sh: real nginx
# against the rendered config, for the Cloudflare Access "member" origin rule.
#
# Usage: tests/container/run.sh
# Requires: docker.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/../.." && pwd)"
image="${SNAPHOUSE_TEST_IMAGE:-debian:bookworm}"

echo "==> Container apply using ${image}"

# The whole apply runs inside one container. PyYAML is pulled in by ansible-core,
# so host enumeration can happen in-container with no extra dependency.
docker run --rm -i -v "${repo_root}:/repo:ro" -w /repo -e DEBIAN_FRONTEND=noninteractive \
    "${image}" bash -s <<'INNER'
set -euo pipefail

apt-get update -qq
apt-get install -y -qq git ansible-core python3 curl openssl >/dev/null

# Placeholder local settings, the same shape bootstrap.sh would write.
mkdir -p /etc/snaphouse
cp /repo/local.example.yml /etc/snaphouse/local.yml
# The hub also needs its two Access settings from local.yml (the apply stops without them).
# Made-up values: the real ones are the household's and never appear in the repo.
cat >> /etc/snaphouse/local.yml <<'ACCESS'
access_team_domain: "example-team.cloudflareaccess.com"
access_aud: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
ACCESS

# A stub nightstand repo so the nightstand bootstrap stays hermetic here: the
# nightstand host's clone points at this instead of reaching out to GitHub. Its
# installer mirrors the real contract (idempotent, root, creates
# /etc/nightstand/local.toml). The focused idempotency check is in
# nightstand_bootstrap.sh; here it only needs to apply cleanly.
stub_nightstand=/srv/stub-nightstand
mkdir -p "${stub_nightstand}/deploy"
cat > "${stub_nightstand}/deploy/install.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
mkdir -p /etc/nightstand
touch /etc/nightstand/local.toml
EOF
chmod +x "${stub_nightstand}/deploy/install.sh"
git -C "${stub_nightstand}" init -q
git -C "${stub_nightstand}" -c user.email=ci@example.invalid -c user.name=ci add -A
git -C "${stub_nightstand}" -c user.email=ci@example.invalid -c user.name=ci commit -q -m "stub nightstand"

# A stub homebody repo so the hub's homebody bootstrap stays hermetic here: the
# hub's clone points at this instead of reaching out to GitHub. Its installer
# mirrors the real contract (idempotent, root, writes /var/lib/homebody/update/update.state on success).
# The focused idempotency check is in homebody_bootstrap.sh; here it only needs to
# apply cleanly.
stub_homebody=/srv/stub-homebody
mkdir -p "${stub_homebody}/deploy"
cat > "${stub_homebody}/deploy/install.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
id homebody >/dev/null 2>&1 || useradd --system --home-dir /var/lib/homebody homebody
mkdir -p /etc/homebody
mkdir -p /var/lib/homebody/update
touch /var/lib/homebody/update/update.state
EOF
chmod +x "${stub_homebody}/deploy/install.sh"
git -C "${stub_homebody}" init -q
git -C "${stub_homebody}" -c user.email=ci@example.invalid -c user.name=ci add -A
git -C "${stub_homebody}" -c user.email=ci@example.invalid -c user.name=ci commit -q -m "stub homebody"

hosts="$(python3 -c "import yaml; print(' '.join(yaml.safe_load(open('/repo/vars/hosts.yml'))['snaphouse_hosts']))")"
echo "==> Hosts: ${hosts}"

rc=0
for host in ${hosts}; do
    echo "==> Applying site.yml for ${host}"
    if ! ansible-playbook site.yml -e "snaphouse_host=${host}" \
        -e "nightstand_bootstrap_repo_url=${stub_nightstand}" \
        -e "homebody_bootstrap_repo_url=${stub_homebody}" --skip-tags hardware,service; then
        echo "!!! apply failed for ${host}" >&2
        rc=1
        continue
    fi
    # Every host carries the weekly maintenance window, shipped disabled; probe what a real apply
    # installs for this host (units, settings, apt config, the on-device check).
    echo "==> Maintenance window probe for ${host}"
    if ! bash /repo/tests/container/maint.sh "${host}"; then
        echo "!!! maintenance window probe failed for ${host}" >&2
        rc=1
    fi
    # The host that carries the Access verifier role also has the origin rule in nginx.
    # Exercise it with the real nginx the apply just installed (one_address.sh).
    if python3 -c "import sys, yaml; sys.exit(0 if 'hub_access' in yaml.safe_load(open('/repo/vars/hosts.yml'))['snaphouse_hosts']['${host}']['roles'] else 1)"; then
        echo "==> One-address probe for ${host}"
        if ! bash /repo/tests/container/one_address.sh; then
            echo "!!! one-address probe failed for ${host}" >&2
            rc=1
        fi
    fi
    # The hub also carries hub contract v1; probe the reload script with real nginx and flock.
    if python3 -c "import sys, yaml; sys.exit(0 if 'hub_contract' in yaml.safe_load(open('/repo/vars/hosts.yml'))['snaphouse_hosts']['${host}']['roles'] else 1)"; then
        echo "==> Hub contract probe for ${host}"
        if ! bash /repo/tests/container/hub_contract.sh; then
            echo "!!! hub contract probe failed for ${host}" >&2
            rc=1
        fi
    fi
done

if [ "${rc}" -eq 0 ]; then
    echo "==> All hosts applied cleanly"
fi
exit "${rc}"
INNER
