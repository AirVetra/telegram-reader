"""`tg-reader dialogs`: topic lines under forum groups, owner's terminal only (spec 018, 2.8)."""

from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic

from tg_reader import secrets_store
from tg_reader.commands import dialogs
from tg_reader.errors import TgError
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind

FORUM = ChatInfo(-1001234567890, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
PLAIN = ChatInfo(-1001234567891, ChatKind.SUPERGROUP, "Plain Group", None, False)
ANNA = ChatInfo(5, ChatKind.PERSON, "Anna Test", None, False)
TOPICS = {3: FakeTopic("Medical"), 1: FakeTopic("General"), 2: FakeTopic("Trips")}


def fake_world() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [ANNA, FORUM, PLAIN]
    fake.topics = {FORUM.chat_id: dict(TOPICS)}
    return fake


def run_with(fake: FakeTelegram, tmp_path: Path, list_text: str, *, owner: bool) -> int:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    path = tmp_path / "excluded-chats.txt"
    path.write_text(list_text, encoding="utf-8")

    async def no_sleep(_: float) -> None:
        return None

    return dialogs.run(lambda _: fake, no_sleep, exclusion_path=path, owner_mode=lambda: owner)


def test_owner_mode_lists_topics_under_the_forum_group_by_number(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_with(fake_world(), tmp_path, "# nothing\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        "5  person  Anna Test",
        "-1001234567890  supergroup  Family Forum",
        "    topic 1  General",
        "    topic 2  Trips",
        "    topic 3  Medical",
        "-1001234567891  supergroup  Plain Group",
        "3 chats",
    ]


def test_owner_mode_marks_an_excluded_topic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_with(fake_world(), tmp_path, "topic: -1001234567890 3 Medical\n", owner=True) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1:5] == [
        "-1001234567890  supergroup  Family Forum",
        "    topic 1  General",
        "    topic 2  Trips",
        "    topic 3  Medical  excluded",
    ]


def test_owner_mode_an_excluded_group_still_lists_its_topics(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_with(fake_world(), tmp_path, "-1001234567890 Family Forum\n", owner=True) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1:5] == [
        "-1001234567890  supergroup  Family Forum  excluded",
        "    topic 1  General",
        "    topic 2  Trips",
        "    topic 3  Medical",
    ]
    assert lines[-1] == "3 chats, 1 excluded"


def test_owner_mode_a_failed_topics_request_prints_a_fixed_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = fake_world()
    fake.errors["forum_topics"] = TgError("ChannelPrivateSecretText")
    assert run_with(fake, tmp_path, "# nothing\n", owner=True) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[1:3] == [
        "-1001234567890  supergroup  Family Forum",
        dialogs.TOPICS_UNREADABLE,
    ]
    assert "Secret" not in out


def test_program_mode_shows_no_topic_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = fake_world()
    assert run_with(fake, tmp_path, "# nothing\n", owner=False) == 0
    assert capsys.readouterr().out.splitlines() == [
        "5  person  Anna Test",
        "-1001234567890  supergroup  Family Forum",
        "-1001234567891  supergroup  Plain Group",
        "3 chats",
    ]
    assert "forum_topics" not in [name for name, _ in fake.calls]
