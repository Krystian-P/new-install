"""Linie i napisy z wektorowego rysunku PDF, w metrach rzeczywistych."""

import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from math import hypot
from pathlib import Path

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTCurve, LTPage, LTTextContainer, LTTextLine

METERS_PER_POINT = 0.0254 / 72

Point = tuple[float, float]


@dataclass(frozen=True)
class Text:
    value: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def center(self) -> Point:
        return (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2


@dataclass(frozen=True)
class Stroke:
    points: tuple[Point, ...]
    color: tuple[float, ...]
    width: float


@dataclass(frozen=True)
class Drawing:
    texts: list[Text]
    strokes: list[Stroke]
    scale: int


class DrawingError(ValueError):
    """Rysunku nie da się zmierzyć."""


class ScaleError(DrawingError):
    """Rysunek jest czytelny, ale nie wiadomo, w jakiej skali."""

    def __init__(self, message: str, drawing: Drawing):
        super().__init__(message)
        self.drawing = drawing  # w skali 1:1, tylko do rozpoznania rodzaju rysunku


def distance(a: Point, b: Point) -> float:
    return hypot(a[0] - b[0], a[1] - b[1])


def _color(raw) -> tuple[float, ...]:
    values = raw if isinstance(raw, (tuple, list)) else (raw,)
    if not all(isinstance(v, (int, float)) for v in values):
        return ()
    return tuple(round(v, 2) for v in values)


def _text_lines(container: LTTextContainer) -> Iterator[LTTextLine]:
    for item in container:
        if isinstance(item, LTTextLine):
            yield item
        elif isinstance(item, LTTextContainer):
            yield from _text_lines(item)


def _scale(texts: list[Text]) -> int | str:
    """Skala albo powód, dla którego jej nie znamy."""
    found = Counter(
        int(m[1]) for t in texts if (m := re.fullmatch(r"(?:skala:?\s*)?1\s*:\s*(\d+)", t.value, re.I))
    )
    if len(found) != 1:
        return "Nie ma skali na rysunku." if not found else f"Kilka skal na rysunku: {sorted(found)}."
    return next(iter(found))


def read_drawing(path: str | Path, scale: int | None = None) -> Drawing:
    """Czyta pierwszą stronę. Skalę można podać, gdy rysunek jej nie ma."""
    return _drawing(next(iter(extract_pages(path, page_numbers=[0], laparams=LAParams()))), scale)


def read_pages(
    path: str | Path, scales: Mapping[int, int] | None = None
) -> Iterator[tuple[int, Drawing | DrawingError]]:
    """Czyta kolejne strony, licząc od 1. Strona nie do zmierzenia daje błąd zamiast rysunku."""
    for number, page in enumerate(extract_pages(path, laparams=LAParams()), 1):
        try:
            yield number, _drawing(page, (scales or {}).get(number))
        except DrawingError as error:
            yield number, error


def _drawing(page: LTPage, scale: int | None) -> Drawing:
    raw_texts, raw_strokes = [], []
    for item in page:
        if isinstance(item, LTTextContainer):
            raw_texts += [Text(t, *line.bbox) for line in _text_lines(item) if (t := line.get_text().strip())]
        elif isinstance(item, LTCurve) and item.stroke and len(item.pts) > 1:
            raw_strokes.append(item)
    if not raw_strokes:
        raise DrawingError("Strona nie ma linii wektorowych, to prawdopodobnie skan.")
    scale = scale or _scale(raw_texts)
    if isinstance(scale, str):
        raise ScaleError(scale, _scaled(raw_texts, raw_strokes, 1))
    return _scaled(raw_texts, raw_strokes, scale)


def _scaled(raw_texts: list[Text], raw_strokes: list[LTCurve], scale: int) -> Drawing:
    k = METERS_PER_POINT * scale
    return Drawing(
        texts=[Text(t.value, t.x0 * k, t.y0 * k, t.x1 * k, t.y1 * k) for t in raw_texts],
        strokes=[
            Stroke(
                tuple((x * k, y * k) for x, y in s.pts),
                _color(s.stroking_color),
                round(s.linewidth or 0, 2),
            )
            for s in raw_strokes
        ],
        scale=scale,
    )
