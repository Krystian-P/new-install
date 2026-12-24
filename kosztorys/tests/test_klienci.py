import re

import pytest
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys.contracts import Contact, ContactRole, Investment
from kosztorys.ekrany.klienci import zasady
from kosztorys.web import app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
PANEL = {"HX-Request": "true", "HX-Target": "panel-tresc"}


@pytest.fixture(params=["przyklad", "baza"])
def any_data(request, settings, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KOSZTORYS_DANE", request.param)
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        yield c


@pytest.fixture
def sample(settings, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KOSZTORYS_DANE", "przyklad")
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        yield c


def contacts(name=None):
    return [c for c in app.state.data.all(Contact) if name in (None, c.name)]


def investment(id):
    return app.state.data.get(Investment, id)


@pytest.mark.parametrize("text", ["1111111111", "111-111-11-11", "PL 222 222 22 22", "pl3333333333"])
def test_good_nip(text):
    assert zasady.nip_error(zasady.clean_nip(text)) == ""


@pytest.mark.parametrize(
    "text", ["1111111112", "111111111", "11111111111", "0000000000", "11111l1111", "١١١١١١١١١١",
             "1234567890"]  # przy tym numerze reszta wynosi 10
)
def test_bad_nip(text):
    assert zasady.nip_error(zasady.clean_nip(text))


def test_similar_contacts():
    firm = Contact(id="a", name="Żółty Dom sp. z o.o.", nip="1111111111", phone="+48 500 000 001",
                   email="Biuro@example.com")

    def reasons(**fields):
        return [r for _, r in zasady.similar(Contact(id="b", **{"name": "Inny"} | fields), [firm])]

    assert reasons() == []
    assert reasons(nip="1111111111") == ["ten sam NIP"]
    assert reasons(name="dom ZOLTY") == ["ta sama nazwa"]
    assert reasons(phone="500000001", email="biuro@example.com") == ["ten sam telefon, ten sam e-mail"]
    assert reasons(phone="500000001", company_id="a") == []  # Pracownik ma telefon firmy.
    assert zasady.similar(firm, [firm]) == []


def test_search():
    contact = Contact(id="a", name="Łukasz Próbny", nip="1111111111", phone="500 000 003")
    for query in ("", "lukasz", "próbny łuk", "111-111", "PL1111111111", "+48 500000003"):
        assert zasady.matches(contact, query), query
    for query in ("anna", "999", "ul. 1111"):
        assert not zasady.matches(contact, query), query


@needs_database
def test_contact_is_added_edited_and_removed(any_data):
    before = len(contacts())
    form = {"name": " Nowa  Firma ", "nip": "PL 444-444-44-44", "role": "klient", "email": "a@example.com"}
    r = any_data.post("/klienci/nowy", data=form | {"nip": "444-444-44-45"})
    assert r.status_code == 422 and "NIP jest błędny" in r.text and "a@example.com" in r.text
    assert len(contacts()) == before

    r = any_data.post("/klienci/nowy", data=form)
    assert r.status_code == 200 and "Dodano kontakt „Nowa Firma”" in r.text
    [saved] = contacts("Nowa Firma")
    assert saved.nip == "4444444444"
    url = f"/klienci/{saved.id}"
    assert "444-444-44-44" in any_data.get(url).text

    r = any_data.post(f"{url}/edytuj", data=form | {"phone": "500 000 009"})
    assert "Zmieniono dane kontaktu" in r.text
    assert contacts("Nowa Firma")[0].phone == "500 000 009"
    assert "Nic nie zmieniono" in any_data.post(f"{url}/edytuj", data=form | {"phone": "500 000 009"}).text

    r = any_data.post(f"{url}/usun")
    assert not contacts("Nowa Firma")
    assert any_data.get(url).status_code == 404
    any_data.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1])
    assert contacts("Nowa Firma")


@needs_database
def test_warns_before_adding_same_client_twice(any_data):
    form = {"name": "Dom Próbny", "nip": "4444444444"}
    any_data.post("/klienci/nowy", data=form)
    first = contacts("Dom Próbny")[0].id
    again = {"name": "Całkiem inna nazwa", "nip": "444-444-44-44"}
    r = any_data.post("/klienci/nowy", data=again)
    assert r.status_code == 422 and "może już być w kartotece" in r.text and "ten sam NIP" in r.text
    # W panelu ten sam formularz wraca z kodem 200, bo htmx nie wstawia błędów.
    r = any_data.post("/klienci/nowy", data=again, headers=PANEL)
    assert r.status_code == 200 and "Zapisz mimo to" in r.text and "<html" not in r.text
    assert not contacts("Całkiem inna nazwa")
    assert f'value="{first}"' in r.text
    any_data.post("/klienci/nowy", data=again | {"confirmed": first})
    [second] = contacts("Całkiem inna nazwa")
    # Potwierdzone podobieństwo nie wraca przy zwykłej poprawce.
    any_data.post(f"/klienci/{second.id}/edytuj", data=again | {"notes": "Uwaga"})
    assert contacts("Całkiem inna nazwa")[0].notes == "Uwaga"
    # Zgoda dotyczy tylko pokazanych kontaktów.
    r = any_data.post("/klienci/nowy", data=again | {"name": "Trzecia", "confirmed": first})
    assert r.status_code == 422


@needs_database
def test_client_is_assigned_from_both_sides(any_data):
    if not investment(1):
        for name in ("Pierwsza", "Druga", "Trzecia"):
            any_data.post("/inwestycje", data={"name": name})
        any_data.post("/klienci/nowy?inwestycja=1", data={"name": "Pierwszy klient"})
        assert investment(1).client_id == contacts("Pierwszy klient")[0].id
    old = investment(1).client_id
    any_data.post("/klienci/nowy", data={"name": "Ewa Testowa"})
    ewa = contacts("Ewa Testowa")[0].id

    # Od strony klienta. Obecnego klienta nie zastępuje bez pytania.
    r = any_data.post(f"/klienci/{ewa}/inwestycje", data={"investment_id": 3, "as_client": 1})
    assert "Przypisano" in r.text and investment(3).client_id == ewa
    r = any_data.post(f"/klienci/{ewa}/inwestycje", data={"investment_id": 1, "as_client": 1})
    assert r.status_code == 422 and "ma już klienta" in r.text and investment(1).client_id == old
    any_data.post(f"/klienci/{ewa}/inwestycje", data={"investment_id": 1, "as_client": 1, "replace": old})
    assert investment(1).client_id == ewa
    r = any_data.post(f"/klienci/{ewa}/usun")
    assert r.status_code == 409 and contacts("Ewa Testowa")
    any_data.post(f"/klienci/{ewa}/inwestycje/1/odlacz")
    assert investment(1).client_id is None

    # Od strony inwestycji.
    assert 'href="/inwestycje/1/klienci" data-panel' in any_data.get("/inwestycje/1").text
    r = any_data.post("/inwestycje/1/klienci", data={"client_id": ewa}, headers=PANEL)
    assert r.status_code == 204 and "zmiana" in r.headers["hx-trigger"]
    assert investment(1).client_id == ewa


@needs_database
def test_designer_and_site_manager_belong_to_investment(sample):
    form = {"client_id": "klient-1", "client_before": "klient-1"}
    shown = {"shown": ["projektant-1", "kierownik-1"]}
    r = sample.post("/inwestycje/1/klienci", data=form | shown | {"kept": ["projektant-1", "kierownik-1"]})
    assert "Nic nie zmieniono" in r.text
    sample.post("/inwestycje/1/klienci", data=form | shown | {"kept": ["projektant-1"], "added": "osoba-2"})
    assert investment(1).contact_ids == ("projektant-1", "osoba-2")
    # Formularz otwarty wcześniej nie usuwa osoby, której nie pokazywał.
    sample.post("/inwestycje/1/klienci", data=form | shown | {"kept": ["kierownik-1"]})
    assert investment(1).contact_ids == ("osoba-2",)
    sample.post("/klienci/nowy?inwestycja=1", data={"name": "Biuro Próbne", "role": "projektant"})
    [designer] = contacts("Biuro Próbne")
    assert designer.role is ContactRole.DESIGNER
    assert investment(1).contact_ids == ("osoba-2", designer.id)
    assert investment(1).client_id == "klient-1"


@needs_database
def test_card_shows_investments_offers_and_people(sample):
    page = sample.get("/klienci/klient-1").text
    assert 'href="/inwestycje/1"' in page and 'href="/inwestycje/1/oferta"' in page
    assert "Jan Testowy" in sample.get("/klienci/klient-2").text
    assert "Przykład Dom" in sample.get("/klienci/osoba-2").text
    page = sample.get("/klienci?szukaj=222-222&rola=projektant").text
    assert "Pracownia Przykład" in page and "Anna Przykładowa" not in page
    assert "Nic nie znaleziono" in sample.get("/klienci?szukaj=nie-ma").text
    for url in ("/klienci/nie-ma", "/klienci/nowy?inwestycja=999"):
        assert sample.get(url).status_code == 404


@needs_database
def test_undone_contact_does_not_break_investment(sample):
    r = sample.post("/klienci/nowy", data={"name": "Pomyłka"})
    undo = re.search(r'action="(/cofnij/\d+)"', r.text)[1]
    id = contacts("Pomyłka")[0].id
    sample.post(f"/klienci/{id}/inwestycje", data={"investment_id": 3, "as_client": 1})
    sample.post(undo)
    assert not contacts("Pomyłka") and investment(3).client_id == id
    assert sample.get("/inwestycje/3/klienci").status_code == 200
    sample.post("/klienci/klient-1/inwestycje", data={"investment_id": 3, "as_client": 1})
    assert investment(3).client_id == "klient-1"


@needs_database
def test_text_from_user_is_escaped(sample):
    sample.post("/klienci/nowy", data={"name": "<b>X</b>", "notes": "<script>"})
    id = contacts("<b>X</b>")[0].id
    for url in ("/klienci", f"/klienci/{id}", f"/klienci/{id}/edytuj", "/inwestycje/1/klienci"):
        page = sample.get(url).text
        assert "<b>X</b>" not in page and "&lt;b&gt;X" in page, url
