"""Który produkt pasuje do pozycji, ile go kupić i ile to kosztuje."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from functools import lru_cache

from kosztorys.contracts import (
    Category,
    CompanySettings,
    DrawingElement,
    Investment,
    Match,
    Position,
    PositionKind,
    Price,
    Product,
)
from kosztorys.heating_materials import cut_plan
from kosztorys.repository import Repository

# Termin ważności ceny ustala zasada firmy o tym identyfikatorze, w dniach.
MAX_AGE_RULE, DEFAULT_MAX_AGE = "waznosc-ceny", 90
PIECES = {"szt", "kpl"}

_NUMBER = r"\d+(?:[.,]\d+)?"
_OUTLETS = re.compile(r"(\d+)\s*(?:wyjsc|wyjscia|obieg)")
# „Rura 16 x 2,0”, ale nie „Rura 110 x 2 m”, bo tam druga liczba jest długością.
_PIPE = re.compile(rf"^(?:rura|sonda)\b.*?\b({_NUMBER})\s*x\s*({_NUMBER})(?![\d.,])(?!\s*m\b)")
_DIAMETER = re.compile(rf"^(?:rura|sonda|kolano|trojnik|otulina|wywiewka)\b\D*({_NUMBER})")


@lru_cache(50_000)
def fold(text: str) -> str:
    """Małe litery bez polskich znaków, do porównywania."""
    text = unicodedata.normalize("NFKD", text.lower().replace("ł", "l"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


@lru_cache(4096)
def _value(text: str) -> Decimal | str:
    text = fold(str(text))
    return Decimal(text.replace(",", ".")) if re.fullmatch(_NUMBER, text) else text


@lru_cache(4096)
def _unit(text: str) -> str:
    return fold(text).rstrip(".")


def _sizes(item: Position | Product) -> dict[str, tuple[str, str]]:
    """Cechy do porównania: klucz -> (nazwa, wartość). Podane wprost wygrywają z nazwą."""
    return _read_sizes(item.name, tuple(item.attributes.items()), isinstance(item, Position))


# Katalog ma tysiące produktów, a każdy porównuje się z wieloma pozycjami.
@lru_cache(50_000)
def _read_sizes(
    name: str, attributes: tuple[tuple[str, str], ...], is_position: bool
) -> dict[str, tuple[str, str]]:
    name, found = fold(name), {}
    if match := _PIPE.search(name):
        found = {"srednica": ("średnica", match[1]), "scianka": ("ścianka", match[2])}
    elif is_position and (match := _DIAMETER.search(name)):
        found = {"srednica": ("średnica", match[1])}
    if match := _OUTLETS.search(name):
        found["wyjscia"] = ("wyjścia", match[1])
    for key, value in attributes:
        label = re.sub(r"\s*\[.*?\]", "", key).strip()  # „średnica [mm]” to też średnica
        if fold(label) != "rodzaj" and str(value).strip():
            found[fold(label)] = (label, str(value))
    return found


@lru_cache(50_000)
def _first_word(name: str) -> str:
    return (re.findall(r"\w+", fold(name)) or [""])[0]


def _kinds(item: Position | Product) -> frozenset[str]:
    """Rodzaj rzeczy, na przykład „rura”. Silnik podaje go w identyfikatorze pozycji."""
    if kind := next((v for k, v in item.attributes.items() if fold(k) == "rodzaj"), ""):
        return frozenset({fold(kind)})
    kinds = {_first_word(item.name)}
    if isinstance(item, Position) and (
        match := re.match(rf"{item.category}[^a-z0-9]+([a-z]+)", item.id)
    ):
        kinds.add(match[1])
    return frozenset(kinds)


def signature(position: Position) -> tuple:
    """Pozycje o tym samym podpisie potrzebują tego samego produktu."""
    sizes = frozenset((key, _value(value)) for key, (_, value) in _sizes(position).items())
    return position.category, fold(position.name), _unit(position.unit), sizes


def with_waste(position: Position, settings: CompanySettings) -> tuple[Decimal, Decimal | None]:
    """Zapas w procentach i ilość z tym zapasem. Tak samo liczy ekran Materiały.

    Zapas z ustawień firmy dotyczy tylko materiałów mierzonych, bo 5% od jednego
    rozdzielacza dałoby dwa. Wpisany przy pozycji działa zawsze.
    """
    pieces = _unit(position.unit) in PIECES
    waste = position.waste
    if waste is None:
        measured = position.kind is PositionKind.MATERIAL and not pieces
        waste = settings.waste.get(position.category, Decimal(0)) if measured else Decimal(0)
    if position.quantity is None:
        return waste, None
    amount = position.quantity * (100 + waste) / 100
    if pieces:
        return waste, amount.to_integral_value(ROUND_CEILING)
    return waste, amount.quantize(Decimal("0.01"), ROUND_HALF_UP)


@dataclass(frozen=True)
class Fit:
    problems: tuple[str, ...]  # niezgodności, o których trzeba ostrzec
    unknown: tuple[str, ...]  # cechy, których katalog nie podaje


def fit(position: Position, product: Product) -> Fit:
    problems, unknown = [], []
    if product.category != position.category:
        problems.append(f"Produkt jest z innej kategorii: {product.category.label}.")
    if _kinds(position).isdisjoint(_kinds(product)):
        problems.append("To może być inny rodzaj produktu.")
    offered = _sizes(product)
    for key, (label, wanted) in _sizes(position).items():
        if key not in offered:
            unknown.append(label)
        elif _value(offered[key][1]) != _value(wanted):
            problems.append(
                f"Nie zgadza się {label}: pozycja ma {wanted}, a produkt {offered[key][1]}."
            )
    if _unit(product.unit) != _unit(position.unit):
        problems.append(
            f"Inna jednostka: pozycja jest w {position.unit}, a produkt w {product.unit}. "
            "Program nie policzy, ile kupić."
        )
    return Fit(tuple(problems), tuple(unknown))


@dataclass(frozen=True)
class Purchase:
    """Ile kupić na wszystkie podane pozycje razem."""

    needed: Decimal  # z zapasem
    packages: int
    package: Decimal
    unit: str
    note: str = ""

    @property
    def bought(self) -> Decimal:
        return self.packages * self.package


@dataclass(frozen=True)
class Pick:
    product: Product
    price: Price | None


@dataclass(frozen=True)
class Offered:
    """Produkt do wyboru razem ze wszystkim, co pokazuje jego karta."""

    pick: Pick
    fit: Fit
    prices: list[Price]
    purchase: Purchase | None
    cost: Decimal | None
    together: int  # na ile pozycji liczony jest zakup
    remembered: str = ""  # skąd program zna ten wybór


@dataclass(frozen=True)
class Side:
    """Jeden materiał w jednym z porównywanych systemów."""

    products: tuple[Product, ...]
    cost: Decimal | None
    note: str = ""


class Work:
    """Katalog i dobór jednej inwestycji, wczytane na czas jednego żądania."""

    def __init__(self, data: Repository, investment: Investment, today: date):
        self.today = today
        self._data = data
        self._investment = investment
        self.settings = data.get(CompanySettings, "firma") or CompanySettings()
        self._max_age = next(
            (int(r.value) for r in self.settings.rules if r.id == MAX_AGE_RULE), DEFAULT_MAX_AGE
        )
        self.products = {p.id: p for p in data.all(Product)}
        self._prices = defaultdict(list)
        for price in data.all(Price):
            self._prices[price.product_id].append(price)
        self._by_kind = defaultdict(list)
        for product in self.products.values():
            for kind in _kinds(product):
                self._by_kind[product.category, kind].append(product)
        self.positions = [
            p for p in data.all(Position, investment.id) if p.kind is PositionKind.MATERIAL
        ]
        self.matches = {m.position_id: m for m in data.all(Match, investment.id)}
        self._loops = {
            e.id: Decimal(str(e.dimensions["długość [m]"]))
            for e in data.all(DrawingElement, investment.id)
            if e.kind == "pętla" and "długość [m]" in e.dimensions
        }
        self._history: dict[tuple, dict[str, str]] | None = None
        self._users = defaultdict(list)
        for position in self.positions:
            if position.in_scope and (match := self.matches.get(position.id)):
                self._users[match.product_id].append(position)
        self._fitting: dict[tuple, list[Product]] = {}

    # Ceny

    def outdated(self, price: Price) -> bool:
        return (self.today - price.valid_on).days > self._max_age

    def prices(self, product: Product) -> list[Price]:
        """Najnowsza cena od każdego dostawcy, najpierw aktualne i tanie."""
        known = self._prices[product.id]
        newest = {}
        for price in sorted(known, key=lambda p: p.valid_on):
            # Cena z przyszłą datą liczy się tylko wtedy, gdy nie ma innej.
            if price.valid_on <= self.today or price.supplier not in newest:
                newest[price.supplier] = price
        return sorted(newest.values(), key=lambda p: (self.outdated(p), p.net))

    def pick(self, product: Product, price_id: str | None = None) -> Pick:
        price = next((p for p in self._prices[product.id] if p.id == price_id), None)
        return Pick(product, price or next(iter(self.prices(product)), None))

    def chosen(self, position: Position) -> Pick | None:
        """Zapisany dobór. Nie zmienia ceny, którą ktoś wybrał."""
        match = self.matches.get(position.id)
        product = match and self.products.get(match.product_id)
        if not product:
            return None
        price = next((p for p in self._prices[product.id] if p.id == match.price_id), None)
        return Pick(product, price)

    # Ilości

    def waste(self, position: Position) -> Decimal:
        return with_waste(position, self.settings)[0]

    def need(self, position: Position) -> Decimal | None:
        return with_waste(position, self.settings)[1]

    def purchase(self, product: Product, positions: Iterable[Position]) -> Purchase | None:
        positions = [p for p in positions if p.quantity is not None]
        if not positions or any(_unit(p.unit) != _unit(product.unit) for p in positions):
            return None
        needed = sum((self.need(p) for p in positions), Decimal(0))
        package = product.package if product.package > 0 else Decimal(1)
        packages = int((needed / package).to_integral_value(ROUND_CEILING))
        note = ""
        # Pętli nie łączy się w podłodze, więc końcówki zwojów mogą zostać.
        loops = [
            self._loops[s.element_id]
            for p in positions if p.entered is None and p.category is Category.HEATING
            for s in p.sources if s.element_id in self._loops
        ]
        if loops and package > 1:
            if max(loops) > package:
                note = "Najdłuższa pętla nie mieści się w jednym zwoju."
            elif (coils := len(cut_plan(loops, (package,)))) > packages:
                packages, note = coils, "Doliczono końcówki zwojów, bo pętli nie łączy się w podłodze."
        return Purchase(needed, packages, package, product.unit, note)

    def costs(self, picks: dict[str, Pick]) -> dict[str, Decimal | None]:
        """Koszt każdej pozycji. Opakowania liczą się razem dla całego produktu."""
        by_id = {p.id: p for p in self.positions}
        groups = defaultdict(list)
        for id, pick in picks.items():
            groups[pick.product.id].append(by_id[id])
        result = {}
        for product_id, positions in groups.items():
            purchase = self.purchase(self.products[product_id], positions)
            for position in positions:
                price, need = picks[position.id].price, self.need(position)
                if purchase is None or price is None or need is None:
                    result[position.id] = None
                elif not purchase.needed:
                    result[position.id] = Decimal(0)
                else:
                    share = need / purchase.needed
                    result[position.id] = share * purchase.bought * price.net
        return result

    # Podpowiedzi

    def remembered(self, position: Position) -> dict[str, str]:
        """Zatwierdzone wcześniej produkty dla takiej samej pozycji, od najświeższych."""
        if self._history is None:
            self._history = defaultdict(dict)
            names = {i.id: i.name for i in self._data.all(Investment)}
            approved = [
                m for m in self._data.all(Match) if m.approved_by and m.product_id in self.products
            ]
            positions = {(p.investment_id, p.id): p for p in self._data.all(Position)} if approved else {}
            here = self._investment.id
            approved.sort(key=lambda m: (m.investment_id == here, m.investment_id), reverse=True)
            for match in approved:
                if known := positions.get((match.investment_id, match.id)):
                    where = "w tej inwestycji" if match.investment_id == here else names[match.investment_id]
                    self._history[signature(known)].setdefault(match.product_id, where)
        return self._history.get(signature(position), {})

    def fitting(self, position: Position) -> list[Product]:
        kinds = _kinds(position)
        key = position.category, _unit(position.unit), kinds, signature(position)[-1]
        if key not in self._fitting:
            found = {
                p.id: p for kind in kinds for p in self._by_kind.get((position.category, kind), ())
            }
            self._fitting[key] = [p for p in found.values() if not fit(position, p).problems]
        return self._fitting[key]

    def twins(self, position: Position) -> list[Position]:
        """Takie same pozycje w zakresie, które nie mają zatwierdzonego produktu."""
        same = signature(position)
        return [
            p for p in self.positions
            if p.id != position.id and p.in_scope and signature(p) == same
            and not ((m := self.matches.get(p.id)) and m.approved_by)
        ]

    def users(self, product: Product) -> list[Position]:
        """Pozycje w zakresie, które mają już ten produkt."""
        return self._users.get(product.id, [])

    def _offered(self, position: Position, product: Product, together: list[Position]) -> Offered:
        pick = self.pick(product)
        everyone = {p.id: p for p in [position, *together, *self.users(product)]}
        purchase = self.purchase(product, everyone.values())
        cost = purchase.bought * pick.price.net if purchase and pick.price else None
        return Offered(
            pick, fit(position, product), self.prices(product), purchase, cost, len(everyone),
            self.remembered(position).get(product.id, ""),
        )

    def proposals(self, position: Position) -> list[Offered]:
        """Najpierw wybierane wcześniej, potem w pełni zgodne i najtańsze.

        Niezgodny produkt trafia tu tylko wtedy, gdy ktoś go kiedyś zatwierdził, i jest na końcu.
        """
        before = list(self.remembered(position))
        products = {p.id: p for p in self.fitting(position)}
        products |= {id: self.products[id] for id in before}
        together = self.twins(position)
        offered = [self._offered(position, p, together) for p in products.values()]
        return sorted(offered, key=lambda o: (
            bool(o.fit.problems), before.index(o.pick.product.id) if o.remembered else len(before),
            len(o.fit.unknown), o.cost is None, o.cost or 0, o.pick.product.name,
        ))

    def search(self, position: Position, text: str, limit: int) -> tuple[list[Offered], int]:
        """Pierwsze wyniki i liczba wszystkich."""
        words = fold(text).split()
        found = [
            p for p in self.products.values()
            if all(w in fold(f"{p.name} {p.producer} {p.code}") for w in words)
        ]
        found.sort(key=lambda p: (len(fit(position, p).problems), p.name))
        together = self.twins(position)
        return [self._offered(position, p, together) for p in found[:limit]], len(found)

    # Systemy

    def groups(self, category: Category) -> list[list[Position]]:
        """Pozycje kategorii w zakresie, takie same razem."""
        found = defaultdict(list)
        for position in self.positions:
            if position.category is category and position.in_scope:
                found[signature(position)].append(position)
        return list(found.values())

    def producers(self, category: Category) -> list[str]:
        return sorted({
            product.producer
            for group in self.groups(category)
            for product in self.fitting(group[0])
            if product.producer
        }, key=fold)

    def system(self, category: Category, producer: str) -> dict[str, Pick]:
        """Dobór dla całej kategorii: obecny (pusta nazwa) albo od jednego producenta."""
        picks = {}
        for group in self.groups(category):
            current = {p.id: pick for p in group if (pick := self.chosen(p))}
            if not producer:
                picks |= current
                continue
            best = None
            for position in group:
                mine = current.get(position.id)
                if mine and mine.product.producer == producer and not fit(position, mine.product).problems:
                    picks[position.id] = mine  # Ktoś już wybrał coś od tego producenta.
                    continue
                best = best or self._best(group, producer)
                if best:
                    picks[position.id] = best
        return picks

    def _best(self, group: list[Position], producer: str) -> Pick | None:
        before = list(self.remembered(group[0]))
        options = []
        for product in self.fitting(group[0]):
            if product.producer != producer:
                continue
            pick, purchase = self.pick(product), self.purchase(product, group)
            cost = purchase.bought * pick.price.net if purchase and pick.price else None
            options.append((
                before.index(product.id) if product.id in before else len(before),
                len(fit(group[0], product).unknown), cost is None, cost or 0, product.id, pick,
            ))
        return min(options, key=lambda o: o[:-1])[-1] if options else None

    def side(self, group: list[Position], picks: dict[str, Pick], costs: dict) -> Side:
        products = {picks[p.id].product.id: picks[p.id].product for p in group if p.id in picks}
        note = ""
        if not products:
            note = "brak produktu"
        elif any(p.id not in picks for p in group):
            note = "część pozycji bez produktu"
        elif any(p.quantity is None for p in group):
            note = "brak ilości"
        elif any(picks[p.id].price is None for p in group):
            note = "brak ceny"
        elif any(costs[p.id] is None for p in group):
            note = "inna jednostka"
        cost = None if note else sum((costs[p.id] for p in group), Decimal(0))
        return Side(tuple(products.values()), cost, note)
