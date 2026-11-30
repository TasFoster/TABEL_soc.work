import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import xlwt

from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import Table, TableCell, TableRow
from odf.text import P
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.features.smart_edit.grid_editor import Editor
from app.features.smart_edit.grid_engine import open_grid, write_file
from app.features.smart_edit.gui import FILE_TYPES, SmartEditWindow


class GridEditorTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk: {error}")
        self.addCleanup(self.root.destroy)
        self.root.geometry("850x500")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.actions = []
        self.changes = 0

    def make_editor(self, source):
        def changed():
            self.changes += 1

        editor = Editor(self.root, source, self.actions, changed)
        editor.pack(fill="both", expand=True)
        self.root.update()
        return editor

    def test_xlsx_cell_editor_sheet_switch_range_format_and_save(self):
        source = self.folder / "source.xlsx"
        target = self.folder / "copy.xlsx"
        workbook = Workbook()
        workbook.active.title = "Январь"
        workbook.active["A1"] = 7
        workbook.create_sheet("Февраль")["A1"] = "Февраль"
        workbook.save(source)

        editor = self.make_editor(source)
        editor.activate((0, 1))
        editor.begin_edit("=")
        self.root.update_idletasks()
        self.assertTrue(editor.entry.winfo_ismapped())
        editor.entry.insert("end", "A1*2")
        editor.tabs.select(1)
        self.root.update()
        self.assertEqual(editor.value.get(), "Февраль")
        self.assertEqual(self.actions[0]["value"], "=A1*2")
        self.assertEqual(self.actions[0]["sheet"], "Январь")

        editor.tabs.select(0)
        self.root.update()
        self.assertEqual(editor.value.get(), "=A1*2")
        editor.address.set("A1:B1")
        editor.go_to_address(None)
        editor.toggle_format("bold")
        editor.apply("set_col_width", col=1, width=24)
        editor.insert(0)
        self.assertEqual(self.changes, 4)
        editor.reload()
        self.assertEqual(editor.model.cell("Январь", 1, 1)["value"], "=A2*2")

        write_file(source, target, self.actions)
        saved = load_workbook(target)
        self.addCleanup(saved.close)
        self.assertEqual(saved["Январь"]["B2"].value, "=A2*2")
        self.assertTrue(saved["Январь"]["A2"].font.bold)
        self.assertTrue(saved["Январь"]["B2"].font.bold)
        self.assertEqual(saved["Январь"].column_dimensions["B"].width, 24)
        self.assertEqual(saved["Февраль"]["A1"].value, "Февраль")

    def test_xls_opens_from_file_dialog_and_saves_grid_edit(self):
        source = self.folder / "source.xls"
        target = self.folder / "copy.xls"
        book = xlwt.Workbook()
        book.add_sheet("Лист").write(0, 0, "Исходное")
        book.add_sheet("Примечание").write(0, 0, "Второй лист")
        book.save(str(source))
        with patch("app.features.smart_edit.service.feature_data_dir", return_value=self.folder):
            window = SmartEditWindow(self.root)
        with patch("app.features.smart_edit.gui.filedialog.askopenfilename", return_value=str(source)) as dialog:
            window.open_source()
        self.assertEqual(dialog.call_args.kwargs["filetypes"], FILE_TYPES)
        self.assertIn("*.xls", FILE_TYPES[0][1].split())
        self.assertEqual(window.editor.value.get(), "Исходное")
        window.editor.begin_edit("Изменено")
        self.assertTrue(all(button.instate(("disabled",)) for button in window.editor.insert_buttons))
        with patch("app.features.smart_edit.gui.filedialog.asksaveasfilename", return_value=str(target)) as dialog:
            window.save_copy()
        self.assertEqual(dialog.call_args.kwargs["defaultextension"], ".xls")
        result = open_grid(target)
        self.assertEqual(result.cell("Лист", 0, 0)["value"], "Изменено")
        self.assertEqual(result.cell("Примечание", 0, 0)["value"], "Второй лист")

    def test_csv_formula_bar_and_pending_commit(self):
        source = self.folder / "source.csv"
        target = self.folder / "copy.csv"
        source.write_text("A;B\n", encoding="utf-8")
        editor = self.make_editor(source)
        editor.activate((0, 1))
        editor.formula.delete(0, "end")
        editor.formula.insert(0, "001")
        editor.flush()
        self.assertEqual(self.changes, 1)
        write_file(source, target, self.actions)
        self.assertEqual(target.read_text(encoding="utf-8"), "A;001\n")

    def test_ods_cell_entry_and_italic(self):
        source = self.folder / "source.ods"
        target = self.folder / "copy.ods"
        document = OpenDocumentSpreadsheet()
        table, row = Table(name="Лист"), TableRow()
        cell = TableCell(valuetype="string")
        cell.addElement(P(text="Дата"))
        row.addElement(cell)
        table.addElement(row)
        document.spreadsheet.addElement(table)
        document.save(str(source))

        editor = self.make_editor(source)
        self.assertEqual(editor.value.get(), "Дата")
        editor.activate((0, 1))
        editor.begin_edit("=1+1")
        editor.flush()
        editor.toggle_format("italic")
        write_file(source, target, self.actions)
        cell = open_grid(target).cell("Лист", 0, 1)
        self.assertEqual(cell["value"], "=1+1")
        self.assertTrue(cell["italic"])
