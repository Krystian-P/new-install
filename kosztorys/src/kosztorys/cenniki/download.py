"""Aktualny cennik ze strony producenta. Adres samego pliku zmienia się z każdym wydaniem."""

import json
import re
from urllib.error import URLError
from urllib.request import Request, urlopen

from kosztorys.cenniki.model import PriceListError

PURMO_FILES = (
    "https://www.purmo.com/api/files?lang=pl-PL&brandmarket=PolandPurmo"
    "&subresourcetype=Pricelist&page=1&perpage=50"
)
UPONOR_PAGE = "https://www.uponor.com/pl-pl/instalacje/katalog"
LIMIT = 100 * 1024 * 1024


def _get(url: str) -> bytes:
    try:
        with urlopen(Request(url, headers={"User-Agent": "kosztorys-cennik/0.1"}), timeout=60) as response:
            content = response.read(LIMIT + 1)
    except (URLError, TimeoutError) as error:
        raise PriceListError(f"Nie udało się pobrać {url}: {error}") from error
    if len(content) > LIMIT:
        raise PriceListError(f"Plik {url} jest za duży.")
    return content


def purmo_address(listing: str) -> str:
    try:
        files = json.loads(listing)["files"]
        found = [f["path"] for f in files if "ogrzewania i chłodzenia płaszczyznowego" in f["description"]]
    except (ValueError, KeyError, TypeError) as error:
        raise PriceListError("Zmienił się układ strony z cennikami Purmo.") from error
    return _only(found, "Purmo")


def uponor_address(page: str) -> str:
    pattern = r"https://brandportal\.uponor\.com/asset/[\w-]+/GF-Uponor-katalog-[\w-]*PL[\w-]*\.pdf"
    return _only(sorted(set(re.findall(pattern, page))), "Uponor")


def _only(found: list[str], producer: str) -> str:
    if len(found) != 1:
        raise PriceListError(
            f"Na stronie {producer} znaleziono pasujących cenników: {len(found)}. Pobierz plik ręcznie i podaj go."
        )
    return found[0]


def download(source: str) -> bytes:
    if source == "purmo":
        address = purmo_address(_get(PURMO_FILES).decode())
    else:
        address = uponor_address(_get(UPONOR_PAGE).decode())
    content = _get(address)
    if not content.startswith(b"%PDF"):
        raise PriceListError(f"Pod adresem {address} nie ma pliku PDF.")
    return content
