"""Wszystko, czego ekran potrzebuje od rdzenia.

Ekran importuje stąd zależności (`User`, `Data`, `CurrentInvestment`)
i oddaje stronę przez `page`, a po zapisie odpowiada przez `changed`.
"""

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path as FilePath
from typing import Annotated
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Path, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import FileSystemLoader

from kosztorys import auth, ekrany
from kosztorys.contracts import (
    Contact,
    Document,
    DrawingElement,
    Event,
    Investment,
    Issue,
    Position,
    Source,
    SourceKind,
)
from kosztorys.repository import Repository, Who
from kosztorys.screens import Installed, On, Panel, Place, Screen

__all__ = [
    "CurrentInvestment", "Data", "On", "Panel", "Place", "Screen", "User",
    "address", "announce", "changed", "page", "placeholder",
]

COOKIE = "kosztorys_session"
HERE = FilePath(__file__).parent
WARSAW = ZoneInfo("Europe/Warsaw")
PANEL = "panel-tresc"  # tu htmx wkłada treść panelu bocznego


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def current_user(request: Request) -> Who:
    with request.app.state.pool.connection() as conn:
        user = auth.user_for(conn, request.cookies.get(COOKIE))
    if user is None:
        if is_htmx(request):  # Zwykłe przekierowanie wstawiłoby logowanie w środek strony.
            raise HTTPException(401, headers={"HX-Redirect": "/logowanie"})
        raise HTTPException(303, headers={"Location": "/logowanie"})
    request.state.user = Who(*user)
    return request.state.user


def _data(request: Request) -> Repository:
    return request.app.state.data


User = Annotated[Who, Depends(current_user)]
Data = Annotated[Repository, Depends(_data)]


def _investment(
    user: User, data: Data, investment_id: Annotated[int, Path(ge=1, lt=2**63)]
) -> Investment:
    investment = data.get(Investment, investment_id)
    if investment is None:
        raise HTTPException(404)
    return investment


# Wymaga {investment_id} w adresie. Nieistniejąca inwestycja daje stronę 404.
CurrentInvestment = Annotated[Investment, Depends(_investment)]


def address(item: Investment | Contact | Document | DrawingElement | Position | Issue) -> str:
    """Stały adres obiektu. Tak ekrany prowadzą do siebie nawzajem."""
    match item:
        case Investment():
            return f"/inwestycje/{item.id}"
        case Contact():
            return f"/klienci/{item.id}"
        case Document():
            screen, query = "rysunki", {"dokument": item.id}
        case DrawingElement():
            screen = "rysunki"
            query = {"dokument": item.document_id, "strona": item.page, "element": item.id}
        case Position():
            screen, query = "materialy", {"pozycja": item.id}
        case Issue():
            screen, query = "sprawy", {"sprawa": item.id}
        case _:
            raise TypeError(f"{type(item).__name__} nie ma swojego adresu.")
    return f"/inwestycje/{item.investment_id}/{screen}?{urlencode(query)}"


def source_address(source: Source, investment_id: int) -> str | None:
    """Miejsce w projekcie albo None, gdy źródłem nie jest dokument."""
    if source.document_id is None:
        return None
    query = {"dokument": source.document_id}
    if source.page:
        query["strona"] = source.page
    if source.element_id:
        query["element"] = source.element_id
    if source.area:
        query["obszar"] = ",".join(f"{v:g}" for v in source.area)
    return f"/inwestycje/{investment_id}/rysunki?{urlencode(query, safe=',')}"


def number(value: Decimal | float | None, places: int = 2) -> str:
    """2527.30 -> „2 527,3”. Zera na końcu znikają."""
    if value is None:
        return "–"
    text = f"{value:,.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    text = "0" if text == "-0" else text
    return text.replace(",", "\u00a0").replace(".", ",")


def money(value: Decimal | None) -> str:
    if value is None:
        return "–"
    return f"{value:,.2f}".replace(",", "\u00a0").replace(".", ",") + "\u00a0zł"


def day(value: date | datetime | None) -> str:
    if value is None:
        return "–"
    if isinstance(value, datetime):
        value = value.astimezone(WARSAW)
    return value.strftime("%d.%m.%Y")


def moment(value: datetime) -> str:
    return value.astimezone(WARSAW).strftime("%d.%m.%Y, %H:%M")


def static(path: str) -> str:
    """Adres pliku z wersją, żeby przeglądarka nie trzymała starego po wdrożeniu."""
    parts = path.removeprefix("/static/").split("/")
    file = HERE / "static" / parts[0]
    if parts[0] == "ekrany":
        file = next(
            (f for root in ekrany.__path__
             if (f := FilePath(root, parts[1], "static", *parts[2:])).is_file()),
            file,
        )
    return f"{path}?v={file.stat().st_mtime_ns:x}"


def make_templates(screens: list[Installed]) -> Jinja2Templates:
    # Szablon ekranu nazywa się „folder/plik.html”, a wspólny po prostu „plik.html”.
    env_loader = FileSystemLoader([HERE / "templates", *ekrany.__path__])
    templates = Jinja2Templates(directory=HERE / "templates")
    env = templates.env
    env.loader = env_loader
    env.filters |= {"liczba": number, "kwota": money, "dzien": day, "chwila": moment}

    def panels_on(on: str) -> list[Panel]:
        return [p for s in screens for p in s.screen.panels if p.on == On(on)]

    env.globals |= {
        "static": static, "address": address, "source_address": source_address,
        "panels_on": panels_on, "SourceKind": SourceKind,
    }
    return templates


def page(
    request: Request,
    template: str,
    *,
    investment: Investment | None = None,
    status: int = 200,
    **context,
) -> HTMLResponse:
    """Strona ekranu, na przykład `page(request, "klienci/strona.html", ...)`.

    Ten sam szablon jest całą stroną albo treścią panelu bocznego, zależnie od
    tego, skąd przyszło żądanie. Zaczyna się od `{% extends layout %}`.
    """
    state = request.app.state
    in_panel = is_htmx(request) and request.headers.get("hx-target") == PANEL
    current: Installed | None = getattr(request.state, "screen", None)
    # Style paneli są potrzebne wszędzie, bo panel otwiera się na cudzym ekranie.
    with_assets = [s for s in state.screens if s is current or s.screen.panels]
    context |= {
        "layout": "panel.html" if in_panel else "base.html",
        "user": getattr(request.state, "user", None),
        "investment": investment,
        "current": current,
        "menu": [s for s in state.screens if s.screen.place is Place.MENU],
        "tabs": [s for s in state.screens if s.screen.place is Place.TAB],
        "styles": [url for s in with_assets if (url := s.asset("styl.css"))],
        "scripts": [url for s in with_assets if (url := s.asset("skrypt.js"))],
        "last_change": None if in_panel else _last_change(request),
        "here": _here(request),
    }
    return state.templates.TemplateResponse(
        request, template, context, status_code=status,
        headers={"Vary": "HX-Request, HX-Target", "Cache-Control": "private, no-cache"},
    )


def _here(request: Request) -> str:
    query = [(k, v) for k, v in request.query_params.multi_items() if k != "zmiana"]
    path = request.url.path if request.method == "GET" else "/"
    return path + (f"?{urlencode(query)}" if query else "")


def _last_change(request: Request) -> Event | None:
    value = request.query_params.get("zmiana", "")
    if getattr(request.state, "user", None) is None or not (value.isascii() and value.isdigit()):
        return None
    return request.app.state.data.event(int(value)) if len(value) < 19 else None


def placeholder(
    request: Request, title: str, text: str, investment: Investment | None = None
) -> HTMLResponse:
    """Ekran, który dopiero powstanie."""
    return page(request, "w_budowie.html", investment=investment, title=title, text=text)


def announce(response: Response, event: Event) -> Response:
    """Dokłada do odpowiedzi htmx komunikat o zmianie z przyciskiem „Cofnij”.

    Przeglądarka dostaje zdarzenie `zmiana`. Fragment, który ma się wtedy
    odświeżyć, ma atrybut hx-trigger="zmiana from:body".
    """
    response.headers["HX-Trigger"] = json.dumps({"zmiana": {"id": event.id, "opis": event.what}})
    return response


def changed(request: Request, event: Event, back: str) -> Response:
    """Odpowiedź po zapisie: komunikat z „Cofnij” i powrót na `back`."""
    if is_htmx(request):
        return announce(Response(status_code=204), event)
    return RedirectResponse(with_change(back, event), 303)


def with_change(url: str, event: Event) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "zmiana"]
    return parts._replace(query=urlencode([*query, ("zmiana", event.id)])).geturl()
