"""Tests for the hub_access role and the nginx wiring of the `member` origin.

Design: docs/superpowers/specs/2026-12-09-one-address-design.md. nginx keeps computing
`home` and `tunnel` as before; a tunnel request whose Access token the verifier accepts
becomes `member`. These pin the config without an nginx run.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/hub_access"
ALL = yaml.safe_load((REPO / "vars/all.yml").read_text())
HOSTS = yaml.safe_load((REPO / "vars/hosts.yml").read_text())["snaphouse_hosts"]

MEMBER_SNIPPET = "include /etc/nginx/snippets/snaphouse-member.conf;"
GATE_SNIPPET = "include /etc/nginx/snippets/snaphouse-gate.conf;"
CONFS = {
    "homebody": "roles/homebody_bootstrap/templates/homebody.conf.j2",
    "music": "roles/hub_music/templates/music.conf.j2",
    "boards": "roles/hub_boards/templates/boards.conf.j2",
    "art": "roles/art_share/files/art.conf",
}


def render(path: str) -> str:
    p = REPO / path
    if p.suffix != ".j2":
        return p.read_text()
    env = Environment(loader=FileSystemLoader(str(p.parent)), keep_trailing_newline=True)
    return env.get_template(p.name).render(**ALL, homebody_bootstrap_status_dir="/x")


def locations(conf: str) -> list[tuple[str, str]]:
    """(header line, body) for each top-level `location` block."""
    out = []
    for m in re.finditer(r"^location ([^\n]+?)\s*\{\n(.*?)^\}", conf, re.S | re.M):
        out.append((m.group(1).strip(), m.group(2)))
    return out


def test_vars_pin_the_port_the_team_and_the_audience():
    assert ALL["access_port"] == 8788
    assert ALL["access_team_domain"].endswith(".cloudflareaccess.com")
    assert re.fullmatch(r"[0-9a-f]{64}", ALL["access_aud"])
    used = {ALL[k] for k in ALL if k.endswith("_port") and isinstance(ALL[k], int)}
    assert list(v for k, v in ALL.items() if k.endswith("_port")).count(8788) == 1
    assert 8788 in used


def test_every_host_with_the_origin_map_also_runs_the_verifier():
    for name, host in HOSTS.items():
        roles = host["roles"]
        if "homebody_bootstrap" in roles:
            assert "hub_access" in roles, name
            assert roles.index("hub_access") < roles.index("homebody_bootstrap"), name
        for user in ("art_share", "hub_boards", "hub_music"):
            if user in roles:
                assert "hub_access" in roles, (name, user)
                assert roles.index("hub_access") < roles.index(user), (name, user)


def test_internal_locations_are_internal_and_fail_closed():
    conf = render("roles/hub_access/templates/access.conf.j2")
    blocks = dict(locations(conf))
    member = blocks["= /_snaphouse_member"]
    gate = blocks["= /_snaphouse_gate"]
    for body in (member, gate):
        assert "internal;" in body
        assert "proxy_pass http://127.0.0.1:8788/" in body
        assert "proxy_pass_request_body off;" in body
    assert "proxy_pass http://127.0.0.1:8788/verify;" in member
    assert "proxy_pass http://127.0.0.1:8788/gate;" in gate
    assert "X-Snaphouse-Origin-Base $snaphouse_origin_base" in gate
    # Verifier down: the member flag is simply absent (204 with no header)...
    assert blocks["@snaphouse_member_down"].strip().endswith("return 204;")
    # ...and the gate lets only the home network through.
    down = blocks["@snaphouse_gate_down"]
    assert "$snaphouse_origin_base = home" in down
    assert down.strip().endswith("return 403;")


def test_the_verifier_unit_is_loopback_only_and_unprivileged():
    unit = render("roles/hub_access/templates/snaphouse-access.service.j2")
    assert "--host 127.0.0.1 --port 8788" in unit
    assert "--team-domain curly-poetry-9741.cloudflareaccess.com" in unit
    assert "User=access" in unit and "CapabilityBoundingSet=\n" in unit
    assert "ReadWritePaths" not in unit
    assert not re.search(r"\S+@\S+\.\S+", re.sub(r"#.*", "", unit))


def test_snippets_are_installed_by_the_origin_role():
    tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    dests = {str(v.get("dest")) for t in tasks for v in t.values() if isinstance(v, dict)}
    assert "/etc/nginx/snippets/snaphouse-member.conf" in dests
    assert "/etc/nginx/snippets/snaphouse-gate.conf" in dests
    member = (ROLE / "templates/snaphouse-member.conf.j2").read_text()
    assert "auth_request /_snaphouse_member;" in member
    assert "auth_request_set $snaphouse_member $upstream_http_x_snaphouse_member;" in member
    gate = (ROLE / "templates/snaphouse-gate.conf.j2").read_text()
    assert "auth_request /_snaphouse_gate;" in gate


def test_every_location_that_forwards_the_origin_asks_the_verifier_first():
    for name, path in CONFS.items():
        for head, body in locations(render(path)):
            if "X-Snaphouse-Origin $snaphouse_origin;" in body:
                assert MEMBER_SNIPPET in body, (name, head)


def test_file_locations_use_the_gate_not_a_rewrite_phase_if():
    """`if` runs before auth_request, so it would never see a member."""
    for name, path in CONFS.items():
        conf = render(path)
        assert "$snaphouse_origin != home" not in conf, name
    gated = {
        head
        for path in CONFS.values()
        for head, body in locations(render(path))
        if GATE_SNIPPET in body
    }
    assert "= /board-data.json" in gated
    assert "= /music-state.json" in gated
    assert any(h.startswith("~ ") and "music-covers" in h for h in gated)


def test_the_gate_applies_to_the_same_locations_that_were_home_only():
    board = dict(locations(render(CONFS["boards"])))["= /board-data.json"]
    assert GATE_SNIPPET in board and "return 403" not in board
