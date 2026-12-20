"""Spec 015: the opened list parse (tech spec 2.2) and the gate predicate (tech spec 2.5)."""

from pathlib import Path

import pytest

from tg_reader import access, errors
from tg_reader.access import (
    Access,
    ExclusionList,
    FolderRule,
    Gate,
    OpenedList,
    load_opened,
    parse_opened,
)
from tg_reader.telegram.models import ChatInfo, ChatKind


def mistake(opened: OpenedList) -> tuple[int, str] | None:
    return None if opened.problem is None else (opened.problem.line, opened.problem.reason)


def write(tmp_path: Path, data: bytes | str) -> Path:
    path = tmp_path / "opened-chats.txt"
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


# Changed on purpose: a missing file, or no path, is a
# missing-file problem (mode "broken"); an empty file is mode A. Old: test_no_file_is_open.
def test_no_file_is_missing_and_an_empty_file_is_open(tmp_path: Path) -> None:
    absent = tmp_path / "other" / "opened-chats.txt"
    assert load_opened(absent).mode == "broken"
    assert load_opened(absent).missing_message is not None
    assert load_opened(None).mode == "broken"
    assert load_opened(write(tmp_path, "")) == OpenedList(mode="open")


def test_no_mode_line_is_open() -> None:
    # entries without a mode line are not read, even a bad one
    opened = parse_opened("-1001\nnot a line\n")
    assert opened == OpenedList(mode="open")


@pytest.mark.parametrize("text", ["", "\n\n", "# only a comment\n"])
def test_empty_file_is_open(text: str) -> None:
    assert parse_opened(text) == OpenedList(mode="open")


def test_mode_open_ignores_bad_lines() -> None:
    opened = parse_opened("mode: open\nnot a line\n0\nfolder:\n")
    assert opened.mode == "open"
    assert opened.problem is None


def test_review_reads_numbers_folders_and_notes() -> None:
    text = "# c\nmode: review\n\n-1001 Client Project X\n42\nfolder: Open\n-1001 again\n"
    opened = parse_opened(text)
    assert opened.mode == "review"
    assert opened.numbers == {-1001: 4, 42: 5}
    assert opened.folders == {"Open": 6}
    assert opened.problem is None


def test_folder_name_is_nfc() -> None:
    opened = parse_opened("mode: review\nfolder: Cafe\u0301\n")
    assert opened.folders == {"Caf\u00e9": 2}


def test_bom_is_dropped(tmp_path: Path) -> None:
    opened = load_opened(write(tmp_path, b"\xef\xbb\xbfmode: review\n7\n"))
    assert opened.mode == "review" and opened.numbers == {7: 2}


@pytest.mark.parametrize(
    ("text", "line", "reason"),
    [
        ("mode: review\nAnna Test\n", 2, errors.OPENED_NO_ENTRY),
        ("# x\nmode: review\n\n12 ok\nfolder:\n", 5, errors.EXCLUSION_NO_FOLDER_NAME),
        ("mode: review\n0\n", 2, errors.EXCLUSION_ZERO),
        ("mode: review\n5x\n", 2, errors.OPENED_NO_ENTRY),
    ],
)
def test_review_mistake_gives_line_number(text: str, line: int, reason: str) -> None:
    opened = parse_opened(text)
    assert opened.mode == "review"
    assert mistake(opened) == (line, reason)
    assert opened.problem is not None
    assert opened.problem.message == (
        f"The list of opened chats has a mistake in line {line}: {reason}."
    )


@pytest.mark.parametrize(
    ("text", "line"),
    [("mode: review\nmode: review\n", 2), ("mode: open\n\nmode: review\n", 3)],
)
def test_two_mode_lines_are_a_mistake_at_the_second(text: str, line: int) -> None:
    opened = parse_opened(text)
    assert opened.mode == "broken"
    assert mistake(opened) == (line, errors.OPENED_TWO_MODES)


def test_mode_allowlist_is_a_mistake() -> None:
    opened = parse_opened("# a\nmode: allowlist\n1\n")
    assert opened.mode == "broken"
    assert mistake(opened) == (2, errors.OPENED_MODE_NOT_AVAILABLE)


@pytest.mark.parametrize("line", ["mode: Review", "mode: review # x", "mode:", "mode: strict"])
def test_unknown_mode_word_is_mistake(line: str) -> None:
    opened = parse_opened(f"\n{line}\n")
    assert opened.mode == "broken"
    assert mistake(opened) == (2, errors.OPENED_UNKNOWN_MODE)


def test_mode_line_is_trimmed() -> None:
    assert parse_opened("   mode: review  \n").mode == "review"


def test_not_utf8_is_mistake(tmp_path: Path) -> None:
    path = write(tmp_path, b"mode: open\n\xff\xfe\n")
    opened = load_opened(path)
    assert opened.mode == "broken"
    assert mistake(opened) == (2, errors.EXCLUSION_NOT_UTF8)


def test_unreadable_file_is_mistake(tmp_path: Path) -> None:
    opened = load_opened(tmp_path)  # a folder cannot be read as a file
    assert opened.mode == "broken"
    assert mistake(opened) == (1, errors.EXCLUSION_UNREADABLE)


def test_file_is_read_on_every_call(tmp_path: Path) -> None:
    path = write(tmp_path, "mode: review\n")
    assert load_opened(path).mode == "review"
    path.write_text("mode: open\n", encoding="utf-8")
    assert load_opened(path).mode == "open"


def test_opened_list_error_type_texts() -> None:
    error = errors.OpenedListProblem(3, "no x")
    expected = "The list of opened chats has a mistake in line 3: no x."
    assert errors.message_for(error) == expected
    assert errors.mcp_message_for(error) == expected


def test_exclusion_helper_still_names_its_own_reasons() -> None:
    assert access.parse("x\n").problem == access.ListProblem(1, errors.EXCLUSION_NO_CHAT_NUMBER)


# --- The gate predicate (slice 3, tech spec 2.5) ----------------------------

ANNA = ChatInfo(42, ChatKind.PERSON, "Anna Test", None, False)
CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)
NEW_Y = ChatInfo(-1002, ChatKind.GROUP, "New Client Y", None, False)
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
OUTSIDE = ChatInfo(-1009, ChatKind.CHANNEL, "Test Channel", "test_channel", False)
ACCOUNT = frozenset({42, -1001, -1002, 7})


def gated(exclusions: ExclusionList | None = None, **gate: object) -> Access:
    fields: dict[str, object] = {"mode": "review", "baseline": frozenset({42}), **gate}
    fields.setdefault("account_ids", ACCOUNT)
    return Access(exclusions or ExclusionList()).with_gate(Gate(**fields))  # type: ignore[arg-type]


def test_gate_closes_only_new_chats_of_the_account() -> None:
    checker = gated(opened_numbers=frozenset({-1001}))
    assert not checker.is_closed(ANNA)  # in the record
    assert not checker.is_closed(CLIENT_X)  # opened by number
    assert checker.is_closed(NEW_Y)
    assert checker.filter([ANNA, CLIENT_X, NEW_Y]) == [ANNA, CLIENT_X]
    assert checker.problem is None and not checker.is_excluded(NEW_Y)


def test_listed_folder_opens_its_chats() -> None:
    folder = FolderRule("Open", included_ids=frozenset({-1002}))
    assert not gated(opened_rules=(folder,)).is_closed(NEW_Y)


def test_type_rule_folder_does_not_open() -> None:
    groups = FolderRule("Groups", groups=True)
    checker = gated(opened_rules=(groups,))
    assert checker.is_closed(NEW_Y)
    with pytest.raises(errors.ChatNotOpen):
        checker.check(NEW_Y)


def test_saved_messages_never_closed() -> None:
    checker = gated()  # Saved Messages is not in the record
    assert not checker.is_closed(SAVED)
    assert checker.check(SAVED).chat == SAVED
    assert not checker.hides_name(SAVED)


def test_chat_outside_account_is_not_gate_closed() -> None:
    assert not gated().is_closed(OUTSIDE)


def test_gate_problem_closes_every_chat() -> None:
    checker = gated(problem=access.OpenedProblem(2, errors.OPENED_NO_ENTRY))
    assert all(checker.is_closed(c) for c in (ANNA, SAVED, OUTSIDE))
    assert checker.filter([ANNA, SAVED]) == []
    with pytest.raises(errors.OpenedListProblem):
        checker.check(ANNA)


def test_exclusion_problem_is_raised_before_the_gate_problem() -> None:
    broken = access.parse("x\n")
    checker = gated(broken, problem=access.RecordFault("the file is empty"))
    with pytest.raises(errors.ExclusionListProblem):
        checker.try_check(ANNA)


def test_hides_name_by_exclusion_ignores_the_gate() -> None:
    checker = gated()
    assert checker.hides_name(NEW_Y)
    assert not checker.hides_name_by_exclusion(NEW_Y)
    assert not checker.hides_name(ANNA)


def test_no_gate_is_mode_a() -> None:
    checker = Access(ExclusionList())
    assert checker.gate is None
    assert not checker.is_closed(NEW_Y)
    assert checker.check(NEW_Y).chat == NEW_Y
