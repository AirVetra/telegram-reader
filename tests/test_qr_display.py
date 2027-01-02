"""Tests for the text QR code drawing.

The drawing is proved equal to the code of the URL by building the module matrix back from
the printed text.
"""

import re

import pytest
import qrcode
from qrcode.constants import ERROR_CORRECT_L

from tg_reader.qr_display import render

URL = "tg://login?token=SYNTHETIC-TOKEN-0123456789"
# A made-up link of the length of a real sign-in link (32 bytes of token in base64).
LONG_URL = "tg://login?token=" + "syntheticA" * 4 + "abc"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_CELL = re.compile(r"\x1b\[38;5;(16|231);48;5;(16|231)m▀")
_INK = {" ": (False, False), "▀": (True, False), "▄": (False, True), "█": (True, True)}


def _matrix(url: str) -> list[list[bool]]:
    qr = qrcode.QRCode(border=2, error_correction=ERROR_CORRECT_L)
    qr.add_data(url)
    qr.make(fit=True)
    return qr.get_matrix()


def _from_colours(text: str) -> list[list[bool]]:
    """Dark modules read from the two colours of each cell; nothing else may be in a line."""
    rows: list[list[bool]] = []
    for line in text.split("\n"):
        assert line.endswith("\x1b[0m")
        cells = _CELL.findall(line)
        assert _CELL.sub("", line) == "\x1b[0m"
        rows.append([top == "16" for top, _ in cells])
        rows.append([bottom == "16" for _, bottom in cells])
    return rows


def _from_ink(text: str) -> list[list[bool]]:
    """Without colour the light modules are printed and the dark ones are the background."""
    rows: list[list[bool]] = []
    for line in text.split("\n"):
        pairs = [_INK[ch] for ch in line]
        rows.append([not top for top, _ in pairs])
        rows.append([not bottom for _, bottom in pairs])
    return rows


@pytest.mark.parametrize("url", [URL, LONG_URL])
def test_the_coloured_drawing_is_the_code_of_the_url(url: str) -> None:
    expected = _matrix(url)
    got = _from_colours(render(url))
    assert got[: len(expected)] == expected
    assert not any(any(row) for row in got[len(expected) :])  # only a light padding row


@pytest.mark.parametrize("url", [URL, LONG_URL])
def test_the_drawing_without_colour_is_the_code_of_the_url(url: str) -> None:
    out = render(url, colour=False)
    assert "\x1b" not in out
    expected = _matrix(url)
    got = _from_ink(out)
    assert got[: len(expected)] == expected


@pytest.mark.parametrize("colour", [True, False])
def test_a_sign_in_link_fits_a_small_web_console(colour: bool) -> None:
    lines = _ANSI.sub("", render(LONG_URL, colour=colour)).split("\n")
    assert len(lines) == 19
    assert {len(line) for line in lines} == {37}


def test_has_a_light_quiet_zone() -> None:
    got = _from_colours(render(URL))
    assert not any(got[0]) and not any(got[1])
    assert all(not any(row[:2]) and not any(row[-2:]) for row in got)


def test_output_is_deterministic_and_differs_by_url() -> None:
    assert render(URL) == render(URL)
    assert render(URL) != render(URL + "x")


@pytest.mark.parametrize("colour", [True, False])
def test_output_does_not_contain_the_url(colour: bool) -> None:
    out = render(URL, colour=colour)
    assert URL not in out
    assert "SYNTHETIC-TOKEN" not in out
