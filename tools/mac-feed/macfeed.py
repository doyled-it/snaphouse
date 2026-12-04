#!/usr/bin/env python3
"""The Mac feed: read the owner's Claude usage limits (Orca first, gantry as the fallback) and post them to the hub.

Runs on the owner's Mac every 2 minutes under launchd (see README.md). Standard library
only, Python 3.9 or newer, so the system Python is enough.

Flow, once per run: read the private config, ask Orca's CLI for the Claude limits it already
holds, and only when that gives nothing fresh ask gantry for ``usage.limits`` (read only,
an addon token with scope ``usage:read``), map the Claude buckets onto the hub's pinned
schema, and ``POST /api/boards/feed`` with the shared secret. When gantry gives nothing
usable three runs in a row, post ``{"claude": null}`` once per run until it recovers;
before that, post nothing, so a blip never clears the tile.

Rules (see AGENTS.md, "Mac feed"):

* The hub URL, feed secret and gantry token live only in
  ``~/Library/Application Support/snaphouse-mac-feed/config.json`` (0600 in a 0700
  directory, opened without following links). They are never in argv, the environment,
  the plist, a log or an exception text.
* The log (``~/Library/Logs/snaphouse-mac-feed.log``, 0600, at most 200 KB) holds only
  timestamps, status codes, kinds and counts. No values, names, URLs or credentials.
* The job never raises out of ``run_once``, never loops, and exits 0, so launchd does not
  respawn it in a storm.
"""

from __future__ import annotations

import errno
import getpass
import ipaddress
import json
import math
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

APP_NAME = "snaphouse-mac-feed"
CONFIG_NAME = "config.json"
STATE_NAME = "state.json"
LOG_NAME = "snaphouse-mac-feed.log"

TIMEOUT_S = 10
#: Gantry's usage.limits reply is a few KB; refuse anything bigger than this.
GANTRY_CAP = 64 * 1024
#: The hub answers a few bytes; the cap is generous, not exact.
HUB_CAP = 4 * 1024
#: The hub refuses a body over this, so the job never sends one.
HUB_BODY_MAX = 4096
LOG_CAP = 200 * 1024
FAILURES_BEFORE_CLEAR = 3
FAILURES_MAX = 1000

FEED_PATH = "/api/boards/feed"
GANTRY_PATH = "/api/actions/usage.limits"
FEED_HEADER = "X-Snaphouse-Feed"

#: Orca's CLI by absolute path (launchd has a bare PATH). Its reply also lists accounts and
#: emails; only ``result.rateLimits.claude`` is ever read, and no other text is kept or logged.
ORCA_BIN = "/Applications/Orca.app/Contents/Resources/bin/orca"
ORCA_CAP = 1024 * 1024
ORCA_MAX_AGE_S = 15 * 60
ORCA_MAX_AHEAD_S = 2 * 60
#: Orca window key -> (hub id, hub label).
ORCA_WINDOWS = (("session", "five_hour", "5 hours"), ("weekly", "weekly", "Week"))

#: gantry bucket id -> (hub id, hub label), in the order the hub shows them.
BUCKETS = (("five_hour", "five_hour", "5 hours"), ("seven_day", "weekly", "Week"))

WHEN_MIN = datetime(2000, 1, 1, tzinfo=timezone.utc)
WHEN_MAX = datetime(2101, 1, 1, tzinfo=timezone.utc)
WHEN_MIN_MS = WHEN_MIN.timestamp() * 1000
WHEN_MAX_MS = WHEN_MAX.timestamp() * 1000

_SECRET = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{8,256}")
_WHEN = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d{1,9})?(Z|[+-]\d\d:\d\d)$")
CONFIG_KEYS = {"hub_url", "feed_secret", "gantry_url", "gantry_token"}


# --------------------------------------------------------------------------- #
# Errors. Each carries a fixed code or kind, never a value.
# --------------------------------------------------------------------------- #


class ConfigError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DataError(Exception):
    """Gantry's reply was not usable."""


class TransportError(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class OrcaError(Exception):
    """Orca gave nothing usable. ``code`` is a fixed short word, never a value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class StatusError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(str(status))
        self.status = status


# --------------------------------------------------------------------------- #
# Paths and dependencies
# --------------------------------------------------------------------------- #


def app_dir(home: Path) -> Path:
    return Path(home) / "Library" / "Application Support" / APP_NAME


def log_path(home: Path) -> Path:
    return Path(home) / "Library" / "Logs" / LOG_NAME


@dataclass
class Deps:
    """Everything outside the process, injected so tests touch no network or real home."""

    home: Path = field(default_factory=Path.home)
    http: Optional[Callable[..., Tuple[int, bytes]]] = None
    orca: Optional[Callable[[], bytes]] = None
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)  # noqa: E731

    def __post_init__(self) -> None:
        if self.http is None:
            self.http = default_http
        if self.orca is None:
            self.orca = default_orca


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #


def lan_host(host: str) -> bool:
    """A name or address that stays on the home network: ``.local``, a single label, loopback, private or link-local."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        name = host.lower().rstrip(".")
        return bool(name) and (name.endswith(".local") or "." not in name)
    return ip.is_loopback or ip.is_private or ip.is_link_local


def check_url(value: Any) -> str:
    """``scheme://host[:port]`` for an http or https URL with no credentials, path or query.

    Plain http is for the LAN only (``lan_host``), so a typed public name never gets the secret in clear.
    """
    if not isinstance(value, str) or len(value) > 200 or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("url")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError("url") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("url")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("url")
    if parts.path not in ("", "/") or parts.query or parts.fragment or (port is not None and port == 0):
        raise ValueError("url")
    if parts.scheme == "http" and not lan_host(parts.hostname):
        raise ValueError("url")
    return "%s://%s" % (parts.scheme, parts.netloc)


def check_config(doc: Any) -> Dict[str, str]:
    if not isinstance(doc, dict) or set(doc) != CONFIG_KEYS:
        raise ConfigError("invalid")
    secret, token = doc["feed_secret"], doc["gantry_token"]
    if not isinstance(secret, str) or not _SECRET.fullmatch(secret):
        raise ConfigError("invalid")
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ConfigError("invalid")
    try:
        return {
            "hub_url": check_url(doc["hub_url"]),
            "feed_secret": secret,
            "gantry_url": check_url(doc["gantry_url"]),
            "gantry_token": token,
        }
    except ValueError:
        raise ConfigError("invalid") from None


def load_config(directory: Path) -> Dict[str, str]:
    """The config, or a ConfigError whose code names the problem (never the content)."""
    directory = Path(directory)
    try:
        dir_info = os.lstat(directory)
    except OSError:
        raise ConfigError("missing") from None
    if stat.S_ISLNK(dir_info.st_mode):
        raise ConfigError("symlink")
    if not stat.S_ISDIR(dir_info.st_mode) or dir_info.st_mode & 0o077:
        raise ConfigError("dir-mode")
    try:
        fd = os.open(directory / CONFIG_NAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except FileNotFoundError:
        raise ConfigError("missing") from None
    except OSError as exc:
        # ELOOP is what O_NOFOLLOW reports for a link.
        raise ConfigError("symlink" if exc.errno == errno.ELOOP else "unreadable") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError("file-type")
        if info.st_mode & 0o177:
            raise ConfigError("file-mode")
        if info.st_uid != os.geteuid():
            raise ConfigError("owner")
        raw = os.read(fd, 4097)
    except OSError:
        raise ConfigError("unreadable") from None
    finally:
        os.close(fd)
    if len(raw) > 4096:
        raise ConfigError("invalid")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ConfigError("invalid") from None
    return check_config(doc)


def _atomic_private(directory: Path, name: str, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(directory))
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(Path(directory) / name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_config(directory: Path, doc: Dict[str, str]) -> None:
    """Validate and write the config atomically, 0600 in a 0700 directory."""
    clean = check_config(doc)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    _atomic_private(directory, CONFIG_NAME, json.dumps(clean).encode("utf-8"))


# --------------------------------------------------------------------------- #
# Log and state
# --------------------------------------------------------------------------- #


def log(deps: Deps, text: str) -> None:
    """One line: a timestamp and a fixed phrase. Never raises."""
    try:
        path = log_path(deps.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if stat.S_ISLNK(os.lstat(path).st_mode):
                return
        except FileNotFoundError:
            pass
        line = ("%s %s\n" % (deps.now().strftime("%Y-%m-%dT%H:%M:%SZ"), text)).encode("ascii", "replace")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            size = os.fstat(fd).st_size
            if size + len(line) > LOG_CAP:
                os.lseek(fd, size - LOG_CAP // 2, os.SEEK_SET)
                tail = os.read(fd, LOG_CAP // 2)
                cut = tail.find(b"\n")
                tail = tail[cut + 1:] if cut >= 0 else b""
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, tail)
            else:
                os.lseek(fd, 0, os.SEEK_END)
            os.write(fd, line)
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001 - logging must never break the job
        pass


def read_failures(directory: Path) -> int:
    try:
        fd = os.open(Path(directory) / STATE_NAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except OSError:
        return 0
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return 0
        doc = json.loads(os.read(fd, 1025).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return 0
    finally:
        os.close(fd)
    count = doc.get("failures") if isinstance(doc, dict) else None
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= FAILURES_MAX:
        return 0
    return count


def write_failures(directory: Path, count: int) -> None:
    _atomic_private(Path(directory), STATE_NAME, json.dumps({"failures": count}).encode("ascii"))


# --------------------------------------------------------------------------- #
# Transport
# --------------------------------------------------------------------------- #


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: a credential must never follow a Location header."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def build_opener_handlers() -> list:
    # An empty proxy map: the job talks to the LAN and gantry directly, whatever the environment says.
    return [urllib.request.ProxyHandler({}), NoRedirect(), urllib.request.HTTPHandler(), urllib.request.HTTPSHandler()]


def read_capped(resp, cap: int, clock: Callable[[], float], timeout: float) -> bytes:
    """Read a body in chunks: at most ``cap`` bytes and ``timeout`` seconds in all."""
    start = clock()
    data = b""
    while True:
        if clock() - start > timeout:
            raise TransportError("timeout")
        chunk = resp.read(min(4096, cap + 1 - len(data)))
        if not chunk:
            return data
        data += chunk
        if len(data) > cap:
            raise TransportError("too-big")


def _alarm(_signum, _frame):
    raise TransportError("timeout")


def default_http(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float, cap: int) -> Tuple[int, bytes]:
    """One request with a hard deadline of ``timeout`` seconds in all, whatever the peer does.

    Socket timeouts apply per read, so a peer that drips a byte at a time could hold a run for hours. The job is
    single threaded in its own process, so an interval timer bounds the whole exchange.
    """
    hard = hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread()
    previous = None
    if hard:
        previous = signal.signal(signal.SIGALRM, _alarm)
        signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        return _exchange(method, url, headers, body, timeout, cap)
    finally:
        if hard:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


def _exchange(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float, cap: int) -> Tuple[int, bytes]:
    opener = urllib.request.build_opener(*build_opener_handlers())
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as resp:
            return resp.status, read_capped(resp, cap, time.monotonic, timeout)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except TransportError:
        raise
    except (socket.timeout, TimeoutError):
        raise TransportError("timeout") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        raise TransportError("timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "network") from None
    except Exception:  # noqa: BLE001 - the text of an error could carry a URL
        raise TransportError("network") from None


# --------------------------------------------------------------------------- #
# Gantry
# --------------------------------------------------------------------------- #


def _reject_constant(_name: str):
    raise ValueError("NaN and Infinity are not JSON")


def _no_repeats(pairs):
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("repeated key")
        out[key] = value
    return out


def parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant, object_pairs_hook=_no_repeats)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise DataError("json") from None


def fetch_limits(config: Dict[str, str], deps: Deps) -> Any:
    """Gantry's parsed ``usage.limits`` reply. A read: nothing in gantry changes."""
    status, body = deps.http(
        "POST",
        config["gantry_url"] + GANTRY_PATH,
        {"Authorization": "Bearer " + config["gantry_token"], "Content-Type": "application/json", "Accept": "application/json"},
        b"{}",
        TIMEOUT_S,
        GANTRY_CAP,
    )
    if status != 200:
        raise StatusError(status)
    return parse_json(body)


def _when(value: Any) -> str:
    match = _WHEN.match(value) if isinstance(value, str) and len(value) <= 40 else None
    if not match:
        raise DataError("when")
    base, _fraction, zone = match.groups()
    try:
        naive = datetime.strptime(base, "%Y-%m-%dT%H:%M:%S")
        if zone == "Z":
            offset = timedelta(0)
        else:
            sign = 1 if zone[0] == "+" else -1
            offset = sign * timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6]))
        aware = naive.replace(tzinfo=timezone(offset)).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise DataError("when") from None
    if not WHEN_MIN <= aware < WHEN_MAX:
        raise DataError("when")
    return aware.strftime("%Y-%m-%dT%H:%M:%SZ")


def _percent(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataError("percent")
    # Range first: it is false for NaN, and isfinite() overflows on a huge int.
    if not 0 <= value <= 100 or not math.isfinite(value):
        raise DataError("percent")
    return int(math.floor(value + 0.5))


def to_document(reply: Any) -> Dict[str, Any]:
    """Map gantry's reply onto ``{"claude": {"limits": [...]}}``, or raise DataError.

    Only a Claude agent whose status is ``ok`` counts: stale or expired numbers are no data.
    Per-model buckets are ignored; the two known buckets are validated strictly.
    """
    if not isinstance(reply, dict) or reply.get("enabled") is not True:
        raise DataError("disabled")
    agents = reply.get("agents")
    if not isinstance(agents, list):
        raise DataError("agents")
    claude = next((a for a in agents if isinstance(a, dict) and a.get("agent") == "claude"), None)
    if claude is None or claude.get("status") != "ok" or not isinstance(claude.get("buckets"), list):
        raise DataError("claude")
    found: Dict[str, Optional[Dict[str, Any]]] = {}
    for bucket in claude["buckets"]:
        if not isinstance(bucket, dict) or not isinstance(bucket.get("id"), str):
            raise DataError("bucket")
        for source, ident, label in BUCKETS:
            if bucket["id"] != source:
                continue
            if ident in found:
                raise DataError("duplicate")
            percent = _percent(bucket.get("usedPercent"))
            try:
                resets_at = _when(bucket.get("resetsAt"))
            except DataError:
                # No usable reset (gantry sends null for a window with no usage): that limit is not posted,
                # its sibling still is. A failure is counted only when no bucket survives.
                found[ident] = None
                continue
            found[ident] = {"id": ident, "label": label, "percent": percent, "resets_at": resets_at}
    limits = [found[ident] for _s, ident, _l in BUCKETS if found.get(ident)]
    if not limits:
        raise DataError("empty")
    return {"claude": {"limits": limits}}


def _reap(proc: Any) -> None:
    """Kill the child if it is still running and collect it, so none is left behind."""
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.stdout.close()
    except OSError:
        pass
    proc.wait()


def default_orca() -> bytes:
    """Run ``orca account list --json`` and return its stdout. Raises OrcaError with a fixed code.

    stdout is read in chunks and at most ``ORCA_CAP`` bytes are kept; a longer reply kills the child.
    One ``TIMEOUT_S`` deadline covers the whole run: a timer kills the child, which ends the read.
    """
    try:
        proc = subprocess.Popen([ORCA_BIN, "account", "list", "--json"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        raise OrcaError("missing") from None
    expired = threading.Event()

    def expire() -> None:
        expired.set()
        try:
            proc.kill()
        except OSError:
            pass

    timer = threading.Timer(TIMEOUT_S, expire)
    timer.daemon = True
    timer.start()
    chunks: List[bytes] = []
    size = 0
    try:
        while size <= ORCA_CAP:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        timer.cancel()
        _reap(proc)
    if expired.is_set():
        raise OrcaError("timeout")
    if size > ORCA_CAP:
        raise OrcaError("toobig")
    if proc.returncode != 0:
        raise OrcaError("exit")
    return b"".join(chunks)


def _orca_when(value: Any) -> str:
    # Range first, as _percent does: comparing a huge int never overflows, but isfinite() would.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not WHEN_MIN_MS <= value < WHEN_MAX_MS:
        raise DataError("when")
    return datetime.fromtimestamp(int(value // 1000), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def orca_document(reply: Any, now: datetime) -> Dict[str, Any]:
    """Map Orca's parsed reply onto ``{"claude": {"limits": [...]}}``, or raise OrcaError(code).

    Reads only ``result.rateLimits.claude``: status ``ok``, ``updatedAt`` (epoch ms) no older than
    15 minutes and not more than 2 minutes ahead, then ``session`` and ``weekly``. A window with a
    bad percent or reset is dropped and its sibling still posts. Everything else is ignored.
    """
    result = reply.get("result") if isinstance(reply, dict) else None
    limits = result.get("rateLimits") if isinstance(result, dict) else None
    claude = limits.get("claude") if isinstance(limits, dict) else None
    if not isinstance(claude, dict):
        raise OrcaError("json")
    if claude.get("status") != "ok":
        raise OrcaError("status")
    updated = claude.get("updatedAt")
    now_ms = now.timestamp() * 1000.0
    # Range first (false for NaN, no overflow on a huge int): fresh means within the age window.
    if isinstance(updated, bool) or not isinstance(updated, (int, float)) \
            or not now_ms - ORCA_MAX_AGE_S * 1000 <= updated <= now_ms + ORCA_MAX_AHEAD_S * 1000:
        raise OrcaError("stale")
    found = []
    for source, ident, label in ORCA_WINDOWS:
        window = claude.get(source)
        if not isinstance(window, dict):
            continue
        try:
            found.append({"id": ident, "label": label, "percent": _percent(window.get("usedPercent")),
                          "resets_at": _orca_when(window.get("resetsAt"))})
        except DataError:
            continue
    if not found:
        raise OrcaError("empty")
    return {"claude": {"limits": found}}


def read_orca(deps: Deps) -> Dict[str, Any]:
    raw = deps.orca()
    try:
        reply = parse_json(raw)
    except DataError:
        raise OrcaError("json") from None
    return orca_document(reply, deps.now())


# --------------------------------------------------------------------------- #
# Hub
# --------------------------------------------------------------------------- #


def post(config: Dict[str, str], document: Dict[str, Any], deps: Deps) -> None:
    """POST the document to the hub. Raises StatusError for a non-200 and TransportError."""
    body = json.dumps(document, separators=(",", ":")).encode("utf-8")
    if len(body) > HUB_BODY_MAX:
        raise DataError("too-big")
    status, _reply = deps.http(
        "POST",
        config["hub_url"] + FEED_PATH,
        {FEED_HEADER: config["feed_secret"], "Content-Type": "application/json"},
        body,
        TIMEOUT_S,
        HUB_CAP,
    )
    if status != 200:
        raise StatusError(status)


# --------------------------------------------------------------------------- #
# One run
# --------------------------------------------------------------------------- #


def _send(config: Dict[str, str], document: Dict[str, Any], deps: Deps, ok_result: str) -> str:
    try:
        post(config, document, deps)
    except StatusError as exc:
        log(deps, "hub status=%d" % exc.status)
        return "hub-error"
    except TransportError as exc:
        log(deps, "hub kind=%s" % exc.kind)
        return "hub-error"
    except Exception as exc:  # noqa: BLE001 - class name only
        log(deps, "hub kind=%s" % type(exc).__name__)
        return "hub-error"
    log(deps, "hub status=200")
    return ok_result


def _run(deps: Deps) -> str:
    directory = app_dir(deps.home)
    try:
        config = load_config(directory)
    except ConfigError as exc:
        log(deps, "config problem=%s" % exc.code)
        return "config"

    document: Optional[Dict[str, Any]] = None
    try:
        document = read_orca(deps)
        log(deps, "orca ok limits=%d" % len(document["claude"]["limits"]))
    except OrcaError as exc:
        log(deps, "orca problem=%s" % exc.code)
    except Exception:  # noqa: BLE001 - never a value
        log(deps, "orca problem=error")

    if document is None:
        try:
            reply = fetch_limits(config, deps)
            document = to_document(reply)
            log(deps, "gantry status=200 limits=%d" % len(document["claude"]["limits"]))
        except StatusError as exc:
            log(deps, "gantry status=%d" % exc.status)
        except TransportError as exc:
            log(deps, "gantry kind=%s" % exc.kind)
        except DataError:
            log(deps, "gantry data=unusable")
        except Exception as exc:  # noqa: BLE001 - class name only
            log(deps, "gantry kind=%s" % type(exc).__name__)

    if document is not None:
        _remember(directory, 0, deps)
        return _send(config, document, deps, "posted")

    failures = min(read_failures(directory) + 1, FAILURES_MAX)
    _remember(directory, failures, deps)
    if failures < FAILURES_BEFORE_CLEAR:
        log(deps, "held failures=%d" % failures)
        return "held"
    log(deps, "clearing failures=%d" % failures)
    return _send(config, {"claude": None}, deps, "cleared")


def _remember(directory: Path, failures: int, deps: Deps) -> None:
    try:
        write_failures(directory, failures)
    except Exception:  # noqa: BLE001
        log(deps, "state write failed")


def run_once(deps: Optional[Deps] = None) -> str:
    """One pass. Returns ``posted``, ``cleared``, ``held``, ``config``, ``hub-error`` or ``error``. Never raises."""
    try:
        return _run(deps or Deps())
    except BaseException as exc:  # noqa: BLE001 - launchd must see exit 0
        try:
            log(deps or Deps(), "error kind=%s" % type(exc).__name__)
        except BaseException:  # noqa: BLE001
            pass
        return "error"


# --------------------------------------------------------------------------- #
# Install helpers (called by install.sh; secrets never touch the shell)
# --------------------------------------------------------------------------- #


def python_problem(path: str, checkout: Any, virtual_env: Optional[str]) -> Optional[str]:
    """Why ``path`` must not run the job: it lives in the checkout or a venv, or is not absolute. None when fine.

    A checkout can be removed or switch branches, and a venv can be deleted, which would break the job or run
    other code with the secret. The path is judged as given (not resolved), because a venv python is a link.
    """
    if not isinstance(path, str) or not path.startswith("/"):
        return "not-absolute"
    target = os.path.abspath(path)
    root = os.path.abspath(str(checkout))
    if target == root or target.startswith(root + os.sep):
        return "in-checkout"
    if virtual_env:
        env = os.path.abspath(virtual_env)
        if target.startswith(env + os.sep):
            return "venv"
    if os.path.exists(os.path.join(os.path.dirname(os.path.dirname(target)), "pyvenv.cfg")):
        return "venv"
    return None


def check_python(path: str, checkout: str) -> int:
    if sys.version_info < (3, 9):
        return 1
    return 1 if python_problem(path, checkout, os.environ.get("VIRTUAL_ENV")) else 0


def render_plist(template: str, python: str, script: str) -> str:
    for value in (python, script):
        if not value.startswith("/") or any(ord(c) < 32 for c in value):
            raise ValueError("path")
    return template.replace("__PYTHON__", escape(python)).replace("__SCRIPT__", escape(script))


def _ask(prompt: str, default: Optional[str], check: Callable[[str], Any], hidden: bool) -> str:
    for _ in range(3):
        shown = "%s%s: " % (prompt, " [%s]" % default if default else "")
        value = (getpass.getpass(shown) if hidden else input(shown)).strip() or (default or "")
        try:
            check(value)
            return value
        except (ValueError, ConfigError):
            print("That does not look right. Try again.")
    raise SystemExit("Too many tries.")


def install_config(home: Optional[Path] = None) -> int:
    home = Path(home or Path.home())
    directory = app_dir(home)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Run this in an interactive terminal: the secret and token are typed hidden.")
        return 1
    try:
        load_config(directory)
        if input("A working config exists. Keep it? [Y/n] ").strip().lower() in ("", "y", "yes"):
            print("Keeping the existing config.")
            return 0
    except ConfigError:
        pass
    hub = _ask("Hub address", "http://house.local", check_url, False)
    secret = _ask("Feed secret (64 hex characters, hidden)", None, lambda v: check_config_field(_SECRET, v), True)
    gantry = _ask("Gantry address", "http://127.0.0.1:7420", check_url, False)
    token = _ask("Gantry token (hidden)", None, lambda v: check_config_field(_TOKEN, v), True)
    write_config(directory, {"hub_url": hub, "feed_secret": secret, "gantry_url": gantry, "gantry_token": token})
    print("Config saved.")
    return 0


def check_config_field(pattern, value: str) -> None:
    if not pattern.fullmatch(value):
        raise ValueError("shape")


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        run_once()
        return 0
    if argv == ["install-config"]:
        return install_config()
    if len(argv) == 3 and argv[0] == "check-python":
        return check_python(argv[1], argv[2])
    if len(argv) == 4 and argv[0] == "render-plist":
        try:
            sys.stdout.write(render_plist(Path(argv[3]).read_text(), argv[1], argv[2]))
        except (ValueError, OSError):
            print("Could not render the plist.", file=sys.stderr)
            return 1
        return 0
    print("usage: macfeed.py [install-config | check-python PYTHON CHECKOUT | render-plist PYTHON SCRIPT TEMPLATE]", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
