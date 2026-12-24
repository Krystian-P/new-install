import logging
import math
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Form, HTTPException, Path, Query, Request, Response

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Contact,
    DrawingElement,
    Effect,
    Investment,
    Issue,
    IssueKind,
    IssueStatus,
    Option,
    Position,
    ScopeEntry,
    Source,
    SourceKind,
)
from kosztorys.repository import Conflict, Delete, Repository, Save, Update
from kosztorys.rules import Scope
from kosztorys.storage import StorageError
from kosztorys.ui import (
    WARSAW,
    CurrentInvestment,
    Data,
    On,
    Panel,
    Place,
    Screen,
    User,
    address,
    changed,
    number,
    page,
)

from . import wycinki
from .decyzje import (
    affected,
    compare,
    concerns_element,
    concerns_position,
    decide,
    history,
    is_open,
    linked_source,
)

log = logging.getLogger(__name__)
ROOT = "/inwestycje/{investment_id}/sprawy"
screen = Screen(
    "Sprawy", Place.TAB, order=50,
    panels=(
        Panel("Sprawy", "/inwestycje/{investment}/sprawy/pozycja/{id}", On.POSITION),
        Panel("Sprawy", "/inwestycje/{investment}/sprawy/element/{id}", On.ELEMENT),
        Panel("Rozstrzygnij", "/inwestycje/{investment}/sprawy/sprawa/{id}", On.ISSUE),
    ),
)
router = APIRouter()

Title = Annotated[str, Form(max_length=200)]
Text = Annotated[str, Form(max_length=5000)]
Ids = Annotated[list[str], Form(max_length=200)]


def _issue(investment: CurrentInvestment, data: Data, issue_id: str) -> Issue:
    issue = data.get(Issue, issue_id, investment.id)
    if issue is None:
        raise HTTPException(404)
    return issue


def _cutouts(request: Request, investment: Investment) -> wycinki.Cutouts:
    return wycinki.Cutouts(request.app.state.data, investment.id, request.app.state.storage is not None)


def _contacts(data: Repository, investment: Investment) -> list[Contact]:
    """Najpierw osoby z tej inwestycji, bo zwykle to do nich idzie pytanie."""
    own = [*investment.contact_ids, investment.client_id]
    return sorted(data.all(Contact), key=lambda c: own.index(c.id) if c.id in own else len(own))


def _details(request: Request, investment: Investment, issue: Issue) -> dict:
    data = request.app.state.data
    return {
        "issue": issue,
        "open": is_open(issue),
        "cutouts": _cutouts(request, investment).of(issue),
        "comparison": compare(data, issue),
        "chosen": next((o for o in issue.options if o.id == issue.chosen_option_id), None),
        "contacts": _contacts(data, investment),
        "history": history(data, issue),
        "own": issue.kind is IssueKind.OWN,
        "categories": _categories(),
    }


def _categories() -> list[tuple[str, str]]:
    return [("", "Nie dotyczy jednej"), *((c.value, c.label) for c in Category)]


@router.get(ROOT)
def show(request: Request, investment: CurrentInvestment, data: Data, sprawa: str = ""):
    if sprawa and (issue := data.get(Issue, sprawa, investment.id)):
        return page(request, "sprawy/sprawa.html", investment=investment, **_details(request, investment, issue))
    issues, cutouts = data.all(Issue, investment.id), _cutouts(request, investment)
    positions = data.all(Position, investment.id)
    names = {p.id: p.name for p in positions}
    scope = Scope(data.all(ScopeEntry, investment.id), positions)
    outside = [i for i in issues if is_open(i) and not scope.matters(i)]
    return page(
        request, "sprawy/lista.html", investment=investment, gone=bool(sprawa),
        groups=[
            (title, [i for i in issues if i.status is status and i not in outside])
            for title, status in (
                ("Do ustalenia", IssueStatus.NEW),
                ("Czekają na odpowiedź", IssueStatus.ASKED),
                ("Rozstrzygnięte", IssueStatus.RESOLVED),
            )
        ] + [("Poza naszym zakresem", outside)],
        cutouts={i.id: cutouts.of(i) for i in issues if is_open(i)},
        positions={i.id: list(dict.fromkeys(names[p] for p in affected(i) if p in names)) for i in issues},
        contacts={c.id: c.name for c in data.all(Contact)},
    )


@router.get(ROOT + "/sprawa/{issue_id}")
def show_issue(request: Request, investment: CurrentInvestment, data: Data, issue_id: str):
    issue = _issue(investment, data, issue_id)
    return page(request, "sprawy/sprawa.html", investment=investment, **_details(request, investment, issue))


# Panele przy pozycji i elemencie rysunku


def _related(request: Request, investment: Investment, name: str, query: str, issues: list[Issue]):
    waiting = [i for i in issues if is_open(i)]
    return page(
        request, "sprawy/powiazane.html", investment=investment, name=name, query=query, issues=issues,
        # Jedną sprawę można rozstrzygnąć od razu, bez wybierania z listy.
        **(_details(request, investment, waiting[0]) if len(waiting) == 1 else {"issue": None}),
    )


@router.get(ROOT + "/pozycja/{position_id}")
def for_position(request: Request, investment: CurrentInvestment, data: Data, position_id: str):
    position = data.get(Position, position_id, investment.id)
    if position is None:
        raise HTTPException(404)
    issues = [i for i in data.all(Issue, investment.id) if concerns_position(i, position)]
    return _related(request, investment, _place(position), f"pozycja={position.id}", issues)


@router.get(ROOT + "/element/{element_id}")
def for_element(request: Request, investment: CurrentInvestment, data: Data, element_id: str):
    element = data.get(DrawingElement, element_id, investment.id)
    if element is None:
        raise HTTPException(404)
    positions = [
        p.id for p in data.all(Position, investment.id) if any(s.element_id == element.id for s in p.sources)
    ]
    issues = [
        i for i in data.all(Issue, investment.id)
        if concerns_element(i, element) or set(affected(i)) & set(positions)
    ]
    return _related(request, investment, element.name or element.kind, f"element={element.id}", issues)


def _place(position: Position) -> str:
    return f"{position.name}, {position.room}" if position.room else position.name


@router.get(ROOT + "/oznaczenia")
def marks(investment: CurrentInvestment, data: Data):
    """Ile nierozstrzygniętych spraw ma pozycja i element. Skrypt pokazuje to na cudzych ekranach."""
    issues = [i for i in data.all(Issue, investment.id) if is_open(i)]
    if not issues:
        return {"pozycja": {}, "element": {}}
    positions, elements, by_element = {}, {}, {}
    for position in data.all(Position, investment.id):
        if found := {i.id for i in issues if concerns_position(i, position)}:
            positions[position.id] = len(found)
        changing = {i.id for i in issues if position.id in affected(i)}
        for source in position.sources:
            if changing and source.element_id:
                by_element.setdefault(source.element_id, set()).update(changing)
    for element in data.all(DrawingElement, investment.id):
        found = {i.id for i in issues if concerns_element(i, element)} | by_element.get(element.id, set())
        if found:
            elements[element.id] = len(found)
    return {"pozycja": positions, "element": elements}


# Decyzje


@router.post(ROOT + "/sprawa/{issue_id}/decyzja")
def resolve(
    request: Request, user: User, investment: CurrentInvestment, data: Data, issue_id: str,
    wariant: Annotated[str, Form()] = "", odpowiedz: Text = "", tylko_odpowiedz: Annotated[bool, Form()] = False,
):
    issue, answer = _issue(investment, data, issue_id), odpowiedz.strip()
    if tylko_odpowiedz:
        if not answer:
            raise Conflict("Wpisz treść odpowiedzi.")
        event = data.change(user, f"Zapisano odpowiedź w sprawie: {issue.title}", Update(issue, answer=answer))
        return changed(request, event, address(issue))
    option = next((o for o in issue.options if o.id == wariant), None)
    if wariant and option is None:
        raise Conflict("Ta sprawa ma już inne warianty. Odśwież stronę.")
    if option is None and not answer:
        raise Conflict(
            "Wybierz wariant albo wpisz, co ustalono." if issue.options else "Wpisz, co ustalono."
        )
    what = f"{'Rozstrzygnięto sprawę' if is_open(issue) else 'Zmieniono decyzję w sprawie'}: {issue.title}"
    if option:
        what += f". Wybrano: {option.label}"
    event = data.change(user, what, *decide(data, issue, option, answer))
    return changed(request, event, address(issue))


@router.post(ROOT + "/sprawa/{issue_id}/wznow")
def reopen(request: Request, user: User, investment: CurrentInvestment, data: Data, issue_id: str):
    issue = _issue(investment, data, issue_id)
    event = data.change(user, f"Sprawa znów do ustalenia: {issue.title}", Update(issue, status=IssueStatus.NEW))
    return changed(request, event, address(issue))


def _addressee(data: Repository, id: str) -> Contact:
    if not id or (contact := data.get(Contact, id)) is None:
        raise Conflict("Wybierz, do kogo skierować sprawę.")
    return contact


@router.post(ROOT + "/zapytano")
def ask(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    sprawa: Ids = [], adresat: Annotated[str, Form()] = "",
):
    contact = _addressee(data, adresat)
    issues = [i for i in data.all(Issue, investment.id) if i.id in sprawa and is_open(i)]
    if not issues:
        raise Conflict("Żadna z tych spraw nie czeka już na ustalenie. Odśwież stronę.")
    what = f"Skierowano do: {contact.name}. "
    what += f"Sprawa: {issues[0].title}" if len(issues) == 1 else f"Liczba spraw: {len(issues)}"
    event = data.change(
        user, what, *(Update(i, status=IssueStatus.ASKED, addressee_id=contact.id) for i in issues)
    )
    return changed(request, event, address(issues[0]) if len(issues) == 1 else _root(investment))


def _root(investment: Investment) -> str:
    return f"/inwestycje/{investment.id}/sprawy"


# Własne sprawy


@router.get(ROOT + "/nowa")
def new(
    request: Request, investment: CurrentInvestment, data: Data, pozycja: str = "", element: str = ""
):
    position = data.get(Position, pozycja, investment.id) if pozycja else None
    place = data.get(DrawingElement, element, investment.id) if element else None
    return page(
        request, "sprawy/nowa.html", investment=investment, position=position, element=place,
        about=_place(position) if position else place and (place.name or place.kind),
        category=(position or place) and (position or place).category, categories=_categories(),
    )


def _category(value: str) -> Category | None:
    try:
        return Category(value) if value else None
    except ValueError:
        raise Conflict("Nie ma takiej kategorii. Odśwież stronę.") from None


def _title(value: str) -> str:
    if not value.strip():
        raise Conflict("Wpisz, co trzeba ustalić.")
    return value.strip()


def _quantity(text: str, label: str) -> Decimal | None:
    text = "".join(text.split()).replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = Decimal(-1)
    if not value.is_finite() or not 0 <= value < 10**9:
        raise Conflict(f"Ilość w wariancie „{label}” nie jest poprawną liczbą.")
    return value


@router.post(ROOT)
def add(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    tytul: Title, opis: Text = "", kategoria: Annotated[str, Form()] = "",
    pozycja: Annotated[str, Form()] = "", element: Annotated[str, Form()] = "",
    wariant: Annotated[list[str], Form(max_length=10)] = [],
    ilosc: Annotated[list[str], Form(max_length=10)] = [],
):
    sources: tuple[Source, ...] = ()
    position = None
    if pozycja and (position := data.get(Position, pozycja, investment.id)) is None:
        raise Conflict("Tej pozycji już nie ma. Odśwież stronę.")
    if position:
        sources = linked_source(position)
    elif element:
        place = data.get(DrawingElement, element, investment.id)
        if place is None:
            raise Conflict("Tego elementu już nie ma. Odśwież stronę.")
        sources = (Source(
            kind=SourceKind.DRAWING, description=place.name or place.kind,
            document_id=place.document_id, page=place.page, element_id=place.id,
        ),)

    def option(id: str, label: str, quantity: Decimal | None) -> Option:
        effects = (Effect(position_id=position.id, quantity=quantity),) if position and quantity is not None else ()
        return Option(id=id, label=label[:200], effects=effects)

    options = []
    for n, label in enumerate(wariant):
        text = ilosc[n] if n < len(ilosc) else ""
        if not label.strip() and not text.strip():
            continue
        quantity = _quantity(text, label.strip() or f"{n + 1}")
        options.append(option(f"wariant-{n + 1}", label.strip() or f"{number(quantity)} {position.unit if position else ''}".strip(), quantity))
    if position and position.quantity is not None:
        # Ten wariant wiąże też sprawę z pozycją, bo sprawa nie ma na to osobnego pola.
        keep = f"Zostaw {number(position.quantity)} {position.unit}"
        options.insert(0, option("bez-zmian", keep, position.quantity))
    issue = Issue(
        id=f"wlasna-{uuid4().hex[:12]}", investment_id=investment.id, kind=IssueKind.OWN,
        title=_title(tytul), description=opis.strip(), category=_category(kategoria),
        sources=sources, options=tuple(options),
    )
    event = data.change(user, f"Dopisano sprawę: {issue.title}", Save(issue))
    return changed(request, event, address(issue))


def _own(issue: Issue) -> Issue:
    if issue.kind is not IssueKind.OWN:
        raise Conflict("Tę sprawę znalazł program. Można ją rozstrzygnąć, ale nie zmienić ani usunąć.")
    return issue


@router.post(ROOT + "/sprawa/{issue_id}/popraw")
def edit(
    request: Request, user: User, investment: CurrentInvestment, data: Data, issue_id: str,
    tytul: Title, opis: Text = "", kategoria: Annotated[str, Form()] = "",
):
    issue = _own(_issue(investment, data, issue_id))
    title = _title(tytul)
    event = data.change(
        user, f"Poprawiono sprawę: {title}",
        Update(issue, title=title, description=opis.strip(), category=_category(kategoria)),
    )
    return changed(request, event, address(issue))


@router.post(ROOT + "/sprawa/{issue_id}/usun")
def remove(request: Request, user: User, investment: CurrentInvestment, data: Data, issue_id: str):
    issue = _own(_issue(investment, data, issue_id))
    event = data.change(user, f"Usunięto sprawę: {issue.title}", Delete(issue))
    return changed(request, event, _root(investment))


# Pismo


@router.get(ROOT + "/pismo")
def letter(
    request: Request, investment: CurrentInvestment, data: Data,
    sprawa: Annotated[list[str], Query(max_length=200)] = [], adresat: str = "",
):
    waiting = [i for i in data.all(Issue, investment.id) if is_open(i)]
    selected = [i for i in waiting if i.id in sprawa]
    contacts, cutouts = _contacts(data, investment), _cutouts(request, investment)
    asked = [i.addressee_id for i in selected if i.addressee_id]
    default = asked[0] if asked else contacts[0].id if contacts else ""
    return page(
        request, "sprawy/pismo.html", investment=investment, waiting=waiting, selected=selected,
        contacts=contacts, today=datetime.now(WARSAW),
        addressee=next((c for c in contacts if c.id == (adresat or default)), None),
        company=data.get(CompanySettings, "firma") or CompanySettings(),
        cutouts={i.id: cutouts.of(i) for i in selected},
    )


# Obrazy


def _area(text: str) -> tuple[float, float, float, float] | None:
    if not text:
        return None
    try:
        x0, y0, x1, y1 = area = tuple(float(v) for v in text.split(","))
    except ValueError:
        raise HTTPException(404) from None
    if not all(math.isfinite(v) and abs(v) < 50_000 for v in area) or not (x1 - x0 >= 10 and y1 - y0 >= 10):
        raise HTTPException(404)
    if not 0.1 <= (x1 - x0) / (y1 - y0) <= 10:
        raise HTTPException(404)
    return area


@router.get(ROOT + "/wycinek/{document_id}/{page_number}")
def cutout(
    request: Request, investment: CurrentInvestment, data: Data,
    document_id: Annotated[int, Path(ge=1, lt=2**63)], page_number: Annotated[int, Path(ge=1, le=10_000)],
    obszar: str = "",
):
    area, storage = _area(obszar), request.app.state.storage
    if storage is None:
        elements = [
            e for e in data.all(DrawingElement, investment.id) if (e.document_id, e.page) == (document_id, page_number)
        ]
        content, kind, cache = wycinki.draw(elements, area), "image/svg+xml", "private, no-cache"
    else:
        # Kontrakt dokumentu nie mówi, gdzie leży plik.
        with request.app.state.pool.connection() as conn:
            row = conn.execute(
                "SELECT storage_key FROM drawings WHERE id = %s AND investment_id = %s", (document_id, investment.id)
            ).fetchone()
        if row is None:
            raise HTTPException(404)
        try:
            content = wycinki.render(storage, row[0], page_number, area)
        except StorageError as error:
            log.exception("Nie udało się odczytać pliku z magazynu")
            raise HTTPException(502) from error
        kind, cache = "image/png", "private, max-age=86400"
    if content is None:
        raise HTTPException(404)
    return Response(content, media_type=kind, headers={
        "Cache-Control": cache, "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    })
