"""Tests for the hub_contract role (contract v1 for the homelab repo).

The hub installs a small versioned seam so another repo can add whole nginx `server {}`
blocks under /etc/nginx/homelab.d without touching snaphouse's files. These pin the files
the role installs, that only the hub applies it, and that it is inert while homelab.d is
empty. Contract text: docs/cross-repo-features.md, "Hub contract v1".
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/hub_contract"
HOSTS = yaml.safe_load((REPO / "vars/hosts.yml").read_text())["snaphouse_hosts"]
ALL = yaml.safe_load((REPO / "vars/all.yml").read_text())


def tasks() -> list[dict]:
    out = []
    for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text()) or []:
        out.extend(task.get("block", [task]))
    return out


def module_args(task: dict) -> dict:
    for key, value in task.items():
        if key.startswith("ansible.builtin.") and isinstance(value, dict):
            return value
    return {}


def by_path(path: str) -> dict:
    for task in tasks():
        args = module_args(task)
        if args.get("dest") == path or args.get("path") == path:
            return args
    raise AssertionError(f"no task installs {path}")


def test_only_the_hub_applies_the_role_right_after_the_base_roles():
    assert "hub_contract" in HOSTS["house"]["roles"]
    roles = HOSTS["house"]["roles"]
    assert roles[:3] == ["common", "web", "selfupdate"]
    assert roles.index("hub_contract") == roles.index("selfupdate") + 1
    for name, spec in HOSTS.items():
        if name != "house":
            assert "hub_contract" not in spec["roles"], name


def test_contract_version_is_two_in_vars():
    assert ALL["house_contract_version"] == 2


def test_contract_file_says_the_contract_version():
    args = by_path("/etc/snaphouse/contract")
    # The vars file pins the version (test above), so the file reads house_contract=2.
    assert args["content"] == "house_contract={{ house_contract_version }}\n"
    assert args["owner"] == "root" and args["mode"] == "0644"


def test_homelab_dir_is_root_owned_and_empty_by_default():
    args = by_path("/etc/nginx/homelab.d")
    assert args["state"] == "directory"
    assert args["owner"] == "root" and args["group"] == "root"
    assert args["mode"] == "0755"
    # The role never installs a file inside it: homelab owns what goes there.
    for task in tasks():
        dest = str(module_args(task).get("dest", ""))
        assert not dest.startswith("/etc/nginx/homelab.d/"), dest


def test_include_conf_is_the_single_http_level_include():
    args = by_path("/etc/nginx/conf.d/homelab-include.conf")
    assert args["content"] == "include /etc/nginx/homelab.d/*.conf;\n"
    assert args["mode"] == "0644"


def script_tasks() -> list[dict]:
    return yaml.safe_load((ROLE / "tasks/reload_script.yml").read_text()) or []


def test_reload_script_is_installed_as_the_only_reload_path():
    (task,) = script_tasks()
    args = module_args(task)
    assert args["dest"] == "/usr/local/sbin/house-nginx-reload"
    assert args["src"] == "house-nginx-reload"
    assert args["owner"] == "root" and args["mode"] == "0755"
    assert (ROLE / "files/house-nginx-reload").is_file()


def test_script_is_installed_by_a_site_pre_task_on_the_hub_only():
    play = yaml.safe_load((REPO / "site.yml").read_text())[0]
    pre = [t for t in play["pre_tasks"] if "hub_contract" in str(t.get("ansible.builtin.include_role", ""))]
    (task,) = pre
    inc = task["ansible.builtin.include_role"]
    assert inc == {"name": "hub_contract", "tasks_from": "reload_script"}
    assert task["when"] == "snaphouse_hub_contract"


def test_script_install_precedes_every_reload_flush_on_the_hub():
    """A pre_task runs before any role, so before selfupdate's flush_handlers and before
    the web role's pending reload (review finding 1, 5)."""
    play = yaml.safe_load((REPO / "site.yml").read_text())[0]
    names = [str(t.get("name")) for t in play["pre_tasks"]]
    assert any("reload script" in n for n in names)
    # Roles run in play.tasks, after every pre_task.
    assert "tasks" in play and "pre_tasks" in play
    selfupdate = (REPO / "roles/selfupdate/tasks/main.yml").read_text()
    assert "flush_handlers" in selfupdate  # the reason the install cannot be a late role


def test_main_tasks_do_not_install_the_script_a_second_time():
    for task in tasks():
        assert module_args(task).get("dest") != "/usr/local/sbin/house-nginx-reload"


def test_verify_check_is_installed_with_one_static_dest_and_the_marker():
    args = by_path("/etc/snaphouse/verify.d/hub_contract.sh")
    assert args["mode"] == "0755"
    text = (ROLE / "files/verify.d/hub_contract.sh").read_text()
    assert "snaphouse-managed-check" in text.splitlines()[1]
    for needle in (
        "/etc/snaphouse/contract",
        "house_contract=2",
        "/etc/nginx/homelab.d",
        "/usr/local/sbin/house-nginx-reload",
    ):
        assert needle in text, needle


def test_the_role_reloads_nginx_through_the_script_on_the_hub():
    text = (ROLE / "handlers/main.yml").read_text()
    assert "/usr/local/sbin/house-nginx-reload" in text
    assert "common_systemd_init" in text
