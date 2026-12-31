"""The printed lines of a message's quote, link preview and buttons (spec 077).

Every value is a stranger's text: it becomes one line, without hidden characters, with every
address and @name of a hidden chat replaced, secrets masked and a length limit. Only this step
fills `MessageInfo.extra_lines`, so a path that skips it shows nothing. It runs only for the four
tools that read one chat; what is the same for all messages of a call is computed once (`Lookup`).
"""

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import replace
from functools import cached_property

from tg_reader import chat_facts, errors, links, service
from tg_reader.access import Access
from tg_reader.names import SHORTENED, display_name, without_surrogates
from tg_reader.telegram.models import (
    Button,
    ChatInfo,
    ChatKind,
    Link,
    MessageInfo,
    Preview,
    Quote,
)

MAX_QUOTE = 200
MAX_TITLE = 100
MAX_DESCRIPTION = 200
MAX_LABEL = 64
MAX_ADDRESS = 200
MAX_BUTTONS = 8
_INDENT = "  "  # as `formatting.INDENT`
# What a stranger's text must hold to carry an address or an "@name".
_ADDRESS_SIGN = re.compile(r"[@./:%\\。]")
_SCHEME = re.compile(r"(?i)[a-z][a-z0-9+.-]*://|tg:")
# Where an address may begin inside one value, and the user name of an address.
_FOLLOWING = re.compile(r"(?i)https?://|tg:|(?<![:/])//")
_USER_OF_ADDRESS = re.compile(r"//[^/?#\\]*@")
# Full-width signs that a browser reads as the plain ones.
_WIDE = str.maketrans({sign: unicodedata.normalize("NFKC", sign) for sign in "：／＠？＝＆＃"})
_PASSWORD = re.compile(r"[^\s:/@]+:[^\s:/@]*(?:\d|[^\w\s:/@.\-])[^\s:/@]*@")
_QUOTES = str.maketrans(dict.fromkeys('"“”„‟«»＂', "'"))
# A Telegram address inside a decoded value: a scheme of its apps or one of its hosts.
_HOST_NAMES = r"(?:t\.me|telegram\.(?:me|dog)|telesco\.pe|web[akz]?\.telegram\.org)"
_TELEGRAM_START = re.compile(
    rf"(?i:{links._TG_START})|intent:(?=//|#)|android-app://"
    rf"|(?<![a-z0-9_-])(?:[a-z0-9_-]+\.)*{_HOST_NAMES}(?!\.?[a-z0-9_-])"
)
# A host with nothing behind it ("?utm_source=t.me") names no chat.
_HOST_ALONE = re.compile(rf"(?:www\.)?{_HOST_NAMES}\.?/*(?:[&?.,;!)\]\"'].*)?")
_IN_A_THREAD = re.compile(r"[?&#;](comment|thread)=")
# "<chat>/<number>/<number>": in a channel the second one is a comment. In "c/<number>/<number>"
# the first number is the chat.
_TWO_NUMBERS = re.compile(r"(?<!/c)/\d+/\d+/?$")
# An invite link, also of a folder, a sign-in or a gift, in a decoded value.
_INVITE = re.compile(
    r"(?:t\.me|telegram\.(?:me|dog)|telesco\.pe)/+(?:\+|(?:joinchat|addlist|login|giftcode)/)"
    r"|tg:/*(?:join|addlist|login|giftcode)\?"
)


class Lookup:
    """What every message of one call is checked against, computed when first needed."""

    def __init__(self, access: Access, by_number: dict[int, ChatInfo]) -> None:
        self.access = access
        self.by_number = by_number

    @cached_property
    def hidden_names(self) -> frozenset[str]:
        return chat_facts.hidden_usernames(self.access, self.by_number)

    @cached_property
    def by_name(self) -> dict[str, list[ChatInfo]]:
        found: dict[str, list[ChatInfo]] = {}
        for chat in self.by_number.values():
            for name in {n.casefold() for n in (chat.username, *chat.usernames) if n}:
                found.setdefault(name, []).append(chat)
        return found


def apply(lookup: Lookup, chat_id: int, message: MessageInfo) -> MessageInfo:
    """`message` with `extra_lines` made and the raw values gone."""
    lines = [
        *_quote_lines(lookup, chat_id, message.quote),
        *_preview_lines(lookup, message, message.preview),
        *_button_lines(lookup, message.buttons),
    ]
    return replace(
        message,
        quote=None,
        preview=None,
        buttons=(),
        extra_lines=tuple(_INDENT + line for line in lines),
    )


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + SHORTENED


def _masked(value: str) -> str:
    """One word or address with secrets masked. A word that nothing is masked in stays as it
    was written, with its full-width signs."""
    plain = value.translate(_WIDE)
    masked = _mask_addresses(plain)
    hidden = _without_invites(masked)
    return value if hidden == plain else hidden


def _mask_addresses(value: str) -> str:
    """Masked whole, then again from every address that begins inside, and every user name of
    an address goes."""
    if not any(sign in value for sign in ("/", "=", "eyJ", "@", "tg:")):
        return value
    scheme = _SCHEME.search(value)
    # "name:password@host" with a digit or a sign in the password; "mail:anna@b.org" is none.
    user = _PASSWORD.search(value)
    if scheme is None and not user and not any(s in value for s in ("/", "=", "eyJ")):
        return value  # an "@name" or an e-mail address
    # What stands before the scheme stays, so a bracket in front does not hide the user name.
    start = scheme.start() if scheme else 0
    masked = value[:start] + links.mask(value[start:])
    cuts = [0, *(m.start() for m in _FOLLOWING.finditer(masked) if m.start()), len(masked)]
    pieces = [masked[a:b] for a, b in zip(cuts, cuts[1:], strict=False)]
    masked = pieces[0] + "".join(links.mask(piece) for piece in pieces[1:])
    return _USER_OF_ADDRESS.sub("//…@", masked)


def _invite_in(value: str) -> bool:
    return _INVITE.search(links._plain(value).casefold()) is not None


def _without_invites(address: str) -> str:
    """`address` with "…" for a parameter that carries an invite link, and for a path segment
    that carries one encoded (`links.mask` sees only the address's own invite code)."""
    parts = re.split(r"([?#&;])", address)
    segments = parts[0].split("/")
    parts[0] = "/".join("…" if "%" in seg and _invite_in(seg) else seg for seg in segments)
    for i in range(2, len(parts), 2):
        name, equals, value = parts[i].partition("=")
        if _invite_in(value if equals else name):
            parts[i] = f"{name}=…" if equals else "…"
    return "".join(parts)


def _line(lookup: Lookup, text: str, limit: int) -> str:
    """A stranger's text as one safe line; "" when nothing is left. The cut is last, so it
    cannot leave a part of a hidden name."""
    line = display_name(without_surrogates(text))
    if _ADDRESS_SIGN.search(unicodedata.normalize("NFKC", line)):
        line = chat_facts.clean_about(
            lookup.access, lookup.by_number, line, None, lookup.hidden_names
        )
    line = " ".join(_masked(word) for word in line.split())
    return _cut(line, limit) if chat_facts.has_visible_text(line) else ""


def _quote_lines(lookup: Lookup, chat_id: int, quote: Quote | None) -> Iterator[str]:
    if quote is None:
        return
    access, by_number = lookup.access, lookup.by_number
    if quote.elsewhere:
        source = quote.source
        # Only a chat of the owner's list can be checked by every rule of the exclusion list.
        if source is None or source.chat_id not in by_number:
            return
        if service._chat_hidden(access, by_number, (source,)):
            return
        if access.listed_topics(source.chat_id):
            return
        if any(service._name_hidden(access, by_number, writer) for writer in quote.writers):
            return
    elif access.listed_topics(chat_id):
        return  # the header does not surely say which topic the quoted message is in
    if text := _line(lookup, quote.text, MAX_QUOTE):
        yield f"Quote from another chat: {text}" if quote.elsewhere else f"Quote: {text}"
    yield from links.link_lines([_quote_link(lookup, link) for link in quote.links])


def _quote_link(lookup: Lookup, link: Link) -> Link:
    """A hidden link of a quote under the rules of a link of the message text; its words and
    address are cleaned as the other values of a quote are."""
    return replace(
        link,
        checked=True,
        chat_hidden=service._address_hidden(lookup.access, lookup.by_number, link.address),
        words=_line(lookup, link.words, links.MAX_WORDS),
        address=_masked(links.mask(without_surrogates(link.address))),
    )


def _telegram_parts(address: str) -> list[str] | None:
    """The Telegram addresses that stand in `address`, also percent-encoded several times;
    `None` when it cannot be read to the end. A control character counts both as a space and
    as nothing, as one app or another reads it."""
    if len(address) > links.MAX_CHECKED_ADDRESS or links._encoded_too_deep(address):
        return None
    joined = unicodedata.normalize("NFKC", links._plain(address)).replace("\u3002", ".")
    found: dict[str, None] = {}
    for reading in (links._words(address), joined):
        text = links._UNSEEN.sub("", reading).casefold()
        for start in _TELEGRAM_START.finditer(text):
            part = text[start.start() :].split()[0]
            if not _HOST_ALONE.fullmatch(part):
                found[part] = None
    return list(found)


def _chats_of(lookup: Lookup, target: links.ChatTarget) -> list[ChatInfo]:
    """The chats of the list that `target` can stand for."""
    if target.username is not None:
        return lookup.by_name.get(target.username, [])
    numbers = (target.chat_id, target.channel_id)
    return [lookup.by_number[n] for n in numbers if n in lookup.by_number]


def _has_excluded_topic(lookup: Lookup, addresses: list[str]) -> bool:
    """True when a chat that one of `addresses` names, in any form, has an excluded topic."""
    numbers: set[int | None] = set()
    for address in addresses:
        for target in links.chat_targets(address):
            numbers.update((target.chat_id, target.channel_id))
            numbers.update(chat.chat_id for chat in _chats_of(lookup, target))
        names, written = links.loose_reading(address)
        numbers.update(written)
        numbers.update(chat.chat_id for name in names for chat in lookup.by_name.get(name, []))
    return any(lookup.access.listed_topics(n) for n in numbers if n is not None)


def _preview_hidden(lookup: Lookup, preview: Preview) -> bool:
    """A preview tells the title and text of what its address leads to. It is left out for a
    hidden chat, for a chat with an excluded topic (the linked message may be in it), and
    unless every Telegram address in it, also a carried one, names only chats of the list: an
    invite or folder link names none. The discussion group of a comment is not known without
    a request, so a comment is never shown."""
    if service._address_hidden(lookup.access, lookup.by_number, preview.url):
        return True
    parts = _telegram_parts(preview.url)
    if parts is None or _has_excluded_topic(lookup, [preview.url, *parts]):
        return True
    for part in parts:
        head, amp, _ = part.partition("&")
        targets = links.chat_targets(head if amp and "?" not in head else part)
        chats = [_chats_of(lookup, target) for target in targets]
        if not chats or not all(chats):
            return True
        thread = _IN_A_THREAD.search(part)
        if thread and thread[1] == "comment":
            return True
        in_thread = thread or _TWO_NUMBERS.search(re.split(r"[?#&;]", part)[0])
        if in_thread and any(c.kind is not ChatKind.SUPERGROUP for found in chats for c in found):
            return True
    # Telegram says the page is one of its own: without a confirmed chat it stays closed.
    return preview.kind.startswith("telegram_") and not parts


def _decoded(text: str) -> str:
    return links._plain(text).casefold()


def _carried(message: MessageInfo, address: str) -> bool:
    """True when the message already holds `address`, in a link or as a word of its text."""
    wanted = _decoded(address)
    written = (_decoded(w).lstrip("([<\"'").rstrip(".,;:!?)]}>\"'") for w in message.text.split())
    return any(links.is_visible(_decoded(link.address), wanted) for link in message.links) or any(
        links.is_visible(word, wanted) for word in written
    )


def _already_said(value: str, said: str) -> bool:
    """True when `value` stands in `said` as whole words, or is empty."""
    value = " ".join(display_name(value).split()).casefold()
    return not value or re.search(rf"(?<!\w){re.escape(value)}(?!\w)", said) is not None


def _preview_lines(lookup: Lookup, message: MessageInfo, preview: Preview | None) -> Iterator[str]:
    if preview is None or _preview_hidden(lookup, preview):
        return
    said = display_name(message.text).casefold()
    for label, value, limit in (
        ("Preview title", preview.title, MAX_TITLE),
        ("Preview text", preview.description, MAX_DESCRIPTION),
    ):
        if not _already_said(value, said) and (text := _line(lookup, value, limit)):
            yield f"{label}: {text}"
    url = preview.url
    if url.strip() and not _carried(message, url):
        yield f"Preview address: {_address(url)}"


def _address(url: str) -> str:
    return _cut(_masked(links.mask(without_surrogates(url))), MAX_ADDRESS)


def _button_lines(lookup: Lookup, buttons: tuple[Button, ...]) -> Iterator[str]:
    access, by_number = lookup.access, lookup.by_number
    for button in buttons[:MAX_BUTTONS]:
        label = _line(lookup, button.label, MAX_LABEL)
        if button.user is not None and service._name_hidden(access, by_number, button.user):
            label = errors.A_BUTTON
        # In quotation marks, and with none inside, so a label cannot pose as an address.
        shown = f'"{label.translate(_QUOTES)}"' if label else "(no label)"
        if button.url is None:
            yield f"Button: {shown}"
        elif service._address_hidden(access, by_number, button.url):
            yield f'Button: "{errors.A_BUTTON}" opens {errors.HIDDEN_CHAT}'
        else:
            yield f"Button: {shown} opens {_address(button.url)}"
    if len(buttons) > MAX_BUTTONS:
        yield f"{len(buttons) - MAX_BUTTONS} more buttons are not shown."
