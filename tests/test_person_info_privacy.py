"""Spec 071: an excluded or closed person has no card, and an excluded or closed chat is in no
line of another card (AC-4, AC-6 to AC-8).

@spec: 071-person-card
"""

import logging
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeTopic
from list_chats_world import chat
from person_world import HIKING, IVAN, SECRET, STRANGER, TALK, card, names, requested, world

from tg_reader import errors
from tg_reader.access import FolderRule
from tg_reader.errors import ChatExcluded, ChatNotOpen, TgError
from tg_reader.service import ChatListCache
from tg_reader.telegram.models import ChatKind, PersonFacts

HIDDEN = errors.HIDDEN_CHAT
FOLDER = "folder: Private Test\n"


@pytest.mark.parametrize("who", [IVAN.chat_id, "@ivan_test"])
async def test_a_person_excluded_by_number(tmp_path: Path, who: str | int) -> None:
    fake = world()
    with pytest.raises(ChatExcluded):
        await card(fake, tmp_path, who, f"{IVAN.chat_id}\n")
    assert requested(fake) == []


async def test_a_stranger_excluded_by_number(tmp_path: Path) -> None:
    fake = world()
    with pytest.raises(ChatExcluded):
        await card(fake, tmp_path, "@olga_test", "3003\n")
    assert requested(fake) == []


async def test_a_person_excluded_by_a_folder(tmp_path: Path) -> None:
    fake = world()
    fake.folders = [FolderRule("Private Test", included_ids=frozenset({IVAN.chat_id}))]
    with pytest.raises(ChatExcluded):
        await card(fake, tmp_path, IVAN.chat_id, FOLDER)
    assert requested(fake) == []


@pytest.mark.parametrize("rule", [{"contacts": True}, {"non_contacts": True}])
async def test_a_folder_by_contact_type_closes_a_stranger(
    tmp_path: Path, rule: dict[str, bool]
) -> None:
    fake = world()
    fake.folders = [FolderRule("Private Test", **rule)]  # type: ignore[arg-type]
    with pytest.raises(ChatExcluded):
        await card(fake, tmp_path, "@olga_test", FOLDER)
    assert requested(fake) == []


async def test_an_excluded_group_gives_the_exclusion_text(tmp_path: Path) -> None:
    fake = world()
    with pytest.raises(ChatExcluded):
        await card(fake, tmp_path, TALK.chat_id, f"{TALK.chat_id}\n")


async def test_a_closed_chat(tmp_path: Path) -> None:
    fake = world()
    opened = f"mode: review\n{TALK.chat_id}\n"
    await card(fake, tmp_path, "@olga_test", "", opened)  # the first pass records the chats
    new = chat(2004, ChatKind.PERSON, "Petr Test", contact=False)
    fake.add_chat(new)
    fake.calls.clear()
    with pytest.raises(ChatNotOpen):
        await card(fake, tmp_path, new.chat_id, "", opened)
    assert requested(fake) == []


def _hidden_world(tmp_path: Path, shared: list[int]) -> object:
    fake = world(SECRET)
    fake.common_chats[IVAN.chat_id] = shared
    return fake


async def test_an_excluded_shared_group_leaves_no_trace(tmp_path: Path) -> None:
    fake = _hidden_world(tmp_path, [SECRET.chat_id, HIKING.chat_id])
    text = await card(fake, tmp_path, IVAN.chat_id, f"{SECRET.chat_id}\n")  # type: ignore[arg-type]
    assert "Shared groups: 1\n" in text
    assert "Secret" not in text and str(SECRET.chat_id) not in text


async def test_only_hidden_groups_equal_no_group(tmp_path: Path) -> None:
    excluded = f"{SECRET.chat_id}\ntopic: {TALK.chat_id} 7\n"  # an unchecked topic line
    hidden = await card(
        _hidden_world(tmp_path, [SECRET.chat_id, TALK.chat_id]),  # type: ignore[arg-type]
        tmp_path,
        IVAN.chat_id,
        excluded,
    )
    none = await card(
        _hidden_world(tmp_path, []),  # type: ignore[arg-type]
        tmp_path,
        IVAN.chat_id,
        excluded,
    )
    assert hidden == none
    assert "Shared groups: none" in hidden


async def test_more_than_500_groups_of_which_most_are_hidden(tmp_path: Path) -> None:
    groups = [chat(-10_000 - i, ChatKind.GROUP, f"Club {i:03} Test") for i in range(600)]
    fake = world(*groups)
    fake.common_chats[IVAN.chat_id] = [g.chat_id for g in groups]
    excluded = "".join(f"{g.chat_id}\n" for g in groups[3:])
    text = await card(fake, tmp_path, IVAN.chat_id, excluded)
    assert "Shared groups: 3\n" in text
    assert "not shown" not in text and "500" not in text
    assert requested(fake).count("common_chats_page") == 5
    assert text.endswith("Telegram may not list every shared group.")


async def test_a_bio_of_hidden_addresses(tmp_path: Path) -> None:
    fake = world(SECRET, about="@secret_plans_test t.me/secret_plans_test")
    text = await card(fake, tmp_path, IVAN.chat_id, f"{SECRET.chat_id}\n")
    assert f"Bio:\n  {HIDDEN} {HIDDEN}\n" in text
    assert "secret" not in text.casefold()


async def test_a_bio_with_an_excluded_person_and_another_site(tmp_path: Path) -> None:
    other = replace(chat(2005, ChatKind.PERSON, "Petr Test", contact=False), username="petr_test")
    fake = world(other, about="Ask @petr_test or t.me/petr_test, see example.org/petr")
    text = await card(fake, tmp_path, IVAN.chat_id, "2005\n")
    assert f"Ask {HIDDEN} or {HIDDEN}, see example.org/petr" in text
    assert "petr_test" not in text


# --- findings of the independent review ---

REVIEW = "mode: review\n"


async def test_a_stranger_who_has_just_become_a_closed_chat(tmp_path: Path) -> None:
    fake, cache = world(), ChatListCache()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)  # the list is now kept
    fake.add_chat(replace(STRANGER, joined=True, contact=False))
    fake.calls.clear()
    with pytest.raises(ChatNotOpen):
        await card(fake, tmp_path, "@olga_test", "", REVIEW, cache)
    assert requested(fake) == []


async def test_the_chat_list_entry_wins_over_the_lookup(tmp_path: Path) -> None:
    fake, cache = world(), ChatListCache()
    opened = f"{REVIEW}{STRANGER.chat_id}\n"
    await card(fake, tmp_path, IVAN.chat_id, "", opened, cache)
    fake.add_chat(replace(STRANGER, joined=True, contact=False, archived=True))
    text = await card(fake, tmp_path, "@olga_test", "", opened, cache)
    assert "3003  person  Olga Test  @olga_test  archived\n" in text


async def test_a_second_name_finds_and_excludes(tmp_path: Path) -> None:
    fake = world()
    both = ("ivan_test", "ivan_shop_test")
    fake.dialogs = [replace(c, usernames=both) if c == IVAN else c for c in fake.dialogs]
    assert "Ivan Test" in await card(fake, tmp_path, "@Ivan_Shop_Test")
    assert "resolve_sender" not in names(fake)
    fake.calls.clear()
    with pytest.raises(ChatExcluded):
        await card(fake, tmp_path, "@ivan_shop_test", f"{IVAN.chat_id}\n")
    assert requested(fake) == []


@pytest.mark.parametrize(("rule", "listed"), [("contacts", False), ("non_contacts", True)])
async def test_the_profile_changes_the_contact_state(
    tmp_path: Path, rule: str, listed: bool
) -> None:
    fake = world()
    fake.dialogs = [replace(c, contact=listed) if c == IVAN else c for c in fake.dialogs]
    fake.person_facts_by[IVAN.chat_id] = PersonFacts(about="Designer", contact=not listed)
    fake.folders = [FolderRule("Private Test", **{rule: True})]  # type: ignore[arg-type]
    with pytest.raises(ChatExcluded):
        await card(fake, tmp_path, IVAN.chat_id, FOLDER)
    assert requested(fake) == ["person_facts"]


async def test_a_new_closed_chat_in_the_bio_of_a_kept_list(tmp_path: Path) -> None:
    fake, cache = world(about="see @new_group_test t.me/new_group_test"), ChatListCache()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    new = chat(-1001000000077, ChatKind.SUPERGROUP, "New Group Test")
    fake.add_chat(replace(new, username="new_group_test"))
    fake.calls.clear()
    text = await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    assert f"  see {HIDDEN} {HIDDEN}\n" in text
    assert names(fake).count("list_dialogs") == 1


async def test_a_known_name_in_the_bio_needs_no_new_list(tmp_path: Path) -> None:
    fake, cache = world(about="see @city_talk_test t.me/city_talk_test"), ChatListCache()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    fake.calls.clear()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    assert "list_dialogs" not in names(fake)


async def test_one_new_list_for_a_stranger_and_an_unknown_name(tmp_path: Path) -> None:
    fake, cache = world(about="see @nobody_here_test"), ChatListCache()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    fake.calls.clear()
    await card(fake, tmp_path, "@olga_test", "", REVIEW, cache)
    assert names(fake).count("list_dialogs") == 1


@pytest.mark.parametrize("sign", ["\ufe0f", "\u034f", "\u3164", "\u200b"])
async def test_an_invisible_sign_inside_a_hidden_name(tmp_path: Path, sign: str) -> None:
    fake = world(SECRET, about=f"@secret{sign}_plans_test")
    text = await card(fake, tmp_path, IVAN.chat_id, f"{SECRET.chat_id}\n")
    assert f"Bio:\n  {HIDDEN}\n" in text
    assert "plans" not in text


async def test_a_checked_topic_group_is_listed(tmp_path: Path) -> None:
    fake = world()
    fake.dialogs = [replace(c, forum=True) if c == TALK else c for c in fake.dialogs]
    fake.topics[TALK.chat_id] = {7: FakeTopic("Board")}
    text = await card(fake, tmp_path, IVAN.chat_id, f"topic: {TALK.chat_id} 7\n")
    assert "Shared groups: 2\n" in text and "City Talk Test" in text


async def test_neither_the_bio_nor_a_group_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = world(about="zebracanary bio")
    await card(fake, tmp_path, IVAN.chat_id)
    fake.errors["common_chats_page"] = TgError("NetworkError")
    with pytest.raises(TgError) as raised:
        await card(fake, tmp_path, IVAN.chat_id)
    out = capsys.readouterr()
    seen = caplog.text + out.out + out.err + repr(raised.value)
    for word in ("zebracanary", "City Talk", "Hiking Club"):
        assert word not in seen


async def test_the_note_gets_the_chat_number(tmp_path: Path) -> None:
    note = SimpleNamespace(chat=None)
    await card(world(), tmp_path, "@ivan_test", note=note)
    assert note.chat == IVAN.chat_id
    note = SimpleNamespace(chat=None)
    with pytest.raises(ChatExcluded):
        await card(world(), tmp_path, "@olga_test", "3003\n", note=note)
    assert note.chat == STRANGER.chat_id


@pytest.mark.parametrize("about", ["\u2764\ufe0f@secret_plans_test", "@secret_plans_test\ufe0f!"])
async def test_a_sign_beside_a_hidden_name_in_a_bio(tmp_path: Path, about: str) -> None:
    text = await card(world(SECRET, about=about), tmp_path, IVAN.chat_id, f"{SECRET.chat_id}\n")
    assert HIDDEN in text and "secret" not in text


@pytest.mark.parametrize("form", ["telegram:{}", "telegram.org/{}", "t.me,{}"])
async def test_an_address_form_of_a_new_closed_chat_in_the_bio(tmp_path: Path, form: str) -> None:
    fake = world(about=f"see {form.format('new_group_test')}")
    cache = ChatListCache()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    new = chat(-1001000000077, ChatKind.SUPERGROUP, "New Group Test")
    fake.add_chat(replace(new, username="new_group_test"))
    text = await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    assert HIDDEN in text and "new_group" not in text


async def test_a_known_address_needs_no_new_list(tmp_path: Path) -> None:
    about = "t.me/city_talk_test telegram:city_talk_test https://telegram.me/city_talk_test/5"
    fake, cache = world(about=about), ChatListCache()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    fake.calls.clear()
    await card(fake, tmp_path, IVAN.chat_id, "", REVIEW, cache)
    assert "list_dialogs" not in names(fake)


async def test_a_spaced_address_before_an_unseen_sign_in_a_bio(tmp_path: Path) -> None:
    about = "t.me / secret_plans_test\u3164join"
    text = await card(world(SECRET, about=about), tmp_path, IVAN.chat_id, f"{SECRET.chat_id}\n")
    assert HIDDEN in text and "secret" not in text
