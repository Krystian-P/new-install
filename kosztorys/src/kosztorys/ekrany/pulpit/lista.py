"""Wyszukiwanie i kolejność na liście inwestycji."""

import unicodedata
from dataclasses import dataclass
from datetime import date

from kosztorys.contracts import Contact, Investment, InvestmentStatus, Issue

PAGE_SIZE = 25
SORTS = {
    "najnowsze": "od najnowszej",
    "termin": "według terminu oferty",
    "nazwa": "według nazwy",
    "stan": "według stanu",
}
BEFORE_OFFER = (InvestmentStatus.NEW, InvestmentStatus.COUNTING, InvestmentStatus.AT_DESIGNER)
_ALPHABET = {c: i for i, c in enumerate("aąbcćdeęfghijklłmnńoópqrsśtuvwxyzźż")}


def days_left(investment: Investment, today: date) -> int | None:
    """Dni do terminu oferty. Po jej wysłaniu termin już nie goni."""
    if investment.offer_due is None or investment.status not in BEFORE_OFFER:
        return None
    return (investment.offer_due - today).days


@dataclass(frozen=True)
class Row:
    investment: Investment
    client: Contact | None
    issues: tuple[Issue, ...]
    today: date

    @property
    def days_left(self) -> int | None:
        return days_left(self.investment, self.today)

    @property
    def urgency(self) -> tuple:
        return urgency(self.investment, self.today)


def urgency(investment: Investment, today: date) -> tuple:
    """Najpierw najbliższy termin oferty, potem najnowsze inwestycje."""
    left = days_left(investment, today)
    return left is None, left or 0, -investment.id


def fold(text: str) -> str:
    """„Łazienka” i „lazienka” to przy szukaniu to samo."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("ł", "l"))
    return "".join(c for c in text if not unicodedata.combining(c))


def polish(text: str) -> list[tuple[int, str]]:
    """Klucz sortowania w kolejności polskiego alfabetu."""
    # Cyfry i znaki przed literami, inne alfabety po polskich literach.
    return [
        (_ALPHABET.get(c, 99 if c.isalpha() else -1), c)
        for c in unicodedata.normalize("NFC", text.casefold())
    ]


def find(rows: list[Row], text: str, status: str) -> list[Row]:
    words = fold(text).split()

    def fits(row: Row) -> bool:
        i = row.investment
        if status and i.status != status:
            return False
        content = fold(f"{i.name} {i.address} {row.client.name if row.client else ''}")
        return all(word in content for word in words)

    return [row for row in rows if fits(row)]


def in_order(rows: list[Row], order: str) -> list[Row]:
    """`rows` przychodzą od najnowszej i tak zostają przy równych wartościach."""
    match order:
        case "termin":
            return sorted(rows, key=lambda row: row.urgency)
        case "nazwa":
            return sorted(rows, key=lambda row: polish(row.investment.name))
        case "stan":
            statuses = list(InvestmentStatus)
            return sorted(rows, key=lambda row: statuses.index(row.investment.status))
    return rows


def plural(n: int, one: str, few: str, many: str) -> str:
    """1 sprawa, 2 sprawy, 5 spraw, 22 sprawy."""
    if n == 1:
        return f"{n} {one}"
    return f"{n} {few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many}"
