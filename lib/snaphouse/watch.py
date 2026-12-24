"""snaphouse watch: disk and memory checks from a ten minute systemd timer.

`snaphouse watch run` takes one reading and alerts through ntfy when something
has gone wrong, once, not every ten minutes.

- Disk: root filesystem over 85 percent. One alert per calendar day while it stays
  over; dropping to 85 or less forgets the day, so a new rise alerts again.
- Memory: three bad samples in a row (thirty minutes) raise one alert for the
  episode, and the first good sample after it sends a recovery note. A sample is
  bad when `/proc/pressure/memory` says `some avg60` is above 20, or, on a host
  without pressure stall information (the Pis' kernels have it off), when
  MemAvailable is under 10 percent of MemTotal, or MemAvailable is under 25 percent
  and swap use is over 50 percent. Swap alone is not a trigger: a Pi with a small
  swap parks idle pages there and sits above half with plenty of RAM free.

State is /var/lib/snaphouse/watch.json (0600, written atomically). A corrupt or
oddly shaped file is reset. A send that did not go out is not remembered as sent,
so the next run tries again, unless ntfy is configured: then notify has spooled it
and flushes it later, so it counts as delivered (one spooled alert while the server
is down, not one per run). A host without ntfy settings keeps retrying. Nothing here can fail a machine: every error is
swallowed and the exit status is 0.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

STATE_PATH = Path("/var/lib/snaphouse/watch.json")
PSI_PATH = Path("/proc/pressure/memory")
MEMINFO_PATH = Path("/proc/meminfo")

DISK_LIMIT_PCT = 85
PSI_LIMIT = 20.0
MEM_AVAILABLE_MIN_PCT = 10
SWAP_USED_MAX_PCT = 50
SWAP_MEM_AVAILABLE_MAX_PCT = 25
BAD_SAMPLES = 3


@dataclass(frozen=True)
class Sample:
    disk_pct: int
    memory_bad: bool
    memory_detail: str  # "psi" or "meminfo", for the alert text only


# Readings -------------------------------------------------------------------------


def psi_bad(text: str) -> bool | None:
    """True when `some avg60` is above the limit; None when the text has no such line."""
    for line in text.splitlines():
        if line.startswith("some "):
            match = re.search(r"\bavg60=([0-9]+(?:\.[0-9]+)?)", line)
            if match:
                return float(match.group(1)) > PSI_LIMIT
    return None


def _meminfo_kb(text: str, key: str) -> int | None:
    match = re.search(rf"^{key}:\s+(\d+)\s*kB", text, re.M)
    return int(match.group(1)) if match else None


def meminfo_bad(text: str) -> bool | None:
    """MemAvailable under 10 percent of total, or under 25 percent with swap over half used."""
    total = _meminfo_kb(text, "MemTotal")
    available = _meminfo_kb(text, "MemAvailable")
    if not total or available is None:
        return None
    if available * 100 < total * MEM_AVAILABLE_MIN_PCT:
        return True
    if available * 100 >= total * SWAP_MEM_AVAILABLE_MAX_PCT:
        return False
    swap_total = _meminfo_kb(text, "SwapTotal") or 0
    swap_free = _meminfo_kb(text, "SwapFree")
    if swap_total > 0 and swap_free is not None:
        if (swap_total - swap_free) * 100 > swap_total * SWAP_USED_MAX_PCT:
            return True
    return False


def _disk_used_pct(path: str = "/") -> int:
    usage = os.statvfs(path)
    used = (usage.f_blocks - usage.f_bfree) * usage.f_frsize
    total = used + usage.f_bavail * usage.f_frsize
    return int(round(used * 100 / total)) if total else 0


def read_sample(
    *,
    psi_path: Path = PSI_PATH,
    meminfo_path: Path = MEMINFO_PATH,
    disk_pct: Callable[[], int] = _disk_used_pct,
) -> Sample:
    bad: bool | None = None
    detail = "meminfo"
    try:
        if Path(psi_path).exists():
            bad = psi_bad(Path(psi_path).read_text())
            detail = "psi"
    except OSError:
        bad = None
    if bad is None:
        detail = "meminfo"
        try:
            bad = meminfo_bad(Path(meminfo_path).read_text())
        except OSError:
            bad = None
    try:
        pct = int(disk_pct())
    except OSError:
        pct = 0
    return Sample(disk_pct=pct, memory_bad=bool(bad), memory_detail=detail)


# State ----------------------------------------------------------------------------


def _fresh_state() -> dict:
    return {"v": 1, "disk": {"alerted_day": None}, "memory": {"streak": 0, "alerting": False}}


def load_state(path: Path) -> dict:
    """The saved state, or a fresh one when the file is missing, corrupt or the wrong shape."""
    try:
        data = json.loads(Path(path).read_text())
        disk = data["disk"]
        memory = data["memory"]
        day = disk["alerted_day"]
        streak = memory["streak"]
        alerting = memory["alerting"]
        if not (day is None or isinstance(day, str)):
            raise ValueError("day")
        if type(streak) is not int or streak < 0 or type(alerting) is not bool:
            raise ValueError("memory")
        return {"v": 1, "disk": {"alerted_day": day}, "memory": {"streak": streak, "alerting": alerting}}
    except (OSError, ValueError, KeyError, TypeError):
        return _fresh_state()


def save_state(path: Path, state: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(state, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# The check ------------------------------------------------------------------------


def _send(notify, title, message, **kw) -> bool:
    try:
        return bool(notify(title, message, **kw))
    except Exception as exc:  # noqa: BLE001 - a message must never break a check
        print(f"snaphouse watch: notify failed ({type(exc).__name__})", file=sys.stderr)
        return False


def _record(host: str, now: datetime, ok: bool, disk_pct: int) -> dict:
    return {
        "v": 1,
        "host": host,
        "kind": "watch",
        "ts": now.isoformat(timespec="seconds"),
        "ok": ok,
        "upgraded": 0,
        "rebooted": False,
        "rolled_back": False,
        "cve_high": 0,
        "disk_pct": int(disk_pct),
    }


def _log(notify, host, now, ok, disk_pct) -> None:
    _send(notify, f"{host} watch", "", topic="log", priority="min", record=_record(host, now, ok, disk_pct))


def run_watch(
    *,
    now: datetime,
    sample: Callable[[], Sample],
    notify,
    state_path: Path,
    host: str,
    configured: Callable[[], bool] = lambda: False,
) -> dict:
    """One reading. Returns the state it saved.

    `configured` says whether ntfy is set up: a send that returned False then was
    spooled, which counts as delivered for the state.
    """
    def _delivered(sent: bool) -> bool:
        if sent:
            return True
        try:
            return bool(configured())
        except Exception:  # noqa: BLE001
            return False

    state = load_state(state_path)
    reading = sample()
    today = now.date().isoformat()

    disk = state["disk"]
    if reading.disk_pct > DISK_LIMIT_PCT:
        if disk["alerted_day"] != today:
            sent = _send(
                notify,
                f"{host}: disk {reading.disk_pct} percent full",
                f"The disk on {host} is {reading.disk_pct} percent full (alert limit {DISK_LIMIT_PCT}).",
                priority="high",
                tags=("floppy_disk",),
            )
            if _delivered(sent):
                disk["alerted_day"] = today
                _log(notify, host, now, False, reading.disk_pct)
    else:
        disk["alerted_day"] = None

    memory = state["memory"]
    if reading.memory_bad:
        memory["streak"] += 1
        if memory["streak"] >= BAD_SAMPLES and not memory["alerting"]:
            how = (
                "memory pressure is high"
                if reading.memory_detail == "psi"
                else "free memory is low or swap is heavily used"
            )
            sent = _send(
                notify,
                f"{host}: memory trouble",
                f"On {host} {how}, for {BAD_SAMPLES} checks in a row.",
                priority="high",
                tags=("warning",),
            )
            if _delivered(sent):
                memory["alerting"] = True
                _log(notify, host, now, False, reading.disk_pct)
    else:
        memory["streak"] = 0
        if memory["alerting"]:
            sent = _send(
                notify,
                f"{host}: memory recovered",
                f"Memory on {host} is back to normal.",
                priority="default",
                tags=("white_check_mark",),
            )
            if _delivered(sent):
                memory["alerting"] = False
                _log(notify, host, now, True, reading.disk_pct)

    try:
        save_state(state_path, state)
    except OSError as exc:
        print(f"snaphouse watch: could not save state ({type(exc).__name__})", file=sys.stderr)
    return state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snaphouse watch", description="Disk and memory checks: run.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="take one reading and alert if needed")
    parser.parse_args(sys.argv[1:] if argv is None else argv)

    from snaphouse import notify as notify_mod

    try:
        run_watch(
            now=datetime.now().astimezone(),
            sample=read_sample,
            notify=notify_mod.send,
            configured=notify_mod.configured,
            state_path=STATE_PATH,
            host=socket.gethostname(),
        )
    except Exception as exc:  # noqa: BLE001 - a monitor must not fail the machine
        print(f"snaphouse watch: failed ({type(exc).__name__})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
