from fastapi import APIRouter, Request

from kosztorys.ui import Place, Screen, placeholder

screen = Screen("Ustawienia", Place.MENU, order=40)
router = APIRouter()


@router.get("/ustawienia")
def show(request: Request):
    return placeholder(request, "Ustawienia", "Tu będą stawki, narzuty i zasady firmy.")
