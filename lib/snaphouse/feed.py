"""``snaphouse feed``: set up and inspect the Claude usage feed secret (hub, as root).

  setup    creates the shared secret when there is none and prints it once.
  rotate   replaces the secret and prints the new one once.
  status   whether a secret exists and how old the last post is. Never the secret.

The secret is shown only on a terminal, so it never lands in a log or a pipe, and no
command shows it again. There is no ``show``. Paste it into the Mac install when it is
printed; if it is lost, run ``rotate``.
"""

from __future__ import annotations

import os
import secrets
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, TextIO, Tuple

from snaphouse import bambu, claudefeed
from snaphouse.printer import DEFAULT_STATE_DIR, service_owner

USAGE = "usage: snaphouse feed setup | rotate | status"


def _tty_gate(is_tty: Callable[[], bool], out: TextIO) -> bool:
    if is_tty():
        return True
    print("The secret is shown only on a terminal. Run this command in an interactive shell, not a pipe or a log.", file=out)
    return False


def _dir_ok(state_dir: Path, out: TextIO) -> bool:
    try:
        info = os.lstat(state_dir)
    except OSError:
        print("The boards directory does not exist yet. Apply the hub first.", file=out)
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        print("The boards directory must be private (mode 0700). Fix that first.", file=out)
        return False
    return True


def _write_and_show(state_dir: Path, owner, out: TextIO) -> None:
    secret = secrets.token_hex(32)
    bambu.write_private(state_dir / claudefeed.SECRET_NAME, secret.encode("ascii"), owner())
    print("Feed secret (shown once, paste it into the Mac install):", file=out)
    print(secret, file=out)


def cmd_setup(args, out: TextIO) -> int:
    if not _tty_gate(args["is_tty"], out) or not _dir_ok(args["state_dir"], out):
        return 1
    if claudefeed.read_secret(args["state_dir"]) is not None:
        print("A feed secret already exists. Use `snaphouse feed rotate` to replace it.", file=out)
        return 0
    _write_and_show(args["state_dir"], args["owner"], out)
    return 0


def cmd_rotate(args, out: TextIO) -> int:
    if not _tty_gate(args["is_tty"], out) or not _dir_ok(args["state_dir"], out):
        return 1
    if claudefeed.read_secret(args["state_dir"]) is None:
        print("There is no feed secret yet. Run `snaphouse feed setup` first.", file=out)
        return 1
    _write_and_show(args["state_dir"], args["owner"], out)
    print("The old secret stops working at once. Update the Mac install.", file=out)
    return 0


def cmd_status(args, out: TextIO) -> int:
    state_dir: Path = args["state_dir"]
    if claudefeed.read_secret(state_dir) is None:
        print("Feed: not set up (no usable secret).", file=out)
    else:
        print("Feed: a secret exists.", file=out)
    record = claudefeed.load_store(state_dir)
    if record is None:
        print("Last post: no post yet.", file=out)
    else:
        age = max(int((args["now"]() - record.received).total_seconds()), 0)
        print(f"Last post: {age} seconds ago.", file=out)
    return 0


COMMANDS = {"setup": cmd_setup, "rotate": cmd_rotate, "status": cmd_status}


def main(
    argv: Optional[List[str]] = None,
    *,
    out: Optional[TextIO] = None,
    state_dir: Path = DEFAULT_STATE_DIR,
    owner: Callable[[], Optional[Tuple[int, int]]] = service_owner,
    is_tty: Optional[Callable[[], bool]] = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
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
        print(f"snaphouse feed failed ({type(exc).__name__}).", file=out)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
