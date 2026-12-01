"""The hub's read-only Bambu printer reader.

The printer is a Bambu Lab on the LAN, left in cloud mode. This module subscribes to
its local MQTT report topic (TLS, port 8883, user ``bblp``, the LAN access code as
the password) and keeps a running state for the board's printer block. It never
publishes (see :mod:`snaphouse.mqttmini`, which cannot build a PUBLISH packet).

Secrets and privacy (the design's security review items):

* The printer's host, serial and access code live only in
  ``<state>/printer.json``, mode 0600 in a 0700 directory. The reader refuses to run
  on a looser mode and logs only which problem it found (a fixed code), never the
  content. None of the three values, and no job name, is ever logged or put in an
  error text.
* The printer's certificate is self-signed. The leaf is pinned by SHA-256 on the
  first successful connect (``printer-cert.sha256``, 0600). A different certificate
  is refused before CONNECT is sent, so the access code never reaches it, until the
  owner runs ``snaphouse printer forget-cert``.
* The only address the reader will connect to is a LAN one (private, unique-local or
  link-local), on port 8883 only.
* The job name is personal data: it is held in memory for the board and is not
  written to the state file.

Bambu sends partial ("delta") reports and a subscribe-only client cannot ask for a
full one (``pushall`` is a publish), so state builds up as fields arrive. A field is
unknown until it has been seen; until a ``gcode_state`` has been seen (or a Finished
or Failed state was kept from before a restart) there is no data to show.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Optional, Set, Tuple

from snaphouse import mqttmini

PORT = 8883
USERNAME = "bblp"
CONFIG_NAME = "printer.json"
PIN_NAME = "printer-cert.sha256"
STATE_NAME = "printer-state.json"

ALIVE_WINDOW_S = 120      # online while a packet (a report or a PINGRESP) arrived this recently
DROPPED_GRACE_S = 30      # a dropped link reads online this long, so a quick reconnect does not flap
FIELDS_SEEN_MAX = 256
SEED_MAX_AGE_S = 86400    # a restored idle or printing state older than this is unknown until a live report
SAVE_EVERY_S = 300        # while the link is up, refresh the saved time at most this often
#: ``print_error`` a Bambu sets when the owner cancels a print (0x0300400C, "task cancelled").
#: A cancel ends in FAILED, but it is not a failure to alert on.
PRINT_ERROR_CANCELLED = 50348044
URGENT_WINDOW_S = 600
STALE_AFTER_S = 300
NAME_MAX = 60
MAX_CONFIG_BYTES = 4096
CONNECT_TIMEOUT_S = 20.0
CONFIG_RECHECK_S = 60.0
PIN_RECHECK_S = 300.0

_log = logging.getLogger("snaphouse.bambu")

_SERIAL = re.compile(r"^[0-9A-Za-z]{10,20}$")
_CODE = re.compile(r"^[0-9A-Za-z]{8}$")
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
_ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

PRINTING = {"RUNNING": "printing", "PREPARE": "printing", "PAUSE": "paused"}
KNOWN_STATES = {"IDLE", "FINISH", "FAILED", *PRINTING}


# --------------------------------------------------------------------------- #
# Shapes
# --------------------------------------------------------------------------- #


def valid_host(host) -> bool:
    """An IP address or a plain name: no scheme, path, port, user or spaces."""
    return isinstance(host, str) and len(host) <= 253 and bool(_HOST.match(host))


def valid_serial(serial) -> bool:
    return isinstance(serial, str) and bool(_SERIAL.match(serial))


def valid_code(code) -> bool:
    return isinstance(code, str) and bool(_CODE.match(code))


_LAN_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10"))


def lan_address_ok(ip: str) -> bool:
    """True for an RFC 1918, link-local or unique-local address and nothing else.

    An explicit list, not ``is_private``: that also admits 6to4 (``2002::/16``, which wraps
    a public IPv4), ``240.0.0.0/4``, mapped addresses and the documentation ranges.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr.version == net.version and addr in net for net in _LAN_NETWORKS)


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #


class ConfigError(Exception):
    """A config problem. ``code`` is one of a few fixed words; no content is ever carried."""

    def __init__(self, code: str) -> None:
        super().__init__(f"printer config problem: {code}")
        self.code = code


@dataclass(frozen=True)
class PrinterConfig:
    host: str = field(repr=False)
    serial: str = field(repr=False)
    access_code: str = field(repr=False)

    @property
    def topic(self) -> str:
        return f"device/{self.serial}/report"

    def __str__(self) -> str:
        return "PrinterConfig(...)"


def load_config(state_dir: Path) -> Optional[PrinterConfig]:
    """The printer config, None when there is none, :class:`ConfigError` when it is unsafe or bad."""
    state_dir = Path(state_dir)
    path = state_dir / CONFIG_NAME
    try:
        dir_stat = os.stat(state_dir)
    except OSError:
        return None
    try:
        # O_NONBLOCK so a FIFO planted by the service user cannot hang a root command or the reader.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise ConfigError("unreadable") from None
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ConfigError("unreadable")
        if file_stat.st_mode & 0o177:
            raise ConfigError("file-mode")
        if dir_stat.st_mode & 0o077:
            raise ConfigError("dir-mode")
        raw = os.read(fd, MAX_CONFIG_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError("invalid")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ConfigError("invalid") from None
    if not isinstance(doc, dict):
        raise ConfigError("invalid")
    host, serial, code = doc.get("host"), doc.get("serial"), doc.get("access_code")
    if not (valid_host(host) and valid_serial(serial) and valid_code(code)):
        raise ConfigError("invalid")
    return PrinterConfig(host, serial, code)


def write_private(path: Path, data: bytes, owner: Optional[Tuple[int, int]] = None) -> None:
    """Atomic write, mode 0600 from the first byte.

    ``owner`` (uid, gid) is applied with ``fchown`` on the open descriptor. Never by path:
    when root writes into a directory the service user owns, a path chown would follow a
    symlink the service user swapped in for the temp file.
    """
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            if owner is not None:
                os.fchown(handle.fileno(), owner[0], owner[1])
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- #
# Certificate pin
# --------------------------------------------------------------------------- #


class PinMismatch(Exception):
    """The printer showed a certificate other than the pinned one."""


def _read_nofollow(path: Path, limit: int = 256) -> Optional[str]:
    """The text of a regular file, never following a symlink; None when it is not readable."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return os.read(fd, limit).decode("ascii")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)


class CertPin:
    """The pinned leaf fingerprint. ``peek`` only reads; ``store`` writes (first use)."""

    def __init__(self, path: Path, owner: Optional[Callable[[], Optional[Tuple[int, int]]]] = None) -> None:
        self._path = Path(path)
        self._owner = owner

    def is_pinned(self) -> bool:
        return os.path.lexists(self._path)

    def peek(self, fingerprint: str) -> str:
        """``"new"`` when nothing is pinned, ``"matched"`` for the pinned one; else :class:`PinMismatch`."""
        if not _FINGERPRINT.match(fingerprint or ""):
            raise mqttmini.MqttError("no certificate")
        if not os.path.lexists(self._path):
            return "new"
        stored = (_read_nofollow(self._path) or "").strip()
        if _FINGERPRINT.match(stored) and secrets.compare_digest(stored, fingerprint):
            return "matched"
        pinned = stored[:8] if _FINGERPRINT.match(stored) else "unreadable"
        raise PinMismatch(f"printer certificate changed, not connecting (pinned {pinned}, saw {fingerprint[:8]})")

    def store(self, fingerprint: str) -> None:
        write_private(self._path, (fingerprint + "\n").encode("ascii"),
                      self._owner() if self._owner else None)

    def check(self, fingerprint: str) -> str:
        """Peek, and pin on first use. ``"pinned"`` or ``"matched"``."""
        if self.peek(fingerprint) == "matched":
            return "matched"
        self.store(fingerprint)
        return "pinned"

    def forget(self) -> bool:
        try:
            self._path.unlink()
            return True
        except FileNotFoundError:
            return False


def open_session(
    cfg: PrinterConfig,
    pin: CertPin,
    *,
    port: int = PORT,
    allow_address: Callable[[str], bool] = lan_address_ok,
    timeout_s: float = CONNECT_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
    ping_every: float = mqttmini.PING_EVERY_S,
    on_alive: Optional[Callable[[], None]] = None,
) -> Tuple[mqttmini.Session, str]:
    """Connect, check the pin, then CONNECT and SUBSCRIBE. Returns (session, pin result).

    The pin is checked right after the TLS handshake and before anything is sent, so a
    different certificate never sees the access code. A first-use pin is written only after
    the printer has accepted the login and the subscription, so a wrong device (a mistyped
    address, another broker on the LAN) is never pinned.
    """
    deadline = clock() + timeout_s
    sock = mqttmini.open_tls(cfg.host, port, deadline=deadline, allow_address=allow_address, clock=clock)
    try:
        fingerprint = mqttmini.peer_fingerprint(sock)
        result = pin.peek(fingerprint)
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise
    session = mqttmini.Session(sock, clock=clock, ping_every=ping_every, on_alive=on_alive)
    session.start(client_id="snaphouse-" + secrets.token_hex(4), username=USERNAME,
                  password=cfg.access_code, topic=cfg.topic, deadline=deadline)
    if result == "new":
        try:
            pin.store(fingerprint)
        except OSError:
            _log.warning("printer certificate pin could not be saved")
        result = "pinned"
    return session, result


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #


def _z(instant: datetime) -> str:
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_z(value) -> Optional[datetime]:
    if isinstance(value, str) and _ISO.match(value):
        try:
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _int(value, lo: int, hi: int) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        return None
    return value


def clean_name(value) -> Optional[str]:
    """A job name as one short printable line without its file extension."""
    if not isinstance(value, str):
        return None
    text = "".join(c for c in value if c.isprintable()).strip()
    text = re.sub(r"(\.gcode\.3mf|\.3mf|\.gcode)$", "", text, flags=re.IGNORECASE).strip()
    return text[:NAME_MAX] or None


class StateStore:
    """The little that must survive a restart: Finished or Failed, when, and the urgent window.

    No job name, no serial, no host.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    def load(self) -> dict:
        try:
            with open(self._path, "rb") as handle:
                doc = json.loads(handle.read(65536).decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            return {}
        if not isinstance(doc, dict) or doc.get("version") != 1:
            return {}
        sticky = doc.get("sticky")
        if sticky not in (None, "finished", "failed"):
            return {}
        out = {
            "sticky": sticky,
            "finished_at": _parse_z(doc.get("finished_at")),
            "failed_at": _parse_z(doc.get("failed_at")),
            "urgent_until": _parse_z(doc.get("urgent_until")),
            "last_state": doc.get("last_state") if doc.get("last_state") in KNOWN_STATES else None,
            "saved_at": _parse_z(doc.get("saved_at")),
        }
        if sticky == "finished" and out["finished_at"] is None:
            return {}
        if sticky == "failed" and out["failed_at"] is None:
            return {}
        return out

    def save(self, values: dict) -> None:
        doc = {"version": 1}
        for key, value in values.items():
            doc[key] = _z(value) if isinstance(value, datetime) else value
        try:
            write_private(self._path, json.dumps(doc).encode("utf-8"))
        except OSError:
            _log.warning("printer state could not be saved")


class PrinterState:
    """Merges delta reports into one running state and shows it as the board's block data."""

    def __init__(self, store: Optional[StateStore] = None) -> None:
        self._store = store
        self.last_message: Optional[datetime] = None
        #: When a packet last arrived from the printer (a report or a keepalive reply).
        self.alive_at: Optional[datetime] = None
        self._connected = True
        self._progress_seen = False
        self.fields_seen: Set[str] = set()
        self._raw: Optional[str] = None
        self._percent: Optional[int] = None
        self._minutes: Optional[int] = None
        self._subtask: Optional[str] = None
        self._gcode_file: Optional[str] = None
        self._print_error: Optional[int] = None
        self._err_active = False
        self._sticky: Optional[str] = None
        self._finished_at: Optional[datetime] = None
        self._failed_at: Optional[datetime] = None
        self._urgent_until: Optional[datetime] = None
        self._last_state: Optional[str] = None
        self._saved_at: Optional[datetime] = None
        if store is not None:
            kept = store.load()
            if kept:
                self._sticky = kept["sticky"]
                self._finished_at, self._failed_at = kept["finished_at"], kept["failed_at"]
                self._urgent_until, self._last_state = kept["urgent_until"], kept["last_state"]
                self._saved_at = kept["saved_at"]

    # -- merging ---------------------------------------------------------- #

    def heartbeat(self, now: datetime) -> None:
        """A packet arrived (a report or a PINGRESP): the printer is there."""
        self.alive_at = now
        self._maybe_save(now)

    def _maybe_save(self, now: datetime) -> None:
        """Keep the saved time fresh while the link is up (at most every few minutes), so a
        restart can tell a recent idle state from one that is days old."""
        if self._store is None or self._last_state is None:
            return
        if self._saved_at is None or (now - self._saved_at).total_seconds() >= SAVE_EVERY_S:
            self._saved_at = now
            self._store.save(self._persisted())

    def set_connected(self, connected: bool) -> None:
        self._connected = bool(connected)

    def merge(self, payload: bytes, now: datetime) -> bool:
        """Merge one report. True when it was a JSON object (so the printer is alive)."""
        try:
            doc = json.loads(payload.decode("utf-8"))
        except (ValueError, RecursionError, UnicodeDecodeError):
            return False
        if not isinstance(doc, dict):
            return False
        self.last_message = now
        self.alive_at = now
        report = doc.get("print")
        if not isinstance(report, dict):
            return True
        for key in report:
            if len(self.fields_seen) >= FIELDS_SEEN_MAX:
                break
            if isinstance(key, str) and len(key) <= 64:
                self.fields_seen.add(key)
        before = self._persisted_core()
        raw = report.get("gcode_state")
        if isinstance(raw, str) and raw in KNOWN_STATES:
            self._enter(raw, now)
        if "mc_percent" in report:
            value = _int(report["mc_percent"], 0, 100)
            if value is not None:
                self._percent = value
                self._progress_seen = True
        if "mc_remaining_time" in report:
            value = _int(report["mc_remaining_time"], 0, 60 * 24 * 60)
            if value is not None:
                self._minutes = value
                self._progress_seen = True
        if "subtask_name" in report and isinstance(report["subtask_name"], str):
            self._subtask = clean_name(report["subtask_name"])
        if "gcode_file" in report and isinstance(report["gcode_file"], str):
            self._gcode_file = clean_name(report["gcode_file"].rsplit("/", 1)[-1])
        if "print_error" in report:
            value = _int(report["print_error"], 0, 2**32)
            if value is not None:
                self._print_error = value
        self._error_urgency(now)
        if self._persisted_core() != before and self._store is not None:
            self._saved_at = now
            self._store.save(self._persisted())
        else:
            self._maybe_save(now)
        return True

    def _persisted_core(self) -> dict:
        core = self._persisted()
        core.pop("saved_at", None)
        return core

    def _persisted(self) -> dict:
        return {"sticky": self._sticky, "finished_at": self._finished_at, "failed_at": self._failed_at,
                "urgent_until": self._urgent_until, "last_state": self._last_state,
                "saved_at": self._saved_at}

    def _enter(self, raw: str, now: datetime) -> None:
        prior = self._raw if self._raw is not None else self._last_state
        self._raw = raw
        self._last_state = raw
        if raw in PRINTING:
            self._sticky = None
            self._finished_at = self._failed_at = None
            if prior is not None and prior not in PRINTING:
                # A new print: forget the last job's numbers until this one reports its own.
                self._percent = self._minutes = None
                self._subtask = self._gcode_file = None
                self._print_error = None
                self._err_active = False
                self._urgent_until = None
        elif raw == "FINISH" and prior != "FINISH":
            self._sticky, self._finished_at, self._failed_at = "finished", now, None
        elif raw == "FAILED" and prior != "FAILED":
            self._sticky, self._failed_at, self._finished_at = "failed", now, None
            self._urgent_until = now + timedelta(seconds=URGENT_WINDOW_S)

    def _error_urgency(self, now: datetime) -> None:
        printing = self._raw in PRINTING
        if not self._print_error:
            self._err_active = False
        elif self._print_error == PRINT_ERROR_CANCELLED:
            # The owner cancelled: the print ends in FAILED, but that is not a failure to alert on.
            self._err_active = True
            if self._sticky == "failed":
                self._urgent_until = None
        elif printing and not self._err_active:
            self._err_active = True
            self._urgent_until = now + timedelta(seconds=URGENT_WINDOW_S)

    # -- output ----------------------------------------------------------- #

    def _shows_print(self) -> bool:
        """Progress deltas that can only come from a print under way (not a settling 100 percent)."""
        return self._progress_seen and (
            (self._percent is not None and 0 < self._percent < 100) or bool(self._minutes))

    def _effective(self, now: datetime) -> Optional[str]:
        if self._raw in PRINTING:
            return PRINTING[self._raw]
        if self._raw is None and self._sticky and self._shows_print():
            return "printing"  # a print began while the hub was down: yield to it
        if self._sticky:
            return self._sticky
        if self._raw == "IDLE":
            return "idle"
        if self._raw is None:
            # Just restarted: show what was last known, but only as far as it can be trusted.
            old = self._saved_at is not None and (now - self._saved_at).total_seconds() > SEED_MAX_AGE_S
            if old:
                return None
            if self._last_state == "IDLE":
                return None if self._shows_print() else "idle"  # a print began while the hub was down
            if self._last_state in PRINTING and self._shows_print():
                return PRINTING[self._last_state]
        return None

    def view(self, now: datetime) -> Optional[dict]:
        """The board's block data, or None while no state is known."""
        state = self._effective(now)
        if state is None:
            return None
        live = state in ("printing", "paused")
        window = ALIVE_WINDOW_S if self._connected else DROPPED_GRACE_S
        online = self.alive_at is not None and (now - self.alive_at).total_seconds() <= window
        shows_name = state != "idle"
        urgent = self._urgent_until is not None and now < self._urgent_until
        return {
            "state": state,
            "percent": self._percent if live else None,
            "minutes_left": self._minutes if live else None,
            "name": (self._subtask or self._gcode_file) if shows_name else None,
            "finished_at": _z(self._finished_at) if state == "finished" and self._finished_at else None,
            "failed_at": _z(self._failed_at) if state == "failed" and self._failed_at else None,
            "online": bool(online),
            "urgent": "print_failed" if urgent else None,
        }


# --------------------------------------------------------------------------- #
# The reader thread
# --------------------------------------------------------------------------- #


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PrinterReader:
    """Keeps one subscription open and a :class:`PrinterState` current. Never raises out."""

    def __init__(
        self,
        state_dir: Path,
        *,
        port: int = PORT,
        allow_address: Callable[[str], bool] = lan_address_ok,
        now: Callable[[], datetime] = _utcnow,
        backoff: Optional[mqttmini.Backoff] = None,
        sleep_scale: float = 1.0,
        ping_every: float = mqttmini.PING_EVERY_S,
    ) -> None:
        self._ping_every = ping_every
        self._dir = Path(state_dir)
        self._port = port
        self._allow = allow_address
        self._now = now
        self._backoff = backoff or mqttmini.Backoff()
        self._scale = sleep_scale
        self._lock = threading.Lock()
        self._state = PrinterState(StateStore(self._dir / STATE_NAME))
        self._pin = CertPin(self._dir / PIN_NAME)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._logged: Set[str] = set()
        self.status = "starting"

    # -- public ------------------------------------------------------------ #

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="printer-reader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def snapshot(self) -> Tuple[Optional[datetime], Optional[dict]]:
        """(time the printer was last heard from, the block data or None).

        "Heard from" counts keepalive replies as well as reports, so a printer that is on
        and idle (and sends no report for hours) stays current and online.
        """
        with self._lock:
            return self._state.alive_at, self._state.view(self._now())

    def alive(self) -> bool:
        """True while the reader thread is still running (it can outlast stop() mid-connect)."""
        return self._thread is not None and self._thread.is_alive()

    def _drop(self) -> None:
        with self._lock:
            self._state.set_connected(False)

    def _beat(self) -> None:
        with self._lock:
            self._state.heartbeat(self._now())

    # -- internals ---------------------------------------------------------- #

    def _once(self, key: str, level: int, message: str) -> None:
        """Log a line once until the situation changes (so a retry loop does not flood)."""
        if key not in self._logged:
            self._logged = {key}
            _log.log(level, "%s", message)

    def run_session(self) -> bool:
        """One attempt: connect, read until the link drops or the reader stops.

        True when a subscription was established.
        """
        try:
            cfg = load_config(self._dir)
        except ConfigError as exc:
            self.status = "config"
            self._once(f"config-{exc.code}", logging.ERROR, f"printer reader not running: config problem ({exc.code})")
            return False
        if cfg is None:
            self.status = "unconfigured"
            return False
        try:
            session, _ = open_session(cfg, self._pin, port=self._port, allow_address=self._allow,
                                      ping_every=self._ping_every, on_alive=self._beat)
        except PinMismatch as exc:
            self._drop()
            self.status = "pin"
            self._once("pin", logging.ERROR, str(exc))
            return False
        except mqttmini.MqttError as exc:
            self._drop()
            self.status = "retrying"
            self._once(f"mqtt-{exc}", logging.WARNING, f"printer connection failed: {exc}")
            return False
        except Exception as exc:  # noqa: BLE001 - class name only
            self._drop()
            self.status = "retrying"
            self._once(f"err-{type(exc).__name__}", logging.ERROR, f"printer reader error={type(exc).__name__}")
            return False
        self.status = "connected"
        self._once("connected", logging.INFO, "printer connected")
        with self._lock:
            self._state.set_connected(True)
            self._state.heartbeat(self._now())
        topic = cfg.topic
        try:
            while not self._stop.is_set():
                message = session.next_message(1.0)
                if message is None or message.topic != topic:
                    continue
                with self._lock:
                    self._state.merge(message.payload, self._now())
                self._backoff.reset()
        except mqttmini.MqttError as exc:
            self.status = "retrying"
            self._once(f"mqtt-{exc}", logging.WARNING, f"printer connection lost: {exc}")
        except Exception as exc:  # noqa: BLE001
            self.status = "retrying"
            self._once(f"err-{type(exc).__name__}", logging.ERROR, f"printer reader error={type(exc).__name__}")
        finally:
            session.close()
            with self._lock:
                self._state.set_connected(False)
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_session()
            except Exception as exc:  # noqa: BLE001 - never let the thread die
                _log.error("printer reader error=%s", type(exc).__name__)
            if self.status in ("config", "unconfigured"):
                wait = CONFIG_RECHECK_S
            elif self.status == "pin":
                wait = PIN_RECHECK_S
            else:
                wait = self._backoff.next()
            self._stop.wait(wait * self._scale)


def printer_configured(state_dir: Path) -> bool:
    return (Path(state_dir) / CONFIG_NAME).exists()


def printer_stamp(state_dir: Path) -> Optional[Tuple[int, int]]:
    """(mtime, inode) of printer.json, or None: changes when `setup` replaces the file."""
    try:
        st = os.stat(Path(state_dir) / CONFIG_NAME)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_ino)

