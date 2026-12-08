import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from odf.opendocument import load
from odf.teletype import extractText

from app.features.leave_memo import service


class LeaveMemoTest(unittest.TestCase):
    def test_deduplicate_registry_and_match_worker(self):
        row = dict(fio="Иванов Иван Иванович", birth="02.03.1945", address="ул. Тестовая", worker="Семёнов К.Н.")
        with patch.object(service, "parse_registry", return_value=SimpleNamespace(records=[
                SimpleNamespace(**row), SimpleNamespace(**{**row, "worker": "Другов А.И."}),
                SimpleNamespace(**{**row, "birth": "03.02.1946"}),
        ])):
            clients = service.load_registry("report.xls")
        self.assertEqual(len(clients), 2)
        self.assertEqual(clients[0][1], {"Семёнов К.Н.", "Другов А.И."})
        self.assertTrue(service.worker_matches("Семёнов К.Н.", "Семенов Константин Николаевич"))
        self.assertFalse(service.worker_matches("Семёнов К.Н.", "Семенов Игорь Николаевич"))

    def test_group_assignments_and_save(self):
        dept = dict(name="Отделение № 9", responsible_fio="Иванова Т. И.")
        clients = [service.Client(name, "", "") for name in ("Клиент А", "Клиент Б", "Клиент В")]
        assignments = [(clients[0], "Соцработник А"), (clients[1], "Соцработник Б"),
                       (clients[2], "Соцработник А")]
        result = service.compose(dept, "Отпускник", assignments, "20.12.2026", "14", "09.12.2026", "22")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memo.odt"
            service.save(path, result)
            text = extractText(load(str(path)).text)
        self.assertIn("№ 22 от 09.12.2026", text)
        self.assertIn("с 20.12.2026 на 14 календ. дн.", text)
        self.assertLess(text.index("Клиент В"), text.index("Соцработник А"))
        self.assertLess(text.index("Соцработник А"), text.index("Клиент Б"))
        with self.assertRaises(ValueError):
            service.compose(dept, "Отпускник", [(clients[0], "Отпускник")],
                            "20.12.2026", "14", "09.12.2026", "22")
