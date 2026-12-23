"""Podgląd wspólnych klocków dla osób, które robią ekrany. Nie ma go w menu."""

from fastapi import APIRouter, Request

from kosztorys.contracts import Position
from kosztorys.sample import SampleRepository
from kosztorys.sample_data import BIG
from kosztorys.ui import Screen, page

screen = Screen("Klocki")
router = APIRouter()


@router.get("/klocki")
def show(request: Request):
    positions = SampleRepository().all(Position, BIG)
    # Po jednym przykładzie każdego rodzaju źródła.
    sources = {p.sources[0].kind: p.sources[0] for p in reversed(positions)}
    return page(
        request, "klocki/strona.html", positions=positions[:6], sources=sources.values(), example=BIG
    )


@router.get("/klocki/panel")
def panel(request: Request):
    return page(request, "klocki/panel.html")
