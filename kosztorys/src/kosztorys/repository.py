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
    Document,
    Event,
    InInvestment,
    Investment,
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


class Tables(Protocol):
    """Zapis wewnątrz jednej transakcji. Tym różnią się wersje repozytorium."""

    def read(self, key: Key) -> Stored | None: ...
    def write(self, key: Key, item: Stored | None, who: Who) -> None: ...
    def occupied(self, investment_id: int) -> bool: ...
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
    def all(self, kind: type[T], investment_id: int | None = None) -> list[T]:
        """Obiekty w kolejności dodania, a inwestycje i dokumenty od najnowszych.

        Bez numeru inwestycji zwraca obiekty ze wszystkich inwestycji.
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

    def change(self, who: Who, what: str, *operations: Save | Update | Delete) -> Event:
        """Wykonuje wszystkie operacje albo żadną i zapisuje jedno zdarzenie.

        `what` czyta użytkownik, na przykład „Zmieniono ilość rury na 250 m”.
        """
        if not operations:
            raise ValueError("Zmiana musi zawierać co najmniej jedną operację.")
        before, after, investments = [], [], set()
        with self._transaction() as tables:
            for op in operations:
                if isinstance(op, Update):
                    key = _key(op.kind, op.id, op.investment_id)
                else:
                    key = _key(type(op.item), op.item.id, getattr(op.item, "investment_id", None))
                if key.kind is Investment:
                    investments.add(key.id)
                elif key.investment_id is not None:
                    investments.add(key.investment_id)
                old = tables.read(key)
                match op:
                    case Save():
                        new = op.item
                    case Update():
                        if old is None:
                            raise NotFound("Ktoś inny już to usunął. Odśwież stronę.")
                        if {"id", "investment_id"} & op.fields.keys():
                            raise ValueError("Identyfikatora nie można zmienić.")
                        # Osobno, bo model_copy nie sprawdza wartości.
                        new = key.kind.model_validate(dict(old) | op.fields)
                    case Delete():
                        new = None
                self._write(tables, key, old, new, who)
                before.append(_snapshot(key, old))
                after.append(_snapshot(key, new))
            if len(investments) > 1:
                raise ValueError("Jedna zmiana może dotyczyć tylko jednej inwestycji.")
            return tables.add_event(
                investments.pop() if investments else None, who, what, before, after
            )

    def undo(self, event_id: int, who: Who) -> Event:
        """Przywraca stan sprzed zdarzenia. Cofnięcie też jest zdarzeniem."""
        event = self.event(event_id)
        if event is None:
            raise NotFound("Nie ma już tej zmiany.")
        with self._transaction() as tables:
            for old, new in reversed(list(zip(event.before, event.after, strict=True))):
                kind = STORED[old.kind]
                key = _key(kind, old.id, event.investment_id)
                current = tables.read(key)
                if current != _restore(kind, new):
                    raise Conflict(
                        "Nie można tego cofnąć, bo te dane zostały później zmienione."
                    )
                self._write(tables, key, current, _restore(kind, old), who)
            return tables.add_event(
                event.investment_id,
                who,
                f"Cofnięto: {event.what}",
                list(reversed(event.after)),
                list(reversed(event.before)),
            )

    @staticmethod
    def _write(tables: Tables, key: Key, old: Stored | None, new: Stored | None, who: Who) -> None:
        if key.kind is Document and (old is None or new is None):
            raise ValueError("Dokument dodaje i usuwa się razem z plikiem.")
        if key.kind is Investment and old is None and new is not None and who.id is None:
            raise ValueError("Inwestycję zakłada zalogowany użytkownik.")
        if key.kind is Investment and new is None and tables.occupied(key.id):
            raise Conflict("Nie można usunąć inwestycji, w której są już dane.")
        tables.write(key, new, who)


def _snapshot(key: Key, item: Stored | None) -> Change:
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
