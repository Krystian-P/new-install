"""Historia inwestycji: kto i co zmienił, porównanie wersji i powrót do wcześniejszej."""

from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Query, Request

from kosztorys.contracts import (
    STORED,
    DrawingElement,
    Event,
    InInvestment,
    Investment,
    Match,
    Offer,
    Position,
)
from kosztorys.repository import Conflict, Repository
from kosztorys.ui import CurrentInvestment, Data, Place, Screen, User, changed, moment, page

from .opis import Describer, Described, undoable
from .roznice import compare, estimate, offer_lines
from .stan import NOW, Moment, State, operations, states

screen = Screen("Historia", Place.TAB, order=70)
router = APIRouter(prefix="/inwestycje/{investment_id}/historia")

PAGE = 50  # tyle zmian dokłada „Pokaż starsze”
VERSIONS = 100  # tyle ostatnich zmian jest na liście wersji do porównania
_ORDER = {kind: n for n, kind in enumerate(STORED.values())}
SHOWN = 200  # tyle rzeczy najwyżej opisują szczegóły jednej zmiany
Number = Annotated[int, Query(ge=0, lt=NOW)]


def _base(investment: Investment) -> str:
    return f"/inwestycje/{investment.id}/historia"


@router.get("")
def show(
    request: Request, investment: CurrentInvestment, data: Data,
    ile: Annotated[int, Query(ge=1, le=100_000)] = PAGE,
):
    events = data.events(investment.id, limit=ile + 1)
    return page(
        request, "historia/strona.html", investment=investment, base=_base(investment),
        events=events[:ile], undoable=undoable(events[:ile]),
        more=ile + PAGE if len(events) > ile else None,
        offers=len(data.all(Offer, investment.id)),
    )


@router.get("/zmiana/{event_id}")
def details(request: Request, investment: CurrentInvestment, data: Data, event_id: int):
    event = data.event(event_id) if 0 < event_id < NOW else None
    if event is None or event.investment_id != investment.id:
        raise HTTPException(404)
    described = Describer(data, investment.id).event(event)
    return page(
        request, "historia/zmiana.html", investment=investment, base=_base(investment),
        event=event, changes=described[:SHOWN], hidden=max(0, len(described) - SHOWN),
    )


def _after(event: Event) -> Moment:
    return Moment(event.id, event.at, f"{moment(event.at)}: {event.what}")


def _before(event: Event) -> Moment:
    return Moment(event.id - 1, event.at, f"Przed zmianą z {moment(event.at)}: {event.what}")


def _versions(data: Repository, investment_id: int) -> list[Moment]:
    """Wersje od najnowszej."""
    events = data.events(investment_id, limit=VERSIONS)
    found = [Moment(NOW), *map(_after, events)]
    if events and len(events) < VERSIONS:
        found.append(_before(events[-1])._replace(label="Stan początkowy"))
    return found


def _moment(data: Repository, investment_id: int, number: int, versions: list[Moment]) -> Moment:
    """Wersja o podanym numerze, także starsza niż te na liście."""
    for version in versions:
        if version.number == number:
            return version
    for id, make in ((number, _after), (number + 1, _before)):
        event = data.event(id)
        if event is not None and event.investment_id == investment_id:
            return make(event)
    raise HTTPException(404)


@router.get("/porownanie")
def comparison(
    request: Request, investment: CurrentInvestment, data: Data,
    od: Number | None = None, do: Annotated[int, Query(ge=0, le=NOW)] = NOW,
):
    versions = _versions(data, investment.id)
    if len(versions) == 1:
        return page(
            request, "historia/porownanie.html", investment=investment, base=_base(investment),
            result=None,
        )
    newest = versions[1].number
    if od is None:
        od = versions[2].number
    start, end = (_moment(data, investment.id, number, versions) for number in (od, do))
    before, after, current = states(data, investment.id, start, end, Moment(NOW))
    result = compare(estimate(before), estimate(after))
    options = sorted({*versions, start, end}, key=lambda v: -v.number)
    return page(
        request, "historia/porownanie.html", investment=investment, base=_base(investment),
        result=result, start=start, end=end, now=NOW, newest=newest,
        options=[(v.number, v.label) for v in options],
        others=_others(data, investment.id, before, after, {d.key for d in result.differences}),
        elements=_elements(before, after),
        links={id: item for (kind, id), item in current.items() if kind is Position},
        can_restore=end.number == NOW
        and (Investment, str(investment.id)) in before
        and bool(operations(before, current)),
    )


def _others(
    data: Repository, investment_id: int, before: State, after: State, in_table: set
) -> list[Described]:
    """Zmiany, których nie widać w tabeli z sumą."""
    describer = Describer(data, investment_id)
    found = []
    for key in sorted({*before, *after}, key=lambda key: (_ORDER[key[0]], key[1])):
        kind, id = key
        old, new = before.get(key), after.get(key)
        in_investment = kind is Investment or issubclass(kind, InInvestment)
        if old == new or not in_investment or kind in (DrawingElement, Match):
            continue
        if kind is Position and id in in_table:
            continue
        found.append(describer.pair(old, new))
    return found


def _elements(before: State, after: State) -> Counter:
    """Elementów rysunku bywają setki, więc wystarczy ich liczba."""
    count = Counter()
    for key in {*before, *after}:
        old, new = before.get(key), after.get(key)
        if key[0] is DrawingElement and old != new:
            count["doszło" if old is None else "ubyło" if new is None else "zmieniono"] += 1
    return count


@router.post("/przywroc")
def restore_version(
    request: Request, investment: CurrentInvestment, user: User, data: Data,
    wersja: Annotated[int, Form(ge=0, lt=NOW)], ostatnia: Annotated[int, Form()],
):
    """Wraca do wersji. To zwykła zmiana, więc jest w historii i da się ją cofnąć."""
    versions = _versions(data, investment.id)
    if len(versions) == 1 or versions[1].number != ostatnia:
        raise Conflict("W międzyczasie coś się zmieniło. Obejrzyj porównanie jeszcze raz.")
    version = _moment(data, investment.id, wersja, versions)
    target, current = states(data, investment.id, version, Moment(NOW))
    if (Investment, str(investment.id)) not in target:
        raise Conflict("Wtedy tej inwestycji jeszcze nie było.")
    changes = operations(target, current)
    if not changes:
        raise Conflict("Inwestycja jest już w tym stanie.")
    after = data.event(version.number)
    known = after is not None and after.investment_id == investment.id
    what = f"Przywrócono stan {'z' if known else 'sprzed zmiany z'} {moment(version.at)}"
    return changed(request, data.change(user, what, *changes), _base(investment))


@router.get("/oferty")
def offers(
    request: Request, investment: CurrentInvestment, data: Data,
    od: str | None = None, do: str | None = None,
):
    found = {o.id: o for o in sorted(data.all(Offer, investment.id), key=lambda o: o.version)}
    context = {"investment": investment, "base": _base(investment)}
    if len(found) < 2:
        return page(request, "historia/oferty.html", result=None, **context)
    ids = list(found)
    start, end = found.get(od or ids[-2]), found.get(do or ids[-1])
    if start is None or end is None:
        raise HTTPException(404)
    skip = frozenset({"id", "version", "lines"})
    return page(
        request, "historia/oferty.html", result=compare(offer_lines(start), offer_lines(end)),
        start=start, end=end,
        options=[
            (o.id, f"Wersja {o.version}{', ' + o.name if o.name else ''} ({o.status})")
            for o in reversed(found.values())
        ],
        details=Describer(data, investment.id).pair(start, end, skip).details, **context,
    )
