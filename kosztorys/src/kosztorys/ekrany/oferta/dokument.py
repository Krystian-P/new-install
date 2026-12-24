"""Dokument dla klienta: podgląd i PDF.

Oba powstają tylko z `ClientDocument`. Nie ma w nim cen zakupu, narzutów ani
szczegółów, których klient ma nie widzieć, więc nie mogą trafić nawet do ukrytej treści.
"""

import io
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from kosztorys.contracts import OfferStatus
from kosztorys.ekrany.oferta.magazyn import Detail, Issued, Party
from kosztorys.ekrany.oferta.wycena import Totals, net, totals
from kosztorys.ui import day, money, number

OTHER = "Pozostałe"


@dataclass(frozen=True)
class ClientLine:
    name: str
    quantity: Decimal
    unit: str
    price: Decimal
    vat: Decimal
    net: Decimal


@dataclass(frozen=True)
class ClientGroup:
    name: str
    net: Decimal
    lines: tuple[ClientLine, ...]  # puste, gdy klient widzi same kategorie


@dataclass(frozen=True)
class ClientDocument:
    number: str
    name: str
    draft: bool
    issued_on: date | None
    seller: Party
    buyer: Party
    investment_name: str
    investment_address: str
    groups: tuple[ClientGroup, ...]  # puste, gdy klient widzi samą sumę
    totals: Totals
    exclusions: tuple[str, ...]
    terms: str


def client_document(issued: Issued) -> ClientDocument:
    offer = issued.offer
    grouped: dict[str, list] = {}
    if issued.detail is not Detail.TOTAL:
        for line in offer.lines:
            grouped.setdefault(line.category.label if line.category else OTHER, []).append(line)
    groups = tuple(
        ClientGroup(
            name=name,
            net=sum((net(line) for line in lines), Decimal(0)),
            lines=tuple(
                ClientLine(line.name, line.quantity, line.unit, line.price, line.vat, net(line))
                for line in lines
            ) if issued.detail is Detail.POSITIONS else (),
        )
        for name, lines in grouped.items()
    )
    return ClientDocument(
        number=f"{offer.investment_id}/{offer.version}", name=offer.name,
        draft=offer.status is OfferStatus.DRAFT, issued_on=offer.issued_on,
        seller=issued.seller, buyer=issued.buyer, investment_name=issued.investment_name,
        investment_address=issued.investment_address, groups=groups, totals=totals(offer.lines),
        exclusions=offer.exclusions, terms=offer.terms,
    )


@cache
def _fonts() -> None:
    folder = Path(__file__).parent / "czcionki"
    pdfmetrics.registerFont(TTFont("Oferta", folder / "DejaVuSans.ttf"))
    pdfmetrics.registerFont(TTFont("Oferta-Bold", folder / "DejaVuSans-Bold.ttf"))


BODY = ParagraphStyle("tekst", fontName="Oferta", fontSize=9, leading=13)
SMALL = ParagraphStyle("mały", BODY, fontSize=8, leading=11)
RIGHT = ParagraphStyle("liczba", SMALL, alignment=TA_RIGHT)
BOLD = ParagraphStyle("gruby", SMALL, fontName="Oferta-Bold")
BOLD_RIGHT = ParagraphStyle("gruba liczba", BOLD, alignment=TA_RIGHT)
TITLE = ParagraphStyle("tytuł", BODY, fontName="Oferta-Bold", fontSize=17, leading=22)
HEADING = ParagraphStyle("nagłówek", BODY, fontName="Oferta-Bold", fontSize=11, leading=15, spaceBefore=12, spaceAfter=4)
TOTAL = ParagraphStyle("suma", BODY, fontName="Oferta-Bold", fontSize=13, leading=18, alignment=TA_RIGHT)
LINE, SOFT = colors.HexColor("#b8c2cc"), colors.HexColor("#eef2f6")


def _text(value: str, style: ParagraphStyle = SMALL) -> Paragraph:
    return Paragraph(escape(value).replace("\n", "<br/>"), style)


def _party(title: str, party: Party) -> list[Paragraph]:
    lines = [party.address, party.nip and f"NIP: {party.nip}", party.phone, party.email]
    return [_text(title), _text(party.name or "nie podano", ParagraphStyle("nazwa", BOLD, fontSize=10, leading=14)),
            *(_text(line) for line in lines if line)]


def _table(rows: list, widths: list[float], *styles: tuple) -> Table:
    return Table(rows, [w * mm for w in widths], repeatRows=1, style=TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, 0), SOFT),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
        *styles,
    ]))


def pdf(document: ClientDocument) -> bytes:
    _fonts()
    title = f"Oferta nr {document.number}"
    story = [_text(title, TITLE)]
    if document.name:
        story.append(_text(document.name, BODY))
    story.append(_text(
        "Wersja robocza. To jeszcze nie jest oferta." if document.draft
        else f"Data wydania: {day(document.issued_on)}", BODY,
    ))
    story += [Spacer(1, 5 * mm), Table(
        [[_party("Wykonawca", document.seller), _party("Klient", document.buyer)]], [87 * mm, 87 * mm],
        style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 6)]),
    )]
    story += [_text("Inwestycja", HEADING), _text(document.investment_name, BODY)]
    if document.investment_address:
        story.append(_text(document.investment_address, BODY))
    if document.groups:
        story.append(_text("Wycena", HEADING))
        story.append(_prices(document))
    summary = _table(
        [[_text("Stawka VAT", BOLD), *(_text(t, BOLD_RIGHT) for t in ("Netto", "VAT", "Brutto"))],
         *([_text(f"{number(r.rate)}%"), *(_text(money(v), RIGHT) for v in (r.net, r.vat, r.gross))]
           for r in document.totals.rows),
         [_text("Razem", BOLD), *(_text(money(v), BOLD_RIGHT) for v in
                                  (document.totals.net, document.totals.vat, document.totals.gross))]],
        [54, 40, 40, 40],
    )
    story.append(KeepTogether([
        _text("Podsumowanie", HEADING), summary, Spacer(1, 3 * mm),
        _text(f"Wartość oferty brutto: {money(document.totals.gross)}", TOTAL),
    ]))
    if document.exclusions:
        story.append(_text("Oferta nie obejmuje", HEADING))
        story += [_text(f"• {name}", BODY) for name in document.exclusions]
    if document.terms:
        story += [_text("Warunki", HEADING), _text(document.terms, BODY)]

    def footer(canvas, _):
        canvas.setFont("Oferta", 8)
        canvas.drawString(18 * mm, 10 * mm, title)
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Strona {canvas.getPageNumber()}")

    output = io.BytesIO()
    # invariant: bez godziny utworzenia, więc ta sama oferta daje zawsze ten sam plik.
    SimpleDocTemplate(
        output, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
        bottomMargin=18 * mm, title=title, author=document.seller.name, subject="", creator="",
        producer="", keywords="", lang="pl", invariant=1,
    ).build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()


def _prices(document: ClientDocument) -> Table:
    if not any(group.lines for group in document.groups):
        return _table(
            [[_text("Zakres prac", BOLD), _text("Wartość netto", BOLD_RIGHT)],
             *([_text(g.name), _text(money(g.net), RIGHT)] for g in document.groups)],
            [134, 40],
        )
    rows = [[_text("Nazwa", BOLD), *(_text(t, BOLD_RIGHT) for t in
                                     ("Ilość", "Cena netto", "VAT", "Wartość netto"))]]
    styles = []
    for group in document.groups:
        styles.append(("SPAN", (0, len(rows)), (3, len(rows))))
        rows.append([_text(group.name, BOLD), "", "", "", _text(money(group.net), BOLD_RIGHT)])
        for line in group.lines:
            rows.append([
                _text(line.name), _text(f"{number(line.quantity, 3)} {line.unit}", RIGHT),
                _text(money(line.price), RIGHT), _text(f"{number(line.vat)}%", RIGHT),
                _text(money(line.net), RIGHT),
            ])
    return _table(rows, [72, 27, 29, 14, 32], *styles)
