import hashlib
import json
import logging
import os
import stat
import threading
import time
from datetime import datetime, timezone

import pytest

from snaphouse import musicservice
from snaphouse.musicservice import MusicApp
from snaphouse.musicstore import MusicStore

SECRET = "ab" * 32
CANARY_TITLE = "Canary Title Zq9"
CANARY_ARTIST = "Canary Artist Zq9"
CANARY_LABEL = "Canary Label Zq9"
A1 = "0000000000000001"
A2 = "0000000000000002"
P1 = "00000000000000A1"
JPEG = b"\xff\xd8\xff\xe0" + b"jpegbytes" * 10

HOME = {"X-Snaphouse-Origin": "home"}
GUARD = {"X-Snaphouse-Origin": "home", "X-Snaphouse": "1"}
HELPER = {"X-Snaphouse-Origin": "home", "X-Snaphouse-Music": SECRET}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def wall():
    return datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(musicservice, "ACK_WAIT_S", 0.3)
    monkeypatch.setattr(musicservice, "POLL_HOLD_S", 0.05)


@pytest.fixture
def env(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    os.chmod(state, 0o700)
    public = tmp_path / "public"
    public.mkdir()
    store = MusicStore(state)
    store.load()
    clock = Clock()
    app = MusicApp(store, state, public, now=clock, wall=wall)
    return app, store, state, public, clock


def set_secret(state, value=SECRET):
    p = state / "music-secret"
    p.write_text(value)
    os.chmod(p, 0o600)


def j(payload):
    return json.dumps(payload).encode()


def poll_once(app, after=0):
    return app.handle("GET", f"/api/music/helper/poll?after={after}", HELPER, None)


def album(aid, title="Zed Album", artist="Quill Band", cover_hash=None):
    return {"id": aid, "title": title, "artist": artist, "year": 2001, "cover_hash": cover_hash,
            "added": None, "played": None,
            "tracks": [{"id": "00000000000000F1", "n": 1, "title": "Song One", "artist": artist, "seconds": 60}]}


def full(albums=(), playlists=()):
    return {"mode": "full", "base_rev": None, "albums": list(albums), "removed_albums": [],
            "playlists": list(playlists), "removed_playlists": []}


def run_command(app, body, out):
    out.append(app.handle("POST", "/api/music/command", GUARD, j(body)))


def start_command(app, body):
    out = []
    th = threading.Thread(target=run_command, args=(app, body, out))
    th.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with app._cond:
            if app._pending is not None:
                break
        time.sleep(0.005)
    return th, out


def helper_online(app):
    poll_once(app)


ROUTES = [
    ("GET", "/api/music/status"), ("GET", "/api/music/home"), ("GET", "/api/music/search?q=a"),
    ("GET", "/api/music/playlists"), ("GET", f"/api/music/albums/{A1}"),
    ("GET", f"/api/music/playlists/{P1}"), ("GET", f"/api/music/artists/{A1}"),
    ("POST", "/api/music/pinned"), ("POST", "/api/music/command"),
    ("GET", "/api/music/helper/poll"), ("POST", "/api/music/helper/ack"),
    ("POST", "/api/music/helper/state"), ("GET", "/api/music/helper/rev"),
    ("POST", "/api/music/helper/index"), ("PUT", "/api/music/helper/cover/" + "a" * 40),
]


def test_tunnel_or_missing_origin_gets_403_on_every_route(env):
    app, _store, state, _public, _clock = env
    set_secret(state)
    for method, path in ROUTES:
        for headers in ({}, {"X-Snaphouse-Origin": "tunnel"}, {"X-Snaphouse-Origin": "Home2"},
                        {"X-Snaphouse": "1", "X-Snaphouse-Music": SECRET}):
            status, body = app.handle(method, path, headers, b"{}")
            assert status == 403, (method, path, headers)
            assert body["code"] == "home_only"
            assert "home Wi-Fi" in body["error"]


def test_page_write_without_guard_header_is_403(env):
    app, *_ = env
    for path in ("/api/music/pinned", "/api/music/command"):
        status, body = app.handle("POST", path, HOME, j({"ids": []}))
        assert status == 403
        assert body["code"] == "forbidden"


def test_helper_routes_need_secret_and_404_when_unset(env):
    app, _store, state, _public, _clock = env
    helper_routes = [r for r in ROUTES if "/helper/" in r[1]]
    for method, path in helper_routes:
        assert app.handle(method, path, HELPER, b"{}")[0] == 404
    set_secret(state)
    for method, path in helper_routes[:4]:
        missing = app.handle(method, path, HOME, b"{}")
        wrong = app.handle(method, path, {**HOME, "X-Snaphouse-Music": "cd" * 32}, b"{}")
        assert missing[0] == 403
        assert wrong[0] == 403
        assert missing[1] == wrong[1]
    # the limiter: five wrong tries, then even the right secret is 429 until the window ends
    app2 = MusicApp(MusicStore(state), state, env[3], now=env[4], wall=wall)
    for _ in range(5):
        assert app2.handle("GET", "/api/music/helper/rev", {**HOME, "X-Snaphouse-Music": "cd" * 32}, None)[0] == 403
    assert app2.handle("GET", "/api/music/helper/rev", HELPER, None)[0] == 429
    env[4].t += 61
    assert app2.handle("GET", "/api/music/helper/rev", HELPER, None)[0] == 200


def test_rotated_secret_applies_without_restart(env):
    app, _store, state, *_ = env
    set_secret(state)
    assert app.handle("GET", "/api/music/helper/rev", HELPER, None)[0] == 200
    set_secret(state, "cd" * 32)
    assert app.handle("GET", "/api/music/helper/rev", HELPER, None)[0] == 403


def test_command_refused_at_once_with_503_when_helper_not_polling(env):
    app, _store, state, _public, clock = env
    set_secret(state)
    t0 = time.monotonic()
    status, body = app.handle("POST", "/api/music/command", GUARD, j({"action": "pause"}))
    assert (status, body["code"]) == (503, "helper_offline")
    assert body["error"] == "The Mac is not responding."
    assert time.monotonic() - t0 < 0.2
    poll_once(app)
    clock.t += 46
    status, body = app.handle("POST", "/api/music/command", GUARD, j({"action": "pause"}))
    assert (status, body["code"]) == (503, "helper_offline")


def test_command_reaches_poll_and_ack_returns_ok(env):
    app, _store, state, *_ = env
    set_secret(state)
    helper_online(app)
    th, out = start_command(app, {"action": "play", "kind": "album", "id": A1, "track": None, "shuffle": False})
    status, body = poll_once(app)
    assert status == 200
    (cmd,) = body["commands"]
    assert cmd["action"] == "play" and cmd["id"] == A1 and isinstance(cmd["seq"], int)
    # a poll that has already seen the seq gets nothing
    assert poll_once(app, after=cmd["seq"])[1] == {"commands": []}
    ack = app.handle("POST", "/api/music/helper/ack", HELPER, j({"seq": cmd["seq"], "ok": True, "code": None}))
    assert ack[0] == 200
    th.join(2)
    assert out == [(200, {"ok": True})]
    # the command is gone: another poll from zero does not replay it
    assert poll_once(app)[1] == {"commands": []}


def test_newer_command_supersedes_pending_one(env):
    app, _store, state, *_ = env
    set_secret(state)
    helper_online(app)
    th1, out1 = start_command(app, {"action": "pause"})
    th2, out2 = start_command(app, {"action": "resume"})
    th1.join(2)
    assert out1[0][0] == 409 and out1[0][1]["code"] == "superseded"
    (cmd,) = poll_once(app)[1]["commands"]
    assert cmd["action"] == "resume"
    app.handle("POST", "/api/music/helper/ack", HELPER, j({"seq": cmd["seq"], "ok": True, "code": None}))
    th2.join(2)
    assert out2 == [(200, {"ok": True})]


def test_helper_stops_polling_mid_command_gives_504_and_clears_pending(env):
    app, _store, state, *_ = env
    set_secret(state)
    helper_online(app)
    status, body = app.handle("POST", "/api/music/command", GUARD, j({"action": "next"}))
    assert (status, body["code"]) == (504, "helper_timeout")
    assert body["error"] == "The Mac did not answer. Try again."
    assert app._pending is None
    assert poll_once(app)[1] == {"commands": []}


def test_ack_not_found_maps_to_409_not_found_sentence(env):
    app, _store, state, *_ = env
    set_secret(state)
    expected = {
        "not_found": "That is no longer in the library.",
        "output_missing": "The house speakers are not available to the Mac.",
        "mac_busy": "The Mac could not do that right now.",
        "weird_code": "The Mac could not do that right now.",
    }
    for code, sentence in expected.items():
        helper_online(app)
        th, out = start_command(app, {"action": "pause"})
        (cmd,) = poll_once(app)[1]["commands"]
        app.handle("POST", "/api/music/helper/ack", HELPER, j({"seq": cmd["seq"], "ok": False, "code": code}))
        th.join(2)
        status, body = out[0]
        assert status == 409
        assert body["error"] == sentence
        assert body["code"] == (code if code != "weird_code" else "mac_busy")


def test_ack_for_unknown_or_stale_seq_is_ignored_with_200(env):
    app, _store, state, *_ = env
    set_secret(state)
    helper_online(app)
    assert app.handle("POST", "/api/music/helper/ack", HELPER, j({"seq": 5, "ok": True, "code": None}))[0] == 200
    th, out = start_command(app, {"action": "pause"})
    (cmd,) = poll_once(app)[1]["commands"]
    assert app.handle("POST", "/api/music/helper/ack", HELPER,
                      j({"seq": cmd["seq"] - 1, "ok": True, "code": None}))[0] == 200
    th.join(2)
    assert out[0][1]["code"] == "helper_timeout"


def test_unknown_action_and_bad_ids_are_400(env):
    app, _store, state, *_ = env
    set_secret(state)
    helper_online(app)
    bad = [
        {"action": "explode"}, {}, {"action": "play", "kind": "album", "id": "abc", "track": None, "shuffle": False},
        {"action": "play", "kind": "album", "id": A1.lower().replace("0", "a"), "track": None, "shuffle": False},
        {"action": "play", "kind": "song", "id": A1, "track": None, "shuffle": False},
        {"action": "play", "kind": "album", "id": A1, "track": "zz", "shuffle": False},
        {"action": "play", "kind": "album", "id": A1, "track": None, "shuffle": "yes"},
        {"action": "play_next", "kind": "album"},
        {"action": "shuffle", "on": 1}, {"action": "repeat", "mode": "twice"},
    ]
    for body in bad:
        status, payload = app.handle("POST", "/api/music/command", GUARD, j(body))
        assert (status, payload["code"]) == (400, "bad_request"), body
    assert app.handle("POST", "/api/music/command", GUARD, b"not json")[0] == 400
    assert app.handle("POST", "/api/music/command", GUARD, j([1]))[0] == 400
    assert app._pending is None
    status, payload = app.handle("POST", "/api/music/pinned", GUARD, j({"ids": "x"}))
    assert (status, payload["code"]) == (400, "bad_request")
    assert app.handle("POST", "/api/music/pinned", GUARD, j({"ids": ["nope"]}))[0] == 400


def good_state(**over):
    doc = {"playing": True, "paused": False, "shuffle": True, "repeat": "all",
           "track": {"id": "00000000000000F1", "position_s": 12.5, "duration_s": 200},
           "context": {"kind": "album", "id": A1},
           "up_next": [{"kind": "album", "id": A2, "label": CANARY_LABEL}]}
    doc.update(over)
    return doc


def test_state_post_over_16kb_is_400(env):
    app, _store, state, *_ = env
    set_secret(state)
    body = j(good_state(up_next=[{"kind": "album", "id": A2, "label": "x" * 20000}]))
    assert len(body) > 16 * 1024
    status, payload = app.handle("POST", "/api/music/helper/state", HELPER, body)
    assert (status, payload["code"]) == (400, "bad_request")


def test_state_post_is_validated_strictly(env):
    app, _store, state, *_ = env
    set_secret(state)
    bad = [
        good_state(playing="yes"), good_state(repeat="twice"), good_state(shuffle=1),
        good_state(track={"id": "zz", "position_s": 1, "duration_s": 2}),
        good_state(track={"id": None, "position_s": True, "duration_s": 2}),
        good_state(track={"id": None, "position_s": float("nan"), "duration_s": 2}),
        good_state(context={"kind": "song", "id": A1}),
        good_state(up_next=[{"kind": "album", "id": A2, "label": "x" * 81}]),
        good_state(up_next=[{"kind": "album", "id": A2, "label": "ok"}] * 9),
        good_state(up_next=[{"kind": "album", "id": "bad", "label": "ok"}]),
        {k: v for k, v in good_state().items() if k != "repeat"},
    ]
    for doc in bad:
        raw = json.dumps(doc).encode()
        status, payload = app.handle("POST", "/api/music/helper/state", HELPER, raw)
        assert (status, payload["code"]) == (400, "bad_request"), doc
    ok = good_state(track=None, context=None, up_next=[{"kind": "playlist", "id": P1, "label": "y" * 80}])
    assert app.handle("POST", "/api/music/helper/state", HELPER, j(ok))[0] == 200


def read_state(public):
    return json.loads((public / "music-state.json").read_text())


def test_state_document_clears_fields_when_offline(env):
    app, _store, state, public, clock = env
    set_secret(state)
    app.tick()
    doc = read_state(public)
    assert doc["online"] is False and doc["version"] == 1
    helper_online(app)
    assert app.handle("POST", "/api/music/helper/state", HELPER, j(good_state()))[0] == 200
    app.tick()
    doc = read_state(public)
    assert doc["online"] is True and doc["playing"] is True and doc["repeat"] == "all"
    assert doc["track"] == {"id": "00000000000000F1", "position_s": 12.5, "duration_s": 200}
    assert doc["context"] == {"kind": "album", "id": A1}
    assert doc["up_next"] == [{"kind": "album", "id": A2, "label": CANARY_LABEL}]
    assert doc["updated_at"] == "2026-12-04T12:00:00+00:00"
    assert set(doc) == {"version", "online", "updated_at", "playing", "paused", "shuffle", "repeat",
                        "track", "context", "up_next"}
    assert stat.S_IMODE(os.stat(public / "music-state.json").st_mode) == 0o644
    clock.t += 46
    app.tick()
    doc = read_state(public)
    assert doc == {"version": 1, "online": False, "updated_at": "2026-12-04T12:00:00+00:00",
                   "playing": False, "paused": False, "shuffle": False, "repeat": "off",
                   "track": None, "context": None, "up_next": []}


def test_offline_tick_clears_pending_command_and_wakes_waiter(env):
    app, _store, state, _public, clock = env
    set_secret(state)
    helper_online(app)
    th, out = start_command(app, {"action": "pause"})
    clock.t += 46
    app.tick()
    th.join(2)
    assert out[0][1]["code"] == "helper_timeout"
    assert app._pending is None


def test_state_file_rewritten_only_on_change_or_each_minute(env):
    app, _store, state, public, clock = env
    set_secret(state)
    app.tick()
    path = public / "music-state.json"
    os.utime(path, (1, 1))
    app.tick()
    assert os.stat(path).st_mtime == 1
    clock.t += 59
    app.tick()
    assert os.stat(path).st_mtime == 1
    clock.t += 2
    app.tick()
    assert os.stat(path).st_mtime > 1
    os.utime(path, (1, 1))
    poll_once(app)
    app.tick()
    assert os.stat(path).st_mtime > 1 and read_state(public)["online"] is True


def test_last_poll_stamp_touched_at_most_every_10_seconds(env):
    app, _store, state, _public, clock = env
    set_secret(state)
    stamp = state / "last-poll"
    poll_once(app)
    assert stamp.exists()
    os.utime(stamp, (1, 1))
    clock.t += 5
    poll_once(app)
    assert os.stat(stamp).st_mtime == 1
    clock.t += 6
    poll_once(app)
    assert os.stat(stamp).st_mtime > 1


def test_status_route(env):
    app, store, state, *_ = env
    set_secret(state)
    assert app.handle("GET", "/api/music/status", HOME, None) == (
        200, {"helper": {"online": False, "last_seen_s": None}, "indexed": False, "rev": 0})
    poll_once(app)
    env[4].t += 7
    store.apply_full(full([album(A1)]))
    assert app.handle("GET", "/api/music/status", HOME, None) == (
        200, {"helper": {"online": True, "last_seen_s": 7}, "indexed": True, "rev": 1})


def test_index_full_delta_and_resync_409(env):
    app, store, state, *_ = env
    set_secret(state)
    status, body = app.handle("POST", "/api/music/helper/index", HELPER, j(full([album(A1)])))
    assert (status, body) == (200, {"rev": 1})
    assert app.handle("GET", "/api/music/helper/rev", HELPER, None) == (200, {"rev": 1})
    delta = {"mode": "delta", "base_rev": 1, "albums": [album(A2, "Other")], "removed_albums": [A1],
             "playlists": [], "removed_playlists": []}
    assert app.handle("POST", "/api/music/helper/index", HELPER, j(delta)) == (200, {"rev": 2})
    stale = {**delta, "base_rev": 1}
    status, body = app.handle("POST", "/api/music/helper/index", HELPER, j(stale))
    assert (status, body["code"]) == (409, "resync")
    assert store.rev == 2
    for bad in ({"mode": "other"}, [], {"mode": "delta", "base_rev": 2, "removed_albums": [1]}):
        assert app.handle("POST", "/api/music/helper/index", HELPER, j(bad))[0] == 400
    assert app.handle("POST", "/api/music/helper/index", HELPER, b"{")[0] == 400


def cover_put(app, body, name=None):
    name = name or hashlib.sha1(body).hexdigest()
    return app.handle("PUT", f"/api/music/helper/cover/{name}", HELPER, body)


def test_cover_put_rejects_wrong_hash_and_oversize(env):
    app, _store, state, public, _clock = env
    set_secret(state)
    status, _ = cover_put(app, JPEG)
    assert status == 200
    path = public / "covers" / f"{hashlib.sha1(JPEG).hexdigest()}.jpg"
    assert path.read_bytes() == JPEG
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o644
    other = b"\xff\xd8\xff\xe0other"
    assert cover_put(app, other, hashlib.sha1(JPEG).hexdigest())[0] == 400
    assert cover_put(app, other, "A" * 40)[0] == 400
    assert cover_put(app, other, "short")[0] == 400
    big = b"\xff\xd8\xff" + b"0" * (200 * 1024)
    assert cover_put(app, big)[0] == 400
    png = b"\x89PNG\r\n\x1a\nxxxx"
    assert cover_put(app, png)[0] == 400
    assert cover_put(app, b"")[0] == 400
    assert sorted(p.name for p in (public / "covers").iterdir()) == [path.name]


def test_orphan_covers_are_deleted_after_index_upload(env):
    app, _store, state, public, _clock = env
    set_secret(state)
    keep = hashlib.sha1(JPEG).hexdigest()
    orphan_bytes = JPEG + b"orphan"
    orphan = hashlib.sha1(orphan_bytes).hexdigest()
    assert cover_put(app, JPEG)[0] == 200
    assert cover_put(app, orphan_bytes)[0] == 200
    (public / "covers" / "notes.txt").write_text("keep me")
    status, _ = app.handle("POST", "/api/music/helper/index", HELPER, j(full([album(A1, cover_hash=keep)])))
    assert status == 200
    names = sorted(p.name for p in (public / "covers").iterdir())
    assert names == [f"{keep}.jpg", "notes.txt"]
    assert not (public / "covers" / f"{orphan}.jpg").exists()


def test_page_reads_come_from_the_store(env):
    app, store, state, *_ = env
    set_secret(state)
    store.apply_full(full([album(A1, "Zed Album")], [{"id": P1, "name": "Mix Alpha", "track_count": 1,
                                                     "cover_hash": None, "tracks": []}]))
    assert app.handle("GET", "/api/music/home", HOME, None)[1]["recent_played"] == []
    status, body = app.handle("GET", "/api/music/search?q=%20%20zed%20", HOME, None)
    assert status == 200 and [a["id"] for a in body["albums"]] == [A1]
    long_q = "zed " + "x" * 200
    assert app.handle("GET", "/api/music/search?q=" + long_q, HOME, None)[0] == 200
    assert app.handle("GET", "/api/music/search", HOME, None)[1] == {"albums": [], "artists": [], "playlists": []}
    assert app.handle("GET", "/api/music/playlists", HOME, None)[1]["playlists"][0]["id"] == P1
    assert app.handle("GET", f"/api/music/albums/{A1}", HOME, None)[1]["title"] == "Zed Album"
    assert app.handle("GET", f"/api/music/playlists/{P1}", HOME, None)[1]["id"] == P1
    artist_id = store.search("quill")["artists"][0]["id"]
    assert app.handle("GET", f"/api/music/artists/{artist_id}", HOME, None)[1]["name"] == "Quill Band"
    for path in (f"/api/music/albums/{A2}", f"/api/music/playlists/{A1}", "/api/music/artists/0000000000000000"):
        assert app.handle("GET", path, HOME, None)[0] == 404
    assert app.handle("GET", "/api/music/nothing", HOME, None)[0] == 404
    status, body = app.handle("POST", "/api/music/pinned", GUARD, j({"ids": [P1]}))
    assert status == 200 and body["pinned"][0]["id"] == P1
    assert app.handle("DELETE", "/api/music/status", HOME, None)[0] == 405


def test_state_post_over_the_cap_for_other_routes_is_400(env):
    app, _store, state, *_ = env
    set_secret(state)
    big = b"{" + b" " * (65 * 1024) + b"}"
    assert app.handle("POST", "/api/music/command", GUARD, big)[0] == 400
    assert app.handle("POST", "/api/music/helper/ack", HELPER, big)[0] == 400


def test_logs_contain_no_titles_or_secret(env, caplog):
    app, _store, state, public, clock = env
    set_secret(state)
    caplog.set_level(logging.DEBUG)
    helper_online(app)
    index = full([album(A1, CANARY_TITLE, CANARY_ARTIST)],
                 [{"id": P1, "name": CANARY_TITLE, "track_count": 0, "cover_hash": None, "tracks": []}])
    app.handle("POST", "/api/music/helper/index", HELPER, j(index))
    app.handle("POST", "/api/music/helper/state", HELPER, j(good_state()))
    app.handle("POST", "/api/music/helper/state", HELPER, b"\xff not json " + CANARY_LABEL.encode())
    app.handle("GET", f"/api/music/search?q={CANARY_TITLE.replace(' ', '%20')}", HOME, None)
    app.handle("GET", "/api/music/helper/rev", {**HOME, "X-Snaphouse-Music": "cd" * 32}, None)
    th, out = start_command(app, {"action": "play", "kind": "album", "id": A1, "track": None, "shuffle": False})
    (cmd,) = poll_once(app)[1]["commands"]
    app.handle("POST", "/api/music/helper/ack", HELPER, j({"seq": cmd["seq"], "ok": False, "code": "mac_busy"}))
    th.join(2)
    app.handle("POST", "/api/music/pinned", GUARD, j({"ids": [P1]}))
    app.tick()
    clock.t += 46
    app.tick()
    text = "\n".join(r.getMessage() for r in caplog.records)
    for canary in (CANARY_TITLE, CANARY_ARTIST, CANARY_LABEL, SECRET, "cd" * 32):
        assert canary not in text


def test_unexpected_error_is_500_with_class_name_only_in_log(env, caplog, monkeypatch):
    app, store, state, *_ = env
    set_secret(state)

    def boom():
        raise RuntimeError(CANARY_TITLE)

    monkeypatch.setattr(store, "home", boom)
    caplog.set_level(logging.DEBUG)
    status, body = app.handle("GET", "/api/music/home", HOME, None)
    assert status == 500 and CANARY_TITLE not in json.dumps(body)
    assert CANARY_TITLE not in "\n".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in "\n".join(r.getMessage() for r in caplog.records)


def test_seq_starts_from_wall_clock_so_a_restart_never_reuses_one(env):
    app, store, state, public, clock = env
    set_secret(state)
    helper_online(app)
    th, out = start_command(app, {"action": "pause"})
    (cmd,) = poll_once(app)[1]["commands"]
    th.join(2)
    assert cmd["seq"] > int(wall().timestamp())
    later = MusicApp(store, state, public, now=clock, wall=lambda: datetime(2026, 12, 4, 13, 0, 0, tzinfo=timezone.utc))
    poll_once(later)
    th2, out2 = start_command(later, {"action": "pause"})
    (cmd2,) = poll_once(later)[1]["commands"]
    th2.join(2)
    assert cmd2["seq"] > cmd["seq"]


def test_public_dirs_are_world_readable_under_the_units_umask(env):
    # The unit runs with UMask=0077; nginx (another user) must still be able to enter the
    # public directory and its covers folder, or every cover answers 403.
    app, _store, state, public, _clock = env
    set_secret(state)
    old = os.umask(0o077)
    try:
        os.chmod(public, 0o700)
        assert cover_put(app, JPEG)[0] == 200
        app.tick()
    finally:
        os.umask(old)
    covers = public / "covers"
    assert stat.S_IMODE(os.stat(covers).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(public).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(covers / f"{hashlib.sha1(JPEG).hexdigest()}.jpg").st_mode) == 0o644


def test_a_signed_in_member_is_not_refused_as_a_tunnel_request(env):
    app, _store, state, _public, _clock = env
    set_secret(state)
    method, path = ROUTES[0]
    status, body = app.handle(method, path, {"X-Snaphouse-Origin": "member"}, b"{}")
    assert not (status == 403 and body.get("code") == "home_only")
