"""Shared fakes for the maintenance window tests (no apt, dpkg, systemd or network).

FakeSystem plays every command the window runs: it keeps a table of installed
packages, answers `dpkg-query`, applies a scripted upgrade on `dist-upgrade`, and
records each argv in order. Clock advances only through sleep (and an optional
per-command cost), so a deferral loop that waits ten minutes runs instantly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from snaphouse import maint


class FakeClock:
    def __init__(self, start: datetime):
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += timedelta(seconds=seconds)

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


@dataclass
class FakeSystem:
    clock: FakeClock
    paths: maint.Paths
    installed: dict = field(default_factory=dict)  # name -> (version, arch)
    upgrades: dict = field(default_factory=dict)  # name -> new version
    calls: list = field(default_factory=list)
    rc: dict = field(default_factory=dict)  # argv prefix tuple -> list of (rc, out) to pop
    upgrade_cost_s: float = 0
    creates_reboot_required: bool = False
    on_call: object = None
    removals: list = field(default_factory=list)  # names the simulated upgrade would remove
    held: list = field(default_factory=list)  # names already held by the owner
    repack_fail: set = field(default_factory=set)  # names dpkg-repack cannot rebuild

    def __call__(self, argv, *, timeout=None, env=None):
        argv = list(argv)
        self.calls.append(argv)
        if self.on_call:
            self.on_call(argv)
        for prefix, queue in self.rc.items():
            if tuple(argv[: len(prefix)]) == prefix and queue:
                return maint.Proc(*queue.pop(0))
        if argv[:1] == ["dpkg-query"]:
            lines = [f"{n}\t{v}\t{a}\tii " for n, (v, a) in sorted(self.installed.items())]
            return maint.Proc(0, "\n".join(lines) + "\n")
        if "dist-upgrade" in argv and "-s" in argv:
            lines = [
                f"Inst {n} [{self.installed[n][0]}] ({v} Debian:12/stable [{self.installed[n][1]}])"
                for n, v in self.upgrades.items()
                if n in self.installed
            ]
            lines += [f"Inst {n} ({v} Debian:12/stable [all])" for n, v in self.upgrades.items() if n not in self.installed]
            lines += [f"Remv {n} [1.0]" for n in self.removals]
            return maint.Proc(0, "\n".join(lines) + "\n")
        if argv[:2] == ["apt-mark", "showhold"]:
            return maint.Proc(0, "\n".join(self.held) + "\n")
        if argv[:2] == ["sh", "-c"] and "dpkg-repack" in argv[2]:
            directory, name = Path(argv[4]), argv[5]
            if name not in self.repack_fail:
                version, arch = self.installed[name]
                (directory / f"{name}_{version}_{arch}.deb").write_text("repacked")
            return maint.Proc(0, "")
        if "dist-upgrade" in argv and "-s" not in argv:
            for name, version in self.upgrades.items():
                arch = self.installed.get(name, ("", "arm64"))[1]
                self.installed[name] = (version, arch)
            self.clock.advance(self.upgrade_cost_s)
            if self.creates_reboot_required:
                self.paths.reboot_required.write_text("*** System restart required ***\n")
            return maint.Proc(0, "")
        return maint.Proc(0, "")

    def names(self):
        return [" ".join(c[:3]) for c in self.calls]

    def has(self, *prefix) -> bool:
        return any(tuple(c[: len(prefix)]) == prefix for c in self.calls)

    def index(self, *prefix) -> int:
        for i, c in enumerate(self.calls):
            if tuple(c[: len(prefix)]) == prefix:
                return i
        raise AssertionError(f"no call starting with {prefix}: {self.calls}")


class FakeNotify:
    def __init__(self):
        self.sent: list[dict] = []

    def __call__(self, title, message, **kw):
        self.sent.append({"title": title, "message": message, **kw})
        return True

    @property
    def alerts(self):
        return [m for m in self.sent if m.get("topic", "alert") == "alert"]

    @property
    def records(self):
        return [m["record"] for m in self.sent if m.get("topic") == "log"]


class FakeHooks:
    """Hook runner: scripted exit codes per call, in order (the last one repeats)."""

    def __init__(self, pre=(), post=()):
        self.pre_codes = list(pre)
        self.post_codes = list(post)
        self.pre_calls = 0
        self.post_calls = 0

    def pre_reboot(self):
        self.pre_calls += 1
        if not self.pre_codes:
            return []
        code = self.pre_codes.pop(0) if len(self.pre_codes) > 1 else self.pre_codes[0]
        return [("10-test", code)]

    def post_boot(self):
        self.post_calls += 1
        if not self.post_codes:
            return []
        code = self.post_codes.pop(0) if len(self.post_codes) > 1 else self.post_codes[0]
        return [("10-test", code)]


def make_paths(tmp: Path) -> maint.Paths:
    paths = maint.Paths(
        state_dir=tmp / "maint",
        lock=tmp / "house-apply.lock",
        reboot_required=tmp / "reboot-required",
        apt_archives=tmp / "archives",
        config=tmp / "maint.json",
    )
    paths.apt_archives.mkdir(parents=True, exist_ok=True)
    return paths


def read_json(path: Path):
    return json.loads(path.read_text())
