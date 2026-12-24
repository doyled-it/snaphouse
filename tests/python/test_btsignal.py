"""The Bluetooth signal logger (lib/snaphouse/btsignal.py).

While a phone is connected to the hub's receive adapter it samples the link every
5 s with `btmgmt conn-info` and logs one journal line per sample, then one summary
line when the phone goes away. Output formats are those of BlueZ 5.66 (Debian 12; Debian 13's 5.82 is expected to match).
Everything runs against fake command runners and a hand-stepped clock. All
addresses here are made up (the 00:11:22 and 66:77:88 ranges).
"""

from __future__ import annotations

import pytest

from snaphouse import btsignal as bs

PHONE = "66:77:88:99:AA:BB"
OTHER = "66:77:88:99:AA:CC"

CONN_INFO = (
    f"Connection Information for {PHONE} (BR/EDR)\n"
    "\tRSSI -62\tTX power 4\tmaximum TX power 12\n"
)


def test_parse_connected_reads_address_and_alias():
    text = f"Device {PHONE} Pixel Test\nDevice {OTHER} {OTHER.replace(':', '-')}\n"
    assert bs.parse_connected(text) == [
        (PHONE, "Pixel Test"),
        (OTHER, OTHER.replace(":", "-")),
    ]


def test_parse_connected_ignores_prompts_colour_and_noise():
    text = (
        "\x1b[0;94m[bluetooth]\x1b[0m# Device 66:77:88:99:AA:BB Pixel\n"
        "Controller 00:11:22:33:44:55 not available\n"
        "garbage\n"
    )
    assert bs.parse_connected(text) == [(PHONE, "Pixel")]


def test_parse_conn_info_reads_rssi_and_tx_power():
    assert bs.parse_conn_info(CONN_INFO) == bs.Reading(rssi=-62, tx_power=4, max_tx_power=12)


def test_parse_conn_info_keeps_unavailable_tx_power():
    # The kernel reports 127 for a value it does not know.
    text = "Connection Information for X (BR/EDR)\n\tRSSI -70\tTX power 127\tmaximum TX power 127\n"
    assert bs.parse_conn_info(text) == bs.Reading(rssi=-70, tx_power=None, max_tx_power=None)


def test_parse_conn_info_rssi_127_is_unknown():
    text = "Connection Information for X (BR/EDR)\n\tRSSI 127\tTX power 4\tmaximum TX power 12\n"
    assert bs.parse_conn_info(text).rssi is None


@pytest.mark.parametrize(
    "text",
    ["", "Get Conn Info for X (BR/EDR) failed. status 0x02 (Not Connected)\n", "nonsense"],
)
def test_parse_conn_info_failure_is_none(text):
    assert bs.parse_conn_info(text) is None


def test_summary_counts_min_median_max():
    s = bs.Session("Pixel")
    for r in (-60, -80, -70, -50):
        s.add(bs.Reading(rssi=r, tx_power=0, max_tx_power=0))
    assert s.summary() == (4, -80, -65.0, -50)


def test_summary_odd_count_median_is_middle_value():
    s = bs.Session("Pixel")
    for r in (-60, -80, -70):
        s.add(bs.Reading(rssi=r, tx_power=None, max_tx_power=None))
    assert s.summary() == (3, -80, -70, -60)


def test_summary_without_samples_is_none():
    s = bs.Session("Pixel")
    s.add(bs.Reading(rssi=None, tx_power=None, max_tx_power=None))
    assert s.summary() is None


def test_sample_line_has_alias_rssi_and_tx_power():
    line = bs.sample_line("Pixel Test", bs.Reading(-62, 4, 12))
    assert line == 'bt-signal: sample device="Pixel Test" rssi=-62 tx_power=4 max_tx_power=12'


def test_sample_line_marks_missing_values():
    assert bs.sample_line("P", bs.Reading(None, None, None)) == (
        'bt-signal: sample device="P" rssi=unknown tx_power=unknown max_tx_power=unknown'
    )
    assert bs.sample_line("P", None) == 'bt-signal: sample device="P" rssi=unavailable'


def test_summary_line():
    assert bs.summary_line("P", (4, -80, -65.0, -50)) == (
        'bt-signal: end device="P" samples=4 rssi_min=-80 rssi_median=-65 rssi_max=-50'
    )
    assert bs.summary_line("P", (3, -80, -70, -60)).endswith("rssi_median=-70 rssi_max=-60")
    assert bs.summary_line("P", None) == 'bt-signal: end device="P" samples=0'


def test_alias_with_quote_or_control_chars_is_escaped():
    line = bs.sample_line('A"B\nC', None)
    assert "\n" not in line and '"B' not in line.replace('\\"', "")


class Rig:
    """A fake world: which devices are connected, what each reads, a clock."""

    def __init__(self):
        self.connected: list[tuple[str, str]] = []
        self.rssi: dict[str, int] = {}
        self.calls: list[tuple] = []
        self.logs: list[str] = []
        self.now = 0.0

    def list_connected(self):
        self.calls.append(("list",))
        return list(self.connected)

    def conn_info(self, addr):
        self.calls.append(("info", addr))
        if addr not in self.rssi:
            return None
        return bs.Reading(self.rssi[addr], 4, 12)

    def monitor(self):
        return bs.Monitor(self.list_connected, self.conn_info, self.logs.append)


def test_idle_does_not_sample_and_waits_ten_seconds():
    rig = Rig()
    wait = rig.monitor().tick()
    assert rig.calls == [("list",)]
    assert rig.logs == []
    assert wait == bs.IDLE_POLL_S == 10


def test_connected_device_is_sampled_every_five_seconds():
    rig = Rig()
    rig.connected = [(PHONE, "Pixel")]
    rig.rssi = {PHONE: -62}
    m = rig.monitor()
    assert m.tick() == bs.SAMPLE_S == 5
    assert rig.logs[0].startswith('bt-signal: start device="Pixel"')
    assert rig.logs[1] == 'bt-signal: sample device="Pixel" rssi=-62 tx_power=4 max_tx_power=12'
    assert ("info", PHONE) in rig.calls


def test_log_lines_never_carry_the_address():
    rig = Rig()
    rig.connected = [(PHONE, "Pixel")]
    rig.rssi = {PHONE: -62}
    m = rig.monitor()
    m.tick()
    rig.connected = []
    m.tick()
    assert PHONE not in "\n".join(rig.logs)
    assert "66:77:88" not in "\n".join(rig.logs)


def test_disconnect_logs_one_summary_and_returns_to_idle_poll():
    rig = Rig()
    rig.connected = [(PHONE, "Pixel")]
    m = rig.monitor()
    for rssi in (-60, -80, -70):
        rig.rssi = {PHONE: rssi}
        m.tick()
    rig.connected = []
    wait = m.tick()
    assert wait == bs.IDLE_POLL_S
    assert rig.logs[-1] == (
        'bt-signal: end device="Pixel" samples=3 rssi_min=-80 rssi_median=-70 rssi_max=-60'
    )
    assert sum("bt-signal: end" in line for line in rig.logs) == 1
    rig.logs.clear()
    m.tick()
    assert rig.logs == []


def test_failed_read_logs_unavailable_and_is_not_counted():
    rig = Rig()
    rig.connected = [(PHONE, "Pixel")]
    m = rig.monitor()
    m.tick()
    assert 'rssi=unavailable' in rig.logs[-1]
    rig.connected = []
    m.tick()
    assert rig.logs[-1] == 'bt-signal: end device="Pixel" samples=0'


def test_two_devices_get_separate_sessions():
    rig = Rig()
    rig.connected = [(PHONE, "A"), (OTHER, "B")]
    rig.rssi = {PHONE: -60, OTHER: -90}
    m = rig.monitor()
    m.tick()
    rig.connected = [(OTHER, "B")]
    m.tick()
    ends = [line for line in rig.logs if "bt-signal: end" in line]
    assert ends == ['bt-signal: end device="A" samples=1 rssi_min=-60 rssi_median=-60 rssi_max=-60']


def test_list_failure_keeps_sessions_open():
    rig = Rig()
    rig.connected = [(PHONE, "Pixel")]
    rig.rssi = {PHONE: -60}
    m = rig.monitor()
    m.tick()

    def boom():
        raise OSError("bluetoothctl missing")

    m = bs.Monitor(boom, rig.conn_info, rig.logs.append, sessions=m.sessions)
    assert m.tick() == bs.IDLE_POLL_S
    assert not any("bt-signal: end" in line for line in rig.logs)


def test_default_runners_build_the_right_commands():
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw))

        class P:
            stdout = f"Device {PHONE} Pixel\n"
            returncode = 0

        return P()

    lister = bs.make_lister("00:11:22:33:44:55", run=run)
    assert lister() == [(PHONE, "Pixel")]
    argv, kw = seen[0]
    assert argv == ["bluetoothctl"]
    assert kw["input"] == "select 00:11:22:33:44:55\ndevices Connected\n"
    assert kw["timeout"] > 0

    reader = bs.make_reader("hci1", run=run)
    reader(PHONE)
    assert seen[1][0] == ["btmgmt", "--index", "1", "conn-info", PHONE]


def test_reader_without_index_uses_btmgmt_default():
    seen = []

    def run(argv, **kw):
        seen.append(argv)

        class P:
            stdout = CONN_INFO
            returncode = 0

        return P()

    assert bs.make_reader(None, run=run)(PHONE) == bs.Reading(-62, 4, 12)
    assert seen == [["btmgmt", "conn-info", PHONE]]


def test_hci_index_rejects_odd_names():
    assert bs.hci_index("hci0") == "0"
    assert bs.hci_index("hci12") == "12"
    with pytest.raises(ValueError):
        bs.hci_index("eth0")


# --- role wiring -----------------------------------------------------------

from pathlib import Path  # noqa: E402

import yaml  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
UNIT = (REPO / "roles/hub_input/templates/snaphouse-bt-signal.service.j2").read_text()
TASKS = yaml.safe_load((REPO / "roles/hub_input/tasks/main.yml").read_text())
HANDLERS = yaml.safe_load((REPO / "roles/hub_input/handlers/main.yml").read_text())


def test_unit_is_read_only_and_runs_the_module():
    assert "ExecStart=/opt/snaphouse/.venv/bin/python -m snaphouse.btsignal" in UNIT
    assert "ProtectSystem=strict" in UNIT
    assert "ReadWritePaths" not in UNIT
    assert "NoNewPrivileges=yes" in UNIT
    assert "SyslogIdentifier=snaphouse-bt-signal" in UNIT


def test_unit_does_not_touch_the_audio_path():
    assert "bluealsa" not in UNIT.replace("# ", "")  # no ordering or binding on audio
    assert "snapserver" not in "\n".join(
        line for line in UNIT.splitlines() if not line.startswith("#")
    )


def test_role_installs_enables_and_restarts_the_logger():
    names = [t.get("name", "") for t in TASKS]
    assert "Install the Bluetooth signal logger unit" in names
    assert "Enable and start the Bluetooth signal logger" in names
    enable = TASKS[names.index("Enable and start the Bluetooth signal logger")]
    assert enable["when"] == "common_systemd_init"
    handler = [h for h in HANDLERS if h["name"] == "Restart the Bluetooth signal logger"]
    assert handler and handler[0]["when"] == "common_systemd_init"


def test_verify_check_requires_the_logger():
    text = (REPO / "roles/hub_input/files/verify.d/hub_input.sh").read_text()
    assert "systemctl is-active --quiet snaphouse-bt-signal.service" in text
