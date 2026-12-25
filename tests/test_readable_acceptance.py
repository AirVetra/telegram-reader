"""Acceptance of spec 025, functional 2.6: length of voice, video and audio, size of files.

@spec: 025-readable-non-text
@acceptance

Every criterion of functional 2.6 (all 14) read through `read_messages`: Telethon messages go
through the real reader and the real tool (tests/readable_world.py), and the label lines are
compared word for word, with their two-space indent. Expected texts are literal strings.
"""

import datetime
from pathlib import Path

import pytest
from mcp.types import CallToolResult, TextContent
from readable_world import (
    CHAT_ID,
    CREDS,
    OWNER,
    SENDER,
    World,
    audio_attr,
    call,
    channel_post,
    document,
    file_name_attr,
    message,
    photo,
    poll,
    video_attr,
    voice_attr,
)
from telethon.tl import types
from test_hidden_event_names import lists
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.server import build_server
from tg_reader.telegram.reader import TelethonReader


async def indented(*given: object) -> list[str]:
    """The indented lines (label and caption) of each message, in the order of the answer."""
    world = World([message(i, **kw) for i, kw in enumerate(given, start=1)])  # type: ignore[arg-type]
    text = await world.run("read_messages", chat=CHAT_ID)
    return [line for line in text.splitlines() if line.startswith("  ")]


def media(media: object, text: str = "") -> dict[str, object]:
    return {"text": text, "media": media}


async def test_voice_message_of_42_seconds() -> None:
    assert await indented(media(document(voice_attr(42)))) == ["  [voice message: 0:42]"]


async def test_round_video_message_of_15_seconds_has_no_size() -> None:
    video = media(document(video_attr(15.4, round_message=True), size=500_000))
    assert await indented(video) == ["  [video message: 0:15]"]


async def test_video_with_duration_and_size() -> None:
    video = media(document(video_attr(83.5), size=13_000_000))
    assert await indented(video) == ["  [video: 1:24, 12.4 MB]"]


async def test_video_with_only_one_of_duration_and_size() -> None:
    no_size = media(document(video_attr(83.5), size=None))
    no_duration = media(document(video_attr(None), size=13_000_000))
    assert await indented(no_size, no_duration) == ["  [video: 1:24]", "  [video: 12.4 MB]"]


async def test_audio_file_with_duration_and_size() -> None:
    audio = media(document(audio_attr(205), size=4_194_304))
    assert await indented(audio) == ["  [audio: 3:25, 4.0 MB]"]


async def test_file_with_a_name_in_kilobytes() -> None:
    report = media(document(file_name_attr("report.pdf"), size=86_016))
    assert await indented(report) == ["  [file: report.pdf, 84 KB]"]


async def test_file_without_a_name_rounds_kilobytes_up() -> None:
    assert await indented(media(document(size=86_017))) == ["  [file, 85 KB]"]


@pytest.mark.parametrize(
    ("size", "label"),
    [
        (1_048_000, "  [file, 1.0 MB]"),
        (2_000_000_000, "  [file, 1.9 GB]"),
        (1_073_700_000, "  [file, 1.0 GB]"),
    ],
)
async def test_file_sizes_at_the_unit_borders(size: int, label: str) -> None:
    assert await indented(media(document(size=size))) == [label]


async def test_voice_message_without_a_duration() -> None:
    assert await indented(media(document(voice_attr(None)))) == ["  [voice message]"]


async def test_photo_sticker_gif_location_and_contact_stay_as_before() -> None:
    sticker = types.DocumentAttributeSticker(alt="x", stickerset=types.InputStickerSetEmpty())
    gif = (types.DocumentAttributeAnimated(), video_attr(1))
    geo = types.MessageMediaGeo(geo=types.GeoPoint(lat=1.0, long=2.0, access_hash=1))
    contact = types.MessageMediaContact(
        phone_number="+10000000000", first_name="A", last_name="B", vcard="", user_id=0
    )
    lines = await indented(
        media(photo()),
        media(document(sticker, size=5_000)),
        media(document(*gif, size=5_000)),
        media(geo),
        media(contact),
    )
    # changed on purpose by spec 048: the contact was "[contact]"; it has no Telegram user
    contact_line = "  [contact: a hidden sender, phone number not shown]"
    assert lines == ["  [photo]", "  [sticker]", "  [GIF]", "  [location]", contact_line]


async def test_photo_with_a_caption_has_no_size() -> None:
    assert await indented(media(photo(), "sunset")) == ["  [photo] sunset"]


async def test_video_with_a_caption() -> None:
    video = media(document(video_attr(83.5), size=13_000_000), "trip")
    assert await indented(video) == ["  [video: 1:24, 12.4 MB] trip"]


# --- functional 2.1: calls ---

BUSY = types.PhoneCallDiscardReasonBusy
HANGUP = types.PhoneCallDiscardReasonHangup
MISSED = types.PhoneCallDiscardReasonMissed


async def call_lines(action: object, **kw: object) -> list[str]:
    world = World([message(1, action=action, **kw)])  # type: ignore[arg-type]
    return (await world.run("read_messages", chat=CHAT_ID)).splitlines()


@pytest.mark.parametrize(
    ("action", "kw", "label"),
    [
        (call(HANGUP(), duration=134), {}, "  [call: incoming, answered, 2:14]"),
        (call(MISSED()), {}, "  [call: incoming, missed]"),
        (call(BUSY()), {}, "  [call: incoming, declined]"),
        (call(MISSED()), {"out": True}, "  [call: outgoing, not answered]"),
        (call(BUSY()), {"out": True}, "  [call: outgoing, not answered]"),
        (call(HANGUP(), duration=3725), {}, "  [call: incoming, answered, 1:02:05]"),
        (call(), {"out": True}, "  [call: outgoing]"),
        (call(HANGUP(), duration=0), {}, "  [call: incoming, answered]"),
        (
            call(types.PhoneCallDiscardReasonMigrateConferenceCall(slug="x"), duration=60),
            {},
            "  [call: incoming, answered, 1:00]",
        ),
    ],
)
async def test_call_label_lines(action: object, kw: dict[str, object], label: str) -> None:
    lines = await call_lines(action, **kw)
    assert [line for line in lines if line.startswith("  ")] == [label]


async def test_incoming_call_first_line_names_anna() -> None:
    at = datetime.datetime(2026, 12, 18, 9, 12, tzinfo=datetime.UTC)
    lines = await call_lines(call(HANGUP(), duration=134), when=at)
    assert "#1  2026-12-18 09:12  Anna Test" in lines
    assert "  [call: incoming, answered, 2:14]" in lines


async def test_outgoing_video_call_first_line_names_the_owner() -> None:
    at = datetime.datetime(2026, 12, 18, 10, 30, tzinfo=datetime.UTC)
    action = call(HANGUP(), duration=725, video=True)
    lines = await call_lines(action, when=at, out=True, sender=OWNER)
    assert [line for line in lines if "2026-12-18 10:30" in line] == [
        "#1  2026-12-18 10:30  Owner Test"
    ]
    assert "  [video call: outgoing, answered, 12:05]" in lines


async def test_all_ten_call_cases_in_one_answer() -> None:
    """Functional 2.1: ten calls in one scene, each label line word for word."""
    scene = [
        (call(HANGUP(), duration=134), {}, "  [call: incoming, answered, 2:14]"),
        (call(MISSED()), {}, "  [call: incoming, missed]"),
        (call(BUSY()), {}, "  [call: incoming, declined]"),
        (call(MISSED()), {"out": True}, "  [call: outgoing, not answered]"),
        (call(BUSY()), {"out": True}, "  [call: outgoing, not answered]"),
        (call(HANGUP(), duration=3725), {}, "  [call: incoming, answered, 1:02:05]"),
        (call(), {"out": True}, "  [call: outgoing]"),
        (call(HANGUP(), duration=0), {}, "  [call: incoming, answered]"),
        (
            call(types.PhoneCallDiscardReasonMigrateConferenceCall(slug="x"), duration=60),
            {},
            "  [call: incoming, answered, 1:00]",
        ),
        (
            call(HANGUP(), duration=725, video=True),
            {"out": True, "sender": OWNER},
            "  [video call: outgoing, answered, 12:05]",
        ),
    ]
    world = World([message(i, action=a, **kw) for i, (a, kw, _) in enumerate(scene, start=1)])  # type: ignore[arg-type]
    text = await world.run("read_messages", chat=CHAT_ID, limit=20)
    assert [line for line in text.splitlines() if line.startswith("  ")] == [
        label for _, _, label in scene
    ]


# --- functional 2.7: the same label in every action ---

CALL_LABEL = "  [call: incoming, answered, 2:14]"


def _label_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("  ")]


async def test_one_call_has_the_same_label_in_four_actions() -> None:
    world = World([message(1, action=call(HANGUP(), duration=134))])
    answers = {
        "read_messages": await world.run("read_messages", chat=CHAT_ID),
        "search_chat": await world.run("search_chat", chat=CHAT_ID, sender="7"),
        "read_around": await world.run("read_around", chat=CHAT_ID, message=1),
        "search_all_chats": await world.run("search_all_chats", sender="7"),
    }
    for tool, text in answers.items():
        assert _label_lines(text) == [CALL_LABEL], tool
    assert "Anna Test (this message)" in answers["read_around"]
    assert "(this message)" not in answers["read_messages"]


# --- functional 2.3: other service events as readable lines (24 criteria) ----------------------
# The group is the world's chat (read by its number); the criteria say "Friends".

ANNA = SENDER
BORIS = types.User(id=8, first_name="Boris", last_name="Test", access_hash=1)
CLARA = types.User(id=9, first_name="Clara", last_name="Test", access_hash=1)
DMITRI = types.User(id=10, first_name="Dmitri", last_name="Test", access_hash=1)
ERIN = types.User(id=11, first_name="Erin", last_name="Test", access_hash=1)
FRANK = types.User(id=12, first_name="Frank", last_name="Test", access_hash=1)
GRETA = types.User(id=13, first_name="Greta", last_name="Test", access_hash=1)
HANS = types.User(id=14, first_name="Hans", last_name="Test", access_hash=1)
FIVE = [BORIS, CLARA, DMITRI, ERIN, FRANK]
CALL_REF = types.InputGroupCall(id=1, access_hash=1)


async def block_of(**kw: object) -> list[str]:
    """The lines of the one block of a read of the chat, without the header and its blank line."""
    world = World([message(1, **kw)])  # type: ignore[arg-type]
    return (await world.run("read_messages", chat=CHAT_ID)).splitlines()[2:]


async def test_join_first_line_ends_with_the_person_and_label_is_joined() -> None:
    lines = await block_of(action=types.MessageActionChatAddUser(users=[8]), sender=BORIS)
    assert lines[0].endswith("Boris Test")
    assert lines[1] == "  [joined]"


async def test_added_one_person() -> None:
    lines = await block_of(action=types.MessageActionChatAddUser(users=[8]), people=[BORIS])
    assert lines[0].endswith("Anna Test")
    assert lines[1] == "  [added Boris Test]"


async def test_seven_added_names_five_and_counts_two() -> None:
    users = [*FIVE, GRETA, HANS]
    action = types.MessageActionChatAddUser(users=[u.id for u in users])
    lines = await block_of(action=action, people=users)
    assert lines[1] == (
        "  [added Boris Test, Clara Test, Dmitri Test, Erin Test, Frank Test and 2 more]"
    )


async def test_six_added_names_five_and_counts_one() -> None:
    users = [*FIVE, GRETA]
    action = types.MessageActionChatAddUser(users=[u.id for u in users])
    lines = await block_of(action=action, people=users)
    assert lines[1].endswith("Frank Test and 1 more]")
    assert "Greta" not in lines[1]


async def test_two_added() -> None:
    action = types.MessageActionChatAddUser(users=[8, 9])
    lines = await block_of(action=action, people=[BORIS, CLARA])
    assert lines[1] == "  [added Boris Test and Clara Test]"


async def test_left_by_himself() -> None:
    lines = await block_of(action=types.MessageActionChatDeleteUser(user_id=8), sender=BORIS)
    assert lines[0].endswith("Boris Test")
    assert lines[1] == "  [left]"


async def test_removed_by_another() -> None:
    action = types.MessageActionChatDeleteUser(user_id=8)
    lines = await block_of(action=action, people=[BORIS])
    assert lines[0].endswith("Anna Test")
    assert lines[1] == "  [removed Boris Test]"


async def test_joined_by_the_invite_link_of_anna() -> None:
    action = types.MessageActionChatJoinedByLink(inviter_id=7)
    lines = await block_of(action=action, sender=BORIS, people=[ANNA])
    assert lines[1] == "  [joined by the invite link of Anna Test]"


async def test_title_changed() -> None:
    lines = await block_of(action=types.MessageActionChatEditTitle(title="Holiday"))
    assert lines[1] == '  [changed the title to "Holiday"]'


async def test_pin_shows_the_label_and_the_reply_line() -> None:
    lines = await block_of(action=types.MessageActionPinMessage(), reply_to=20)
    assert lines[1:3] == ["reply to 20", "  [pinned a message]"]


async def test_video_chat_ended_after_3730_seconds() -> None:
    action = types.MessageActionGroupCall(call=CALL_REF, duration=3730)
    assert (await block_of(action=action))[1] == "  [video chat ended, 1:02:10]"


async def test_joined_after_an_admin_accepted_the_request() -> None:
    lines = await block_of(action=types.MessageActionChatJoinedByRequest(), sender=CLARA)
    assert lines[1] == "  [joined after an admin accepted the request]"


async def test_group_created() -> None:
    action = types.MessageActionChatCreate(title="Trip", users=[7])
    assert (await block_of(action=action))[1] == '  [created the group "Trip"]'


async def test_supergroup_created() -> None:
    action = types.MessageActionChannelCreate(title="Trip")
    assert (await block_of(action=action))[1] == '  [created "Trip"]'


async def test_photo_changed_and_later_removed() -> None:
    changed = message(2, action=types.MessageActionChatEditPhoto(photo=photo().photo))
    removed = message(1, action=types.MessageActionChatDeletePhoto())
    text = await World([removed, changed]).run("read_messages", chat=CHAT_ID)
    assert [x for x in text.splitlines() if x.startswith("  ")] == [
        "  [removed the photo]",
        "  [changed the photo]",
    ]


async def test_video_chat_started_and_one_that_ended_with_no_duration() -> None:
    ended = message(2, action=types.MessageActionGroupCall(call=CALL_REF, duration=0))
    started = message(1, action=types.MessageActionGroupCall(call=CALL_REF))
    text = await World([started, ended]).run("read_messages", chat=CHAT_ID)
    assert [x for x in text.splitlines() if x.startswith("  ")] == [
        "  [video chat started]",
        "  [video chat ended]",
    ]


async def test_group_upgraded_to_a_supergroup_and_the_new_supergroup() -> None:
    old = await block_of(action=types.MessageActionChatMigrateTo(channel_id=5))
    new = await block_of(action=types.MessageActionChannelMigrateFrom(title="Trip", chat_id=3))
    assert old[1] == "  [upgraded the group to a supergroup]"
    assert new[1] == "  [this supergroup was created from a group]"


async def test_erin_joined_telegram() -> None:
    lines = await block_of(action=types.MessageActionContactSignUp(), sender=ERIN)
    assert lines[1] == "  [joined Telegram]"


async def test_removal_with_no_sender_shows_the_line_of_a_message_without_a_sender() -> None:
    removal = message(1, action=types.MessageActionChatDeleteUser(user_id=8), people=[BORIS])
    plain = message(1, "hello")
    for msg in (removal, plain):
        msg._sender = None
        msg._sender_id = None
        msg.from_id = None
    removed = (await World([removal]).run("read_messages", chat=CHAT_ID)).splitlines()[2]
    today = (await World([plain]).run("read_messages", chat=CHAT_ID)).splitlines()[2]
    assert removed == today
    assert not removed.endswith("Boris Test")


async def test_payment_notice_stays_a_service_message_with_no_amount() -> None:
    action = types.MessageActionPaymentSent(currency="USD", total_amount=12345)
    text = "\n".join(await block_of(action=action))
    assert "  [service message]" in text.splitlines()
    assert "123" not in text
    assert "USD" not in text


async def test_title_of_300_characters_shows_200_then_shortened() -> None:
    action = types.MessageActionChatEditTitle(title="t" * 300)
    line = (await block_of(action=action))[1]
    assert line == f'  [changed the title to "{"t" * 200}… [shortened]"]'


async def test_title_with_a_line_break_stays_on_one_line() -> None:
    lines = await block_of(action=types.MessageActionChatEditTitle(title="Holi\nday"))
    assert lines[1] == '  [changed the title to "Holi day"]'
    assert lines[2] == "no link"


async def test_added_with_no_person_named() -> None:
    nobody = await block_of(action=types.MessageActionChatAddUser(users=[]))
    unsent = await block_of(action=types.MessageActionChatAddUser(users=[8]), people=[None])
    assert nobody[1] == unsent[1] == "  [added someone]"


async def test_invite_link_with_no_owner_named() -> None:
    action = types.MessageActionChatJoinedByLink(inviter_id=7)
    lines = await block_of(action=action, sender=BORIS, people=[None])
    assert lines[1] == "  [joined by the invite link of someone]"


# --- the whole table of 2.3 and the hidden-name cases of 2.4 in one scene -----------------------


async def test_one_group_scene_with_every_event(tmp_path: Path) -> None:
    ivan = types.User(
        id=5, first_name="Ivan", last_name="Client", username="ivan_client", access_hash=1
    )
    lists(tmp_path, "5 Ivan Client\n13 Greta Test\n")
    seven = [ivan, BORIS, CLARA, DMITRI, GRETA, FRANK, HANS]
    scene: list[tuple[dict[str, object], str]] = [
        ({"action": types.MessageActionChatAddUser(users=[8]), "sender": BORIS}, "[joined]"),
        (
            {"action": types.MessageActionChatJoinedByLink(inviter_id=7), "people": [ANNA]},
            "[joined by the invite link of Anna Test]",
        ),
        (
            {"action": types.MessageActionChatJoinedByRequest(), "sender": CLARA},
            "[joined after an admin accepted the request]",
        ),
        (
            {"action": types.MessageActionChatAddUser(users=[8]), "people": [BORIS]},
            "[added Boris Test]",
        ),
        ({"action": types.MessageActionChatDeleteUser(user_id=8), "sender": BORIS}, "[left]"),
        (
            {"action": types.MessageActionChatDeleteUser(user_id=8), "people": [BORIS]},
            "[removed Boris Test]",
        ),
        (
            {"action": types.MessageActionChatCreate(title="Trip", users=[7])},
            '[created the group "Trip"]',
        ),
        ({"action": types.MessageActionChannelCreate(title="Trip")}, '[created "Trip"]'),
        (
            {"action": types.MessageActionChatEditTitle(title="Holiday")},
            '[changed the title to "Holiday"]',
        ),
        (
            {"action": types.MessageActionChatEditPhoto(photo=photo().photo)},
            "[changed the photo]",
        ),
        ({"action": types.MessageActionChatDeletePhoto()}, "[removed the photo]"),
        ({"action": types.MessageActionPinMessage(), "reply_to": 20}, "[pinned a message]"),
        ({"action": types.MessageActionGroupCall(call=CALL_REF)}, "[video chat started]"),
        (
            {"action": types.MessageActionGroupCall(call=CALL_REF, duration=3730)},
            "[video chat ended, 1:02:10]",
        ),
        ({"action": types.MessageActionGroupCall(call=CALL_REF, duration=0)}, "[video chat ended]"),
        (
            {"action": types.MessageActionChatMigrateTo(channel_id=5)},
            "[upgraded the group to a supergroup]",
        ),
        (
            {"action": types.MessageActionChannelMigrateFrom(title="Trip", chat_id=3)},
            "[this supergroup was created from a group]",
        ),
        ({"action": types.MessageActionContactSignUp(), "sender": ERIN}, "[joined Telegram]"),
        # hidden-name cases (2.4)
        (
            {"action": types.MessageActionChatAddUser(users=[5]), "people": [ivan]},
            "[added a hidden sender]",
        ),
        (
            {"action": types.MessageActionChatDeleteUser(user_id=5), "people": [ivan]},
            "[removed a hidden sender]",
        ),
        (
            {"action": types.MessageActionChatJoinedByLink(inviter_id=5), "people": [ivan]},
            "[joined by the invite link of a hidden sender]",
        ),
        (
            {"action": types.MessageActionChatAddUser(users=[5]), "sender": ivan, "people": [ivan]},
            "[joined]",
        ),
        (
            {
                "action": types.MessageActionChatAddUser(users=[u.id for u in seven]),
                "people": seven,
            },
            "[added a hidden sender, Boris Test, Clara Test, Dmitri Test, a hidden sender"
            " and 2 more]",
        ),
    ]
    world = World(
        [message(i, **kw) for i, (kw, _) in enumerate(scene, start=1)],  # type: ignore[arg-type]
        users=[ivan, GRETA],
    )
    text = await world.run("read_messages", chat=CHAT_ID, limit=50)
    assert _label_lines(text) == [f"  {label}" for _, label in scene]
    for secret in ("Ivan", "ivan_client", "Greta"):
        assert secret not in text
    ivan_joined = next(x for x in text.splitlines() if x.startswith("#22 "))
    assert ivan_joined.endswith("a hidden sender")


async def test_pin_notice_is_listed_by_read_replies_for_message_20() -> None:
    notice = message(21, action=types.MessageActionPinMessage(), reply_to=20)
    world = World([notice, message(20, "root")])
    text = await world.run("read_replies", chat=CHAT_ID, message=20)
    lines = text.splitlines()
    assert "reply to 20" in lines
    assert "  [pinned a message]" in lines


# --- functional 2.5: polls (14 criteria) ----------------------------------------------------------


async def poll_lines_of(media: object) -> list[str]:
    """The indented lines of the one poll message, read through the real reader and tool."""
    world = World([message(12, media=media)])
    text = await world.run("read_messages", chat=CHAT_ID)
    return [line for line in text.splitlines() if line.startswith("  ")]


async def test_poll_lunch_with_pizza_and_sushi() -> None:
    media = poll("Lunch?", "Pizza", "Sushi", votes=[5, 3], total=8, chosen=[1])
    assert await poll_lines_of(media) == [
        "  [poll: Lunch?]",
        "    1. Pizza: 5 votes",
        "    2. Sushi: 3 votes (your vote)",
        "  8 voters",
    ]


async def test_poll_with_one_vote_and_one_voter() -> None:
    lines = await poll_lines_of(poll("Q?", "A", "B", votes=[1, 0], total=1))
    assert lines == ["  [poll: Q?]", "    1. A: 1 vote", "    2. B: 0 votes", "  1 voter"]


async def test_closed_poll_with_several_answers() -> None:
    media = poll("Q?", "A", "B", votes=[8, 4], total=8, closed=True, multiple=True)
    assert (await poll_lines_of(media))[-1] == "  8 voters, closed, several answers allowed"


async def test_quiz_capital_of_france() -> None:
    media = poll(
        "Capital of France?", "Paris", "Rome", votes=[2, 1], total=3, quiz=True, correct=[0]
    )
    lines = await poll_lines_of(media)
    assert lines[0] == "  [quiz: Capital of France?]"
    assert lines[1].endswith("(correct answer)")
    assert lines[1] == "    1. Paris: 2 votes (correct answer)"


async def test_poll_nobody_voted_in() -> None:
    lines = await poll_lines_of(poll("Q?", "A", "B"))
    assert lines == ["  [poll: Q?]", "    1. A", "    2. B", "  no votes yet"]


async def test_closed_poll_nobody_voted_in() -> None:
    assert (await poll_lines_of(poll("Q?", "A", closed=True)))[-1] == "  no votes yet, closed"


async def test_several_answers_and_two_votes_of_the_owner() -> None:
    media = poll("Q?", "A", "B", "C", votes=[4, 3, 1], total=5, multiple=True, chosen=[0, 1])
    lines = await poll_lines_of(media)
    assert lines[1] == "    1. A: 4 votes (your vote)"
    assert lines[2] == "    2. B: 3 votes (your vote)"
    assert lines[3] == "    3. C: 1 vote"


async def test_option_with_no_votes_reads_zero_votes() -> None:
    media = poll("Q?", "Pizza", "Sushi", votes=[8, None], total=8)
    assert (await poll_lines_of(media))[2] == "    2. Sushi: 0 votes"


async def test_open_poll_hiding_its_results() -> None:
    media = poll("Q?", "A", "B", votes=[4, 2], total=6, hide_results=True)
    assert await poll_lines_of(media) == [
        "  [poll: Q?]",
        "    1. A",
        "    2. B",
        "  results are hidden until the poll closes",
    ]


async def test_poll_where_telegram_gives_no_choice_has_no_your_vote() -> None:
    lines = await poll_lines_of(poll("Q?", "A", "B", votes=[2, 1], total=3, minimal=True))
    assert not any("(your vote)" in line for line in lines)


async def test_public_poll_voters_are_never_named() -> None:
    media = poll("Q?", "A", votes=[2], total=2, recent_voters=[BORIS, CLARA])
    world = World([message(12, media=media)], users=[BORIS, CLARA])
    for tool, args in (("read_messages", {"chat": CHAT_ID}), ("search_all_chats", {"words": "x"})):
        text = await world.run(tool, **args)  # type: ignore[arg-type]
        assert "[poll: Q?]" in text
        assert "Boris" not in text
        assert "Clara" not in text


async def test_quiz_explanation_appears_nowhere() -> None:
    media = poll(
        "Capital?", "Paris", votes=[1], total=1, quiz=True, correct=[0], solution="Because ZXQV-7"
    )
    world = World([message(12, media=media)])
    for tool, args in (("read_messages", {"chat": CHAT_ID}), ("search_all_chats", {"words": "x"})):
        text = await world.run(tool, **args)  # type: ignore[arg-type]
        assert "[quiz: Capital?]" in text
        assert "ZXQV-7" not in text


async def test_poll_of_3000_characters_is_cut_after_2000() -> None:
    options = ["o" * 400 for _ in range(6)]
    media = poll("q" * 600, *options, votes=[1] * 6, total=6)
    lines = await poll_lines_of(media)
    assert len("\n".join(line.lstrip() for line in lines)) == 2000 + len("… [shortened]")
    assert lines[-1].endswith("… [shortened]")
    assert not any("voters" in line for line in lines)


async def test_poll_in_a_public_channel_post_found_by_hashtag() -> None:
    media = poll("Lunch?", "Pizza", "Sushi", votes=[5, 3], total=8, chosen=[1])
    world = World([], posts=[channel_post(12, "#Lunch", media=media)])
    text = await world.run("search_public_posts", hashtag="#Lunch")
    lines = text.splitlines()
    start = lines.index("  [poll: Lunch?]")
    assert lines[start : start + 4] == [
        "  [poll: Lunch?]",
        "    1. Pizza: 5 votes",
        "    2. Sushi: 3 votes (your vote)",
        "  8 voters",
    ]


async def test_one_scene_with_every_poll_shape() -> None:
    long_poll = poll("q" * 600, *["o" * 400 for _ in range(6)], votes=[1] * 6, total=6)
    shapes: list[object] = [
        poll("Lunch?", "Pizza", "Sushi", votes=[5, 3], total=8, chosen=[1]),
        poll("Q1?", "A", "B", votes=[1, 0], total=1),
        poll("Q2?", "A", "B", votes=[8, 4], total=8, closed=True, multiple=True),
        poll("Capital of France?", "Paris", "Rome", votes=[2, 1], total=3, quiz=True, correct=[0]),
        poll("Q3?", "A", "B"),
        poll("Q4?", "A", closed=True),
        poll("Q5?", "A", "B", "C", votes=[4, 3, 1], total=5, multiple=True, chosen=[0, 1]),
        poll("Q6?", "Pizza", "Sushi", votes=[8, None], total=8),
        poll("Q7?", "A", "B", votes=[4, 2], total=6, hide_results=True),
        poll("Q8?", "A", "B", votes=[2, 1], total=3, minimal=True),
        poll("Q9?", "A", votes=[2], total=2, recent_voters=[BORIS, CLARA]),
        poll(
            "Capital?", "Paris", votes=[1], total=1, quiz=True, correct=[0], solution="ZXQV-7 why"
        ),
        long_poll,
    ]
    world = World(
        [message(i, media=m) for i, m in enumerate(shapes, start=1)], users=[BORIS, CLARA]
    )
    text = await world.run("read_messages", chat=CHAT_ID, limit=50)
    lines = [line for line in text.splitlines() if line.startswith("  ")]
    expected_head = [
        "  [poll: Lunch?]",
        "    1. Pizza: 5 votes",
        "    2. Sushi: 3 votes (your vote)",
        "  8 voters",
        "  [poll: Q1?]",
        "    1. A: 1 vote",
        "    2. B: 0 votes",
        "  1 voter",
        "  [poll: Q2?]",
        "    1. A: 8 votes",
        "    2. B: 4 votes",
        "  8 voters, closed, several answers allowed",
        "  [quiz: Capital of France?]",
        "    1. Paris: 2 votes (correct answer)",
        "    2. Rome: 1 vote",
        "  3 voters",
        "  [poll: Q3?]",
        "    1. A",
        "    2. B",
        "  no votes yet",
        "  [poll: Q4?]",
        "    1. A",
        "  no votes yet, closed",
        "  [poll: Q5?]",
        "    1. A: 4 votes (your vote)",
        "    2. B: 3 votes (your vote)",
        "    3. C: 1 vote",
        "  5 voters, several answers allowed",
        "  [poll: Q6?]",
        "    1. Pizza: 8 votes",
        "    2. Sushi: 0 votes",
        "  8 voters",
        "  [poll: Q7?]",
        "    1. A",
        "    2. B",
        "  results are hidden until the poll closes",
        "  [poll: Q8?]",
        "    1. A: 2 votes",
        "    2. B: 1 vote",
        "  3 voters",
        "  [poll: Q9?]",
        "    1. A: 2 votes",
        "  2 voters",
        "  [quiz: Capital?]",
        "    1. Paris: 1 vote (correct answer)",
        "  1 voter",
    ]
    assert lines[: len(expected_head)] == expected_head
    tail = lines[len(expected_head) :]
    assert tail[0] == "  [poll: " + "q" * 600 + "]"
    assert tail[-1].endswith("… [shortened]")
    assert len("\n".join(x.lstrip() for x in tail)) == 2000 + len("… [shortened]")
    for secret in ("Boris", "Clara", "ZXQV-7", "why"):
        assert secret not in text


async def test_poll_in_an_excluded_chat_is_not_read(tmp_path: Path) -> None:
    lists(tmp_path, f"{CHAT_ID} Test Group\n")
    world = World([message(12, media=poll("Secret lunch?", "A", votes=[1], total=1))])
    secrets_store.save(CREDS)
    server = build_server(lambda _creds: TelethonReader(world.client), _no_sleep)
    result = await server.call_tool("read_messages", {"chat": CHAT_ID})
    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert isinstance(result.content[0], TextContent)
    assert result.content[0].text == "This chat is excluded by the owner, so it cannot be read."


# --- functional 2.7, criterion 5: the read-only record ---------------------------------------

# What the simulated Telegram client is asked for when the six message actions read a chat that
# holds only text, a photo and a voice message (measured on `main` before spec 025): the names
# of the requests sent through `client(...)` and of the client methods called. Written as a
# literal before the change; the scene with calls, events and polls must add nothing to it.
READ_RECORD_BEFORE_SPEC_025 = {
    "GetCommonChatsRequest",
    "SearchPostsRequest",
    "connect",
    "disconnect",
    "get_me",
    "is_user_authorized",
    "iter_dialogs",
    "iter_messages",
}


async def _what_the_client_was_asked(world: World) -> set[str]:
    """Run the six message actions and return every request and client method used."""
    requests: list[str] = []
    inner = world.client.side_effect

    async def record(req: object) -> object:
        requests.append(type(req).__name__)
        return await inner(req)

    world.client.side_effect = record
    await world.run("read_messages", chat=CHAT_ID)
    await world.run("read_around", chat=CHAT_ID, message=1)
    await world.run("read_replies", chat=CHAT_ID, message=1)
    await world.run("search_chat", chat=CHAT_ID, sender="7")
    await world.run("search_all_chats", sender="7")
    await world.run("search_public_posts", hashtag="#Lunch")
    # `_mb_entity_cache` is Telethon's own cache the reader reads; it is not a request.
    methods = {name.split(".")[0] for name, _, _ in world.client.mock_calls if name}
    methods.discard("_mb_entity_cache")
    return set(requests) | methods


async def test_calls_events_and_polls_add_no_request_and_mark_nothing_as_read() -> None:
    """@spec: 025-readable-non-text
    @regression
    """
    scene = [
        message(1, action=call(HANGUP(), duration=134)),
        message(2, action=types.MessageActionChatAddUser(users=[8]), people=[BORIS]),
        message(3, action=types.MessageActionPinMessage(), reply_to=1),
        message(4, media=poll("Lunch?", "Pizza", "Sushi", votes=[5, 3], total=8, chosen=[1])),
        message(5, "hello", media=document(voice_attr(42), size=1000)),
    ]
    posts = [channel_post(12, "#Lunch", media=poll("Lunch?", "Pizza", votes=[1], total=1))]
    world = World(scene, posts, users=[BORIS])
    asked = await _what_the_client_was_asked(world)
    assert asked - READ_RECORD_BEFORE_SPEC_025 == set(), "a new kind of request"
    assert not [name for name in asked if "read" in name.lower() or "mark" in name.lower()]


async def _no_sleep(_: float) -> None:
    return None
