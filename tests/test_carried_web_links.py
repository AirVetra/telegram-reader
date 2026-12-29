"""Spec 069, section 7: rare forms of web app links that are carried in another address
do not show the number of an excluded person. Synthetic numbers only."""

import pytest
from test_privacy_gaps_links import HIDDEN_LINE, PERSON, _read, _world

from tg_reader.links import loose_reading

FORMS = [
    f"https://example.com/?text=web.telegram.org/k/?a=1#{PERSON}",
    f"https://example.com/?text=web.telegram.org/k/index.html#{PERSON}",
    f"https://example.com/?text=webk.telegram.org/#{PERSON}",
    f"https://example.com/?text=web.telegram.org/k/#/im?p=u{PERSON}",
    f"https://example.com/see%20web.telegram.org/k/%23/im%3Fp=u{PERSON}",
    f"https://example.com/?text=web.telegram.org/k/?userid={PERSON}",
    f"https://example.com/?text=web.telegram.org/k/?id=+{PERSON}",
    f"tg://passport?bot_id=+{PERSON}",
]


@pytest.mark.parametrize("address", FORMS)
async def test_the_number_of_an_excluded_person_is_hidden(address: str) -> None:
    answer = await _read(_world(address, lines=f"{PERSON} excluded person\n"))

    assert HIDDEN_LINE in answer.split("\n")
    assert str(PERSON) not in answer


@pytest.mark.parametrize(
    "address",
    [
        f"https://example.com/web.telegram.org.html?page=1&section={PERSON}",
        f"https://example.com/?userid={PERSON}",  # no sign of Telegram
    ],
)
def test_a_number_of_another_site_is_not_read_as_a_person(address: str) -> None:
    assert PERSON not in loose_reading(address)[1]
