import hashlib
import tempfile
import unittest
from pathlib import Path

from odf.opendocument import OpenDocumentSpreadsheet, load
from odf.style import Style, TableCellProperties
from odf.table import Table, TableCell, TableColumn, TableRow
from odf.text import P

from app.features.reestr import ods_build as ob
from app.features.reestr_oplata.payment_export import (
    _cells, export_payment, payment_sheets,
)


def _row(table, vals, green=None):
    row = TableRow()
    for col, value in enumerate(vals):
        cell = TableCell(stylename=green if col == 0 and green else None)
        if isinstance(value, tuple):
            amount, formula = value
            cell.setAttribute("formula", formula)
            cell.setAttribute("valuetype", "float")
            cell.setAttribute("value", str(amount))
            value = amount
        if value is not None:
            cell.addElement(P(text=str(value)))
        row.addElement(cell)
    table.addElement(row)


def _fixture(path):
    doc = OpenDocumentSpreadsheet()
    style = Style(name="Green", family="table-cell")
    style.addElement(TableCellProperties(backgroundcolor="#339966"))
    doc.automaticstyles.addElement(style)
    gos = Table(name="ГОС_№2")
    gos.addElement(TableColumn(numbercolumnsrepeated=8))
    _row(gos, ["Предоставляем денежные средства в объеме 0 (ноль) за услуги, оказанные филиалом в январе 2025 г."])
    _row(gos, ["№", "ФИО", "Договор", "Сумма оплаты по договору", "Сумма к оплате", "Примечание"])
    _row(gos, [1, "Клиент", "1", 42, 42, "", 18, 60])
    _row(gos, ["Д.", "Дополнительный клиент", "2", None, None, "", 55, 55], style)
    _row(gos, ["Д", "Строка без заливки", "3", None, None, "", 10, 10])
    _row(gos, ["Итого:", "", "", (42, "of:=SUM([.D3:.D5])"), (42, "of:=SUM([.E3:.E5])"), "",
               (83, "of:=SUM([.G3:.G5])"), (125, "of:=[.E6]+[.G6]")])
    doc.spreadsheet.addElement(gos)
    money = Table(name="Деньги_№2")
    _row(money, [(125, "of:=[$'ГОС_№2'.H6]")])
    doc.spreadsheet.addElement(money)
    doc.save(str(path))


class PaymentExportTest(unittest.TestCase):
    def test_payment_copy_preserves_source_and_updates_header_and_totals(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.ods"
            target = Path(directory) / "target.ods"
            _fixture(source)
            digest = hashlib.sha256(source.read_bytes()).digest()
            discovered, = payment_sheets(load(str(source)))
            self.assertEqual(discovered.name, "ГОС_№2")
            self.assertEqual(discovered.amount, 42)

            export_payment(source, target, discovered.name, 11, 2026)
            self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), digest)
            sheet, = load(str(target)).spreadsheet.getElementsByType(Table)
            rows = [_cells(row, 10) for _, row, _ in ob.logical_rows(sheet)]
            self.assertEqual(len(rows), 5)
            self.assertIn("42,00 (сорок два рубля 00 копеек)", ob.cell_text(rows[0][0]))
            self.assertIn("в ноябре 2026", ob.cell_text(rows[0][0]))
            self.assertEqual(ob.cell_text(rows[3][0]), "Д")
            self.assertEqual(len(rows[-1]), 6)
            self.assertEqual(ob._ga(rows[-1][4], "formula"), "of:=SUM([.E3:.E4])")

    def test_header_only_preserves_green_rows_and_service_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.ods"
            target = Path(directory) / "target.ods"
            _fixture(source)
            export_payment(source, target, "ГОС_№2", 12, 2026, amount=50.75, clean=False)
            sheet, = load(str(target)).spreadsheet.getElementsByType(Table)
            rows = [_cells(row, 10) for _, row, _ in ob.logical_rows(sheet)]
            self.assertEqual(len(rows), 6)
            self.assertIn("50,75", ob.cell_text(rows[0][0]))
            self.assertEqual(len(rows[-1]), 8)
