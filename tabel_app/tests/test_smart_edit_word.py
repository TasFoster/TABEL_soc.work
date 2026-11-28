from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from docx import Document
from odf import style, table, text
from odf.opendocument import OpenDocumentText, load

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.features.smart_edit import word


_CELL = "Таблица 1 / строка 1 / ячейка 1 / абзац 1"


class WordTests(unittest.TestCase):
    def test_docx_preserves_runs_tables_and_unrelated_parts(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.docx"
            target = Path(directory) / "target.docx"
            document = Document()
            paragraph = document.add_paragraph()
            paragraph.add_run("Абонент ").bold = True
            paragraph.add_run("Стар").italic = True
            paragraph.add_run("ый.")
            document.add_table(rows=1, cols=1).cell(0, 0).text = "Адрес"
            document.sections[0].header.paragraphs[0].text = "Шапка"
            document.save(source)
            original = source.read_bytes()

            self.assertEqual(word.inspect_file(source), {
                "Абзац 1": "Абонент Старый.", _CELL: "Адрес",
            })
            word.write_file(source, target, {
                "Абзац 1": "Абонент Новый.", _CELL: "  Новый\tадрес\nЭтаж 2",
            })
            edited = Document(target)
            self.assertEqual(edited.paragraphs[0].text, "Абонент Новый.")
            self.assertTrue(edited.paragraphs[0].runs[0].bold)
            self.assertTrue(edited.paragraphs[0].runs[1].italic)
            self.assertEqual(edited.tables[0].cell(0, 0).text, "  Новый\tадрес\nЭтаж 2")
            self.assertEqual(source.read_bytes(), original)
            self.assert_unrelated_parts(source, target, "word/document.xml")

    def test_odt_preserves_spans_tables_and_unrelated_parts(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.odt"
            target = Path(directory) / "target.odt"
            document = OpenDocumentText()
            emph = style.Style(name="Emphasis", family="text")
            emph.addElement(style.TextProperties(fontstyle="italic"))
            document.styles.addElement(emph)
            paragraph = text.P(text="Абонент ")
            paragraph.addElement(text.Span(stylename=emph, text="Старый"))
            paragraph.addText(".")
            document.text.addElement(paragraph)
            grid = table.Table(name="Контакты")
            row = table.TableRow()
            cell = table.TableCell()
            cell.addElement(text.P(text="Адрес"))
            row.addElement(cell)
            grid.addElement(row)
            document.text.addElement(grid)
            document.save(str(source))

            word.write_file(source, target, {
                "Абзац 1": "Абонент Новый.", _CELL: "  Новый\tадрес\nЭтаж 2",
            })
            self.assertEqual(word.inspect_file(target), {
                "Абзац 1": "Абонент Новый.", _CELL: "  Новый\tадрес\nЭтаж 2",
            })
            edited = load(str(target))
            span, = edited.text.getElementsByType(text.Span)
            self.assertEqual(span.getAttribute("stylename"), "Emphasis")
            self.assertIn("Нов", str(span))
            self.assert_unrelated_parts(source, target, "content.xml")

    def test_invalid_address_and_original_are_rejected_without_writes(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.docx"
            target = Path(directory) / "target.docx"
            document = Document()
            document.add_paragraph("Текст")
            document.save(source)
            original = source.read_bytes()

            with self.assertRaises(ValueError):
                word.write_file(source, source, {"Абзац 1": "Другой текст"})
            with self.assertRaises(ValueError):
                word.write_file(source, target, {"Абзац 2": "Другой текст"})
            self.assertEqual(source.read_bytes(), original)
            self.assertFalse(target.exists())

    def assert_unrelated_parts(self, source, target, part):
        with ZipFile(source) as original, ZipFile(target) as edited:
            self.assertEqual(original.namelist(), edited.namelist())
            for entry in original.namelist():
                if entry != part:
                    self.assertEqual(original.read(entry), edited.read(entry), entry)
                    self.assertEqual(
                        original.getinfo(entry).compress_type, edited.getinfo(entry).compress_type,
                    )
