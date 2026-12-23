"""Katalog Uponor z cenami, część „Ogrzewanie i chłodzenie płaszczyznowe”.

Nazwa produktu stoi nad tabelą. Wiersz tabeli ma numer, opis, wymiary, opakowania,
jednostkę i cenę, a położenie kolumn podaje nagłówek tabeli.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from kosztorys.cenniki.model import Entry, PriceList, PriceListError, amount, finish, pipe_size, unit
from kosztorys.cenniki.pdf import Word, join, level

SECTION = "Ogrzewanie i chłodzenie płaszczyznowe"
CODE = re.compile(r"\d{7}")
SAME_ROW = 4
NEXT_LINE = 13
MARGIN = 60  # nazwy produktów zaczynają się przy lewym brzegu strony

KINDS = (
    ("rura", r"(?:Klett |Magna )?(?:Comfort Pipe(?: PLUS)?|Smart|Uni Pipe PLUS)(?: rura(?! izolowana)|(?= \d))"),
    ("rozdzielacz", r"Vario (?:S|M|PLUS) (?:rozdzielacz |rozdz\. z przepływom\.)"),
    ("szafka", r"Vario (?:C )?szafka"),
    ("zlaczka", r"Vario złączka zaciskowa"),
    ("silownik", r"Vario (?:PLUS )?siłownik"),
    ("skrzynka", r"Base skrzynka połączeniowa"),
    ("termostat", r"(?:Smatrix (?:Wave|Base)|Base) termostat"),
    ("izolacja", r"(?:Tacker|Klett) (?:panel|płyta)"),
    ("mocowanie", r"Tacker spinka"),
    ("tasma", r"(?:Multi|Minitec|Magna) .*taśma brzegowa|(?:Multi|Minitec|Magna) taśma brzegowa"),
    ("dylatacja", r"Multi profil dylatacyjny"),
)


@dataclass(frozen=True)
class _Header:
    y: float
    text_x: float  # opis
    sizes_x: float  # pierwszy wymiar za opisem
    package_x: float
    unit_x: float


def _attributes(name: str) -> dict[str, str]:
    bare = name.removeprefix("Uponor ")
    kind = next((kind for kind, pattern in KINDS if re.match(pattern, bare, re.I)), None)
    found = {"rodzaj": kind} if kind else {}
    if kind in ("rura", "zlaczka"):
        found |= pipe_size(name)
    if kind == "rozdzielacz" and (match := re.search(r"\b(\d+)xG?3/4", name)):
        found["wyjścia"] = match[1]
    return found


def _headers(page: list[Word]) -> list[_Header]:
    headers = []
    for start in (w for w in page if w.text == "Nr"):
        row = level(page, start.y, SAME_ROW)
        packages = [w.x for w in row if w.text == "opak."]
        units = [w.x for w in row if w.text == "j."]
        if len(packages) != 2 or not units:
            continue
        text = next((w.x for w in row if w.text == "Opis"), None)
        # Bez kolumny „Opis” wiersz nie ma czego dodać do nazwy.
        sizes = min(w.x for w in row if w.x > (text or start.x) + 5)
        headers.append(_Header(start.y, text or sizes, sizes, packages[1], units[0]))
    return sorted(headers, key=lambda h: h.y)


def _quantity(text: str) -> Decimal | None:
    text = text.replace(" ", "").replace(",", ".")
    return Decimal(text) if re.fullmatch(r"\d+(?:\.\d+)?", text) and Decimal(text) > 0 else None


def _titles(page: list[Word]) -> list[tuple[float, str]]:
    """Pogrubione wiersze od lewego brzegu, od dołu strony. Nagłówki stron są większe."""
    bold = [w for w in page if w.bold and 8.5 < w.size < 12]
    starts = [w for w in bold if w.x < MARGIN and not CODE.fullmatch(w.text)]
    return sorted((w.y, join(level(bold, w.y, 2))) for w in starts)


def _title(above: list[tuple[float, str]]) -> str:
    """Najbliższa nazwa nad wierszem, razem z jej wcześniejszymi liniami."""
    parts = [above[0]]
    for line in above[1:]:
        if line[0] - parts[-1][0] > NEXT_LINE:
            break
        parts.append(line)
    return " ".join(text for _, text in reversed(parts))


def parse(pages: Iterable[list[Word]]) -> PriceList:
    entries: list[Entry] = []
    unread: list[tuple[str, int]] = []
    valid_on = None
    started = False
    last_title = ""
    for number, page in enumerate(pages, 1):
        text = join(page)
        if match := re.search(r"Cennik obowiązuje od dnia (\d{2})\.(\d{2})\.(\d{4})", text):
            valid_on = date(int(match[3]), int(match[2]), int(match[1]))
        if not re.search(rf"\d+ \| .*{SECTION}", text):
            if started:
                break
            continue
        started = True
        headers = _headers(page)
        titles = _titles(page)
        for code in (w for w in page if w.bold and CODE.fullmatch(w.text)):
            header = next((h for h in headers if h.y > code.y), None)
            above = [t for t in titles if t[0] > code.y]
            # Tabela może być dokończeniem produktu z poprzedniej strony.
            title = _title(above) if above else last_title
            if header is None or not title:
                unread.append((code.text, number))
                continue
            row = [w for w in level(page, code.y, SAME_ROW) if w is not code]
            described = [w for w in row if header.text_x - 6 <= w.x < header.sizes_x - 2]
            package = _quantity(join([w for w in row if header.package_x - 8 < w.x < header.unit_x - 6]))
            measure = unit(join([w for w in row if abs(w.x - header.unit_x) <= 6]))
            price = amount(join([w for w in row if w.x > header.unit_x + 15]))
            if not measure or price is None:
                unread.append((code.text, number))
                continue
            name = f"{title} {join(described)}".strip()
            entries.append(
                Entry(code.text, name, measure, price, number, package or Decimal(1), _attributes(name))
            )
        if titles:
            last_title = _title(titles)
    if valid_on is None or not entries:
        raise PriceListError("To nie jest katalog Uponor z cenami albo zmienił się jego układ.")
    heading = f"Katalog Uponor, cennik od {valid_on:%d.%m.%Y}"
    return finish("Uponor", heading, valid_on, entries, unread)
