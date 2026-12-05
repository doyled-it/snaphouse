"""Wiring tests for the live board preview service in the hub_boards role.

The preview service is a second, much smaller unit beside snaphouse-boards. It has its
own account that is not in the boards group, writes nothing, and reads only two public
files. nginx exposes one exact route, home origin only (decided by the service).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader

from snaphouse import update

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/hub_boards"
UNIT_TEMPLATE = "roles/hub_boards/templates/snaphouse-board-preview.service.j2"
NGINX_TEMPLATE = "roles/hub_boards/templates/boards.conf.j2"
VERIFY_CHECK = ROLE / "files/verify.d/board_preview.sh"
STATE_DIR = "/var/lib/snaphouse/boards"


def _vars() -> dict:
    return yaml.safe_load((REPO / "vars/all.yml").read_text())


PORT = _vars()["board_preview_port"]


def _tasks() -> list[dict]:
    return yaml.safe_load((ROLE / "tasks/main.yml").read_text())


def _handlers() -> list[dict]:
    return yaml.safe_load((ROLE / "handlers/main.yml").read_text())


def _module(task: dict) -> tuple[str, dict]:
    for key, value in task.items():
        if key.startswith("ansible.builtin."):
            return key, value
    raise AssertionError(f"task has no module: {task.get('name')}")


def _render(template: str) -> str:
    env = Environment(loader=FileSystemLoader(str(REPO)), keep_trailing_newline=True)
    return env.get_template(template).render(
        board_preview_port=PORT, boards_port=_vars()["boards_port"]
    )


def _code(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def _find(module_suffix: str, **match) -> list[dict]:
    return [
        t for t in _tasks()
        if _module(t)[0].endswith(module_suffix) and all(_module(t)[1].get(k) == v for k, v in match.items())
    ]


def test_port_is_pinned_and_distinct():
    assert PORT == 8787
    others = {v for k, v in _vars().items() if k.endswith("_port") and k != "board_preview_port" and isinstance(v, int)}
    assert PORT not in others | {8781, 8782, 8783, 8784, 8785}


def test_hosts_with_the_role_also_have_the_origin_map_and_web():
    hosts = yaml.safe_load((REPO / "vars/hosts.yml").read_text())["snaphouse_hosts"]
    with_role = [n for n, h in hosts.items() if "hub_boards" in h["roles"]]
    assert with_role
    for name in with_role:
        assert "homebody_bootstrap" in hosts[name]["roles"], name
        assert "web" in hosts[name]["roles"], name
        # The venv extra that installs nightstand is gated on hub_input (selfupdate).
        assert "hub_input" in hosts[name]["roles"], name


def test_role_creates_its_own_nologin_user_and_group():
    users = _find("user", name="boardpreview")
    assert users
    args = _module(users[0])[1]
    assert args["system"] is True and args["shell"] == "/usr/sbin/nologin"
    assert args["create_home"] is False and "home" not in args
    assert args["group"] == "boardpreview"
    assert _find("group", name="boardpreview")


def test_the_new_user_is_not_the_boards_user_or_in_its_group():
    args = _module(_find("user", name="boardpreview")[0])[1]
    assert args["name"] != "boards" and args["group"] != "boards"
    assert "groups" not in args and "append" not in args


def test_boards_state_directory_stays_0700_and_owned_by_boards():
    made = _find("file", path=STATE_DIR)
    args = _module(made[0])[1]
    assert args["owner"] == "boards" and args["group"] == "boards" and args["mode"] == "0700"
    # No task gives the preview user any access to it.
    for task in _tasks():
        _, a = _module(task)
        if "boardpreview" in str(a) and str(a.get("path", "")).startswith(STATE_DIR):
            raise AssertionError(task.get("name"))


def test_unit_runs_as_its_own_user_on_loopback_with_the_port_from_vars():
    unit = _render(UNIT_TEMPLATE)
    assert "/opt/snaphouse/.venv/bin/python -m snaphouse.boardpreview" in unit
    assert "--host 127.0.0.1" in unit and f"--port {PORT}" in unit
    assert re.search(r"^User=boardpreview$", unit, re.M) and re.search(r"^Group=boardpreview$", unit, re.M)
    assert re.search(r"^Environment=PYTHONPATH=/opt/snaphouse/lib$", unit, re.M)
    assert "--board-data /var/lib/snaphouse/public/boards/board-data.json" in unit
    assert "--frame-control /var/lib/snaphouse/public/art/frame-control.json" in unit
    assert "Restart=always" in unit
    assert "{{" not in unit and "boards_port" not in unit


def test_unit_writes_nothing_and_never_names_the_boards_state():
    unit = _render(UNIT_TEMPLATE)
    code = _code(unit)
    assert "ReadWritePaths" not in code and "ReadOnlyPaths" not in code
    assert STATE_DIR not in code.replace("/var/lib/snaphouse/public/boards", "")
    assert re.search(r"^ProtectSystem=strict$", unit, re.M)
    assert re.search(r"^UMask=0077$", unit, re.M)


def test_unit_has_the_boards_hardening_list_and_its_own_limits():
    unit = _render(UNIT_TEMPLATE)
    for line in ("ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes", "NoNewPrivileges=yes",
                 "CapabilityBoundingSet=", "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX",
                 "RestrictNamespaces=yes", "RestrictSUIDSGID=yes", "LockPersonality=yes",
                 "ProtectKernelTunables=yes", "ProtectKernelModules=yes", "ProtectControlGroups=yes",
                 "SystemCallArchitectures=native", "SystemCallFilter=@system-service",
                 "ProtectKernelLogs=yes", "ProtectClock=yes", "ProtectHostname=yes",
                 "RestrictRealtime=yes", "ProtectProc=invisible", "ProcSubset=pid",
                 "MemoryMax=256M", "CPUQuota=50%"):
        assert re.search(rf"^{re.escape(line)}$", unit, re.M), line


def test_unit_comment_names_the_one_outbound_host():
    assert "api.open-meteo.com" in _render(UNIT_TEMPLATE)


def _block(conf: str, marker: str) -> str:
    assert marker in conf, marker
    return conf.split(marker, 1)[1].split("\n}", 1)[0]


def test_nginx_route_is_exact_overwrites_origin_and_capped():
    block = _block(_render(NGINX_TEMPLATE), "location = /api/board-preview {")
    assert f"proxy_pass http://127.0.0.1:{PORT};" in block
    assert "proxy_set_header X-Snaphouse-Origin $snaphouse_origin;" in block
    assert "client_max_body_size 4k;" in block
    assert "proxy_read_timeout 10s;" in block


def test_nginx_template_takes_the_port_from_vars():
    conf = _code(_render(NGINX_TEMPLATE))
    assert str(PORT) in conf
    raw = (REPO / NGINX_TEMPLATE).read_text()
    assert "{{ board_preview_port }}" in raw and "8787" not in raw


def test_role_installs_the_unit_and_enables_it_on_real_systemd_only():
    templates = {_module(t)[1]["src"]: _module(t)[1]["dest"] for t in _find("template")}
    assert templates["snaphouse-board-preview.service.j2"] == "/etc/systemd/system/snaphouse-board-preview.service"
    started = _find("systemd_service", name="snaphouse-board-preview.service", state="started")
    assert started and started[0]["when"] == "common_systemd_init"
    assert "service" in started[0]["tags"]
    handlers = {h["name"]: h for h in _handlers()}
    restart = handlers["Restart the board preview service"]
    assert _module(restart)[1]["name"] == "snaphouse-board-preview.service"
    assert restart["when"] == "common_systemd_init"


def test_digest_list_names_boardpreview_and_restarts_its_own_service():
    digest = [t for t in _find("copy") if ".sha1" in str(_module(t)[1].get("dest", ""))]
    tasks = [t for t in digest if "boardpreview.py" in (t.get("loop") or [])]
    assert tasks
    assert "Restart the board preview service" in tasks[0]["notify"]
    assert tasks[0]["when"] == "common_systemd_init"


def test_lock_file_change_restarts_the_preview_service():
    # The renderer is the nightstand package pinned in uv.lock. A pin bump changes no
    # snaphouse module, so the module digest alone left the old code running in memory.
    tasks = [
        t for t in _find("copy")
        if "/opt/snaphouse/uv.lock" in str(_module(t)[1].get("content", ""))
    ]
    assert len(tasks) == 1
    task = tasks[0]
    assert _module(task)[1]["dest"] == "/etc/snaphouse/boardpreview-lock.sha1"
    assert task["notify"] == "Restart the board preview service"
    assert task["when"] == "common_systemd_init"
    names = [t["name"] for t in _tasks()]
    flush = next(i for i, t in enumerate(_tasks()) if _module(t)[0].endswith("meta"))
    assert names.index(task["name"]) < flush


def test_verify_check_is_installed_with_one_static_dest_line():
    text = (ROLE / "tasks/main.yml").read_text()
    assert len(re.findall(r"^\s+dest: /etc/snaphouse/verify.d/board_preview\.sh$", text, re.M)) == 1
    assert "board_preview.sh" in update.expected_checks(REPO, "house")
    assert "board_preview.sh" not in update.expected_checks(REPO, "office")


def test_verify_check_is_managed_executable_and_runs_the_selftest():
    text = VERIFY_CHECK.read_text()
    assert "snaphouse-managed-check" in text.splitlines()[1]
    assert "set -euo pipefail" in text
    assert "systemctl is-active --quiet snaphouse-board-preview.service" in text
    assert "PYTHONPATH=/opt/snaphouse/lib" in text
    assert "/opt/snaphouse/.venv/bin/python -m snaphouse.boardpreview --selftest" in text
    assert "curl" not in _code(text)


def test_tasks_leave_the_service_directories_to_safe_modules():
    # The same rule as the boards service: no free-form task names the state directory.
    for task in _tasks():
        module, args = _module(task)
        if STATE_DIR in str(args) and "boardpreview" in str(args):
            raise AssertionError(task.get("name"))
        if "boardpreview" in str(args):
            assert not module.endswith((".command", ".shell", ".lineinfile")), task.get("name")
        assert "recurse" not in args
