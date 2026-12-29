"""Spec 075, `search_public_chats` with `similar_to`: the channels Telegram names as similar.

@spec: 075-similar-channels
"""

import ast
import datetime
from pathlib import Path
from typing import Any

import pytest
from chat_facts_world import ANNA, GARDEN, NEWS, answer, names, public, world
from list_chats_world import HEADER
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

import tg_reader
from tg_reader import errors as our_errors
from tg_reader.access import Access, parse
from tg_reader.errors import ChatNotFound
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, SimilarChannels
from tg_reader.telegram.reader import TelethonReader

TOOL = "search_public_chats"
REQUEST = "channel_recommendations"
CLOSING = (
    "Telegram chooses these channels by shared subscribers. Nothing was joined. "
    "To read one, use its @name."
)
NONE = "Telegram names no similar channels."
PREMIUM = "Telegram shows the full list only to Premium accounts."
BALCONY = public(-1009000000001, "Balcony Gardens", "balcony_example", 4200)
SEEDS = public(-1009000000002, "Seed Swap News", "seedswap_example", 980)


def similar(*chats: Any, cut: bool = False) -> Any:
    fake = world()
    fake.similar_by[NEWS.chat_id] = SimilarChannels(tuple(chats), cut)
    return fake


async def test_the_answer_of_the_spec(tmp_path: Path) -> None:
    fake = similar(BALCONY, SEEDS)
    failed, text = await answer(fake, tmp_path, TOOL, similar_to=NEWS.chat_id)
    assert not failed, text
    assert text == (
        f"{HEADER}\n"
        "-1009000000001  channel  Balcony Gardens  @balcony_example  not joined  "
        "4200 subscribers\n"
        "-1009000000002  channel  Seed Swap News  @seedswap_example  not joined  "
        f"980 subscribers\n\n{CLOSING}"
    )
    assert [c for c in fake.calls if c[0] == REQUEST] == [(REQUEST, (NEWS.chat_id,))]


@pytest.mark.parametrize(
    "given", ["@city_news_test", "https://t.me/city_news_test", "t.me/city_news_test/5"]
)
async def test_by_name_and_link(tmp_path: Path, given: str) -> None:
    fake = similar(BALCONY)
    failed, text = await answer(fake, tmp_path, TOOL, similar_to=given)
    assert not failed and "@balcony_example" in text, text
    assert names(fake).count(REQUEST) == 1


async def test_a_joined_channel_is_without_not_joined(tmp_path: Path) -> None:
    fake = similar(public(NEWS.chat_id, "City News Test", "city_news_test", 9))
    fake.similar_by[GARDEN.chat_id] = SimilarChannels((), False)
    _, text = await answer(fake, tmp_path, TOOL, similar_to=NEWS.chat_id)
    assert "City News Test  @city_news_test  9 subscribers" in text


async def test_an_excluded_channel_is_refused_without_a_request(tmp_path: Path) -> None:
    fake = similar(BALCONY)
    said = await answer(fake, tmp_path, TOOL, f"{NEWS.chat_id}\n", similar_to=NEWS.chat_id)
    assert said == (True, our_errors.CHAT_EXCLUDED)
    assert REQUEST not in names(fake)


async def test_excluded_results_are_neither_shown_nor_counted(tmp_path: Path) -> None:
    fake = similar(BALCONY, SEEDS)
    excluded = f"{BALCONY.chat.chat_id}\n"
    _, text = await answer(fake, tmp_path, TOOL, excluded, similar_to=NEWS.chat_id, limit=1)
    assert "Balcony" not in text and "more w" not in text and "Seed Swap" in text
    both = f"{BALCONY.chat.chat_id}\n{SEEDS.chat.chat_id}\n"
    hidden = await answer(similar(BALCONY, SEEDS), tmp_path, TOOL, both, similar_to=NEWS.chat_id)
    empty = await answer(similar(), tmp_path, TOOL, similar_to=NEWS.chat_id)
    assert hidden == empty == (False, NONE)


async def test_limit_and_the_count_of_the_rest(tmp_path: Path) -> None:
    fake = similar(BALCONY, SEEDS)
    _, text = await answer(fake, tmp_path, TOOL, similar_to=NEWS.chat_id, limit=1)
    assert "Seed Swap" not in text and "1 more was found; ask with a larger limit." in text


async def test_a_part_of_the_list_has_no_number(tmp_path: Path) -> None:
    fake = similar(BALCONY, cut=True)
    _, text = await answer(fake, tmp_path, TOOL, similar_to=NEWS.chat_id)
    assert PREMIUM in text and "more w" not in text


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ({}, "ONE"),
        ({"words": "news", "similar_to": NEWS.chat_id}, "ONE"),
        ({"words": "", "similar_to": NEWS.chat_id}, "ONE"),
        ({"similar_to": GARDEN.chat_id}, "KIND"),
        ({"similar_to": ANNA.chat_id}, "KIND"),
        ({"similar_to": NEWS.chat_id, "limit": 0}, "LIMIT"),
        ({"similar_to": "https://t.me/+AbCdEfGh"}, "INVITE"),
    ],
)
async def test_refusals_send_no_recommendation_request(
    tmp_path: Path, args: dict[str, object], said: str
) -> None:
    fake = similar(BALCONY)
    expected = {
        "ONE": our_errors.WORDS_OR_SIMILAR,
        "KIND": our_errors.SIMILAR_CHANNELS_ONLY,
        "LIMIT": our_errors.ASK_PUBLIC_CHATS,
        "INVITE": our_errors.INVITE_OR_PHONE_LINK,
    }[said]
    assert await answer(fake, tmp_path, TOOL, **args) == (True, expected)
    assert REQUEST not in names(fake) and "search_public_chats" not in names(fake)


async def test_telegram_refuses_the_channel(tmp_path: Path) -> None:
    fake = similar(BALCONY)
    fake.errors[REQUEST] = our_errors.InvalidInput(our_errors.SIMILAR_REFUSED)
    said = await answer(fake, tmp_path, TOOL, similar_to=NEWS.chat_id)
    assert said == (True, our_errors.SIMILAR_REFUSED)


async def test_the_descriptions_name_the_input() -> None:
    tools = {t.name: t for t in await build_server().list_tools()}
    tool = tools[TOOL]
    assert "similar_to" in tool.input_schema["properties"]
    assert not tool.input_schema.get("required")
    assert "Nothing is joined" in (tool.description or "")


# --- the reader: one request, always with a channel ------------------------------------------

T0 = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
CHANNEL = ChatInfo(-1000000000075, ChatKind.CHANNEL, "City News Test", None, False)
PEER = types.InputPeerChannel(75, 9)


class Stub(TelegramClient):  # type: ignore[misc]
    def __init__(self, reply: Any) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.reply = reply
        self.requests: list[Any] = []

    async def __call__(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _channel(number: int, username: str | None) -> types.Channel:
    return types.Channel(
        id=number,
        title=f"Test {number}",
        photo=types.ChatPhotoEmpty(),
        date=T0,
        access_hash=9,
        username=username,
        broadcast=True,
        participants_count=5,
    )


def _readable() -> Any:
    return Access(parse("")).check(CHANNEL)


async def test_one_request_with_the_channel() -> None:
    client = Stub(types.messages.Chats([_channel(1, "one_test"), _channel(2, None)]))
    reader = TelethonReader(client)
    reader._peers[CHANNEL.chat_id] = PEER
    found = await reader.channel_recommendations(_readable())
    (request,) = client.requests
    assert isinstance(request, functions.channels.GetChannelRecommendationsRequest)
    assert request.channel == types.InputChannel(75, 9)
    assert [c.chat.username for c in found.chats] == ["one_test"]
    assert not found.cut


async def test_a_slice_with_more_is_cut() -> None:
    client = Stub(types.messages.ChatsSlice(count=30, chats=[_channel(1, "one_test")]))
    reader = TelethonReader(client)
    reader._peers[CHANNEL.chat_id] = PEER
    assert (await reader.channel_recommendations(_readable())).cut


async def test_without_a_peer_nothing_is_sent() -> None:
    client = Stub(None)
    with pytest.raises(ChatNotFound):
        await TelethonReader(client).channel_recommendations(_readable())
    assert client.requests == []


@pytest.mark.parametrize("error", [errors.ChannelInvalidError, errors.ChannelPrivateError])
async def test_the_reader_maps_the_refusal(error: type[Exception]) -> None:
    client = Stub(error(request=None))
    reader = TelethonReader(client)
    reader._peers[CHANNEL.chat_id] = PEER
    with pytest.raises(our_errors.InvalidInput) as caught:
        await reader.channel_recommendations(_readable())
    assert caught.value.text == our_errors.SIMILAR_REFUSED


def test_no_source_builds_the_request_without_a_channel() -> None:
    """Without `channel` Telegram answers for all joined channels: that is never sent."""
    built = 0
    for path in Path(tg_reader.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith(
                "GetChannelRecommendationsRequest"
            ):
                built += 1
                keywords = {k.arg: k.value for k in node.keywords}
                assert set(keywords) == {"channel"}, path
                assert not isinstance(keywords["channel"], ast.Constant), path
    assert built == 1
