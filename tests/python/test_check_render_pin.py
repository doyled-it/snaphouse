"""tools/check-render-pin.py tells whether the pinned nightstand renderer is behind main.

No network here: the fetcher that clones nightstand and computes its render
revision is injected.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "tools" / "check-render-pin.py"

SHA = "6d8ad9ffa78b9ba68eb56a2c49275c203869f13b"
LOCK = f"""\
version = 1

[[package]]
name = "pillow"
version = "11.0.0"
source = {{ registry = "https://pypi.org/simple" }}

[[package]]
name = "nightstand"
version = "0.1.0"
source = {{ git = "https://github.com/doyled-it/nightstand?rev={SHA}#{SHA}" }}
"""


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("check_render_pin", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pinned_sha_reads_the_lock(tool):
    assert tool.pinned_sha(LOCK) == SHA


def test_pinned_sha_without_nightstand_raises(tool):
    with pytest.raises(tool.PinError):
        tool.pinned_sha('version = 1\n\n[[package]]\nname = "pillow"\nversion = "1"\n')


def test_compare_equal_is_zero(tool):
    assert tool.compare("abc", "abc") == 0


def test_compare_different_is_one(tool):
    assert tool.compare("abc", "def") == 1


def _lock_file(tmp_path):
    path = tmp_path / "uv.lock"
    path.write_text(LOCK)
    return path


def test_main_passes_when_revisions_match(tool, tmp_path):
    calls = []

    def fetcher(ref):
        calls.append(ref)
        return "same"

    assert tool.main(["--lock", str(_lock_file(tmp_path))], fetcher=fetcher) == 0
    assert calls == [SHA, "main"]


def test_main_reports_behind(tool, tmp_path):
    revs = {SHA: "old", "main": "new"}
    assert tool.main(["--lock", str(_lock_file(tmp_path))], fetcher=revs.__getitem__) == 1


def test_main_cannot_tell_on_fetch_failure(tool, tmp_path):
    def fetcher(ref):
        raise tool.FetchError("offline")

    assert tool.main(["--lock", str(_lock_file(tmp_path))], fetcher=fetcher) == 2


def test_main_cannot_tell_on_missing_lock_entry(tool, tmp_path):
    path = tmp_path / "uv.lock"
    path.write_text("version = 1\n")
    assert tool.main(["--lock", str(path)], fetcher=lambda ref: "x") == 2


def test_main_cannot_tell_on_unreadable_lock(tool, tmp_path):
    assert tool.main(["--lock", str(tmp_path / "missing.lock")], fetcher=lambda ref: "x") == 2


def test_default_fetcher_builds_clone_and_revision_commands(tool, tmp_path):
    # The real fetcher shells out; check the commands it would run, not the network.
    ran = []

    def runner(cmd, **kwargs):
        ran.append((cmd, kwargs))

        class Done:
            returncode = 0
            stdout = "feedface\n"

        return Done()

    revision = tool.fetch_revision("main", runner=runner, workdir=tmp_path)
    assert revision == "feedface"
    clone = ran[0][0]
    assert clone[:2] == ["git", "clone"] and "--filter=blob:none" in clone
    probe = ran[-1][0]
    assert probe[:2] == ["python3", "-I"]
    assert ran[-1][1]["env"]["PYTHONPATH"].endswith("src")


def test_workflow_is_weekly_and_manual_only():
    text = (REPO / ".github/workflows/render-pin.yml").read_text()
    assert "schedule:" in text and "cron:" in text
    assert "workflow_dispatch:" in text
    assert "pull_request" not in text and "push:" not in text
    assert "secrets." not in text
