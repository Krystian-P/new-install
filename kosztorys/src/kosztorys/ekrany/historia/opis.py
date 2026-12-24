"""Zmiana danych opisana słowami, które rozumie użytkownik."""

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import NamedTuple

from kosztorys.contracts import (
    STORED,
    CompanySettings,
    Contact,
    Event,
    InInvestment,
    Investment,
    Issue,
    Match,
    Position,
    Price,
    Product,
    ScopeEntry,
    Stored,
)
from kosztorys.repository import Repository
from kosztorys.ui import day, moment, money, number

from .stan import restore

KINDS = {"dobor": "dobór produktu", "element": "element rysunku", "ustawienia": "ustawienia firmy"}
FIELDS = {
    "name": "nazwa", "address": "adres", "status": "stan", "client_id": "klient",
    "contact_ids": "kontakty", "offer_due": "oferta do", "starts_on": "początek prac",
    "role": "rola", "nip": "NIP", "phone": "telefon", "email": "e-mail", "company_id": "firma",
    "notes": "uwagi", "rates": "stawki", "margins": "narzuty", "default_margin": "narzut [%]",
    "waste": "zapas [%]", "rules": "zasady montażu", "scope_templates": "typowe zakresy",
    "kind": "rodzaj", "floor": "kondygnacja", "pages": "liczba stron", "scale": "skala 1:",
    "reading": "odczyt", "reading_notes": "uwagi z odczytu", "page": "strona",
    "category": "kategoria", "room": "pomieszczenie", "geometry": "kształt na rysunku",
    "dimensions": "wymiary", "manual": "dorysowane ręcznie", "rejected": "odrzucone",
    "corrected": "poprawione pola", "note": "uwaga", "is_company": "firma",
    "deferred_until": "odłożona do", "default_vat": "VAT [%]", "offer_terms": "warunki oferty",
    "part": "część prac", "attributes": "cechy", "calculated": "ilość policzona",
    "entered": "ilość wpisana", "unit": "jednostka", "certainty": "pewność",
    "explanation": "wyjaśnienie", "sources": "źródła", "in_scope": "w zakresie prac",
    "performer": "wykonuje", "title": "tytuł", "description": "opis", "options": "warianty",
    "addressee_id": "do kogo", "chosen_option_id": "wybrany wariant", "answer": "odpowiedź",
    "producer": "producent", "code": "kod", "package": "opakowanie", "product_id": "produkt",
    "supplier": "dostawca", "list_price": "cena katalogowa", "discount": "rabat [%]",
    "valid_on": "data ceny", "origin": "skąd cena", "price_id": "cena",
    "approved_by": "zatwierdził", "version": "wersja", "lines": "pozycje oferty",
    "terms": "warunki", "exclusions": "nie obejmuje", "issued_on": "data wydania",
}


class Detail(NamedTuple):
    label: str
    before: str | None = None  # None po obu stronach: wartości nie da się pokazać w skrócie
    after: str | None = None


class Described(NamedTuple):
    kind: str
    title: str
    status: str  # "doszło", "ubyło" albo "zmieniono"
    details: list[Detail]


class Describer:
    """Opisuje zmiany. Nazwy klientów i produktów czyta tylko raz."""

    def __init__(self, data: Repository, investment_id: int):
        self._data = data
        self._investment_id = investment_id
        self._cache: dict = {}

    def _get(self, kind: type[Stored], id: str) -> Stored | None:
        key = kind, id
        if key not in self._cache:
            scope = self._investment_id if issubclass(kind, InInvestment) else None
            self._cache[key] = self._data.get(kind, id, scope)
        return self._cache[key]

    def _name(self, kind: type[Stored], id: str) -> str:
        item = self._get(kind, id)
        return item.name if item else "usunięte z programu"

    def _title(self, item: Stored) -> str:
        match item:
            case Issue():
                return item.title
            case ScopeEntry():
                return f"{item.category.label}: {item.part}"
            case Match():
                return self._name(Position, item.id)
            case Price():
                return f"{self._name(Product, item.product_id)}, {item.supplier}"
            case CompanySettings():
                return item.name or "Ustawienia firmy"
            case Position() if item.room:
                return f"{item.name}, {item.room}"
        return getattr(item, "name", "") or str(item.id)

    def _text(self, item: Stored, field: str) -> str | None:
        value = getattr(item, field)
        named: dict[str, Callable] = {
            "client_id": lambda: self._name(Contact, value),
            "company_id": lambda: self._name(Contact, value),
            "addressee_id": lambda: self._name(Contact, value),
            "product_id": lambda: self._name(Product, value),
            "price_id": lambda: money(p.net) if (p := self._get(Price, value)) else "usunięta",
            "chosen_option_id": lambda: next(
                (o.label for o in item.options if o.id == value), "usunięty"
            ),
        }
        if value is None or value == "":
            return "brak"
        if field in named:
            return named[field]()
        if field == "list_price":
            return money(value)
        match value:
            case bool():
                return "tak" if value else "nie"
            case Enum():
                return getattr(value, "label", None) or str(value)
            case datetime():
                return moment(value)
            case date():
                return day(value)
            case int() | float() | Decimal():
                return number(value)
            case str():
                return value
        return None

    def pair(self, old: Stored | None, new: Stored | None, skip: frozenset = frozenset()) -> Described:
        item = new or old
        kind = KINDS.get(item.kind_name, item.kind_name)
        status = "doszło" if old is None else "ubyło" if new is None else "zmieniono"
        details = []
        if status == "zmieniono":
            for field in type(item).model_fields:
                if field in skip or getattr(old, field) == getattr(new, field):
                    continue
                label = FIELDS.get(field, "inne dane")
                before, after = self._text(old, field), self._text(new, field)
                known = None not in (before, after)
                details.append(Detail(label, before, after) if known else Detail(label))
        elif isinstance(item, Position):
            details.append(Detail("ilość", None, f"{number(item.quantity)} {item.unit}"))
        return Described(kind, self._title(item), status, details)

    def event(self, event: Event) -> list[Described]:
        pairs = zip(event.before, event.after, strict=True)
        return [self.pair(restore(old), restore(new)) for old, new in pairs if old != new]


def undoable(events: list[Event]) -> set[int]:
    """Zdarzenia, które jeszcze da się cofnąć: nic później nie zmieniło tych danych.

    `events` to najnowsze zdarzenia jednej inwestycji, od najnowszego.
    """
    latest: dict = {}
    result = set()
    for event in events:
        last = {(change.kind, str(change.id)): change for change in event.after}
        possible = not any(
            # Po cofnięciu dodania inwestycji nie byłoby już dokąd wrócić.
            STORED[c.kind] is Investment and c.data is None for c in event.before
        )
        for key, change in last.items():
            newer = latest.setdefault(key, change)
            possible = possible and (newer is change or restore(newer) == restore(change))
        if possible:
            result.add(event.id)
    return result
