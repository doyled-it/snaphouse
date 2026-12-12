"""Upgrade-path guard: no nginx reload may see an include whose target is installed later.

A machine that already runs nginx reloads it from a role's handler as soon as that role's
config lands. If the new config includes a file that a LATER role installs, the reload fails
(`nginx -t` fails), the apply fails, and the machine is stuck with the new config on disk
(snaphouse#249 broke the hub this way: art_share included snippets/snaphouse-member.conf,
installed later by homebody_bootstrap). The container apply cannot see this because a fresh
container has no running nginx, so this static test walks each host's role order instead.

Rule: after each role, every `include /etc/nginx/...;` target named by an nginx config
installed so far must be installed by that role or an earlier one.
"""

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
HOSTS = yaml.safe_load((REPO / "vars/hosts.yml").read_text())["snaphouse_hosts"]
INCLUDE = re.compile(r"^\s*include\s+(/etc/nginx/[^\s;*]+);", re.M)


def _task_list(role: str) -> list[dict]:
    path = REPO / "roles" / role / "tasks/main.yml"
    if not path.exists():
        return []
    out = []
    for task in yaml.safe_load(path.read_text()) or []:
        out.extend(task.get("block", [task]))
    return out


def _installs(role: str) -> list[tuple[str, str]]:
    """(dest, source text) for every nginx file the role installs from a template or file."""
    found = []
    for task in _task_list(role):
        for key in ("ansible.builtin.template", "ansible.builtin.copy"):
            args = task.get(key)
            if not isinstance(args, dict) or not str(args.get("dest", "")).startswith("/etc/nginx/"):
                continue
            src = args.get("src")
            if not src:
                continue
            for sub in ("templates", "files"):
                candidate = REPO / "roles" / role / sub / src
                if candidate.exists():
                    found.append((args["dest"], candidate.read_text()))
                    break
    return found


@pytest.mark.parametrize("host", sorted(HOSTS))
def test_no_nginx_include_target_is_installed_after_a_role_that_could_reload(host):
    installed: set[str] = set()
    confs: list[tuple[str, str, str]] = []  # (role, dest, text)
    for role in HOSTS[host]["roles"]:
        for dest, text in _installs(role):
            installed.add(dest)
            confs.append((role, dest, text))
        missing = {
            (role_of, dest, target)
            for role_of, dest, text in confs
            for target in INCLUDE.findall(text)
            if target not in installed
        }
        assert not missing, (
            f"{host}: after role {role}, nginx config includes files no role has "
            f"installed yet: {sorted(missing)}"
        )


def test_the_check_would_catch_the_249_ordering():
    """The pre-fix order (hub_access and homebody_bootstrap after art_share) must fail."""
    roles = ["art_share", "hub_access", "homebody_bootstrap"]
    installed: set[str] = set()
    confs = []
    failed = False
    for role in roles:
        for dest, text in _installs(role):
            installed.add(dest)
            confs.append(text)
        if any(t not in installed for text in confs for t in INCLUDE.findall(text)):
            failed = True
            break
        assert failed
    # With hub_access first the same three roles pass.
    ok_roles = ["hub_access", "art_share", "homebody_bootstrap"]
    installed = set()
    confs = []
    for role in ok_roles:
        for dest, text in _installs(role):
            installed.add(dest)
            confs.append(text)
        assert all(t in installed for text in confs for t in INCLUDE.findall(text)), role
