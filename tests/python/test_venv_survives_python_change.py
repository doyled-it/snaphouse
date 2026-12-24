"""The on-device venv must rebuild itself when the system python changes.

The venv is built with UV_PYTHON_PREFERENCE=only-system, so bin/python is a
symlink to /usr/bin/python3 and its site-packages are for that minor version. A
Debian upgrade (the hub's bookworm to trixie move takes python 3.11 to 3.13)
leaves the old site-packages unreadable. Checked in debian:bookworm upgraded in
place to trixie with uv 0.13.7: before the next sync `import ruamel.yaml` fails
(ModuleNotFoundError); a plain `uv sync --frozen --no-dev --extra hub` then
rewrites pyvenv.cfg (version_info 3.13.5), reinstalls every package and the
import works. So the role needs no explicit rebuild step, but it does depend on
uv being allowed to do that. These checks keep it that way and keep any unit or
script from hardcoding an interpreter minor version.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SELFUPDATE_TASKS = REPO / "roles/selfupdate/tasks/main.yml"


def _sync_task() -> dict:
    for task in yaml.safe_load(SELFUPDATE_TASKS.read_text()):
        if task.get("name") == "Sync the on-device Python venv":
            return task
    raise AssertionError("the venv sync task was not found in roles/selfupdate")


def test_sync_lets_uv_rebuild_a_venv_for_a_new_system_python():
    task = _sync_task()
    cmd = task["ansible.builtin.command"]["cmd"]
    assert cmd.startswith("uv sync "), cmd
    # Any of these would stop uv from noticing and replacing a stale interpreter.
    for forbidden in ("--no-sync", "--frozen-python", "--python ", "--python=", "--inexact"):
        assert forbidden not in cmd, f"{forbidden} would stop the venv healing after an OS upgrade"
    env = task["environment"]
    assert env["UV_PYTHON_PREFERENCE"] == "only-system"
    assert "UV_PYTHON" not in env, "pinning an interpreter would break on a python change"


def test_no_role_or_lib_file_hardcodes_a_python_minor_version():
    pattern = re.compile(r"python3\.\d+|dist-packages|/usr/lib/python3|lib/python3")
    hits = []
    for base in ("roles", "lib", "bin", "bootstrap.sh", "site.yml"):
        root = REPO / base
        files = [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()]
        for path in files:
            if path.suffix in {".png", ".jpg", ".woff2", ".pyc"}:
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{path.relative_to(REPO)}:{number}: {line.strip()[:80]}")
    assert not hits, "interpreter minor version hardcoded:\n" + "\n".join(hits)
