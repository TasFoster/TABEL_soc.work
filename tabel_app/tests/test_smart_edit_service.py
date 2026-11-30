import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.features.smart_edit import service


class TemplateStorageTests(unittest.TestCase):
    def test_reopen_extend_and_conflict(self):
        first = dict(key="A1", before="июнь", after="июль")
        second = dict(key="A2", before="1", after="2")
        with tempfile.TemporaryDirectory() as folder, patch.object(service, "feature_data_dir", return_value=folder):
            service.save_template("Месяц", "отчёт.csv", [first])
            self.assertEqual(service.list_templates(), ["Месяц"])
            with self.assertRaises(FileExistsError):
                service.save_template("Месяц", "файл.csv", [second])
            with self.assertRaises(ValueError):
                service.load_template("Месяц", "акт.odt")
            edits = service.load_template("Месяц", "новый.csv") + [second]
            service.save_template("Месяц", "новый.csv", edits, overwrite=True)
            self.assertEqual(service.load_template("Месяц"), edits)
            path = Path(folder) / "отчёт.csv"
            path.write_text("отчёт за июнь;1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                service.apply_edits(path, path, edits)
            target = path.with_name("результат.csv")
            target.write_bytes(b"previous")
            with self.assertRaises(ValueError):
                service.apply_edits(path, target, [dict(key="нет позиции", before="1", after="2")])
            self.assertEqual(target.read_bytes(), b"previous")

    def test_sequential_edits_preserve_surrounding_text(self):
        edits = [dict(key="p", before="июнь", after="июль"),
                 dict(key="p", before="июль", after="август")]
        self.assertEqual(service._replay({"p": "за июнь"}, edits), {"p": "за август"})
        with self.assertRaises(ValueError):
            service._replay({"p": "июнь июнь"}, edits)

    def test_reopen_visual_template_and_apply_on_another_workbook(self):
        from openpyxl import Workbook, load_workbook
        with tempfile.TemporaryDirectory() as folder, patch.object(service, "feature_data_dir", return_value=folder):
            paths = [Path(folder) / f"{name}.xlsx" for name in ("образец", "новый", "результат")]
            for index, path in enumerate(paths[:2]):
                book = Workbook()
                book.active.title = "Отчёт"
                book.active.append(["Всего", 12 + index])
                book.save(path)
                book.close()
            actions = [
                dict(type="insert_rows", sheet="Отчёт", row=0),
                dict(type="set_cell", sheet="Отчёт", row=0, col=1, value="=B2*2"),
                dict(type="format_range", sheet="Отчёт", row=0, col=1, end_row=0, end_col=1, format={"bold": True}),
            ]
            service.save_template("Расчёт", paths[0], actions)
            reopened = service.load_template("Расчёт", paths[1])
            service.apply_edits(paths[1], paths[2], reopened)
            with paths[2].open("rb") as handle:
                result = load_workbook(handle)
                self.assertEqual(result.active["B1"].value, "=B2*2")
                self.assertTrue(result.active["B1"].font.bold)
                self.assertEqual(result.active["B2"].value, 13)
                result.close()

    def test_legacy_document_template_keeps_paragraph_position_after_empty_paragraph(self):
        from docx import Document
        with tempfile.TemporaryDirectory() as folder:
            source, target = (Path(folder) / f"{name}.docx" for name in ("до", "после"))
            document = Document()
            document.add_paragraph()
            document.add_paragraph("Срок за июнь")
            document.save(source)
            edit = {"key": "Абзац 2", "before": "июнь", "after": "июль"}
            actions = service.upgrade_actions(source, [edit])
            service.apply_edits(source, target, actions)
            self.assertEqual([p.text for p in Document(target).paragraphs], ["", "Срок за июль"])
