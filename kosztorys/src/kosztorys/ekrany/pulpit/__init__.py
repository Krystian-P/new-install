from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from kosztorys.contracts import Investment
from kosztorys.repository import Save
from kosztorys.ui import Data, Place, Screen, User, changed, page

screen = Screen("Pulpit", Place.MENU, order=10, path="/")
router = APIRouter()


@router.get("/")
def show(request: Request, data: Data):
    return page(request, "pulpit/strona.html", investments=data.all(Investment))


@router.post("/inwestycje")
def add(request: Request, user: User, data: Data, name: Annotated[str, Form(max_length=200)]):
    if not (name := name.strip()):
        return RedirectResponse("/", 303)
    investment = Investment(
        id=data.new_investment_id(), name=name, created_at=datetime.now(UTC)
    )
    event = data.change(user, f"Dodano inwestycję „{name}”", Save(investment))
    return changed(request, event, "/")
