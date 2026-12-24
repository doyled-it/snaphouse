"""Wiring of the hub's nginx reloads and the self-update lock wrapper (hub contract v1).

On the hub every nginx reload goes through house-nginx-reload and exit 3 counts as success;
the Pis keep the plain service reload. Every host's self-update unit runs under the shared apply
lock (the Pis since the maintenance window). Both are gated on `snaphouse_hub_contract`, true only where the host lists hub_contract.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader

REPO = Path(__file__).resolve().parents[2]
SCRIPT = "/usr/local/sbin/house-nginx-reload"


def handler_files() -> list[Path]:
    return sorted(REPO.glob("roles/*/handlers/main.yml"))


def handlers(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text()) or []


def is_plain_nginx_reload(h: dict) -> bool:
    svc = h.get("ansible.builtin.service")
    return isinstance(svc, dict) and svc.get("name") == "nginx" and svc.get("state") == "reloaded"


def test_site_defines_the_hub_flag_from_the_host_roles():
    play = yaml.safe_load((REPO / "site.yml").read_text())[0]
    expr = play["vars"]["snaphouse_hub_contract"]
    assert "hub_contract" in expr and "snaphouse_hosts[snaphouse_host].roles" in expr


def test_every_plain_nginx_reload_is_off_on_the_hub_and_has_a_script_twin():
    seen = 0
    for path in handler_files():
        hs = handlers(path)
        for h in hs:
            if not is_plain_nginx_reload(h):
                continue
            seen += 1
            assert "not snaphouse_hub_contract" in str(h["when"]), (path, h["name"])
            assert "common_systemd_init" in str(h["when"]), (path, h["name"])
            twins = [t for t in hs if t.get("listen") == h["name"]]
            assert len(twins) == 1, (path, h["name"])
            twin = twins[0]
            assert twin["ansible.builtin.command"] == SCRIPT
            assert "snaphouse_hub_contract" in str(twin["when"])
            assert "not snaphouse_hub_contract" not in str(twin["when"])
            assert "common_systemd_init" in str(twin["when"])
            assert "service" in twin["tags"]
            # rc 0 and 3 are success; the twin must not be a plain failed_when on rc != 0.
            assert "[0, 3]" in str(twin["failed_when"])
    assert seen == 7


def test_no_task_reloads_nginx_around_the_script():
    for path in REPO.glob("roles/*/tasks/*.yml"):
        text = path.read_text()
        assert "nginx -s reload" not in text, path
        assert "systemctl reload nginx" not in text, path


def render_unit(hub: bool) -> str:
    env = Environment(
        loader=FileSystemLoader(str(REPO / "roles/selfupdate/templates")), keep_trailing_newline=True
    )
    return env.get_template("snaphouse-update.service.j2").render(snaphouse_hub_contract=hub)


def test_hub_unit_runs_the_updater_under_the_shared_lock():
    text = render_unit(True)
    assert (
        "ExecStart=/usr/bin/flock --timeout 1200 --conflict-exit-code 75 /run/lock/house-apply.lock "
        "/usr/bin/env HOUSE_APPLY_LOCK_HELD=1 /opt/snaphouse/bin/snaphouse update"
    ) in text.splitlines()
    assert "SuccessExitStatus=75" in text.splitlines()
    assert "TimeoutStartSec=40min" in text.splitlines()


def test_pi_unit_also_runs_under_the_apply_lock_for_the_maintenance_window():
    """The weekly window takes the same lock on every host, so the Pi tick is wrapped too."""
    text = render_unit(False)
    assert (
        "ExecStart=/usr/bin/flock --timeout 1200 --conflict-exit-code 75 /run/lock/house-apply.lock "
        "/usr/bin/env HOUSE_APPLY_LOCK_HELD=1 /opt/snaphouse/bin/snaphouse update"
    ) in text.splitlines()
    assert "SuccessExitStatus=75" in text.splitlines()


def test_no_script_reload_handler_sets_environment():
    """HOUSE_APPLY_LOCK_HELD=1 reaches house-nginx-reload only by inheritance: unit, snaphouse
    update, ansible-playbook, handler. An `environment:` on a handler would drop it and the hub
    would wait out its own apply lock (review finding 2)."""
    seen = 0
    for path in handler_files():
        for h in handlers(path):
            cmd = h.get("ansible.builtin.command")
            if cmd == SCRIPT:
                seen += 1
                assert "environment" not in h, (path, h["name"])
    assert seen >= 8  # seven roles plus the hub_contract handler
