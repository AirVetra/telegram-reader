"""Spec 071, `person_info` on the server: AC-6 and AC-8 (the call log), AC-12 and AC-16.

@spec: 071-person-card
"""

import logging
from pathlib import Path

import pytest
from call_log_world import FIXED, call, line, lists, read_log
from list_chats_world import HEADER
from person_world import IVAN, SECRET, requested, world
from test_call_log_privacy import file_texts

from tg_reader import errors, link_input
from tg_reader.call_log import CallLog
from tg_reader.server import build_server

README = Path(__file__).parents[1] / "README.md"
ABOUT = "bioCanary, see @secret_plans_test"


async def run(
    tmp_path: Path, chat: str | int, excluded: str = ""
) -> tuple[bool, str, list[str], list[str]]:
    """One call through the real server: (is_error, text, log lines, profile requests)."""
    fake = world(SECRET, about=ABOUT)
    fake.common_chats[IVAN.chat_id].append(SECRET.chat_id)

    async def no_sleep(_: float) -> None:
        return None

    names = [t.name for t in await build_server(lambda _creds: fake).list_tools()]
    log = CallLog(tmp_path / "log", lambda: FIXED, actions=names)
    path = lists(tmp_path, excluded=excluded)
    server = build_server(lambda _creds: fake, no_sleep, path, call_log=log, now=lambda: FIXED)
    is_error, text = await call(server, "person_info", chat=chat)
    return is_error, text, read_log(tmp_path / "log"), requested(fake)


async def test_the_log_has_the_number_and_the_count_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    is_error, text, log, _ = await run(tmp_path, "@ivan_test", f"{SECRET.chat_id}\n")
    assert not is_error and "bioCanary" in text and "Secret Plans" not in text
    assert log == [line("person_info", str(IVAN.chat_id), 2, "ok")]
    places = file_texts(tmp_path / "log") + [r.getMessage() for r in caplog.records]
    planted = ("bioCanary", "Ivan", "ivan_test", "Hiking", "secret_plans")
    assert [word for word in planted if any(word in place for place in places)] == []


async def test_an_excluded_person_is_logged_as_refused(tmp_path: Path) -> None:
    is_error, text, log, sent = await run(tmp_path, IVAN.chat_id, f"{IVAN.chat_id}\n")
    assert (is_error, text) == (True, errors.CHAT_EXCLUDED)
    assert log == [line("person_info", str(IVAN.chat_id), 0, "refused")]
    assert sent == []


@pytest.mark.parametrize("link", ["t.me/ivan_test", "https://t.me/ivan_test"])
async def test_a_link_with_a_name_opens_the_card(tmp_path: Path, link: str) -> None:
    is_error, text, _, _ = await run(tmp_path, link)
    assert not is_error and text.startswith(HEADER) and "Ivan Test" in text


async def test_a_message_link_says_that_the_message_is_not_used(tmp_path: Path) -> None:
    is_error, text, _, _ = await run(tmp_path, "t.me/ivan_test/5")
    assert not is_error
    assert text.endswith("\n\n" + errors.link_message_not_used(5))


@pytest.mark.parametrize("link", ["https://t.me/+abcdefgh", "t.me/joinchat/abcdefgh"])
async def test_an_invite_link_is_refused(tmp_path: Path, link: str) -> None:
    with pytest.raises(errors.InvalidInput) as refusal:
        link_input.parse(link)
    is_error, text, _, sent = await run(tmp_path, link)
    assert (is_error, text) == (True, refusal.value.text)
    assert sent == []


async def test_a_link_of_a_private_group_is_refused(tmp_path: Path) -> None:
    number = str(SECRET.chat_id).removeprefix("-100")
    is_error, text, _, sent = await run(tmp_path, f"t.me/c/{number}/5")
    assert is_error
    assert text == "person_info is for persons only; chat_info is for groups and channels."
    assert sent == []


async def test_the_description_and_the_readme() -> None:
    (tool,) = [t for t in await build_server().list_tools() if t.name == "person_info"]
    assert "Never shows the phone number, birthday or online status of the profile." in (
        tool.description or ""
    )
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    text = README.read_text(encoding="utf-8")
    section = " ".join(text.split("### Who is this person\n")[1].split("\n### ")[0].split())
    for words in ("phone number", "birthday", "last seen", "mcp__telegram-reader__*"):
        assert words in section
