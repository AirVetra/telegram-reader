"""A Telegram message link given as `chat` (spec 061, technical spec 2.1). Pure: no Telethon,
no service, no request.

`links.chat_targets` reads addresses to hide them and finds more than is there on purpose. This
parser decides what to open, so it is strict: nothing is decoded and every doubt is a refusal.
"""

import re
from dataclasses import dataclass

from tg_reader import errors, links
from tg_reader.errors import InvalidInput

_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog"})
_SUBDOMAIN_OF = ".t.me"
MAX_LINK = 512
MAX_MESSAGE = 2_147_483_647
_MAX_CHANNEL = 999_999_999_999
_CHANNEL_BASE = 10**12  # chat number -100<id>, as in `models.message_link`
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")  # the rule of `service._PUBLIC_NAME`
_DIGITS = re.compile(r"[0-9]{1,19}")  # a longer one is no number of Telegram
# Reserved on https://core.telegram.org/api/links (read 26 Dec 2026), the words of the technical
# spec and the words that `links` knows to name no chat.
_RESERVED = (
    frozenset(
        {
            "addemoji",
            "addlist",
            "addstickers",
            "addstyle",
            "addtheme",
            "auction",
            "auth",
            "boost",
            "call",
            "confirmphone",
            "contact",
            "giftcode",
            "invoice",
            "joinchat",
            "login",
            "m",
            "nft",
            "proxy",
            "setlanguage",
            "share",
            "socks",
            "web",
            "a",
            "k",
            "z",
            "c",
            "s",
            "iv",
            "bg",
            "msg",
            "newbot",
            "oauth",
        }
    )
    | links._NOT_A_CHAT
    | links._UNDECIDABLE
)
_COMMON_KEYS = frozenset({"single", "thread", "comment", "t", "task", "option", "text", "profile"})
_TG_KEYS = {
    "resolve": _COMMON_KEYS | {"domain", "post"},
    "privatepost": _COMMON_KEYS | {"channel", "post"},
}
_HTTP = re.compile(r"(?i)https?://")
# "tg:" begins a link with "//", with one word and "?", "/", "#" or "&" directly after it, or
# as a known action alone. So a chat name such as "TG: Team updates" stays a name, and an
# action that no list holds is still refused.
_TG_LINK = re.compile(rf"(?i)tg:(?://|[a-z_]+[?/#&]|{links._TG_ACTION}\Z)")


@dataclass(frozen=True)
class LinkInput:
    """What a link names. `chat` is "@name" or "-100..."."""

    chat: str
    message: int | None = None
    thread: int | None = None
    comment: int | None = None


def parse(text: str) -> LinkInput | None:
    """`None` when `text` is not a Telegram link. Raises `InvalidInput` for a Telegram link that
    the reader does not open; the refusal never repeats the link."""
    link = text.strip()
    if _TG_LINK.match(link):
        return _parse_tg(link[3:].removeprefix("//"))
    rest = _HTTP.sub("", link, count=1) if _HTTP.match(link) else link
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    host = authority.rsplit("@", 1)[-1].split(":", 1)[0]
    subdomain = None
    if host.lower().endswith(_SUBDOMAIN_OF):
        subdomain = host[: -len(_SUBDOMAIN_OF)]
        if not _is_name(subdomain):
            return None
    elif host.lower() not in _HOSTS:
        return None
    after = rest[len(authority) :]
    if subdomain is None and after in ("", "/"):
        return None  # a bare host names nothing
    path, query = _split_query(after)
    parts = _path_parts(path)
    if subdomain is not None:
        parts = [subdomain, *parts]
    if parts and (parts[0].startswith("+") or parts[0].lower() == "joinchat"):
        raise InvalidInput(errors.INVITE_OR_PHONE_LINK)
    _check(link)
    if authority != host:
        raise _no_chat()  # a user name or a port beside the host
    return _from_path(parts, _parameters(query, _COMMON_KEYS))


def _no_chat() -> InvalidInput:
    return InvalidInput(errors.LINK_NAMES_NO_CHAT)


def _is_name(name: str) -> bool:
    return bool(_NAME.fullmatch(name)) and name.lower() not in _RESERVED


def _split_query(after: str) -> tuple[str, str]:
    """The path and the query of what follows the host; the fragment is dropped."""
    path, _, query = after.partition("#")[0].partition("?")
    return path, query


def _path_parts(path: str) -> list[str]:
    path = path.removeprefix("/").removesuffix("/")  # one last "/" does not matter
    return path.split("/") if path else []


def _check(link: str) -> None:
    """Length and characters of the whole link. A `text` parameter may hold "%": it is dropped
    unread."""
    if len(link) > MAX_LINK or not link.isascii() or not link.isprintable() or " " in link:
        raise _no_chat()
    address, _, fragment = link.partition("#")
    before, mark, query = address.partition("?")
    kept = "&".join(p for p in query.split("&") if p.partition("=")[0].lower() != "text")
    checked = before + mark + kept + fragment
    if "%" in checked or "\\" in link or "@" in fragment:
        raise _no_chat()


def _parameters(query: str, allowed: frozenset[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for piece in query.split("&"):
        if not piece:
            continue
        key, _, value = piece.partition("=")
        key = key.lower()
        if key not in allowed:
            raise _no_chat()
        if key in found:
            raise InvalidInput(errors.link_two_values(key))
        found[key] = value
    return found


def _number(text: str, high: int = MAX_MESSAGE) -> int:
    if not _DIGITS.fullmatch(text) or not 1 <= int(text) <= high:
        raise _no_chat()
    return int(text)


def _channel(text: str) -> str:
    return str(-(_CHANNEL_BASE + _number(text, _MAX_CHANNEL)))


def _from_path(parts: list[str], query: dict[str, str]) -> LinkInput:
    """`[s/]name[/N]`, `name/T/N`, `c/C[/N]` or `c/C/T/N`."""
    if not parts:
        raise _no_chat()
    head = parts[0].lower()
    if head == "c" and len(parts) >= 2:
        chat, numbers = _channel(parts[1]), parts[2:]
    elif head == "s" and len(parts) in (2, 3) and _is_name(parts[1]) and not query:
        chat, numbers = f"@{parts[1]}", parts[2:]
    elif _is_name(parts[0]):
        chat, numbers = f"@{parts[0]}", parts[1:]
    else:
        raise _no_chat()
    if len(numbers) > 2:
        raise _no_chat()
    message = _number(numbers[-1]) if numbers else None
    thread = _number(numbers[0]) if len(numbers) == 2 else None
    return _with_query(chat, message, thread, query)


def _with_query(
    chat: str, message: int | None, thread: int | None, query: dict[str, str]
) -> LinkInput:
    comment = None
    if "thread" in query:
        given = _number(query["thread"])
        if thread is not None and thread != given:
            raise InvalidInput(errors.link_two_values("thread"))
        thread = given
    if "comment" in query:
        comment = _number(query["comment"])
    if message is None and ("thread" in query or comment is not None):
        raise _no_chat()
    return LinkInput(chat, message, thread, comment)


def _parse_tg(rest: str) -> LinkInput:
    action, _, query = rest.partition("#")[0].partition("?")
    action = action.removesuffix("/").lower()
    keys = {piece.partition("=")[0].lower() for piece in query.split("&")}
    if action == "join" or (action == "resolve" and "phone" in keys):
        raise InvalidInput(errors.INVITE_OR_PHONE_LINK)
    _check(f"tg:{rest}")
    allowed = _TG_KEYS.get(action)
    if allowed is None:
        raise _no_chat()
    found = _parameters(query, allowed)
    if action == "resolve":
        name = found.pop("domain", "")
        if not _is_name(name):
            raise _no_chat()
        chat = f"@{name}"
    else:
        chat = _channel(found.pop("channel", ""))
    post = found.pop("post", None)
    return _with_query(chat, None if post is None else _number(post), None, found)
