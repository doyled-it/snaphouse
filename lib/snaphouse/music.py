"""``snaphouse music``: set up and inspect the Mac helper secret (hub, as root).

  setup    creates the shared secret when there is none and prints it once.
  rotate   replaces the secret and prints the new one once.
  status   whether a secret exists and how long ago the helper last polled. Never the secret.

The secret is shown only on a terminal, so it never lands in a log or a pipe, and no
command shows it again. There is no ``show``; if it is lost, run ``rotate``.
"""

from __future__ import annotations

import os
import pwd
import secrets
import stat
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, TextIO, Tuple

from snaphouse import bambu, musicauth

SERVICE_USER = "music"
DEFAULT_STATE_DIR = Path("/var/lib/snaphouse/music")
LAST_POST_NAME = "last-poll"
USAGE = "usage: snaphouse music setup | rotate | status"


def service_owner() -> Optional[Tuple[int, int]]:
    """(uid, gid) of the music service user when running as root; None otherwise.

    Applied with ``fchown`` on an open descriptor, never by path.
    """
    if os.geteuid() != 0:
        return None
    try:
        entry = pwd.getpwnam(SERVICE_USER)
    except KeyError:
        return None
    return entry.pw_uid, entry.pw_gid


def _tty_gate(is_tty: Callable[[], bool], out: TextIO) -> bool:
    if is_tty():
        return True
    print("The secret is shown only on a terminal. Run this command in an interactive shell, not a pipe or a log.", file=out)
    return False


def _dir_ok(state_dir: Path, out: TextIO) -> bool:
    try:
        info = os.lstat(state_dir)
    except OSError:
        print("The music directory does not exist yet. Apply the hub first.", file=out)
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        print("The music directory must be private (mode 0700). Fix that first.", file=out)
        return False
    return True


def _write_and_show(state_dir: Path, owner, out: TextIO) -> None:
    secret = secrets.token_hex(32)
    bambu.write_private(state_dir / musicauth.SECRET_NAME, secret.encode("ascii"), owner())
    print("Music secret (shown once, paste it into the Mac install):", file=out)
    print(secret, file=out)


def _last_poll_age(state_dir: Path, now: float) -> Optional[int]:
    """Seconds since the helper last polled, from the stamp file's mtime; None when absent."""
    try:
        fd = os.open(state_dir / LAST_POST_NAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
    except OSError:
        return None
    finally:
        os.close(fd)
    if not stat.S_ISREG(info.st_mode):
        return None
    return max(int(now - info.st_mtime), 0)


def cmd_setup(args, out: TextIO) -> int:
    if not _tty_gate(args["is_tty"], out) or not _dir_ok(args["state_dir"], out):
        return 1
    if musicauth.read_secret(args["state_dir"]) is not None:
        print("A music secret already exists. Use `snaphouse music rotate` to replace it.", file=out)
        return 0
    _write_and_show(args["state_dir"], args["owner"], out)
    return 0


def cmd_rotate(args, out: TextIO) -> int:
    if not _tty_gate(args["is_tty"], out) or not _dir_ok(args["state_dir"], out):
        return 1
    if musicauth.read_secret(args["state_dir"]) is None:
        print("There is no music secret yet. Run `snaphouse music setup` first.", file=out)
        return 1
    _write_and_show(args["state_dir"], args["owner"], out)
    print("The old secret stops working at once. Update the Mac install.", file=out)
    return 0


def cmd_status(args, out: TextIO) -> int:
    state_dir: Path = args["state_dir"]
    if musicauth.read_secret(state_dir) is None:
        print("Music: not set up (no usable secret).", file=out)
    else:
        print("Music: a secret exists.", file=out)
    age = _last_poll_age(state_dir, args["now"]())
    if age is None:
        print("Last helper poll: never.", file=out)
    else:
        print(f"Last helper poll: {age} seconds ago.", file=out)
    return 0


COMMANDS = {"setup": cmd_setup, "rotate": cmd_rotate, "status": cmd_status}


def main(
    argv: Optional[List[str]] = None,
    *,
    out: Optional[TextIO] = None,
    state_dir: Path = DEFAULT_STATE_DIR,
    owner: Callable[[], Optional[Tuple[int, int]]] = service_owner,
    is_tty: Optional[Callable[[], bool]] = None,
    now: Callable[[], float] = time.time,
) -> int:
    out = out or sys.stdout
    if is_tty is None:
        is_tty = lambda: bool(getattr(out, "isatty", lambda: False)())  # noqa: E731
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(USAGE, file=sys.stderr if out is sys.stdout else out)
        return 2
    args = {"state_dir": Path(state_dir), "owner": owner, "is_tty": is_tty, "now": now}
    try:
        return COMMANDS[argv[0]](args, out)
    except (KeyboardInterrupt, EOFError):
        print("Cancelled.", file=out)
        return 1
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"snaphouse music failed ({type(exc).__name__}).", file=out)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
