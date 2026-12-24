"""Katalog produktów i cen."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from kosztorys.contracts import Category, CompanySettings, Match, Price, Product, Rule
from kosztorys.ekrany.katalog.indeks import SYSTEM, Index, count_categories, kind_label, load
from kosztorys.repository import Conflict, Delete, Repository, Save, Unchanged, Update
from kosztorys.rules import PRICE_AGE_RULE, is_older, price_max_age
from kosztorys.ui import WARSAW, Data, Place, Screen, User, changed, is_htmx, page

screen = Screen("Katalog", Place.MENU, order=30)
router = APIRouter()

PAGE = 50
FAVOURITES = {"producent": "producers", "system": "systems"}

Text = Annotated[str, Form(max_length=200)]


def _today() -> date:
    return datetime.now(WARSAW).date()


def _days(data: Repository) -> int | None:
    return price_max_age(data.get(CompanySettings, "firma") or CompanySettings())


def _favourites(request: Request) -> dict[str, set[str]]:
    found = {kind: set() for kind in FAVOURITES}
    with request.app.state.pool.connection() as conn:
        for kind, name in conn.execute("SELECT rodzaj, nazwa FROM katalog_ulubione"):
            found[kind].add(name)
    return found


def _is_favourite(product: Product, favourites: dict[str, set[str]]) -> bool:
    return (
        product.producer in favourites["producent"]
        or product.attributes.get(SYSTEM) in favourites["system"]
    )


def _clean(text: str) -> str:
    return " ".join(text.split())


def _known(text: str, names: list[str]) -> str:
    """Nazwa już zapisana inną wielkością liter zostaje taka, jaka była."""
    text = _clean(text)
    return next((n for n in names if n.casefold() == text.casefold()), text)


def _decimal(text: str, low: Decimal, high: Decimal, places: int) -> Decimal | None:
    text = re.sub(r"\s", "", text).replace(",", ".")
    if not re.fullmatch(rf"[0-9]{{1,9}}(\.[0-9]{{1,{places}}})?", text):
        return None
    value = Decimal(text)
    return value if low <= value <= high else None


def _form(request: Request, template: str, errors: dict, **context):
    # Panel wstawia htmx, a ten pomija odpowiedzi z kodem błędu.
    status = 422 if errors and not is_htmx(request) else 200
    return page(request, f"katalog/{template}", status=status, errors=errors, **context)


@router.get("/katalog")
def show(
    request: Request,
    data: Data,
    q: Annotated[str, Query(max_length=200)] = "",
    kategoria: str = "",
    producent: str = "",
    system: str = "",
    rodzaj: str = "",
    ulubione: str = "",
    strona: Annotated[int, Query(ge=1, le=100_000)] = 1,
):
    index = load(request, data)
    favourites = _favourites(request)
    only = (lambda p: _is_favourite(p, favourites)) if ulubione else None
    everywhere = index.search(q, producent, system, rodzaj, only)
    found = [p for p in everywhere if p.category == kategoria] if kategoria else everywhere
    pages = max(1, -(-len(found) // PAGE))
    strona = min(strona, pages)
    today, days = _today(), _days(data)
    rows = [
        (p, index.offers(p.id, today, days), _is_favourite(p, favourites))
        for p in found[(strona - 1) * PAGE : strona * PAGE]
    ]
    filters = {
        "q": q, "kategoria": kategoria, "producent": producent, "system": system,
        "rodzaj": rodzaj, "ulubione": ulubione,
    }

    def url(**other) -> str:
        query = {k: v for k, v in (filters | other).items() if v}
        return "/katalog" + (f"?{urlencode(query)}" if query else "")

    return page(
        request, "katalog/strona.html", index=index, rows=rows, total=len(found),
        everywhere=len(everywhere), categories=count_categories(everywhere), url=url,
        page_number=strona, pages=pages, SYSTEM=SYSTEM, kind_label=kind_label,
        kinds=[(k, kind_label(k).capitalize()) for k in index.kinds], **filters,
    )


# Produkty


def _product(data: Repository, product_id: str) -> Product:
    product = data.get(Product, product_id)
    if product is None:
        raise HTTPException(404)
    return product


@router.get("/katalog/produkty/{product_id}")
def show_product(request: Request, data: Data, product_id: str, zmiana: str = ""):
    if data.get(Product, product_id) is None and zmiana:
        # Cofnięto dodanie produktu, którego strona była otwarta.
        return RedirectResponse(f"/katalog?{urlencode({'zmiana': zmiana})}", 303)
    product = _product(data, product_id)
    index, today, days = load(request, data), _today(), _days(data)
    prices = index.prices.get(product.id, [])
    offers = index.offers(product.id, today, days)
    current = {o.price.id for o in offers}
    return page(
        request, "katalog/produkt.html", product=product, offers=offers, days=days,
        upcoming=[p for p in prices if p.valid_on > today],
        older=[p for p in prices if p.valid_on <= today and p.id not in current],
        favourites=_favourites(request), SYSTEM=SYSTEM, kind_label=kind_label,
    )


def _product_form(request: Request, index: Index, product: Product | None, values: dict, errors: dict):
    return _form(
        request, "formularz_produktu.html", errors, product=product, values=values, index=index,
        categories=[(c.value, c.label) for c in Category],
    )


@router.get("/katalog/nowy-produkt")
def new_product(request: Request, data: Data):
    return _product_form(request, load(request, data), None, {"unit": "szt.", "package": "1"}, {})


@router.get("/katalog/produkty/{product_id}/zmien")
def edit_product(request: Request, data: Data, product_id: str):
    product = _product(data, product_id)
    values = product.model_dump() | {
        "system": product.attributes.get(SYSTEM, ""),
        "attributes": "\n".join(f"{k}: {v}" for k, v in product.attributes.items() if k != SYSTEM),
    }
    return _product_form(request, load(request, data), product, values, {})


@router.post("/katalog/nowy-produkt")
@router.post("/katalog/produkty/{product_id}/zmien")
def save_product(
    request: Request,
    user: User,
    data: Data,
    product_id: str | None = None,
    name: Text = "",
    producer: Text = "",
    system: Text = "",
    code: Text = "",
    category: Text = "",
    unit: Text = "",
    package: Text = "",
    attributes: Annotated[str, Form(max_length=4000)] = "",
):
    index = load(request, data)
    product = _product(data, product_id) if product_id else None
    errors, parsed = {}, {}
    if not _clean(name):
        errors["name"] = "Wpisz nazwę produktu."
    if category not in list(Category):
        errors["category"] = "Wybierz kategorię."
    if not _clean(unit):
        errors["unit"] = "Wpisz jednostkę, na przykład m albo szt."
    amount = _decimal(package, Decimal("0.001"), Decimal(1_000_000), 3)
    if amount is None:
        errors["package"] = "Wpisz liczbę większą od zera."
    for line in filter(str.strip, attributes.splitlines()):
        key, colon, value = line.partition(":")
        if not (colon and _clean(key) and _clean(value)):
            errors["attributes"] = f"W wierszu „{_clean(line)}” brakuje dwukropka, nazwy albo wartości."
            break
        parsed[_clean(key)] = _clean(value)
    if _clean(system):
        parsed[SYSTEM] = _known(system, index.systems)
    fields = {
        "name": _clean(name), "producer": _known(producer, index.producers), "code": _clean(code),
        "category": category, "unit": _clean(unit), "package": amount, "attributes": parsed,
    }
    if not errors and fields["code"]:
        twin = next(
            (p for p in index.products.values()
             if p.id != product_id and p.producer == fields["producer"]
             and p.code.casefold() == fields["code"].casefold()),
            None,
        )
        if twin:
            errors["code"] = f"Ten kod ma już produkt „{twin.name}”."
    if errors:
        values = {
            "name": name, "producer": producer, "system": system, "code": code, "unit": unit,
            "category": category, "package": package, "attributes": attributes,
        }
        return _product_form(request, index, product, values, errors)
    if product:
        event = data.change(user, f"Zmieniono produkt {fields['name']}", Update(product, **fields))
    else:
        product = Product(id=f"wlasny-{uuid4().hex}", **fields)
        event = data.change(user, f"Dodano produkt {product.name}", Save(product))
    return changed(request, event, f"/katalog/produkty/{product.id}")


@router.post("/katalog/produkty/{product_id}/usun")
def delete_product(request: Request, user: User, data: Data, product_id: str):
    product = _product(data, product_id)
    if any(m.product_id == product.id for m in data.all(Match)):
        raise Conflict("Nie można usunąć tego produktu, bo jest dobrany w inwestycji.")
    prices = [p for p in data.all(Price) if p.product_id == product.id]
    event = data.change(
        user, f"Usunięto produkt {product.name}", *(Delete(p) for p in prices), Delete(product)
    )
    return changed(request, event, "/katalog")


# Ceny


def _price(data: Repository, product: Product, price_id: str) -> Price:
    price = data.get(Price, price_id)
    if price is None or price.product_id != product.id:
        raise HTTPException(404)
    return price


@router.get("/katalog/produkty/{product_id}/cena")
def price_form(request: Request, data: Data, product_id: str, cena: str = ""):
    product = _product(data, product_id)
    price = _price(data, product, cena) if cena else None
    values = price.model_dump() if price else {"discount": "0", "valid_on": _today()}
    return _form(
        request, "formularz_ceny.html", {}, product=product, price=price, values=values,
        index=load(request, data),
    )


@router.post("/katalog/produkty/{product_id}/cena")
def save_price(
    request: Request,
    user: User,
    data: Data,
    product_id: str,
    cena: str = "",
    supplier: Text = "",
    list_price: Text = "",
    discount: Text = "0",
    valid_on: Text = "",
    origin: Text = "",
):
    product = _product(data, product_id)
    price = _price(data, product, cena) if cena else None
    index, errors = load(request, data), {}
    if not _clean(supplier):
        errors["supplier"] = "Wpisz dostawcę."
    amount = _decimal(list_price, Decimal("0.0001"), Decimal(10_000_000), 4)
    if amount is None:
        errors["list_price"] = "Wpisz cenę większą od zera, na przykład 12,50."
    percent = _decimal(discount or "0", Decimal(0), Decimal(100), 2)
    if percent is None:
        errors["discount"] = "Wpisz liczbę od 0 do 100."
    try:
        day = date.fromisoformat(valid_on)
    except ValueError:
        day = None
        errors["valid_on"] = "Podaj datę ceny."
    if errors:
        values = {
            "supplier": supplier, "list_price": list_price, "discount": discount,
            "valid_on": valid_on, "origin": origin,
        }
        return _form(
            request, "formularz_ceny.html", errors, product=product, price=price, values=values,
            index=index,
        )
    fields = {
        "supplier": _known(supplier, index.suppliers), "list_price": amount, "discount": percent,
        "valid_on": day, "origin": _known(origin, index.origins),
    }
    if price:
        event = data.change(user, f"Zmieniono cenę: {product.name}", Update(price, **fields))
    else:
        price = Price(id=f"cena-{uuid4().hex}", product_id=product.id, **fields)
        event = data.change(user, f"Dodano cenę: {product.name}", Save(price))
    return changed(request, event, f"/katalog/produkty/{product.id}")


@router.post("/katalog/produkty/{product_id}/cena/usun")
def delete_price(request: Request, user: User, data: Data, product_id: str, cena: str):
    product = _product(data, product_id)
    price = _price(data, product, cena)
    if any(m.price_id == price.id for m in data.all(Match)):
        raise Conflict("Nie można usunąć tej ceny, bo jest użyta w inwestycji. Możesz dodać nowszą.")
    event = data.change(user, f"Usunięto cenę: {product.name}, {price.supplier}", Delete(price))
    return changed(request, event, f"/katalog/produkty/{product.id}")


# Rabaty i termin cen


def _span(prices: list[Price]) -> tuple[Decimal, Decimal]:
    discounts = [p.discount for p in prices]
    return min(discounts), max(discounts)


def _prices_page(request: Request, data: Repository, values: str | None = None, error: str = ""):
    index, today, days = load(request, data), _today(), _days(data)
    suppliers = []
    for supplier in index.suppliers:
        if prices := index.discountable(supplier, today):
            stale = sum(is_older(p, today, days) for p in prices)
            suppliers.append((supplier, len(prices), stale, _span(prices)))
    return _form(
        request, "ceny.html", {"days": error} if error else {}, suppliers=suppliers,
        days=days if values is None else values,
    )


@router.get("/katalog/ceny")
def show_prices(request: Request, data: Data):
    return _prices_page(request, data)


@router.post("/katalog/ceny/termin")
def save_days(request: Request, user: User, data: Data, days: Text = ""):
    if not days.strip():
        return _remove_days(request, user, data)
    value = _decimal(days, Decimal(1), Decimal(3650), 1)
    if value is None or value != int(value):
        return _prices_page(
            request, data, days, "Wpisz pełną liczbę dni, od 1 do 3650, albo zostaw puste."
        )
    rule = Rule(id=PRICE_AGE_RULE, name="Ważność ceny z hurtowni", value=value, unit="dni")
    settings = data.get(CompanySettings, "firma")
    if settings:
        rules = [rule if r.id == PRICE_AGE_RULE else r for r in settings.rules]
        rules = tuple(rules if rule in rules else [*rules, rule])
        operations = Unchanged(settings), Update(settings, rules=rules)
    else:
        operations = (Save(CompanySettings(rules=(rule,))),)
    event = data.change(user, f"Ceny są aktualne przez {int(value)} dni", *operations)
    return changed(request, event, "/katalog/ceny")


def _discount_form(request: Request, index: Index, supplier: str, values: dict, errors: dict):
    prices = index.discountable(supplier, _today())
    if not prices:
        raise HTTPException(404)
    producers: dict[str, list[Price]] = {}
    origins: dict[str, int] = {}
    categories = set()
    for price in prices:
        origins[price.origin] = origins.get(price.origin, 0) + 1
        if product := index.products.get(price.product_id):
            producers.setdefault(product.producer, []).append(price)
            categories.add(product.category)
    if "origins" not in values:
        # Cena z telefonu albo faktury zwykle jest już po rabacie.
        values["origins"] = [o for o in origins if "cennik" in o.casefold()]
    return _form(
        request, "formularz_rabatu.html", errors, supplier=supplier, values=values,
        origins=sorted(origins.items()),
        producers=[(name, len(producers[name]), _span(producers[name])) for name in sorted(producers)],
        categories=[(c.value, c.label) for c in Category if c in categories],
    )


@router.get("/katalog/rabat")
def discount_form(request: Request, data: Data, dostawca: str):
    return _discount_form(request, load(request, data), dostawca, {}, {})


@router.post("/katalog/rabat")
def save_discount(
    request: Request,
    user: User,
    data: Data,
    dostawca: str,
    discount: Text = "",
    producer: Text = "",
    category: Text = "",
    origins: Annotated[list[str] | None, Form()] = None,
):
    index, errors = load(request, data), {}
    chosen = [
        price for price in index.discountable(dostawca, _today())
        if price.origin in (origins or ())
        and (product := index.products.get(price.product_id))
        and (not producer or product.producer == producer)
        and (not category or product.category == category)
    ]
    percent = _decimal(discount, Decimal(0), Decimal(100), 2)
    if percent is None:
        errors["discount"] = "Wpisz liczbę od 0 do 100."
    if not origins:
        errors["origins"] = "Zaznacz, które ceny zmienić."
    elif not chosen:
        errors["origins"] = "Żadna cena nie pasuje do tego wyboru."
    elif percent is not None and all(p.discount == percent for p in chosen):
        errors["discount"] = "Wszystkie wybrane ceny mają już taki rabat."
    if errors:
        values = {
            "discount": discount, "producer": producer, "category": category,
            "origins": origins or [],
        }
        return _discount_form(request, index, dostawca, values, errors)
    changes = [Update(p, discount=percent) for p in chosen if p.discount != percent]
    of = f", {producer}" if producer else ""
    of += f", {Category(category).label}" if category else ""
    text = f"{percent.normalize():f}".replace(".", ",")
    event = data.change(
        user, f"Rabat {text}% w {dostawca}{of}. Zmienione ceny: {len(changes)}", *changes
    )
    return changed(request, event, "/katalog/ceny")


# Ulubione


@router.get("/katalog/ulubione")
def show_favourites(request: Request, data: Data):
    index, favourites = load(request, data), _favourites(request)
    # Ulubiony zostaje na liście, nawet gdy jego produkty zniknęły z katalogu.
    names = {
        kind: list(dict.fromkeys([*getattr(index, field), *sorted(favourites[kind])]))
        for kind, field in FAVOURITES.items()
    }
    return page(request, "katalog/ulubione.html", names=names, favourites=favourites)


@router.post("/katalog/ulubione")
def save_favourite(
    request: Request, data: Data, rodzaj: Text, nazwa: Text, tak: Text = "", produkt: Text = ""
):
    if rodzaj not in FAVOURITES or not nazwa:
        raise HTTPException(404)
    with request.app.state.pool.connection() as conn:
        if tak:
            conn.execute(
                "INSERT INTO katalog_ulubione VALUES (%s, %s) ON CONFLICT DO NOTHING", (rodzaj, nazwa)
            )
        else:
            conn.execute(
                "DELETE FROM katalog_ulubione WHERE rodzaj = %s AND nazwa = %s", (rodzaj, nazwa)
            )
    known = produkt and data.get(Product, produkt)
    return RedirectResponse(f"/katalog/produkty/{known.id}" if known else "/katalog/ulubione", 303)


def _remove_days(request: Request, user: User, data: Repository):
    """Termin jest nieobowiązkowy. Bez niego żadna cena nie dostaje znacznika."""
    settings = data.get(CompanySettings, "firma")
    if settings is None or price_max_age(settings) is None:
        return RedirectResponse("/katalog/ceny", 303)
    rules = tuple(r for r in settings.rules if r.id != PRICE_AGE_RULE)
    event = data.change(
        user, "Usunięto termin ważności cen", Unchanged(settings), Update(settings, rules=rules)
    )
    return changed(request, event, "/katalog/ceny")
