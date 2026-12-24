"""Ekran Rysunki na danych przykładowych, na bazie i z PDF-em zrobionym w teście."""

import io
import json
import re
import struct
import zlib

import pytest
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys import drawings
from kosztorys.contracts import (
    Category,
    Certainty,
    Document,
    DrawingElement,
    Issue,
    IssueKind,
    Position,
    Source,
    SourceKind,
)
from kosztorys.ekrany.rysunki import podglad
from kosztorys.repository import Save, Update, Who
from kosztorys.storage import StorageError
from kosztorys.web import app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
HTMX = {"HX-Request": "true"}
PAGE = "/inwestycje/1/rysunki"
WHO = Who(1, "szef")


def make_pdf(*contents, media="0 0 1191 842", extra=""):
    """Najprostszy PDF: jedna strona na każdą treść."""
    kids = " ".join(f"{3 + 2 * n} 0 R" for n in range(len(contents)))
    objects = ["<</Type/Catalog/Pages 2 0 R>>", f"<</Type/Pages/Kids[{kids}]/Count {len(contents)}>>"]
    for n, content in enumerate(contents):
        objects.append(
            f"<</Type/Page/Parent 2 0 R/MediaBox[{media}]{extra}/Contents {4 + 2 * n} 0 R>>"
        )
        objects.append(f"<</Length {len(content)}>>stream\n{content}\nendstream")
    body, offsets = b"%PDF-1.7\n", []
    for n, text in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{n} 0 obj\n{text}\nendobj\n".encode()
    table = b"".join(b"%010d 00000 n \n" % at for at in offsets)
    size = len(objects) + 1
    return body + (
        b"xref\n0 %d\n0000000000 65535 f \n%s"
        b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (size, table, size, len(body))
    )


def pixels(png):
    """Szerokość, wysokość i funkcja zwracająca kolor piksela."""
    assert png.startswith(b"\x89PNG")
    width, height = struct.unpack(">II", png[16:24])
    size = struct.unpack(">I", png[33:37])[0]
    rows = zlib.decompress(png[41 : 41 + size])
    step = 1 + width * 3
    return width, height, lambda x, y: tuple(rows[y * step + 1 + x * 3 :][:3])


BLUE_BOX = "0 0 1 rg 100 100 50 30 re f"


class Storage:
    def __init__(self):
        self.files, self.reads = {}, 0

    def save(self, key, file):
        self.files[key] = file.read()

    def read(self, key):
        self.reads += 1
        if key not in self.files:
            raise StorageError("brak")
        return iter([self.files[key]])


@pytest.fixture
def sample(settings, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KOSZTORYS_DANE", "przyklad")
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        yield c


@pytest.fixture
def base(settings, monkeypatch):  # noqa: F811
    """Baza z jedną inwestycją i magazynem w pamięci."""
    monkeypatch.setattr("kosztorys.ekrany.rysunki.previews", podglad.Previews())
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        c.post("/inwestycje", data={"name": "Dom"})
        app.state.storage = Storage()
        yield c


def upload(content, name="Rzut.pdf"):
    drawings.add(app.state.pool, app.state.storage, 1, 1, name, io.BytesIO(content))
    return app.state.data.all(Document, 1)[0]


def options(text):
    raw = re.search(r'data-rysunki="([^"]*)"', text)[1]
    return json.loads(raw.replace("&#34;", '"').replace("&quot;", '"').replace("&amp;", "&"))


def drawn(c, document=1, page=1):
    r = c.get(f"{PAGE}/dane", params={"dokument": document, "strona": page})
    return {e["id"]: e for e in r.json()["elementy"]}


# Adresy, z których korzystają inne ekrany


@needs_database
def test_opens_first_plan_and_switches_floors(sample):
    text = sample.get(PAGE).text
    assert options(text)["dokument"] == 1
    assert re.search(r'dokument=1" aria-current="page">Parter<', text)
    assert 'href="/inwestycje/1/rysunki?dokument=2">Piętro<' in text
    assert "Schemat kotłowni.pdf" in text
    assert options(text)["podglad"] is False
    assert "Nie ma jeszcze żadnego rysunku" in sample.get("/inwestycje/3/rysunki").text


@needs_database
def test_address_opens_element_and_area(sample):
    text = sample.get(f"{PAGE}?dokument=1&strona=1&element=petla-02-1&obszar=270,130.5,360,390").text
    found = options(text)
    assert (found["element"], found["obszar"]) == ("petla-02-1", [270, 130.5, 360, 390])
    assert "Pętla 02/1" in text and "Rura do podłogówki 16 x 2,0" in text
    # Element prowadzi na swój rysunek także z niepełnym adresem.
    assert options(sample.get(f"{PAGE}?element=petla-12-1").text)["dokument"] == 2


@needs_database
def test_old_or_broken_address_still_shows_drawing(sample):
    text = sample.get(f"{PAGE}?dokument=1&strona=9&element=nie-ma&obszar=a,b").text
    found = options(text)
    assert (found["strona"], found["element"], found["obszar"]) == (1, None, None)
    assert "nie ma już na rysunku" in text
    assert options(sample.get(f"{PAGE}?dokument=1&obszar=nan,0,1,inf").text)["obszar"] is None
    assert sample.get(f"{PAGE}?dokument=999").status_code == 404
    assert sample.get(f"{PAGE}?dokument=5").status_code == 404  # z innej inwestycji


# Opis elementu


@needs_database
def test_details_show_dimensions_and_positions(sample):
    def details(**query):
        return sample.get(f"{PAGE}/szczegoly", params={"dokument": 1, **query}, headers=HTMX).text

    loop = details(element="petla-02-1")
    assert "<html" not in loop
    assert "Długość" in loop and 'href="/inwestycje/1/materialy?pozycja=ogrzewanie.rura.02"' in loop
    room = details(element="pom-02")
    assert "Powierzchnia" in room and "pozycja=ogrzewanie.rura.02" in room
    assert "pozycja=ogrzewanie.rura.03" not in room
    issue = details(sprawa="grubosc-wylewki")
    assert "Dwie różne grubości wylewki" in issue and "sprawy?sprawa=grubosc-wylewki" in issue
    assert "Sprawy do ustalenia: 1" in details()
    # Bez htmx ten sam adres prowadzi do całej strony.
    r = sample.get(f"{PAGE}/szczegoly?element=petla-02-1", follow_redirects=False)
    assert r.headers["location"] == f"{PAGE}?dokument=1&strona=1&element=petla-02-1"


@needs_database
def test_data_has_layers_issues_and_scale(sample):
    data = sample.get(f"{PAGE}/dane?dokument=1&strona=1").json()
    layers = {e["id"]: e["warstwa"] for e in data["elementy"]}
    assert layers["petla-02-1"] == "ogrzewanie" and layers["pom-02"] == "pomieszczenia"
    assert "petla-12-1" not in layers
    assert data["skala"] == 50
    assert data["sprawy"][0]["obszary"] == [[640, 420, 800, 470]]
    # Rozstrzygnięta sprawa piętra nie jest już zaznaczona.
    assert sample.get(f"{PAGE}/dane?dokument=2&strona=1").json()["sprawy"] == []


# Zmiany, na danych przykładowych i w bazie


@pytest.fixture(params=["sample", "base"])
def both(request):
    c = request.getfixturevalue(request.param)
    if request.param == "sample":
        return c, 1
    document = upload(make_pdf(BLUE_BOX))
    room = ((100, 100), (300, 100), (300, 300), (100, 300), (100, 100))
    app.state.data.change(
        WHO, "Odczytano rysunek",
        Update(document, scale=50, floor="Parter"),
        Save(DrawingElement(id="pom-02", investment_id=1, document_id=document.id,
                            kind="pomieszczenie", name="02 Salon", room="02 Salon", geometry=(room,))),
        Save(DrawingElement(id="petla-02-1", investment_id=1, document_id=document.id,
                            category=Category.HEATING, kind="pętla", name="Pętla 02/1",
                            geometry=(((110, 110), (290, 110)),),
                            dimensions={"długość [m]": 3.17, "rozstaw [m]": 0.25})),
    )
    return c, document.id


def undo_last(c):
    event = app.state.data.events(1)[0]
    assert c.post(f"/cofnij/{event.id}", data={"back": PAGE}).status_code == 200


@needs_database
def test_correction_is_saved_and_undone(both):
    c, _ = both
    data = app.state.data
    before = data.get(DrawingElement, "petla-02-1", 1)
    values = {
        "nazwa": "Pętla w salonie", "pomieszczenie": "02 Salon",
        "nazwa_wymiaru": ["długość [m]", "rozstaw [m]"], "wymiar": ["1 012,5", ""],
    }
    r = c.post(f"{PAGE}/elementy/petla-02-1", data=values, headers=HTMX)
    assert r.status_code == 204 and "zmiana" in json.loads(r.headers["hx-trigger"])
    after = data.get(DrawingElement, "petla-02-1", 1)
    assert (after.name, after.dimensions) == ("Pętla w salonie", {"długość [m]": 1012.5})
    assert set(after.corrected) >= {"name", "dimensions"}
    undo_last(c)
    assert data.get(DrawingElement, "petla-02-1", 1) == before


@needs_database
def test_wrong_correction_changes_nothing(both):
    c, _ = both
    data = app.state.data
    before = data.get(DrawingElement, "petla-02-1", 1)
    url = f"{PAGE}/elementy/petla-02-1"
    good = {"nazwa": before.name, "pomieszczenie": before.room}
    for values in (
        {**good, "nazwa": " "},
        {**good, "nazwa_wymiaru": "długość [m]", "wymiar": "dużo"},
        {**good, "nazwa_wymiaru": "długość [m]", "wymiar": "-1"},
        {**good, "nazwa_wymiaru": "długość [m]", "wymiar": "nan"},
        {**good, "nazwa_wymiaru": "wysokość [m]", "wymiar": "1"},
        good,
    ):
        r = c.post(url, data=values, headers=HTMX)
        assert r.status_code == 409 and "blad" in r.headers["hx-trigger"], values
    assert c.post(f"{PAGE}/elementy/nie-ma", data=good, headers=HTMX).status_code == 409
    assert data.get(DrawingElement, "petla-02-1", 1) == before


@needs_database
def test_detected_element_is_rejected_and_can_return(both):
    c, document = both
    c.post(f"{PAGE}/elementy/petla-02-1/usun", headers=HTMX)
    assert app.state.data.get(DrawingElement, "petla-02-1", 1).rejected
    assert drawn(c, document)["petla-02-1"]["warstwa"] == "usuniete"
    c.post(f"{PAGE}/elementy/petla-02-1/przywroc", headers=HTMX)
    assert drawn(c, document)["petla-02-1"]["warstwa"] == "ogrzewanie"


@needs_database
def test_missing_element_can_be_drawn(both):
    c, document = both
    r = c.post(
        f"{PAGE}/elementy", headers=HTMX,
        data={"dokument": document, "strona": 1, "rodzaj": "rura", "kategoria": "woda-zimna",
              "nazwa": "Rura do zlewu", "punkty": "[[270,150],[270,250],[290,250]]"},
    )
    assert r.status_code == 200 and "Rura do zlewu" in r.text and "zmiana" in r.headers["hx-trigger"]
    id = re.search(r'data-element="(reczny-\w+)"', r.text)[1]
    element = app.state.data.get(DrawingElement, id, 1)
    assert element.manual and element.room == "02 Salon"
    assert element.dimensions == {"długość [m]": 2.12}  # 120 punktów w skali 1:50
    assert drawn(c, document)[id]["bezPozycji"] is True
    c.post(f"{PAGE}/elementy/{id}/usun", headers=HTMX)
    assert app.state.data.get(DrawingElement, id, 1) is None
    undo_last(c)
    assert app.state.data.get(DrawingElement, id, 1) == element


@needs_database
def test_room_is_closed_and_measured(both):
    c, document = both
    r = c.post(
        f"{PAGE}/elementy", follow_redirects=False,
        data={"dokument": document, "rodzaj": "pomieszczenie", "nazwa": "Garaż",
              "punkty": "[[900,100],[1000,100],[1000,200],[900,200]]"},
    )
    assert r.status_code == 303 and "element=reczny-" in r.headers["location"]
    room = next(e for e in app.state.data.all(DrawingElement, 1) if e.name == "Garaż")
    assert room.geometry[0][0] == room.geometry[0][-1] and room.room == "Garaż"
    assert room.dimensions == {"powierzchnia [m²]": 3.11}


@needs_database
def test_note_stays_on_drawing(both):
    c, document = both
    note = {"dokument": document, "rodzaj": "notatka", "nazwa": "Tu <b>wąsko</b>", "punkty": "[[200,200]]"}
    r = c.post(f"{PAGE}/elementy", data=note, headers=HTMX)
    assert "Tu &lt;b&gt;wąsko&lt;/b&gt;" in r.text
    id = re.search(r'data-element="(reczny-\w+)"', r.text)[1]
    assert drawn(c, document)[id]["warstwa"] == "notatki"
    c.post(f"{PAGE}/elementy/{id}", data={"nazwa": "Szeroko"}, headers=HTMX)
    assert drawn(c, document)[id]["nazwa"] == "Szeroko"


@needs_database
@pytest.mark.parametrize(
    "values",
    [
        {"rodzaj": "rura", "punkty": "[[1,1]]"},
        {"rodzaj": "rura", "kategoria": "", "punkty": "[[1,1],[2,2]]"},
        {"rodzaj": "pomieszczenie", "punkty": "[[1,1],[2,2]]"},
        {"rodzaj": "notatka", "nazwa": " ", "punkty": "[[1,1]]"},
        {"rodzaj": "czołg", "punkty": "[[1,1],[2,2]]"},
        {"rodzaj": "rura", "punkty": "nie json"},
        {"rodzaj": "rura", "punkty": "[[NaN,1],[2,2]]"},
        {"rodzaj": "rura", "punkty": "[[1e9,1],[2,2]]"},
        {"rodzaj": "rura", "punkty": json.dumps([[1, 1]] * 2001)},
    ],
)
def test_incomplete_drawing_is_refused(sample, values):
    before = len(app.state.data.events(1))
    data = {"dokument": 1, "kategoria": "woda-zimna"} | values
    r = sample.post(f"{PAGE}/elementy", data=data, headers=HTMX)
    assert r.status_code == 409 and "blad" in r.headers["hx-trigger"]
    assert len(app.state.data.events(1)) == before


@needs_database
def test_scale_can_be_set(both):
    c, document = both
    assert c.post(f"{PAGE}/skala/{document}", data={"skala": "1:100"}, headers=HTMX).status_code == 204
    assert c.get(f"{PAGE}/dane?dokument={document}").json()["skala"] == 100
    for wrong in ("", "0", "x", "1:"):
        assert c.post(f"{PAGE}/skala/{document}", data={"skala": wrong}, headers=HTMX).status_code == 409


@needs_database
def test_sources_from_database_lead_to_place(base):
    document = upload(make_pdf(BLUE_BOX))
    source = Source(kind=SourceKind.DRAWING, description="Rura", document_id=document.id, page=1,
                    element_id="rura-1", area=(100, 100, 150, 130))
    app.state.data.change(
        WHO, "Odczyt",
        Save(DrawingElement(id="rura-1", investment_id=1, document_id=document.id, kind="rura",
                            category=Category.COLD_WATER, geometry=(((100, 100), (150, 130)),))),
        Save(Position(id="p", investment_id=1, category=Category.COLD_WATER, name="Rura 16", unit="m",
                      calculated=3, certainty=Certainty.MEASURED, sources=(source,))),
        Save(Issue(id="s", investment_id=1, kind=IssueKind.OWN, title="Sprawdzić", sources=(source,))),
    )
    assert drawn(base, document.id)["rura-1"]["bezPozycji"] is False
    r = base.get(f"{PAGE}/szczegoly?dokument={document.id}&element=rura-1", headers=HTMX)
    assert "materialy?pozycja=p" in r.text


# Podgląd strony


@needs_database
def test_preview_shows_page_in_pdf_points(base):
    document = upload(make_pdf(BLUE_BOX, ""))
    url = f"{PAGE}/podglad/{document.id}"
    assert options(base.get(PAGE).text)["podglad"] is True
    assert base.get(f"{url}/1").json() == {"szerokosc": 1191, "wysokosc": 842, "stron": 2}
    width, height, at = pixels(base.get(f"{url}/1/0/0/0.png").content)
    assert (width, height) == (1024, 842)
    # Prostokąt od (100, 100) do (150, 130), licząc od dołu.
    assert at(101, 842 - 101) == at(148, 842 - 128) == (0, 0, 255)
    assert at(98, 842 - 101) == at(101, 842 - 133) == (255, 255, 255)
    width, height, _ = pixels(base.get(f"{url}/1/0/1/0.png").content)
    assert (width, height) == (1191 - 1024, 842)
    # To samo miejsce cztery razy ostrzej: 4 piksele na punkt, trzeci rząd kwadratów.
    _, _, at = pixels(base.get(f"{url}/1/2/0/2.png").content)
    assert at(404, (842 - 101) * 4 - 2048) == (0, 0, 255)
    assert at(390, (842 - 101) * 4 - 2048) == (255, 255, 255)
    assert app.state.storage.reads == 1  # Plik pobrano raz na wszystkie kwadraty.


@needs_database
def test_preview_uses_whole_page_even_when_cropped(base):
    """Silnik liczy punkty od rogu całej strony, więc podgląd musi robić to samo."""
    document = upload(make_pdf(BLUE_BOX, media="0 0 400 300", extra="/CropBox[50 50 350 250]"))
    url = f"{PAGE}/podglad/{document.id}/1"
    assert base.get(url).json()["szerokosc"] == 400
    _, _, at = pixels(base.get(f"{url}/0/0/0.png").content)
    assert at(101, 300 - 101) == (0, 0, 255)


@needs_database
def test_rotated_page_matches_reader(base):
    from pdfminer.high_level import extract_pages

    content = make_pdf(BLUE_BOX, media="10 20 410 320", extra="/Rotate 90")
    x0, y0, x1, y1 = next(iter(next(iter(extract_pages(io.BytesIO(content)))))).bbox
    document = upload(content)
    url = f"{PAGE}/podglad/{document.id}/1"
    height = base.get(url).json()["wysokosc"]
    _, _, at = pixels(base.get(f"{url}/0/0/0.png").content)
    assert at(int((x0 + x1) / 2), int(height - (y0 + y1) / 2)) == (0, 0, 255)
    assert at(int(x0) + 2, int(height - y0) - 3) == at(int(x1) - 3, int(height - y1) + 2) == (0, 0, 255)


@needs_database
def test_preview_reports_problems(base):
    good, broken = upload(make_pdf(BLUE_BOX)), upload(b"%PDF-1.7 to nie jest rysunek", "zly.pdf")
    url = f"{PAGE}/podglad"
    assert base.get(f"{url}/{good.id}/2").status_code == 404
    assert base.get(f"{url}/{good.id}/1/0/5/5.png").status_code == 404
    assert base.get(f"{url}/{good.id}/1/9/0/0.png").status_code == 422
    assert base.get(f"{url}/999/1").status_code == 404
    assert base.get(f"{url}/{broken.id}/1").status_code == 422
    missing = upload(make_pdf(""), "brak.pdf")
    app.state.storage.files.clear()
    assert base.get(f"{url}/{missing.id}/1").status_code == 502
    base.cookies.clear()
    r = base.get(f"{url}/{good.id}/1/0/0/0.png", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/logowanie")


def test_only_few_documents_stay_open():
    previews, reads = podglad.Previews(), []

    def read(key):
        reads.append(key)
        return iter([make_pdf(BLUE_BOX)])

    for key in ("a", "b", "c", "d", "e", "e", "a"):
        previews.info(key, read, 1)
    assert reads == ["a", "b", "c", "d", "e", "a"]


@needs_database
def test_sample_data_has_no_preview(sample):
    assert sample.get(f"{PAGE}/podglad/1/1").status_code == 404
