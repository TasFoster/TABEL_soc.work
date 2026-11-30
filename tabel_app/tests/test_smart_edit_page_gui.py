from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest

from docx import Document

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.features.smart_edit import page_engine
from app.features.smart_edit.page_editor import Editor


class PageEditorTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.addCleanup(self.root.destroy)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "source.docx"

    def test_replace_selection_and_style_in_nested_table(self):
        document = Document()
        paragraph = document.add_paragraph("😀 ")
        paragraph.add_run("Старая строка").bold = True
        cell = document.add_table(rows=1, cols=1).cell(0, 0)
        cell.paragraphs[0].text = "Адрес"
        cell.add_table(rows=1, cols=1).cell(0, 0).text = "Дом"
        document.save(self.source)

        actions = []
        notifications = []
        editor = Editor(self.root, self.source, actions, lambda: notifications.append(len(actions)))
        editor.pack(fill="both", expand=True)
        self.root.update()
        body = editor.paragraphs[0]
        body.tag_add("sel", body.at(2), body.at(8))
        body._replace_selection("Новая\n")
        self.assertEqual(actions[0], {"paragraph": 0, "start": 2, "end": 8, "before": "Старая", "text": "Новая\n"})
        self.assertTrue(body.style_at(body.at(2)).bold)

        outer, nested = editor.paragraphs[1:3]
        self.assertIs(nested.master.master.master, outer.master)
        editor.activate(nested)
        nested.tag_add("sel", "1.0", "end - 1 chars")
        editor.toggle("italic")
        editor.alignment.current(1)
        editor._apply_alignment(None)
        editor.flush()
        self.assertEqual(notifications, [3])

        target = self.source.with_name("target.docx")
        page_engine.write_file(self.source, target, actions)
        modified = Document(target)
        self.assertEqual(modified.paragraphs[0].text, "😀 Новая\n строка")
        inner_cell = modified.tables[0].cell(0, 0).tables[0].cell(0, 0)
        self.assertTrue(inner_cell.paragraphs[0].runs[0].italic)
        self.assertEqual(inner_cell.paragraphs[0].alignment, 1)

        replayed = Editor(self.root, self.source, actions, lambda: self.fail("Повтор записал новую правку"))
        self.assertEqual(replayed.paragraphs[0].get("1.0", "end - 1 chars"), modified.paragraphs[0].text)
        self.assertTrue(replayed.paragraphs[2].style_at("1.0").italic)
        self.assertEqual(replayed.paragraphs[2].align, "center")
