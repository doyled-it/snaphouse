"""``snaphouse music``: setup, rotate, status (invented values, injected terminal and clock)."""

import io
import os
import re
import stat
import time

import pytest

from snaphouse import music, musicauth


@pytest.fixture
def state(tmp_path):
    os.chmod(tmp_path, 0o700)
    return tmp_path


def run(state, argv, tty=True, owner=lambda: None, now=time.time):
    out = io.StringIO()
    code = music.main(argv, out=out, state_dir=state, owner=owner, is_tty=lambda: tty, now=now)
    return code, out.getvalue()


def secret_in(text):
    found = re.findall(r"\b[0-9a-f]{64}\b", text)
    return found[0] if found else None


def test_setup_refuses_without_terminal(state):
    code, text = run(state, ["setup"], tty=False)
    assert code == 1
    assert "only on a terminal" in text
    assert not (state / musicauth.SECRET_NAME).exists()


def test_rotate_and_status_gate(state):
    assert run(state, ["rotate"], tty=False)[0] == 1
    assert run(state, ["rotate"])[0] == 1  # nothing to rotate yet


def test_setup_prints_once_and_rotate_replaces(state):
    code, text = run(state, ["setup"])
    assert code == 0
    first = secret_in(text)
    assert first and musicauth.read_secret(state) == first
    assert stat.S_IMODE((state / musicauth.SECRET_NAME).stat().st_mode) == 0o600
    again_code, again = run(state, ["setup"])
    assert again_code == 0 and secret_in(again) is None
    assert musicauth.read_secret(state) == first
    code, text = run(state, ["rotate"])
    second = secret_in(text)
    assert code == 0 and second and second != first
    assert musicauth.read_secret(state) == second
    assert "stops working" in text


def test_setup_needs_a_private_directory(tmp_path):
    os.chmod(tmp_path, 0o755)
    code, text = run(tmp_path, ["setup"])
    assert code == 1 and secret_in(text) is None
    code, text = run(tmp_path / "missing", ["setup"])
    assert code == 1


def test_status_never_prints_secret(state):
    secret = secret_in(run(state, ["setup"])[1])
    code, text = run(state, ["status"], tty=False)
    assert code == 0
    assert secret not in text
    assert "a secret exists" in text
    assert "never" in text.lower() or "no poll" in text.lower()


def test_status_not_set_up(state):
    code, text = run(state, ["status"])
    assert code == 0 and "not set up" in text


def test_status_reports_age_of_last_poll(state):
    stamp = state / music.LAST_POST_NAME
    stamp.write_text("")
    os.utime(stamp, (1000, 1000))
    code, text = run(state, ["status"], now=lambda: 1042.0)
    assert code == 0 and "42 seconds ago" in text


def test_last_poll_link_is_ignored(state, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("x") / "f"
    elsewhere.write_text("")
    os.symlink(elsewhere, state / music.LAST_POST_NAME)
    assert "never" in run(state, ["status"])[1].lower()


def test_usage_on_bad_args(state):
    for argv in ([], ["show"], ["setup", "x"]):
        code, text = run(state, argv)
        assert code == 2 and "usage: snaphouse music" in text


def test_default_state_dir_and_owner():
    assert str(music.DEFAULT_STATE_DIR) == "/var/lib/snaphouse/music"
    assert music.SERVICE_USER == "music"
