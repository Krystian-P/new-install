"""Wycinki projektu: obraz fragmentu strony wokół miejsca, o którym mowa.

Z pliku PDF powstaje PNG. Gdy pliku nie ma, jak przy danych przykładowych,
wycinek rysujemy z odczytanych elementów.
"""

import struct
import zlib
from dataclasses import dataclass
from html import escape
from tempfile import NamedTemporaryFile
from threading import Lock

import pypdfium2

from kosztorys.contracts import Area, Document, DrawingElement, Issue, Source
from kosztorys.repository import Repository
from kosztorys.storage import Storage

from .decyzje import bounds

MAX_PIXELS = 1200  # dłuższy bok obrazu
MAX_SCALE = 6
MARGIN, SMALLEST = 0.35, 140  # otoczenie miejsca i najmniejszy bok wycinka w punktach


@dataclass(frozen=True)
class Cutout:
    source: Source
    document: str  # nazwa dokumentu
    page: int
    url: str | None = None  # None, gdy nie ma czego pokazać
    ratio: float = 1.4
    frame: tuple[float, float, float, float] | None = None  # lewo, góra, szerokość, wysokość w %


def _around(area: Area) -> Area:
    """Miejsce z otoczeniem, o rozsądnych proporcjach."""
    x0, y0, x1, y1 = area
    width = max((x1 - x0) * (1 + 2 * MARGIN), SMALLEST)
    height = max((y1 - y0) * (1 + 2 * MARGIN), SMALLEST)
    width, height = max(width, height), max(height, width / 2)
    x, y = (x0 + x1) / 2, (y0 + y1) / 2
    return x - width / 2, y - height / 2, x + width / 2, y + height / 2


def _touches(element: DrawingElement, area: Area) -> bool:
    box = bounds(element)
    return box is not None and (
        box[0] < area[2] and box[2] > area[0] and box[1] < area[3] and box[3] > area[1]
    )


class Cutouts:
    """Wycinki dla spraw jednej inwestycji."""

    def __init__(self, data: Repository, investment_id: int, from_files: bool):
        self._investment = investment_id
        self._from_files = from_files
        self._documents = {d.id: d for d in data.all(Document, investment_id)}
        self._elements = {e.id: e for e in data.all(DrawingElement, investment_id)}

    def of(self, issue: Issue) -> list[Cutout]:
        found = [self._cutout(s) for s in issue.sources]
        return [c for c in found if c]

    def _cutout(self, source: Source) -> Cutout | None:
        document = self._documents.get(source.document_id)
        if document is None:
            return None
        element = self._elements.get(source.element_id)
        page = source.page or (element.page if element else 1)
        place = source.area or (element and bounds(element))
        blank = Cutout(source, document.name, page)
        url = f"/inwestycje/{self._investment}/sprawy/wycinek/{document.id}/{page}"
        drawn = [e for e in self._elements.values() if (e.document_id, e.page) == (document.id, page)]
        if not place:
            return Cutout(source, document.name, page, url) if self._from_files or drawn else blank
        region = _around(place)
        if not self._from_files and not any(_touches(e, region) for e in drawn):
            return blank
        width, height = region[2] - region[0], region[3] - region[1]
        return Cutout(
            source, document.name, page,
            url=f"{url}?obszar={','.join(f'{v:.2f}' for v in region)}",
            ratio=round(width / height, 4),
            frame=(
                round((place[0] - region[0]) / width * 100, 2), round((region[3] - place[3]) / height * 100, 2),
                round((place[2] - place[0]) / width * 100, 2), round((place[3] - place[1]) / height * 100, 2),
            ),
        )


def draw(elements: list[DrawingElement], area: Area | None) -> str | None:
    """SVG z elementów strony. Bez obszaru obejmuje wszystkie."""
    boxes = [(e, box) for e in elements if not e.rejected and (box := bounds(e))]
    if not boxes:
        return None
    if area is None:
        x0, y0, x1, y1 = (f(b[n] for _, b in boxes) for n, f in enumerate((min, min, max, max)))
        area = x0 - 20, y0 - 20, x1 + 20, y1 + 20
    x0, y0, x1, y1 = area
    size = (x1 - x0) / 32
    shapes, labels = [], []
    for element, box in boxes:
        room = element.kind == "pomieszczenie"
        color, thick = ("#333", 2) if room else ("#c0392b", 1)
        for line in element.geometry:
            points = " ".join(f"{x - x0:.1f},{y1 - y:.1f}" for x, y in line)
            shapes.append(f'<polyline points="{points}" stroke="{color}" stroke-width="{thick}"/>')
        if room:
            labels.append(f'<text x="{box[0] - x0 + size / 2:.1f}" y="{y1 - box[3] + size * 1.3:.1f}">{escape(element.name)}</text>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {x1 - x0:.1f} {y1 - y0:.1f}">'
        f'<rect width="100%" height="100%" fill="#fff"/><g fill="none">{"".join(shapes)}</g>'
        f'<g font-family="sans-serif" font-size="{size:.1f}" fill="#111" stroke="#fff" stroke-width="{size / 4:.1f}" '
        f'paint-order="stroke">{"".join(labels)}</g></svg>'
    )


# PDFium nie działa w kilku wątkach naraz. Przy okazji trzymamy ostatni plik,
# bo wycinki jednej strony wczytują się zwykle jeden po drugim.
_lock = Lock()
_last: tuple[str, object] | None = None


def render(storage: Storage, key: str, page: int, area: Area | None) -> bytes | None:
    """PNG z pliku w magazynie albo None, gdy strony nie da się narysować."""
    global _last
    with _lock:
        if _last is None or _last[0] != key:
            file = NamedTemporaryFile(suffix=".pdf")
            for chunk in storage.read(key):
                file.write(chunk)
            file.flush()
            _last = key, file
        return _png(_last[1].name, page, area)


def _png(path: str, number: int, area: Area | None) -> bytes | None:
    try:
        with pypdfium2.PdfDocument(path) as pdf:
            if not 1 <= number <= len(pdf):
                return None
            page = pdf[number - 1]
            # Silnik liczy punkty od rogu całej strony, a PDFium od rogu jej widocznej części.
            page.set_cropbox(*page.get_mediabox())
            width, height = page.get_size()
            x0, y0, x1, y1 = area or (0, 0, width, height)
            bitmap = page.render(
                scale=min(MAX_PIXELS / max(x1 - x0, y1 - y0), MAX_SCALE),
                crop=(x0, y0, width - x1, height - y1),
                rev_byteorder=True, force_bitmap_format=pypdfium2.raw.FPDFBitmap_BGR,
            )
            pixels, stride, row = bytes(bitmap.buffer), bitmap.stride, bitmap.width * 3
            lines = b"".join(b"\0" + pixels[y * stride:y * stride + row] for y in range(bitmap.height))
            header = struct.pack(">IIBBBBB", bitmap.width, bitmap.height, 8, 2, 0, 0, 0)
    except pypdfium2.PdfiumError:
        return None
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
        for name, body in ((b"IHDR", header), (b"IDAT", zlib.compress(lines, 6)), (b"IEND", b""))
    )
