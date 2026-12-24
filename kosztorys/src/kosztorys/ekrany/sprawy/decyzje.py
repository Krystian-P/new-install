"""Co wynika ze sprawy: których pozycji dotyczy i co zmieni każdy wariant."""

from dataclasses import dataclass
from decimal import Decimal

from kosztorys.contracts import (
    Area,
    CompanySettings,
    DrawingElement,
    Effect,
    Event,
    Issue,
    IssueKind,
    IssueStatus,
    Match,
    Option,
    Position,
    Price,
    Source,
)
from kosztorys.repository import Repository, Update


def is_open(issue: Issue) -> bool:
    return issue.status is not IssueStatus.RESOLVED


# Czego dotyczy sprawa


def _inside(inner: Area, outer: Area) -> bool:
    """Czy środek pierwszego obszaru leży w drugim."""
    x, y = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] <= x <= outer[2] and outer[1] <= y <= outer[3]


def bounds(element: DrawingElement) -> Area | None:
    points = [p for line in element.geometry for p in line]
    if not points:
        return None
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _same_place(issue: Issue, category, places: list[tuple[int | None, int, str | None, Area | None]]) -> bool:
    if issue.category and category and issue.category is not category:
        return False
    for source in issue.sources:
        for document, page, element, area in places:
            if source.element_id:
                if source.element_id == element:
                    return True
            elif (
                source.area and area and source.document_id == document
                and (source.page or 1) == page and _inside(area, source.area)
            ):
                return True
    return False


def affected(issue: Issue) -> list[str]:
    """Pozycje, których ilość zależy od wariantu."""
    return list(dict.fromkeys(e.position_id for o in issue.options for e in o.effects))


def concerns_position(issue: Issue, position: Position) -> bool:
    return position.id in affected(issue) or _same_place(
        issue, position.category,
        [(s.document_id, s.page or 1, s.element_id, s.area) for s in position.sources],
    )


def concerns_element(issue: Issue, element: DrawingElement) -> bool:
    place = (element.document_id, element.page, element.id, bounds(element))
    return _same_place(issue, element.category, [place])


# Porównanie wariantów


@dataclass(frozen=True)
class Cell:
    quantity: Decimal | None
    cost: Decimal | None  # None, gdy nie ma ceny albo ilości


@dataclass(frozen=True)
class Row:
    position: Position
    now: Cell
    options: tuple[Cell, ...]
    overridden: bool  # wpis użytkownika ma pierwszeństwo przed wariantem


@dataclass(frozen=True)
class Comparison:
    rows: tuple[Row, ...]
    differences: tuple[Decimal | None, ...]  # koszt wariantu minus obecny; None bez żadnej ceny
    unpriced: int  # pozycje w zakresie, których koszt się zmienia, ale nie jest znany
    missing: int  # pozycje, których jeszcze nie ma w kosztorysie


def _field(issue: Issue) -> str:
    """Wariant własnej sprawy podał użytkownik, a pozostałe policzył silnik."""
    return "entered" if issue.kind is IssueKind.OWN else "calculated"


def _outcome(issue: Issue, option: Option, position: Position) -> Decimal | None:
    """Wartość pola pozycji po wybraniu wariantu.

    Wariant bez skutku dla pozycji zostawia ją bez zmian. Wyjątek: jeśli skutek ma
    wariant już wybrany, to przed wyborem pole było puste i takie ma znów być.
    """
    effects = {e.position_id: e.quantity for e in option.effects}
    if position.id in effects:
        return effects[position.id]
    chosen = next((o for o in issue.options if o.id == issue.chosen_option_id), None)
    if chosen and any(e.position_id == position.id for e in chosen.effects):
        return None
    return getattr(position, _field(issue))


def _unit_costs(data: Repository, positions: list[Position]) -> dict[str, Decimal]:
    """Koszt zakupu jednostki z zapasem dla pozycji, które mają dobraną cenę."""
    if not positions:
        return {}
    settings = data.get(CompanySettings, "firma") or CompanySettings()
    prices = {p.id: p for p in data.all(Price)}
    matches = {m.position_id: m for m in data.all(Match, positions[0].investment_id)}
    costs = {}
    for position in positions:
        match = matches.get(position.id)
        price = match and prices.get(match.price_id)
        if price:
            waste = settings.waste.get(position.category, Decimal(0)) if position.waste is None else position.waste
            costs[position.id] = price.net * (100 + waste) / 100
    return costs


def compare(data: Repository, issue: Issue) -> Comparison:
    known = {p.id: p for p in data.all(Position, issue.investment_id)}
    ids = affected(issue)
    positions = [known[id] for id in ids if id in known]
    costs, field = _unit_costs(data, positions), _field(issue)

    def cell(position: Position, quantity: Decimal | None) -> Cell:
        unit = costs.get(position.id)
        if not position.in_scope:
            return Cell(quantity, Decimal(0))
        return Cell(quantity, None if unit is None or quantity is None else unit * quantity)

    rows = []
    for position in positions:
        after = [
            position.model_copy(update={field: _outcome(issue, option, position)}).quantity
            for option in issue.options
        ]
        rows.append(Row(
            position, cell(position, position.quantity), tuple(cell(position, q) for q in after),
            overridden=field == "calculated" and position.entered is not None,
        ))
    changing = [r for r in rows if any(c.quantity != r.now.quantity for c in r.options)]
    unpriced = [r for r in changing if any(c.cost is None for c in (r.now, *r.options))]
    priced = [r for r in changing if r not in unpriced and r.position.in_scope]
    differences = tuple(
        sum((r.options[n].cost - r.now.cost for r in priced), Decimal(0)) if priced or not unpriced else None
        for n in range(len(issue.options))
    )
    return Comparison(tuple(rows), differences, len(unpriced), len(ids) - len(positions))


# Decyzja


def _complete(issue: Issue, positions: dict[str, Position]) -> tuple[Option, ...]:
    """Warianty z pełną listą skutków.

    Silnik podaje tylko różnice względem obecnego wyniku. Po wybraniu innego wariantu
    nie byłoby wiadomo, do czego wrócić, więc obecne ilości zapisujemy w wariantach.
    """
    options = []
    for option in issue.options:
        have = {e.position_id for e in option.effects}
        added = tuple(
            Effect(position_id=id, quantity=value)
            for id in affected(issue)
            if id not in have and id in positions
            and (value := _outcome(issue, option, positions[id])) is not None
        )
        options.append(option.model_copy(update={"effects": option.effects + added}))
    return tuple(options)


def _shift(issue: Issue, by: dict[str, Decimal]) -> tuple[Option, ...]:
    return tuple(
        option.model_copy(update={"effects": tuple(
            e.model_copy(update={"quantity": max(Decimal(0), e.quantity + by.get(e.position_id, 0))})
            for e in option.effects
        )})
        for option in issue.options
    )


def decide(data: Repository, issue: Issue, option: Option | None, answer: str) -> list[Update]:
    """Operacje, które rozstrzygają sprawę. Ilość wpisana przez użytkownika zostaje.

    Kilka spraw może zmieniać tę samą pozycję, na przykład długość rury. Dlatego
    o tyle, o ile zmieniła się pozycja, przesuwamy skutki pozostałych spraw.
    Dokładny wynik i tak poda silnik przy następnym liczeniu.
    """
    fields = {"status": IssueStatus.RESOLVED, "answer": answer, "chosen_option_id": option and option.id}
    if option is None:
        return [Update(issue, **fields)]
    positions = {p.id: p for p in data.all(Position, issue.investment_id)}
    options, field = _complete(issue, positions), _field(issue)
    operations, moved = [Update(issue, options=options, **fields)], {}
    for id in affected(issue):
        if id not in positions:
            continue
        old, new = getattr(positions[id], field), _outcome(issue, option, positions[id])
        if old != new:
            operations.append(Update(positions[id], **{field: new}))
            moved[id] = (new or 0) - (old or 0)
    if field == "calculated" and moved:
        for other in data.all(Issue, issue.investment_id):
            if other.id == issue.id or other.kind is IssueKind.OWN:
                continue
            if (shifted := _shift(other, moved)) != other.options:
                operations.append(Update(other, options=shifted))
    return operations


# Historia


_SHOWN = ("title", "description", "status", "addressee_id", "chosen_option_id", "answer")


@dataclass(frozen=True)
class History:
    events: tuple[Event, ...]  # od najnowszego
    decision: Event | None  # kto i kiedy podjął obecną decyzję


def history(data: Repository, issue: Issue) -> History:
    found, decision = [], None
    for event in data.events(issue.investment_id, limit=1000):
        for before, after in zip(event.before, event.after, strict=True):
            if after.kind != Issue.kind_name or after.id != issue.id:
                continue
            old, new = before.data or {}, after.data or {}
            # Przesunięcie skutków przy innej sprawie nie jest zdarzeniem tej sprawy.
            changed = [f for f in _SHOWN if old.get(f) != new.get(f)]
            if not changed:
                continue
            found.append(event)
            if (
                decision is None and new.get("status") == IssueStatus.RESOLVED
                and {"status", "chosen_option_id", "answer"} & set(changed)
            ):
                decision = event
    return History(tuple(found), None if is_open(issue) else decision)


def linked_source(position: Position) -> tuple[Source, ...]:
    """Miejsca z pozycji, przez które własna sprawa pokaże jej wycinki."""
    return tuple(s for s in position.sources if s.document_id is not None)[:4]
