import re
from decimal import Decimal

import pytest
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from fastapi.testclient import TestClient
from kosztorys import drawings, ekrany, ui
from kosztorys.contracts import Document, DocumentKind, Source, SourceKind
from kosztorys.repository import Conflict, Update, Who
from kosztorys.sample import SampleRepository
from kosztorys.web import app, create_app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
HTMX = {"HX-Request": "true"}

SCREEN = '''
from fastapi import APIRouter, Request
from kosztorys.ui import {investment}Place, Screen, page

screen = Screen("{label}", Place.{place}, order=25)
router = APIRouter()

@router.get("{path}")
def show(request: Request{argument}):
    return page(request, "{name}/strona.html"{context})
'''


def add_screen(root, name, label, place):
    tab = place == "TAB"
    folder = root / name
    (folder / "static").mkdir(parents=True)
    (folder / "__init__.py").write_text(
        SCREEN.format(
            name=name, label=label, place=place,
            path=f"/inwestycje/{{investment_id}}/{name}" if tab else f"/{name}",
            investment="CurrentInvestment, " if tab else "",
            argument=", investment: CurrentInvestment" if tab else "",
            context=", investment=investment" if tab else "",
        ),
        encoding="utf-8",
    )
    (folder / "strona.html").write_text(
        "{% extends layout %}{% block title %}Próba{% endblock %}{% block body %}Treść próby{% endblock %}",
        encoding="utf-8",
    )
    (folder / "static" / "styl.css").write_text(".x{}")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(ekrany, "__path__", [*ekrany.__path__, str(tmp_path)])
    return tmp_path


@pytest.fixture
def sample(settings, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KOSZTORYS_DANE", "przyklad")
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        yield c


@needs_database
def test_new_folder_is_enough_to_add_screen(settings, folder, monkeypatch):  # noqa: F811
    add_screen(folder, "faktury_proba", "Faktury", "MENU")
    add_screen(folder, "notatki_proba", "Notatki", "TAB")
    monkeypatch.setenv("KOSZTORYS_DANE", "przyklad")
    with TestClient(create_app(), base_url="https://testserver") as c:
        r = c.get("/faktury_proba", follow_redirects=False)
        assert r.headers["location"] == "/logowanie"  # Ekran sam nie pilnuje logowania.
        c.post("/logowanie", data=LOGIN)
        home = c.get("/").text
        menu = re.search(r'<nav class="menu".*?</nav>', home, re.S)[0]
        assert re.findall(r">([^<>]+)</a>", menu) == [
            "Pulpit", "Klienci", "Faktury", "Katalog", "Ustawienia",
        ]
        page = c.get("/faktury_proba").text
        assert "Treść próby" in page
        assert 'href="/faktury_proba" aria-current="page"' in page
        style = re.search(r'href="(/static/ekrany/faktury_proba/styl.css[^"]*)"', page)[1]
        assert c.get(style).text == ".x{}"
        assert "faktury_proba/styl.css" not in home
        assert 'href="/inwestycje/1/notatki_proba"' in c.get("/inwestycje/1/sprawy").text
        assert "Treść próby" in c.get("/inwestycje/1/notatki_proba").text


def test_broken_screens_stop_start(folder):
    add_screen(folder, "bez_opisu", "X", "MENU")
    (folder / "bez_opisu" / "__init__.py").write_text("")
    with pytest.raises(RuntimeError, match="bez_opisu"):
        create_app()


def test_two_screens_cannot_share_address(folder):
    add_screen(folder, "drugi_katalog", "X", "MENU")
    file = folder / "drugi_katalog" / "__init__.py"
    file.write_text(file.read_text().replace('"/drugi_katalog"', '"/katalog"'))
    with pytest.raises(RuntimeError, match="/katalog mają dwa ekrany"):
        create_app()


@needs_database
def test_every_screen_opens_and_requires_login(sample):
    urls = ["/klocki", "/klocki/panel", *(s.url(1) for s in app.state.screens)]
    assert "/klienci" in urls and "/inwestycje/1/materialy" in urls
    for url in urls:
        assert sample.get(url).status_code == 200, url
    for url in ("/inwestycje/999", "/inwestycje/999/materialy", "/nie-ma"):
        r = sample.get(url)
        assert r.status_code == 404 and "Nie ma takiej strony" in r.text
    sample.cookies.clear()
    for url in urls:
        r = sample.get(url, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, "/logowanie"), url
        r = sample.get(url, headers=HTMX, follow_redirects=False)
        assert (r.status_code, r.headers["hx-redirect"]) == (401, "/logowanie"), url


@needs_database
def test_panel_is_page_without_frame(sample):
    url = "/inwestycje/1/zakres"
    assert f'href="{url}" data-panel' in sample.get("/inwestycje/1/historia").text
    whole = sample.get(url).text
    inside = sample.get(url, headers=HTMX | {"HX-Target": "panel-tresc"}).text
    assert "<html" in whole and "<html" not in inside
    assert "<h2>Zakres prac</h2>" in inside


@needs_database
def test_undo_after_adding(settings):  # noqa: F811
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        r = c.post("/inwestycje", data={"name": "Pomyłka"})
        action = re.search(r'action="(/cofnij/\d+)"', r.text)[1]
        assert 'name="back" value="/"' in r.text
        r = c.post(action, data={"back": "//example.com"}, follow_redirects=False)
        assert r.headers["location"].startswith("/?zmiana=")
        assert not re.search(r'href="/inwestycje/\d+"', c.get("/").text)
        r = c.post(action)
        assert r.status_code == 409 and "Nie można tego cofnąć" in r.text
        r = c.post(action, headers=HTMX)
        assert r.status_code == 409 and '"blad"' in r.headers["hx-trigger"]


@needs_database
def test_file_becomes_document_and_keeps_its_description(settings):  # noqa: F811
    import io

    class Storage:
        def save(self, key, file): ...

    with client() as c:
        c.post("/logowanie", data=LOGIN)
        c.post("/inwestycje", data={"name": "Dom"})
        data, who = app.state.data, Who(1, "szef")
        drawings.add(app.state.pool, Storage(), 1, 1, "Rzut.pdf", io.BytesIO(b"%PDF-1.7"))
        file = data.all(Document, 1)[0]
        uploaded = data.events(1)[0]
        assert (uploaded.what, uploaded.who) == ("Wgrano plik „Rzut.pdf”", "szef")
        assert Document.model_validate(uploaded.after[0].data) == file
        with pytest.raises(Conflict, match="Wgranego pliku"):
            data.undo(uploaded.id, who)
        assert (file.name, file.size, file.kind) == ("Rzut.pdf", 8, DocumentKind.UNKNOWN)
        event = data.change(who, "Poprawiono rodzaj", Update(file, kind=DocumentKind.PLAN, scale=50))
        assert data.get(Document, file.id, 1).scale == 50
        assert data.get(Document, file.id, 2) is None
        data.undo(event.id, who)
        assert data.get(Document, file.id, 1) == file


@needs_database
def test_investment_details_can_be_changed(sample):
    url = "/inwestycje/2/dane"
    assert f'href="{url}"' in sample.get("/inwestycje/2").text
    assert 'value="Szeregowiec próbny, sam wod-kan"' in sample.get(url).text
    form = {"name": " Nowa ", "status": "wygrana", "address": "", "offer_due": "2027-02-01"}
    r = sample.post(url, data=form)
    assert "<h1>Nowa</h1>" in r.text and "01.02.2027" in r.text
    action = re.search(r'action="(/cofnij/\d+)"', r.text)[1]
    sample.post(action, data={"back": "/"})
    assert "Szeregowiec próbny" in sample.get("/inwestycje/2").text
    events = len(app.state.data.events())
    r = sample.post(url, data={"name": "", "status": "inna", "offer_due": "jutro"})
    assert r.status_code == 400 and r.text.count('aria-invalid="true"') == 3
    same = {
        "name": "Szeregowiec próbny, sam wod-kan", "status": "u projektanta",
        "address": "ul. Wymyślona 2, Przykładowo",
    }
    assert "zmiana=" not in str(sample.post(url, data=same).url)
    assert len(app.state.data.events()) == events


def test_change_keeps_place_on_page():
    event = SampleRepository().events()[0]
    assert ui.with_change("/a?x=1&zmiana=1#b", event) == f"/a?x=1&zmiana={event.id}#b"


def test_wrong_data_source_stops_start(monkeypatch):
    monkeypatch.setenv("KOSZTORYS_DANE", "inne")
    with pytest.raises(RuntimeError, match="KOSZTORYS_DANE"), client():
        pass


def test_formats_numbers_in_polish():
    assert ui.number(Decimal("2527.30")) == "2\u00a0527,3"
    assert [ui.number(v) for v in (Decimal("150"), 0, -0.001, None)] == ["150", "0", "0", "–"]
    assert ui.money(Decimal("1234.5")) == "1\u00a0234,50\u00a0zł"


def test_source_leads_to_place_in_project():
    source = Source(
        kind=SourceKind.DRAWING, description="Pętla", document_id=7, page=2,
        element_id="petla-1", area=(1, 2.5, 3, 4),
    )
    assert ui.source_address(source, 3) == (
        "/inwestycje/3/rysunki?dokument=7&strona=2&element=petla-1&obszar=1,2.5,3,4"
    )
    assert ui.source_address(Source(kind=SourceKind.RULE, description="x"), 3) is None
