"""Tests for the weekly window (snaphouse.maint.run_window)."""

from __future__ import annotations

import fcntl
import json
import threading
import time
from datetime import datetime

import pytest
from maint_fakes import FakeClock, FakeHooks, FakeNotify, FakeSystem, make_paths

from snaphouse import maint

TUESDAY_0300 = datetime(2026, 12, 29, 3, 0, 0)
TUESDAY_0429 = datetime(2026, 12, 29, 4, 29, 0)
TUESDAY_0431 = datetime(2026, 12, 29, 4, 31, 0)
TUESDAY_0455 = datetime(2026, 12, 29, 4, 55, 0)
TUESDAY_0600 = datetime(2026, 12, 29, 6, 0, 0)


class World:
    def __init__(self, tmp_path, start=TUESDAY_0300, config=None, hooks=None):
        self.paths = make_paths(tmp_path)
        self.clock = FakeClock(start)
        self.system = FakeSystem(self.clock, self.paths)
        self.system.installed = {
            "libc6": ("2.36-1", "arm64"),
            "linux-image-rpi": ("6.1.0-1", "arm64"),
            "nginx": ("1.22-1", "arm64"),
        }
        self.system.upgrades = {"libc6": "2.36-2", "linux-image-rpi": "6.1.0-2"}
        self.notify = FakeNotify()
        self.hooks = hooks or FakeHooks()
        self.config = config or maint.Config()

    def run(self, **kw):
        return maint.run_window(
            clock=self.clock,
            apt=self.system,
            hooks=self.hooks,
            notify=self.notify,
            paths=self.paths,
            config=self.config,
            host="house",
            disk_pct=lambda: 41,
            **kw,
        )


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_a_full_window_snapshots_upgrades_and_reboots_once(world):
    world.system.creates_reboot_required = True
    result = world.run()
    assert result.ok and result.upgraded == 2 and result.rebooted
    s = world.system
    order = [
        s.index("shutdown", "-c"),
        s.index("dpkg-query"),
        s.index("apt-get", "update"),
        next(i for i, c in enumerate(s.calls) if "dist-upgrade" in c),
        s.index("systemctl", "reboot"),
    ]
    assert order == sorted(order)
    assert sum(1 for c in s.calls if c[:2] == ["systemctl", "reboot"]) == 1
    snap = world.paths.state_dir / "pre-2026-12-29.txt"
    assert "libc6\t2.36-1\tarm64" in snap.read_text()


def test_a_reboot_writes_the_pending_marker_and_defers_the_record_to_after_boot(world):
    world.system.creates_reboot_required = True
    world.run()
    pending = json.loads(world.paths.pending.read_text())
    assert pending["upgraded"] == 2
    assert {c["name"] for c in pending["changed"]} == {"libc6", "linux-image-rpi"}
    assert world.notify.records == []


def test_no_reboot_required_means_no_reboot_but_still_reports(world):
    result = world.run()
    assert result.ok and not result.rebooted and result.upgraded == 2
    assert not world.system.has("systemctl", "reboot")
    (record,) = world.notify.records
    assert record == {
        "v": 1, "host": "house", "kind": "maint", "ts": record["ts"], "ok": True,
        "upgraded": 2, "rebooted": False, "rolled_back": False, "cve_high": 0, "disk_pct": 41,
    }
    assert world.notify.sent[-1]["priority"] == "min"
    assert not world.paths.pending.exists()


def test_the_pending_daily_reboot_is_cancelled_before_anything_else(world):
    world.run()
    assert world.system.calls[0] == ["shutdown", "-c"]


def test_apt_runs_with_the_dpkg_lock_wait_and_keeps_old_config_files(world):
    world.run()
    upgrade = next(c for c in world.system.calls if "dist-upgrade" in c)
    assert "DPkg::Lock::Timeout=600" in upgrade
    assert "Dpkg::Options::=--force-confold" in upgrade
    assert "-y" in upgrade


def test_an_apt_lists_lock_held_by_the_daily_job_is_waited_out(world):
    world.system.rc[("apt-get", "update")] = [
        (100, "E: Could not get lock /var/lib/apt/lists/lock. It is held by process 42"),
    ]
    result = world.run()
    assert result.ok
    assert sum(1 for c in world.system.calls if c[:2] == ["apt-get", "update"]) == 2
    assert world.clock.sleeps  # it waited, it did not fail


def test_a_dpkg_lock_that_never_frees_fails_after_a_few_tries_with_an_alert(world):
    busy = (100, "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 7")
    world.system.rc[("apt-get", "update")] = [busy] * 10
    result = world.run()
    assert not result.ok
    assert world.notify.alerts and world.notify.alerts[0]["priority"] == "high"
    assert not any("dist-upgrade" in c for c in world.system.calls)


def test_apt_update_failure_alerts_and_stops(world):
    world.system.rc[("apt-get", "update")] = [(100, "E: Failed to fetch")]
    result = world.run()
    assert not result.ok and not result.rebooted
    assert not any("dist-upgrade" in c for c in world.system.calls)
    assert not world.system.has("systemctl", "reboot")
    assert world.notify.alerts[0]["priority"] == "high"
    assert world.notify.records[0]["ok"] is False


def test_dist_upgrade_failure_alerts_and_does_not_reboot(world):
    world.system.creates_reboot_required = True
    world.system.rc[("apt-get", "-y")] = [(100, "E: Sub-process /usr/bin/dpkg returned an error")]
    result = world.run()
    assert not result.ok and not world.system.has("systemctl", "reboot")
    assert world.notify.alerts[0]["priority"] == "high"


def test_docker_packages_are_held_when_configured_and_only_when_installed(tmp_path):
    w = World(tmp_path, config=maint.Config(hold_docker=True))
    w.system.installed["docker-ce"] = ("5:27.0", "arm64")
    w.run()
    holds = [c for c in w.system.calls if c[:2] == ["apt-mark", "hold"]]
    assert holds == [["apt-mark", "hold", "docker-ce"]]
    assert w.system.index("apt-mark", "hold") < next(
        i for i, c in enumerate(w.system.calls) if "dist-upgrade" in c
    )


def test_docker_packages_are_not_touched_when_not_configured(world):
    world.system.installed["docker-ce"] = ("5:27.0", "arm64")
    world.run()
    assert not world.system.has("apt-mark")


def test_old_snapshots_are_pruned_to_the_last_eight(world):
    world.paths.state_dir.mkdir(parents=True)
    for day in range(1, 13):
        (world.paths.state_dir / f"pre-2026-11-{day:02d}.txt").write_text("x")
    world.run()
    names = sorted(p.name for p in world.paths.state_dir.glob("pre-*.txt"))
    assert len(names) == 8 and names[-1] == "pre-2026-12-29.txt"


def test_a_notify_that_raises_never_breaks_the_window(world):
    def boom(*a, **k):
        raise RuntimeError("ntfy down")

    world.notify = boom
    assert world.run().ok


# Lock behaviour, with a real flock on a temp file.


def test_the_window_waits_for_a_self_update_that_holds_the_lock(world):
    world.config = maint.Config(lock_wait_s=5)
    held = open(world.paths.lock, "w")
    fcntl.flock(held, fcntl.LOCK_EX)

    def release():
        time.sleep(0.3)
        fcntl.flock(held, fcntl.LOCK_UN)
        held.close()

    threading.Thread(target=release).start()
    started = time.monotonic()
    result = world.run()
    assert result.ok and time.monotonic() - started >= 0.25


def test_the_window_holds_the_lock_while_apt_runs(world):
    seen = []

    def probe(argv):
        if "dist-upgrade" in argv:
            other = open(world.paths.lock, "w")
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("free")
            except BlockingIOError:
                seen.append("held")
            finally:
                other.close()

    world.system.on_call = probe
    world.run()
    assert seen == ["held"]
    # and it is released afterwards, so the next self-update tick can run
    again = open(world.paths.lock, "w")
    fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)
    again.close()


def test_a_lock_that_never_frees_alerts_and_runs_nothing(world):
    world.config = maint.Config(lock_wait_s=0.2)
    held = open(world.paths.lock, "w")
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        result = world.run()
    finally:
        held.close()
    assert not result.ok
    assert world.system.calls == []
    assert world.notify.alerts


# Reboot decisions.


def test_a_window_that_finishes_after_the_hard_stop_skips_the_reboot_and_alerts(world):
    world.system.creates_reboot_required = True
    world.system.upgrade_cost_s = 2 * 3600  # 03:00 start, done at 05:00
    result = world.run()
    assert result.ok and not result.rebooted
    assert not world.system.has("systemctl", "reboot")
    assert "reboot" in world.notify.alerts[0]["message"].lower()
    (record,) = world.notify.records
    assert record["rebooted"] is False and record["upgraded"] == 2


def test_an_automatic_run_that_starts_after_the_hard_stop_does_nothing(tmp_path):
    w = World(tmp_path, start=TUESDAY_0600)
    result = w.run()
    assert not result.ok
    assert [c for c in w.system.calls if c[0] in ("apt-get", "dpkg-query")] == []
    assert w.notify.alerts


def test_a_manual_run_may_start_at_any_hour(tmp_path):
    w = World(tmp_path, start=TUESDAY_0600)
    assert w.run(manual=True).ok


def test_a_busy_pre_reboot_hook_defers_then_reboots_when_it_clears(tmp_path):
    w = World(tmp_path, hooks=FakeHooks(pre=[75, 75, 0]))
    w.system.creates_reboot_required = True
    result = w.run()
    assert result.rebooted and w.hooks.pre_calls == 3
    assert w.clock.sleeps == [600, 600]


def test_a_hook_busy_at_0429_retries_at_0430_then_gives_up(tmp_path):
    w = World(tmp_path, start=TUESDAY_0429, hooks=FakeHooks(pre=[75]))
    w.system.creates_reboot_required = True
    result = w.run()
    assert not result.rebooted and not w.system.has("systemctl", "reboot")
    assert w.clock.sleeps == [60]
    assert w.hooks.pre_calls == 2
    assert w.notify.alerts


def test_a_hook_busy_at_0431_gives_up_at_once_without_rebooting(tmp_path):
    w = World(tmp_path, start=TUESDAY_0431, hooks=FakeHooks(pre=[75]))
    w.system.creates_reboot_required = True
    result = w.run()
    assert not result.rebooted and w.clock.sleeps == [] and w.hooks.pre_calls == 1
    assert "defer" in w.notify.alerts[0]["message"].lower() or "busy" in w.notify.alerts[0]["message"].lower()


def test_a_hook_that_fails_for_another_reason_does_not_block_the_reboot(tmp_path):
    w = World(tmp_path, hooks=FakeHooks(pre=[1]))
    w.system.creates_reboot_required = True
    assert w.run().rebooted


def test_pre_reboot_hooks_are_not_consulted_when_no_reboot_is_needed(world):
    world.run()
    assert world.hooks.pre_calls == 0


def test_dry_run_only_simulates_and_sends_nothing(world):
    world.system.creates_reboot_required = True
    result = world.run(dry_run=True)
    assert result.ok
    assert world.system.has("apt-get", "-s")
    assert not world.system.has("systemctl", "reboot")
    assert not world.system.has("shutdown")
    assert world.notify.sent == []


def test_config_loads_from_json_and_falls_back_to_defaults(tmp_path):
    paths = make_paths(tmp_path)
    assert maint.load_config(paths.config) == maint.Config()
    paths.config.write_text(json.dumps({"hold_docker": True, "hard_stop": "04:50"}))
    cfg = maint.load_config(paths.config)
    assert cfg.hold_docker is True and cfg.hard_stop == "04:50" and cfg.defer_until == "04:30"
    paths.config.write_text("{not json")
    assert maint.load_config(paths.config) == maint.Config()
