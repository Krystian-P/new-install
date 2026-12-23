from fastapi import APIRouter, Request

from kosztorys.ui import CurrentInvestment, Place, Screen, placeholder

screen = Screen("Historia", Place.TAB, order=70)
router = APIRouter()


@router.get("/inwestycje/{investment_id}/historia")
def show(request: Request, investment: CurrentInvestment):
    return placeholder(request, "Historia", "Tu będzie widać, kto i co zmienił w inwestycji.", investment)
