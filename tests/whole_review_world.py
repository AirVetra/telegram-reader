"""A Telethon client stub for the spec 054 tests: the real `TelethonReader`, Telethon's real
message and dialog rules, the real tools, no network. Synthetic names only.

Only the answers to Telegram requests are made up. They follow what the project knows about
Telegram: `messages.search` takes `max_date` as an inclusive upper date (spec 042), history
takes `offset_date` as an exclusive one, and Telethon skips an upgraded group only when it is
asked to (`ignore_migrated`).
"""

import datetime
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from mcp.types import CallToolResult, TextContent
from readable_world import CREDS, NOW, OWNER, SENDER, _no_sleep
from telethon import utils
from telethon.client.messages import _MessagesIter
from telethon.errors import MsgIdInvalidError
from telethon.tl import functions, types
from telethon.tl.custom import Message as CustomMessage

from tg_reader import access, secrets_store
from tg_reader.server import build_server
from tg_reader.telegram.reader import TelethonReader

secrets_store.forbid_real_keychain()


def group(number: int = 10, title: str = "Family Test", **fields: Any) -> types.Chat:
    """A basic group; its chat number is `-number`."""
    return types.Chat(
        id=number,
        title=title,
        photo=types.ChatPhotoEmpty(),
        participants_count=3,
        date=NOW,
        version=1,
        **fields,
    )


def upgraded_group(number: int, channel: int, title: str = "Family Test") -> types.Chat:
    """What Telegram keeps of a basic group after it made a supergroup of it."""
    return group(number, title, deactivated=True, migrated_to=types.InputChannel(channel, 1))


def supergroup(number: int = 20, title: str = "Family Test", **fields: Any) -> types.Channel:
    """A supergroup; its chat number is `-100…number`."""
    fields.setdefault("megagroup", True)
    return types.Channel(
        id=number,
        title=title,
        photo=types.ChatPhotoEmpty(),
        date=NOW,
        access_hash=1,
        **fields,
    )


def marked(number: int) -> int:
    """The chat number of a channel or supergroup."""
    return -1_000_000_000_000 - number


def text_message(
    mid: int,
    chat: Any,
    text: str = "",
    *,
    when: datetime.datetime | None = None,
    reply: types.MessageReplyHeader | None = None,
    sender: int = 7,
    entities: list[Any] | None = None,
) -> CustomMessage:
    """One message of `chat` (an entity) from "Anna Test", `mid` seconds before `NOW`."""
    return CustomMessage(
        id=mid,
        peer_id=utils.get_peer(chat),
        date=when or NOW - datetime.timedelta(seconds=10_000 - mid),
        message=text or f"note {mid}",
        from_id=types.PeerUser(sender),
        reply_to=reply,
        entities=entities,
    )


class Telegram:
    """`chats`: the entities of the chat list, in order. `histories`: chat number -> its
    messages, newest first. `topics`: forum chat number -> topic number -> name."""

    def __init__(
        self,
        chats: Sequence[Any],
        histories: dict[int, list[Any]] | None = None,
        *,
        topics: dict[int, dict[int, str]] | None = None,
        refuse_replies: bool = False,
        answer: Callable[[Any], Any] | None = None,
    ) -> None:
        self.chats = list(chats)
        self.histories = histories or {}
        self.topics = topics or {}
        self.refuse_replies = refuse_replies
        self.answer = answer  # a test's own answer to a request, `None` to use the usual one
        self.requests: list[Any] = []
        # Spec 055: what `messages.getChats` returns for a basic group, by its number without
        # the minus: an entity, or an error to raise. An unscripted number: no such group.
        self.groups: dict[int, Any] = {}
        self.unread: dict[int, int] = {}  # chat number -> unread messages
        self.last_messages: dict[int, Any] = {}  # a dialog's newest message, if it matters
        self.client = self._client()

    def asked(self, kind: str) -> int:
        """How many requests of this type were sent."""
        return sum(type(request).__name__ == kind for request in self.requests)

    async def call(self, tool: str, **arguments: Any) -> str:
        """One tool call through the real server and reader; the answer text."""
        secrets_store.save(CREDS)
        server = build_server(lambda _creds: TelethonReader(self.client), _no_sleep)
        result = await server.call_tool(tool, arguments)
        assert isinstance(result, CallToolResult)
        block = result.content[0]
        assert isinstance(block, TextContent)
        return block.text

    def _dialog(self, entity: Any) -> MagicMock:
        dialog = MagicMock()
        dialog.entity = entity
        dialog.id = utils.get_peer_id(entity)
        dialog.name = utils.get_display_name(entity)
        dialog.unread_count = self.unread.get(dialog.id, 0)
        dialog.unread_mentions_count = 0
        dialog.date = NOW
        dialog.message = self.last_messages.get(dialog.id)
        dialog.dialog = MagicMock(unread_mark=None, notify_settings=None, read_inbox_max_id=0)
        return dialog

    def _iter_dialogs(self, *, folder: int, ignore_migrated: bool = False) -> AsyncIterator[Any]:
        async def gen() -> AsyncIterator[Any]:
            for entity in self.chats if folder == 0 else []:
                if ignore_migrated and getattr(entity, "migrated_to", None) is not None:
                    continue  # as Telethon does
                yield self._dialog(entity)

        return gen()

    def _iter_messages(self, peer: Any, limit: int | None = None, **kwargs: Any) -> Any:
        options = {
            "offset_id": 0,
            "min_id": 0,
            "max_id": 0,
            "from_user": None,
            "offset_date": None,
            "add_offset": 0,
            "filter": None,
            "search": None,
            "reply_to": None,
            "scheduled": False,
        } | kwargs
        return _MessagesIter(self.client, limit, entity=peer, **options)

    def _page(self, found: list[Any], limit: int) -> Any:
        fields = {"chats": [c for c in self.chats], "users": [SENDER, OWNER], "topics": []}
        if len(found) <= limit:
            return types.messages.Messages(messages=found, **fields)
        return types.messages.MessagesSlice(count=len(found), messages=found[:limit], **fields)

    def _history(self, request: Any) -> list[Any]:
        return list(self.histories.get(utils.get_peer_id(request.peer), []))

    def _window(self, found: list[Any], request: Any) -> list[Any]:
        """Telegram's `offset_id` and `add_offset` on a list that is newest first; a negative
        `add_offset` reaches the messages that are newer than `offset_id`."""
        if not request.offset_id:
            return found
        older = sum(m.id >= request.offset_id for m in found)
        start = older + getattr(request, "add_offset", 0)
        end = start + request.limit if start < older else len(found)
        return found[max(start, 0) : max(end, 0)]

    async def _request(self, request: Any) -> Any:
        self.requests.append(request)
        if self.answer is not None and (answered := self.answer(request)) is not None:
            return answered
        match request:
            case functions.messages.GetDialogFiltersRequest():
                return types.messages.DialogFilters(filters=[], tags_enabled=False)
            case functions.messages.GetChatsRequest():
                found = [self.groups.get(n, types.ChatEmpty(id=n)) for n in request.id]
                for item in found:
                    if isinstance(item, BaseException):
                        raise item
                return types.messages.Chats(chats=found)
            case functions.messages.GetForumTopicsByIDRequest():
                names = self.topics.get(utils.get_peer_id(request.peer), {})
                return MagicMock(topics=[_topic(n, names[n]) for n in request.topics if n in names])
            case functions.messages.GetForumTopicsRequest():
                names = self.topics.get(utils.get_peer_id(request.peer), {})
                after = [n for n in sorted(names) if n > request.offset_topic]
                page = after[: request.limit]
                return MagicMock(
                    topics=[_topic(n, names[n]) for n in page], count=len(names), messages=[]
                )
            case functions.messages.GetHistoryRequest():
                found = self._history(request)
                if request.offset_date and not request.offset_id:
                    found = [m for m in found if m.date < request.offset_date]
                return self._page(self._window(found, request), request.limit)
            case functions.messages.SearchRequest():
                found = [m for m in self._history(request) if request.q in (m.message or "")]
                if request.max_date:
                    found = [m for m in found if m.date <= request.max_date]
                return self._page(self._window(found, request), request.limit)
            case functions.messages.GetRepliesRequest():
                if self.refuse_replies:
                    raise MsgIdInvalidError(request)
                found = [
                    m
                    for m in self._history(request)
                    if request.msg_id
                    in (
                        getattr(m.reply_to, "reply_to_top_id", None),
                        getattr(m.reply_to, "reply_to_msg_id", None),
                    )
                ]
                return self._page(self._window(found, request), request.limit)
        raise AssertionError(f"unexpected request {type(request).__name__}")

    def _client(self) -> MagicMock:
        client = MagicMock()
        client.side_effect = self._request
        client.iter_dialogs = MagicMock(side_effect=self._iter_dialogs)
        client.iter_messages = MagicMock(side_effect=self._iter_messages)

        async def input_entity(value: Any) -> Any:
            return value

        async def peer_id(value: Any) -> int:
            return int(utils.get_peer_id(value))

        client.get_input_entity = input_entity
        client.get_peer_id = peer_id
        client.connect = AsyncMock()
        client.disconnect = AsyncMock()
        client.is_user_authorized = AsyncMock(return_value=True)
        client.get_me = AsyncMock(
            return_value=types.User(id=100, first_name="Owner", access_hash=1)
        )
        return client


def _topic(number: int, name: str) -> Any:
    topic = MagicMock(spec=types.ForumTopic)
    topic.id = number
    topic.title = name
    topic.top_message = number
    topic.closed = False
    topic.short = False
    topic.unread_count = 0
    topic.unread_mentions_count = 0
    topic.hidden = False
    return topic


def exclude(lines: str) -> None:
    """Write the exclusion list of this test."""
    path = access.default_path()
    assert path is not None
    path.write_text(lines, encoding="utf-8")


def numbers(text: str) -> list[int]:
    """The message numbers of an answer."""
    return [int(line[1:].split()[0]) for line in text.split("\n") if line.startswith("#")]


def readme_words() -> str:
    """The README as one line: its lines are wrapped, so a sentence can cross a line end."""
    readme = Path(__file__).resolve().parents[1] / "README.md"
    return " ".join(readme.read_text(encoding="utf-8").split())
