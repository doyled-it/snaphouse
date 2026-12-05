#!/usr/bin/env python3
"""Tell whether the pinned nightstand renderer is behind nightstand main.

Usage: python3 tools/check-render-pin.py [--lock uv.lock]

Reads the pinned nightstand commit from uv.lock, then fetches nightstand at that
commit and at main (`git clone --filter=blob:none` into temp dirs) and computes
each one's render revision by importing `nightstand.preview.render_revision` in an
isolated `python -I` subprocess that puts the clone's src on sys.path. The
revision hashes the files that decide how a board looks, so a difference means
the preview would draw differently from the frame.

Exit codes: 0 same revision, 1 render files are behind, 2 cannot tell.

Stdlib only. The imported nightstand module needs Pillow: CI runs this script
with `uv run --no-project --with pillow --with httpx python3 tools/check-render-pin.py`.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REPO_URL = "https://github.com/doyled-it/nightstand"
PROBE = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from nightstand.preview import render_revision\n"
    "print(render_revision())\n"
)


class PinError(Exception):
    """The lock does not name a nightstand commit."""


class FetchError(Exception):
    """nightstand could not be fetched or its revision could not be computed."""


def pinned_sha(lock_text: str) -> str:
    data = tomllib.loads(lock_text)
    for package in data.get("package", []):
        if package.get("name") != "nightstand":
            continue
        git = (package.get("source") or {}).get("git", "")
        if "#" in git:
            return git.rsplit("#", 1)[1]
        raise PinError("nightstand in uv.lock is not pinned to a git commit")
    raise PinError("nightstand is not in uv.lock")


def compare(old: str, new: str) -> int:
    return 0 if old == new else 1


def fetch_revision(ref: str, runner=subprocess.run, workdir: Path | None = None) -> str:
    """Clone nightstand at `ref` and return its render revision."""
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        clone = Path(tmp) / "nightstand"
        try:
            if len(ref) == 40 and all(c in "0123456789abcdef" for c in ref):
                steps = [
                    ["git", "clone", "--filter=blob:none", "--no-checkout", REPO_URL, str(clone)],
                    ["git", "-C", str(clone), "checkout", "--detach", ref],
                ]
            else:
                steps = [
                    ["git", "clone", "--filter=blob:none", "--branch", ref, REPO_URL, str(clone)],
                ]
            for cmd in steps:
                done = runner(cmd, capture_output=True, text=True, timeout=300)
                if done.returncode != 0:
                    raise FetchError(f"git failed for {ref}")
            # -I ignores PYTHONPATH, so the probe takes the clone's src as an argument.
            done = runner(
                [sys.executable, "-I", "-c", PROBE, str(clone / "src")],
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise FetchError(f"could not run for {ref}: {type(exc).__name__}") from exc
        if done.returncode != 0:
            raise FetchError(f"render revision failed for {ref}")
        revision = done.stdout.strip()
        if not revision:
            raise FetchError(f"empty render revision for {ref}")
        return revision


def main(argv: list[str] | None = None, fetcher=fetch_revision) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock", default="uv.lock", help="path to uv.lock")
    args = parser.parse_args(argv)
    try:
        sha = pinned_sha(Path(args.lock).read_text())
        pinned = fetcher(sha)
        latest = fetcher("main")
    except (OSError, PinError, FetchError, tomllib.TOMLDecodeError) as exc:
        print(f"cannot tell: {exc}")
        return 2
    code = compare(pinned, latest)
    if code == 0:
        print(f"render files match main (pin {sha[:12]})")
    else:
        print(
            f"nightstand main changed how boards render since pin {sha[:12]}. "
            "Run: uv lock --upgrade-package nightstand"
        )
    return code


if __name__ == "__main__":
    sys.exit(main())
