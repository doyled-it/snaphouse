"""The hub's boards service: calendar settings API, calendar fetching, board data.

One loopback HTTP service (behind nginx at ``/api/boards/``) and one worker loop.
It owns the owner's private calendar links, fetches them, and publishes
``board-data.json`` for the frames (see ``snaphouse.boarddata``). LAN only; there
is no inbound access from the internet, and nginx tells the service where a
request came from in ``X-Snaphouse-Origin``.

Secrets and privacy rules (the design's security review items):

* The calendar links live in ``<state>/calendars.json``, mode 0600 in a 0700
  directory, written atomically. They are never logged, never in an error body and
  never returned by any route. A stored link is checked against the host allowlist
  again on every load, so an edited file cannot point the fetcher elsewhere.
* Every route (reads included) answers 403 unless the origin header is exactly
  ``home`` or ``member`` (a verified Cloudflare Access user). A missing header means the tunnel.
* Writes also need ``X-Snaphouse: 1`` and have a 64 KB body cap.
* Nothing logs a link, a title, a header or a body. Log lines carry calendar ids,
  counts, a fixed failure code and an HTTP status class, and a bare exception
  class name for anything unexpected (never its message).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import socket
import sys
import time
import tempfile
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone, tzinfo
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from snaphouse import bambu, boarddata, boardspec, claudefeed, icscal

DEFAULT_PORT = 8785
GUARD_HEADER = "X-Snaphouse"
ORIGIN_HEADER = "X-Snaphouse-Origin"
FEED_HEADER = "X-Snaphouse-Feed"
FEED_PATH = "/api/boards/feed"
FEED_STATUS_PATH = "/api/boards/feed/status"
#: The whole body of a feed post must arrive within this many seconds.
FEED_READ_DEADLINE_S = 5.0
#: One cap for the service and for a board's calendar option (boardspec).
MAX_CALENDARS = boardspec.CALENDARS_MAX
FETCH_EVERY_S = 300
STAGGER_S = 20
BACKOFF_FIRST_S = 60
STALE_AFTER_S = 1800
TICK_S = 5
#: The printer block's as_of is moved on at most this often while its shown values are unchanged.
PRINTER_AS_OF_STEP_S = 60
MAX_BODY_BYTES = 64 * 1024
_MAX_DRAIN_BYTES = 1024 * 1024

_log = logging.getLogger("snaphouse.boards")

_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_ID = re.compile(r"^cal-\d{1,6}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_HOME_ONLY = "Calendars can only be used from the home Wi-Fi."


class ApiError(Exception):
    """A refusal with an HTTP status and a plain sentence the page shows as written."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _same_calendar(a: str, b: str) -> bool:
    """True when two links name one calendar: host case, a trailing slash and query order
    do not matter. Pure comparison; it never logs or returns either link."""

    def key(link: str):
        parts = urllib.parse.urlsplit(link.strip())
        return ((parts.hostname or "").lower(), parts.path.rstrip("/"),
                tuple(sorted(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))))

    return key(a) == key(b)


def house_zone(localtime: Path = Path("/etc/localtime")) -> tzinfo:
    """The system time zone from ``/etc/localtime``, UTC when it cannot be read."""
    try:
        real = os.path.realpath(localtime)
        marker = "zoneinfo/"
        if marker in real:
            return ZoneInfo(real.split(marker, 1)[1])
    except Exception:  # noqa: BLE001 - fall through to reading the file itself
        pass
    try:
        with open(localtime, "rb") as handle:
            return ZoneInfo.from_file(handle)
    except Exception:  # noqa: BLE001
        return timezone.utc


class _Cal:
    """One calendar: its stored entry and what the worker has learned about it."""

    def __init__(self, entry: dict, next_due: datetime) -> None:
        self.id: str = entry["id"]
        self.kind: str = entry["kind"]
        self.link: str = entry["link"]
        self.added: str = entry["added"]
        self.override: Optional[str] = entry["color"]
        self.own_color: Optional[str] = None
        self.events: List[icscal.Event] = []
        self.last_ok: Optional[datetime] = None
        self.ok = False
        self.failures = 0
        self.next_due = next_due
        self.inflight = False

    def entry(self) -> dict:
        return {"id": self.id, "kind": self.kind, "link": self.link, "added": self.added, "color": self.override}


class BoardsService:
    def __init__(
        self,
        *,
        state_dir: Path,
        public_dir: Path,
        homebody_path: Path,
        fetcher: Callable[[str], bytes] = icscal.fetch,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        tz: Optional[tzinfo] = None,
        pool=None,
        reader_factory: Optional[Callable[[Path], object]] = None,
        feed_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._state_dir = Path(state_dir)
        self._store_path = self._state_dir / "calendars.json"
        self._out_path = Path(public_dir) / "board-data.json"
        self._homebody_path = Path(homebody_path)
        self._fetcher = fetcher
        self._now = now
        self._tz = tz or timezone.utc
        self._pool = pool if pool is not None else ThreadPoolExecutor(max_workers=MAX_CALENDARS)
        self._lock = threading.RLock()
        self._writer = boarddata.Writer(self._out_path)
        self._previous = boarddata.load_previous(self._out_path)
        self._homebody: Optional[dict] = None
        self._homebody_key: Optional[Tuple[int, int]] = None
        self._homebody_seen = False
        self._started = now()
        self._next_id = 1
        self._cals: Dict[str, _Cal] = {}
        self._reader_factory = reader_factory or (lambda state_dir: bambu.PrinterReader(state_dir))
        self._reader = None
        self._printer_stamp: Optional[tuple] = None
        self._retiring = None  # a stopped reader whose thread is still winding down
        self._printer_pub: Optional[tuple] = None
        self._feed_rate = claudefeed.RateLimit(feed_clock)
        self._feed_lock = threading.Lock()
        self._claude_pub: Optional[tuple] = None
        self._ensure_state_dir()
        self._claude: Optional[claudefeed.Record] = claudefeed.load_store(self._state_dir)
        self._load()

    # ------------------------------------------------------------------ #
    # Store
    # ------------------------------------------------------------------ #

    def _ensure_state_dir(self) -> None:
        self._state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self._state_dir, 0o700)
        except OSError:
            pass

    def _load(self) -> None:
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict) or not isinstance(raw.get("calendars"), list):
            return
        today = self._now().astimezone(self._tz).date().isoformat()
        highest = 0
        for item in raw["calendars"]:
            if not isinstance(item, dict) or len(self._cals) >= MAX_CALENDARS:
                continue
            cid, link = item.get("id"), item.get("link")
            if not isinstance(cid, str) or not _ID.match(cid) or cid in self._cals:
                continue
            try:
                kind = icscal.check_link(link)
            except icscal.LinkRefused:
                continue
            added = item.get("added")
            color = item.get("color")
            entry = {
                "id": cid,
                "kind": kind,
                "link": link.strip(),
                "added": added if isinstance(added, str) and _DATE.match(added) else today,
                "color": color.lower() if isinstance(color, str) and _COLOR.match(color) else None,
            }
            index = len(self._cals)
            self._cals[cid] = _Cal(entry, self._started + timedelta(seconds=index * STAGGER_S))
            highest = max(highest, int(cid[4:]))
        stored_next = raw.get("next_id")
        self._next_id = max(highest + 1, stored_next if isinstance(stored_next, int) and stored_next > 0 else 1)

    def _save(self) -> None:
        doc = {
            "version": 1,
            "next_id": self._next_id,
            "calendars": [c.entry() for c in sorted(self._cals.values(), key=_order)],
        }
        fd, tmp = tempfile.mkstemp(prefix=".calendars.", dir=str(self._state_dir))
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(json.dumps(doc, indent=1).encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._store_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------ #
    # API operations (each returns the full calendar list)
    # ------------------------------------------------------------------ #

    def _stale(self, cal: _Cal, now: datetime) -> bool:
        reference = cal.last_ok or self._started
        return (now - reference).total_seconds() > STALE_AFTER_S

    def _row(self, cal: _Cal) -> dict:
        if cal.override:
            color, source = cal.override, "owner"
        elif cal.own_color:
            color, source = cal.own_color, "calendar"
        else:
            color, source = None, None
        last_ok = cal.last_ok.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if cal.last_ok else None
        return {
            "id": cal.id, "kind": cal.kind, "added": cal.added, "color": color,
            "color_source": source, "ok": cal.ok, "last_ok": last_ok,
        }

    def list_calendars(self) -> List[dict]:
        with self._lock:
            return [self._row(c) for c in sorted(self._cals.values(), key=_order)]

    @staticmethod
    def _check_color(color) -> Optional[str]:
        if color is None:
            return None
        if isinstance(color, str) and _COLOR.match(color):
            return color.lower()
        raise ApiError(400, "The color must look like #rrggbb.")

    def add_calendar(self, link, color=None) -> List[dict]:
        try:
            kind = icscal.check_link(link)
        except icscal.LinkRefused as exc:
            raise ApiError(400, str(exc)) from None
        link = link.strip()
        color = self._check_color(color)
        with self._lock:
            if len(self._cals) >= MAX_CALENDARS:
                raise ApiError(409, "Six calendars at most. Remove one first.")
            if any(_same_calendar(c.link, link) for c in self._cals.values()):
                raise ApiError(409, "That calendar is already added.")
        parsed = self._confirm(link)
        now = self._now()
        with self._lock:
            if len(self._cals) >= MAX_CALENDARS:
                raise ApiError(409, "Six calendars at most. Remove one first.")
            # Checked again: two requests for one link can both pass the first check
            # while their confirming fetches run.
            if any(_same_calendar(c.link, link) for c in self._cals.values()):
                raise ApiError(409, "That calendar is already added.")
            cid = f"cal-{self._next_id}"
            entry = {"id": cid, "kind": kind, "link": link,
                     "added": now.astimezone(self._tz).date().isoformat(), "color": color}
            cal = _Cal(entry, now + timedelta(seconds=FETCH_EVERY_S))
            cal.events, cal.own_color, cal.last_ok, cal.ok = parsed.events, parsed.color, now, True
            self._cals[cid] = cal
            self._next_id += 1
            try:
                self._save()
            except OSError:
                del self._cals[cid]
                self._next_id -= 1
                _log.error("could not save the calendar list")
                raise ApiError(500, "Could not save the calendar. Try again.") from None
            rows = self.list_calendars()
        _log.info("calendar %s added events=%d", cid, len(parsed.events))
        return rows

    def _confirm(self, link: str) -> icscal.ParsedCalendar:
        """Fetch once and require a real calendar. Errors carry fixed sentences only."""
        try:
            body = self._fetcher(link)
        except icscal.FetchError as exc:
            _log.info("calendar check failed code=%s class=%s", exc.code, exc.status_class)
            raise ApiError(502, str(exc)) from None
        except Exception as exc:  # noqa: BLE001 - never put its message anywhere
            _log.info("calendar check failed error=%s", type(exc).__name__)
            raise ApiError(502, "The calendar service could not be reached.") from None
        parsed = icscal.parse_calendar(body, now=self._now(), tz=self._tz)
        if not parsed.valid:
            raise ApiError(422, "That link did not give a calendar. Check it and try again.")
        return parsed

    def remove_calendar(self, cid) -> List[dict]:
        with self._lock:
            if cid not in self._cals:
                raise ApiError(404, "There is no such calendar.")
            cal = self._cals.pop(cid)
            try:
                self._save()
            except OSError:
                self._cals[cid] = cal
                raise ApiError(500, "Could not save the change. Try again.") from None
            return self.list_calendars()

    def set_color(self, cid, color) -> List[dict]:
        with self._lock:
            if cid not in self._cals:
                raise ApiError(404, "There is no such calendar.")
            color = self._check_color(color)
            cal = self._cals[cid]
            before = cal.override
            cal.override = color
            try:
                self._save()
            except OSError:
                cal.override = before
                raise ApiError(500, "Could not save the change. Try again.") from None
            return self.list_calendars()

    # ------------------------------------------------------------------ #
    # Worker
    # ------------------------------------------------------------------ #

    def tick(self) -> None:
        """One pass: start due fetches, read homebody if it changed, publish."""
        now = self._now()
        due: List[Tuple[str, str]] = []
        with self._lock:
            for cal in sorted(self._cals.values(), key=_order):
                if cal.next_due <= now and not cal.inflight:
                    cal.inflight = True
                    due.append((cal.id, cal.link))
        for cid, link in due:
            self._pool.submit(self._refresh, cid, link)
        self._poll_homebody()
        self._sync_printer()
        self._publish()

    def stop(self) -> None:
        """Stop the printer reader (the worker threads are daemons)."""
        reader, self._reader = self._reader, None
        if reader is not None:
            reader.stop()

    def _sync_printer(self) -> None:
        """Start the reader when printer.json appears and stop it when it goes away."""
        if self._retiring is not None:
            if getattr(self._retiring, "alive", lambda: False)():
                return  # never run two readers at once: they would both write the pin and state
            self._retiring = None
        configured = bambu.printer_configured(self._state_dir)
        stamp = bambu.printer_stamp(self._state_dir)
        if configured and self._reader is not None and stamp != self._printer_stamp:
            # `setup` replaced the settings (a new address, serial or code): connect afresh.
            old = self._reader
            self.stop()
            if old is not None and getattr(old, "alive", lambda: False)():
                self._retiring = old
            self._printer_pub = None
            _log.info("printer settings changed, restarting the reader")
            if self._retiring is not None:
                return
        if configured and self._reader is None:
            try:
                reader = self._reader_factory(self._state_dir)
                reader.start()
                self._reader = reader
                self._printer_stamp = stamp
                _log.info("printer reader started")
            except Exception as exc:  # noqa: BLE001 - class name only
                _log.error("printer reader could not start error=%s", type(exc).__name__)
        elif not configured and self._reader is not None:
            self.stop()
            self._printer_pub = None
            _log.info("printer reader stopped")

    def _printer_input(self) -> Optional[tuple]:
        """What the printer block shows: published when its values change, as_of at most each minute."""
        if self._reader is None:
            return None
        try:
            as_of, data = self._reader.snapshot()
        except Exception as exc:  # noqa: BLE001 - never blanks another block
            _log.error("printer snapshot error=%s", type(exc).__name__)
            return (None, None)
        pub = self._printer_pub
        if pub is None or data != pub[1] or (
            as_of is not None and (pub[0] is None or (as_of - pub[0]).total_seconds() >= PRINTER_AS_OF_STEP_S)
        ):
            self._printer_pub = pub = (as_of, data)
        return pub

    # ------------------------------------------------------------------ #
    # Claude usage feed
    # ------------------------------------------------------------------ #

    def feed_post(self, provided, raw: bytes) -> dict:
        """One authenticated post from the Mac. Errors are fixed sentences; nothing is logged but counts."""
        secret = claudefeed.read_secret(self._state_dir)
        if secret is None:
            raise ApiError(404, "The feed is not set up.")
        # A request with no secret header is refused alike but never counted: any web page
        # can make a browser send one, and it must not be able to lock the Mac out.
        if not provided:
            _log.warning("feed post refused status=403")
            raise ApiError(403, "That request is not allowed.")
        with self._feed_lock:
            if self._feed_rate.blocked():
                _log.warning("feed post refused status=429")
                raise ApiError(429, "Too many wrong tries. Try again in a minute.")
            if not claudefeed.secret_matches(secret, provided):
                self._feed_rate.wrong()
                _log.warning("feed post refused status=403")
                raise ApiError(403, "That request is not allowed.")
        try:
            limits = claudefeed.parse_body(raw)
        except claudefeed.FeedError as exc:
            _log.info("feed post refused status=%d", exc.status)
            raise ApiError(exc.status, exc.message) from None
        received = self._now()
        with self._lock:
            try:
                claudefeed.save_store(self._state_dir, received, limits)
            except OSError:
                _log.error("could not save the feed document")
                raise ApiError(500, "Could not save the feed. Try again.") from None
            self._claude = claudefeed.Record(received, limits)
        _log.info("feed post accepted limits=%d", len(limits or []))
        return {"ok": True}

    def feed_status(self) -> dict:
        """For the settings page: no secret and no values."""
        record = self._claude
        age = None if record is None else max(int((self._now() - record.received).total_seconds()), 0)
        return {"configured": claudefeed.read_secret(self._state_dir) is not None, "last_post_age_s": age}

    def _claude_input(self) -> Optional[tuple]:
        """What the claude block shows: republished when a shown value changes, as_of at most each minute."""
        record = self._claude
        if record is None:
            return None
        try:
            data = claudefeed.shown(record.limits)
        except Exception as exc:  # noqa: BLE001 - blanks the claude block only
            _log.error("claude block error=%s", type(exc).__name__)
            return (None, None)
        pub = self._claude_pub
        if pub is None or data != pub[1] or (record.received - pub[0]).total_seconds() >= claudefeed.AS_OF_STEP_S:
            self._claude_pub = pub = (record.received, data)
        return pub

    def _refresh(self, cid: str, link: str) -> None:
        parsed: Optional[icscal.ParsedCalendar] = None
        try:
            body = self._fetcher(link)
            parsed = icscal.parse_calendar(body, now=self._now(), tz=self._tz)
            failure = None if parsed.valid else "parse"
            status_class = None
        except icscal.FetchError as exc:
            failure, status_class = exc.code, exc.status_class
        except Exception as exc:  # noqa: BLE001 - class name only, never the message
            failure, status_class = f"error-{type(exc).__name__}", None
        now = self._now()
        with self._lock:
            cal = self._cals.get(cid)
            if cal is None:
                return
            cal.inflight = False
            if failure is None and parsed is not None:
                cal.events, cal.own_color, cal.last_ok = parsed.events, parsed.color, now
                cal.ok, cal.failures = True, 0
                cal.next_due = now + timedelta(seconds=FETCH_EVERY_S)
                _log.info("calendar %s ok events=%d%s", cid, len(parsed.events),
                          " budget=hit" if parsed.truncated else "")
            else:
                cal.ok = False
                cal.failures += 1
                wait = min(FETCH_EVERY_S, BACKOFF_FIRST_S * 2 ** (cal.failures - 1))
                cal.next_due = now + timedelta(seconds=wait)
                _log.warning("calendar %s failed code=%s class=%s", cid, failure, status_class)

    def _poll_homebody(self) -> None:
        try:
            st = os.stat(self._homebody_path)
            key: Optional[Tuple[int, int]] = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if self._homebody_seen and key == self._homebody_key:
            return
        self._homebody_seen, self._homebody_key = True, key
        self._homebody = boarddata.load_homebody(self._homebody_path) if key else None

    def _publish(self) -> None:
        now = self._now()
        with self._lock:
            views = [
                boarddata.CalendarView(
                    id=c.id, kind=c.kind, color=c.override or c.own_color,
                    stale=self._stale(c, now), events=list(c.events), last_ok=c.last_ok,
                )
                for c in sorted(self._cals.values(), key=_order)
            ]
        doc = boarddata.build_document(
            boarddata.Context(now=now, homebody=self._homebody, calendars=views,
                              previous=self._previous, tz=self._tz, printer=self._printer_input(),
                              claude=self._claude_input())
        )
        self._previous = doc
        self._writer.publish(doc)


def _order(cal: _Cal) -> int:
    return int(cal.id[4:])


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #


class BoardsApp:
    """Routes a request to the service. Pure: headers and body in, status and JSON out."""

    def __init__(self, service: BoardsService) -> None:
        self.service = service

    def handle(self, method: str, path: str, headers, body: Optional[bytes]) -> Tuple[int, object]:
        if (headers.get(ORIGIN_HEADER) or "").strip() not in ("home", "member"):
            return 403, {"error": _HOME_ONLY}
        path = path.split("?", 1)[0]
        if path == FEED_PATH:
            if method != "POST":
                return 405, {"error": "That method is not allowed here."}
            return self._run(lambda _d: self.service.feed_post(headers.get(FEED_HEADER), body or b""), None)
        if path == FEED_STATUS_PATH:
            if method != "GET":
                return 405, {"error": "That method is not allowed here."}
            return self._run(lambda _d: self.service.feed_status(), None)
        reads = {"/api/boards/calendars": self._list}
        writes = {
            "/api/boards/calendars/add": self._add,
            "/api/boards/calendars/remove": self._remove,
            "/api/boards/calendars/color": self._color,
        }
        if path not in reads and path not in writes:
            return 404, {"error": "Not found."}
        if method == "GET" and path in reads:
            return self._run(reads[path], None)
        if method == "POST" and path in writes:
            if headers.get(GUARD_HEADER) != "1":
                return 403, {"error": "That request is not allowed."}
            data = self._json(body)
            if data is None:
                return 400, {"error": "The request body must be a JSON object."}
            return self._run(writes[path], data)
        return 405, {"error": "That method is not allowed here."}

    def _run(self, fn, data) -> Tuple[int, object]:
        try:
            return 200, fn(data)
        except ApiError as exc:
            return exc.status, {"error": exc.message}
        except Exception as exc:  # noqa: BLE001 - class name only
            _log.error("request failed error=%s", type(exc).__name__)
            return 500, {"error": "Something went wrong."}

    @staticmethod
    def _json(body: Optional[bytes]) -> Optional[dict]:
        if not body:
            return None
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _list(self, _data):
        return self.service.list_calendars()

    def _add(self, data):
        return self.service.add_calendar(data.get("link"), data.get("color"))

    def _remove(self, data):
        cid = data.get("id")
        if not isinstance(cid, str):
            raise ApiError(400, "The id must be text.")
        return self.service.remove_calendar(cid)

    def _color(self, data):
        cid = data.get("id")
        if not isinstance(cid, str) or "color" not in data:
            raise ApiError(400, "The body must carry an id and a color (or null).")
        return self.service.set_color(cid, data["color"])


def _read_body(handler: BaseHTTPRequestHandler) -> Optional[bytes]:
    """The body, or None when it is over the cap. Drains it so the reply is not reset."""
    try:
        length = max(int(handler.headers.get("Content-Length") or 0), 0)
    except ValueError:
        return b""
    if length > _MAX_DRAIN_BYTES:
        return None
    data = handler.rfile.read(length) if length else b""
    return data if len(data) <= MAX_BODY_BYTES else None


def _read_feed_body(handler: BaseHTTPRequestHandler) -> Tuple[Optional[bytes], Optional[Tuple[int, dict]]]:
    """A feed body: Content-Length required, 4 KB at most, all of it within the deadline.

    Returns (body, None) or (None, (status, payload)). An unread body closes the connection.
    """
    raw = handler.headers.get("Content-Length")
    if raw is None:
        handler.close_connection = True
        return None, (411, {"error": "A Content-Length is required."})
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 9:
        handler.close_connection = True
        return None, (400, {"error": claudefeed.BAD_BODY})
    try:
        length = int(raw)
    except ValueError:
        handler.close_connection = True
        return None, (400, {"error": claudefeed.BAD_BODY})
    if length > claudefeed.MAX_BODY_BYTES:
        handler.close_connection = True
        return None, (413, {"error": "That request is too large."})
    deadline = time.monotonic() + FEED_READ_DEADLINE_S
    data = b""
    try:
        while len(data) < length:
            left = deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout()
            handler.connection.settimeout(left)
            chunk = handler.rfile.read1(min(length - len(data), 1024)) if hasattr(handler.rfile, "read1") \
                else handler.rfile.read(min(length - len(data), 1024))
            if not chunk:
                handler.close_connection = True
                return None, (400, {"error": claudefeed.BAD_BODY})
            data += chunk
    except (socket.timeout, TimeoutError, OSError):
        handler.close_connection = True
        return None, (408, {"error": "The request took too long."})
    return data, None


class _Handler(BaseHTTPRequestHandler):
    server_version = "snaphouse-boards"
    #: Idle clients cannot hold a thread for ever.
    timeout = 30

    def _respond(self) -> None:
        early: Optional[Tuple[int, dict]] = None
        if self.path.split("?", 1)[0] == FEED_PATH and self.command == "POST":
            if (self.headers.get(ORIGIN_HEADER) or "").strip() not in ("home", "member"):
                self.close_connection = True
                early, body = (403, {"error": _HOME_ONLY}), None
            else:
                body, early = _read_feed_body(self)
        else:
            body = _read_body(self)
        if early is not None:
            status, payload = early
        elif body is None:
            status, payload = 400, {"error": "That request is too large."}
        else:
            status, payload = self.server.app.handle(self.command, self.path, self.headers, body)  # type: ignore[attr-defined]
        out = json.dumps(payload).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Cache-Control", "no-store")
        if status == int(HTTPStatus.METHOD_NOT_ALLOWED):
            self.send_header("Allow", "GET, POST")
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


def make_server(app: BoardsApp, host: str, port: int) -> ThreadingHTTPServer:
    server = _Server((host, port), _Handler)
    server.app = app  # type: ignore[attr-defined]
    return server


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="The hub's boards service (calendars and board-data.json).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--state-dir", default="/var/lib/snaphouse/boards")
    parser.add_argument("--public-dir", default="/var/lib/snaphouse/public/boards")
    parser.add_argument("--homebody", default="/var/lib/snaphouse/public/homebody/homebody.json")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    service = BoardsService(
        state_dir=Path(args.state_dir), public_dir=Path(args.public_dir),
        homebody_path=Path(args.homebody), tz=house_zone(),
    )
    stop = threading.Event()

    def work() -> None:
        while not stop.is_set():
            try:
                service.tick()
            except Exception as exc:  # noqa: BLE001 - class name only
                _log.error("tick error=%s", type(exc).__name__)
            stop.wait(TICK_S)

    threading.Thread(target=work, daemon=True).start()
    server = make_server(BoardsApp(service), args.host, args.port)
    _log.info("boards service listening on %s:%s", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        stop.set()
        service.stop()
        server.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
