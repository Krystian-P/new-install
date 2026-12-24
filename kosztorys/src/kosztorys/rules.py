"""Wspólne reguły liczenia, żeby każdy ekran i silnik dawały ten sam wynik."""

from collections.abc import Iterable
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Issue,
    Performer,
    Position,
    PositionKind,
    Price,
    ScopeEntry,
)

WHOLE = "Całość"  # wpis o całej kategorii; wpis o części ma pierwszeństwo
PRICE_AGE_RULE = "waznosc-ceny"  # w dniach; bez niej żadna cena nie jest nieaktualna


def is_pieces(unit: str) -> bool:
    """Sztuki i komplety, także zapisane jako „Szt” albo „kpl.”."""
    return unit.strip().casefold().rstrip(".") in ("szt", "kpl")


def rounded(value: Decimal, unit: str) -> Decimal:
    """Sztuki w górę do całych, reszta do dwóch miejsc."""
    if is_pieces(unit):
        return value.to_integral_value(ROUND_CEILING)
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def waste_percent(position: Position, settings: CompanySettings) -> Decimal:
    """Zapas, który obowiązuje dla pozycji, w procentach.

    Zapas wpisany przy pozycji działa zawsze. Zapas z ustawień firmy tylko dla
    materiałów na metry, litry i tym podobne, bo inaczej jedna pompa ciepła
    z zapasem 5% zmieniłaby się w dwie.
    """
    if position.waste is not None:
        return position.waste
    if position.kind is not PositionKind.MATERIAL or is_pieces(position.unit):
        return Decimal(0)
    return settings.waste.get(position.category, Decimal(0))


def quantity_with_waste(position: Position, settings: CompanySettings) -> Decimal | None:
    """Ile kupić, bez zaokrąglania do opakowań. Sztuki w górę do całych.

    Klient w ofercie płaci za `position.quantity`, a zapas jest kosztem firmy.
    """
    if position.quantity is None:
        return None
    return rounded(position.quantity * (100 + waste_percent(position, settings)) / 100, position.unit)


def price_max_age(settings: CompanySettings) -> int | None:
    """Po ilu dniach cena jest nieaktualna. None, gdy firma nie ustawiła terminu."""
    return next((int(r.value) for r in settings.rules if r.id == PRICE_AGE_RULE), None)


def is_older(price: Price, today: date, days: int | None) -> bool:
    return days is not None and (today - price.valid_on).days > days


def is_stale(price: Price, today: date, settings: CompanySettings) -> bool:
    return is_older(price, today, price_max_age(settings))


def part_name(text: str) -> str:
    """Jedna pisownia części prac. Pozycja bez części należy do całości."""
    text = " ".join(text.split())
    return WHOLE if text.casefold() in ("", WHOLE.casefold()) else text


class Scope:
    """Kto wykonuje prace w jednej inwestycji.

    Poza sumą jest tylko to, co robi ktoś inny. Prace nieustalone zostają w sumie,
    żeby koszt nie zniknął po cichu.
    """

    def __init__(self, entries: Iterable[ScopeEntry], positions: Iterable[Position] = ()):
        self._saved = {(e.category, part_name(e.part)): e.performer for e in entries}
        self._positions = {p.id: p for p in positions}
        own = [(p.category, part_name(p.part)) for p in self._positions.values()]
        self._parts = list(dict.fromkeys([*self._saved, *own]))

    def performer(self, category: Category, part: str = "") -> Performer:
        whole = self._saved.get((category, WHOLE), Performer.UNKNOWN)
        return self._saved.get((category, part_name(part)), whole)

    def covers(self, category: Category, part: str = "") -> bool:
        """Wartość `in_scope` dla nowej pozycji."""
        return self.performer(category, part) is not Performer.OTHERS

    def includes(self, position: Position) -> bool:
        return position.in_scope and self.covers(position.category, position.part)

    def matters(self, issue: Issue) -> bool:
        """Czy sprawa dotyczy prac firmy. Bez wskazania prac dotyczy zawsze."""
        affected = [
            self._positions[e.position_id]
            for o in issue.options for e in o.effects if e.position_id in self._positions
        ]
        if affected:
            return any(map(self.includes, affected))
        if issue.category is None:
            return True
        parts = [name for category, name in self._parts if category is issue.category]
        return any(self.covers(issue.category, name) for name in parts or [WHOLE])

    def exclusions(self) -> tuple[str, ...]:
        """Czego oferta nie obejmuje, na przykład „Ogrzewanie: wylewka”."""
        found = []
        for category in Category:
            # Całość na końcu, bo obok innych części oznacza pozostałe prace.
            parts = sorted(
                (name for c, name in self._parts if c is category), key=lambda n: (n == WHOLE, n)
            )
            out = [name for name in parts if not self.covers(category, name)]
            if out and len(out) == len(parts):
                found.append(category.label)
            else:
                found += [f"{category.label}: {_in_sentence(name)}" for name in out]
        return tuple(found)


def _in_sentence(part: str) -> str:
    if part == WHOLE:
        return "pozostałe prace"
    return part[0].lower() + part[1:] if part[1:2].islower() else part  # „WC” zostaje „WC”
