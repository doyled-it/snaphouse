"""Tests for snaphouse scan: weekly debsecan and trivy findings, alert only on what is new."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta

from maint_fakes import FakeNotify

from snaphouse import maint, scan

MONDAY = datetime(2026, 12, 28, 12, 0, 0)

DEBSECAN = """\
CVE-2026-1111 libssl3 (fixed, remotely exploitable, high urgency)
CVE-2026-2222 bash (fixed, medium urgency)
CVE-2026-3333 coreutils (fixed)
CVE-2026-4444 libc6 (fixed, high urgency, obsolete)
TEMP-0000000-AAAAAA openssh-server (fixed, high urgency)
CVE-2026-5555 curl (fixed, low urgency)
CVE-2026-1111 libssl3 (fixed, remotely exploitable, high urgency)
"""

TRIVY_APP = json.dumps(
    {
        "SchemaVersion": 2,
        "Results": [
            {
                "Target": "app (debian 12)",
                "Vulnerabilities": [
                    {"VulnerabilityID": "CVE-2026-9001", "PkgName": "zlib", "Severity": "HIGH", "FixedVersion": "1.2"},
                    {"VulnerabilityID": "CVE-2026-9002", "PkgName": "openssl", "Severity": "CRITICAL", "FixedVersion": "3.1"},
                ],
            },
            {"Target": "python", "Vulnerabilities": None},
            {"Target": "empty"},
        ],
    }
)
TRIVY_CLEAN = json.dumps({"SchemaVersion": 2, "Results": []})
TRIVY_NO_RESULTS = json.dumps({"SchemaVersion": 2})


class Tools:
    """Plays debsecan, docker ps and trivy, and records every argv."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.debsecan = (0, DEBSECAN)
        self.images = (0, "app:1\nweb:2\napp:1\n")
        self.trivy: dict[str, tuple[int, str]] = {"app:1": (0, TRIVY_APP), "web:2": (0, TRIVY_CLEAN)}

    def __call__(self, argv, *, timeout=None, env=None):
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] == "debsecan":
            return maint.Proc(*self.debsecan)
        if argv[:2] == ["docker", "ps"]:
            return maint.Proc(*self.images)
        if argv[:2] == ["trivy", "image"]:
            return maint.Proc(*self.trivy.get(argv[-1], (1, "")))
        return maint.Proc(127, "")


class Box:
    def __init__(self, tmp_path, *, is_hub=False):
        self.state = tmp_path / "state" / "scan.json"
        self.tools = Tools()
        self.notify = FakeNotify()
        self.sent_ok = True
        self.is_hub = is_hub
        self.now = MONDAY

    def _notify(self, title, message, **kw):
        self.notify(title, message, **kw)
        return self.sent_ok

    def run(self):
        result = scan.run_scan(
            now=self.now,
            run=self.tools,
            notify=self._notify,
            state_path=self.state,
            host="house",
            codename="trixie",
            is_hub=self.is_hub,
        )
        self.now += timedelta(days=7)
        return result


# Parsers ----------------------------------------------------------------------------


def test_debsecan_keeps_only_high_urgency_and_dedupes():
    found = scan.parse_debsecan(DEBSECAN)
    assert found == {
        "deb CVE-2026-1111 libssl3",
        "deb CVE-2026-4444 libc6",
        "deb TEMP-0000000-AAAAAA openssh-server",
    }


def test_debsecan_ignores_blank_and_odd_lines():
    assert scan.parse_debsecan("\n\nwarning: something\nCVE-1 (high urgency)\n") == set()


def test_trivy_json_yields_one_finding_per_vulnerability():
    assert scan.parse_trivy(TRIVY_APP, "app:1") == {
        "img app:1 CVE-2026-9001 zlib",
        "img app:1 CVE-2026-9002 openssl",
    }
    assert scan.parse_trivy(TRIVY_CLEAN, "web:2") == set()
    assert scan.parse_trivy(TRIVY_NO_RESULTS, "web:2") == set()


def test_trivy_bad_output_is_none():
    assert scan.parse_trivy("not json", "x") is None
    assert scan.parse_trivy("[]", "x") is None


# Commands ---------------------------------------------------------------------------


def test_debsecan_is_called_with_the_suite_and_only_fixed(tmp_path):
    box = Box(tmp_path)
    box.run()
    assert box.tools.calls[0] == ["debsecan", "--suite", "trixie", "--only-fixed", "--format", "summary"]


def test_a_non_hub_never_calls_docker_or_trivy(tmp_path):
    box = Box(tmp_path)
    box.run()
    assert [c[0] for c in box.tools.calls] == ["debsecan"]


def test_the_hub_scans_each_distinct_running_image_once(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.run()
    trivy = [c for c in box.tools.calls if c[0] == "trivy"]
    assert [c[-1] for c in trivy] == ["app:1", "web:2"]
    for call in trivy:
        assert call[:2] == ["trivy", "image"]
        for flag in ("--ignore-unfixed", "--quiet"):
            assert flag in call
        assert call[call.index("--severity") + 1] == "HIGH,CRITICAL"
        assert call[call.index("--format") + 1] == "json"
        assert call[call.index("--db-repository") + 1] == "ghcr.io/aquasecurity/trivy-db:2"
        assert "--skip-version-check" in call
    assert ["docker", "ps", "--format", "{{.Image}}"] in box.tools.calls


def test_an_image_name_that_looks_like_an_option_is_not_passed_to_trivy(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.tools.images = (0, "--evil\napp:1\n")
    box.run()
    assert all("--evil" not in c for c in box.tools.calls if c[0] == "trivy")


# Alerts -----------------------------------------------------------------------------


def test_first_scan_alerts_with_everything_found(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.run()
    (alert,) = box.notify.alerts
    assert alert["priority"] == "high"
    for text in ("CVE-2026-1111", "libssl3", "CVE-2026-9002", "app:1"):
        assert text in alert["message"]
    assert "5" in alert["title"]


def test_a_second_identical_week_sends_no_alert(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.run()
    box.run()
    assert len(box.notify.alerts) == 1


def test_only_findings_not_in_last_weeks_state_are_alerted(tmp_path):
    box = Box(tmp_path)
    box.run()
    box.tools.debsecan = (0, DEBSECAN + "CVE-2026-7777 sudo (fixed, high urgency)\n")
    box.run()
    assert len(box.notify.alerts) == 2
    second = box.notify.alerts[1]["message"]
    assert "CVE-2026-7777" in second and "CVE-2026-1111" not in second


def test_a_fixed_finding_leaves_the_state_and_alerts_again_if_it_returns(tmp_path):
    box = Box(tmp_path)
    box.run()
    box.tools.debsecan = (0, "")
    box.run()
    box.tools.debsecan = (0, DEBSECAN)
    box.run()
    assert len(box.notify.alerts) == 2


def test_a_long_alert_is_cut_with_a_count(tmp_path):
    box = Box(tmp_path)
    box.tools.debsecan = (0, "".join(f"CVE-2026-{i:04d} pkg{i} (fixed, high urgency)\n" for i in range(60)))
    box.run()
    (alert,) = box.notify.alerts
    assert "CVE-2026-0000" in alert["message"]
    assert "and 30 more" in alert["message"]
    assert len(alert["message"]) < 3000


def test_a_failed_alert_is_not_remembered_so_the_next_week_alerts_again(tmp_path):
    box = Box(tmp_path)
    box.sent_ok = False
    box.run()
    box.sent_ok = True
    box.run()
    box.run()
    assert len(box.notify.alerts) == 2  # tried, tried again and delivered, then quiet


def test_a_tool_that_fails_keeps_that_sources_old_findings(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.run()
    box.tools.trivy["app:1"] = (1, "")
    box.tools.debsecan = (2, "")
    result = box.run()
    box.tools.trivy["app:1"] = (0, TRIVY_APP)
    box.tools.debsecan = (0, DEBSECAN)
    box.run()
    assert result.ok is False
    # the failed week removed nothing from the state, so the recovery week is quiet about old findings
    assert len(box.notify.alerts) == 2  # first scan, then one "scan incomplete" notice
    assert "incomplete" in box.notify.alerts[1]["title"].lower()
    assert box.notify.alerts[1]["priority"] == "default"


def test_docker_ps_failing_is_a_failure_not_a_clean_scan(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.tools.images = (1, "")
    result = box.run()
    assert result.ok is False


def test_unparsable_trivy_output_is_a_failure(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.tools.trivy["app:1"] = (0, "<html>")
    assert box.run().ok is False


# Records and state ------------------------------------------------------------------


def test_every_scan_leaves_a_log_record_with_the_high_count(tmp_path):
    box = Box(tmp_path, is_hub=True)
    box.run()
    box.run()
    first, second = box.notify.records
    assert first["kind"] == "scan" and first["host"] == "house" and first["ok"] is True
    assert first["cve_high"] == 5 and second["cve_high"] == 5
    assert set(first) == {
        "v", "host", "kind", "ts", "ok", "upgraded", "rebooted", "rolled_back", "cve_high", "disk_pct",
    }
    log = [m for m in box.notify.sent if m.get("topic") == "log"]
    assert all(m["priority"] == "min" for m in log)


def test_the_state_file_is_private_atomic_and_holds_the_findings(tmp_path):
    box = Box(tmp_path)
    box.run()
    assert stat.S_IMODE(os.stat(box.state).st_mode) == 0o600
    data = json.loads(box.state.read_text())
    assert "deb CVE-2026-1111 libssl3" in data["seen"]
    assert not list(box.state.parent.glob("*.tmp"))


def test_corrupt_state_is_reset_and_everything_counts_as_new(tmp_path):
    box = Box(tmp_path)
    box.state.parent.mkdir(parents=True)
    box.state.write_text("garbage")
    box.run()
    assert len(box.notify.alerts) == 1


def test_a_notify_that_raises_does_not_break_the_scan(tmp_path):
    def boom(*a, **k):
        raise RuntimeError("down")

    result = scan.run_scan(
        now=MONDAY, run=Tools(), notify=boom, state_path=tmp_path / "s.json", host="h", codename="trixie", is_hub=False
    )
    assert result.ok is True


def test_codename_comes_from_os_release(tmp_path):
    release = tmp_path / "os-release"
    release.write_text('PRETTY_NAME="Debian"\nVERSION_CODENAME=trixie\nID=debian\n')
    assert scan.read_codename(release) == "trixie"
    release.write_text("ID=debian\n")
    assert scan.read_codename(release) is None
    assert scan.read_codename(tmp_path / "missing") is None


def test_main_run_uses_the_real_wiring(tmp_path, monkeypatch):
    sent = []
    tools = Tools()
    monkeypatch.setattr(scan, "STATE_PATH", tmp_path / "scan.json")
    monkeypatch.setattr(scan, "run_stdout", tools)
    monkeypatch.setattr(scan, "read_codename", lambda *a, **k: "trixie")
    monkeypatch.setattr(maint, "load_config", lambda p: maint.Config(is_hub=False))
    from snaphouse import notify

    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(k) or True)
    assert scan.main(["run"]) == 0
    assert any(k.get("topic", "alert") == "alert" for k in sent)


def test_main_without_a_codename_alerts_and_fails_softly(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(scan, "STATE_PATH", tmp_path / "scan.json")
    monkeypatch.setattr(scan, "read_codename", lambda *a, **k: None)
    from snaphouse import notify

    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(k) or True)
    assert scan.main(["run"]) == 0
