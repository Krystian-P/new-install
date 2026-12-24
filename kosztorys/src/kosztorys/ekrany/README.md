# Jak dodać ekran

Ekran to jeden folder. Program sam go znajduje, więc nie zmieniasz żadnego wspólnego pliku. Większość folderów już tu jest z napisem „w budowie”: zastąp ich zawartość.

```
ekrany/<nazwa>/
  __init__.py        zmienne `screen` i `router`
  strona.html        szablony, w kodzie jako "<nazwa>/strona.html"
  static/styl.css    dołączany sam na stronach tego ekranu
  static/skrypt.js   dołączany sam, jako moduł
```

Nazwa folderu: małe litery bez polskich znaków. Klasy CSS zaczynaj od nazwy folderu.

## Najmniejszy ekran

```python
from fastapi import APIRouter, Request

from kosztorys.contracts import Position
from kosztorys.ui import CurrentInvestment, Data, Place, Screen, page

screen = Screen("Materiały", Place.TAB, order=40)
router = APIRouter()


@router.get("/inwestycje/{investment_id}/materialy")
def show(request: Request, investment: CurrentInvestment, data: Data):
    positions = data.all(Position, investment.id)
    return page(request, "materialy/strona.html", investment=investment, positions=positions)
```

```html
{% extends layout %}
{% import "ui.html" as ui %}
{% block title %}Materiały{% endblock %}
{% block body %}{{ ui.empty("Nie ma jeszcze żadnej pozycji") }}{% endblock %}
```

- `Place.MENU` to pozycja w menu pod adresem `/<nazwa>`, `Place.TAB` to zakładka pod `/inwestycje/{investment_id}/<nazwa>`.
- Kolejne adresy ekranu zaczynaj od tego samego początku. Dwa ekrany z tym samym adresem zatrzymują start.
- Logowanie jest sprawdzane przed każdym adresem ekranu. Kto jest zalogowany, mówi `User`.
- Tytuł strony wypisuje rdzeń, z bloku `title`.
- Pliki w `static/` są dostępne bez logowania.

## Dane

Kontrakty są w `contracts.py`, a odczyt i zapis w `repository.py`. Nie sięgaj do bazy obok nich, jeśli kontrakt wystarcza.

```python
event = data.change(user, "Wpisano 300 m rury", Update(position, entered=Decimal(300)))
return changed(request, event, f"/inwestycje/{investment.id}/materialy")
```

- `Save` zapisuje cały obiekt, `Update` tylko podane pola, `Delete` usuwa. Kilka operacji w jednym `change` to jedna zmiana i jedno „Cofnij”.
- Przy zmianie istniejącej pozycji używaj `Update`. Inaczej można nadpisać to, co w tym czasie policzył silnik.
- Gdy nowa wartość powstaje z poprzedniej, na przykład dopisujesz stawkę do listy, dodaj `Unchanged(settings)`. Jeśli ktoś w tym czasie zmienił ustawienia, zapis się nie uda.
- `data.all(Price, ids=[...])` czyta tylko wybrane obiekty.
- Wydanej oferty nie da się zmienić ani cofnąć. Pilnuje tego rdzeń.
- Opis zmiany czyta użytkownik.
- `changed` pokazuje komunikat z „Cofnij”. Fragment strony z `hx-trigger="zmiana from:body"` odświeży się sam, a strona bez takiego fragmentu wczyta się od nowa.
- Gdy zmiana się nie uda, `Conflict` sam zamienia się w komunikat.

## Wspólne reguły

Zapas, wiek ceny i zakres prac licz funkcjami z `rules.py`: `quantity_with_waste`, `is_stale`, `Scope`. Zapas i termin ważności ceny są nieobowiązkowe: bez nich zapas to zero, a żadna cena nie jest nieaktualna. Własna wersja da inną sumę niż pozostałe ekrany. Klient w ofercie płaci za `position.quantity`, bez zapasu.

## Panel boczny

Panel to zwykła strona ekranu. Ten sam szablon działa z boku i jako cała strona. Zgłoś go w `Screen`:

```python
panels=(Panel("Dobierz produkt", "/inwestycje/{investment}/dobor/{id}", On.POSITION),)
```

Przycisk pojawi się wszędzie, gdzie inny ekran wypisze `{{ ui.panels("pozycja", investment.id, position.id) }}`. Panele `On.INVESTMENT` są w nagłówku inwestycji na każdej zakładce.

## Przejścia między ekranami

Ekrany nie importują się nawzajem. Łączą je stałe adresy, w szablonie `{{ address(position) }}`:

| Miejsce | Adres |
| --- | --- |
| Kontakt | `/klienci/<id>` |
| Pozycja | `/inwestycje/1/materialy?pozycja=<id>` |
| Sprawa | `/inwestycje/1/sprawy?sprawa=<id>` |
| Dokument | `/inwestycje/1/rysunki?dokument=<id>` |
| Element rysunku | `/inwestycje/1/rysunki?dokument=<id>&strona=<nr>&element=<id>` |
| Miejsce ze źródła | jak wyżej, z `&obszar=x0,y0,x1,y1` w punktach PDF |

Właściciel ekranu obsługuje te parametry.

## Wygląd

Wszystkie klocki widać po zalogowaniu na `/klocki`, a ich opis jest w `templates/ui.html`. Kolory bierz ze zmiennych `--…` z `static/rdzen.css`, wtedy działają w obu motywach. Filtry: `liczba`, `kwota`, `dzien`, `chwila`.

Klocka, którego brakuje, nie dodawaj sam. Opisz go w komentarzu zadania rdzenia.
