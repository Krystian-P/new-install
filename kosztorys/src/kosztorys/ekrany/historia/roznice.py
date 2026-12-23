"""Różnica między dwoma zestawieniami: pozycja po pozycji i w sumie."""

from collections import Counter
from collections.abc import Hashable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from kosztorys.contracts import CompanySettings, Match, Offer, Position, PositionKind, Price
from kosztorys.ui import number

from .stan import State

GROSZ = Decimal("0.01")
Lines = dict[Hashable, "Line"]


@dataclass(frozen=True)
class Line:
    """Wiersz zestawienia: pozycja kosztorysu albo wiersz oferty."""

    name: str
    unit: str
    quantity: Decimal | None
    price: Decimal | None  # zł netto za jednostkę
    place: str = ""
    waste: Decimal = Decimal(0)  # zapas w procentach
    product: str | None = None
    vat: Decimal | None = None
    counted: bool = True  # poza zakresem prac wiersz nie wchodzi do sumy

    @property
    def value(self) -> Decimal | None:
        """Wartość w sumie albo None, gdy brakuje ilości lub ceny."""
        if not self.counted:
            return Decimal(0)
        if self.quantity is None or self.price is None:
            return None
        exact = self.quantity * (100 + self.waste) / 100 * self.price
        return exact.quantize(GROSZ, ROUND_HALF_UP)


@dataclass(frozen=True)
class Difference:
    key: Hashable
    before: Line | None
    after: Line | None

    @property
    def line(self) -> Line:
        return self.after or self.before

    @property
    def amount(self) -> Decimal:
        return _value(self.after) - _value(self.before)

    @property
    def priced(self) -> bool:
        """Czy wiersz ma wartość po obu stronach, na których w ogóle jest."""
        return all(line is None or line.value is not None for line in (self.before, self.after))

    @property
    def reasons(self) -> list[str]:
        a, b = self.before, self.after
        if a is None or b is None:
            line = self.line
            return [] if line.counted else ["poza zakresem prac"]
        found = []
        if a.counted != b.counted:
            found.append("weszła do zakresu prac" if b.counted else "wypadła z zakresu prac")
        elif not a.counted:
            found.append("poza zakresem prac")
        if a.quantity != b.quantity:
            found.append("inna ilość")
        if a.unit != b.unit:
            found.append("inna jednostka")
        if a.waste != b.waste:
            found.append(f"zapas {number(a.waste)}% → {number(b.waste)}%")
        if a.product != b.product:
            found.append("inny produkt" if a.product and b.product else
                         "wybrano produkt" if b.product else "usunięto wybór produktu")
        if a.price != b.price:
            found.append("inna cena" if None not in (a.price, b.price) else
                         "doszła cena" if a.price is None else "nie ma już ceny")
        if a.vat != b.vat:
            found.append(f"VAT {number(a.vat)}% → {number(b.vat)}%")
        return found


def _value(line: Line | None) -> Decimal:
    return (line and line.value) or Decimal(0)


@dataclass(frozen=True)
class Comparison:
    before: Decimal
    after: Decimal
    differences: list[Difference]  # od największej różnicy w sumie
    unpriced: int  # wiersze bez wartości po którejś stronie, także te bez zmian

    @property
    def amount(self) -> Decimal:
        return self.after - self.before


def compare(before: Lines, after: Lines) -> Comparison:
    pairs = [Difference(k, before.get(k), after.get(k)) for k in dict.fromkeys([*after, *before])]
    changed = [d for d in pairs if d.before is None or d.after is None or _differs(d)]
    return Comparison(
        before=sum(map(_value, before.values()), Decimal(0)),
        after=sum(map(_value, after.values()), Decimal(0)),
        differences=sorted(changed, key=lambda d: (-abs(d.amount), d.line.name, d.line.place)),
        unpriced=sum(not d.priced for d in pairs),
    )


def _differs(d: Difference) -> bool:
    a, b = d.before, d.after
    return any(
        getattr(a, field) != getattr(b, field)
        for field in ("quantity", "unit", "price", "waste", "product", "vat", "counted")
    )


def estimate(state: State) -> Lines:
    """Pozycje kosztorysu z ceną zakupu wybranego produktu."""
    settings = state.get((CompanySettings, "firma")) or CompanySettings()
    lines = {}
    for (kind, id), item in state.items():
        if kind is not Position:
            continue
        match = state.get((Match, id))
        price = match and match.price_id and state.get((Price, match.price_id))
        waste = item.waste
        if waste is None:  # Zapas firmy dotyczy materiału, a nie godzin pracy.
            material = item.kind is PositionKind.MATERIAL
            waste = settings.waste.get(item.category, Decimal(0)) if material else Decimal(0)
        lines[id] = Line(
            name=item.name, unit=item.unit, quantity=item.quantity,
            price=price.net if price else None, place=item.room or item.category.label,
            waste=waste, product=match.product_id if match else None, counted=item.in_scope,
        )
    return lines


def offer_lines(offer: Offer) -> Lines:
    lines, seen = {}, Counter()
    for item in offer.lines:
        # Wiersz bez pozycji, na przykład robociznę, rozpoznaje się po nazwie.
        key = item.position_id or (item.category, item.name, item.unit)
        seen[key] += 1
        lines[key, seen[key]] = Line(
            name=item.name, unit=item.unit, quantity=item.quantity, price=item.price,
            place=item.category.label if item.category else "", vat=item.vat,
        )
    return lines
