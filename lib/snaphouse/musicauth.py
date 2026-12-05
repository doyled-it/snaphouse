"""The Mac helper's shared secret and the wrong-secret limiter for the music service.

Separate from the Claude feed secret: its own file (``music-secret``), its own limiter.
The secret is 64 hex characters, compared in constant time, never logged or returned.
"""

from __future__ import annotations

import hmac
import os
import re
import stat
import threading
import time
from pathlib import Path
from typing import Callable, Literal, Optional

SECRET_NAME = "music-secret"
SECRET_LEN = 64
BAD_TRIES = 5
WINDOW_S = 60.0
_SECRET = re.compile(r"[0-9a-f]{64}")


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


class Limiter:
    """After BAD_TRIES wrong secrets inside a WINDOW_S window, refuse until the window ends.

    One global counter (the LAN has a handful of clients). A request with no secret at
    all (None or empty) is "forbidden" and never counted, so a web page cannot lock the
    helper out. ``now`` must be monotonic (the default is ``time.monotonic``). The server
    is threaded, so ``check`` holds a lock for its whole body.
    """

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._lock = threading.Lock()
        self._start: Optional[float] = None
        self._count = 0

    def _roll(self) -> None:
        if self._start is not None and self._now() - self._start >= WINDOW_S:
            self._start, self._count = None, 0

    def check(self, secret_given: Optional[str], secret_real: str) -> Literal["ok", "forbidden", "limited"]:
        """"ok", "forbidden" (missing or wrong) or "limited" (too many wrong tries)."""
        if not secret_given:
            return "forbidden"
        with self._lock:
            self._roll()
            if self._count >= BAD_TRIES:
                return "limited"
            if isinstance(secret_given, str) and hmac.compare_digest(
                secret_given.encode("utf-8"), secret_real.encode("utf-8")
            ):
                return "ok"
            if self._start is None:
                self._start = self._now()
            self._count += 1
            return "forbidden"
