"""Draw a URL as a QR code made of text characters.

The URL is a short-lived login credential: this module never logs or prints it.
It only returns the drawing; the caller prints it.
"""

import re

import qrcode
from qrcode.constants import ERROR_CORRECT_L

# Small, for a web console of 21 lines: the lowest error correction (the code is read from a
# screen, not from paper) and a light border of 2 modules instead of the 4 of the standard.
_BORDER = 2
# One cell is two modules, one above the other: the upper half block takes the text colour and
# the rest of the cell the background colour. Both are always set, so the theme of the terminal
# changes nothing. 16 and 231 are black and white of the 256 colours, which themes leave alone.
_BLACK, _WHITE = 16, 231
_END = "\x1b[0m"
# Without colour the light modules are printed. Index: top light (1) and bottom light (2).
_GLYPHS = (" ", "▀", "▄", "█")
_ESCAPE = re.compile("\x1b\\[[0-9;]*m")


def render(url: str, *, colour: bool = True) -> str:
    """Return the QR code for `url` as lines of half-block characters.

    With `colour`, each cell states its two colours. Without it the text holds no escape code
    and the light modules are printed, which gives a code that is not inverted on a dark screen.
    """
    qr = qrcode.QRCode(border=_BORDER, error_correction=ERROR_CORRECT_L)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    if len(matrix) % 2:
        matrix.append([False] * len(matrix[0]))  # pad a light row so rows pair up
    lines = []
    for top, bottom in zip(matrix[::2], matrix[1::2], strict=True):
        pairs = zip(top, bottom, strict=True)
        if colour:
            cells = "".join(
                f"\x1b[38;5;{_BLACK if t else _WHITE};48;5;{_BLACK if b else _WHITE}m▀"
                for t, b in pairs
            )
            lines.append(cells + _END)
        else:
            lines.append("".join(_GLYPHS[(not t) + 2 * (not b)] for t, b in pairs))
    return "\n".join(lines)


def size_of(drawing: str) -> tuple[int, int]:
    """The columns and lines that a drawing of `render` takes on the screen."""
    lines = drawing.split("\n")
    return len(_ESCAPE.sub("", lines[0])), len(lines)
