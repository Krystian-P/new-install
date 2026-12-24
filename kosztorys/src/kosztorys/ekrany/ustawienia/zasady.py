"""Sprawdzanie wpisanych wartości i tego, których inwestycji dotyczy zmiana."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from typing import NamedTuple

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Investment,
    InvestmentStatus,
    Match,
    Position,
    PositionKind,
    Rule,
)
from kosztorys.heating_materials import Assumptions
from kosztorys.repository import Repository

CLOSED = {InvestmentStatus.WON, InvestmentStatus.LOST}


@dataclass(frozen=True)
class Known:
    """Zasada, którą zna program, razem z wartością przyjmowaną bez ustawień."""

    rule: Rule
    category: Category | None  # brak oznacza przypomnienie o cenach, a nie zasadę
    help: str


KNOWN = {
    known.rule.id: known
    for known in (
        Known(
            Rule(id="petla-max", name="Największa długość pętli",
                 value=Decimal(str(Assumptions.max_loop)), unit="m"),
            Category.HEATING, "O dłuższej pętli program ostrzega i proponuje jej podział.",
        ),
        Known(
            Rule(id="silowniki-skrzynka", name="Siłowników na skrzynkę",
                 value=Decimal(Assumptions.box_actuators), unit="szt."),
            Category.HEATING, "Z tego wynika liczba skrzynek połączeniowych.",
        ),
        # Czytają to po identyfikatorze pulpit, katalog i dobór, wyłącznie do oznaczania cen.
        Known(
            Rule(id="waznosc-ceny", name="Ważność ceny z hurtowni", value=Decimal(90), unit="dni"),
            None, "Starsza cena dostaje tylko znacznik i trafia na pulpit. Niczego to nie blokuje.",
        ),
    )
}


def rules(settings: CompanySettings) -> list[tuple[Rule, bool]]:
    """Wszystkie zasady i to, czy firma je ustaliła. Reszta to założenia programu."""
    own = {rule.id: rule for rule in settings.rules}
    return [
        (own.get(id, KNOWN[id].rule if id in KNOWN else None), id in own) for id in KNOWN | own
    ]


def is_reminder(id: str) -> bool:
    """Przypomnienie tylko coś oznacza. Nie wpływa na liczenie i niczego nie blokuje."""
    return id in KNOWN and KNOWN[id].category is None


def margin(settings: CompanySettings, category: Category) -> Decimal:
    return settings.margins.get(category, settings.default_margin)


class Affected(NamedTuple):
    investment: Investment
    positions: int


def affected(data: Repository, concerns: Callable[[Position], bool]) -> list[Affected]:
    """Otwarte inwestycje z pozycjami, których dotyczy zmiana."""
    found = []
    for investment in data.all(Investment):
        if investment.status in CLOSED:
            continue
        count = sum(p.in_scope and concerns(p) for p in data.all(Position, investment.id))
        if count:
            found.append(Affected(investment, count))
    return found


def concerns_rates(kinds: Iterable[PositionKind]) -> Callable[[Position], bool]:
    # Pozycja nie wskazuje swojej stawki, więc zostaje rodzaj pracy.
    kinds = set(kinds)
    return lambda position: position.kind in kinds


def concerns_rule(id: str, data: Repository) -> Callable[[Position], bool]:
    known = KNOWN.get(id)
    if known is None:
        return lambda position: True
    if known.category is None:
        priced = {(m.investment_id, m.position_id) for m in data.all(Match) if m.price_id}
        return lambda position: (position.investment_id, position.id) in priced
    return lambda position: position.category is known.category


def concerns_percents(old: CompanySettings, new: CompanySettings) -> Callable[[Position], bool]:
    margins = {c for c in Category if margin(old, c) != margin(new, c)}
    waste = {c for c in Category if old.waste.get(c, 0) != new.waste.get(c, 0)}
    return lambda position: position.category in margins or (
        position.category in waste
        and position.kind is PositionKind.MATERIAL
        and position.waste is None
    )


def version(*values) -> str:
    """Znacznik stanu, który widział użytkownik. Zmienia się razem z danymi."""
    plain = [sorted(v.items()) if isinstance(v, dict) else v for v in values]
    return sha256(repr(plain).encode()).hexdigest()[:16]


def clean(text: str) -> str:
    return "".join(c for c in " ".join(text.split()) if c.isprintable())


class Errors(dict[str, str]):
    """Komunikaty przy polach. Sprawdza wartości i zapamiętuje, co jest źle."""

    def text(self, field: str, value: str, longest: int = 200, required: bool = False) -> str:
        if required and not value:
            self[field] = "Wypełnij to pole."
        elif len(value) > longest:
            self[field] = f"Najwyżej {longest} znaków."
        return value

    def number(
        self, field: str, value: str, highest: int, *, positive: bool = False, whole: bool = False
    ) -> Decimal:
        plain = value.replace(" ", "").replace(",", ".")
        if not re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,2})?", plain):
            self[field] = "Wpisz liczbę, na przykład 12 albo 12,50."
            return Decimal(0)
        number = Decimal(plain)
        if whole and number % 1:
            self[field] = "Wpisz liczbę całkowitą."
        elif positive and not number:
            self[field] = "Wpisz liczbę większą od zera."
        elif number > highest:
            self[field] = f"Najwyżej {highest}."
        return number

    def nip(self, field: str, value: str) -> str:
        digits = re.sub(r"^PL|[\s-]", "", value.upper())
        if not digits:
            return ""
        weights = (6, 5, 7, 2, 3, 4, 5, 6, 7)
        if not re.fullmatch(r"[0-9]{10}", digits) or (
            sum(w * int(d) for w, d in zip(weights, digits)) % 11 != int(digits[9])
        ):
            self[field] = "Ten NIP jest błędny. Sprawdź, czy ma 10 cyfr i czy nie ma w nim pomyłki."
        return digits

    def email(self, field: str, value: str) -> str:
        if value and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            self[field] = "Wpisz adres w postaci nazwa@example.com."
        return self.text(field, value) if field not in self else value
