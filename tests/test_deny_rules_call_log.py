"""Pins the deny rules that close the call log to Claude (spec 020, functional 2.2)."""

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

LOG_RULES = [
    "Read(*Logs/tg-reader/**)",
    "Edit(*Logs/tg-reader/**)",
    "Bash(*Logs/tg-reader*)",
    "Bash(*tg-reader/calls*)",
    "Bash(*tg-reader calls*)",
    "Bash(*tg_reader calls*)",
]


def _deny() -> list[str]:
    settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
    deny = settings["permissions"]["deny"]
    assert isinstance(deny, list)
    return [str(rule) for rule in deny]


@pytest.mark.parametrize("rule", LOG_RULES)
def test_project_settings_deny_the_log(rule: str) -> None:
    assert rule in _deny()


def test_the_earlier_rules_are_kept_in_front() -> None:
    deny = _deny()
    assert deny[0] == "Bash(tg-reader login*)"
    assert deny[-len(LOG_RULES) :] == LOG_RULES
