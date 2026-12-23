"""Wiersze tabeli: co widać przy pozycji i jak są pogrupowane."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Match,
    Position,
    PositionKind,
    Price,
    Product,
)
from kosztorys.repository import Repository

PIECES = {"szt.", "szt", "kpl.", "kpl"}
GROUPINGS = {"kategoria": "Kategorie", "pomieszczenie": "Pomieszczenia", "kondygnacja": "Kondygnacje"}
FILTERS = {
    "": "Wszystkie pozycje",
    "szacunek": "Same szacunki",
    "reczne": "Zmienione albo dopisane ręcznie",
    "bez-ilosci": "Bez ilości",
    "bez-produktu": "Materiały bez produktu",
    "robota": "Robota i sprzęt",
    "poza": "Poza naszym zakresem",
}


@dataclass(frozen=True)
class Row:
    position: Position
    waste: Decimal  # procent, który obowiązuje
    product: Product | None = None
    price: Price | None = None
    approved_by: str | None = None

    @property
    def own(self) -> bool:
        """Dopisana przez użytkownika, więc program jej nie policzy ani nie przywróci."""
        return self.position.certainty is Certainty.MANUAL

    @property
    def certainty(self) -> Certainty:
        return self.position.certainty if self.position.entered is None else Certainty.MANUAL

    @property
    def total(self) -> Decimal | None:
        if self.position.quantity is None:
            return None
        return rounded(self.position.quantity * (100 + self.waste) / 100, self.position.unit)

    @property
    def flags(self) -> list[str]:
        """Wartości filtra „Pokaż”, do których pasuje wiersz."""
        p = self.position
        return [
            name
            for name, fits in {
                "szacunek": self.certainty is Certainty.ESTIMATED,
                "reczne": self.certainty is Certainty.MANUAL,
                "bez-ilosci": p.quantity is None,
                "bez-produktu": p.kind is PositionKind.MATERIAL and self.product is None,
                "robota": p.kind is not PositionKind.MATERIAL,
                "poza": not p.in_scope,
            }.items()
            if fits
        ]

    @property
    def text(self) -> str:
        """Wszystko, po czym można znaleźć wiersz."""
        p, product = self.position, self.product
        words = [p.name, p.category.label, p.part, p.kind, p.room, p.floor, *p.attributes.values()]
        if product:
            words += [product.name, product.producer, product.code]
        return " ".join(words)


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    rows: list[Row]


def rounded(value: Decimal, unit: str) -> Decimal:
    """Sztuki w górę do całych, reszta do dwóch miejsc."""
    if unit in PIECES:
        return value.to_integral_value(ROUND_CEILING)
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def company_waste(position: Position, settings: CompanySettings) -> Decimal:
    """Zapas z ustawień firmy.

    Dotyczy materiałów na metry, litry i tym podobne. Inaczej jedna pompa ciepła
    z zapasem 5% zmieniłaby się w dwie.
    """
    if position.kind is not PositionKind.MATERIAL or position.unit in PIECES:
        return Decimal(0)
    return settings.waste.get(position.category, Decimal(0))


def make_rows(data: Repository, investment_id: int, positions: Iterable[Position]) -> list[Row]:
    settings = data.get(CompanySettings, "firma") or CompanySettings()
    matches = {m.position_id: m for m in data.all(Match, investment_id)}
    products = {p.id: p for p in data.all(Product)} if matches else {}
    prices = {p.id: p for p in data.all(Price)} if matches else {}
    rows = []
    for p in positions:
        match = matches.get(p.id)
        rows.append(Row(
            position=p,
            waste=company_waste(p, settings) if p.waste is None else p.waste,
            product=products.get(match.product_id) if match else None,
            price=prices.get(match.price_id) if match else None,
            approved_by=match.approved_by if match else None,
        ))
    return rows


def make_groups(rows: list[Row], grouping: str) -> list[Group]:
    found: dict[str, list[Row]] = {}
    for row in rows:
        p = row.position
        match grouping:
            case "pomieszczenie":
                label = ", ".join(filter(None, (p.floor, p.room))) if p.room else ""
            case "kondygnacja":
                label = p.floor
            case _:
                label = p.category.label
        found.setdefault(label, []).append(row)
    labels = list(found)
    if grouping == "kategoria":
        order = [c.label for c in Category]
        labels.sort(key=order.index)
    elif grouping == "pomieszczenie":
        labels.sort()
    labels.sort(key=lambda label: not label)  # bez przypisania na końcu
    none = {"pomieszczenie": "Bez pomieszczenia", "kondygnacja": "Bez kondygnacji"}
    return [Group(label, label or none[grouping], found[label]) for label in labels]


def parse_number(text: str, signed: bool = False) -> Decimal | None:
    """„1 234,5” -> 1234.5, a pusty tekst -> None. Błąd ma treść dla użytkownika."""
    text = re.sub(r"\s", "", text).replace(",", ".").replace("−", "-")
    if not text:
        return None
    sign = "[+-]?" if signed else ""
    if not re.fullmatch(sign + r"[0-9]{1,7}(\.[0-9]{1,2})?", text):
        raise ValueError(
            "Wpisz liczbę, na przykład 12,5. Może mieć najwyżej dwa miejsca po przecinku."
        )
    return Decimal(text)
