"""Spec 048: places and shared contacts as readable lines. Real reader and real tools over an
offline Telethon world for what a line says; a fake Telegram for the exclusion rule in every
tool that shows message lines. Synthetic names and numbers only.

@spec: 048-places-and-contacts
"""

import datetime
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from catchup_world import person as unread_person
from default_access_world import CREDS, call, lists
from fakes import FakeFile, FakeTelegram
from readable_world import CHAT_ID, NOW, World, folder, message
from telethon.tl import types
from voice_scene import FakeEngine

from tg_reader import secrets_store
from tg_reader.access import FolderRule
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    AttachmentFacts,
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    PostHit,
    PostsPage,
    SavedTag,
    SharedContact,
    UnreadState,
)
from tg_reader.telegram.reader import _message_info

ROOT = Path(__file__).resolve().parents[1]

# Values that must never appear in an answer or in the log.
PHONE = "+10005550199"
USER_ID = 555001
LATITUDE, LONGITUDE = 51.500729, -0.124625
SECRETS = (
    PHONE,
    PHONE[1:],
    "VCARD-SECRET",
    str(USER_ID),
    "51.5",
    "0.1246",
    "PROVIDER-X",
    "VENUE-ID-X",
    "VENUE-TYPE-X",
    "http",
    "maps",
)

NOT_SHOWN = "phone number not shown"
HIDDEN = f"[contact: a hidden sender, {NOT_SHOWN}]"


def point() -> types.GeoPoint:
    return types.GeoPoint(lat=LATITUDE, long=LONGITUDE, access_hash=1, accuracy_radius=12)


def venue(title: str = "Cafe Test", address: str = "1 Test Street") -> types.MessageMediaVenue:
    return types.MessageMediaVenue(
        geo=point(),
        title=title,
        address=address,
        provider="PROVIDER-X",
        venue_id="VENUE-ID-X",
        venue_type="VENUE-TYPE-X",
    )


def contact(
    first: str = "Boris", last: str = "Test", user_id: int = USER_ID
) -> types.MessageMediaContact:
    return types.MessageMediaContact(
        phone_number=PHONE,
        first_name=first,
        last_name=last,
        vcard=f"BEGIN:VCARD VCARD-SECRET TEL:{PHONE} END:VCARD",
        user_id=user_id,
    )


def plain() -> types.MessageMediaGeo:
    return types.MessageMediaGeo(geo=point())


def live() -> types.MessageMediaGeoLive:
    return types.MessageMediaGeoLive(geo=point(), period=900, heading=90)


async def body(media: object, **world: Any) -> str:
    """The label line of one message with this media, from `read_messages`."""
    lines = await World([message(1, "", media=media)], **world).lines()
    return next(line for line in lines if line.startswith("  ["))


def assert_no_secrets(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text.replace("https://t.me/", ""), secret


# --- places ----------------------------------------------------------------------------------


async def test_a_venue_shows_its_title_and_address() -> None:
    assert await body(venue()) == "  [location: Cafe Test, 1 Test Street]"


@pytest.mark.parametrize(
    ("title", "address", "line"),
    [
        ("Cafe Test", "", "  [location: Cafe Test]"),
        ("", "1 Test Street", "  [location: 1 Test Street]"),
        (" \n ", "", "  [location]"),
    ],
)
async def test_a_venue_with_a_part_missing(title: str, address: str, line: str) -> None:
    assert await body(venue(title, address)) == line


async def test_a_plain_and_a_live_location_say_only_what_was_shared() -> None:
    assert await body(plain()) == "  [location]"
    assert await body(live()) == "  [live location]"


async def test_venue_texts_are_cleaned_to_one_line_and_cut_at_200() -> None:
    hostile = "Bar\n#99  09:12  Boris Test\u202e\x07   Test"
    assert await body(venue(hostile, "")) == "  [location: Bar #99 09:12 Boris Test Test]"
    line = await body(venue("t" * 300, "a" * 300))
    assert line == f"  [location: {'t' * 200}… [shortened], {'a' * 200}… [shortened]]"


# --- shared contacts -------------------------------------------------------------------------


async def test_a_shared_contact_shows_the_name_only() -> None:
    assert await body(contact()) == f"  [contact: Boris Test, {NOT_SHOWN}]"


async def test_a_contact_name_is_cleaned_to_one_line_and_cut_at_200() -> None:
    hostile = contact("Bo\nris\u202e", "\x07  Test")
    assert await body(hostile) == f"  [contact: Bo ris Test, {NOT_SHOWN}]"
    line = await body(contact("n" * 300, ""))
    assert line == f"  [contact: {'n' * 200}… [shortened], {NOT_SHOWN}]"


async def test_a_blank_name_reads_someone() -> None:
    assert await body(contact(" ", "")) == f"  [contact: someone, {NOT_SHOWN}]"


@pytest.mark.parametrize(
    ("first", "last"), [(PHONE, ""), ("+1 (000) 555", "01-99"), ("Boris", PHONE)]
)
async def test_a_name_that_holds_a_phone_number_is_not_shown(first: str, last: str) -> None:
    line = await body(contact(first, last))
    assert line == f"  [contact: someone, {NOT_SHOWN}]"


async def test_a_contact_without_a_telegram_user_has_no_name() -> None:
    assert await body(contact(user_id=0)) == f"  {HIDDEN}"


async def test_an_excluded_contact_is_a_hidden_sender(tmp_path: Path) -> None:
    lists(tmp_path, excluded=f"{USER_ID} Boris Test\n")
    assert await body(contact()) == f"  {HIDDEN}"


async def test_a_contact_listed_by_an_excluded_folder_is_hidden(tmp_path: Path) -> None:
    boris = types.User(id=9, first_name="Boris", last_name="Test", access_hash=1)
    lists(tmp_path, excluded="folder: Work\n")
    world = {"users": [boris], "folders": [folder("Work", boris)]}
    assert await body(contact(user_id=9), **world) == f"  {HIDDEN}"


async def test_a_folder_type_does_not_hide_a_contact(tmp_path: Path) -> None:
    lists(tmp_path, excluded="folder: Work\n")
    line = await body(contact(), folders=[folder("Work", contacts=True)])
    assert line == f"  [contact: Boris Test, {NOT_SHOWN}]"


async def test_a_contact_closed_by_the_review_gate_is_hidden(tmp_path: Path) -> None:
    lists(tmp_path, opened=f"mode: review\n{CHAT_ID}\n7\n")
    boris = types.User(id=11, first_name="Boris", last_name="Test", access_hash=1)
    world = World([message(1, "", media=contact(user_id=11))])
    await world.run("read_messages", chat=CHAT_ID)  # records the chats then known
    world.users.append(boris)  # a chat that appeared after it: the owner has not opened it
    assert f"  {HIDDEN}" in await world.lines()


async def test_a_shared_contact_of_the_owner_is_never_hidden(tmp_path: Path) -> None:
    me = types.User(id=100, first_name="Owner", last_name="Test", access_hash=1, is_self=True)
    lists(tmp_path, excluded="folder: Work\n")
    world = {"users": [me], "folders": [folder("Work", contacts=True)]}
    line = await body(contact("Owner", "Test", user_id=100), **world)
    assert line == f"  [contact: Owner Test, {NOT_SHOWN}]"


def test_the_reader_keeps_no_name_of_a_contact_without_a_user() -> None:
    """Closed by default: nothing for a later step to show."""
    info = _message_info(message(1, "", media=contact(user_id=0)), None)
    assert info.contact == SharedContact()


# --- what a venue's words must not hold, in its clear forms (spec 048, 2.1) ---------------------

COORDINATES = (
    "51.500729, -0.124625",
    "51.500729 -0.124625",
    "Pin,51.500729,-0.124625",
    "51,500729; -0,124625",
    "Lat 51.500729 Long -0.124625",
    "latitude 51.500729 longitude -0.124625",
    "lat=51.500729&lon=-0.124625",
    "51.500729 North 0.124625 West",
    "51.500729 and -0.124625",
    "!3d51.500729!4d-0.124625",
    "51\u066b500729 0\u066b124625",
    "\u0665\u0661.\u0665\u0660\u0660\u060c \u0660.\u0661\u0662\u0664",
    "\uff15\uff11.\uff15\uff10\uff10, \uff10.\uff11\uff12\uff14",
    "51.5\u200b00729,\u2060 \u22120.124625",
    "51\u00b030'02.6\"N 0\u00b007'28.6\"W",
    "51\u00b030",
    "51.5\u00b0 N",
    "51 \u00ba W",
)
LINKS = (
    "https://example.test/a",
    "tg://user?id=1",
    "comgooglemaps://?q=51,0",
    "geo:51,0",
    "www.example.test",
    "maps.google.com?q=51,0",
    "goo.gl",
    "goo.gl/maps/AbCd",
    "maps.app.goo.gl/AbCd1",
    "maps.apple.com/?ll=1",
    "google.com/maps/x",
    "yandex.ru/maps/x",
    "maps.yandex.ru",
    "2gis.ru/moscow",
    "openstreetmap.org/x",
    "OSM.org",
    "ma\u200bps.google.com",
)
PHONES = (
    "+1 000 555 0199",
    "+1000555 0",
    "+49 (30) 123-45-67",
    "+1/000/555/0199",
    "tel +1.000.555.0199",
    "\uff0b\uff11 \uff10\uff10\uff10 \uff15\uff15\uff15 \uff10",
    "+1\u200b0\u200b0\u200b0\u200b555\u200b01",
    "+555\u2013123\u2013456",
)
ORDINARY = (
    "12 Test Street, 10115 Berlin",
    "Test Avenue 1200, Apt 14, 90210",
    "Room 101",
    "Pier 39",
    "24/7 Shop",
    "Studio 54.5",
    "Calle Test 5, 2\u00ba B, 28013 Madrid",
    "Rua Test 12, 3\u00ba Esq, 1100-053 Lisboa",
    "Via 1\u00b0 Maggio 10, Roma",
    "Piazza 1\u00ba Maggio",
    "Rue du Test 5, 2\u00b0 \u00e9tage",
    "Av. Test 1578 01310-100 S\u00e3o Paulo",
    "1-9-1 Test, Tokyo 100-0005",
    "1 Test Place #01-23 048616",
    "350 Test Ave, New York, NY 10118-0110",
    "Suite 100 (2nd fl.) 10118-0110",
    "\u0443\u043b.\u041b\u0435\u043d\u0438\u043d\u0430/\u041c\u0438\u0440\u0430 5",
    "Hauptstr. 5/7, 1010 Wien",
    "Cafe 10.00-18.00",
    "Market 25.11 - 23.12",
    "Km 12.5, 3.2 km from Test",
    "Top 1.02 / 1.03",
    "Plot 1234 5678 9 Dubai",
    "Dubai, P.O. Box 123456",
    "Cafe 360\u00b0",
    "Bar 0\u00b0 North",
    "Hotel St.Anna/Test",
    "Str.Test/Nr.5",
    "Unit 3.14, 2.71 Test",
    "1001-1003 90210-1234",
    "Studio www.",
    "Cafe.Bar/Lounge",
    "A.B.Test/2",
    "\uff15 Test Lane",
)


@pytest.mark.parametrize("secret", COORDINATES + LINKS + PHONES, ids=ascii)
async def test_a_venue_with_a_clear_private_value_says_only_location(secret: str) -> None:
    assert await body(venue("Cafe Test", f"near {secret}")) == "  [location]"
    assert await body(venue(secret, "1 Test Street")) == "  [location]"


@pytest.mark.parametrize("gap", [" " * 30, "\n" * 30, "\u3000 \u200b" * 15], ids=ascii)
async def test_spaces_between_two_coordinates_do_not_hide_them(gap: str) -> None:
    """The answer shows a run of spaces as one, so the check must see it the same way."""
    assert await body(venue(f"55.755800{gap}", "37.617300")) == "  [location]"
    assert await body(venue(f"Pin 55.755800{gap}37.617300", "")) == "  [location]"


@pytest.mark.parametrize(
    ("title", "address"),
    [
        ("55\t.755800", "37\x1f.617300"),
        ("Cafe Test", "maps.goo\t.gl/x"),
        ("Cafe Test", "https:\t//example.test"),
        ("x" * 190 + " 55.755800 " + "y" * 300, "37.617300"),
    ],
    ids=ascii,
)
async def test_the_shown_words_are_checked_too(title: str, address: str) -> None:
    """Cleaning and the cut can join what the raw text keeps apart."""
    assert await body(venue(title, address)) == "  [location]"


@pytest.mark.parametrize("text", ORDINARY, ids=ascii)
async def test_an_ordinary_address_stays(text: str) -> None:
    shown = " ".join(text.split())  # as `display_name` leaves it
    assert await body(venue("", text)) == f"  [location: {shown}]"


async def test_a_value_past_the_length_limit_is_still_found() -> None:
    assert await body(venue("t" * 300 + " +1 000 555 0199", "1 Test Street")) == "  [location]"


@pytest.mark.parametrize(
    ("title", "address"),
    [("51.500729", "-0.124625"), ("+1 000 555", "0199 000")],
)
async def test_a_value_split_between_title_and_address_is_found(title: str, address: str) -> None:
    assert await body(venue(title, address)) == "  [location]"


@pytest.mark.parametrize(
    "name", ["555-019", "555", "#1 2 3", "\uff15\uff15\uff15", "5\u31645\u31645"], ids=ascii
)
async def test_a_name_of_digits_without_letters_reads_someone(name: str) -> None:
    assert await body(contact(name, "")) == f"  [contact: someone, {NOT_SHOWN}]"


@pytest.mark.parametrize(
    "name",
    [
        "R2",
        "42",
        "Agent 007",
        "Boris 555-019",
        "Dr.Test/Clinic",
        "Anna 3\u00ba B",
        "Taxi 24/7",
        "www.example.test",
        "Anna 51\u00b030",
    ],
    ids=ascii,
)
async def test_no_venue_rule_applies_to_a_name(name: str) -> None:
    assert await body(contact(name, "")) == f"  [contact: {name}, {NOT_SHOWN}]"


@pytest.mark.parametrize(
    "blank", ["\u200b", "\u2060\u200d", "\u3164", "\u2800 \ufe0f", "\U000e0041"], ids=ascii
)
async def test_invisible_text_counts_as_blank(blank: str) -> None:
    assert await body(venue(blank, blank)) == "  [location]"
    assert await body(venue(blank, "1 Test Street")) == "  [location: 1 Test Street]"
    assert await body(contact(blank, blank)) == f"  [contact: someone, {NOT_SHOWN}]"


# --- nothing secret leaves -------------------------------------------------------------------


def secret_messages() -> list[Any]:
    media = (venue(), plain(), live(), contact(), contact(user_id=0), contact(PHONE, ""))
    numbers = range(len(media), 0, -1)  # newest first, as the world holds them
    return [
        message(n, "", media=item, when=NOW - datetime.timedelta(minutes=10 - n))
        for n, item in zip(numbers, media, strict=True)
    ]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("read_messages", {"chat": CHAT_ID}),
        ("read_around", {"chat": CHAT_ID, "message": 4}),
        ("search_chat", {"chat": CHAT_ID, "words": "x"}),
        ("search_all_chats", {"words": "x"}),
    ],
)
@pytest.mark.parametrize("excluded", ["", f"{USER_ID}\n"])
async def test_no_coordinates_phone_or_user_number_leave(
    tool: str,
    arguments: dict[str, Any],
    excluded: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    lists(tmp_path, excluded=excluded)
    text = await World(secret_messages()).run(tool, **arguments)
    assert "[location: Cafe Test, 1 Test Street]" in text
    assert NOT_SHOWN in text
    assert_no_secrets(text)
    assert_no_secrets("\n".join(r.getMessage() for r in caplog.records))
    for record in caplog.records:
        assert PHONE not in repr(record.args)


async def test_the_reader_values_hold_no_secret() -> None:
    """The label, the texts and the contact name the service gets hold no phone number, vCard,
    point or provider. The contact's user number is kept, for the hidden-name check."""
    for msg in secret_messages():
        info = _message_info(msg, None)
        shown = repr((info.media_label, info.text, info.plain, info.contact))
        for secret in (PHONE, PHONE[1:], "VCARD-SECRET", "51.5", "0.1246", "PROVIDER-X"):
            assert secret not in shown, secret
        assert info.contact is None or info.contact.name != PHONE


# --- the exclusion rule in every tool that shows message lines --------------------------------

GROUP = ChatInfo(-1000000000900, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
NEWS = ChatInfo(-1000000000500, ChatKind.CHANNEL, "News Test", "news_test", False)
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
IVAN = ChatInfo(5, ChatKind.PERSON, "", None, False)
MARIA = ChatInfo(8, ChatKind.PERSON, "", None, False)
FAMILY = FolderRule("Family", frozenset({GROUP.chat_id}))


def make(n: int, **extra: object) -> MessageInfo:
    when = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    return MessageInfo(n, when, "Anna Test", None, **extra)  # type: ignore[arg-type]


def shared(source: ChatInfo, name: str) -> MessageInfo:
    return make(
        5,
        text="meet",
        media_label="[contact]",
        contact=SharedContact(name, source),
        link=f"https://t.me/c/900/{source.chat_id}",
    )


def scene() -> FakeTelegram:
    """One excluded contact ("Ivan Client") and one allowed one ("Maria Test") wherever a tool
    can read a message: every message number 5 of its chat or list."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    unread = unread_person(42, "Anna Test", count=2)
    group = replace(GROUP, unread=UnreadState(2, 0, False, shared(IVAN, "").date, None))
    fake.dialogs = [group, NEWS, unread, SAVED]
    fake.folders = [FAMILY]
    both = [
        replace(shared(IVAN, "Ivan Client"), id=5),
        replace(shared(MARIA, "Maria Test"), id=4),
    ]
    fake.messages[GROUP.chat_id] = both
    fake.messages[SAVED.chat_id] = both
    fake.messages[NEWS.chat_id] = [make(5, text="post", comments=2, comments_group=GROUP.chat_id)]
    fake.discussions[NEWS.chat_id] = GROUP.chat_id
    fake.comments[(NEWS.chat_id, 5)] = both
    fake.global_pages[None] = GlobalPage(
        tuple(Hit(GROUP.chat_id, m.date, m) for m in both), None, True
    )
    fake.posts_pages[None] = PostsPage(tuple(PostHit(NEWS, m.date, m) for m in both), None, True)
    fake.saved_tags = [SavedTag(key="e:⭐", emoji="⭐", title=None, count=2)]
    fake.message_tags = {4: ("e:⭐",), 5: ("e:⭐",)}
    for m in both:
        fake.facts[(GROUP.chat_id, m.id)] = AttachmentFacts(
            m, False, None, None, False, False, None, None, None
        )
        fake.files[(GROUP.chat_id, m.id)] = FakeFile(b"")
    return fake


CHAT = {"chat": GROUP.chat_id}
TOOLS = [
    ("read_messages", CHAT),
    ("read_around", {**CHAT, "message": 5}),
    ("read_period", CHAT),
    ("read_replies", {"chat": NEWS.chat_id, "message": 5}),
    ("search_chat", {**CHAT, "words": "meet"}),
    ("search_chat", {**CHAT, "words": "meet", "messages_before": 1, "messages_after": 1}),
    ("search_all_chats", {"words": "meet"}),
    ("search_public_posts", {"hashtag": "#news"}),
    ("saved_by_tag", {"tag": "⭐"}),
    ("folder_digest", {"folder": "Family"}),
    ("unread_chats", {"per_chat": 5}),
    ("attachment_text", {**CHAT, "messages": [4, 5]}),
    ("voice_text", {**CHAT, "messages": [4, 5]}),
]


@pytest.mark.parametrize(("tool", "arguments"), TOOLS, ids=lambda v: v if type(v) is str else "")
async def test_an_excluded_contact_stays_hidden_in_every_tool(
    tool: str, arguments: dict[str, Any], tmp_path: Path
) -> None:
    async def no_sleep(_: float) -> None:
        return None

    fake = scene()
    path = lists(tmp_path, excluded=f"{IVAN.chat_id} Ivan Client\n")
    # A fixed clock: `serve` moves 1000 s per look, past the time budget of the overviews.
    engine = FakeEngine() if tool == "voice_text" else None
    server = build_server(lambda _c: fake, no_sleep, path, lambda: 0.0, voice_engine=engine)
    error, text = await call(server, tool, **arguments)
    assert not error, text
    assert HIDDEN in text, text
    assert f"[contact: Maria Test, {NOT_SHOWN}]" in text, text
    assert "Ivan" not in text


# --- the guide -------------------------------------------------------------------------------


def test_the_readme() -> None:
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    for phrase in (
        "[location: Cafe Test, 1 Test Street]",
        "[live location]",
        "[contact: Boris Test, phone number not shown]",
        "[contact: a hidden sender, phone number not shown]",
        "other forms can pass",
    ):
        assert phrase in readme, phrase
