from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from kosztorys.contracts import (
    Contact,
    Document,
    Investment,
    InvestmentStatus,
    Issue,
    IssueStatus,
    Position,
    ScopeEntry,
)
from kosztorys.repository import Update
from kosztorys.rules import Scope
from kosztorys.ui import CurrentInvestment, Data, Place, Screen, User, address, changed, page

screen = Screen("Przegląd", Place.TAB, order=10, path="/inwestycje/{investment}")
router = APIRouter()
Text = Annotated[str, Form(max_length=200)]


@router.get("/inwestycje/{investment_id}")
def show(request: Request, investment: CurrentInvestment, data: Data):
    client = investment.client_id and data.get(Contact, investment.client_id)
    positions = data.all(Position, investment.id)
    scope = Scope(data.all(ScopeEntry, investment.id), positions)
    issues = data.all(Issue, investment.id)
    return page(
        request,
        "przeglad/strona.html",
        investment=investment,
        client=client,
        documents=data.all(Document, investment.id),
        positions=sum(map(scope.includes, positions)),
        issues=[i for i in issues if i.status is not IssueStatus.RESOLVED and scope.matters(i)],
        storage=request.app.state.storage is not None,
    )


def _form(request: Request, investment: Investment, values: dict, errors: dict | None = None):
    return page(
        request,
        "przeglad/dane.html",
        investment=investment,
        status=400 if errors else 200,
        values=values,
        errors=errors or {},
        statuses=list(InvestmentStatus),
    )


@router.get("/inwestycje/{investment_id}/dane")
def edit(request: Request, investment: CurrentInvestment):
    return _form(request, investment, dict(investment))


@router.post("/inwestycje/{investment_id}/dane")
def save(
    request: Request,
    user: User,
    data: Data,
    investment: CurrentInvestment,
    name: Text = "",
    status: Text = "",
    address_: Annotated[str, Form(alias="address", max_length=200)] = "",
    offer_due: Text = "",
    starts_on: Text = "",
):
    values = {
        "name": name.strip(), "status": status, "address": address_.strip(),
        "offer_due": offer_due, "starts_on": starts_on,
    }
    fields, errors = dict(values), {}
    if not fields["name"]:
        errors["name"] = "Wpisz nazwę."
    if status not in list(InvestmentStatus):
        errors["status"] = "Wybierz stan z listy."
    for key in ("offer_due", "starts_on"):
        try:
            fields[key] = date.fromisoformat(values[key]) if values[key] else None
        except ValueError:
            errors[key] = "Wpisz datę."
    if errors:
        return _form(request, investment, values, errors)
    fields = {key: value for key, value in fields.items() if value != getattr(investment, key)}
    back = address(investment)
    if not fields:
        return RedirectResponse(back, 303)
    what = f"Zmieniono stan inwestycji na „{status}”" if fields.keys() == {"status"} else "Zmieniono dane inwestycji"
    return changed(request, data.change(user, what, Update(investment, **fields)), back)
