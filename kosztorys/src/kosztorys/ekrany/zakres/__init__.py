"""Zakres prac: kto wykonuje daną część prac i co z tego wynika."""

from collections.abc import Iterable
from itertools import groupby
from typing import Annotated
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from starlette.datastructures import FormData

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Investment,
    Issue,
    Performer,
    Position,
    ScopeEntry,
    ScopeTemplate,
)
from kosztorys.ekrany.zakres.zakres import (
    WHOLE,
    Choices,
    Plan,
    Scope,
    describe,
    exclusions,
    part_name,
    template_choices,
)
from kosztorys.repository import Conflict, Repository, Save, Unchanged, Update
from kosztorys.ui import CurrentInvestment, Data, Panel, Screen, User, changed, page

screen = Screen(
    "Zakres prac",
    path="/inwestycje/{investment}/zakres",
    panels=(Panel("Zakres prac", "/inwestycje/{investment}/zakres"),),
)
router = APIRouter()

NAMES = {Performer.US: "my", Performer.OTHERS: "ktoś inny", Performer.UNKNOWN: "nie wiadomo"}
MAX_NAME = 80


async def _form(request: Request) -> FormData:
    return await request.form()


Form = Annotated[FormData, Depends(_form)]


def _scope(data: Repository, investment: Investment) -> Scope:
    return Scope(
        investment.id,
        data.all(ScopeEntry, investment.id),
        data.all(Position, investment.id),
        data.all(Issue, investment.id),
    )


def _templates(data: Repository) -> tuple[ScopeTemplate, ...]:
    settings = data.get(CompanySettings, "firma")
    return settings.scope_templates if settings else ()


def _choices(items: Iterable[tuple[str, object]]) -> Choices:
    """Wybory z adresu albo formularza: pole „kategoria/część” i wykonawca."""
    found: Choices = {}
    for key, value in items:
        category, slash, name = key.partition("/")
        if (
            slash and category in list(Category) and value in list(Performer)
            and len(name) <= 200 and name.isprintable()
        ):
            found[Category(category), part_name(name)] = Performer(value)
    return found


def _fields(choices: Choices) -> list[tuple[str, str]]:
    return [(f"{category}/{name}", str(performer)) for (category, name), performer in choices.items()]


def _url(investment: Investment, choices: Choices) -> str:
    """Adres wyboru z zaznaczeniami, których jeszcze nie zapisano."""
    return f"/inwestycje/{investment.id}/zakres?{urlencode(_fields(choices))}"


@router.get("/inwestycje/{investment_id}/zakres")
def show(request: Request, investment: CurrentInvestment, data: Data, wzor: str = ""):
    scope, templates = _scope(data, investment), _templates(data)
    wanted = _choices(request.query_params.multi_items())
    choices, silent = {p: wanted.get(p, now) for p, now in scope.current(wanted).items()}, []
    if used := next((t for t in templates if t.id == wzor), None):
        choices, silent = scope.with_template(used)
    counts: dict = {}
    for position in scope.positions:
        part = position.category, part_name(position.part)
        counts[part] = counts.get(part, 0) + 1
    outside = [p for p in scope.positions if not p.in_scope]
    return page(
        request, "zakres/strona.html", investment=investment, templates=templates,
        used=used, silent=[describe(part, choices) for part in silent],
        groups=[(c, list(items)) for c, items in groupby(choices.items(), lambda item: item[0][0])],
        counts=counts, performers=NAMES, whole=WHOLE, outside=outside,
        inside=len(scope.positions) - len(outside),
        unsaved=bool(used or scope.plan(choices).moves),
        strays=len(scope.plan({}).leaving), exclusions=exclusions(scope.current()),
    )


@router.get("/inwestycje/{investment_id}/zakres/podglad")
def preview(request: Request, investment: CurrentInvestment, data: Data):
    scope = _scope(data, investment)
    choices = _choices(request.query_params.multi_items())
    plan = scope.plan(choices)
    after = scope.current(choices) | choices
    return page(
        request, "zakres/podglad.html", investment=investment, plan=plan, fields=_fields(choices),
        back=_url(investment, choices), names=NAMES,
        moves=[(describe(m.part, after), m) for m in plan.moves],
        exclusions=exclusions(after),
    )


@router.post("/inwestycje/{investment_id}/zakres")
def save(request: Request, investment: CurrentInvestment, user: User, data: Data, form: Form):
    scope, choices = _scope(data, investment), _choices(form.multi_items())
    plan = scope.plan(choices)
    if plan.key != form.get("skutki"):
        raise Conflict(
            "W międzyczasie zmieniły się dane inwestycji. Wróć do wyboru i sprawdź skutki jeszcze raz."
        )
    if not plan.operations:
        raise Conflict("Nic się nie zmieniło, więc nie ma czego zapisać.")
    event = data.change(user, _what(plan, scope.current(choices)), *plan.operations)
    return changed(request, event, f"/inwestycje/{investment.id}/zakres")


def _what(plan: Plan, choices: Choices) -> str:
    if not plan.moves:
        return "Wyłączono z sumy pozycje, których firma nie robi"
    move = plan.moves[0]
    text = f"Zakres prac: {describe(move.part, choices)} – {NAMES[move.after]}"
    if len(plan.moves) > 1:
        text += f" i inne zmiany ({len(plan.moves) - 1})"
    return text


@router.get("/inwestycje/{investment_id}/zakres/wzor")
def name_template(request: Request, investment: CurrentInvestment, data: Data):
    return _template_page(request, investment, _choices(request.query_params.multi_items()))


def _template_page(
    request: Request, investment: Investment, choices: Choices, name="", error="", taken=False
):
    saved = {(c.category, c.part): c.performer for c in template_choices(choices)}
    return page(
        request, "zakres/wzor.html", investment=investment, fields=_fields(choices),
        back=_url(investment, choices), name=name, error=error, taken=taken, max_name=MAX_NAME,
        lines={
            NAMES[performer]: [describe(part, choices) for part, p in saved.items() if p is performer]
            for performer in (Performer.US, Performer.OTHERS)
        },
    )


@router.post("/inwestycje/{investment_id}/zakres/wzor")
def save_template(request: Request, investment: CurrentInvestment, user: User, data: Data, form: Form):
    choices = _choices(form.multi_items())
    name = " ".join(str(form.get("nazwa", "")).split())
    if not name or len(name) > MAX_NAME or not name.isprintable():
        return _template_page(
            request, investment, choices, name, f"Wpisz nazwę, najwyżej {MAX_NAME} znaków."
        )
    if not (saved := template_choices(choices)):
        raise Conflict("Najpierw zaznacz, kto wykonuje choć jedną część prac.")
    settings = data.get(CompanySettings, "firma")
    templates = settings.scope_templates if settings else ()
    old = next((t for t in templates if t.name.casefold() == name.casefold()), None)
    if old and form.get("zastap") != old.id:
        return _template_page(
            request, investment, choices, name, "Jest już typowy zakres o tej nazwie.", taken=old.id
        )
    new = ScopeTemplate(id=old.id if old else f"zakres-{uuid4().hex[:12]}", name=name, choices=saved)
    if old:
        templates = tuple(new if t is old else t for t in templates)
    else:
        templates = (*templates, new)
    operations = (
        (Unchanged(settings), Update(settings, scope_templates=templates)) if settings
        else (Save(CompanySettings(scope_templates=templates)),)
    )
    event = data.change(user, f"Zapisano typowy zakres „{name}”", *operations)
    return changed(request, event, _url(investment, choices))
