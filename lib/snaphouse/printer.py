"""``snaphouse printer``: set up, probe and inspect the Bambu printer reader.

Run on the hub, as root (the settings live in a directory only the service user and
root can enter).

  setup        asks, with hidden input, for the printer's address, serial and
               access code; checks their shapes; writes ``printer.json`` (mode 0600).
               It echoes nothing and restarts nothing.
  probe        a one-shot, read-only check: connect, subscribe, wait up to 60 s, and
               say whether data flows. It prints only field names, the state, the
               percent and minutes left, and whether the certificate was pinned.
  forget-cert  removes the certificate pin (after replacing the printer).
  status       whether it is configured, pinned, and how old the last message is.

No command prints the address, serial, access code or job name, and none changes a
setting on the printer.
"""

from __future__ import annotations

import getpass
import ipaddress
import json
import os
import pwd
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, List, Optional, TextIO, Tuple

from snaphouse import bambu, mqttmini

DEFAULT_STATE_DIR = Path("/var/lib/snaphouse/boards")
DEFAULT_BOARD_DATA = Path("/var/lib/snaphouse/public/boards/board-data.json")
SERVICE_USER = "boards"
PROBE_WAIT_S = 60.0
PROBE_SETTLE_S = 3.0

_FIELD = re.compile(r"^[A-Za-z0-9_]{1,40}$")

USAGE = "usage: snaphouse printer setup | probe | forget-cert | status"


def service_owner() -> Optional[Tuple[int, int]]:
    """(uid, gid) of the service user when running as root; None otherwise.

    Ownership is applied to open file descriptors (``fchown``), never by path: the service
    user owns the directory, so a path could be swapped for a symlink under root's feet.
    """
    if os.geteuid() != 0:
        return None
    try:
        entry = pwd.getpwnam(SERVICE_USER)
    except KeyError:
        return None
    return entry.pw_uid, entry.pw_gid


def safe_field_names(names: Iterable[str]) -> List[str]:
    """Field names fit to print: plain identifiers only, sorted, at most 200."""
    return sorted(n for n in names if isinstance(n, str) and _FIELD.match(n))[:200]


# --------------------------------------------------------------------------- #
# setup
# --------------------------------------------------------------------------- #


def _check_host(host: str, allow: Callable[[str], bool]) -> Optional[str]:
    if not bambu.valid_host(host):
        return "The printer address must be an IP address or a name, with no http:// and no slash."
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return None
    if not allow(host):
        return "The printer address must be on the home network."
    return None


def cmd_setup(args, out: TextIO) -> int:
    if not args["is_tty"]():
        # Without a terminal getpass would echo what is typed, and the access code with it.
        print("Run this in a terminal so what you type stays hidden.", file=out)
        return 2
    ask = args["getpass"]
    host = ask("Printer address (typing is hidden): ").strip()
    serial = ask("Printer serial (typing is hidden): ").strip()
    code = ask("LAN access code (typing is hidden): ").strip()
    problem = _check_host(host, args["allow_address"])
    if problem is None and not bambu.valid_serial(serial):
        problem = "The serial must be 10 to 20 letters and digits."
    if problem is None and not bambu.valid_code(code):
        problem = "The access code must be 8 letters and digits."
    if problem is not None:
        print(problem, file=out)
        return 2
    state: Path = args["state_dir"]
    owner = args["owner"]()
    try:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(state, 0o700)
        if owner is not None:
            os.chown(state, owner[0], owner[1], follow_symlinks=False)
        try:
            old = bambu.load_config(state)
        except bambu.ConfigError:
            old = None
        doc = {"host": host, "serial": serial, "access_code": code}
        bambu.write_private(state / bambu.CONFIG_NAME, json.dumps(doc).encode("utf-8"), owner)
        if old is not None and (old.host != host or old.serial != serial):
            bambu.CertPin(state / bambu.PIN_NAME).forget()
    except OSError:
        print("Could not save the printer settings. Run this as root: sudo snaphouse printer setup", file=out)
        return 1
    print("Saved. Run: snaphouse printer probe", file=out)
    return 0


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #

_NEXT_STEP = ("Some printers only report to local clients in LAN Only mode. Whether to switch is "
              "your decision; this tool never changes a setting on the printer.")


def _no_data(out: TextIO) -> int:
    print("no data received", file=out)
    print(_NEXT_STEP, file=out)
    return 1


def cmd_probe(args, out: TextIO) -> int:
    state_dir: Path = args["state_dir"]
    try:
        cfg = bambu.load_config(state_dir)
    except bambu.ConfigError as exc:
        print(f"The printer settings are not safe to use ({exc.code}). Run: snaphouse printer setup", file=out)
        return 1
    if cfg is None:
        print("The printer is not set up. Run: snaphouse printer setup", file=out)
        return 1
    pin = bambu.CertPin(state_dir / bambu.PIN_NAME, args["owner"])
    try:
        session, pin_result = bambu.open_session(cfg, pin, port=args["port"], allow_address=args["allow_address"])
    except bambu.PinMismatch as exc:
        print(str(exc), file=out)
        print("If the printer was replaced, run: snaphouse printer forget-cert", file=out)
        return 1
    except mqttmini.MqttError as exc:
        print(f"Could not connect: {exc}", file=out)
        return _no_data(out)
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Could not connect ({type(exc).__name__}).", file=out)
        return _no_data(out)

    print("certificate: " + ("pinned now (first use)" if pin_result == "pinned"
                             else "matches the pinned certificate"), file=out)
    state = bambu.PrinterState()  # in memory only: a probe writes no state
    count = 0
    started = time.monotonic()
    first_at: Optional[float] = None
    try:
        while time.monotonic() - started < args["wait_s"]:
            message = session.next_message(1.0)
            if message is None or message.topic != cfg.topic:
                if first_at is not None and state.view(datetime.now(timezone.utc)) is not None \
                        and time.monotonic() - first_at >= args["settle_s"]:
                    break
                continue
            if state.merge(message.payload, datetime.now(timezone.utc)):
                count += 1
                if first_at is None:
                    first_at = time.monotonic()
            if first_at is not None and state.view(datetime.now(timezone.utc)) is not None \
                    and time.monotonic() - first_at >= args["settle_s"]:
                break
    except mqttmini.MqttError as exc:
        print(f"The connection ended: {exc}", file=out)
    finally:
        session.close()

    if count == 0:
        return _no_data(out)
    print(f"messages received: {count}", file=out)
    names = safe_field_names(state.fields_seen)
    print("fields: " + (", ".join(names) if names else "none"), file=out)
    view = state.view(datetime.now(timezone.utc))
    if view is None:
        print("state: not reported yet (a new connection only receives changes)", file=out)
    else:
        print(f"state: {view['state']}", file=out)
        print(f"percent: {view['percent'] if view['percent'] is not None else 'unknown'}", file=out)
        print(f"minutes left: {view['minutes_left'] if view['minutes_left'] is not None else 'unknown'}", file=out)
    print("data flowing (the printer's mode was not changed)", file=out)
    return 0


# --------------------------------------------------------------------------- #
# forget-cert and status
# --------------------------------------------------------------------------- #


def cmd_forget(args, out: TextIO) -> int:
    try:
        removed = bambu.CertPin(args["state_dir"] / bambu.PIN_NAME).forget()
    except OSError:
        print("Could not remove the pin. Run this as root.", file=out)
        return 1
    if removed:
        print("Certificate pin removed. The next connection pins whatever certificate the printer shows.", file=out)
    else:
        print("There was no certificate pin to remove.", file=out)
    return 0


def _age_text(as_of: str) -> str:
    try:
        then = datetime.strptime(as_of, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return "none yet"
    seconds = max(int((datetime.now(timezone.utc) - then).total_seconds()), 0)
    return f"{seconds} s ago" if seconds < 60 else f"{seconds // 60} min ago"


def cmd_status(args, out: TextIO) -> int:
    state_dir: Path = args["state_dir"]
    try:
        cfg = bambu.load_config(state_dir)
    except bambu.ConfigError as exc:
        print(f"configured: yes (the settings file is not safe to use: {exc.code})", file=out)
        cfg = None
        configured = True
    else:
        configured = cfg is not None
        print(f"configured: {'yes' if configured else 'no'}", file=out)
    if configured:
        pinned = bambu.CertPin(state_dir / bambu.PIN_NAME).is_pinned()
        print(f"certificate: {'pinned' if pinned else 'not pinned yet'}", file=out)
    age = "none yet"
    try:
        doc = json.loads(Path(args["board_data"]).read_text(encoding="utf-8"))
        block = doc["blocks"]["printer"]
        if isinstance(block, dict) and block.get("as_of"):
            age = _age_text(block["as_of"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    print(f"last message: {age}", file=out)
    return 0


COMMANDS = {"setup": cmd_setup, "probe": cmd_probe, "forget-cert": cmd_forget, "status": cmd_status}


def main(
    argv: Optional[List[str]] = None,
    *,
    getpass_fn: Callable[[str], str] = getpass.getpass,
    out: Optional[TextIO] = None,
    state_dir: Path = DEFAULT_STATE_DIR,
    board_data: Path = DEFAULT_BOARD_DATA,
    owner: Callable[[], Optional[Tuple[int, int]]] = service_owner,
    is_tty: Callable[[], bool] = lambda: sys.stdin.isatty(),
    port: int = bambu.PORT,
    allow_address: Callable[[str], bool] = bambu.lan_address_ok,
    wait_s: float = PROBE_WAIT_S,
    settle_s: float = PROBE_SETTLE_S,
) -> int:
    out = out or sys.stdout
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(USAGE, file=sys.stderr if out is sys.stdout else out)
        return 2
    args = {"getpass": getpass_fn, "state_dir": Path(state_dir), "board_data": board_data, "owner": owner, "is_tty": is_tty,
            "port": port, "allow_address": allow_address, "wait_s": wait_s, "settle_s": settle_s}
    try:
        return COMMANDS[argv[0]](args, out)
    except (KeyboardInterrupt, EOFError):
        print("Cancelled.", file=out)
        return 1
    except Exception as exc:  # noqa: BLE001 - class name only, never the message
        print(f"snaphouse printer failed ({type(exc).__name__}).", file=out)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
