"""Wyszukiwanie w katalogu.

Wczytanie dziesięciu tysięcy produktów z cenami trwa około sekundy, więc gotowy
indeks zostaje w pamięci. Przed każdym użyciem krótkie zapytanie sprawdza, czy
produkty albo ceny się zmieniły, także przez import z pominięciem `Repository`.
"""

import re
import unicodedata
from collections import defaultdict
from copy import copy
from dataclasses import dataclass
from datetime import date
from threading import Lock

from fastapi import Request

from kosztorys.contracts import Category, Price, Product
from kosztorys.repository import Repository
from kosztorys.rules import is_older
from kosztorys.sample import SampleRepository

# Atrybuty produktu, po których można filtrować. Rodzaj zapisuje wczytywanie cenników.
SYSTEM = "system"
KIND = "rodzaj"
# Cenniki zapisują rodzaj bez polskich liter.
_KIND_LABELS = {
    "zlaczka": "złączka", "silownik": "siłownik", "skrzynka": "skrzynka połączeniowa",
    "tasma": "taśma brzegowa",
}

_DECIMAL = re.compile(r"(\d)[.,](\d+)")
_TIMES = re.compile(r"(?<=\d)\s*[x×*]\s*(?=\d)")
_DIAMETER = re.compile(r"\b(?:fi|dn)\s*(?=\d)|[øØ⌀φ]")
_WORD = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_ENDING = re.compile(r"[aeiouy]+$")


def kind_label(kind: str) -> str:
    return _KIND_LABELS.get(kind, kind)


def simplify(text: str) -> str:
    """„Rura Ø16 × 2,0” -> „rura 16x2”. Bez wielkich i polskich liter."""
    text = _DIAMETER.sub(" ", text.lower()).replace("ł", "l")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _DECIMAL.sub(lambda m: f"{m[1]}.{m[2]}".rstrip("0").rstrip("."), text)
    return _TIMES.sub("x", text)


def _searchable(product: Product) -> str:
    """Słowa produktu, każde po spacji, bo szuka się od początku słowa."""
    attributes = [part for pair in product.attributes.items() for part in pair]
    text = simplify(
        " ".join([product.name, product.code, product.producer, product.category.label, *attributes,
                  kind_label(product.attributes.get(KIND, ""))])
    )
    words = _WORD.findall(text)
    # „pe-rt” znajduje się też jako „pert”, a „16x2” jako „2”.
    words += [re.sub(r"[^a-z0-9.]", "", w) for w in text.split() if re.search(r"[-/]", w)]
    words += [part for w in words if re.fullmatch(r"[\d.]+(x[\d.]+)+", w) for part in w.split("x")]
    return " " + " ".join(dict.fromkeys(words))


def query_words(text: str) -> list[str]:
    words = _WORD.findall(simplify(text))
    # „rury” ma znaleźć „rura”, a „zawory” „zawór”.
    return [" " + (_ENDING.sub("", w) if w.isalpha() and len(w) > 3 else w) for w in words]


def _natural(text: str) -> list:
    """Kolejność, w której 16 jest przed 110."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p) for p in re.split(r"(\d+)", simplify(text))]


@dataclass(frozen=True)
class Offer:
    """Aktualny wpis jednego dostawcy."""

    price: Price
    stale: bool


class Index:
    def __init__(self, products: list[Product], prices: list[Price]):
        entries = sorted(products, key=lambda p: (_natural(p.name), p.producer, p.id))
        self._entries = [(p, _searchable(p)) for p in entries]
        self.products = {p.id: p for p in entries}
        self.producers = sorted({p.producer for p in products if p.producer}, key=_natural)
        self.systems, self.kinds = (
            sorted({value for p in products if (value := p.attributes.get(name))}, key=_natural)
            for name in (SYSTEM, KIND)
        )
        self._set_prices(prices)

    def with_prices(self, prices: list[Price]) -> "Index":
        """Te same produkty z nowymi cenami. Bez ponownego układania produktów."""
        index = copy(self)
        index._set_prices(prices)
        return index

    def _set_prices(self, prices: list[Price]) -> None:
        self.prices: dict[str, list[Price]] = defaultdict(list)
        for price in prices:
            self.prices[price.product_id].append(price)
        for found in self.prices.values():
            found.sort(key=lambda p: p.valid_on, reverse=True)
        self.suppliers = sorted({p.supplier for p in prices}, key=_natural)
        self.origins = sorted({p.origin for p in prices if p.origin}, key=_natural)

    def search(
        self, text: str, producer: str = "", system: str = "", kind: str = "", only=None
    ) -> list[Product]:
        """Produkty pasujące do wszystkich słów. `only` to dodatkowy warunek."""
        words = query_words(text)
        found = [
            p for p, searchable in self._entries
            if all(w in searchable for w in words)
            and (not producer or p.producer == producer)
            and (not system or p.attributes.get(SYSTEM) == system)
            and (not kind or p.attributes.get(KIND) == kind)
            and (only is None or only(p))
        ]
        code = text.strip().lower()
        if code:  # Dokładny kod jest zawsze pierwszy.
            found.sort(key=lambda p: p.code.lower() != code)
        return found

    def offers(self, product_id: str, today: date, days: int | None) -> list[Offer]:
        """Obowiązująca cena każdego dostawcy, od najtańszej. Nieaktualne na końcu."""
        newest: dict[str, Price] = {}
        for price in self.prices.get(product_id, ()):
            if price.valid_on <= today:
                newest.setdefault(price.supplier, price)
        offers = [Offer(p, is_older(p, today, days)) for p in newest.values()]
        return sorted(offers, key=lambda o: (o.stale, o.price.net))

    def discountable(self, supplier: str, today: date) -> list[Price]:
        """Ceny dostawcy, które obowiązują teraz albo dopiero zaczną."""
        found = []
        for prices in self.prices.values():
            for price in prices:
                if price.supplier == supplier:
                    found.append(price)
                    if price.valid_on <= today:
                        break
        return found


def count_categories(products: list[Product]) -> list[tuple[Category, int]]:
    counts = dict.fromkeys(Category, 0)
    for product in products:
        counts[product.category] += 1
    return [(category, n) for category, n in counts.items() if n]


_lock = Lock()
_last: tuple[Repository, dict, Index] | None = None


def _versions(request: Request, data: Repository) -> dict:
    """Osobno wersja produktów i cen, bo ceny zmieniają się dużo częściej."""
    if isinstance(data, SampleRepository):
        last = next((e.id for e in data.events(limit=1)), 0)
        return {Product.kind_name: last, Price.kind_name: last}
    # xmin to numer transakcji, która zapisała wiersz, więc suma zmienia się po każdym zapisie.
    with request.app.state.pool.connection() as conn:
        rows = conn.execute(
            "SELECT kind, count(*), max(nr), sum(xmin::text::bigint) FROM records "
            "WHERE kind IN (%s, %s) GROUP BY kind",
            (Product.kind_name, Price.kind_name),
        ).fetchall()
    return {kind: version for kind, *version in rows}


def load(request: Request, data: Repository) -> Index:
    global _last
    with _lock:  # Kilka zapytań naraz ma zbudować indeks tylko raz.
        # Wersje przed danymi: zmiana w trakcie wczytywania najwyżej odświeży indeks jeszcze raz.
        versions = _versions(request, data)
        same_data = _last is not None and _last[0] is data
        if same_data and _last[1] == versions:
            return _last[2]
        products = Product.kind_name
        if same_data and _last[1].get(products) == versions.get(products):
            index = _last[2].with_prices(data.all(Price))
        else:
            index = Index(data.all(Product), data.all(Price))
        _last = data, versions, index
        return index
