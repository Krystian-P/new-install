"""Ekrany aplikacji: opis ekranu i wykrywanie folderów w `ekrany/`."""

import re
from dataclasses import dataclass
from enum import StrEnum
from importlib import import_module
from pathlib import Path
from pkgutil import iter_modules
from urllib.parse import quote

from fastapi import APIRouter

from kosztorys import ekrany


class Place(StrEnum):
    MENU = "menu"
    TAB = "zakładka inwestycji"
    HIDDEN = "poza menu"


class On(StrEnum):
    """Czego dotyczy panel, czyli przy czym pojawia się przycisk, który go otwiera."""

    INVESTMENT = "inwestycja"
    POSITION = "pozycja"
    ELEMENT = "element"
    ISSUE = "sprawa"


@dataclass(frozen=True)
class Panel:
    """Strona ekranu otwierana z boku. W adresie można użyć {investment} i {id}."""

    label: str
    path: str
    on: On = On.INVESTMENT

    def url(self, investment_id: int, id: str | int = "") -> str:
        return self.path.format(investment=investment_id, id=quote(str(id), safe=""))


@dataclass(frozen=True)
class Screen:
    """Opis ekranu. Folder ekranu podaje go w zmiennej `screen`."""

    label: str
    place: Place = Place.HIDDEN
    order: int = 100
    path: str | None = None  # domyślnie z nazwy folderu
    panels: tuple[Panel, ...] = ()


@dataclass(frozen=True)
class Installed:
    """Ekran znaleziony w folderze."""

    name: str
    folder: Path
    screen: Screen
    router: APIRouter

    @property
    def path(self) -> str:
        if self.screen.path is not None:
            return self.screen.path
        return f"/inwestycje/{{investment}}/{self.name}" if self.screen.place is Place.TAB else f"/{self.name}"

    def url(self, investment_id: int | None = None) -> str:
        return self.path.format(investment=investment_id)

    def asset(self, name: str) -> str | None:
        exists = (self.folder / "static" / name).is_file()
        return f"/static/ekrany/{self.name}/{name}" if exists else None


def discover() -> list[Installed]:
    """Wszystkie ekrany w kolejności menu. Błąd w folderze zatrzymuje start."""
    found, routes = [], {}
    for module in iter_modules(ekrany.__path__):
        if not module.ispkg:
            continue
        package = import_module(f"{ekrany.__name__}.{module.name}")
        screen, router = getattr(package, "screen", None), getattr(package, "router", None)
        if not isinstance(screen, Screen) or not isinstance(router, APIRouter):
            raise RuntimeError(f"Folder ekrany/{module.name} musi podać `screen` i `router`.")
        for route in router.routes:
            for method in getattr(route, "methods", None) or ():
                key = method, re.sub(r"\{[^}]*\}", "{}", route.path)
                if other := routes.get(key):
                    raise RuntimeError(
                        f"Adres {method} {route.path} mają dwa ekrany: {other} i {module.name}."
                    )
                routes[key] = module.name
        installed = Installed(module.name, Path(package.__file__).parent, screen, router)
        if ("GET", re.sub(r"\{[^}]*\}", "{}", installed.path)) not in routes:
            raise RuntimeError(f"Ekran {module.name} nie obsługuje swojego adresu {installed.path}.")
        found.append(installed)
    return sorted(found, key=lambda s: (s.screen.order, s.name))
