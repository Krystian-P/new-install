"""Rysunki: strona projektu z zaznaczonymi elementami, pomiarem i poprawkami."""

import logging
import uuid
from decimal import Decimal, InvalidOperation
from math import dist, isfinite
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Path, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import TypeAdapter, ValidationError

from kosztorys.contracts import (
    Area,
    Category,
    Document,
    DocumentKind,
    DrawingElement,
    Investment,
    Issue,
    IssueStatus,
    Point,
    Position,
)
from kosztorys.ekrany.rysunki import podglad
from kosztorys.repository import Conflict, Delete, Repository, Save, Unchanged, Update
from kosztorys.storage import StorageError
from kosztorys.ui import (
    CurrentInvestment,
    Data,
    Place,
    Screen,
    User,
    address,
    announce,
    changed,
    is_htmx,
    page,
)

log = logging.getLogger(__name__)
screen = Screen("Rysunki", Place.TAB, order=30)
router = APIRouter()
previews = podglad.Previews()

BASE = "/inwestycje/{investment_id}/rysunki"
ROOM, NOTE, DEVICE = "pomieszczenie", "notatka", "urządzenie"
KINDS = ("rura", "pętla", DEVICE, ROOM)
METERS_PER_POINT = 0.0254 / 72
MAX_POINTS = 2000
MAX_COORDINATE = 20_000  # PDF nie pozwala na większą stronę niż 14 400 punktów.
GONE = "Tego elementu nie ma już na rysunku."

LAYERS = {
    **{c.value: c.label for c in Category},
    "pomieszczenia": "Pomieszczenia",
    "pozostale": "Pozostałe",
    "notatki": "Notatki",
    "sprawy": "Sprawy do ustalenia",
    "usuniete": "Usunięte",
}


def layer(element: DrawingElement) -> str:
    if element.rejected:
        return "usuniete"
    if element.kind == NOTE:
        return "notatki"
    if element.category:
        return element.category.value
    return "pomieszczenia" if element.kind == ROOM else "pozostale"


# Odczyt


def _number(text: str | None) -> int | None:
    """Numer z adresu. Błędny traktujemy jak brak, żeby stary link dalej coś pokazał."""
    ok = text and text.isascii() and text.isdigit() and len(text) < 19
    return int(text) if ok else None


def _area(text: str) -> Area | None:
    try:
        x0, y0, x1, y1 = (float(v) for v in text.split(","))
    except ValueError:
        return None
    if not all(isfinite(v) and abs(v) <= MAX_COORDINATE for v in (x0, y0, x1, y1)):
        return None
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _documents(data: Repository, investment_id: int) -> list[Document]:
    """Najpierw rzuty, a w każdej grupie kolejność dodania."""
    order = {DocumentKind.PLAN: 0, DocumentKind.DESCRIPTION: 2}
    return sorted(
        data.all(Document, investment_id), key=lambda d: (order.get(d.kind, 1), d.id)
    )


def _document(data: Repository, investment: Investment, id: int | None) -> Document:
    document = id and data.get(Document, id, investment.id)
    if not document:
        raise HTTPException(404)
    return document


def _element(data: Repository, investment: Investment, id: str) -> DrawingElement:
    element = data.get(DrawingElement, id, investment.id)
    if element is None:
        raise Conflict(f"{GONE} Odśwież stronę.")
    return element


def _elements(data: Repository, document: Document, number: int) -> list[DrawingElement]:
    return [
        e for e in data.all(DrawingElement, document.investment_id)
        if e.document_id == document.id and e.page == number
    ]


def _issues(data: Repository, document: Document, number: int) -> list[tuple[Issue, list[Area]]]:
    """Otwarte sprawy tej strony z miejscami na niej."""
    found = []
    for issue in data.all(Issue, document.investment_id):
        here = [
            s for s in issue.sources
            if s.document_id == document.id and (s.page or 1) == number
        ]
        if here and issue.status is not IssueStatus.RESOLVED:
            found.append((issue, [s.area for s in here if s.area]))
    return found


def _counted(data: Repository, investment_id: int) -> set[str]:
    """Elementy, z których wynika jakaś pozycja."""
    return {
        s.element_id for p in data.all(Position, investment_id) for s in p.sources if s.element_id
    }


def _uncounted(elements: list[DrawingElement], counted: set[str]) -> list[DrawingElement]:
    return [
        e for e in elements
        if not e.rejected and e.kind not in (ROOM, NOTE) and e.id not in counted
    ]


def _positions(data: Repository, element: DrawingElement, floor: str) -> list[Position]:
    """Pozycje ze źródłem w elemencie, a dla pomieszczenia wszystkie, które go dotyczą."""

    def matches(p: Position) -> bool:
        if any(s.element_id == element.id for s in p.sources):
            return True
        same_room = element.kind == ROOM and p.room and p.room in (element.room, element.name)
        return bool(same_room) and (not p.floor or not floor or p.floor == floor)

    return [p for p in data.all(Position, element.investment_id) if matches(p)]


def split_unit(name: str) -> tuple[str, str]:
    """„długość [m]” -> („długość”, „m”)"""
    label, bracket, unit = name.partition(" [")
    return (label, unit.removesuffix("]")) if bracket else (name, "")


def plain(value: float) -> str:
    """Liczba do pola formularza, bez utraty dokładności."""
    return format(Decimal(str(value)), "f").replace(".", ",")


def _details(
    request: Request,
    data: Repository,
    investment: Investment,
    document: Document,
    number: int,
    element: DrawingElement | None = None,
    issue: Issue | None = None,
    notice: str = "",
) -> dict:
    """Dane panelu obok rysunku: element, sprawa albo opis całej strony."""
    context = {"document": document, "number": number, "element": element, "issue": issue,
               "notice": notice, "base": BASE.format(investment_id=investment.id)}
    if element:
        dimensions = [(*split_unit(name), name, plain(v), v) for name, v in element.dimensions.items()]
        context |= {
            "positions": _positions(data, element, document.floor),
            "dimensions": dimensions,
            "is_note": element.kind == NOTE,
            "rooms": sorted({
                e.name for e in _elements(data, document, number)
                if e.kind == ROOM and e.name and not e.rejected
            }),
        }
    elif not issue:
        elements = _elements(data, document, number)
        context |= {
            "elements": [e for e in elements if not e.rejected and e.kind != NOTE],
            "uncounted": _uncounted(elements, _counted(data, investment.id)),
            "issues": [i for i, _ in _issues(data, document, number)],
        }
    return context


def _chosen(
    data: Repository, investment: Investment, element: str, issue: str
) -> tuple[DrawingElement | None, Issue | None]:
    return (
        data.get(DrawingElement, element, investment.id) if element else None,
        data.get(Issue, issue, investment.id) if issue else None,
    )


@router.get(BASE)
def show(
    request: Request,
    investment: CurrentInvestment,
    data: Data,
    dokument: str = "",
    strona: str = "",
    element: str = "",
    obszar: str = "",
):
    documents = _documents(data, investment.id)
    chosen, _ = _chosen(data, investment, element, "")
    if not documents:
        return page(request, "rysunki/pusto.html", investment=investment)
    if chosen:  # Element wie najlepiej, gdzie leży.
        document, number = _document(data, investment, chosen.document_id), chosen.page
    else:
        document = _document(data, investment, _number(dokument)) if dokument else documents[0]
        number = max(1, _number(strona) or 1)
        if document.pages:
            number = min(number, document.pages)
    area = _area(obszar)
    floors = [d.floor for d in documents if d.floor]
    plans = [
        (d, d.floor if floors.count(d.floor) == 1 else f"{d.floor}: {d.name}")
        for d in documents if d.floor
    ]
    settings = {
        "adres": BASE.format(investment_id=investment.id),
        "dokument": document.id,
        "strona": number,
        "element": chosen.id if chosen else None,
        "obszar": area,
        "podglad": request.app.state.storage is not None,
        "najwyzszyPoziom": podglad.MAX_LEVEL,
        "kwadrat": podglad.TILE,
    }
    return page(
        request, "rysunki/strona.html", investment=investment, plans=plans,
        others=[d for d in documents if not d.floor], settings=settings,
        categories=[(c.value, c.label) for c in Category], kinds=KINDS,
        layers=LAYERS,
        **_details(request, data, investment, document, number, chosen,
                   notice=GONE if element and not chosen else ""),
    )


@router.get(f"{BASE}/szczegoly")
def details(
    request: Request,
    investment: CurrentInvestment,
    data: Data,
    dokument: str = "",
    strona: str = "",
    element: str = "",
    sprawa: str = "",
):
    chosen, issue = _chosen(data, investment, element, sprawa)
    if not is_htmx(request):  # To tylko fragment. Cała strona jest pod stałym adresem.
        if chosen:
            return RedirectResponse(address(chosen), 303)
        return RedirectResponse(BASE.format(investment_id=investment.id), 303)
    document = _document(data, investment, _number(dokument))
    return page(
        request, "rysunki/szczegoly.html", investment=investment,
        **_details(request, data, investment, document, _number(strona) or 1, chosen, issue,
                   notice=GONE if element and not chosen else ""),
    )


@router.get(f"{BASE}/dane")
def elements_data(investment: CurrentInvestment, data: Data, dokument: str = "", strona: str = ""):
    """Wszystko, co przeglądarka rysuje na stronie."""
    document = _document(data, investment, _number(dokument))
    number = _number(strona) or 1
    counted = _counted(data, investment.id)
    elements = _elements(data, document, number)
    uncounted = {e.id for e in _uncounted(elements, counted)}
    return JSONResponse(
        {
            "skala": document.scale,
            "elementy": [
                {
                    "id": e.id,
                    "nazwa": e.name or e.kind,
                    "rodzaj": e.kind,
                    "pomieszczenie": e.room,
                    "warstwa": layer(e),
                    "linie": [[(round(x, 2), round(y, 2)) for x, y in line] for line in e.geometry],
                    "bezPozycji": e.id in uncounted,
                }
                for e in elements
            ],
            "sprawy": [
                {"id": issue.id, "nazwa": issue.title, "obszary": areas}
                for issue, areas in _issues(data, document, number) if areas
            ],
        },
        headers={"Cache-Control": "private, no-cache"},
    )


# Podgląd strony


def _preview(request: Request, document: Document, draw):
    storage = request.app.state.storage
    if storage is None:
        raise HTTPException(404)
    # Miejsca pliku w magazynie nie ma w kontrakcie dokumentu.
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "SELECT storage_key FROM drawings WHERE id = %s", (document.id,)
        ).fetchone()
    if row is None:
        raise HTTPException(404)
    try:
        return draw(row[0], storage.read)
    except podglad.NoSuchPage:
        raise HTTPException(404) from None
    except podglad.Unreadable as error:
        log.warning("Nie da się pokazać dokumentu %s: %s", document.id, error)
        raise HTTPException(422) from error
    except StorageError as error:
        log.exception("Nie udało się odczytać pliku z magazynu")
        raise HTTPException(502) from error


PageNumber = Annotated[int, Path(ge=1, le=100_000)]
DocumentId = Annotated[int, Path(ge=1, lt=2**63)]
# Wgrany plik się nie zmienia, więc przeglądarka może go chwilę pamiętać.
KEEP = {"Cache-Control": "private, max-age=3600"}


@router.get(f"{BASE}/podglad/{{document_id}}/{{number}}")
def preview_info(
    request: Request, investment: CurrentInvestment, data: Data,
    document_id: DocumentId, number: PageNumber,
):
    document = _document(data, investment, document_id)
    info = _preview(request, document, lambda key, read: previews.info(key, read, number))
    return JSONResponse(info, headers=KEEP)


@router.get(f"{BASE}/podglad/{{document_id}}/{{number}}/{{z}}/{{x}}/{{y}}.png")
def preview_tile(
    request: Request, investment: CurrentInvestment, data: Data,
    document_id: DocumentId, number: PageNumber,
    z: Annotated[int, Path(ge=0, le=podglad.MAX_LEVEL)],
    x: Annotated[int, Path(ge=0, le=1000)],
    y: Annotated[int, Path(ge=0, le=1000)],
):
    document = _document(data, investment, document_id)
    image = _preview(request, document, lambda key, read: previews.tile(key, read, number, z, x, y))
    if image is None:
        raise HTTPException(404)
    return Response(image, media_type="image/png", headers=KEEP)


# Zmiany

Points = TypeAdapter(tuple[Point, ...])
Text = Annotated[str, Form(max_length=2000)]


def _points(text: str) -> tuple[Point, ...]:
    try:
        points = Points.validate_json(text or "[]")
    except ValidationError:
        raise Conflict("Nie udało się odczytać zaznaczenia. Narysuj je jeszcze raz.") from None
    if len(points) > MAX_POINTS:
        raise Conflict(f"Zaznaczenie może mieć najwyżej {MAX_POINTS} punktów.")
    if not all(isfinite(v) and abs(v) <= MAX_COORDINATE for p in points for v in p):
        raise Conflict("Zaznaczenie wychodzi poza rysunek.")
    return tuple((round(x, 2), round(y, 2)) for x, y in points)


def _polygon_area(points: tuple[Point, ...]) -> float:
    pairs = zip(points, points[1:] + points[:1])
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in pairs)) / 2


def _inside(point: Point, polygon: tuple[Point, ...]) -> bool:
    x, y = point
    inside = False
    for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
    return inside


def _room_at(elements: list[DrawingElement], point: Point) -> str:
    rooms = [
        (_polygon_area(line), e.name) for e in elements
        if e.kind == ROOM and not e.rejected
        for line in e.geometry if len(line) > 2 and _inside(point, line)
    ]
    return min(rooms)[1] if rooms else ""


def _measured(kind: str, points: tuple[Point, ...], scale: int | None) -> dict[str, float]:
    if not scale or len(points) < 2:
        return {}
    k = METERS_PER_POINT * scale
    if kind == ROOM:
        return {"powierzchnia [m²]": round(_polygon_area(points) * k * k, 2)}
    return {"długość [m]": round(sum(map(dist, points, points[1:])) * k, 2)}


def _title(element: DrawingElement) -> str:
    text = " ".join((element.name or element.kind).split())
    return f"„{text if len(text) <= 60 else text[:59] + '…'}”"


@router.post(f"{BASE}/elementy")
def add(
    request: Request,
    user: User,
    investment: CurrentInvestment,
    data: Data,
    dokument: Annotated[str, Form()],
    rodzaj: Annotated[str, Form()],
    strona: Annotated[str, Form()] = "1",
    punkty: Annotated[str, Form(max_length=200_000)] = "",
    kategoria: Annotated[str, Form()] = "",
    nazwa: Text = "",
):
    document = _document(data, investment, _number(dokument))
    number = _number(strona) or 1
    points, name = _points(punkty), nazwa.strip()
    if rodzaj not in (*KINDS, NOTE):
        raise Conflict("Wybierz, co rysujesz.")
    needed = {NOTE: 1, DEVICE: 1, ROOM: 3}.get(rodzaj, 2)
    if len(points) < needed:
        raise Conflict(
            "Najpierw wskaż miejsce na rysunku." if needed == 1
            else f"Zaznacz na rysunku co najmniej {needed} punkty."
        )
    if rodzaj == NOTE and not name:
        raise Conflict("Wpisz treść notatki.")
    category = None
    if rodzaj not in (ROOM, NOTE):
        if kategoria not in set(Category):
            raise Conflict("Wybierz instalację.")
        category = Category(kategoria)
    if needed == 1:
        points = points[:1]
    elif rodzaj == ROOM and points[0] != points[-1]:
        points += points[:1]
    name = name or f"{rodzaj.capitalize()} bez nazwy"
    element = DrawingElement(
        id=f"reczny-{uuid.uuid4().hex[:12]}", investment_id=investment.id,
        document_id=document.id, page=number, category=category, kind=rodzaj, name=name,
        room=name if rodzaj == ROOM else _room_at(_elements(data, document, number), points[0]),
        geometry=(points,), dimensions=_measured(rodzaj, points, document.scale), manual=True,
    )
    what = "Dodano notatkę" if rodzaj == NOTE else "Dorysowano"
    event = data.change(user, f"{what}: {_title(element)}", Save(element))
    if not is_htmx(request):
        return changed(request, event, address(element))
    # Odpowiedzią jest od razu opis nowego elementu, bo przeglądarka nie zna jego numeru.
    return announce(
        page(request, "rysunki/szczegoly.html", investment=investment,
             **_details(request, data, investment, document, number, element)),
        event,
    )


def _dimension(text: str, label: str) -> float | None:
    text = "".join(text.split()).replace(",", ".")
    if not text:
        return None
    try:
        value = float(Decimal(text))
    except (InvalidOperation, ValueError):
        value = -1
    if not (isfinite(value) and 0 <= value <= 1e9):
        raise Conflict(f"Pole „{label}” musi być liczbą, na przykład 12,5.")
    return value


@router.post(f"{BASE}/elementy/{{element_id}}")
def edit(
    request: Request,
    user: User,
    investment: CurrentInvestment,
    data: Data,
    element_id: str,
    nazwa: Text = "",
    pomieszczenie: Text = "",
    nazwa_wymiaru: Annotated[list[str], Form()] = [],  # noqa: B006
    wymiar: Annotated[list[str], Form()] = [],  # noqa: B006
):
    element = _element(data, investment, element_id)
    name = nazwa.strip()
    if not name:
        raise Conflict("Treść notatki nie może być pusta." if element.kind == NOTE else "Wpisz nazwę.")
    dimensions = dict(element.dimensions)
    for key, text in zip(nazwa_wymiaru, wymiar):
        if key not in dimensions:
            raise Conflict("Wymiary zmieniły się w tym czasie. Odśwież stronę.")
        value = _dimension(text, split_unit(key)[0])
        if value is None:
            del dimensions[key]
        else:
            dimensions[key] = value
    fields = {"name": name, "dimensions": dimensions}
    if element.kind == ROOM:
        fields["room"] = name
    elif element.kind != NOTE:
        fields["room"] = pomieszczenie.strip()
    fields = {k: v for k, v in fields.items() if v != getattr(element, k)}
    if not fields:
        raise Conflict("Nic nie zostało zmienione.")
    # Po tych nazwach ponowny odczyt pozna, czego nie może nadpisać.
    corrected = tuple(dict.fromkeys([*element.corrected, *fields]))
    event = data.change(
        user, f"Poprawiono na rysunku: {_title(element)}",
        Unchanged(element), Update(element, **fields, corrected=corrected),
    )
    return changed(request, event, address(element))


@router.post(f"{BASE}/elementy/{{element_id}}/usun")
def remove(
    request: Request, user: User, investment: CurrentInvestment, data: Data, element_id: str
):
    element = _element(data, investment, element_id)
    # Wykryty element zostaje oznaczony, bo inaczej ponowny odczyt by go przywrócił.
    operation = Delete(element) if element.manual else Update(element, rejected=True)
    event = data.change(user, f"Usunięto z rysunku: {_title(element)}", operation)
    back = f"{BASE.format(investment_id=investment.id)}?dokument={element.document_id}&strona={element.page}"
    return changed(request, event, back)


@router.post(f"{BASE}/elementy/{{element_id}}/przywroc")
def restore(
    request: Request, user: User, investment: CurrentInvestment, data: Data, element_id: str
):
    element = _element(data, investment, element_id)
    event = data.change(
        user, f"Przywrócono na rysunku: {_title(element)}", Update(element, rejected=False)
    )
    return changed(request, event, address(element))


@router.post(f"{BASE}/skala/{{document_id}}")
def set_scale(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    document_id: DocumentId, skala: Annotated[str, Form(max_length=20)] = "",
):
    document = _document(data, investment, document_id)
    scale = _number(skala.strip().removeprefix("1:").strip())
    if not scale or scale > 100_000:
        raise Conflict("Wpisz skalę jako liczbę, na przykład 50 dla skali 1:50.")
    event = data.change(user, f"Ustawiono skalę 1:{scale}: „{document.name}”", Update(document, scale=scale))
    return changed(request, event, address(document))
