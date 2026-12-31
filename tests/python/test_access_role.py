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

# Made-up values standing in for the hub's untracked local.yml.
FAKE_AUD = "a" * 64
FAKE_LOCAL = {"access_team_domain": "example-team.cloudflareaccess.com", "access_aud": FAKE_AUD}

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
    return env.get_template(p.name).render(**ALL, **FAKE_LOCAL, homebody_bootstrap_status_dir="/x")


def locations(conf: str) -> list[tuple[str, str]]:
    """(header line, body) for each top-level `location` block."""
    out = []
    for m in re.finditer(r"^location ([^\n]+?)\s*\{\n(.*?)^\}", conf, re.S | re.M):
        out.append((m.group(1).strip(), m.group(2)))
    return out


def test_vars_pin_the_port_only():
    assert ALL["access_port"] == 8788
    assert "access_team_domain" not in ALL
    assert "access_aud" not in ALL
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
    assert "--team-domain example-team.cloudflareaccess.com" in unit
    assert f"--aud {FAKE_AUD}" in unit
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


# ---- the two household values come only from the hub's untracked local.yml ----

DOMAIN_ANY = re.compile(r"([a-z0-9-]+)\.cloudflareaccess\.com", re.I)
HEX64 = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")


def _tracked_config_files() -> list[Path]:
    files = sorted((REPO / "vars").rglob("*.y*ml")) + [REPO / "local.example.yml"]
    return files


def test_no_real_looking_team_domain_in_vars_or_the_example():
    for f in _tracked_config_files():
        for m in DOMAIN_ANY.finditer(f.read_text()):
            assert m.group(1) in {"example-team", "your-team"}, f.name


def test_no_access_aud_value_in_vars_or_the_example():
    for f in _tracked_config_files():
        text = f.read_text()
        assert not re.search(r"^\s*access_aud:\s*[\"']?[0-9a-fA-F]{64}", text, re.M), f.name
        if f.name == "local.example.yml":
            assert not HEX64.search(text), "the example must not hold a 64 hex value"


def test_the_example_documents_both_keys():
    text = (REPO / "local.example.yml").read_text()
    assert "access_team_domain:" in text
    assert "access_aud:" in text


PREFLIGHT = ROLE / "tasks/preflight.yml"


def _preflight_passes(local: dict) -> list[str]:
    """Names of the preflight asserts that fail for these variables."""
    env = Environment()
    env.tests["match"] = lambda value, pattern: re.match(pattern, str(value)) is not None
    failed = []
    for task in yaml.safe_load(PREFLIGHT.read_text()):
        assert_ = task["ansible.builtin.assert"]
        for cond in assert_["that"]:
            ok = env.from_string("{{ " + cond + " }}").render(**local)
            if ok != "True":
                failed.append(task["name"])
    return failed


def test_preflight_accepts_the_made_up_values():
    assert _preflight_passes(FAKE_LOCAL) == []


def test_preflight_names_each_missing_key():
    only_aud = _preflight_passes({"access_aud": FAKE_AUD})
    assert only_aud and all("access_team_domain" in n for n in only_aud)
    only_dom = _preflight_passes({"access_team_domain": FAKE_LOCAL["access_team_domain"]})
    assert only_dom and all("access_aud" in n for n in only_dom)
    assert _preflight_passes({})


def test_preflight_refuses_empty_and_malformed_values():
    good = dict(FAKE_LOCAL)
    for key, bad in [
        ("access_team_domain", ""),
        ("access_team_domain", "example.com"),
        ("access_team_domain", "x.cloudflareaccess.com --evil"),
        ("access_team_domain", "evil.com/.cloudflareaccess.com"),
        ("access_team_domain", 5),
        ("access_aud", ""),
        ("access_aud", "a" * 63),
        ("access_aud", "A" * 64),
        ("access_aud", "g" * 64),
        ("access_aud", "a" * 64 + " --x"),
    ]:
        assert _preflight_passes({**good, key: bad}), (key, bad)


def test_preflight_never_prints_a_value():
    tasks = yaml.safe_load(PREFLIGHT.read_text())
    for task in tasks:
        a = task["ansible.builtin.assert"]
        msg = a["fail_msg"]
        assert "access_team_domain }}" not in msg and "access_aud }}" not in msg
        assert "/etc/snaphouse/local.yml" in msg
        for cond in a["that"]:
            assert "{{" not in cond


def test_site_runs_the_preflight_before_any_role_on_a_host_with_the_verifier():
    site = yaml.safe_load((REPO / "site.yml").read_text())[0]
    pre = site["pre_tasks"]
    names = [t.get("name", "") for t in pre]
    load = next(i for i, t in enumerate(pre) if "include_vars" in str(t))
    pf = next(i for i, t in enumerate(pre) if "preflight" in str(t.get("ansible.builtin.include_role", "")))
    assert pf > load
    assert "hub_access" in str(pre[pf]["when"])
    assert "always" in pre[pf]["tags"]
    assert site["tasks"][0]["ansible.builtin.include_role"]


def test_the_verifier_refuses_to_start_with_a_malformed_value(capsys):
    from snaphouse import accessverify

    for args in (
        ["--port", "1", "--team-domain", "x.example.com", "--aud", "a" * 64],
        ["--port", "1", "--team-domain", "example-team.cloudflareaccess.com", "--aud", "short"],
    ):
        assert accessverify.main(args) == 2
    err = capsys.readouterr().err
    assert "a" * 64 not in err and "x.example.com" not in err
