"""Wynik odczytu cennika, wspólny dla wszystkich producentów."""

import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

UNITS = {
    "m": "m", "mb": "m", "m2": "m²", "m²": "m²", "szt": "szt.", "kpl": "kpl.", "op": "op.",
    "opak": "op.", "kg": "kg", "l": "l", "litr": "l", "para": "para", "zest": "kpl.", "rolka": "rolka",
}


class PriceListError(Exception):
    """Cennika nie można wczytać. Treść wyjątku jest komunikatem dla użytkownika."""


@dataclass(frozen=True)
class Entry:
    """Jeden wiersz cennika."""

    code: str
    name: str
    unit: str
    price: Decimal | None  # zł netto za jednostkę; brak, gdy cennik sam sobie przeczy
    page: int
    package: Decimal = Decimal(1)
    attributes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PriceList:
    producer: str
    title: str
    valid_on: date
    entries: tuple[Entry, ...]
    problems: tuple[str, ...] = ()  # czego nie wczytano i dlaczego


def amount(text: str) -> Decimal | None:
    """Kwota w zapisie „1 062,00 zł”, „135” albo „484,4”."""
    match = re.fullmatch(r"(\d{1,3}(?: \d{3})+|\d+)(?:,(\d{1,2}))?(?: ?zł)?", text.strip())
    if not match:
        return None
    return Decimal(f"{match[1].replace(' ', '')}.{match[2] or 0}").quantize(Decimal("0.01"))


def unit(text: str) -> str | None:
    return UNITS.get(text.strip().rstrip(".").lower())


def pipe_size(text: str) -> dict[str, str]:
    """Średnica i ścianka z zapisu „16x2” albo „16x2,0”."""
    match = re.search(r"(?<![\d,./x])(\d{2,3}) ?[xX] ?(\d(?:,\d)?)(?![\d/]|,\d| ?[xX])", text)
    if not match:
        # Złączka do kilku grubości ścianki, na przykład „16x1,8/2,0”.
        match = re.search(r"(?<![\d,./x])(\d{2,3})x\d,\d/\d,\d", text)
        return {"średnica [mm]": match[1]} if match else {}
    wall = match[2].removesuffix(",0")
    return {"średnica [mm]": match[1], "ścianka [mm]": wall}


def distinct(entries: list[Entry]) -> tuple[tuple[Entry, ...], list[str]]:
    """Ten sam kod bywa w kilku działach. Przy różnych cenach zostawia produkt bez ceny."""
    found: dict[str, Entry] = {}
    seen: dict[str, list[Entry]] = {}
    for entry in entries:
        found.setdefault(entry.code, entry)
        known = seen.setdefault(entry.code, [])
        if all((e.price, e.unit) != (entry.price, entry.unit) for e in known):
            known.append(entry)
    problems = []
    for code, variants in seen.items():
        if len(variants) > 1:
            found[code] = replace(found[code], price=None)
            prices = ", ".join(f"{e.price} zł/{e.unit} (strona {e.page})" for e in variants)
            problems.append(f"{code}: różne ceny w jednym cenniku: {prices}. Produkt zostaje bez ceny.")
    return tuple(found.values()), problems


def finish(
    producer: str, title: str, valid_on: date, entries: list[Entry], unread: list[tuple[str, int]]
) -> PriceList:
    """`unread` to wiersze bez nazwy, jednostki albo ceny. Liczą się, gdy kodu nie ma nigdzie indziej."""
    kept, problems = distinct(entries)
    codes = {e.code for e in kept}
    problems += [
        f"{code}: strona {page}, nie udało się odczytać nazwy, jednostki albo ceny"
        for code, page in unread
        if code not in codes
    ]
    return PriceList(producer, title, valid_on, kept, tuple(problems))
