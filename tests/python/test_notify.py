"""Tests for snaphouse.notify, the ntfy client.

A real HTTP server on loopback plays ntfy, so the request shape (path, headers,
body) is what the wire sees. The settings file and the spool are temp files.
No test ever uses a real server name or token.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from snaphouse import notify

TOKEN = "tk_canary_not_a_real_token"


class FakeNtfy:
    """A loopback server that records every POST and answers with a settable status."""

    def __init__(self):
        self.requests: list[dict] = []
        self.status = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length).decode()
                outer.requests.append(
                    {"path": self.path, "headers": dict(self.headers), "body": body}
                )
                self.send_response(outer.status)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def ntfy():
    server = FakeNtfy()
    yield server
    server.stop()


@pytest.fixture
def world(tmp_path, ntfy):
    settings = tmp_path / "local.yml"
    settings.write_text(f'ntfy_url: "{ntfy.url}"\nntfy_token: "{TOKEN}"\n')
    spool = tmp_path / "spool"
    return {"settings": settings, "spool": spool, "ntfy": ntfy, "tmp": tmp_path}


def send(world, *args, **kwargs):
    return notify.send(*args, settings=world["settings"], spool_dir=world["spool"], **kwargs)


def spooled(world):
    if not world["spool"].exists():
        return []
    return sorted(world["spool"].iterdir())


def test_success_posts_to_the_alert_topic_with_token_and_headers(world):
    ok = send(world, "Window failed", "apt broke", priority="high", tags=("warning", "house"))
    assert ok is True
    (req,) = world["ntfy"].requests
    assert req["path"] == "/homelab-alerts"
    assert req["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert req["headers"]["Title"] == "Window failed"
    assert req["headers"]["Priority"] == "high"
    assert req["headers"]["Tags"] == "warning,house"
    assert req["body"] == "apt broke"
    assert spooled(world) == []


def test_log_topic_defaults_and_record_becomes_the_json_body(world):
    record = {"v": 1, "host": "office", "kind": "maint", "ok": True}
    assert send(world, "maint", "ignored", topic="log", priority="min", record=record)
    (req,) = world["ntfy"].requests
    assert req["path"] == "/house-maint"
    assert json.loads(req["body"]) == record
    assert req["headers"]["Priority"] == "min"


def test_topics_come_from_config_when_set(world):
    world["settings"].write_text(
        f'ntfy_url: "{world["ntfy"].url}"\nntfy_token: "{TOKEN}"\n'
        "ntfy_alert_topic: custom-alerts\nntfy_log_topic: custom-log\n"
    )
    assert send(world, "a", "b")
    assert send(world, "c", "d", topic="log")
    assert [r["path"] for r in world["ntfy"].requests] == ["/custom-alerts", "/custom-log"]


def test_a_401_returns_false_spools_and_does_not_leak_the_token(world, capsys):
    world["ntfy"].status = 401
    assert send(world, "t", "m") is False
    assert len(spooled(world)) == 1
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err
    assert TOKEN not in spooled(world)[0].read_text()


def test_a_client_error_other_than_auth_is_dropped_not_spooled(world):
    world["ntfy"].status = 400
    assert send(world, "t", "m") is False
    assert spooled(world) == []


def test_connection_refused_spools_and_never_raises(world):
    world["ntfy"].stop()
    assert send(world, "t", "m") is False
    assert len(spooled(world)) == 1


def test_the_spool_is_flushed_first_and_in_order(world):
    world["ntfy"].status = 503
    send(world, "one", "1")
    send(world, "two", "2")
    assert len(spooled(world)) == 2
    world["ntfy"].requests.clear()
    world["ntfy"].status = 200
    assert send(world, "three", "3") is True
    assert [r["headers"]["Title"] for r in world["ntfy"].requests] == ["one", "two", "three"]
    assert spooled(world) == []


def test_a_failed_flush_keeps_the_rest_and_spools_the_new_message_last(world):
    world["ntfy"].status = 503
    send(world, "one", "1")
    send(world, "two", "2")
    send(world, "three", "3")
    names = [json.loads(p.read_text())["title"] for p in spooled(world)]
    assert names == ["one", "two", "three"]
    # A dead server is tried once per call, not once per spooled message.
    world["ntfy"].requests.clear()
    send(world, "four", "4")
    assert len(world["ntfy"].requests) == 1


def test_the_spool_is_bounded(world):
    world["ntfy"].status = 503
    for i in range(notify.SPOOL_MAX + 5):
        send(world, f"m{i}", "x")
    files = spooled(world)
    assert len(files) == notify.SPOOL_MAX
    assert json.loads(files[0].read_text())["title"] == "m5"


def test_missing_config_is_silent_and_spools_nothing(world, capsys):
    world["settings"].write_text("speakers: {}\n")
    assert send(world, "t", "m") is False
    assert spooled(world) == []
    assert world["ntfy"].requests == []
    assert capsys.readouterr().err == ""


def test_missing_token_alone_is_also_silent(world):
    world["settings"].write_text(f'ntfy_url: "{world["ntfy"].url}"\n')
    assert send(world, "t", "m") is False
    assert spooled(world) == []


def test_a_missing_or_unreadable_settings_file_never_raises(world):
    world["settings"].unlink()
    assert send(world, "t", "m") is False


def test_an_unwritable_spool_never_raises(world):
    world["ntfy"].stop()
    blocker = world["tmp"] / "file"
    blocker.write_text("x")
    assert notify.send("t", "m", settings=world["settings"], spool_dir=blocker / "sub") is False


def test_a_corrupt_spool_file_is_dropped(world):
    world["spool"].mkdir()
    (world["spool"] / "0001.json").write_text("{not json")
    assert send(world, "t", "m") is True
    assert spooled(world) == []


def test_the_url_and_token_are_not_in_the_spool_file(world):
    world["ntfy"].stop()
    send(world, "t", "m")
    text = spooled(world)[0].read_text()
    assert TOKEN not in text and "127.0.0.1" not in text


def test_configured_is_true_only_with_url_and_token(tmp_path):
    from snaphouse import notify

    settings = tmp_path / "local.yml"
    assert notify.configured(settings) is False  # missing file
    settings.write_text("ntfy_url: https://ntfy.invalid\n")
    assert notify.configured(settings) is False  # no token
    settings.write_text("ntfy_url: https://ntfy.invalid\nntfy_token: tk_x\n")
    assert notify.configured(settings) is True
