"""Arkusz Excel ze wszystkimi pozycjami."""

import io

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font

from kosztorys.ekrany.materialy.tabela import Group, Row

COLUMNS = [
    ("Kategoria", 26), ("Nazwa", 38), ("Rodzaj", 11), ("Cechy", 26), ("Kondygnacja", 13),
    ("Pomieszczenie", 20), ("Ilość programu", 11), ("Ilość wpisana", 11), ("Zapas %", 9),
    ("Razem z zapasem", 12), ("Jednostka", 11), ("Skąd ilość", 17), ("Źródła i wyjaśnienie", 48),
    ("W naszym zakresie", 12), ("Produkt", 30), ("Producent", 18), ("Kod", 14),
    ("Cena netto za jednostkę, zł", 14),
]


def _values(row: Row) -> list:
    p, product = row.position, row.product
    notes = [p.explanation, *(f"{s.kind}: {s.description}" for s in p.sources)]
    return [
        p.category.label, p.name, str(p.kind), ", ".join(f"{k}: {v}" for k, v in p.attributes.items()),
        p.floor, p.room, p.calculated, p.entered, row.waste, row.total, p.unit, str(row.certainty),
        "; ".join(filter(None, notes)), "tak" if p.in_scope else "nie",
        product.name if product else "", product.producer if product else "",
        product.code if product else "", row.price.net if row.price else None,
    ]


def workbook(groups: list[Group]) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Materiały"
    sheet.append([name for name, _ in COLUMNS])
    for cell, (_, width) in zip(sheet[1], COLUMNS, strict=True):
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.column_dimensions[cell.column_letter].width = width
    for number, row in enumerate((r for g in groups for r in g.rows), 2):
        for column, value in enumerate(_values(row), 1):
            if value is None or value == "":
                continue
            cell = sheet.cell(number, column)
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"  # nazwa zaczynająca się od „=” to nadal tekst, a nie formuła
            else:
                cell.value = value
                cell.number_format = "#,##0.00" if column == len(COLUMNS) else "#,##0.##"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.print_title_rows = "1:1"
    file = io.BytesIO()
    book.save(file)
    return file.getvalue()
