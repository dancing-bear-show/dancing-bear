"""Per-round summary workbook written by build-round.

Sheets: ``Receipts`` (one row per receipt plus a TOTAL row), ``By Person`` and
``By Category`` (amount and receipt count per key, a TOTAL row and a bar
chart). Totals are ``=SUM`` formulas so an edited cell recalculates.
"""

from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from forms.perms import PRIVATE_FILE, owner_only

from .tracker import MONEY, SheetSpec, write_sheet

RECEIPT_HEADERS = ["Date", "Person", "Category", "Provider", "Invoice", "Amount", "Form", "File"]
AMOUNT_COL = RECEIPT_HEADERS.index("Amount") + 1
TOTAL = "TOTAL"


@dataclass(frozen=True)
class SummaryRow:
    date: date
    person: str
    category: str
    provider: str
    invoice: str
    amount: Decimal
    form: str
    file: str


def _total_row(ws: Any, first_label_col: int, sum_cols: tuple[int, ...]) -> None:
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    last = ws.max_row
    row: list[str | None] = [None] * max(sum_cols)
    row[first_label_col - 1] = TOTAL
    for ci in sum_cols:
        letter = get_column_letter(ci)
        row[ci - 1] = f"=SUM({letter}2:{letter}{last})"
    ws.append(row)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    total = ws.cell(row=ws.max_row, column=sum_cols[0])
    # Read by openpyxl on save; vulture cannot see that.
    total.number_format = MONEY  # noqa


def _bar_chart(ws: Any, title: str, n: int) -> None:
    from openpyxl.chart import BarChart, Reference

    chart = BarChart()
    chart.title = title
    chart.legend = None
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=n + 1), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=n + 1))
    ws.add_chart(chart, "E2")


def _grouped(rows: list[SummaryRow], key: str) -> list[list[Any]]:
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        k = getattr(r, key)
        amounts[k] += r.amount
        counts[k] += 1
    return [[k, amounts[k], counts[k]] for k in amounts]


def _by_sheet(wb: Any, title: str, header: str, rows: list[list[Any]]) -> None:
    write_sheet(wb, SheetSpec(title, [header, "Amount", "Receipts"], rows, money_cols=(2,)))
    ws = wb[title]
    _total_row(ws, 1, (2, 3))
    if rows:
        _bar_chart(ws, f"Amount by {header.lower()}", len(rows))


def write_summary(path: Path, rows: list[SummaryRow]) -> None:
    """Write the summary workbook to ``path`` (a new file, mode 0600)."""
    import openpyxl  # lazy

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    receipt_rows = [
        [r.date, r.person, r.category, r.provider, r.invoice, r.amount, r.form, r.file]
        for r in rows
    ]
    write_sheet(wb, SheetSpec("Receipts", RECEIPT_HEADERS, receipt_rows, money_cols=(AMOUNT_COL,)))
    _total_row(wb["Receipts"], 1, (AMOUNT_COL,))
    _by_sheet(wb, "By Person", "Person", _grouped(rows, "person"))
    _by_sheet(wb, "By Category", "Category", sorted(_grouped(rows, "category")))
    with owner_only():
        wb.save(path)
    os.chmod(path, PRIVATE_FILE)
