"""Подготовка отдельного листа ГОС для сдачи в ГАУ."""

import colorsys
import os
import re
from bisect import bisect_left
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from odf.opendocument import load
from odf.style import Style, TableCellProperties
from odf.table import Table, TableColumn
from openpyxl.utils.cell import column_index_from_string, get_column_letter

from ..reestr import ods_build as ob
from .ods_editor import MONTHS_PREP, ReestrOplataError, _num, _update_letter

_LETTER = re.compile(r"Предоставляем\s+денежные\s+средства", re.I)
_COORD = re.compile(r"(?P<prefix>.*?\.)(?P<abscol>\$?)(?P<col>[A-Z]+)(?P<absrow>\$?)(?P<row>[1-9]\d*)\Z")


@dataclass
class PaymentSheet:
    table: object
    letter: object
    number_col: int
    payable_col: int
    amount: Decimal
    trim: bool

    @property
    def name(self):
        return self.table.getAttribute("name")


def _row_cells(row):
    return [cell for cell in row.childNodes
            if getattr(cell, "qname", None) in {(ob.TABLENS, "table-cell"),
                                                 (ob.TABLENS, "covered-table-cell")}]


def _cells(row, last):
    cells = {}
    col = 0
    for cell in _row_cells(row):
        end = col + ob._col_rep(cell)
        for index in range(col, min(end, last + 1)):
            cells[index] = cell
        if end > last:
            break
        col = end
    return cells


def payment_sheets(doc):
    """Найти листы ГОС по их шапке и итоговому столбцу независимо от номера отделения."""
    results = []
    for table in doc.spreadsheet.getElementsByType(Table):
        if not table.getAttribute("name").strip("_ ").casefold().startswith("гос"):
            continue
        letter = header = total_row = None
        for _, row, _ in ob.logical_rows(table):
            cells = _cells(row, 8)
            texts = {col: " ".join(ob.cell_text(cell).casefold().split())
                     for col, cell in cells.items()}
            for col, text in texts.items():
                if _LETTER.match(text):
                    letter = cells[col]
                if text == "№":
                    payable = next((i for i, s in texts.items() if "сумма к оплате" in s), None)
                    if payable is not None:
                        header = col, payable
            if header is None:
                continue
            num, pay = header
            if any(texts.get(i, "").startswith(("всего", "итого")) for i in (num, num + 1)):
                if isinstance(_num(cells.get(pay)), (int, float)):
                    total_row = row
        if letter is None or header is None or total_row is None:
            continue
        number_col, payable_col = header
        total_cells = _cells(total_row, payable_col + 3)
        amount = Decimal(str(_num(total_cells[payable_col])))
        trim = all(isinstance(_num(total_cells.get(col)), (int, float))
                   for col in (payable_col + 2, payable_col + 3))
        results.append(PaymentSheet(table, letter, number_col, payable_col, amount, trim))
    return results


def _green_styles(doc):
    backgrounds = {}
    parents = {}
    for style in doc.getElementsByType(Style):
        name = style.getAttribute("name")
        props = style.getElementsByType(TableCellProperties)
        if props and props[0].getAttribute("backgroundcolor") is not None:
            backgrounds[name] = props[0].getAttribute("backgroundcolor")
        parents[name] = style.getAttribute("parentstylename")
    green = set()
    for name in parents:
        current = name
        seen = set()
        while current and current not in backgrounds and current not in seen:
            seen.add(current)
            current = parents.get(current)
        color = backgrounds.get(current) or ""
        if re.fullmatch(r"#[\da-fA-F]{6}", color):
            rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            hue, saturation, _ = colorsys.rgb_to_hsv(*rgb)
            if 0.20 <= hue <= 0.46 and saturation >= 0.15:
                green.add(name)
    return green


def _remove_pair(nodes, first):
    """Убрать два логических столбца, сохраняя повторы и ширину объединений."""
    offset = 0
    for node in nodes:
        count = ob._col_rep(node)
        end = offset + count
        removed = max(0, min(end, first + 2) - max(offset, first))
        if removed == count:
            node.parentNode.removeChild(node)
        else:
            if removed:
                ob._del_attr(node, ob.TABLENS, "number-columns-repeated")
                if count - removed > 1:
                    node.setAttribute("numbercolumnsrepeated", str(count - removed))
            span = int(ob._ga(node, "numbercolumnsspanned") or 1)
            if offset < first < offset + span:
                span -= min(2, offset + span - first)
                if span == 1:
                    ob._del_attr(node, ob.TABLENS, "number-columns-spanned")
                else:
                    node.setAttribute("numbercolumnsspanned", str(span))
        offset = end


def _shift_formula(formula, rows, sheet_name, removed_columns, removed_values):
    """Сдвинуть ссылки на строки после удаления, сжимая диапазоны SUM."""
    def reference(match):
        parts = match[1].split(":")
        parsed = [_COORD.fullmatch(part) for part in parts]
        if any(item is None for item in parsed):
            return match[0]
        original = [int(item["row"]) for item in parsed]
        shifted = original[:]
        if len(original) == 2 and all(row in rows for row in range(original[0], original[1] + 1)):
            return "0"
        columns = []
        sheet = sheet_name
        for index, item in enumerate(parsed):
            prefix = item["prefix"]
            if prefix != ".":
                sheet = prefix[:-1].removeprefix("$").strip("'").replace("''", "'")
            if sheet != sheet_name:
                raise ReestrOplataError("В формулах листа ГОС есть ссылки на другой лист. "
                                        "Сохранение отдельного листа недоступно.")
            col = column_index_from_string(item["col"])
            if col in removed_columns:
                raise ReestrOplataError("Оплата зависит от удаляемых столбцов. Проверьте формулы.")
            columns.append(get_column_letter(col - sum(deleted < col for deleted in removed_columns)))
            while shifted[index] in rows:
                if len(parsed) == 1:
                    if (original[index], item["col"]) in removed_values:
                        return "0"
                    raise ReestrOplataError("В расчёте есть ссылка на удаляемую строку.")
                shifted[index] += 1 if index == 0 else -1
            shifted[index] -= bisect_left(rows, shifted[index])
        if len(shifted) == 2 and shifted[0] > shifted[1]:
            return "0"
        return "[" + ":".join(f"{item['prefix']}{item['abscol']}{col}{item['absrow']}{row}"
                              for item, col, row in zip(parsed, columns, shifted)) + "]"

    pieces = re.split(r'("(?:[^"]|"")*")', formula)
    for index in range(0, len(pieces), 2):
        pieces[index] = re.sub(r"\[([^\]]+)\]", reference, pieces[index])
    return "".join(pieces)


def _remove_internal_data(doc, payment, trim):
    green = _green_styles(doc)
    first = payment.payable_col + 2
    removed = []
    removed_values = set()
    for start, row, repeat in ob.logical_rows(payment.table):
        cells = _cells(row, payment.payable_col)
        number = cells.get(payment.number_col)
        if number is None or ob.cell_text(number).strip().casefold().rstrip(".") != "д":
            continue
        if not any(ob._ga(cell, "stylename") in green for cell in cells.values()):
            continue
        if any(isinstance(value, (int, float)) and value != 0
               for value in (_num(cells.get(col)) for col in (payment.payable_col - 1, payment.payable_col))):
            raise ReestrOplataError("В зелёной строке «Д» есть сумма ГОС. Проверьте исходный реестр.")
        removed.extend(range(start + 1, start + repeat + 1))
        for i in range(start + 1, start + repeat + 1):
            for col in (payment.payable_col - 1, payment.payable_col):
                removed_values.add((i, get_column_letter(col + 1)))
        row.parentNode.removeChild(row)
    if trim:
        _remove_pair(payment.table.getElementsByType(TableColumn), first)
    removed_columns = {first + 1, first + 2} if trim else set()
    for _, row, _ in ob.logical_rows(payment.table):
        cells = _row_cells(row)
        if trim:
            _remove_pair(cells, first)
        for cell in row.childNodes:
            formula = ob._ga(cell, "formula")
            if formula:
                cell.setAttribute("formula", _shift_formula(
                    formula, removed, payment.name, removed_columns, removed_values))


def export_payment(source, destination, sheet, month, year, amount=None, clean=True):
    """Сохранить один лист для ГАУ в новый ODS, не изменяя исходный документ."""
    if Path(source).resolve() == Path(destination).resolve():
        raise ReestrOplataError("Укажите другое имя для копии реестра.")
    doc = load(source)
    payment = next((item for item in payment_sheets(doc) if item.name == sheet), None)
    if payment is None:
        raise ReestrOplataError("Выбранный лист ГОС не найден или не содержит шапку и итог к оплате.")
    total = payment.amount if amount is None else Decimal(str(amount))
    if not total.is_finite() or total < 0:
        raise ReestrOplataError("Введите неотрицательную сумму к оплате.")
    if not 1 <= month <= 12:
        raise ReestrOplataError("Укажите месяц с 1 по 12.")
    _update_letter(payment.letter, total, MONTHS_PREP[month], str(year))
    if clean:
        _remove_internal_data(doc, payment, payment.trim)
    else:
        for _, row, _ in ob.logical_rows(payment.table):
            for cell in row.childNodes:
                formula = ob._ga(cell, "formula")
                if formula:
                    _shift_formula(formula, [], payment.name, set(), set())
    for table in list(doc.spreadsheet.getElementsByType(Table)):
        if table is not payment.table:
            table.parentNode.removeChild(table)
    destination = Path(destination).resolve()
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / "payment.ods"
        doc.save(str(staged))
        os.replace(staged, destination)
    return str(destination)
