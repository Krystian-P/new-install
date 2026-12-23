from fastapi import APIRouter, Request

from kosztorys.ui import Place, Screen, placeholder

screen = Screen("Klienci", Place.MENU, order=20)
router = APIRouter()


@router.get("/klienci")
def show(request: Request):
    return placeholder(request, "Klienci", "Tu będą dane kontaktowe klientów i ich inwestycje.")
