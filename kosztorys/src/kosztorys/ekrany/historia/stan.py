"""Stan inwestycji w wybranej chwili, odtworzony ze zdarzeń.

Zdarzenie ma pełny stan przed zmianą, więc dzisiejsze dane cofa się zdarzenie
po zdarzeniu. Chwilę wyznacza numer zdarzenia: 7 to stan po zdarzeniu numer 7.
"""

from datetime import datetime
from typing import NamedTuple

from kosztorys.contracts import (
    STORED,
    CompanySettings,
    Document,
    DrawingElement,
    Event,
    InInvestment,
    Investment,
    Offer,
    Price,
    ReadingStatus,
    Stored,
)
from kosztorys.repository import Conflict, Delete, Repository, Save, Unchanged, Update

State = dict[tuple[type[Stored], str], Stored]

NOW = 2**63 - 1
SCOPED = tuple(kind for kind in STORED.values() if issubclass(kind, InInvestment))


class Moment(NamedTuple):
    number: int  # numer ostatniego zdarzenia, które już nastąpiło
    at: datetime | None = None  # None oznacza teraz
    label: str = "Teraz"


def restore(change) -> Stored | None:
    return None if change.data is None else STORED[change.kind].model_validate(change.data)


def _events_after(data: Repository, number: int) -> list[Event]:
    """Zdarzenia ze wszystkich inwestycji, bo ceny i ustawienia firmy są wspólne."""
    limit = 100
    while True:
        events = data.events(limit=limit)
        if len(events) < limit or events[-1].id <= number:
            return [e for e in events if e.id > number]
        limit *= 4


def _load(data: Repository, investment_id: int) -> State:
    items = [data.get(Investment, investment_id), data.get(CompanySettings, "firma")]
    for kind in SCOPED:
        items += data.all(kind, investment_id)
    items += data.all(Price)
    return {(type(item), str(item.id)): item for item in items if item is not None}


def states(data: Repository, investment_id: int, *moments: Moment) -> list[State]:
    """Stany w podanych chwilach. Zawierają też ceny i ustawienia z tamtego czasu."""
    first = min(moment.number for moment in moments)
    for _ in range(5):
        events = _events_after(data, first)
        current = _load(data, investment_id)
        # Zmiana zapisana w trakcie odczytu pomieszałaby dwa stany.
        if [e.id for e in data.events(limit=1)] == [e.id for e in events[:1]] or not events:
            break
    else:
        raise Conflict("Ktoś właśnie zmienia dane. Spróbuj ponownie za chwilę.")
    return [_rewind(current, events, investment_id, moment) for moment in moments]


def _rewind(current: State, events: list[Event], investment_id: int, moment: Moment) -> State:
    state = dict(current)
    for event in events:
        if event.id <= moment.number:
            break
        for change in reversed(event.before):
            kind = STORED[change.kind]
            key = kind, str(change.id)
            if kind is Investment and change.id != investment_id:
                continue
            if kind in SCOPED and event.investment_id != investment_id:
                continue
            if (old := restore(change)) is None:
                state.pop(key, None)
            else:
                state[key] = old
    if moment.at is not None:
        # Wgranie pliku nie zapisuje zdarzenia, ale dokument zna swoją datę.
        for key, item in list(state.items()):
            if isinstance(item, Document) and item.added_at > moment.at:
                del state[key]
    return state


READING = {"pages", "reading", "reading_notes"}


def operations(target: State, current: State) -> list[Save | Update | Delete | Unchanged]:
    """Zmiany, które z obecnego stanu inwestycji robią stan `target`.

    Bez zmian zostają: oferty, bo klient mógł je już dostać, ceny i ustawienia,
    bo są wspólne dla wszystkich inwestycji, oraz pliki razem z odczytem, którego
    wtedy jeszcze nie było, bo program nie odczytałby ich drugi raz.
    """
    read = {
        item.id for item in target.values()
        if isinstance(item, Document)
        and item.reading not in (ReadingStatus.WAITING, ReadingStatus.RUNNING)
    }
    result = []
    for key in [*current, *(key for key in target if key not in current)]:
        kind = key[0]
        old, now = target.get(key), current.get(key)
        if old == now or kind is Offer or (kind is not Investment and kind not in SCOPED):
            continue
        if kind is DrawingElement and (old or now).document_id not in read:
            continue
        if kind in (Document, Investment) and (old is None or now is None):
            continue
        if old is None:
            result += [Unchanged(now), Delete(now)]
        elif now is None:
            result.append(Save(old))
        else:
            fields = {k: v for k, v in dict(old).items() if v != getattr(now, k)}
            if kind is Document and old.id not in read:
                fields = {k: v for k, v in fields.items() if k not in READING}
            if fields:
                result += [Unchanged(now), Update(now, **fields)]
    return result
