import logging
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, StreamingResponse
from starlette.datastructures import UploadFile

from kosztorys import drawings, storage
from kosztorys.contracts import Document, Investment
from kosztorys.ui import CurrentInvestment, Data, Place, Screen, User, page

log = logging.getLogger(__name__)
screen = Screen("Dokumenty", Place.TAB, order=20)
router = APIRouter()


def files_page(
    request: Request, investment: Investment, error: str | None = None, status: int = 200
):
    return page(
        request,
        "dokumenty/strona.html",
        investment=investment,
        status=status,
        files=request.app.state.data.all(Document, investment.id),
        error=error,
        storage=request.app.state.storage is not None,
        max_mb=drawings.MAX_MB,
    )


@router.get("/inwestycje/{investment_id}/dokumenty")
def show(request: Request, investment: CurrentInvestment):
    return files_page(request, investment)


# Formularz czytamy ręcznie, bo FastAPI wczytałby cały plik przed sprawdzeniem logowania.
@router.post("/inwestycje/{investment_id}/pliki")
async def add(request: Request, user: User, investment: CurrentInvestment):
    async def failed(error: str, status: int):
        return await run_in_threadpool(files_page, request, investment, error, status)

    if request.app.state.storage is None:
        return await failed("Wgrywanie plików nie jest jeszcze włączone.", 503)
    length = request.headers.get("content-length", "")
    if not length.isdecimal():
        raise HTTPException(411)
    if int(length) > drawings.MAX_BYTES + 64 * 1024:  # Zapas na resztę formularza.
        return await failed(
            f"Plik jest za duży. Największy dozwolony to {drawings.MAX_MB} MB.", 413
        )
    async with request.form(max_files=1, max_fields=5) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile) or not file.filename:
            return await failed("Wybierz plik PDF.", 400)
        try:
            await run_in_threadpool(
                drawings.add,
                request.app.state.pool,
                request.app.state.storage,
                investment.id,
                user.id,
                file.filename,
                file.file,
            )
        except drawings.Rejected as error:
            return await failed(str(error), 400)
        except storage.StorageError:
            log.exception("Nie udało się zapisać pliku w magazynie")
            return await failed("Nie udało się zapisać pliku. Spróbuj ponownie za chwilę.", 502)
    return RedirectResponse(f"/inwestycje/{investment.id}/dokumenty", 303)


@router.get("/pliki/{drawing_id}")
def download(request: Request, data: Data, drawing_id: Annotated[int, Path(ge=1, lt=2**63)]):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "SELECT investment_id, name, size, storage_key FROM drawings WHERE id = %s",
            (drawing_id,),
        ).fetchone()
    investment = row and data.get(Investment, row[0])
    if not investment:
        raise HTTPException(404)
    _, name, size, key = row
    failed = "Nie udało się pobrać pliku. Spróbuj ponownie za chwilę."
    if request.app.state.storage is None:
        return files_page(request, investment, failed, 503)
    try:
        content = request.app.state.storage.read(key)
    except storage.StorageError:
        log.exception("Nie udało się odczytać pliku z magazynu")
        return files_page(request, investment, failed, 502)
    return StreamingResponse(
        content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
            "Content-Length": str(size),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
