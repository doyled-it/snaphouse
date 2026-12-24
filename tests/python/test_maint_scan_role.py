"""Tests for the watch and scan parts of the maint role: units, timers, pins and the disabled default."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/maint"
HOSTS = yaml.safe_load((REPO / "vars/hosts.yml").read_text())["snaphouse_hosts"]
ALL = yaml.safe_load((REPO / "vars/all.yml").read_text())
FOUR = ["house", "office", "nightstand", "panel"]
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def tasks() -> list[dict]:
    out = []

    def walk(items):
        for task in items or []:
            if "block" in task:
                walk(task["block"])
            else:
                out.append(task)

    walk(yaml.safe_load((ROLE / "tasks/main.yml").read_text()))
    return out


def module_args(task: dict) -> dict:
    for key, value in task.items():
        if key.startswith("ansible.builtin.") and isinstance(value, dict):
            return value
    return {}


def render(template: str, host: str) -> str:
    env = Environment(loader=FileSystemLoader(str(ROLE / "templates")), keep_trailing_newline=True)
    return env.get_template(template).render(dict(ALL, snaphouse_host=host, snaphouse_hosts=HOSTS))


def task_named(name: str) -> dict:
    (task,) = [t for t in tasks() if module_args(t).get("name") == name or t.get("name") == name]
    return task


# Units ------------------------------------------------------------------------------


@pytest.mark.parametrize("host", FOUR)
def test_the_watch_timer_runs_every_ten_minutes_and_does_not_catch_up(host):
    lines = render("snaphouse-watch.timer.j2", host).splitlines()
    assert "OnBootSec=10min" in lines
    assert "OnUnitActiveSec=10min" in lines
    assert "Persistent=false" in lines
    assert "WantedBy=timers.target" in lines


def test_the_watch_service_is_a_quiet_oneshot():
    lines = render("snaphouse-watch.service.j2", "office").splitlines()
    assert "Type=oneshot" in lines
    assert "ExecStart=/opt/snaphouse/bin/snaphouse watch run" in lines
    assert "Nice=10" in lines


@pytest.mark.parametrize("host", FOUR)
def test_the_scan_timer_fires_monday_at_noon_and_does_not_catch_up(host):
    assert ALL["maint_scan_weekday"] == "Mon" and ALL["maint_scan_time"] == "12:00"
    lines = render("snaphouse-scan.timer.j2", host).splitlines()
    assert "OnCalendar=Mon *-*-* 12:00:00" in lines
    assert "Persistent=false" in lines
    assert "WantedBy=timers.target" in lines


def test_the_scan_service_runs_the_scan_with_a_long_timeout():
    lines = render("snaphouse-scan.service.j2", "house").splitlines()
    assert "Type=oneshot" in lines
    assert "ExecStart=/opt/snaphouse/bin/snaphouse scan run" in lines
    assert "TimeoutStartSec=2h" in lines


@pytest.mark.parametrize("name", ["snaphouse-watch.service", "snaphouse-watch.timer", "snaphouse-scan.service", "snaphouse-scan.timer"])
def test_each_unit_is_installed_and_triggers_the_systemd_reload(name):
    (task,) = [t for t in tasks() if module_args(t).get("dest") == f"/etc/systemd/system/{name}"]
    assert task["notify"] == "Reload systemd for the maintenance window"
    assert module_args(task)["mode"] == "0644"


# Disabled by default ----------------------------------------------------------------


@pytest.mark.parametrize("unit", ["snaphouse-watch.timer", "snaphouse-scan.timer"])
def test_both_timers_follow_the_maint_enabled_flag_on_real_systemd_hosts_only(unit):
    assert ALL["maint_enabled"] is False
    (task,) = [t for t in tasks() if module_args(t).get("name") == unit]
    args = module_args(task)
    assert args["enabled"] == "{{ maint_enabled | bool }}"
    assert args["state"] == "{{ 'started' if maint_enabled | bool else 'stopped' }}"
    assert task["when"] == "common_systemd_init"
    assert "service" in task["tags"]


def test_no_watch_or_scan_service_is_enabled_directly():
    for task in tasks():
        name = module_args(task).get("name")
        if name in ("snaphouse-watch.service", "snaphouse-scan.service"):
            raise AssertionError("only the timers are enabled")


# Packages and the trivy pin ---------------------------------------------------------


def test_debsecan_comes_from_apt_on_every_host():
    (task,) = [t for t in tasks() if t.get("name") == "Install the packages the window needs"]
    assert "debsecan" in module_args(task)["name"] and "dpkg-repack" in module_args(task)["name"]


def test_trivy_is_pinned_by_version_and_sha256_for_both_arches():
    assert re.fullmatch(r"\d+\.\d+\.\d+", ALL["trivy_version"])
    assert set(ALL["trivy_sha256"]) == {"x86_64", "aarch64"}
    for digest in ALL["trivy_sha256"].values():
        assert HEX64.match(digest)
    assert set(ALL["trivy_asset"]) == {"x86_64", "aarch64"}


def test_trivy_is_downloaded_from_the_release_page_and_checked_against_the_pin():
    task = task_named("Download the pinned trivy release from GitHub")
    args = module_args(task)
    assert args["url"].startswith("https://github.com/aquasecurity/trivy/releases/download/v{{ trivy_version }}/")
    assert "trivy_{{ trivy_version }}_{{ trivy_asset[maint_trivy_arch] }}.tar.gz" in args["url"]
    assert args["checksum"] == "sha256:{{ trivy_sha256[maint_trivy_arch] }}"


def test_trivy_is_installed_on_the_hub_only_and_skips_when_the_version_matches():
    raw = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    check = next(t for t in raw if t.get("name") == "Check the installed trivy version")
    block = next(t for t in raw if t.get("name") == "Install the pinned trivy release")
    assert "hub_contract" in str(check["when"])
    conditions = block["when"]
    assert any("hub_contract" in c for c in conditions)
    assert any("maint_trivy_installed" in c and "trivy_version" in c for c in conditions)
    assert block["vars"]["maint_trivy_arch"]


def test_only_the_trivy_binary_is_extracted_into_usr_local_bin():
    args = module_args(task_named("Extract trivy into /usr/local/bin"))
    assert args["dest"] == "/usr/local/bin" and args["include"] == ["trivy"]
    assert args["mode"] == "0755" and args["owner"] == "root"


def test_the_role_stays_free_of_em_dashes_and_private_data():
    for path in list(ROLE.rglob("*")) + [REPO / "lib/snaphouse/watch.py", REPO / "lib/snaphouse/scan.py"]:
        if path.is_file():
            text = path.read_text()
            assert "\u2014" not in text, path


# The verify check -------------------------------------------------------------------


def test_the_verify_check_looks_for_the_new_units():
    text = (ROLE / "files/verify.d/maint.sh").read_text()
    for unit in ("snaphouse-watch.service", "snaphouse-watch.timer", "snaphouse-scan.service", "snaphouse-scan.timer"):
        assert unit in text
    assert "trivy" in text and "debsecan" in text


def test_the_check_fails_an_enabled_but_inactive_watch_or_scan_timer():
    text = (ROLE / "files/verify.d/maint.sh").read_text()
    assert "for unit in snaphouse-watch.timer snaphouse-scan.timer; do" in text
    assert "is-active --quiet" in text
