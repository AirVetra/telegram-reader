"""Spec 002 2.9: project deny rules that protect the exclusion list from Claude Code."""

import fnmatch
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _rules() -> list[str]:
    settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
    rules: list[str] = settings["permissions"]["deny"]
    return rules


def _bash_patterns() -> list[str]:
    # Approximation of Claude Code's matching: the rule text with "*" as a wildcard.
    return [r.removeprefix("Bash(").removesuffix(")") for r in _rules() if r.startswith("Bash(")]


def test_edit_of_the_exclusion_list_is_denied() -> None:
    assert "Edit(/excluded-chats.txt)" in _rules()


@pytest.mark.parametrize(
    "command",
    [
        "rm excluded-chats.txt",
        "rm -f ./excluded-chats.txt",
        "mv excluded-chats.txt x",
        "cp /dev/null excluded-chats.txt",
        "ln -sf /dev/null excluded-chats.txt",
        "truncate -s 0 excluded-chats.txt",
        "dd if=/dev/null of=excluded-chats.txt",
        "tee excluded-chats.txt",
        "sed -i '' '1d' excluded-chats.txt",
        "perl -i -pe 's/x//' excluded-chats.txt",
        "chflags nouchg excluded-chats.txt",
        "git clean -fdx",
    ],
)
def test_commands_that_change_the_exclusion_list_are_denied(command: str) -> None:
    assert any(fnmatch.fnmatchcase(command, p) for p in _bash_patterns())


@pytest.mark.parametrize(
    "command",
    [
        'git commit -m "docs: excluded-chats.txt notes"',
        'echo "excluded-chats.txt"',
        "cat excluded-chats.txt",
        "uv run tg-reader status",
        "grep -n folder excluded-chats.txt",
    ],
)
def test_reading_and_mentioning_the_exclusion_list_is_allowed(command: str) -> None:
    assert not any(fnmatch.fnmatchcase(command, p) for p in _bash_patterns())
