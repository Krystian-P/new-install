"""Zasady kartoteki, które nie zależą od strony: NIP, wyszukiwanie i powtórzenia."""

import re
import unicodedata
from collections.abc import Iterable

from kosztorys.contracts import Contact

_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)
# Słowa, które ludzie raz wpisują w nazwie firmy, a raz pomijają.
_LEGAL_FORM = set("sp z o oo k j sa spolka ograniczona odpowiedzialnoscia akcyjna komandytowa jawna".split())


def clean_nip(text: str) -> str:
    """„PL 111-111-11-11” -> „1111111111”. Tego, co nie jest NIP-em, nie naprawia."""
    return re.sub(r"[\s-]", "", text).upper().removeprefix("PL")


def nip_error(nip: str) -> str:
    """Komunikat o błędzie w oczyszczonym numerze albo pusty tekst."""
    if not re.fullmatch(r"[0-9]{10}", nip):
        return "NIP ma 10 cyfr."
    control = sum(w * int(d) for w, d in zip(_WEIGHTS, nip, strict=False)) % 11
    # Reszta 10 nie pasuje do żadnej cyfry, więc takich numerów nie ma.
    if control != int(nip[9]) or nip == "0" * 10:
        return "Ten NIP jest błędny. Sprawdź, czy nie ma literówki."
    return ""


def show_nip(nip: str) -> str:
    return re.sub(r"^(\d{3})(\d{3})(\d\d)(\d\d)$", r"\1-\2-\3-\4", nip)


def fold(text: str) -> str:
    """Bez wielkich liter i polskich znaków, żeby „zolw” znalazło „Żółw”."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("ł", "l"))
    return "".join(c for c in text if not unicodedata.combining(c))


def _name(text: str) -> list[str]:
    words = re.findall(r"\w+", fold(text))
    return sorted(w for w in words if w not in _LEGAL_FORM) or sorted(words)


def _phone(text: str) -> str:
    digits = re.sub(r"\D", "", text).removeprefix("00")
    return digits[2:] if len(digits) == 11 and digits.startswith("48") else digits


def matches(contact: Contact, query: str) -> bool:
    text = fold(" ".join((contact.name, contact.address, contact.email, contact.notes)))
    if all(word in text for word in fold(query).split()):
        return True
    digits = re.sub(r"\D", "", query)
    # Numer można wpisać z odstępami i kreskami albo bez nich.
    is_number = len(digits) >= 3 and not re.search(r"[^\W\d]", query.upper().removeprefix("PL"))
    return is_number and (digits in clean_nip(contact.nip) or _phone(query) in _phone(contact.phone))


def similar(contact: Contact, others: Iterable[Contact]) -> list[tuple[Contact, str]]:
    """Kontakty, które mogą być tą samą osobą albo firmą, z powodem dla użytkownika."""
    found = []
    for other in others:
        if other.id == contact.id:
            continue
        reasons = []
        if contact.nip and contact.nip == clean_nip(other.nip):
            reasons.append("ten sam NIP")
        if _name(contact.name) == _name(other.name):
            reasons.append("ta sama nazwa")
        # Ludzie z jednej firmy często mają wspólny telefon i e-mail.
        if (contact.company_id or contact.id) != (other.company_id or other.id):
            if contact.phone and _phone(contact.phone) == _phone(other.phone):
                reasons.append("ten sam telefon")
            if contact.email and contact.email.casefold() == other.email.casefold():
                reasons.append("ten sam e-mail")
        if reasons:
            found.append((other, ", ".join(reasons)))
    return found
