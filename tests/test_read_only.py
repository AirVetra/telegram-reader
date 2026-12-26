"""Read-only by construction (tech spec 2.2): `reader.py` has no write calls.

The check walks the module's syntax tree, so a docstring or comment that says
"no send calls" does not trip it. Only names used as attributes (`x.send_message`),
plain names and function definitions are looked at.
"""

import ast
import re
from pathlib import Path

import pytest
from telethon.tl import functions

import tg_reader
from tg_reader.telegram import reader

SRC = Path(tg_reader.__file__).resolve().parent

# Names that start with one of these words are write calls (snake_case or CamelCase
# request classes, for example `send_message` or `SendMessageRequest`).
_WRITE_WORDS = (
    "send",
    "edit",
    "delete",
    "forward",
    "pin",
    "unpin",
    "mark",
    "read_history",
    "reset",
    "terminate",
    "invalidate",
    "change",
    "join",
    "leave",
    "import",
    "download",
    "upload",
    "react",
    "invite",
    "block",
    "unblock",
    "report",
    "hide",
    "archive",
    "kick",
    "ban",
    "toggle",
    "accept",
    "read_mentions",
    "read_reactions",
    "read_message_contents",
    "mark_dialog_unread",
)

# Too common to ban as whole words (`set(...)`, `update(...)` on our own data), so they
# count only as a prefix: `set_title`, or a CamelCase Telethon request such as
# `UpdateDialogFilterRequest`.
_WRITE_PREFIXES = ("set", "update", "create", "save", "start", "add", "remove")

# Exactly the sign-in calls the reader needs. They start with "send_" but only ask
# Telegram to send a login code to the owner. Nothing here posts a message.
_ALLOWED = {
    "send_code_request",  # Telethon: ask for the login code
    "send_code",  # our own port method that wraps it
    "forward",  # Telethon: Message.forward is the read-only "forwarded from" info; forward_to sends
    # Spec 061: data fields of a message (when it was edited, and whether the mark is hidden),
    # not calls.
    "edit_date",
    "edit_hide",
}


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _is_write_name(name: str) -> bool:
    if name in _ALLOWED or name.endswith("Error"):
        return False  # exception classes (for example SendCodeUnavailableError) write nothing
    snake = _snake(name)
    if any(snake == word or snake.startswith(word + "_") for word in _WRITE_WORDS):
        return True
    is_snake_case = name == name.lower()
    is_request = name.endswith("Request")
    return (is_snake_case or is_request) and any(
        snake.startswith(word + "_") for word in _WRITE_PREFIXES
    )


def _names_used(tree: ast.AST) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        match node:
            case ast.Attribute(attr=name) | ast.Name(id=name):
                found.append((node.lineno, name))
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                found.append((node.lineno, name))
            case ast.ImportFrom() | ast.Import():
                found.extend((node.lineno, alias.name.split(".")[-1]) for alias in node.names)
    return found


def test_only_the_two_edit_fields_pass_and_every_other_edit_name_does_not() -> None:
    # Spec 061. `edit_date` and `edit_hide` are data fields of a message, not calls.
    assert not _is_write_name("edit_date") and not _is_write_name("edit_hide")
    for name in (
        "edit",
        "edit_message",
        "edit_messages",
        "edit_dialog",
        "edit_permissions",
        "edit_admin",
        "edit_folder",
        "edit_2fa",
        "edit_hidden",
        "edit_date_of",
        "edit_hide_messages",
        "EditMessageRequest",
        "EditDate",
    ):
        assert _is_write_name(name), name


def test_reader_has_no_write_calls() -> None:
    tree = ast.parse(Path(reader.__file__).read_text(encoding="utf-8"))
    bad = [(line, name) for line, name in _names_used(tree) if _is_write_name(name)]
    assert bad == [], f"write calls in reader.py (line, name): {bad}"


def test_write_name_rule_catches_known_write_methods() -> None:
    write_names = [
        "send_message",
        "send_file",
        "send_read_acknowledge",
        "edit_message",
        "delete_messages",
        "delete_dialog",
        "forward_messages",
        "pin_message",
        "mark_read",
        "read_history",
        "SendMessageRequest",
        "ReadHistoryRequest",
        "ResetAuthorizationRequest",
        "ResetAuthorizationsRequest",
        "ChangeAuthorizationSettingsRequest",
        "JoinChannelRequest",
        "LeaveChannelRequest",
        "ImportChatInviteRequest",
        "join_chat",
        "download_media",
        "UpdateDialogFilterRequest",
        "set_title",
        "SetTypingRequest",
        "update_profile",
        "create_group",
        "save_draft",
        "start_bot",
        "add_chat_user",
        "remove_participant",
        "read_mentions",
        "read_reactions",
        "read_message_contents",
        "mark_dialog_unread",
        "ReadMentionsRequest",
        "ReadReactionsRequest",
        "ReadMessageContentsRequest",
        "MarkDialogUnreadRequest",
    ]
    for name in write_names:
        assert _is_write_name(name), name
    for name in (
        "send_code_request",
        "sign_in",
        "get_me",
        "iter_dialogs",
        "log_out",
        "GetAuthorizationsRequest",
        "count_sessions",
        "GetDialogFiltersRequest",
        "ResolveUsernameRequest",
        "list_folders",
        "qr_start",  # "start" inside the name, not a prefix
        "set",  # the builtin
        "UpdateNewMessage",  # a Telethon type, not a request
    ):
        assert not _is_write_name(name), name


def test_reader_is_the_only_module_that_imports_telethon() -> None:
    importers = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            match node:
                case ast.Import(names=aliases):
                    mods = [a.name for a in aliases]
                case ast.ImportFrom(module=module):
                    mods = [module or ""]
                case _:
                    continue
            if any(m == "telethon" or m.startswith("telethon.") for m in mods):
                importers.append(path.relative_to(SRC).as_posix())
    assert sorted(set(importers)) == ["telegram/reader.py"]


# Every call the reader may make on the Telethon client, and every request class it may send.
_CLIENT_ALLOWED = {
    "iter_dialogs",
    "iter_messages",
    # changed on purpose by spec 023: the download request, functional Decision 1
    "iter_download",
    "get_me",
    "is_user_authorized",
    "connect",
    "disconnect",
    "qr_login",
    "send_code_request",
    "sign_in",
    "log_out",
    "session",  # read by StringSession.save to export the session string
}
# Changed on purpose by spec 024: gains GetSavedReactionTagsRequest and SearchRequest (the
# tag search). The old set was
# {"GetCommonChatsRequest", "GetNotifySettingsRequest", "GetAuthorizationsRequest",
#  "GetDialogFiltersRequest", "ResolveUsernameRequest", "SearchGlobalRequest",
#  "SearchPostsRequest"}.
# Changed on purpose by spec 018: + "GetForumTopicsByIDRequest",
# then + "GetForumTopicsRequest" (old value then: the set below without it). "SearchRequest"
# (also used by `search_topic_page`) came in with spec 024.
# Old value: {"GetCommonChatsRequest", "GetNotifySettingsRequest", "GetAuthorizationsRequest",
# "GetDialogFiltersRequest", "ResolveUsernameRequest", "SearchGlobalRequest", "SearchPostsRequest"}
# Changed on purpose by spec 026: gains GetPollVotesRequest (poll_voters). The set before
# spec 026 was the set above plus GetOutboxReadDateRequest (spec 022), GetSavedReactionTagsRequest
# and SearchRequest (spec 024).
_REQUESTS_ALLOWED = {
    "GetCommonChatsRequest",
    "GetPollVotesRequest",
    # Changed on purpose by spec 038: who reacted.
    "GetMessageReactionsListRequest",
    # Changed on purpose by spec 043: comments under a post.
    "GetRepliesRequest",
    # Spec 040: the rest of a rich post.
    "GetRichMessageRequest",
    # Changed on purpose by spec 022: the read time request.
    "GetOutboxReadDateRequest",
    # Changed on purpose by spec 018: + GetForumTopicsByIDRequest.
    "GetForumTopicsByIDRequest",
    "GetForumTopicsRequest",
    "GetNotifySettingsRequest",
    "GetAuthorizationsRequest",
    "GetDialogFiltersRequest",
    "ResolveUsernameRequest",
    "SearchGlobalRequest",
    "SearchPostsRequest",
    "GetSavedReactionTagsRequest",
    "SearchRequest",
    # Changed on purpose by spec 055: upgraded basic groups.
    "GetChatsRequest",
    # Sign-in check: the same request that get_me already sends.
    "GetUsersRequest",
    # Spec 062: the facts of a group or channel.
    "GetFullChannelRequest",
    "GetFullChatRequest",
    # Spec 062: the schedule of one chat.
    "GetScheduledHistoryRequest",
}


def _client_attributes_and_requests(source: str) -> tuple[set[str], set[str]]:
    attrs: set[str] = set()
    requests: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Attribute):
            continue
        match node.value:
            case ast.Attribute(value=ast.Name(id="self"), attr="_client"):
                attrs.add(node.attr)
            case ast.Attribute(value=ast.Name(id="functions")):
                requests.add(node.attr)
    return attrs, requests


def test_reader_uses_only_allowlisted_telethon_calls() -> None:
    attrs, requests = _client_attributes_and_requests(
        Path(reader.__file__).read_text(encoding="utf-8")
    )
    assert attrs - _CLIENT_ALLOWED == set()
    assert requests - _REQUESTS_ALLOWED == set()


def test_allowlist_check_sees_a_join_request() -> None:
    attrs, requests = _client_attributes_and_requests(
        "await self._client.join_chat(x)\nfunctions.channels.JoinChannelRequest(x)"
    )
    assert attrs == {"join_chat"}
    assert requests == {"JoinChannelRequest"}


def test_forbidden_telethon_calls_appear_nowhere_in_src() -> None:
    hits = [
        (path.relative_to(SRC).as_posix(), word)
        for path in SRC.rglob("*.py")
        for word in ("get_entity(", "send_read_acknowledge", "download_")
        if word in path.read_text(encoding="utf-8")
    ]
    assert hits == []


# Changed on purpose by spec 024: gains "UpdateSavedReactionTag" and "SendReaction" (the
# tag-changing requests). The old tuple ended at "ResetNotifySettings".
# Changed on purpose by spec 026: gains "SendVote" (casting a poll vote). Before spec 026 the
# tuple ended at "SendReaction"; "Send" already caught it, the own word pins it.
_FORBIDDEN_REQUEST_WORDS = (
    "Send",
    "Edit",
    "Delete",
    "Forward",
    "Join",
    "Leave",
    "ReadHistory",
    "CheckSearchPostsFlood",
    "ReadMentions",
    "ReadReactions",
    "ReadMessageContents",
    "MarkDialogUnread",
    "UpdateNotifySettings",
    "ResetNotifySettings",
    "UpdateSavedReactionTag",
    "SendReaction",
    "SendVote",
    # Spec 062: the writes of the schedule, and Telegram's sponsored search results (their
    # view and click reports are writes).
    "SendScheduledMessages",
    "DeleteScheduledMessages",
    "Sponsored",
)


def test_schedule_and_sponsored_writes_are_forbidden() -> None:
    for name in (
        functions.messages.SendScheduledMessagesRequest.__name__,
        functions.messages.DeleteScheduledMessagesRequest.__name__,
        functions.contacts.GetSponsoredPeersRequest.__name__,
        functions.messages.ViewSponsoredMessageRequest.__name__,
        functions.messages.ClickSponsoredMessageRequest.__name__,
    ):
        assert any(word in name for word in _FORBIDDEN_REQUEST_WORDS), name
        assert name not in _REQUESTS_ALLOWED, name
    for word in ("SendScheduledMessages", "DeleteScheduledMessages", "Sponsored"):
        assert word in _FORBIDDEN_REQUEST_WORDS, word


def test_no_request_in_reader_has_a_write_or_paid_search_name() -> None:
    _, requests = _client_attributes_and_requests(Path(reader.__file__).read_text(encoding="utf-8"))
    bad = sorted(r for r in requests if any(word in r for word in _FORBIDDEN_REQUEST_WORDS))
    assert bad == []


_NEVER_IN_READER = (
    "read_mentions",
    "ReadMentions",
    "ReadReactions",
    "ReadMessageContents",
    "MarkDialogUnread",
    "send_read_acknowledge",
)


def test_reader_never_mentions_the_unread_clearing_calls() -> None:
    source = Path(reader.__file__).read_text(encoding="utf-8")
    # Not preceded by a letter or digit: the reader reads the attribute `unread_mentions_count`,
    # which contains "read_mentions" inside a longer word and clears nothing.
    found = [w for w in _NEVER_IN_READER if re.search(rf"(?<![A-Za-z0-9]){w}", source)]
    assert found == []


def test_unread_clearing_check_sees_a_call_and_ignores_the_counter_attribute() -> None:
    assert re.search(r"(?<![A-Za-z0-9])read_mentions", "client.read_mentions(chat)")
    assert not re.search(r"(?<![A-Za-z0-9])read_mentions", "dialog.unread_mentions_count")


def test_forbidden_request_words_catch_the_real_unread_and_notify_write_requests() -> None:
    # Telethon is imported here, in a test: the "only reader.py imports Telethon" rule above
    # walks `src`, not `tests`.
    from telethon.tl import functions

    for request in (
        functions.messages.ReadMentionsRequest,
        functions.messages.ReadReactionsRequest,
        functions.messages.ReadMessageContentsRequest,
        functions.messages.MarkDialogUnreadRequest,
        functions.account.UpdateNotifySettingsRequest,
        functions.account.ResetNotifySettingsRequest,
    ):
        name = request.__name__
        assert any(word in name for word in _FORBIDDEN_REQUEST_WORDS), name
        assert name not in _REQUESTS_ALLOWED, name


def test_forbidden_request_words_catch_the_real_tag_changing_requests() -> None:
    # Spec 024. Each request is caught by its own word, so the check does not rest on the
    # broader "Send" alone.
    from telethon.tl import functions

    for request, word in (
        (functions.messages.UpdateSavedReactionTagRequest, "UpdateSavedReactionTag"),
        (functions.messages.SendReactionRequest, "SendReaction"),
    ):
        name = request.__name__
        assert word in _FORBIDDEN_REQUEST_WORDS, word
        assert word in name, name
        assert name not in _REQUESTS_ALLOWED, name


_POSTS_KEYWORDS = {"offset_rate", "offset_peer", "offset_id", "limit", "hashtag"}


def _search_posts_keyword_sets(source: str) -> list[set[str | None]]:
    """The keyword names of every `SearchPostsRequest(...)` call in `source`."""
    return [
        {kw.arg for kw in node.keywords}
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _called_name(node) == "SearchPostsRequest"
    ]


def _called_name(call: ast.Call) -> str | None:
    """`x.Name(...)` and bare `Name(...)` both give `Name`."""
    match call.func:
        case ast.Attribute(attr=name) | ast.Name(id=name):
            return name
    return None


def _query_assignments(source: str) -> list[int]:
    """Line numbers of every assignment to an attribute named `query`."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Assign(targets=targets):
                pass
            case ast.AugAssign(target=target) | ast.AnnAssign(target=target):
                targets = [target]
            case _:
                continue
        lines += [
            n.lineno
            for t in targets
            for n in ast.walk(t)
            if isinstance(n, ast.Attribute) and n.attr == "query"
        ]
    return lines


def test_reader_sends_search_posts_with_exactly_the_hashtag_keywords() -> None:
    found = _search_posts_keyword_sets(Path(reader.__file__).read_text(encoding="utf-8"))
    assert found == [_POSTS_KEYWORDS]


_OUTBOX_READ_KEYWORDS = {"peer", "msg_id"}


def test_request_carries_only_peer_and_msg_id() -> None:
    # Changed on purpose by spec 022: pins the keywords of the one new request.
    source = Path(reader.__file__).read_text(encoding="utf-8")
    found = [
        {kw.arg for kw in node.keywords}
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _called_name(node) == "GetOutboxReadDateRequest"
    ]
    assert found == [_OUTBOX_READ_KEYWORDS]


def test_search_posts_check_sees_query_and_allow_paid_stars() -> None:
    source = (
        "functions.channels.SearchPostsRequest(offset_rate=0, hashtag=h, query=q)\n"
        "functions.channels.SearchPostsRequest(offset_rate=0, hashtag=h, allow_paid_stars=1)\n"
        "SearchPostsRequest(offset_rate=0, hashtag=h, query=q)"
    )
    assert [kw - _POSTS_KEYWORDS for kw in _search_posts_keyword_sets(source)] == [
        {"query"},
        {"allow_paid_stars"},
        {"query"},
    ]


def test_reader_never_assigns_a_query_attribute() -> None:
    assert _query_assignments(Path(reader.__file__).read_text(encoding="utf-8")) == []


def test_query_assignment_check_sees_every_form() -> None:
    source = "r.query = q\nr.query += q\nr.query: str = q\na.b, r.query = 1, 2\nquery = 1\n"
    assert _query_assignments(source) == [1, 2, 3, 4]


def test_allow_paid_stars_appears_nowhere_in_src() -> None:
    hits = [
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "allow_paid_stars" in path.read_text(encoding="utf-8")
    ]
    assert hits == []


def test_from_user_is_always_an_input_peer_variable() -> None:
    """Spec 010 (tech spec 2.9): Telethon gets the sender only as the stored InputPeer, held in
    the local name `sender_peer`; never a number, a name, the `sender` argument or a call result.
    """
    tree = ast.parse(Path(reader.__file__).read_text(encoding="utf-8"))
    values = [
        kw.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for kw in node.keywords
        if kw.arg == "from_user"
    ]
    assert values, "the sender filter is no longer sent as from_user"
    assert all(isinstance(v, ast.Name) and v.id == "sender_peer" for v in values)
    # No way to smuggle it in through a dict of keyword arguments.
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == "from_user"]


# Spec 024 (technical spec 2.3): the tag search sends `SearchRequest` with exactly these
# keywords, never `from_id` or `saved_peer_id`. Before spec 024 no `SearchRequest` call existed.
_TAG_SEARCH_KEYWORDS = {
    "peer",
    "q",
    "filter",
    "min_date",
    "max_date",
    "offset_id",
    "add_offset",
    "limit",
    "max_id",
    "min_id",
    "hash",
    "saved_reaction",
}


def _search_keyword_sets(source: str) -> list[set[str | None]]:
    """The keyword names of every message search `SearchRequest(...)` call in `source`."""
    return [{kw.arg for kw in node.keywords} for node in _search_request_calls(source)]


# Spec 018: the topic search (`search_topic_page`).
_TOPIC_SEARCH_KEYWORDS = (_TAG_SEARCH_KEYWORDS - {"saved_reaction"}) | {"from_id", "top_msg_id"}

# Spec 031: the mention search (`mentions_page`) sends the same keyword set as the topic
# search — an empty query and the "mentions me" filter, never words, a sender or a topic.
_MENTION_SEARCH_KEYWORDS = _TOPIC_SEARCH_KEYWORDS


def test_search_request_keywords_are_pinned() -> None:
    found = _search_keyword_sets(Path(reader.__file__).read_text(encoding="utf-8"))
    # Changed on purpose by spec 031: the mention search is the second SearchRequest, between
    # the topic search and the tag search. Old value: [_TOPIC_SEARCH_KEYWORDS, _TAG_SEARCH_KEYWORDS]
    # Changed on purpose by spec 037: the pinned search follows the
    # topic search, with the keyword set of the mention search.
    assert found == [
        _TOPIC_SEARCH_KEYWORDS,
        _MENTION_SEARCH_KEYWORDS,
        _MENTION_SEARCH_KEYWORDS,
        # Spec 042: the search by type, no new keyword.
        _TOPIC_SEARCH_KEYWORDS,
        _TAG_SEARCH_KEYWORDS,
    ]


def test_search_request_check_sees_from_id_and_saved_peer_id() -> None:
    source = (
        "functions.messages.SearchRequest(peer=p, q=q, from_id=x)\n"
        "SearchRequest(peer=p, q=q, saved_peer_id=y)\n"
        "functions.messages.SearchRequest(peer=p, **extra)"
    )
    assert [kw - _TAG_SEARCH_KEYWORDS for kw in _search_keyword_sets(source)] == [
        {"from_id"},
        {"saved_peer_id"},
        {None},
    ]


# Spec 026 (technical spec 2.3): poll_voters sends `GetPollVotesRequest` with exactly these
# keywords. Before spec 026 no such call existed.
_POLL_VOTES_KEYWORDS = {"peer", "id", "limit", "option", "offset"}


def _poll_votes_keyword_sets(source: str) -> list[set[str | None]]:
    """The keyword names of every `GetPollVotesRequest(...)` call in `source`."""
    return [
        {kw.arg for kw in node.keywords}
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _called_name(node) == "GetPollVotesRequest"
    ]


def test_poll_votes_request_keywords_are_pinned() -> None:
    found = _poll_votes_keyword_sets(Path(reader.__file__).read_text(encoding="utf-8"))
    assert found == [_POLL_VOTES_KEYWORDS]


def test_poll_votes_check_sees_an_extra_keyword_and_a_dict_of_arguments() -> None:
    source = (
        "functions.messages.GetPollVotesRequest(peer=p, id=i, limit=l, option=o, offset=f)\n"
        "GetPollVotesRequest(peer=p, id=i, limit=l, q=x)\n"
        "functions.messages.GetPollVotesRequest(peer=p, **extra)"
    )
    assert [kw - _POLL_VOTES_KEYWORDS for kw in _poll_votes_keyword_sets(source)] == [
        set(),
        {"q"},
        {None},
    ]


# Spec 038: who reacted sends `GetMessageReactionsListRequest` with exactly these keywords
# (no `reaction` filter). Before spec 038 no such call existed.
def test_reaction_list_request_keywords_are_pinned() -> None:
    source = Path(reader.__file__).read_text(encoding="utf-8")
    found = [
        {kw.arg for kw in node.keywords}
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _called_name(node) == "GetMessageReactionsListRequest"
    ]
    assert found == [{"peer", "id", "limit", "offset"}]


def test_forbidden_request_words_catch_the_real_vote_request() -> None:
    # Spec 026: casting a vote is a write. It is caught by its own word, not only by "Send".
    from telethon.tl import functions

    name = functions.messages.SendVoteRequest.__name__
    assert "SendVote" in _FORBIDDEN_REQUEST_WORDS
    assert "SendVote" in name
    assert name not in _REQUESTS_ALLOWED
    assert "GetPollVotesRequest" in _REQUESTS_ALLOWED


# Spec 031 (technical spec 2.2): the mention search is a `SearchRequest` like the topic and
# tag searches; only its filter differs. Every such call uses one of these two filters, and
# the "mentions me" call never carries words (an empty query, so no paid word search).
# Spec 037: plus the pinned filter.
_SEARCH_FILTERS = {
    "InputMessagesFilterEmpty",
    "InputMessagesFilterMyMentions",
    "InputMessagesFilterPinned",
}

# Spec 042: the search by type builds its filter in one helper,
# which builds only the empty filter and these three.
_CONTENT_HELPER = "_content_filter"
_CONTENT_FILTERS = {
    "InputMessagesFilterEmpty",
    "InputMessagesFilterUrl",
    "InputMessagesFilterDocument",
    "InputMessagesFilterPhotos",
    "InputMessagesFilterRoundVoice",  # spec 057
}


def _search_request_calls(source: str) -> list[ast.Call]:
    """The calls of the message search. `contacts.SearchRequest` has the same class name and is
    pinned on its own (spec 062)."""
    return [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and _called_name(node) == "SearchRequest"
        and not ast.unparse(node.func).endswith("contacts.SearchRequest")
    ]


# Spec 062: the exact fields of the new requests.
_NEW_REQUEST_FIELDS = {
    "contacts.SearchRequest": {"q", "limit"},
    "channels.GetFullChannelRequest": {"channel"},
    "messages.GetFullChatRequest": {"chat_id"},
    "messages.GetScheduledHistoryRequest": {"peer", "hash"},
}


def _new_request_problems(source: str) -> list[str]:
    """What is wrong with the calls of the spec 062 requests in `source`."""
    found: dict[str, int] = {}
    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func).removeprefix("functions.")
        if name not in _NEW_REQUEST_FIELDS:
            continue
        found[name] = found.get(name, 0) + 1
        if node.args or {kw.arg for kw in node.keywords} != _NEW_REQUEST_FIELDS[name]:
            problems.append(f"fields of {name}")
        value = next((kw.value for kw in node.keywords if kw.arg == "hash"), None)
        if value is not None and not (isinstance(value, ast.Constant) and value.value == 0):
            problems.append(f"hash of {name}")
    problems += [f"{name} {n} times" for name, n in sorted(found.items()) if n != 1]
    return problems


def test_new_request_fields_are_pinned() -> None:
    source = Path(reader.__file__).read_text(encoding="utf-8")
    assert _new_request_problems(source) == []
    for name in _NEW_REQUEST_FIELDS:
        assert f"functions.{name}(" in source


@pytest.mark.parametrize(
    "source",
    [
        "functions.contacts.SearchRequest(q=w, limit=50, bots=True)",
        "functions.channels.GetFullChannelRequest(c)",
        "functions.messages.GetFullChatRequest(chat_id=1, extra=2)",
        "functions.messages.GetScheduledHistoryRequest(peer=p, hash=h)",
    ],
)
def test_the_field_check_sees_a_change(source: str) -> None:
    assert _new_request_problems(source) != []


def test_the_message_search_pins_leave_out_the_contact_search() -> None:
    source = (
        "functions.contacts.SearchRequest(q=words, limit=50)\n"
        "functions.messages.SearchRequest(peer=p, q=q)\n"
    )
    assert _search_keyword_sets(source) == [{"peer", "q"}]


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _search_filter_names(source: str) -> list[str | None]:
    names: list[str | None] = []
    for call in _search_request_calls(source):
        value = _keyword(call, "filter")
        names.append(_called_name(value) if isinstance(value, ast.Call) else None)
    return names


def test_search_request_filters_are_pinned_and_the_mention_search_has_no_words() -> None:
    source = Path(reader.__file__).read_text(encoding="utf-8")
    names = _search_filter_names(source)
    assert set(names) == _SEARCH_FILTERS | {_CONTENT_HELPER}
    [helper] = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == _CONTENT_HELPER
    ]
    built = {_called_name(n) for n in ast.walk(helper) if isinstance(n, ast.Call)}
    assert built == _CONTENT_FILTERS
    assert names.count("InputMessagesFilterMyMentions") == 1
    for call in _search_request_calls(source):
        filter_value = _keyword(call, "filter")
        assert isinstance(filter_value, ast.Call)
        if _called_name(filter_value) == "InputMessagesFilterMyMentions":
            query = _keyword(call, "q")
            assert isinstance(query, ast.Constant) and query.value == ""


def test_the_all_chats_search_takes_its_filter_from_the_helper() -> None:
    tree = ast.parse(Path(reader.__file__).read_text(encoding="utf-8"))
    filters = [
        _keyword(node, "filter")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _called_name(node) == "SearchGlobalRequest"
    ]
    assert [ast.unparse(f) for f in filters if f is not None] == [f"{_CONTENT_HELPER}(content)"]
    assert len(filters) == 1


def test_search_filter_check_sees_another_filter_and_a_missing_one() -> None:
    source = (
        "SearchRequest(q='', filter=types.InputMessagesFilterPhotos())\n"
        "functions.messages.SearchRequest(q=q)\n"
    )
    assert _search_filter_names(source) == ["InputMessagesFilterPhotos", None]
