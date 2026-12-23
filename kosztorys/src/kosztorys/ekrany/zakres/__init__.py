from fastapi import APIRouter, Request

from kosztorys.ui import CurrentInvestment, Panel, Screen, placeholder

screen = Screen(
    "Zakres prac",
    path="/inwestycje/{investment}/zakres",
    panels=(Panel("Zakres prac", "/inwestycje/{investment}/zakres"),),
)
router = APIRouter()


@router.get("/inwestycje/{investment_id}/zakres")
def show(request: Request, investment: CurrentInvestment):
    return placeholder(
        request, "Zakres prac", "Tu zaznaczysz, które prace wykonuje firma, a które ktoś inny.", investment
    )
