import datetime
import tempfile
import unittest
from pathlib import Path

import xlwt
from odf.opendocument import load
from odf.teletype import extractText
from odf.style import ParagraphProperties, Style, TextProperties

from app.features.explanatory_note import service
from app.features.reestr.model import IpsuRecord


class NoteTest(unittest.TestCase):
    def test_imports_dates_and_distinguishes_records_by_program(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.xls"
            book = xlwt.Workbook()
            sheet = book.add_sheet("Отчёт")
            date = xlwt.easyxf(num_format_str="DD.MM.YYYY")
            headers = ("№", "ФИО", "Адрес", "Дата рождения", "№ ИППСУ", "Дата выдачи ИППСУ",
                       "Срок предоставления услуги")
            for col, label in enumerate(headers):
                sheet.write(2, col, label)
            person = ("1", "Тестов Иван Ильич", "ул. Тестовая, 1", datetime.date(1960, 2, 3))
            for row, number in ((3, "0007"), (4, "712")):
                sheet.write(row, 0, person[0])
                sheet.write(row, 1, person[1])
                sheet.write(row, 2, person[2])
                sheet.write(row, 3, person[3], date)
                sheet.write(row, 4, number)
                sheet.write(row, 5, datetime.date(2024, 5, 2), date)
                sheet.write(row, 6, "02.05.2024 - 01.05.2027")
            book.save(str(path))

            first, second = service.load_report(path)
            self.assertEqual(first.fio, second.fio)
            self.assertEqual((first.ipsu_num, second.ipsu_num), ("0007", "712"))
            self.assertEqual(first.birth, "03.02.1960")
            self.assertEqual(first.issue_date, "02.05.2024")
            self.assertEqual(service.default_end(first), "01.05.2027")

    def test_saves_five_variants_and_preserves_supplied_date(self):
        record = IpsuRecord("1", "Тестов Иван Ильич", "03.02.1960", "ул. Тестовая, 1",
                            "02.05.2024", "7", "02.05.2024 - 01.05.2027")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "note.odt"
            for reason, explanation in service.REASONS.items():
                with self.subTest(reason=reason):
                    body = service.compose(record, reason, "21.03.2027")
                    service.save_note(path, body)
                    content = extractText(load(str(path)).text)
                    self.assertIn("Тестову Ивану Ильичу", content)
                    self.assertIn("проживающему", content)
                    self.assertIn(record.birth, content)
                    self.assertIn(record.address, content)
                    self.assertIn("ИППСУ № 7 от 02.05.2024", content)
                    self.assertIn("21.03.2027", content)
                    self.assertIn(f"выполнено {'частично' if explanation else 'полностью'}", content)
                    if explanation:
                        self.assertIn(explanation, content)
            self.assertEqual(service.default_filename(record), "Пояснительная записка — Тестов.odt")
            self.assertNotIn(f"({record.fio}", content)
            styles = {s.getAttribute("name"): s for s in load(str(path)).styles.getElementsByType(Style)}
            for name in ("RecipientFirst", "Recipient", "NoteTitle", "NoteBody", "Signature"):
                style = styles[name]
                text = style.getElementsByType(TextProperties)[0]
                self.assertEqual(text.getAttribute("fontname"), "PT Astra Serif")
                self.assertEqual(text.getAttribute("fontweight"), "normal" if name == "NoteBody" else "bold")
            self.assertEqual(styles["NoteBody"].getElementsByType(ParagraphProperties)[0].getAttribute("textalign"),
                             "justify")
            self.assertEqual(styles["NoteBody"].getElementsByType(ParagraphProperties)[0].getAttribute("textindent"),
                             "1.25cm")
            with self.assertRaises(ValueError):
                service.compose(record, reason, "31.02.2027")

    def test_personal_initiative_and_manual_dative(self):
        record = IpsuRecord("1", "Тестова Мария Петровна", "03.02.1960", "ул. Тестовая, 1",
                            "02.05.2024", "7", "02.05.2024 - 01.05.2027")
        reason = "По личной инициативе"
        draft = service.compose(record, reason, "21.03.2027")
        self.assertIn("предоставление социальных услуг Тестовой Марии Петровне", draft)
        self.assertIn("проживающей по адресу: ул. Тестовая, 1 выполнено частично по 21.03.2027, "
                      "по личной инициативе (ИППСУ № 7 от 02.05.2024).", draft)
        self.assertIn("Ручная форма", service.compose(record, reason, "21.03.2027", dative_name="Ручная форма"))
