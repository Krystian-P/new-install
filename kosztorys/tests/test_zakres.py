import re
from datetime import UTC, datetime
from decimal import Decimal
from html import unescape

import pytest
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Contact,
    Investment,
    Issue,
    Performer,
    Position,
    ScopeChoice,
    ScopeEntry,
    ScopeTemplate,
)
from kosztorys.ekrany.zakres.zakres import WHOLE, Scope, exclusions
from kosztorys.repository import PROGRAM, Save, Update, Who
from kosztorys.sample_data import sample_items
from kosztorys.web import app

US, OTHERS, UNKNOWN = Performer.US, Performer.OTHERS, Performer.UNKNOWN
C = Category
PIPES, SCREED = "Rury i rozdzielacze", "Wylewka"
PANEL = {"HX-Request": "true", "HX-Target": "panel-tresc"}
URL = "/inwestycje/1/zakres"


def entry(category, part, performer, id=None):
    return ScopeEntry(
        id=id or f"{category}-{len(part)}", investment_id=1, category=category, part=part,
        performer=performer,
    )


def position(id, category=C.HEATING, part=PIPES, **fields):
    return Position(
        **{"id": id, "investment_id": 1, "category": category, "part": part, "name": id,
           "unit": "m", "certainty": Certainty.MEASURED, "calculated": Decimal(10)} | fields
    )


def ids(items):
    return [i.id for i in items]


# Reguły

def test_only_work_done_by_others_leaves_the_sum():
    scope = Scope(1, [], [position("a"), position("b", part=SCREED)], [])
    assert not scope.plan({(C.HEATING, PIPES): UNKNOWN}).operations
    plan = scope.plan({(C.HEATING, PIPES): UNKNOWN, (C.HEATING, SCREED): OTHERS})
    assert ids(plan.leaving) == ["b"] and not plan.entering


def test_position_switched_off_separately_stays_off():
    off = position("a", in_scope=False)
    part = C.HEATING, PIPES
    assert not Scope(1, [], [off], []).plan({part: US}).entering
    assert not Scope(1, [entry(*part, US)], [off], []).plan({part: UNKNOWN}).entering
    assert ids(Scope(1, [entry(*part, OTHERS)], [off], []).plan({part: US}).entering) == ["a"]


def test_whole_category_covers_parts_without_own_choice():
    scope = Scope(1, [entry(C.HEATING, "", OTHERS)], [position("a"), position("b", part="całość")], [])
    assert scope.parts()[3:5] == [(C.HEATING, PIPES), (C.HEATING, WHOLE)]
    assert scope.performer((C.HEATING, PIPES)) is OTHERS
    # Pozycje dodane po ustaleniu zakresu wypadają przy najbliższym zatwierdzeniu.
    assert ids(scope.plan({}).leaving) == ["a", "b"]
    # Część dostaje własny wpis, więc zmiana całości jej nie rusza.
    plan = scope.plan({(C.HEATING, PIPES): OTHERS, (C.HEATING, WHOLE): US})
    saved = [op.item for op in plan.operations if isinstance(op, Save)]
    assert [(e.part, e.performer) for e in saved] == [(PIPES, OTHERS)]


def test_template_fits_other_division_into_parts():
    template = ScopeTemplate(id="t", name="T", choices=(
        ScopeChoice(category=C.SEWAGE, part=WHOLE, performer=US),
        ScopeChoice(category=C.HEATING, part=PIPES, performer=OTHERS),
        ScopeChoice(category=C.HEATING, part=SCREED, performer=OTHERS),
    ))
    scope = Scope(1, [], [position("a", part="Sterowanie"), position("b", C.SEWAGE, "Rury")], [])
    choices, silent = scope.with_template(template)
    assert choices[C.HEATING, "Sterowanie"] is OTHERS and choices[C.HEATING, SCREED] is OTHERS
    assert choices[C.SEWAGE, "Rury"] is US
    assert (C.VENTILATION, WHOLE) in silent and choices[C.VENTILATION, WHOLE] is UNKNOWN


def test_exclusions_name_whole_category_or_its_parts():
    assert exclusions({
        (C.SEWAGE, WHOLE): OTHERS, (C.HEATING, PIPES): US, (C.HEATING, SCREED): OTHERS,
        (C.VENTILATION, "Rury"): OTHERS, (C.VENTILATION, "Montaż"): OTHERS,
        (C.HEAT_PUMP, "Odwierty"): US, (C.HEAT_PUMP, WHOLE): OTHERS, (C.RAINWATER, WHOLE): UNKNOWN,
    }) == [
        "Kanalizacja w budynku", "Ogrzewanie: wylewka", "Wentylacja z odzyskiem ciepła",
        "Gruntowa pompa ciepła: pozostałe prace",
    ]


# Ekran, na danych przykładowych i w bazie

@pytest.fixture(params=["przyklad", "baza"])
def web(request, monkeypatch):
    if not SERVER:
        pytest.skip("brak TEST_DATABASE_URL")
    request.getfixturevalue("settings")
    monkeypatch.setenv("KOSZTORYS_DANE", request.param)
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        if request.param == "baza":
            with app.state.pool.connection() as conn:
                user = Who(*conn.execute("SELECT id, login FROM users").fetchone())
            # Te same zmyślone dane, bez dokumentów, które wymagają plików.
            for kind in (Contact, Investment, CompanySettings, Position, ScopeEntry, Issue):
                for item in sample_items():
                    if type(item) is kind:
                        app.state.data.change(user, "Dane", Save(item))
        yield c


def fields(html):
    """Pola formularza tak, jak wysłałaby je przeglądarka."""
    found = {}
    for tag in re.findall(r"<input [^>]*>", html):
        name, value = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and value and ('type="hidden"' in tag or " checked" in tag):
            found[unescape(name[1])] = unescape(value[1])
    return found


def choose(c, url=URL, **changes):
    """Otwiera panel, zmienia wybór i zwraca podgląd."""
    chosen = fields(c.get(url, headers=PANEL).text) | {
        f"ogrzewanie/{SCREED}" if k == "screed" else k: v for k, v in changes.items()
    }
    return c.get("/inwestycje/1/zakres/podglad", params=chosen, headers=PANEL).text


def test_part_leaves_and_returns_with_corrections(web):
    data = app.state.data
    pipe = data.get(Position, "ogrzewanie.29", 1)
    data.change(PROGRAM, "Poprawka", Update(pipe, entered=Decimal("9.5")))

    html = choose(web, screed="my")
    assert "ktoś inny → my" in html
    assert "Pozycje, które wejdą do sumy: 1" in html and "9,5 m³" in html and "Twoja ilość" in html
    assert "Dwie różne grubości wylewki" in html
    assert not data.get(Position, pipe.id, 1).in_scope  # Podgląd niczego nie zapisuje.

    before = len(data.events(1))
    r = web.post(URL, data=fields(html), headers=PANEL)
    assert r.status_code == 204 and '"zmiana"' in r.headers["hx-trigger"]
    assert len(data.events(1)) == before + 1
    back = data.get(Position, pipe.id, 1)
    assert back.in_scope and back.entered == Decimal("9.5")

    html = choose(web, screed="ktoś inny")
    assert "Pozycje, które wypadną z sumy: 1" in html and "Sprawy, które przestaną" in html
    web.post(URL, data=fields(html))
    assert data.get(Position, pipe.id, 1).entered == Decimal("9.5")
    assert not data.get(Position, pipe.id, 1).in_scope


def test_one_undo_restores_everything(web):
    data = app.state.data
    state = data.all(Position, 1), data.all(ScopeEntry, 1)
    chosen = fields(web.get(URL).text)
    chosen = {k: "ktoś inny" for k in chosen}
    html = web.get(URL + "/podglad", params=chosen).text
    r = web.post(URL, data=fields(html))
    assert "Cofnij" in r.text and "Pozycje w sumie: <b>0</b>" in r.text
    data.undo(data.events(1)[0].id, PROGRAM)
    assert data.all(Position, 1) == state[0]
    # Nowe wpisy znikają, a dotychczasowe wracają.
    assert sorted(data.all(ScopeEntry, 1), key=lambda e: e.id) == sorted(state[1], key=lambda e: e.id)


def test_stale_preview_is_not_saved(web):
    data = app.state.data
    form = fields(choose(web, screed="my"))
    data.change(PROGRAM, "Policzono", Save(position("nowa", part=SCREED, in_scope=False)))
    r = web.post(URL, data=form, headers=PANEL)
    assert r.status_code == 409 and '"blad"' in r.headers["hx-trigger"]
    assert not data.get(Position, "ogrzewanie.29", 1).in_scope


def test_unchanged_choice_is_not_saved(web):
    html = choose(web)
    assert "Ten wybór niczego nie zmienia" in html and "Zatwierdź zmianę" not in html
    assert web.post(URL, data=fields(html)).status_code == 409


def test_template_is_saved_and_used_in_next_investment(web):
    data = app.state.data
    old = data.get(CompanySettings, "firma")
    form = fields(web.get(URL).text)
    page = web.get(URL + "/wzor", params=form, headers=PANEL).text
    assert "<html" not in page and "Ogrzewanie: wylewka" in page
    assert "Wpisz nazwę" in web.post(URL + "/wzor", data=form | {"nazwa": " "}).text
    r = web.post(URL + "/wzor", data=form | {"nazwa": "Bez wylewki"})
    assert "Zapisano typowy zakres" in r.text
    new = data.get(CompanySettings, "firma")
    assert new.model_copy(update={"scope_templates": old.scope_templates}) == old
    template = new.scope_templates[-1]
    assert len(new.scope_templates) == 2 and template.name == "Bez wylewki"

    empty = "/inwestycje/3/zakres"
    assert "Bez wylewki" in web.get(empty).text
    chosen = fields(web.get(f"{empty}?wzor={template.id}").text)
    assert chosen[f"ogrzewanie/{SCREED}"] == "ktoś inny" and chosen[f"ogrzewanie/{PIPES}"] == "my"
    html = web.get(empty + "/podglad", params=chosen).text
    r = web.post(empty, data=fields(html))
    assert "<li>Ogrzewanie: wylewka</li>" in r.text

    # Ta sama nazwa wymaga potwierdzenia.
    again = form | {"nazwa": "bez WYLEWKI"}
    r = web.post(URL + "/wzor", data=again)
    assert "Jest już typowy zakres" in r.text
    web.post(URL + "/wzor", data=again | {"zastap": template.id})
    assert [t.name for t in data.get(CompanySettings, "firma").scope_templates] == ["Sam wod-kan", "bez WYLEWKI"]


def test_first_template_without_company_settings(settings):  # noqa: F811
    if not SERVER:
        pytest.skip("brak TEST_DATABASE_URL")
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        c.post("/inwestycje", data={"name": "Dom"})
        assert "Typowy zakres</h3>" not in c.get(URL).text
        c.post(URL + "/wzor", data={"kanalizacja/Całość": "my", "nazwa": "Sama kanalizacja"})
        saved = app.state.data.get(CompanySettings, "firma")
        assert [t.name for t in saved.scope_templates] == ["Sama kanalizacja"]


def test_foreign_fields_are_ignored(web):
    bad = {"nic/Całość": "my", "ogrzewanie/x\x00y": "my", "ogrzewanie/Wylewka": "krasnal", "ogrzewanie": "my"}
    assert "Ten wybór niczego nie zmienia" in web.get(URL + "/podglad", params=bad).text
    web.post(URL + "/wzor", data=bad | {"nazwa": "X"})
    assert len(app.state.data.get(CompanySettings, "firma").scope_templates) == 1


def test_panel_is_the_same_on_every_tab(web):
    for tab in app.state.screens:
        if tab.screen.place == "zakładka inwestycji":
            html = web.get(tab.url(1)).text
            assert f'href="{URL}" data-panel' in html and "zakres/skrypt.js" in html
