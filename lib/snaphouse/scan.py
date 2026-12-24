"""snaphouse scan: the weekly vulnerability scan, from a Monday timer.

`snaphouse scan run` asks Debian's security tracker (`debsecan`) which installed
packages have a known high urgency problem with a fix available, and on the hub
asks `trivy` about each image `docker ps` shows running (HIGH and CRITICAL, fixed
only). It alerts only for findings that were not in last week's state file, so a
problem that stays open is not repeated every week, and it leaves one `scan` record
on the quiet log topic every run.

Limits worth knowing. Debian's tracker has no data for Raspberry Pi Foundation
packages, so the Pis' kernel and firmware are not covered. debsecan's `packages`
format carries no urgency, so this reads `--format summary` and keeps lines that
say "high urgency". A tool that fails (debsecan, docker, one image) does not
blank the state: that source keeps last week's findings, and one "scan incomplete"
notice goes out.

State is /var/lib/snaphouse/scan.json (0600, atomic): {"v": 1, "ts", "seen": [...]},
keys `deb <id> <package>` and `img <image> <id> <package>`. A corrupt file is reset,
so the next scan treats everything as new. A send that did not go out is not
remembered, so the next week alerts again. Every error is swallowed; the exit
status is 0.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

STATE_PATH = Path("/var/lib/snaphouse/scan.json")
OS_RELEASE = Path("/etc/os-release")
DEBSECAN_TIMEOUT_S = 600
TRIVY_DB_REPOSITORY = "ghcr.io/aquasecurity/trivy-db:2"  # trivy's default tries mirror.gcr.io first
TRIVY_TIMEOUT_S = 1200
DOCKER_TIMEOUT_S = 60
ALERT_LINES = 30


@dataclass
class ScanResult:
    ok: bool = True
    findings: set = field(default_factory=set)
    new: set = field(default_factory=set)
    failures: list = field(default_factory=list)


# Real effects ---------------------------------------------------------------------


def run_stdout(argv, *, timeout=None, env=None):
    """Run a command and return maint.Proc(rc, stdout). stderr is dropped (trivy logs there, and
    JSON on stdout must stay clean). Never raises."""
    from snaphouse.maint import Proc

    full_env = dict(os.environ, LC_ALL="C")
    if env:
        full_env.update(env)
    try:
        done = subprocess.run(
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            env=full_env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Proc(127, f"{type(exc).__name__}")
    return Proc(done.returncode, done.stdout or "")


def read_codename(path: Path = OS_RELEASE) -> str | None:
    try:
        text = Path(path).read_text()
    except OSError:
        return None
    match = re.search(r"^VERSION_CODENAME=\"?([a-z0-9]+)\"?\s*$", text, re.M)
    return match.group(1) if match else None


# Parsers --------------------------------------------------------------------------

_DEBSECAN_LINE = re.compile(r"^(\S+)\s+(\S+)\s+\(([^)]*)\)\s*$")


def parse_debsecan(text: str) -> set[str]:
    """Findings from `debsecan --format summary`: lines whose notes say "high urgency"."""
    found = set()
    for line in text.splitlines():
        match = _DEBSECAN_LINE.match(line.strip())
        if not match:
            continue
        vuln, package, notes = match.groups()
        if "high urgency" in [n.strip() for n in notes.split(",")]:
            found.add(f"deb {vuln} {package}")
    return found


def parse_trivy(text: str, image: str) -> set[str] | None:
    """Findings from `trivy image --format json`, or None when the output is not trivy's."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    found = set()
    for result in data.get("Results") or []:
        if not isinstance(result, dict):
            continue
        for vuln in result.get("Vulnerabilities") or []:
            if not isinstance(vuln, dict):
                continue
            vid, package = vuln.get("VulnerabilityID"), vuln.get("PkgName")
            if vid and package:
                found.add(f"img {image} {vid} {package}")
    return found


# State ----------------------------------------------------------------------------


def load_seen(path: Path) -> set[str]:
    try:
        data = json.loads(Path(path).read_text())
        seen = data["seen"]
        if not isinstance(seen, list) or not all(isinstance(k, str) for k in seen):
            raise ValueError("seen")
        return set(seen)
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def save_seen(path: Path, now: datetime, seen: set[str]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    body = {"v": 1, "ts": now.isoformat(timespec="seconds"), "seen": sorted(seen)}
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(body, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# The scan -------------------------------------------------------------------------


def _send(notify, title, message, **kw) -> bool:
    try:
        return bool(notify(title, message, **kw))
    except Exception as exc:  # noqa: BLE001 - a message must never break a scan
        print(f"snaphouse scan: notify failed ({type(exc).__name__})", file=sys.stderr)
        return False


def _record(host: str, now: datetime, ok: bool, cve_high: int) -> dict:
    return {
        "v": 1,
        "host": host,
        "kind": "scan",
        "ts": now.isoformat(timespec="seconds"),
        "ok": ok,
        "upgraded": 0,
        "rebooted": False,
        "rolled_back": False,
        "cve_high": cve_high,
        "disk_pct": 0,
    }


def _alert_text(new: set[str]) -> str:
    lines = sorted(k.split(" ", 1)[1] for k in new)
    shown = lines[:ALERT_LINES]
    if len(lines) > ALERT_LINES:
        shown.append(f"and {len(lines) - ALERT_LINES} more")
    return "\n".join(shown)


def _running_images(run) -> list[str] | None:
    proc = run(["docker", "ps", "--format", "{{.Image}}"], timeout=DOCKER_TIMEOUT_S)
    if proc.rc != 0:
        return None
    images = []
    for line in proc.out.splitlines():
        name = line.strip()
        if name and not name.startswith("-") and name not in images:
            images.append(name)
    return images


def run_scan(
    *, now: datetime, run, notify, state_path: Path, host: str, codename: str | None, is_hub: bool
) -> ScanResult:
    result = ScanResult()
    previous = load_seen(state_path)
    current: set[str] = set()
    keep: set[str] = set()  # last week's findings from a source that failed this week

    if codename is None:
        proc = None
    else:
        proc = run(
            ["debsecan", "--suite", codename, "--only-fixed", "--format", "summary"],
            timeout=DEBSECAN_TIMEOUT_S,
        )
    if proc is None or proc.rc != 0:
        result.failures.append("package scan")
        keep |= {k for k in previous if k.startswith("deb ")}
    else:
        current |= parse_debsecan(proc.out)

    if is_hub:
        images = _running_images(run)
        if images is None:
            result.failures.append("container list")
            keep |= {k for k in previous if k.startswith("img ")}
        else:
            for image in images:
                proc = run(
                    [
                        "trivy", "image", "--quiet", "--ignore-unfixed", "--skip-version-check",
                        "--db-repository", TRIVY_DB_REPOSITORY,
                        "--severity", "HIGH,CRITICAL", "--format", "json", image,
                    ],
                    timeout=TRIVY_TIMEOUT_S,
                )
                found = parse_trivy(proc.out, image) if proc.rc == 0 else None
                if found is None:
                    result.failures.append("container image")
                    keep |= {k for k in previous if k.startswith(f"img {image} ")}
                else:
                    current |= found

    result.ok = not result.failures
    result.findings = current | keep
    result.new = current - previous

    saved = set(result.findings)
    if result.new:
        sent = _send(
            notify,
            f"{host}: {len(result.new)} new high severity findings",
            _alert_text(result.new),
            priority="high",
            tags=("shield",),
        )
        if not sent:
            saved -= result.new  # not told yet: alert again next week
    if result.failures:
        _send(
            notify,
            f"{host}: scan incomplete",
            "The weekly scan could not check: " + ", ".join(sorted(set(result.failures))) + ".",
            priority="default",
            tags=("warning",),
        )

    _send(
        notify,
        f"{host} scan",
        "",
        topic="log",
        priority="min",
        record=_record(host, now, result.ok, len(result.findings)),
    )
    try:
        save_seen(state_path, now, saved)
    except OSError as exc:
        print(f"snaphouse scan: could not save state ({type(exc).__name__})", file=sys.stderr)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snaphouse scan", description="Weekly vulnerability scan: run.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="scan now and alert on findings not seen last week")
    parser.parse_args(sys.argv[1:] if argv is None else argv)

    from snaphouse import maint
    from snaphouse import notify as notify_mod

    try:
        config = maint.load_config(maint.Paths().config)
        run_scan(
            now=datetime.now().astimezone(),
            run=run_stdout,
            notify=notify_mod.send,
            state_path=STATE_PATH,
            host=socket.gethostname(),
            codename=read_codename(),
            is_hub=config.is_hub,
        )
    except Exception as exc:  # noqa: BLE001 - a monitor must not fail the machine
        print(f"snaphouse scan: failed ({type(exc).__name__})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
