"""Links and rich-post text (spec 040). Pure: no Telethon, no service."""

import logging
import posixpath
import re
import unicodedata
from collections.abc import Container, Sequence
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit

from tg_reader import errors
from tg_reader.names import LINE_BREAKS, SHORTENED, display_name
from tg_reader.telegram.models import Link, RichLine, RichRef

_log = logging.getLogger(__name__)

MAX_LINK_LINES = 20  # hidden-link lines of one message
MAX_WORDS = 80
MAX_ADDRESS = 500

# Hosts whose path names a Telegram chat; `<name>.<host>` names one too.
TELEGRAM_HOSTS = ("t.me", "telegram.me", "telegram.dog", "telesco.pe")
# Hosts of Telegram's web apps, which name the chat after "#".
_WEB_HOSTS = ("web.telegram.org", "webk.telegram.org", "webz.telegram.org", "weba.telegram.org")
_USERNAME = re.compile(r"[A-Za-z0-9_]+")
_NUMBER = re.compile(r"[0-9]{1,18}")
_CHANNEL_BASE = -1_000_000_000_000
# First path words and `tg:` actions that name no chat (what they carry is still read).
_NOT_A_CHAT = frozenset(
    [
        "joinchat",
        "addlist",
        "addstickers",
        "addemoji",
        "addtheme",
        "login",
        "giftcode",
        "confirmphone",
        "proxy",
        "socks",
        "setlanguage",
        "bg",
        "invoice",
        "share",
        "msg",
    ]
)
_TG_NOT_A_CHAT = frozenset(
    [
        "join",
        "addlist",
        "addstickers",
        "addemoji",
        "addtheme",
        "login",
        "giftcode",
        "confirmphone",
        "proxy",
        "socks",
        "setlanguage",
        "bg",
        "invoice",
        "msg",
        "msg_url",
        "share",
        "settings",
        "passport",
    ]
)
# First path words that lead to someone the address does not name.
_UNDECIDABLE = frozenset({"contact", "m", "nft", "call"})
# Inside another address "tg:" begins one where a word begins, with "//" or an action that
# Telegram has. Anywhere else it needs such an action with "//" before it or "/" or "?" after
# it: the line break before a link is gone from the joined text. "mtg:lands", "?tag=tg:news"
# and "Portg:resolve" are words of other sites.
_TG_ACTIONS = ("resolve", "privatepost", "openmessage", "user", "boost", *sorted(_TG_NOT_A_CHAT))
_TG_ACTION = f"(?:{'|'.join(_TG_ACTIONS)})"
_TG_START = (
    rf"(?:(?<![A-Za-z0-9_])tg:(?=//|{_TG_ACTION}(?![A-Za-z0-9_]))"
    rf"|tg:(?=//{_TG_ACTION}(?![A-Za-z0-9_])|{_TG_ACTION}[/?]))"
)
_TG_INSIDE = re.compile(rf"(?i){_TG_START}")
_REST = r"""[^\s"'<>]*"""  # the rest of an address inside another one
# An address inside another one, wherever it starts.
_INNER = re.compile(rf"(?i)(?=((?:{_TG_START}|intent:|android-app:|https?:[/\\]*){_REST}))")
_INNER_TG = re.compile(rf"(?i)(?=({_TG_START}{_REST}))")
# A Telegram host among the words of a parameter, written without a scheme: "join t.me/name".
_HOST_IN_WORDS = re.compile(
    r"(?i)(?<![\w.\-/])(?://)?(?:[a-z0-9_-]+\.)?"
    rf"(?:{'|'.join(map(re.escape, (*TELEGRAM_HOSTS, *_WEB_HOSTS)))})"
    r"""(?![a-z0-9_-]|\.[a-z0-9])[^\s"'<>]*"""
)
# What Unicode calls "default ignorable": nothing is seen of it, and a host name is read as if
# it were not there (UTS #46). Only some of it is a format character.
_UNSEEN = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)
_AFTER_A_LINK = ".,;:!?)]}"  # punctuation that ends a sentence, not an address
_WEB_NUMBER = re.compile(r"(-?[0-9]{1,18})(?:_([0-9]{1,18}))?")
_LEGACY_PEER = re.compile(r"([ucsg])([0-9]{1,18})(?:_.*)?")
# What one link may hold before the check stops: the link is then hidden (spec 054). Every
# limit ends all work, so a link costs a bounded time whatever it holds.
MAX_CHECKED_ADDRESS = 4096  # characters: a whole message
_MAX_DEPTH = 5  # addresses inside addresses
_MAX_ADDRESSES = 30  # addresses read
_MAX_INNER = 50  # places inside them where an address begins
_MAX_TARGETS = 30  # chats named


@dataclass(frozen=True)
class ChatTarget:
    """What a Telegram address points at. With neither a name nor a number the address
    could not be decided, and it is treated as a hidden chat."""

    username: str | None = None
    chat_id: int | None = None  # marked number
    topics: frozenset[int] = frozenset()  # numbers that may be the forum topic
    channel_id: int | None = None  # the same bare number read as a channel or supergroup


_UNDECIDED = ChatTarget()


class _OverLimit(Exception):
    """A link holds more than is checked."""


def chat_targets(address: str) -> tuple[ChatTarget, ...]:
    """Every chat an address names (spec 040, spec 054): the one it points at and those of the
    addresses inside it. Empty when it names no Telegram chat. A `ChatTarget()` stands for a
    part that cannot be decided. No request is made; only the address is read."""
    if len(address) > MAX_CHECKED_ADDRESS:
        return (_UNDECIDED,)
    reader = _AddressReader()
    try:
        reader.read(address, 0)
    except _OverLimit:
        return (_UNDECIDED,)
    except Exception:  # one link must never fail a whole answer: it is hidden instead
        _log.warning("a link could not be checked and is hidden")
        return (_UNDECIDED,)
    targets = tuple(dict.fromkeys(reader.found))
    return targets if len(targets) <= _MAX_TARGETS else (_UNDECIDED,)


def _numbers(values: Sequence[str]) -> frozenset[int]:
    return frozenset(int(v) for v in values if _NUMBER.fullmatch(v))


def _host(name: str) -> str:
    """A host name as a browser reads it: also with full-width letters and other dots."""
    name = unicodedata.normalize("NFKC", unquote(name)).replace("\u3002", ".")
    return _UNSEEN.sub("", name).casefold().rstrip(".").removeprefix("www.")


def _is_web_host(host: str) -> bool:
    return host in _WEB_HOSTS or host.endswith(".web.telegram.org")


def _is_telegram(address: str) -> bool:
    """True when the text is itself a Telegram address, with or without a scheme."""
    lower = address.casefold()
    if lower.startswith("intent:"):
        return True
    if lower.startswith("android-app:"):
        return "org.telegram." in lower
    if lower.startswith("tg:"):
        return _TG_INSIDE.match(lower) is not None
    rest = re.sub(r"^https?:", "", lower).lstrip("/\\")
    host = _host(re.split(r"[/\\?#&]", rest, maxsplit=1)[0].rsplit("@", 1)[-1].partition(":")[0])
    return host in TELEGRAM_HOSTS or host.partition(".")[2] in TELEGRAM_HOSTS or _is_web_host(host)


def _compact(address: str) -> str:
    """`address` without spaces and characters that are not printed."""
    return "".join(ch for ch in address if ch.isprintable() and not ch.isspace())


def _encoded_too_deep(value: str) -> bool:
    """True when `value` still changes after the five rounds of decoding that are read."""
    for _ in range(5):
        decoded = unquote(value)
        if decoded == value:
            return False
        value = decoded
    return unquote(value) != value


def _words(value: str) -> str:
    """A value percent-decoded and read as text: a line break or a tab is a space, a format
    character is gone, and full-width letters and dots are plain ones."""
    for _ in range(5):
        decoded = unquote(value)
        if decoded == value:
            break
        value = decoded
    kept = (ch for ch in value if unicodedata.category(ch) != "Cf")
    value = "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in kept)
    return unicodedata.normalize("NFKC", value).replace("\u3002", ".")


class _AddressReader:
    """Collects the chats of one address and of the addresses inside it."""

    def __init__(self) -> None:
        self.found: list[ChatTarget] = []
        self._seen: set[str] = set()
        self._starts = 0

    def read(self, address: str, depth: int) -> None:
        if address in self._seen:
            return
        if depth > _MAX_DEPTH or len(self._seen) >= _MAX_ADDRESSES:
            raise _OverLimit
        self._seen.add(address)
        spaced = address.replace("\\", "/")
        cleaned = _compact(spaced)
        if _encoded_too_deep(cleaned):
            raise _OverLimit
        try:
            self._outer(cleaned, depth)
        except ValueError:
            # Compared as a host is: decoded, plain letters, without unseen characters.
            text = _UNSEEN.sub("", _words(cleaned)).casefold()
            if any(name in text for name in (*TELEGRAM_HOSTS, *_WEB_HOSTS)):
                self.found.append(_UNDECIDED)
        self._inside(cleaned, spaced, depth)

    def _count_start(self) -> None:
        self._starts += 1
        if self._starts > _MAX_INNER:
            raise _OverLimit

    def _inside(self, address: str, spaced: str, depth: int) -> None:
        """The Telegram addresses an address carries: a full one anywhere in it (a redirect,
        an archive), and one without a scheme in the value of a parameter, as the whole value
        or among its words. `spaced` still holds the spaces of the address."""
        joined: set[str] = set()
        plain = _plain(address)
        for match in _INNER.finditer(plain, 1):
            self._count_start()
            inner = match.group(1)
            joined.add(inner)
            if inner.casefold().startswith("http"):
                head, amp, _ = inner.partition("&")
                inner = head if amp and "?" not in head else inner
            if _is_telegram(inner):
                self.read(inner, depth + 1)
        # A tg: address that ends at a space or a line break: the joined text runs past it.
        words = _words(spaced) if "tg:" in plain.casefold() else ""
        for match in _INNER_TG.finditer(words, 1):
            inner = match.group(1)
            if inner in joined:
                continue
            joined.add(inner)
            self._count_start()
            if _is_telegram(inner):
                self.read(inner, depth + 1)
        for piece in re.split(r"[?#&]", spaced)[1:]:
            name, equals, value = piece.partition("=")
            value = value if equals else name
            whole = _plain(_compact(value))
            if _is_telegram(whole):
                self.read(whole, depth + 1)
            words = _words(value)
            found = [match.group() for match in _HOST_IN_WORDS.finditer(words)]
            seen = _UNSEEN.sub("", words)  # a host written with an unseen character in it
            if seen != words:  # added to what is found as written, never in its place
                more = (match.group() for match in _HOST_IN_WORDS.finditer(seen))
                found += [host for host in more if host not in found]
            for host in found:
                self._count_start()
                self.read(host.rstrip(_AFTER_A_LINK), depth + 1)

    def _outer(self, cleaned: str, depth: int) -> None:
        lower = cleaned.casefold()
        if lower.startswith("tg:"):
            self._tg(cleaned[3:].lstrip("/"))
            return
        if lower.startswith("android-app:") and "org.telegram." in lower:
            self.found.append(_UNDECIDED)  # Android's address of the Telegram app
            return
        if lower.startswith("intent:"):
            body = cleaned[7:].lstrip("/").partition("#")[0]
            if "scheme=tg" in lower:
                self._tg(body)
                return
            cleaned = "http://" + body  # Android opens any other as a web address
        elif re.match(r"(?i)https?:", cleaned):
            cleaned = "http://" + cleaned.split(":", 1)[1].lstrip("/")
        elif "://" in cleaned or lower.startswith(("mailto:", "tel:")):
            return
        else:
            cleaned = "http://" + cleaned.lstrip("/")
        parts = urlsplit(cleaned)
        host = _host(parts.hostname or "")
        if _is_web_host(host):
            self._web(parts.fragment)
            return
        segments = [unquote(s) for s in parts.path.split("/") if s]
        if host not in TELEGRAM_HOSTS:
            name, _, rest = host.partition(".")
            if rest not in TELEGRAM_HOSTS:
                return
            segments = [name, *segments]
        path = posixpath.normpath("/".join(["", *segments])).split("/")
        self._path([s for s in path if s and s != "."], parse_qs(parts.query))

    def _path(self, segments: list[str], query: dict[str, list[str]]) -> None:
        # One "s" or "boost" before the name is read; a second one is not followed.
        if len(segments) > 1 and segments[0].casefold() in ("s", "boost"):
            after = segments[1].casefold()
            if after in ("s", "boost"):
                self.found.append(_UNDECIDED)
                return
            segments = segments[1:]
        if not segments:
            return
        first, rest = segments[0].casefold(), segments[1:]
        topics = _numbers([*query.get("topic", []), *query.get("thread", [])])
        if first.startswith(("+", "$")) or first in _NOT_A_CHAT:
            return
        if first == "iv":  # the article of `url`, which is read with what is carried
            if not query.get("url"):
                self.found.append(_UNDECIDED)
            return
        if first in _UNDECIDABLE:
            self.found.append(_UNDECIDED)
            return
        if first == "c" or (first == "boost" and not rest):
            number = rest[0] if first == "c" and rest else (query.get("c") or [""])[0]
            if _NUMBER.fullmatch(number):
                topics |= _numbers(rest[1:2])
                self.found.append(ChatTarget(chat_id=_CHANNEL_BASE - int(number), topics=topics))
            elif first == "c":
                self.found.append(_UNDECIDED)
            return
        if first == "s":  # nothing after it
            return
        name = first.removeprefix("@")
        if not _USERNAME.fullmatch(name):
            self.found.append(_UNDECIDED)
            return
        self.found.append(ChatTarget(username=name, topics=topics | _numbers(rest[:1])))

    def _web(self, fragment: str) -> None:
        """The part after "#" of a Telegram web app: "@name", a chat number, or the forms of
        the old app. An address in `tgaddr` is read with what is carried."""
        fragment = unquote(fragment).lstrip("/")
        if not fragment:
            return
        number = _WEB_NUMBER.fullmatch(fragment)
        if number is not None:
            chat = int(number.group(1))
            topics = _numbers([number.group(2) or ""])
            # A short negative number is a basic group in one app and a channel in another.
            channel = _CHANNEL_BASE + chat if _CHANNEL_BASE < chat < 0 else None
            self.found.append(ChatTarget(chat_id=chat, topics=topics, channel_id=channel))
            return
        path, _, query_text = fragment.partition("?")
        query = parse_qs(query_text)
        if "tgaddr" in query:
            return
        peer = query.get("p", [""])[0] if path.strip("/") == "im" else fragment
        if peer.startswith("@") and _USERNAME.fullmatch(peer[1:]):
            self.found.append(ChatTarget(username=peer[1:].casefold()))
            return
        legacy = _LEGACY_PEER.fullmatch(peer) if path.strip("/") == "im" else None
        if legacy is None:
            self.found.append(_UNDECIDED)
            return
        kind, bare = legacy.group(1), int(legacy.group(2))
        marked = {"u": bare, "g": -bare}.get(kind, _CHANNEL_BASE - bare)
        self.found.append(ChatTarget(chat_id=marked))

    def _tg(self, rest: str) -> None:
        action, _, query_text = rest.partition("?")
        action = action.strip("/").casefold()
        query = {key.casefold(): value for key, value in parse_qs(query_text).items()}

        def first(key: str) -> str:
            return query.get(key, [""])[0]

        def username(name: str, topics: frozenset[int]) -> ChatTarget:
            name = name.removeprefix("@")
            # A sign after the name would make it match no chat and show the address.
            if not _USERNAME.fullmatch(name):
                return _UNDECIDED
            return ChatTarget(username=name.casefold(), topics=topics)

        def channel(topics: frozenset[int]) -> ChatTarget:
            if not _NUMBER.fullmatch(first("channel")):
                return _UNDECIDED
            return ChatTarget(chat_id=_CHANNEL_BASE - int(first("channel")), topics=topics)

        topics = _numbers([first("topic"), first("thread")])
        if action == "resolve":
            domains = query.get("domain", [])
            topics |= _numbers([first("post")])
            self.found.extend([username(d, topics) for d in domains] or [_UNDECIDED])
        elif action == "privatepost":
            # `post` may be a topic number: it is counted as one (show less, never more).
            self.found.append(channel(topics | _numbers([first("post")])))
        elif action == "boost":
            domain = first("domain")
            self.found.append(username(domain, topics) if domain else channel(topics))
        elif action == "openmessage" and first("chat_id"):
            # The bare number of a small group, or of a channel or supergroup: both are
            # checked. With a `user_id` too it is unclear which chat is meant.
            if first("user_id") or not _NUMBER.fullmatch(first("chat_id")):
                self.found.append(_UNDECIDED)
                return
            number = int(first("chat_id"))
            self.found.append(
                ChatTarget(
                    chat_id=-number,
                    topics=topics | _numbers([first("message_id")]),
                    channel_id=_CHANNEL_BASE - number,
                )
            )
        elif action in ("user", "openmessage"):
            peer = next((v for v in (first("user_id"), first("id")) if _NUMBER.fullmatch(v)), "")
            self.found.append(ChatTarget(chat_id=int(peer)) if peer else _UNDECIDED)
        elif action not in _TG_NOT_A_CHAT or (action == "msg" and "to" in query):
            self.found.append(_UNDECIDED)


# --- Names and numbers that stand in an address in any other way (spec 056) ---------------------

# A sign of Telegram. A host counts only where no letter or digit stands before it, so
# "chat.me" is no "t.me".
_SIGN = re.compile(
    r"(?<![a-z0-9])(?:t\.me|telegram\.(?:me|dog|org)|telesco\.pe|tg:)"
    r"|telegram|challegram|android-app:|ios-app:|intent:"
)
_WORD = re.compile(r"[a-z0-9_]+")
_AT_NAME = re.compile(r"(?<![a-z0-9_])@([a-z0-9_]+)")
# Where an address writes a chat number: "c/N", "channel=N", "chat_id=N" and "-100N". A bare
# number is not one: it can be a message number.
_WRITTEN_NUMBER = re.compile(
    r"(?:(?<![a-z0-9])(c/|channel=|chat_id=)|(?<![0-9])-100)([0-9]{1,15})(?![0-9])"
)
# Where an address writes the number of a person or a bot: "id=N", "user_id=N", "userid=N",
# "bot_id=N", each also as "=+N", and after the "#" of a web app: "#N" or the old "#/im?p=uN".
# The web app may have a path and a query before its "#".
_PERSON_NUMBER = re.compile(
    r"(?:(?<![a-z0-9_])(?:user_?|bot_)?id=\+?"
    r"|(?<![a-z0-9])web[akz]?\.telegram\.org(?:/[^\s\"'<>#]*)?#/?(?:im\?p=u)?)"
    r"([0-9]{1,15})(?![0-9])"
)
_OTHER_SCHEME = re.compile(r"(?i)[a-z][a-z0-9+.-]*:(?![0-9])")


def loose_reading(address: str) -> tuple[frozenset[str], frozenset[int]]:
    """The @names and marked chat numbers that may name a chat in `address`, however it is
    written (spec 056). With a sign of Telegram every word is a name. Without one only an
    "@name" is, and not as a whole part of the path of a web address. It adds to
    `chat_targets`, which reads the structure; a caller hides a chat that either one finds.
    A longer address than is checked gives nothing: `chat_targets` hides it."""
    if len(address) > MAX_CHECKED_ADDRESS:
        return frozenset(), frozenset()
    text = _words(address).casefold()
    seen = _UNSEEN.sub("", text)
    if _SIGN.search(text) is None and _SIGN.search(seen) is None:
        return frozenset(_AT_NAME.findall(_outside_the_path(address, text))), frozenset()
    numbers: set[int] = set()
    for written, digits in _WRITTEN_NUMBER.findall(text) + _WRITTEN_NUMBER.findall(seen):
        numbers.add(_CHANNEL_BASE - int(digits))
        if written == "chat_id=":  # also the number of a basic group
            numbers.add(-int(digits))
    people = _PERSON_NUMBER.findall(text) + _PERSON_NUMBER.findall(seen)
    numbers.update(int(digits) for digits in people)
    return frozenset(_WORD.findall(text) + _WORD.findall(seen)), frozenset(numbers)


def _outside_the_path(address: str, text: str) -> str:
    """`text` (the decoded address) without the path segments of a web address that are one
    "@name": a profile page of another site. The address is cut as it is written, so an
    encoded "/", "#" or "?" makes no new part. Any other address is given back whole."""
    written = address.strip().replace("\\", "/")
    if re.match(r"(?i)https?:", written):
        written = written.split(":", 1)[1]
    elif _OTHER_SCHEME.match(written):
        return text
    try:
        parts = urlsplit("http://" + written.lstrip("/"))
    except ValueError:
        return text
    path = " ".join(
        word
        for word in (_words(segment).casefold() for segment in parts.path.split("/"))
        if _AT_NAME.fullmatch(word) is None
    )
    others = (parts.netloc, parts.query, parts.fragment)
    return " ".join((path, *(_words(part).casefold() for part in others)))


def may_name_chat(address: str) -> bool:
    """True when an address has to be checked against the chats before it is shown."""
    return bool(chat_targets(address)) or any(loose_reading(address))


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
# Without a scheme, two forms of "…:…@…" hold no password: a label of an address before a name
# of letters ("mail:anna@host"), and a label with nothing behind the ":" before an @name
# ("word:@name"). Both only when the host has no port and nothing follows it.
_LABELLED = re.compile(r"(?i)(?:e-?mail|mail|xmpp|jabber|sips?):[^\W\d_]+(?:[._-][^\W\d_]+)*")
_LABEL_ALONE = re.compile(r"[^\W\d_]+:")
_PLAIN_HOST = re.compile(r"[\w-]+(?:\.[\w-]+)*[.,;!?)\]]*")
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


def _is_labelled(authority: str) -> bool:
    userinfo, _, host = authority.rpartition("@")
    if not _PLAIN_HOST.fullmatch(host) or _JWT.search(host):
        return False
    if _LABELLED.fullmatch(userinfo):
        return True
    return bool(_LABEL_ALONE.fullmatch(userinfo) and _USERNAME.fullmatch(host))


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
        if "@" in authority and (head or rest or not _is_labelled(authority)):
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
    host = _UNSEEN.sub("", _plain(host.partition(":")[0]))
    host = host.casefold().rstrip(".").removeprefix("www.")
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
        if link.chat_hidden or (not link.checked and may_name_chat(link.address)):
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
