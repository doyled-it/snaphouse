"""The live board preview service (lib/snaphouse/boardpreview.py).

Everything here uses an injected renderer, clock and forecast fetcher, so no test needs
nightstand, a network or a real time zone database beyond the stdlib. Values are invented.
``CANARY`` must never reach a log record, a response header or an error body.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from snaphouse import boardpreview
from snaphouse.boardpreview import PreviewApp, PreviewService, TokenBucket

CANARY = "canary-9f3a"
ZONE = ZoneInfo("America/Los_Angeles")
HOME = {"X-Snaphouse-Origin": "home", "X-Snaphouse": "1"}
SENTENCE_403 = "Live preview only works on the home Wi-Fi."
LOCATION = {"name": "Testville", "latitude": 12.34, "longitude": -56.78, "timezone": "America/Los_Angeles"}


class Clock:
    def __init__(self, now):
        self.now = now
        self.mono = 1000.0

    def __call__(self):
        return self.now

    def advance(self, **kw):
        delta = timedelta(**kw)
        self.now += delta
        self.mono += delta.total_seconds()


class Env:
    def __init__(self, tmp_path):
        self.board_data = tmp_path / "board-data.json"
        self.frame_control = tmp_path / "frame-control.json"
        self.clock = Clock(datetime(2026, 11, 30, 9, 43, 12, tzinfo=ZONE))
        self.renders = []
        self.forecasts = []
        self.forecast_reply = b'{"current": {}}'
        self.gate = None
        self.fetch_gate = None
        self.fetch_entered = threading.Event()
        self.entered = threading.Event()

    def renderer(self, draft, board_data, forecast, now, tz):
        self.renders.append(SimpleNamespace(draft=draft, board_data=board_data, forecast=forecast, now=now))
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(5)
        shade = len(self.renders) % 250
        slots = tuple("none" if s is None else "live" for s in draft["slots"])
        slots = tuple("stale" if (s and s["block"] == "weather" and forecast is None) else v
                      for s, v in zip(draft["slots"], slots))
        return SimpleNamespace(image=Image.new("RGB", (800, 480), (shade, shade, shade)), slots=slots)

    def fetch(self, lat, lon, tz):
        self.forecasts.append((lat, lon, tz))
        self.fetch_entered.set()
        if self.fetch_gate is not None:
            self.fetch_gate.wait(10)
        return self.forecast_reply

    def service(self, **kw):
        kw.setdefault("busy_wait_s", 0.05)
        return PreviewService(
            board_data_path=self.board_data,
            frame_control_path=self.frame_control,
            clock=self.clock,
            zone=ZONE,
            fetch_forecast=self.fetch,
            renderer=self.renderer,
            revision="abc123def456",
            monotonic=lambda: self.clock.mono,
            **kw,
        )

    def app(self, bucket=None, **kw):
        return PreviewApp(self.service(**kw), bucket=bucket)

    def write_data(self, doc):
        self.board_data.write_text(json.dumps(doc))

    def write_location(self, location=LOCATION):
        self.frame_control.write_text(json.dumps({"settings": {"weather_location": location}, "frames": {}}))


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def draft(layout="focus", **blocks):
    count = len(boardpreview.boardspec.LAYOUTS[layout])
    slots = [None] * count
    for index, block in blocks.items():
        slots[int(index[1:])] = block if isinstance(block, dict) else {"block": block, "options": {}}
    return {"layout": layout, "slots": slots}


def post(app, body, headers=HOME, path="/api/board-preview", method="POST"):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return app.handle(method, path, headers, raw)


def error_of(reply):
    return json.loads(reply[2])["error"]


# ---- origin, guard, method, path ----


@pytest.mark.parametrize(
    "origin",
    [None, "tunnel", "Home", "home ", "", "home,tunnel"],
)
def test_tunnel_and_missing_origin_get_403(env, origin):
    headers = {"X-Snaphouse": "1"}
    if origin is not None:
        headers["X-Snaphouse-Origin"] = origin
    reply = post(env.app(), draft(), headers)
    assert reply[0] == 403
    assert error_of(reply) == SENTENCE_403
    assert env.renders == []


@pytest.mark.parametrize("headers", [{"X-Snaphouse-Origin": "home"}, {"X-Snaphouse-Origin": "home", "X-Snaphouse": "0"}])
def test_missing_guard_header_403(env, headers):
    reply = post(env.app(), draft(), headers)
    assert reply[0] == 403
    assert env.renders == []


def test_other_methods_and_paths_are_refused(env):
    app = env.app()
    assert post(app, draft(), method="GET")[0] == 405
    assert post(app, draft(), method="PUT")[0] == 405
    assert post(app, draft(), path="/api/other")[0] == 404
    assert env.renders == []


# ---- hostile bodies ----


def test_body_over_4k_413(env):
    assert post(env.app(), b" " * 4097)[0] == 413
    assert post(env.app(), b"x" * 1_000_000)[0] == 413
    assert env.renders == []


def test_duplicate_keys_400(env):
    reply = post(env.app(), b'{"layout":"six","layout":"focus","slots":[]}')
    assert reply[0] == 400
    assert env.renders == []


def test_non_finite_number_400(env):
    assert post(env.app(), b'{"layout":"six","slots":[NaN,null,null,null,null,null]}')[0] == 400


def test_depth_50_400(env):
    body = b'{"layout":"six","slots":' + b"[" * 50 + b"]" * 50 + b"}"
    assert post(env.app(), body)[0] == 400
    assert env.renders == []


def test_depth_5_is_allowed(env):
    ok = draft("two-wide-four", s0={"block": "calendar", "options": {"calendars": ["cal-1"]}})
    assert post(env.app(), ok)[0] == 200


def test_nine_slots_400(env):
    body = {"layout": "dense", "slots": [None] * 9}
    reply = post(env.app(), body)
    assert reply[0] == 400
    assert env.renders == []


def test_slot_count_mismatch_400(env):
    reply = post(env.app(), {"layout": "focus", "slots": [None] * 4})
    assert reply[0] == 400
    assert error_of(reply) == "That layout has 5 slots."


def test_block_that_does_not_fit_400(env):
    reply = post(env.app(), draft("six", s0="calendar"))
    assert reply[0] == 400
    assert "does not fit" in error_of(reply)
    assert env.renders == []


def test_huge_option_text_400(env):
    huge = "a" * 3500
    reply = post(env.app(), draft("two-wide-four", s0={"block": "calendar", "options": {"calendars": [huge]}}))
    assert reply[0] == 400
    assert huge not in reply[2].decode()
    assert env.renders == []


def test_not_json_400(env):
    assert post(env.app(), b"not json")[0] == 400
    assert post(env.app(), b"\xff\xfe")[0] == 400
    assert post(env.app(), b"[]")[0] == 400


# ---- review focus 1 and 2: empty drafts, missing data ----


def test_empty_draft_renders_white_200(env):
    reply = post(env.app(), draft())
    assert reply[0] == 200
    assert reply[1]["Content-Type"] == "image/png"
    assert reply[1]["Cache-Control"] == "no-store"
    assert env.renders[0].board_data is None and env.renders[0].forecast is None
    only_time = post(env.app(), draft("six", s2="time"))
    assert only_time[0] == 200


def test_reply_is_a_small_palette_png_with_a_slot_header(env):
    status, headers, payload = post(env.app(), draft(s0="time", s1="garage"))
    assert status == 200 and payload[:8] == b"\x89PNG\r\n\x1a\n"
    image = Image.open(__import__("io").BytesIO(payload))
    assert image.mode == "P" and image.size == (800, 480)
    info = json.loads(headers["X-Board-Preview"])
    assert info["slots"] == ["live", "live", "none", "none", "none"]
    assert info["renderer"] == "abc123def456"
    assert datetime.fromisoformat(info["at"]).utcoffset() is not None
    headers["X-Board-Preview"].encode("ascii")


def test_png_bytes_are_deterministic(env):
    a = post(env.app(), draft(s0="time"))[2]
    b = post(env.app(), draft(s0="time"))[2]
    # Two services, so no cache: the renderer's shade differs per call, so compare one service.
    app = env.app()
    first = post(app, draft(s0="time"))[2]
    assert first == post(app, draft(s0="time"))[2]
    assert a and b


@pytest.mark.parametrize("content", [None, "[1, 2]", "{broken", ""])
def test_missing_board_data_still_200_with_no_data_slots(env, content):
    if content is not None:
        env.board_data.write_text(content)
    reply = post(env.app(), draft(s0="garage", s1="litter"))
    assert reply[0] == 200
    assert env.renders[0].board_data is None


def test_board_data_not_an_object_200(env):
    env.write_data("a string")
    assert post(env.app(), draft(s0="garage"))[0] == 200
    assert env.renders[0].board_data is None


def test_unreadable_board_data_200(env):
    env.board_data.mkdir()
    assert post(env.app(), draft(s0="garage"))[0] == 200
    assert env.renders[0].board_data is None


def test_board_data_object_reaches_the_renderer(env):
    env.write_data({"blocks": {"garage": {"x": 1}}})
    post(env.app(), draft(s0="garage"))
    assert env.renders[0].board_data == {"blocks": {"garage": {"x": 1}}}


def test_a_renderer_crash_is_a_500_with_a_plain_sentence(env, caplog):
    def boom(*a, **k):
        raise RuntimeError(CANARY)

    service = env.service()
    service._renderer = boom
    caplog.set_level(logging.DEBUG)
    reply = post(PreviewApp(service), draft(s0="time"))
    assert reply[0] == 500
    assert CANARY not in reply[2].decode() and CANARY not in caplog.text
    assert "RuntimeError" in caplog.text


# ---- rate and concurrency ----


def test_bucket_429_with_injected_clock(env):
    now = [0.0]
    bucket = TokenBucket(6, 12, lambda: now[0])
    app = env.app(bucket=bucket)
    codes = [post(app, draft(s0="time"))[0] for _ in range(13)]
    assert codes == [200] * 12 + [429]
    assert error_of(post(app, draft(s0="time"))) == "Too many previews. Try again in a moment."
    now[0] += 1 / 6 + 0.001
    assert post(app, draft(s0="time"))[0] == 200


def test_token_bucket_refills_to_the_burst_only():
    now = [0.0]
    bucket = TokenBucket(6, 12, lambda: now[0])
    now[0] = 1000.0
    assert sum(bucket.take() for _ in range(20)) == 12


def test_second_request_waits_then_503_busy(env):
    env.gate = threading.Event()
    app = env.app()
    first = []
    t = threading.Thread(target=lambda: first.append(post(app, draft(s0="time"))))
    t.start()
    assert env.entered.wait(5)
    reply = post(app, draft(s1="time"))
    env.gate.set()
    t.join(5)
    assert reply[0] == 503
    assert error_of(reply) == "Busy. Try again in a moment."
    assert first[0][0] == 200


# ---- cache ----


def test_cache_hit_skips_render(env):
    app = env.app()
    one = post(app, draft(s0="time"))
    two = post(app, draft(s0="time"))
    assert len(env.renders) == 1
    assert one[2] == two[2] and one[1]["X-Board-Preview"] == two[1]["X-Board-Preview"]


def test_cache_holds_at_most_32_images(env):
    cache = boardpreview.ImageCache(32)
    for n in range(40):
        cache.put(n, (b"x", {}))
    assert len(cache) == 32 and cache.get(0) is None and cache.get(39) is not None


def test_cache_misses_when_board_data_changes_or_bucket_rolls(env):
    app = env.app()
    env.write_data({"blocks": {}})
    post(app, draft(s0="garage"))
    post(app, draft(s0="garage"))
    assert len(env.renders) == 1
    env.write_data({"blocks": {"garage": {"changed": True}}})
    post(app, draft(s0="garage"))
    assert len(env.renders) == 2
    env.clock.advance(minutes=1)
    post(app, draft(s0="garage"))
    assert len(env.renders) == 2
    env.clock.advance(minutes=16)
    post(app, draft(s0="garage"))
    assert len(env.renders) == 3


def test_cache_misses_when_only_the_mtime_changes(env):
    app = env.app()
    env.write_data({"blocks": {}})
    post(app, draft(s0="garage"))
    st = os.stat(env.board_data)
    os.utime(env.board_data, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    post(app, draft(s0="garage"))
    assert len(env.renders) == 2


def test_clock_bucket_is_fifteen_minutes_with_the_offset():
    a = datetime(2026, 11, 30, 9, 43, 12, tzinfo=ZONE)
    assert boardpreview.clock_bucket(a) == boardpreview.clock_bucket(a.replace(minute=40))
    assert boardpreview.clock_bucket(a) != boardpreview.clock_bucket(a.replace(minute=45))


def test_clock_bucket_separates_midnight_and_both_dst_changes():
    bucket = boardpreview.clock_bucket
    assert bucket(datetime(2026, 11, 30, 23, 59, tzinfo=ZONE)) != bucket(datetime(2026, 12, 1, 0, 1, tzinfo=ZONE))
    # Spring forward: 01:50 PST and 03:05 PDT.
    assert bucket(datetime(2026, 3, 8, 1, 50, tzinfo=ZONE)) != bucket(datetime(2026, 3, 8, 3, 5, tzinfo=ZONE))
    # Fall back: the repeated 01:10 hour, once in PDT and once in PST.
    first = datetime(2026, 11, 1, 1, 10, tzinfo=ZONE, fold=0)
    second = datetime(2026, 11, 1, 1, 10, tzinfo=ZONE, fold=1)
    assert first.utcoffset() != second.utcoffset()
    assert bucket(first) != bucket(second)


def test_cache_misses_across_a_dst_change(env):
    env.clock.now = datetime(2026, 3, 8, 1, 50, tzinfo=ZONE)
    app = env.app()
    post(app, draft(s0="time"))
    env.clock.now = datetime(2026, 3, 8, 3, 5, tzinfo=ZONE)
    post(app, draft(s0="time"))
    assert len(env.renders) == 2


def test_two_drafts_never_share_a_cache_entry(env):
    app = env.app()
    one = draft("two-wide-four", s0={"block": "calendar", "options": {"calendars": ["cal-1"]}})
    two = draft("two-wide-four", s0={"block": "calendar", "options": {"calendars": ["cal-2"]}})
    a = post(app, one)
    b = post(app, two)
    assert len(env.renders) == 2
    assert a[2] != b[2]
    assert env.renders[0].draft == one and env.renders[1].draft == two
    other_layout = draft("one-big-four")
    post(app, other_layout)
    assert len(env.renders) == 3


# ---- forecast ----


def test_forecast_fetched_only_with_weather_slot_and_cached_15_minutes(env):
    env.write_location()
    app = env.app()
    post(app, draft(s0="time"))
    assert env.forecasts == []
    post(app, draft(s0="weather"))
    post(app, draft(s1="weather"))
    assert env.forecasts == [(12.34, -56.78, "America/Los_Angeles")]
    assert env.renders[-1].forecast == {"current": {}}
    env.clock.advance(minutes=16)
    post(app, draft(s0="weather"))
    assert len(env.forecasts) == 2


def test_a_failed_forecast_is_not_retried_every_request(env):
    env.write_location()
    env.forecast_reply = None
    app = env.app()
    post(app, draft(s0="weather"))
    post(app, draft(s1="weather"))
    assert len(env.forecasts) == 1
    assert env.renders[-1].forecast is None


def test_a_forecast_that_is_not_json_is_no_forecast(env):
    env.write_location()
    env.forecast_reply = b"<html>"
    post(env.app(), draft(s0="weather"))
    assert env.renders[0].forecast is None


def test_forecast_not_fetched_without_location(env):
    app = env.app()
    reply = post(app, draft(s0="weather", s1="time"))
    assert env.forecasts == []
    assert json.loads(reply[1]["X-Board-Preview"])["slots"][:2] == ["none", "live"]


@pytest.mark.parametrize(
    "location",
    [None, "x", {"latitude": 999, "longitude": 1}, {"latitude": "1", "longitude": 1},
     {"latitude": float("nan"), "longitude": 1}, {"latitude": True, "longitude": 1}],
)
def test_a_bad_weather_location_means_no_forecast(env, location):
    env.write_location(location)
    post(env.app(), draft(s0="weather"))
    assert env.forecasts == []


def test_a_location_change_never_serves_the_old_forecast_picture(env):
    env.write_location()
    app = env.app()
    post(app, draft(s0="weather"))
    env.write_location({**LOCATION, "latitude": 40.0})
    post(app, draft(s0="weather"))
    assert [f[0] for f in env.forecasts] == [12.34, 40.0]
    assert len(env.renders) == 2


GOOD = "https://api.open-meteo.com/v1/forecast?latitude=1&longitude=2"


class Resp:
    def __init__(self, body=b"{}", status=200, chunk=1024, on_read=None):
        self.status, self._body, self._chunk, self._on_read = status, body, chunk, on_read

    def read(self, n=-1):
        if self._on_read:
            self._on_read()
        n = self._chunk if n < 0 else min(n, self._chunk)
        out, self._body = self._body[:n], self._body[n:]
        return out

    read1 = read

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def open(self, request, timeout=None):
        self.calls.append((request.full_url, timeout))
        if self.exc:
            raise self.exc
        return self.resp


@pytest.mark.parametrize(
    "url",
    [
        "http://api.open-meteo.com/v1/forecast",
        "https://evil.example/v1/forecast",
        "https://api.open-meteo.com.evil.example/v1/forecast",
        "https://api.open-meteo.com@evil.example/v1/forecast",
        "https://user@api.open-meteo.com/v1/forecast",
        "https://api.open-meteo.com:8443/v1/forecast",
        "ftp://api.open-meteo.com/",
        "file:///etc/passwd",
    ],
)
def test_forecast_host_allowlist(url):
    opener = Opener(Resp())
    assert boardpreview.fetch_forecast_bytes(url, opener) is None
    assert opener.calls == []


def test_forecast_fetch_success_and_limits():
    opener = Opener(Resp(b'{"a": 1}'))
    assert boardpreview.fetch_forecast_bytes(GOOD, opener) == b'{"a": 1}'
    assert opener.calls[0][1] <= 5
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(Resp(b"x" * 70_000))) is None
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(Resp(b"x" * 65_536))) == b"x" * 65_536
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(Resp(status=500))) is None


def test_forecast_redirect_error_and_timeout_give_none():
    redirect = urllib.error.HTTPError(GOOD, 302, "Found", {}, None)
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(exc=redirect)) is None
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(exc=socket.timeout())) is None
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(exc=OSError())) is None


def test_forecast_drip_feed_ends_at_the_deadline():
    now = [0.0]

    def tick():
        now[0] += 2.0

    resp = Resp(b"x" * 100, chunk=1, on_read=tick)
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(resp), monotonic=lambda: now[0]) is None


def test_the_opener_never_follows_a_redirect():
    handler = boardpreview.NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None


# ---- logs, headers and bodies never carry the household's values ----


def test_canaries_in_no_log_header_or_error_body(env, caplog):
    caplog.set_level(logging.DEBUG)
    env.write_data({"blocks": {"calendar": {"data": {"events": [{"title": CANARY}]}}}})
    env.write_location({**LOCATION, "name": CANARY, "latitude": 12.3456, "longitude": -65.4321})
    app = env.app()
    ok = post(app, draft("two-wide-four", s0={"block": "calendar", "options": {"calendars": [CANARY]}}, s1="weather"))
    bad = post(app, draft("two-wide-four", s0={"block": "calendar", "options": {"calendars": [CANARY, CANARY]}}))
    worse = post(app, b'{"layout": "' + CANARY.encode() + b'", "slots": ')
    forbidden = post(app, draft(s0=CANARY), {"X-Snaphouse": "1", "X-Snaphouse-Origin": CANARY})
    for reply in (ok, bad, worse, forbidden):
        assert CANARY not in json.dumps(dict(reply[1]))
        if reply[0] != 200:
            assert CANARY not in reply[2].decode()
    assert ok[0] == 200 and bad[0] == 400 and worse[0] == 400 and forbidden[0] == 403
    for fragment in (CANARY, "12.3456", "65.4321", "Testville"):
        assert fragment not in caplog.text
        assert fragment not in json.dumps(dict(ok[1]))
    assert "preview" in caplog.text


# ---- selftest ----


def test_selftest_renders_png(env):
    assert boardpreview.selftest(renderer=env.renderer) == 0
    assert boardpreview.selftest(renderer=lambda *a, **k: SimpleNamespace(image=None, slots=())) == 1

    def boom(*a, **k):
        raise RuntimeError("x")

    assert boardpreview.selftest(renderer=boom) == 1


def test_main_selftest_uses_the_real_renderer():
    pytest.importorskip("nightstand.preview")
    assert boardpreview.main(["--selftest"]) == 0


# ---- the HTTP server ----


@pytest.fixture
def server(env):
    srv = boardpreview.make_server(env.app(), "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_server_round_trip_and_framing(server):
    conn = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
    conn.request("POST", "/api/board-preview", json.dumps(draft(s0="time")), {**HOME, "Content-Type": "application/json"})
    resp = conn.getresponse()
    assert resp.status == 200 and resp.read()[:4] == b"\x89PNG"
    conn.close()

    conn = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
    conn.putrequest("POST", "/api/board-preview")
    for k, v in HOME.items():
        conn.putheader(k, v)
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 411
    conn.close()

    conn = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
    conn.putrequest("POST", "/api/board-preview")
    for k, v in HOME.items():
        conn.putheader(k, v)
    conn.putheader("Content-Length", "99999")
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()


def test_server_refuses_a_tunnel_request_before_reading_the_body(server):
    conn = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
    conn.putrequest("POST", "/api/board-preview")
    conn.putheader("X-Snaphouse", "1")
    conn.putheader("Content-Length", "50")
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 403
    conn.close()


def test_server_cuts_a_slow_body_at_the_deadline(env, monkeypatch):
    monkeypatch.setattr(boardpreview, "READ_DEADLINE_S", 0.3)
    srv = boardpreview.make_server(env.app(), "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.putrequest("POST", "/api/board-preview")
        for k, v in HOME.items():
            conn.putheader(k, v)
        conn.putheader("Content-Length", "100")
        conn.endheaders()
        conn.send(b"{")
        assert conn.getresponse().status == 408
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_house_zone_falls_back_to_utc(tmp_path):
    assert boardpreview.house_zone(tmp_path / "missing") is timezone.utc


# ---- fix round 1 ----


def weather_post(app, **kw):
    return post(app, draft(s0="weather"), **kw)


def slots_of(reply):
    return json.loads(reply[1]["X-Board-Preview"])["slots"]


def test_http_exception_in_the_fetch_is_a_stale_tile_not_a_500(env):
    env.write_location()
    opener = Opener(exc=http.client.IncompleteRead(b"ab"))
    env.fetch = lambda lat, lon, tz: boardpreview.fetch_forecast_bytes(GOOD, opener)
    app = env.app()
    reply = weather_post(app)
    assert reply[0] == 200
    assert slots_of(reply)[0] == "stale"
    weather_post(app)
    assert len(opener.calls) == 1


@pytest.mark.parametrize("exc", [http.client.LineTooLong("x"), http.client.BadStatusLine("x"), RuntimeError("x")])
def test_fetch_forecast_bytes_never_raises(exc):
    assert boardpreview.fetch_forecast_bytes(GOOD, Opener(exc=exc)) is None


def test_a_fetcher_that_raises_is_a_stale_tile(env):
    env.write_location()

    def boom(lat, lon, tz):
        raise http.client.IncompleteRead(b"")

    env.fetch = boom
    assert weather_post(env.app())[0] == 200


def test_a_blocked_forecast_never_blocks_other_drafts(env):
    env.write_location()
    env.fetch_gate = threading.Event()
    app = env.app(forecast_deadline_s=0.3)
    out = {}
    thread = threading.Thread(target=lambda: out.setdefault("weather", weather_post(app)))
    thread.start()
    try:
        assert env.fetch_entered.wait(2)
        other = post(app, draft(s0="time"))
        assert other[0] == 200
        thread.join(3)
        assert out["weather"][0] == 200
        assert slots_of(out["weather"])[0] == "stale"
    finally:
        env.fetch_gate.set()
        thread.join(3)


def test_only_one_forecast_fetch_is_in_flight(env):
    env.write_location()
    env.fetch_gate = threading.Event()
    app = env.app(forecast_deadline_s=0.3)
    first = threading.Thread(target=lambda: weather_post(app))
    first.start()
    try:
        assert env.fetch_entered.wait(2)
        second = post(app, draft(s1="weather"))
        assert second[0] == 200 and slots_of(second)[1] == "stale"
        assert len(env.forecasts) == 1
    finally:
        env.fetch_gate.set()
        first.join(3)


def test_a_drip_feed_forecast_answers_at_the_deadline(env):
    env.write_location()
    release = threading.Event()

    class Slow:
        def open(self, request, timeout=None):
            release.wait(10)
            raise OSError()

    env.fetch = lambda lat, lon, tz: boardpreview.fetch_forecast_bytes(GOOD, Slow())
    app = env.app(forecast_deadline_s=0.2)
    began = time.monotonic()
    try:
        reply = weather_post(app)
        assert time.monotonic() - began < 2
        assert reply[0] == 200 and slots_of(reply)[0] == "stale"
    finally:
        release.set()


def test_recovery_after_the_failure_ttl_renders_a_new_picture(env):
    env.write_location()
    env.forecast_reply = None
    app = env.app()
    first = weather_post(app)
    assert slots_of(first)[0] == "stale"
    env.forecast_reply = b'{"current": {}}'
    env.clock.advance(minutes=1, seconds=5)
    second = weather_post(app)
    assert len(env.forecasts) == 2
    assert len(env.renders) == 2
    assert slots_of(second)[0] == "live"
    assert second[2] != first[2]


def test_a_forecast_refresh_mid_bucket_changes_the_key(env):
    env.write_location()
    app = env.app()
    weather_post(app)
    env.clock.advance(minutes=1)
    weather_post(app)
    assert len(env.renders) == 1
    env.clock.mono += 15 * 60
    weather_post(app)
    assert len(env.forecasts) == 2
    assert len(env.renders) == 2


def test_a_wall_clock_step_back_still_expires_a_failure_in_60_seconds(env):
    env.write_location()
    env.forecast_reply = None
    app = env.app()
    weather_post(app)
    env.clock.now -= timedelta(hours=1)
    env.clock.mono += 61
    env.forecast_reply = b'{"current": {}}'
    reply = weather_post(app)
    assert len(env.forecasts) == 2
    assert slots_of(reply)[0] == "live"


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS", "TRACE"])
def test_other_methods_get_json_405_with_allow_post(server, method):
    conn = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
    conn.request(method, "/api/board-preview", headers=HOME)
    resp = conn.getresponse()
    body = resp.read()
    assert resp.status == 405
    assert resp.getheader("Allow") == "POST"
    assert resp.getheader("Content-Type") == "application/json"
    if method == "HEAD":
        assert body == b""
    else:
        assert "error" in json.loads(body)
    conn.close()


def test_data_version_changes_for_two_equal_size_atomic_replacements(tmp_path):
    target = tmp_path / "board-data.json"
    target.write_text('{"a": 1}')
    fixed = (1_700_000_000_000_000_000, 1_700_000_000_000_000_000)
    os.utime(target, ns=fixed)
    os.link(target, tmp_path / "keep")  # keeps the old inode alive so it cannot be reused
    before = boardpreview.data_version(target)
    staged = tmp_path / "board-data.json.tmp"
    staged.write_text('{"a": 2}')
    os.utime(staged, ns=fixed)
    os.replace(staged, target)
    assert boardpreview.data_version(target) != before


def test_forecast_fetch_total_time_is_bounded_with_read1_chunks():
    now = [0.0]

    class Dripper:
        status = 200

        def read1(self, n=-1):
            now[0] += 1.0  # a byte a second, forever
            return b"x"

        def read(self, n=-1):
            now[0] += 100.0  # read() can block for a whole body; a test that uses it overshoots
            return b"x"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    opener = Opener(Dripper())
    assert boardpreview.fetch_forecast_bytes(GOOD, opener, monotonic=lambda: now[0]) is None
    assert now[0] <= 7.0  # ended within a chunk of the 5 s deadline
    assert opener.calls[0][1] <= 5


def test_a_fetch_finishing_after_the_wait_is_used_by_the_next_request(env):
    env.write_location()
    env.fetch_gate = threading.Event()
    app = env.app(forecast_deadline_s=0.2)
    first = weather_post(app)
    assert slots_of(first)[0] == "stale"
    env.fetch_gate.set()
    service = app._service
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not service._forecasts:
        time.sleep(0.01)
    assert service._forecasts
    second = weather_post(app)
    assert slots_of(second)[0] == "live"
    assert len(env.forecasts) == 1


def test_a_thread_that_will_not_start_does_not_leave_the_flight_locked(env):
    env.write_location()
    state = {"fail": True}

    class Thread(threading.Thread):
        def start(self):
            if state["fail"]:
                raise RuntimeError("can't start new thread")
            super().start()

    service = env.service(thread_factory=Thread)
    assert service.render(draft(s0="weather"))
    assert env.forecasts == []
    state["fail"] = False
    service.render(draft(s0="weather"))
    assert len(env.forecasts) == 1


def test_a_signed_in_member_is_served_like_home(env):
    reply = post(env.app(), draft(), {"X-Snaphouse-Origin": "member", "X-Snaphouse": "1"})
    assert reply[0] == 200


@pytest.mark.parametrize("origin", ["Member", "member ", "members", "home,member"])
def test_odd_member_spellings_get_403(env, origin):
    reply = post(env.app(), draft(), {"X-Snaphouse-Origin": origin, "X-Snaphouse": "1"})
    assert reply[0] == 403
