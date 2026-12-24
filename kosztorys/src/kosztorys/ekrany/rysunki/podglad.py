"""Strony PDF jako obrazki.

Strona jest dzielona na kwadraty, więc przeglądarka pobiera tylko widoczny
fragment w potrzebnej ostrości. Poziom z oznacza 2**z pikseli na punkt PDF.
"""

import struct
import tempfile
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextlib import suppress
from math import ceil
from pathlib import Path
from threading import Lock

import pypdfium2 as pdfium

TILE = 1024  # bok kwadratu w pikselach
MAX_LEVEL = 4
KEPT = 4  # tyle dokumentów czeka otwartych, bo jeden widok to wiele kwadratów


class Unreadable(Exception):
    """Pliku nie da się pokazać: jest uszkodzony albo zabezpieczony hasłem."""


class NoSuchPage(Exception):
    pass


class _Open:
    """Otwarty plik i jego ostatnio oglądana strona."""

    def __init__(self, path: Path):
        try:
            self.pdf = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as error:
            raise Unreadable(str(error)) from error
        self.number = 0
        self.page: pdfium.PdfPage | None = None

    def get(self, number: int) -> pdfium.PdfPage:
        if not 1 <= number <= len(self.pdf):
            raise NoSuchPage
        if self.page is None or self.number != number:
            self.close_page()
            try:
                page = self.pdf[number - 1]
            except pdfium.PdfiumError as error:
                raise Unreadable(str(error)) from error
            # Silnik liczy punkty od rogu całej strony, a nie przyciętej.
            page.set_cropbox(*page.get_mediabox())
            self.page, self.number = page, number
        return self.page

    def close_page(self) -> None:
        if self.page is not None:
            self.page.close()
            self.page = None

    def close(self) -> None:
        self.close_page()
        self.pdf.close()


class Previews:
    def __init__(self):
        self._open: OrderedDict[str, _Open] = OrderedDict()
        self._drawing = Lock()  # PDFium działa tylko w jednym wątku naraz.
        self._downloading = Lock()

    def _fetch(self, key: str, read: Callable[[str], Iterable[bytes]]) -> None:
        with self._downloading:
            with self._drawing:
                if key in self._open:
                    return
            file = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
            path = Path(file.name)
            try:
                with file:  # Może trwać długo, więc nie blokuje rysowania.
                    file.writelines(read(key))
                with self._drawing:
                    self._open[key] = _Open(path)
                    while len(self._open) > KEPT:
                        self._open.popitem(last=False)[1].close()
            finally:
                # Otwarty plik działa dalej, a po zamknięciu nic nie zostaje na dysku.
                with suppress(OSError):
                    path.unlink()

    def _with_page(self, key, read, number, use):
        while True:
            with self._drawing:
                if document := self._open.get(key):
                    self._open.move_to_end(key)
                    return use(document.get(number), document)
            self._fetch(key, read)

    def info(self, key: str, read: Callable[[str], Iterable[bytes]], number: int) -> dict:
        """Wymiary strony w punktach i liczba stron."""

        def use(page, document):
            width, height = page.get_size()
            return {"szerokosc": width, "wysokosc": height, "stron": len(document.pdf)}

        return self._with_page(key, read, number, use)

    def tile(
        self, key: str, read: Callable[[str], Iterable[bytes]], number: int, z: int, x: int, y: int
    ) -> bytes | None:
        """PNG albo None, gdy kwadrat leży poza stroną. Kwadraty liczy się od lewego górnego rogu."""
        scale = 2**z

        def use(page, _):
            width, height = (ceil(v * scale) for v in page.get_size())
            left, top = x * TILE, y * TILE
            if left >= width or top >= height:
                return None
            right, bottom = max(0, width - left - TILE), max(0, height - top - TILE)
            image = page.render(
                scale=scale,
                crop=(left / scale, bottom / scale, right / scale, top / scale),
                rev_byteorder=True,
            )
            try:
                return bytes(image.buffer), image.width, image.height, image.stride
            finally:
                image.close()

        drawn = self._with_page(key, read, number, use)
        return drawn and _png(*drawn)


def _png(pixels: bytes, width: int, height: int, stride: int) -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        body = name + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    # Każdy wiersz zaczyna się od numeru filtra, tu 0, czyli bez filtra.
    rows = b"".join(b"\0" + pixels[i * stride : i * stride + width * 3] for i in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows, 3))
        + chunk(b"IEND", b"")
    )
