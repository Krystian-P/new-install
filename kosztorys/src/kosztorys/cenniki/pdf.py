"""Słowa z cennika PDF razem z miejscem na stronie."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

from pdfminer.high_level import extract_pages
from pdfminer.layout import LTChar, LTTextContainer, LTTextLine


@dataclass(frozen=True)
class Word:
    """Słowo. `x` i `y` to jego lewy dolny róg w punktach."""

    text: str
    x: float
    y: float
    bold: bool = False
    size: float = 9


def words(line: LTTextLine) -> Iterator[Word]:
    """Całe wiersze się nie nadają, bo pdfminer skleja sąsiednie kolumny."""
    text, first = "", None
    for char in line:
        letter = char.get_text().replace("\u200b", "")
        if not letter.strip():
            if letter and first is not None:
                yield _word(text, first)
                text, first = "", None
        elif isinstance(char, LTChar):
            first = first or char
            text += letter
    if first is not None:
        yield _word(text, first)


def _word(text: str, first: LTChar) -> Word:
    bold = "Bd" in first.fontname or "Bold" in first.fontname
    return Word(text, first.x0, first.y0, bold, first.size)


def read_pages(file: BinaryIO) -> Iterator[list[Word]]:
    for page in extract_pages(file):
        lines = (line for box in page if isinstance(box, LTTextContainer) for line in box)
        yield [word for line in lines if isinstance(line, LTTextLine) for word in words(line)]


def level(page: list[Word], y: float, tolerance: float = 4) -> list[Word]:
    """Słowa z jednego wiersza, od lewej."""
    return sorted((w for w in page if abs(w.y - y) <= tolerance), key=lambda w: w.x)


def join(found: list[Word]) -> str:
    return " ".join(w.text for w in found)
