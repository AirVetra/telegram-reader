"""Spec 015: the `status` line "Access mode: ..." (tech spec 2.7 row 12) and `tg-reader dialogs`
(rows 9 and 10): "waiting" in the owner's terminal, closed chats left out for a program."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fakes import FAKE_USER_ID, FakeTelegram

from tg_reader import errors, secrets_store
from tg_reader.commands import dialogs, status
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind

CHAT_ANNA = ChatInfo(42, ChatKind.PERSON, "Anna Test", None, False)
CHAT_NEW = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)
SIGNED = Credentials(api_id=1, api_hash="h" * 32, session="secret-session-string")


def run_status(tmp_path: Path, opened: str | None, *, explicit: bool) -> int:
    secrets_store.save(SIGNED)
    if opened is not None:
        (tmp_path / "opened-chats.txt").write_text(opened, encoding="utf-8")

    async def no_sleep(_: float) -> None:
        return None

    path = tmp_path / "excluded-chats.txt" if explicit else None
    return status.run(lambda _: FakeTelegram(), no_sleep, exclusion_path=path)


def tail(capsys: pytest.CaptureFixture[str]) -> list[str]:
    # changed on purpose by spec 020: the last line is now "Call log: ok" (tests/test_status.py
    # checks it), so the lines of this file's checks end one line earlier
    # changed on purpose by spec 030: the Premium line is the fourth, so they start one later
    return capsys.readouterr().out.splitlines()[5:-1]


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("opened", [None, "", "mode: open\nbad line\n"])
def test_status_shows_mode_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], opened: str | None, explicit: bool
) -> None:
    assert run_status(tmp_path, opened, explicit=explicit) == 0
    assert tail(capsys) == ["Access mode: open"]


def test_status_shows_mode_review(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_status(tmp_path, "mode: review\n7\n", explicit=True) == 0
    # changed on purpose by spec 015: review mode seeds the record, so "Review day" follows
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert tail(capsys) == ["Access mode: review", f"Review day: {today}"]


def test_status_shows_review_and_the_entry_mistake(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_status(tmp_path, "mode: review\nAnna Test\n", explicit=True) == 0
    assert tail(capsys) == [
        "Access mode: review",
        errors.opened_problem(2, errors.OPENED_NO_ENTRY),
    ]


def test_status_shows_the_mode_line_mistake_instead(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_status(tmp_path, "\nmode: strict\n", explicit=True) == 0
    assert tail(capsys) == [
        'The list of opened chats has a mistake in line 2: the mode is not "open" or "review".'
    ]


def test_status_seeds_with_empty_exclusion_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(SIGNED)
    (tmp_path / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [CHAT_ANNA, CHAT_NEW]

    async def no_sleep(_: float) -> None:
        return None

    path = tmp_path / "excluded-chats.txt"  # no exclusion list at all
    assert status.run(lambda _: fake, no_sleep, exclusion_path=path) == 0
    assert "list_dialogs" in [name for name, _ in fake.calls]
    record = json.loads((tmp_path / "known-chats.json").read_text(encoding="utf-8"))
    assert record["chats"] == [-1001, 42]
    assert record["account"] == FAKE_USER_ID
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert tail(capsys) == ["Access mode: review", f"Review day: {today}"]


def test_status_prints_the_record_problem_and_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "known-chats.json").write_bytes(b"")
    assert run_status(tmp_path, "mode: review\n", explicit=True) == 0
    assert tail(capsys)[1:] == [errors.record_problem("the file is empty")]


def test_status_without_review_mode_writes_no_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_status(tmp_path, None, explicit=True) == 0
    assert not (tmp_path / "known-chats.json").exists()
    assert tail(capsys) == ["Access mode: open"]


def test_status_no_seed_with_an_opened_list_mistake(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_status(tmp_path, "mode: review\nAnna Test\n", explicit=True) == 0
    assert not (tmp_path / "known-chats.json").exists()
    assert not any(line.startswith("Review day") for line in tail(capsys))


CHAT_OLD = ChatInfo(42, ChatKind.PERSON, "Anna Test", None, False)
CHAT_NEW_Y = ChatInfo(-1002, ChatKind.GROUP, "New Client Y", None, False)
LINE_ANNA = "42  person  Anna Test"
LINE_NEW_Y = "-1002  group  New Client Y"
LINE_X = "-1001  group  Client Project X"


def run_dialogs(fake: FakeTelegram, tmp_path: Path, *, owner: bool) -> int:
    return dialogs.run(
        lambda _: fake,
        exclusion_path=tmp_path / "excluded-chats.txt",
        owner_mode=lambda: owner,
    )


def seeded_with_new(tmp_path: Path) -> FakeTelegram:
    secrets_store.save(SIGNED)
    (tmp_path / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
    first = FakeTelegram()
    first.dialogs = [CHAT_OLD, CHAT_NEW]
    assert (
        dialogs.run(
            lambda _: first,
            exclusion_path=tmp_path / "excluded-chats.txt",
            owner_mode=lambda: False,
        )
        == 0
    )  # the first request seeds the record
    fake = FakeTelegram()
    fake.dialogs = [CHAT_OLD, CHAT_NEW, CHAT_NEW_Y]
    return fake


def test_dialogs_owner_marks_waiting(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Functional 2.3: "New Client Y" is marked waiting and "Anna Test" is not."""
    fake = seeded_with_new(tmp_path)
    capsys.readouterr()
    assert run_dialogs(fake, tmp_path, owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        LINE_ANNA,
        LINE_X,
        LINE_NEW_Y + "  waiting",
        "3 chats, 1 waiting",
    ]


def test_dialogs_excluded_chat_never_also_says_waiting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = seeded_with_new(tmp_path)
    (tmp_path / "excluded-chats.txt").write_text(f"{CHAT_NEW_Y.chat_id}\n", encoding="utf-8")
    capsys.readouterr()
    assert run_dialogs(fake, tmp_path, owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        LINE_ANNA,
        LINE_X,
        LINE_NEW_Y + "  excluded",
        "3 chats, 1 excluded",
    ]


def test_dialogs_footer_counts_excluded_and_waiting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = seeded_with_new(tmp_path)
    fake.dialogs.append(ChatInfo(-1003, ChatKind.GROUP, "New Client Z", None, False))
    (tmp_path / "excluded-chats.txt").write_text(f"{CHAT_NEW.chat_id}\n", encoding="utf-8")
    capsys.readouterr()
    assert run_dialogs(fake, tmp_path, owner=True) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "4 chats, 1 excluded, 2 waiting"


def test_dialogs_program_leaves_out_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Functional 2.3: a program does not see "New Client Y"; no mark, no count."""
    fake = seeded_with_new(tmp_path)
    capsys.readouterr()
    assert run_dialogs(fake, tmp_path, owner=False) == 0
    assert capsys.readouterr().out.splitlines() == [LINE_ANNA, LINE_X, "2 chats"]


def test_dialogs_gate_problem_owner_sees_text_above_unmarked_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(SIGNED)
    (tmp_path / "opened-chats.txt").write_text("mode: review\nAnna Test\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [CHAT_OLD, CHAT_NEW_Y]
    assert run_dialogs(fake, tmp_path, owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        errors.opened_problem(2, errors.OPENED_NO_ENTRY),
        LINE_ANNA,
        LINE_NEW_Y,
        "2 chats",
    ]


def test_dialogs_gate_problem_program_gets_text_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(SIGNED)
    (tmp_path / "opened-chats.txt").write_text("mode: review\nAnna Test\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [CHAT_OLD]
    assert run_dialogs(fake, tmp_path, owner=False) == 1
    assert capsys.readouterr().out == errors.opened_problem(2, errors.OPENED_NO_ENTRY) + "\n"


def test_dialogs_mode_a_marks_nothing_waiting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(SIGNED)
    fake = FakeTelegram()
    fake.dialogs = [CHAT_OLD, CHAT_NEW_Y]
    assert run_dialogs(fake, tmp_path, owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [LINE_ANNA, LINE_NEW_Y, "2 chats"]
    assert not (tmp_path / "known-chats.json").exists()


def test_status_prints_no_closed_count(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Closed chats are counted nowhere Claude can see: status is the same with and without them."""
    plain = seeded_with_new(tmp_path)  # seeded record; "New Client Y" is not known
    assert plain.dialogs[-1] is CHAT_NEW_Y
    capsys.readouterr()
    assert (
        status.run(lambda _: plain, _no_sleep, exclusion_path=tmp_path / "excluded-chats.txt") == 0
    )
    with_closed = capsys.readouterr().out
    other = FakeTelegram()
    other.dialogs = [CHAT_OLD, CHAT_NEW]
    assert (
        status.run(lambda _: other, _no_sleep, exclusion_path=tmp_path / "excluded-chats.txt") == 0
    )
    assert capsys.readouterr().out == with_closed
    assert "waiting" not in with_closed and "closed" not in with_closed.lower()


async def _no_sleep(_: float) -> None:
    return None
