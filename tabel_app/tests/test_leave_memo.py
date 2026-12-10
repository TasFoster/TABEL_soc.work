import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from odf.opendocument import load
from odf.teletype import extractText
from odf.text import P
from odf.style import ParagraphProperties, Style, TextProperties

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
        dept = dict(name="Отделение социального обслуживания на дому № 9", responsible_fio="А.Б.Тестова")
        vacationer = "Тестенко Юлия Сергеевна"
        workers = ("Иванова Мария Николаевна", "Петров Иван Петрович")
        clients = [service.Client(name, "", "") for name in ("Клиент А", "Клиент Б", "Клиент В")]
        assignments = [(clients[0], workers[0]), (clients[1], workers[1]), (clients[2], workers[0])]
        result = service.compose(dept, vacationer, assignments, "20.12.2026", "14", "09.12.2026", "22")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memo.odt"
            service.save(path, result)
            document = load(str(path))
        lines = [extractText(p) for p in document.text.getElementsByType(P)]
        self.assertEqual(lines[:6], ["Директору филиала", "по Заводскому району", "Колесниченко Е.И.",
                                    "заведующей отделением", "социального обслуживания на дому № 9",
                                    "Тестовой А.Б."])
        self.assertEqual(lines[6:11], ["Служебная записка № 22", "от 09.12.2026",
                                       "О закреплении получателей социальных услуг",
                                       "за социальными работниками", "в период с 20.12.2026 по 02.01.2027."])
        self.assertIn("Тестенко Юлии Сергеевны с 20.12.2026 года на 14 календарных дней", lines[11])
        self.assertEqual(lines[12], "Закрепить:")
        self.assertIn("Клиент В", lines[14])
        self.assertEqual(lines[15], "за социальным работником отделения социального обслуживания на дому № 9 "
                                    "Ивановой Марией Николаевной.")
        self.assertTrue(lines[17].endswith("Петровым Иваном Петровичем."))
        self.assertEqual(lines[-1], "Заведующая отделением\t/_А.Б.Тестова_/")
        self.assertTrue(service.default_filename(vacationer).endswith(vacationer + ".odt"))
        styles = {item.getAttribute("name"): item for item in document.styles.getElementsByType(Style)}
        self.assertEqual(styles["to_name"].getElementsByType(TextProperties)[0].getAttribute("fontweight"), "bold")
        self.assertEqual(styles["period"].getElementsByType(ParagraphProperties)[0].getAttribute("textalign"), "start")
        self.assertEqual(styles["intro"].getElementsByType(ParagraphProperties)[0].getAttribute("textindent"), "1.25cm")
        with self.assertRaises(ValueError):
            service.compose(dept, vacationer, [(clients[0], vacationer)],
                            "20.12.2026", "14", "09.12.2026", "22")
