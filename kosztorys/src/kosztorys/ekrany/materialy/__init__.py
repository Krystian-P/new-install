"""Materiały: tabela kosztorysu z ilościami, źródłami i poprawkami użytkownika."""

import json
from decimal import Decimal
from typing import Annotated
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Issue,
    Match,
    Position,
    PositionKind,
    ScopeEntry,
    Source,
    SourceKind,
)
from kosztorys.ekrany.materialy.arkusz import workbook
from kosztorys.ekrany.materialy.tabela import (
    FILTERS,
    GROUPINGS,
    make_groups,
    make_rows,
    parse_number,
)
from kosztorys.repository import Delete, NotFound, Repository, Save, Update
from kosztorys.rules import Scope, rounded
from kosztorys.ui import CurrentInvestment, Data, Place, Screen, User, announce, changed, number, page

screen = Screen("Materiały", Place.TAB, order=40)
router = APIRouter(prefix="/inwestycje/{investment_id}/materialy")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
Text = Annotated[str, Form(max_length=200)]


def _grouping(value: str) -> str:
    return value if value in GROUPINGS else "kategoria"


def _groups(data: Repository, investment_id: int, grouping: str):
    rows = make_rows(data, investment_id, data.all(Position, investment_id))
    return make_groups(rows, grouping)


def _error(text: str) -> Response:
    return Response(status_code=422, headers={"HX-Trigger": json.dumps({"blad": text})})


@router.get("")
def show(
    request: Request, investment: CurrentInvestment, data: Data,
    grupa: str = "", szukaj: str = "", pokaz: str = "", pozycja: str = "",
):
    grouping = _grouping(grupa)
    position = data.get(Position, pozycja, investment.id) if pozycja else None
    settings = data.get(CompanySettings, "firma") or CompanySettings()
    return page(
        request, "materialy/strona.html", investment=investment,
        groups=_groups(data, investment.id, grouping), grouping=grouping, groupings=GROUPINGS,
        filters=list(FILTERS.items()), search=szukaj, chosen=pokaz if pokaz in FILTERS else "",
        rates=settings.rates, opened=position, missing=bool(pozycja) and position is None,
        **_form_choices(), **(_details(data, position) if position else {}),
    )


@router.get("/lista")
def refresh(request: Request, investment: CurrentInvestment, data: Data, grupa: str = ""):
    groups = _groups(data, investment.id, _grouping(grupa))
    return page(request, "materialy/lista.html", investment=investment, groups=groups, opened=None)


@router.get("/arkusz")
def download(investment: CurrentInvestment, data: Data, grupa: str = ""):
    content = workbook(_groups(data, investment.id, _grouping(grupa)))
    name = quote(f"Materiały, {investment.name}.xlsx", safe="")
    return Response(content, media_type=XLSX, headers={
        "Content-Disposition": f"attachment; filename=\"materialy.xlsx\"; filename*=UTF-8''{name}",
        "Cache-Control": "private, no-store",
    })


@router.get("/szczegoly")
def details(
    request: Request, investment: CurrentInvestment, data: Data, pozycja: Annotated[str, Query()]
):
    position = data.get(Position, pozycja, investment.id)
    if position is None:
        raise HTTPException(404)
    return page(
        request, "materialy/szczegoly.html", investment=investment, opened=position,
        **_form_choices(), **_details(data, position),
    )


def _form_choices() -> dict:
    return {
        "categories": [(c.value, c.label) for c in Category],
        "kinds": [(k.value, k.value) for k in PositionKind],
    }


def _details(data: Repository, position: Position) -> dict:
    """Skąd ilość i dlaczego różni się od projektu."""
    investment_id = position.investment_id
    entered_by = None
    if position.entered is not None and position.certainty is not Certainty.MANUAL:
        entered_by = next(
            (event for event in data.events(investment_id) for old, new in zip(event.before, event.after)
             if new.kind == Position.kind_name and new.id == position.id and old.data and new.data
             and old.data["entered"] != new.data["entered"]),
            None,
        )
    return {
        "row": make_rows(data, investment_id, [position])[0],
        "entered_by": entered_by,
        "issues": [
            issue for issue in data.all(Issue, investment_id)
            if any(e.position_id == position.id for o in issue.options for e in o.effects)
        ],
        "scope": next(
            (s for s in data.all(ScopeEntry, investment_id)
             if (s.category, s.part) == (position.category, position.part)), None,
        ),
    }


def _chosen(data: Repository, investment_id: int, ids: str) -> list[Position]:
    """Pozycje o podanych identyfikatorach, rozdzielonych spacją."""
    wanted = set(ids.split())
    found = [p for p in data.all(Position, investment_id) if p.id in wanted]
    if not wanted or len(found) < len(wanted):
        raise NotFound("Tej pozycji już nie ma. Odśwież stronę.")
    return found


def _name(position: Position) -> str:
    return ", ".join(filter(None, (position.name, position.room)))


@router.post("/zmien")
def edit(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    ids: Annotated[str, Form()], pole: Annotated[str, Form()], wartosc: Text = "",
):
    """Zmienia jedną albo wiele pozycji i oddaje ich nowe wiersze."""
    try:
        value = parse_number(wartosc, signed=pole == "procent")
    except ValueError as error:
        return _error(str(error))
    positions = _chosen(data, investment.id, ids)
    one = positions[0] if len(positions) == 1 else None
    where = f": {_name(one)}" if one else ""  # przy wielu dochodzi liczba zmienionych
    match pole:
        case "ilosc":
            new = {p.id: {"entered": value} for p in positions}
            if not one:
                what = "Zmieniono ilość"
            elif value is not None:
                what = f"Wpisano {number(value)} {one.unit}{where}"
            elif one.calculated is not None:
                what = f"Przywrócono ilość programu{where}"
            else:
                what = f"Usunięto ilość{where}"
        case "zapas":
            if value is not None and value > 100:
                return _error("Zapas może wynosić najwyżej 100%.")
            new = {p.id: {"waste": value} for p in positions}
            amount = "z ustawień firmy" if value is None else f"{number(value)}%"
            what = f"Ustawiono zapas {amount}{where}"
        case "procent":
            if value is None or not -100 <= value <= 1000:
                return _error("Wpisz, o ile procent zmienić ilość, na przykład 10 albo -10.")
            new = {
                p.id: {"entered": rounded(p.quantity * (100 + value) / 100, p.unit)}
                for p in positions if p.quantity is not None
            }
            if any(v["entered"] >= 10**7 for v in new.values()):
                return _error("Wyszła zbyt duża ilość.")
            sign = "+" if value > 0 else ""
            what = f"Zmieniono ilość o {sign}{number(value)}%{where}"
        case "przywroc":
            new = {p.id: {"entered": None} for p in positions if p.calculated is not None}
            what = f"Przywrócono ilość programu{where}"
        case _:
            raise HTTPException(422)
    updates = [
        Update(p, **fields) for p in positions
        if (fields := new.get(p.id)) and any(getattr(p, k) != v for k, v in fields.items())
    ]
    if not one:
        what += f" w {len(updates)} pozycjach" if len(updates) != 1 else " w 1 pozycji"
    event = data.change(user, what, *updates) if updates else None
    wanted = {p.id for p in positions}
    fresh = [p for p in data.all(Position, investment.id) if p.id in wanted]
    response = page(
        request, "materialy/wiersze.html", investment=investment, opened=None,
        rows=make_rows(data, investment.id, fresh),
    )
    return announce(response, event) if event else response


def _clean(text: str) -> str:
    return "".join(c for c in " ".join(text.split()) if c.isprintable())


def _described(
    nazwa: Text, jednostka: Text, kategoria: Annotated[Category, Form()],
    rodzaj: Annotated[PositionKind, Form()], pomieszczenie: Text = "", kondygnacja: Text = "",
) -> dict:
    return {
        "name": _clean(nazwa), "unit": _clean(jednostka), "category": kategoria, "kind": rodzaj,
        "room": _clean(pomieszczenie), "floor": _clean(kondygnacja),
    }


Description = Annotated[dict, Depends(_described)]


@router.post("/dodaj")
def add(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    fields: Description, ilosc: Text = "",
):
    if not fields["name"] or not fields["unit"]:
        return _error("Wpisz nazwę i jednostkę.")
    try:
        entered: Decimal | None = parse_number(ilosc)
    except ValueError as error:
        return _error(str(error))
    position = Position(
        id=f"wlasna.{uuid4().hex}", investment_id=investment.id, entered=entered,
        certainty=Certainty.MANUAL, **fields,
        in_scope=Scope(data.all(ScopeEntry, investment.id)).covers(fields["category"]),
        sources=(Source(kind=SourceKind.MANUAL, description="Dopisane ręcznie"),),
    )
    event = data.change(user, f"Dodano pozycję: {_name(position)}", Save(position))
    response = changed(request, event, f"/inwestycje/{investment.id}/materialy?pozycja={position.id}")
    response.headers["X-Pozycja"] = position.id
    return response


@router.post("/opis")
def describe(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    fields: Description, id: Text,
):
    """Poprawia opis pozycji dopisanej ręcznie. Opis pozycji programu należy do programu."""
    position = _chosen(data, investment.id, id)[0]
    if position.certainty is not Certainty.MANUAL:
        return _error("Opis tej pozycji pochodzi z projektu.")
    if not fields["name"] or not fields["unit"]:
        return _error("Wpisz nazwę i jednostkę.")
    event = data.change(user, f"Poprawiono opis: {fields['name']}", Update(position, **fields))
    return changed(request, event, f"/inwestycje/{investment.id}/materialy?pozycja={position.id}")


@router.post("/usun")
def remove(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    ids: Annotated[str, Form()],
):
    positions = _chosen(data, investment.id, ids)
    if any(p.certainty is not Certainty.MANUAL for p in positions):
        return _error(
            "Usunąć można tylko pozycje dopisane ręcznie. "
            "Jeśli materiał z projektu nie jest potrzebny, wpisz ilość 0."
        )
    matches = {m.id: m for m in data.all(Match, investment.id)}
    operations = [Delete(item) for p in positions for item in (matches.get(p.id), p) if item]
    what = f"Usunięto: {_name(positions[0])}" if len(positions) == 1 else f"Usunięto własne pozycje ({len(positions)})"
    return changed(
        request, data.change(user, what, *operations), f"/inwestycje/{investment.id}/materialy"
    )
