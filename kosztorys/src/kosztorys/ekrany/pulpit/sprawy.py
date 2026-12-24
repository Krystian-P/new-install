"""Co czeka na ruch: nierozstrzygnięte sprawy i nieaktualne ceny."""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date

from kosztorys.contracts import (
    CompanySettings,
    Investment,
    InvestmentStatus,
    Issue,
    IssueStatus,
    Match,
    Position,
    Price,
    Product,
)
from kosztorys.ekrany.pulpit.lista import urgency
from kosztorys.repository import Repository

# Termin ważności ceny można ustawić zasadą firmy o tym identyfikatorze, w dniach.
MAX_AGE_RULE, DEFAULT_MAX_AGE = "waznosc-ceny", 90


def open_issues(
    investments: Iterable[Investment], issues: Iterable[Issue], today: date
) -> list[Issue]:
    """Najpierw nowe, bo zapytane czekają na kogoś innego. Przegrane pomija."""
    active = {i.id: i for i in investments if i.status is not InvestmentStatus.LOST}
    return sorted(
        (i for i in issues
         if i.status is not IssueStatus.RESOLVED and i.investment_id in active),
        key=lambda i: (i.status is not IssueStatus.NEW, urgency(active[i.investment_id], today)),
    )


def price_max_age(data: Repository) -> int:
    settings = data.get(CompanySettings, "firma")
    rules = settings.rules if settings else ()
    return next((int(r.value) for r in rules if r.id == MAX_AGE_RULE), DEFAULT_MAX_AGE)


@dataclass
class Place:
    """Gdzie użyto ceny: inwestycja i pozycje z jej zakresu."""

    investment: Investment
    positions: list[Position] = field(default_factory=list)


@dataclass
class StalePrice:
    price: Price
    places: list[Place]
    product: Product | None = None


def stale_prices(data: Repository, today: date, max_age: int) -> list[StalePrice]:
    """Ceny starsze niż `max_age` dni, od najstarszej.

    Pomija wygrane i przegrane, bo ich wycena jest już zamknięta.
    """
    closed = (InvestmentStatus.WON, InvestmentStatus.LOST)
    active = {i.id: i for i in data.all(Investment) if i.status not in closed}
    matches = [m for m in data.all(Match) if m.price_id and m.investment_id in active]
    if not matches:
        return []
    old = {p.id: p for p in data.all(Price) if (today - p.valid_on).days > max_age}
    matches = [m for m in matches if m.price_id in old]
    if not matches:
        return []
    positions = {(p.investment_id, p.id): p for p in data.all(Position) if p.in_scope}
    used: dict[str, dict[int, Place]] = {}
    for match in matches:
        if position := positions.get((match.investment_id, match.position_id)):
            places = used.setdefault(match.price_id, {})
            place = places.setdefault(
                match.investment_id, Place(active[match.investment_id])
            )
            place.positions.append(position)
    found = [
        StalePrice(
            old[id],
            sorted(places.values(), key=lambda p: urgency(p.investment, today)),
        )
        for id, places in used.items()
    ]
    return sorted(found, key=lambda s: s.price.valid_on)


def with_products(data: Repository, prices: list[StalePrice]) -> list[StalePrice]:
    """Dokłada produkty. Kilka czyta pojedynczo, bo katalog może być duży."""
    if len(prices) <= 20:
        return [replace(s, product=data.get(Product, s.price.product_id)) for s in prices]
    products = {p.id: p for p in data.all(Product)}
    return [replace(s, product=products.get(s.price.product_id)) for s in prices]
