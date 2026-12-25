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
