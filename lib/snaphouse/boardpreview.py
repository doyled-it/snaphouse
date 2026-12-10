"""The hub's live board preview service.

``POST /api/board-preview`` takes an unsaved board draft (``{"layout", "slots"}``) and
answers a PNG of how the frame would draw it right now, from the hub's live data. The
drawing is nightstand's own ``render_preview``, pinned in the hub extra. Loopback only,
behind nginx, home or member origin only. The contract is in ``docs/cross-repo-features.md``.

This module must not import ``snaphouse.boards``: that links the secrets module, and this
service has no business near it. It reads two world-readable files and writes nothing.

Logs carry counts, status classes and timings only. Never a board name, option, event
title, value, forecast or coordinate.

Known limits:
- The forecast fetch ends within about 15 s: DNS and the TLS handshake each get one 5 s
  socket timeout, then the body is read in chunks against a 5 s total deadline. After that
  the worker ends and releases the one fetch slot. A request waits at most the preview
  deadline, and a result that lands later is kept for the next request.
- A cache-hit request can wait up to the preview deadline when the held forecast has
  expired, and the one fetch slot is global, so a changed city waits behind a stuck fetch.
- A refresh that fails replaces a still-useful forecast with "no forecast" for 60 s.
"""

from __future__ import annotations

import argparse
import collections
import io
import json
import logging
import math
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, tzinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from snaphouse import boardspec

_log = logging.getLogger("snaphouse.boardpreview")

DEFAULT_PORT = 8787
ROUTE = "/api/board-preview"
MAX_BODY_BYTES = 4096
READ_DEADLINE_S = 5.0
MAX_SLOTS = 8
MAX_DEPTH = 5  # "under 6": an object, slots, a slot, its options, a list in them
BUSY_WAIT_S = 2.0
RATE_PER_S = 6.0
BURST = 12
CACHE_SIZE = 32
BUCKET_MINUTES = 15

FORECAST_HOST = "api.open-meteo.com"
FORECAST_TTL_S = 15 * 60
FORECAST_FAIL_TTL_S = 60
FORECAST_MAX_BYTES = 64 * 1024
FORECAST_DEADLINE_S = 5.0
BOARD_DATA_MAX_BYTES = 2 * 1024 * 1024
FRAME_CONTROL_MAX_BYTES = 256 * 1024
USER_AGENT = "snaphouse (+https://github.com/doyled-it/snaphouse)"

SENTENCE_HOME_ONLY = "Live preview only works on the home Wi-Fi."
SENTENCE_BUSY = "Busy. Try again in a moment."
SENTENCE_RATE = "Too many previews. Try again in a moment."
SENTENCE_BAD_BODY = "That is not a valid board."
SENTENCE_TOO_LARGE = "That request is too large."
SENTENCE_FAILED = "The preview could not be drawn."


class Busy(Exception):
    """Another render is running and did not finish within the wait."""


class _BadBody(ValueError):
    """The body is not an acceptable draft document (sentence is fixed, never the input)."""


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #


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


def clock_bucket(now: datetime) -> str:
    """The 15 minute bucket of ``now``, with its UTC offset so a DST change cannot collide."""
    floored = now.replace(minute=now.minute // BUCKET_MINUTES * BUCKET_MINUTES, second=0, microsecond=0)
    return floored.isoformat()


def data_version(path: Path) -> Optional[tuple]:
    """A cheap version of a file: (mtime_ns, size, inode), or None when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _read_json_file(path: Path, limit: int) -> object:
    """The decoded JSON in ``path``, or None for anything wrong with it."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(limit + 1)
        if len(raw) > limit:
            return None
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _reject_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _BadBody()
        out[key] = value
    return out


def _reject_constant(_name):
    raise _BadBody()


def _depth(value, level: int = 1) -> int:
    if isinstance(value, dict):
        return max([level] + [_depth(v, level + 1) for v in value.values()])
    if isinstance(value, list):
        return max([level] + [_depth(v, level + 1) for v in value])
    return level - 1 if level > 1 else 0


def parse_draft_body(body: bytes) -> dict:
    """Decode and validate a request body into a cleaned draft.

    Raises ``_BadBody`` for the JSON problems and ``boardspec.BoardSpecError`` for the
    draft's own rules; neither message ever contains the input.
    """
    try:
        document = json.loads(
            body.decode("utf-8"), object_pairs_hook=_reject_pairs, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        raise _BadBody() from None
    if not isinstance(document, dict):
        raise _BadBody()
    if _depth(document) > MAX_DEPTH:
        raise _BadBody()
    slots = document.get("slots")
    if isinstance(slots, list) and len(slots) > MAX_SLOTS:
        raise boardspec.BoardSpecError("A board has at most 8 slots.")
    return boardspec.validate_draft(document)


def _location(raw: object) -> Optional[tuple]:
    """(latitude, longitude, timezone) from a published ``weather_location``, or None."""
    if not isinstance(raw, dict):
        return None
    lat, lon, tz = raw.get("latitude"), raw.get("longitude"), raw.get("timezone")
    for number, bound in ((lat, 90), (lon, 180)):
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            return None
        if not math.isfinite(number) or abs(number) > bound:
            return None
    if tz is not None and (not isinstance(tz, str) or len(tz) > 64):
        return None
    return (float(lat), float(lon), tz)


def _png(image) -> bytes:
    """A small palette PNG of an 800x480 render. Deterministic for the same pixels."""
    from PIL import Image

    palette = image.convert("RGB").convert("P", palette=Image.Palette.ADAPTIVE, colors=8)
    out = io.BytesIO()
    palette.save(out, format="PNG", optimize=True)
    return out.getvalue()


# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #


class TokenBucket:
    """A global bucket: ``rate`` tokens a second up to ``burst``."""

    def __init__(self, rate: float, burst: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._rate, self._burst, self._clock = float(rate), float(burst), clock
        self._tokens = float(burst)
        self._last = clock()
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            now = self._clock()
            self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
            self._last = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            return False


class ImageCache:
    """The last ``size`` replies, oldest dropped first."""

    def __init__(self, size: int) -> None:
        self._size = size
        self._items: "collections.OrderedDict[object, object]" = collections.OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            value = self._items.get(key)
            if value is not None:
                self._items.move_to_end(key)
            return value

    def put(self, key, value) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)


# --------------------------------------------------------------------------- #
# Forecast
# --------------------------------------------------------------------------- #


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error, never a second request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _forecast_url_ok(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        return (
            parts.scheme == "https"
            and parts.netloc == FORECAST_HOST
            and parts.hostname == FORECAST_HOST
            and parts.port is None
            and parts.username is None
        )
    except ValueError:
        return False


def fetch_forecast_bytes(
    url: str,
    opener=None,
    *,
    monotonic: Callable[[], float] = time.monotonic,
    deadline_s: float = FORECAST_DEADLINE_S,
    max_bytes: int = FORECAST_MAX_BYTES,
) -> Optional[bytes]:
    """The forecast body, or None. https to exactly ``api.open-meteo.com``, no redirects."""
    if not _forecast_url_ok(url):
        return None
    opener = opener or urllib.request.build_opener(NoRedirect)
    started = monotonic()
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with opener.open(request, timeout=deadline_s) as response:
            if getattr(response, "status", 200) != 200:
                return None
            data = b""
            while len(data) <= max_bytes:
                if monotonic() - started > deadline_s:
                    return None
                chunk = response.read1(min(8192, max_bytes + 1 - len(data)))
                if not chunk:
                    break
                data += chunk
            if len(data) > max_bytes:
                return None
            return data
    except Exception:  # noqa: BLE001 - any failure, HTTPException included, is "no forecast"
        return None


def _default_fetch_forecast(lat: float, lon: float, tz: Optional[str]) -> Optional[bytes]:
    from nightstand import preview

    return fetch_forecast_bytes(preview.forecast_url(lat, lon, tz))


def _default_renderer(*args, **kwargs):
    from nightstand import preview

    return preview.render_preview(*args, **kwargs)


def _default_revision() -> str:
    from nightstand import preview

    return preview.render_revision()[:12]


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #


class PreviewService:
    """Reads the live files, renders, and caches. Writes nothing."""

    def __init__(
        self,
        board_data_path: Path,
        frame_control_path: Path,
        clock: Callable[[], datetime],
        zone: tzinfo,
        fetch_forecast: Optional[Callable[[float, float, Optional[str]], Optional[bytes]]] = None,
        renderer: Optional[Callable] = None,
        revision: Optional[str] = None,
        busy_wait_s: float = BUSY_WAIT_S,
        monotonic: Callable[[], float] = time.monotonic,
        forecast_deadline_s: float = FORECAST_DEADLINE_S,
        thread_factory: Callable = threading.Thread,
    ) -> None:
        self._thread_factory = thread_factory
        self._monotonic = monotonic
        self._forecast_deadline_s = forecast_deadline_s
        self._board_data_path = Path(board_data_path)
        self._frame_control_path = Path(frame_control_path)
        self._clock, self._zone = clock, zone
        self._fetch_forecast = fetch_forecast or _default_fetch_forecast
        self._renderer = renderer or _default_renderer
        self._revision = revision
        self._busy_wait_s = busy_wait_s
        self._lock = threading.Lock()
        self._cache = ImageCache(CACHE_SIZE)
        self._forecasts: dict = {}
        self._forecast_lock = threading.Lock()
        self._flight = threading.Lock()

    def _renderer_id(self) -> str:
        if self._revision is None:
            try:
                self._revision = _default_revision()
            except Exception:  # noqa: BLE001 - a header value, never worth a failure
                self._revision = "unknown"
        return self._revision

    def _forecast_entry(self, location: tuple) -> tuple:
        """(decoded forecast or None, version) for ``location``. Never raises, never holds the render lock.

        Held 15 minutes on success and 60 s on failure, aged on the monotonic clock. One fetch
        at a time runs in a worker thread that this call waits on for at most the deadline; a
        request that finds a fetch in flight uses the held entry (or none).
        """
        with self._forecast_lock:
            held = self._forecasts.get(location)
            if held is not None and self._monotonic() - held[0] < held[2]:
                return self._entry_view(held)
        if not self._flight.acquire(blocking=False):
            return self._entry_view(held)
        done = threading.Event()

        def work() -> None:
            try:
                try:
                    raw = self._fetch_forecast(*location)
                except Exception:  # noqa: BLE001
                    raw = None
                decoded = None
                if isinstance(raw, (bytes, bytearray)):
                    try:
                        decoded = json.loads(bytes(raw).decode("utf-8"))
                    except (ValueError, RecursionError):
                        decoded = None
                ttl = FORECAST_TTL_S if decoded is not None else FORECAST_FAIL_TTL_S
                with self._forecast_lock:
                    self._forecasts[location] = (self._monotonic(), decoded, ttl)
            finally:
                done.set()
                self._flight.release()

        try:
            self._thread_factory(target=work, name="forecast-fetch", daemon=True).start()
        except Exception:  # noqa: BLE001 - no thread means no fetch, and the slot must not stay taken
            self._flight.release()
            return self._entry_view(held)
        if not done.wait(self._forecast_deadline_s):
            return self._entry_view(held)
        with self._forecast_lock:
            return self._entry_view(self._forecasts.get(location))

    @staticmethod
    def _entry_view(entry: Optional[tuple]) -> tuple:
        if entry is None or entry[1] is None:
            return None, "none"
        return entry[1], entry[0]

    def render(self, draft: dict) -> tuple[bytes, dict]:
        """PNG bytes and the ``X-Board-Preview`` info for a cleaned draft. May raise ``Busy``."""
        started = time.monotonic()
        now = self._clock().astimezone(self._zone)
        weather_slots = [i for i, s in enumerate(draft["slots"]) if s and s["block"] == "weather"]
        location = None
        if weather_slots:
            location = _location(self._weather_location_raw())
        forecast, forecast_version = None, "none"
        if location is not None:
            forecast, forecast_version = self._forecast_entry(location)
        key = (
            json.dumps(draft, sort_keys=True, separators=(",", ":")),
            data_version(self._board_data_path),
            clock_bucket(now),
            location,
            forecast_version,
        )
        hit = self._cache.get(key)
        if hit is not None:
            _log.info("preview cache=hit ms=%d", (time.monotonic() - started) * 1000)
            return hit
        if not self._lock.acquire(timeout=self._busy_wait_s):
            raise Busy()
        try:
            hit = self._cache.get(key)
            if hit is not None:
                return hit
            board_data = _read_json_file(self._board_data_path, BOARD_DATA_MAX_BYTES)
            if not isinstance(board_data, dict):
                board_data = None
            result = self._renderer(draft, board_data, forecast, now, self._zone)
            png = _png(result.image)
            states = list(result.slots)
            if weather_slots and location is None:
                for index in weather_slots:
                    states[index] = "none"
            info = {"renderer": self._renderer_id(), "at": now.isoformat(), "slots": states}
            value = (png, info)
            self._cache.put(key, value)
        finally:
            self._lock.release()
        _log.info(
            "preview cache=miss slots=%d bytes=%d ms=%d",
            sum(1 for s in draft["slots"] if s), len(png), (time.monotonic() - started) * 1000,
        )
        return value

    def _weather_location_raw(self) -> object:
        document = _read_json_file(self._frame_control_path, FRAME_CONTROL_MAX_BYTES)
        if not isinstance(document, dict):
            return None
        settings = document.get("settings")
        return settings.get("weather_location") if isinstance(settings, dict) else None


# --------------------------------------------------------------------------- #
# HTTP app
# --------------------------------------------------------------------------- #


def _header(headers, name: str) -> Optional[str]:
    if hasattr(headers, "get") and not isinstance(headers, dict):
        return headers.get(name)
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return value
    return None


def _json(status: int, sentence: str) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json", "Cache-Control": "no-store"}, \
        json.dumps({"error": sentence}).encode("utf-8")


class PreviewApp:
    """``handle(method, path, headers, body) -> (status, headers, payload)``."""

    def __init__(self, service: PreviewService, bucket: Optional[TokenBucket] = None) -> None:
        self._service = service
        self._bucket = bucket or TokenBucket(RATE_PER_S, BURST)

    def precheck(self, method: str, path: str, headers) -> Optional[tuple[int, dict, bytes]]:
        """Everything decidable before the body is read; None means go on."""
        if urllib.parse.urlsplit(path).path != ROUTE:
            return _json(404, "Not found.")
        if method != "POST":
            status, head, payload = _json(405, "Use POST.")
            head["Allow"] = "POST"
            return status, head, payload
        if _header(headers, "X-Snaphouse-Origin") not in ("home", "member"):
            return _json(403, SENTENCE_HOME_ONLY)
        if _header(headers, "X-Snaphouse") != "1":
            return _json(403, "That request is not allowed.")
        return None

    def handle(self, method: str, path: str, headers, body: bytes) -> tuple[int, dict, bytes]:
        early = self.precheck(method, path, headers)
        if early is not None:
            _log.info("preview status=%d", early[0])
            return early
        if len(body) > MAX_BODY_BYTES:
            return _json(413, SENTENCE_TOO_LARGE)
        if not self._bucket.take():
            _log.info("preview status=429")
            return _json(429, SENTENCE_RATE)
        try:
            draft = parse_draft_body(body)
        except _BadBody:
            return _json(400, SENTENCE_BAD_BODY)
        except boardspec.BoardSpecError as exc:
            return _json(400, str(exc))
        try:
            png, info = self._service.render(draft)
        except Busy:
            _log.info("preview status=503")
            return _json(503, SENTENCE_BUSY)
        except Exception as exc:  # noqa: BLE001 - class name only, never the message
            _log.warning("preview status=500 error=%s", type(exc).__name__)
            return _json(500, SENTENCE_FAILED)
        head = {
            "Content-Type": "image/png",
            "Cache-Control": "no-store",
            "X-Board-Preview": json.dumps(info, ensure_ascii=True, separators=(",", ":")),
        }
        return 200, head, png


def _read_body(handler: BaseHTTPRequestHandler) -> tuple[Optional[bytes], Optional[tuple]]:
    """Content-Length required, 4 KB at most, all of it within the deadline."""
    raw = handler.headers.get("Content-Length")
    if raw is None:
        handler.close_connection = True
        return None, _json(411, "A Content-Length is required.")
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 9:
        handler.close_connection = True
        return None, _json(400, SENTENCE_BAD_BODY)
    length = int(raw)
    if length > MAX_BODY_BYTES:
        handler.close_connection = True
        return None, _json(413, SENTENCE_TOO_LARGE)
    deadline = time.monotonic() + READ_DEADLINE_S
    data = b""
    try:
        while len(data) < length:
            left = deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout()
            handler.connection.settimeout(left)
            chunk = handler.rfile.read1(min(length - len(data), 1024))
            if not chunk:
                handler.close_connection = True
                return None, _json(400, SENTENCE_BAD_BODY)
            data += chunk
    except (socket.timeout, TimeoutError, OSError):
        handler.close_connection = True
        return None, _json(408, "The request took too long.")
    return data, None


class _Handler(BaseHTTPRequestHandler):
    timeout = 30
    protocol_version = "HTTP/1.1"

    def _respond(self) -> None:
        app: PreviewApp = self.server.app  # type: ignore[attr-defined]
        reply = app.precheck(self.command, self.path, self.headers)
        if reply is None:
            body, early = _read_body(self)
            reply = early if early is not None else app.handle(self.command, self.path, self.headers, body or b"")
        else:
            self.close_connection = True
        status, headers, payload = reply
        self.send_response(int(status))
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _respond  # noqa: N815

    def __getattr__(self, name: str):
        # Any other method (TRACE, CONNECT, ...) gets the same JSON 405, not an HTML 501.
        if name.startswith("do_"):
            return self._respond
        raise AttributeError(name)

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


def make_server(app: PreviewApp, host: str, port: int) -> ThreadingHTTPServer:
    server = _Server((host, port), _Handler)
    server.app = app  # type: ignore[attr-defined]
    return server


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def selftest(renderer: Optional[Callable] = None) -> int:
    """Render a time-only draft and return 0 only when the result is a PNG."""
    draft = {"layout": "six", "slots": [{"block": "time", "options": {}}] + [None] * 5}
    try:
        now = datetime.now(timezone.utc)
        result = (renderer or _default_renderer)(draft, None, None, now, timezone.utc)
        png = _png(result.image)
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"selftest failed: {type(exc).__name__}")
        return 1
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        print("selftest failed: not a PNG")
        return 1
    print("selftest ok")
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="The hub's live board preview service.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--board-data", default="/var/lib/snaphouse/public/boards/board-data.json")
    parser.add_argument("--frame-control", default="/var/lib/snaphouse/public/art/frame-control.json")
    parser.add_argument("--selftest", action="store_true", help="render a time-only draft and exit")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    zone = house_zone()
    service = PreviewService(
        board_data_path=Path(args.board_data),
        frame_control_path=Path(args.frame_control),
        clock=lambda: datetime.now(timezone.utc),
        zone=zone,
    )
    server = make_server(PreviewApp(service), args.host, args.port)
    _log.info("board preview listening on %s:%s", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
