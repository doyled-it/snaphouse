"""Checks on the pinned Snapcast .deb checksums in vars/all.yml.

The snapcast_pkg role chooses the release .deb for a machine from that machine's
own Debian codename (ansible_distribution_release) and CPU architecture, then
verifies the download against a checksum pinned in the repo. The house is not on
one codename: the hub is moving from Debian bookworm to trixie (amd64) and the
Raspberry Pis run Debian trixie (arm64), and a bookworm .deb does not satisfy its shared-library
dependencies on trixie (libflac12 vs libflac14). So every (codename, arch) the
fleet actually uses must have a pinned checksum for both snapserver and
snapclient, or that machine's apply fails.

These checks guard that the checksum maps are keyed (codename -> arch -> sha256),
that every fleet target is present in both maps, and that each value is a real
sha256. They do not reach the network; they only read the repo.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ALL_VARS_FILE = REPO_ROOT / "vars" / "all.yml"

# The (Debian codename, .deb arch) pairs that must have pinned checksums: the hub
# is bookworm/amd64 now and trixie/amd64 after its move, and the Raspberry Pis are
# trixie/arm64; bookworm/arm64 keeps the container apply
# check green whether its runner is amd64 or arm64 (an arm64 host pulls the arm64
# base image). Add a pair here (and in vars/all.yml, both maps) before a machine
# on a new codename or arch can be bootstrapped.
SUPPORTED_TARGETS = {
    ("bookworm", "amd64"),
    ("bookworm", "arm64"),
    ("trixie", "amd64"),
    ("trixie", "arm64"),
}

# The two checksum maps, by the var name that holds each.
CHECKSUM_VARS = ("snapcast_server_sha256", "snapcast_client_sha256")

# A sha256 is 64 lowercase hex characters.
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def load_all_vars() -> dict:
    with ALL_VARS_FILE.open() as handle:
        data = yaml.safe_load(handle)
    assert isinstance(data, dict), "vars/all.yml must be a mapping"
    return data


def test_checksum_maps_are_keyed_by_codename_then_arch():
    data = load_all_vars()
    for var in CHECKSUM_VARS:
        assert var in data, f"vars/all.yml is missing {var}"
        by_codename = data[var]
        assert isinstance(by_codename, dict) and by_codename, (
            f"{var} must be a non-empty mapping of codename -> arch -> sha256"
        )
        for codename, by_arch in by_codename.items():
            assert isinstance(by_arch, dict) and by_arch, (
                f"{var}[{codename!r}] must be a mapping of arch -> sha256, "
                "so the .deb codename can be chosen per machine"
            )


def test_every_supported_target_has_a_pinned_checksum():
    data = load_all_vars()
    for var in CHECKSUM_VARS:
        by_codename = data[var]
        for codename, arch in sorted(SUPPORTED_TARGETS):
            assert codename in by_codename, (
                f"{var} has no entry for codename '{codename}'; "
                f"({codename}, {arch}) is a supported target"
            )
            assert arch in by_codename[codename], (
                f"{var}['{codename}'] has no entry for arch '{arch}'; "
                f"({codename}, {arch}) is a supported target"
            )


def test_every_pinned_checksum_is_a_real_sha256():
    data = load_all_vars()
    for var in CHECKSUM_VARS:
        for codename, by_arch in data[var].items():
            for arch, digest in by_arch.items():
                assert isinstance(digest, str) and SHA256_RE.match(digest), (
                    f"{var}['{codename}']['{arch}'] is not a 64-char lowercase "
                    f"hex sha256: {digest!r}"
                )


def test_no_single_house_wide_codename_var():
    # snapcast_deb_distro pinned one codename for the whole house, which broke the
    # trixie Pis. The codename is now read per machine from the Ansible facts, so
    # the static var must be gone.
    data = load_all_vars()
    assert "snapcast_deb_distro" not in data, (
        "snapcast_deb_distro must be removed: the .deb codename is chosen per "
        "machine from ansible_distribution_release, not pinned house-wide"
    )


# ---------------------------------------------------------------------------
# The bookworm and trixie .debs of one release share a version string, so the
# role must also compare the build, not just the version. The only difference a
# dpkg-query can see is the Depends line: bookworm builds depend on libflac12,
# trixie builds on libflac14 (checked against the real v0.35.0 assets).

import jinja2

ROLE_TASKS = REPO_ROOT / "roles" / "snapcast_pkg" / "tasks" / "main.yml"


def _install_when() -> str:
    tasks = yaml.safe_load(ROLE_TASKS.read_text())
    for task in tasks:
        if task.get("name", "").startswith("Install the pinned release of"):
            when = task["when"]
            return when if isinstance(when, str) else " and ".join(f"({w})" for w in when)
    raise AssertionError("install task not found in roles/snapcast_pkg")


def _needs_install(codename: str, version: str, depends: str) -> bool:
    data = load_all_vars()
    env = jinja2.Environment()
    template = env.from_string("{{ " + _install_when() + " }}")
    out = template.render(
        snapcast_version=data["snapcast_version"],
        snapcast_deb_flac=data["snapcast_deb_flac"],
        snapcast_pkg_distro=codename,
        snapcast_pkg_installed={"stdout": version},
        snapcast_pkg_depends={"stdout": depends},
    )
    return out == "True"


def test_flac_map_covers_every_supported_codename():
    data = load_all_vars()
    assert "snapcast_deb_flac" in data
    for codename, _arch in SUPPORTED_TARGETS:
        assert codename in data["snapcast_deb_flac"]
    assert data["snapcast_deb_flac"] == {"bookworm": "libflac12", "trixie": "libflac14"}


def test_bookworm_build_on_a_trixie_host_is_replaced():
    version = load_all_vars()["snapcast_version"] + "-1"
    assert _needs_install("trixie", version, "libc6 (>= 2.34), libflac12 (>= 1.3.0), adduser")


def test_correct_build_is_left_alone_on_both_releases():
    version = load_all_vars()["snapcast_version"] + "-1"
    assert not _needs_install("bookworm", version, "libc6 (>= 2.34), libflac12 (>= 1.3.0), adduser")
    assert not _needs_install("trixie", version, "libc6 (>= 2.38), libflac14 (>= 1.5.0), adduser")


def test_absent_or_old_version_is_installed():
    assert _needs_install("bookworm", "", "")
    assert _needs_install("bookworm", "0.31.0-1", "libflac12 (>= 1.3.0)")


# ---------------------------------------------------------------------------
# The wrong-build case has the same Version as the installed package, and
# ansible.builtin.apt with deb= skips a .deb whose Version is already installed
# (seen on the hub after the Debian 13 upgrade: the trixie .deb downloaded, the
# install reported ok, and the bookworm build stayed). The install step must
# force a reinstall.


def _install_step() -> dict:
    tasks = yaml.safe_load(ROLE_TASKS.read_text())
    for task in tasks:
        if task.get("name", "").startswith("Install the pinned release of"):
            for inner in task["block"]:
                if inner.get("name", "").startswith("Install the package and its dependencies"):
                    return inner
    raise AssertionError("install step not found in the install block")


def test_install_step_forces_a_reinstall_of_a_same_version_build():
    step = _install_step()
    assert "ansible.builtin.apt" not in step, (
        "apt deb= skips a .deb whose Version is already installed, so a wrong "
        "codename build with the same Version would stay"
    )
    command = step.get("ansible.builtin.command")
    assert command is not None, "the install step must run apt-get itself"
    argv = command["argv"] if isinstance(command, dict) else command.split()
    assert argv[:2] == ["apt-get", "install"]
    assert "--reinstall" in argv
    # The old apt deb= path used dpkg -i, which could install the pinned version
    # over a newer one; plain apt-get install refuses a downgrade.
    assert "--allow-downgrades" in argv
    assert "-y" in argv
    assert any(str(a).endswith("{{ snapcast_pkg_name }}.deb") for a in argv)


def test_install_step_reports_changed_and_is_non_interactive():
    step = _install_step()
    assert step.get("changed_when") is True or step.get("changed_when") == "true"
    env = step.get("environment", {})
    assert env.get("DEBIAN_FRONTEND") == "noninteractive"
