"""Produkty i ceny z cenników PDF producentów."""

from collections.abc import Callable, Iterable

from kosztorys.cenniki import purmo, uponor
from kosztorys.cenniki.model import Entry, PriceList
from kosztorys.cenniki.pdf import Word
from kosztorys.contracts import Category, Event, Price, Product
from kosztorys.repository import Repository, Save, Update, Who

PARSERS: dict[str, Callable[[Iterable[list[Word]]], PriceList]] = {
    "purmo": purmo.parse,
    "uponor": uponor.parse,
}


def product_id(producer: str, code: str) -> str:
    return f"{producer.lower()}-{code}"


def store(data: Repository, who: Who, prices: PriceList) -> Event | None:
    """Dopisuje cennik do bazy jako jedną zmianę. Zwraca None, gdy wszystko już w niej jest.

    Rabat i dodatkowe atrybuty wpisuje użytkownik, więc program ich nie usuwa.
    """
    products = {p.id: p for p in data.all(Product)}
    known: dict[str, list[Price]] = {}
    for price in data.all(Price):
        if price.supplier == prices.producer:
            known.setdefault(price.product_id, []).append(price)
    operations: list[Save | Update] = []
    for entry in prices.entries:
        id = product_id(prices.producer, entry.code)
        operations += _product(id, products.get(id), prices.producer, entry)
        if entry.price is not None:
            operations += _price(id, known.get(id, []), prices, entry)
    if not operations:
        return None
    return data.change(who, f"Wczytano: {prices.title}", *operations)


def _product(id: str, old: Product | None, producer: str, entry: Entry) -> list[Save | Update]:
    if old is None:
        return [Save(Product(
            id=id, name=entry.name, producer=producer, code=entry.code, category=Category.HEATING,
            attributes=entry.attributes, unit=entry.unit, package=entry.package,
        ))]
    fields = {
        "name": entry.name, "unit": entry.unit, "package": entry.package,
        "attributes": old.attributes | entry.attributes,
    }
    changed = {name: value for name, value in fields.items() if getattr(old, name) != value}
    return [Update(old, **changed)] if changed else []


def _price(product: str, known: list[Price], prices: PriceList, entry: Entry) -> list[Save | Update]:
    # Data w identyfikatorze zachowuje ceny z wcześniejszych cenników.
    id = f"{product}-{prices.valid_on:%Y%m%d}"
    if old := next((p for p in known if p.id == id), None):
        return [Update(old, list_price=entry.price)] if old.list_price != entry.price else []
    earlier = [p for p in known if p.valid_on < prices.valid_on]
    discount = max(earlier, key=lambda p: p.valid_on).discount if earlier else 0
    return [Save(Price(
        id=id, product_id=product, supplier=prices.producer, list_price=entry.price,
        discount=discount, valid_on=prices.valid_on, origin=prices.title,
    ))]
