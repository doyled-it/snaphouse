"""snaphouse maint: the weekly update window, and the check after its reboot.

One night a week each Debian host runs `snaphouse maint run` from its own systemd
timer. It runs a plain apt dist-upgrade over the sources the host already has,
reboots once when the upgrade asks for it, and reports to
ntfy. After the reboot `snaphouse maint verify-after-boot` checks the machine and
rolls the upgrade back when the machine is unhealthy (see the second half of this
module). The design is in the maintenance-windows design note; the contract the
homelab repo plugs into (`/etc/snaphouse/maint.d`) is in docs/cross-repo-features.md.

Every effect goes through an injected object so the tests drive the whole window
with fakes: `apt` runs a command and returns a `Proc`, `clock` gives the time and
sleeps, `hooks` runs the contract directories, `notify` sends a message. Nothing
here can fail because ntfy is down: notify errors are swallowed.

State lives in /var/lib/snaphouse/maint: `pre-<date>.txt` (installed versions
before the upgrade, the last eight kept), `pending.json` (a window that rebooted
and still has to be verified), `last.json` (the last finished window).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from typing import Callable, Iterator

DEFAULT_STATE_DIR = Path("/var/lib/snaphouse/maint")
SNAPSHOT_KEEP = 8
ROLLBACK_KEEP = 2
HOOK_DEFER = 75
DEFER_STEP_S = 600
APT_LOCK_TRIES = 5
APT_LOCK_WAIT_S = 60
LOCK_POLL_S = 0.1

# Held on the hub for the length of a window: the Docker engine stack moves only by a deliberate
# change, never in an unattended window (Debian's docker.io, its runtime, and the compose and
# buildx plugins from the separate Docker CE source file).
DOCKER_PACKAGES = (
    "docker.io",
    "containerd",
    "runc",
    "docker-compose-plugin",
    "docker-buildx-plugin",
)

_LOCK_MARKERS = ("Could not get lock", "Unable to acquire the dpkg", "is another process using it")


@dataclass
class Proc:
    rc: int
    out: str = ""


@dataclass(frozen=True)
class Paths:
    state_dir: Path = DEFAULT_STATE_DIR
    lock: Path = Path("/run/lock/house-apply.lock")
    reboot_required: Path = Path("/run/reboot-required")
    apt_archives: Path = Path("/var/cache/apt/archives")
    config: Path = Path("/etc/snaphouse/maint.json")
    pre_reboot_dir: Path = Path("/etc/snaphouse/maint.d/pre-reboot.d")
    post_boot_dir: Path = Path("/etc/snaphouse/maint.d/post-boot.d")

    @property
    def pending(self) -> Path:
        return self.state_dir / "pending.json"

    @property
    def last(self) -> Path:
        return self.state_dir / "last.json"

    @property
    def paused(self) -> Path:
        """While this file exists the window does nothing (the owner's pause switch)."""
        return self.state_dir / "paused"

    @property
    def rollback_dir(self) -> Path:
        """Saved copies of the packages a window replaced, one directory per window date."""
        return self.state_dir / "rollback"

    @property
    def rollback_stamp(self) -> Path:
        return self.state_dir / "rollback-done"


@dataclass(frozen=True)
class Config:
    """Window settings, written by the maint role to /etc/snaphouse/maint.json."""

    hold_docker: bool = False
    hard_stop: str = "05:00"
    defer_until: str = "04:30"
    lock_wait_s: float = 1800
    settle_s: float = 120
    is_hub: bool = False


@dataclass
class Result:
    ok: bool = True
    upgraded: int = 0
    rebooted: bool = False
    rolled_back: bool = False
    error: str = ""
    changed: list = field(default_factory=list)


def load_config(path: Path) -> Config:
    """The window config, or the defaults when the file is missing or malformed."""
    try:
        data = json.loads(Path(path).read_text())
        if not isinstance(data, dict):
            return Config()
    except (OSError, ValueError):
        return Config()
    base = Config()
    try:
        return Config(
            hold_docker=bool(data.get("hold_docker", base.hold_docker)),
            hard_stop=str(data.get("hard_stop", base.hard_stop)),
            defer_until=str(data.get("defer_until", base.defer_until)),
            lock_wait_s=float(data.get("lock_wait_s", base.lock_wait_s)),
            settle_s=float(data.get("settle_s", base.settle_s)),
            is_hub=bool(data.get("is_hub", base.is_hub)),
        )
    except (TypeError, ValueError):
        return Config()


# Real effects ---------------------------------------------------------------------


class SystemClock:
    def now(self) -> datetime:
        return datetime.now().astimezone()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def run_command(argv, *, timeout=None, env=None) -> Proc:
    """Run a command for real. Output is merged and returned; it never raises."""
    full_env = dict(os.environ, DEBIAN_FRONTEND="noninteractive", LC_ALL="C")
    if env:
        full_env.update(env)
    try:
        done = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=full_env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Proc(127, f"{type(exc).__name__}: {exc}")
    return Proc(done.returncode, (done.stdout or "") + (done.stderr or ""))


class DirHooks:
    """The contract hook directories: every executable file, in sorted order."""

    def __init__(self, paths: Paths, run=run_command, timeout: float = 120):
        self.paths = paths
        self.run = run
        self.timeout = timeout

    def _run_dir(self, directory: Path) -> list[tuple[str, int]]:
        try:
            entries = sorted(p for p in directory.iterdir() if p.is_file() and os.access(p, os.X_OK))
        except OSError:
            return []
        return [(p.name, self.run([str(p)], timeout=self.timeout).rc) for p in entries]

    def pre_reboot(self) -> list[tuple[str, int]]:
        return self._run_dir(self.paths.pre_reboot_dir)

    def post_boot(self) -> list[tuple[str, int]]:
        return self._run_dir(self.paths.post_boot_dir)


# A dry run waits this long for the apply lock, then says it is busy.
DRY_RUN_LOCK_WAIT_S = 10


@contextlib.contextmanager
def file_lock(path: Path, wait_s: float) -> Iterator[bool]:
    """Hold an exclusive flock on path for the block, waiting up to wait_s for it.

    Yields False when the lock could not be taken in time. Polls instead of
    blocking so the timeout is exact and nothing is left waiting if the process
    is killed.
    """
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a")
    except OSError:
        yield False
        return
    deadline = time.monotonic() + wait_s
    got = False
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(LOCK_POLL_S)
        yield got
    finally:
        if got:
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


# Helpers --------------------------------------------------------------------------


def _safe_notify(notify, title, message, **kw) -> None:
    try:
        notify(title, message, **kw)
    except Exception as exc:  # noqa: BLE001 - a message must never break a window
        print(f"snaphouse maint: notify failed ({type(exc).__name__})", file=sys.stderr)


def _at(now: datetime, hhmm: str) -> datetime:
    hour, minute = (int(x) for x in hhmm.split(":"))
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def parse_installed(text: str) -> dict[str, tuple[str, str]]:
    """name -> (version, arch) from `dpkg-query -W -f '${binary:Package}\\t${Version}\\t${Architecture}\\t${db:Status-Abbrev}\\n'`."""
    found: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and parts[3].strip().startswith("ii"):
            found[parts[0]] = (parts[1], parts[2])
    return found


_DPKG_FORMAT = r"${binary:Package}\t${Version}\t${Architecture}\t${db:Status-Abbrev}\n"


def installed_versions(apt) -> dict[str, tuple[str, str]]:
    return parse_installed(apt(["dpkg-query", "-W", "-f", _DPKG_FORMAT]).out)


def changed_packages(before: dict, after: dict) -> list[dict]:
    """Packages whose version differs or that are new, in name order."""
    out = []
    for name in sorted(after):
        version, arch = after[name]
        old = before.get(name)
        if old is None or old[0] != version:
            out.append({"name": name, "old": old[0] if old else None, "new": version, "arch": arch})
    return out


def write_snapshot(paths: Paths, day: str, installed: dict) -> Path:
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    target = paths.state_dir / f"pre-{day}.txt"
    body = "".join(f"{n}\t{v}\t{a}\n" for n, (v, a) in sorted(installed.items()))
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(body)
    os.replace(tmp, target)
    old = sorted(paths.state_dir.glob("pre-*.txt"))
    for stale in old[: max(0, len(old) - SNAPSHOT_KEEP)]:
        stale.unlink(missing_ok=True)
    return target


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def log_record(host: str, now: datetime, result: Result, disk_pct: int) -> dict:
    return {
        "v": 1,
        "host": host,
        "kind": "maint",
        "ts": now.isoformat(timespec="seconds"),
        "ok": result.ok,
        "upgraded": result.upgraded,
        "rebooted": result.rebooted,
        "rolled_back": result.rolled_back,
        "cve_high": 0,
        "disk_pct": int(disk_pct),
    }


def send_record(notify, host, now, result, disk_pct, paths: Paths) -> None:
    record = log_record(host, now, result, disk_pct)
    _safe_notify(
        notify,
        f"{host} maintenance",
        "",
        topic="log",
        priority="min",
        record=record,
    )
    try:
        write_json(paths.last, record)
    except OSError:
        pass


def _apt_with_lock_retry(apt, clock, argv: list[str]) -> Proc:
    """Run an apt command, waiting out a lock the daily job holds (a few tries)."""
    proc = apt(argv)
    tries = 1
    while proc.rc != 0 and any(m in proc.out for m in _LOCK_MARKERS) and tries < APT_LOCK_TRIES:
        clock.sleep(APT_LOCK_WAIT_S)
        proc = apt(argv)
        tries += 1
    return proc


class _Holds:
    """Hold the Docker stack for one window and release exactly what it held.

    A package the owner already holds stays held afterwards. Used as a context
    manager so an early return or an error never leaves the state changed.
    """

    def __init__(self, apt):
        self.apt = apt
        self.names: list[str] = []

    def hold(self, installed: dict) -> None:
        already = set(self.apt(["apt-mark", "showhold"]).out.split())
        for name in DOCKER_PACKAGES:
            if name in installed and name not in already:
                if self.apt(["apt-mark", "hold", name]).rc == 0:
                    self.names.append(name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for name in self.names:
            self.apt(["apt-mark", "unhold", name])
        self.names = []
        return False


_INST = re.compile(r"^Inst (\S+) \[([^\]]+)\] \(")


def simulate_upgrade(apt, installed: dict) -> tuple[list[dict], list[str]]:
    """What `apt-get -s dist-upgrade` would do: (packages it replaces, packages it removes).

    Run after `apt-get update`, so it lists what the real upgrade is about to do.
    New packages are not in the first list. The second list is names after `Remv`.
    """
    proc = apt(["apt-get", "-s", "-o", "DPkg::Lock::Timeout=600", "dist-upgrade"])
    out = []
    removed = [line.split()[1] for line in proc.out.splitlines() if line.startswith("Remv ") and len(line.split()) > 1]
    for line in proc.out.splitlines():
        m = _INST.match(line)
        if m:
            name, old = m.group(1), m.group(2)
            arch = installed.get(name, ("", "all"))[1]
            out.append({"name": name, "old": old, "arch": arch})
    return sorted(out, key=lambda p: p["name"]), sorted(removed)


def _deb_name(pkg: dict) -> str:
    # apt stores an epoch colon as %3a in cached file names.
    return f"{pkg['name'].split(':')[0]}_{pkg['old'].replace(':', '%3a')}_{pkg['arch']}.deb"


def _saved_deb(directory: Path, name: str) -> Path | None:
    """The saved file for a package: `<name>_*.deb`, whichever tool wrote it."""
    base = name.split(":")[0]
    # The first match wins. These hosts are single-arch, so one name never has two saved
    # files; a multi-arch host would need the arch matched here.
    for deb in sorted(directory.glob("*.deb")):
        if deb.name.startswith(base + "_"):
            return deb
    return None


_REPACK = 'cd "$1" && dpkg-repack "$2"'


def save_rollback_copies(paths: Paths, apt, day: str, replaced: list[dict]) -> tuple[list[str], list[str]]:
    """Keep the .deb of every package the upgrade will replace, under rollback/<day>/.

    Repos drop old versions after `apt-get update`, so the apt cache is not a safe
    source: copy the cached file when it is still there, else rebuild it from the
    installed files with dpkg-repack. Returns (saved, failed) names. The last
    `ROLLBACK_KEEP` windows stay on disk.
    """
    target = paths.rollback_dir / day
    target.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    failed: list[str] = []
    for pkg in replaced:
        cached = paths.apt_archives / _deb_name(pkg)
        if cached.is_file():
            try:
                shutil.copy2(cached, target / cached.name)
                saved.append(pkg["name"])
                continue
            except OSError:
                pass
        apt(["sh", "-c", _REPACK, "sh", str(target), pkg["name"]])
        if _saved_deb(target, pkg["name"]):
            saved.append(pkg["name"])
        else:
            failed.append(pkg["name"])
    windows = sorted(p for p in paths.rollback_dir.iterdir() if p.is_dir())
    for stale in windows[: max(0, len(windows) - ROLLBACK_KEEP)]:
        shutil.rmtree(stale, ignore_errors=True)
    return saved, failed


UPGRADE_ARGV = [
    "apt-get",
    "-y",
    "-o",
    "DPkg::Lock::Timeout=600",
    "-o",
    "Dpkg::Options::=--force-confold",
    "-o",
    "Dpkg::Options::=--force-confdef",
    "dist-upgrade",
]


def disk_used_pct(path: str = "/") -> int:
    usage = shutil.disk_usage(path)
    return int(round(usage.used * 100 / usage.total)) if usage.total else 0


# The window -----------------------------------------------------------------------


def run_window(
    *,
    clock,
    apt,
    hooks,
    notify,
    paths: Paths,
    config: Config = Config(),
    host: str | None = None,
    disk_pct: Callable[[], int] = disk_used_pct,
    lock=file_lock,
    manual: bool = False,
    dry_run: bool = False,
) -> Result:
    """One maintenance window. Never raises; the Result says how it went.

    `manual` lets a person run it outside the night hours (the hard stop and the
    reboot deferral are then counted from the start time). `dry_run` only asks apt
    what it would do and sends nothing.
    """
    host = host or socket.gethostname()
    start = clock.now()
    day = start.date().isoformat()

    if manual or dry_run:
        hard_stop = start + timedelta(hours=3)
        defer_until = start + timedelta(hours=2, minutes=30)
    else:
        hard_stop = _at(start, config.hard_stop)
        defer_until = _at(start, config.defer_until)

    result = Result()
    if paths.paused.exists():
        print("snaphouse maint: paused (the paused file exists), nothing was done", file=sys.stderr)
        return result

    def fail(message: str, *, title: str = "maintenance window failed") -> Result:
        result.ok = False
        result.error = message
        print(f"snaphouse maint: {message}", file=sys.stderr)
        if not dry_run:
            _safe_notify(notify, f"{host} {title}", message, priority="high", tags=("warning",))
        return result

    if start >= hard_stop:
        result = fail("the window start was missed (after the hard stop), nothing was upgraded", title="window missed")
        send_record(notify, host, clock.now(), result, disk_pct(), paths)
        return result

    holds = _Holds(apt)
    with lock(paths.lock, DRY_RUN_LOCK_WAIT_S if dry_run else config.lock_wait_s) as got, holds:
        if not got:
            if dry_run:
                return fail("the apply lock is busy (an update is running), try again in a moment")
            result = fail("could not take the apply lock in time, nothing was upgraded")
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
            return result

        if dry_run:
            proc = apt(["apt-get", "-s", "-o", "DPkg::Lock::Timeout=600", "dist-upgrade"])
            print(proc.out)
            result.ok = proc.rc == 0
            return result

        # A new window starts clean: last week's rollback stamp no longer applies.
        paths.rollback_stamp.unlink(missing_ok=True)

        # The daily unattended-upgrades job may have scheduled a reboot; the window
        # owns the reboot decision on its night.
        apt(["shutdown", "-c"])

        before = installed_versions(apt)
        write_snapshot(paths, day, before)

        if config.hold_docker:
            holds.hold(before)

        update = _apt_with_lock_retry(apt, clock, ["apt-get", "update"])
        if update.rc != 0:
            result = fail("apt-get update failed")
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
            return result

        # Save the .deb of everything the upgrade will replace, so a rollback does not depend on
        # a repo still serving the old version. A failure here never stops the window; the
        # rollback just names what it could not restore.
        replaced, removed = simulate_upgrade(apt, before)
        if removed:
            # Within a release an upgrade only replaces and adds. A removal means something
            # beyond that (a release change, a conflict): stop before touching anything.
            result = fail(
                f"the upgrade would remove packages ({', '.join(removed[:8])}), so nothing was upgraded",
                title="window stopped",
            )
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
            return result
        try:
            _saved, unsaved = save_rollback_copies(paths, apt, day, replaced)
        except OSError:
            unsaved = ["(could not write the rollback copies)"]
        if unsaved:
            print(f"snaphouse maint: no rollback copy for {', '.join(unsaved)}", file=sys.stderr)

        upgrade = _apt_with_lock_retry(apt, clock, UPGRADE_ARGV)
        if upgrade.rc != 0:
            result = fail("apt-get dist-upgrade failed")
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
            return result

        # The rollback copies were saved before the upgrade, so the downloaded debs are no
        # longer needed. Without this the cache grows by a week of upgrades on SD-card Pis.
        apt(["apt-get", "clean"])

        after = installed_versions(apt)
        result.changed = changed_packages(before, after)
        result.upgraded = len(result.changed)

        if not paths.reboot_required.exists():
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
            return result

        if clock.now() >= hard_stop:
            _safe_notify(
                notify,
                f"{host} reboot skipped",
                "The upgrade finished after the hard stop, so the reboot was skipped. "
                "The machine needs a reboot.",
                priority="high",
                tags=("warning",),
            )
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
            return result

        # Contract v2: a pre-reboot hook that exits 75 asks the window to wait.
        while True:
            codes = hooks.pre_reboot()
            if not any(code == HOOK_DEFER for _name, code in codes):
                break
            now = clock.now()
            if now >= defer_until:
                _safe_notify(
                    notify,
                    f"{host} reboot deferred",
                    "A pre-reboot hook stayed busy past the deferral limit, so the reboot was skipped. "
                    "The machine needs a reboot.",
                    priority="high",
                    tags=("warning",),
                )
                send_record(notify, host, clock.now(), result, disk_pct(), paths)
                return result
            clock.sleep(min(DEFER_STEP_S, (defer_until - now).total_seconds()))

        write_json(
            paths.pending,
            {
                "date": day,
                "host": host,
                "upgraded": result.upgraded,
                "changed": result.changed,
                "snapshot": f"pre-{day}.txt",
            },
        )
        result.rebooted = True
        reboot = apt(["systemctl", "reboot"])
        if reboot.rc != 0:
            result.rebooted = False
            paths.pending.unlink(missing_ok=True)
            _safe_notify(
                notify,
                f"{host} reboot failed",
                "The reboot command failed. The machine needs a reboot.",
                priority="high",
                tags=("warning",),
            )
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
        return result


# Verify after boot and rollback -----------------------------------------------------


def rollback(paths: Paths, changed: list[dict], apt, day: str) -> tuple[bool, list[str], list[str]]:
    """Reinstall the versions the window replaced, from its saved copies, with dpkg -i.

    Returns (installed_something, rolled_back_names, missing_names). Only packages
    that existed before the window are touched (a package the window installed is
    left alone). Packages with no saved copy are reported in `missing`; the rest are
    still reinstalled. Nothing is rebooted here. `apt-get -s install` must show no
    conflict before dpkg runs.
    """
    directory = paths.rollback_dir / (day or "none")
    found: list[Path] = []
    names: list[str] = []
    missing: list[str] = []
    for pkg in changed:
        # A package the window newly installed has no old version and is left in place. If it
        # depends on a library this rollback downgrades, the `apt-get -s install` check below can
        # fail and the whole rollback reports "needs the owner". That is a known limit, not a bug.
        if not pkg.get("old"):
            continue
        deb = _saved_deb(directory, pkg["name"]) if directory.is_dir() else None
        if deb:
            found.append(deb)
            names.append(pkg["name"])
        else:
            missing.append(pkg["name"])
    if not found:
        return False, [], missing
    files = [str(d) for d in found]
    check = apt(["apt-get", "-s", "install", "-y", "--allow-downgrades", *files])
    if check.rc != 0:
        return False, [], [*missing, *names]
    proc = apt(["dpkg", "-i", "--force-confold", *files])
    if proc.rc != 0:
        return False, [], [*missing, *names]
    return True, names, missing


def _read_pending(paths: Paths) -> dict | None:
    try:
        data = json.loads(paths.pending.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("changed"), list) else None


def _real_verify() -> tuple[bool, str]:
    from snaphouse import verify

    results = verify.run_checks(verify.verify_dir())
    failed = [f"{name}: {detail}" if detail else name for name, ok, detail in results if not ok]
    return not failed, "; ".join(failed)


def verify_after_boot(
    *,
    clock,
    apt,
    hooks,
    notify,
    paths: Paths,
    config: Config = Config(),
    host: str | None = None,
    verify: Callable[[], tuple[bool, str]] = _real_verify,
    disk_pct: Callable[[], int] = disk_used_pct,
    lock=file_lock,
) -> Result:
    """Check the machine after a boot and roll the window back when it is unhealthy.

    Runs on every boot. With no window pending (an ordinary or daily-upgrade
    reboot) a failure only alerts. With a window pending, a failed verify
    reinstalls the recorded versions and reboots once; the `rollback-done` stamp
    stops a second rollback, so a machine that is still unhealthy after one gets a
    clear "needs the owner" alert instead of a reboot loop. Post-boot hooks
    (contract v2) alert on failure and never roll back.
    """
    host = host or socket.gethostname()
    pending = _read_pending(paths)
    result = Result(
        ok=True,
        upgraded=int(pending.get("upgraded", 0)) if pending else 0,
        rebooted=pending is not None,
        rolled_back=paths.rollback_stamp.exists() and pending is not None,
        changed=list(pending["changed"]) if pending else [],
    )

    clock.sleep(config.settle_s)

    try:
        healthy, detail = verify()
    except Exception as exc:  # noqa: BLE001 - a crashing check is a failing check
        healthy, detail = False, f"a check crashed ({type(exc).__name__})"

    for name, code in hooks.post_boot():
        if code != 0:
            _safe_notify(
                notify,
                f"{host} post-boot hook failed",
                f"The post-boot hook {name} exited {code}.",
                priority="high",
                tags=("warning",),
            )

    if config.is_hub:
        _safe_notify(notify, f"{host} rebooted", "The hub rebooted. The app needs unlocking.")

    if healthy:
        paths.pending.unlink(missing_ok=True)
        if pending:
            send_record(notify, host, clock.now(), result, disk_pct(), paths)
        return result

    result.ok = False
    result.error = detail
    if pending is None:
        _safe_notify(
            notify,
            f"{host} failed its health check",
            f"After booting, the machine failed its health check: {detail}",
            priority="high",
            tags=("warning",),
        )
        return result

    if paths.rollback_stamp.exists():
        paths.pending.unlink(missing_ok=True)
        _safe_notify(
            notify,
            f"{host} needs the owner",
            "The machine is still unhealthy after a rollback, so nothing more will be tried. "
            f"The owner needs to look at it. {detail}",
            priority="high",
            tags=("rotating_light",),
        )
        send_record(notify, host, clock.now(), result, disk_pct(), paths)
        return result

    # The rollback runs apt and dpkg, so it takes the same apply lock as the window and the
    # self-update ticks (which can start 15 minutes after boot).
    lock_timeout = False
    with lock(paths.lock, config.lock_wait_s) as got:
        if got:
            did, rolled, missing = rollback(paths, result.changed, apt, pending.get("date", ""))
        else:
            did, rolled, missing, lock_timeout = False, [], [], True
    missing_text = f" No saved copy, so not rolled back: {', '.join(missing)}." if missing else ""
    if lock_timeout:
        missing_text = " The apply lock stayed busy, so no rollback was tried."
    if not did:
        paths.pending.unlink(missing_ok=True)
        _safe_notify(
            notify,
            f"{host} needs the owner",
            "The health check failed after the update and nothing could be rolled back. "
            f"The owner needs to look at it. {detail}.{missing_text}",
            priority="high",
            tags=("rotating_light",),
        )
        send_record(notify, host, clock.now(), result, disk_pct(), paths)
        return result

    try:
        paths.state_dir.mkdir(parents=True, exist_ok=True)
        paths.rollback_stamp.write_text(clock.now().isoformat(timespec="seconds") + "\n")
    except OSError:
        pass
    result.rolled_back = not missing
    _safe_notify(
        notify,
        f"{host} rolled back",
        f"The health check failed after the update ({detail}). Reinstalled: {', '.join(rolled)}. "
        f"Rebooting once to check.{missing_text}",
        priority="high",
        tags=("warning",),
    )
    apt(["systemctl", "reboot"])
    return result


# Command line ---------------------------------------------------------------------


def _status(paths: Paths) -> int:
    for label, path in (("pending", paths.pending), ("last", paths.last)):
        if path.exists():
            print(f"{label}: {path.read_text().strip()}")
        else:
            print(f"{label}: none")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="snaphouse maint", description="Weekly update window: run, verify-after-boot, status."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the update window now")
    run.add_argument("--manual", action="store_true", help="allow any hour (counts limits from now)")
    run.add_argument("--dry-run", action="store_true", help="only ask apt what it would upgrade")
    sub.add_parser("verify-after-boot", help="check the machine after the window's reboot")
    sub.add_parser("status", help="show the pending and last window records")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    paths = Paths()
    config = load_config(paths.config)
    if args.command == "status":
        return _status(paths)

    from snaphouse import notify as notify_mod

    hooks = DirHooks(paths)
    if args.command == "run":
        result = run_window(
            clock=SystemClock(),
            apt=run_command,
            hooks=hooks,
            notify=notify_mod.send,
            paths=paths,
            config=config,
            manual=args.manual,
            dry_run=args.dry_run,
        )
        return 0 if result.ok else 1
    result = verify_after_boot(
        clock=SystemClock(),
        apt=run_command,
        hooks=hooks,
        notify=notify_mod.send,
        paths=paths,
        config=config,
    )
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
