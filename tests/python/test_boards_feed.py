"""The feed route on the boards service: auth, origin, caps, block, persistence, status.

Values are invented. ``CANARY`` is a made-up secret that must never reach a log record,
a response, the status route or ``board-data.json``.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import stat
import threading
from datetime import timedelta

import pytest

from snaphouse import boards, claudefeed
from test_boards import TZ, Clock, Fetcher, SyncPool, T0, doc, env, tick  # noqa: F401 (fixtures)

CANARY = "c0ffee" + "5" * 58
FEED = {"X-Snaphouse-Origin": "home", "X-Snaphouse-Feed": CANARY}


def limits(five=42, week=7, resets="2026-03-08T18:30:00Z"):
    return {"claude": {"limits": [
        {"id": "five_hour", "label": "5 hours", "percent": five, "resets_at": resets},
        {"id": "weekly", "label": "Week", "percent": week, "resets_at": "2026-03-12T09:00:00-05:00"},
    ]}}


def set_secret(env, secret=CANARY):
    env.state.mkdir(mode=0o700, exist_ok=True)
    path = env.state / claudefeed.SECRET_NAME
    path.write_text(secret)
    os.chmod(path, 0o600)


@pytest.fixture
def make(env):
    """A service on a fake monotonic clock, so the rate limit is deterministic."""
    tick_clock = [1000.0]

    def build():
        return boards.BoardsService(state_dir=env.state, public_dir=env.public, homebody_path=env.home,
                                    fetcher=env.fetcher, now=env.clock, tz=TZ, pool=SyncPool(),
                                    feed_clock=lambda: tick_clock[0])

    env.mono = tick_clock
    env.build = build
    return env


def post(app, body, headers=None, origin="home"):
    h = {"X-Snaphouse-Feed": CANARY}
    if origin is not None:
        h["X-Snaphouse-Origin"] = origin
    h.update(headers or {})
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return app.handle("POST", "/api/boards/feed", h, raw)


def claude(env):
    return doc(env)["blocks"]["claude"]


# --------------------------------------------------------------------------- #
# auth
# --------------------------------------------------------------------------- #


def test_no_secret_file_is_a_404_not_a_default(make):
    app = boards.BoardsApp(make.build())
    for secret in (CANARY, "", "feed", "default"):
        status, payload = post(app, limits(), {"X-Snaphouse-Feed": secret})
        assert status == 404 and "not set up" in payload["error"]


def test_missing_and_wrong_secrets_get_the_same_403(make):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    missing = app.handle("POST", "/api/boards/feed", {"X-Snaphouse-Origin": "home"}, json.dumps(limits()).encode())
    wrong = post(app, limits(), {"X-Snaphouse-Feed": "0" * 64})
    assert missing == wrong and missing[0] == 403
    assert CANARY not in json.dumps(missing)
    make.svc = None


def test_the_right_secret_is_accepted_and_the_check_is_constant_time(make, monkeypatch):
    set_secret(make)
    calls = []
    real = claudefeed.hmac.compare_digest
    monkeypatch.setattr(claudefeed.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    app = boards.BoardsApp(make.build())
    assert post(app, limits())[0] == 200
    assert calls


def test_a_rotated_secret_takes_effect_without_a_restart(make):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    assert post(app, limits())[0] == 200
    set_secret(make, "ab" * 32)
    assert post(app, limits())[0] == 403
    assert post(app, limits(), {"X-Snaphouse-Feed": "ab" * 32})[0] == 200


def test_five_wrong_secrets_in_a_minute_give_429_even_to_the_right_one_until_the_minute_ends(make):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    for _ in range(5):
        assert post(app, limits(), {"X-Snaphouse-Feed": "bad"})[0] == 403
    status, payload = post(app, limits())
    assert status == 429 and CANARY not in json.dumps(payload)
    make.mono[0] += 61
    assert post(app, limits())[0] == 200


def test_a_bad_body_with_the_right_secret_does_not_count_toward_the_limit(make):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    for _ in range(8):
        assert post(app, b"not json")[0] == 400
    assert post(app, limits())[0] == 200


@pytest.mark.parametrize("origin", [None, "tunnel", "", "HOMEY", "home2"])
def test_the_tunnel_and_a_missing_origin_are_refused_before_the_secret_is_looked_at(make, origin):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    status, payload = post(app, limits(), origin=origin)
    assert status == 403 and "home Wi-Fi" in payload["error"]
    status, _ = app.handle("GET", "/api/boards/feed/status", {"X-Snaphouse-Origin": origin or ""}, None)
    assert status == 403
    assert not (make.state / claudefeed.STORE_NAME).exists()
    # Tunnel tries are not counted as wrong secrets.
    for _ in range(6):
        post(app, limits(), {"X-Snaphouse-Feed": "bad"}, origin=origin)
    assert post(app, limits())[0] == 200


def test_only_post_reaches_the_feed_and_only_get_reaches_status(make):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    assert app.handle("GET", "/api/boards/feed", FEED, None)[0] == 405
    assert app.handle("POST", "/api/boards/feed/status", FEED, b"{}")[0] == 405


# --------------------------------------------------------------------------- #
# the block
# --------------------------------------------------------------------------- #


def test_an_accepted_post_fills_the_claude_block(make):
    set_secret(make)
    svc = make.build()
    status, payload = post(boards.BoardsApp(svc), limits(five=42.6))
    assert status == 200 and payload == {"ok": True}
    svc.tick()
    assert claude(make) == {
        "as_of": "2026-03-08T14:00:00Z", "stale_after_s": 600,
        "data": {"limits": [
            {"id": "five_hour", "label": "5 hours", "percent": 43, "resets_at": "2026-03-08T18:30:00Z"},
            {"id": "weekly", "label": "Week", "percent": 7, "resets_at": "2026-03-12T14:00:00Z"},
        ]},
    }


def test_no_post_yet_means_a_null_block_with_the_600_second_staleness(make):
    svc = make.build()
    svc.tick()
    assert claude(make) == {"as_of": None, "stale_after_s": 600, "data": None}


def test_a_bad_body_stores_nothing_and_leaves_the_block_alone(make):
    set_secret(make)
    svc = make.build()
    app = boards.BoardsApp(svc)
    post(app, limits(five=10))
    svc.tick()
    before = (make.public / "board-data.json").read_text()
    stored = (make.state / claudefeed.STORE_NAME).read_text()
    for bad in (b"junk", {"claude": {"limits": []}}, {**limits(), "extra": 1}, limits(five=101)):
        status, payload = post(app, bad)
        assert status == 400 and payload == {"error": claudefeed.BAD_BODY}
    svc.tick()
    assert (make.public / "board-data.json").read_text() == before
    assert (make.state / claudefeed.STORE_NAME).read_text() == stored


def test_null_clears_the_block_and_keeps_the_post_time(make):
    set_secret(make)
    svc = make.build()
    app = boards.BoardsApp(svc)
    post(app, limits())
    svc.tick()
    make.clock.advance(seconds=30)
    assert post(app, {"claude": None})[0] == 200
    svc.tick()
    assert claude(make) == {"as_of": "2026-03-08T14:00:30Z", "stale_after_s": 600, "data": None}
    status, body = app.handle("GET", "/api/boards/feed/status", FEED, None)
    assert body["last_post_age_s"] == 0


def test_identical_posts_do_not_republish_but_a_changed_value_does(make):
    set_secret(make)
    svc = make.build()
    app = boards.BoardsApp(svc)
    post(app, limits(five=42))
    svc.tick()
    first = (make.public / "board-data.json").read_text()
    for _ in range(3):
        make.clock.advance(seconds=10)
        post(app, limits(five=42.2, resets="2026-03-08T18:30:40Z"))  # same shown values
        svc.tick()
    assert claude(make)["as_of"] == "2026-03-08T14:00:00Z"
    assert (make.public / "board-data.json").read_text() == first
    make.clock.advance(seconds=10)
    post(app, limits(five=43))
    svc.tick()
    assert claude(make)["data"]["limits"][0]["percent"] == 43
    assert claude(make)["as_of"] == "2026-03-08T14:00:40Z"


def test_a_steady_feed_moves_as_of_on_each_minute_so_it_never_goes_stale(make):
    set_secret(make)
    svc = make.build()
    app = boards.BoardsApp(svc)
    for _ in range(12):
        post(app, limits())
        svc.tick()
        make.clock.advance(seconds=120)
    assert claude(make)["as_of"] == "2026-03-08T14:22:00Z"


def test_the_block_goes_stale_by_age_when_the_feed_stops(make):
    set_secret(make)
    svc = make.build()
    post(boards.BoardsApp(svc), limits())
    svc.tick()
    make.clock.advance(minutes=30)
    svc.tick()
    block = claude(make)
    assert block["as_of"] == "2026-03-08T14:00:00Z" and block["stale_after_s"] == 600
    assert block["data"] is not None  # the frame decides staleness from as_of


def test_a_restart_keeps_the_last_document_and_its_as_of(make):
    set_secret(make)
    svc = make.build()
    post(boards.BoardsApp(svc), limits(five=61))
    svc.tick()
    make.clock.advance(minutes=20)
    again = make.build()
    again.tick()
    block = claude(make)
    assert block["as_of"] == "2026-03-08T14:00:00Z" and block["data"]["limits"][0]["percent"] == 61
    assert stat.S_IMODE((make.state / claudefeed.STORE_NAME).stat().st_mode) == 0o600


@pytest.mark.parametrize("text", ["", "junk", '{"version": 1, "as_of": "2026-03-08T14:00:00Z", "limits": [{"id": "x"}]}'])
def test_a_bad_store_file_is_no_data(make, text):
    make.state.mkdir(mode=0o700, exist_ok=True)
    (make.state / claudefeed.STORE_NAME).write_text(text)
    make.build().tick()
    assert claude(make) == {"as_of": None, "stale_after_s": 600, "data": None}


def test_a_failed_save_is_a_500_and_changes_nothing(make, monkeypatch):
    set_secret(make)
    svc = make.build()
    app = boards.BoardsApp(svc)
    post(app, limits(five=10))
    monkeypatch.setattr(claudefeed, "save_store", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    assert post(app, limits(five=90))[0] == 500
    svc.tick()
    assert claude(make)["data"]["limits"][0]["percent"] == 10


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #


def test_status_reports_configured_and_the_age_of_the_last_post(make):
    app = boards.BoardsApp(make.build())
    assert app.handle("GET", "/api/boards/feed/status", FEED, None) == (200, {"configured": False, "last_post_age_s": None})
    set_secret(make)
    assert app.handle("GET", "/api/boards/feed/status", FEED, None) == (200, {"configured": True, "last_post_age_s": None})
    post(app, limits(five=77))
    make.clock.advance(seconds=125)
    status, body = app.handle("GET", "/api/boards/feed/status", FEED, None)
    assert body == {"configured": True, "last_post_age_s": 125}
    assert CANARY not in json.dumps(body) and "77" not in json.dumps(body)


def test_status_does_not_need_the_secret_header_but_needs_home(make):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    assert app.handle("GET", "/api/boards/feed/status", {"X-Snaphouse-Origin": "home"}, None)[0] == 200


# --------------------------------------------------------------------------- #
# logs
# --------------------------------------------------------------------------- #


def test_logs_carry_no_secret_no_values_and_no_times(make, caplog):
    caplog.set_level(logging.DEBUG)
    set_secret(make)
    svc = make.build()
    app = boards.BoardsApp(svc)
    post(app, limits(five=73.25, resets="2026-03-08T18:31:00Z"))
    post(app, limits(), {"X-Snaphouse-Feed": "bad" + CANARY[3:]})
    post(app, b"junk")
    svc.tick()
    assert "feed post accepted" in caplog.text
    for forbidden in (CANARY, CANARY[3:], "73", "18:31", "2026-03-12"):
        assert forbidden not in caplog.text
    assert CANARY not in (make.public / "board-data.json").read_text()
    assert CANARY not in (make.state / claudefeed.STORE_NAME).read_text()


# --------------------------------------------------------------------------- #
# the HTTP layer: body cap, length, deadline
# --------------------------------------------------------------------------- #


@pytest.fixture
def server(make):
    set_secret(make)
    httpd = boards.make_server(boards.BoardsApp(make.build()), "127.0.0.1", 0)
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.02), daemon=True)
    thread.start()
    port = httpd.server_address[1]

    def raw(request: bytes, wait=5):
        with socket.create_connection(("127.0.0.1", port), timeout=wait) as sock:
            sock.sendall(request)
            data = b""
            try:
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except (socket.timeout, ConnectionResetError):
                pass
        head, _, body = data.partition(b"\r\n\r\n")
        return int(head.split()[1]), (json.loads(body) if body else None)

    yield type("Srv", (), {"raw": staticmethod(raw), "port": port})
    httpd.shutdown()
    httpd.server_close()


def request(body: bytes, length="auto", extra=""):
    cl = f"Content-Length: {len(body)}\r\n" if length == "auto" else (f"Content-Length: {length}\r\n" if length else "")
    return (f"POST /api/boards/feed HTTP/1.1\r\nHost: x\r\nX-Snaphouse-Origin: home\r\nX-Snaphouse-Feed: {CANARY}\r\n"
            f"Connection: close\r\n{cl}{extra}\r\n").encode() + body


def test_a_good_post_over_http(server):
    status, payload = server.raw(request(json.dumps(limits()).encode()))
    assert (status, payload) == (200, {"ok": True})


def test_a_body_over_4kb_is_413(server):
    big = json.dumps({"claude": None, "pad": "x" * 5000}).encode()
    status, payload = server.raw(request(big))
    assert status == 413 and CANARY not in json.dumps(payload)
    just = b'{"claude": null}' + b" " * (claudefeed.MAX_BODY_BYTES - 16)
    assert server.raw(request(just))[0] == 200


def test_a_missing_content_length_is_411(server):
    assert server.raw(request(b'{"claude": null}', length=None))[0] == 411


def test_a_bad_content_length_is_400(server):
    assert server.raw(request(b"{}", length="abc"))[0] == 400
    assert server.raw(request(b"{}", length="-5"))[0] == 400


def test_a_short_body_is_a_400_or_408_not_a_hang(server, monkeypatch):
    monkeypatch.setattr(boards, "FEED_READ_DEADLINE_S", 0.5)
    status, _ = server.raw(request(b'{"claude"', length=500), wait=5)
    assert status in (400, 408)


def test_a_stalled_body_hits_the_read_deadline(server, monkeypatch):
    monkeypatch.setattr(boards, "FEED_READ_DEADLINE_S", 0.3)
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
        sock.sendall(request(b"{", length=100))
        data = sock.recv(4096)
    assert data.split()[1] == b"408"


def test_the_tunnel_gets_403_over_http_without_a_body_read(server):
    req = request(b"{}").replace(b"X-Snaphouse-Origin: home", b"X-Snaphouse-Origin: tunnel")
    assert server.raw(req)[0] == 403


# --------------------------------------------------------------------------- #
# review fixes (round 1)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("when", ["9999-12-31T23:59:00-23:59", "0001-01-01T00:00:00+01:00"])
def test_an_extreme_reset_is_a_400_and_never_freezes_the_document(make, when):
    set_secret(make)
    svc = make.build()
    app = boards.BoardsApp(svc)
    status, payload = post(app, limits(resets=when))
    assert status == 400 and payload == {"error": claudefeed.BAD_BODY}
    assert not (make.state / claudefeed.STORE_NAME).exists()
    svc.tick()
    assert claude(make)["data"] is None


def test_a_bad_stored_reset_reads_as_null_and_a_tick_never_raises(make):
    make.state.mkdir(mode=0o700, exist_ok=True)
    bad = {"version": 1, "as_of": "2026-03-08T14:00:00Z", "limits": [
        {"id": "five_hour", "label": "5 hours", "percent": 1, "resets_at": "9999-12-31T23:59:00-23:59"}]}
    (make.state / claudefeed.STORE_NAME).write_text(json.dumps(bad))
    svc = make.build()
    svc.tick()
    assert claude(make) == {"as_of": None, "stale_after_s": 600, "data": None}


def test_a_failing_claude_block_blanks_only_itself(make, monkeypatch):
    set_secret(make)
    svc = make.build()
    post(boards.BoardsApp(svc), limits())
    monkeypatch.setattr(claudefeed, "shown", lambda limits: (_ for _ in ()).throw(OverflowError("boom")))
    svc.tick()  # must not raise
    blocks = doc(make)["blocks"]
    assert blocks["claude"]["data"] is None
    assert "calendar" in blocks and blocks["indoor"]["stale_after_s"] == 600


def test_headerless_posts_are_the_same_403_and_never_count_toward_the_lockout(make):
    set_secret(make)
    app = boards.BoardsApp(make.build())
    no_header = {"X-Snaphouse-Origin": "home"}
    wrong = post(app, limits(), {"X-Snaphouse-Feed": "0" * 64})
    for hdr in (no_header, {**no_header, "X-Snaphouse-Feed": ""}):
        for _ in range(10):
            assert app.handle("POST", "/api/boards/feed", hdr, json.dumps(limits()).encode()) == wrong
    assert post(app, limits())[0] == 200


def test_a_non_ascii_digit_content_length_is_a_400(server):
    req = request(b"{}", length="\u00b2").replace("\u00b2".encode(), b"\xb2")
    status, _ = server.raw(req)
    assert status == 400


def test_a_signed_in_member_may_read_the_feed_status(make):
    app = boards.BoardsApp(make.build())
    status, _ = app.handle("GET", "/api/boards/feed/status", {"X-Snaphouse-Origin": "member"}, None)
    assert status != 403
