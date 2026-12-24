"""Aplikacja: start, logowanie, wykryte ekrany i cofanie zmian."""

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from kosztorys import auth, db, storage
from kosztorys.database import DatabaseRepository
from kosztorys.repository import Conflict
from kosztorys.sample import SampleRepository
from kosztorys.screens import Installed, discover
from kosztorys.ui import COOKIE, Data, User, changed, current_user, is_htmx, make_templates, page


@asynccontextmanager
async def lifespan(app: FastAPI):
    source = os.environ.get("KOSZTORYS_DANE", "baza")
    if source not in ("baza", "przyklad"):
        raise RuntimeError("KOSZTORYS_DANE może mieć wartość „baza” albo „przyklad”.")
    sample = source == "przyklad"
    # Wgrany plik trafia do bazy, więc przy danych przykładowych nie ma dokąd.
    app.state.storage = None if sample else storage.from_settings()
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
        app.state.data = SampleRepository() if sample else DatabaseRepository(pool)
        yield


def healthz(request: Request):
    with request.app.state.pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


def login_form(request: Request):
    return page(request, "login.html", error=None)


def login(
    request: Request,
    login: Annotated[str, Form(max_length=200)],
    password: Annotated[str, Form(max_length=200)],
):
    with request.app.state.pool.connection() as conn:
        token = auth.log_in(conn, login, password)
    if token is None:
        return page(
            request,
            "login.html",
            status=401,
            error="Nie udało się zalogować. Sprawdź login i hasło. "
            "Po wielu próbach odczekaj 15 minut.",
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


def logout(request: Request):
    if token := request.cookies.get(COOKIE):
        with request.app.state.pool.connection() as conn:
            auth.log_out(conn, token)
    response = RedirectResponse("/logowanie", 303)
    response.delete_cookie(COOKIE)
    return response


def undo(
    request: Request, user: User, data: Data, event_id: int, back: Annotated[str, Form()] = "/"
) -> Response:
    # Tylko adres w tej aplikacji, bo pole formularza można podmienić.
    if not back.startswith("/") or back.startswith("//") or "\\" in back or not back.isprintable():
        back = "/"
    return changed(request, data.undo(event_id, user), back)


async def conflict(request: Request, error: Conflict) -> Response:
    if is_htmx(request):
        return Response(status_code=409, headers={"HX-Trigger": json.dumps({"blad": str(error)})})
    return page(request, "blad.html", status=409, title="Nie zapisano zmiany", text=str(error))


async def http_error(request: Request, error: HTTPException) -> Response:
    if error.status_code == 404 and not is_htmx(request):
        return page(
            request, "blad.html", status=404, title="Nie ma takiej strony",
            text="Adres jest błędny albo ktoś usunął to, czego szukasz.",
        )
    return await http_exception_handler(request, error)


def _remember(screen: Installed):
    def remember(request: Request) -> None:
        request.state.screen = screen

    return Depends(remember)


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.screens = discover()
    app.state.templates = make_templates(app.state.screens)
    app.add_exception_handler(Conflict, conflict)
    app.add_exception_handler(HTTPException, http_error)

    app.get("/healthz")(healthz)
    app.get("/logowanie", response_class=HTMLResponse)(login_form)
    app.post("/logowanie")(login)
    app.post("/wyloguj")(logout)
    app.post("/cofnij/{event_id}")(undo)
    for screen in app.state.screens:
        # Logowanie jest tutaj, żeby żaden ekran nie mógł o nim zapomnieć.
        app.include_router(
            screen.router, dependencies=[Depends(current_user), _remember(screen)]
        )
        if (folder := screen.folder / "static").is_dir():
            app.mount(f"/static/ekrany/{screen.name}", StaticFiles(directory=folder))
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"))
    return app


app = create_app()
