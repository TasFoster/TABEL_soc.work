import unittest
from app.features.leave_memo import movement


class MovementTests(unittest.TestCase):
    def test_two_pages(self):
        a = ["Первый Иван Иванович","01.02.1960","Адрес","01.02.2025","123","200 № 1",
             "городской сектор","Тестова Анна Ивановна","0,1","01.02.2026"]
        b = ["Второй Петр Иванович", *a[1:]]
        for reason in movement.REASONS:
            doc = movement.create("2","",a,b,reason)
            self.assertEqual(doc.tables[1].cell(1,1).text,a[0])
            self.assertEqual(doc.tables[3].cell(1,1).text,b[0])
            self.assertEqual(doc.tables[3].cell(1,6).text,reason)
            self.assertEqual(len(doc._element.xpath('//w:br[@w:type="page"]')),1)
        self.assertIn(a[0],movement.filename(a[0]))
        with self.assertRaises(ValueError):
            movement.create("2","",a,b,"")
