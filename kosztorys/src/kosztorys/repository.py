"""Jeden interfejs do odczytu i zapisu kontraktów.

Ekrany znają tylko `Repository`. Ma dwie wersje: `sample.SampleRepository`
z danymi przykładowymi w pamięci i `database.DatabaseRepository`.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple, Protocol, TypeVar

from kosztorys.contracts import (
    STORED,
    Change,
    Contact,
    Document,
    Event,
    InInvestment,
    Investment,
    Offer,
    OfferStatus,
    Stored,
)

T = TypeVar("T", bound=Stored)


class Who(NamedTuple):
    """Kto zmienia dane. Program nie ma numeru konta."""

    id: int | None
    login: str


PROGRAM = Who(None, "program")


class Conflict(Exception):
    """Zmiany nie wykonano. Treść wyjątku jest komunikatem dla użytkownika."""


class NotFound(Conflict):
    pass


class Key(NamedTuple):
    kind: type[Stored]
    id: str | int
    investment_id: int | None


def _key(kind: type[Stored], id: str | int, investment_id: int | None) -> Key:
    if issubclass(kind, InInvestment) and investment_id is None:
        raise ValueError(f"{kind.__name__} wymaga numeru inwestycji.")
    return Key(kind, id, investment_id if issubclass(kind, InInvestment) else None)


@dataclass(frozen=True)
class Save:
    """Zapisuje cały obiekt, nowy albo istniejący."""

    item: Stored


@dataclass(frozen=True, init=False)
class Update:
    """Zmienia podane pola istniejącego obiektu, a resztę zostawia bez zmian."""

    kind: type[Stored]
    id: str | int
    investment_id: int | None
    fields: dict

    def __init__(self, item: Stored, **fields):
        object.__setattr__(self, "kind", type(item))
        object.__setattr__(self, "id", item.id)
        object.__setattr__(self, "investment_id", getattr(item, "investment_id", None))
        object.__setattr__(self, "fields", fields)


@dataclass(frozen=True)
class Delete:
    item: Stored


@dataclass(frozen=True)
class Unchanged:
    """Warunek: od odczytu nikt nie zmienił tego obiektu. Inaczej `Conflict`.

    Potrzebny, gdy nowa wartość powstaje z poprzedniej, na przykład przy
    dopisaniu stawki do listy w ustawieniach firmy.
    """

    item: Stored


Operation = Save | Update | Delete | Unchanged


class Tables(Protocol):
    """Zapis wewnątrz jednej transakcji. Tym różnią się wersje repozytorium."""

    def read(self, keys: Iterable[Key]) -> dict[Key, Stored]:
        """Obiekty, które istnieją. Do końca transakcji nikt inny ich nie zmieni."""

    def write(self, items: dict[Key, Stored | None], who: Who) -> None: ...
    def occupied(self, investment_id: int) -> bool: ...
    def contact_used(self, contact_id: str) -> bool: ...
    def add_event(
        self,
        investment_id: int | None,
        who: Who,
        what: str,
        before: list[Change],
        after: list[Change],
    ) -> Event: ...


class Repository(ABC):
    @abstractmethod
    def all(
        self,
        kind: type[T],
        investment_id: int | None = None,
        ids: Iterable[str | int] | None = None,
    ) -> list[T]:
        """Obiekty w kolejności dodania, a inwestycje i dokumenty od najnowszych.

        Bez numeru inwestycji zwraca obiekty ze wszystkich inwestycji.
        `ids` ogranicza wynik do podanych identyfikatorów.
        """

    @abstractmethod
    def events(self, investment_id: int | None = None, limit: int = 100) -> list[Event]:
        """Zdarzenia od najnowszego."""

    @abstractmethod
    def event(self, event_id: int) -> Event | None: ...

    @abstractmethod
    def new_investment_id(self) -> int: ...

    @abstractmethod
    def _get(self, key: Key) -> Stored | None: ...

    @abstractmethod
    def _transaction(self) -> AbstractContextManager[Tables]: ...

    def get(self, kind: type[T], id: str | int, investment_id: int | None = None) -> T | None:
        return self._get(_key(kind, id, investment_id))

    def change(self, who: Who, what: str, *operations: Operation) -> Event:
        """Wykonuje wszystkie operacje albo żadną i zapisuje jedno zdarzenie.

        `what` czyta użytkownik, na przykład „Zmieniono ilość rury na 250 m”.
        """
        keys = [_key_of(op) for op in operations]
        steps = [(k, op) for k, op in zip(keys, operations) if not isinstance(op, Unchanged)]
        if not steps:
            raise ValueError("Zmiana musi zawierać co najmniej jedną operację.")
        investments = {k.id if k.kind is Investment else k.investment_id for k, _ in steps}
        investments.discard(None)
        if len(investments) > 1:
            raise ValueError("Jedna zmiana może dotyczyć tylko jednej inwestycji.")
        before, after = [], []
        with self._transaction() as tables:
            start = tables.read(keys)
            for key, op in zip(keys, operations):
                if isinstance(op, Unchanged) and start.get(key) != op.item:
                    raise Conflict("Ktoś właśnie zmienił te dane. Odśwież stronę i spróbuj ponownie.")
            now: dict[Key, Stored | None] = {}
            for key, op in steps:
                old = now[key] if key in now else start.get(key)
                new = _result(key, op, old)
                _check(key, old, new, who)
                now.pop(key, None)  # Nowe obiekty zapisują się w kolejności operacji.
                now[key] = new
                before.append(snapshot(key, old))
                after.append(snapshot(key, new))
            self._write(tables, start, now, who)
            return tables.add_event(
                investments.pop() if investments else None, who, what, before, after
            )

    def undo(self, event_id: int, who: Who) -> Event:
        """Przywraca stan sprzed zdarzenia. Cofnięcie też jest zdarzeniem."""
        event = self.event(event_id)
        if event is None:
            raise NotFound("Nie ma już tej zmiany.")
        if any(c.kind == Document.kind_name and c.data is None for c in event.before):
            raise Conflict("Wgranego pliku nie da się usunąć przyciskiem „Cofnij”.")
        steps = [
            (_key(STORED[old.kind], old.id, event.investment_id), old, new)
            for old, new in reversed(list(zip(event.before, event.after, strict=True)))
        ]
        with self._transaction() as tables:
            start = tables.read(key for key, _, _ in steps)
            now: dict[Key, Stored | None] = {}
            for key, old, new in steps:
                current = now[key] if key in now else start.get(key)
                if current != _restore(key.kind, new):
                    raise Conflict(
                        "Nie można tego cofnąć, bo te dane zostały później zmienione."
                    )
                restored = _restore(key.kind, old)
                _check(key, current, restored, who)
                now.pop(key, None)
                now[key] = restored
            self._write(tables, start, now, who)
            return tables.add_event(
                event.investment_id,
                who,
                f"Cofnięto: {event.what}",
                list(reversed(event.after)),
                list(reversed(event.before)),
            )

    @staticmethod
    def _write(
        tables: Tables, start: dict[Key, Stored], now: dict[Key, Stored | None], who: Who
    ) -> None:
        changes = {key: item for key, item in now.items() if item != start.get(key)}
        removed = {k: None for k, item in changes.items() if k.kind is Investment and item is None}
        tables.write({k: item for k, item in changes.items() if k not in removed}, who)
        # Dopiero teraz, bo ta sama zmiana mogła usunąć to, co by przeszkadzało.
        for key, item in changes.items():
            if key.kind is Contact and item is None and tables.contact_used(key.id):
                raise Conflict("Nie można usunąć kontaktu, który jest gdzieś przypisany.")
        for key in removed:
            if tables.occupied(key.id):
                raise Conflict("Nie można usunąć inwestycji, w której są już dane.")
        tables.write(removed, who)


def _key_of(op: Operation) -> Key:
    if isinstance(op, Update):
        return _key(op.kind, op.id, op.investment_id)
    return _key(type(op.item), op.item.id, getattr(op.item, "investment_id", None))


def _result(key: Key, op: Save | Update | Delete, old: Stored | None) -> Stored | None:
    match op:
        case Save():
            return op.item
        case Delete():
            return None
    if old is None:
        raise NotFound("Ktoś inny już to usunął. Odśwież stronę.")
    if {"id", "investment_id"} & op.fields.keys():
        raise ValueError("Identyfikatora nie można zmienić.")
    # Osobno, bo model_copy nie sprawdza wartości.
    return key.kind.model_validate(dict(old) | op.fields)


def _check(key: Key, old: Stored | None, new: Stored | None, who: Who) -> None:
    """Reguły, których nie może ominąć żaden ekran ani „Cofnij”."""
    if key.kind is Document and (old is None or new is None):
        raise ValueError("Dokument dodaje i usuwa się razem z plikiem.")
    if key.kind is Investment and old is None and new is not None and who.id is None:
        raise ValueError("Inwestycję zakłada zalogowany użytkownik.")
    if isinstance(old, Offer) and old.status is not OfferStatus.DRAFT:
        # Klient ma już tę wersję. Zmienić można tylko to, co na nią odpowiedział.
        same = new is not None and new.model_copy(update={"status": old.status}) == old
        if not same or new.status is OfferStatus.DRAFT:
            raise Conflict("Wydanej oferty nie można zmienić ani cofnąć. Przygotuj nową wersję.")


def snapshot(key: Key, item: Stored | None) -> Change:
    return Change(
        kind=key.kind.kind_name,
        id=key.id,
        data=None if item is None else item.model_dump(mode="json"),
    )


def _restore(kind: type[Stored], change: Change) -> Stored | None:
    return None if change.data is None else kind.model_validate(change.data)


def newest_first(kind: type[Stored], items: Iterable[T]) -> list[T]:
    if kind in (Investment, Document):
        return sorted(items, key=lambda item: item.id, reverse=True)
    return list(items)


def make_event(id, investment_id, who: str, at: datetime, what: str, before, after) -> Event:
    return Event(
        id=id, investment_id=investment_id, who=who, at=at, what=what,
        before=tuple(before), after=tuple(after),
    )
