"""Strona kosztorysu."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from kosztorys import auth, db

COOKIE = "kosztorys_session"
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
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
            "SELECT name, created_at FROM investments ORDER BY id DESC"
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
