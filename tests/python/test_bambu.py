"""The Bambu printer reader: config modes, certificate pin, report merging, the state
machine, the urgent window, staleness and the reader thread against a fake broker.

Every value is invented. ``CANARY_CODE``, ``CANARY_SERIAL`` and ``CANARY_JOB`` stand
for the access code, serial and job name; none may appear in a log record, an
exception text, a status line or the published document.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mqtt_fakes import FakeBroker, make_cert, needs_openssl, publish_packet
from snaphouse import bambu, mqttmini

CANARY_CODE = "Cn4ry9Zq"
CANARY_SERIAL = "0AAAAAAAAAAAAAA"
CANARY_HOST = "192.0.2.77"
CANARY_JOB = "CANARY-JOB-NAME"
TOPIC = f"device/{CANARY_SERIAL}/report"
T0 = datetime(2026, 3, 8, 14, 0, 0, tzinfo=timezone.utc)


def mins(n: float) -> timedelta:
    return timedelta(minutes=n)


def rep(**fields) -> bytes:
    return json.dumps({"print": fields}).encode()


def write_config(state: Path, *, host=CANARY_HOST, serial=CANARY_SERIAL, code=CANARY_CODE,
                 file_mode=0o600, dir_mode=0o700) -> Path:
    state.mkdir(parents=True, exist_ok=True)
    os.chmod(state, dir_mode)
    path = state / "printer.json"
    path.write_text(json.dumps({"host": host, "serial": serial, "access_code": code}))
    os.chmod(path, file_mode)
    return path


# --------------------------------------------------------------------------- #
# Config: shape and modes
# --------------------------------------------------------------------------- #


def test_absent_config_is_none(tmp_path):
    (tmp_path / "s").mkdir(mode=0o700)
    assert bambu.load_config(tmp_path / "s") is None
    assert bambu.load_config(tmp_path / "missing") is None


def test_config_loads_and_repr_hides_secrets(tmp_path):
    write_config(tmp_path / "s")
    cfg = bambu.load_config(tmp_path / "s")
    assert (cfg.host, cfg.serial, cfg.access_code) == (CANARY_HOST, CANARY_SERIAL, CANARY_CODE)
    text = repr(cfg) + str(cfg)
    assert CANARY_CODE not in text and CANARY_SERIAL not in text and CANARY_HOST not in text
    assert cfg.topic == TOPIC


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666, 0o660])
def test_loose_file_mode_is_refused_without_content(tmp_path, mode):
    write_config(tmp_path / "s", file_mode=mode)
    with pytest.raises(bambu.ConfigError) as err:
        bambu.load_config(tmp_path / "s")
    assert err.value.code == "file-mode"
    assert CANARY_CODE not in str(err.value) and CANARY_SERIAL not in str(err.value)


@pytest.mark.parametrize("mode", [0o755, 0o750, 0o770, 0o705])
def test_loose_directory_mode_is_refused(tmp_path, mode):
    write_config(tmp_path / "s", dir_mode=mode)
    with pytest.raises(bambu.ConfigError) as err:
        bambu.load_config(tmp_path / "s")
    assert err.value.code == "dir-mode"


def test_owner_read_only_modes_are_accepted(tmp_path):
    write_config(tmp_path / "s", file_mode=0o400)
    assert bambu.load_config(tmp_path / "s") is not None


def test_symlinked_config_is_refused(tmp_path):
    state = tmp_path / "s"
    real = write_config(tmp_path / "other")
    state.mkdir(mode=0o700)
    (state / "printer.json").symlink_to(real)
    with pytest.raises(bambu.ConfigError):
        bambu.load_config(state)


@pytest.mark.parametrize("body", [
    "not json", "[]", "{}",
    json.dumps({"host": "a", "serial": "short", "access_code": "12345678"}),
    json.dumps({"host": CANARY_HOST, "serial": CANARY_SERIAL, "access_code": "1234567"}),
    json.dumps({"host": "https://x", "serial": CANARY_SERIAL, "access_code": "12345678"}),
    json.dumps({"host": "a/b", "serial": CANARY_SERIAL, "access_code": "12345678"}),
    json.dumps({"host": CANARY_HOST, "serial": 5, "access_code": "12345678"}),
])
def test_invalid_config_is_refused_with_a_fixed_code(tmp_path, body):
    state = tmp_path / "s"
    state.mkdir(mode=0o700)
    p = state / "printer.json"
    p.write_text(body)
    os.chmod(p, 0o600)
    with pytest.raises(bambu.ConfigError) as err:
        bambu.load_config(state)
    assert err.value.code in {"invalid", "unreadable"}
    assert CANARY_CODE not in str(err.value)


@pytest.mark.parametrize("host,ok", [
    ("192.0.2.5", True), ("printer.invalid", True), ("printer-1.local", True),
    ("https://192.0.2.5", False), ("192.0.2.5/x", False), ("a b", False), ("", False),
    ("user@host", False), ("a" * 300, False), ("host:8883", False), (5, False),
])
def test_host_shape(host, ok):
    assert bambu.valid_host(host) is ok


def test_serial_and_code_shapes():
    assert bambu.valid_serial("0AAAAAAAAAAAAAA") and bambu.valid_serial("A" * 10) and bambu.valid_serial("A" * 20)
    assert not bambu.valid_serial("A" * 9) and not bambu.valid_serial("A" * 21)
    assert not bambu.valid_serial("AAAAAAAAAA/") and not bambu.valid_serial(None)
    assert bambu.valid_code("12345678") and bambu.valid_code("abcDEF12")
    assert not bambu.valid_code("1234567") and not bambu.valid_code("123456789") and not bambu.valid_code("1234 678")


@pytest.mark.parametrize("ip,ok", [
    ("192.168.1.20", True), ("10.0.0.5", True), ("172.16.4.4", True), ("169.254.1.1", True),
    ("fd00::5", True), ("fe80::1", True), ("8.8.8.8", False), ("127.0.0.1", False),
    ("0.0.0.0", False), ("224.0.0.1", False), ("2606:4700::1", False), ("junk", False),
    # is_private is broader than "LAN": these must not pass.
    ("192.0.2.9", False), ("2002:808:808::1", False), ("::ffff:8.8.8.8", False),
    ("240.0.0.1", False), ("172.32.0.1", False), ("100.64.0.1", False), ("::1", False),
])
def test_only_lan_addresses_are_allowed(ip, ok):
    assert bambu.lan_address_ok(ip) is ok


# --------------------------------------------------------------------------- #
# Certificate pin
# --------------------------------------------------------------------------- #

FP_A = "a" * 64
FP_B = "b" * 64


def test_pin_first_use_stores_the_fingerprint_with_mode_0600(tmp_path):
    pin = bambu.CertPin(tmp_path / "printer-cert.sha256")
    assert pin.check(FP_A) == "pinned"
    path = tmp_path / "printer-cert.sha256"
    assert path.read_text().strip() == FP_A
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_pin_match_and_mismatch(tmp_path):
    pin = bambu.CertPin(tmp_path / "p")
    pin.check(FP_A)
    assert pin.check(FP_A) == "matched"
    with pytest.raises(bambu.PinMismatch) as err:
        pin.check(FP_B)
    text = str(err.value)
    assert text.startswith("printer certificate changed, not connecting")
    assert FP_B[:8] in text and FP_B[:9] not in text and FP_A[:9] not in text
    assert (tmp_path / "p").read_text().strip() == FP_A  # never overwritten


def test_pin_forget_allows_a_new_certificate(tmp_path):
    pin = bambu.CertPin(tmp_path / "p")
    pin.check(FP_A)
    assert pin.forget() is True
    assert pin.forget() is False
    assert pin.is_pinned() is False
    assert pin.check(FP_B) == "pinned"


def test_pin_file_that_is_not_a_fingerprint_is_not_trusted(tmp_path):
    (tmp_path / "p").write_text("garbage")
    with pytest.raises(bambu.PinMismatch):
        bambu.CertPin(tmp_path / "p").check(FP_A)


def test_pin_peek_does_not_store_and_store_does(tmp_path):
    pin = bambu.CertPin(tmp_path / "p")
    assert pin.peek(FP_A) == "new"
    assert not (tmp_path / "p").exists()
    pin.store(FP_A)
    assert pin.peek(FP_A) == "matched"
    with pytest.raises(bambu.PinMismatch):
        pin.peek(FP_B)


def test_a_symlinked_pin_is_not_followed(tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text(FP_B + "\n")
    link = tmp_path / "p"
    link.symlink_to(target)
    with pytest.raises(bambu.PinMismatch) as err:
        bambu.CertPin(link).peek(FP_A)
    assert "pinned unreadable" in str(err.value) and FP_B[:8] not in str(err.value)


def test_write_private_changes_owner_on_the_open_descriptor(tmp_path, monkeypatch):
    calls = []
    real = os.fchown
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)) or real(fd, os.getuid(), os.getgid()))

    def no_path_chown(*a, **k):
        raise AssertionError("os.chown by path must not be used on a file in a service-owned directory")

    monkeypatch.setattr(os, "chown", no_path_chown)
    bambu.write_private(tmp_path / "f", b"x", owner=(os.getuid(), os.getgid()))
    assert calls == [(os.getuid(), os.getgid())]
    assert stat.S_IMODE((tmp_path / "f").stat().st_mode) == 0o600
    bambu.write_private(tmp_path / "g", b"y")  # no owner: nothing changed
    assert len(calls) == 1


def test_cert_pin_with_an_owner_writes_through_the_descriptor(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)))
    monkeypatch.setattr(os, "chown", lambda *a, **k: (_ for _ in ()).throw(AssertionError("by path")))
    bambu.CertPin(tmp_path / "p", owner=lambda: (123, 456)).check(FP_A)
    assert calls == [(123, 456)]


def test_pin_rejects_a_malformed_fingerprint(tmp_path):
    with pytest.raises(mqttmini.MqttError):
        bambu.CertPin(tmp_path / "p").check("zz")


# --------------------------------------------------------------------------- #
# Report parsing and delta merge
# --------------------------------------------------------------------------- #


def view_after(*payloads, now=T0, store=None):
    st = bambu.PrinterState(store)
    for i, p in enumerate(payloads):
        st.merge(p if isinstance(p, bytes) else json.dumps(p).encode(), now)
    return st, st.view(now)


def test_nothing_known_means_no_data():
    st = bambu.PrinterState()
    assert st.view(T0) is None
    st.merge(rep(wifi_signal="-40dBm"), T0)  # alive, but no state yet
    assert st.view(T0) is None
    assert st.last_message == T0


def test_a_running_report_builds_the_view():
    st, v = view_after(rep(gcode_state="RUNNING", mc_percent=42, mc_remaining_time=75,
                           subtask_name=CANARY_JOB, print_error=0, layer_num=9))
    assert v == {"state": "printing", "percent": 42, "minutes_left": 75, "name": CANARY_JOB,
                 "finished_at": None, "failed_at": None, "online": True, "urgent": None}


DELTA_TABLE = [
    # (messages, expected subset of the view)
    ([rep(gcode_state="RUNNING")], {"state": "printing", "percent": None, "minutes_left": None, "name": None}),
    ([rep(gcode_state="RUNNING"), rep(mc_percent=10)], {"percent": 10}),
    ([rep(gcode_state="RUNNING", mc_percent=10), rep(mc_percent=11, mc_remaining_time=30)],
     {"percent": 11, "minutes_left": 30}),
    ([rep(gcode_state="RUNNING", mc_percent=10), rep(layer_num=3)], {"percent": 10}),
    ([rep(gcode_state="RUNNING", mc_percent=10), rep(mc_percent=250)], {"percent": 10}),
    ([rep(gcode_state="RUNNING", mc_percent=10), rep(mc_percent="55")], {"percent": 10}),
    ([rep(gcode_state="RUNNING", mc_percent=10), rep(mc_percent=True)], {"percent": 10}),
    ([rep(gcode_state="RUNNING", mc_percent=10), rep(mc_percent=-3)], {"percent": 10}),
    ([rep(gcode_state="RUNNING", mc_remaining_time=10), rep(mc_remaining_time=999999999)], {"minutes_left": 10}),
    ([rep(gcode_state="RUNNING"), rep(gcode_state="BOGUS")], {"state": "printing"}),
    ([rep(gcode_state="RUNNING"), rep(gcode_state=5)], {"state": "printing"}),
    ([rep(gcode_state="PAUSE", mc_percent=50)], {"state": "paused", "percent": 50}),
    ([rep(gcode_state="PREPARE")], {"state": "printing"}),
    ([rep(gcode_state="IDLE", mc_percent=100, mc_remaining_time=0)],
     {"state": "idle", "percent": None, "minutes_left": None, "name": None}),
    ([rep(gcode_state="RUNNING", subtask_name="a", gcode_file="/data/Metadata/plate_1.gcode")], {"name": "a"}),
    ([rep(gcode_state="RUNNING", gcode_file="/data/Metadata/Benchy.gcode.3mf")], {"name": "Benchy"}),
    ([rep(gcode_state="RUNNING", subtask_name="  Widget.3mf  ")], {"name": "Widget"}),
    ([rep(gcode_state="RUNNING", subtask_name="x" * 500)], {"name": "x" * bambu.NAME_MAX}),
    ([rep(gcode_state="RUNNING", subtask_name="a\x00b\nc")], {"name": "abc"}),
    ([rep(gcode_state="RUNNING", subtask_name="a"), rep(subtask_name="")], {"name": None}),
    ([json.dumps({"info": {"x": 1}, "print": {"gcode_state": "RUNNING"}}).encode()], {"state": "printing"}),
]


@pytest.mark.parametrize("messages,expected", DELTA_TABLE)
def test_delta_merge_table(messages, expected):
    _, v = view_after(*messages)
    assert v is not None
    for key, value in expected.items():
        assert v[key] == value, key


@pytest.mark.parametrize("payload", [b"", b"nope", b"[1]", b"5", b'"x"', b"{" * 5000, b"[" * 100000,
                                      b"\xff\xfe", b'{"print": 5}', b'{"print": []}'])
def test_junk_payloads_never_raise(payload):
    st = bambu.PrinterState()
    st.merge(payload, T0)
    assert st.view(T0) is None


def test_json_object_without_print_still_counts_as_a_message():
    st = bambu.PrinterState()
    assert st.merge(b'{"system": {"x": 1}}', T0) is True
    assert st.last_message == T0
    assert st.merge(b"nope", T0 + mins(1)) is False
    assert st.last_message == T0


def test_fields_seen_lists_names_only():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="IDLE", wifi_signal="x", mc_percent=0), T0)
    assert {"gcode_state", "wifi_signal", "mc_percent"} <= st.fields_seen


# --------------------------------------------------------------------------- #
# State machine
# --------------------------------------------------------------------------- #


def test_finished_stays_until_the_next_print_starts():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING", mc_percent=99, subtask_name=CANARY_JOB), T0)
    st.merge(rep(gcode_state="FINISH", mc_percent=100), T0 + mins(5))
    v = st.view(T0 + mins(6))
    assert v["state"] == "finished" and v["finished_at"] == "2026-03-08T14:05:00Z"
    assert v["name"] == CANARY_JOB and v["failed_at"] is None
    # many hours later, even if the printer reports IDLE, it still reads finished
    st.merge(rep(gcode_state="IDLE"), T0 + mins(30))
    v = st.view(T0 + mins(30))
    assert v["state"] == "finished" and v["finished_at"] == "2026-03-08T14:05:00Z"
    later = T0 + timedelta(hours=40)
    st.merge(rep(wifi_signal="x"), later)
    assert st.view(later)["state"] == "finished"
    # next print clears it and the old job's numbers
    st.merge(rep(gcode_state="PREPARE"), later + mins(1))
    v = st.view(later + mins(1))
    assert v["state"] == "printing" and v["finished_at"] is None
    assert v["percent"] is None and v["name"] is None


def test_failed_stays_until_the_next_print_starts():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING", mc_percent=30), T0)
    st.merge(rep(gcode_state="FAILED", print_error=83886094), T0 + mins(10))
    v = st.view(T0 + mins(11))
    assert v["state"] == "failed" and v["failed_at"] == "2026-03-08T14:10:00Z"
    st.merge(rep(gcode_state="IDLE"), T0 + mins(40))
    assert st.view(T0 + mins(40))["state"] == "failed"
    st.merge(rep(gcode_state="RUNNING"), T0 + mins(50))
    v = st.view(T0 + mins(50))
    assert v["state"] == "printing" and v["failed_at"] is None


def test_finish_repeated_does_not_move_the_time():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="FINISH"), T0)
    st.merge(rep(gcode_state="FINISH", mc_percent=100), T0 + mins(9))
    assert st.view(T0 + mins(9))["finished_at"] == "2026-03-08T14:00:00Z"


def test_pause_is_part_of_a_print_and_a_resume_keeps_numbers():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING", mc_percent=40, mc_remaining_time=60), T0)
    st.merge(rep(gcode_state="PAUSE"), T0 + mins(1))
    st.merge(rep(gcode_state="RUNNING"), T0 + mins(2))
    v = st.view(T0 + mins(2))
    assert v["percent"] == 40 and v["minutes_left"] == 60


def test_urgent_for_ten_minutes_after_failed_only():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING"), T0)
    assert st.view(T0)["urgent"] is None
    st.merge(rep(gcode_state="FAILED"), T0 + mins(1))
    assert st.view(T0 + mins(1))["urgent"] == "print_failed"
    assert st.view(T0 + mins(10, ))["urgent"] == "print_failed"
    assert st.view(T0 + mins(11, ))["urgent"] is None  # 10 minutes after the transition
    st.merge(rep(wifi_signal="x"), T0 + mins(12))
    assert st.view(T0 + mins(12))["urgent"] is None
    st.merge(rep(gcode_state="FAILED"), T0 + mins(13))  # repeat is not a new transition
    assert st.view(T0 + mins(13))["urgent"] is None


def test_urgent_on_a_nonzero_print_error_while_running_then_clears():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING", print_error=0), T0)
    st.merge(rep(print_error=50348045), T0 + mins(1))
    assert st.view(T0 + mins(2))["urgent"] == "print_failed"
    assert st.view(T0 + mins(12))["urgent"] is None
    st.merge(rep(print_error=0), T0 + mins(13))
    st.merge(rep(print_error=7), T0 + mins(14))
    assert st.view(T0 + mins(15))["urgent"] == "print_failed"


def test_a_print_error_while_idle_is_not_urgent():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="IDLE", print_error=5), T0)
    assert st.view(T0)["urgent"] is None


def test_an_idle_printer_with_a_live_link_stays_online_and_current():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="IDLE"), T0)
    for i in range(1, 60):  # an hour of heartbeats and no reports at all
        st.heartbeat(T0 + mins(i))
    v = st.view(T0 + mins(60))
    assert v["state"] == "idle" and v["online"] is True
    assert st.alive_at == T0 + mins(59)


def test_no_heartbeat_for_two_minutes_means_offline_but_keeps_the_last_value():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING", mc_percent=20), T0)
    assert st.view(T0 + mins(1.9))["online"] is True
    v = st.view(T0 + mins(2.1))
    assert v["online"] is False and v["state"] == "printing" and v["percent"] == 20


def test_a_dropped_link_reads_offline_after_a_short_grace():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="IDLE"), T0)
    st.set_connected(False)
    assert st.view(T0 + timedelta(seconds=20))["online"] is True  # a quick reconnect does not flap
    assert st.view(T0 + timedelta(seconds=40))["online"] is False
    st.set_connected(True)
    st.heartbeat(T0 + timedelta(seconds=45))
    assert st.view(T0 + timedelta(seconds=46))["online"] is True


def test_a_message_counts_as_a_heartbeat():
    st = bambu.PrinterState()
    st.merge(b'{"system": {"x": 1}}', T0)
    assert st.alive_at == T0


def test_fields_seen_is_capped():
    st = bambu.PrinterState()
    for i in range(10):
        st.merge(rep(**{f"f{i}_{j}": 1 for j in range(100)}), T0)
    assert len(st.fields_seen) <= bambu.FIELDS_SEEN_MAX


def test_cancel_code_is_named():
    assert bambu.PRINT_ERROR_CANCELLED == 50348044


def test_a_cancelled_print_is_failed_but_not_urgent():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING", mc_percent=30), T0)
    st.merge(rep(gcode_state="FAILED", print_error=bambu.PRINT_ERROR_CANCELLED), T0 + mins(1))
    v = st.view(T0 + mins(2))
    assert v["state"] == "failed" and v["urgent"] is None


def test_a_cancel_code_that_arrives_after_failed_clears_the_urgent_window():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING"), T0)
    st.merge(rep(gcode_state="FAILED"), T0 + mins(1))
    assert st.view(T0 + mins(1))["urgent"] == "print_failed"
    st.merge(rep(print_error=bambu.PRINT_ERROR_CANCELLED), T0 + mins(2))
    assert st.view(T0 + mins(2))["urgent"] is None


def test_the_cancel_code_while_printing_is_not_urgent():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING", print_error=bambu.PRINT_ERROR_CANCELLED), T0)
    assert st.view(T0)["urgent"] is None


def test_another_error_code_with_failed_is_urgent():
    st = bambu.PrinterState()
    st.merge(rep(gcode_state="RUNNING"), T0)
    st.merge(rep(gcode_state="FAILED", print_error=83886094), T0 + mins(1))
    assert st.view(T0 + mins(1))["urgent"] == "print_failed"


# --------------------------------------------------------------------------- #
# Persistence across a restart
# --------------------------------------------------------------------------- #


def test_finished_survives_a_restart_and_clears_on_the_next_print(tmp_path):
    store = bambu.StateStore(tmp_path / "printer-state.json")
    a = bambu.PrinterState(store)
    a.merge(rep(gcode_state="RUNNING", subtask_name=CANARY_JOB), T0)
    a.merge(rep(gcode_state="FINISH"), T0 + mins(5))
    assert stat.S_IMODE((tmp_path / "printer-state.json").stat().st_mode) == 0o600
    raw = (tmp_path / "printer-state.json").read_text()
    assert CANARY_JOB not in raw  # the job name is personal data and is not stored

    b = bambu.PrinterState(bambu.StateStore(tmp_path / "printer-state.json"))
    later = T0 + timedelta(hours=3)
    v = b.view(later)
    assert v["state"] == "finished" and v["finished_at"] == "2026-03-08T14:05:00Z"
    assert v["online"] is False and v["name"] is None
    b.merge(rep(gcode_state="FINISH", mc_percent=100), later)  # same print seen again
    assert b.view(later)["finished_at"] == "2026-03-08T14:05:00Z"
    b.merge(rep(gcode_state="RUNNING"), later + mins(1))
    assert b.view(later + mins(1))["state"] == "printing"
    c = bambu.PrinterState(bambu.StateStore(tmp_path / "printer-state.json"))
    assert c.view(later + mins(2)) is None  # cleared on disk too


def test_failed_and_its_urgent_window_survive_a_restart(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="FAILED"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    v = b.view(T0 + mins(3))
    assert v["state"] == "failed" and v["failed_at"] == "2026-03-08T14:00:00Z" and v["urgent"] == "print_failed"


def test_restart_when_idle_shows_idle_at_once(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="IDLE"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    v = b.view(T0 + mins(5))
    assert v["state"] == "idle" and v["online"] is False


def test_restart_mid_print_shows_printing_once_progress_arrives(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="RUNNING", mc_percent=40), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    assert b.view(T0 + mins(5)) is None  # not proven yet: the print may have ended while the hub was down
    b.merge(rep(wifi_signal="x"), T0 + mins(5))
    assert b.view(T0 + mins(5)) is None
    b.merge(rep(mc_percent=41, mc_remaining_time=90), T0 + mins(6))
    v = b.view(T0 + mins(6))
    assert v["state"] == "printing" and v["percent"] == 41 and v["minutes_left"] == 90


def test_restart_mid_pause_shows_paused_once_progress_arrives(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="PAUSE", mc_percent=40), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    b.merge(rep(mc_remaining_time=30), T0 + mins(6))
    assert b.view(T0 + mins(6))["state"] == "paused"


def test_a_restarted_state_follows_a_new_gcode_state(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="RUNNING"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    b.merge(rep(gcode_state="FINISH"), T0 + mins(9))
    v = b.view(T0 + mins(9))
    assert v["state"] == "finished" and v["finished_at"] == "2026-03-08T14:09:00Z"


def test_restart_when_idle_but_a_print_is_under_way_is_not_shown_as_idle(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="IDLE"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    b.merge(rep(mc_percent=37, mc_remaining_time=50), T0 + mins(1))
    assert b.view(T0 + mins(1)) is None  # a print began while down: unknown until gcode_state


@pytest.mark.parametrize("body", ["junk", "[]", json.dumps({"version": 9}),
                                  json.dumps({"version": 1, "sticky": "bogus"}),
                                  json.dumps({"version": 1, "sticky": "finished", "finished_at": "yesterday"})])
def test_a_bad_state_file_is_ignored(tmp_path, body):
    path = tmp_path / "printer-state.json"
    path.write_text(body)
    st = bambu.PrinterState(bambu.StateStore(path))
    assert st.view(T0) is None


def test_an_unwritable_state_file_never_breaks_merging(tmp_path):
    st = bambu.PrinterState(bambu.StateStore(tmp_path / "no" / "such" / "dir" / "state.json"))
    st.merge(rep(gcode_state="FINISH"), T0)
    assert st.view(T0)["state"] == "finished"


# --------------------------------------------------------------------------- #
# Reader thread against a fake broker
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    import shutil
    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed")
    d = tmp_path_factory.mktemp("rcerts")
    return {"a": make_cert(d, "printer-a"), "b": make_cert(d, "printer-b")}


def wait_for(fn, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    return fn()


def make_reader(tmp_path, port, **kw):
    state = tmp_path / "boards"
    write_config(state, host="127.0.0.1")
    return bambu.PrinterReader(state, port=port, allow_address=lambda ip: True, **kw)


@needs_openssl
def test_reader_builds_state_from_broker_messages_and_sends_only_allowed_packets(tmp_path, certs, caplog):
    caplog.set_level(logging.DEBUG)
    msgs = [publish_packet(TOPIC, rep(gcode_state="RUNNING", mc_percent=7, subtask_name=CANARY_JOB)),
            publish_packet(TOPIC, rep(mc_percent=8), qos=1, packet_id=2),
            publish_packet("device/OTHER/report", rep(gcode_state="FAILED"))]  # wrong topic: ignored
    with FakeBroker(*certs["a"], messages=msgs, hold_s=1.5) as broker:
        reader = make_reader(tmp_path, broker.port)
        reader.start()
        try:
            snap = wait_for(lambda: (s := reader.snapshot()) and s[1] and s[1]["percent"] == 8 and s)
            assert snap, "reader never saw the messages"
            as_of, data = snap
            assert data["state"] == "printing" and data["name"] == CANARY_JOB and data["online"] is True
            assert as_of is not None
        finally:
            reader.stop()
        time.sleep(0.2)
        types = [t for t, _, _ in broker.packets()]
    assert set(types) <= {1, 4, 8, 12, 14} and 3 not in types and types[:2] == [1, 8]
    assert 4 in types
    pin = tmp_path / "boards" / "printer-cert.sha256"
    assert pin.exists() and stat.S_IMODE(pin.stat().st_mode) == 0o600
    logs = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (CANARY_CODE, CANARY_SERIAL, CANARY_JOB, "127.0.0.1"):
        assert secret not in logs


@needs_openssl
def test_reader_keeps_an_idle_printer_online_and_current_through_heartbeats(tmp_path, certs):
    msgs = [publish_packet(TOPIC, rep(gcode_state="IDLE"))]
    with FakeBroker(*certs["a"], messages=msgs, hold_s=3.0) as broker:
        reader = make_reader(tmp_path, broker.port, ping_every=0.2)
        reader.start()
        try:
            first = wait_for(lambda: (s := reader.snapshot()) and s[1] and s)
            assert first and first[1]["state"] == "idle"
            time.sleep(1.0)  # nothing but pings from here on
            as_of, data = reader.snapshot()
            assert data["online"] is True and data["state"] == "idle"
            assert as_of > first[0]  # moved on by the heartbeats
        finally:
            reader.stop()


@needs_openssl
def test_a_first_connect_to_a_device_that_refuses_the_login_pins_nothing(tmp_path, certs):
    state = tmp_path / "boards"
    write_config(state, host="127.0.0.1")
    with FakeBroker(*certs["a"], connack_code=5, hold_s=0.5) as broker:
        pin = bambu.CertPin(state / "printer-cert.sha256")
        cfg = bambu.load_config(state)
        with pytest.raises(mqttmini.MqttError):
            bambu.open_session(cfg, pin, port=broker.port, allow_address=lambda ip: True)
    assert not (state / "printer-cert.sha256").exists()


@needs_openssl
def test_a_successful_first_connect_pins_after_the_subscription(tmp_path, certs):
    state = tmp_path / "boards"
    write_config(state, host="127.0.0.1")
    with FakeBroker(*certs["a"], hold_s=0.5) as broker:
        pin = bambu.CertPin(state / "printer-cert.sha256")
        session, result = bambu.open_session(bambu.load_config(state), pin, port=broker.port,
                                             allow_address=lambda ip: True)
        session.close()
    assert result == "pinned" and (state / "printer-cert.sha256").exists()


@needs_openssl
def test_reader_refuses_a_changed_certificate_before_sending_the_access_code(tmp_path, certs, caplog):
    caplog.set_level(logging.DEBUG)
    state = tmp_path / "boards"
    write_config(state, host="127.0.0.1")
    with FakeBroker(*certs["a"], hold_s=0.5) as first:
        reader = bambu.PrinterReader(state, port=first.port, allow_address=lambda ip: True)
        reader.start()
        assert wait_for(lambda: reader.status == "connected")
        reader.stop()
    assert (state / "printer-cert.sha256").exists()
    with FakeBroker(*certs["b"], hold_s=0.5) as second:
        reader = bambu.PrinterReader(state, port=second.port, allow_address=lambda ip: True)
        reader.start()
        assert wait_for(lambda: reader.status == "pin")
        reader.stop()
        assert bytes(second.received) == b""  # nothing, CONNECT included, was ever sent
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "printer certificate changed, not connecting" in logs
    assert CANARY_CODE not in logs and CANARY_SERIAL not in logs
    # after forget-cert the new certificate is accepted
    bambu.CertPin(state / "printer-cert.sha256").forget()
    with FakeBroker(*certs["b"], hold_s=0.5) as third:
        reader = bambu.PrinterReader(state, port=third.port, allow_address=lambda ip: True)
        reader.start()
        assert wait_for(lambda: reader.status == "connected")
        reader.stop()


@needs_openssl
def test_reader_with_loose_modes_never_connects(tmp_path, certs, caplog):
    caplog.set_level(logging.DEBUG)
    state = tmp_path / "boards"
    write_config(state, host="127.0.0.1", file_mode=0o644)
    with FakeBroker(*certs["a"]) as broker:
        reader = bambu.PrinterReader(state, port=broker.port, allow_address=lambda ip: True)
        reader.start()
        assert wait_for(lambda: reader.status == "config")
        reader.stop()
        assert broker.connections == 0
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "file-mode" in logs and CANARY_CODE not in logs


@needs_openssl
def test_reader_survives_garbage_from_the_broker_and_retries(tmp_path, certs):
    with FakeBroker(*certs["a"], garbage_after_suback=b"\xf0\x00", hold_s=0.3) as broker:
        reader = make_reader(tmp_path, broker.port, backoff=mqttmini.Backoff(rng=lambda: 0.0), sleep_scale=0.01)
        reader.start()
        assert wait_for(lambda: broker.connections >= 2, 10)
        reader.stop()


def test_reader_refuses_a_non_lan_address_without_connecting(tmp_path):
    state = tmp_path / "boards"
    write_config(state, host="8.8.8.8")
    reader = bambu.PrinterReader(state)  # default address filter
    assert reader.run_session() is False
    assert reader.status == "retrying"


def test_reader_without_a_config_reports_unconfigured(tmp_path):
    (tmp_path / "boards").mkdir(mode=0o700)
    reader = bambu.PrinterReader(tmp_path / "boards")
    assert reader.run_session() is False
    assert reader.status == "unconfigured"
    assert reader.snapshot() is None or reader.snapshot()[1] is None


# --------------------------------------------------------------------------- #
# round 2: refused login, seeded states, FIFOs, restart overlap
# --------------------------------------------------------------------------- #


@needs_openssl
def test_a_refused_login_is_never_a_heartbeat_and_says_to_check_the_access_code(tmp_path, certs, caplog):
    caplog.set_level(logging.DEBUG)
    state = tmp_path / "boards"
    write_config(state, host="127.0.0.1")
    with FakeBroker(*certs["a"], connack_code=5, hold_s=0.5) as broker:
        reader = bambu.PrinterReader(state, port=broker.port, allow_address=lambda ip: True)
        assert reader.run_session() is False
    as_of, data = reader.snapshot()
    assert as_of is None and data is None
    assert reader._state.alive_at is None
    assert reader._state.view(T0) is None
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "the printer refused the connection (check the access code)" in logs
    assert CANARY_CODE not in logs and CANARY_SERIAL not in logs


@needs_openssl
def test_a_refused_login_after_a_good_session_does_not_refresh_liveness(tmp_path, certs):
    state = tmp_path / "boards"
    write_config(state, host="127.0.0.1")
    reader = bambu.PrinterReader(state, port=1, allow_address=lambda ip: True)
    reader._state.merge(rep(gcode_state="IDLE"), T0)
    reader._state.set_connected(False)
    with FakeBroker(*certs["a"], connack_code=4, hold_s=0.5) as broker:
        reader._port = broker.port
        reader.run_session()
    assert reader._state.alive_at == T0  # unchanged by the refused CONNACK
    assert reader._state.view(T0 + timedelta(minutes=10))["online"] is False


def test_a_seeded_running_state_ignores_a_stray_finished_looking_delta(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="RUNNING", mc_percent=40), T0)
    for delta in (rep(mc_percent=100), rep(mc_remaining_time=0), rep(mc_percent=100, mc_remaining_time=0)):
        b = bambu.PrinterState(bambu.StateStore(path))
        b.merge(delta, T0 + mins(5))
        assert b.view(T0 + mins(5)) is None, delta
    c = bambu.PrinterState(bambu.StateStore(path))
    c.merge(rep(mc_percent=55), T0 + mins(5))
    assert c.view(T0 + mins(5))["state"] == "printing"


def test_a_seeded_finished_yields_to_a_print_that_started_while_the_hub_was_down(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="FINISH"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    assert b.view(T0 + mins(5))["state"] == "finished"
    b.merge(rep(mc_percent=100, mc_remaining_time=0), T0 + mins(5))  # a settling report, not a print
    assert b.view(T0 + mins(5))["state"] == "finished"
    b.merge(rep(mc_percent=12, mc_remaining_time=95), T0 + mins(6))
    v = b.view(T0 + mins(6))
    assert v["state"] == "printing" and v["percent"] == 12 and v["finished_at"] is None


def test_a_seeded_failed_yields_to_a_new_print_too(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="FAILED"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    b.merge(rep(mc_remaining_time=40), T0 + mins(6))
    assert b.view(T0 + mins(6))["state"] == "printing"


def test_a_seeded_idle_older_than_a_day_is_unknown_until_a_report(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="IDLE"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    assert b.view(T0 + mins(30))["state"] == "idle"
    c = bambu.PrinterState(bambu.StateStore(path))
    assert c.view(T0 + timedelta(hours=25)) is None
    c.merge(rep(gcode_state="IDLE"), T0 + timedelta(hours=25))
    assert c.view(T0 + timedelta(hours=25))["state"] == "idle"


def test_heartbeats_keep_the_saved_time_fresh_so_a_nightly_reboot_still_trusts_idle(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="IDLE"), T0)
    for i in range(1, 40):
        a.heartbeat(T0 + timedelta(hours=i))  # a printer idle for 39 hours
    b = bambu.PrinterState(bambu.StateStore(path))
    assert b.view(T0 + timedelta(hours=39, minutes=20))["state"] == "idle"


def test_a_finished_state_is_kept_however_old(tmp_path):
    path = tmp_path / "printer-state.json"
    a = bambu.PrinterState(bambu.StateStore(path))
    a.merge(rep(gcode_state="FINISH"), T0)
    b = bambu.PrinterState(bambu.StateStore(path))
    assert b.view(T0 + timedelta(days=9))["state"] == "finished"


def run_bounded(fn, seconds=5.0):
    """Run fn in a thread; fail the test rather than hang when it blocks."""
    import threading
    result = {}

    def work():
        try:
            result["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), "blocked (a FIFO was opened for reading without O_NONBLOCK)"
    if "error" in result:
        raise result["error"]
    return result.get("value")


def test_a_fifo_for_printer_json_is_refused_without_hanging(tmp_path):
    state = tmp_path / "s"
    state.mkdir(mode=0o700)
    os.mkfifo(state / "printer.json", 0o600)
    with pytest.raises(bambu.ConfigError) as err:
        run_bounded(lambda: bambu.load_config(state))
    assert err.value.code == "unreadable"


def test_a_fifo_for_the_pin_is_refused_without_hanging(tmp_path):
    os.mkfifo(tmp_path / "p", 0o600)
    with pytest.raises(bambu.PinMismatch) as err:
        run_bounded(lambda: bambu.CertPin(tmp_path / "p").peek(FP_A))
    assert "unreadable" in str(err.value)


def test_a_directory_for_printer_json_is_refused(tmp_path):
    state = tmp_path / "s"
    state.mkdir(mode=0o700)
    (state / "printer.json").mkdir(mode=0o700)
    with pytest.raises(bambu.ConfigError):
        bambu.load_config(state)


def test_reader_reports_whether_its_thread_is_still_running(tmp_path):
    (tmp_path / "boards").mkdir(mode=0o700)
    reader = bambu.PrinterReader(tmp_path / "boards", sleep_scale=0.01)
    assert reader.alive() is False
    reader.start()
    assert reader.alive() is True
    reader.stop()
    assert reader.alive() is False
