"""Produkty i ceny z cennika producenta: `kosztorys-cennik purmo [cennik.pdf] [--zapisz]`"""

import argparse
import os
import sys
from collections import Counter
from io import BytesIO
from pathlib import Path

from pdfminer.pdfexceptions import PDFException

from kosztorys import db
from kosztorys.cenniki import PARSERS, store
from kosztorys.cenniki.download import download
from kosztorys.cenniki.model import PriceList, PriceListError
from kosztorys.cenniki.pdf import read_pages
from kosztorys.database import DatabaseRepository
from kosztorys.repository import PROGRAM


def report(prices: PriceList) -> str:
    kinds = Counter(e.attributes.get("rodzaj", "inne") for e in prices.entries)
    lines = [
        prices.title,
        f"Produkty: {len(prices.entries)}, z ceną: {sum(e.price is not None for e in prices.entries)}",
        *(f"  {kind}: {count}" for kind, count in kinds.most_common()),
        *(f"- {problem}" for problem in prices.problems),
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=sorted(PARSERS), metavar="producent", help=", ".join(sorted(PARSERS)))
    parser.add_argument("file", nargs="?", type=Path, metavar="PDF", help="bez pliku: pobiera aktualny cennik")
    parser.add_argument("--zapisz", action="store_true", dest="save", help="zapisuje do bazy z DATABASE_URL")
    args = parser.parse_args()
    if args.save and "DATABASE_URL" not in os.environ:
        parser.error("--zapisz wymaga zmiennej DATABASE_URL")
    try:
        content = args.file.read_bytes() if args.file else download(args.source)
        prices = PARSERS[args.source](read_pages(BytesIO(content)))
    except (PriceListError, PDFException, OSError) as error:
        sys.exit(str(error) or "To nie jest poprawny plik PDF.")
    print(report(prices))
    if args.save:
        target = db.ensure_database(os.environ["DATABASE_URL"], os.environ.get("KOSZTORYS_DB", "kosztorys"))
        db.migrate(target)
        with db.open_pool(target) as pool:
            event = store(DatabaseRepository(pool), PROGRAM, prices)
        print("Zapisano w bazie." if event else "Baza ma już ten cennik, nic się nie zmieniło.")
