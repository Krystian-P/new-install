from fastapi import APIRouter, Request

from kosztorys.ui import CurrentInvestment, Place, Screen, placeholder

screen = Screen("Sprawy", Place.TAB, order=50)
router = APIRouter()


@router.get("/inwestycje/{investment_id}/sprawy")
def show(request: Request, investment: CurrentInvestment):
    return placeholder(request, "Sprawy", "Tu będą rozbieżności i braki w projekcie, które trzeba ustalić.", investment)
