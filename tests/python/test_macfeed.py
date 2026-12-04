"""The Mac feed job (tools/mac-feed/macfeed.py): mapping, secrets, failure rule, transport.

No network, no launchd, no real home: every test uses a temporary home, an injected
clock and an injected HTTP layer. Values are invented; the canary secret and token must
never show up in a log, an exception text or a result.
"""

from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "mac-feed"

_spec = importlib.util.spec_from_file_location("macfeed", TOOL / "macfeed.py")
macfeed = importlib.util.module_from_spec(_spec)
sys.modules["macfeed"] = macfeed
_spec.loader.exec_module(macfeed)

CANARY_SECRET = "ab" * 32
CANARY_TOKEN = "gt_canary_token_value_0123456789"
HUB = "http://house.local"
GANTRY = "http://127.0.0.1:7420"
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


REAL_DEFAULT_ORCA = macfeed.default_orca
NOW_MS = int(NOW.timestamp() * 1000)


def orca_reply(session=(33.4, "2026-12-01T15:30:00Z"), weekly=(12.6, "2026-12-05T07:00:00Z"), status="ok", updated=NOW_MS - 60_000, extra=None):
    """A hand made `orca account list --json` reply: invented numbers, no accounts, no emails."""

    def window(spec):
        percent, when = spec
        resets = int(datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() * 1000) if isinstance(when, str) and when.startswith("20") else when
        return {"usedPercent": percent, "resetsAt": resets, "windowMinutes": 300, "unknownKey": "ignored"}

    claude = {"provider": "claude", "status": status, "updatedAt": updated, "error": None, "futureKey": [1, 2]}
    if session is not None:
        claude["session"] = window(session)
    if weekly is not None:
        claude["weekly"] = window(weekly)
    claude.update(extra or {})
    return {"id": "req_1", "ok": True, "result": {"accounts": [], "rateLimits": {"claude": claude, "codex": {"status": "ok"}}}}


class FakeOrca:
    """Stands in for the Orca runner; records calls. Never starts a process."""

    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, 0

    def __call__(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.reply if isinstance(self.reply, bytes) else json.dumps(self.reply).encode()


@pytest.fixture(autouse=True)
def no_real_orca(monkeypatch):
    """A test that forgets to inject a runner finds Orca missing, never the real binary."""

    def missing():
        raise macfeed.OrcaError("missing")

    monkeypatch.setattr(macfeed, "default_orca", missing)


def gantry_reply(five=41.4, seven=7.6, status="ok", extra=None):
    buckets = []
    if five is not None:
        buckets.append({"id": "five_hour", "label": "5-hour", "usedPercent": five, "resetsAt": "2026-12-01T15:30:00.123Z"})
    if seven is not None:
        buckets.append({"id": "seven_day", "label": "Weekly", "usedPercent": seven, "resetsAt": "2026-12-05T09:00:00+02:00"})
    buckets += extra or []
    return {"enabled": True, "agents": [{"agent": "claude", "buckets": buckets, "fetchedAt": "2026-12-01T11:59:00Z",
                                         "status": status, "message": None, "source": "oauth", "live": None}]}


@pytest.fixture
def home(tmp_path):
    app = tmp_path / "Library" / "Application Support" / "snaphouse-mac-feed"
    app.mkdir(parents=True)
    app.chmod(0o700)
    cfg = app / "config.json"
    cfg.write_text(json.dumps({"hub_url": HUB, "feed_secret": CANARY_SECRET, "gantry_url": GANTRY, "gantry_token": CANARY_TOKEN}))
    cfg.chmod(0o600)
    (tmp_path / "Library" / "Logs").mkdir()
    return tmp_path


class FakeHttp:
    """Answers gantry and hub requests from lists of replies; records every request."""

    def __init__(self, gantry=None, hub=None):
        self.gantry = list(gantry or [])
        self.hub = list(hub or [])
        self.calls = []

    def __call__(self, method, url, headers, body, timeout, cap):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body, "timeout": timeout, "cap": cap})
        queue = self.gantry if "/api/actions/" in url else self.hub
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        status, payload = item
        return status, payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def posts(self):
        return [c for c in self.calls if "/api/boards/feed" in c["url"]]


def deps(home, http, now=NOW, orca=None):
    return macfeed.Deps(home=home, http=http, now=lambda: now, orca=orca)


def log_text(home):
    path = home / "Library" / "Logs" / "snaphouse-mac-feed.log"
    return path.read_text() if path.exists() else ""


def everything(home):
    """All text the job left behind (log, state) for canary checks."""
    out = log_text(home)
    state = home / "Library" / "Application Support" / "snaphouse-mac-feed" / "state.json"
    return out + (state.read_text() if state.exists() else "")


# ---------------------------------------------------------------- mapping


def test_both_limits_map_to_the_pinned_schema():
    doc = macfeed.to_document(gantry_reply())
    assert doc == {"claude": {"limits": [
        {"id": "five_hour", "label": "5 hours", "percent": 41, "resets_at": "2026-12-01T15:30:00Z"},
        {"id": "weekly", "label": "Week", "percent": 8, "resets_at": "2026-12-05T07:00:00Z"},
    ]}}


def test_one_limit_is_posted_alone():
    doc = macfeed.to_document(gantry_reply(five=None))
    assert [l["id"] for l in doc["claude"]["limits"]] == ["weekly"]


@pytest.mark.parametrize("raw,shown", [(0, 0), (0.4, 0), (0.5, 1), (99.5, 100), (100, 100), (41.49, 41)])
def test_percent_rounds_half_up_to_a_whole_number(raw, shown):
    assert macfeed.to_document(gantry_reply(five=raw, seven=None))["claude"]["limits"][0]["percent"] == shown


def test_unknown_buckets_are_ignored():
    extra = [{"id": "seven_day_opus", "label": "Weekly (Opus)", "usedPercent": 3, "resetsAt": "2026-12-05T09:00:00Z"}]
    assert len(macfeed.to_document(gantry_reply(extra=extra))["claude"]["limits"]) == 2


@pytest.mark.parametrize("reply", [
    None, [], {}, "x", {"enabled": False, "agents": []},
    {"enabled": True, "agents": []},
    {"enabled": True, "agents": [{"agent": "codex", "buckets": [], "status": "ok"}]},
    gantry_reply(status="off"), gantry_reply(status="stale"), gantry_reply(status="expired"),
    gantry_reply(five=None, seven=None),
    gantry_reply(five=True), gantry_reply(five="41"), gantry_reply(five=-1), gantry_reply(five=100.5),
    gantry_reply(five=float("nan")), gantry_reply(five=float("inf")),
    {"enabled": 1, "agents": gantry_reply()["agents"]},
    {"enabled": True, "agents": "nope"},
])
def test_unusable_replies_raise_data_error(reply):
    with pytest.raises(macfeed.DataError):
        macfeed.to_document(reply)


def test_duplicate_bucket_ids_are_refused():
    reply = gantry_reply()
    reply["agents"][0]["buckets"].append(dict(reply["agents"][0]["buckets"][0]))
    with pytest.raises(macfeed.DataError):
        macfeed.to_document(reply)


def test_parse_json_refuses_nan_infinity_and_repeats():
    for raw in [b'{"a": NaN}', b'{"a": Infinity}', b'{"a": 1, "a": 2}', b"\xff", b"[1"]:
        with pytest.raises(macfeed.DataError):
            macfeed.parse_json(raw)
    assert macfeed.parse_json(b'{"a": 1}') == {"a": 1}


# ---------------------------------------------------------------- config


def test_config_loads(home):
    cfg = macfeed.load_config(macfeed.app_dir(home))
    assert cfg["hub_url"] == HUB and cfg["feed_secret"] == CANARY_SECRET


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o700])
def test_loose_config_file_is_refused(home, mode):
    (macfeed.app_dir(home) / "config.json").chmod(mode)
    with pytest.raises(macfeed.ConfigError) as err:
        macfeed.load_config(macfeed.app_dir(home))
    assert err.value.code == "file-mode"


def test_loose_directory_is_refused(home):
    macfeed.app_dir(home).chmod(0o755)
    with pytest.raises(macfeed.ConfigError) as err:
        macfeed.load_config(macfeed.app_dir(home))
    assert err.value.code == "dir-mode"


def test_symlinked_config_is_refused(home):
    app = macfeed.app_dir(home)
    real = home / "elsewhere.json"
    shutil.move(app / "config.json", real)
    real.chmod(0o600)
    (app / "config.json").symlink_to(real)
    with pytest.raises(macfeed.ConfigError) as err:
        macfeed.load_config(app)
    assert err.value.code in ("symlink", "unreadable")


def test_symlinked_directory_is_refused(home, tmp_path_factory):
    real = macfeed.app_dir(home)
    link = tmp_path_factory.mktemp("link") / "snaphouse-mac-feed"
    link.symlink_to(real)
    with pytest.raises(macfeed.ConfigError):
        macfeed.load_config(link)


def test_missing_config_is_reported(home):
    (macfeed.app_dir(home) / "config.json").unlink()
    with pytest.raises(macfeed.ConfigError) as err:
        macfeed.load_config(macfeed.app_dir(home))
    assert err.value.code == "missing"


@pytest.mark.parametrize("patch", [
    {"feed_secret": "short"}, {"feed_secret": "AB" * 32}, {"feed_secret": 5},
    {"hub_url": "ftp://house.local"}, {"hub_url": "http://user:pw@house.local"},
    {"gantry_url": "http://"}, {"gantry_url": "javascript:1"},
    {"gantry_token": ""}, {"gantry_token": "has space"}, {"gantry_token": 7},
])
def test_bad_config_shapes_are_refused_without_echoing_values(home, patch):
    app = macfeed.app_dir(home)
    doc = json.loads((app / "config.json").read_text())
    doc.update(patch)
    (app / "config.json").write_text(json.dumps(doc))
    with pytest.raises(macfeed.ConfigError) as err:
        macfeed.load_config(app)
    assert err.value.code == "invalid"
    assert CANARY_SECRET not in str(err.value) and CANARY_TOKEN not in str(err.value) and "pw" not in str(err.value)


def test_extra_config_keys_are_refused(home):
    app = macfeed.app_dir(home)
    doc = json.loads((app / "config.json").read_text())
    doc["extra"] = 1
    (app / "config.json").write_text(json.dumps(doc))
    with pytest.raises(macfeed.ConfigError):
        macfeed.load_config(app)


def test_write_config_is_private_and_atomic(tmp_path):
    app = tmp_path / "App Support" / "snaphouse-mac-feed"
    macfeed.write_config(app, {"hub_url": HUB, "feed_secret": CANARY_SECRET, "gantry_url": GANTRY, "gantry_token": CANARY_TOKEN})
    assert stat.S_IMODE(app.stat().st_mode) == 0o700
    assert stat.S_IMODE((app / "config.json").stat().st_mode) == 0o600
    assert macfeed.load_config(app)["gantry_token"] == CANARY_TOKEN
    assert [p.name for p in app.iterdir()] == ["config.json"]


def test_check_url_shapes():
    assert macfeed.check_url("http://house.local") == "http://house.local"
    assert macfeed.check_url("https://x.example:8443/") == "https://x.example:8443"
    for bad in ["", "house.local", "http://u:p@h", "http://u@h", "ftp://h", "http://", "http://h/path?x=1", "http://h #"]:
        with pytest.raises(ValueError):
            macfeed.check_url(bad)


# ---------------------------------------------------------------- run_once and the failure rule


def ok_hub():
    return [(200, {"ok": True})]


def test_success_posts_the_document_with_the_secret_header(home):
    http = FakeHttp(gantry=[(200, gantry_reply())], hub=ok_hub())
    assert macfeed.run_once(deps(home, http)) == "posted"
    call = http.posts()[0]
    assert call["url"] == HUB + "/api/boards/feed" and call["method"] == "POST"
    assert call["headers"]["X-Snaphouse-Feed"] == CANARY_SECRET
    assert call["headers"]["Content-Type"] == "application/json"
    assert json.loads(call["body"])["claude"]["limits"][0]["id"] == "five_hour"
    assert len(call["body"]) <= 4096
    g = http.calls[0]
    assert g["url"] == GANTRY + "/api/actions/usage.limits" and g["body"] == b"{}"
    assert g["headers"]["Authorization"] == "Bearer " + CANARY_TOKEN
    assert g["timeout"] == 10 and call["timeout"] == 10


def test_secret_and_token_are_never_in_the_other_request(home):
    http = FakeHttp(gantry=[(200, gantry_reply())], hub=ok_hub())
    macfeed.run_once(deps(home, http))
    assert CANARY_TOKEN not in json.dumps(http.posts()[0]["headers"]) + http.posts()[0]["body"].decode() + http.posts()[0]["url"]
    assert CANARY_SECRET not in json.dumps(http.calls[0]["headers"]) + http.calls[0]["url"]


def test_first_two_failures_post_nothing_third_clears(home):
    http = FakeHttp(gantry=[(503, b"down")], hub=ok_hub())
    d = deps(home, http)
    assert macfeed.run_once(d) == "held" and not http.posts()
    assert macfeed.run_once(d) == "held" and not http.posts()
    assert macfeed.run_once(d) == "cleared"
    assert json.loads(http.posts()[0]["body"]) == {"claude": None}


def test_success_resets_the_count(home):
    http = FakeHttp(gantry=[(503, b"x"), (503, b"x"), (200, gantry_reply()), (503, b"x"), (503, b"x")], hub=ok_hub())
    d = deps(home, http)
    assert [macfeed.run_once(d) for _ in range(5)] == ["held", "held", "posted", "held", "held"]
    assert len(http.posts()) == 1


def test_count_is_persisted_privately(home):
    http = FakeHttp(gantry=[(503, b"x")], hub=ok_hub())
    macfeed.run_once(deps(home, http))
    state = macfeed.app_dir(home) / "state.json"
    assert json.loads(state.read_text())["failures"] == 1
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    macfeed.run_once(deps(home, http))
    assert json.loads(state.read_text())["failures"] == 2


def test_corrupt_state_counts_as_zero(home):
    state = macfeed.app_dir(home) / "state.json"
    state.write_text("{not json")
    state.chmod(0o600)
    http = FakeHttp(gantry=[(503, b"x")], hub=ok_hub())
    assert macfeed.run_once(deps(home, http)) == "held"


def test_still_failing_after_the_third_keeps_posting_null(home):
    http = FakeHttp(gantry=[(503, b"x")], hub=ok_hub())
    d = deps(home, http)
    results = [macfeed.run_once(d) for _ in range(5)]
    assert results == ["held", "held", "cleared", "cleared", "cleared"]


@pytest.mark.parametrize("reply", [
    (401, {"error": {"message": "nope"}}), (403, {"error": {"message": "scope"}}), (500, b""),
    (200, b"not json"), (200, {"enabled": False, "agents": []}), (200, gantry_reply(status="off")),
    (200, gantry_reply(five=True)),
    macfeed.TransportError("timeout"), macfeed.TransportError("network"),
])
def test_every_kind_of_gantry_failure_counts_and_posts_nothing(home, reply):
    http = FakeHttp(gantry=[reply], hub=ok_hub())
    assert macfeed.run_once(deps(home, http)) == "held"
    assert not http.posts()


def test_hub_errors_are_logged_by_status_and_never_raise(home):
    for hub in [(403, {"error": "no"}), (429, b""), (500, b"boom"), (400, {"error": "bad"}), macfeed.TransportError("timeout")]:
        http = FakeHttp(gantry=[(200, gantry_reply())], hub=[hub])
        assert macfeed.run_once(deps(home, http)) == "hub-error"
    text = log_text(home)
    assert "hub status=403" in text and "hub status=500" in text and "hub kind=timeout" in text


def test_hub_failure_does_not_touch_the_gantry_failure_count(home):
    http = FakeHttp(gantry=[(503, b"x"), (200, gantry_reply())], hub=[(500, b"")])
    d = deps(home, http)
    macfeed.run_once(d)
    macfeed.run_once(d)
    assert json.loads((macfeed.app_dir(home) / "state.json").read_text())["failures"] == 0


def test_run_once_never_raises_even_on_a_surprise(home):
    def boom(*a, **k):
        raise RuntimeError("secret " + CANARY_SECRET + " token " + CANARY_TOKEN)

    assert macfeed.run_once(deps(home, boom)) in ("held", "error")
    assert CANARY_SECRET not in everything(home) and CANARY_TOKEN not in everything(home)


def test_run_once_survives_a_bad_clock_and_missing_dirs(tmp_path):
    http = FakeHttp()
    assert macfeed.run_once(deps(tmp_path, http)) == "config"
    assert not http.calls


def test_loose_config_means_no_requests_and_a_mode_log_line(home):
    (macfeed.app_dir(home) / "config.json").chmod(0o644)
    http = FakeHttp(gantry=[(200, gantry_reply())], hub=ok_hub())
    assert macfeed.run_once(deps(home, http)) == "config"
    assert not http.calls
    assert "config problem=file-mode" in log_text(home)
    assert CANARY_SECRET not in log_text(home)


def test_logs_hold_only_codes_and_counts(home):
    http = FakeHttp(gantry=[(200, gantry_reply(five=41, seven=8))], hub=ok_hub())
    macfeed.run_once(deps(home, http))
    text = log_text(home)
    for secret in (CANARY_SECRET, CANARY_TOKEN, "41", "five_hour", "weekly", "house.local", "127.0.0.1", "2026-12-05"):
        assert secret not in text.replace("2026-12-01T12:00:00Z", "")
    assert "limits=2" in text and "hub status=200" in text
    assert stat.S_IMODE((home / "Library" / "Logs" / "snaphouse-mac-feed.log").stat().st_mode) == 0o600


def test_log_is_capped(home):
    http = FakeHttp(gantry=[(503, b"x")], hub=ok_hub())
    d = deps(home, http)
    for _ in range(4000):
        macfeed.run_once(d)
    size = (home / "Library" / "Logs" / "snaphouse-mac-feed.log").stat().st_size
    assert size <= 200 * 1024
    assert "gantry status=503" in log_text(home).splitlines()[-1] or "hub" in log_text(home).splitlines()[-1]


def test_refuses_a_symlinked_log(home):
    target = home / "victim.txt"
    target.write_text("keep")
    (home / "Library" / "Logs" / "snaphouse-mac-feed.log").symlink_to(target)
    macfeed.run_once(deps(home, FakeHttp(gantry=[(503, b"x")], hub=ok_hub())))
    assert target.read_text() == "keep"


# ---------------------------------------------------------------- transport


class FakeResponse:
    def __init__(self, chunks, status=200):
        self.chunks, self.status = list(chunks), status

    def read(self, n=-1):
        return self.chunks.pop(0) if self.chunks else b""


def test_read_capped_refuses_oversize_bodies():
    assert macfeed.read_capped(FakeResponse([b"abc", b"def"]), 10, lambda: 0.0, 5.0) == b"abcdef"
    with pytest.raises(macfeed.TransportError) as err:
        macfeed.read_capped(FakeResponse([b"x" * 6, b"x" * 6]), 10, lambda: 0.0, 5.0)
    assert err.value.kind == "too-big"


def test_read_capped_enforces_a_total_deadline():
    clock = iter([0.0, 1.0, 20.0, 30.0])
    with pytest.raises(macfeed.TransportError) as err:
        macfeed.read_capped(FakeResponse([b"a", b"b", b"c"]), 100, lambda: next(clock), 10.0)
    assert err.value.kind == "timeout"


def test_oversize_gantry_body_cap_is_passed_and_counts_as_failure(home):
    http = FakeHttp(gantry=[macfeed.TransportError("too-big")], hub=ok_hub())
    assert macfeed.run_once(deps(home, http)) == "held"
    assert http.calls[0]["cap"] == macfeed.GANTRY_CAP


def test_default_http_refuses_redirects_and_proxies():
    handlers = macfeed.build_opener_handlers()
    names = {type(h).__name__ for h in handlers}
    assert "ProxyHandler" in names and "NoRedirect" in names


# ---------------------------------------------------------------- install artefacts


def test_plist_template_parses_and_holds_no_secret():
    text = (TOOL / "snaphouse-mac-feed.plist.template").read_text()
    for needle in ("secret", "token", "hex", "bearer", "password"):
        assert needle not in text.lower()
    plist = plistlib.loads(text.replace("__PYTHON__", "/usr/bin/python3").replace("__SCRIPT__", "/x/macfeed.py").encode())
    assert plist["StartInterval"] == 120 and plist["RunAtLoad"] is True
    assert plist["ProcessType"] == "Background" and plist["LowPriorityIO"] is True and plist["Nice"] >= 5
    assert "KeepAlive" not in plist and "EnvironmentVariables" not in plist
    assert plist["ProgramArguments"] == ["/usr/bin/python3", "/x/macfeed.py"]


def test_render_plist_substitutes_and_escapes_paths():
    template = (TOOL / "snaphouse-mac-feed.plist.template").read_text()
    out = macfeed.render_plist(template, "/usr/bin/python3", "/Users/x/a & b/macfeed.py")
    assert plistlib.loads(out.encode())["ProgramArguments"][1] == "/Users/x/a & b/macfeed.py"
    with pytest.raises(ValueError):
        macfeed.render_plist(template, "python3", "/x/macfeed.py")
    with pytest.raises(ValueError):
        macfeed.render_plist(template, "/usr/bin/python3", "/x/new\nline.py")


def test_scripts_are_shellcheck_clean_and_hold_no_secrets():
    scripts = [TOOL / "install.sh", TOOL / "uninstall.sh"]
    for script in scripts:
        text = script.read_text()
        assert "set -eu" in text
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#")).lower()
        for word in ("secret", "token", "password", "read -s", "getpass"):
            assert word not in code
        assert 'echo "$' not in text
    exe = shutil.which("shellcheck")
    if exe is None:
        pytest.skip("shellcheck not installed")
    result = subprocess.run([exe, *map(str, scripts)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


def test_no_em_dashes_in_the_tool():
    for path in (p for p in TOOL.iterdir() if p.is_file()):
        assert "\u2014" not in path.read_text(), path.name


def test_python_39_syntax_only():
    # The Mac's system Python may be 3.9: no match statements, no X | Y at runtime.
    source = (TOOL / "macfeed.py").read_text()
    compile(source, "macfeed.py", "exec", flags=0, dont_inherit=True)
    assert "\nmatch " not in source
    assert "from __future__ import annotations" in source


# ---------------------------------------------------------------- fix round 1


def _reply_with(five_reset, seven_reset="2026-12-05T09:00:00Z"):
    reply = gantry_reply()
    buckets = reply["agents"][0]["buckets"]
    buckets[0]["resetsAt"] = five_reset
    buckets[1]["resetsAt"] = seven_reset
    return reply


def test_null_reset_skips_that_bucket_and_posts_the_sibling():
    doc = macfeed.to_document(_reply_with(None))
    assert [l["id"] for l in doc["claude"]["limits"]] == ["weekly"]


@pytest.mark.parametrize("bad", ["tomorrow", 5, "", "1999-01-01T00:00:00Z", "2101-01-01T00:00:00Z", "2026-12-01T15:30:00"])
def test_malformed_reset_skips_that_bucket_only(bad):
    doc = macfeed.to_document(_reply_with(bad))
    assert [l["id"] for l in doc["claude"]["limits"]] == ["weekly"]


def test_no_bucket_surviving_is_a_failure():
    with pytest.raises(macfeed.DataError):
        macfeed.to_document(_reply_with(None, None))
    with pytest.raises(macfeed.DataError):
        macfeed.to_document(_reply_with("nope", "nope"))


def test_bad_percent_still_fails_the_reply_even_with_a_null_reset_sibling():
    reply = _reply_with(None)
    reply["agents"][0]["buckets"][1]["usedPercent"] = True
    with pytest.raises(macfeed.DataError):
        macfeed.to_document(reply)


def test_null_reset_run_posts_the_good_limit_and_resets_the_count(home):
    http = FakeHttp(gantry=[(200, _reply_with(None))], hub=ok_hub())
    assert macfeed.run_once(deps(home, http)) == "posted"
    assert [l["id"] for l in json.loads(http.posts()[0]["body"])["claude"]["limits"]] == ["weekly"]


def test_huge_percent_is_data_error_not_overflow():
    reply = gantry_reply(five=10 ** 400)
    with pytest.raises(macfeed.DataError):
        macfeed.to_document(reply)


def test_huge_percent_logs_as_unusable(home):
    http = FakeHttp(gantry=[(200, json.dumps(gantry_reply(five=10 ** 400)).encode())], hub=ok_hub())
    macfeed.run_once(deps(home, http))
    assert "gantry data=unusable" in log_text(home) and "OverflowError" not in log_text(home)


# plain http only for the LAN


@pytest.mark.parametrize("url", [
    "http://house.local", "http://House.LOCAL:8080", "http://localhost:7420", "http://myhub", "http://127.0.0.1:7420",
    "http://192.168.1.5", "http://10.0.0.2", "http://172.16.4.4", "http://169.254.1.1", "http://[::1]:7420", "http://[fe80::1]",
    "https://hub.example.com", "https://x.example:8443/",
])
def test_check_url_allows_lan_http_and_any_https(url):
    assert macfeed.check_url(url).startswith(("http://", "https://"))


@pytest.mark.parametrize("url", [
    "http://hub.example.com", "http://8.8.8.8", "http://93.184.216.34:80", "http://[2606:4700::1111]", "http://a.b.c",
])
def test_check_url_refuses_public_http(url):
    with pytest.raises(ValueError):
        macfeed.check_url(url)


def test_config_with_public_http_hub_is_invalid(home):
    app = macfeed.app_dir(home)
    doc = json.loads((app / "config.json").read_text())
    doc["hub_url"] = "http://hub.example.com"
    (app / "config.json").write_text(json.dumps(doc))
    with pytest.raises(macfeed.ConfigError) as err:
        macfeed.load_config(app)
    assert err.value.code == "invalid"


def test_symlink_errno_is_the_platform_constant():
    import errno
    src = (TOOL / "macfeed.py").read_text()
    assert "errno.ELOOP" in src and "== 62" not in src and "== 40" not in src


def test_existing_loose_log_is_tightened(home):
    path = home / "Library" / "Logs" / "snaphouse-mac-feed.log"
    path.write_text("old\n")
    path.chmod(0o644)
    macfeed.run_once(deps(home, FakeHttp(gantry=[(503, b"x")], hub=ok_hub())))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# a peer that drips must not hold a run past the deadline


import socket
import threading
import time


class DripServer:
    """Accepts one connection per request and sends one byte every 0.3 s, forever."""

    def __init__(self, headers_first):
        self.headers_first = headers_first
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        self.sock.settimeout(0.2)
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            threading.Thread(target=self.drip, args=(conn,), daemon=True).start()

    def drip(self, conn):
        try:
            conn.settimeout(1)
            try:
                conn.recv(65536)
            except OSError:
                pass
            if self.headers_first:
                data = b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 400
            else:
                data = b"HTTP/1.1 200 OK\r\nContent-Length: 400\r\n\r\n" + b"b" * 400
                conn.sendall(data[: data.index(b"\r\n\r\n") + 4])
                data = data[data.index(b"\r\n\r\n") + 4:]
            for i in range(len(data)):
                if self.stop.is_set():
                    break
                conn.sendall(data[i:i + 1])
                time.sleep(0.3)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        self.sock.close()


@pytest.mark.parametrize("headers_first", [True, False])
def test_default_http_deadline_holds_against_a_dripping_peer(headers_first):
    server = DripServer(headers_first)
    try:
        start = time.monotonic()
        with pytest.raises(macfeed.TransportError) as err:
            macfeed.default_http("GET", "http://127.0.0.1:%d/x" % server.port, {}, None, 1.0, 100000)
        elapsed = time.monotonic() - start
    finally:
        server.close()
    assert err.value.kind == "timeout"
    assert elapsed < 1.0 + 2.0


def test_default_http_restores_the_signal_handler_and_timer():
    import signal
    before = signal.getsignal(signal.SIGALRM)
    server = DripServer(True)
    try:
        with pytest.raises(macfeed.TransportError):
            macfeed.default_http("GET", "http://127.0.0.1:%d/x" % server.port, {}, None, 0.5, 1000)
    finally:
        server.close()
    assert signal.getsignal(signal.SIGALRM) == before
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_a_whole_run_against_a_dripping_gantry_is_bounded(home, monkeypatch):
    server = DripServer(False)
    try:
        monkeypatch.setattr(macfeed, "TIMEOUT_S", 1)
        app = macfeed.app_dir(home)
        doc = json.loads((app / "config.json").read_text())
        doc["gantry_url"] = "http://127.0.0.1:%d" % server.port
        (app / "config.json").write_text(json.dumps(doc))
        start = time.monotonic()
        assert macfeed.run_once(macfeed.Deps(home=home, now=lambda: NOW)) == "held"
        elapsed = time.monotonic() - start
    finally:
        server.close()
    assert elapsed < 1 + 2
    assert "gantry kind=timeout" in log_text(home)


# python choice for the install


def test_python_problem_refuses_checkout_and_venv(tmp_path):
    checkout = tmp_path / "repo"
    (checkout / ".venv" / "bin").mkdir(parents=True)
    (checkout / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    py_in_repo = checkout / "bin" / "python3"
    assert macfeed.python_problem(str(py_in_repo), checkout, None) == "in-checkout"
    assert macfeed.python_problem(str(checkout / ".venv" / "bin" / "python3"), checkout, None) == "in-checkout"
    outside = tmp_path / "other" / "bin"
    outside.mkdir(parents=True)
    assert macfeed.python_problem(str(outside / "python3"), checkout, str(tmp_path / "other")) == "venv"
    (tmp_path / "other" / "pyvenv.cfg").write_text("x")
    assert macfeed.python_problem(str(outside / "python3"), checkout, None) == "venv"
    assert macfeed.python_problem("python3", checkout, None) == "not-absolute"
    clean = tmp_path / "usr" / "bin"
    clean.mkdir(parents=True)
    assert macfeed.python_problem(str(clean / "python3"), checkout, None) is None


def test_check_python_command_reports_by_exit_code(tmp_path):
    ok = subprocess.run([sys.executable, str(TOOL / "macfeed.py"), "check-python", "/usr/bin/python3", str(tmp_path)], capture_output=True)
    assert ok.returncode in (0, 1)
    bad = subprocess.run([sys.executable, str(TOOL / "macfeed.py"), "check-python", "/usr/bin/python3", "/usr"], capture_output=True)
    assert bad.returncode == 1


def test_install_scripts_follow_the_fix_round_rules():
    install = (TOOL / "install.sh").read_text()
    assert "launchctl print" in install and "sleep 2" in install
    assert "check-python" in install and "/usr/bin/python3" in install
    assert 'script="$appdir/macfeed.py"' in install or "$appdir/macfeed.py" in install
    uninstall = (TOOL / "uninstall.sh").read_text()
    assert 'read -r answer || answer=""' in uninstall


# ---------------------------------------------------------------- Orca first

ORCA_DOC = {"claude": {"limits": [
    {"id": "five_hour", "label": "5 hours", "percent": 33, "resets_at": "2026-12-01T15:30:00Z"},
    {"id": "weekly", "label": "Week", "percent": 13, "resets_at": "2026-12-05T07:00:00Z"},
]}}


def test_fresh_orca_numbers_are_posted_and_gantry_is_not_asked(home):
    http, orca = FakeHttp(gantry=[(200, gantry_reply())], hub=[(200, {})]), FakeOrca(orca_reply())
    assert macfeed.run_once(deps(home, http, orca=orca)) == "posted"
    assert orca.calls == 1
    assert [c for c in http.calls if "/api/actions/" in c["url"]] == []
    assert json.loads(http.posts()[0]["body"]) == ORCA_DOC
    assert "orca ok limits=2" in log_text(home)


def test_orca_parse_ignores_unknown_keys_and_other_providers():
    assert macfeed.orca_document(orca_reply(extra={"another": {"x": 1}}), NOW) == ORCA_DOC


@pytest.mark.parametrize("kwargs,code", [
    ({"status": "error"}, "status"),
    ({"updated": NOW_MS - 16 * 60_000}, "stale"),
    ({"updated": NOW_MS + 10 * 60_000}, "stale"),
    ({"updated": "now"}, "stale"),
    ({"updated": 10**400}, "stale"),
    ({"updated": -(10**400)}, "stale"),
    ({"session": None, "weekly": None}, "empty"),
])
def test_orca_reply_that_is_not_usable_raises_a_code(kwargs, code):
    with pytest.raises(macfeed.OrcaError) as caught:
        macfeed.orca_document(orca_reply(**kwargs), NOW)
    assert caught.value.code == code


def test_orca_updated_a_minute_ahead_still_counts():
    assert macfeed.orca_document(orca_reply(updated=NOW_MS + 60_000), NOW) == ORCA_DOC


@pytest.mark.parametrize("bad", [None, "soon", True, float("inf"), 10**30, 10**400, -(10**400), -5, 4_000_000_000_000_000])
def test_a_bad_reset_drops_that_one_limit_and_its_sibling_posts(bad):
    doc = macfeed.orca_document(orca_reply(session=(33.4, bad)), NOW)
    assert [l["id"] for l in doc["claude"]["limits"]] == ["weekly"]


@pytest.mark.parametrize("reply", [None, [], {}, {"result": {"rateLimits": {}}}, {"result": {"rateLimits": {"claude": 3}}}])
def test_orca_reply_with_the_wrong_shape_is_a_json_problem(reply):
    with pytest.raises(macfeed.OrcaError) as caught:
        macfeed.orca_document(reply, NOW)
    assert caught.value.code == "json"


@pytest.mark.parametrize("orca,code", [
    (FakeOrca(orca_reply(status="error")), "status"),
    (FakeOrca(orca_reply(updated=NOW_MS - 20 * 60_000)), "stale"),
    (FakeOrca(error=macfeed.OrcaError("exit")), "exit"),
    (FakeOrca(error=macfeed.OrcaError("timeout")), "timeout"),
    (FakeOrca(error=macfeed.OrcaError("missing")), "missing"),
    (FakeOrca(b"<<not json"), "json"),
    (FakeOrca(orca_reply(session=None, weekly=None)), "empty"),
])
def test_orca_trouble_falls_back_to_gantry_and_logs_a_code(home, orca, code):
    http = FakeHttp(gantry=[(200, gantry_reply())], hub=[(200, {})])
    assert macfeed.run_once(deps(home, http, orca=orca)) == "posted"
    assert "orca problem=%s" % code in log_text(home)
    assert "gantry status=200 limits=2" in log_text(home)
    assert json.loads(http.posts()[0]["body"])["claude"]["limits"][0]["percent"] == 41


def test_a_run_fails_only_when_both_sources_give_nothing(home):
    http = FakeHttp(gantry=[(503, b"")], hub=[(200, {})])
    assert macfeed.run_once(deps(home, http, orca=FakeOrca(error=macfeed.OrcaError("missing")))) == "held"
    assert http.posts() == []


def test_orca_success_clears_the_failure_count(home):
    http = FakeHttp(gantry=[(503, b"")], hub=[(200, {})])
    gone = FakeOrca(error=macfeed.OrcaError("missing"))
    macfeed.run_once(deps(home, http, orca=gone))
    macfeed.run_once(deps(home, http, orca=gone))
    assert macfeed.run_once(deps(home, http, orca=FakeOrca(orca_reply()))) == "posted"
    assert macfeed.run_once(deps(home, http, orca=gone)) == "held"


def test_orca_text_never_reaches_the_log(home):
    reply = orca_reply()
    reply["result"]["accounts"] = [{"label": "CANARY_ACCOUNT", "email": "canary@example.invalid"}]
    http = FakeHttp(hub=[(200, {})])
    macfeed.run_once(deps(home, http, orca=FakeOrca(reply)))
    macfeed.run_once(deps(home, http, orca=FakeOrca(b"CANARY_ACCOUNT canary@example.invalid")))
    assert "CANARY" not in everything(home) and "canary@" not in everything(home)


class FakeProc:
    """A stand-in for subprocess.Popen: stdout is a byte stream, kill() and wait() are recorded."""

    def __init__(self, data=b"{}", returncode=0, hang=False):
        import io
        import threading

        self._gate = threading.Event()
        self._hang = hang
        self._io = io.BytesIO(data)
        self.returncode = returncode
        self.killed = self.waited = self.read_total = 0
        self.stdout = self

    def read1(self, n=-1):
        if self._hang:
            self._gate.wait(5)
            return b""
        chunk = self._io.read(n if n and n > 0 else 65536)
        self.read_total += len(chunk)
        return chunk

    def close(self):
        pass

    def kill(self):
        self.killed += 1
        self._gate.set()

    def wait(self, timeout=None):
        self.waited += 1
        return self.returncode


def patch_popen(monkeypatch, proc=None, error=None):
    seen = {}

    def fake_popen(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        if error is not None:
            raise error
        return proc

    monkeypatch.setattr(macfeed.subprocess, "Popen", fake_popen)
    return seen


def test_default_runner_calls_the_absolute_binary_without_a_shell(monkeypatch):
    seen = patch_popen(monkeypatch, FakeProc(b'{"ok": true}'))
    assert REAL_DEFAULT_ORCA() == b'{"ok": true}'
    assert seen["argv"] == ["/Applications/Orca.app/Contents/Resources/bin/orca", "account", "list", "--json"]
    assert not seen["kw"].get("shell")
    assert seen["kw"]["stderr"] == subprocess.DEVNULL
    assert seen["kw"]["stdout"] == subprocess.PIPE


@pytest.mark.parametrize("error", [FileNotFoundError(), PermissionError()])
def test_default_runner_missing_binary(monkeypatch, error):
    patch_popen(monkeypatch, error=error)
    with pytest.raises(macfeed.OrcaError) as caught:
        REAL_DEFAULT_ORCA()
    assert caught.value.code == "missing"


def test_default_runner_nonzero_exit(monkeypatch):
    patch_popen(monkeypatch, FakeProc(b"{}", returncode=1))
    with pytest.raises(macfeed.OrcaError) as caught:
        REAL_DEFAULT_ORCA()
    assert caught.value.code == "exit"


def test_default_runner_stops_reading_kills_and_reaps_past_the_cap(monkeypatch):
    proc = FakeProc(b"x" * (10 * macfeed.ORCA_CAP))
    patch_popen(monkeypatch, proc)
    with pytest.raises(macfeed.OrcaError) as caught:
        REAL_DEFAULT_ORCA()
    assert caught.value.code == "toobig"
    assert proc.read_total <= macfeed.ORCA_CAP + 65536
    assert proc.killed >= 1 and proc.waited >= 1


def test_default_runner_exactly_at_the_cap_is_accepted(monkeypatch):
    patch_popen(monkeypatch, FakeProc(b"x" * macfeed.ORCA_CAP))
    assert len(REAL_DEFAULT_ORCA()) == macfeed.ORCA_CAP


def test_default_runner_deadline_kills_and_reaps(monkeypatch):
    proc = FakeProc(hang=True)
    patch_popen(monkeypatch, proc)
    monkeypatch.setattr(macfeed, "TIMEOUT_S", 0.05)
    with pytest.raises(macfeed.OrcaError) as caught:
        REAL_DEFAULT_ORCA()
    assert caught.value.code == "timeout"
    assert proc.killed >= 1 and proc.waited >= 1
