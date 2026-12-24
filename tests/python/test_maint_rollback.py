"""Tests for the check after the window's reboot, and the rollback it can trigger."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from maint_fakes import FakeClock, FakeHooks, FakeNotify, FakeSystem, make_paths

from snaphouse import maint

BOOT = datetime(2026, 12, 29, 3, 12, 0)

CHANGED = [
    {"name": "libc6", "old": "2.36-1", "new": "2.36-2", "arch": "arm64"},
    {"name": "linux-image-rpi", "old": "6.1.0-1", "new": "6.1.0-2", "arch": "arm64"},
    {"name": "newpkg", "old": None, "new": "1.0", "arch": "all"},
]


class Boot:
    def __init__(self, tmp_path, *, pending=True, hub=False, verify=(True,), hooks=None, cache=("libc6", "linux-image-rpi")):
        self.paths = make_paths(tmp_path)
        self.clock = FakeClock(BOOT)
        self.system = FakeSystem(self.clock, self.paths)
        self.notify = FakeNotify()
        self.hooks = hooks or FakeHooks()
        self.config = maint.Config(is_hub=hub)
        self.verify_results = list(verify)
        if pending:
            self.paths.state_dir.mkdir(parents=True, exist_ok=True)
            self.paths.pending.write_text(
                json.dumps({"date": "2026-12-29", "host": "house", "upgraded": 3, "changed": CHANGED, "snapshot": "pre-2026-12-29.txt"})
            )
        for name in cache:
            old = next(c for c in CHANGED if c["name"] == name)["old"]
            saved = self.paths.rollback_dir / "2026-12-29"
            saved.mkdir(parents=True, exist_ok=True)
            (saved / f"{name}_{old}_arm64.deb").write_text("deb")

    def verify(self):
        ok = self.verify_results.pop(0) if len(self.verify_results) > 1 else self.verify_results[0]
        return ok, "" if ok else "web: nginx is not serving"

    def run(self):
        return maint.verify_after_boot(
            clock=self.clock,
            apt=self.system,
            hooks=self.hooks,
            notify=self.notify,
            paths=self.paths,
            config=self.config,
            host="house",
            verify=self.verify,
            disk_pct=lambda: 33,
        )


def test_a_healthy_boot_clears_the_marker_and_reports_success(tmp_path):
    b = Boot(tmp_path)
    result = b.run()
    assert result.ok and not result.rolled_back
    assert not b.paths.pending.exists()
    assert b.clock.sleeps == [120]
    (record,) = b.notify.records
    assert record["ok"] is True and record["rebooted"] is True and record["upgraded"] == 3
    assert not b.system.has("systemctl", "reboot")
    assert b.notify.alerts == []


def test_a_failed_verify_rolls_back_from_the_saved_copies_and_reboots_once(tmp_path):
    b = Boot(tmp_path, verify=(False,))
    result = b.run()
    assert result.rolled_back
    check = next(c for c in b.system.calls if c[:3] == ["apt-get", "-s", "install"])
    assert "--allow-downgrades" in check
    install = next(c for c in b.system.calls if c[:2] == ["dpkg", "-i"])
    assert "--force-confold" in install
    assert b.system.index("apt-get", "-s", "install") < b.system.index("dpkg", "-i")
    debs = [a for a in install if a.endswith(".deb")]
    assert [d.rsplit("/", 1)[1] for d in debs] == ["libc6_2.36-1_arm64.deb", "linux-image-rpi_6.1.0-1_arm64.deb"]
    assert sum(1 for c in b.system.calls if c[:2] == ["systemctl", "reboot"]) == 1
    assert b.paths.rollback_stamp.exists()
    assert "libc6" in b.notify.alerts[0]["message"]
    assert b.notify.alerts[0]["priority"] == "high"


def test_a_package_that_was_new_in_the_window_is_not_part_of_the_rollback(tmp_path):
    b = Boot(tmp_path, verify=(False,))
    b.run()
    install = next(c for c in b.system.calls if c[:2] == ["dpkg", "-i"])
    assert not any("newpkg" in a for a in install)


def test_a_package_missing_from_the_cache_is_named_and_the_rest_is_still_rolled_back(tmp_path):
    b = Boot(tmp_path, verify=(False,), cache=("libc6",))
    result = b.run()
    install = next(c for c in b.system.calls if c[:2] == ["dpkg", "-i"])
    assert [a for a in install if a.endswith(".deb")] == [str(b.paths.rollback_dir / "2026-12-29" / "libc6_2.36-1_arm64.deb")]
    assert "linux-image-rpi" in b.notify.alerts[0]["message"]
    assert result.rolled_back is False and result.ok is False
    assert b.system.has("systemctl", "reboot")


def test_nothing_in_the_cache_means_no_reinstall_no_reboot_and_an_owner_alert(tmp_path):
    b = Boot(tmp_path, verify=(False,), cache=())
    result = b.run()
    assert not b.system.has("dpkg", "-i")
    assert not b.system.has("systemctl", "reboot")
    assert not result.rolled_back
    assert "owner" in b.notify.alerts[0]["message"].lower()
    assert not b.paths.pending.exists()


def test_a_failed_apt_reinstall_does_not_reboot(tmp_path):
    b = Boot(tmp_path, verify=(False,))
    b.system.rc[("dpkg", "-i")] = [(100, "E: broken")]
    result = b.run()
    assert not b.system.has("systemctl", "reboot")
    assert not result.rolled_back and "owner" in b.notify.alerts[0]["message"].lower()


def test_the_boot_after_a_rollback_that_still_fails_stops_and_asks_for_the_owner(tmp_path):
    b = Boot(tmp_path, verify=(False,))
    b.run()  # first boot: rollback and reboot
    b.system.calls.clear()
    b.notify.sent.clear()
    b.run_again = b.run()  # second boot: pending marker still there, stamp exists
    assert not b.system.has("dpkg", "-i")
    assert not b.system.has("systemctl", "reboot")
    assert "owner" in b.notify.alerts[0]["message"].lower()
    assert b.notify.records[0]["ok"] is False
    assert not b.paths.pending.exists()


def test_the_boot_after_a_rollback_that_is_healthy_reports_the_rollback(tmp_path):
    b = Boot(tmp_path, verify=(False, True))
    b.run()
    b.notify.sent.clear()
    result = b.run()
    assert result.ok and result.rolled_back
    (record,) = b.notify.records
    assert record["rolled_back"] is True
    assert not b.paths.pending.exists()


def test_the_stamp_is_cleared_when_the_next_window_starts(tmp_path):
    b = Boot(tmp_path, verify=(False,))
    b.run()
    assert b.paths.rollback_stamp.exists()
    system = FakeSystem(FakeClock(datetime(2027, 1, 5, 3, 0, 0)), b.paths)
    system.installed = {"libc6": ("2.36-1", "arm64")}
    maint.run_window(
        clock=system.clock, apt=system, hooks=FakeHooks(), notify=FakeNotify(),
        paths=b.paths, host="house", disk_pct=lambda: 1,
    )
    assert not b.paths.rollback_stamp.exists()


def test_the_hub_always_says_the_app_needs_unlocking_even_without_a_window(tmp_path):
    b = Boot(tmp_path, pending=False, hub=True)
    result = b.run()
    assert result.ok
    (alert,) = b.notify.alerts
    assert "unlock" in alert["message"].lower() and alert.get("priority", "default") == "default"
    assert b.notify.records == []


def test_a_pi_says_nothing_after_an_ordinary_boot(tmp_path):
    b = Boot(tmp_path, pending=False, hub=False)
    b.run()
    assert b.notify.sent == []


def test_an_ordinary_boot_with_a_failing_verify_alerts_but_never_rolls_back(tmp_path):
    b = Boot(tmp_path, pending=False, verify=(False,))
    result = b.run()
    assert not result.ok and not b.system.has("dpkg", "-i")
    assert b.notify.alerts[0]["priority"] == "high"


def test_a_failing_post_boot_hook_alerts_but_does_not_roll_back(tmp_path):
    b = Boot(tmp_path, hooks=FakeHooks(post=[1]))
    result = b.run()
    assert result.ok and not b.system.has("dpkg", "-i")
    assert any("10-test" in a["message"] for a in b.notify.alerts)
    assert not b.paths.pending.exists()


def test_a_verify_that_raises_counts_as_a_failure(tmp_path):
    b = Boot(tmp_path)

    def boom():
        raise RuntimeError("check crashed")

    b.verify = boom
    result = b.run()
    assert result.rolled_back


def test_a_corrupt_pending_marker_is_treated_as_an_ordinary_boot(tmp_path):
    b = Boot(tmp_path, pending=False)
    b.paths.state_dir.mkdir(parents=True, exist_ok=True)
    b.paths.pending.write_text("{not json")
    assert b.run().ok
    assert not b.system.has("dpkg", "-i")


def _hold_lock(b):
    import fcntl

    held = open(b.paths.lock, "w")
    fcntl.flock(held, fcntl.LOCK_EX)
    return held


def test_the_rollback_waits_for_the_apply_lock_then_succeeds(tmp_path):
    import fcntl
    import threading
    import time

    b = Boot(tmp_path, verify=(False, True))
    b.config = maint.Config(lock_wait_s=5)
    held = _hold_lock(b)
    seen = []
    b.system.on_call = lambda argv: argv[0] == "dpkg" and seen.append(_lock_state(b))

    def release():
        time.sleep(0.3)
        fcntl.flock(held, fcntl.LOCK_UN)
        held.close()

    threading.Thread(target=release).start()
    started = time.monotonic()
    b.run()
    assert time.monotonic() - started >= 0.25
    assert b.system.has("dpkg", "-i") and seen == ["held"]
    assert b.paths.rollback_stamp.exists()


def _lock_state(b):
    import fcntl

    other = open(b.paths.lock, "w")
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return "free"
    except BlockingIOError:
        return "held"
    finally:
        other.close()


def test_a_rollback_that_cannot_get_the_lock_alerts_and_does_not_loop(tmp_path):
    b = Boot(tmp_path, verify=(False,))
    b.config = maint.Config(lock_wait_s=0.2)
    held = _hold_lock(b)
    try:
        result = b.run()
    finally:
        held.close()
    assert not result.ok
    assert not b.system.has("dpkg") and not b.system.has("systemctl", "reboot")
    assert not b.paths.pending.exists() and not b.paths.rollback_stamp.exists()
    (alert,) = b.notify.alerts
    assert "needs the owner" in alert["title"] and "lock" in alert["message"]
    assert b.notify.records
