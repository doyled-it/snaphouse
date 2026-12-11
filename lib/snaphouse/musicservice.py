"""The hub's music service: page API, helper API and the command channel.

One loopback HTTP service (behind nginx at ``/api/music/``). The Mac helper uploads the
library index and covers, long-polls for commands and posts player state; the page browses
the index and sends commands. See "Music (hub service and Mac helper)" in
``docs/cross-repo-features.md`` for every route, body and error.

Rules (the design's security review items):

* Every route answers 403 ``home_only`` unless ``X-Snaphouse-Origin`` is exactly ``home`` or ``member``
  (a request the hub verified as a signed-in Cloudflare Access user; nginx sets it and always overwrites it; a missing header means the tunnel). Page writes
  also need ``X-Snaphouse: 1``. Helper routes need ``X-Snaphouse-Music: <secret>``, read
  from disk on every request so ``rotate`` needs no restart; wrong and missing secrets get
  the same 403, no secret file is a 404, and the shared limiter answers 429.
* The service handles ``/api/music/*`` only. ``music-state.json`` and the cover files are
  written into the public directory and served by nginx, which does its own origin check.
* One command is pending at a time. No wake and no queueing for later: with no poll in
  the last 45 s a command is refused at once.
* Nothing logs a title, an artist, a playlist name, a label, a secret or a body. Log lines
  carry ids, counts, status codes, fixed codes and a bare exception class name.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from snaphouse import musicauth
from snaphouse.musicstore import ID_RE, Resync

DEFAULT_PORT = 8786
GUARD_HEADER = "X-Snaphouse"
ORIGIN_HEADER = "X-Snaphouse-Origin"
SECRET_HEADER = "X-Snaphouse-Music"
PREFIX = "/api/music/"

#: A helper that has not polled for this long is offline.
OFFLINE_AFTER_S = 45.0
#: How long a command waits for the helper's ack.
ACK_WAIT_S = 8.0
#: How long a poll is held when nothing is pending.
POLL_HOLD_S = 25.0
#: The last-poll stamp (read by ``snaphouse music status``) is touched at most this often.
STAMP_EVERY_S = 10.0
#: music-state.json is rewritten at least this often even when unchanged.
STATE_REWRITE_S = 60.0
TICK_S = 1.0

CAP_STATE = 16 * 1024
CAP_INDEX = 32 * 1024 * 1024
CAP_COVER = 200 * 1024
CAP_DEFAULT = 64 * 1024
READ_DEADLINE_S = 10.0
INDEX_READ_DEADLINE_S = 120.0
UP_NEXT_MAX = 8
LABEL_MAX = 80
Q_MAX = 80

_log = logging.getLogger("snaphouse.music")

_HASH = re.compile(r"^[0-9a-f]{40}$")
_COVER_FILE = re.compile(r"^([0-9a-f]{40})\.jpg$")
_KINDS = ("album", "playlist")
_REPEAT = ("off", "all", "one")

_HOME_ONLY = "Music can only be used from the home Wi-Fi."
_SENTENCES = {
    "helper_offline": "The Mac is not responding.",
    "helper_timeout": "The Mac did not answer. Try again.",
    "not_found": "That is no longer in the library.",
    "output_missing": "The house speakers are not available to the Mac.",
    "mac_busy": "The Mac could not do that right now.",
}
_ACK_CODES = ("not_found", "output_missing", "mac_busy")

Reply = Tuple[int, object]


def _err(status: int, code: str, message: str) -> Reply:
    return status, {"error": message, "code": code}


def _bad(message: str = "That request was not understood.") -> Reply:
    return _err(400, "bad_request", message)


def _is_id(value) -> bool:
    return isinstance(value, str) and ID_RE.match(value) is not None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


def clean_command(data) -> Optional[dict]:
    """A page command body, reduced to its known keys, or None when it is not valid."""
    if not isinstance(data, dict):
        return None
    action = data.get("action")
    if action in ("pause", "resume", "next", "previous", "clear_queue"):
        return {"action": action}
    if action == "shuffle":
        return {"action": action, "on": data["on"]} if isinstance(data.get("on"), bool) else None
    if action == "repeat":
        return {"action": action, "mode": data["mode"]} if data.get("mode") in _REPEAT else None
    if action in ("play", "play_next"):
        kind, cid = data.get("kind"), data.get("id")
        if kind not in _KINDS or not _is_id(cid):
            return None
        if action == "play_next":
            return {"action": action, "kind": kind, "id": cid}
        track, shuffle = data.get("track"), data.get("shuffle")
        if not (track is None or _is_id(track)) or not isinstance(shuffle, bool):
            return None
        return {"action": action, "kind": kind, "id": cid, "track": track, "shuffle": shuffle}
    return None


def clean_state(data) -> Optional[dict]:
    """The helper's state post, strictly validated, or None."""
    keys = {"playing", "paused", "shuffle", "repeat", "track", "context", "up_next"}
    if not isinstance(data, dict) or set(data) != keys:
        return None
    for key in ("playing", "paused", "shuffle"):
        if not isinstance(data[key], bool):
            return None
    if data["repeat"] not in _REPEAT:
        return None
    track = data["track"]
    if track is not None:
        if not isinstance(track, dict) or set(track) != {"id", "position_s", "duration_s"}:
            return None
        if not (track["id"] is None or _is_id(track["id"])):
            return None
        if not _is_number(track["position_s"]) or not _is_number(track["duration_s"]):
            return None
        track = {"id": track["id"], "position_s": track["position_s"], "duration_s": track["duration_s"]}
    context = data["context"]
    if context is not None:
        if not isinstance(context, dict) or set(context) != {"kind", "id"}:
            return None
        if context["kind"] not in _KINDS or not _is_id(context["id"]):
            return None
        context = {"kind": context["kind"], "id": context["id"]}
    up_next = data["up_next"]
    if not isinstance(up_next, list) or len(up_next) > UP_NEXT_MAX:
        return None
    items = []
    for item in up_next:
        if not isinstance(item, dict) or set(item) != {"kind", "id", "label"}:
            return None
        label = item["label"]
        if item["kind"] not in _KINDS or not _is_id(item["id"]):
            return None
        if not isinstance(label, str) or len(label) > LABEL_MAX:
            return None
        items.append({"kind": item["kind"], "id": item["id"], "label": label})
    return {"playing": data["playing"], "paused": data["paused"], "shuffle": data["shuffle"],
            "repeat": data["repeat"], "track": track, "context": context, "up_next": items}


def _json(body: Optional[bytes]):
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None


# --------------------------------------------------------------------------- #
# Routing
# --------------------------------------------------------------------------- #

#: (name, methods, is_helper, needs_guard)
_STATIC = {
    "status": ("status", ("GET",), False, False),
    "home": ("home", ("GET",), False, False),
    "search": ("search", ("GET",), False, False),
    "playlists": ("playlists", ("GET",), False, False),
    "pinned": ("pinned", ("POST",), False, True),
    "command": ("command", ("POST",), False, True),
    "helper/poll": ("poll", ("GET",), True, False),
    "helper/ack": ("ack", ("POST",), True, False),
    "helper/state": ("state", ("POST",), True, False),
    "helper/rev": ("rev", ("GET",), True, False),
    "helper/index": ("index", ("POST",), True, False),
}
_CAPS = {"state": CAP_STATE, "index": CAP_INDEX, "cover": CAP_COVER}


def _route(path: str) -> Optional[Tuple[str, Tuple[str, ...], bool, bool, str]]:
    """(name, methods, helper, guard, tail) for a path, or None. ``tail`` is the id or hash."""
    if not path.startswith(PREFIX):
        return None
    rest = path[len(PREFIX):]
    if rest in _STATIC:
        return _STATIC[rest] + ("",)
    for head, name in (("albums/", "album"), ("playlists/", "playlist"), ("artists/", "artist")):
        if rest.startswith(head) and "/" not in rest[len(head):] and len(rest) > len(head):
            return (name, ("GET",), False, False, rest[len(head):])
    if rest.startswith("helper/cover/") and "/" not in rest[len("helper/cover/"):]:
        return ("cover", ("PUT",), True, False, rest[len("helper/cover/"):])
    return None


def body_cap(path: str) -> int:
    """The largest body the route accepts."""
    route = _route(path.split("?", 1)[0])
    return _CAPS.get(route[0], CAP_DEFAULT) if route else CAP_DEFAULT


def _ensure_public_dir(path: Path) -> None:
    """Make a public directory and keep it 0755, whatever the unit's umask (0077) says.

    nginx runs as another user and must be able to enter it to serve the files inside.
    """
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o755)


def _write_public(path: Path, data: bytes) -> None:
    """Atomic write, mode 0644 (nginx serves it, and the unit's umask is 0077)."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class MusicApp:
    """Routes a request. Pure apart from the files under ``state_dir`` and ``public_dir``.

    ``now`` is a monotonic clock for timing (the helper's last poll, the stamp and state
    rewrite cadence); ``wall`` supplies the ``updated_at`` time and the first command seq.
    Waiting (an ack, a poll hold) runs on one condition variable in real time.
    """

    def __init__(self, store, state_dir, public_dir, now: Callable[[], float] = time.monotonic,
                 wall: Optional[Callable[[], datetime]] = None) -> None:
        self.store = store
        self.state_dir = Path(state_dir)
        self.public_dir = Path(public_dir)
        self._now = now
        self._wall = wall or (lambda: datetime.now(timezone.utc))
        self._limiter = musicauth.Limiter(now)
        self._cond = threading.Condition()
        # a restart must never reuse a seq the helper has already seen
        self._seq = int(self._wall().timestamp())
        self._pending: Optional[dict] = None
        self._results: Dict[int, tuple] = {}
        self._last_poll: Optional[float] = None
        self._last_stamp: Optional[float] = None
        self._helper_state: Optional[dict] = None
        self._state_at = self._wall()
        self._was_online = False
        self._written: Optional[dict] = None
        self._written_at: Optional[float] = None

    # ------------------------------------------------------------------ #
    # Helper presence
    # ------------------------------------------------------------------ #

    def _age(self) -> Optional[float]:
        """Seconds since the last poll, or None when there has been none."""
        return None if self._last_poll is None else self._now() - self._last_poll

    def _online(self) -> bool:
        age = self._age()
        return age is not None and age < OFFLINE_AFTER_S

    def _seen(self) -> None:
        """Note a poll: refresh last-seen and touch the stamp file at most every 10 s."""
        now = self._now()
        with self._cond:
            self._last_poll = now
            due = self._last_stamp is None or now - self._last_stamp >= STAMP_EVERY_S
            if due:
                self._last_stamp = now
        if due:
            self._touch_stamp()

    def _touch_stamp(self) -> None:
        try:
            fd = os.open(self.state_dir / "last-poll",
                         os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK, 0o600)
            try:
                os.utime(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            _log.warning("could not touch the poll stamp error=%s", type(exc).__name__)

    # ------------------------------------------------------------------ #
    # Command channel
    # ------------------------------------------------------------------ #

    def submit(self, command: dict) -> Reply:
        """Send one command to the helper and wait for its ack (up to ACK_WAIT_S)."""
        with self._cond:
            if not self._online():
                return _err(503, "helper_offline", _SENTENCES["helper_offline"])
            if self._pending is not None:
                self._results[self._pending["seq"]] = ("superseded",)
            self._seq += 1
            seq = self._seq
            self._pending = {"seq": seq, **command}
            self._cond.notify_all()
            _log.info("command sent seq=%d action=%s", seq, command["action"])
            self._cond.wait_for(lambda: seq in self._results, timeout=ACK_WAIT_S)
            result = self._results.pop(seq, ("timeout",))
            if result == ("timeout",) and self._pending is not None and self._pending["seq"] == seq:
                self._pending = None
        kind = result[0]
        if kind == "superseded":
            return _err(409, "superseded", "A newer command replaced this one.")
        if kind == "ack":
            _, ok, code = result
            if ok:
                return 200, {"ok": True}
            code = code if code in _ACK_CODES else "mac_busy"
            _log.info("command refused seq=%d code=%s", seq, code)
            return _err(409, code, _SENTENCES[code])
        _log.info("command timed out seq=%d", seq)
        return _err(504, "helper_timeout", _SENTENCES["helper_timeout"])

    def poll(self, after: int, hold_s: float) -> List[dict]:
        """The pending command when its seq is above ``after``, else wait up to ``hold_s``."""
        self._seen()
        with self._cond:
            def ready() -> bool:
                return self._pending is not None and self._pending["seq"] > after

            self._cond.wait_for(ready, timeout=hold_s)
            commands = [dict(self._pending)] if ready() else []
        self._seen()
        return commands

    def ack(self, seq: int, ok: bool, code: Optional[str]) -> None:
        """Record the helper's answer. An unknown or stale seq is ignored."""
        with self._cond:
            if self._pending is None or self._pending["seq"] != seq:
                return
            self._pending = None
            self._results[seq] = ("ack", ok, code)
            self._cond.notify_all()

    # ------------------------------------------------------------------ #
    # State document
    # ------------------------------------------------------------------ #

    def _document(self) -> dict:
        state = self._helper_state if self._online() and self._helper_state else None
        doc = {"version": 1, "online": self._online(), "updated_at": self._state_at.isoformat(),
               "playing": False, "paused": False, "shuffle": False, "repeat": "off",
               "track": None, "context": None, "up_next": []}
        if state:
            doc.update(state)
        return doc

    def tick(self) -> None:
        """Mark the helper offline after 45 s and rewrite music-state.json when needed."""
        with self._cond:
            online = self._online()
            if self._was_online and not online:
                _log.info("helper offline")
                self._helper_state = None
                self._state_at = self._wall()
                if self._pending is not None:
                    self._results[self._pending["seq"]] = ("timeout",)
                    self._pending = None
                    self._cond.notify_all()
            elif online and not self._was_online:
                _log.info("helper online")
            self._was_online = online
            doc = self._document()
        now = self._now()
        due = self._written is None or doc != self._written or now - (self._written_at or 0) >= STATE_REWRITE_S
        if not due:
            return
        try:
            _ensure_public_dir(self.public_dir)
            _write_public(self.public_dir / "music-state.json", json.dumps(doc).encode("utf-8"))
        except OSError as exc:
            _log.error("could not write the state document error=%s", type(exc).__name__)
            return
        self._written, self._written_at = doc, now

    # ------------------------------------------------------------------ #
    # Requests
    # ------------------------------------------------------------------ #

    def gate(self, method: str, path: str, headers) -> Optional[Reply]:
        """The checks that come before a body is read. None means go on."""
        if (headers.get(ORIGIN_HEADER) or "").strip() not in ("home", "member"):
            return _err(403, "home_only", _HOME_ONLY)
        route = _route(path.split("?", 1)[0])
        if route is None:
            return _err(404, "not_found", "Not found.")
        _name, methods, helper, guard, _tail = route
        if helper:
            secret = musicauth.read_secret(self.state_dir)
            if secret is None:
                return _err(404, "not_set_up", "Music is not set up.")
            verdict = self._limiter.check(headers.get(SECRET_HEADER), secret)
            if verdict == "limited":
                return _err(429, "limited", "Too many tries. Wait a minute.")
            if verdict != "ok":
                return _err(403, "forbidden", "That request is not allowed.")
        if method not in methods:
            return _err(405, "method_not_allowed", "That method is not allowed here.")
        if guard and headers.get(GUARD_HEADER) != "1":
            return _err(403, "forbidden", "That request is not allowed.")
        return None

    def handle(self, method: str, path: str, headers, body: Optional[bytes], checked: bool = False) -> Reply:
        """One request in, (status, JSON payload) out. ``checked`` skips the gate (already run)."""
        if not checked:
            early = self.gate(method, path, headers)
            if early is not None:
                return early
        bare, _, query = path.partition("?")
        name, _methods, _helper, _guard, tail = _route(bare)  # type: ignore[misc]
        if body is not None and len(body) > _CAPS.get(name, CAP_DEFAULT):
            return _bad("That request is too large.")
        try:
            return getattr(self, "_r_" + name)(tail, query, body)
        except Exception as exc:  # noqa: BLE001 - class name only, never the message
            _log.error("request failed route=%s error=%s", name, type(exc).__name__)
            return _err(500, "error", "Something went wrong.")

    # page routes

    def _r_status(self, _tail, _query, _body) -> Reply:
        with self._cond:
            age = self._age()
            online = age is not None and age < OFFLINE_AFTER_S
        rev = self.store.rev
        return 200, {"helper": {"online": online, "last_seen_s": None if age is None else int(age)},
                     "indexed": rev > 0, "rev": rev}

    def _r_home(self, _tail, _query, _body) -> Reply:
        return 200, self.store.home()

    def _r_search(self, _tail, query, _body) -> Reply:
        q = (urllib.parse.parse_qs(query).get("q") or [""])[0]
        return 200, self.store.search(q.strip()[:Q_MAX])

    def _r_playlists(self, _tail, _query, _body) -> Reply:
        return 200, self.store.playlists()

    def _found(self, value) -> Reply:
        return (200, value) if value is not None else _err(404, "not_found", "Not found.")

    def _r_album(self, tail, _query, _body) -> Reply:
        return self._found(self.store.album(tail))

    def _r_playlist(self, tail, _query, _body) -> Reply:
        return self._found(self.store.playlist(tail))

    def _r_artist(self, tail, _query, _body) -> Reply:
        return self._found(self.store.artist(tail))

    def _r_pinned(self, _tail, _query, body) -> Reply:
        data = _json(body)
        if not isinstance(data, dict):
            return _bad()
        try:
            return 200, {"pinned": self.store.set_pinned(data.get("ids"))}
        except ValueError:
            return _bad()

    def _r_command(self, _tail, _query, body) -> Reply:
        command = clean_command(_json(body))
        if command is None:
            return _bad()
        return self.submit(command)

    # helper routes

    def _r_poll(self, _tail, query, _body) -> Reply:
        raw = (urllib.parse.parse_qs(query).get("after") or ["0"])[0]
        if not (raw.isascii() and raw.isdigit()) or len(raw) > 15:
            return _bad()
        return 200, {"commands": self.poll(int(raw), POLL_HOLD_S)}

    def _r_ack(self, _tail, _query, body) -> Reply:
        data = _json(body)
        if not isinstance(data, dict) or not _is_int(data.get("seq")) or not isinstance(data.get("ok"), bool):
            return _bad()
        code = data.get("code")
        if not (code is None or isinstance(code, str)):
            return _bad()
        self.ack(data["seq"], data["ok"], code)
        return 200, {"ok": True}

    def _r_state(self, _tail, _query, body) -> Reply:
        state = clean_state(_json(body))
        if state is None:
            return _bad()
        with self._cond:
            self._helper_state = state
            self._state_at = self._wall()
        return 200, {"ok": True}

    def _r_rev(self, _tail, _query, _body) -> Reply:
        return 200, {"rev": self.store.rev}

    def _r_index(self, _tail, _query, body) -> Reply:
        data = _json(body)
        if not isinstance(data, dict) or data.get("mode") not in ("full", "delta"):
            return _bad()
        try:
            rev = self.store.apply_full(data) if data["mode"] == "full" else self.store.apply_delta(data)
        except Resync:
            return _err(409, "resync", "The index is out of step. Send the full index.")
        except ValueError:
            return _bad()
        self._prune_covers()
        return 200, {"rev": rev}

    def _prune_covers(self) -> None:
        """Delete cover files no index entry references."""
        keep = self.store.cover_hashes()
        folder = self.public_dir / "covers"
        removed = 0
        try:
            names = os.listdir(folder)
        except OSError:
            return
        for name in names:
            match = _COVER_FILE.match(name)
            if match and match.group(1) not in keep:
                try:
                    os.unlink(folder / name)
                    removed += 1
                except OSError:
                    pass
        if removed:
            _log.info("covers pruned count=%d", removed)

    def _r_cover(self, tail, _query, body) -> Reply:
        if not _HASH.match(tail):
            return _bad()
        if not body or len(body) > CAP_COVER:
            return _bad("That cover is not valid.")
        if hashlib.sha1(body).hexdigest() != tail or body[:3] != b"\xff\xd8\xff":
            return _bad("That cover is not valid.")
        folder = self.public_dir / "covers"
        _ensure_public_dir(self.public_dir)
        _ensure_public_dir(folder)
        _write_public(folder / f"{tail}.jpg", body)
        _log.info("cover stored bytes=%d", len(body))
        return 200, {"ok": True}


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #


def _read_body(handler: BaseHTTPRequestHandler, cap: int, deadline_s: float):
    """(body, None) or (None, (status, payload)). Content-Length is required, all of the body
    must arrive within the deadline, and a body over the cap is refused unread."""
    raw = handler.headers.get("Content-Length")
    if raw is None:
        handler.close_connection = True
        return None, _err(411, "bad_request", "A Content-Length is required.")
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 10:
        handler.close_connection = True
        return None, _bad()
    length = int(raw)
    if length > cap:
        handler.close_connection = True
        return None, _bad("That request is too large.")
    deadline = time.monotonic() + deadline_s
    data = bytearray()
    try:
        while len(data) < length:
            left = deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout()
            handler.connection.settimeout(left)
            want = min(length - len(data), 65536)
            chunk = handler.rfile.read1(want) if hasattr(handler.rfile, "read1") else handler.rfile.read(want)
            if not chunk:
                handler.close_connection = True
                return None, _bad()
            data += chunk
    except (socket.timeout, TimeoutError, OSError):
        handler.close_connection = True
        return None, _err(408, "bad_request", "The request took too long.")
    return bytes(data), None


class _Handler(BaseHTTPRequestHandler):
    server_version = "snaphouse-music"
    #: Idle clients cannot hold a thread for ever.
    timeout = 30

    def _respond(self) -> None:
        app: MusicApp = self.server.app  # type: ignore[attr-defined]
        body: Optional[bytes] = None
        status, payload = 0, None
        early = app.gate(self.command, self.path, self.headers)
        if early is not None:
            self.close_connection = True
            status, payload = early
        elif self.command in ("POST", "PUT"):
            bare = self.path.split("?", 1)[0]
            deadline = INDEX_READ_DEADLINE_S if bare.endswith("/helper/index") else READ_DEADLINE_S
            body, failed = _read_body(self, body_cap(bare), deadline)
            if failed is not None:
                status, payload = failed
        if not status:
            status, payload = app.handle(self.command, self.path, self.headers, body, checked=True)
        out = json.dumps(payload).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Cache-Control", "no-store")
        if status == int(HTTPStatus.METHOD_NOT_ALLOWED):
            self.send_header("Allow", "GET, POST, PUT")
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _respond  # noqa: N815

    # No request line, path, header or body is ever written to a log.
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def log_request(self, code="-", size="-") -> None:
        pass

    def log_error(self, format: str, *args) -> None:  # noqa: A002
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        _log.error("request error=%s", type(exc).__name__)


def make_server(app: MusicApp, host: str, port: int) -> ThreadingHTTPServer:
    server = _Server((host, port), _Handler)
    server.app = app  # type: ignore[attr-defined]
    return server


def main(argv: Optional[List[str]] = None) -> int:
    from snaphouse.musicstore import MusicStore

    parser = argparse.ArgumentParser(description="The hub's music service (index, helper channel, state).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--state-dir", default="/var/lib/snaphouse/music")
    parser.add_argument("--public-dir", default="/var/lib/snaphouse/public/music")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    store = MusicStore(Path(args.state_dir))
    store.load()
    app = MusicApp(store, Path(args.state_dir), Path(args.public_dir))
    stop = threading.Event()

    def work() -> None:
        while not stop.is_set():
            try:
                app.tick()
            except Exception as exc:  # noqa: BLE001 - class name only
                _log.error("tick error=%s", type(exc).__name__)
            stop.wait(TICK_S)

    threading.Thread(target=work, daemon=True).start()
    server = make_server(app, args.host, args.port)
    _log.info("music service listening on %s:%s", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        stop.set()
        server.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
