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
