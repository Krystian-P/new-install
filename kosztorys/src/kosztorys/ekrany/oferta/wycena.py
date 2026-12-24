"""Liczenie oferty. Same obliczenia na Decimal, bez bazy i bez stron."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Contract,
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
WHOLE = "Całość"  # część oznaczająca całą kategorię
PIECES = {"szt.", "szt", "kpl.", "kpl"}


class Purchase(Contract):
    """Co firma kupuje do jednego wiersza oferty. Klient tego nie widzi."""

    cost: Decimal | None  # za jednostkę; brak oznacza nieznaną cenę
    quantity: Decimal  # z zapasem, za który klient nie płaci

    @property
    def value(self) -> Decimal | None:
        return None if self.cost is None else to_grosz(self.quantity * self.cost)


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


def project_quantity(position: Position) -> Decimal:
    """Ilość dla klienta: z projektu albo wpisana, bez zapasu."""
    return (position.quantity or Decimal(0)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def quantity_with_waste(position: Position, waste: Mapping[Category, Decimal]) -> Decimal:
    """Ilość do kupienia, z zapasem, tak samo jak w Materiałach. Do zamiany na wspólną funkcję rdzenia.

    Zapas firmy dotyczy tylko materiałów mierzonych, a wpisany przy pozycji zawsze.
    Sztuki zaokrąglają się w górę.
    """
    percent = position.waste
    if percent is None:
        measured = position.kind is PositionKind.MATERIAL and position.unit not in PIECES
        percent = waste.get(position.category, Decimal(0)) if measured else Decimal(0)
    value = (position.quantity or Decimal(0)) * (100 + percent) / 100
    if position.unit in PIECES:
        return value.to_integral_value(ROUND_CEILING)
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


class Scope:
    """Kto wykonuje prace. Reguły i nazwy takie same jak na ekranie Zakres.

    Poza ofertą jest tylko to, co robi ktoś inny. Prace nieustalone zostają w sumie.
    """

    def __init__(self, entries: Iterable[ScopeEntry], positions: Iterable[Position]):
        self._saved = {(e.category, _part(e.part)): e.performer for e in entries}
        own = [(p.category, _part(p.part)) for p in positions]
        self._parts = list(dict.fromkeys([*self._saved, *own]))

    def _others(self, part: tuple[Category, str]) -> bool:
        whole = self._saved.get((part[0], WHOLE))
        return self._saved.get(part, whole) is Performer.OTHERS

    def by_others(self, position: Position) -> bool:
        return self._others((position.category, _part(position.part)))

    def includes(self, position: Position) -> bool:
        return position.in_scope and not self.by_others(position)

    def exclusions(self) -> tuple[str, ...]:
        """Czego oferta nie obejmuje."""
        found = []
        for category in Category:
            # Całość na końcu, bo obok innych części oznacza pozostałe prace.
            parts = sorted((p for p in self._parts if p[0] is category), key=lambda p: (p[1] == WHOLE, p[1]))
            out = [name for _, name in filter(self._others, parts)]
            if out and len(out) == len(parts):
                found.append(category.label)
            else:
                found += [f"{category.label}: {_in_sentence(name)}" for name in out]
        return tuple(found)


def _part(text: str) -> str:
    text = " ".join(text.split())
    return WHOLE if text.casefold() in ("", WHOLE.casefold()) else text


def _in_sentence(part: str) -> str:
    if part == WHOLE:
        return "pozostałe prace"
    return part[0].lower() + part[1:] if part[1:2].islower() else part  # „WC” zostaje „WC”


@dataclass(frozen=True)
class Draft:
    """Wiersze oferty z zakupami. Klucz to numer pozycji."""

    lines: tuple[OfferLine, ...]
    purchases: dict[str, Purchase]


def rebuild(
    positions: Iterable[Position],
    scope: Scope,
    waste: Mapping[Category, Decimal],
    live: Mapping[str, Decimal],
    margins: Mapping[Category, Decimal],
    old: Draft = Draft((), {}),
) -> Draft:
    """Wiersze według obecnego kosztorysu.

    Wiersz, który już był, zachowuje swój narzut i VAT. Nowy dostaje narzut kategorii.
    """
    before = {line.position_id: line for line in old.lines if line.position_id}
    lines, purchases = [], {}
    for p in positions:
        quantity = project_quantity(p)
        if not scope.includes(p) or quantity <= 0:
            continue
        line, now = before.get(p.id), live.get(p.id)
        was = old.purchases[p.id].cost if p.id in old.purchases else None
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
        purchases[p.id] = Purchase(cost=cost, quantity=quantity_with_waste(p, waste))
    # Wierszy bez pozycji nie ma z czym porównać, więc zostają.
    return Draft((*lines, *(line for line in old.lines if not line.position_id)), purchases)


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
    same = {i for i in both if before[i].quantity == after[i].quantity}
    was, now = old.purchases, new.purchases
    counts = (
        ("nowe pozycje", len(after.keys() - before.keys())),
        ("pozycje, które wypadły", len(before.keys() - after.keys())),
        ("inne ilości", len(both - same)),
        ("inne ceny zakupu", sum(was[i].cost != now[i].cost for i in both)),
        ("inny zapas", sum(was[i].quantity != now[i].quantity for i in same)),
        ("inne nazwy albo jednostki", sum(
            (before[i].name, before[i].unit, before[i].category)
            != (after[i].name, after[i].unit, after[i].category) for i in both
        )),
    )
    return [f"{label}: {count}" for label, count in counts if count]
