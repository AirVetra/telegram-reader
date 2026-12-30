"""Read-only guard, part 2: an explicit allowlist for everything `src/` can ask Telethon to do.

`tests/test_read_only.py` already pins the client methods (`self._client.<method>`) and the
request classes (`functions.<module>.<Request>`) used in `reader.py`. This file closes the
ways a write could still get past that check. Each entry below names the spec that allows it.

1. The client is touched in a shape the old check does not see: an alias (`c = self._client`),
   `getattr(self._client, "send_message")`, or the client passed to another function.
2. A request class is reached without `functions.<module>.<Request>`: an alias
   (`fn = functions.messages`), a direct `from telethon.tl.functions... import`, or
   `getattr(functions...)`.
3. A method on a Telethon *object* (a message, a dialog, a QR login), not on the client:
   `msg.reply(...)`, `msg.click(...)`, `msg.mark_read()`, `msg.get_sender()`. The old name rules
   cover only some of these words.
4. A keyword of `iter_messages`, `iter_dialogs` or `iter_download` that makes Telethon send a
   different request than the one the reader means (`reply_to` -> `messages.getReplies`,
   `scheduled=True` -> `messages.getScheduledHistory`, `ids=` -> `messages.getMessages`).
5. The sign-in and sign-out methods reachable from the running MCP server (`tg-reader serve`).

Everything here is static (AST) except one runtime check at the bottom that records the
requests the real Telethon helpers send for the keyword sets the reader uses. Nothing
connects; no request leaves the process.
"""

import ast
import copy
from pathlib import Path
from typing import Any

import pytest
import telethon
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types

import tg_reader
from tg_reader.telegram import reader

SRC = Path(tg_reader.__file__).resolve().parent
READER = Path(reader.__file__).resolve()

# --- 1. what the reader may call on the Telethon client ---------------------------------

# name -> the spec (or functional decision) that allows it
CLIENT_METHODS = {
    "iter_dialogs": "spec 001/002: the chat list (messages.getDialogs)",
    "iter_messages": "spec 002: history and search in one chat (see ITER_MESSAGES_KEYWORDS)",
    "iter_download": "spec 023: the file download",
    "get_me": "spec 001: who is signed in (users.getUsers, self)",
    "is_user_authorized": "spec 001: sign-in check (updates.getState)",
    "connect": "spec 001: open the connection (initConnection with help.getConfig)",
    "disconnect": "spec 001: close the connection",
    "qr_login": "spec 001: QR sign-in, only in `tg-reader login` (owner's terminal)",
    "send_code_request": "spec 001: asks Telegram to send the LOGIN code to the owner, only login",
    "sign_in": "spec 001: sign-in with code or password, only `tg-reader login`",
    "log_out": "spec 001: `tg-reader logout` and the login cleanup; ends our own session only",
    "session": "spec 001: read by StringSession.save to export the session string",
}

# name -> allowing spec. These are the request classes written out in `src/`.
REQUESTS = {
    "GetAuthorizationsRequest": "spec 001: count of own sessions for `status`",
    "GetDialogFiltersRequest": "spec 002: the owner's folders (exclusion by folder)",
    "ResolveUsernameRequest": "spec 002: a public @name; specs 010/011: a sender by @name",
    "SearchGlobalRequest": "spec 003: search in all chats",
    "SearchPostsRequest": "spec 004: public posts by one hashtag; spec 065: or by words "
    "(never both, never Stars)",
    "CheckSearchPostsFloodRequest": "spec 065: the free word searches left, a read",
    "GetNotifySettingsRequest": "spec 006: the three mute defaults",
    "GetCommonChatsRequest": "spec 014: shared groups",
    "GetForumTopicsByIDRequest": "spec 018: forum topic names",
    "GetForumTopicsRequest": "spec 018: forum topic list",
    "GetOutboxReadDateRequest": "spec 022: when the other person read a message",
    "GetSavedReactionTagsRequest": "spec 024: the tags of Saved Messages",
    "SearchRequest": "spec 062: contacts.search; specs 010/018/024/031/037: search in one "
    "chat, in a topic, by tag, the "
    'pinned messages, the "mentions me" search (never from_id and saved_peer_id together '
    "with a write)",
    "GetPollVotesRequest": "spec 026: poll voters (SendVoteRequest stays forbidden)",
    "GetMessageReactionsListRequest": "spec 038: who reacted",
    "GetRichMessageRequest": "spec 040: the rest of a partial rich post in read_around",
    "GetRepliesRequest": "spec 043: one page of the comments of a post",
    "GetChatsRequest": "spec 055: what became of a basic group on the exclusion list",
    "GetFullChannelRequest": "spec 062: facts of a supergroup or channel",
    "GetFullChatRequest": "spec 062: facts of a basic group",
    "GetScheduledHistoryRequest": "spec 062: the schedule of one chat",
    "GetFullUserRequest": "spec 071: bio and contact state of one person",
    "GetMessageReadParticipantsRequest": "spec 073: who read the owner's message",
    "GetParticipantsRequest": "spec 073: one page, only to name the readers of a small group",
    "GetUnreadReactionsRequest": "spec 074: unread reactions of one chat, marks nothing",
    "GetChannelRecommendationsRequest": "spec 075: similar channels of ONE channel only",
    "GetUsersRequest": "sign-in check: the same request that get_me already sends",
}

# The class name alone is not enough: `functions.contacts.SearchRequest` has the name of the
# allowed `functions.messages.SearchRequest`. Every request of `src/`, with its module
# (spec 062); the name lists above and in `test_read_only.py` stay.
QUALIFIED_REQUESTS = {
    ("account", "GetAuthorizationsRequest"),
    ("account", "GetNotifySettingsRequest"),
    ("channels", "SearchPostsRequest"),
    ("channels", "CheckSearchPostsFloodRequest"),
    ("channels", "GetFullChannelRequest"),
    ("channels", "GetChannelRecommendationsRequest"),
    ("channels", "GetParticipantsRequest"),
    ("messages", "GetMessageReadParticipantsRequest"),
    ("messages", "GetUnreadReactionsRequest"),
    ("contacts", "ResolveUsernameRequest"),
    ("contacts", "SearchRequest"),
    ("messages", "GetChatsRequest"),
    ("messages", "GetCommonChatsRequest"),
    ("messages", "GetDialogFiltersRequest"),
    ("messages", "GetForumTopicsByIDRequest"),
    ("messages", "GetForumTopicsRequest"),
    ("messages", "GetFullChatRequest"),
    ("messages", "GetMessageReactionsListRequest"),
    ("messages", "GetOutboxReadDateRequest"),
    ("messages", "GetPollVotesRequest"),
    ("messages", "GetRepliesRequest"),
    ("messages", "GetRichMessageRequest"),
    ("messages", "GetScheduledHistoryRequest"),
    ("messages", "GetSavedReactionTagsRequest"),
    ("messages", "SearchGlobalRequest"),
    ("messages", "SearchRequest"),
    ("users", "GetUsersRequest"),
    ("users", "GetFullUserRequest"),
}

# Requests Telethon sends INSIDE an allowed helper. They never appear in `src/`, so no AST
# check sees them; `test_telethon_helpers_send_only_these_requests` records them at runtime
# for the helpers that can be driven offline, the rest is read from Telethon 1.45 source.
IMPLICIT_REQUESTS = {
    "GetHistoryRequest": "iter_messages with no search and no sender (spec 002)",
    "GetRepliesRequest": "iter_messages(reply_to=...) (spec 017 decision 1; spec 018)",
    "GetDialogsRequest": "iter_dialogs (spec 001/002)",
    "GetFileRequest": "iter_download (spec 023); `cdn_supported` is never set, so no CDN requests",
    "ExportAuthorizationRequest": "iter_download for a file in another data centre (spec 023)",
    "ImportAuthorizationRequest": "same, on the helper connection (spec 023)",
    "GetConfigRequest": "connect, and the iter_download fallback (spec 023)",
    "GetStateRequest": "is_user_authorized (spec 001)",
    "GetUsersRequest": "get_me (spec 001)",
}

# --- 2. keywords that can change which request Telethon sends -----------------------------

ITER_MESSAGES_KEYWORDS = {
    "limit": "page size",
    "offset_id": "paging (messages.getHistory / search)",
    "offset_date": "paging by date",
    "reverse": "oldest first (messages.getHistory with add_offset)",
    "min_id": "lower bound (messages.getHistory)",
    "search": "words -> messages.search (spec 002/010)",
    "from_user": "sender -> messages.search with from_id (spec 010)",
    "reply_to": "thread/topic -> messages.getReplies (specs 017/018)",
}
# Not allowed, on purpose: ids= (messages.getMessages), scheduled= (messages.getScheduledHistory),
# filter=, wait_time=, entity=None (global search), max_id=, add_offset=, from_user as a bare name.
ITER_DIALOGS_KEYWORDS = {"folder": "main list or archive", "ignore_migrated": "no old groups"}
ITER_DOWNLOAD_KEYWORDS = {
    "limit": "chunk count (20 MB cap)",
    "request_size": "chunk size",
    "dc_id": "spec 050: where one size of a picture is stored (still upload.getFile)",
}
# `kwargs[...]` assignments that feed `iter_messages(**kwargs)` in `search_messages`
KWARGS_KEYS = {"search", "limit", "offset_date"}

# --- 3. every method CALLED on an object in reader.py -------------------------------------

# Call targets by attribute name. Anything not here (a new `msg.reply(...)`, `msg.click(...)`,
# `x.mark_read()`, `x.get_sender()`, ...) fails the test, so a new call must be added here with
# the spec that allows it. Request classes and client methods are checked by their own tests.
CALLED_ATTRIBUTES = {
    *CLIENT_METHODS,
    *REQUESTS,
    # our own private helpers and the port's own methods
    "_chats_by_number",  # spec 055: one getChats
    "_chats_of_batch",  # spec 055: the same, a refused batch in halves
    "_client",
    "_clock",
    "_finish_init",
    "_general_from_whole_chat",
    "_hits_and_last",
    "_loaded",  # spec 050: reads the message that attachment_facts kept
    "_messages_skipping_topics",
    "_posts_page",  # spec 065: reads the answer of either public post search
    "_posts_response",  # spec 065: sends it
    "_signed_in_me",
    "_topic_messages",
    "allows",
    # Telethon objects that only read local data or the QR login token (login only)
    "wait",  # QRLogin.wait: waits for the owner to scan; login only
    "recreate",  # QRLogin.recreate: a new login token; login only
    "close",  # RequestIter.close: ends the download iterator
    "save",  # StringSession.save: local string
    # Telethon pure helpers and input types (no network)
    "get_input_channel",  # spec 062: the local conversion of a peer
    "get_input_peer",
    "get_input_user",
    "get_peer",
    "get_peer_id",
    "InputMessagesFilterEmpty",
    "InputMessagesFilterMyMentions",  # spec 031: the "mentions me" filter of the group search
    "InputMessagesFilterPinned",  # spec 037: the pinned filter
    "InputMessagesFilterUrl",  # spec 042: search by type
    "InputMessagesFilterDocument",  # spec 042: search by type
    "InputMessagesFilterPhotos",  # spec 042: search by type
    "InputMessagesFilterRoundVoice",  # spec 057: voice messages and round videos
    "InputDocumentFileLocation",  # spec 050: one copy of a picture file (upload.getFile)
    "InputPhotoFileLocation",  # spec 050: one size of a photo (upload.getFile)
    "InputNotifyBroadcasts",
    "InputNotifyChats",
    "InputNotifyUsers",
    "InputPeerChannel",
    "ChannelParticipantsRecent",  # spec 073
    "InputUserSelf",  # the argument of the sign-in check's GetUsersRequest
    "PeerChannel",  # spec 043: the number of the discussion group of a post
    "InputPeerEmpty",
    "InputPeerSelf",  # spec 059: the owner as sender, no Saved Messages chat
    "ReactionCustomEmoji",
    "ReactionEmoji",
    # Python standard library and plain data
    "add",
    "append",
    "astimezone",
    "auto",
    "casefold",  # spec 031: the @name comparison of the mention search
    "cancelling",  # spec 065: is this task itself being cancelled
    "compile",
    "current_task",  # spec 065
    "decode",  # spec 031: UTF-16 entity offsets
    "encode",  # spec 031: UTF-16 entity offsets
    "extend",
    "fromtimestamp",  # spec 065: the time of the next free search
    "get",
    "getLogger",
    "mac_ver",
    "now",
    "partition",
    "release",
    "removesuffix",
    "replace",
    "search",  # re.search
    "strip",
    "timedelta",
    "timestamp",
    "total_seconds",
    "update",
    "upper",
    "values",
    "warning",
    "PeerUser",  # spec 048: a value, the number of a shared contact
    "isdigit",  # spec 048
    "lower",  # spec 050: a MIME type and a file name
    "endswith",  # spec 050: the same
    "startswith",  # spec 050: an image MIME type
    "timeout",  # spec 055: asyncio.timeout around getChats
}

# The sign-in and sign-out methods. Only these two commands may call them.
LOGIN_ONLY = {
    "send_code",
    "sign_in_code",
    "sign_in_password",
    "qr_start",
    "qr_wait",
    "log_out",
    "send_code_request",
    "sign_in",
    "qr_login",
}
LOGIN_ONLY_MODULES = {"commands/login.py", "commands/logout.py", "telegram/reader.py"}

# The only Telethon names `src/` may import (module, name).
TELETHON_IMPORTS = {
    ("telethon", "TelegramClient"),
    ("telethon", "errors"),
    ("telethon", "utils"),
    ("telethon.sessions", "StringSession"),
    ("telethon.tl", "functions"),
    ("telethon.tl", "types"),
}

# The Telethon release whose helpers were read for IMPLICIT_REQUESTS.
REVIEWED_TELETHON_SERIES = "1.45."


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


def _src_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


# --- checks ------------------------------------------------------------------------------


# Spec 065: the one function that may touch two private settings of the client, so that a
# search by words is never sent twice. What it may do with them is pinned in `test_read_only.py`.
SEND_ONCE_FUNCTION = "search_posts_words_page"
SEND_ONCE_SETTINGS = ("_request_retries", "_sender")
# What may be reached through `_sender`, only in that function.
SENDER_SETTINGS = ("_auto_reconnect", "_reconnecting", "_user_connected")


def _other_client_uses(tree: ast.Module) -> list[tuple[int, str]]:
    """Every `self._client` that is not `.<allowed method>`, a direct call
    `self._client(request)`, the one assignment in `__init__`, the argument of `_finish_init`,
    or one of the two settings (or the check that it exists) in the send-once function."""
    parents = _parents(tree)
    send_once = {
        inner
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == SEND_ONCE_FUNCTION
        for inner in ast.walk(node)
    }
    bad: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and node.attr == "_client"):
            continue
        parent = parents[node]
        # Only the exact `self._client`: another name for `self` would pass the other checks.
        if not (isinstance(node.value, ast.Name) and node.value.id == "self"):
            bad.append((node.lineno, ast.unparse(parent)))
            continue
        match parent:
            case ast.Attribute(attr="_sender") if node in send_once:
                above = parents[parent]
                if isinstance(above, ast.Attribute) and above.attr in SENDER_SETTINGS:
                    continue
                if isinstance(above, ast.Call) and ast.unparse(above.func) == "hasattr":
                    continue
            case ast.Attribute(attr=name) if name in CLIENT_METHODS:
                continue
            case ast.Attribute(attr="_request_retries") if node in send_once:
                continue
            case ast.Call(func=ast.Name(id="hasattr"), args=[first, ast.Constant(value=name)]) if (
                first is node and name in SEND_ONCE_SETTINGS and node in send_once
            ):
                continue
            case ast.Call(func=func) if func is node:
                continue
            case ast.Assign(targets=targets) if node in targets:
                continue
            case ast.Call(func=ast.Name(id="_finish_init")):
                continue
        bad.append((node.lineno, ast.unparse(parent)))
    return bad


def test_the_client_is_only_used_as_a_method_call_or_a_direct_request() -> None:
    """Closes gap 1."""
    assert _other_client_uses(_tree(READER)) == []


def test_the_send_once_settings_of_the_client_are_refused_elsewhere() -> None:
    body = (
        "async def {name}(self):\n"
        "    hasattr(self._client, '_sender')\n"
        "    self._client._request_retries = 0\n"
        "    self._client._sender._auto_reconnect = False\n"
    )
    assert _other_client_uses(ast.parse(body.format(name=SEND_ONCE_FUNCTION))) == []
    assert len(_other_client_uses(ast.parse(body.format(name="search_posts_page")))) == 3


@pytest.mark.parametrize(
    "line",
    [
        "self._client._sender.send(request)",
        "self._client._sender._send_queue.append(request)",
        "sender = self._client._sender",
        "me = self; me._client._request_retries = 9",
        "me = self; await me._client(request)",
        "other._client.disconnect()",
    ],
)
def test_the_send_once_function_reaches_nothing_else(line: str) -> None:
    source = f"async def {SEND_ONCE_FUNCTION}(self):\n    {line}\n"
    assert _other_client_uses(ast.parse(source)) != []


def test_the_client_never_escapes_reader_py() -> None:
    """The `_client` attribute is read nowhere else in `src/` (no `port._client.send_message`)."""
    hits = [
        (path.relative_to(SRC).as_posix(), node.lineno)
        for path in _src_files()
        if path != READER
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Attribute) and node.attr == "_client"
    ]
    assert hits == []


def _loose_functions(source: str) -> list[tuple[int, str]]:
    """Every use of `functions` that is not a direct call of
    `functions.<module>.<Name>Request` (no place in `src/` needs another form), and
    every import that gives `functions` or one of its parts another name."""
    tree = ast.parse(source)
    parents = _parents(tree)
    bad: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        match node:
            case ast.Name(id="functions"):
                module = parents[node]
                request = parents.get(module)
                call = None if request is None else parents.get(request)
                if not (
                    isinstance(module, ast.Attribute)
                    and isinstance(request, ast.Attribute)
                    and request.attr.endswith("Request")
                    and isinstance(call, ast.Call)
                    and call.func is request
                ):
                    bad.append((node.lineno, ast.unparse(module)))
            case ast.Attribute(attr="functions"):
                bad.append((node.lineno, ast.unparse(node)))
            case ast.ImportFrom(module=str(origin), names=names):
                if "functions" in origin.split(".") or any(
                    a.name == "functions" and a.asname not in (None, "functions") for a in names
                ):
                    bad.append((node.lineno, ast.unparse(node)))
            case ast.Import(names=names):
                if any("functions" in a.name.split(".") for a in names):
                    bad.append((node.lineno, ast.unparse(node)))
    return bad


def test_functions_is_only_used_as_functions_module_request() -> None:
    """Closes gap 2: every use of the name `functions` in `src/` is the three-part
    `functions.m.NameRequest(...)` call, so no alias goes past the request checks."""
    bad = [
        (path.relative_to(SRC).as_posix(), *hit)
        for path in _src_files()
        for hit in _loose_functions(path.read_text(encoding="utf-8"))
    ]
    assert bad == []


@pytest.mark.parametrize(
    "source",
    [
        "m = functions.contacts; m.SearchRequest(q=w, limit=9, bots=True)",
        "f = functions; f.contacts.SearchRequest(q=w)",
        "getattr(functions.contacts, name)(q=w)",
        "functions.contacts.Search(q=w)",
        "S = functions.contacts.SearchRequest; S(q=w, limit=9, bots=True)",
        "send(functions.contacts.SearchRequest)",
        "tl.functions.contacts.SearchRequest(q=w)",
        "from telethon.tl import functions as f",
        "from telethon.tl.functions import contacts",
        "from telethon.tl.functions.contacts import SearchRequest",
        "import telethon.tl.functions.contacts as c",
    ],
)
def test_the_functions_check_sees_an_alias(source: str) -> None:
    assert _loose_functions(source) != []


def test_the_functions_check_allows_a_direct_request() -> None:
    source = "from telethon.tl import functions\nfunctions.contacts.SearchRequest(q=w, limit=9)"
    assert _loose_functions(source) == []


def test_request_classes_in_src_are_exactly_the_approved_ones() -> None:
    found = {
        node.attr
        for path in _src_files()
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Attribute)
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "functions"
    }
    assert found - set(REQUESTS) == set(), "request type not approved"
    assert set(REQUESTS) - found == set(), "approved request no longer used: drop it from REQUESTS"


def _qualified_requests(source: str) -> set[tuple[str, str]]:
    """(module, class) of every `functions.<module>.<Request>` in `source`."""
    return {
        (node.value.attr, node.attr)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Attribute)
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "functions"
    }


def test_requests_are_pinned_with_their_module() -> None:
    found: set[tuple[str, str]] = set()
    for path in _src_files():
        found |= _qualified_requests(path.read_text(encoding="utf-8"))
    assert found - QUALIFIED_REQUESTS == set(), "request type not approved"
    assert QUALIFIED_REQUESTS - found == set(), "approved request no longer used"
    assert {name for _, name in QUALIFIED_REQUESTS} == set(REQUESTS)


def test_the_module_check_sees_a_request_of_another_module() -> None:
    source = "functions.users.SearchRequest(q=words)"
    assert {name for _, name in _qualified_requests(source)} <= set(REQUESTS)
    assert _qualified_requests(source) - QUALIFIED_REQUESTS == {("users", "SearchRequest")}


def test_the_allowlists_here_equal_the_older_guard() -> None:
    """One source of truth: the two guards must not drift apart."""
    import test_read_only as old

    assert set(CLIENT_METHODS) == old._CLIENT_ALLOWED
    assert set(REQUESTS) == old._REQUESTS_ALLOWED


def test_telethon_is_imported_only_by_name_from_the_known_places() -> None:
    """Closes gap 2: no `from telethon.tl.functions.messages import X`, no `import telethon`."""
    found: set[tuple[str, str]] = set()
    for path in _src_files():
        for node in ast.walk(_tree(path)):
            match node:
                case ast.ImportFrom(module=module) if (module or "").split(".")[0] == "telethon":
                    found |= {(module or "", alias.name) for alias in node.names}
                case ast.Import(names=aliases) if any(
                    a.name.split(".")[0] == "telethon" for a in aliases
                ):
                    found.add(("import", ",".join(a.name for a in aliases)))
    assert found == TELETHON_IMPORTS


def test_no_dynamic_call_that_hides_a_method_name() -> None:
    """`getattr(x, name)(...)`, `__import__`, `eval` and `exec` would hide a call from every
    check here. Plain `getattr(entity, "flag", None)` reads of a field are fine (4 in reader.py);
    only calling the result of `getattr` is refused."""
    bad: list[tuple[str, int, str]] = []
    for path in _src_files():
        for node in ast.walk(_tree(path)):
            if not isinstance(node, ast.Call):
                continue
            match node.func:
                case ast.Name(id="__import__" | "eval" | "exec" as name):
                    bad.append((path.name, node.lineno, name))
                case ast.Call(func=ast.Name(id="getattr")):
                    bad.append((path.name, node.lineno, "call of getattr(...)"))
    assert bad == []


def test_every_method_called_in_reader_py_is_known() -> None:
    """Closes gap 3: a new `msg.reply()`, `msg.click()`, `msg.mark_read()`, `msg.get_sender()`
    or `dialog.archive()` fails here until someone adds it with its spec."""
    called = {
        node.func.attr
        for node in ast.walk(_tree(READER))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert called - CALLED_ATTRIBUTES == set()


def test_iter_helpers_get_only_allowlisted_keywords() -> None:
    """Closes gap 4."""
    wanted = {
        "iter_messages": ITER_MESSAGES_KEYWORDS,
        "iter_dialogs": ITER_DIALOGS_KEYWORDS,
        "iter_download": ITER_DOWNLOAD_KEYWORDS,
    }
    seen: dict[str, set[str | None]] = {name: set() for name in wanted}
    for node in ast.walk(_tree(READER)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in wanted
        ):
            seen[node.func.attr] |= {kw.arg for kw in node.keywords}
            # the first argument is the chat peer; never None (that would be a global search)
            assert node.func.attr == "iter_dialogs" or node.args, "iter_* without a peer"
            if node.args:
                assert not (isinstance(node.args[0], ast.Constant) and node.args[0].value is None)
    # `**kwargs` shows up as the keyword name None: allowed only for iter_messages, whose
    # dict keys are checked next.
    for name, allowed in wanted.items():
        extra = seen[name] - set(allowed)
        if name == "iter_messages":
            extra -= {None}
        assert extra == set(), f"{name} keyword not approved: {extra}"
    assert None in seen["iter_messages"]  # the dict is really there: keep the next check honest


def test_iter_messages_kwargs_dict_keys_are_allowlisted() -> None:
    keys: set[str] = set()
    for node in ast.walk(_tree(READER)):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "kwargs"
            and isinstance(node.slice, ast.Constant)
        ):
            keys.add(str(node.slice.value))
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "kwargs"
            and isinstance(node.value, ast.Dict)
        ):
            keys |= {str(k.value) for k in node.value.keys if isinstance(k, ast.Constant)}
    assert keys == KWARGS_KEYS
    assert keys <= set(ITER_MESSAGES_KEYWORDS)


def test_login_and_logout_methods_are_reachable_only_from_their_commands() -> None:
    """Closes gap 5: `tg-reader serve` (server.py, service.py) cannot sign in or out."""
    hits = [
        (path.relative_to(SRC).as_posix(), node.lineno, node.attr)
        for path in _src_files()
        if path.relative_to(SRC).as_posix() not in LOGIN_ONLY_MODULES
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Attribute) and node.attr in LOGIN_ONLY
    ]
    assert hits == []


def test_only_one_telegram_client_is_built_and_it_does_not_listen_for_updates() -> None:
    calls = [
        node
        for node in ast.walk(_tree(READER))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "TelegramClient"
    ]
    assert len(calls) == 1
    keywords = {kw.arg: kw.value for kw in calls[0].keywords}
    # updates only for the QR sign-in (a parameter, False by default); no catch-up
    assert ast.unparse(keywords["receive_updates"]) == "receive_updates"
    assert ast.unparse(keywords["flood_sleep_threshold"]) == "0"
    assert "catch_up" not in keywords
    # the serve path never turns updates on
    serve_side = [
        path.name
        for path in (
            SRC / "server.py",
            SRC / "commands" / "status.py",
            SRC / "commands" / "dialogs.py",
        )
        if "receive_updates" in path.read_text(encoding="utf-8")
    ]
    assert serve_side == []


def test_telethon_is_still_the_release_whose_helpers_were_reviewed() -> None:
    """The implicit requests (IMPLICIT_REQUESTS) were read from Telethon 1.45 source. A new
    series can change what `iter_messages`, `iter_download` and `connect` send: review
    `site-packages/telethon/client/{messages,dialogs,downloads}.py` again, then change this."""
    assert telethon.__version__.startswith(REVIEWED_TELETHON_SERIES), telethon.__version__


# --- runtime: what the real helpers send ------------------------------------------------


class _Recorder(TelegramClient):  # type: ignore[misc]
    """A real Telethon client whose request path records the class and answers "nothing"."""

    def __init__(self) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.sent: list[str] = []

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.sent.append(type(copy.copy(request)).__name__)
        if isinstance(request, functions.messages.GetDialogsRequest):
            return types.messages.Dialogs(dialogs=[], messages=[], chats=[], users=[])
        return types.messages.Messages(messages=[], topics=[], chats=[], users=[])


_CHANNEL = types.InputPeerChannel(5, 1)
_USER = types.InputPeerUser(7, 1)

# The exact keyword sets of the `iter_messages` calls in reader.py (checked above).
_MESSAGE_CALLS = [
    {"limit": 5, "offset_id": 0},
    {"limit": 5, "offset_id": 0, "min_id": 4},
    {"limit": 5, "offset_id": 10, "reply_to": 3},
    {"limit": 5, "offset_id": 10, "offset_date": None},
    {"limit": 1, "min_id": 4, "reverse": True, "reply_to": None},
    {"reverse": True, "offset_date": None},
    {"limit": 5, "search": "word"},
    {"limit": 5, "search": "word", "offset_date": None},
    {"limit": 5, "from_user": _USER},
    {"limit": 5, "from_user": _CHANNEL, "search": "word"},
]


@pytest.mark.parametrize("kwargs", _MESSAGE_CALLS, ids=lambda k: "+".join(sorted(k)) or "plain")
async def test_telethon_helpers_send_only_these_requests(kwargs: dict[str, Any]) -> None:
    allowed_here = {
        "GetHistoryRequest",
        "GetRepliesRequest",
        "SearchRequest",
        # Spec 062: in `REQUESTS`, but only as the reader's own call, never from a helper.
        *(
            set(REQUESTS)
            - {"GetScheduledHistoryRequest", "GetFullChannelRequest", "GetFullChatRequest"}
        ),
        *IMPLICIT_REQUESTS,
    }
    assert set(kwargs) <= set(ITER_MESSAGES_KEYWORDS)
    for peer in (_CHANNEL, _USER):
        client = _Recorder()
        async for _ in client.iter_messages(peer, **kwargs):
            pass
        assert set(client.sent) <= allowed_here, client.sent
        assert client.sent, "the helper sent nothing: the check proves nothing"


async def test_iter_dialogs_sends_only_get_dialogs() -> None:
    client = _Recorder()
    for folder in (0, 1):
        async for _ in client.iter_dialogs(folder=folder, ignore_migrated=True):
            pass
    assert set(client.sent) == {"GetDialogsRequest"}


async def test_the_download_of_one_picture_size_sends_only_get_file() -> None:
    """Spec 050: the location and keywords of `fetch_picture`, with the real helper."""
    requests: list[str] = []

    class _Sender:
        async def send(self, request: Any) -> Any:
            raise AssertionError("not used")

    class _Client(_Recorder):
        async def _call(self, sender: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            requests.append(type(request).__name__)
            return types.upload.File(types.storage.FileJpeg(), 0, b"x")

    client = _Client()
    client._sender = _Sender()
    location = types.InputPhotoFileLocation(1, 2, b"r", "y")
    stream = client.iter_download(
        location, dc_id=client.session.dc_id, limit=2, request_size=512 * 1024
    )
    data = [bytes(chunk) async for chunk in stream]
    await stream.close()
    assert data == [b"x"] and requests == ["GetFileRequest"] and client.sent == []


async def test_the_forbidden_keywords_really_do_change_the_request() -> None:
    """Why the keyword allowlist exists: these keywords switch to other request types."""
    for kwargs, expected in (
        ({"scheduled": True}, "GetScheduledHistoryRequest"),
        ({"ids": [1, 2]}, "GetMessagesRequest"),
    ):
        client = _Recorder()
        async for _ in client.iter_messages(_USER, **kwargs):
            pass
        assert expected in client.sent, client.sent
        assert not (set(kwargs) <= set(ITER_MESSAGES_KEYWORDS))
