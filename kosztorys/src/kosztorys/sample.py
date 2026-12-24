"""Repozytorium w pamięci, na start wypełnione danymi przykładowymi.

Zmiany działają normalnie, ale znikają po ponownym uruchomieniu programu.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import RLock

from kosztorys.contracts import Change, Event, InInvestment, Investment, Stored
from kosztorys.repository import (
    Conflict,
    Key,
    Repository,
    T,
    Who,
    make_event,
    newest_first,
)
from kosztorys.sample_data import sample_events, sample_items


class _Tables:
    def __init__(self, items: dict[Key, Stored], events: list[Event]):
        self.items = items
        self.events = events

    def read(self, keys: Iterable[Key]) -> dict[Key, Stored]:
        return {key: self.items[key] for key in keys if key in self.items}

    def write(self, items: dict[Key, Stored | None], who: Who) -> None:
        for key, item in items.items():
            if item is None:
                self.items.pop(key, None)
                continue
            home = Key(Investment, key.investment_id, None)
            if key.investment_id is not None and home not in self.items and items.get(home) is None:
                raise Conflict("Inwestycja nie istnieje albo są w niej już dane.")
            self.items[key] = item

    def occupied(self, investment_id: int) -> bool:
        return any(key.investment_id == investment_id for key in self.items)

    def contact_used(self, contact_id: str) -> bool:
        return any(
            contact_id in (
                getattr(item, "client_id", None),
                getattr(item, "company_id", None),
                getattr(item, "addressee_id", None),
                *getattr(item, "contact_ids", ()),
            )
            for item in self.items.values()
        )

    def add_event(
        self,
        investment_id: int | None,
        who: Who,
        what: str,
        before: list[Change],
        after: list[Change],
    ) -> Event:
        event = make_event(
            len(self.events) + 1, investment_id, who.login, datetime.now(UTC), what, before, after
        )
        self.events.append(event)
        return event


class SampleRepository(Repository):
    def __init__(self, items: Iterable[Stored] | None = None, events: Iterable[Event] | None = None):
        if items is None:
            items, events = sample_items(), sample_events()
        self._lock = RLock()
        self._items = {
            Key(type(item), item.id, getattr(item, "investment_id", None)): item for item in items
        }
        self._events = list(events or ())
        self._last_id = max((k.id for k in self._items if k.kind is Investment), default=0)

    def all(
        self,
        kind: type[T],
        investment_id: int | None = None,
        ids: Iterable[str | int] | None = None,
    ) -> list[T]:
        wanted = None if ids is None else set(ids)
        with self._lock:
            found = [
                item
                for key, item in self._items.items()
                if key.kind is kind
                and (wanted is None or key.id in wanted)
                and (
                    investment_id is None
                    or not issubclass(kind, InInvestment)
                    or key.investment_id == investment_id
                )
            ]
        return newest_first(kind, found)

    def events(self, investment_id: int | None = None, limit: int = 100) -> list[Event]:
        with self._lock:
            found = [
                e for e in reversed(self._events)
                if investment_id is None or e.investment_id == investment_id
            ]
        return found[:limit]

    def event(self, event_id: int) -> Event | None:
        with self._lock:
            return next((e for e in self._events if e.id == event_id), None)

    def new_investment_id(self) -> int:
        with self._lock:
            self._last_id += 1
            return self._last_id

    def _get(self, key: Key) -> Stored | None:
        with self._lock:
            return self._items.get(key)

    @contextmanager
    def _transaction(self) -> Iterator[_Tables]:
        with self._lock:
            tables = _Tables(dict(self._items), list(self._events))
            yield tables
            self._items, self._events = tables.items, tables.events
