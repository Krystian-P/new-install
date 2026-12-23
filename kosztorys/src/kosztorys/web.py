"""Strona kosztorysu."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile

from kosztorys import auth, db, drawings, storage

log = logging.getLogger(__name__)
COOKIE = "kosztorys_session"
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.storage = storage.from_settings()
    target = db.ensure_database(
        os.environ["DATABASE_URL"], os.environ.get("KOSZTORYS_DB", "kosztorys")
    )
    db.migrate(target)
    with db.open_pool(target) as pool:
        with pool.connection() as conn:
            auth.create_first_user(
                conn,
                os.environ.get("ADMIN_LOGIN", ""),
                os.environ.get("ADMIN_PASSWORD", ""),
            )
        app.state.pool = pool
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def current_user(request: Request) -> tuple[int, str]:
    with request.app.state.pool.connection() as conn:
        user = auth.user_for(conn, request.cookies.get(COOKIE))
    if user is None:
        raise HTTPException(303, headers={"Location": "/logowanie"})
    return user


User = Annotated[tuple[int, str], Depends(current_user)]


@app.get("/healthz")
def healthz(request: Request):
    with request.app.state.pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/logowanie", response_class=HTMLResponse)
def login_form(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": None})


@app.post("/logowanie")
def login(
    request: Request,
    login: Annotated[str, Form(max_length=200)],
    password: Annotated[str, Form(max_length=200)],
):
    with request.app.state.pool.connection() as conn:
        token = auth.log_in(conn, login, password)
    if token is None:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "error": "Nie udało się zalogować. Sprawdź login i hasło. "
                "Po wielu próbach odczekaj 15 minut."
            },
            status_code=401,
        )
    response = RedirectResponse("/", 303)
    response.set_cookie(
        COOKIE,
        token,
        max_age=auth.SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=os.environ.get("COOKIE_SECURE", "1") != "0",
    )
    return response


@app.post("/wyloguj")
def logout(request: Request):
    if token := request.cookies.get(COOKIE):
        with request.app.state.pool.connection() as conn:
            auth.log_out(conn, token)
    response = RedirectResponse("/logowanie", 303)
    response.delete_cookie(COOKIE)
    return response


@app.get("/", response_class=HTMLResponse)
def investments(request: Request, user: User):
    with request.app.state.pool.connection() as conn:
        rows = conn.execute(
            "SELECT id, name, created_at FROM investments ORDER BY id DESC"
        ).fetchall()
    return templates.TemplateResponse(
        request, "investments.html", {"rows": rows, "login": user[1]}
    )


@app.post("/inwestycje")
def add_investment(
    request: Request, user: User, name: Annotated[str, Form(max_length=200)]
):
    if name.strip():
        with request.app.state.pool.connection() as conn:
            conn.execute(
                "INSERT INTO investments (name, created_by) VALUES (%s, %s)",
                (name.strip(), user[0]),
            )
    return RedirectResponse("/", 303)


def investment_page(
    request: Request, investment_id: int, error: str | None = None, status: int = 200
):
    with request.app.state.pool.connection() as conn:
        investment = conn.execute(
            "SELECT id, name FROM investments WHERE id = %s", (investment_id,)
        ).fetchone()
        files = conn.execute(
            "SELECT id, name, size, created_at FROM drawings "
            "WHERE investment_id = %s ORDER BY id DESC",
            (investment_id,),
        ).fetchall()
    if investment is None:
        raise HTTPException(404)
    return templates.TemplateResponse(
        request,
        "investment.html",
        {
            "investment": investment,
            "files": files,
            "error": error,
            "can_upload": request.app.state.storage is not None,
            "max_mb": drawings.MAX_MB,
        },
        status_code=status,
    )


@app.get("/inwestycje/{investment_id}", response_class=HTMLResponse)
def investment(request: Request, user: User, investment_id: int):
    return investment_page(request, investment_id)


def investment_exists(request: Request, investment_id: int) -> bool:
    with request.app.state.pool.connection() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM investments WHERE id = %s", (investment_id,)
            ).fetchone()
            is not None
        )


# Formularz czytamy ręcznie, bo FastAPI wczytałby cały plik przed sprawdzeniem logowania.
@app.post("/inwestycje/{investment_id}/pliki")
async def add_drawing(request: Request, user: User, investment_id: int):
    async def page(error: str, status: int):
        return await run_in_threadpool(
            investment_page, request, investment_id, error, status
        )

    if request.app.state.storage is None:
        return await page("Wgrywanie plików nie jest jeszcze włączone.", 503)
    length = request.headers.get("content-length", "")
    if not length.isdecimal():
        raise HTTPException(411)
    if int(length) > drawings.MAX_BYTES + 64 * 1024:  # Zapas na resztę formularza.
        return await page(
            f"Plik jest za duży. Największy dozwolony to {drawings.MAX_MB} MB.", 413
        )
    if not await run_in_threadpool(investment_exists, request, investment_id):
        raise HTTPException(404)
    async with request.form(max_files=1, max_fields=5) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile) or not file.filename:
            return await page("Wybierz plik PDF.", 400)
        try:
            await run_in_threadpool(
                drawings.add,
                request.app.state.pool,
                request.app.state.storage,
                investment_id,
                user[0],
                file.filename,
                file.file,
            )
        except drawings.Rejected as error:
            return await page(str(error), 400)
        except storage.StorageError:
            log.exception("Nie udało się zapisać pliku w magazynie")
            return await page(
                "Nie udało się zapisać pliku. Spróbuj ponownie za chwilę.", 502
            )
    return RedirectResponse(f"/inwestycje/{investment_id}", 303)


@app.get("/pliki/{drawing_id}")
def download_drawing(request: Request, user: User, drawing_id: int):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "SELECT investment_id, name, size, storage_key FROM drawings WHERE id = %s",
            (drawing_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(404)
    investment_id, name, size, key = row
    failed = "Nie udało się pobrać pliku. Spróbuj ponownie za chwilę."
    if request.app.state.storage is None:
        return investment_page(request, investment_id, failed, 503)
    try:
        content = request.app.state.storage.read(key)
    except storage.StorageError:
        log.exception("Nie udało się odczytać pliku z magazynu")
        return investment_page(request, investment_id, failed, 502)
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
