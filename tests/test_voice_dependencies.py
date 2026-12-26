"""Spec 046, slice 1: the speech packages are part of every install."""

import re
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from tg_reader import errors, voice_model

REPO = Path(__file__).resolve().parent.parent
PACKAGES = ("av", "numpy", "sherpa-onnx")


def project() -> dict[str, object]:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]


def requirements() -> dict[str, Requirement]:
    items = [Requirement(line) for line in project()["dependencies"]]  # type: ignore[attr-defined]
    return {item.name: item for item in items}


def test_the_speech_packages_are_normal_dependencies() -> None:
    assert set(PACKAGES) <= set(requirements())


def test_the_voice_extra_stays_and_is_empty() -> None:
    assert project()["optional-dependencies"] == {"voice": []}


@pytest.mark.parametrize(
    ("platform", "machine", "version", "installed"),
    [
        ("darwin", "arm64", "Darwin Kernel Version 20.6.0: Mon; root:xnu", False),  # macOS 11
        ("darwin", "arm64", "Darwin Kernel Version 21.6.0: Mon; root:xnu", False),  # macOS 12
        ("darwin", "arm64", "Darwin Kernel Version 22.6.0: Mon; root:xnu", False),  # macOS 13
        ("darwin", "arm64", "Darwin Kernel Version 23.0.0: Mon; root:xnu", True),
        ("darwin", "arm64", "Darwin Kernel Version 27.3.0: Mon; root:xnu", True),
        ("darwin", "x86_64", "Darwin Kernel Version 22.6.0: Mon; root:xnu", True),
        ("linux", "x86_64", "#41-Ubuntu SMP PREEMPT_DYNAMIC", True),
        ("linux", "x86_64", "#1 SMP Version 22. custom", True),
        ("win32", "AMD64", "10.0.26100", True),
    ],
)
def test_only_old_apple_chip_macs_skip_the_packages(
    platform: str, machine: str, version: str, installed: bool
) -> None:
    """The install must succeed there, so the packages are left out. macOS 13 and older
    on an Apple chip is Darwin 22 and older; `platform_version` names it."""
    environment = {
        "sys_platform": platform,
        "platform_machine": machine,
        "platform_version": version,
        "platform_release": "6.8.0-41-generic",  # not a version number: nothing may read it
    }
    for name in PACKAGES:
        marker = requirements()[name].marker
        assert marker is not None, name
        assert marker.evaluate(environment) is installed, name


def test_no_marker_compares_the_system_release_as_a_version() -> None:
    """A Linux kernel name such as 6.8.0-41-generic is not a version number: `packaging` 22 to
    25 (pip 24.2 to 25.3) then fails the whole install, also where the marker is already true.
    Only `in` and `not in`, which are plain text tests, are safe on these two values."""
    name, order = r"platform_(?:release|version)", r"(?:<=|>=|===|==|!=|~=|<|>)"
    compared = re.compile(rf"{name}\s*{order}|{order}\s*{name}")
    lines = list(project()["dependencies"])  # type: ignore[call-overload]
    for extra in project()["optional-dependencies"].values():  # type: ignore[attr-defined]
        lines.extend(extra)
    assert any("platform_version" in line for line in lines)  # the test sees the markers
    assert [line for line in lines if compared.search(line)] == []


def test_a_computer_without_the_packages_says_so_without_a_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice_model, "extra_installed", lambda: False)
    assert voice_model.LocalEngine().problem() == errors.VOICE_UNAVAILABLE
    assert errors.VOICE_UNAVAILABLE == "Voice text is not available on this computer."


@pytest.mark.parametrize(
    ("platform", "machine", "limited"),
    [("darwin", "x86_64", True), ("darwin", "arm64", False), ("linux", "x86_64", False)],
)
def test_an_intel_mac_gets_a_cryptography_with_a_ready_package(
    platform: str, machine: str, limited: bool
) -> None:
    """cryptography 49 stopped publishing packages for Intel Macs, and building it needs Rust."""
    requirement = requirements()["cryptography"]
    assert requirement.marker is not None
    environment = {"sys_platform": platform, "platform_machine": machine}
    assert requirement.marker.evaluate(environment) is limited
    assert requirement.specifier.contains("48.0.1")
    assert not requirement.specifier.contains("49.0.0")


def test_the_lock_holds_a_cryptography_with_an_intel_mac_package() -> None:
    lock = tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))
    wheels = [
        wheel["url"].rsplit("/", 1)[1]
        for package in lock["package"]
        if package["name"] == "cryptography" and int(package["version"].split(".")[0]) < 49
        for wheel in package["wheels"]
    ]
    assert any("macosx" in name and ("universal2" in name or "x86_64" in name) for name in wheels)
    # Only Intel Macs get the old version: the lock keeps a newer one for every other system.
    assert any(
        int(package["version"].split(".")[0]) >= 49
        for package in lock["package"]
        if package["name"] == "cryptography"
    )


def test_readme_says_what_an_intel_mac_gets() -> None:
    readme = " ".join((REPO / "README.md").read_text(encoding="utf-8").split())
    assert "On an Intel Mac the install uses a `cryptography` version below 49" in readme


@pytest.mark.parametrize(
    ("page", "heading"),
    [
        ("README.md", "## Install from PyPI"),
        ("docs/windows.md", "## Install"),
        ("docs/linux.md", "## Install"),
    ],
)
def test_the_install_part_says_where_the_app_keys_come_from(page: str, heading: str) -> None:
    text = (REPO / page).read_text(encoding="utf-8")
    part = text.split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0]
    before = part.split("uvx telegram-reader login", 1)[0]
    assert "(https://my.telegram.org)" in before
