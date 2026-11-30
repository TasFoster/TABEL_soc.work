import codecs
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import CoveredTableCell, Table, TableCell, TableRow
from odf.text import P
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.features.smart_edit.sheets import inspect_file, write_file


class SheetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def test_csv_encoding_separator_quoting_and_end_of_file(self):
        body = 'Товар;Цена;Примечание\r\nХлеб;5;"передано; успешно"'
        for codec, marker in (("cp1251", b""), ("utf-8", codecs.BOM_UTF8),
                              ("utf-16-le", codecs.BOM_UTF16_LE)):
            with self.subTest(codec=codec):
                source = self.folder / "source.csv"
                output = self.folder / "output.csv"
                source.write_bytes(marker + body.encode(codec))
                before = inspect_file(source)
                self.assertEqual(before["C2"], "передано; успешно")
                write_file(source, output, {"B2": "10", "C2": 'текст; "и кавычки"\nстрока'})
                expected = dict(before, B2="10", C2='текст; "и кавычки"\nстрока')
                self.assertEqual(inspect_file(output), expected)
                result = output.read_bytes()
                self.assertTrue(result.startswith(marker))
                content = result[len(marker):].decode(codec)
                self.assertIn("\r\n", content)
                self.assertFalse(content.endswith("\n"))
                self.assertEqual(source.read_bytes(), marker + body.encode(codec))

    def test_xlsx_keeps_formula_styles_and_untouched_package_parts(self):
        source = self.folder / "source.xlsx"
        output = self.folder / "output.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.title = "Данные!"
        sheet["A1"] = "Название"
        sheet["B1"] = 10
        sheet["B1"].number_format = "0.00"
        sheet["C1"] = "=B1*2"
        sheet["A2"] = "Объединено"
        sheet.merge_cells("A2:B2")
        book.create_sheet("Второй")["A1"] = "Сохраняем"
        book.save(source)
        self.assertEqual(inspect_file(source), {
            "Данные!!A1": "Название", "Данные!!B1": "10",
            "Данные!!A2": "Объединено", "Второй!A1": "Сохраняем",
        })
        write_file(source, output, {"Данные!!A1": "=это текст", "Данные!!B1": "12",
                                    "Данные!!D2": "новая", "Данные!!C4": "строка"})
        edited = load_workbook(output)
        self.addCleanup(edited.close)
        sheet = edited["Данные!"]
        self.assertEqual(sheet["A1"].data_type, "s")
        self.assertEqual(sheet["A1"].value, "=это текст")
        self.assertEqual(sheet["B1"].value, 12)
        self.assertEqual(sheet["B1"].number_format, "0.00")
        self.assertEqual(sheet["C1"].value, "=B1*2")
        self.assertEqual((sheet["D2"].value, sheet["C4"].value), ("новая", "строка"))
        with ZipFile(source) as old, ZipFile(output) as new:
            for part in old.namelist():
                if part != "xl/worksheets/sheet1.xml":
                    self.assertEqual(old.read(part), new.read(part), part)
        for address in ("Данные!!C1", "Данные!!B2"):
            with self.assertRaises(ValueError):
                write_file(source, output, {address: "Запрещено"})

    def test_ods_splits_repeated_cells_and_rows_without_changing_neighbors(self):
        source = self.folder / "source.ods"
        output = self.folder / "output.ods"
        doc = OpenDocumentSpreadsheet()
        sheet = Table(name="Лист")
        doc.spreadsheet.addElement(sheet)
        row = TableRow(numberrowsrepeated=3)
        sheet.addElement(row)
        cell = TableCell(valuetype="string", numbercolumnsrepeated=3)
        cell.addElement(P(text="Исходное"))
        row.addElement(cell)
        row.addElement(TableCell(valuetype="float", value=1, formula="of:=1"))
        row.addElement(TableCell(numbercolumnsspanned=2))
        row.addElement(CoveredTableCell())
        sheet.addElement(TableRow(numberrowsrepeated=1_000_000))
        doc.save(str(source))
        expected = inspect_file(source)
        self.assertEqual(len(expected), 9)
        changes = {"Лист!B2": "есть  пробелы\tи\nстрока", "Лист!E4": "пустая"}
        write_file(source, output, changes)
        self.assertEqual(inspect_file(output), expected | changes)
        with ZipFile(source) as old, ZipFile(output) as new:
            self.assertIn(b'of:=1', new.read("content.xml"))
            for part in old.namelist():
                if part != "content.xml":
                    self.assertEqual(old.read(part), new.read(part), part)
        for address in ("Лист!D1", "Лист!F2"):
            with self.assertRaises(ValueError):
                write_file(source, output, {address: "Запрещено"})

    def test_rejects_same_file_and_invalid_xls(self):
        source = self.folder / "source.xls"
        source.write_bytes(b"template")
        with self.assertRaises(ValueError):
            inspect_file(source)
        with self.assertRaises(ValueError):
            write_file(source, source, {})
        self.assertEqual(source.read_bytes(), b"template")


if __name__ == "__main__":
    unittest.main()
