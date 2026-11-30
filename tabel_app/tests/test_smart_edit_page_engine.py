from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from odf import style, table, text
from odf.opendocument import OpenDocumentText, load

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.features.smart_edit import page_engine, word


class PageEngineTests(unittest.TestCase):
    def test_docx_formats_a_range_across_runs_and_edits_table(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.docx"
            target = Path(directory) / "target.docx"
            doc = Document()
            paragraph = doc.add_paragraph()
            first = paragraph.add_run("Один ")
            first.font.size = Pt(10)
            second = paragraph.add_run("два")
            second.italic = True
            second.add_break()
            second.add_text("три")
            doc.add_paragraph()
            doc.add_table(rows=1, cols=2).cell(0, 1).text = "Ячейка"
            doc.sections[0].header.paragraphs[0].text = "Шапка"
            doc.save(source)

            original = page_engine.read_file(source)
            self.assertEqual(original[3]["table"], (0, 0, 1))
            self.assertEqual(page_engine.legacy_indexes(source)["Абзац 2"], 1)
            self.assertEqual(original[0]["text"], "Один два\nтри")
            page_engine.write_file(source, target, [
                {"paragraph": 0, "start": 3, "end": 7, "bold": True, "size": 13, "align": "center"},
                {"paragraph": 1, "start": 0, "end": 0, "text": "Вставка"},
                {"paragraph": 3, "start": 0, "end": 6, "before": "Ячейка", "text": "А\tБ\nВ"},
            ])

            updated = Document(target)
            self.assertEqual(updated.paragraphs[0].text, "Один два\nтри")
            self.assertEqual(updated.paragraphs[0].alignment, WD_ALIGN_PARAGRAPH.CENTER)
            self.assertEqual(updated.paragraphs[1].text, "Вставка")
            self.assertEqual(updated.tables[0].cell(0, 1).text, "А\tБ\nВ")
            self.assertEqual(updated.sections[0].header.paragraphs[0].text, "Шапка")
            runs = page_engine.read_file(target)[0]["runs"]
            self.assertEqual([(r["start"], r["end"]) for r in runs], [(0, 3), (3, 5), (5, 7), (7, 12)])
            self.assertEqual([r["bold"] for r in runs], [False, True, True, False])
            self.assertEqual([r["size"] for r in runs[:3]], [10, 13, 13])
            self.assertEqual([r["italic"] for r in runs], [False, False, True, True])
            self.assert_parts(source, target, "word/document.xml")

    def test_odt_formats_spans_spaces_and_tail_and_preserves_paragraph_style(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.odt"
            target = Path(directory) / "target.odt"
            doc = OpenDocumentText()
            emph = style.Style(name="Emphasis", family="text")
            emph.addElement(style.TextProperties(fontstyle="italic"))
            doc.styles.addElement(emph)
            paragraph_style = style.Style(name="Margin", family="paragraph")
            paragraph_style.addElement(style.ParagraphProperties(marginleft="2cm"))
            doc.automaticstyles.addElement(paragraph_style)
            paragraph = text.P(stylename=paragraph_style, text="А")
            paragraph.addElement(text.Span(stylename=emph, text="БВ"))
            paragraph.addElement(text.S(c=2))
            paragraph.addText("ГД")
            doc.text.addElement(paragraph)
            grid = table.Table(name="Таблица")
            row = table.TableRow()
            cell = table.TableCell()
            cell.addElement(text.P())
            row.addElement(cell)
            grid.addElement(row)
            doc.text.addElement(grid)
            doc.save(str(source))

            page_engine.write_file(source, target, [
                {"paragraph": 0, "start": 2, "end": 6, "underline": True, "size": 14, "family": "DejaVu Sans", "align": "right"},
                {"paragraph": 1, "start": 0, "end": 0, "text": "А\tБ\nВ"},
            ])
            paragraphs = page_engine.read_file(target)
            first = paragraphs[0]
            self.assertEqual(first["text"], "АБВ  ГД")
            self.assertEqual(first["align"], "right")
            self.assertEqual([(r["start"], r["end"]) for r in first["runs"]], [(0, 1), (1, 2), (2, 3), (3, 6), (6, 7)])
            self.assertTrue(first["runs"][2]["italic"])
            self.assertTrue(first["runs"][3]["underline"])
            self.assertEqual(first["runs"][3]["size"], 14)
            self.assertEqual(first["runs"][3]["family"], "DejaVu Sans")
            self.assertEqual(paragraphs[1]["table"], (0, 0, 0))
            self.assertEqual(paragraphs[1]["text"], "А\tБ\nВ")
            self.assertEqual(list(word.inspect_file(target).values()), ["АБВ  ГД", "А\tБ\nВ"])
            reopened = load(str(target))
            new_styles = [
                item for item in reopened.automaticstyles.getElementsByType(style.Style)
                if item.getAttribute("family") == "paragraph" and item.getAttribute("name") != "Margin"
            ]
            props, = new_styles[0].getElementsByType(style.ParagraphProperties)
            self.assertEqual(props.getAttribute("marginleft"), "2cm")
            self.assert_parts(source, target, "content.xml")

    def test_nested_tables_reference_the_enclosing_cell(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.docx"
            doc = Document()
            cell = doc.add_table(rows=1, cols=2).cell(0, 1)
            cell.text = "Снаружи"
            nested = cell.add_table(rows=1, cols=1)
            nested.cell(0, 0).text = "Внутри"
            doc.save(source)
            outer, inner = (
                entry for entry in page_engine.read_file(source) if entry["text"]
            )
            self.assertEqual(outer["table"], (0, 0, 1))
            self.assertEqual(inner["table"], (1, 0, 0))
            self.assertEqual(inner["table_parent"]["table"], outer["table"])

    def test_conflict_does_not_replace_existing_destination(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.docx"
            target = Path(directory) / "target.docx"
            doc = Document()
            doc.add_paragraph("Образец")
            doc.save(source)
            target.write_bytes(b"previous")
            with self.assertRaisesRegex(ValueError, "Исходный текст"):
                page_engine.write_file(source, target, [
                    {"paragraph": 0, "start": 0, "end": 1, "text": "о"},
                    {"paragraph": 0, "start": 0, "end": 1, "before": "О", "text": "А"},
                ])
            self.assertEqual(target.read_bytes(), b"previous")
            self.assertEqual(page_engine.read_file(source)[0]["text"], "Образец")

    def assert_parts(self, source, target, content):
        with ZipFile(source) as original, ZipFile(target) as edited:
            self.assertEqual(original.namelist(), edited.namelist())
            for member in original.namelist():
                if member != content:
                    self.assertEqual(original.read(member), edited.read(member), member)
