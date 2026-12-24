"""Renovate config and its scheduled workflow.

Pins the pieces that must not drift: the regex managers match the real pin lines
in vars/all.yml, the exclusions really exclude, and the workflow does nothing
until the owner adds the token.
"""

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = json.loads((ROOT / "renovate.json").read_text())
WORKFLOW_TEXT = (ROOT / ".github" / "workflows" / "renovate.yml").read_text()
WORKFLOW = yaml.safe_load(WORKFLOW_TEXT)
VARS_TEXT = (ROOT / "vars" / "all.yml").read_text()


def _compile(pattern):
    # Renovate uses JS named groups (?<name>); Python wants (?P<name>).
    return re.compile(re.sub(r"\(\?<([A-Za-z]+)>", r"(?P<\1>", pattern))


def _rules(**match):
    out = []
    for rule in CONFIG["packageRules"]:
        if all(rule.get(k) == v for k, v in match.items()):
            out.append(rule)
    return out


def test_schedule_and_limits():
    assert CONFIG["timezone"] == "America/Los_Angeles"
    assert CONFIG["schedule"] == ["before 6am on monday"]
    assert CONFIG["prHourlyLimit"] == 2
    assert CONFIG["prConcurrentLimit"] == 5
    assert CONFIG["platformAutomerge"] is False
    assert CONFIG["automergeType"] == "pr"
    assert CONFIG["minimumReleaseAge"] == "3 days"


def test_managers_enabled():
    assert "github-actions" in CONFIG["enabledManagers"]
    assert "custom.regex" in CONFIG["enabledManagers"]
    assert CONFIG["lockFileMaintenance"]["enabled"] is True


def test_merge_policy():
    (patch,) = _rules(matchUpdateTypes=["patch"])
    assert patch["automerge"] is True
    owner = [r for r in CONFIG["packageRules"] if r.get("labels") == ["needs-owner"]]
    assert any(r.get("matchUpdateTypes") == ["minor", "major", "digest"] for r in owner)
    for rule in owner:
        assert rule.get("automerge") is False


def test_vulnerability_alerts_are_security_and_immediate():
    alerts = CONFIG["vulnerabilityAlerts"]
    assert alerts["enabled"] is True
    assert alerts["labels"] == ["security"]
    assert alerts["minimumReleaseAge"] == "0 days"
    assert alerts["automerge"] is False


def test_shairport_manager_matches_real_pin_and_captures_all_parts():
    managers = [m for m in CONFIG["customManagers"] if "shairport" in " ".join(m["matchStrings"])]
    assert len(managers) == 1
    manager = managers[0]
    assert manager["customType"] == "regex"
    assert manager["datasourceTemplate"] == "docker"
    assert manager["managerFilePatterns"] == ["/^vars/all\\.yml$/"]
    match = _compile(manager["matchStrings"][0]).search(VARS_TEXT)
    assert match, "pattern does not match vars/all.yml"
    assert match["depName"] == "mikebrady/shairport-sync"
    assert match["currentValue"] == re.search(r'shairport_image_tag: "([^"]+)"', VARS_TEXT)[1]
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", match["currentDigest"])


def test_every_image_pin_in_the_repo_is_covered():
    # Any other docker image pin by digest under vars/ or roles/ needs a manager too.
    covered = {"vars/all.yml"}
    for path in list((ROOT / "vars").glob("*.yml")) + list((ROOT / "roles").rglob("*")):
        if not path.is_file() or path.suffix not in {".yml", ".yaml", ".j2"}:
            continue
        rel = str(path.relative_to(ROOT))
        text = path.read_text()
        if re.search(r"@sha256:[0-9a-f]{64}", text) and rel not in covered:
            raise AssertionError(f"{rel} pins an image by digest but has no Renovate manager")


def test_excluded_packages_are_disabled():
    disabled = set()
    for rule in CONFIG["packageRules"]:
        if rule.get("enabled") is False:
            disabled.update(rule.get("matchPackageNames", []))
    for name in [
        "docker.io",
        "containerd",
        "runc",
        "docker-compose-plugin",
        "docker-buildx-plugin",
        "cloudflared",
        "astral-sh/uv",
        "badaix/snapcast",
        "ente-io/ente",
        "aquasecurity/trivy",
        "doyled-it/nightstand",
    ]:
        assert name in disabled, name


def test_does_not_fight_the_render_pin_workflow():
    # nightstand's git sha in pyproject.toml is moved by the render-pin flow.
    assert (ROOT / ".github" / "workflows" / "render-pin.yml").exists()
    disabled = [r for r in CONFIG["packageRules"] if r.get("enabled") is False]
    assert any("doyled-it/nightstand" in r.get("matchPackageNames", []) for r in disabled)


def test_workflow_triggers_and_permissions():
    on = WORKFLOW.get("on", WORKFLOW.get(True))
    assert on["schedule"] == [{"cron": "0 12 * * 1"}]
    assert "workflow_dispatch" in on
    assert WORKFLOW["permissions"] == {}
    for job in WORKFLOW["jobs"].values():
        assert job.get("permissions", {}) == {}


def test_action_pinned_to_full_sha_with_tag_comment():
    uses = re.findall(r"uses:\s*(renovatebot/github-action)@(\S+)(?:\s+#\s*(\S+))?", WORKFLOW_TEXT)
    assert len(uses) == 1
    _, ref, comment = uses[0]
    assert re.fullmatch(r"[0-9a-f]{40}", ref)
    assert re.fullmatch(r"v\d+\.\d+\.\d+", comment or "")


def test_skips_cleanly_when_the_secret_is_empty():
    steps = WORKFLOW["jobs"]["renovate"]["steps"]
    guard = steps[0]
    assert guard["env"]["RENOVATE_TOKEN"] == "${{ secrets.RENOVATE_TOKEN }}"
    assert '-z "$RENOVATE_TOKEN"' in guard["run"]
    assert "exit 1" not in guard["run"]
    run_step = steps[1]
    assert "steps." + guard["id"] + ".outputs.enabled" in run_step["if"]
    assert run_step["env"]["RENOVATE_REPOSITORIES"] == "${{ github.repository }}"
    assert run_step["env"]["LOG_LEVEL"] == "info"
    assert run_step["with"]["token"] == "${{ secrets.RENOVATE_TOKEN }}"


def test_no_em_dashes():
    for text in (json.dumps(CONFIG, ensure_ascii=False), WORKFLOW_TEXT):
        assert "\u2014" not in text


def test_the_bots_own_action_never_automerges():
    """The renovate action runs with the owner's token, so a person merges bumps to it."""
    rules = [r for r in CONFIG["packageRules"] if "renovatebot/github-action" in r.get("matchPackageNames", [])]
    assert rules and rules[-1]["automerge"] is False and rules[-1]["labels"] == ["needs-owner"]
    assert CONFIG["packageRules"].index(rules[-1]) > max(
        i for i, r in enumerate(CONFIG["packageRules"]) if r.get("matchUpdateTypes") == ["patch"]
    )


def test_osv_alerts_need_no_extra_token_scope():
    assert CONFIG["osvVulnerabilityAlerts"] is True


def test_digest_only_updates_wait_for_the_owner():
    (rule,) = [r for r in CONFIG["packageRules"] if "minor" in r.get("matchUpdateTypes", [])]
    assert "digest" in rule["matchUpdateTypes"] and rule["automerge"] is False


def test_the_job_has_a_timeout():
    assert WORKFLOW["jobs"]["renovate"]["timeout-minutes"] == 30
