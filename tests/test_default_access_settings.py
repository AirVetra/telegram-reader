"""Spec 015: the default paths of the opened list and the record never leave the temp folder."""

import fnmatch
import json
from pathlib import Path

import pytest

from tg_reader import access

REPO = Path(__file__).resolve().parent.parent


def test_default_opened_and_record_paths_point_into_the_temporary_folder(tmp_path: Path) -> None:
    exclusion = access.default_path()
    assert exclusion is not None and exclusion.parent == tmp_path
    assert access.opened_path(exclusion) == tmp_path / "opened-chats.txt"
    assert access.record_path(exclusion) == tmp_path / "known-chats.json"


def test_opened_and_record_paths_sit_next_to_the_given_exclusion_list() -> None:
    folder = Path("/some/folder")
    assert access.opened_path(folder / "excluded-chats.txt") == folder / "opened-chats.txt"
    assert access.record_path(folder / "excluded-chats.txt") == folder / "known-chats.json"
    assert access.opened_path(None) is None
    assert access.record_path(None) is None


# Tech spec 2.9: the project deny rules protect both new files like `excluded-chats.txt`.
NEW_FILES = ("opened-chats.txt", "known-chats.json")
BASH_RULE_SHAPES = ("rm *{}*", "mv *{}*", "cp *{}*", "ln *{}*", "truncate *{}*", "dd *{}*")
BASH_RULE_SHAPES += ("tee *{}*", "sed *-i*{}*", "perl *-i*{}*")


def _deny_rules() -> list[str]:
    settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
    rules: list[str] = settings["permissions"]["deny"]
    return rules


def _bash_patterns() -> list[str]:
    # Approximation of Claude Code's matching, as in test_exclusion_rules.py: the rule text
    # with "*" as a wildcard over the whole command.
    return [
        r.removeprefix("Bash(").removesuffix(")") for r in _deny_rules() if r.startswith("Bash(")
    ]


EXPECTED_RULES = [f"Edit(/{name})" for name in NEW_FILES] + [
    f"Bash({shape.format(name)})" for name in NEW_FILES for shape in BASH_RULE_SHAPES
]


def test_project_deny_rules_protect_the_new_files() -> None:
    rules = _deny_rules()
    missing = [rule for rule in EXPECTED_RULES if rule not in rules]
    assert missing == []
    assert len(EXPECTED_RULES) == 20


@pytest.mark.parametrize("name", NEW_FILES)
@pytest.mark.parametrize(
    "command",
    [
        "rm {}",
        "rm -f ./{}",
        "mv {} x",
        "cp /dev/null {}",
        "ln -sf /dev/null {}",
        "truncate -s 0 {}",
        "dd if=/dev/null of={}",
        "tee {}",
        "sed -i '' '1d' {}",
        "perl -i -pe 's/x//' {}",
    ],
)
def test_commands_that_change_a_new_file_are_denied(command: str, name: str) -> None:
    assert any(fnmatch.fnmatchcase(command.format(name), p) for p in _bash_patterns())


@pytest.mark.parametrize("name", NEW_FILES)
@pytest.mark.parametrize(
    "command",
    [
        'git commit -m "docs: {} notes"',
        "cat {}",
        "uv run tg-reader status",
        "grep -n mode {}",
    ],
)
def test_reading_and_mentioning_a_new_file_is_allowed(command: str, name: str) -> None:
    assert not any(fnmatch.fnmatchcase(command.format(name), p) for p in _bash_patterns())
