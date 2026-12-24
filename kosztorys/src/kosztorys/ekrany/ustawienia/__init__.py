"""Ustawienia firmy: dane, stawki, narzuty i zapasy, zasady, typowe zakresy.

Każdy formularz zapisuje tylko swoje pole ustawień. Zmianę, która wpływa na liczenie,
poprzedza podgląd z listą otwartych inwestycji.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Performer,
    Position,
    PositionKind,
    Rate,
    ScopeChoice,
    ScopeEntry,
    ScopeTemplate,
)
from kosztorys.ekrany.ustawienia.zasady import (
    KNOWN,
    Errors,
    affected,
    clean,
    concerns_percents,
    concerns_rates,
    concerns_rule,
    margin,
    rules,
    version,
)
from kosztorys.repository import Conflict, NotFound, Repository, Save, Unchanged, Update, Who
from kosztorys.ui import Data, Place, Screen, User, changed, is_htmx, money, number, page

screen = Screen("Ustawienia", Place.MENU, order=40)
router = APIRouter(prefix="/ustawienia")

HOME = "/ustawienia"
COMPANY = {"name": "Nazwa firmy", "nip": "NIP", "address": "Adres", "phone": "Telefon", "email": "E-mail"}
RATE_KINDS = {PositionKind.LABOUR: "Robocizna", PositionKind.EQUIPMENT: "Sprzęt"}
UNITS = ("godz.", "dzień", "szt.", "m", "m²", "m³", "km", "kpl.")
WHOLE = "Całość"
PREVIEW, SAVE, EDIT = "", "zapisz", "popraw"  # pole „krok” w formularzu


def _settings(data: Data) -> CompanySettings:
    """W nowej bazie ustawień jeszcze nie ma. Powstają przy pierwszym zapisie."""
    return data.get(CompanySettings, "firma") or CompanySettings()


async def _posted(request: Request) -> dict[str, str]:
    form = await request.form()
    return {key: clean(value) for key, value in form.items() if isinstance(value, str)}


Settings = Annotated[CompanySettings, Depends(_settings)]
Posted = Annotated[dict[str, str], Depends(_posted)]


def _find(items, id: str):
    return next((item for item in items if item.id == id), None)


def _found(items, id: str):
    if (item := _find(items, id)) is None:
        raise HTTPException(404)
    return item


def _current(items, id: str, form: dict[str, str]):
    """Edytowany obiekt, o ile nikt go nie zmienił od otwarcia formularza."""
    if (item := _find(items, id)) is None:
        raise NotFound("Ktoś inny już to usunął. Odśwież stronę.")
    _check(form, item)
    return item


def _check(form: dict[str, str], *seen) -> None:
    if form.get("wersja") != version(*seen):
        raise Conflict("Te ustawienia zmieniły się w międzyczasie. Otwórz je jeszcze raz i powtórz zmianę.")


def _swap(items: tuple, new) -> tuple:
    return tuple(new if item.id == new.id else item for item in items)


def _without(items: tuple, old) -> tuple:
    return tuple(item for item in items if item.id != old.id)


def _form(request: Request, template: str, values: dict, errors=None, **context) -> Response:
    # htmx nie wstawia do panelu odpowiedzi z kodem błędu.
    status = 422 if errors and not is_htmx(request) else 200
    return page(
        request, f"ustawienia/{template}.html", status=status,
        values=values, errors=errors or {}, **context,
    )


def _store(
    request: Request, user: Who, data: Repository, settings: CompanySettings, what: str, **fields
) -> Response:
    """`settings` to stan, z którego powstały nowe wartości."""
    if data.get(CompanySettings, "firma"):
        operations = Unchanged(settings), Update(settings, **fields)
    else:
        operations = (Save(CompanySettings(**fields)),)
    return changed(request, data.change(user, what, *operations), HOME)


def _preview(
    request: Request,
    data: Repository,
    form: dict[str, str],
    changes: list[tuple[str, str, str]],
    concerns: Callable[[Position], bool],
    can_edit: bool = True,
) -> Response:
    return page(
        request, "ustawienia/podglad.html", changes=changes, affected=affected(data, concerns),
        hidden={k: v for k, v in form.items() if k != "krok"}, can_edit=can_edit,
    )


@router.get("")
def show(request: Request, settings: Settings):
    return page(
        request, "ustawienia/strona.html", settings=settings, company=COMPANY,
        rates=[(label, [r for r in settings.rates if r.kind is kind]) for kind, label in RATE_KINDS.items()],
        percents=[(c, margin(settings, c), c in settings.margins, settings.waste.get(c, 0)) for c in Category],
        rules=rules(settings), known=KNOWN,
    )


# Dane firmy


def _company_version(settings: CompanySettings) -> str:
    return version(*(getattr(settings, field) for field in COMPANY))


@router.get("/firma")
def company(request: Request, settings: Settings):
    values = {field: getattr(settings, field) for field in COMPANY}
    return _form(request, "firma", values | {"wersja": _company_version(settings)})


@router.post("/firma")
def save_company(request: Request, user: User, data: Data, settings: Settings, form: Posted):
    _check(form, *(getattr(settings, field) for field in COMPANY))
    errors = Errors()
    values = {field: form.get(field, "") for field in COMPANY}
    fields = {field: errors.text(field, values[field], required=field == "name") for field in COMPANY}
    fields["nip"] = errors.nip("nip", values["nip"])
    errors.email("email", values["email"])
    if errors:
        return _form(request, "firma", form, errors)
    edited = {field: value for field, value in fields.items() if value != getattr(settings, field)}
    if not edited:
        return _form(request, "firma", form, unchanged=True)
    names = ", ".join(COMPANY[field] for field in edited)
    return _store(request, user, data, settings, f"Zmieniono dane firmy: {names}", **edited)


# Stawki


def _rate_form(request: Request, values: dict, errors=None, rate: Rate | None = None, **context) -> Response:
    unit = values.get("unit")
    units = UNITS if not unit or unit in UNITS else (*UNITS, unit)
    return _form(request, "stawka", values, errors, rate=rate, kinds=RATE_KINDS, units=units, **context)


def _read_rate(id: str, settings: CompanySettings, form: dict[str, str]) -> tuple[Rate | None, Errors]:
    errors = Errors()
    name = errors.text("name", form.get("name", ""), required=True)
    price = errors.number("price", form.get("price", ""), 1_000_000, positive=True)
    unit = errors.text("unit", form.get("unit", ""), 20, required=True)
    if (kind := form.get("kind")) not in RATE_KINDS:
        errors["kind"] = "Wybierz rodzaj stawki."
    if any(r.id != id and r.name.casefold() == name.casefold() for r in settings.rates):
        errors["name"] = "Jest już stawka o tej nazwie."
    if errors:
        return None, errors
    return Rate(id=id, name=name, kind=kind, unit=unit, price=price), errors


def _rate_text(rate: Rate) -> str:
    return f"{money(rate.price)} / {rate.unit}"


@router.get("/nowa-stawka")
def new_rate(request: Request):
    return _rate_form(request, {"kind": PositionKind.LABOUR, "unit": UNITS[0]})


@router.post("/nowa-stawka")
def add_rate(request: Request, user: User, data: Data, settings: Settings, form: Posted):
    rate, errors = _read_rate(uuid4().hex, settings, form)
    if rate is None:
        return _rate_form(request, form, errors)
    return _store(
        request, user, data, settings, f"Dodano stawkę „{rate.name}”: {_rate_text(rate)}",
        rates=(*settings.rates, rate),
    )


@router.get("/stawki/{id}")
def rate(request: Request, settings: Settings, id: str):
    rate = _found(settings.rates, id)
    values = rate.model_dump() | {"price": number(rate.price), "wersja": version(rate)}
    return _rate_form(request, values, rate=rate)


@router.post("/stawki/{id}")
def save_rate(request: Request, user: User, data: Data, settings: Settings, form: Posted, id: str):
    old = _current(settings.rates, id, form)
    new, errors = _read_rate(id, settings, form)
    step = form.get("krok", PREVIEW)
    if new is None or step == EDIT:
        return _rate_form(request, form, errors, rate=old)
    if new == old:
        return _rate_form(request, form, rate=old, unchanged=True)
    if step != SAVE and (new.price, new.unit, new.kind) != (old.price, old.unit, old.kind):
        changes = [(new.name, _rate_text(old), _rate_text(new))]
        if new.kind != old.kind:
            changes.append(("Rodzaj", RATE_KINDS.get(old.kind, old.kind), RATE_KINDS[new.kind]))
        return _preview(request, data, form, changes, concerns_rates((old.kind, new.kind)))
    return _store(
        request, user, data, settings,
        f"Zmieniono stawkę „{old.name}” na: {new.name}, {_rate_text(new)}",
        rates=_swap(settings.rates, new),
    )


@router.post("/stawki/{id}/usun")
def delete_rate(request: Request, user: User, data: Data, settings: Settings, form: Posted, id: str):
    old = _current(settings.rates, id, form)
    if form.get("krok") != SAVE:
        changes = [(old.name, _rate_text(old), "usunięta")]
        return _preview(request, data, form, changes, concerns_rates((old.kind,)), can_edit=False)
    return _store(
        request, user, data, settings, f"Usunięto stawkę „{old.name}”", rates=_without(settings.rates, old)
    )


# Narzuty i zapasy


def _percents_form(request: Request, values: dict, errors=None, **context) -> Response:
    return _form(request, "narzuty", values, errors, categories=list(Category), **context)


def _percent_state(settings: CompanySettings) -> tuple:
    return settings.default_margin, settings.margins, settings.waste


@router.get("/narzuty")
def percents(request: Request, settings: Settings):
    values = {"default": number(settings.default_margin), "wersja": version(*_percent_state(settings))}
    values |= {f"margin-{c}": number(v) for c, v in settings.margins.items()}
    values |= {f"waste-{c}": number(v) for c, v in settings.waste.items()}
    return _percents_form(request, values)


@router.post("/narzuty")
def save_percents(request: Request, user: User, data: Data, settings: Settings, form: Posted):
    _check(form, *_percent_state(settings))
    errors = Errors()
    fields = {
        "default_margin": errors.number("default", form.get("default", ""), 500),
        "margins": {c: errors.number(key, form[key], 500) for c in Category if form.get(key := f"margin-{c}")},
        "waste": {c: errors.number(key, form[key], 100) for c in Category if form.get(key := f"waste-{c}")},
    }
    step = form.get("krok", PREVIEW)
    if errors or step == EDIT:
        return _percents_form(request, form, errors)
    edited = {field: value for field, value in fields.items() if value != getattr(settings, field)}
    if not edited:
        return _percents_form(request, form, unchanged=True)
    new = settings.model_copy(update=edited)
    changes = []
    if new.default_margin != settings.default_margin:
        changes.append(("Narzut domyślny", settings.default_margin, new.default_margin))
    for c in Category:
        changes += [
            (f"{label}: {c.label}", before, after)
            for label, before, after in (
                ("Narzut", margin(settings, c), margin(new, c)),
                ("Zapas", settings.waste.get(c, 0), new.waste.get(c, 0)),
            )
            if before != after
        ]
    if step != SAVE and changes:
        texts = [(label, f"{number(a)}%", f"{number(b)}%") for label, a, b in changes]
        return _preview(request, data, form, texts, concerns_percents(settings, new))
    if len(changes) == 1:
        label, before, after = changes[0]
        what = f"Zmieniono: {label}, z {number(before)}% na {number(after)}%"
    else:
        what = "Zmieniono narzuty i zapasy"
    return _store(request, user, data, settings, what, **edited)


# Zasady firmy


def _rule_version(settings: CompanySettings, id: str) -> tuple:
    return (_find(settings.rules, id),)


def _rule(settings: CompanySettings, id: str):
    return next(((rule, own) for rule, own in rules(settings) if rule.id == id), None)


def _rule_form(request: Request, values: dict, errors=None, *, rule, own: bool, **context) -> Response:
    return _form(request, "zasada", values, errors, rule=rule, own=own, known=KNOWN.get(rule.id), **context)


@router.get("/zasady/{id}")
def rule(request: Request, settings: Settings, id: str):
    if (found := _rule(settings, id)) is None:
        raise HTTPException(404)
    rule, own = found
    unset = not own and id in KNOWN and KNOWN[id].optional
    values = {"value": "" if unset else number(rule.value), "wersja": version(*_rule_version(settings, id))}
    return _rule_form(request, values, rule=rule, own=own)


@router.post("/zasady/{id}")
def save_rule(request: Request, user: User, data: Data, settings: Settings, form: Posted, id: str):
    if (found := _rule(settings, id)) is None:
        raise NotFound("Ktoś inny już to usunął. Odśwież stronę.")
    _check(form, *_rule_version(settings, id))
    old, own = found
    if id in KNOWN and KNOWN[id].optional and (not own or not form.get("value")):
        return _save_optional(request, user, data, settings, form, old, own)
    errors = Errors()
    value = errors.number(
        "value", form.get("value", ""), 1_000_000, positive=True, whole=old.unit in ("szt.", "dni")
    )
    step = form.get("krok", PREVIEW)
    if errors or step == EDIT:
        return _rule_form(request, form, errors, rule=old, own=own)
    if own and value == old.value:
        return _rule_form(request, form, rule=old, own=own, unchanged=True)
    before, after = (f"{number(v)} {old.unit}" for v in (old.value, value))
    if step != SAVE and value != old.value:
        return _preview(request, data, form, [(old.name, before, after)], concerns_rule(id, data))
    new = old.model_copy(update={"value": value})
    what = f"Zmieniono zasadę „{old.name}” z {before} na {after}"
    if value == old.value:
        what = f"Potwierdzono zasadę „{old.name}”: {after}"
    return _store(
        request, user, data, settings, what,
        rules=_swap(settings.rules, new) if own else (*settings.rules, new),
    )


def _save_optional(request, user, data, settings, form, old, own: bool) -> Response:
    """Zasada, której może nie być. Puste pole ją usuwa, a pierwsza wartość dodaje."""
    errors, text = Errors(), form.get("value", "")
    value = errors.number("value", text, 1_000_000, positive=True, whole=True) if text else None
    step = form.get("krok", PREVIEW)
    if errors or step == EDIT:
        return _rule_form(request, form, errors, rule=old, own=own)
    if value is None and not own:
        return _rule_form(request, form, rule=old, own=own, unchanged=True)
    before = f"{number(old.value)} {old.unit}" if own else "nie ustawiono"
    after = "nie ustawiono" if value is None else f"{number(value)} {old.unit}"
    if step != SAVE:
        return _preview(request, data, form, [(old.name, before, after)], concerns_rule(old.id, data))
    if value is None:
        what, new = f"Usunięto zasadę „{old.name}”", _without(settings.rules, old)
    else:
        what = f"Ustawiono zasadę „{old.name}”: {after}"
        new = (*settings.rules, old.model_copy(update={"value": value}))
    return _store(request, user, data, settings, what, rules=new)


# Typowe zakresy


def _parts(data: Repository, settings: CompanySettings) -> dict[Category, dict[str, str]]:
    """Części prac znane z inwestycji i zapisanych zakresów, z nazwą pola formularza."""
    known = [(e.category, e.part) for e in data.all(ScopeEntry)]
    known += [(c.category, c.part) for t in settings.scope_templates for c in t.choices]
    parts = {}
    for category in Category:
        names = dict.fromkeys(part for c, part in known if c is category and part) or {WHOLE: None}
        parts[category] = {part: f"part-{category}-{version(part)}" for part in names}
    return parts


def _template_form(request, data, settings, values, errors=None, template=None, **context) -> Response:
    return _form(
        request, "zakres", values, errors, scope=template, parts=_parts(data, settings),
        categories=[(c.value, c.label) for c in Category], performers=list(Performer), **context,
    )


def _read_template(id: str, data: Repository, settings: CompanySettings, form: dict[str, str]):
    errors = Errors()
    name = errors.text("name", form.get("name", ""), required=True)
    if any(t.id != id and t.name.casefold() == name.casefold() for t in settings.scope_templates):
        errors["name"] = "Jest już zakres o tej nazwie."
    choices = {}
    for category, parts in _parts(data, settings).items():
        for part, field in parts.items():
            if (performer := form.get(field)) in list(Performer):
                choices[category, part] = performer
    if part := errors.text("new_part", form.get("new_part", "")):
        category, performer = form.get("new_category"), form.get("new_performer")
        if category not in list(Category) or performer not in list(Performer):
            errors["new_part"] = "Wybierz rodzaj prac i wykonawcę."
        elif (Category(category), part) in choices:
            errors["new_part"] = "Ta część jest już na liście powyżej."
        else:
            choices[Category(category), part] = performer
    if not choices and not errors:
        errors["choices"] = "Wskaż wykonawcę co najmniej jednej części prac."
    if errors:
        return None, errors
    return ScopeTemplate(
        id=id, name=name,
        choices=tuple(ScopeChoice(category=c, part=p, performer=who) for (c, p), who in choices.items()),
    ), errors


@router.get("/nowy-zakres")
def new_template(request: Request, data: Data, settings: Settings):
    return _template_form(request, data, settings, {})


@router.post("/nowy-zakres")
def add_template(request: Request, user: User, data: Data, settings: Settings, form: Posted):
    template, errors = _read_template(uuid4().hex, data, settings, form)
    if template is None:
        return _template_form(request, data, settings, form, errors)
    return _store(
        request, user, data, settings, f"Dodano typowy zakres „{template.name}”",
        scope_templates=(*settings.scope_templates, template),
    )


@router.get("/zakresy/{id}")
def template(request: Request, data: Data, settings: Settings, id: str):
    template = _found(settings.scope_templates, id)
    parts = _parts(data, settings)
    values = {parts[c.category][c.part]: c.performer for c in template.choices if c.part}
    values |= {"name": template.name, "wersja": version(template)}
    return _template_form(request, data, settings, values, template=template)


@router.post("/zakresy/{id}")
def save_template(request: Request, user: User, data: Data, settings: Settings, form: Posted, id: str):
    old = _current(settings.scope_templates, id, form)
    new, errors = _read_template(id, data, settings, form)
    if new is None:
        return _template_form(request, data, settings, form, errors, template=old)
    if new.name == old.name and set(new.choices) == set(old.choices):
        return _template_form(request, data, settings, form, template=old, unchanged=True)
    return _store(
        request, user, data, settings, f"Zmieniono typowy zakres „{new.name}”",
        scope_templates=_swap(settings.scope_templates, new),
    )


@router.post("/zakresy/{id}/usun")
def delete_template(request: Request, user: User, data: Data, settings: Settings, form: Posted, id: str):
    old = _current(settings.scope_templates, id, form)
    return _store(
        request, user, data, settings, f"Usunięto typowy zakres „{old.name}”",
        scope_templates=_without(settings.scope_templates, old),
    )
