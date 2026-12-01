"""The Claude usage feed: what the Mac posts and what the hub keeps of it.

Pure helpers for the boards service (``snaphouse.boards``) and the ``snaphouse feed``
command. The Mac job posts ``{"claude": {"limits": [...]}}`` to ``/api/boards/feed``
with a shared secret in ``X-Snaphouse-Feed``; the service fills ``blocks.claude`` of
``board-data.json`` from it.

Rules (the design's security review items):

* The secret is ``feed-secret`` in the private boards directory (0600 in a 0700
  directory). It is never logged, never returned by any route and never in the repo.
  A file that is missing, loose, a link, or not 64 hex characters means "not set up".
* The secret is compared in constant time. Missing and wrong look the same.
* Five wrong secrets inside a minute block the endpoint for the rest of that minute.
* The body is strict: exactly the pinned shape, real numbers, an offset on the time.
  Every refusal is one fixed sentence.
* The last accepted document is kept in ``claude.json`` (0600) so a restart keeps it.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import stat
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

SECRET_NAME = "feed-secret"
STORE_NAME = "claude.json"
MAX_BODY_BYTES = 4096
STALE_AFTER_S = 600
#: A steady feed moves the published ``as_of`` on at most this often.
AS_OF_STEP_S = 60
BAD_TRIES = 5
WINDOW_S = 60.0
SECRET_LEN = 64

BAD_BODY = "That feed body is not valid."
LIMIT_LABELS = {"five_hour": "5 hours", "weekly": "Week"}

_SECRET = re.compile(r"[0-9a-f]{64}")
_WHEN = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:\d\d)$")
_STORE_WHEN = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


class FeedError(Exception):
    """A refusal with an HTTP status and a fixed sentence."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _bad() -> FeedError:
    return FeedError(400, BAD_BODY)


def _reject_constant(_name: str):
    raise ValueError("NaN and Infinity are not JSON")


def _no_repeats(pairs):
    """``object_pairs_hook``: a repeated key at any depth is refused, never last-wins."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("repeated key")
        out[key] = value
    return out


#: A reset time outside this window (in UTC) is refused: it is not a real reset, and the
#: extremes of datetime overflow when converted between offsets.
WHEN_MIN = datetime(2000, 1, 1, tzinfo=timezone.utc)
WHEN_MAX = datetime(2101, 1, 1, tzinfo=timezone.utc)


def parse_when(value) -> datetime:
    """An ISO 8601 time with an explicit offset, as an aware datetime within 2000 to 2100 UTC."""
    if not isinstance(value, str) or len(value) > 40 or not _WHEN.match(value):
        raise _bad()
    try:
        when = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        if when.tzinfo is None:
            raise _bad()
        if not WHEN_MIN <= when.astimezone(timezone.utc) < WHEN_MAX:
            raise _bad()
    except (ValueError, OverflowError):
        raise _bad() from None
    return when


def _limit(item) -> dict:
    if not isinstance(item, dict) or set(item) != {"id", "label", "percent", "resets_at"}:
        raise _bad()
    ident, label, percent = item["id"], item["label"], item["percent"]
    if not isinstance(ident, str) or ident not in LIMIT_LABELS or label != LIMIT_LABELS[ident]:
        raise _bad()
    if isinstance(percent, bool) or not isinstance(percent, (int, float)):
        raise _bad()
    if not math.isfinite(percent) or not 0 <= percent <= 100:
        raise _bad()
    parse_when(item["resets_at"])
    return {"id": ident, "label": label, "percent": percent, "resets_at": item["resets_at"]}


def validate_limits(limits) -> List[dict]:
    if not isinstance(limits, list) or not 1 <= len(limits) <= 2:
        raise _bad()
    clean = [_limit(item) for item in limits]
    if len({l["id"] for l in clean}) != len(clean):
        raise _bad()
    return clean


def parse_body(raw: bytes) -> Optional[List[dict]]:
    """The limits a body carries, or None for ``{"claude": null}`` (clear). Raises FeedError(400)."""
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant, object_pairs_hook=_no_repeats)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise _bad() from None
    if not isinstance(doc, dict) or set(doc) != {"claude"}:
        raise _bad()
    claude = doc["claude"]
    if claude is None:
        return None
    if not isinstance(claude, dict) or set(claude) != {"limits"}:
        raise _bad()
    return validate_limits(claude["limits"])


def shown(limits: Optional[List[dict]]) -> Optional[dict]:
    """What the document shows: whole percent, reset to the minute in UTC. None for no data."""
    if not limits:
        return None
    out = []
    for item in limits:
        resets = parse_when(item["resets_at"]).astimezone(timezone.utc)
        out.append({
            "id": item["id"],
            "label": item["label"],
            "percent": int(math.floor(item["percent"] + 0.5)),
            "resets_at": resets.strftime("%Y-%m-%dT%H:%M:00Z"),
        })
    return {"limits": out}


# --------------------------------------------------------------------------- #
# Secret
# --------------------------------------------------------------------------- #


def read_secret(state_dir: Path) -> Optional[str]:
    """The secret, or None when the file is missing, loose, a link or not 64 hex characters."""
    state_dir = Path(state_dir)
    try:
        dir_stat = os.stat(state_dir)
        fd = os.open(state_dir / SECRET_NAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o177 or dir_stat.st_mode & 0o077:
            return None
        raw = os.read(fd, SECRET_LEN + 2)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    return text if _SECRET.fullmatch(text) else None


def secret_matches(secret: str, provided) -> bool:
    """Constant-time comparison. A missing or odd header is simply wrong."""
    if not isinstance(provided, str):
        provided = ""
    return hmac.compare_digest(provided.encode("utf-8"), secret.encode("utf-8"))


class RateLimit:
    """After BAD_TRIES wrong secrets inside a WINDOW_S window, refuse until the window ends.

    One global counter: the LAN has a handful of clients. The cost is that someone on the
    LAN can hold the feed off for a minute at a time; the secret is still never guessable.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._start: Optional[float] = None
        self._count = 0

    def _roll(self) -> None:
        if self._start is not None and self._clock() - self._start >= WINDOW_S:
            self._start, self._count = None, 0

    def blocked(self) -> bool:
        self._roll()
        return self._count >= BAD_TRIES

    def wrong(self) -> None:
        self._roll()
        if self._start is None:
            self._start = self._clock()
        self._count += 1


# --------------------------------------------------------------------------- #
# Store
# --------------------------------------------------------------------------- #


@dataclass
class Record:
    received: datetime
    limits: Optional[List[dict]]


def save_store(state_dir: Path, received: datetime, limits: Optional[List[dict]]) -> None:
    doc = {"version": 1, "as_of": received.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "limits": limits}
    state_dir = Path(state_dir)
    fd, tmp = tempfile.mkstemp(prefix=".claude.", dir=str(state_dir))
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(json.dumps(doc).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, state_dir / STORE_NAME)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_store(state_dir: Path) -> Optional[Record]:
    """The last accepted document, or None when the file is missing or bad."""
    try:
        # Like read_secret: a root command must not follow a link or block on a FIFO.
        fd = os.open(Path(state_dir) / STORE_NAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        raw = os.read(fd, MAX_BODY_BYTES * 2 + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(raw) > MAX_BODY_BYTES * 2:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant, object_pairs_hook=_no_repeats)
        if not isinstance(doc, dict) or doc.get("version") != 1:
            return None
        stamp = doc.get("as_of")
        if not isinstance(stamp, str) or not _STORE_WHEN.match(stamp):
            return None
        received = datetime.fromisoformat(stamp[:-1] + "+00:00")
        limits = doc.get("limits")
        return Record(received, None if limits is None else validate_limits(limits))
    except (OSError, ValueError, FeedError, RecursionError):
        return None
