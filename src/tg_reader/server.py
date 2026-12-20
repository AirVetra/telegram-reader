"""The MCP server (tech spec 2.2, 2.3): read-only tools over stdio.

stdout carries the MCP protocol, so nothing here prints; waits go to a stderr logger.
Each call opens a short-lived Telegram client under one lock and disconnects it at the end.
Expected errors are returned as error results with our exact text (a raised exception would
be replaced by the SDK's own wording).
"""

import asyncio
import datetime
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field, ValidationError

from tg_reader import call_log as call_log_module
from tg_reader import errors, formatting, service, waiting
from tg_reader.call_log import CallLog, CallNote, Line, Outcome
from tg_reader.errors import ApiKeysRejected, TgError
from tg_reader.service import ClientFactory
from tg_reader.telegram.reader import connect_client
from tg_reader.waits import FloodWaiter, Sleep

SERVER_NAME = "telegram-reader"
_SENDER = "Only messages from this person or bot, or the owner: chat number or @name"
_WINDOW_BEFORE = "Older messages shown around each result, 0 to 5"
_WINDOW_AFTER = "Newer messages shown around each result, 0 to 5"
_FOLDER = "Only chats of this Telegram folder, by its name"
_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
_log = logging.getLogger("tg_reader")


def _error(text: str) -> CallToolResult:
    return CallToolResult(is_error=True, content=[TextContent(type="text", text=text)])


def _note() -> CallNote:
    """The note of the running call; a tool function called directly gets a throwaway one."""
    return call_log_module.current_note.get() or CallNote()


class _LoggedServer(MCPServer):
    """The one writer of the call log (technical spec 2.5): `call_tool` writes exactly one line
    per call to a registered tool, in a `finally`. Tool bodies only fill the note."""

    _call_log: CallLog
    _now: Callable[[], datetime.datetime]

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        known = {tool.name for tool in await self.list_tools()}
        if name not in known:  # the name is Claude's text: no line
            return await super().call_tool(name, arguments, context)
        note = CallNote()
        token = call_log_module.current_note.set(note)
        outcome, count = Outcome.ERROR, 0
        refused_input = False
        try:
            result = await super().call_tool(name, arguments, context)
            if isinstance(result, CallToolResult) and result.is_error:
                outcome = call_log_module.outcome_for(note.error)
            else:
                outcome, count = Outcome.OK, note.shown
            return result
        except ToolError as exc:
            if type(exc) is ToolError and isinstance(exc.__cause__, ValidationError):
                outcome, refused_input = Outcome.REFUSED, True
            raise
        finally:
            call_log_module.current_note.reset(token)
            chat: int | str = note.chat if note.chat is not None else "-"
            if name == "search_all_chats" and not refused_input:
                chat = "all"  # whatever the outcome (technical spec 2.3)
            elif refused_input:
                chat = "-"
            # `write` never raises OSError: a log error never changes the answer (spec 020 2.7)
            self._call_log.write(Line(self._now(), name, chat, count, outcome))  # type: ignore[arg-type]


def build_server(
    client_factory: ClientFactory = connect_client,
    sleep: Sleep = asyncio.sleep,
    exclusion_path: Path | None = None,
    clock: Callable[[], float] = time.monotonic,
    *,
    call_log: CallLog | None = None,
    now: Callable[[], datetime.datetime] | None = None,
) -> MCPServer:
    server = _LoggedServer(SERVER_NAME)
    server._now = now or datetime.datetime.now
    lock = asyncio.Lock()  # one Telegram client at a time
    cache = service.ChatListCache(clock)  # the dialog pass, 60 s; per server, not global

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def find_chats(
        text: Annotated[str, Field(min_length=1, description="Part of a chat name or @name")],
    ) -> str | CallToolResult:
        """Find the owner's Telegram chats by name or @name; returns chat numbers."""
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.find_chats(
                    text, client_factory, waiter, exclusion_path, cache
                )
                answer = formatting.find_chats_answer(result, text)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in find_chats")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def read_messages(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        limit: Annotated[
            int, Field(ge=1, description="How many messages, newest first (at most 100)")
        ] = 20,
        before_message: Annotated[
            int | None, Field(ge=1, description="Only messages older than this message number")
        ] = None,
        since_hours: Annotated[
            int | None, Field(ge=1, le=8760, description="Only the last N hours")
        ] = None,
        since: Annotated[
            str | None,
            Field(description="Only messages from this date or date-time (ISO 8601, local time)"),
        ] = None,
        topic: Annotated[
            str | int | None,
            Field(description="Topic number, or exact topic name, of a forum group"),
        ] = None,
    ) -> str | CallToolResult:
        """Read the newest messages of one chat by chat number or @name; never marks as read. `topic`: only messages of this topic of a forum group (topic number, or its exact name). Calls, service events, polls, durations and sizes appear as lines."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.read_messages(
                    chat,
                    limit,
                    before_message,
                    since_hours,
                    since,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    note=note,
                    topic=topic,
                )
                answer = formatting.read_messages_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in read_messages")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def read_around(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        message: Annotated[int, Field(description="The message number")],
        messages_before: Annotated[
            int | float, Field(description="How many older messages, 0 to 25")
        ] = 5,
        messages_after: Annotated[
            int | float, Field(description="How many newer messages, 0 to 25")
        ] = 5,
    ) -> str | CallToolResult:
        """Read the messages just before and after one message of a chat (chat number or @name), with that message marked; 5 before and 5 after by default, at most 25 each; excluded chats are refused; never marks as read. Calls, service events, polls, durations and sizes appear as lines."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.read_around(
                    chat,
                    message,
                    messages_before,
                    messages_after,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    note=note,
                )
                answer = formatting.read_around_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in read_around")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def read_replies(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        message: Annotated[int, Field(description="The number of the answered message")],
        limit: Annotated[int | float, Field(description="How many replies, 1 to 100")] = 20,
        before_message: Annotated[
            int | None,
            Field(description="Number from the last line of an earlier answer, for older replies"),
        ] = None,
    ) -> str | CallToolResult:
        """Read the direct replies to one message of a chat (chat number or @name), newest first, with the answered message as the header; 20 by default, at most 100; `before_message` is the number from the last line of an earlier answer; comments under channel posts are not replies; excluded chats are refused; never marks as read. Calls, service events, polls, durations and sizes appear as lines."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.read_replies(
                    chat,
                    message,
                    limit,
                    before_message,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    note=note,
                )
                answer = formatting.read_replies_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in read_replies")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def search_chat(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        words: Annotated[
            str | None, Field(description="Words the messages must all contain")
        ] = None,
        limit: Annotated[
            int, Field(ge=1, description="How many results, newest first (at most 50)")
        ] = 20,
        since_hours: Annotated[
            int | None, Field(ge=1, le=8760, description="Only the last N hours")
        ] = None,
        since: Annotated[
            str | None,
            Field(description="Only messages from this date or date-time (ISO 8601, local time)"),
        ] = None,
        before: Annotated[
            str | None,
            Field(description="Only messages before this moment, such as 2026-11-18 19:42:07"),
        ] = None,
        sender: Annotated[
            str | int | None,
            Field(description=_SENDER),
        ] = None,
        topic: Annotated[
            str | int | None,
            Field(description="Topic number, or exact topic name, of a forum group"),
        ] = None,
        messages_before: Annotated[int | float, Field(description=_WINDOW_BEFORE)] = 0,
        messages_after: Annotated[int | float, Field(description=_WINDOW_AFTER)] = 0,
    ) -> str | CallToolResult:
        """Search one chat for messages that contain all the words; `since_hours` or `since` and `before` (a moment, for the next, older part) limit the period; `sender` (chat number or @name of a person or bot, or the owner by own @name or the Saved Messages chat number; words are then optional); never marks as read. `topic`: only messages of this topic of a forum group (topic number, or its exact name). `messages_before` and `messages_after` (0 to 5, default 0) add the messages around each result, joined per chat, results marked (found); with them at most 10 results. Calls, service events, polls, durations and sizes appear as lines."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.search_chat(
                    chat,
                    words,
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    since_hours,
                    since,
                    before,
                    clock,
                    sender=sender,
                    note=note,
                    topic=topic,
                    messages_before=messages_before,
                    messages_after=messages_after,
                )
                answer = formatting.search_chat_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in search_chat")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def search_all_chats(
        words: Annotated[
            str | None,
            Field(description="Words to search for; optional when a person or bot is the sender"),
        ] = None,
        limit: int = 20,
        chat_type: str | None = None,
        since_hours: Annotated[int | None, Field(ge=1, le=8760)] = None,
        since: str | None = None,
        before: str | None = None,
        sender: Annotated[
            str | int | None,
            Field(description=_SENDER),
        ] = None,
        messages_before: Annotated[int | float, Field(description=_WINDOW_BEFORE)] = 0,
        messages_after: Annotated[int | float, Field(description=_WINDOW_AFTER)] = 0,
        folder: Annotated[str | None, Field(description=_FOLDER)] = None,
    ) -> str | CallToolResult:
        """Search all the owner's chats for messages that contain all the words; `chat_type` is people, groups or channels; `since_hours` or `since` and `before` (a date or date and time) limit the period; `sender` (chat number or @name of a person or bot, or the owner by own @name or the Saved Messages chat number; words are optional with a person or bot as sender, and then it looks in the one-to-one chat and the shared groups; the owner as sender still needs words); excluded chats and public chats not joined are left out; never marks as read. `messages_before` and `messages_after` (0 to 5, default 0) add the messages around each result, joined per chat, results marked (found); with them at most 10 results. `folder`: only chats of this Telegram folder (the name as chat_folders shows it). Calls, service events, polls, durations and sizes appear as lines."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.search_all_chats(
                    words,
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    clock,
                    since=since,
                    before=before,
                    chat_type=chat_type,
                    since_hours=since_hours,
                    sender=sender,
                    messages_before=messages_before,
                    messages_after=messages_after,
                    folder=folder,
                )
                answer = formatting.search_all_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in search_all_chats")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def search_public_posts(
        hashtag: str,
        limit: int = 20,
        next_part: str | None = None,
    ) -> str | CallToolResult:
        """Search public Telegram channels for posts with one hashtag (with or without the #), including channels the owner has not joined; it cannot search by words, never joins a channel and never pays; excluded chats are left out; `next_part` is the mark from the last line of an earlier answer; never marks as read. Calls, service events, polls, durations and sizes appear as lines."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.search_public_posts(
                    hashtag,
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    clock,
                    next_part,
                )
                answer = formatting.search_public_posts_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in search_public_posts")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def unread_chats(
        limit: int = 20,
        chat_type: str | None = None,
        since_hours: int | None = None,
        since: str | None = None,
        include_muted: bool = False,
        folder: Annotated[str | None, Field(description=_FOLDER)] = None,
    ) -> str | CallToolResult:
        """List the owner's chats that have unread messages or are marked unread, newest last message first, with unread count, mentions, last message time, muted and archived; no message text; `chat_type` is people, groups or channels; `since_hours` or `since` limit the period; excluded chats are left out; muted chats are left out unless `include_muted` is true, and the last line then says how many were left out; never marks as read. `folder`: only chats of this Telegram folder (the name as chat_folders shows it)."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.unread_chats(
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    chat_type=chat_type,
                    since_hours=since_hours,
                    since=since,
                    include_muted=include_muted,
                    folder=folder,
                )
                answer = formatting.unread_chats_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in unread_chats")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def unanswered_chats(
        limit: int = 20,
        since_hours: int | None = None,
        since: str | None = None,
        min_waiting_hours: int | None = None,
    ) -> str | CallToolResult:
        """List the owner's one-to-one chats with people where the last message is not the owner's (they wait for an answer), newest last message first, with the time of the last message and the waiting time; 20 by default, at most 100; `since_hours` or `since` limit the period of the last message; `min_waiting_hours` keeps only chats waiting at least that long; bots, groups, channels, Saved Messages, deleted accounts and excluded chats are left out; a missed call is marked ", missed call" (", missed video call") and an answered call does not list the chat; no message text; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.unanswered_chats(
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    since_hours=since_hours,
                    since=since,
                    min_waiting_hours=min_waiting_hours,
                )
                answer = formatting.unanswered_chats_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in unanswered_chats")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def sent_chats(
        limit: int = 20,
        since_hours: int | None = None,
        since: str | None = None,
        not_read_only: bool = False,
    ) -> str | CallToolResult:
        """List the owner's one-to-one chats with people where the last message is the owner's, newest last message first, each with whether the person has read it (not read yet; read with the time; read, time not available); 20 by default, at most 50; `since_hours` or `since` limit the period of the last message; `not_read_only` keeps only messages not read yet; bots, groups, channels, Saved Messages, deleted accounts, service messages and excluded chats are left out; the read time is kept by Telegram for 7 days and a person can hide it; no message text; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.sent_chats(
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    since_hours=since_hours,
                    since=since,
                    not_read_only=not_read_only,
                )
                answer = formatting.sent_chats_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in sent_chats")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def saved_tags() -> str | CallToolResult:
        """List the tags of the owner's Saved Messages with the number of messages that carry each, most messages first; tags need Telegram Premium to be put on; changes nothing; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.saved_tags(
                    client_factory, waiter, exclusion_path, cache, note=note
                )
                answer = formatting.saved_tags_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in saved_tags")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def saved_by_tag(
        tag: Annotated[
            str, Field(description="One tag: its whole label, its name alone or its emoji alone")
        ],
        words: Annotated[
            str | None, Field(description="Words the messages must all contain")
        ] = None,
        limit: Annotated[
            int, Field(description="How many messages, newest first (at most 50)")
        ] = 20,
        before: Annotated[
            str | None,
            Field(description="Only messages before this moment, such as 2026-11-18 19:42:07"),
        ] = None,
    ) -> str | CallToolResult:
        """List the owner's Saved Messages that carry one tag, newest first, each with its tags; the tag is given by its whole label, its name alone or its emoji alone; `words` the messages must all contain (optional); 20 by default, at most 50; `before` (a moment, for the next, older part); tags need Telegram Premium to be put on; changes nothing; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.saved_by_tag(
                    tag,
                    words,
                    limit,
                    before,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    note=note,
                )
                answer = formatting.saved_by_tag_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in saved_by_tag")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def chat_folders() -> str | CallToolResult:
        """List the owner's Telegram folders with the number of chats Claude may see in each, in the order of the Telegram app; folders need no Telegram Premium; an excluded folder is never shown; changes nothing; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.chat_folders(client_factory, waiter, exclusion_path, cache)
                answer = formatting.chat_folders_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in chat_folders")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def folder_chats(folder: str, limit: int = 20) -> str | CallToolResult:
        """List the chats of one of the owner's Telegram folders (the name as chat_folders shows it; case and end spaces ignored), newest last message first, one line per chat as in unread_chats ("unread 0" for a read chat); 20 by default, at most 100; excluded and closed chats are left out; shows no message text (read a chat with read_messages); changes nothing; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.folder_chats(
                    folder, limit, client_factory, waiter, exclusion_path, cache
                )
                answer = formatting.folder_chats_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in folder_chats")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def attachment_text(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        messages: Annotated[
            list[int | float] | None,
            Field(description="1 to 3 message numbers, each a whole number above 0"),
        ] = None,
        start: Annotated[
            int | float | None,
            Field(description="The first character to show, a whole number above 0"),
        ] = None,
    ) -> str | CallToolResult:
        """Read the text of PDF, DOCX and plain text files (txt, md, csv, tsv, json, log) attached to 1 to 3 messages of one chat (chat number or @name; message numbers as shown on the message lines); at most 20 MB per file, 15,000 characters per file per request, `start` reads on; text from pictures and scans, spreadsheets and other types is not read; excluded and closed chats are refused; nothing is saved; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.attachment_text(
                    chat,
                    messages,
                    start,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    note=note,
                )
                answer = formatting.attachment_text_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in attachment_text")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def list_topics(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        limit: Annotated[int | float, Field(description="How many topics, 1 to 100")] = 20,
    ) -> str | CallToolResult:
        """List the topics of a forum group (chat number or @name): number, name, locked, time of the last message, newest first; 20 by default, at most 100; excluded topics are left out; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.list_topics(
                    chat, limit, client_factory, waiter, exclusion_path, cache, note=note
                )
                answer = formatting.list_topics_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in list_topics")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def people_counts(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        days: Annotated[
            int | float | None, Field(description="The last N days, 1 to 366; 30 by default")
        ] = None,
        since: Annotated[str | None, Field(description="Start date, YYYY-MM-DD")] = None,
        until: Annotated[str | None, Field(description="End date, YYYY-MM-DD")] = None,
        rows: Annotated[int | float, Field(description="How many senders to show, 1 to 100")] = 20,
    ) -> str | CallToolResult:
        """Count what each person did in one chat (chat number or @name) over a period (the last 30 days by default, or `days`, or `since` and `until`): messages, replies given and received, reactions received, forwards posted; 20 senders by default, at most 100; the counts measure activity only, not influence or quality; a judgement about tone, arguments or influence is your impression from the text, to give with links to example messages and never as a measured fact or a score; the people in the chat do not know they are analysed; excluded chats are refused; never marks as read. When Telegram asks to wait a third time or longer than a minute, you get the counts so far and the last line says where they start."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.people_counts(
                    chat,
                    days,
                    since,
                    until,
                    rows,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    note=note,
                    clock=clock,
                    sleep=sleep,
                )
                answer = formatting.people_counts_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in people_counts")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def read_period(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        days: Annotated[
            int | float | None, Field(description="The last N days, 1 to 366; 7 by default")
        ] = None,
        since: Annotated[str | None, Field(description="Start date, YYYY-MM-DD")] = None,
        until: Annotated[str | None, Field(description="End date, YYYY-MM-DD")] = None,
        after_message: Annotated[
            int | None, Field(description="Number of the last message of the previous part")
        ] = None,
    ) -> str | CallToolResult:
        """Read the messages of one chat (chat number or @name) over a period (the last 7 days by default, or `days`, or `since` and `until`), oldest first, in parts of at most 40,000 characters; a part that ends with "More messages exist" names the number to give as `after_message` for the next part; what you read shows activity only, not influence or quality; a judgement about tone, arguments or influence is your impression from the text, to give with links to example messages and never as a measured fact or a score; the people in the chat do not know they are analysed; excluded chats are refused; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.read_period(
                    chat,
                    days,
                    since,
                    until,
                    after_message,
                    client_factory,
                    waiter,
                    lambda message: len(formatting.message_block(message)),
                    formatting.period_capacity(),
                    exclusion_path,
                    cache,
                    note=note,
                )
                answer = formatting.period_answer(result)
                note.shown = answer.shown
            except errors.NoMoreAfter as exc:
                # An answer, not an error: the call log says "ok" with 0 (functional 2.8).
                return errors.no_more_after(exc.message)
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in read_period")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def poll_voters(
        chat: Annotated[str | int, Field(description="Chat number, or @name of a public chat")],
        message: Annotated[int, Field(description="Number of the message that holds the poll")],
    ) -> str | CallToolResult:
        """List who voted for each option of one public poll (chat number or @name, and the message number), at most 500 voters, hidden people counted and never named; channel polls and anonymous polls cannot be read, and the owner must have voted in the poll, because Telegram shows voters only to people who voted; the reader never votes; the people in the chat do not know they are analysed; excluded chats are refused; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await service.poll_voters(
                    chat, message, client_factory, waiter, exclusion_path, cache, note=note
                )
                answer = formatting.poll_voters_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in poll_voters")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def waiting_chats(
        limit: int = 10,
        since_hours: int | None = None,
        since: str | None = None,
        min_waiting_hours: int | None = None,
    ) -> str | CallToolResult:
        """List, in one answer, the owner's one-to-one chats with people where someone waits: 'Waiting for you' (the other person wrote last; the lines of unanswered_chats) and 'Waiting for them' (the owner wrote last; with the waiting time and 'read' or 'not read yet', no read time; use sent_chats for the time), newest first in each part; 10 per part by default, at most 50; `since_hours` or `since` limit the period of the last message; `min_waiting_hours` keeps chats waiting at least that long on either side; bots, groups, channels, Saved Messages, deleted accounts and excluded chats are left out; no message text; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await waiting.waiting_chats(
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    since_hours=since_hours,
                    since=since,
                    min_waiting_hours=min_waiting_hours,
                )
                answer = waiting.waiting_chats_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in waiting_chats")
                raise
        return answer.text

    @server.tool(annotations=_READ_ONLY, structured_output=False)
    async def unanswered_mentions(
        limit: int = 20,
        since_hours: int | None = None,
        since: str | None = None,
        min_waiting_hours: int | None = None,
        chat: Annotated[
            str | int | None,
            Field(description="Chat number, or @name, to check only this group"),
        ] = None,
    ) -> str | CallToolResult:
        """List messages in the owner's groups (topics included) that mention the owner or reply to the owner's message and after which the owner has written nothing in that group (that topic), newest first, each with the group, topic, message number (for read_around), 'mention' or 'reply', the sender, the time and the waiting time; the last 168 hours by default; `since_hours` or `since` change the period; `min_waiting_hours` keeps mentions waiting at least that long; `chat` limits the answer to one group; 20 by default, at most 50; at most 30 groups are checked per call, for at most 15 seconds, and the last line names the groups not checked; excluded chats and topics are left out and excluded people are 'a hidden sender'; no message text; never marks as read."""  # noqa: E501
        note = _note()
        async with lock:
            try:
                waiter = FloodWaiter(sleep, _log.warning)
                result = await waiting.unanswered_mentions(
                    limit,
                    client_factory,
                    waiter,
                    exclusion_path,
                    cache,
                    clock=clock,
                    since_hours=since_hours,
                    since=since,
                    min_waiting_hours=min_waiting_hours,
                    chat=chat,
                )
                answer = waiting.unanswered_mentions_answer(result)
                note.shown = answer.shown
            except ApiKeysRejected as exc:
                note.error = type(exc)
                return _error(service.reject_stored_keys())
            except TgError as exc:
                note.error = type(exc)
                return _error(errors.mcp_message_for(exc))
            except Exception:
                _log.exception("Unexpected error in unanswered_mentions")
                raise
        return answer.text

    if call_log is None:  # resolved here, through the module attribute, so a test patch reaches it
        names = [tool.name for tool in server._tool_manager.list_tools()]
        call_log = CallLog(call_log_module.default_folder(), server._now, actions=names)
    server._call_log = call_log
    call_log.clean_up()
    return server
