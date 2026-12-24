"""Tests for the weekly window (snaphouse.maint.run_window)."""

from __future__ import annotations

import contextlib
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

    clock_day = "2026-12-29"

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
    upgrade = next(c for c in world.system.calls if "dist-upgrade" in c and "-s" not in c)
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


def test_the_docker_stack_is_held_for_the_window_and_released_after(tmp_path):
    w = World(tmp_path, config=maint.Config(hold_docker=True))
    w.system.installed.update(
        {"docker.io": ("20.10.24", "amd64"), "containerd": ("1.6", "amd64"), "runc": ("1.1", "amd64"), "curl": ("7", "amd64")}
    )
    w.run()
    holds = [c[2] for c in w.system.calls if c[:2] == ["apt-mark", "hold"]]
    unholds = [c[2] for c in w.system.calls if c[:2] == ["apt-mark", "unhold"]]
    assert holds == ["docker.io", "containerd", "runc"] and sorted(unholds) == sorted(holds)
    upgrade = next(i for i, c in enumerate(w.system.calls) if "dist-upgrade" in c and "-s" not in c)
    assert w.system.index("apt-mark", "hold") < upgrade < w.system.index("apt-mark", "unhold")


def test_both_docker_plugins_are_on_the_hold_list():
    assert {"docker-compose-plugin", "docker-buildx-plugin"} <= set(maint.DOCKER_PACKAGES)


def test_a_package_the_owner_already_holds_stays_held(tmp_path):
    w = World(tmp_path, config=maint.Config(hold_docker=True))
    w.system.installed["runc"] = ("1.1", "amd64")
    w.system.held = ["runc"]
    w.run()
    assert not w.system.has("apt-mark", "hold") and not w.system.has("apt-mark", "unhold")


def test_holds_are_released_even_when_the_upgrade_fails(tmp_path):
    w = World(tmp_path, config=maint.Config(hold_docker=True))
    w.system.installed["runc"] = ("1.1", "amd64")
    w.system.rc[("apt-get", "-y")] = [(100, "E: broken")]
    assert not w.run().ok
    assert w.system.has("apt-mark", "unhold", "runc")


def test_docker_packages_are_not_touched_when_not_configured(world):
    world.system.installed["docker.io"] = ("20.10.24", "amd64")
    world.run()
    assert not world.system.has("apt-mark")


def test_an_upgrade_that_would_remove_packages_stops_before_changing_anything(world):
    world.system.removals = ["libfoo"]
    result = world.run()
    assert not result.ok and "remove" in result.error
    assert not any("dist-upgrade" in c and "-s" not in c for c in world.system.calls)
    assert not world.system.has("systemctl", "reboot")
    assert world.notify.alerts[0]["priority"] == "high" and "libfoo" in world.notify.alerts[0]["message"]


def test_the_window_never_touches_apt_sources_or_the_release(world):
    world.run()
    text = " ".join(" ".join(c) for c in world.system.calls)
    assert "sources" not in text and "full-upgrade" not in text and "do-release-upgrade" not in text


def test_a_paused_file_skips_the_whole_window(world):
    world.paths.state_dir.mkdir(parents=True)
    world.paths.paused.write_text("")
    result = world.run()
    assert result.ok and world.system.calls == [] and world.notify.sent == []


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
        if "dist-upgrade" in argv and "-s" not in argv:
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


def test_a_lock_timeout_leaves_a_log_record(world):
    world.config = maint.Config(lock_wait_s=0.1)
    held = open(world.paths.lock, "w")
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        world.run()
    finally:
        held.close()
    assert world.notify.alerts
    (record,) = world.notify.records
    assert record["ok"] is False


def test_a_late_start_leaves_a_log_record(tmp_path):
    w = World(tmp_path, start=datetime(2026, 12, 29, 5, 30, 0))
    result = w.run()
    assert not result.ok
    assert w.notify.alerts
    (record,) = w.notify.records
    assert record["ok"] is False


def test_dry_run_waits_a_few_seconds_for_the_lock_and_says_when_it_is_busy(world, capsys):
    waits = []

    @contextlib.contextmanager
    def busy(path, wait_s):
        waits.append(wait_s)
        yield False

    result = world.run(dry_run=True, lock=busy)
    assert waits == [maint.DRY_RUN_LOCK_WAIT_S] and maint.DRY_RUN_LOCK_WAIT_S == 10
    assert not result.ok
    assert "busy" in capsys.readouterr().err
    assert world.notify.sent == [] and world.system.calls == []


def test_the_apt_cache_is_cleaned_after_a_successful_upgrade(world):
    result = world.run()
    assert result.ok
    s = world.system
    assert s.index("apt-get", "clean") > next(i for i, c in enumerate(s.calls) if "dist-upgrade" in c and "-s" not in c)


def test_the_apt_cache_is_not_cleaned_when_the_window_aborts(tmp_path):
    for setup in ("update", "removal", "upgrade"):
        w = World(tmp_path / setup)
        if setup == "update":
            w.system.rc[("apt-get", "update")] = [(1, "E: failed")]
        elif setup == "removal":
            w.system.removals = ["oldpkg"]
        else:
            w.system.rc[("apt-get", "-y")] = [(1, "E: failed")]
        assert not w.run().ok
        assert not w.system.has("apt-get", "clean"), setup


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


# Rollback copies: saved before the upgrade, because repos drop old versions.


def test_the_window_saves_a_copy_of_every_package_the_upgrade_replaces_before_upgrading(world):
    world.system.installed = {"libc6": ("2.36-1", "arm64"), "curl": ("7.0-1", "arm64")}
    world.system.upgrades = {"libc6": "2.36-2", "newpkg": "1.0"}
    (world.paths.apt_archives / "libc6_2.36-1_arm64.deb").write_text("cached")
    world.run()
    saved = world.paths.rollback_dir / world.clock_day
    assert sorted(p.name for p in saved.iterdir()) == ["libc6_2.36-1_arm64.deb"]
    assert (saved / "libc6_2.36-1_arm64.deb").read_text() == "cached"
    assert world.system.index("apt-get", "-s") < world.system.index("apt-get", "-y")
    # a cached file means no repack
    assert not any(c[:2] == ["sh", "-c"] for c in world.system.calls)


def test_a_package_not_in_the_cache_is_rebuilt_with_dpkg_repack(world):
    world.system.installed = {"libc6": ("2.36-1", "arm64")}
    world.system.upgrades = {"libc6": "2.36-2"}
    world.run()
    repack = next(c for c in world.system.calls if c[:2] == ["sh", "-c"])
    assert "dpkg-repack" in repack[2] and repack[-1] == "libc6"
    assert (world.paths.rollback_dir / world.clock_day / "libc6_2.36-1_arm64.deb").read_text() == "repacked"


def test_a_package_that_cannot_be_saved_does_not_stop_the_window(world):
    world.system.installed = {"libc6": ("2.36-1", "arm64")}
    world.system.upgrades = {"libc6": "2.36-2"}
    world.system.repack_fail = {"libc6"}
    result = world.run()
    assert result.ok and world.system.has("apt-get", "-y")


def test_only_the_last_two_windows_keep_their_copies(world):
    for day in ("2026-12-01", "2026-12-08", "2026-12-15"):
        (world.paths.rollback_dir / day).mkdir(parents=True)
    world.system.installed = {"libc6": ("2.36-1", "arm64")}
    world.system.upgrades = {"libc6": "2.36-2"}
    world.run()
    assert sorted(p.name for p in world.paths.rollback_dir.iterdir()) == ["2026-12-15", world.clock_day]
