"""Dobór produktów: panel jednej pozycji oraz producenci i koszt całej kategorii."""

from datetime import date
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from starlette.datastructures import FormData

from kosztorys.contracts import Category, Match, Position, PositionKind
from kosztorys.ekrany.dobor.logika import Work, fit
from kosztorys.repository import Conflict, Delete, Save
from kosztorys.ui import CurrentInvestment, Data, On, Panel, Screen, User, changed, page

SHOWN = 10  # tyle propozycji i wyników szukania mieści się bez przewijania w nieskończoność

screen = Screen(
    "Dobór produktów",
    path="/inwestycje/{investment}/dobor",
    panels=(
        Panel("Dobierz produkt", "/inwestycje/{investment}/dobor/{id}", On.POSITION),
        Panel("Producenci i koszt", "/inwestycje/{investment}/dobor", On.INVESTMENT),
    ),
)
router = APIRouter(prefix="/inwestycje/{investment_id}/dobor")


def _work(data: Data, investment: CurrentInvestment) -> Work:
    return Work(data, investment, date.today())


async def _form(request: Request) -> FormData:
    return await request.form()


def _position(data: Data, investment: CurrentInvestment, position_id: str) -> Position:
    position = data.get(Position, position_id, investment.id)
    if position is None:
        raise HTTPException(404)
    return position


CurrentWork = Annotated[Work, Depends(_work)]
CurrentPosition = Annotated[Position, Depends(_position)]


def _count(number: int) -> str:
    few = number % 10 in (2, 3, 4) and number % 100 not in (12, 13, 14)
    return f"{number} " + ("pozycja" if number == 1 else "pozycje" if few else "pozycji")


@router.get("")
def systems(
    request: Request, investment: CurrentInvestment, work: CurrentWork,
    kategoria: str = "", a: str = "", b: str | None = None,
):
    categories = [c for c in Category if work.groups(c)]
    category = next((c for c in categories if c == kategoria), None)
    if category is None:
        # Na początek kategoria, w której jest co porównać.
        category = max(categories, key=lambda c: len(work.producers(c)), default=None)
    if category is None:
        return page(request, "dobor/strona.html", investment=investment, category=None)
    producers = work.producers(category)
    a = a if a in producers else ""
    if b is None:
        b = next((p for p in producers if p != a), "")
    elif b not in producers:
        b = ""
    groups = work.groups(category)
    names = [producer or "Obecny dobór" for producer in (a, b)]
    picks = [work.system(category, producer) for producer in (a, b)]
    costs = [work.costs(p) for p in picks]
    rows = [
        (group, [work.side(group, p, c) for p, c in zip(picks, costs, strict=True)])
        for group in groups
    ]
    common = [sides for _, sides in rows if all(side.cost is not None for side in sides)]
    changes = [
        (producer, _count(len(_changes(work, picks[n]))) if _changes(work, picks[n]) else "",
         sum(p.id not in picks[n] for g in groups for p in g))
        for n, producer in enumerate((a, b)) if producer and (n == 0 or a != b)
    ]
    return page(
        request, "dobor/strona.html", investment=investment, category=category,
        categories=categories, producers=producers, a=a, b=b, names=names, rows=rows,
        common=len(common), totals=[sum(sides[n].cost for sides in common) for n in (0, 1)],
        changes=changes, count=_count,
    )


def _changes(work: Work, picks: dict) -> list[str]:
    """Pozycje, w których ten system coś zmienia albo zatwierdza."""
    return [
        id for id, pick in picks.items()
        if not (m := work.matches.get(id)) or m.product_id != pick.product.id or not m.approved_by
    ]


@router.post("")
def change_producer(
    request: Request, user: User, data: Data, investment: CurrentInvestment, work: CurrentWork,
    kategoria: Annotated[Category, Form()], producent: Annotated[str, Form(min_length=1)],
):
    picks = work.system(kategoria, producent)
    ids = _changes(work, picks)
    if not ids:
        raise Conflict(f"Nie ma czego zmienić na: {producent}.")
    event = data.change(
        user, f"Zmieniono producenta na {producent}: {kategoria.label}, {_count(len(ids))}",
        *(_save(investment.id, id, picks[id], user.login) for id in ids),
    )
    query = urlencode({"kategoria": kategoria, "b": producent})
    return changed(request, event, f"/inwestycje/{investment.id}/dobor?{query}")


def _save(investment_id: int, id: str, pick, login: str) -> Save:
    return Save(Match(
        id=id, investment_id=investment_id, product_id=pick.product.id,
        price_id=pick.price and pick.price.id, approved_by=login,
    ))


@router.get("/{position_id}")
def show(
    request: Request, investment: CurrentInvestment, work: CurrentWork, position: CurrentPosition,
    q: str = "",
):
    q = q.strip()[:200]
    material = position.kind is PositionKind.MATERIAL
    proposals = work.proposals(position) if material else []
    results, found = work.search(position, q, SHOWN) if material and q else ([], 0)
    chosen = work.chosen(position)
    together = work.users(chosen.product) if chosen else []
    if chosen and not position.in_scope:
        together = [position, *together]
    purchase = chosen and work.purchase(chosen.product, together)
    return page(
        request, "dobor/pozycja.html", investment=investment, position=position, work=work,
        material=material, q=q, match=work.matches.get(position.id), chosen=chosen,
        fit=chosen and fit(position, chosen.product), purchase=purchase, together=len(together),
        proposals=proposals[:SHOWN], more=len(proposals) - SHOWN,
        results=results, found=found,
        twins=len(work.twins(position)) if material else 0, count=_count,
    )


@router.post("/{position_id}")
def choose(
    request: Request, user: User, data: Data, investment: CurrentInvestment, work: CurrentWork,
    position: CurrentPosition, form: Annotated[FormData, Depends(_form)],
):
    if position.kind is not PositionKind.MATERIAL:
        raise Conflict("Produkt dobiera się tylko do materiałów.")
    product = work.products.get(form.get("produkt"))
    if product is None:
        raise Conflict("Tego produktu nie ma już w katalogu. Odśwież stronę.")
    pick = work.pick(product, form.get(f"cena-{product.id}"))
    ids = [position.id]
    if form.get("takie-same"):
        ids += [p.id for p in work.twins(position)]
    what = f"Dobrano produkt {product.name} do: {position.name}"
    if len(ids) > 1:
        what += f" ({_count(len(ids))})"
    event = data.change(user, what, *(_save(investment.id, id, pick, user.login) for id in ids))
    return changed(request, event, _url(position))


@router.post("/{position_id}/usun")
def remove(
    request: Request, user: User, data: Data, work: CurrentWork, position: CurrentPosition
):
    match = work.matches.get(position.id)
    if match is None:
        raise Conflict("Ta pozycja nie ma już produktu.")
    event = data.change(user, f"Usunięto dobór produktu do: {position.name}", Delete(match))
    return changed(request, event, _url(position))


def _url(position: Position) -> str:
    return f"/inwestycje/{position.investment_id}/dobor/{position.id}"
