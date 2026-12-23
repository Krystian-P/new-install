"""Cennik Purmo: ogrzewanie płaszczyznowe i systemy rurowe.

Jeden produkt to jeden wiersz: kod, nazwa, jednostka, cena. Długa nazwa zajmuje
kilka linii nad kodem i pod nim.
"""

import re
from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from kosztorys.cenniki.model import Entry, PriceList, PriceListError, amount, finish, pipe_size, unit
from kosztorys.cenniki.pdf import Word, join, level

CODE = re.compile(r"F[A-Z0-9]{11,17}")
NAME_X, UNIT_X, PRICE_X = 120, 475, 510
SAME_ROW, NEXT_LINE = 4, 9

KINDS = (
    ("rura", r"PexPenta|Objektline PE-RT|CLEVERFIT PE-RT|Rura z rzepem|\d+x[\d,]+, SKR PE-RT"),
    ("rozdzielacz", r"Rozdzielacz(?! do c\.o\.)"),
    ("szafka", r"Szafka\b"),
    ("zlaczka", r"Złączka zaciskowa \[rura - rozdzielacz\]"),
    ("silownik", r"Siłownik termiczny"),
    ("skrzynka", r"(?:Unisenza Plus )?Listwa Automatyki"),
    ("termostat", r"(?:Programowalny |Unisenza Plus )?Termostat (?!bezpieczeństwa)"),
    ("izolacja", r"Płyta styropianowa"),
    ("mocowanie", r"(?:3D-)?Klipsy"),
    ("tasma", r"Taśma izolacyjna brzegowa"),
    ("dylatacja", r"Profil dylatacyjny"),
)


def _attributes(name: str) -> dict[str, str]:
    kind = next((kind for kind, pattern in KINDS if re.match(pattern, name, re.I)), None)
    found = {"rodzaj": kind} if kind else {}
    if kind in ("rura", "zlaczka"):
        found |= pipe_size(name)
    if kind == "rozdzielacz" and (match := re.search(r"(\d+) (?:pętl|obieg)", name)):
        found["wyjścia"] = match[1]
    return found


def _package(name: str, unit_name: str) -> Decimal:
    for number, measure in re.findall(r"(\d+(?:,\d+)?) ?(m2|m²|m|szt|l)\.?/(?:zwój|op)", name):
        if unit(measure) == unit_name:
            return Decimal(number.replace(",", "."))
    return Decimal(1)


def _valid_on(first_page: list[Word]) -> date:
    text = join(first_page)
    match = re.search(r"aktualizacja (\d{2})[-.](\d{2})[-.](\d{4})", text)
    if "CENNIK OGRZEWANIA" not in text or not match:
        raise PriceListError("To nie jest cennik ogrzewania Purmo albo zmienił się jego układ.")
    return date(int(match[3]), int(match[2]), int(match[1]))


def _row(row: list[Word]) -> tuple[str, str | None, Decimal | None]:
    """Nazwa, jednostka i cena z jednego wiersza."""
    price = next(
        (a for i, w in enumerate(row) if w.x >= PRICE_X and (a := amount(join(row[i:]))) is not None), None
    )
    measure = None
    named = []
    for word in row:
        if UNIT_X <= word.x < PRICE_X and measure is None and unit(word.text):
            measure = unit(word.text)
        elif NAME_X <= word.x and (word.x < PRICE_X or re.search(r"[^\W\d]{4}", word.text)):
            named.append(word.text)
    # Długa nazwa styka się z jednostką: „do 7 ob)szt.”.
    if measure is None and named and (glued := re.fullmatch(r"(.*\))(szt\.)", named[-1])):
        named[-1], measure = glued[1], unit(glued[2])
    return " ".join(named), measure, price


def _around(code: Word, codes: list[Word], page: list[Word]) -> str:
    """Nazwa rozbita na linię nad kodem i pod nim."""
    above = min((c.y for c in codes if c.y > code.y + SAME_ROW), default=float("inf"))
    below = max((c.y for c in codes if c.y < code.y - SAME_ROW), default=float("-inf"))
    near = [
        w for w in page
        if NAME_X <= w.x < UNIT_X
        and abs(w.y - code.y) <= NEXT_LINE
        and below + SAME_ROW < w.y < above - SAME_ROW
    ]
    return join(sorted(near, key=lambda w: (-round(w.y), w.x)))


def parse(pages: Iterable[list[Word]]) -> PriceList:
    entries: list[Entry] = []
    unread: list[tuple[str, int]] = []
    valid_on = None
    for number, page in enumerate(pages, 1):
        valid_on = valid_on or _valid_on(page)
        codes = [w for w in page if w.x < NAME_X and CODE.fullmatch(w.text)]
        for code in codes:
            name, measure, price = _row(level(page, code.y, SAME_ROW))
            name = name or _around(code, codes, page)
            if not name or not measure or price is None:
                unread.append((code.text, number))
                continue
            entries.append(
                Entry(code.text, name, measure, price, number, _package(name, measure), _attributes(name))
            )
    if valid_on is None or not entries:
        raise PriceListError("W pliku nie ma żadnej pozycji cennika Purmo.")
    title = f"Cennik ogrzewania i systemów rurowych Purmo, aktualizacja {valid_on:%d.%m.%Y}"
    return finish("Purmo", title, valid_on, entries, unread)
