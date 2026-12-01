import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import xlrd
import xlwt
from openpyxl import Workbook

from app.features.smart_edit import grid_engine, legacy_excel, service


class LegacyExcelTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.source = self.folder / "Книга.xls"
        workbook = xlwt.Workbook()
        sheet = workbook.add_sheet("Реестр")
        sheet.write(0, 0, 6, xlwt.easyxf("font: bold on"))
        sheet.write(0, 1, xlwt.Formula("A1*2"))
        sheet.write_merge(1, 1, 0, 1, "Примечание")
        workbook.add_sheet("Второй лист").write(0, 0, "Текст")
        workbook.save(str(self.source))

    def test_windows_uses_excel_if_calc_is_missing(self):
        converted = self.folder / "transit.xlsx"
        Workbook().save(converted)
        with patch.object(legacy_excel, "os", SimpleNamespace(name="nt")), \
                patch.object(legacy_excel, "_calc_path", return_value=None), \
                patch.object(legacy_excel.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                patch.object(legacy_excel.subprocess, "run") as run:
            def output(command, *, env, **kwargs):
                self.assertEqual(command[0], "powershell.exe")
                self.assertIn("AutomationSecurity = 3", command[-1])
                self.assertIn("Workbooks.Open($env:TABEL_CONVERT_SOURCE, 0", command[-1])
                data = converted if env["TABEL_CONVERT_FORMAT"] == "51" else self.source
                shutil.copyfile(data, env["TABEL_CONVERT_TARGET"])

            run.side_effect = output
            first = legacy_excel.convert(self.source, self.folder / "import", ".xlsx")
            second = legacy_excel.convert(first, self.folder / "export", ".xls")
            self.assertEqual(second.read_bytes(), self.source.read_bytes())
            self.assertEqual(run.call_args.kwargs["env"]["TABEL_CONVERT_FORMAT"], "56")

    def test_failed_conversion_preserves_existing_target(self):
        target = self.folder / "Копия.xls"
        target.write_bytes(b"keep")
        actions = [{"type": "set_cell", "row": 0, "col": 0, "value": 9}]
        with patch.object(legacy_excel, "convert", side_effect=ValueError("Сбой преобразования.")):
            with self.assertRaisesRegex(ValueError, "Сбой преобразования."):
                service.apply_edits(self.source, target, actions)
        self.assertEqual(target.read_bytes(), b"keep")

    @unittest.skipUnless(shutil.which("soffice") or shutil.which("libreoffice"), "Требуется LibreOffice Calc")
    def test_template_round_trip_preserves_formulas_and_sheet_structure(self):
        target = self.folder / "Копия.xls"
        action = {"type": "set_cell", "sheet": "Реестр", "row": 0, "col": 0, "before": "6", "value": "9"}
        with patch.object(service, "feature_data_dir", return_value=self.folder):
            service.save_template("Реестр", self.source, [action])
            service.apply_edits(self.source, target, service.load_template("Реестр", self.source))
        with xlrd.open_workbook(target, formatting_info=True) as book:
            self.assertEqual(book.sheet_names(), ["Реестр", "Второй лист"])
            sheet = book.sheet_by_index(0)
            self.assertEqual(sheet.cell_value(0, 0), 9)
            self.assertEqual(sheet.cell_value(0, 1), 18)
            self.assertEqual(sheet.merged_cells, [(1, 2, 0, 2)])
            font_index = book.xf_list[sheet.cell_xf_index(0, 0)].font_index
            # BIFF8 stores bold styling as font weight. Calc sets weight 700
            # without writing the redundant bold bit read by xlrd.
            self.assertGreaterEqual(book.font_list[font_index].weight, 700)
        grid = grid_engine.open_grid(target)
        self.assertEqual(grid.cell("Реестр", 0, 1)["value"], "=A1*2")
        with self.assertRaises(ValueError):
            grid.apply([{**action, "row": 65_536}])
