from fastapi import APIRouter, Request

from kosztorys.contracts import Contact, Document, Issue, IssueStatus, Position
from kosztorys.ui import CurrentInvestment, Data, Place, Screen, page

screen = Screen("Przegląd", Place.TAB, order=10, path="/inwestycje/{investment}")
router = APIRouter()


@router.get("/inwestycje/{investment_id}")
def show(request: Request, investment: CurrentInvestment, data: Data):
    client = investment.client_id and data.get(Contact, investment.client_id)
    issues = data.all(Issue, investment.id)
    return page(
        request,
        "przeglad/strona.html",
        investment=investment,
        client=client,
        documents=data.all(Document, investment.id),
        positions=sum(p.in_scope for p in data.all(Position, investment.id)),
        issues=[i for i in issues if i.status is not IssueStatus.RESOLVED],
        storage=request.app.state.storage is not None,
    )
