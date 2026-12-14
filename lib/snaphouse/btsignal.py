"""Log the Bluetooth link quality of a phone playing into the hub.

Why: on 2026-12-14 every room cut out while a phone played to the hub over
Bluetooth from another floor, and nothing recorded the link, so range could not be
told from interference. This is a read-only logger. While a device is connected to
the hub's receive adapter it samples the link every SAMPLE_S seconds with
`btmgmt conn-info` and writes one journal line per sample (RSSI, TX power, the
device's alias). When the device goes away it writes one summary line (samples,
min, median, max RSSI). It changes nothing: no audio path, buffer or setting.

Formats are those of BlueZ 5.66 (Debian 12), from tools/btmgmt.c:

    Connection Information for <addr> (BR/EDR)
    \\tRSSI -62\\tTX power 4\\tmaximum TX power 12

and `bluetoothctl devices Connected` ("Device <addr> <alias>", default controller
only, hence the `select` first). Idle cost: one `bluetoothctl` run every
IDLE_POLL_S seconds and nothing else; no sampling with nothing connected.

The address of a phone is never logged (AGENTS.md: no addresses in logs); the
alias is, because the owner asked to tell phones apart. Stdlib only, except that
the receive adapter's address is read from local.yml by the pairing module.
"""

from __future__ import annotations

import argparse
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

SAMPLE_S = 5
IDLE_POLL_S = 10
TOOL_TIMEOUT_S = 8

# The kernel reports 127 for an RSSI or TX power it does not know.
_UNKNOWN = 127

_MAC = r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_DEVICE = re.compile(rf"Device\s+({_MAC})\s+(.+?)\s*$")
_CONN_INFO = re.compile(
    r"RSSI\s+(-?\d+)\s+TX power\s+(-?\d+)\s+maximum TX power\s+(-?\d+)"
)


@dataclass(frozen=True)
class Reading:
    rssi: Optional[int]
    tx_power: Optional[int]
    max_tx_power: Optional[int]


def _known(value: int) -> Optional[int]:
    return None if value == _UNKNOWN else value


def parse_connected(text: str) -> list[tuple[str, str]]:
    """(address, alias) for each `Device <addr> <alias>` line, in order."""
    found = []
    for line in _ANSI.sub("", text).splitlines():
        match = _DEVICE.search(line)
        if match:
            found.append((match.group(1).upper(), match.group(2)))
    return found


def parse_conn_info(text: str) -> Optional[Reading]:
    """The reading from `btmgmt conn-info` output, or None when it failed."""
    match = _CONN_INFO.search(text)
    if not match:
        return None
    rssi, tx, max_tx = (int(g) for g in match.groups())
    return Reading(_known(rssi), _known(tx), _known(max_tx))


@dataclass
class Session:
    """One device's connection: its alias and the RSSI values seen."""

    alias: str
    rssi: list[int] = field(default_factory=list)

    def add(self, reading: Optional[Reading]) -> None:
        if reading is not None and reading.rssi is not None:
            self.rssi.append(reading.rssi)

    def summary(self):
        """(samples, min, median, max), or None with no usable sample."""
        if not self.rssi:
            return None
        return (
            len(self.rssi),
            min(self.rssi),
            statistics.median(self.rssi),
            max(self.rssi),
        )


def _quote(alias: str) -> str:
    clean = "".join(c if c.isprintable() else " " for c in alias)
    return '"' + clean.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _val(value: Optional[int]) -> str:
    return "unknown" if value is None else str(value)


def sample_line(alias: str, reading: Optional[Reading]) -> str:
    head = f"bt-signal: sample device={_quote(alias)}"
    if reading is None:
        return f"{head} rssi=unavailable"
    return (
        f"{head} rssi={_val(reading.rssi)} tx_power={_val(reading.tx_power)}"
        f" max_tx_power={_val(reading.max_tx_power)}"
    )


def summary_line(alias: str, summary) -> str:
    head = f"bt-signal: end device={_quote(alias)}"
    if summary is None:
        return f"{head} samples=0"
    count, low, median, high = summary
    return (
        f"{head} samples={count} rssi_min={low} rssi_median={median:g}"
        f" rssi_max={high}"
    )


class Monitor:
    """Tracks connected devices. `tick()` does one pass and says how long to wait."""

    def __init__(
        self,
        list_connected: Callable[[], list[tuple[str, str]]],
        read: Callable[[str], Optional[Reading]],
        log: Callable[[str], None],
        sessions: Optional[dict[str, Session]] = None,
    ) -> None:
        self._list = list_connected
        self._read = read
        self._log = log
        self.sessions: dict[str, Session] = {} if sessions is None else sessions

    def tick(self) -> int:
        try:
            connected = self._list()
        except (OSError, subprocess.SubprocessError):
            return IDLE_POLL_S
        present = dict(connected)
        for addr in [a for a in self.sessions if a not in present]:
            gone = self.sessions.pop(addr)
            self._log(summary_line(gone.alias, gone.summary()))
        for addr, alias in connected:
            if addr not in self.sessions:
                self.sessions[addr] = Session(alias)
                self._log(f"bt-signal: start device={_quote(alias)}")
            session = self.sessions[addr]
            try:
                reading = self._read(addr)
            except (OSError, subprocess.SubprocessError):
                reading = None
            session.add(reading)
            self._log(sample_line(session.alias, reading))
        return SAMPLE_S if self.sessions else IDLE_POLL_S


def hci_index(name: str) -> str:
    match = re.fullmatch(r"hci(\d+)", name)
    if not match:
        raise ValueError(f"not an hciN controller name: {name!r}")
    return match.group(1)


def make_lister(adapter: str, run=subprocess.run):
    """Connected devices of the receive adapter, via bluetoothctl."""

    def list_connected() -> list[tuple[str, str]]:
        done = run(
            ["bluetoothctl"],
            input=f"select {adapter}\ndevices Connected\n",
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT_S,
            check=False,
        )
        return parse_connected(done.stdout)

    return list_connected


def make_reader(hci: Optional[str], run=subprocess.run):
    """One `btmgmt conn-info` read of a connected device's link."""
    prefix = ["btmgmt"]
    if hci is not None:
        prefix += ["--index", hci_index(hci)]

    def read(address: str) -> Optional[Reading]:
        done = run(
            [*prefix, "conn-info", address],
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT_S,
            check=False,
        )
        return parse_conn_info(done.stdout)

    return read


def _receive_adapter(settings: Path) -> Optional[str]:
    from snaphouse.pairing import _load_local

    value = _load_local(settings).get("bt_receive_adapter")
    return str(value) if value else None


def run(adapter: str, *, sleep=time.sleep) -> None:
    """Loop forever. The controller's hciN is resolved fresh each pass."""
    from snaphouse.adapters import AdapterNotFound, resolve_adapter

    def log(line: str) -> None:
        print(line, flush=True)

    def read(address: str) -> Optional[Reading]:
        return make_reader(resolve_adapter(adapter))(address)

    monitor = Monitor(make_lister(adapter), read, log)
    while True:
        try:
            wait = monitor.tick()
        except AdapterNotFound:
            wait = IDLE_POLL_S
        sleep(wait)


def main(argv: Optional[list[str]] = None) -> int:
    from snaphouse.pairing import LOCAL_SETTINGS

    parser = argparse.ArgumentParser(prog="snaphouse.btsignal")
    parser.add_argument("--settings", type=Path, default=LOCAL_SETTINGS)
    args = parser.parse_args(argv)
    adapter = _receive_adapter(args.settings)
    if not adapter:
        print("bt-signal: bt_receive_adapter is not set; nothing to watch", file=sys.stderr)
        return 1
    run(adapter)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
