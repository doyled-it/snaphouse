"""Behaviour of /usr/local/sbin/house-nginx-reload, run against a fake nginx on PATH.

Exit codes are part of hub contract v1: 0 reloaded; 3 `nginx -t` failed only because of
homelab.d, its files were quarantined and nginx reloaded; 1 the config is broken for a
reason outside homelab.d and nothing changed. The fake `nginx -t` fails when any file in
the drop-in dir contains BAD_DROPIN, or when the base marker file exists. The fake
`systemctl` records reloads. Tests use invented file names and example.invalid hosts only.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "roles/hub_contract/files/house-nginx-reload"

FAKE_NGINX = """#!/usr/bin/env bash
# fake nginx: only `-t` is used.
if [ -e "$FAKE_BASE_BROKEN" ]; then echo "base config broken" >&2; exit 1; fi
if grep -qs BAD_DROPIN "$HOUSE_HOMELAB_D"/*.conf 2>/dev/null; then
    echo "drop-in broken" >&2; exit 1
fi
exit 0
"""
FAKE_SYSTEMCTL = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_CALLS"
if [ -e "$FAKE_RELOAD_FAILS" ]; then exit 1; fi
exit 0
"""


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("nginx", FAKE_NGINX), ("systemctl", FAKE_SYSTEMCTL)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "homelab.d").mkdir()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOUSE_HOMELAB_D": str(tmp_path / "homelab.d"),
        "HOUSE_QUARANTINE_ROOT": str(tmp_path / "quarantine"),
        "HOUSE_APPLY_LOCK": str(tmp_path / "apply.lock"),
        "HOUSE_LOCK_TIMEOUT": "1",
        "FAKE_BASE_BROKEN": str(tmp_path / "base-broken"),
        "FAKE_RELOAD_FAILS": str(tmp_path / "reload-fails"),
        "FAKE_CALLS": str(tmp_path / "calls"),
    }
    # Most tests are about the reload logic, so the lock is treated as held (flock is not on
    # every dev machine); the two lock tests clear this and need flock.
    env["HOUSE_APPLY_LOCK_HELD"] = "1"
    return tmp_path, env


def run(box, **extra):
    tmp, env = box
    return subprocess.run(
        ["bash", str(SCRIPT)], env={**env, **extra}, capture_output=True, text=True, timeout=30
    )


def reloads(tmp: Path) -> int:
    calls = tmp / "calls"
    return len(calls.read_text().splitlines()) if calls.exists() else 0


needs_flock = pytest.mark.skipif(shutil.which("flock") is None, reason="flock is not installed")


def test_clean_config_reloads_and_exits_0(box):
    tmp, _ = box
    (tmp / "homelab.d/forge.conf").write_text("# fine\n")
    r = run(box)
    assert r.returncode == 0, r.stderr
    assert reloads(tmp) == 1
    assert (tmp / "homelab.d/forge.conf").exists()
    assert not (tmp / "quarantine").exists()


def test_empty_drop_in_dir_is_inert(box):
    tmp, _ = box
    assert run(box).returncode == 0
    assert reloads(tmp) == 1


def test_broken_drop_in_is_quarantined_then_reloads_and_exits_3(box):
    tmp, _ = box
    (tmp / "homelab.d/bad.conf").write_text("BAD_DROPIN\n")
    (tmp / "homelab.d/good.conf").write_text("# fine\n")
    r = run(box)
    assert r.returncode == 3, r.stderr
    assert reloads(tmp) == 1
    assert not list((tmp / "homelab.d").glob("*.conf"))
    moved = sorted(p.name for p in (tmp / "quarantine").glob("*/*"))
    assert moved == ["bad.conf", "good.conf"]
    assert "quarantine" in r.stderr


def test_broken_base_config_exits_1_and_changes_nothing(box):
    tmp, _ = box
    (tmp / "base-broken").write_text("")
    (tmp / "homelab.d/forge.conf").write_text("# fine\n")
    r = run(box)
    assert r.returncode == 1
    assert reloads(tmp) == 0
    assert (tmp / "homelab.d/forge.conf").read_text() == "# fine\n"
    assert not list((tmp / "quarantine").glob("*/*")) if (tmp / "quarantine").exists() else True


def test_broken_base_with_a_bad_drop_in_restores_the_drop_in(box):
    tmp, _ = box
    (tmp / "base-broken").write_text("")
    (tmp / "homelab.d/bad.conf").write_text("BAD_DROPIN\n")
    r = run(box)
    assert r.returncode == 1
    assert reloads(tmp) == 0
    assert (tmp / "homelab.d/bad.conf").read_text() == "BAD_DROPIN\n"
    assert not list((tmp / "quarantine").glob("*/*")) if (tmp / "quarantine").exists() else True


def test_failed_reload_after_a_clean_test_exits_1(box):
    tmp, _ = box
    (tmp / "reload-fails").write_text("")
    assert run(box).returncode == 1


def test_failed_reload_after_quarantine_restores_the_files_and_exits_1(box):
    tmp, _ = box
    (tmp / "reload-fails").write_text("")
    (tmp / "homelab.d/bad.conf").write_text("BAD_DROPIN\n")
    r = run(box)
    assert r.returncode == 1
    assert (tmp / "homelab.d/bad.conf").exists()


@needs_flock
def test_takes_the_apply_lock_when_the_caller_does_not_hold_it(box):
    tmp, _ = box
    holder = subprocess.Popen(["flock", str(tmp / "apply.lock"), "sleep", "5"])
    try:
        time.sleep(0.5)
        r = run(box, HOUSE_APPLY_LOCK_HELD="")
        assert r.returncode == 1
        assert reloads(tmp) == 0
        assert "lock" in r.stderr
    finally:
        holder.kill()
        holder.wait()


@needs_flock
def test_skips_the_lock_when_the_caller_already_holds_it(box):
    tmp, _ = box
    holder = subprocess.Popen(["flock", str(tmp / "apply.lock"), "sleep", "5"])
    try:
        time.sleep(0.5)
        r = run(box, HOUSE_APPLY_LOCK_HELD="1")
        assert r.returncode == 0, r.stderr
        assert reloads(tmp) == 1
    finally:
        holder.kill()
        holder.wait()


def test_quarantine_folder_name_carries_the_pid(box):
    tmp, _ = box
    (tmp / "homelab.d/bad.conf").write_text("BAD_DROPIN\n")
    assert run(box).returncode == 3
    (folder,) = (tmp / "quarantine").iterdir()
    assert re.fullmatch(r"\d{8}T\d{6}Z-\d+", folder.name), folder.name


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_first_move_failure_exits_1_cleanly_on_an_old_bash(box):
    """restore() with nothing moved yet must not trip `set -u` on bash older than 4.4."""
    tmp, env = box
    (tmp / "homelab.d/bad.conf").write_text("BAD_DROPIN\n")
    (tmp / "homelab.d").chmod(0o555)  # the file cannot be moved out
    try:
        old_bash = "/bin/bash" if Path("/bin/bash").exists() else "bash"
        r = subprocess.run(
            [old_bash, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30
        )
    finally:
        (tmp / "homelab.d").chmod(0o755)
    assert r.returncode == 1, r.stderr
    assert "unbound variable" not in r.stderr
    assert (tmp / "homelab.d/bad.conf").exists()
