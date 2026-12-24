"""Links and rich-post text (spec 040). Pure: no Telethon, no service."""

import posixpath
import re
import unicodedata
from collections.abc import Container, Sequence
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit

from tg_reader import errors
from tg_reader.names import LINE_BREAKS, SHORTENED, display_name
from tg_reader.telegram.models import Link, RichLine, RichRef

MAX_LINK_LINES = 20  # hidden-link lines of one message
MAX_WORDS = 80
MAX_ADDRESS = 500

# Hosts whose path names a Telegram chat; `<name>.<host>` names one too.
TELEGRAM_HOSTS = ("t.me", "telegram.me", "telegram.dog")
_USERNAME = re.compile(r"[A-Za-z0-9_]+")
_NUMBER = re.compile(r"[0-9]{1,18}")
_CHANNEL_BASE = -1_000_000_000_000
# First path words that name no chat.
_NOT_A_CHAT = frozenset({"joinchat", "addlist", "addstickers", "addemoji", "addtheme"})


@dataclass(frozen=True)
class ChatTarget:
    """What a Telegram address points at. With neither a name nor a number the address
    could not be read, and it is treated as a hidden chat."""

    username: str | None = None
    chat_id: int | None = None  # marked number
    topics: frozenset[int] = frozenset()  # numbers that may be the forum topic
    channel_id: int | None = None  # the same bare number read as a channel or supergroup


def chat_target(address: str) -> ChatTarget | None:
    """The chat an address points at, or `None` for an address that names no Telegram chat.
    No request is made; only the address is read."""
    cleaned = "".join(ch for ch in address if ch.isprintable() and not ch.isspace())
    cleaned = cleaned.replace("\\", "/")
    lower = cleaned.casefold()
    try:
        if lower.startswith("tg:"):
            return _tg_target(cleaned[3:].lstrip("/"))
        if re.match(r"(?i)https?:", cleaned):
            cleaned = "http://" + cleaned.split(":", 1)[1].lstrip("/")
        elif "://" in cleaned or lower.startswith(("mailto:", "tel:")):
            return None
        else:
            cleaned = "http://" + cleaned.lstrip("/")
        parts = urlsplit(cleaned)
        host = unquote(parts.hostname or "").casefold().rstrip(".").removeprefix("www.")
    except ValueError:
        return ChatTarget() if any(name in lower for name in TELEGRAM_HOSTS) else None
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if host not in TELEGRAM_HOSTS:
        name, _, rest = host.partition(".")
        if rest not in TELEGRAM_HOSTS:
            return None
        segments = [name, *segments]
    path = posixpath.normpath("/".join(["", *segments])).split("/")
    return _path_target([s for s in path if s and s != "."], parse_qs(parts.query))


def _numbers(values: Sequence[str]) -> frozenset[int]:
    return frozenset(int(v) for v in values if _NUMBER.fullmatch(v))


def _path_target(segments: list[str], query: dict[str, list[str]]) -> ChatTarget | None:
    if not segments:
        return None
    first, rest = segments[0].casefold(), segments[1:]
    topics = _numbers([*query.get("topic", []), *query.get("thread", [])])
    if first.startswith(("+", "$")) or first in _NOT_A_CHAT:
        return None
    if first == "share":
        return chat_target(query["url"][0]) if query.get("url") else None
    if first == "c" or (first == "boost" and not rest):
        number = rest[0] if first == "c" and rest else (query.get("c") or [""])[0]
        if not _NUMBER.fullmatch(number):
            return ChatTarget() if first == "c" else None
        return ChatTarget(chat_id=_CHANNEL_BASE - int(number), topics=topics | _numbers(rest[1:2]))
    if first in ("s", "boost"):
        first, rest = (rest[0].casefold(), rest[1:]) if rest else ("", [])
    name = first.removeprefix("@")
    if not _USERNAME.fullmatch(name):
        return None
    return ChatTarget(username=name, topics=topics | _numbers(rest[:1]))


def _tg_target(rest: str) -> ChatTarget | None:
    action, _, query_text = rest.partition("?")
    action = action.strip("/").casefold()
    query = {key.casefold(): value for key, value in parse_qs(query_text).items()}

    def first(key: str) -> str:
        return query.get(key, [""])[0]

    topics = _numbers([first("topic"), first("thread")])
    if action == "resolve" and first("domain"):
        return ChatTarget(
            username=first("domain").casefold().removeprefix("@"),
            topics=topics | _numbers([first("post")]),
        )
    if action == "privatepost":
        if not _NUMBER.fullmatch(first("channel")):
            return ChatTarget()
        # `post` may be a topic number: it is counted as one (show less, never more).
        return ChatTarget(
            chat_id=_CHANNEL_BASE - int(first("channel")),
            topics=topics | _numbers([first("post")]),
        )
    if action == "openmessage" and first("chat_id"):
        # The bare number of a small group, or of a channel or supergroup: both are checked.
        # With a `user_id` too it is unclear which chat is meant.
        if first("user_id") or not _NUMBER.fullmatch(first("chat_id")):
            return ChatTarget()
        number = int(first("chat_id"))
        return ChatTarget(
            chat_id=-number,
            topics=topics | _numbers([first("message_id")]),
            channel_id=_CHANNEL_BASE - number,
        )
    for key in ("user_id", "id"):
        if action in ("user", "openmessage") and _NUMBER.fullmatch(first(key)):
            return ChatTarget(chat_id=int(first(key)))
    if action == "msg_url" and first("url"):
        return chat_target(first("url"))
    return None


# --- Which links are hidden, and what an address may show (spec 040, B1 and B2) ----------------


def is_visible(words: str, address: str) -> bool:
    """True when the words are the address: equal after `casefold`, with or without
    `http://`, `https://`, `mailto:`, `tel:` and a last "/"."""

    def bare(value: str) -> str:
        value = value.strip().casefold()
        for prefix in ("http://", "https://", "mailto:", "tel:"):
            value = value.removeprefix(prefix)
        return value.rstrip("/")

    return bare(words) == bare(address)


_SECRET_WORDS = (
    "token",
    "key",
    "secret",
    "auth",
    "sig",
    "pass",
    "pwd",
    "code",
    "session",
    "otp",
    "jwt",
    "invite",
)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
_BOT = re.compile(r"(?i)bot[0-9]+:")
_SLUG_CODE = re.compile(r"(?i)tg:/*(?:addlist|giftcode)\b")  # its `slug` is the code
_USERINFO = re.compile(r"//[^/?#]*@")
_PARAMETER = re.compile(r"(?:^|[?#&;/])([^=?#&;/]*)=")
# "scheme://", or one of the schemes written without "//"; anything else starts at the host.
_HEAD = re.compile(r"(?i)https?:[/\\]*|[a-z][a-z0-9+.-]*://|(?:mailto|tel|tg|data|javascript):")


def _plain(value: str) -> str:
    """`value` percent-decoded until it no longer changes, without invisible characters."""
    for _ in range(5):
        decoded = unquote(value)
        if decoded == value:
            break
        value = decoded
    return "".join(ch for ch in value if unicodedata.category(ch) not in ("Cc", "Cf"))


def _secret_name(name: str) -> bool:
    name = _plain(name).casefold()
    return any(word in name for word in _SECRET_WORDS)


def _holds_secret(value: str) -> bool:
    """True when a decoded value itself carries something to hide (an address in an address)."""
    return bool(
        _JWT.search(value)
        or _BOT.search(value)
        or _USERINFO.search(value)
        or any(_secret_name(name) for name in _PARAMETER.findall(value))
    )


def _mask_parameter(part: str) -> str:
    name, equals, value = part.partition("=")
    if equals:
        hide = _secret_name(name) or _holds_secret(_plain(value))
        return f"{name}=…" if hide and value else part
    decoded = _plain(part)
    if _holds_secret(decoded) or ("=" in decoded and _secret_name(decoded.partition("=")[0])):
        return "…"
    return part


def _mask_segment(segment: str) -> str:
    decoded = _plain(segment)
    if _JWT.search(decoded):
        return "…"
    if _BOT.match(decoded):
        return "bot…"
    if ";" in segment:
        return ";".join(_mask_parameter(part) for part in segment.split(";"))
    return _mask_parameter(segment)


def mask(address: str) -> str:
    """`address` as one line without spaces, with "…" in place of what may be secret: a user
    name and password, a secret-looking parameter, a web or bot token, a chat invite code.
    It works on the text, so an address that no parser accepts still shows less, never more."""
    address = "".join(" " if ch in LINE_BREAKS or ch == "\t" else ch for ch in address)
    address = "".join(ch for ch in address if unicodedata.category(ch) not in ("Cc", "Cf"))
    head_match = _HEAD.match(address)
    head = head_match.group() if head_match else ""
    rest = address[len(head) :]
    opaque = bool(head) and head.endswith(":")
    authority = ""
    if not opaque:
        authority = re.split(r"[/\\?#]", rest, maxsplit=1)[0]
        rest = rest[len(authority) :]
        if "@" in authority:
            authority = "…@" + authority.rsplit("@", 1)[1]
        if _JWT.search(_plain(authority)):
            authority = _JWT.sub("…", authority) if "%" not in authority else "…"
    cut = re.search(r"[?#]", rest)
    path, tail = (rest[: cut.start()], rest[cut.start() :]) if cut else (rest, "")
    if not opaque:
        segments = re.split(r"([/\\])", path)
        segments[::2] = [_mask_segment(s) for s in segments[::2]]
        if chat_target_host(head + authority):
            _mask_invite(segments)
        path = "".join(segments)
    parts = re.split(r"([?#&;])", tail)
    parts[::2] = [_mask_parameter(p) for p in parts[::2]]
    if _SLUG_CODE.match(address):
        parts[::2] = [re.sub(r"(?i)^(slug=).+", r"\1…", p) for p in parts[::2]]
    if head.casefold().startswith("tg:") or chat_target_host(head + authority):
        # The `hash` of a Telegram address confirms a phone number.
        parts[::2] = [re.sub(r"(?i)^(hash=).+", r"\1…", p) for p in parts[::2]]
    return (head + authority + path + "".join(parts)).replace(" ", "%20")


def chat_target_host(address: str) -> bool:
    """True when the host of `address` is one of Telegram's."""
    host = re.sub(r"(?i)^[a-z][a-z0-9+.-]*:[/\\]*", "", address).rsplit("@", 1)[-1]
    host = _plain(host.partition(":")[0]).casefold().rstrip(".").removeprefix("www.")
    return host in TELEGRAM_HOSTS


def _mask_invite(segments: list[str]) -> None:
    """The code of a chat or folder invite, a sign-in or a gift; `segments` alternates words
    and "/"."""
    words = [i for i in range(0, len(segments), 2) if segments[i]]
    if not words:
        return
    first = _plain(segments[words[0]]).casefold()
    if first.startswith("+"):
        segments[words[0]] = "+…"
    elif first in ("joinchat", "addlist", "login", "giftcode") and len(words) > 1:
        segments[words[1]] = "…"


def _shown_address(address: str) -> str:
    shown = mask(address)
    return shown if len(shown) <= MAX_ADDRESS else shown[:MAX_ADDRESS] + SHORTENED


def link_lines(links: Sequence[Link], *, cut: Container[tuple[str, str]] = ()) -> list[str]:
    """The reader's lines for the hidden links of one message, one per different pair of
    address and words, at most `MAX_LINK_LINES`. A visible address whose (address, words) is
    in `cut`, because the text cut took it away (spec 042), gets a line too."""
    pairs: dict[tuple[str, str], Link] = {}
    for link in links:
        wanted = link.hidden or (link.address, link.words) in cut
        if wanted and (link.checked or not link.refs):
            pairs.setdefault((link.address, link.words), link)
    lines = []
    for link in list(pairs.values())[:MAX_LINK_LINES]:
        words = display_name(link.words)[:MAX_WORDS]
        # Closed by default: until the hidden-chat rule has passed a link (`checked`), an
        # address of a Telegram chat is not shown.
        if link.chat_hidden or (not link.checked and chat_target(link.address) is not None):
            where = errors.HIDDEN_CHAT
            words = link.stand_in or words
        else:
            where = _shown_address(link.address)
        lines.append(
            errors.hidden_link(where, words) if link.hidden else errors.visible_link(where)
        )
    if len(pairs) > MAX_LINK_LINES:
        rest = len(pairs) - MAX_LINK_LINES
        only_hidden = all(link.hidden for link in pairs.values())
        lines.append((errors.more_hidden_links if only_hidden else errors.more_links)(rest))
    return lines


def compose(
    plain: str, lines: Sequence[RichLine], refs: Sequence[RichRef], hidden: Container[int]
) -> str:
    """The text of a message: the plain text, then the rich text when it differs. The lines
    guarded by a hidden ref give that ref's one replacement line."""
    shown: list[str] = []
    said: set[int] = set()
    for line in lines:
        closed = next((ref for ref in reversed(line.refs) if ref in hidden), None)
        if closed is None:
            shown.append(line.prefix + line.body)
        elif closed not in said:
            said.add(closed)
            shown.append(line.prefix + refs[closed].replacement)
    rich = "\n".join(shown)
    if not rich or rich == plain:
        return plain
    return f"{plain}\n{rich}" if plain else rich
