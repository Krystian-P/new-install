"""Dane oferty, których nie ma w kontraktach.

Zakupy są zapamiętane razem z ilością i ceną sprzedaży wiersza, którego dotyczą.
Dlatego „Cofnij”, które przywraca stary wiersz, trafia też na jego zakup.
"""

from enum import StrEnum
from typing import Protocol

from fastapi import Request
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from kosztorys.contracts import Contract, Offer, OfferLine
from kosztorys.ekrany.oferta.wycena import Purchase
from kosztorys.sample import SampleRepository


class Detail(StrEnum):
    POSITIONS = "pozycje"
    CATEGORIES = "kategorie"
    TOTAL = "suma"


class Party(Contract):
    """Firma albo klient, tak jak na fakturze."""

    name: str = ""
    nip: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""


class Issued(Contract):
    """Wydana oferta. Kopia, której nic nie zmienia."""

    offer: Offer
    detail: Detail
    seller: Party
    buyer: Party
    investment_name: str
    investment_address: str


class Extras(Contract):
    detail: Detail = Detail.POSITIONS
    purchases: dict[str, Purchase] = {}

    def knows(self, line: OfferLine) -> bool:
        return _key(line) in self.purchases

    def purchase(self, line: OfferLine) -> Purchase:
        return self.purchases[_key(line)]


def _key(line: OfferLine) -> str:
    return f"{line.position_id}|{line.quantity.normalize():f}|{line.price:.2f}"


def by_line(lines: tuple[OfferLine, ...], purchases: dict[str, Purchase]) -> dict[str, Purchase]:
    """Zakupy do zapamiętania przy obecnych wierszach."""
    return {_key(line): purchases[line.position_id] for line in lines if line.position_id}


class Store(Protocol):
    def extras(self, investment_id: int) -> dict[str, Extras]: ...
    def issued(self, investment_id: int) -> dict[str, Issued]: ...
    def remember(self, investment_id: int, offer_id: str, detail: Detail, purchases: dict) -> None:
        """Ustawia widok klienta i dopisuje zakupy do już zapamiętanych."""
    def issue(self, issued: Issued) -> bool:
        """Zapisuje wydaną ofertę. False oznacza, że była już wydana."""


class MemoryStore:
    """Dla danych przykładowych: znika razem z nimi."""

    def __init__(self):
        self._extras: dict[tuple[int, str], Extras] = {}
        self._issued: dict[tuple[int, str], Issued] = {}

    def extras(self, investment_id: int) -> dict[str, Extras]:
        return {offer: e for (i, offer), e in list(self._extras.items()) if i == investment_id}

    def issued(self, investment_id: int) -> dict[str, Issued]:
        return {offer: e for (i, offer), e in list(self._issued.items()) if i == investment_id}

    def remember(self, investment_id: int, offer_id: str, detail: Detail, purchases: dict) -> None:
        old = self._extras.get((investment_id, offer_id), Extras())
        self._extras[investment_id, offer_id] = Extras(detail=detail, purchases=old.purchases | purchases)

    def issue(self, issued: Issued) -> bool:
        key = issued.offer.investment_id, issued.offer.id
        return self._issued.setdefault(key, issued) is issued


class DatabaseStore:
    def __init__(self, pool: ConnectionPool):
        self._pool = pool

    def extras(self, investment_id: int) -> dict[str, Extras]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT offer_id, detail, purchases FROM offer_extras WHERE investment_id = %s",
                (investment_id,),
            ).fetchall()
        return {id: Extras(detail=detail, purchases=saved) for id, detail, saved in rows}

    def issued(self, investment_id: int) -> dict[str, Issued]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT offer_id, data FROM issued_offers WHERE investment_id = %s",
                (investment_id,),
            ).fetchall()
        return {id: Issued.model_validate(data) for id, data in rows}

    def remember(self, investment_id: int, offer_id: str, detail: Detail, purchases: dict) -> None:
        saved = Jsonb({key: item.model_dump(mode="json") for key, item in purchases.items()})
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO offer_extras (investment_id, offer_id, detail, purchases) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (investment_id, offer_id) DO UPDATE "
                "SET detail = excluded.detail, purchases = offer_extras.purchases || excluded.purchases",
                (investment_id, offer_id, detail, saved),
            )

    def issue(self, issued: Issued) -> bool:
        with self._pool.connection() as conn:
            return conn.execute(
                "INSERT INTO issued_offers (investment_id, offer_id, data) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING",
                (issued.offer.investment_id, issued.offer.id, Jsonb(issued.model_dump(mode="json"))),
            ).rowcount == 1


def store_for(request: Request) -> Store:
    state = request.app.state
    if not isinstance(state.data, SampleRepository):
        return DatabaseStore(state.pool)
    # Pamięć należy do danych przykładowych, więc nowe dane zaczynają od pustej.
    if getattr(state, "oferta_pamiec", (None, None))[0] is not state.data:
        state.oferta_pamiec = (state.data, MemoryStore())
    return state.oferta_pamiec[1]
