import io
import json
import re
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from test_ui import HTMX, add_screen, folder, sample  # noqa: F401
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Investment,
    Match,
    Performer,
    Position,
    PositionKind,
    ScopeEntry,
    Source,
    SourceKind,
)
from kosztorys.ekrany.materialy.tabela import make_groups, make_rows, parse_number
from kosztorys.repository import PROGRAM, Save, Update, Who
from kosztorys.sample import SampleRepository
from kosztorys.web import app, create_app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
URL = "/inwestycje/1/materialy"
NEW = {"nazwa": "Kucie bruzd", "jednostka": "m", "kategoria": "woda-zimna", "rodzaj": "robota"}


def pipe(id="ogrzewanie.rura", **fields):
    return Position(**{
        "id": id, "investment_id": 1, "category": Category.HEATING, "name": "Rura", "unit": "m",
        "certainty": Certainty.MEASURED, "calculated": Decimal("250.5"),
        "sources": (Source(kind=SourceKind.DRAWING, description="Pętla", document_id=1, page=1),),
    } | fields)


@pytest.fixture(params=["przyklad", "baza"])
def screen(request, settings, monkeypatch):  # noqa: F811
    """Ten sam ekran na danych przykładowych i na bazie."""
    if not SERVER:
        pytest.skip("brak TEST_DATABASE_URL")
    monkeypatch.setenv("KOSZTORYS_DANE", request.param)
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        if request.param == "baza":
            c.post("/inwestycje", data={"name": "Dom"})
        else:
            app.state.data = SampleRepository([
                Investment(id=1, name="Dom", created_at=datetime.now(UTC)),
            ])
        app.state.data.change(
            PROGRAM, "Policzono", Save(pipe()),
            Save(pipe("ogrzewanie.kolano", name="Kolano", unit="szt.", calculated=Decimal(41),
                      certainty=Certainty.ESTIMATED, sources=())),
            Save(CompanySettings(waste={Category.HEATING: Decimal(5)})),
        )
        yield c


def get(id="ogrzewanie.rura"):
    return app.state.data.get(Position, id, 1)


def edit(c, ids, field, value=""):
    return c.post(f"{URL}/zmien", data={"ids": ids, "pole": field, "wartosc": value}, headers=HTMX)


def trigger(response):
    return json.loads(response.headers["hx-trigger"])


def test_reads_numbers_as_people_write_them():
    assert parse_number(" 1\u00a0234,5 ") == Decimal("1234.5")
    assert parse_number("") is None
    assert parse_number("-10", signed=True) == -10
    for wrong in ("-1", "1.234,5", "NaN", "1e5", "x", "1,234", "123456789", "٣"):
        with pytest.raises(ValueError):
            parse_number(wrong)


def test_waste_and_total():
    repo = SampleRepository([
        CompanySettings(waste={Category.HEATING: Decimal(5)}), pipe("a"),
        pipe("b", unit="szt.", calculated=Decimal(1)),
        pipe("c", unit="szt.", calculated=Decimal(42), waste=Decimal(10)),
        pipe("d", kind=PositionKind.LABOUR, unit="godz.", calculated=Decimal(8)),
        pipe("e", waste=Decimal(0)), pipe("f", calculated=None),
    ])
    rows = make_rows(repo, 1, repo.all(Position, 1))
    assert [r.total for r in rows] == [Decimal("263.03"), 1, 47, 8, Decimal("250.5"), None]


def test_groups_put_unassigned_last():
    repo = SampleRepository([
        pipe("a"), pipe("b", room="02 Salon", floor="Parter"),
        pipe("c", room="01 Hol", floor="Parter", category=Category.COLD_WATER),
    ])
    rows = make_rows(repo, 1, repo.all(Position, 1))
    labels = lambda name: [g.label for g in make_groups(rows, name)]  # noqa: E731
    assert labels("kategoria") == ["Woda zimna", "Ogrzewanie"]
    assert labels("pomieszczenie") == ["Parter, 01 Hol", "Parter, 02 Salon", "Bez pomieszczenia"]
    assert labels("kondygnacja") == ["Parter", "Bez kondygnacji"]


def test_manual_quantity_survives_recount(screen):
    r = edit(screen, "ogrzewanie.rura", "ilosc", "300,5")
    assert trigger(r)["zmiana"]["opis"] == "Wpisano 300,5 m: Rura"
    assert "program: 250,5 m" in r.text and "wpisane ręcznie" in r.text
    app.state.data.change(PROGRAM, "Przeliczono", Update(get(), calculated=Decimal(260)))
    assert get().entered == Decimal("300.5")
    page = screen.get(URL).text
    assert 'value="300,5"' in page and "program: 260 m" in page
    details = screen.get(f"{URL}/szczegoly", params={"pozycja": "ogrzewanie.rura"}).text
    assert "+40,5 m (+15,6%)" in details and "szef" in details.lower()
    edit(screen, "ogrzewanie.rura", "ilosc", "")
    assert get().quantity == 260


def test_same_value_and_wrong_value_change_nothing(screen):
    before = len(app.state.data.events(1))
    edit(screen, "ogrzewanie.rura", "zapas", "7")
    assert "hx-trigger" not in edit(screen, "ogrzewanie.rura", "zapas", "7,0").headers
    for field, value in (("ilosc", "dużo"), ("zapas", "101"), ("procent", ""), ("procent", "-101")):
        r = edit(screen, "ogrzewanie.rura", field, value)
        assert r.status_code == 422 and trigger(r)["blad"], field
    r = edit(screen, "ogrzewanie.rura nie-ma", "ilosc", "1")
    assert r.status_code == 409 and "już nie ma" in trigger(r)["blad"]
    assert get().entered is None and len(app.state.data.events(1)) == before + 1


def test_many_rows_are_one_change(screen):
    r = edit(screen, "ogrzewanie.rura ogrzewanie.kolano", "procent", "10")
    assert (get().entered, get("ogrzewanie.kolano").entered) == (Decimal("275.55"), 46)
    assert r.text.count("<tbody") == 2
    undo = f"/cofnij/{trigger(r)['zmiana']['id']}"
    r = screen.post(undo, headers=HTMX)
    assert get().entered is None and get("ogrzewanie.kolano").entered is None
    screen.post(f"/cofnij/{trigger(r)['zmiana']['id']}", headers=HTMX)  # ponowienie
    assert get().entered == Decimal("275.55")
    edit(screen, "ogrzewanie.kolano", "przywroc")
    r = edit(screen, "ogrzewanie.rura ogrzewanie.kolano", "przywroc")
    assert trigger(r)["zmiana"]["opis"] == "Przywrócono ilość programu w 1 pozycji"
    assert get().entered is None


def test_own_position(screen):
    r = screen.post(f"{URL}/dodaj", data=NEW | {"nazwa": "  <b>Kucie</b>\x00 bruzd ", "ilosc": "12,5"}, headers=HTMX)
    id = r.headers["x-pozycja"]
    added = get(id)
    assert (added.name, added.entered, added.kind) == ("<b>Kucie</b> bruzd", Decimal("12.5"), "robota")
    page = screen.get(URL, params={"pozycja": id}).text
    assert "&lt;b&gt;Kucie" in page and "<b>Kucie" not in page and "Popraw opis" in page
    screen.post(f"{URL}/opis", data=NEW | {"id": id, "pomieszczenie": "Hol"}, headers=HTMX)
    assert (get(id).name, get(id).room, get(id).entered) == ("Kucie bruzd", "Hol", Decimal("12.5"))
    app.state.data.change(Who(None, "x"), "Dobór", Save(Match(id=id, investment_id=1, product_id="p")))
    r = screen.post(f"{URL}/usun", data={"ids": id}, headers=HTMX)
    assert get(id) is None and app.state.data.get(Match, id, 1) is None
    screen.post(f"/cofnij/{trigger(r)['zmiana']['id']}", headers=HTMX)
    assert get(id).room == "Hol"


def test_program_position_keeps_its_description(screen):
    r = screen.post(f"{URL}/usun", data={"ids": "ogrzewanie.rura"}, headers=HTMX)
    assert r.status_code == 422 and "wpisz ilość 0" in trigger(r)["blad"]
    r = screen.post(f"{URL}/opis", data=NEW | {"id": "ogrzewanie.rura"}, headers=HTMX)
    assert r.status_code == 422 and get().name == "Rura"
    r = screen.post(f"{URL}/dodaj", data=NEW | {"nazwa": " \x00 "}, headers=HTMX)
    assert r.status_code == 422 and len(app.state.data.all(Position, 1)) == 2


def test_spreadsheet(screen):
    screen.post(f"{URL}/dodaj", data=NEW | {"nazwa": "=1+1", "ilosc": "3"}, headers=HTMX)
    r = screen.get(f"{URL}/arkusz")
    assert "Materia%C5%82y%2C%20Dom.xlsx" in r.headers["content-disposition"]
    sheet = load_workbook(io.BytesIO(r.content)).active
    names = [c.value for c in sheet[1]]
    rows = {row[1].value: dict(zip(names, row, strict=True)) for row in sheet.iter_rows(min_row=2)}
    assert rows["=1+1"]["Nazwa"].data_type == "s"
    assert rows["Rura"]["Ilość programu"].value == 250.5
    assert rows["Rura"]["Razem z zapasem"].value == 263.03
    assert rows["Rura"]["Ilość wpisana"].value is None


@needs_database
def test_sample_screen(sample):  # noqa: F811
    page = sample.get(URL).text
    assert "rysunki?dokument=1&amp;strona=1&amp;element=petla-02-1" in page
    assert "Rura PE-RT 16 x 2,0" in page and "3,00\u00a0zł" in page
    assert page.count('class="materialy-wiersz') == len(app.state.data.all(Position, 1))
    assert page.count('id="nowa-nazwa"') == 1
    opened = sample.get(URL, params={"pozycja": "ogrzewanie.29"}).text
    assert re.search(r'data-pozycja="ogrzewanie.29"', opened)
    assert "Dwie różne grubości wylewki" in opened and "wykonuje: ktoś inny" in opened
    assert "Tej pozycji już nie ma" in sample.get(URL, params={"pozycja": "nie-ma"}).text
    assert sample.get(f"{URL}/szczegoly", params={"pozycja": "nie-ma"}).status_code == 404
    assert "Nie ma jeszcze żadnej pozycji" in sample.get("/inwestycje/3/materialy").text


@needs_database
def test_row_shows_panels_of_other_screens(settings, folder, monkeypatch):  # noqa: F811
    add_screen(folder, "proba", "Próba", "TAB")
    file = folder / "proba" / "__init__.py"
    text = file.read_text(encoding="utf-8").replace("Place, Screen", "On, Panel, Place, Screen")
    path = "/inwestycje/{investment}/proba/{id}"
    text = text.replace("order=25", f'panels=(Panel("Próbny panel", "{path}", On.POSITION),)')
    file.write_text(text, encoding="utf-8")
    monkeypatch.setenv("KOSZTORYS_DANE", "przyklad")
    with TestClient(create_app(), base_url="https://testserver") as c:
        c.post("/logowanie", data=LOGIN)
        assert 'href="/inwestycje/1/proba/ogrzewanie.rura.02" data-panel' in c.get(URL).text


@needs_database
def test_new_position_follows_scope(sample):  # noqa: F811
    data = app.state.data
    entry = ScopeEntry(
        id="wentylacja", investment_id=3, category=Category.VENTILATION, part="Całość",
        performer=Performer.OTHERS,
    )
    data.change(Who(1, "szef"), "x", Save(entry))
    for category in ("wentylacja", "ogrzewanie"):
        sample.post("/inwestycje/3/materialy/dodaj", data={
            "nazwa": category, "jednostka": "m", "kategoria": category, "rodzaj": "materiał", "ilosc": "1",
        })
    assert {p.name: p.in_scope for p in data.all(Position, 3)} == {"wentylacja": False, "ogrzewanie": True}
