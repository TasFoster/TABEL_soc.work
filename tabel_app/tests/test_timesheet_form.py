"""Проверки формы 0504421 на обезличенных данных."""
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import xlrd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app.features.timesheet import service, storage, excel_writer
from app.features.timesheet.calendar_ru import ProductionCalendar


class TimesheetFormTests(unittest.TestCase):
    def generate(self, year=2026, month=11, period=None, count=3, absences=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = pathlib.Path(tmp.name) / 'form.xls'
        dept = {'name': 'Тестовое отделение № 1', 'organization': 'Тестовая организация',
                'responsible_fio': 'Исполнитель Т. Т.', 'responsible_position': 'Заведующий',
                'employees': [{'n': i + 1, 'fio': f'Тестовый сотрудник {i + 1}',
                               'tab_number': '0000-001', 'position': 'Социальный работник'}
                              for i in range(count)]}
        settings = {'timesheet_hr_fio': 'Кадровик Т. Т.', 'timesheet_accountant_fio': 'Бухгалтер Т. Т.'}
        cal = ProductionCalendar({'2026': {'holidays': ['11-04'], 'short_days': ['11-03']}})
        with patch.object(service, 'get_calendar', return_value=cal):
            ctx = service.build_context(dept, year, month, absences or {}, settings, period)
        excel_writer.generate(storage.template_path(), str(out), ctx)
        book = xlrd.open_workbook(str(out), formatting_info=True)
        self.addCleanup(book.release_resources)
        return book, ctx

    def test_november_layout_totals_and_signatures(self):
        book, ctx = self.generate(absences={3: [{'start': 18, 'end': 18, 'code': 'ОТ'},
                                                {'start': 25, 'end': 25, 'code': 'Б'}]})
        s = book.sheet_by_index(0)
        self.assertEqual(s.cell_value(4, 38), '0504421')
        self.assertEqual([int(v) for v in s.row_values(13) if str(v).isdigit()], list(range(1, 38)))
        for col, number in ((21, '20'), (24, '21'), (40, '37')):
            self.assertEqual(s.cell_value(13, col), number)
        self.assertEqual(s.row_values(13)[45:49], ['дн/ч'] * 4)
        self.assertEqual(s.cell_value(5, 13), 'за период с 1 по 30 ноября 2026 г.')
        self.assertEqual(s.cell_value(14, 3), '0000-001')
        self.assertEqual([s.cell_value(r, 21) for r in (14, 15)], [9, 71])
        self.assertEqual([s.cell_value(r, 40) for r in (14, 15)], [20, 159])
        self.assertEqual([s.cell_value(r, 40) for r in (18, 19)], [18, 143])
        self.assertEqual(s.cell_value(14, 8), 7)  # 3 ноября
        self.assertEqual(s.cell_value(15, 8), 'Я')
        self.assertEqual(s.cell_value(14, 9), '')
        self.assertEqual(s.cell_value(15, 9), 'В')
        self.assertEqual(s.cell_value(19, 26), 'О')
        self.assertEqual(s.cell_value(19, 33), 'Б')
        self.assertEqual(s.cell_value(12, 39), '')  # 31 ноября не существует
        self.assertEqual(s.cell_value(21, 11), 'Кадровик Т. Т.')
        self.assertEqual(s.cell_value(24, 11), 'Исполнитель Т. Т.')
        self.assertEqual(s.cell_value(23, 37), 'Бухгалтер Т. Т.')
        for i in range(3):
            self.assertIn((14+2*i, 16+2*i, 1, 3), s.merged_cells)
            self.assertIn((14+2*i, 15+2*i, 40, 45), s.merged_cells)
        self.assertEqual(s.nrows, 27)

    def test_half_months_sum_to_whole(self):
        full, _ = self.generate(count=1)
        first, _ = self.generate(period=(1, 15), count=1)
        second, _ = self.generate(period=(16, 30), count=1)
        a, b, c = [x.sheet_by_index(0) for x in (full, first, second)]
        for r in (14, 15):
            self.assertEqual(a.cell_value(r, 40), b.cell_value(r, 40) + c.cell_value(r, 40))
        self.assertEqual(b.cell_value(15, 24), '')
        self.assertEqual(c.cell_value(15, 6), '')
        self.assertEqual(c.cell_value(14, 21), 0)
        self.assertIn('за период', c.cell_value(12, 40))

    def test_month_lengths_and_employee_counts(self):
        for year, month, ndays, count in ((2027, 2, 28, 1), (2028, 2, 29, 12), (2026, 12, 31, 30)):
            with self.subTest(year=year, month=month):
                book, ctx = self.generate(year, month, count=count)
                s = book.sheet_by_index(0)
                self.assertEqual(s.nrows, 21+2*count)
                for day in range(ndays+1, 32):
                    c = excel_writer.day_column(day)
                    self.assertEqual(s.cell_value(12, c), '')
                    self.assertEqual(s.cell_value(14, c), '')
                    self.assertEqual(s.cell_value(15, c), '')
                self.assertEqual(s.cell_value(14+2*(count-1), 1), f'Тестовый сотрудник {count}')

    def test_empty_department_rejected(self):
        with self.assertRaises(excel_writer.ExcelWriterError):
            self.generate(count=0)

    def test_template_contains_no_employee_or_signature_data(self):
        b = xlrd.open_workbook(storage.template_path())
        self.addCleanup(b.release_resources)
        s = b.sheet_by_index(0)
        self.assertTrue(all(v == '' for r in (14, 15) for v in s.row_values(r)))
        self.assertEqual(s.cell_value(17, 11), '')

    def test_shading_uses_selected_calendar_not_november_template(self):
        book, _ = self.generate(2027, 2, count=1)
        s = book.sheet_by_index(0)
        # 1 февраля — понедельник, 6 февраля — суббота.
        for r in (12, 13, 14, 15):
            for day, expected in ((1, 0), (6, 1), (29, 0)):
                xf = book.xf_list[s.cell_xf_index(r, excel_writer.day_column(day))]
                self.assertEqual(xf.background.fill_pattern, expected)

    def test_new_indicator_columns_and_all_absence_codes(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = pathlib.Path(tmp.name) / 'indicators.xls'
        excel_writer.generate(storage.template_path(), str(out), {'employees': [{
            'n': 1, 'fio': 'Тестовый', 'oklad': 262.2, 'marks': {},
            'worked_days': 0, 'worked_hours': 0,
            'indicators': {'rate': 0.5, 'holiday_days': 1, 'holiday_hours': 4,
                           'night_days': 2, 'night_hours': 6.5},
            'reasons': [{'code': 'Б', 'days': 2}, {'code': 'ОТ', 'days': 3},
                        {'code': 'ОЖ', 'days': 4}]}]})
        b = xlrd.open_workbook(str(out))
        self.addCleanup(b.release_resources)
        s = b.sheet_by_index(0)
        self.assertEqual(s.ncols, 49)
        self.assertEqual(s.cell_value(12, 4), 'Оклад/ставка')
        self.assertEqual([s.cell_value(r, 4) for r in (14, 15)], [262.2, 0.5])
        self.assertEqual([s.cell_value(r, 45) for r in (14, 15)], [1, 4])
        self.assertEqual([s.cell_value(r, 46) for r in (14, 15)], [2, 6.5])
        self.assertEqual([s.cell_value(r, 47) for r in (14, 15)], ['Б', '2'])
        self.assertEqual([s.cell_value(r, 48) for r in (14, 15)], ['О\nР', '3\n4'])

    def test_indicator_validation(self):
        from app.features.timesheet.indicators import parse_indicators
        self.assertEqual(parse_indicators({'rate': '0,5', 'night_hours': '2.5'}, 15),
                         {'rate': 0.5, 'night_hours': 2.5})
        self.assertEqual(parse_indicators({}, 15), {})
        for values in ({'rate': 'nan'}, {'night_hours': '-1'}, {'holiday_days': '1.5'},
                       {'holiday_days': '16'}, {'night_hours': '361'}):
            with self.assertRaises(ValueError):
                parse_indicators(values, 15)


    def test_feedback_dates_and_correction(self):
        book, ctx = self.generate(count=1)
        sheet = book.sheet_by_index(0)
        self.assertEqual(sheet.cell_value(5, 38), '')
        self.assertEqual(sheet.cell_value(9, 38), '')
        self.assertEqual(sheet.cell_value(8, 38), 0)
        dept = {'employees': [], 'name': 'Тест'}
        with patch.object(service, 'get_calendar', return_value=ProductionCalendar({})):
            for number in (0, 1, 2, 10):
                context = service.build_context(dept, 2026, 11, {}, {'workday_hours': 8}, correction_number=number)
                self.assertEqual(context['correction_number'], number)
                self.assertEqual(context['timesheet_hr_fio'], 'Н.В. Кечина')
                self.assertEqual(context['timesheet_hr_position'], 'Начальник ОК')
            for invalid in (-1, 1.5, '2', True):
                with self.assertRaises(ValueError):
                    service.build_context(dept, 2026, 11, {}, correction_number=invalid)
        ctx['correction_number'] = 2
        with tempfile.TemporaryDirectory() as directory:
            out = pathlib.Path(directory) / 'correction.xls'
            excel_writer.generate(storage.template_path(), str(out), ctx)
            b = xlrd.open_workbook(str(out))
            self.assertEqual(b.sheet_by_index(0).cell_value(8, 38), 2)
            b.release_resources()

    def test_layout_font_and_whole_employee_page_breaks(self):
        book, ctx = self.generate(count=30)
        sheet = book.sheet_by_index(0)
        for row, col in ((2, 12), (3, 12), (14, 1), (15, 6), (75, 11)):
            font = book.font_list[book.xf_list[sheet.cell_xf_index(row, col)].font_index]
            self.assertEqual(font.height, 160 if row < 14 else 240 if row < 74 else 200)
            self.assertTrue(font.bold)
        template = xlrd.open_workbook(storage.template_path(), formatting_info=True)
        original = template.sheet_by_index(0)
        for row, col in ((11, 0), (12, 6), (13, 5)):
            a = book.font_list[book.xf_list[sheet.cell_xf_index(row, col)].font_index]
            b = template.font_list[template.xf_list[original.cell_xf_index(row, col)].font_index]
            self.assertEqual((a.height, a.bold), (160, b.bold))
        template.release_resources()
        for col in (1, 3, 5):
            self.assertEqual(bool(book.xf_list[sheet.cell_xf_index(14, col)].alignment.text_wrapped), col != 3)
        self.assertTrue(sheet.horizontal_page_breaks)
        for row, first, last in sheet.horizontal_page_breaks:
            self.assertEqual((row-14) % 2, 0)
        ctx['employees'][0]['position'] = 'соц.работник'
        ctx['correction_number'] = 1
        with tempfile.TemporaryDirectory() as directory:
            out = pathlib.Path(directory) / 'layout.xls'
            excel_writer.generate(storage.template_path(), str(out), ctx)
            b = xlrd.open_workbook(str(out))
            self.assertEqual(b.sheet_by_index(0).cell_value(14, 5), 'социальный работник')
            self.assertEqual(b.sheet_by_index(0).cell_value(8, 5), 'корректирующий')
            b.release_resources()

    def test_scaled_pagination_uses_page_without_changing_rows(self):
        small, _ = self.generate(count=4)
        self.assertEqual(small.sheet_by_index(0).horizontal_page_breaks, [])
        large, _ = self.generate(count=24)
        sheet = large.sheet_by_index(0)
        breaks = sheet.horizontal_page_breaks
        self.assertGreaterEqual(len(breaks), 2)
        self.assertEqual(sheet.rowinfo_map[14].height, 720)
        # Исправление не уплотняет сами строки и не уменьшает их шрифт.
        self.assertEqual(sheet.rowinfo_map[14].height, small.sheet_by_index(0).rowinfo_map[14].height)
        self.assertEqual(sheet.colinfo_map[3].width, small.sheet_by_index(0).colinfo_map[3].width)
        for row, first, last in breaks:
            self.assertEqual((row - 14) % 2, 0)
        # Большое число неявок повышает строки и учитывается при разбиении.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        _, ctx = self.generate(count=24)
        for employee in ctx['employees']:
            employee['reasons'] = [{'code': f'К{i}', 'days': 1} for i in range(8)]
        out = pathlib.Path(tmp.name) / 'tall.xls'
        excel_writer.generate(storage.template_path(), str(out), ctx)
        tall = xlrd.open_workbook(str(out), formatting_info=True)
        self.addCleanup(tall.release_resources)
        self.assertLess(tall.sheet_by_index(0).horizontal_page_breaks[0][0], breaks[0][0])
