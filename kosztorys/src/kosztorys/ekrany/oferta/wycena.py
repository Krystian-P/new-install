"""Liczenie oferty. Same obliczenia na Decimal, bez bazy i bez stron."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Match,
    OfferLine,
    Performer,
    Position,
    PositionKind,
    Price,
    Product,
    ScopeEntry,
)

GROSZ = Decimal("0.01")
DEFAULT_VAT = Decimal(8)
RATE = "stawka"  # atrybut pozycji: identyfikator stawki z ustawień firmy
WHOLE = "Całość"

Costs = Mapping[str, Decimal | None]


def to_grosz(value: Decimal) -> Decimal:
    return value.quantize(GROSZ, ROUND_HALF_UP)


def net(line: OfferLine) -> Decimal:
    return to_grosz(line.quantity * line.price)


def sale_price(cost: Decimal, margin: Decimal) -> Decimal:
    return to_grosz(cost * (100 + margin) / 100)


def margin_of(line: OfferLine, cost: Decimal | None) -> Decimal | None:
    """Narzut w procentach, policzony z ceny sprzedaży i ceny zakupu."""
    return (line.price / cost - 1) * 100 if cost else None


@dataclass(frozen=True)
class VatRow:
    rate: Decimal
    net: Decimal
    vat: Decimal

    @property
    def gross(self) -> Decimal:
        return self.net + self.vat


@dataclass(frozen=True)
class Totals:
    """Sumy jak na fakturze: VAT od sumy netto w każdej stawce."""

    rows: tuple[VatRow, ...]

    @property
    def net(self) -> Decimal:
        return sum((r.net for r in self.rows), Decimal(0))

    @property
    def vat(self) -> Decimal:
        return sum((r.vat for r in self.rows), Decimal(0))

    @property
    def gross(self) -> Decimal:
        return self.net + self.vat


def totals(lines: Iterable[OfferLine]) -> Totals:
    by_rate: dict[Decimal, Decimal] = {}
    for line in lines:
        by_rate[line.vat] = by_rate.get(line.vat, Decimal(0)) + net(line)
    return Totals(tuple(
        VatRow(rate, value, to_grosz(value * rate / 100)) for rate, value in sorted(by_rate.items())
    ))


def purchase_costs(
    positions: Iterable[Position],
    matches: Iterable[Match],
    products: Iterable[Product],
    prices: Iterable[Price],
    settings: CompanySettings,
) -> dict[str, Decimal]:
    """Koszt jednostki każdej pozycji, dla której jest znany."""
    matches = {m.position_id: m for m in matches}
    products = {p.id: p for p in products}
    prices = {p.id: p for p in prices}
    found = {}
    for position in positions:
        if position.kind is PositionKind.MATERIAL:
            match = matches.get(position.id)
            product = products.get(match.product_id) if match else None
            price = prices.get(match.price_id) if match else None
            # Ceny za sztukę nie wolno pomnożyć przez metry.
            if product and price and price.product_id == product.id and product.unit == position.unit:
                found[position.id] = price.net
            continue
        for rate in settings.rates:
            wanted = position.attributes.get(RATE)
            fits = rate.id == wanted if wanted else rate.name == position.name
            if fits and rate.kind is position.kind and rate.unit == position.unit:
                found[position.id] = rate.price
                break
    return found


def exclusions(positions: Iterable[Position], scope: Iterable[ScopeEntry]) -> tuple[str, ...]:
    """Czego oferta nie obejmuje: prace innych, nieustalone i pozycje spoza zakresu."""
    positions = list(positions)
    performers = {(e.category, e.part): e.performer for e in scope}
    offered = {(p.category, p.part) for p in positions if in_offer(p, performers)}
    names = []
    for (category, part), performer in performers.items():
        if performer is Performer.OTHERS or (
            performer is Performer.UNKNOWN and (category, part) not in offered
        ):
            names.append(category.label if part in ("", WHOLE) else f"{category.label}: {part}")
    for p in positions:
        if not p.in_scope and performers.get((p.category, p.part)) is not Performer.OTHERS:
            names.append(f"{p.category.label}: {p.name}")
    return tuple(dict.fromkeys(names))


def in_offer(position: Position, performers: Mapping[tuple[Category, str], Performer]) -> bool:
    others = performers.get((position.category, position.part)) is Performer.OTHERS
    return position.in_scope and not others


@dataclass(frozen=True)
class Draft:
    """Wiersze oferty z cenami zakupu. Klucz to numer pozycji."""

    lines: tuple[OfferLine, ...]
    costs: dict[str, Decimal | None]


def rebuild(
    positions: Iterable[Position],
    scope: Iterable[ScopeEntry],
    live: Costs,
    margins: Mapping[Category, Decimal],
    old: Draft = Draft((), {}),
) -> Draft:
    """Wiersze według obecnego kosztorysu.

    Wiersz, który już był, zachowuje swój narzut i VAT. Nowy dostaje narzut kategorii.
    """
    performers = {(e.category, e.part): e.performer for e in scope}
    before = {line.position_id: line for line in old.lines if line.position_id}
    lines, costs = [], {}
    for p in positions:
        quantity = (p.quantity or Decimal(0)).quantize(Decimal("0.001"), ROUND_HALF_UP)
        if not in_offer(p, performers) or quantity <= 0:
            continue
        line, was, now = before.get(p.id), old.costs.get(p.id), live.get(p.id)
        cost = was if now is None else now
        margin = margins.get(p.category, Decimal(0))
        if line is None or (line.price == 0 and was is None):
            price = Decimal(0) if cost is None else sale_price(cost, margin)
        elif not was or cost == was:
            price = line.price
        elif line.price == sale_price(was, margin):
            price = sale_price(cost, margin)
        else:  # Własny narzut tego wiersza.
            price = to_grosz(line.price * cost / was)
        lines.append(OfferLine(
            position_id=p.id, category=p.category,
            name=f"{p.name}, {p.room}" if p.room else p.name,
            quantity=quantity, unit=p.unit, price=price,
            vat=line.vat if line else _usual_vat(old.lines, p.category),
        ))
        costs[p.id] = cost
    # Wierszy bez pozycji nie ma z czym porównać, więc zostają.
    return Draft((*lines, *(line for line in old.lines if not line.position_id)), costs)


def _usual_vat(lines: Iterable[OfferLine], category: Category) -> Decimal:
    lines = list(lines)
    rates = Counter(line.vat for line in lines if line.category is category)
    rates = rates or Counter(line.vat for line in lines)
    return rates.most_common(1)[0][0] if rates else DEFAULT_VAT


def differences(old: Draft, new: Draft) -> list[str]:
    """Co się zmieniło w kosztorysie od ostatniego przeliczenia oferty."""
    before = {line.position_id: line for line in old.lines if line.position_id}
    after = {line.position_id: line for line in new.lines if line.position_id}
    both = before.keys() & after.keys()
    counts = (
        ("nowe pozycje", len(after.keys() - before.keys())),
        ("pozycje, które wypadły", len(before.keys() - after.keys())),
        ("inne ilości", sum(before[i].quantity != after[i].quantity for i in both)),
        ("inne ceny zakupu", sum(old.costs.get(i) != new.costs.get(i) for i in both)),
        ("inne nazwy albo jednostki", sum(
            (before[i].name, before[i].unit, before[i].category)
            != (after[i].name, after[i].unit, after[i].category) for i in both
        )),
    )
    return [f"{label}: {count}" for label, count in counts if count]
