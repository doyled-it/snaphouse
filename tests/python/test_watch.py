"""Tests for snaphouse watch: disk and memory checks with injected readings (no /proc, no ntfy)."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta

from maint_fakes import FakeNotify

from snaphouse import watch

T0 = datetime(2026, 12, 29, 10, 0, 0)
GOOD = watch.Sample(disk_pct=40, memory_bad=False, memory_detail="psi")


class Host:
    """One watched machine: readings are set by the test, time moves 10 minutes a run."""

    def __init__(self, tmp_path):
        self.state = tmp_path / "state" / "watch.json"
        self.notify = FakeNotify()
        self.now = T0
        self.sample = GOOD
        self.sent_ok = True
        self.configured = False

    def _notify(self, title, message, **kw):
        self.notify(title, message, **kw)
        return self.sent_ok

    def run(self, **kw):
        sample = kw.pop("sample", self.sample)
        result = watch.run_watch(
            configured=lambda: self.configured,
            now=self.now,
            sample=lambda: sample,
            notify=self._notify,
            state_path=self.state,
            host="office",
        )
        self.now += timedelta(minutes=10)
        return result

    @property
    def alerts(self):
        return self.notify.alerts


def mem(bad):
    return watch.Sample(disk_pct=40, memory_bad=bad, memory_detail="psi")


def disk(pct):
    return watch.Sample(disk_pct=pct, memory_bad=False, memory_detail="psi")


# Disk -------------------------------------------------------------------------------


def test_quiet_host_sends_nothing(tmp_path):
    host = Host(tmp_path)
    for _ in range(5):
        host.run()
    assert host.notify.sent == []


def test_disk_over_85_alerts_once_a_day(tmp_path):
    host = Host(tmp_path)
    for _ in range(30):  # five hours over the line
        host.run(sample=disk(90))
    assert len(host.alerts) == 1
    assert "90" in host.alerts[0]["message"]
    assert host.alerts[0]["priority"] == "high"


def test_disk_alerts_again_the_next_day_while_still_over(tmp_path):
    host = Host(tmp_path)
    host.run(sample=disk(90))
    host.now += timedelta(days=1)
    host.run(sample=disk(90))
    assert len(host.alerts) == 2


def test_disk_exactly_85_is_not_over(tmp_path):
    host = Host(tmp_path)
    host.run(sample=disk(85))
    assert host.alerts == []


def test_disk_falling_below_and_rising_again_the_same_day_alerts_again(tmp_path):
    host = Host(tmp_path)
    host.run(sample=disk(90))
    host.run(sample=disk(50))
    host.run(sample=disk(91))
    assert len(host.alerts) == 2


def test_a_failed_disk_alert_is_retried_next_run(tmp_path):
    host = Host(tmp_path)
    host.sent_ok = False
    host.run(sample=disk(90))
    host.run(sample=disk(90))
    assert len(host.alerts) == 2  # both tried
    host.sent_ok = True
    host.run(sample=disk(90))
    host.run(sample=disk(90))
    assert len(host.alerts) == 3  # delivered once, then quiet


def test_a_spooled_disk_alert_counts_as_delivered_while_ntfy_is_down(tmp_path):
    host = Host(tmp_path)
    host.sent_ok = False  # the server is down, notify spooled it
    host.configured = True
    for _ in range(5):
        host.run(sample=disk(90))
    assert len(host.alerts) == 1  # one spooled alert, not one per 10 minute run


# Memory -----------------------------------------------------------------------------


def test_memory_needs_three_bad_samples_in_a_row(tmp_path):
    host = Host(tmp_path)
    host.run(sample=mem(True))
    host.run(sample=mem(True))
    assert host.alerts == []
    host.run(sample=mem(True))
    assert len(host.alerts) == 1


def test_a_good_sample_resets_the_streak(tmp_path):
    host = Host(tmp_path)
    for bad in (True, True, False, True, True):
        host.run(sample=mem(bad))
    assert host.alerts == []


def test_one_alert_per_episode_then_a_recovery_note(tmp_path):
    host = Host(tmp_path)
    for _ in range(8):
        host.run(sample=mem(True))
    assert len(host.alerts) == 1
    host.run(sample=mem(False))
    assert len(host.alerts) == 2
    assert "recover" in host.alerts[1]["title"].lower() or "recover" in host.alerts[1]["message"].lower()
    assert host.alerts[1]["priority"] != "high"
    host.run(sample=mem(False))
    assert len(host.alerts) == 2


def test_a_second_episode_alerts_again(tmp_path):
    host = Host(tmp_path)
    for bad in (True, True, True, False, True, True, True):
        host.run(sample=mem(bad))
    assert len(host.alerts) == 3  # alert, recovery, alert


def test_a_failed_memory_alert_is_retried_and_no_recovery_for_an_unsent_alert(tmp_path):
    host = Host(tmp_path)
    host.sent_ok = False
    for _ in range(4):
        host.run(sample=mem(True))
    assert len(host.alerts) == 2  # third and fourth sample both tried
    host.run(sample=mem(False))
    assert len(host.alerts) == 2  # nobody was told about the problem, so no recovery either


def test_a_spooled_memory_alert_and_recovery_are_sent_once_while_ntfy_is_down(tmp_path):
    host = Host(tmp_path)
    host.sent_ok = False
    host.configured = True
    for _ in range(8):
        host.run(sample=mem(True))
    assert len(host.alerts) == 1
    for _ in range(4):
        host.run(sample=mem(False))
    assert len(host.alerts) == 2  # the alert and one recovery note


def test_a_failed_recovery_note_is_retried(tmp_path):
    host = Host(tmp_path)
    for _ in range(3):
        host.run(sample=mem(True))
    host.sent_ok = False
    host.run(sample=mem(False))
    host.run(sample=mem(False))
    host.sent_ok = True
    host.run(sample=mem(False))
    host.run(sample=mem(False))
    recoveries = [a for a in host.alerts if "recover" in (a["title"] + a["message"]).lower()]
    assert len(recoveries) == 3  # two failed, one delivered, then quiet


# State file -------------------------------------------------------------------------


def test_state_is_private_and_survives_between_runs(tmp_path):
    host = Host(tmp_path)
    host.run(sample=mem(True))
    assert stat.S_IMODE(os.stat(host.state).st_mode) == 0o600
    assert json.loads(host.state.read_text())["memory"]["streak"] == 1
    assert not list(host.state.parent.glob("*.tmp"))


def test_corrupt_state_is_reset_not_fatal(tmp_path):
    host = Host(tmp_path)
    host.state.parent.mkdir(parents=True)
    host.state.write_text("{not json")
    host.run(sample=mem(True))
    assert json.loads(host.state.read_text())["memory"]["streak"] == 1


def test_state_with_wrong_shapes_is_reset(tmp_path):
    host = Host(tmp_path)
    host.state.parent.mkdir(parents=True)
    host.state.write_text(json.dumps({"disk": "x", "memory": {"streak": "many", "alerting": 7}}))
    host.run(sample=disk(90))
    assert len(host.alerts) == 1


def test_a_notify_that_raises_does_not_break_the_run(tmp_path):
    def boom(*a, **k):
        raise RuntimeError("down")

    result = watch.run_watch(
        now=T0, sample=lambda: disk(90), notify=boom, state_path=tmp_path / "w.json", host="office"
    )
    assert result is not None


def test_an_alert_also_leaves_a_watch_record_on_the_log_topic(tmp_path):
    host = Host(tmp_path)
    host.run(sample=disk(90))
    (record,) = host.notify.records
    assert record["kind"] == "watch" and record["host"] == "office"
    assert record["ok"] is False and record["disk_pct"] == 90
    assert set(record) == {
        "v", "host", "kind", "ts", "ok", "upgraded", "rebooted", "rolled_back", "cve_high", "disk_pct",
    }


# Readings ---------------------------------------------------------------------------

PSI_OK = "some avg10=0.00 avg60=1.50 avg300=0.20 total=100\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
PSI_BAD = "some avg10=30.00 avg60=20.01 avg300=5.00 total=100\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
PSI_EDGE = "some avg10=0.00 avg60=20.00 avg300=0.00 total=1\n"


def test_psi_some_avg60_above_20_is_bad():
    assert watch.psi_bad(PSI_BAD) is True
    assert watch.psi_bad(PSI_OK) is False
    assert watch.psi_bad(PSI_EDGE) is False


def test_psi_that_cannot_be_read_is_none():
    assert watch.psi_bad("garbage") is None
    assert watch.psi_bad("") is None


MEMINFO_OK = "MemTotal: 1000000 kB\nMemAvailable: 500000 kB\nSwapTotal: 100000 kB\nSwapFree: 90000 kB\n"
MEMINFO_LOW = "MemTotal: 1000000 kB\nMemAvailable: 99999 kB\nSwapTotal: 100000 kB\nSwapFree: 90000 kB\n"
MEMINFO_10 = "MemTotal: 1000000 kB\nMemAvailable: 100000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"
MEMINFO_SWAP = "MemTotal: 1000000 kB\nMemAvailable: 500000 kB\nSwapTotal: 100000 kB\nSwapFree: 49000 kB\n"
MEMINFO_SWAP_LOWISH = "MemTotal: 1000000 kB\nMemAvailable: 200000 kB\nSwapTotal: 100000 kB\nSwapFree: 49000 kB\n"
MEMINFO_LOWISH = "MemTotal: 1000000 kB\nMemAvailable: 200000 kB\nSwapTotal: 100000 kB\nSwapFree: 90000 kB\n"
MEMINFO_NOSWAP = "MemTotal: 1000000 kB\nMemAvailable: 500000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"


def test_meminfo_low_available_or_low_available_with_heavy_swap_is_bad():
    assert watch.meminfo_bad(MEMINFO_OK) is False
    assert watch.meminfo_bad(MEMINFO_LOW) is True
    assert watch.meminfo_bad(MEMINFO_10) is False  # exactly 10 percent is not under
    # a small Pi swap parks idle pages: 60 percent swap with plenty of RAM is fine
    assert watch.meminfo_bad(MEMINFO_SWAP) is False
    assert watch.meminfo_bad(MEMINFO_SWAP_LOWISH) is True  # under 25 percent free and swap over half
    assert watch.meminfo_bad(MEMINFO_LOWISH) is False  # under 25 percent free alone is not enough
    assert watch.meminfo_bad(MEMINFO_NOSWAP) is False
    assert watch.meminfo_bad("nonsense") is None


def test_read_sample_uses_psi_when_the_file_exists(tmp_path):
    psi = tmp_path / "memory"
    psi.write_text(PSI_BAD)
    info = tmp_path / "meminfo"
    info.write_text(MEMINFO_OK)  # fine by meminfo, bad by psi: psi wins
    s = watch.read_sample(psi_path=psi, meminfo_path=info, disk_pct=lambda: 33)
    assert s.memory_bad is True and s.disk_pct == 33 and s.memory_detail == "psi"


def test_read_sample_falls_back_to_meminfo_without_psi(tmp_path):
    info = tmp_path / "meminfo"
    info.write_text(MEMINFO_LOW)
    s = watch.read_sample(psi_path=tmp_path / "missing", meminfo_path=info, disk_pct=lambda: 33)
    assert s.memory_bad is True and s.memory_detail == "meminfo"


def test_read_sample_with_nothing_readable_is_not_bad(tmp_path):
    s = watch.read_sample(psi_path=tmp_path / "a", meminfo_path=tmp_path / "b", disk_pct=lambda: 33)
    assert s.memory_bad is False


def test_main_run_uses_the_real_wiring(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(watch, "STATE_PATH", tmp_path / "watch.json")
    monkeypatch.setattr(watch, "read_sample", lambda **kw: disk(95))
    from snaphouse import notify

    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append((a, k)) or True)
    assert watch.main(["run"]) == 0
    assert any(k.get("topic", "alert") == "alert" for _, k in sent)
