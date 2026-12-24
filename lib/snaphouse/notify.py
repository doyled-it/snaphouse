"""snaphouse notify: a small ntfy client that never gets in the way of a job.

`send` posts one message to the alert topic or the quiet log topic. The server
address, token and topic names live only in the untracked /etc/snaphouse/local.yml
(`ntfy_url`, `ntfy_token`, optional `ntfy_alert_topic` and `ntfy_log_topic`). With
the url or token missing it does nothing and says nothing: a house that has not
set ntfy up is not an error.

It never raises and never blocks for more than a few seconds, so a dead server
cannot fail an update window. A message the server did not take (unreachable, a
5xx, a rejected token) is spooled to a small directory and sent first on the next
call, oldest first. The spool holds the message and its topic key only, never the
url or the token, which are read again at send time. A 4xx other than 401 or 403
means the message itself is bad, so it is dropped, not retried forever.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

LOCAL_SETTINGS = Path("/etc/snaphouse/local.yml")
DEFAULT_SPOOL = Path("/var/lib/snaphouse/notify-spool")
TIMEOUT_S = 5
SPOOL_MAX = 50

DEFAULT_TOPICS = {"alert": "homelab-alerts", "log": "house-maint"}
_TOPIC_KEYS = {"alert": "ntfy_alert_topic", "log": "ntfy_log_topic"}

# Statuses that mean "try again later" (the token may be fixed, the server may
# come back). Any other 4xx is a bad message and is dropped.
_RETRY_STATUSES = {401, 403, 408, 425, 429}


def _load_config(settings: Path) -> dict | None:
    """The ntfy settings, or None when url or token is missing or unreadable."""
    try:
        from ruamel.yaml import YAML

        data = YAML(typ="safe").load(settings.read_text()) or {}
    except Exception:  # noqa: BLE001 - no settings is not an error here
        return None
    url = str(data.get("ntfy_url") or "").strip().rstrip("/")
    token = str(data.get("ntfy_token") or "").strip()
    if not url or not token:
        return None
    topics = {
        key: str(data.get(_TOPIC_KEYS[key]) or DEFAULT_TOPICS[key]).strip()
        for key in DEFAULT_TOPICS
    }
    return {"url": url, "token": token, "topics": topics}


def configured(settings: Path = LOCAL_SETTINGS) -> bool:
    """Whether ntfy is set up (url and token present). When True, a `send` that
    returned False was spooled for the next call, so the caller need not resend it."""
    try:
        return _load_config(Path(settings)) is not None
    except Exception:  # noqa: BLE001 - never raise into the caller
        return False


def _post(config: dict, item: dict) -> bool | None:
    """POST one message. True: delivered. False: drop it. None: keep and retry."""
    topic = config["topics"].get(item["topic"], DEFAULT_TOPICS["alert"])
    headers = {
        "Authorization": f"Bearer {config['token']}",
        "Title": item["title"],
        "Priority": item["priority"],
    }
    if item["tags"]:
        headers["Tags"] = ",".join(item["tags"])
    body = item["body"].encode()
    request = urllib.request.Request(
        f"{config['url']}/{topic}", data=body, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        # Only the status class is logged: never the url, a header or the body.
        print(f"snaphouse notify: server answered {exc.code}", file=sys.stderr)
        if exc.code >= 500 or exc.code in _RETRY_STATUSES:
            return None
        return False
    except Exception as exc:  # noqa: BLE001 - never raise into the caller
        print(f"snaphouse notify: send failed ({type(exc).__name__})", file=sys.stderr)
        return None


def _spool_files(spool_dir: Path) -> list[Path]:
    try:
        return sorted(p for p in spool_dir.iterdir() if p.suffix == ".json")
    except OSError:
        return []


def _spool(spool_dir: Path, item: dict) -> None:
    """Keep a message for the next call, dropping the oldest past SPOOL_MAX."""
    try:
        spool_dir.mkdir(parents=True, exist_ok=True)
        name = f"{time.time_ns():020d}.json"
        tmp = spool_dir / (name + ".tmp")
        tmp.write_text(json.dumps(item))
        os.replace(tmp, spool_dir / name)
        files = _spool_files(spool_dir)
        for old in files[: max(0, len(files) - SPOOL_MAX)]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def _flush(config: dict, spool_dir: Path) -> bool:
    """Send spooled messages oldest first. False means the server is not taking them."""
    for path in _spool_files(spool_dir):
        try:
            item = json.loads(path.read_text())
            item = {
                "title": str(item["title"]),
                "body": str(item["body"]),
                "priority": str(item["priority"]),
                "topic": str(item["topic"]),
                "tags": [str(t) for t in item["tags"]],
            }
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            continue
        outcome = _post(config, item)
        if outcome is None:
            return False
        path.unlink(missing_ok=True)
    return True


def send(
    title: str,
    message: str,
    *,
    priority: str = "default",
    topic: str = "alert",
    tags: tuple[str, ...] = (),
    record: dict | None = None,
    settings: Path = LOCAL_SETTINGS,
    spool_dir: Path = DEFAULT_SPOOL,
) -> bool:
    """Post a message; return whether it was delivered. Never raises.

    topic is "alert" or "log". With `record`, the body is that dict as JSON (the
    log record the weekly summary reads) and `message` is not sent.
    """
    try:
        config = _load_config(Path(settings))
        if config is None:
            return False
        item = {
            "title": title,
            "body": json.dumps(record, separators=(",", ":")) if record is not None else message,
            "priority": priority,
            "topic": topic if topic in DEFAULT_TOPICS else "alert",
            "tags": list(tags),
        }
        # A server that is not taking the backlog is not asked again for this
        # message: it joins the end of the queue, so order is kept.
        if not _flush(config, Path(spool_dir)):
            _spool(Path(spool_dir), item)
            return False
        outcome = _post(config, item)
        if outcome is True:
            return True
        if outcome is None:
            _spool(Path(spool_dir), item)
        return False
    except Exception as exc:  # noqa: BLE001 - the caller's job matters more than a message
        print(f"snaphouse notify: failed ({type(exc).__name__})", file=sys.stderr)
        return False
