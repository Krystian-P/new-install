from fastapi import APIRouter, Request

from kosztorys.ui import CurrentInvestment, Place, Screen, placeholder

screen = Screen("Oferta", Place.TAB, order=60)
router = APIRouter()


@router.get("/inwestycje/{investment_id}/oferta")
def show(request: Request, investment: CurrentInvestment):
    return placeholder(request, "Oferta", "Tu powstanie oferta dla klienta.", investment)
