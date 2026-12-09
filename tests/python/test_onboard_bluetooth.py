"""Issue: the office Pi turns off its onboard Bluetooth to free its Wi-Fi radio.

The office Pi 3 plays audio over 2.4 GHz Wi-Fi, and its onboard Wi-Fi and
Bluetooth share one radio and antenna. Nothing in the office uses Bluetooth, so
host `office` sets onboard_bluetooth: false. The common role then keeps
`dtoverlay=disable-bt` in a managed block in /boot/firmware/config.txt and
disables hciuart.service. These tests pin that intent in config, without an
Ansible apply or a Pi.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]

COMMON_TASKS = REPO / "roles/common/tasks/main.yml"
HOSTS_FILE = REPO / "vars/hosts.yml"

MARKER = "# {mark} snaphouse onboard bluetooth"
BARE_LINE_REGEXP = "^dtoverlay=disable-bt$"
CONFIG_TXT = "/boot/firmware/config.txt"


def _hosts() -> dict:
    return yaml.safe_load(HOSTS_FILE.read_text())["snaphouse_hosts"]


def _common_tasks() -> list[dict]:
    return yaml.safe_load(COMMON_TASKS.read_text())


def _module(task: dict) -> tuple[str, dict] | None:
    for key, value in task.items():
        if key.startswith("ansible.builtin."):
            return key, value
    return None


def _find(module_name: str, predicate) -> list[tuple[int, dict]]:
    found = []
    for index, task in enumerate(_common_tasks()):
        module = _module(task)
        if module and module[0] == module_name and predicate(module[1]):
            found.append((index, task))
    return found


def test_office_turns_onboard_bluetooth_off():
    assert _hosts()["office"]["onboard_bluetooth"] is False


def test_no_other_host_turns_onboard_bluetooth_off():
    for name, spec in _hosts().items():
        if name == "office":
            continue
        assert spec.get("onboard_bluetooth", True) is not False, (
            f"{name} must keep onboard Bluetooth (only office sets it false)"
        )


def test_onboard_bluetooth_flag_is_a_bool_wherever_it_is_set():
    for name, spec in _hosts().items():
        if "onboard_bluetooth" in spec:
            assert isinstance(spec["onboard_bluetooth"], bool), name


def test_bare_hand_added_line_is_removed_from_config_txt():
    matches = _find(
        "ansible.builtin.lineinfile",
        lambda args: args.get("path") == CONFIG_TXT
        and args.get("regexp") == BARE_LINE_REGEXP
        and args.get("state") == "absent",
    )
    assert matches, "no lineinfile task removes the bare dtoverlay=disable-bt line"
    for _, task in matches:
        assert "onboard_bluetooth" in str(task.get("when", ""))
        assert "hardware" in task.get("tags", [])


def test_disable_bt_overlay_is_in_a_managed_block_under_all():
    matches = _find(
        "ansible.builtin.blockinfile",
        lambda args: args.get("path") == CONFIG_TXT and args.get("marker") == MARKER,
    )
    assert len(matches) == 1, "expected one blockinfile with the onboard bluetooth marker"
    _, task = matches[0]
    args = task["ansible.builtin.blockinfile"]
    lines = [line.strip() for line in args["block"].splitlines() if line.strip()]
    assert lines == ["[all]", "dtoverlay=disable-bt"]
    assert "onboard_bluetooth" in str(task.get("when", ""))
    assert "hardware" in task.get("tags", [])


def test_bare_line_removal_runs_before_the_managed_block():
    removals = _find(
        "ansible.builtin.lineinfile",
        lambda args: args.get("path") == CONFIG_TXT
        and args.get("regexp") == BARE_LINE_REGEXP,
    )
    blocks = _find(
        "ansible.builtin.blockinfile",
        lambda args: args.get("path") == CONFIG_TXT and args.get("marker") == MARKER,
    )
    assert removals and blocks
    assert max(index for index, _ in removals) < min(index for index, _ in blocks)


def test_hciuart_is_disabled_and_stopped_and_tolerates_a_missing_unit():
    matches = _find(
        "ansible.builtin.systemd",
        lambda args: args.get("name") == "hciuart.service",
    )
    assert matches, "no systemd task manages hciuart.service"
    _, task = matches[0]
    args = task["ansible.builtin.systemd"]
    assert args["enabled"] is False
    assert args["state"] == "stopped"
    assert "onboard_bluetooth" in str(task.get("when", ""))
    assert "hardware" in task.get("tags", [])
    # A host without the unit must not fail the apply: the task is gated on a
    # stat of the unit file.
    unit_stats = _find(
        "ansible.builtin.stat",
        lambda args: args.get("path") == "/lib/systemd/system/hciuart.service",
    )
    assert unit_stats, "no stat checks for the hciuart.service unit file"
    unit_stat = unit_stats[0][1]["register"]
    assert f"{unit_stat}.stat.exists" in str(task.get("when", ""))


def test_pi_boot_config_tasks_are_gated_on_the_file_existing():
    # The stat task reads the Pi boot file; the edits run only where it exists,
    # so a machine without /boot/firmware (the hub) never touches it.
    stats = _find(
        "ansible.builtin.stat",
        lambda args: args.get("path") == CONFIG_TXT,
    )
    assert stats, "no stat task checks for /boot/firmware/config.txt"
    stat_name = stats[0][1]["register"]
    edits = _find(
        "ansible.builtin.lineinfile",
        lambda args: args.get("path") == CONFIG_TXT,
    ) + _find(
        "ansible.builtin.blockinfile",
        lambda args: args.get("path") == CONFIG_TXT,
    )
    assert edits
    for _, task in edits:
        assert f"{stat_name}.stat.exists" in str(task.get("when", ""))


def test_onboard_bluetooth_defaults_to_on_in_the_role():
    # Every host other than office keeps Bluetooth, so the role must read an
    # unset flag as true (default(true)), not as a skipped step or false.
    matches = _find(
        "ansible.builtin.systemd",
        lambda args: args.get("name") == "hciuart.service",
    )
    assert matches
    for _, task in matches:
        assert "onboard_bluetooth | default(true)" in str(task.get("when", ""))
