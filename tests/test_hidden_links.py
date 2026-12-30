"""Spec 040 B1 and B2: which links are hidden, and what an address may show.

@spec: 040-rich-posts-and-hidden-links
@regression
"""

import pytest

from tg_reader.links import is_visible, mask


@pytest.mark.parametrize(
    ("words", "address"),
    [
        ("https://example.org/a", "https://example.org/a"),
        ("example.org", "https://example.org/"),
        ("Example.ORG", "http://example.org"),
        ("a@example.org", "mailto:a@example.org"),
        ("+10000000000", "tel:+10000000000"),
    ],
)
def test_words_that_are_the_address(words: str, address: str) -> None:
    assert is_visible(words, address)


@pytest.mark.parametrize(
    ("words", "address"),
    [("here", "https://example.org"), ("good.example", "https://bad.example")],
)
def test_words_that_are_not_the_address(words: str, address: str) -> None:
    assert not is_visible(words, address)


JWT = "eyJhbGciOiJub25lIn0.eyJzdWIiOiIxIn0.c2ln"


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        (
            "https://u:pw@example.org/a?v=1&access_token=abc#key=def",
            "https://…@example.org/a?v=1&access_token=…#key=…",
        ),
        ("u:pw@example.org/a", "…@example.org/a"),
        ("https://example.org/a?API_KEY=1&Pwd=2", "https://example.org/a?API_KEY=…&Pwd=…"),
        ("https://example.org/a?to%6Ben=1", "https://example.org/a?to%6Ben=…"),
        ("https://example.org/a?to%256Ben=1", "https://example.org/a?to%256Ben=…"),
        ("https://example.org/a?access_token%3Dabc", "https://example.org/a?…"),
        (
            "https://example.org/a?next=https%3A%2F%2Fb.org%2F%3Ftoken%3D1",
            "https://example.org/a?next=…",
        ),
        ("https://example.org/a;jsessionid=abc", "https://example.org/a;jsessionid=…"),
        ("https://example.org/#/reset?code=1", "https://example.org/#/reset?code=…"),
        (f"https://example.org/x/{JWT}", "https://example.org/x/…"),
        (f"https://example.org/?id={JWT}", "https://example.org/?id=…"),
        ("https://api.example.org/bot123:AbC-d_e/getMe", "https://api.example.org/bot…/getMe"),
        ("https://api.example.org/bot123%3AAbC/getMe", "https://api.example.org/bot…/getMe"),
        (f"https://{JWT}.example.org/a", "https://….example.org/a"),
        ("https://%65yJhbGciOiJub25lIn0.eyJzdWIiOiIxIn0.c2ln.example.org/a", "https://…/a"),
        ("tg://addlist?slug=AbCdEf", "tg://addlist?slug=…"),
        ("tg:addlist?slug=AbCdEf", "tg:addlist?slug=…"),
        ("https://t.me/+AbCdEf", "https://t.me/+…"),
        ("https://t.me/%2BAbCdEf", "https://t.me/+…"),
        ("https://T.ME/joinchat/AbCdEf", "https://T.ME/joinchat/…"),
        ("t.me/addlist/AbCdEf", "t.me/addlist/…"),
        ("tg://join?invite=AbCdEf", "tg://join?invite=…"),
        ("https://t.me/login/12345", "https://t.me/login/…"),
        ("https://t.me/giftcode/AbCdEf", "https://t.me/giftcode/…"),
        (
            "https://t.me/confirmphone?phone=1&hash=abcdef",
            "https://t.me/confirmphone?phone=1&hash=…",
        ),
        ("tg://confirmphone?phone=1&hash=abcdef", "tg://confirmphone?phone=1&hash=…"),
        ("tg://giftcode?slug=AbCdEf", "tg://giftcode?slug=…"),
        ("https://example.org/a?hash=abcdef", "https://example.org/a?hash=abcdef"),
        ("mailto:a@example.org?key=1", "mailto:a@example.org?key=…"),
        ("https://example.org/a?v=1&list=2", "https://example.org/a?v=1&list=2"),
        ("https://example.org/a b\n\u202ec", "https://example.org/a%20b%20c"),
        ("https://example.org/a?to\u200bken=1", "https://example.org/a?token=…"),
    ],
)
def test_ac_30_31_what_an_address_shows(address: str, shown: str) -> None:
    assert mask(address) == shown


# --- A label before an @name or an address is no user name and password -------------------


@pytest.mark.parametrize(
    "address",
    [
        "word:@name",
        "Слово:@name_test",
        "mail:anna@example.org",
        "Email:anna.test@example.org",
        "e-mail:anna@example.org.",
        "xmpp:anna@example.org",
        "sip:anna@example.org",
    ],
)
def test_a_label_before_a_name_is_not_masked(address: str) -> None:
    assert mask(address) == address


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        ("anna:secretword@example.org", "…@example.org"),
        ("anna:pw123@example.org", "…@example.org"),
        ("anna:@example.org", "…@example.org"),
        ("ghp16abc:@name", "…@name"),
        ("word:@example.org", "…@example.org"),
        ("word:@name:443", "…@name:443"),
        ("mail:pw123@example.org", "…@example.org"),
        ("mail:pa$word@example.org", "…@example.org"),
        ("mail:pa%24word@example.org", "…@example.org"),
        ("mail:anna:secretword@example.org", "…@example.org"),
        ("sip:anna:secretword@example.org", "…@example.org"),
        ("mail:anna@secretword@example.org", "…@example.org"),
        ("jabber:qwerty@db.example.org:5432/prod", "…@db.example.org:5432/prod"),
        ("mail:hunter@example.org:25", "…@example.org:25"),
        ("sip:hunter@example.org/", "…@example.org/"),
        ("xmpp:hunter@example.org?a=1", "…@example.org?a=1"),
        ("mail:hunter@example.org#x", "…@example.org#x"),
        ("mail:hunter@example.org%3A5432", "…@example.org%3A5432"),
        ("mail:hunter@example.org%2Fprod", "…@example.org%2Fprod"),
        ("word:@name/prod", "…@name/prod"),
        ("xmpp:word@eyJa.b.c", "…@…"),
        ("https://word:@name", "https://…@name"),
        ("https://mail:anna@example.org", "https://…@example.org"),
        ("ftp://sip:anna@example.org", "ftp://…@example.org"),
    ],
)
def test_a_user_name_and_password_stay_masked(address: str, shown: str) -> None:
    assert mask(address) == shown
