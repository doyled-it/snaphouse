"""The boards service: calendar store, API, origin rule, staleness, worker tick.

The links here are invented. ``CANARY`` sits inside the test link and must never
appear in a log record, a response body, an error sentence or the published file.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import stat
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from snaphouse import boards, icscal

TZ = ZoneInfo("America/New_York")
T0 = datetime(2026, 3, 8, 10, 0, tzinfo=TZ)
CANARY = "INVENTED-CANARY-9f3a"
LINK = f"https://calendar.google.com/calendar/ical/{CANARY}/private-{CANARY}/basic.ics"
LINK2 = f"https://calendar.proton.me/api/calendar/v1/url/{CANARY}2/calendar.ics?CacheKey={CANARY}2"

ICS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-APPLE-CALENDAR-COLOR:#336699\r\n"
    "BEGIN:VEVENT\r\nUID:a\r\nDTSTART:20260308T150000\r\nDTEND:20260308T160000\r\nSUMMARY:Example meeting\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
).encode()
ICS_NO_COLOR = ICS.replace(b"X-APPLE-CALENDAR-COLOR:#336699\r\n", b"")


class Clock:
    def __init__(self, start=T0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class SyncPool:
    def submit(self, fn, *a, **kw):
        fn(*a, **kw)


class Fetcher:
    """A fake fetch keyed by link; a value can be bytes or an exception to raise."""

    def __init__(self, replies=None):
        self.replies = replies if replies is not None else {LINK: ICS, LINK2: ICS_NO_COLOR}
        self.asked = []

    def __call__(self, link):
        self.asked.append(link)
        reply = self.replies[link]
        if isinstance(reply, BaseException):
            raise reply
        return reply


@pytest.fixture
def env(tmp_path):
    state = tmp_path / "state"
    public = tmp_path / "public"
    public.mkdir()
    home = tmp_path / "homebody.json"
    clock = Clock()
    fetcher = Fetcher()
    svc = boards.BoardsService(
        state_dir=state, public_dir=public, homebody_path=home, fetcher=fetcher,
        now=clock, tz=TZ, pool=SyncPool(),
    )
    return type("Env", (), dict(svc=svc, state=state, public=public, home=home, clock=clock, fetcher=fetcher))


def add(env, link=LINK, **kw):
    return env.svc.add_calendar(link, kw.get("color"))


# --------------------------------------------------------------------------- #
# the store and its files
# --------------------------------------------------------------------------- #


def test_store_modes_are_0700_and_0600_even_over_a_loose_directory(env, tmp_path):
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    os.chmod(loose, 0o755)
    svc = boards.BoardsService(state_dir=loose, public_dir=env.public, homebody_path=env.home,
                               fetcher=env.fetcher, now=env.clock, tz=TZ, pool=SyncPool())
    svc.add_calendar(LINK, None)
    assert stat.S_IMODE(os.stat(loose).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(loose / "calendars.json").st_mode) == 0o600
    assert sorted(p.name for p in loose.iterdir()) == ["calendars.json"]


def test_the_link_is_stored_but_never_returned(env):
    rows = add(env)
    assert CANARY in (env.state / "calendars.json").read_text()
    assert CANARY not in json.dumps(rows)
    assert CANARY not in json.dumps(env.svc.list_calendars())


def test_reload_keeps_calendars_and_ids_are_never_reused(env):
    add(env)
    add(env, LINK2)
    env.svc.remove_calendar("cal-2")
    rows = add(env, LINK2)
    assert [r["id"] for r in rows] == ["cal-1", "cal-3"]
    again = boards.BoardsService(state_dir=env.state, public_dir=env.public, homebody_path=env.home,
                                 fetcher=env.fetcher, now=env.clock, tz=TZ, pool=SyncPool())
    assert [r["id"] for r in again.list_calendars()] == ["cal-1", "cal-3"]


def test_a_corrupt_or_tampered_store_never_stops_the_service(env):
    path = env.state / "calendars.json"
    path.write_text("{not json")
    svc = boards.BoardsService(state_dir=env.state, public_dir=env.public, homebody_path=env.home,
                               fetcher=env.fetcher, now=env.clock, tz=TZ, pool=SyncPool())
    assert svc.list_calendars() == []
    path.write_text(json.dumps({"version": 1, "next_id": 3, "calendars": [
        {"id": "cal-1", "kind": "google", "link": "https://evil.example/x.ics", "added": "2026-03-01", "color": None},
        {"id": "cal-2", "kind": "google", "link": LINK, "added": "2026-03-01", "color": "nonsense"},
        "junk", {"id": "x"},
    ]}))
    svc = boards.BoardsService(state_dir=env.state, public_dir=env.public, homebody_path=env.home,
                               fetcher=env.fetcher, now=env.clock, tz=TZ, pool=SyncPool())
    rows = svc.list_calendars()
    assert [r["id"] for r in rows] == ["cal-2"] and rows[0]["color_source"] is None


# --------------------------------------------------------------------------- #
# add, remove, color
# --------------------------------------------------------------------------- #


def test_add_confirms_with_one_fetch_and_lists_the_calendar(env):
    rows = add(env)
    assert env.fetcher.asked == [LINK]
    assert rows == [{
        "id": "cal-1", "kind": "google", "added": "2026-03-08", "color": "#336699",
        "color_source": "calendar", "ok": True, "last_ok": "2026-03-08T14:00:00Z",
    }]


def test_kind_follows_the_host(env):
    rows = add(env, LINK2)
    assert rows[0]["kind"] == "proton" and rows[0]["color"] is None and rows[0]["color_source"] is None


@pytest.mark.parametrize("link", ["https://evil.example/a.ics", "http://calendar.google.com/a.ics", "", None, 5, "webcal://calendar.google.com/a.ics"])
def test_a_bad_link_is_refused_and_nothing_is_stored(env, link):
    with pytest.raises(boards.ApiError) as exc:
        env.svc.add_calendar(link, None)
    assert exc.value.status == 400
    assert env.fetcher.asked == []
    assert not (env.state / "calendars.json").exists() or json.loads((env.state / "calendars.json").read_text())["calendars"] == []


@pytest.mark.parametrize(
    "reply, status",
    [(icscal.FetchError("status", "4xx"), 502), (icscal.FetchError("timeout"), 502),
     (b"<html>not a calendar</html>", 422), (b"", 422)],
)
def test_a_link_that_does_not_give_a_calendar_stores_nothing(env, reply, status):
    env.fetcher.replies[LINK] = reply
    with pytest.raises(boards.ApiError) as exc:
        add(env)
    assert exc.value.status == status
    assert CANARY not in exc.value.message
    assert env.svc.list_calendars() == []


def test_an_unexpected_fetcher_error_message_is_not_leaked(env):
    env.fetcher.replies[LINK] = RuntimeError(f"boom {LINK}")
    with pytest.raises(boards.ApiError) as exc:
        add(env)
    assert CANARY not in exc.value.message and exc.value.status == 502


def test_at_most_six_calendars_and_no_duplicates(env):
    with pytest.raises(boards.ApiError) as exc:
        add(env)
        add(env)
    assert exc.value.status == 409 and "already" in exc.value.message
    for i in range(5):
        link = f"https://calendar.google.com/calendar/ical/x{i}/basic.ics"
        env.fetcher.replies[link] = ICS
        add(env, link)
    assert len(env.svc.list_calendars()) == 6
    extra = "https://calendar.google.com/calendar/ical/more/basic.ics"
    env.fetcher.replies[extra] = ICS
    with pytest.raises(boards.ApiError) as exc:
        add(env, extra)
    assert exc.value.status == 409 and "Six" in exc.value.message


def test_add_with_an_owner_color_and_color_changes(env):
    assert add(env, color="#AA00BB")[0]["color"] == "#aa00bb"
    assert env.svc.list_calendars()[0]["color_source"] == "owner"
    rows = env.svc.set_color("cal-1", None)
    assert rows[0]["color"] == "#336699" and rows[0]["color_source"] == "calendar"
    assert env.svc.set_color("cal-1", "#112233")[0]["color"] == "#112233"
    for bad in ("red", "#12", "#GGGGGG", 5, "#1122334", ""):
        with pytest.raises(boards.ApiError) as exc:
            env.svc.set_color("cal-1", bad)
        assert exc.value.status == 400
    with pytest.raises(boards.ApiError) as exc:
        env.svc.set_color("cal-9", "#112233")
    assert exc.value.status == 404
    with pytest.raises(boards.ApiError) as exc:
        add(env, LINK2, color="blue")
    assert exc.value.status == 400


def test_two_concurrent_adds_of_one_link_store_it_once(env):
    gate = threading.Barrier(2, timeout=5)
    inner = env.fetcher

    def slow(link):
        gate.wait()  # both requests are past the duplicate check before either stores
        return inner(link)

    env.svc._fetcher = slow
    results = []

    def go():
        try:
            add(env)
            results.append("ok")
        except boards.ApiError as exc:
            results.append(exc.status)

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert sorted(map(str, results)) == ["409", "ok"]
    assert len(env.svc.list_calendars()) == 1


def test_remove(env):
    add(env)
    assert env.svc.remove_calendar("cal-1") == []
    assert CANARY not in (env.state / "calendars.json").read_text()
    with pytest.raises(boards.ApiError) as exc:
        env.svc.remove_calendar("cal-1")
    assert exc.value.status == 404


# --------------------------------------------------------------------------- #
# staleness, backoff and isolation
# --------------------------------------------------------------------------- #


def tick(env, **advance):
    env.clock.advance(**advance)
    env.svc.tick()


def doc(env):
    return json.loads((env.public / "board-data.json").read_text())


def test_calendars_refetch_every_five_minutes(env):
    add(env)
    env.fetcher.asked.clear()
    tick(env, minutes=4)
    assert env.fetcher.asked == []
    tick(env, minutes=2)
    assert env.fetcher.asked == [LINK]


def test_failures_back_off_and_go_stale_after_thirty_minutes(env):
    add(env)
    env.fetcher.replies[LINK] = icscal.FetchError("network")
    waits = []
    for _ in range(70):
        before = len(env.fetcher.asked)
        tick(env, seconds=30)
        if len(env.fetcher.asked) > before:
            waits.append(env.clock.t)
    gaps = [(b - a).total_seconds() for a, b in zip(waits, waits[1:])]
    assert gaps[0] >= 60 and gaps == sorted(gaps) and max(gaps) <= 300 + 30
    calendar = doc(env)["blocks"]["calendar"]["data"]["calendars"][0]
    assert calendar["stale"] is True  # 35 minutes without a good fetch
    assert env.svc.list_calendars()[0]["ok"] is False


def test_stale_flag_is_exactly_thirty_minutes_after_the_last_good_fetch(env):
    add(env)
    env.fetcher.replies[LINK] = icscal.FetchError("status", "5xx")
    tick(env, minutes=29)
    assert doc(env)["blocks"]["calendar"]["data"]["calendars"][0]["stale"] is False
    tick(env, minutes=2)
    block = doc(env)["blocks"]["calendar"]
    assert block["data"]["calendars"][0]["stale"] is True
    assert [e["title"] for e in block["data"]["events"]] == ["Example meeting"]  # last good parse kept
    env.fetcher.replies[LINK] = ICS
    tick(env, minutes=6)
    assert doc(env)["blocks"]["calendar"]["data"]["calendars"][0]["stale"] is False


def test_one_failing_calendar_leaves_the_others_alone(env):
    add(env)
    add(env, LINK2)
    env.fetcher.replies[LINK] = RuntimeError("down")
    for _ in range(8):
        tick(env, minutes=5)
    block = doc(env)["blocks"]["calendar"]
    stale = {c["id"]: c["stale"] for c in block["data"]["calendars"]}
    assert stale == {"cal-1": True, "cal-2": False}
    assert {e["calendar"] for e in block["data"]["events"]} == {"cal-1", "cal-2"}


def test_calendars_are_staggered_after_a_start(env):
    add(env)
    add(env, LINK2)
    svc = boards.BoardsService(state_dir=env.state, public_dir=env.public, homebody_path=env.home,
                               fetcher=env.fetcher, now=env.clock, tz=TZ, pool=SyncPool())
    env.fetcher.asked.clear()
    svc.tick()
    assert len(env.fetcher.asked) == 1
    env.clock.advance(seconds=boards.STAGGER_S)
    svc.tick()
    assert len(env.fetcher.asked) == 2


# --------------------------------------------------------------------------- #
# the worker tick and the published document
# --------------------------------------------------------------------------- #


def write_home(env, state="closed"):
    env.home.write_text(json.dumps({
        "version": 1, "updated": "2026-03-08T14:00:00Z",
        "thermostat": {"mode": "cool", "setpoint_f": 72, "temperature_f": 74},
        "garage": {"door": {"state": state, "since": "2026-03-08T13:00:00Z"}, "link": {"connected": True}},
    }))


def test_tick_publishes_the_document_with_homebody_values(env):
    write_home(env)
    add(env)
    env.svc.tick()
    blocks = doc(env)["blocks"]
    assert blocks["garage"]["data"]["state"] == "closed"
    assert blocks["indoor"]["data"]["temp_f"] == 74
    assert blocks["calendar"]["data"]["events"][0]["title"] == "Example meeting"
    assert stat.S_IMODE(os.stat(env.public / "board-data.json").st_mode) == 0o644


def test_missing_homebody_file_gives_null_blocks_and_calendar_still_works(env):
    add(env)
    env.svc.tick()
    blocks = doc(env)["blocks"]
    assert blocks["garage"]["data"] is None and blocks["indoor"]["data"] is None
    assert blocks["calendar"]["data"]["events"]


def test_a_homebody_change_republishes_at_once(env):
    write_home(env)
    env.svc.tick()
    write_home(env, state="open")
    os.utime(env.home, (env.clock().timestamp() + 5, env.clock().timestamp() + 5))
    env.clock.advance(seconds=5)
    env.svc.tick()
    assert doc(env)["blocks"]["garage"]["data"]["state"] == "open"


def test_unchanged_ticks_leave_the_file_alone(env):
    write_home(env)
    env.svc.tick()
    first = os.stat(env.public / "board-data.json").st_mtime_ns
    for _ in range(5):
        tick(env, seconds=5)
    assert os.stat(env.public / "board-data.json").st_mtime_ns == first


def test_nothing_sensitive_reaches_logs_the_published_file_or_errors(env, caplog):
    caplog.set_level(logging.DEBUG)
    write_home(env)
    add(env)
    env.fetcher.replies[LINK] = RuntimeError(f"boom {LINK}")
    for _ in range(6):
        tick(env, minutes=5)
    env.fetcher.replies[LINK] = icscal.FetchError("status", "4xx")
    tick(env, minutes=5)
    env.fetcher.replies[LINK] = ICS
    tick(env, minutes=5)
    everything = caplog.text + (env.public / "board-data.json").read_text()
    assert CANARY not in everything
    assert "Example meeting" not in caplog.text  # titles are in the file only


# --------------------------------------------------------------------------- #
# the HTTP API and the origin rule
# --------------------------------------------------------------------------- #


@pytest.fixture
def server(env):
    app = boards.BoardsApp(env.svc)
    httpd = boards.make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.02), daemon=True)
    thread.start()

    def call(method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        payload = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        conn.request(method, path, body=payload, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, (json.loads(data) if data else None)

    yield type("Srv", (), {"call": staticmethod(call)})
    httpd.shutdown()
    httpd.server_close()


HOME = {"X-Snaphouse-Origin": "home", "X-Snaphouse": "1"}
ROUTES = [
    ("GET", "/api/boards/calendars", None),
    ("POST", "/api/boards/calendars/add", {"link": LINK}),
    ("POST", "/api/boards/calendars/remove", {"id": "cal-1"}),
    ("POST", "/api/boards/calendars/color", {"id": "cal-1", "color": None}),
    ("GET", "/api/boards/nothing", None),
    ("POST", "/api/boards/calendars", {}),
]


@pytest.mark.parametrize("origin", [None, "tunnel", "", "HOMEY", "home2", "x"])
@pytest.mark.parametrize("method, path, body", ROUTES)
def test_every_route_refuses_the_tunnel_and_a_missing_origin(server, env, origin, method, path, body):
    headers = {"X-Snaphouse": "1"}
    if origin is not None:
        headers["X-Snaphouse-Origin"] = origin
    status, payload = server.call(method, path, body, headers)
    assert status == 403
    assert "home Wi-Fi" in payload["error"]
    assert env.fetcher.asked == []
    assert not (env.state / "calendars.json").exists()


def test_home_origin_lists_adds_colors_and_removes(server, env):
    assert server.call("GET", "/api/boards/calendars", None, {"X-Snaphouse-Origin": "home"}) == (200, [])
    status, rows = server.call("POST", "/api/boards/calendars/add", {"link": LINK}, HOME)
    assert status == 200 and rows[0]["id"] == "cal-1" and CANARY not in json.dumps(rows)
    status, rows = server.call("POST", "/api/boards/calendars/color", {"id": "cal-1", "color": "#010203"}, HOME)
    assert status == 200 and rows[0]["color"] == "#010203"
    status, rows = server.call("POST", "/api/boards/calendars/remove", {"id": "cal-1"}, HOME)
    assert (status, rows) == (200, [])


def test_writes_need_the_guard_header(server):
    for headers in ({"X-Snaphouse-Origin": "home"}, {"X-Snaphouse-Origin": "home", "X-Snaphouse": "0"}):
        status, payload = server.call("POST", "/api/boards/calendars/add", {"link": LINK}, headers)
        assert status == 403 and "error" in payload


def test_error_bodies_are_sentences_without_the_link(server):
    status, payload = server.call("POST", "/api/boards/calendars/add", {"link": "https://evil.example/" + CANARY}, HOME)
    assert status == 400 and CANARY not in payload["error"] and "evil" not in payload["error"]
    for body in (b"not json", b"[1]", b"{}", json.dumps({"link": 5}).encode(), b"\xff\xfe"):
        status, payload = server.call("POST", "/api/boards/calendars/add", body, HOME)
        assert status == 400 and isinstance(payload["error"], str)
    status, payload = server.call("POST", "/api/boards/calendars/color", {"id": "cal-1"}, HOME)
    assert status == 400
    status, payload = server.call("POST", "/api/boards/calendars/remove", {"id": 5}, HOME)
    assert status == 400


def test_unknown_routes_and_methods(server):
    assert server.call("GET", "/api/boards/other", None, HOME)[0] == 404
    assert server.call("GET", "/elsewhere", None, HOME)[0] == 404
    assert server.call("DELETE", "/api/boards/calendars", None, HOME)[0] == 405
    assert server.call("POST", "/api/boards/calendars", {}, HOME)[0] == 405
    assert server.call("GET", "/api/boards/calendars/add", None, HOME)[0] == 405


def test_an_oversized_body_is_refused(server):
    big = b'{"link": "' + b"a" * 200_000 + b'"}'
    status, _ = server.call("POST", "/api/boards/calendars/add", big, HOME)
    assert status == 400


def test_request_logging_never_names_a_path_or_body(server, caplog):
    caplog.set_level(logging.DEBUG)
    server.call("POST", "/api/boards/calendars/add", {"link": LINK}, HOME)
    server.call("GET", f"/api/boards/{CANARY}", None, HOME)
    assert CANARY not in caplog.text


# --------------------------------------------------------------------------- #
# the house zone
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not Path('/usr/share/zoneinfo/America/New_York').exists(), reason='no system zoneinfo')
def test_house_zone_reads_localtime(tmp_path):
    zone = boards.house_zone(localtime=Path("/usr/share/zoneinfo/America/New_York"))
    assert zone.utcoffset(datetime(2026, 7, 1)) == timedelta(hours=-4)
    assert boards.house_zone(localtime=tmp_path / "missing") == timezone.utc
    bad = tmp_path / "bad"
    bad.write_bytes(b"garbage")
    assert boards.house_zone(localtime=bad) == timezone.utc


def test_the_same_link_in_another_spelling_is_a_duplicate(env):
    add(env)
    variants = [
        LINK.replace("calendar.google.com", "CALENDAR.GOOGLE.COM"),
        LINK + "/" if not LINK.endswith("/") else LINK,
        LINK.replace("https://", "HTTPS://"),
        LINK.replace("calendar.google.com", "calendar.google.com:443"),
    ]
    for link in variants:
        env.fetcher.replies[link] = ICS
        with pytest.raises(boards.ApiError) as exc:
            add(env, link)
        assert exc.value.status == 409 and CANARY not in exc.value.message
    assert len(env.svc.list_calendars()) == 1


def test_query_order_does_not_make_a_new_calendar(env):
    a = "https://calendar.proton.me/api/calendar/v1/url/X/calendar.ics?CacheKey=K1&PassphraseKey=P1"
    b = "https://calendar.proton.me/api/calendar/v1/url/X/calendar.ics?PassphraseKey=P1&CacheKey=K1"
    env.fetcher.replies.update({a: ICS, b: ICS})
    add(env, a)
    with pytest.raises(boards.ApiError) as exc:
        add(env, b)
    assert exc.value.status == 409
    # A different key is a different calendar.
    c = a.replace("K1", "K2")
    env.fetcher.replies[c] = ICS
    assert len(add(env, c)) == 2


# --------------------------------------------------------------------------- #
# the printer reader inside the service
# --------------------------------------------------------------------------- #

PRINTER_CANARY = "PRINTER-CANARY-JOB"


class FakeReader:
    """Stands in for bambu.PrinterReader: a settable snapshot, start and stop counted."""

    def __init__(self, state_dir):
        self.state_dir = state_dir
        self.started = 0
        self.stopped = 0
        self.snap = (None, None)
        self.boom = False
        self.running = False
        self.linger = False  # True: the thread outlasts stop(), as one stuck in a connect would

    def start(self):
        self.started += 1
        self.running = True

    def stop(self):
        self.stopped += 1
        self.running = self.linger

    def alive(self):
        return self.running

    def snapshot(self):
        if self.boom:
            raise RuntimeError(f"reader exploded {PRINTER_CANARY}")
        return self.snap


def printer_env(env):
    made = []

    def factory(state_dir):
        reader = FakeReader(state_dir)
        made.append(reader)
        return reader

    svc = boards.BoardsService(state_dir=env.state, public_dir=env.public, homebody_path=env.home,
                               fetcher=env.fetcher, now=env.clock, tz=TZ, pool=SyncPool(),
                               reader_factory=factory)
    return svc, made


def printer_data(percent=10, state="printing"):
    return {"state": state, "percent": percent, "minutes_left": 30, "name": PRINTER_CANARY,
            "finished_at": None, "failed_at": None, "online": True, "urgent": None}


def configure_printer(env):
    env.state.mkdir(mode=0o700, exist_ok=True)
    (env.state / "printer.json").write_text("{}")


def tick_service(svc, env, **delta):
    env.clock.advance(**delta)
    svc.tick()


def test_without_printer_json_there_is_no_reader_and_the_block_is_null(env):
    svc, made = printer_env(env)
    svc.tick()
    assert made == []
    assert doc(env)["blocks"]["printer"] == {"as_of": None, "stale_after_s": 300, "data": None}


def test_a_configured_printer_starts_one_reader_and_fills_the_block(env):
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    assert len(made) == 1 and made[0].started == 1
    made[0].snap = (env.clock.t - timedelta(seconds=3), printer_data())
    tick_service(svc, env, seconds=5)
    block = doc(env)["blocks"]["printer"]
    assert block["data"]["state"] == "printing" and block["data"]["percent"] == 10
    assert block["stale_after_s"] == 300 and block["as_of"] is not None
    svc.tick()
    assert len(made) == 1  # not restarted on every tick


def test_removing_printer_json_stops_the_reader_and_clears_the_block(env):
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    made[0].snap = (env.clock.t, printer_data())
    tick_service(svc, env, seconds=5)
    assert doc(env)["blocks"]["printer"]["data"] is not None
    (env.state / "printer.json").unlink()
    tick_service(svc, env, seconds=5)
    assert made[0].stopped == 1
    assert doc(env)["blocks"]["printer"]["data"] is None


def test_the_file_is_rewritten_when_the_percent_changes_but_not_for_every_message(env):
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    made[0].snap = (env.clock.t, printer_data(10))
    tick_service(svc, env, seconds=5)
    path = env.public / "board-data.json"
    first = os.stat(path).st_mtime_ns
    for _ in range(7):  # a message a second: as_of moves, nothing shown changes
        made[0].snap = (env.clock.t, printer_data(10))
        tick_service(svc, env, seconds=5)
    assert os.stat(path).st_mtime_ns == first
    made[0].snap = (env.clock.t, printer_data(11))
    tick_service(svc, env, seconds=5)
    assert doc(env)["blocks"]["printer"]["data"]["percent"] == 11


def test_as_of_is_refreshed_at_least_once_a_minute_so_it_never_looks_stale(env):
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    made[0].snap = (env.clock.t, printer_data(10))
    tick_service(svc, env, seconds=5)
    first = doc(env)["blocks"]["printer"]["as_of"]
    for _ in range(20):  # 100 s of unchanged data but live messages
        made[0].snap = (env.clock.t, printer_data(10))
        tick_service(svc, env, seconds=5)
    assert doc(env)["blocks"]["printer"]["as_of"] != first


def test_a_failing_reader_never_blanks_the_other_blocks(env, caplog):
    caplog.set_level(logging.DEBUG)
    write_home(env)
    add(env)
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    made[0].boom = True
    tick_service(svc, env, seconds=5)
    blocks = doc(env)["blocks"]
    assert blocks["printer"]["data"] is None
    assert blocks["indoor"]["data"] is not None
    assert PRINTER_CANARY not in "\n".join(r.getMessage() for r in caplog.records)


def test_the_job_name_never_reaches_a_log(env, caplog):
    caplog.set_level(logging.DEBUG)
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    made[0].snap = (env.clock.t, printer_data())
    tick_service(svc, env, seconds=5)
    assert PRINTER_CANARY not in "\n".join(r.getMessage() for r in caplog.records)


def test_changing_printer_json_restarts_the_reader(env):
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    assert len(made) == 1
    svc.tick()
    assert len(made) == 1
    path = env.state / "printer.json"
    path.write_text('{"host": "changed"}')  # a new address: same name, new content and mtime
    os.utime(path, ns=(1, 2))
    svc.tick()
    assert made[0].stopped == 1 and len(made) == 2 and made[1].started == 1


def test_a_replaced_config_waits_for_the_old_reader_thread_before_starting_the_next(env):
    configure_printer(env)
    svc, made = printer_env(env)
    svc.tick()
    made[0].linger = True
    path = env.state / "printer.json"
    path.write_text('{"host": "changed"}')
    os.utime(path, ns=(1, 2))
    svc.tick()  # stop() was called, but the old thread is still in its connect
    assert made[0].stopped == 1 and len(made) == 1
    svc.tick()
    assert len(made) == 1  # still waiting: two readers never run at once
    made[0].running = False
    svc.tick()
    assert len(made) == 2 and made[1].started == 1


@pytest.mark.parametrize("method, path, body", ROUTES[:1])
def test_a_signed_in_member_is_served_like_home(server, env, method, path, body):
    status, _ = server.call(method, path, body, {"X-Snaphouse-Origin": "member", "X-Snaphouse": "1"})
    assert status == 200


@pytest.mark.parametrize("origin", ["Member", "members", "home,member", "home ", "member "])
def test_odd_member_spellings_are_refused(server, env, origin):
    status, _ = server.call("GET", "/api/boards/calendars", None, {"X-Snaphouse-Origin": origin})
    assert status == 403
