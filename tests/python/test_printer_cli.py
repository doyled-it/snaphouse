"""``snaphouse printer``: setup (hidden prompts), probe (one-shot, read only), forget-cert, status.

Prompts go through an injected ``getpass``; the tests assert that no typed value is
ever echoed, logged or printed, and that probe's verdicts match what a fake broker does.
"""

from __future__ import annotations

import io
import json
import logging
import os
import stat
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

from mqtt_fakes import FakeBroker, make_cert, needs_openssl, publish_packet
from snaphouse import bambu, printer

HOST = "192.0.2.77"
SERIAL = "0AAAAAAAAAAAAAA"
CODE = "Cn4ry9Zq"
JOB = "CANARY-JOB-NAME"
TOPIC = f"device/{SERIAL}/report"


class Typed:
    """A fake getpass that returns scripted answers and records only the prompts."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, prompt="Password: "):
        self.prompts.append(prompt)
        return self.answers.pop(0)


def run(args, tmp_path, typed=None, **kw):
    out = io.StringIO()
    kw.setdefault("state_dir", tmp_path / "boards")
    kw.setdefault("owner", lambda: None)
    kw.setdefault("is_tty", lambda: True)
    # Documentation addresses stand in for LAN ones in the fixtures; the global-address
    # refusal has its own test with the real filter.
    kw.setdefault("allow_address", lambda ip: bambu.lan_address_ok(ip) or ip.startswith("192.0.2."))
    code = printer.main(args, getpass_fn=typed or Typed(), out=out, **kw)
    return code, out.getvalue()


def secrets_absent(text):
    for secret in (CODE, SERIAL, JOB):
        assert secret not in text


# --------------------------------------------------------------------------- #
# setup
# --------------------------------------------------------------------------- #


def test_setup_writes_a_private_file_and_echoes_nothing(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    typed = Typed(HOST, SERIAL, CODE)
    code, out = run(["setup"], tmp_path, typed)
    assert code == 0
    assert out.strip() == "Saved. Run: snaphouse printer probe"
    state = tmp_path / "boards"
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    path = state / "printer.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"host": HOST, "serial": SERIAL, "access_code": CODE}
    assert sorted(p.name for p in state.iterdir()) == ["printer.json"]
    assert len(typed.prompts) == 3
    for prompt in typed.prompts:
        for value in (HOST, SERIAL, CODE):
            assert value not in prompt
    secrets_absent(out + "\n".join(r.getMessage() for r in caplog.records))
    assert HOST not in out


def test_setup_refuses_to_prompt_without_a_terminal(tmp_path):
    typed = Typed(HOST, SERIAL, CODE)
    code, out = run(["setup"], tmp_path, typed, is_tty=lambda: False)
    assert code == 2 and "terminal" in out
    assert typed.prompts == []  # no prompt, so nothing could be echoed
    assert not (tmp_path / "boards" / "printer.json").exists()


def test_setup_refuses_a_global_address_with_the_real_filter(tmp_path):
    code, out = run(["setup"], tmp_path, Typed("8.8.8.8", SERIAL, CODE), allow_address=bambu.lan_address_ok)
    assert code == 2 and "home network" in out


def test_setup_changes_owner_through_descriptors_not_paths(tmp_path, monkeypatch):
    calls = []
    real = os.fchown
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)) or real(fd, os.getuid(), os.getgid()))
    paths = []
    real_chown = os.chown
    monkeypatch.setattr(os, "chown", lambda path, uid, gid, **kw: paths.append(Path(path)) or real_chown(path, os.getuid(), os.getgid(), **kw))
    ids = (os.getuid(), os.getgid())
    assert run(["setup"], tmp_path, Typed(HOST, SERIAL, CODE), owner=lambda: ids)[0] == 0
    assert calls == [ids]
    assert paths == [tmp_path / "boards"]  # only the directory itself, never a file in it


def test_setup_tightens_a_loose_directory(tmp_path):
    state = tmp_path / "boards"
    state.mkdir()
    os.chmod(state, 0o755)
    assert run(["setup"], tmp_path, Typed(HOST, SERIAL, CODE))[0] == 0
    assert stat.S_IMODE(state.stat().st_mode) == 0o700


@pytest.mark.parametrize("answers,fragment", [
    (("https://192.0.2.77", SERIAL, CODE), "address"),
    (("192.0.2.77/x", SERIAL, CODE), "address"),
    (("", SERIAL, CODE), "address"),
    (("8.8.8.8", SERIAL, CODE), "address"),
    ((HOST, "short", CODE), "serial"),
    ((HOST, SERIAL + "!", CODE), "serial"),
    ((HOST, SERIAL, "1234567"), "access code"),
    ((HOST, SERIAL, "123456789"), "access code"),
])
def test_setup_refuses_a_bad_shape_without_echoing_it_or_writing(tmp_path, answers, fragment):
    code, out = run(["setup"], tmp_path, Typed(*answers))
    assert code == 2 and fragment in out
    for value in answers:
        if value:
            assert value not in out
    assert not (tmp_path / "boards" / "printer.json").exists()


def test_setup_replaces_an_existing_config_atomically_and_keeps_the_mode(tmp_path):
    run(["setup"], tmp_path, Typed(HOST, SERIAL, CODE))
    run(["setup"], tmp_path, Typed("192.0.2.78", SERIAL, "ab12cd34"))
    path = tmp_path / "boards" / "printer.json"
    assert json.loads(path.read_text())["host"] == "192.0.2.78"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(p.name for p in (tmp_path / "boards").iterdir()) == ["printer.json"]


def test_setup_for_a_different_printer_drops_the_old_pin(tmp_path):
    run(["setup"], tmp_path, Typed(HOST, SERIAL, CODE))
    pin = tmp_path / "boards" / "printer-cert.sha256"
    pin.write_text("a" * 64 + "\n")
    run(["setup"], tmp_path, Typed(HOST, SERIAL, "ab12cd34"))  # same printer, new code
    assert pin.exists()
    run(["setup"], tmp_path, Typed("192.0.2.99", SERIAL, "ab12cd34"))  # a different address
    assert not pin.exists()


def test_setup_reports_a_write_failure_without_values(tmp_path):
    blocker = tmp_path / "boards"
    blocker.write_text("a file, not a directory")
    code, out = run(["setup"], tmp_path, Typed(HOST, SERIAL, CODE))
    assert code == 1 and "root" in out
    secrets_absent(out)
    assert HOST not in out


# --------------------------------------------------------------------------- #
# forget-cert and status
# --------------------------------------------------------------------------- #


@needs_openssl
def test_probe_as_root_writes_the_pin_through_the_descriptor(tmp_path, certs, monkeypatch):
    setup_for(tmp_path)
    calls = []
    real = os.fchown
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)) or real(fd, os.getuid(), os.getgid()))
    monkeypatch.setattr(os, "chown", lambda *a, **k: (_ for _ in ()).throw(AssertionError("by path")))
    msgs = [publish_packet(TOPIC, json.dumps({"print": {"gcode_state": "IDLE"}}).encode())]
    ids = (os.getuid(), os.getgid())
    with FakeBroker(*certs["a"], messages=msgs, hold_s=2) as broker:
        code, _ = probe(tmp_path, broker, owner=lambda: ids)
    assert code == 0 and calls == [ids]


def test_forget_cert(tmp_path):
    state = tmp_path / "boards"
    state.mkdir(mode=0o700)
    code, out = run(["forget-cert"], tmp_path)
    assert code == 0 and "no certificate" in out.lower()
    (state / "printer-cert.sha256").write_text("a" * 64)
    code, out = run(["forget-cert"], tmp_path)
    assert code == 0 and "removed" in out.lower()
    assert not (state / "printer-cert.sha256").exists()


def test_status_unconfigured_and_configured(tmp_path):
    board = tmp_path / "board-data.json"
    code, out = run(["status"], tmp_path, board_data=board)
    assert code == 0 and "configured: no" in out
    run(["setup"], tmp_path, Typed(HOST, SERIAL, CODE))
    stamp = (datetime.now(timezone.utc) - timedelta(minutes=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    board.write_text(json.dumps({"blocks": {"printer": {"as_of": stamp, "stale_after_s": 300, "data": {"state": "idle"}}}}))
    code, out = run(["status"], tmp_path, board_data=board)
    assert "configured: yes" in out and "certificate: not pinned yet" in out
    assert "last message: 7 min ago" in out
    secrets_absent(out)
    assert HOST not in out


def test_status_with_no_message_yet_and_with_unsafe_modes(tmp_path):
    run(["setup"], tmp_path, Typed(HOST, SERIAL, CODE))
    os.chmod(tmp_path / "boards" / "printer.json", 0o644)
    code, out = run(["status"], tmp_path, board_data=tmp_path / "missing.json")
    assert "file-mode" in out and "last message: none yet" in out
    secrets_absent(out)


def test_unknown_command_and_no_command(tmp_path):
    assert run([], tmp_path)[0] == 2
    assert run(["bogus"], tmp_path)[0] == 2


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    import shutil
    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed")
    d = tmp_path_factory.mktemp("pcerts")
    return {"a": make_cert(d, "printer-a"), "b": make_cert(d, "printer-b")}


def setup_for(tmp_path):
    state = tmp_path / "boards"
    state.mkdir(mode=0o700)
    os.chmod(state, 0o700)
    p = state / "printer.json"
    p.write_text(json.dumps({"host": "127.0.0.1", "serial": SERIAL, "access_code": CODE}))
    os.chmod(p, 0o600)
    return state


def probe(tmp_path, broker, **kw):
    return run(["probe"], tmp_path, port=broker.port, allow_address=lambda ip: True,
               wait_s=kw.pop("wait_s", 6), settle_s=kw.pop("settle_s", 0.3), **kw)


@needs_openssl
def test_probe_data_flowing(tmp_path, certs, caplog):
    caplog.set_level(logging.DEBUG)
    setup_for(tmp_path)
    msgs = [publish_packet(TOPIC, json.dumps({"print": {"gcode_state": "RUNNING", "mc_percent": 42,
                                                         "mc_remaining_time": 75, "subtask_name": JOB,
                                                         "wifi_signal": "-40dBm"}}).encode())]
    with FakeBroker(*certs["a"], messages=msgs, hold_s=3) as broker:
        code, out = probe(tmp_path, broker)
        types = [t for t, _, _ in broker.packets()]
    assert code == 0
    assert out.strip().splitlines()[-1] == "data flowing (the printer's mode was not changed)"
    assert "state: printing" in out and "percent: 42" in out and "minutes left: 75" in out
    assert "gcode_state" in out and "mc_percent" in out and "wifi_signal" in out
    assert "certificate: pinned now" in out
    secrets_absent(out + "\n".join(r.getMessage() for r in caplog.records))
    assert "127.0.0.1" not in out
    assert set(types) <= {1, 4, 8, 12, 14} and 3 not in types
    assert (tmp_path / "boards" / "printer-cert.sha256").exists()
    assert not (tmp_path / "boards" / "printer-state.json").exists()  # probe writes no state


@needs_openssl
def test_probe_a_second_time_matches_the_pin(tmp_path, certs):
    setup_for(tmp_path)
    msgs = [publish_packet(TOPIC, json.dumps({"print": {"gcode_state": "IDLE"}}).encode())]
    with FakeBroker(*certs["a"], messages=msgs, hold_s=2) as broker:
        probe(tmp_path, broker)
    with FakeBroker(*certs["a"], messages=msgs, hold_s=2) as broker:
        code, out = probe(tmp_path, broker)
    assert code == 0 and "matches the pinned certificate" in out


@needs_openssl
def test_probe_silent_printer(tmp_path, certs):
    setup_for(tmp_path)
    with FakeBroker(*certs["a"], hold_s=3) as broker:
        start = time.monotonic()
        code, out = probe(tmp_path, broker, wait_s=1.2)
        assert time.monotonic() - start < 8
    assert code == 1
    lines = out.strip().splitlines()
    assert "no data received" in lines[-2] or "no data received" in lines[-1]
    assert "LAN Only" in out and "your decision" in out
    assert "data flowing" not in out
    secrets_absent(out)


@needs_openssl
def test_probe_refuses_a_changed_certificate_and_sends_nothing(tmp_path, certs):
    setup_for(tmp_path)
    with FakeBroker(*certs["a"], hold_s=1) as broker:
        probe(tmp_path, broker, wait_s=1)
    with FakeBroker(*certs["b"], hold_s=1) as other:
        code, out = probe(tmp_path, other, wait_s=1)
        assert bytes(other.received) == b""
    assert code == 1 and "certificate changed, not connecting" in out and "forget-cert" in out
    secrets_absent(out)


@needs_openssl
def test_probe_connection_refused_by_the_printer(tmp_path, certs):
    setup_for(tmp_path)
    with FakeBroker(*certs["a"], connack_code=5, hold_s=1) as broker:
        code, out = probe(tmp_path, broker, wait_s=2)
    assert code == 1 and "no data received" in out
    assert "the printer refused the connection (check the access code)" in out
    secrets_absent(out)


def test_probe_without_setup_or_with_loose_modes(tmp_path):
    code, out = run(["probe"], tmp_path)
    assert code == 1 and "snaphouse printer setup" in out
    state = setup_for(tmp_path)
    os.chmod(state / "printer.json", 0o644)
    code, out = run(["probe"], tmp_path)
    assert code == 1 and "file-mode" in out
    secrets_absent(out)


def test_probe_to_a_non_lan_address_never_connects(tmp_path):
    state = tmp_path / "boards"
    state.mkdir(mode=0o700)
    p = state / "printer.json"
    p.write_text(json.dumps({"host": "8.8.8.8", "serial": SERIAL, "access_code": CODE}))
    os.chmod(p, 0o600)
    code, out = run(["probe"], tmp_path, wait_s=1)
    assert code == 1 and "no data received" in out
    assert "8.8.8.8" not in out


def test_names_printed_by_probe_are_sanitized():
    assert printer.safe_field_names({"gcode_state", "bad name!", "x" * 100, "ok_1"}) == ["gcode_state", "ok_1"]


def test_main_catches_unexpected_errors_with_the_class_name_only(tmp_path):
    def boom(prompt=""):
        raise RuntimeError(f"secret {CODE}")

    code, out = run(["setup"], tmp_path, boom)
    assert code == 1 and "RuntimeError" in out and CODE not in out
