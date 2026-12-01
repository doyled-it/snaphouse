"""Builds ``board-data.json``, the one file the frames read for board blocks.

The document is ``{"version": 1, "generated_at", "blocks": {...}}`` with one entry
per block key (calendar, indoor, garage, litter, printer, claude), each
``{"as_of": iso|null, "stale_after_s": n, "data": {...}|null}``. Each block has its
own builder function in :data:`BUILDERS`, so a later change adds or fills one
block without touching the others, and a builder that fails blanks only its own
block. The printer block comes from the Bambu reader (``snaphouse.bambu``); the claude
block is a placeholder that keeps whatever a later change published (read back from
the previous document).

Sources: the calendar views the boards service keeps, and the hub's own
``homebody.json`` (read from disk, never through homebody's API). The garage and
litter blocks copy only the fields a tile needs; cat names and weights, the
garage's recent list and every setting stay out of the file.

The writer is atomic (temp file in the same directory, fsync, rename), mode 0644
so nginx can serve it, and writes nothing when the blocks are unchanged except a
refreshed ``generated_at`` at most once a minute. Nothing here logs.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Callable, Dict, List, Optional

from snaphouse import icscal

BLOCKS = ("calendar", "indoor", "garage", "litter", "printer", "claude")
#: How long a block's value may be believed after ``as_of``, per block.
STALE_AFTER_S = {
    "calendar": 1800,
    "indoor": 600,
    "garage": 300,
    "litter": 900,
    "printer": 300,
    "claude": 300,
}
MAX_EVENTS = 12
MAX_SOURCE_BYTES = 1024 * 1024
REFRESH_GENERATED_S = 60.0


@dataclass
class CalendarView:
    """What the document needs from one calendar: identity, color and its events."""

    id: str
    kind: str
    color: Optional[str]
    stale: bool
    events: List[icscal.Event] = field(default_factory=list)
    last_ok: Optional[datetime] = None


@dataclass
class Context:
    now: datetime
    homebody: Optional[dict]
    calendars: List[CalendarView]
    previous: Optional[dict]
    tz: tzinfo
    #: The Bambu reader's answer: (time of its last message, block data or None). None
    #: when no printer is configured.
    printer: Optional[tuple] = None


def _z(instant: datetime) -> str:
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _block(name: str, as_of: Optional[str], data: Optional[dict]) -> dict:
    return {"as_of": as_of, "stale_after_s": STALE_AFTER_S[name], "data": data}


# --------------------------------------------------------------------------- #
# Value checks: copy a value only when it has the expected shape.
# --------------------------------------------------------------------------- #


def _num(value, lo: float, hi: float):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not lo <= value <= hi:
        return None
    return value


def _word(value, pattern: str = r"^[a-z_]{1,24}$") -> Optional[str]:
    return value if isinstance(value, str) and re.match(pattern, value) else None


_ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$")


def _iso(value) -> Optional[str]:
    return value if isinstance(value, str) and _ISO.match(value) else None


def _text(value, limit: int = 40) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = "".join(c for c in value if c.isprintable()).strip()
    return cleaned[:limit] or None


def _updated(doc: dict) -> Optional[str]:
    return _iso(doc.get("updated"))


# --------------------------------------------------------------------------- #
# One builder per block
# --------------------------------------------------------------------------- #


def calendar_block(ctx: Context) -> dict:
    now_utc = ctx.now.astimezone(timezone.utc)
    rows = []
    for cal in ctx.calendars:
        for event in cal.events:
            if event.end.astimezone(timezone.utc) > now_utc:
                rows.append((event.start.astimezone(timezone.utc), event.title, cal.id, event))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    events = [
        {
            "calendar": cal_id,
            "start": event.start.astimezone(ctx.tz).isoformat(timespec="seconds"),
            "end": event.end.astimezone(ctx.tz).isoformat(timespec="seconds"),
            "title": event.title,
            "all_day": event.all_day,
        }
        for _, _, cal_id, event in rows[:MAX_EVENTS]
    ]
    calendars = [{"id": c.id, "kind": c.kind, "color": c.color, "stale": c.stale} for c in ctx.calendars]
    seen = [c.last_ok for c in ctx.calendars if c.last_ok is not None]
    as_of = _z(max(seen)) if seen else None
    return _block("calendar", as_of, {"calendars": calendars, "events": events})


def indoor_block(ctx: Context) -> dict:
    doc = ctx.homebody
    therm = doc.get("thermostat") if isinstance(doc, dict) else None
    if not isinstance(therm, dict):
        return _block("indoor", None, None)
    data = {
        "temp_f": _num(therm.get("temperature_f"), -60, 160),
        "target_f": _num(therm.get("setpoint_f"), -60, 160),
        "mode": _word(therm.get("mode"), r"^[a-z_]{1,20}$"),
    }
    return _block("indoor", _updated(doc), data)


def garage_block(ctx: Context) -> dict:
    doc = ctx.homebody
    garage = doc.get("garage") if isinstance(doc, dict) else None
    door = garage.get("door") if isinstance(garage, dict) else None
    state = _word(door.get("state")) if isinstance(door, dict) else None
    if state is None:
        return _block("garage", None, None)
    link = garage.get("link") if isinstance(garage.get("link"), dict) else {}
    data = {
        "state": state,
        "since": _iso(door.get("since")),
        "since_approximate": door.get("since_approximate") is True,
        "last_known_state": _word(door.get("last_known_state")),
        "position": _num(door.get("position"), 0, 100),
        "link_up": link.get("connected") is True,
        "last_seen": _iso(link.get("last_seen")),
        "obstruction": garage.get("obstruction") is True,
        "lockout": garage.get("lockout") is True,
    }
    return _block("garage", _updated(doc), data)


def litter_block(ctx: Context) -> dict:
    doc = ctx.homebody
    litter = doc.get("litter") if isinstance(doc, dict) else None
    if not isinstance(litter, dict):
        return _block("litter", None, None)
    robot = litter.get("robot") if isinstance(litter.get("robot"), dict) else {}
    visits = []
    for cat in litter.get("cats") if isinstance(litter.get("cats"), list) else []:
        stamp = _iso(cat.get("last_visit")) if isinstance(cat, dict) else None
        if stamp:
            visits.append(stamp)
    data = {
        "signed_in": litter.get("signed_in") is True,
        "online": robot.get("online") is True,
        "state": _word(robot.get("state")),
        "state_text": _text(robot.get("state_text")),
        "drawer_percent": _num(robot.get("drawer_percent"), 0, 100),
        "drawer_full": robot.get("drawer_full") is True,
        "litter_percent": _num(robot.get("litter_percent"), 0, 100),
        "last_visit": max(visits) if visits else None,
    }
    return _block("litter", _updated(doc), data)


def _kept_or_placeholder(name: str, ctx: Context) -> dict:
    """A block a later change fills elsewhere: keep what is published, else a placeholder."""
    previous = ctx.previous.get("blocks") if isinstance(ctx.previous, dict) else None
    block = previous.get(name) if isinstance(previous, dict) else None
    if (
        isinstance(block, dict)
        and set(block) == {"as_of", "stale_after_s", "data"}
        and (block["data"] is None or isinstance(block["data"], dict))
    ):
        return block
    return _block(name, None, None)


PRINTER_STATES = ("idle", "printing", "paused", "finished", "failed")
PRINTER_NAME_MAX = 60


def _printer_data(raw) -> Optional[dict]:
    """The printer tile fields, each copied only when it has the expected shape."""
    if not isinstance(raw, dict) or raw.get("state") not in PRINTER_STATES:
        return None
    percent, left = raw.get("percent"), raw.get("minutes_left")
    return {
        "state": raw["state"],
        "percent": int(percent) if _num(percent, 0, 100) is not None and float(percent).is_integer() else None,
        "minutes_left": int(left) if _num(left, 0, 60 * 24 * 60) is not None and float(left).is_integer() else None,
        "name": _text(raw.get("name"), PRINTER_NAME_MAX),
        "finished_at": _iso(raw.get("finished_at")),
        "failed_at": _iso(raw.get("failed_at")),
        "online": raw.get("online") is True,
        "urgent": "print_failed" if raw.get("urgent") == "print_failed" else None,
    }


def printer_block(ctx: Context) -> dict:
    """The Bambu reader's view. The service passes it in; no printer means a null block."""
    if not isinstance(ctx.printer, tuple) or len(ctx.printer) != 2:
        return _block("printer", None, None)
    as_of, data = ctx.printer
    stamp = _z(as_of) if isinstance(as_of, datetime) else None
    return _block("printer", stamp, _printer_data(data))


def claude_block(ctx: Context) -> dict:
    return _kept_or_placeholder("claude", ctx)


BUILDERS: Dict[str, Callable[[Context], dict]] = {
    "calendar": calendar_block,
    "indoor": indoor_block,
    "garage": garage_block,
    "litter": litter_block,
    "printer": printer_block,
    "claude": claude_block,
}


def build_document(ctx: Context) -> dict:
    blocks = {}
    for name in BLOCKS:
        try:
            blocks[name] = BUILDERS[name](ctx)
        except Exception:  # noqa: BLE001 - one block never blanks the document
            blocks[name] = _block(name, None, None)
    return {"version": 1, "generated_at": _z(ctx.now), "blocks": blocks}


# --------------------------------------------------------------------------- #
# Reading and writing files
# --------------------------------------------------------------------------- #


def _read_json(path: Path) -> Optional[dict]:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_SOURCE_BYTES + 1)
        if len(raw) > MAX_SOURCE_BYTES:
            return None
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def load_homebody(path: Path) -> Optional[dict]:
    """homebody's status file, or None when it is missing, unreadable or not an object."""
    return _read_json(path)


def load_previous(path: Path) -> Optional[dict]:
    """The document this service published last, for blocks a later change fills."""
    return _read_json(path)


class Writer:
    """Atomic publisher that skips unchanged documents."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._path = Path(path)
        self._clock = clock
        self._last_blocks: Optional[str] = None
        self._last_write: Optional[float] = None

    def publish(self, doc: dict) -> bool:
        """Write ``doc`` when its blocks changed, or its time is a minute stale."""
        blocks = json.dumps(doc["blocks"], sort_keys=True)
        now = self._clock()
        if (
            blocks == self._last_blocks
            and self._last_write is not None
            and now - self._last_write < REFRESH_GENERATED_S
        ):
            return False
        if not self._write(doc):
            return False
        self._last_blocks, self._last_write = blocks, now
        return True

    def _write(self, doc: dict) -> bool:
        tmp_name = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".board-data.", dir=str(self._path.parent))
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o644)
                handle.write(json.dumps(doc, indent=1).encode("utf-8") + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self._path)
            return True
        except OSError:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            return False
