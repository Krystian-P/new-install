from fastapi import APIRouter, Request

from kosztorys.ui import Place, Screen, placeholder

screen = Screen("Katalog", Place.MENU, order=30)
router = APIRouter()


@router.get("/katalog")
def show(request: Request):
    return placeholder(request, "Katalog", "Tu będą produkty i ceny z hurtowni.")
