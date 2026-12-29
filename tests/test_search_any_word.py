"""Spec 072: find any of several words in files and in voice messages. Synthetic names only.

@spec: 072-any-of-the-words
"""

import sys
from pathlib import Path

import file_search_world as files
import pytest
import voice_search_world as voices
from attachment_files import docx, para, row, text_cell, worksheet, xlsx
from default_access_world import lists

from tg_reader import (
    attachment_child,
    attachment_extract,
    attachments,
    file_search,
    text_match,
)
from tg_reader.server import build_server
from tg_reader.text_match import parse_words

README = Path(__file__).parents[1] / "README.md"
WORDS = "lease rental tenancy"


def searcher() -> files.Searcher:
    return files.Searcher(any_word=True)


def test_find_any_returns_the_present_words_and_their_passages() -> None:
    text = "The Tenancy starts. " + "z " * 400 + "A lease ends."
    found, passages = text_match.find_any(text, parse_words(WORDS))
    assert found == ("lease", "tenancy")
    assert len(passages) == 2
    assert all("Tenancy" in p.text or "lease" in p.text for p in passages)
    assert text_match.find_any("nothing here", parse_words(WORDS)) == ((), ())
    assert text_match.find(text, parse_words(WORDS)) == ()
    # The same rules of matching: the start of a word only, and not in the reader's marks.
    assert text_match.find_any("release", ("lease",)) == ((), ())
    assert text_match.find_any("lease", ("lease",), ((0, 5),)) == ((), ())


async def test_files_with_any_word_are_hits_that_name_the_words(tmp_path: Path) -> None:
    fake = files.world()
    files.add(fake, 3, "nothing here")
    files.add(fake, 2, "A rental and a lease.")
    files.add(fake, 1, "Tenancy only.")
    text = await files.answer(fake, tmp_path, words=WORDS, any_word=True, searcher=searcher())
    assert "#3 " not in text
    lines = text.split("\n")
    assert lines[2] == "  words found: lease, rental"
    assert lines[3] == "  at character 1:"
    assert "  words found: tenancy" in lines
    assert "Searched 3 files. All files of this chat were looked at." in text


async def test_voice_messages_with_any_word_are_hits_that_name_the_words(tmp_path: Path) -> None:
    fake, engine = voices.world()
    voices.say(fake, engine, 3, "hello")
    voices.say(fake, engine, 2, "the rental and the lease")
    voices.say(fake, engine, 1, "a tenancy")
    _, text = await voices.search(fake, engine, tmp_path, WORDS, any_word=True)
    assert "#3 " not in text
    assert "  words found: lease, rental\n  between " in text
    assert "  words found: tenancy\n" in text


async def test_no_hit_says_that_none_of_the_words_was_found(tmp_path: Path) -> None:
    fake = files.world()
    files.add(fake, 1, "other")
    text = await files.answer(fake, tmp_path, words=WORDS, any_word=True, searcher=searcher())
    assert text.split("\n")[0] == (
        'None of the words "lease", "rental", "tenancy" was found in any file searched so far.'
    )
    files.add(fake, 2, "other")
    later = await files.answer(
        fake, tmp_path, words=WORDS, any_word=True, older_than=2, searcher=searcher()
    )
    assert later.split("\n")[0].endswith("was found in any file in this part.")

    fake_voice, engine = voices.world()
    voices.say(fake_voice, engine, 1, "hello")
    _, said = await voices.search(fake_voice, engine, tmp_path, "lease rental", any_word=True)
    assert said.split("\n")[0] == (
        'None of the words "lease", "rental" was found in any voice message searched so far. '
        "Speech recognition makes mistakes, so this is not proof."
    )


async def test_without_any_word_every_word_is_still_needed(tmp_path: Path) -> None:
    fake = files.world()
    files.add(fake, 2, "a lease and a rental")
    files.add(fake, 1, "a lease")
    plain = await files.answer(fake, tmp_path, words="lease rental")
    assert await files.answer(fake, tmp_path, words="lease rental", any_word=False) == plain
    assert "#2 " in plain and "#1 " not in plain and "words found" not in plain
    none = await files.answer(fake, tmp_path, words=WORDS)
    assert none.split("\n")[0] == f'No file searched so far contains "{WORDS}".'

    fake_voice, engine = voices.world()
    voices.say(fake_voice, engine, 2, "a lease and a rental")
    voices.say(fake_voice, engine, 1, "a lease")
    _, said = await voices.search(fake_voice, engine, tmp_path, "lease rental", any_word=False)
    assert "#2 " in said and "#1 " not in said and "words found" not in said


async def test_the_next_part_goes_on_with_any_word(tmp_path: Path) -> None:
    fake = files.world()
    for number in range(1, 13):
        files.add(fake, number, "lease" if number % 2 else "rental")
    first = await files.run(fake, tmp_path, WORDS, any_word=True, searcher=searcher())
    assert len(first.hits) == file_search.MAX_HIT_FILES and first.older_than == 3
    rest = await files.run(fake, tmp_path, WORDS, any_word=True, older_than=3, searcher=searcher())
    assert [(h.message.id, h.words) for h in rest.hits] == [(2, ("rental",)), (1, ("lease",))]


async def test_kept_voice_text_serves_an_any_word_search(tmp_path: Path) -> None:
    fake, engine = voices.world()
    voices.say(fake, engine, 1, "a tenancy")
    server = voices.server_of(fake, engine, lists(tmp_path))
    await voices.call(server, "search_in_voice", chat=voices.ANNA.chat_id, words="lease")
    done = len(voices.fetches(fake))
    _, text = await voices.call(
        server, "search_in_voice", chat=voices.ANNA.chat_id, words=WORDS, any_word=True
    )
    assert "words found: tenancy" in text
    assert len(voices.fetches(fake)) == done == 1


async def test_the_tools_take_any_word(tmp_path: Path) -> None:
    """The real reading process, not the searcher of the tests."""
    fake = files.world()
    files.add(fake, 1, "Tenancy only.")

    async def no_sleep(_: float) -> None:
        return None

    server = build_server(lambda _creds: fake, no_sleep, lists(tmp_path))
    _, text = await voices.call(
        server, "search_in_files", chat=files.BOOKS.chat_id, words=WORDS, any_word=True
    )
    assert "words found: tenancy" in text
    tools = {t.name: t for t in await server.list_tools()}
    for name in ("search_in_files", "search_in_voice"):
        schema = tools[name].input_schema
        assert schema["properties"]["any_word"]["default"] is False
        assert "any_word" not in schema.get("required", [])


@pytest.mark.parametrize(
    "found",
    ['"x"', "[]", "[1]", "[-1]", "[true]", "[0, 0]", '["0"]'],
)
async def test_a_wrong_list_of_found_words_is_damaged(
    monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    line = f'{{"ok": true, "total": 1, "pages": null, "passages": [[1, "a"]], "found": {found}}}'
    monkeypatch.setattr(
        attachment_child, "_argv", lambda: [sys.executable, "-c", f"print({line!r})"]
    )
    with pytest.raises(attachment_extract.Damaged):
        await attachment_child.search_in_child("text", b"a", ("a",), 60, any_word=True)


def test_the_readme_describes_any_word() -> None:
    readme = " ".join(README.read_text(encoding="utf-8").split())
    assert readme.count("`any_word`") >= 3
    assert "words found: " in readme


# --- two spellings of one word -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "written", "found"),
    [
        ("Straße Strasse", "Die STRASSE ist lang", "Strasse"),
        ("Strasse Straße", "Die STRASSE ist lang", "Strasse"),
        ("Straße Strasse", "Die Straße ist lang", "Straße"),
        ("ﬁle file", "one file", "file"),
        ("file ﬁle", "one file", "file"),
        ("Strasse Straße", "Die Straße ist lang", "Straße"),
        ("file ﬁle", "one ﬁle", "ﬁle"),
    ],
)
async def test_any_word_keeps_two_spellings_in_both_searches(
    tmp_path: Path, words: str, written: str, found: str
) -> None:
    fake = files.world()
    files.add(fake, 1, written)
    # The real reading process: it parses the words again and answers with their positions.
    result = await files.run(fake, tmp_path, words, any_word=True, searcher=None)
    assert [hit.words for hit in result.hits] == [(found,)]

    fake_voice, engine = voices.world()
    voices.say(fake_voice, engine, 1, written)
    _, said = await voices.search(fake_voice, engine, tmp_path, words, any_word=True)
    assert f"words found: {found}\n" in said


def test_without_any_word_the_repeats_are_removed_as_before() -> None:
    assert parse_words("Straße Strasse ﬁle file") == ("Straße", "ﬁle")
    assert parse_words("Strasse Straße") == ("Strasse",)
    assert parse_words("Lease LEASE ёлка елка") == ("Lease", "ёлка")
    assert parse_words("Straße Strasse", any_word=False) == ("Straße",)


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("docx", docx(para("Die STRASSE ist lang"))),
        (
            "xlsx",
            xlsx([("S", "", worksheet(row(1, text_cell("A1", "Die STRASSE ist lang"))))]),
        ),
    ],
)
async def test_any_word_in_an_office_file_through_the_reading_process(
    kind: attachments.Kind, data: bytes
) -> None:
    words = parse_words("rental Straße Strasse", any_word=True)
    got = await attachment_child.search_in_child(kind, data, words, 60, any_word=True)
    assert [words[number] for number in got.found] == ["Strasse"]
    assert "STRASSE" in got.passages[0].text
