"""Pages of a PDF as JPEG pictures (spec 066, technical spec 2.1 and 2.2).

Imported only in the reader process of `attachment_child`: PDFium is native code that reads a
file from a stranger, and the server itself never loads it or `pillow`. Only the pages are drawn:
no link, attached file or script of the PDF is asked for, and no form action is run. Stamps,
signature appearances, typed notes and filled form fields are drawn, because a person who opens
the file sees them.
"""

import base64
import contextlib
import io
import math
from collections.abc import Callable

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from tg_reader import attachment_extract, pictures

# Longer side and JPEG quality, tried in this order until a page fits its share.
STEPS = ((pictures.MAX_PHOTO_SIDE, 80), (pictures.MAX_PHOTO_SIDE, 60), (1200, 60), (1000, 60))
_LOCKED = (pdfium_c.FPDF_ERR_PASSWORD, pdfium_c.FPDF_ERR_SECURITY)

type Emit = Callable[[dict[str, object]], None]


def _open(data: bytes) -> pdfium.PdfDocument:
    """The document, with the empty password only (as `read_pdf`); nothing is guessed."""
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if exc.err_code in _LOCKED:
            raise attachment_extract.PasswordProtected from exc
        raise attachment_extract.Damaged from exc
    with contextlib.suppress(pdfium.PdfiumError):  # without it, filled fields are not drawn
        document.init_forms()
    return document


def _jpegs(page: pdfium.PdfPage) -> Callable[[int, int], bytes]:
    """The page as JPEG for a longer side and a quality. The scale comes from the page size
    before drawing, so no page size can ask for a large bitmap."""
    width, height = page.get_size()  # CropBox and rotation included
    if width <= 0 or height <= 0:  # a CropBox with nothing of the page: the whole page
        # In memory only. PDFium cuts this box to the MediaBox, also to an inherited one, which
        # `get_mediabox` does not see.
        page.set_cropbox(-1e7, -1e7, 1e7, 1e7)
        width, height = page.get_size()
    if not (math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0):
        raise ValueError("page size")
    drawn: dict[int, object] = {}

    def jpeg(side: int, quality: int) -> bytes:
        image = drawn.get(side)
        if image is None:
            drawn.clear()  # one bitmap at a time
            # A little under the side: the bitmap size is rounded up.
            scale = (side - 0.01) / max(width, height)
            bitmap = page.render(scale=scale, may_draw_forms=True, draw_annots=True)
            image = drawn[side] = bitmap.to_pil().convert("RGB")
        out = io.BytesIO()
        image.save(out, "JPEG", quality=quality)  # type: ignore[attr-defined]
        return out.getvalue()

    return jpeg


def _page(document: pdfium.PdfDocument, number: int, share: int) -> dict[str, object]:
    """The answer line of one page in at most `share` bytes."""
    try:
        jpeg = _jpegs(document[number - 1])
        made: dict[tuple[int, int], bytes] = {}
        for side, quality in STEPS:
            data = made[side, quality] = jpeg(side, quality)
            if len(data) <= share:
                # A smaller page: "shared" when the full size would fit an answer of its own,
                # "large" when it would not.
                reduced = None
                if side < pictures.MAX_PHOTO_SIDE:
                    full = len(made[pictures.MAX_PHOTO_SIDE, 60])
                    reduced = "shared" if full <= pictures.MAX_ALL_BYTES else "large"
                return {
                    "page": number,
                    "result": "shown",
                    "jpeg": base64.b64encode(data).decode("ascii"),
                    "reduced": reduced,
                }
        smallest = min(len(data) for data in made.values())
        result = "shared" if smallest <= pictures.MAX_ALL_BYTES else "too_large"
    except MemoryError:
        result = "too_large"
    except Exception:  # noqa: BLE001 - any failure of a foreign page is that page's
        result = "not_drawn"
    return {"page": number, "result": result}


def draw(data: bytes, budget: int, numbers: tuple[int, ...], emit: Emit) -> None:
    """One line with the number of pages, then one line per asked page, each as soon as it is
    done. The pages share `budget`: what one does not use goes to the next."""
    document = _open(data)
    total = len(document)
    emit({"ok": True, "total": total})
    left = budget
    waiting = sum(1 for number in numbers if number <= total)
    for number in numbers:
        if number > total:
            emit({"page": number, "result": "after_end"})
            continue
        answer = _page(document, number, pictures.share(left, waiting))
        waiting -= 1
        if "jpeg" in answer:
            left -= len(base64.b64decode(str(answer["jpeg"])))
        emit(answer)
