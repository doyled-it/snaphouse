"""Tests for the maint role: units, timer slots, config, contract v2 and the apply lock.

The window ships disabled (`maint_enabled: false`): the units and config are installed
and the timer is stopped and disabled until a second PR flips the flag after the owner's
dry run. The window logic itself is tested in test_maint.py and test_maint_rollback.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/maint"
HOSTS = yaml.safe_load((REPO / "vars/hosts.yml").read_text())["snaphouse_hosts"]
ALL = yaml.safe_load((REPO / "vars/all.yml").read_text())
FOUR = ["house", "office", "nightstand", "panel"]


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


def by_dest(path: str) -> dict:
    for task in tasks():
        args = module_args(task)
        if args.get("dest") == path:
            return args
    raise AssertionError(f"no task installs {path}")


def render(template: str, host: str, **extra) -> str:
    env = Environment(loader=FileSystemLoader(str(ROLE / "templates")), keep_trailing_newline=True)
    ctx = dict(ALL, snaphouse_host=host, snaphouse_hosts=HOSTS, **extra)
    return env.get_template(template).render(**ctx)


@pytest.mark.parametrize("host", FOUR)
def test_every_debian_host_applies_the_role_after_the_base_roles(host):
    roles = HOSTS[host]["roles"]
    assert roles[:3] == ["common", "web", "selfupdate"]
    assert "maint" in roles
    if host == "house":
        assert roles.index("maint") == roles.index("hub_contract") + 1
    else:
        assert roles.index("maint") == 3


def test_it_ships_disabled_with_the_agreed_slots():
    assert ALL["maint_enabled"] is False
    assert ALL["maint_slots"] == {"office": "02:00", "nightstand": "02:20", "panel": "02:40", "house": "03:00"}
    assert ALL["maint_hard_stop"] == "05:00"
    assert ALL["maint_reboot_defer_until"] == "04:30"


def test_every_slot_starts_before_that_hosts_daily_reboot():
    for host, slot in ALL["maint_slots"].items():
        assert slot < ALL["reboot_times"][host], host


@pytest.mark.parametrize("host", FOUR)
def test_the_timer_fires_on_tuesday_at_the_hosts_slot_and_does_not_catch_up(host):
    text = render("snaphouse-maint.timer.j2", host)
    assert f"OnCalendar=Tue *-*-* {ALL['maint_slots'][host]}:00" in text.splitlines()
    assert "Persistent=false" in text.splitlines()
    assert "WantedBy=timers.target" in text.splitlines()


def test_the_service_runs_the_window_with_a_generous_timeout():
    text = render("snaphouse-maint.service.j2", "house")
    assert "Type=oneshot" in text.splitlines()
    assert "ExecStart=/opt/snaphouse/bin/snaphouse maint run" in text.splitlines()
    assert "TimeoutStartSec=5h" in text.splitlines()


def test_the_verify_service_runs_on_every_boot_after_the_network():
    text = render("snaphouse-maint-boot.service.j2", "house")
    assert "ExecStart=/opt/snaphouse/bin/snaphouse maint verify-after-boot" in text.splitlines()
    assert "WantedBy=multi-user.target" in text.splitlines()
    assert "After=network-online.target multi-user.target" in text.splitlines()


@pytest.mark.parametrize("host", FOUR)
def test_the_config_file_is_json_the_window_can_read(host):
    cfg = json.loads(render("maint.json.j2", host))
    assert cfg["hard_stop"] == "05:00" and cfg["defer_until"] == "04:30"
    assert cfg["is_hub"] is (host == "house")
    assert cfg["hold_docker"] is (host == "house")
    assert cfg["lock_wait_s"] == ALL["maint_lock_wait_s"]


def test_the_config_loads_through_the_window_code():
    from snaphouse import maint

    cfg_json = json.loads(render("maint.json.j2", "house"))
    for key in cfg_json:
        assert key in maint.Config.__dataclass_fields__, key


def test_apt_keeps_downloaded_debs_and_never_autocleans():
    text = render("53snaphouse-maint.j2", "house")
    assert 'APT::Keep-Downloaded-Packages "true";' in text
    assert 'Binary::apt::APT::Keep-Downloaded-Packages "true";' in text
    assert 'APT::Periodic::AutocleanInterval "0";' in text
    assert by_dest("/etc/apt/apt.conf.d/53snaphouse-maint")["src"] == "53snaphouse-maint.j2"


def test_the_apt_cache_drop_in_exists_only_while_the_window_is_enabled():
    """With maint_enabled false the daily security updates must not pile up .debs."""
    path = "/etc/apt/apt.conf.d/53snaphouse-maint"
    (install,) = [t for t in tasks() if module_args(t).get("dest") == path]
    assert "maint_enabled" in str(install["when"]) and "not" not in str(install["when"])
    (remove,) = [t for t in tasks() if module_args(t).get("path") == path]
    assert module_args(remove)["state"] == "absent"
    assert "not" in str(remove["when"]) and "maint_enabled" in str(remove["when"])


def test_daily_unattended_upgrades_is_unchanged_security_only():
    text = (REPO / "roles/common/templates/52snaphouse-unattended-upgrades.j2").read_text()
    assert "Debian-Security" in text and "Raspberry" not in text and "Docker" not in text


def timer_enable_task() -> dict:
    (task,) = [t for t in tasks() if module_args(t).get("name") == "snaphouse-maint.timer"]
    return task


def test_the_timer_follows_the_maint_enabled_flag_on_real_systemd_hosts_only():
    task = timer_enable_task()
    args = module_args(task)
    assert args["enabled"] == "{{ maint_enabled | bool }}"
    assert args["state"] == "{{ 'started' if maint_enabled | bool else 'stopped' }}"
    assert task["when"] == "common_systemd_init"
    assert "service" in task["tags"]


def test_the_verify_service_follows_the_flag_too():
    (task,) = [t for t in tasks() if module_args(t).get("name") == "snaphouse-maint-verify.service"]
    args = module_args(task)
    assert args["enabled"] == "{{ maint_enabled | bool }}"
    assert "state" not in args  # it is a oneshot: enabling is enough
    assert task["when"] == "common_systemd_init"


def test_units_are_reloaded_by_a_handler_gated_on_systemd():
    handlers = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
    (h,) = handlers
    assert module_args(h)["daemon_reload"] is True
    assert h["when"] == "common_systemd_init" and "service" in h["tags"]
    for task in tasks():
        if str(module_args(task).get("dest", "")).startswith("/etc/systemd/system/"):
            assert task["notify"] == h["name"]


def test_the_verify_check_has_one_static_dest_and_the_marker():
    args = by_dest("/etc/snaphouse/verify.d/maint.sh")
    assert args["mode"] == "0755" and args["src"] == "verify.d/maint.sh"
    text = (ROLE / "files/verify.d/maint.sh").read_text()
    assert "snaphouse-managed-check" in text.splitlines()[1]
    assert "/etc/snaphouse/maint.json" in text


def test_the_maint_state_dir_is_root_only():
    for task in tasks():
        a = module_args(task)
        if a.get("path") == "/var/lib/snaphouse/maint":
            assert a["state"] == "directory" and a["mode"] == "0700" and a["owner"] == "root"
            return
    raise AssertionError("no task creates /var/lib/snaphouse/maint")


# Contract v2 and the apply lock on every host.


def test_contract_version_is_two_and_the_role_writes_the_hook_dirs():
    assert ALL["house_contract_version"] == 2
    text = (REPO / "roles/hub_contract/tasks/main.yml").read_text()
    for path in (
        "/etc/snaphouse/maint.d",
        "/etc/snaphouse/maint.d/pre-reboot.d",
        "/etc/snaphouse/maint.d/post-boot.d",
    ):
        assert f"    - {path}\n" in text, path


def test_the_hub_contract_check_wants_version_two_and_the_hook_dirs():
    text = (REPO / "roles/hub_contract/files/verify.d/hub_contract.sh").read_text()
    assert "house_contract=2" in text and "house_contract=1" not in text
    assert "/etc/snaphouse/maint.d/pre-reboot.d" in text and "/etc/snaphouse/maint.d/post-boot.d" in text


@pytest.mark.parametrize("hub", [True, False])
def test_every_host_runs_the_self_update_under_the_shared_apply_lock(hub):
    env = Environment(
        loader=FileSystemLoader(str(REPO / "roles/selfupdate/templates")), keep_trailing_newline=True
    )
    text = env.get_template("snaphouse-update.service.j2").render(snaphouse_hub_contract=hub)
    assert (
        "ExecStart=/usr/bin/flock --timeout 1200 --conflict-exit-code 75 /run/lock/house-apply.lock "
        "/usr/bin/env HOUSE_APPLY_LOCK_HELD=1 /opt/snaphouse/bin/snaphouse update"
    ) in text.splitlines()
    assert "SuccessExitStatus=75" in text.splitlines()
    assert "TimeoutStartSec=40min" in text.splitlines()


def test_the_role_installs_dpkg_repack_for_the_rollback_copies():
    (task,) = [t for t in tasks() if "dpkg-repack" in (module_args(t).get("name") or [])]
    assert module_args(task)["state"] == "present"
    assert "dpkg-repack" in (REPO / "AGENTS.md").read_text()


def test_there_is_no_origin_list_the_window_upgrades_every_enabled_source():
    assert "maint_origins" not in ALL
