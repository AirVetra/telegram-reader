"""Spec 052, slices 4 and 5 below the tool: which files, limits, the cursor, the lines about
what was not searched, a long wait, and the text of the answer. Fake Telegram only."""

import datetime
from pathlib import Path

import pytest
from attachment_files import contract_pdf
from fakes import FakeTelegram
from file_search_world import (
    BOOKS,
    GARDEN,
    LOCKED,
    MARIA,
    MB,
    NEWS,
    NOW,
    Searcher,
    add,
    answer,
    downloads,
    run,
    searches,
    world,
)

from tg_reader import errors, file_search, formatting, text_match
from tg_reader.errors import (
    ApiKeysRejected,
    ChatExcluded,
    ContentRefused,
    FloodWait,
    InvalidInput,
    LongWait,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
    TopicExcluded,
)
from tg_reader.telegram.models import Content, ContentPage

# --- hits and the answer (AC-1, AC-5) --------------------------------------------------------


async def test_only_the_file_with_every_word_is_shown(tmp_path: Path) -> None:
    fake = world()
    add(fake, 3, "nothing here")
    add(fake, 2, "Either side may use early termination.", name="lease.txt")
    add(fake, 1, "termination only")
    result = await run(fake, tmp_path, "termination early")
    assert [hit.message.id for hit in result.hits] == [2]
    assert (result.searched, result.older_than) == (3, None)
    text = file_search.search_in_files_answer(result).text
    lines = text.split("\n")
    assert lines[0] == formatting.HEADER
    assert lines[1].startswith("#2  ") and lines[1].endswith("[file: lease.txt, 1 KB]")
    assert "from Anna Test" in lines[1]
    assert lines[2] == "  at character 1:"
    assert lines[3] == "    Either side may use early termination."
    assert lines[4] == "Searched 3 files. All files of this chat were looked at."


async def test_a_passage_from_the_middle_has_dots_and_its_position(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, "word " * 100 + "deposit " + "word " * 100)
    text = await answer(fake, tmp_path)
    assert "  at character " in text
    passage = text.split("\n")[3]
    assert passage.startswith("    ...") and passage.endswith("...")


async def test_the_words_are_not_sent_to_telegram(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1)
    await run(fake, tmp_path)
    assert [(a[1], a[2]) for a in searches(fake)] == [(Content.FILES, None)]


async def test_a_name_or_caption_with_the_words_is_no_hit(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, "other text", name="deposit.txt", caption="deposit")
    assert await answer(fake, tmp_path) == (
        'No file searched so far contains "deposit".\n'
        "Searched 1 file. All files of this chat were looked at."
    )


async def test_a_chat_with_no_file(tmp_path: Path) -> None:
    assert await answer(world(), tmp_path) == "No files in this chat."
    assert await answer(world(), tmp_path, since_hours=24) == (
        "No files in this chat with these limits."
    )


async def test_a_real_file_goes_to_the_reader_process(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, contract_pdf(), name="lease.pdf")
    result = await run(fake, tmp_path, "payment", searcher=None, file_budget=30.0)
    assert [hit.message.id for hit in result.hits] == [1]


# --- which files (AC-9, AC-10, AC-12) --------------------------------------------------------


async def test_files_that_are_not_read_are_listed_with_their_reason(tmp_path: Path) -> None:
    fake = world()
    add(fake, 9, size=21 * MB, name="big.txt")
    add(fake, 8, b"!notext", name="scan.pdf")
    add(fake, 7, b"!password", name="locked.pdf")
    add(fake, 6, b"!damaged", name="broken.pdf")
    add(fake, 5, protected=True)
    add(fake, 4, timer=True)
    add(fake, 3, fail=TgError("Boom"))
    result = await run(fake, tmp_path)
    assert downloads(fake) == [8, 7, 6, 3]
    assert [(n.number, n.reason) for n in result.not_searched] == [
        (9, "too large"),
        (8, "no text"),
        (7, "protected by a password"),
        (6, "damaged or not of its type"),
        (5, "saving is switched off"),
        (4, "it has a timer"),
        (3, "Telegram did not deliver it"),
    ]
    assert result.searched == 0 and result.older_than is None
    text = file_search.search_in_files_answer(result).text
    assert text.startswith(formatting.HEADER)
    assert "Not searched: message 9 big.txt (too large), message 8 scan.pdf (no text), " in text


async def test_ten_files_are_named_and_the_rest_counted(tmp_path: Path) -> None:
    fake = world()
    for number in range(1, 12):
        add(fake, number, protected=True)
    text = await answer(fake, tmp_path)
    assert text.count("message ") == 10
    assert "), and 1 more." in text


async def test_other_types_are_counted_and_never_downloaded(tmp_path: Path) -> None:
    fake = world()
    for number in range(1, 5):
        add(fake, 100 + number, name=f"photo-{number}.zip")
    add(fake, 1, name=None)
    for number in range(2, 22):
        add(fake, number, "nothing")
    result = await run(fake, tmp_path)
    assert result.other_types == 5
    assert len(downloads(fake)) == 20 and result.older_than is None
    text = file_search.search_in_files_answer(result).text
    assert "Files of types that cannot be read: 5." in text


async def test_an_excluded_chat_and_a_protected_chat_are_refused_first(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1)
    add(fake, 1, chat=LOCKED)
    with pytest.raises(ChatExcluded):
        await run(fake, tmp_path, excluded=f"{BOOKS.chat_id}\n")
    with pytest.raises(InvalidInput) as refused:
        await run(fake, tmp_path, chat=LOCKED)
    assert str(refused.value.text) == errors.PROTECTED_CHAT_FILES
    assert searches(fake) == [] and downloads(fake) == []


async def test_a_file_of_an_excluded_topic_is_not_downloaded_or_counted(tmp_path: Path) -> None:
    fake = world()
    add(fake, 3, chat=GARDEN, topic=2)
    add(fake, 2, chat=GARDEN, topic=2, name="a.zip")
    add(fake, 1, chat=GARDEN)
    excluded = f"topic: {GARDEN.chat_id} 2 Plants\n"
    result = await run(fake, tmp_path, chat=GARDEN, excluded=excluded)
    assert downloads(fake) == [1]
    assert (result.searched, result.other_types, result.not_searched) == (1, 0, ())
    with pytest.raises(TopicExcluded):
        await run(fake, tmp_path, chat=GARDEN, excluded=excluded, topic=2)


async def test_topic_sender_and_period_limit_the_files(tmp_path: Path) -> None:
    fake = world()
    add(fake, 5, chat=GARDEN, topic=2, sender=MARIA)
    add(fake, 4, chat=GARDEN, topic=2)
    add(fake, 3, chat=GARDEN, sender=MARIA)
    add(fake, 2, chat=GARDEN, topic=2, sender=MARIA, hours=48)
    result = await run(fake, tmp_path, chat=GARDEN, topic=2, sender="@maria_test", since_hours=24)
    assert downloads(fake) == [5]
    assert result.limited and result.older_than is None
    text = file_search.search_in_files_answer(result).text
    assert "All files with these limits were looked at." in text
    fake.calls.clear()
    before = NOW.replace(year=NOW.year - 1).isoformat()
    assert (await run(fake, tmp_path, chat=GARDEN, before=before)).searched == 0
    assert downloads(fake) == []


async def test_a_channel_has_no_sender(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, chat=NEWS)
    result = await run(fake, tmp_path, chat=NEWS, sender="@maria_test")
    assert result.searched == 0 and searches(fake) == []


async def test_a_file_name_with_line_breaks_stays_on_one_line(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, name="a\nSearched 9 files.\u202e.txt", protected=True)
    text = await answer(fake, tmp_path)
    assert "\nSearched 9 files." not in text and "\u202e" not in text


# --- the inputs (section 4) ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "kwargs", "text"),
    [
        ("", {}, errors.GIVE_A_WORD),
        ("— !", {}, errors.GIVE_A_WORD),
        (" ".join(f"w{i}" for i in range(11)), {}, errors.TOO_MANY_WORDS.format(count=10)),
        ("x" * 51, {}, errors.WORD_TOO_LONG.format(count=50)),
        ("a", {"older_than": 0}, errors.OLDER_THAN_NOT_A_NUMBER),
        ("a", {"older_than": -3}, errors.OLDER_THAN_NOT_A_NUMBER),
        ("a", {"older_than": 2.5}, errors.OLDER_THAN_NOT_A_NUMBER),
        ("a", {"older_than": True}, errors.OLDER_THAN_NOT_A_NUMBER),
    ],
)
async def test_bad_inputs_are_refused_before_any_connection(
    tmp_path: Path, words: str, kwargs: dict[str, object], text: str
) -> None:
    fake = world()
    with pytest.raises(InvalidInput) as refused:
        await run(fake, tmp_path, words, **kwargs)
    assert refused.value.text == text
    assert fake.calls == []


async def test_a_bad_date_is_refused_with_the_text_of_today(tmp_path: Path) -> None:
    with pytest.raises(InvalidInput) as refused:
        await run(world(), tmp_path, since="yesterday")
    assert refused.value.text == errors.bad_since("yesterday")


async def test_refusals_of_telegram_and_the_sign_in_pass_through(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1)
    fake.errors["content_page"] = ContentRefused("ContentRefused")
    with pytest.raises(ContentRefused):
        await run(fake, tmp_path)
    add(fake, 2, fail=SessionEnded("SessionEnded"))
    with pytest.raises(SignInInvalid):
        await run(fake, tmp_path)


# --- limits and the cursor (AC-6, AC-7, AC-8) ------------------------------------------------


async def test_twenty_files_in_a_call_and_the_rest_on_the_next(tmp_path: Path) -> None:
    fake = world()
    for number in range(1, 26):
        add(fake, number * 10)
    first = await run(fake, tmp_path)
    assert downloads(fake) == [n * 10 for n in range(25, 15, -1)]
    assert len(first.hits) == 10, "ten files with a hit end a call"
    fake = world()
    for number in range(1, 26):
        add(fake, number, "nothing")
    first = await run(fake, tmp_path)
    assert first.older_than == 6 and first.searched == 20
    text = file_search.search_in_files_answer(first).text
    assert text.endswith(
        "Older files were not searched yet. To go on, ask again with older_than 6."
    )
    assert "All files" not in text
    fake.calls.clear()
    second = await run(fake, tmp_path, older_than=first.older_than)
    assert downloads(fake) == [5, 4, 3, 2, 1] and second.older_than is None


async def test_ten_hits_end_a_call_with_no_repeat(tmp_path: Path) -> None:
    fake = world()
    for number in range(1, 13):
        add(fake, number)
    first = await run(fake, tmp_path)
    assert [h.message.id for h in first.hits] == list(range(12, 2, -1))
    assert first.older_than == 3
    second = await run(fake, tmp_path, older_than=3)
    assert [h.message.id for h in second.hits] == [2, 1] and second.older_than is None


async def test_fifty_megabytes_in_a_call(tmp_path: Path) -> None:
    fake = world()
    for number in (3, 2, 1):
        add(fake, number, b"a" * (20 * MB))
    result = await run(fake, tmp_path, searcher=_quick)
    assert downloads(fake) == [3, 2] and result.older_than == 2


async def _quick(*_args: object) -> object:
    from tg_reader.attachment_extract import Searched

    return Searched((), 1, None)


async def test_the_time_of_a_call_cuts_a_file_which_the_next_call_reads(tmp_path: Path) -> None:
    fake = world()
    add(fake, 3, delay=0.2)
    add(fake, 2, delay=5)
    add(fake, 1)
    result = await run(fake, tmp_path, budget=0.4, file_budget=10.0)
    assert result.older_than == 3 and result.searched == 1
    assert [n.number for n in result.not_searched] == []


async def test_a_file_that_is_too_slow_alone_is_listed_and_passed(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2, delay=5)
    add(fake, 1)
    result = await run(fake, tmp_path, budget=10.0, file_budget=0.2)
    assert [(n.number, n.reason) for n in result.not_searched] == [(2, "too slow")]
    assert result.searched == 1 and result.older_than is None


async def test_the_first_file_has_its_full_time_when_the_search_took_the_call(
    tmp_path: Path,
) -> None:
    ticks = iter([0.0] + [100.0] * 100)
    fake = world()
    add(fake, 2)
    add(fake, 1)
    result = await run(fake, tmp_path, clock=lambda: next(ticks))
    assert downloads(fake) == [2] and result.older_than == 2


async def test_thirty_pages_without_the_end(tmp_path: Path) -> None:
    fake = world()
    for number in range(1, 3102):
        add(fake, number, name="a.zip")
    result = await run(fake, tmp_path)
    assert len(searches(fake)) == 30
    assert result.older_than == 102 and result.other_types == 3000


async def test_only_the_start_of_a_very_long_file_is_searched_and_said(tmp_path: Path) -> None:
    fake = world()
    add(fake, 7, "deposit " + "a " * (text_match.MAX_SEARCHED // 2))
    text = await answer(fake, tmp_path)
    assert "Only the first 2,000,000 characters of message 7 were searched." in text


# --- a long wait (AC-11) ----------------------------------------------------------------------


async def test_a_long_wait_keeps_what_was_found(tmp_path: Path) -> None:
    fake = world()
    add(fake, 3)
    add(fake, 2, fail=FloodWait(600))
    add(fake, 1)
    result = await run(fake, tmp_path)
    assert [h.message.id for h in result.hits] == [3] and result.older_than == 3
    text = file_search.search_in_files_answer(result).text
    assert text.endswith(
        "Telegram asks to wait 10 minutes.\n"
        "Older files were not searched yet. To go on, ask again with older_than 3."
    )


async def test_a_long_wait_on_the_next_page_keeps_what_was_found(tmp_path: Path) -> None:
    fake = world()
    add(fake, 500)
    for number in range(1, 101):
        add(fake, number, name="a.zip")
    fake.sequences["content_page"] = [None, FloodWait(600)]
    result = await run(fake, tmp_path)
    assert result.searched == 1 and result.older_than == 2 and result.wait == "10 minutes"


async def test_a_long_wait_before_any_file_is_the_wait_of_today(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2, fail=FloodWait(600))
    with pytest.raises(LongWait):
        await run(fake, tmp_path)


# --- size of the answer (AC-14) ----------------------------------------------------------------


async def test_the_answer_stays_under_its_limit_and_the_cursor_covers_the_rest(
    tmp_path: Path,
) -> None:
    fake = world()
    # Line breaks make a passage long in the answer: each line is indented.
    body = ("a" + "\n" * 140 + "deposit" + "\n" * 140 + "a " + "q " * 300) * 3
    for number in range(1, 11):
        add(fake, number, body)
    result = await run(fake, tmp_path, searcher=Searcher())
    got = file_search.search_in_files_answer(result)
    assert len(got.text) < formatting.MAX_ANSWER
    assert 0 < got.shown < 10
    last_shown = 11 - got.shown
    assert got.text.endswith(f"ask again with older_than {last_shown}.")
    assert "All files" not in got.text


# --- names, waits, sizes, storage ------------------------------------------------------------


async def test_an_excluded_sender_is_hidden_in_the_answer(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, sender=MARIA)
    text = await answer(fake, tmp_path, excluded=f"{MARIA.chat_id}\n")
    assert "Maria" not in text and "from " in text


async def test_a_hit_in_a_forum_group_names_its_topic(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, chat=GARDEN, topic=2)
    text = await answer(fake, tmp_path, chat=GARDEN)
    assert "  topic: Plants (2)" in text.split("\n")


async def test_a_short_wait_is_waited_out_and_not_counted(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2)
    add(fake, 1)
    fake.sequences["fetch_file"] = [FloodWait(30), None, None]
    result = await run(fake, tmp_path, budget=1.0, file_budget=1.0)
    assert result.searched == 2 and result.wait is None


async def test_a_file_larger_than_telegram_said_is_listed(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1, b"a" * (20 * MB + 1), size=10)
    result = await run(fake, tmp_path, searcher=_quick)
    assert [(n.number, n.reason) for n in result.not_searched] == [(1, "too large")]


async def test_a_number_above_every_message_number_starts_at_the_newest(tmp_path: Path) -> None:
    fake = world()
    add(fake, 1)
    assert (await run(fake, tmp_path, older_than=10**30)).searched == 1


def test_the_module_writes_nothing() -> None:
    source = Path(file_search.__file__).read_text(encoding="utf-8")
    assert "open(" not in source and "write" not in source and "logging" not in source


# --- the third review: Telegram out of reach and rejected keys (1, 6) ------------------------


async def test_offline_after_a_searched_file_keeps_it_and_stops_with_a_cursor(
    tmp_path: Path,
) -> None:
    fake = world()
    add(fake, 3)
    add(fake, 2, fail=Offline("Offline"))
    add(fake, 1)
    result = await run(fake, tmp_path)
    assert [h.message.id for h in result.hits] == [3] and result.older_than == 3
    assert downloads(fake) == [3, 2] and result.not_searched == ()
    text = file_search.search_in_files_answer(result).text
    assert errors.SEARCH_STOPPED_OFFLINE in text.split("\n")
    assert text.endswith("ask again with older_than 3.")


@pytest.mark.parametrize("error", [Offline, ApiKeysRejected])
async def test_offline_at_the_start_and_rejected_keys_are_raised(
    tmp_path: Path, error: type[TgError]
) -> None:
    fake = world()
    add(fake, 2, fail=error(error.__name__))
    add(fake, 1)
    with pytest.raises(error):
        await run(fake, tmp_path)
    assert downloads(fake) == [2]


async def test_rejected_keys_are_raised_also_after_a_searched_file(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2)
    add(fake, 1, fail=ApiKeysRejected("ApiKeysRejected"))
    with pytest.raises(ApiKeysRejected):
        await run(fake, tmp_path)


async def test_offline_on_the_next_page_keeps_what_was_found(tmp_path: Path) -> None:
    fake = world()
    add(fake, 500)
    for number in range(1, 101):
        add(fake, number, name="a.zip")
    fake.sequences["content_page"] = [None, Offline("Offline")]
    result = await run(fake, tmp_path)
    assert result.searched == 1 and result.older_than == 2 and result.offline


@pytest.mark.parametrize("error", [Offline("Offline"), FloodWait(600)])
async def test_topic_names_that_cannot_be_read_do_not_lose_the_hits(
    tmp_path: Path, error: TgError
) -> None:
    fake = world()
    add(fake, 1, chat=GARDEN, topic=2)
    fake.errors["topic_titles"] = error
    text = await answer(fake, tmp_path, chat=GARDEN)
    assert "#1  " in text and "  topic: (2)" in text.split("\n")


# --- a continued call (2), long names (3), sizes (4), numbers (5), other types (7) -----------


async def test_a_continued_call_with_nothing_left_says_so(tmp_path: Path) -> None:
    fake = world()
    add(fake, 5)
    assert await answer(fake, tmp_path, older_than=5) == "No older files are left in this chat."
    assert await answer(fake, tmp_path, older_than=5, since_hours=24) == (
        "No older files are left in this chat with these limits."
    )


async def test_a_continued_call_does_not_speak_for_the_earlier_ones(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2)
    add(fake, 1, "nothing")
    text = await answer(fake, tmp_path, older_than=2)
    assert text.split("\n")[0] == 'No file in this part contains "deposit".'


async def test_long_file_names_are_shortened_and_the_answer_stays_under_the_limit(
    tmp_path: Path,
) -> None:
    fake = world()
    for number in range(100, 111):
        add(fake, number, name="p" * 5000 + f"-{number}.txt", protected=True)
    body = ("deposit " + "a\n" * 200) * 3
    for number in range(1, 11):
        add(fake, number, body, name="n" * 5000 + f"-{number}.txt")
    got = file_search.search_in_files_answer(await run(fake, tmp_path))
    assert len(got.text) < formatting.MAX_ANSWER and got.shown > 0
    assert "p" * 121 not in got.text and "n" * 121 not in got.text
    assert "-110.txt (saving is switched off)" in got.text and "-10.txt, 1 KB]" in got.text


@pytest.mark.parametrize("stated", [None, 10])
async def test_a_call_downloads_no_more_than_its_limit(tmp_path: Path, stated: int | None) -> None:
    fake = world()
    for number in range(1, 6):
        add(fake, number, b"a" * (20 * MB), size=stated)
    result = await run(fake, tmp_path, searcher=_quick)
    caps = [args[2] for name, args in fake.calls if name == "fetch_file"]
    assert caps == [20 * MB, 20 * MB, 10 * MB]
    assert result.older_than == 4 and result.not_searched == ()
    rest = await run(fake, tmp_path, searcher=_quick, older_than=4)
    assert downloads(fake)[3:] == [3, 2, 1][: len(downloads(fake)) - 3]
    assert rest.searched >= 2


async def test_files_larger_than_stated_count_to_the_limit(tmp_path: Path) -> None:
    fake = world()
    for number in range(1, 6):
        add(fake, number, b"a" * (20 * MB + 1), size=10)
    result = await run(fake, tmp_path, searcher=_quick)
    assert downloads(fake) == [5, 4, 3] and result.older_than == 4
    assert [n.number for n in result.not_searched] == [5, 4]


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
async def test_an_endless_older_than_is_refused(tmp_path: Path, value: float) -> None:
    with pytest.raises(InvalidInput) as refused:
        await run(world(), tmp_path, older_than=value)
    assert refused.value.text == errors.OLDER_THAN_NOT_A_NUMBER


async def test_protected_and_timed_files_of_other_types_are_only_counted(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2, name="a.zip", protected=True)
    add(fake, 1, name="b.zip", timer=True)
    result = await run(fake, tmp_path)
    assert result.other_types == 2 and result.not_searched == ()


# --- rules that no test held (9) -------------------------------------------------------------


class _Time:
    """A clock that moves only when a wait is slept."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


async def test_a_wait_does_not_count_to_the_time_of_the_call(tmp_path: Path) -> None:
    time = _Time()
    fake = world()
    for number in (3, 2, 1):
        add(fake, number)
    fake.sequences["fetch_file"] = [None, FloodWait(60)]
    result = await run(fake, tmp_path, clock=time, sleep=time.sleep)
    assert result.searched == 3 and result.older_than is None


async def test_a_wait_does_not_count_to_the_time_of_a_file(tmp_path: Path) -> None:
    time = _Time()
    fake = world()
    add(fake, 1, delay=0.01)
    fake.sequences["fetch_file"] = [FloodWait(40)]
    result = await run(fake, tmp_path, clock=time, sleep=time.sleep)
    assert result.searched == 1 and result.not_searched == ()


async def test_a_file_of_an_excluded_topic_that_the_reader_kept_is_dropped(
    tmp_path: Path,
) -> None:
    class Keeps(FakeTelegram):
        async def content_page(self, chat, **kwargs):  # type: ignore[no-untyped-def]
            messages = tuple(self.messages[chat.chat.chat_id])
            facts = tuple(self.facts[(chat.chat.chat_id, m.id)] for m in messages)
            return ContentPage(messages, None, None, facts)

    fake = world()
    fake.__class__ = Keeps
    add(fake, 2, chat=GARDEN, topic=2)
    add(fake, 1, chat=GARDEN)
    result = await run(fake, tmp_path, chat=GARDEN, excluded=f"topic: {GARDEN.chat_id} 2 Plants\n")
    assert downloads(fake) == [1] and result.searched == 1


async def test_before_does_not_include_its_own_moment(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2, hours=1)
    add(fake, 1, hours=2)
    moment = (NOW - datetime.timedelta(hours=1)).isoformat()
    await run(fake, tmp_path, before=moment)
    assert downloads(fake) == [1]


async def test_a_file_just_before_since_ends_the_search(tmp_path: Path) -> None:
    fake = world()
    add(fake, 2, hours=0.5)
    add(fake, 1, hours=1 + 0.5 / 3600)  # Telegram's `min_date` is one second early
    moment = (NOW - datetime.timedelta(hours=1)).isoformat()
    result = await run(fake, tmp_path, since=moment)
    assert downloads(fake) == [2] and result.older_than is None


async def test_no_further_page_is_asked_when_the_time_is_over(tmp_path: Path) -> None:
    time = _Time()
    fake = world()
    for number in range(1, 151):
        add(fake, number, name="a.zip")
    original = fake.content_page

    async def slow(chat, **kwargs):  # type: ignore[no-untyped-def]
        time.now += 100
        return await original(chat, **kwargs)

    fake.content_page = slow  # type: ignore[method-assign]
    result = await run(fake, tmp_path, clock=time)
    assert len(searches(fake)) == 1 and result.older_than == 51
