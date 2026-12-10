"""Wiring tests for the hub_music role: unit, nginx, files, verify check, inventory.

Like test_boards_role.py, these pin what the role encodes without an Ansible apply.
The security-relevant pieces are the origin rule in nginx (the tunnel never reaches
the library or its covers), the unit's confinement and the private directories.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader

from snaphouse import update

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/hub_music"
UNIT_TEMPLATE = "roles/hub_music/templates/snaphouse-music.service.j2"
NGINX_TEMPLATE = "roles/hub_music/templates/music.conf.j2"
VERIFY_CHECK = ROLE / "files/verify.d/music_service.sh"
STATE_DIR = "/var/lib/snaphouse/music"
PUBLIC_DIR = "/var/lib/snaphouse/public/music"


def _all_vars() -> dict:
    return yaml.safe_load((REPO / "vars/all.yml").read_text())


PORT = _all_vars()["music_port"]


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
    return env.get_template(template).render(music_port=PORT)


def _find(module_suffix: str, **match) -> list[dict]:
    out = []
    for task in _tasks():
        module, args = _module(task)
        if module.endswith(module_suffix) and all(args.get(k) == v for k, v in match.items()):
            out.append(task)
    return out


def _code(text: str) -> str:
    """The text without comment lines, so a test reads what actually runs."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def _block(conf: str, marker: str) -> str:
    assert marker in conf, marker
    return conf.split(marker, 1)[1].split("\n}", 1)[0]


# --------------------------------------------------------------------------- #
# inventory and pins
# --------------------------------------------------------------------------- #


def test_hub_music_requires_homebody_bootstrap_and_web():
    # $snaphouse_origin comes from homebody_bootstrap's http-level map; music.conf
    # without it would fail nginx -t, and every request would read as unknown.
    for name, host in _hosts().items():
        if "hub_music" in host["roles"]:
            assert "homebody_bootstrap" in host["roles"], name
            assert "web" in host["roles"], name


def test_hub_host_lists_hub_music_after_hub_boards():
    hosts = _hosts()
    roles = hosts["house"]["roles"]
    assert roles.index("hub_music") > roles.index("hub_boards")
    for name, host in hosts.items():
        if name != "house":
            assert "hub_music" not in host["roles"], name


def test_port_is_pinned_and_distinct():
    assert PORT == 8786
    assert PORT not in (8781, 8782, 8783, 8784, 8785)


def test_expected_checks_for_the_hub_include_the_music_check():
    assert "music_service.sh" in update.expected_checks(REPO, "house")
    assert "music_service.sh" not in update.expected_checks(REPO, "office")


def test_verify_check_has_marker_and_static_dest():
    text = VERIFY_CHECK.read_text()
    assert update.verify.MANAGED_MARKER in text
    dests = [str(_module(t)[1].get("dest")) for t in _find("copy")]
    assert dests.count("/etc/snaphouse/verify.d/music_service.sh") == 1


# --------------------------------------------------------------------------- #
# the unit
# --------------------------------------------------------------------------- #


def test_unit_runs_the_module_as_its_own_user_on_loopback():
    unit = _render(UNIT_TEMPLATE)
    assert "/opt/snaphouse/.venv/bin/python -m snaphouse.musicservice" in unit
    assert "--host 127.0.0.1" in unit and f"--port {PORT}" in unit
    assert re.search(r"^User=music$", unit, re.M) and re.search(r"^Group=music$", unit, re.M)
    assert f"--state-dir {STATE_DIR}" in unit and f"--public-dir {PUBLIC_DIR}" in unit
    assert "Restart=always" in unit and "Type=simple" in unit


def test_unit_is_hardened_and_writes_only_its_two_dirs():
    unit = _render(UNIT_TEMPLATE)
    for line in ("ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes",
                 "NoNewPrivileges=yes", "CapabilityBoundingSet=",
                 "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", "UMask=0077",
                 "ProtectKernelLogs=yes", "ProtectClock=yes", "ProtectHostname=yes",
                 "RestrictRealtime=yes", "ProtectProc=invisible", "ProcSubset=pid",
                 "SystemCallFilter=@system-service", "RestrictNamespaces=yes",
                 "RestrictSUIDSGID=yes", "LockPersonality=yes", "MemoryMax=512M", "CPUQuota=50%"):
        assert re.search(rf"^{re.escape(line)}$", unit, re.M), line
    assert re.search(rf"^ReadWritePaths={STATE_DIR} {PUBLIC_DIR}$", unit, re.M)
    # The service makes no outbound request: no URL, and no IP allow or deny list that
    # would imply a peer. The only address is the loopback bind in ExecStart.
    code = _code(unit)
    assert "://" not in code and "IPAddressAllow" not in code and "IPAddressDeny" not in code
    assert re.findall(r"\d+\.\d+\.\d+\.\d+", code) == ["127.0.0.1"]


def test_memory_max_leaves_room_for_the_index_cap():
    # A 32 MB index body is held as bytes, decoded to text and parsed to Python objects.
    # json.loads on many small objects can cost about 8 to 10 times the text, so budget
    # the body twice (bytes and str) plus 10x for the parsed tree: 384 MB at the cap.
    from snaphouse import musicservice

    cap_mb = musicservice.CAP_INDEX / (1024 * 1024)
    assert cap_mb == 32
    need_mb = 2 * cap_mb + 10 * cap_mb
    unit = _render(UNIT_TEMPLATE)
    limit = int(re.search(r"^MemoryMax=(\d+)M$", unit, re.M).group(1))
    assert limit >= need_mb


# --------------------------------------------------------------------------- #
# nginx
# --------------------------------------------------------------------------- #


def test_every_location_checks_origin_or_proxies_to_the_service():
    conf = _code(_render(NGINX_TEMPLATE))
    assert len(re.findall(r"^location ", conf, re.M)) == len(re.findall(r"\blocation\b", conf)) == 7
    for match in re.finditer(r"^(location [^\n]*) \{\n(.*?)\n\}", conf, re.M | re.S):
        head, body = match.group(1), match.group(2)
        if "proxy_pass" in body:
            assert f"proxy_pass http://127.0.0.1:{PORT};" in body, head
            assert "proxy_set_header X-Snaphouse-Origin $snaphouse_origin;" in body, head
        elif "return 404;" in body:
            assert "^~ /music/" in head
        else:
            # The gate is an auth_request (home network or a signed-in member); a
            # rewrite-phase `if` would run before it and never see a member.
            assert "include /etc/nginx/snippets/snaphouse-gate.conf;" in body, head
            assert "if ($snaphouse_origin" not in body, head
            assert body.index("snaphouse-gate.conf") < min(
                i for i in (body.find("alias "), body.find("root ")) if i >= 0), head


def test_api_proxy_timeouts_and_body_caps():
    conf = _render(NGINX_TEMPLATE)
    api = _block(conf, "location /api/music/ {")
    assert "proxy_read_timeout 30s;" in api and "client_max_body_size 64k;" in api
    poll = _block(conf, "location = /api/music/helper/poll {")
    assert "proxy_read_timeout 40s;" in poll and "proxy_buffering off;" in poll
    index = _block(conf, "location = /api/music/helper/index {")
    assert "client_max_body_size 32m;" in index
    assert "proxy_read_timeout 130s;" in index and "client_body_timeout 120s;" in index
    cover = _block(conf, "location /api/music/helper/cover/ {")
    assert "client_max_body_size 256k;" in cover


def test_state_and_covers_are_home_only_and_cover_names_are_restricted():
    conf = _render(NGINX_TEMPLATE)
    state = _block(conf, "location = /music-state.json {")
    assert f"alias {PUBLIC_DIR}/music-state.json;" in state
    assert "default_type application/json;" in state
    assert 'add_header Cache-Control "no-cache";' in state
    covers = _block(conf, 'location ~ "^/music-covers/([0-9a-f]{40}\\.jpg)$" {')
    assert f"alias {PUBLIC_DIR}/covers/$1;" in covers
    assert 'add_header Cache-Control "public, max-age=86400";' in covers
    assert "autoindex" not in _code(conf)


def test_the_public_music_directory_is_never_reachable_by_path():
    block = _block(_render(NGINX_TEMPLATE), "location ^~ /music/ {")
    assert "return 404;" in block and "root " not in block and "alias " not in block


def test_nginx_never_names_the_state_directory():
    conf = _code(_render(NGINX_TEMPLATE))
    assert STATE_DIR + "/" not in conf and STATE_DIR + ";" not in conf
    assert "X-Snaphouse-Music" not in conf and "access_log" not in conf


# --------------------------------------------------------------------------- #
# tasks and handlers
# --------------------------------------------------------------------------- #


def test_role_creates_a_nologin_system_user():
    users = _find("user", name="music")
    assert users
    args = _module(users[0])[1]
    assert args["system"] is True and args["shell"] == "/usr/sbin/nologin"
    assert args["create_home"] is False
    assert _find("group", name="music")


def test_role_creates_the_covers_directory_world_readable():
    # UMask=0077 would make the service create covers/ 0700, and nginx would answer 403.
    made = _find("file", path=PUBLIC_DIR + "/covers")
    assert made
    args = _module(made[0])[1]
    assert args["state"] == "directory" and args["owner"] == "music" and args["group"] == "music"
    assert args["mode"] == "0755" and args["follow"] is False


def test_state_directory_is_0700_and_public_directory_is_0755_both_owned_by_music():
    for path, mode in ((STATE_DIR, "0700"), (PUBLIC_DIR, "0755")):
        made = _find("file", path=path)
        assert made, path
        args = _module(made[0])[1]
        assert args["state"] == "directory" and args["owner"] == "music" and args["mode"] == mode


def test_role_installs_unit_nginx_and_check():
    templates = {_module(t)[1]["src"]: _module(t)[1]["dest"] for t in _find("template")}
    assert templates["snaphouse-music.service.j2"] == "/etc/systemd/system/snaphouse-music.service"
    assert templates["music.conf.j2"] == "/etc/nginx/snaphouse.d/music.conf"


def test_role_records_module_digests_so_a_self_update_restarts_the_service():
    loops = [t.get("loop") for t in _find("copy") if ".sha1" in str(_module(t)[1].get("dest", ""))]
    flat = [i for loop in loops if loop for i in loop]
    assert set(flat) == {"musicstore.py", "musicauth.py", "musicservice.py"}


def test_enable_and_start_is_gated_on_real_systemd():
    started = _find("systemd_service", name="snaphouse-music.service", state="started")
    assert started
    assert "common_systemd_init" in str(started[0].get("when"))
    assert "service" in (started[0].get("tags") or [])


def test_handlers_are_gated_on_systemd():
    handlers = _handlers()
    assert any("music service" in h["name"].lower() for h in handlers)
    for handler in handlers:
        assert "common_systemd_init" in str(handler.get("when"))


WATCHED = (STATE_DIR, PUBLIC_DIR)
SAFE_MODULES = (".file", ".copy", ".template", ".stat")
OTHER_WRITERS = ("command", "shell", "raw", "script", "lineinfile", "replace", "blockinfile", "unarchive",
                 "get_url", "acl", "synchronize", "git", "assemble", "ini_file", "cron")


def test_no_task_touching_the_service_owned_directories_follows_links_or_runs_free_form():
    checked = 0
    for task in _tasks():
        module, args = _module(task)
        text = yaml.dump(task)
        assert "recurse" not in text, task.get("name")
        touches = any(w in text for w in WATCHED)
        if module.rsplit(".", 1)[-1] in OTHER_WRITERS:
            assert not touches and not any(w in text for w in ("chown", "chmod", "setfacl")), task.get("name")
        if not touches:
            continue
        checked += 1
        if module.endswith(".user"):
            assert args.get("create_home") is False and not args.get("move_home")
        else:
            assert module.endswith(SAFE_MODULES), task.get("name")
            assert args.get("follow") is False, task.get("name")
    assert checked >= 3


def test_role_never_creates_or_names_the_secret():
    text = (ROLE / "tasks/main.yml").read_text()
    assert "secret" not in _code(text)


# --------------------------------------------------------------------------- #
# the verify check
# --------------------------------------------------------------------------- #


def test_verify_check_asserts_the_service_and_a_fresh_state_file_without_curl():
    text = VERIFY_CHECK.read_text()
    assert "snaphouse-music.service" in text and "is-active" in text
    assert f"{PUBLIC_DIR}/music-state.json" in text
    assert "stat -c %Y" in text and "MAX_AGE_S=180" in text
    # nginx reads a request from the hub itself as the tunnel, so the check reads the file.
    assert "curl" not in _code(text)
    # The Mac may be off: the file is rewritten while offline, so age is the test, not content.
    assert "jq" not in _code(text)


def test_verify_check_retries_under_the_harness_timeout():
    text = VERIFY_CHECK.read_text()
    windows = [int(n) for n in re.findall(r"date \+%s\)\s*\+\s*(\d+)", text)]
    assert windows and max(windows) < 60 and "sleep" in text


# --------------------------------------------------------------------------- #
# docs
# --------------------------------------------------------------------------- #


def test_contract_documents_the_generic_errors_and_the_upload_order():
    text = (REPO / "docs/cross-repo-features.md").read_text()
    section = text.split("## Music (hub service and Mac helper)")[1].split("## Feature type to surface")[0]
    for needle in ("method_not_allowed", "not_set_up", "limited", "forbidden", "not_found",
                   "keep polling", "covers before the index"):
        assert needle in section, needle
    assert chr(0x2014) not in section
