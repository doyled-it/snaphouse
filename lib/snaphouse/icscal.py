"""A small, defensive iCalendar (ICS) reader for the board calendar block.

The hub fetches the owner's private calendar links (Google Calendar and Proton
Calendar only), expands the events for today and tomorrow in the house time zone,
and hands the frames a short list. Stdlib only.

What it reads (RFC 5545 and RFC 7986, the parts calendars use in practice):
line unfolding, ``VEVENT`` with ``DTSTART``, ``DTEND`` or ``DURATION``, ``TZID``
through ``zoneinfo``, floating, UTC and all-day (``VALUE=DATE``) times,
``SUMMARY``, ``STATUS:CANCELLED``, ``RRULE`` for DAILY, WEEKLY, MONTHLY and YEARLY
with INTERVAL, COUNT, UNTIL, BYDAY (with ordinals in monthly rules), BYMONTHDAY,
BYMONTH and BYSETPOS, ``EXDATE``, and ``RECURRENCE-ID`` overrides. Anything else
in a rule (``BYWEEKNO``, ``BYHOUR``, ``HOURLY`` and so on) leaves the first
instance alone, and ``RDATE`` is ignored. The calendar color comes from
``X-APPLE-CALENDAR-COLOR`` or ``COLOR`` at the calendar level.

Hard caps keep a hostile or broken calendar from costing anything: a 2 MB body,
5000 events, 200 occurrences per rule, a total work budget, and a 10 s fetch.
:func:`parse_calendar` never raises; bad input gives no events. Event titles are
data: they are cleaned to one short line and are never logged by anything here.
Errors from the fetch carry a fixed code and never the link, a header or a body.
"""

from __future__ import annotations

import calendar
import http.client
import re
import socket
import ssl
import threading
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone, tzinfo
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_EVENTS = 5000
MAX_OCCURRENCES = 200
MAX_TITLE = 120
MAX_LINK_CHARS = 2048
FETCH_TIMEOUT_S = 10.0
MAX_REDIRECTS = 3
#: Total expansion steps for one calendar parse (periods and candidate days).
STEP_BUDGET = 400_000
#: One rule's share of that, so a single hostile rule cannot starve the events after it.
EVENT_BUDGET = 20_000
#: What a rule still gets once the calendar-wide budget is gone, so an ordinary rule
#: after a hostile one keeps working. At most MAX_EVENTS of these, so the total is bounded.
FLOOR_BUDGET = 200
#: A longer RRULE value is treated as unsupported (a real rule is a few dozen characters).
MAX_RULE_CHARS = 2000
#: The line scan stops after this long and keeps what it has found.
SCAN_DEADLINE_S = 5.0
_MAX_DEPTH = 8
_MAX_INTERVAL = 1_000_000

#: Host to kind. Exact matches only; no subdomains, no ports but 443.
ALLOWED_HOSTS = {"calendar.google.com": "google", "calendar.proton.me": "proton"}

USER_AGENT = "snaphouse (+https://github.com/doyled-it/snaphouse)"

_UTC = timezone.utc


# --------------------------------------------------------------------------- #
# Results and errors
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Event:
    start: datetime  # aware, house zone
    end: datetime  # aware, house zone
    title: str
    all_day: bool


@dataclass
class ParsedCalendar:
    events: List[Event] = field(default_factory=list)
    color: Optional[str] = None  # "#rrggbb" or None
    valid: bool = False  # looked like an iCalendar at all
    steps: int = 0  # expansion work spent (bounded by STEP_BUDGET)
    truncated: bool = False  # some rule ran out of budget and shows only what it found


class LinkRefused(ValueError):
    """The link is not an allowed calendar link. The message is a fixed sentence."""


_FETCH_SENTENCES = {
    "redirect": "The calendar link redirected somewhere it should not.",
    "status": "The calendar service did not give the calendar.",
    "size": "The calendar is too large.",
    "timeout": "The calendar service took too long.",
    "network": "The calendar service could not be reached.",
}


class FetchError(Exception):
    """A failed fetch. Carries a fixed ``code`` and a status class, never the link."""

    def __init__(self, code: str, status_class: Optional[str] = None) -> None:
        super().__init__(_FETCH_SENTENCES.get(code, _FETCH_SENTENCES["network"]))
        self.code = code
        self.status_class = status_class


# --------------------------------------------------------------------------- #
# Links and fetching
# --------------------------------------------------------------------------- #

_REFUSED = "Only private calendar links from Google Calendar or Proton Calendar work."


def check_link(link: object) -> str:
    """Return ``"google"`` or ``"proton"`` for an allowed link, else raise LinkRefused."""
    if not isinstance(link, str):
        raise LinkRefused(_REFUSED)
    text = link.strip()
    if not text or len(text) > MAX_LINK_CHARS:
        raise LinkRefused(_REFUSED)
    if any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in text):
        raise LinkRefused(_REFUSED)
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
        host = (parts.hostname or "").lower()
    except ValueError:
        raise LinkRefused(_REFUSED) from None
    if parts.scheme.lower() != "https" or parts.username is not None or parts.password is not None:
        raise LinkRefused(_REFUSED)
    if port not in (None, 443) or host not in ALLOWED_HOSTS or "@" in parts.netloc:
        raise LinkRefused(_REFUSED)
    return ALLOWED_HOSTS[host]


Getter = Callable[[str, float, int], Tuple[int, Dict[str, str], bytes]]


def _resolve(host: str, port: int, remaining: float):
    """getaddrinfo, abandoned (not waited for) when ``remaining`` seconds pass."""
    box: Dict[str, object] = {}

    def work() -> None:
        try:
            box["r"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            box["e"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(max(0.05, remaining))
    if thread.is_alive():
        raise TimeoutError("dns")
    if "e" in box:
        raise box["e"]  # type: ignore[misc]
    return box["r"]


_REAL_HTTPS = http.client.HTTPSConnection


class _DeadlineConnection(_REAL_HTTPS):  # type: ignore[misc,valid-type]
    """An HTTPS connection whose connect phase shares one deadline across addresses."""

    def __init__(self, host: str, timeout: float, deadline: float) -> None:
        super().__init__(host, timeout=timeout)
        self._deadline = deadline
        self.pending: Optional[socket.socket] = None
        self._ssl = ssl.create_default_context()

    def connect(self) -> None:
        infos = _resolve(self.host, self.port, self._deadline - time.monotonic())
        last: Optional[BaseException] = None
        sock: Optional[socket.socket] = None
        for index, (family, kind, proto, _canon, addr) in enumerate(infos):
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("deadline")
            share = min(remaining, max(0.2, remaining / (len(infos) - index)))
            candidate = socket.socket(family, kind, proto)
            self.pending = candidate
            candidate.settimeout(share)
            try:
                candidate.connect(addr)
            except OSError as exc:
                candidate.close()
                self.pending = None
                last = exc
                continue
            sock = candidate
            break
        if sock is None:
            raise last if isinstance(last, OSError) else OSError("no address")
        sock.settimeout(max(0.05, self._deadline - time.monotonic()))
        self.sock = self._ssl.wrap_socket(sock, server_hostname=self.host)
        self.pending = None


def _new_connection(host: str, timeout: float, deadline: float):
    if http.client.HTTPSConnection is _REAL_HTTPS:
        return _DeadlineConnection(host, timeout, deadline)
    return http.client.HTTPSConnection(host, timeout=timeout)


def http_get(url: str, timeout: float, max_bytes: int) -> Tuple[int, Dict[str, str], bytes]:
    """One HTTPS GET with no redirects and no cookies. Reads at most max_bytes + 1.

    ``timeout`` is a TOTAL deadline over connect, headers and body. A watchdog timer
    shuts the socket down when it passes (that wakes a blocked read), every body read
    is given only the time that is left, and a drip feed ends in a TimeoutError.
    """
    parts = urllib.parse.urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    deadline = time.monotonic() + timeout
    expired = threading.Event()
    conn = _new_connection(parts.hostname, timeout, deadline)

    def abort() -> None:
        expired.set()
        for sock in (getattr(conn, "sock", None), getattr(conn, "pending", None)):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def check() -> None:
        if expired.is_set() or time.monotonic() > deadline:
            raise TimeoutError("deadline")

    watchdog = threading.Timer(timeout, abort)
    watchdog.daemon = True
    watchdog.start()
    try:
        conn.request(
            "GET",
            path,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/calendar, */*;q=0.1",
                "Accept-Encoding": "identity",
                "Connection": "close",
            },
        )
        check()
        resp = conn.getresponse()
        check()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        body = b""
        if resp.status == 200:
            chunks: List[bytes] = []
            total = 0
            while total <= max_bytes:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("deadline")
                sock = getattr(conn, "sock", None)
                if sock is not None:
                    sock.settimeout(max(0.05, remaining))
                chunk = resp.read1(min(65536, max_bytes + 1 - total))
                check()
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            body = b"".join(chunks)
        return resp.status, headers, body
    except (OSError, http.client.HTTPException):
        if expired.is_set() or time.monotonic() > deadline:
            raise TimeoutError("deadline") from None
        raise
    finally:
        watchdog.cancel()
        conn.close()


def fetch(link: str, *, getter: Getter = http_get, timeout: float = FETCH_TIMEOUT_S) -> bytes:
    """Fetch a calendar body. Redirects (at most 3) only to allowed hosts."""
    url = link.strip() if isinstance(link, str) else link
    check_link(url)
    deadline = time.monotonic() + timeout
    hops = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("timeout")
        try:
            status, headers, body = getter(url, remaining, MAX_BODY_BYTES)
        except FetchError:
            raise
        except TimeoutError:
            raise FetchError("timeout") from None
        except Exception:  # noqa: BLE001 - messages may carry the link; keep only a code
            raise FetchError("network") from None
        if status in (301, 302, 303, 307, 308):
            if hops >= MAX_REDIRECTS:
                raise FetchError("redirect", "3xx")
            target = headers.get("location", "")
            try:
                url = urllib.parse.urljoin(url, target) if target else ""
                check_link(url)
            except (LinkRefused, ValueError):
                raise FetchError("redirect", "3xx") from None
            hops += 1
            continue
        if status != 200:
            raise FetchError("status", f"{status // 100}xx")
        if len(body) > MAX_BODY_BYTES:
            raise FetchError("size")
        return body


# --------------------------------------------------------------------------- #
# Colors
# --------------------------------------------------------------------------- #

_CSS_COLORS = {}
for _pair in """
aliceblue f0f8ff;antiquewhite faebd7;aqua 00ffff;aquamarine 7fffd4;azure f0ffff;beige f5f5dc;
bisque ffe4c4;black 000000;blanchedalmond ffebcd;blue 0000ff;blueviolet 8a2be2;brown a52a2a;
burlywood deb887;cadetblue 5f9ea0;chartreuse 7fff00;chocolate d2691e;coral ff7f50;
cornflowerblue 6495ed;cornsilk fff8dc;crimson dc143c;cyan 00ffff;darkblue 00008b;darkcyan 008b8b;
darkgoldenrod b8860b;darkgray a9a9a9;darkgreen 006400;darkgrey a9a9a9;darkkhaki bdb76b;
darkmagenta 8b008b;darkolivegreen 556b2f;darkorange ff8c00;darkorchid 9932cc;darkred 8b0000;
darksalmon e9967a;darkseagreen 8fbc8f;darkslateblue 483d8b;darkslategray 2f4f4f;
darkslategrey 2f4f4f;darkturquoise 00ced1;darkviolet 9400d3;deeppink ff1493;deepskyblue 00bfff;
dimgray 696969;dimgrey 696969;dodgerblue 1e90ff;firebrick b22222;floralwhite fffaf0;
forestgreen 228b22;fuchsia ff00ff;gainsboro dcdcdc;ghostwhite f8f8ff;gold ffd700;
goldenrod daa520;gray 808080;green 008000;greenyellow adff2f;grey 808080;honeydew f0fff0;
hotpink ff69b4;indianred cd5c5c;indigo 4b0082;ivory fffff0;khaki f0e68c;lavender e6e6fa;
lavenderblush fff0f5;lawngreen 7cfc00;lemonchiffon fffacd;lightblue add8e6;lightcoral f08080;
lightcyan e0ffff;lightgoldenrodyellow fafad2;lightgray d3d3d3;lightgreen 90ee90;
lightgrey d3d3d3;lightpink ffb6c1;lightsalmon ffa07a;lightseagreen 20b2aa;lightskyblue 87cefa;
lightslategray 778899;lightslategrey 778899;lightsteelblue b0c4de;lightyellow ffffe0;
lime 00ff00;limegreen 32cd32;linen faf0e6;magenta ff00ff;maroon 800000;
mediumaquamarine 66cdaa;mediumblue 0000cd;mediumorchid ba55d3;mediumpurple 9370db;
mediumseagreen 3cb371;mediumslateblue 7b68ee;mediumspringgreen 00fa9a;mediumturquoise 48d1cc;
mediumvioletred c71585;midnightblue 191970;mintcream f5fffa;mistyrose ffe4e1;moccasin ffe4b5;
navajowhite ffdead;navy 000080;oldlace fdf5e6;olive 808000;olivedrab 6b8e23;orange ffa500;
orangered ff4500;orchid da70d6;palegoldenrod eee8aa;palegreen 98fb98;paleturquoise afeeee;
palevioletred db7093;papayawhip ffefd5;peachpuff ffdab9;peru cd853f;pink ffc0cb;plum dda0dd;
powderblue b0e0e6;purple 800080;rebeccapurple 663399;red ff0000;rosybrown bc8f8f;
royalblue 4169e1;saddlebrown 8b4513;salmon fa8072;sandybrown f4a460;seagreen 2e8b57;
seashell fff5ee;sienna a0522d;silver c0c0c0;skyblue 87ceeb;slateblue 6a5acd;slategray 708090;
slategrey 708090;snow fffafa;springgreen 00ff7f;steelblue 4682b4;tan d2b48c;teal 008080;
thistle d8bfd8;tomato ff6347;turquoise 40e0d0;violet ee82ee;wheat f5deb3;white ffffff;
whitesmoke f5f5f5;yellow ffff00;yellowgreen 9acd32
""".replace("\n", "").split(";"):
    _name, _hex = _pair.split()
    _CSS_COLORS[_name] = "#" + _hex

_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def parse_color(value: object) -> Optional[str]:
    """``#rrggbb`` from ``#rgb``, ``#rrggbb``, ``#rrggbbaa`` or a CSS3 color name."""
    if not isinstance(value, str):
        return None
    text = value.strip().strip('"').strip()
    match = _HEX.match(text)
    if match:
        digits = match.group(1).lower()
        if len(digits) == 3:
            digits = "".join(c * 2 for c in digits)
        return "#" + digits[:6]
    return _CSS_COLORS.get(text.lower())


# --------------------------------------------------------------------------- #
# Line and value parsing
# --------------------------------------------------------------------------- #


def _unfold(text: str) -> List[str]:
    out: List[str] = []
    for line in re.split(r"\r\n|\n|\r", text):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _split_unquoted(text: str, sep: str, limit: int = -1) -> List[str]:
    parts: List[str] = []
    quoted = False
    cur: List[str] = []
    for ch in text:
        if ch == '"':
            quoted = not quoted
            cur.append(ch)
        elif ch == sep and not quoted and (limit < 0 or len(parts) < limit):
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _content_line(line: str) -> Optional[Tuple[str, Dict[str, str], str]]:
    head_value = _split_unquoted(line, ":", 1)
    if len(head_value) != 2:
        return None
    head, value = head_value
    pieces = _split_unquoted(head, ";")
    name = pieces[0].strip().upper()
    if not name:
        return None
    params: Dict[str, str] = {}
    for piece in pieces[1:]:
        key, eq, val = piece.partition("=")
        if eq:
            params[key.strip().upper()] = val.strip().strip('"')
    return name, params, value


_TZID_OK = re.compile(r"^[A-Za-z0-9_+\-/]{1,64}$")
_zone_cache: Dict[str, Optional[tzinfo]] = {}


def _zone(name: str) -> Optional[tzinfo]:
    if name in _zone_cache:
        return _zone_cache[name]
    zone: Optional[tzinfo] = None
    if _TZID_OK.match(name) and ".." not in name:
        try:
            zone = ZoneInfo(name)
        except Exception:  # noqa: BLE001 - unknown or invalid zone name
            zone = None
    if len(_zone_cache) < 256:
        _zone_cache[name] = zone
    return zone


_DT = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z?)$")
_D = re.compile(r"^(\d{4})(\d{2})(\d{2})$")


def _parse_when(value: str, params: Dict[str, str], house: tzinfo, default: Optional[tzinfo] = None):
    """Return ``(True, date)`` for an all-day value or ``(False, aware datetime)``."""
    value = value.strip()
    m = _D.match(value)
    if m and (params.get("VALUE", "DATE").upper() == "DATE"):
        return True, date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _DT.match(value)
    if not m:
        raise ValueError("date")
    y, mo, d, h, mi, s = (int(m.group(i)) for i in range(1, 7))
    if m.group(7):
        zone: tzinfo = _UTC
    else:
        zone = (_zone(params["TZID"]) if "TZID" in params else None) or default or house
    return False, datetime(y, mo, d, min(h, 23), mi, min(s, 59), tzinfo=zone)


def _utc(dt: datetime) -> datetime:
    return dt.astimezone(_UTC)


_DUR = re.compile(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def _parse_duration(value: str) -> timedelta:
    m = _DUR.match(value.strip().upper())
    if not m or not any(m.groups()[1:]):
        raise ValueError("duration")
    w, d, h, mi, s = (int(x) if x else 0 for x in m.groups()[1:])
    delta = timedelta(weeks=min(w, 5000), days=min(d, 36500), hours=min(h, 10**6), minutes=min(mi, 10**7), seconds=min(s, 10**8))
    return -delta if m.group(1) == "-" else delta


def _clean_title(raw: str) -> str:
    out: List[str] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            out.append("\n" if nxt in "nN" else nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    cleaned: List[str] = []
    for ch in "".join(out):
        cat = unicodedata.category(ch)
        if cat == "Cf":
            continue
        cleaned.append(" " if cat in ("Cc", "Zs", "Zl", "Zp") else ch)
    title = " ".join("".join(cleaned).split())[:MAX_TITLE].strip()
    return title or "(no title)"


# --------------------------------------------------------------------------- #
# Recurrence rules
# --------------------------------------------------------------------------- #

_WD = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_BYDAY = re.compile(r"^([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)$")
_UNSUPPORTED_PARTS = {"BYWEEKNO", "BYYEARDAY", "BYHOUR", "BYMINUTE", "BYSECOND", "BYEASTER"}


@dataclass
class _Rule:
    freq: str = ""
    interval: int = 1
    count: Optional[int] = None
    until: Optional[str] = None
    byday: List[Tuple[Optional[int], int]] = field(default_factory=list)
    bymonthday: List[int] = field(default_factory=list)
    bymonth: List[int] = field(default_factory=list)
    bysetpos: List[int] = field(default_factory=list)
    wkst: int = 0
    wds: frozenset = frozenset()  # distinct weekdays of byday
    mdays: frozenset = frozenset()  # distinct bymonthday values


def _ints(text: str, lo: int, hi: int) -> List[int]:
    out = sorted({int(x) for x in text.split(",") if x.strip()})
    if any(v == 0 or v < lo or v > hi for v in out):
        raise ValueError("range")
    return out


def _parse_rule(value: str) -> Optional[_Rule]:
    """The supported rule, or None when it is malformed or uses unsupported parts."""
    if len(value) > MAX_RULE_CHARS:
        return None
    try:
        parts: Dict[str, str] = {}
        for piece in value.split(";"):
            key, eq, val = piece.partition("=")
            if eq:
                parts[key.strip().upper()] = val.strip()
        if _UNSUPPORTED_PARTS & parts.keys():
            return None
        rule = _Rule(freq=parts.get("FREQ", "").upper())
        if rule.freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
            return None
        rule.interval = max(1, min(int(parts.get("INTERVAL", "1")), _MAX_INTERVAL))
        if "COUNT" in parts:
            rule.count = max(1, int(parts["COUNT"]))
        rule.until = parts.get("UNTIL")
        for token in (t.strip().upper() for t in parts.get("BYDAY", "").split(",") if t.strip()):
            m = _BYDAY.match(token)
            if not m:
                return None
            ordinal = int(m.group(1)) if m.group(1) else None
            if ordinal is not None and (ordinal == 0 or abs(ordinal) > 53):
                return None
            if (ordinal, _WD[m.group(2)]) not in rule.byday:
                rule.byday.append((ordinal, _WD[m.group(2)]))
        rule.bymonthday = _ints(parts.get("BYMONTHDAY", ""), -31, 31)
        rule.bymonth = _ints(parts.get("BYMONTH", ""), 1, 12)
        rule.bysetpos = _ints(parts.get("BYSETPOS", ""), -366, 366)
        rule.wkst = _WD.get(parts.get("WKST", "MO").upper(), 0)
        rule.wds = frozenset(wd for _, wd in rule.byday)
        rule.mdays = frozenset(rule.bymonthday)
        return rule
    except (ValueError, OverflowError):
        return None


class _Budget:
    """The calendar-wide expansion budget; ``used`` is the work actually done."""

    def __init__(self, steps: int) -> None:
        self.left = steps
        self.used = 0
        self.hit = False  # some rule ran out of budget


class _Sub:
    """One rule's slice of the budget. Work is charged to both, never past either.

    A rule that starts after the calendar-wide budget is spent gets a small floor
    allowance of its own instead, enough for any ordinary rule.
    """

    def __init__(self, parent: _Budget, limit: int) -> None:
        self.parent = parent
        self.floor = parent.left <= 0
        self.left = min(limit, FLOOR_BUDGET) if self.floor else limit

    @property
    def ok(self) -> bool:
        return self.left > 0 and (self.floor or self.parent.left > 0)

    def spend(self, n: int = 1) -> None:
        n = max(0, min(n, self.left, self.left if self.floor else self.parent.left))
        self.left -= n
        if not self.floor:
            self.parent.left -= n
        self.parent.used += n


def _week_start(day: date, wkst: int) -> date:
    return day - timedelta(days=(day.weekday() - wkst) % 7)


def _month_days(rule: _Rule, year: int, month: int, start: date, sub: _Sub) -> List[int]:
    """Days of one month the rule selects. Weekday hits come from arithmetic, and the
    work done is charged to ``sub`` (so a rule with every BYDAY and BYMONTH is not free)."""
    ndays = calendar.monthrange(year, month)[1]
    first_wd = date(year, month, 1).weekday()
    sub.spend(1 + ndays)
    days = set(range(1, ndays + 1))
    if rule.bymonthday:
        days = {d if d > 0 else ndays + d + 1 for d in rule.bymonthday} & days
    if rule.byday:
        chosen = set()
        for ordinal, wd in rule.byday:
            hits = list(range(1 + (wd - first_wd) % 7, ndays + 1, 7))
            sub.spend(1 + len(hits))
            if ordinal is None:
                chosen.update(hits)
            else:
                idx = ordinal - 1 if ordinal > 0 else ordinal
                if -len(hits) <= idx < len(hits):
                    chosen.add(hits[idx])
        days &= chosen
    elif not rule.bymonthday:
        days &= {start.day}
    return sorted(days)


def _monthday_ok(rule: _Rule, day: date) -> bool:
    if day.day in rule.mdays:
        return True
    return (day.day - calendar.monthrange(day.year, day.month)[1] - 1) in rule.mdays


def _period_dates(rule: _Rule, start: date, k: int, sub: _Sub) -> Tuple[date, List[date]]:
    """The first day of period ``k`` and its sorted candidate dates."""
    n = k * rule.interval
    if rule.freq == "DAILY":
        day = start + timedelta(days=n)
        ok = (
            (not rule.byday or day.weekday() in rule.wds)
            and (not rule.bymonthday or _monthday_ok(rule, day))
            and (not rule.bymonth or day.month in rule.bymonth)
        )
        return day, [day] if ok else []
    if rule.freq == "WEEKLY":
        first = _week_start(start, rule.wkst) + timedelta(weeks=n)
        wds = rule.wds or {start.weekday()}
        days = [first + timedelta(days=i) for i in range(7)]
        out = [
            d for d in days
            if d.weekday() in wds
            and (not rule.bymonth or d.month in rule.bymonth)
            and (not rule.bymonthday or _monthday_ok(rule, d))
        ]
        return first, out
    if rule.freq == "MONTHLY":
        idx = start.year * 12 + start.month - 1 + n
        year, month = divmod(idx, 12)
        month += 1
        first = date(year, month, 1)
        if rule.bymonth and month not in rule.bymonth:
            return first, []
        return first, [date(year, month, d) for d in _month_days(rule, year, month, start, sub)]
    year = start.year + n
    first = date(year, 1, 1)
    months = sorted(rule.bymonth) or [start.month]
    out = []
    for month in months:
        if not sub.ok:
            break
        out.extend(date(year, month, d) for d in _month_days(rule, year, month, start, sub))
    return first, out


def _fast_forward(rule: _Rule, start: date, target: date) -> int:
    if target <= start:
        return 0
    if rule.freq == "DAILY":
        steps = (target - start).days
    elif rule.freq == "WEEKLY":
        steps = (_week_start(target, rule.wkst) - _week_start(start, rule.wkst)).days // 7
    elif rule.freq == "MONTHLY":
        steps = (target.year - start.year) * 12 + target.month - start.month
    else:
        steps = target.year - start.year
    return max(0, steps // rule.interval - 1)


def _one_per_period(rule: _Rule, start: date) -> bool:
    """True when each period of the rule yields exactly one date (no filters, no gaps)."""
    if rule.byday or rule.bymonthday or rule.bymonth or rule.bysetpos:
        return False
    if rule.freq == "MONTHLY":
        return start.day <= 28
    if rule.freq == "YEARLY":
        return not (start.month == 2 and start.day == 29)
    return True


def _candidates(rule: _Rule, start: datetime, win_start: date, win_end: date, lookback: int, sub: _Sub):
    """Naive local start datetimes of a rule, ascending.

    DTSTART is always the first occurrence (RFC 5545), whether or not the rule would
    pick it, and it counts toward COUNT. The rule's own picks follow, from near the
    window on when there is no COUNT. When the budget runs out the instances so far
    stand, so a rule too expensive to expand still shows its first instance.
    """
    start_date, start_time = start.date(), start.time()
    yield start
    seen = 1
    if rule.count is not None and seen >= rule.count:
        return
    k = 0
    target = win_start - timedelta(days=lookback)
    if rule.count is None:
        k = _fast_forward(rule, start_date, target)
    elif _one_per_period(rule, start_date):
        # Every period holds exactly one occurrence, so the k periods skipped hold k of them.
        k = _fast_forward(rule, start_date, target)
        seen = max(1, k)
    limit = win_end + timedelta(days=2)
    try:
        while sub.ok:
            sub.spend(1 + len(rule.bysetpos))
            first, days = _period_dates(rule, start_date, k, sub)
            if rule.bysetpos and days:
                picked = []
                for pos in rule.bysetpos:
                    idx = pos - 1 if pos > 0 else pos
                    if -len(days) <= idx < len(days):
                        picked.append(days[idx])
                days = sorted(set(picked))
            for day in days:
                sub.spend(1)
                if day <= start_date:
                    continue
                seen += 1
                if rule.count is not None and seen > rule.count:
                    return
                yield datetime.combine(day, start_time)
            if first > limit:
                return
            k += 1
        sub.parent.hit = True
    except (OverflowError, ValueError):
        return


# --------------------------------------------------------------------------- #
# Expanding events
# --------------------------------------------------------------------------- #


@dataclass
class _Raw:
    uid: str
    props: Dict[str, List[Tuple[Dict[str, str], str]]]


def _first(raw: _Raw, name: str) -> Optional[Tuple[Dict[str, str], str]]:
    values = raw.props.get(name)
    return values[0] if values else None


def _key(all_day: bool, when) -> object:
    return when if all_day else _utc(when)


def _exclusions(raw: _Raw, house: tzinfo, zone: tzinfo, extra: List[object]) -> set:
    keys = set(extra)
    for params, value in raw.props.get("EXDATE", []):
        for piece in value.split(","):
            try:
                all_day, when = _parse_when(piece, params, house, zone)
                keys.add(_key(all_day, when))
            except ValueError:
                continue
    return keys


def _instances(raw: _Raw, house: tzinfo, win_start: datetime, win_end: datetime,
               skip: List[object], budget: _Budget) -> List[Event]:
    """Every instance of one VEVENT (with its rule) that touches the window."""
    got = _first(raw, "DTSTART")
    if got is None:
        return []
    params, value = got
    all_day, when = _parse_when(value, params, house)
    zone: tzinfo = house if all_day else when.tzinfo  # type: ignore[union-attr]
    # Duration: exact elapsed time for timed events, whole days for all-day ones.
    duration = timedelta(0)
    days = 1
    end_prop, dur_prop = _first(raw, "DTEND"), _first(raw, "DURATION")
    try:
        if end_prop is not None:
            e_all, e_when = _parse_when(end_prop[1], end_prop[0], house, zone)
            if all_day:
                days = max(1, (e_when - when).days) if e_all else 1
            elif not e_all:
                duration = max(timedelta(0), _utc(e_when) - _utc(when))
        elif dur_prop is not None:
            delta = _parse_duration(dur_prop[1])
            if all_day:
                days = max(1, delta.days) if delta.days > 0 else 1
            else:
                duration = max(timedelta(0), delta)
    except ValueError:
        pass
    title = _clean_title(raw.props["SUMMARY"][0][1]) if "SUMMARY" in raw.props else "(no title)"

    ws, we = _utc(win_start), _utc(win_end)
    rule_prop = _first(raw, "RRULE")
    rule = _parse_rule(rule_prop[1]) if rule_prop else None
    start_local = datetime.combine(when, dtime(0)) if all_day else when.replace(tzinfo=None)
    if rule is None:
        gen = iter([start_local])
        count_cap = 1
        until = None
    else:
        lookback = min((duration.days if not all_day else days) + 2, 400)
        gen = _candidates(rule, start_local, win_start.date(), win_end.date(), lookback,
                          _Sub(budget, EVENT_BUDGET))
        count_cap = MAX_OCCURRENCES
        until = None
        if rule.until:
            try:
                until = _parse_when(rule.until, {}, house, zone)
            except ValueError:
                until = None
    skipped = _exclusions(raw, house, zone, skip)
    out: List[Event] = []
    for naive in gen:
        aware = naive.replace(tzinfo=zone)
        start_utc = _utc(aware)
        if until is not None:
            u_all, u_when = until
            beyond = (naive.date() > u_when) if u_all else (start_utc > _utc(u_when))
            if beyond:
                break
        if start_utc >= we:
            break
        k = naive.date() if all_day else start_utc
        if k in skipped:
            continue
        if all_day:
            end_aware = datetime.combine(naive.date() + timedelta(days=days), dtime(0), tzinfo=house)
        else:
            end_aware = (start_utc + duration).astimezone(house)
        end_utc = _utc(end_aware)
        if start_utc < we and (end_utc > ws or (end_utc == start_utc and start_utc >= ws)):
            out.append(Event(start_utc.astimezone(house), end_aware.astimezone(house), title, all_day))
            if len(out) >= count_cap:
                break
    return out


def _is_cancelled(raw: _Raw) -> bool:
    status = _first(raw, "STATUS")
    return status is not None and status[1].strip().upper() == "CANCELLED"


def _day(value: str) -> Optional[date]:
    m = re.match(r"^\s*(\d{4})(\d{2})(\d{2})", value)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _touches(props: Dict[str, List[Tuple[Dict[str, str], str]]], lo: date, hi: date) -> Tuple[bool, bool]:
    """``(can matter, is a recurring or override master)`` for a raw VEVENT.

    A one-off matters only when its dates reach the window (with a margin for zones);
    anything with a rule or a RECURRENCE-ID always matters.
    """
    if "RRULE" in props or "RECURRENCE-ID" in props or "RDATE" in props:
        return True, True
    got = props.get("DTSTART")
    start = _day(got[0][1]) if got else None
    if start is None:
        return False, False
    end = start
    try:
        if "DTEND" in props:
            end = _day(props["DTEND"][0][1]) or start
        elif "DURATION" in props:
            end = start + _parse_duration(props["DURATION"][0][1]) + timedelta(days=1)
    except (ValueError, OverflowError):
        end = start
    return (start <= hi and end >= lo), False


def _scan(text: str, lo: date, hi: date):
    """Walk the lines once: raw VEVENTs that can matter, the calendar color and validity.

    Every line is read (within SCAN_DEADLINE_S) but only an event that can reach the
    window, or carries a rule, is kept, and at most MAX_EVENTS of each kind. A long-lived
    calendar full of old one-offs therefore never hides today's events.
    """
    stack: List[str] = []
    overflow = 0
    valid = False
    apple: Optional[str] = None
    plain: Optional[str] = None
    singles: List[_Raw] = []
    masters: List[_Raw] = []
    current: Optional[Dict[str, List[Tuple[Dict[str, str], str]]]] = None
    deadline = time.monotonic() + SCAN_DEADLINE_S
    for index, line in enumerate(_unfold(text)):
        if index % 500 == 0 and time.monotonic() > deadline:
            break
        parsed = _content_line(line)
        if parsed is None:
            continue
        name, params, value = parsed
        if name == "BEGIN":
            comp = value.strip().upper()
            if len(stack) >= _MAX_DEPTH:
                overflow += 1
                continue
            if comp == "VCALENDAR" and not stack:
                valid = True
            if comp == "VEVENT" and stack == ["VCALENDAR"]:
                current = {}
            stack.append(comp)
            continue
        if name == "END":
            if overflow:
                overflow -= 1
                continue
            comp = value.strip().upper()
            if comp in stack:
                while stack and stack.pop() != comp:
                    pass
                if comp == "VEVENT" and current is not None:
                    matters, is_master = _touches(current, lo, hi)
                    bucket = masters if is_master else singles
                    if matters and len(bucket) < MAX_EVENTS:
                        uid = current.get("UID", [({}, "")])[0][1].strip()
                        bucket.append(_Raw(uid, current))
                    current = None
            continue
        if overflow:
            continue
        if stack == ["VCALENDAR", "VEVENT"] and current is not None:
            current.setdefault(name, []).append((params, value))
        elif stack == ["VCALENDAR"]:
            if name == "X-APPLE-CALENDAR-COLOR" and apple is None:
                apple = parse_color(value)
            elif name == "COLOR" and plain is None:
                plain = parse_color(value)
    return valid, apple or plain, singles + masters


def _recurrence_key(raw: _Raw, house: tzinfo) -> Optional[object]:
    got = _first(raw, "RECURRENCE-ID")
    if got is None:
        return None
    try:
        all_day, when = _parse_when(got[1], got[0], house)
    except ValueError:
        return None
    return _key(all_day, when)


def _parse(data: object, now: datetime, tz: tzinfo) -> ParsedCalendar:
    if isinstance(data, bytes):
        if len(data) > MAX_BODY_BYTES:
            return ParsedCalendar()
        text = data.decode("utf-8", "replace")
    elif isinstance(data, str):
        if len(data) > MAX_BODY_BYTES:
            return ParsedCalendar()
        text = data
    else:
        return ParsedCalendar()
    text = text.lstrip("﻿")
    local_now = now.astimezone(tz)
    today = local_now.date()
    win_start = datetime.combine(today, dtime(0), tzinfo=tz)
    win_end = datetime.combine(today + timedelta(days=2), dtime(0), tzinfo=tz)
    valid, color, raws = _scan(text, today - timedelta(days=2), today + timedelta(days=4))

    overrides: Dict[str, List[object]] = {}
    for raw in raws:
        key = _recurrence_key(raw, tz)
        if key is not None and raw.uid:
            overrides.setdefault(raw.uid, []).append(key)

    budget = _Budget(STEP_BUDGET)
    found: List[Event] = []
    for raw in raws:
        if _is_cancelled(raw):
            continue
        try:
            skip = [] if _recurrence_key(raw, tz) is not None else overrides.get(raw.uid, [])
            found.extend(_instances(raw, tz, win_start, win_end, skip, budget))
        except (ValueError, OverflowError, KeyError):
            continue
        if len(found) >= MAX_EVENTS:
            break
    found.sort(key=lambda e: (_utc(e.start), e.title))
    return ParsedCalendar(found[:MAX_EVENTS], color, valid, budget.used, budget.hit)


def parse_calendar(data: object, *, now: datetime, tz: tzinfo) -> ParsedCalendar:
    """Parse ICS text or bytes into the events of today and tomorrow in ``tz``.

    Never raises: anything unreadable gives an empty, not-valid result.
    """
    try:
        return _parse(data, now, tz)
    except Exception:  # noqa: BLE001 - the contract is "never raises"
        return ParsedCalendar()
