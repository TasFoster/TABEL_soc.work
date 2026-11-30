import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import xlrd
import xlwt
from lxml import etree
from odf import opendocument, table, text
from openpyxl import Workbook, load_workbook

from app.features.smart_edit import service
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

    def _edit_biff_workbook(self, target):
        source = self.path / "source.xls"
        book = xlwt.Workbook(encoding="utf-8")
        main = book.add_sheet("План")
        detail = book.add_sheet("Итог")
        detail.visibility = 1
        book.set_colour_RGB(0x21, 140, 200, 50)
        style = xlwt.easyxf("font: bold on; borders: bottom thin; align: horiz center;",
                            num_format_str="0.00")
        style.pattern.pattern = xlwt.Pattern.SOLID_PATTERN
        style.pattern.pattern_fore_colour = 0x21
        main.write(0, 0, 12, style)
        main.write(0, 1, xlwt.Formula("SUM(A1:A2)"))
        main.write(3, 1, "Строка, которую сохраняем")
        main.write_merge(5, 5, 0, 1, "Объединённая ячейка")
        main.row(0).height_mismatch = True
        main.row(0).height = 640
        main.col(1).width = 20 * 256
        detail.write(0, 0, xlwt.Formula("'План'!B1*2"))
        book.save(str(source))

        original = source.read_bytes()
        grid = open_grid(source)
        self.assertEqual(grid.sheet_names, ["План", "Итог"])
        self.assertEqual(grid.limits, (65_536, 256))
        self.assertEqual(grid.cell("План", 0, 1)["value"], "=SUM(A1:A2)")
        self.assertEqual(service.inspect_file(source)["План!A1"], "12")
        actions = [
            dict(type="set_cell", sheet="План", row=0, col=0, value="24", before="12"),
            dict(type="set_cell", sheet="План", row=1, col=0, value="18"),
            dict(type="set_cell", sheet="План", row=1, col=1, value="='Итог'!A1"),
            dict(type="set_cell", sheet="План", row=2, col=0, value="2026-11-30"),
            dict(type="set_cell", sheet="План", row=2, col=1, value="TRUE"),
            dict(type="format_range", sheet="План", row=0, col=0, end_row=0, end_col=0,
                 format={"italic": True}),
            dict(type="set_col_width", sheet="План", col=0, width=25),
        ]
        grid.apply(actions)
        self.assertEqual(grid.cell("План", 0, 0)["value"], "24")
        self.assertTrue(grid.cell("План", 0, 0)["italic"])
        service.apply_edits(source, target, actions)
        self.assertEqual(source.read_bytes(), original)
        return source

    def test_xls_round_trip_keeps_formulas_sheets_and_formats(self):
        target = self.path / "copy.xls"
        source = self._edit_biff_workbook(target)
        edited = open_grid(target)
        self.assertEqual(edited.sheet_names, ["План", "Итог"])
        self.assertEqual(edited.cell("План", 0, 0)["value"], 24)
        self.assertEqual(edited.cell("План", 0, 1)["value"], "=SUM(A1:A2)")
        self.assertEqual(edited.cell("Итог", 0, 0)["value"], open_grid(source).cell("Итог", 0, 0)["value"])
        self.assertIn("Итог!", edited.cell("План", 1, 1)["value"])
        self.assertEqual(edited.cell("План", 2, 0)["value"], "2026-11-30")
        self.assertEqual(edited.cell("План", 2, 1)["value"], "TRUE")
        self.assertEqual(edited.cell("План", 3, 1)["value"], "Строка, которую сохраняем")
        with xlrd.open_workbook(str(target), formatting_info=True) as reopened:
            sheet, detail = reopened.sheets()
            xf = reopened.xf_list[sheet.cell_xf_index(0, 0)]
            font = reopened.font_list[xf.font_index]
            self.assertEqual((font.weight, font.italic), (700, 1))
            self.assertEqual(xf.alignment.hor_align, 2)
            self.assertEqual(xf.border.bottom_line_style, 1)
            self.assertEqual(xf.background.fill_pattern, 1)
            self.assertEqual(reopened.colour_map[xf.background.pattern_colour_index], (140, 200, 50))
            self.assertEqual(reopened.format_map[xf.format_key].format_str, "0.00")
            self.assertEqual(sheet.colinfo_map[0].width, 25 * 256)
            self.assertEqual(sheet.colinfo_map[1].width, 20 * 256)
            self.assertEqual(sheet.rowinfo_map[0].height, 640)
            self.assertEqual(sheet.merged_cells, [(5, 6, 0, 2)])
            self.assertEqual(detail.visibility, 1)
        for action in (
            dict(type="set_cell", sheet="План", row=5, col=1, value="Объединено"),
            dict(type="set_cell", sheet="План", row=65536, col=0, value="Вне листа"),
            dict(type="set_cell", sheet="План", row=0, col=2, value="=2)"),
        ):
            old_copy = target.read_bytes()
            with self.assertRaises(ValueError):
                service.apply_edits(source, target, [action])
            self.assertEqual(target.read_bytes(), old_copy)

    def test_xls_writes_long_unicode_in_new_and_existing_string_tables(self):
        source = self.path / "source.xls"
        target = self.path / "copy.xls"
        value = "Строка 🙂." * 2000
        for original in (12, "Исходная строка"):
            with self.subTest(original=original):
                book = xlwt.Workbook()
                book.add_sheet("Лист").write(0, 0, original)
                book.save(str(source))
                service.apply_edits(source, target, [
                    dict(type="set_cell", row=0, col=1, value=value),
                    dict(type="set_cell", row=40, col=2, value=value),
                ])
                grid = open_grid(target)
                self.assertEqual(grid.cell("Лист", 0, 0)["value"], original)
                self.assertEqual(grid.cell("Лист", 0, 1)["value"], value)
                self.assertEqual(grid.cell("Лист", 40, 2)["value"], value)

    @unittest.skipUnless(_SOFFICE, "Требуется LibreOffice Calc")
    def test_xls_formulas_recalculate_in_libreoffice(self):
        target = self.path / "copy.xls"
        self._edit_biff_workbook(target)
        profile = (self.path / "profile").as_uri()
        subprocess.run(
            [_SOFFICE, f"-env:UserInstallation={profile}", "--headless",
             "--convert-to", "csv:Text - txt - csv (StarCalc):44,34,76",
             "--outdir", str(self.path), str(target)],
            check=True, timeout=90, capture_output=True,
        )
        lines = target.with_suffix(".csv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "24.00,42")
        self.assertEqual(lines[1], "18,84")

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
