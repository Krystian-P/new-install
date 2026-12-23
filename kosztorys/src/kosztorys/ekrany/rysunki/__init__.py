from fastapi import APIRouter, Request

from kosztorys.ui import CurrentInvestment, Place, Screen, placeholder

screen = Screen("Rysunki", Place.TAB, order=30)
router = APIRouter()


@router.get("/inwestycje/{investment_id}/rysunki")
def show(request: Request, investment: CurrentInvestment):
    return placeholder(request, "Rysunki", "Tu będą rzuty z zaznaczonymi pętlami, rurami i pomieszczeniami.", investment)
