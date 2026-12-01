"""Wiring tests for the hub_boards role: unit, nginx, files, verify check.

Like test_pairing_role.py, these pin what the role encodes without an Ansible
apply. The security-relevant pieces are the origin rule in nginx (the tunnel never
reaches board-data.json or the calendar routes), the unit's confinement and the
private directories.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader

from snaphouse import update

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/hub_boards"
UNIT_TEMPLATE = "roles/hub_boards/templates/snaphouse-boards.service.j2"
NGINX_TEMPLATE = "roles/hub_boards/templates/boards.conf.j2"
VERIFY_CHECK = ROLE / "files/verify.d/board_data.sh"
STATE_DIR = "/var/lib/snaphouse/boards"
PUBLIC_DIR = "/var/lib/snaphouse/public/boards"


def _all_vars() -> dict:
    return yaml.safe_load((REPO / "vars/all.yml").read_text())


PORT = _all_vars()["boards_port"]


def _hosts() -> dict:
    return yaml.safe_load((REPO / "vars/hosts.yml").read_text())["snaphouse_hosts"]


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
    return env.get_template(template).render(boards_port=PORT)


def _find(module_suffix: str, **match) -> list[dict]:
    out = []
    for task in _tasks():
        module, args = _module(task)
        if module.endswith(module_suffix) and all(args.get(k) == v for k, v in match.items()):
            out.append(task)
    return out


# --------------------------------------------------------------------------- #
# inventory and pins
# --------------------------------------------------------------------------- #


def test_role_is_applied_on_the_hub_only_after_homebody():
    hosts = _hosts()
    roles = hosts["house"]["roles"]
    assert "hub_boards" in roles
    assert roles.index("hub_boards") > roles.index("homebody_bootstrap")
    for name, host in hosts.items():
        if name != "house":
            assert "hub_boards" not in host["roles"], name


def test_a_host_with_the_boards_role_also_defines_the_origin_map():
    # $snaphouse_origin comes from homebody_bootstrap's http-level map; boards.conf
    # without it would fail nginx -t, and every request would read as unknown.
    for name, host in _hosts().items():
        if "hub_boards" in host["roles"]:
            assert "homebody_bootstrap" in host["roles"], name
            assert "web" in host["roles"], name


def test_port_is_pinned_and_distinct():
    assert isinstance(PORT, int)
    assert PORT not in (8781, 8782, 8783, 8784)


def test_expected_checks_for_the_hub_include_the_board_data_check():
    assert "board_data.sh" in update.expected_checks(REPO, "house")
    assert "board_data.sh" not in update.expected_checks(REPO, "office")


# --------------------------------------------------------------------------- #
# the unit
# --------------------------------------------------------------------------- #


def test_unit_runs_the_module_as_its_own_user_on_loopback():
    unit = _render(UNIT_TEMPLATE)
    assert "/opt/snaphouse/.venv/bin/python -m snaphouse.boards" in unit
    assert "--host 127.0.0.1" in unit and f"--port {PORT}" in unit
    assert re.search(r"^User=boards$", unit, re.M) and re.search(r"^Group=boards$", unit, re.M)
    assert f"--state-dir {STATE_DIR}" in unit and f"--public-dir {PUBLIC_DIR}" in unit
    assert "Restart=always" in unit and "Type=simple" in unit


def test_unit_is_confined_to_its_two_directories():
    unit = _render(UNIT_TEMPLATE)
    for line in ("ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes",
                 "NoNewPrivileges=yes", "CapabilityBoundingSet=", "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX"):
        assert re.search(rf"^{re.escape(line)}$", unit, re.M), line
    assert re.search(rf"^ReadWritePaths={STATE_DIR} {PUBLIC_DIR}$", unit, re.M)
    assert re.search(r"^UMask=0077$", unit, re.M)


def test_unit_has_the_extra_hardening_for_hostile_input():
    unit = _render(UNIT_TEMPLATE)
    for line in ("ProtectKernelLogs=yes", "ProtectClock=yes", "ProtectHostname=yes", "RestrictRealtime=yes",
                 "ProtectProc=invisible", "ProcSubset=pid", "SystemCallFilter=@system-service"):
        assert re.search(rf"^{re.escape(line)}$", unit, re.M), line
    assert re.search(r"^MemoryMax=\d+[MG]$", unit, re.M)
    assert re.search(r"^CPUQuota=\d+%$", unit, re.M)


def test_the_public_boards_directory_is_never_reachable_by_path():
    # board-data.json sits under the web root, so without room_picker's `location /` a
    # request for /boards/board-data.json would skip the origin check. Deny it outright.
    block = _block(_render(NGINX_TEMPLATE), "location ^~ /boards/ {")
    assert "return 404;" in block and "root " not in block and "alias " not in block


def test_unit_carries_no_secret_or_household_value():
    unit = _code(_render(UNIT_TEMPLATE))
    assert "calendar." not in unit and "http" not in unit.lower()


# --------------------------------------------------------------------------- #
# nginx
# --------------------------------------------------------------------------- #


def _code(text: str) -> str:
    """The text without comment lines, so a test reads what actually runs."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def _block(conf: str, marker: str) -> str:
    assert marker in conf, marker
    return conf.split(marker, 1)[1].split("\n}", 1)[0]


def test_api_proxy_always_sets_the_origin_header():
    block = _block(_render(NGINX_TEMPLATE), "location /api/boards/ {")
    assert f"proxy_pass http://127.0.0.1:{PORT};" in block
    assert "proxy_set_header X-Snaphouse-Origin $snaphouse_origin;" in block
    assert "client_max_body_size 64k;" in block


def test_board_data_is_home_only_no_cache_and_served_from_the_boards_dir():
    block = _block(_render(NGINX_TEMPLATE), "location = /board-data.json {")
    assert "if ($snaphouse_origin != home) {" in block and "return 403;" in block
    assert block.index("return 403;") < block.index("root ")
    assert f"root {PUBLIC_DIR};" in block
    assert "default_type application/json;" in block
    assert 'add_header Cache-Control "no-cache";' in block


def test_no_other_location_serves_board_data_or_the_state_directory():
    conf = _code(_render(NGINX_TEMPLATE))
    assert conf.count("location") == len(re.findall(r"^location ", conf, re.M)) == 3
    assert STATE_DIR not in conf and "calendars.json" not in conf


# --------------------------------------------------------------------------- #
# tasks and handlers
# --------------------------------------------------------------------------- #


def test_role_creates_a_nologin_system_user():
    users = _find("user", name="boards")
    assert users
    args = _module(users[0])[1]
    assert args["system"] is True and args["shell"] == "/usr/sbin/nologin"
    assert _find("group", name="boards")


def test_state_directory_is_0700_and_public_directory_is_0755_both_owned_by_boards():
    for path, mode in ((STATE_DIR, "0700"), (PUBLIC_DIR, "0755")):
        made = _find("file", path=path)
        assert made, path
        args = _module(made[0])[1]
        assert args["state"] == "directory" and args["owner"] == "boards" and args["mode"] == mode


def test_role_installs_unit_nginx_and_check():
    templates = {_module(t)[1]["src"]: _module(t)[1]["dest"] for t in _find("template")}
    assert templates["snaphouse-boards.service.j2"] == "/etc/systemd/system/snaphouse-boards.service"
    assert templates["boards.conf.j2"] == "/etc/nginx/snaphouse.d/boards.conf"
    checks = [_module(t)[1] for t in _find("copy") if "verify.d/board_data.sh" in str(_module(t)[1].get("dest"))]
    assert checks and checks[0]["dest"] == "/etc/snaphouse/verify.d/board_data.sh"


def test_role_records_module_digests_so_a_self_update_restarts_the_service():
    loops = [t.get("loop") for t in _find("copy") if ".sha1" in str(_module(t)[1].get("dest", ""))]
    flat = [i for loop in loops if loop for i in loop]
    assert {"boards.py", "boarddata.py", "icscal.py"} <= set(flat)


def test_enable_and_start_is_gated_on_real_systemd():
    started = _find("systemd_service", name="snaphouse-boards.service", state="started")
    assert started
    assert "common_systemd_init" in str(started[0].get("when"))
    assert "service" in (started[0].get("tags") or [])


def test_handlers_are_gated_on_systemd():
    handlers = _handlers()
    assert any("boards service" in h["name"].lower() for h in handlers)
    for handler in handlers:
        assert "common_systemd_init" in str(handler.get("when"))


# --------------------------------------------------------------------------- #
# the verify check
# --------------------------------------------------------------------------- #


def test_verify_check_asserts_the_service_and_a_fresh_document():
    text = VERIFY_CHECK.read_text()
    assert update.verify.MANAGED_MARKER in text
    assert "snaphouse-boards.service" in text and "is-active" in text
    assert f"{PUBLIC_DIR}/board-data.json" in text
    assert "stat -c %Y" in text and ".version == 1" in text
    # nginx refuses a request from localhost (it reads as the tunnel), so the check
    # reads the file itself and never curls it.
    assert "curl" not in _code(text)


def test_verify_check_retries_under_the_harness_timeout():
    text = VERIFY_CHECK.read_text()
    windows = [int(n) for n in re.findall(r"date \+%s\)\s*\+\s*(\d+)", text)]
    assert windows and max(windows) < 60 and "sleep" in text


# --------------------------------------------------------------------------- #
# docs
# --------------------------------------------------------------------------- #


def test_agents_outbound_list_names_the_two_calendar_hosts():
    text = (REPO / "AGENTS.md").read_text()
    assert "calendar.google.com" in text and "calendar.proton.me" in text
    assert "## Boards data service" in text


# --------------------------------------------------------------------------- #
# the printer reader (H4)
# --------------------------------------------------------------------------- #


def test_role_restarts_the_service_when_the_printer_modules_change():
    loops = [t.get("loop") for t in _find("copy") if ".sha1" in str(_module(t)[1].get("dest", ""))]
    flat = [i for loop in loops if loop for i in loop]
    assert {"bambu.py", "mqttmini.py"} <= set(flat)


def test_role_keeps_the_printer_secret_files_private_when_they_exist():
    stats = _find("stat")
    assert stats, "the role must look for the printer files"
    looked = [i for t in stats for i in (t.get("loop") or [])]
    assert {"printer.json", "printer-cert.sha256", "printer-state.json"} <= set(looked)
    fixes = [t for t in _find("file") if "printer_files" in str(t.get("loop", ""))]
    assert fixes
    args = _module(fixes[0])[1]
    assert args["mode"] == "0600" and args["owner"] == "boards"
    assert "exists" in str(fixes[0].get("when"))
    # Absent files are never created by the role (setup creates them).
    assert "state" not in args or args["state"] == "file"


def test_unit_does_not_filter_the_lan_so_the_reader_can_reach_the_printer():
    unit = _render(UNIT_TEMPLATE)
    code = _code(unit)
    assert "IPAddressDeny" not in code and "IPAddressAllow" not in code
    assert "AF_INET" in code and "ReadWritePaths=/var/lib/snaphouse/boards " in code
    assert "8883" in unit  # the comment names the one extra port, in the header
    assert "never inbound" in unit.lower() or "no inbound" in unit.lower()


def test_verify_check_covers_the_printer_reader_without_failing_on_a_quiet_printer():
    text = VERIFY_CHECK.read_text()
    code = _code(text)
    assert "printer.json" in code
    assert "stat -c %a" in code
    assert '.blocks.printer | has("data")' in text
    # An idle printer may say nothing for hours, so staleness of the printer block is
    # never a failure (it would roll back a self-update).
    assert "as_of" not in code


def test_agents_documents_the_printer_reader_and_its_one_outbound_lan_port():
    text = (REPO / "AGENTS.md").read_text()
    assert "## Printer reader" in text
    assert "TCP 8883" in text and "printer.json" in text
    for needle in ("subscribe only", "printer-cert.sha256", "forget-cert", "snaphouse printer probe"):
        assert needle in text


def test_cross_repo_contract_documents_the_printer_block():
    text = (REPO / "docs/cross-repo-features.md").read_text()
    for needle in ('"print_failed"', "finished_at", "failed_at", "*Printer.*"):
        assert needle in text


def test_no_task_touching_the_service_owned_directories_follows_links():
    """The boards user owns these directories and can plant a symlink in them, so a root
    task must never follow one (it would chown or chmod an arbitrary file)."""
    watched = ("/var/lib/snaphouse/boards", "/var/lib/snaphouse/public/boards")
    checked = 0
    for task in _tasks():
        module, args = _module(task)
        if not module.endswith((".file", ".copy", ".template", ".stat")):
            continue
        target = str(args.get("path") or args.get("dest") or "")
        if not any(target.startswith(w) for w in watched):
            continue
        checked += 1
        assert args.get("follow") is False, f"{task.get('name')} must set follow: false"
    assert checked >= 4  # the two directories and the printer files, so the scan is not vacuous


def test_the_printer_file_task_skips_symlinks_and_is_scoped_to_files_that_exist():
    task = [t for t in _find("file") if "printer_files" in str(t.get("loop", ""))][0]
    when = str(task.get("when"))
    assert "exists" in when and "islnk" in when
    assert _module(task)[1]["follow"] is False
