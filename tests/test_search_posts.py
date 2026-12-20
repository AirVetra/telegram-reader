"""`service.search_public_posts`, one page: input checks, access, mapping, check order."""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import (
    ExclusionListProblem,
    InvalidInput,
    NotSignedIn,
    Offline,
    SessionEnded,
    SignInInvalid,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    MessageInfo,
    PostHit,
    PostsCursor,
    PostsPage,
)
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 11, 20, 14, 5, tzinfo=datetime.UTC)
JOINED = ChatInfo(-1001000000002, ChatKind.CHANNEL, "Test Joined", "test_joined", False)
PUBLIC = ChatInfo(-1001000000003, ChatKind.CHANNEL, "Test Public", "test_public", False)
SECRET = ChatInfo(-1001000000004, ChatKind.CHANNEL, "Test Secret", None, False)


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


def post(chat: ChatInfo, msg_id: int) -> PostHit:
    info = MessageInfo(msg_id, WHEN, chat.name, chat.username, f"#starship {msg_id}")
    return PostHit(chat, WHEN, info)


def fake_with(*hits: PostHit) -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [JOINED]
    fake.posts_pages[None] = PostsPage(hits, PostsCursor(1, None, 1), True)
    return fake


async def run(
    fake: FakeTelegram, path: Path | None = None, hashtag: str = "#starship", limit: int = 20
) -> service.SearchPostsResult:
    return await service.search_public_posts(
        hashtag, limit, lambda _creds: fake, FloodWaiter(no_sleep), path
    )


def list_file(tmp_path: Path, text: str, name: str = "list.txt") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "search_posts_page"]


def ids(result: service.SearchPostsResult) -> list[tuple[int, int]]:
    return [(s.chat.chat_id, s.message.id) for s in result.shown]


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        ("#AI", "AI"),
        ("AI", "AI"),
        ("  #AI  ", "AI"),
        ("#выборы2026", "выборы2026"),
        ("#open_source", "open_source"),
        ("#हिन्दी", "हिन्दी"),  # vowel signs and a virama are combining marks
        ("#café", "café"),  # NFC
    ],
)
def test_valid_hashtags(given: str, sent: str) -> None:
    assert service.validate_public_posts(given, 5) == (sent, 5)


@pytest.mark.parametrize("given", ["", "   ", "\n"])
def test_empty_hashtag(given: str) -> None:
    with pytest.raises(InvalidInput) as info:
        service.validate_public_posts(given, 5)
    assert info.value.text == errors.GIVE_ONE_HASHTAG


@pytest.mark.parametrize("given", ["EU AI rules", "#AI #ML", "#", "#a-b", "##AI", "a.b", "#AI!"])
def test_not_one_hashtag(given: str) -> None:
    with pytest.raises(InvalidInput) as info:
        service.validate_public_posts(given, 5)
    assert info.value.text == errors.GIVE_ONE_HASHTAG_NO_WORDS


def test_limit_checks() -> None:
    with pytest.raises(InvalidInput) as info:
        service.validate_public_posts("#AI", 0)
    assert info.value.text == errors.ASK_FOR_ONE_RESULT
    assert service.validate_public_posts("#AI", 500) == ("AI", 50)


async def test_hashtag_goes_to_the_port_without_hash_and_result_shows_it_as_given() -> None:
    fake = fake_with(post(PUBLIC, 9))
    result = await run(fake, hashtag=" #StarShip ")
    assert calls(fake) == [("StarShip", None, service.PAGE_SIZE)]
    assert result.tag == "#StarShip"


async def test_links_not_joined_and_joined_flags() -> None:
    result = await run(fake_with(post(PUBLIC, 9), post(JOINED, 4)))
    assert ids(result) == [(PUBLIC.chat_id, 9), (JOINED.chat_id, 4)]
    assert [s.chat.joined for s in result.shown] == [False, True]
    assert [s.message.link for s in result.shown] == [
        "https://t.me/test_public/9",
        "https://t.me/test_joined/4",
    ]
    assert [s.resume.skip for s in result.shown] == [1, 2]


async def test_unnumbered_username_gives_a_private_style_link() -> None:
    result = await run(fake_with(post(SECRET, 3)))
    assert result.shown[0].message.link == "https://t.me/c/1000000004/3"


async def test_excluded_by_number_is_dropped_and_takes_no_place(tmp_path: Path) -> None:
    hits = (post(SECRET, 1), post(PUBLIC, 2), post(SECRET, 3), post(JOINED, 4))
    path = list_file(tmp_path, f"{SECRET.chat_id} secret\n")
    result = await run(fake_with(*hits), path, limit=2)
    assert ids(result) == [(PUBLIC.chat_id, 2), (JOINED.chat_id, 4)]
    assert "Secret" not in repr(result)


async def test_excluded_by_a_folder_list(tmp_path: Path) -> None:
    fake = fake_with(post(SECRET, 1), post(PUBLIC, 2))
    fake.folders = [FolderRule("Work", included_ids=frozenset({SECRET.chat_id}))]
    result = await run(fake, list_file(tmp_path, "folder: Work\n"))
    assert ids(result) == [(PUBLIC.chat_id, 2)]


async def test_folder_type_channels_excludes_every_channel(tmp_path: Path) -> None:
    fake = fake_with(post(SECRET, 1), post(PUBLIC, 2), post(JOINED, 3))
    fake.folders = [FolderRule("Feeds", broadcasts=True)]
    result = await run(fake, list_file(tmp_path, "folder: Feeds\n"))
    assert result.shown == ()


async def test_limit_stops_at_the_asked_number() -> None:
    hits = tuple(post(PUBLIC, n) for n in range(1, 8))
    assert len((await run(fake_with(*hits), limit=3)).shown) == 3


async def test_session_ended_clears_the_session() -> None:
    fake = fake_with(post(PUBLIC, 1))
    fake.errors["search_posts_page"] = SessionEnded("x")
    with pytest.raises(SignInInvalid):
        await run(fake)
    creds = secrets_store.load()
    assert creds is not None
    assert creds.session is None


async def test_bad_hashtag_and_limit_come_before_any_connection() -> None:
    secrets_store.delete()
    fake = fake_with()
    with pytest.raises(InvalidInput) as info:
        await run(fake, hashtag="EU AI rules", limit=0)
    assert info.value.text == errors.GIVE_ONE_HASHTAG_NO_WORDS
    with pytest.raises(InvalidInput) as info:
        await run(fake, limit=0)
    assert info.value.text == errors.ASK_FOR_ONE_RESULT
    assert fake.calls == []


async def test_check_order_after_the_arguments(tmp_path: Path) -> None:
    broken = list_file(tmp_path, "nonsense\n")
    unknown_folder = list_file(tmp_path, "folder: Nope\n", "folder.txt")
    secrets_store.delete()
    with pytest.raises(NotSignedIn):
        await run(fake_with(), broken)
    secrets_store.save(CREDS)
    fake = fake_with()
    fake.errors["connect"] = Offline("x")
    with pytest.raises(ExclusionListProblem):
        await run(fake, broken)
    assert fake.calls == []
    fake = fake_with()
    fake.errors["connect"] = Offline("x")
    fake.me = None
    with pytest.raises(Offline):
        await run(fake, unknown_folder)
    fake = fake_with()
    fake.me = None
    with pytest.raises(SignInInvalid):
        await run(fake, unknown_folder)
    assert "list_folders" not in [name for name, _ in fake.calls]
    secrets_store.save(CREDS)
    fake = fake_with()
    with pytest.raises(ExclusionListProblem):
        await run(fake, unknown_folder)
    assert "search_posts_page" not in [name for name, _ in fake.calls]


def forwarded(chat: ChatInfo, msg_id: int, source: ChatInfo, name: str) -> PostHit:
    info = MessageInfo(
        msg_id,
        WHEN,
        chat.name,
        chat.username,
        "#starship",
        forward=f"forwarded from {name}",
        forward_source=source,
    )
    return PostHit(chat, WHEN, info)


HIDDEN = "forwarded from a hidden sender"
SOURCE = ChatInfo(-1001000000009, ChatKind.CHANNEL, "", None, False)


async def test_forward_from_excluded_chat_by_number_is_hidden(tmp_path: Path) -> None:
    fake = fake_with(forwarded(PUBLIC, 1, SOURCE, "Test Source"))
    result = await run(fake, list_file(tmp_path, f"{SOURCE.chat_id} source\n"))
    assert [s.message.forward for s in result.shown] == [HIDDEN]
    assert "Test Source" not in repr(result)


async def test_forward_from_folder_type_is_hidden(tmp_path: Path) -> None:
    group = ChatInfo(-1001000000010, ChatKind.SUPERGROUP, "", None, False)
    fake = fake_with(forwarded(PUBLIC, 1, group, "Test Group"))
    fake.folders = [FolderRule("Groups", groups=True)]
    result = await run(fake, list_file(tmp_path, "folder: Groups\n"))
    assert [s.message.forward for s in result.shown] == [HIDDEN]


async def test_forward_from_allowed_chat_keeps_its_name(tmp_path: Path) -> None:
    fake = fake_with(forwarded(PUBLIC, 1, SOURCE, "Test Source"))
    result = await run(fake, list_file(tmp_path, f"{SECRET.chat_id} other\n"))
    assert [s.message.forward for s in result.shown] == ["forwarded from Test Source"]


async def test_forward_name_is_cleaned_in_the_block() -> None:
    result = await run(fake_with(forwarded(PUBLIC, 1, SOURCE, "Test\nSource‮")))
    block = formatting.message_block(result.shown[0].message)
    assert "forwarded from Test Source" in block.split("\n")
    assert "‮" not in block


def test_posts_cursor_repr_hides_the_peer() -> None:
    from tg_reader.telegram.models import PostsCursor

    class Peer:
        def __repr__(self) -> str:
            return "InputPeerChannel(channel_id=1234567890123, access_hash=-987654321098765)"

    text = repr(PostsCursor(rate=1, peer=Peer(), offset_id=2))
    assert "1234567890123" not in text and "987654321098765" not in text


async def test_post_first_line_has_no_username_and_no_reply_line() -> None:
    info = MessageInfo(5, WHEN, "Tech News Daily", "tech_news", "#starship", reply_to=3)
    result = await run(fake_with(PostHit(PUBLIC, WHEN, info)))
    text = formatting.search_public_posts_text(result)
    first = next(line for line in text.split("\n") if line.startswith("#5"))
    assert first.endswith("  Tech News Daily")
    assert "(@" not in first
    assert "reply to" not in text


@pytest.mark.parametrize("extra", range(0, 400, 7))
async def test_answer_with_closing_line_stays_within_the_cap(extra: int) -> None:
    tag = "a" * 200
    body = "x" * (1500 + extra)  # the block size decides how much room is left at the cap
    hits = tuple(
        PostHit(PUBLIC, WHEN, MessageInfo(i, WHEN, "Test Public", None, body)) for i in range(1, 60)
    )
    result = await run(fake_with(*hits), hashtag="#" + tag, limit=50)
    text = formatting.search_public_posts_text(result)
    assert "ask for the next part" in text  # the cap cut results, so the closing line is there
    assert len(text) <= formatting.MAX_ANSWER


async def test_forward_source_person_not_in_excluded_folder_keeps_its_name(
    tmp_path: Path,
) -> None:
    person = ChatInfo(77, ChatKind.PERSON, "Test Person", None, False, contact=False)
    bare = ChatInfo(77, ChatKind.PERSON, "", None, False)  # as the post gives it: no contact flag
    fake = fake_with(forwarded(PUBLIC, 1, bare, "Test Person"))
    fake.dialogs = [JOINED, person]
    fake.folders = [FolderRule("Contacts", contacts=True)]
    result = await run(fake, list_file(tmp_path, "folder: Contacts\n"))
    assert [s.message.forward for s in result.shown] == ["forwarded from Test Person"]
