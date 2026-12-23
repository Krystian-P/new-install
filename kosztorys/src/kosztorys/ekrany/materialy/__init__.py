from fastapi import APIRouter, Request

from kosztorys.ui import CurrentInvestment, Place, Screen, placeholder

screen = Screen("Materiały", Place.TAB, order=40)
router = APIRouter()


@router.get("/inwestycje/{investment_id}/materialy")
def show(request: Request, investment: CurrentInvestment):
    return placeholder(request, "Materiały", "Tu będzie lista materiałów z ilościami i ich źródłami.", investment)
