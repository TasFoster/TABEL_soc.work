import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from lxml import etree
from odf import opendocument, table, text
from openpyxl import Workbook, load_workbook

from app.features.smart_edit.grid_engine import open_grid, write_file
from app.features.smart_edit.sheets import _O, _P, _T

_SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")


class GridEngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)

    def test_xlsx_operations_replay_and_preserve_unrelated_parts(self):
        source, target = self.path / "source.xlsx", self.path / "target.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.title = "План"
        sheet["A1"] = 12
        sheet["B2"] = "=SUM(A1:A2)"
        sheet["C1"] = "Заголовок"
        sheet.column_dimensions["C"].width = 31
        other = book.create_sheet("Итог")
        other["A1"] = "='План'!$B$2"
        book.create_sheet("Примечание")["A1"] = "Проверено"
        book.save(source)
        actions = [
            {"type": "insert_rows", "sheet": "План", "row": 1},
            {"type": "insert_cols", "sheet": "План", "col": 1},
            {"type": "set_cell", "sheet": "План", "row": 1, "col": 0, "value": "22"},
            {"type": "set_cell", "sheet": "План", "row": 0, "col": 1, "value": "=A1+A2"},
            {"type": "format_range", "sheet": "План", "row": 0, "col": 0, "end_row": 1, "end_col": 1,
             "format": {"bold": True, "fill": "#ffeedd", "align": "right", "number_format": "0.00"}},
            {"type": "set_col_width", "sheet": "План", "col": 1, "width": 25},
        ]
        grid = open_grid(source)
        grid.apply(actions)
        self.assertEqual(grid.cell("План", 2, 2)["value"], "=SUM(A1:A3)")
        self.assertEqual(grid.cell("Итог", 0, 0)["value"], "='План'!$C$3")
        self.assertEqual(grid.width("План", 3), 31)
        self.assertTrue(grid.cell("План", 0, 0)["bold"])
        write_file(source, target, actions)
        result = load_workbook(target)
        self.assertEqual(result["План"]["A2"].value, 22)
        self.assertEqual(result["План"]["B1"].value, "=A1+A2")
        self.assertEqual(result["План"]["A2"].number_format, "0.00")
        self.assertEqual(result["План"]["A2"].fill.fgColor.rgb, "FFFFEEDD")
        self.assertEqual(result["План"].column_dimensions["B"].width, 25)
        with ZipFile(source) as original, ZipFile(target) as edited:
            for part in ("xl/worksheets/sheet3.xml", "docProps/core.xml", "[Content_Types].xml"):
                self.assertEqual(original.read(part), edited.read(part))

    def test_ods_native_operations_keep_formula_and_repeat(self):
        source, target = self.path / "source.ods", self.path / "target.ods"
        document = opendocument.OpenDocumentSpreadsheet()
        sheet = table.Table(name="План")
        row = table.TableRow()
        row.addElement(table.TableCell(valuetype="float", value=3))
        row.addElement(table.TableCell(formula="of:=SUM([.A1:.A2])", valuetype="float", value=3))
        sheet.addElement(row)
        sheet.addElement(table.TableRow(numberrowsrepeated=1_048_575))
        document.spreadsheet.addElement(sheet)
        document.save(str(source))
        actions = [
            {"type": "insert_rows", "sheet": "План", "row": 0},
            {"type": "insert_cols", "sheet": "План", "col": 0},
            {"type": "set_cell", "sheet": "План", "row": 0, "col": 0, "value": "=SUM(B2:B3,1)"},
            {"type": "format_range", "sheet": "План", "row": 0, "col": 0, "end_row": 0, "end_col": 0,
             "format": {"bold": True, "align": "center"}},
            {"type": "set_col_width", "sheet": "План", "col": 0, "width": 27},
        ]
        write_file(source, target, actions)
        result = open_grid(target)
        self.assertEqual(result.cell("План", 0, 0)["value"], "=SUM(B2:B3,1)")
        self.assertTrue(result.cell("План", 0, 0)["bold"])
        self.assertEqual(result.cell("План", 1, 2)["value"], "=SUM(B2:B3)")
        self.assertAlmostEqual(result.width("План", 0), 27, places=2)
        with ZipFile(target) as package:
            root = etree.fromstring(package.read("content.xml"))
            formula = root.find(".//" + _T + "table-cell").get(_T + "formula")
            self.assertEqual(formula, "of:=SUM([.B2:.B3];1)")
            self.assertIn("of", root.nsmap)
        opendocument.load(str(target))

    def _ods_with_edited_formula_input(self):
        source, target = self.path / "source.ods", self.path / "target.ods"
        document = opendocument.OpenDocumentSpreadsheet()
        sheet = table.Table(name="План")
        row = table.TableRow()
        for value, formula in ((4, None), (8, None), (12, "oooc:=[.A1]+[.B1]")):
            cell = table.TableCell(valuetype="float", value=value)
            if formula:
                cell.setAttribute("formula", formula)
            cell.addElement(text.P(text=str(value)))
            row.addElement(cell)
        sheet.addElement(row)
        document.spreadsheet.addElement(sheet)
        document.save(str(source))
        write_file(source, target, [{"type": "set_cell", "row": 0, "col": 0, "value": 12}])
        return source, target

    def test_ods_value_edit_removes_stale_formula_cache(self):
        source, target = self._ods_with_edited_formula_input()
        for path, cached in ((source, "12"), (target, None)):
            with ZipFile(path) as package:
                root = etree.fromstring(package.read("content.xml"))
                cell = root.findall(".//" + _T + "table-cell")[2]
                self.assertEqual(cell.get(_T + "formula"), "oooc:=[.A1]+[.B1]")
                self.assertEqual(cell.get(_O + "value"), cached)
                self.assertEqual(cell.findtext(_P + "p"), cached)

    @unittest.skipUnless(_SOFFICE, "Требуется LibreOffice Calc")
    def test_ods_formula_recalculates_in_libreoffice(self):
        source, target = self._ods_with_edited_formula_input()
        profile = (self.path / "profile").as_uri()
        subprocess.run(
            [_SOFFICE, f"-env:UserInstallation={profile}", "--headless",
             "--convert-to", "csv:Text - txt - csv (StarCalc):44,34,76",
             "--outdir", str(self.path), str(source), str(target)],
            check=True, timeout=90, capture_output=True,
        )
        self.assertEqual(source.with_suffix(".csv").read_text(encoding="utf-8").strip(), "4,8,12")
        self.assertEqual(target.with_suffix(".csv").read_text(encoding="utf-8").strip(), "12,8,20")

    def test_csv_operations_keep_bom_line_ending_and_unedited_records(self):
        source, target = self.path / "source.csv", self.path / "target.csv"
        source.write_bytes('\ufeff"раз";два\r\n"три";"четыре"'.encode())
        actions = [
            {"type": "insert_rows", "row": 1},
            {"type": "set_cell", "row": 1, "col": 0, "value": "а;б"},
        ]
        write_file(source, target, actions)
        self.assertEqual(target.read_bytes().decode(), '\ufeff"раз";два\r\n"а;б"\r\n"три";"четыре"')
        grid = open_grid(target)
        self.assertEqual(grid.cell("", 2, 1)["value"], "четыре")
        grid.apply([{"type": "insert_cols", "col": 1}])
        self.assertEqual(grid.cell("", 2, 2)["value"], "четыре")
        with self.assertRaises(ValueError):
            grid.apply([{"type": "set_cell", "row": 2, "col": 2, "value": "пять", "before": "шесть"}])


if __name__ == "__main__":
    unittest.main()
