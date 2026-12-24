"""Ustawienia firmy na danych przykładowych i w bazie."""

import re
from decimal import Decimal
from html import unescape

import pytest
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Investment,
    InvestmentStatus,
    Offer,
    Performer,
    Position,
    ScopeChoice,
    ScopeTemplate,
)
from kosztorys.ekrany.ustawienia.zasady import Errors
from kosztorys.repository import Save, Update, Who
from kosztorys.sample_data import BIG, HALF, sample_items
from kosztorys.web import app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
PANEL = {"HX-Request": "true", "HX-Target": "panel-tresc"}
WHO = Who(1, "szef")
BIG_NAME, HALF_NAME = "Dom przykładowy z pompą ciepła", "Szeregowiec próbny, sam wod-kan"


@pytest.fixture
def sample(settings, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KOSZTORYS_DANE", "przyklad")
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        yield c


@pytest.fixture
def base(settings):  # noqa: F811
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        yield c


def stored() -> CompanySettings | None:
    return app.state.data.get(CompanySettings, "firma")


def fields(html: str) -> dict[str, str]:
    """Wartości pierwszego formularza w treści strony, tak jak wysłałaby je przeglądarka."""
    form = re.search(r'<main.*?(<form.*?</form>)', html, re.S)[1]
    values = {}
    for tag in re.findall(r"<input[^>]*>", form):
        name, value = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
        values[name[1]] = unescape(value[1])
    for name, options in re.findall(r'<select[^>]*name="([^"]*)"[^>]*>(.*?)</select>', form, re.S):
        chosen = re.search(r'value="([^"]*)" selected', options) or re.search(r'value="([^"]*)"', options)
        values[name] = unescape(chosen[1])
    return values


def send(c, url, **changes):
    return c.post(url, data=fields(c.get(url).text) | changes)


def confirm(c, preview):
    assert "Sprawdź przed zapisem" in preview.text
    return c.post(preview.url.path, data=fields(preview.text) | {"krok": "zapisz"})


@needs_database
def test_rule_shows_affected_investments_before_saving(sample):
    data = app.state.data
    offers, before = data.all(Offer), stored()
    r = send(sample, "/ustawienia/zasady/petla-max", value="100")
    assert "120 m → 100 m" in r.text and BIG_NAME in r.text
    assert HALF_NAME not in r.text  # Nie ma w niej ogrzewania.
    assert stored() == before
    r = confirm(sample, r)
    assert "Zmieniono zasadę „Największa długość pętli” z 120 m na 100 m" in r.text
    assert [rule.value for rule in stored().rules] == [100, 14]
    assert data.all(Offer) == offers
    sample.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1])
    assert stored() == before


@needs_database
def test_closed_investment_is_not_affected(sample):
    data = app.state.data
    for status in (InvestmentStatus.WON, InvestmentStatus.LOST):
        data.change(WHO, "x", Update(data.get(Investment, BIG), status=status))
        r = send(sample, "/ustawienia/zasady/petla-max", value="100")
        assert "nie dotyczy żadnej pozycji" in r.text and BIG_NAME not in r.text


@needs_database
def test_going_back_from_preview_keeps_values(sample):
    r = send(sample, "/ustawienia/stawki/monter", price="81,50", name="Monter A")
    assert "70,00\u00a0zł / godz. → 81,50\u00a0zł / godz." in r.text
    r = sample.post(r.url.path, data=fields(r.text) | {"krok": "popraw"})
    assert (fields(r.text)["price"], fields(r.text)["name"]) == ("81,50", "Monter A")
    assert stored().rates[0].price == 70
    confirm(sample, sample.post(r.url.path, data=fields(r.text)))
    assert (stored().rates[0].name, stored().rates[0].price) == ("Monter A", Decimal("81.5"))


@needs_database
def test_percents_affect_only_their_positions(sample):
    r = send(sample, "/ustawienia/narzuty", **{"waste-ogrzewanie": "7"})
    assert "Zapas: Ogrzewanie" in r.text and BIG_NAME in r.text and HALF_NAME not in r.text
    r = send(sample, "/ustawienia/narzuty", default="25")
    # Ogrzewanie ma własny narzut, a reszta domyślny.
    assert "Narzut: Woda zimna" in r.text and "Narzut: Ogrzewanie" not in r.text
    assert BIG_NAME in r.text and HALF_NAME in r.text
    confirm(sample, r)
    assert stored().default_margin == 25
    # Pozycja z własnym zapasem nie korzysta z ustawień.
    data = app.state.data
    for p in data.all(Position, BIG):
        data.change(WHO, "x", Update(p, waste=Decimal(3)))
    r = send(sample, "/ustawienia/narzuty", **{"waste-ogrzewanie": "7"})
    assert "nie dotyczy żadnej pozycji" in r.text


@needs_database
def test_rates_can_be_added_and_removed(sample):
    r = send(sample, "/ustawienia/nowa-stawka", name="Spawacz", price="1 000", unit="dzień")
    assert "Dodano stawkę „Spawacz”: 1\u00a0000,00\u00a0zł / dzień" in r.text
    assert send(sample, "/ustawienia/nowa-stawka", name="spawacz", price="1").status_code == 422
    version = fields(sample.get("/ustawienia/stawki/minikoparka").text)["wersja"]
    r = sample.post("/ustawienia/stawki/minikoparka/usun", data={"wersja": version})
    assert BIG_NAME in r.text and "Wróć i popraw" not in r.text
    confirm(sample, r)
    assert [rate.name for rate in stored().rates] == ["Monter", "Pomocnik", "Spawacz"]


@needs_database
def test_wrong_values_stay_in_form(sample):
    before = stored()
    r = send(sample, "/ustawienia/firma", nip="1234567890", email="zle")
    assert r.status_code == 422 and "Ten NIP jest błędny" in r.text and "nazwa@example.com" in r.text
    assert fields(r.text)["nip"] == "1234567890"
    for url, wrong in (
        ("/ustawienia/zasady/petla-max", {"value": "-5"}),
        ("/ustawienia/zasady/silowniki-skrzynka", {"value": "2,5"}),
        ("/ustawienia/narzuty", {"margin-ogrzewanie": "dużo"}),
        ("/ustawienia/narzuty", {"waste-ogrzewanie": "101"}),
        ("/ustawienia/stawki/monter", {"kind": "materiał"}),
        ("/ustawienia/nowy-zakres", {"name": "Pusty"}),
        ("/ustawienia/firma", {"name": "x" * 201}),
    ):
        assert send(sample, url, **wrong).status_code == 422, (url, wrong)
    assert stored() == before
    # Do panelu htmx wstawia tylko odpowiedź bez kodu błędu.
    form = fields(sample.get("/ustawienia/firma").text) | {"name": ""}
    r = sample.post("/ustawienia/firma", data=form, headers=PANEL)
    assert r.status_code == 200 and "Wypełnij to pole" in r.text and "<html" not in r.text


@needs_database
def test_scope_saved_elsewhere_survives_other_edits(sample):
    data = app.state.data
    form = fields(sample.get("/ustawienia/firma").text)
    old_scope = fields(sample.get("/ustawienia/zakresy/sam-wod-kan").text)
    other = ScopeTemplate(id="z-panelu", name="Z panelu zakresu")
    first = stored().scope_templates[0].model_copy(update={"name": "Nowa nazwa"})
    data.change(WHO, "x", Update(stored(), scope_templates=(first, other)))
    assert "Zmieniono dane firmy: Telefon" in sample.post("/ustawienia/firma", data=form | {"phone": "1"}).text
    assert stored().scope_templates == (first, other)
    # Ten sam zakres zmieniono w dwóch miejscach, więc drugi zapis nie przechodzi.
    r = sample.post("/ustawienia/zakresy/sam-wod-kan", data=old_scope | {"name": "Moja"})
    assert r.status_code == 409 and "w międzyczasie" in r.text
    assert stored().scope_templates == (first, other)


@needs_database
def test_scope_template_can_be_edited(sample):
    url = "/ustawienia/zakresy/sam-wod-kan"
    before = stored().scope_templates[0]
    assert "Nic się nie zmieniło" in send(sample, url).text
    form = fields(sample.get(url).text)
    outside = next(k for k, v in form.items() if k.startswith("part-kanalizacja-zewnetrzna"))
    send(sample, url, **{
        outside: "my", "new_part": "Próby szczelności", "new_category": "woda-zimna",
        "new_performer": "ktoś inny",
    })
    choices = stored().scope_templates[0].choices
    assert set(choices) - set(before.choices) == {
        ScopeChoice(category=Category.OUTDOOR_SEWAGE, part="Całość", performer=Performer.US),
        ScopeChoice(category=Category.COLD_WATER, part="Próby szczelności", performer=Performer.OTHERS),
    }
    assert set(before.choices) < set(choices)
    version = fields(sample.get(url).text)["wersja"]
    sample.post(f"{url}/usun", data={"wersja": version})
    assert stored().scope_templates == ()


@needs_database
def test_panel_saves_without_leaving_page(sample):
    r = sample.get("/ustawienia/zasady/petla-max", headers=PANEL)
    assert 'hx-post="/ustawienia/zasady/petla-max"' in r.text
    form = {"wersja": re.search(r'name="wersja" value="(\w+)"', r.text)[1], "value": "110"}
    r = sample.post("/ustawienia/zasady/petla-max", data=form, headers=PANEL)
    assert "<html" not in r.text and BIG_NAME in r.text
    r = sample.post("/ustawienia/zasady/petla-max", data=form | {"krok": "zapisz"}, headers=PANEL)
    assert r.status_code == 204 and '"zmiana"' in r.headers["hx-trigger"]
    r = sample.post("/ustawienia/zasady/petla-max", data=form, headers=PANEL)
    assert r.status_code == 409 and '"blad"' in r.headers["hx-trigger"]


@needs_database
@pytest.mark.parametrize("url, changes, field, expected", [
    ("firma", {"name": "Próba"}, "name", "Próba"),
    ("narzuty", {"default": "12,5"}, "default_margin", Decimal("12.5")),
    ("nowa-stawka", {"name": "Monter", "price": "10"}, "rates", 1),
    ("nowy-zakres", {"name": "Woda", "new_part": "Rury", "new_category": "woda-zimna",
                     "new_performer": "my"}, "scope_templates", 1),
])
def test_first_save_in_empty_database(base, url, changes, field, expected):
    assert stored() is None
    page = base.get("/ustawienia").text
    assert "założenie programu" in page and "Nie ma jeszcze żadnej stawki" in page
    r = send(base, f"/ustawienia/{url}", **changes)
    if "Sprawdź przed zapisem" in r.text:
        r = confirm(base, r)
    assert "Cofnij" in r.text
    value = getattr(stored(), field)
    assert (len(value) if isinstance(expected, int) else value) == expected
    assert stored().rules == ()
    base.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1])
    assert stored() is None


@needs_database
def test_program_assumption_can_be_confirmed(base):
    r = send(base, "/ustawienia/zasady/petla-max")
    assert "Potwierdzono zasadę „Największa długość pętli”: 120 m" in r.text
    assert [(rule.id, rule.value) for rule in stored().rules] == [("petla-max", 120)]
    assert base.get("/ustawienia").text.count("założenie programu") == 1


@needs_database
def test_whole_settings_survive_database(base):
    data = app.state.data
    item = next(i for i in sample_items() if isinstance(i, CompanySettings))
    data.change(WHO, "x", Save(item))
    # Wersja formularza nie może zależeć od tego, jak baza układa klucze.
    confirm(base, send(base, "/ustawienia/narzuty", **{"margin-ogrzewanie": ""}))
    assert stored() == item.model_copy(update={"margins": {}})


@needs_database
def test_missing_things_give_404(sample):
    for url in ("stawki/x", "zasady/x", "zakresy/x"):
        assert sample.get(f"/ustawienia/{url}").status_code == 404
        assert sample.post(f"/ustawienia/{url}", data={}).status_code == 409


@pytest.mark.parametrize("text, value", [
    ("12", "12"), ("12,50", "12.5"), ("1 234.5", "1234.5"), ("0", "0"),
])
def test_reads_polish_numbers(text, value):
    errors = Errors()
    assert errors.number("x", text, 10_000) == Decimal(value) and not errors


@pytest.mark.parametrize("text", ["", "-1", "1.234,5", "NaN", "1e3", "10001", "1,234", "٣"])
def test_rejects_wrong_numbers(text):
    errors = Errors()
    errors.number("x", text, 10_000)
    assert errors


def test_reads_nip_with_separators():
    errors = Errors()
    assert errors.nip("nip", "PL 333-333-33-33") == "3333333333" and not errors


@needs_database
def test_focus_goes_to_first_wrong_field(sample):
    assert "autofocus" not in sample.get("/ustawienia/narzuty").text
    r = send(sample, "/ustawienia/narzuty", **{"margin-kanalizacja": "x", "waste-ogrzewanie": "x"})
    assert re.findall(r'<input id="([^"]*)"[^>]*autofocus', r.text) == ["margin-kanalizacja"]


@needs_database
def test_price_validity_can_be_set_before_it_is_stored(sample):
    url = "/ustawienia/zasady/waznosc-ceny"
    assert "nie ustawiono" in sample.get("/ustawienia").text
    assert fields(sample.get(url).text)["value"] == ""
    assert "Nic się nie zmieniło" in send(sample, url, value="").text
    assert send(sample, url, value="30,5").status_code == 422
    r = send(sample, url, value="30")
    # Tylko ta inwestycja ma pozycje z wybraną ceną, i są dwie.
    assert BIG_NAME in r.text and "pozycji: 2<" in r.text and HALF_NAME not in r.text
    confirm(sample, r)
    assert [(rule.id, rule.value, rule.unit) for rule in stored().rules][-1] == ("waznosc-ceny", 30, "dni")
    assert len(stored().rules) == 3
    # Puste pole usuwa termin.
    confirm(sample, send(sample, url, value=""))
    assert [rule.id for rule in stored().rules] == ["petla-max", "silowniki-skrzynka"]
    assert "Usunięto zasadę" in app.state.data.events()[0].what
