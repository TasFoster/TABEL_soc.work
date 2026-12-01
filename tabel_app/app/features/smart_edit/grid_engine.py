"""Операции сетки с адресацией строк и столбцов от нуля."""

import csv
import io
import re
import shutil
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

from openpyxl.formula import Tokenizer
from openpyxl.utils.cell import column_index_from_string, get_column_letter, range_boundaries

from . import legacy_excel
from . import sheets as xmlfiles
from .sheets import _CELL, _COLS, _COVERED, _O, _ROW, _ROWS, _T, _X, xml

_MAX_ROWS, _MAX_COLS = 1_048_576, 16_384
_STYLE = "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}"
_FO = "{urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0}"
_NUMBER_STYLE = "{urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0}"
_COLUMN = _T + "table-column"
_CELL_REFERENCE = re.compile(r"(\$?[A-Za-z]{1,3})(\$?[1-9][0-9]{0,6})?")
_POSITION = re.compile(r"\$?[1-9][0-9]{0,6}")
_ODS_REFERENCE = re.compile(r'\[(.*?)\]')


def _integer(action, name, lower, upper):
    value = action[name]
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"Некорректный индекс или размер: {name}.")
    return value


def _input(value, value_type):
    if value is None or value == "":
        return "blank", ""
    if value_type == "text":
        return "text", str(value)
    if isinstance(value, bool):
        return "bool", "true" if value else "false"
    if isinstance(value, (datetime, date)):
        return "date", value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        if not isfinite(value):
            raise ValueError("Некорректное числовое значение.")
        return "number", str(value)
    if not isinstance(value, str):
        raise ValueError("Некорректное значение ячейки.")
    if value.startswith("=") and len(value) > 1:
        return "formula", value
    if value.upper() in {"TRUE", "FALSE"}:
        return "bool", value.lower()
    if xmlfiles._NUMBER.fullmatch(value) and not re.match(r"^[+-]?0\d", value):
        number = Decimal(value)
        if isfinite(number):
            return "number", value
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return "date", date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return "text", value


def _check_format(style):
    keys = {"bold", "italic", "underline", "color", "fill", "align", "number_format", "wrap", "font_size"}
    if not isinstance(style, dict) or set(style) - keys:
        raise ValueError("Некорректный формат ячеек.")
    for key in ("bold", "italic", "underline", "wrap"):
        if key in style and type(style[key]) is not bool:
            raise ValueError(f"Некорректное свойство оформления: {key}.")
    if "align" in style and style["align"] not in {"left", "center", "right", "general"}:
        raise ValueError("Некорректное выравнивание.")
    for key in ("fill", "color"):
        if key in style and not re.fullmatch(r"#?[0-9a-fA-F]{6}", style[key]):
            raise ValueError("Укажите цвет в формате #RRGGBB.")
    if "font_size" in style and not 1 <= float(style["font_size"]) <= 409:
        raise ValueError("Некорректный размер шрифта.")
    if "number_format" in style and not isinstance(style["number_format"], str):
        raise ValueError("Некорректный числовой формат.")


class Grid:
    def __init__(self, backend, limits=(_MAX_ROWS, _MAX_COLS)):
        self.backend = backend
        self.limits = limits
        self.sheet_names = list(backend.sheets)

    def dimensions(self, sheet):
        return self.backend.dimensions(sheet)

    def cell(self, sheet, row, col):
        return self.backend.cell(sheet, row + 1, col + 1)

    def width(self, sheet, col):
        return self.backend.width(sheet, col + 1)

    def apply(self, actions):
        max_rows, max_cols = self.limits
        for action in actions:
            name = action.get("sheet", self.sheet_names[0] if self.sheet_names else "")
            if name not in self.backend.sheets:
                raise ValueError(f"Лист не найден: {name}")
            kind = action["type"]
            if kind == "set_cell":
                row = _integer(action, "row", 0, max_rows - 1)
                col = _integer(action, "col", 0, max_cols - 1)
                if "before" in action:
                    actual = self.cell(name, row, col)["value"]
                    if str(actual) not in {str(action["before"]), str(action["value"])}:
                        raise ValueError(f"Изменилось исходное значение ячейки {xmlfiles._addr(row + 1, col + 1)}.")
                self.backend.set_cell(name, row + 1, col + 1, action["value"], action.get("value_type"))
            elif kind == "format_range":
                row = _integer(action, "row", 0, max_rows - 1)
                col = _integer(action, "col", 0, max_cols - 1)
                end_row = _integer(action, "end_row", row, max_rows - 1)
                end_col = _integer(action, "end_col", col, max_cols - 1)
                if (end_row - row + 1) * (end_col - col + 1) > xmlfiles._MAX_CELLS:
                    raise ValueError("Слишком большой диапазон ячеек.")
                style = action["format"]
                _check_format(style)
                self.backend.format_range(name, row + 1, col + 1, end_row + 1, end_col + 1, style)
            elif kind in {"insert_rows", "insert_cols"}:
                axis = "row" if kind == "insert_rows" else "col"
                limit = max_rows if axis == "row" else max_cols
                first = _integer(action, axis, 0, limit - 1) + 1
                count = _integer({"count": action.get("count", 1)}, "count", 1, limit - first + 1)
                extent = self.dimensions(name)[axis == "col"]
                if extent >= first and extent + count > limit:
                    raise ValueError("Вставка выходит за пределы листа.")
                self.backend.insert(name, axis, first, count)
            elif kind == "set_col_width":
                col = _integer(action, "col", 0, max_cols - 1)
                width = float(action["width"])
                if not 0 < width <= 255:
                    raise ValueError("Некорректная ширина столбца.")
                self.backend.set_width(name, col + 1, width)
            else:
                raise ValueError(f"Действие с таблицей не поддерживается: {kind}")


def open_grid(path):
    path = Path(path)
    if path.suffix.lower() == ".xls":
        with legacy_excel.open_as_xlsx(path) as converted, ZipFile(converted) as package:
            return Grid(_XLSX(package), legacy_excel.LIMITS)
    if path.suffix.lower() == ".csv":
        return Grid(_CSV(path))
    if path.suffix.lower() not in {".xlsx", ".ods"}:
        raise ValueError(f"Формат таблицы не поддерживается: {path.suffix.lower()}")
    with ZipFile(path) as package:
        return Grid(_package_grid(path.suffix.lower(), package))


def _package_grid(kind, package):
    if kind == ".xlsx":
        return _XLSX(package)
    if kind == ".ods":
        return _ODS(package)
    raise ValueError(f"Формат таблицы не поддерживается: {kind}")


def write_file(source, destination, actions):
    """Применяет упорядоченные операции к отдельной копии таблицы."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve() or (destination.exists() and destination.samefile(source)):
        raise ValueError("Выберите отдельный файл для сохранения результата.")
    kind = source.suffix.lower()
    if kind not in {".csv", ".xls", ".xlsx", ".ods"}:
        raise ValueError(f"Формат таблицы не поддерживается: {kind}")
    if not actions:
        destination.write_bytes(source.read_bytes())
    elif kind == ".xls":
        with legacy_excel.open_as_xlsx(source) as converted:
            work = converted.parent
            edited = work / "result.xlsx"
            _write_package(converted, edited, ".xlsx", actions, legacy_excel.LIMITS, clear_cached_results=True)
            result = legacy_excel.convert(edited, work / "export", ".xls")
            shutil.copyfile(result, destination)
    elif kind == ".csv":
        grid = open_grid(source)
        grid.apply(actions)
        grid.backend.save(destination)
    else:
        _write_package(source, destination, kind, actions)


def _write_package(source, destination, kind, actions, limits=(_MAX_ROWS, _MAX_COLS),
                   *, clear_cached_results=False):
    with ZipFile(source) as package:
        if any("signature" in part.lower() for part in package.namelist()):
            raise ValueError("Подписанные таблицы нельзя редактировать.")
        grid = Grid(_package_grid(kind, package), limits)
        grid.apply(actions)
        if clear_cached_results:
            grid.backend.clear_cached_results()
        xmlfiles._copy_package(package, destination, grid.backend.changes())


class _CSV:
    def __init__(self, path):
        rows, raw, self.marker, self.encoding, self.dialect = xmlfiles._read_csv(path)
        self.records = list(zip(rows, raw))
        self.newline = next((match[0] for record in raw if (match := xmlfiles._RECORD_END.search(record))), "\n")
        self.final = not raw or bool(xmlfiles._RECORD_END.search(raw[-1]))
        self.sheets = {"": self.records}

    def dimensions(self, name):
        return len(self.records), max((len(row) for row, _ in self.records), default=0)

    def cell(self, name, row, col):
        if row <= len(self.records) and col <= len(self.records[row - 1][0]):
            return {"value": self.records[row - 1][0][col - 1]}
        return {"value": ""}

    def width(self, name, col):
        return None

    def set_cell(self, name, row, col, value, value_type):
        self.records.extend(([], None) for _ in range(row - len(self.records)))
        values, raw = self.records[row - 1]
        values.extend([""] * (col - len(values)))
        values[col - 1] = "" if value is None else str(value)
        self.records[row - 1] = values, _ending(raw)

    def format_range(self, name, row, col, end_row, end_col, style):
        raise ValueError("Формат CSV не сохраняет оформление ячеек.")

    def set_width(self, name, col, width):
        raise ValueError("Формат CSV не сохраняет ширину столбцов.")

    def insert(self, name, axis, first, count):
        if axis == "row":
            self.records.extend(([], None) for _ in range(first - 1 - len(self.records)))
            self.records[first - 1:first - 1] = [([], None) for _ in range(count)]
        else:
            for index, (values, raw) in enumerate(self.records):
                values.extend([""] * (first - 1 - len(values)))
                values[first - 1:first - 1] = [""] * count
                self.records[index] = values, _ending(raw)

    def save(self, path):
        stream = io.StringIO(newline="")
        quoting = csv.QUOTE_ALL if self.dialect.skipinitialspace else csv.QUOTE_MINIMAL
        writer = csv.writer(stream, self.dialect, lineterminator="\r\n", doublequote=True, quoting=quoting)
        fragments = []
        for index, (row, raw) in enumerate(self.records):
            last = index == len(self.records) - 1
            if isinstance(raw, str):
                fragments.append(raw if _ending(raw) or (last and not self.final) else raw + self.newline)
                continue
            writer.writerow(row if row or not (last and not self.final) else [""])
            record = stream.getvalue().removesuffix("\r\n")
            ending = raw[0] if raw else self.newline
            fragments.append(record + ("" if last and not self.final else ending))
            stream.seek(0)
            stream.truncate()
        path.write_bytes(self.marker + "".join(fragments).encode(self.encoding))


def _ending(record):
    if isinstance(record, str):
        match = xmlfiles._RECORD_END.search(record)
        return (match[0],) if match else None
    return record


def _indent_reference(value, axis, first, count):
    parts = value.split(":")
    if len(parts) > 2 or (len(parts) == 1 and not re.fullmatch(r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}", value)):
        return value
    references = []
    for part in parts:
        cell = _CELL_REFERENCE.fullmatch(part)
        if cell:
            col, row = cell.groups()
            index = column_index_from_string(col.lstrip("$"))
            if index > _MAX_COLS or (row and int(row.lstrip("$")) > _MAX_ROWS):
                return value
            if axis == "col" and index >= first:
                col = ("$" if col.startswith("$") else "") + get_column_letter(index + count)
            elif axis == "row" and row and int(row.lstrip("$")) >= first:
                row = ("$" if row.startswith("$") else "") + str(int(row.lstrip("$")) + count)
            references.append(col + (row or ""))
        elif _POSITION.fullmatch(part):
            position = int(part.lstrip("$"))
            number = position + count if axis == "row" and position >= first else position
            references.append(("$" if part.startswith("$") else "") + str(number))
        else:
            return value
    return ":".join(references)


def _shift_excel_formula(value, current_sheet, target, axis, first, count):
    tokens = Tokenizer("=" + value).items
    for token in tokens:
        if token.type != "OPERAND" or token.subtype != "RANGE":
            continue
        sheet, sep, coordinate = token.value.rpartition("!")
        actual_sheet = sheet.strip("'").replace("''", "'") if sep else current_sheet
        if actual_sheet.casefold() == target.casefold():
            shifted = _indent_reference(coordinate, axis, first, count)
            token.value = sheet + sep + shifted
    return "".join(token.value for token in tokens)


class _XLSX:
    def __init__(self, package):
        self.parts, self.strings = xmlfiles._xlsx_sheets(package)
        self.sheets = {name: xmlfiles._tree(package, part) for name, part in self.parts.items()}
        self.workbook = xmlfiles._tree(package, "xl/workbook.xml")
        self.style_path = next(
            (rel.get("Target").lstrip("/") if rel.get("Target").startswith("/") else
             xmlfiles.posixpath.normpath("xl/" + rel.get("Target"))
             for rel in xmlfiles._tree(package, "xl/_rels/workbook.xml.rels")
             if rel.get("Type", "").endswith("/styles")), None)
        self.styles = xmlfiles._tree(package, self.style_path) if self.style_path else None
        self.index = {}
        self.changed = set()
        self.styles_changed = False
        self.workbook_changed = False
        self.format_cache = {}
        for name in self.sheets:
            self._index(name)

    def _index(self, name):
        data = self.sheets[name].find(_X + "sheetData")
        self.index[name] = xmlfiles._xlsx_row_cells(data)

    def changes(self):
        updated = {self.parts[name]: self.sheets[name] for name in self.changed}
        if self.styles_changed:
            updated[self.style_path] = self.styles
        if self.workbook_changed:
            updated["xl/workbook.xml"] = self.workbook
        return updated

    def clear_cached_results(self):
        # LibreOffice imports cached values during headless XLS conversion even
        # when XLSX requests full calculation on load.
        for name, sheet in self.sheets.items():
            for formula in sheet.iter(_X + "f"):
                parent = formula.getparent()
                cached = parent.find(_X + "v")
                if cached is not None:
                    parent.remove(cached)
                    self.changed.add(name)

    def dimensions(self, name):
        rows, cells = self.index[name]
        cols = self.sheets[name].findall(f"{_X}cols/{_X}col")
        return max(rows, default=0), max(max((col for _, col in cells), default=0),
                                         max((int(col.get("max")) for col in cols), default=0))

    def cell(self, name, row, col):
        cell = self.index[name][1].get((row, col))
        if cell is None:
            return {"value": ""}
        formula = cell.find(_X + "f")
        value = ("=" + formula.text if formula.text else "=") if formula is not None else xmlfiles._xlsx_value(cell, self.strings)
        if formula is None and cell.get("t") == "b":
            value = "TRUE" if value == "1" else "FALSE"
        result = {"value": value if value is not None else ""}
        if self.styles is not None:
            xf = self.styles.find(_X + "cellXfs")[int(cell.get("s", "0"))]
            font = self.styles.find(_X + "fonts")[int(xf.get("fontId", "0"))]
            for label, tag in (("bold", "b"), ("italic", "i"), ("underline", "u")):
                item = font.find(_X + tag)
                result[label] = item is not None and item.get("val") not in {"0", "false", "none"}
            alignment = xf.find(_X + "alignment")
            if alignment is not None:
                result["align"] = alignment.get("horizontal", "general")
                result["wrap"] = alignment.get("wrapText") in {"1", "true"}
        return result

    def _cell_for_edit(self, name, row_no, col, *, formatting=False):
        root = self.sheets[name]
        rows, cells = self.index[name]
        address = xmlfiles._addr(row_no, col)
        for merge in root.iterfind(f"{_X}mergeCells/{_X}mergeCell"):
            left, top, right, bottom = range_boundaries(merge.get("ref"))
            if left <= col <= right and top <= row_no <= bottom and (row_no, col) != (top, left):
                if formatting:
                    return None
                raise ValueError(f"Ячейка {address} входит в объединённый диапазон.")
        for formula in root.iter(_X + "f"):
            ref = formula.get("ref")
            if ref and not formatting:
                left, top, right, bottom = range_boundaries(ref)
                if left <= col <= right and top <= row_no <= bottom:
                    raise ValueError(f"Ячейка {address} входит в формулу диапазона.")
        self.changed.add(name)
        if (row_no, col) in cells:
            return cells[row_no, col]
        data = root.find(_X + "sheetData")
        if row_no not in rows:
            xmlfiles._insert_sorted(data, xml.Element(_X + "row", r=str(row_no)), rows, row_no)
        row = rows[row_no]
        cell = xml.Element(_X + "c", r=address)
        columns = {int(xmlfiles._position(item.get("r"))[1]): item for item in row.findall(_X + "c")}
        xmlfiles._insert_sorted(row, cell, columns, col)
        row.attrib.pop("spans", None)
        cells[row_no, col] = cell
        self._dimension(name)
        return cell

    def _dimension(self, name):
        dim = self.sheets[name].find(_X + "dimension")
        positions = self.index[name][1]
        if dim is not None and positions:
            rows, cols = zip(*positions)
            first = xmlfiles._addr(min(rows), min(cols))
            last = xmlfiles._addr(max(rows), max(cols))
            dim.set("ref", first if first == last else first + ":" + last)

    def set_cell(self, name, row, col, value, value_type):
        kind, text = _input(value, value_type)
        cell = self._cell_for_edit(name, row, col)
        for child in list(cell):
            if child.tag in {_X + "f", _X + "v", _X + "is"}:
                cell.remove(child)
        cell.attrib.pop("t", None)
        if kind == "text":
            cell.set("t", "inlineStr")
            child = xml.Element(_X + "is")
            word = xml.SubElement(child, _X + "t", {xmlfiles._SPACE: "preserve"})
            word.text = text
            cell.insert(0, child)
        elif kind == "formula":
            cell.insert(0, xml.Element(_X + "f"))
            cell[0].text = text[1:]
        elif kind != "blank":
            cell.set("t", {"date": "d", "bool": "b", "number": "n"}[kind])
            child = xml.Element(_X + "v")
            child.text = ("1" if text == "true" else "0") if kind == "bool" else text
            cell.insert(0, child)
        self._recalculate()

    def _recalculate(self):
        calc = self.workbook.find(_X + "calcPr")
        if calc is None:
            calc = xml.Element(_X + "calcPr", calcId="0")
            following = {_X + tag for tag in ("oleSize", "customWorkbookViews", "pivotCaches", "smartTagPr",
                                               "smartTagTypes", "webPublishing", "fileRecoveryPr",
                                               "webPublishObjects", "extLst")}
            node = next((child for child in self.workbook if child.tag in following), None)
            if node is None:
                self.workbook.append(calc)
            else:
                node.addprevious(calc)
        calc.set("fullCalcOnLoad", "1")
        self.workbook_changed = True

    def format_range(self, name, row, col, end_row, end_col, style):
        if self.styles is None:
            raise ValueError("В книге отсутствует таблица стилей XLSX.")
        for r in range(row, end_row + 1):
            for c in range(col, end_col + 1):
                cell = self._cell_for_edit(name, r, c, formatting=True)
                if cell is None:
                    continue
                old = int(cell.get("s", "0"))
                key = old, tuple(sorted(style.items()))
                if key not in self.format_cache:
                    self.format_cache[key] = self._make_style(old, style)
                cell.set("s", str(self.format_cache[key]))

    def _make_style(self, old, style):
        xfs = self.styles.find(_X + "cellXfs")
        xf = deepcopy(xfs[old])
        if set(style) & {"bold", "italic", "underline", "color", "font_size"}:
            fonts = self.styles.find(_X + "fonts")
            font = deepcopy(fonts[int(xf.get("fontId", "0"))])
            for key, tag in (("bold", "b"), ("italic", "i"), ("underline", "u"), ("color", "color"), ("font_size", "sz")):
                if key not in style:
                    continue
                child = font.find(_X + tag)
                if child is not None:
                    font.remove(child)
                if key in {"color", "font_size"}:
                    attrs = {"rgb": "FF" + style[key].lstrip("#").upper()} if key == "color" else {"val": str(style[key])}
                    xml.SubElement(font, _X + tag, attrs)
                elif style[key]:
                    xml.SubElement(font, _X + tag)
            xf.set("fontId", str(_append_style(fonts, font)))
            xf.set("applyFont", "1")
        if "fill" in style:
            fills = self.styles.find(_X + "fills")
            fill = xml.Element(_X + "fill")
            pattern = xml.SubElement(fill, _X + "patternFill", patternType="solid")
            xml.SubElement(pattern, _X + "fgColor", rgb="FF" + style["fill"].lstrip("#").upper())
            xml.SubElement(pattern, _X + "bgColor", indexed="64")
            xf.set("fillId", str(_append_style(fills, fill)))
            xf.set("applyFill", "1")
        if set(style) & {"align", "wrap"}:
            alignment = xf.find(_X + "alignment")
            if alignment is None:
                alignment = xml.Element(_X + "alignment")
                xf.insert(0, alignment)
            if "align" in style:
                alignment.set("horizontal", style["align"])
            if "wrap" in style:
                alignment.set("wrapText", "1" if style["wrap"] else "0")
            xf.set("applyAlignment", "1")
        if "number_format" in style:
            formats = self.styles.find(_X + "numFmts")
            if formats is None:
                formats = xml.Element(_X + "numFmts")
                self.styles.insert(0, formats)
            codes = {item.get("formatCode"): int(item.get("numFmtId")) for item in formats}
            code = style["number_format"]
            if code not in codes:
                codes[code] = max(codes.values(), default=163) + 1
                _append_style(formats, xml.Element(_X + "numFmt", numFmtId=str(codes[code]), formatCode=code))
            xf.set("numFmtId", str(codes[code]))
            xf.set("applyNumberFormat", "1")
        self.styles_changed = True
        return _append_style(xfs, xf)

    def width(self, name, col):
        root = self.sheets[name]
        for item in root.findall(f"{_X}cols/{_X}col"):
            if int(item.get("min")) <= col <= int(item.get("max")):
                return float(item.get("width", "13"))
        defaults = root.find(_X + "sheetFormatPr")
        return float(defaults.get("defaultColWidth", "13")) if defaults is not None else None

    def set_width(self, name, col, width):
        root = self.sheets[name]
        cols = root.find(_X + "cols")
        if cols is None:
            cols = xml.Element(_X + "cols")
            root.find(_X + "sheetData").addprevious(cols)
        for item in cols:
            lo, hi = int(item.get("min")), int(item.get("max"))
            if col < lo:
                target = xml.Element(_X + "col", min=str(col), max=str(col))
                item.addprevious(target)
                break
            if col <= hi:
                for start, end, insert in ((lo, col - 1, item.addprevious), (col + 1, hi, item.addnext)):
                    if start <= end:
                        sibling = deepcopy(item)
                        sibling.set("min", str(start))
                        sibling.set("max", str(end))
                        insert(sibling)
                target = item
                target.set("min", str(col))
                target.set("max", str(col))
                break
        else:
            target = xml.SubElement(cols, _X + "col", min=str(col), max=str(col))
        target.set("width", str(width))
        target.set("customWidth", "1")
        self.changed.add(name)

    def insert(self, name, axis, first, count):
        root = self.sheets[name]
        if root.find(_X + "tableParts") is not None or root.find(_X + "drawing") is not None:
            raise ValueError("Вставка строк и столбцов недоступна на листе с таблицей Excel или рисунком.")
        if any(node.get("t") in {"shared", "array", "dataTable"} for node in root.iter(_X + "f")):
            raise ValueError("Вставка недоступна на листе с групповыми формулами Excel.")
        def shift(ref):
            return _indent_reference(ref, axis, first, count)

        for sheet, sheet_root in self.sheets.items():
            for node in sheet_root.iter(_X + "f"):
                if node.text:
                    formula = _shift_excel_formula(node.text, sheet, name, axis, first, count)
                    if formula != node.text:
                        node.text = formula
                        cached = node.getparent().find(_X + "v")
                        if cached is not None:
                            cached.getparent().remove(cached)
                        self.changed.add(sheet)
        names = list(self.parts)
        for defined in self.workbook.iter(_X + "definedName"):
            if defined.text:
                local = defined.get("localSheetId")
                current = names[int(local)] if local is not None and int(local) < len(names) else ""
                value = _shift_excel_formula(defined.text, current, name, axis, first, count)
                if value != defined.text:
                    defined.text = value
                    self.workbook_changed = True
        for row_no, row in self.index[name][0].items():
            if axis == "row" and row_no >= first:
                row.set("r", str(row_no + count))
            row.attrib.pop("spans", None)
        for cell in self.index[name][1].values():
            cell.set("r", shift(cell.get("r")))
        for tag, attribute in (("mergeCell", "ref"), ("autoFilter", "ref"), ("sortState", "ref"),
                               ("sortCondition", "ref"), ("conditionalFormatting", "sqref"),
                               ("dataValidation", "sqref"), ("hyperlink", "ref"),
                               ("selection", "sqref"), ("selection", "activeCell"), ("pane", "topLeftCell")):
            for node in root.iter(_X + tag):
                if node.get(attribute):
                    node.set(attribute, " ".join(shift(ref) for ref in node.get(attribute).split()))
        if axis == "col":
            for item in root.findall(f"{_X}cols/{_X}col"):
                for field in ("min", "max"):
                    index = int(item.get(field))
                    if index >= first:
                        item.set(field, str(index + count))
        self.changed.add(name)
        self._index(name)
        self._dimension(name)
        self._recalculate()


def _append_style(parent, child):
    index = len(parent)
    parent.append(child)
    parent.set("count", str(len(parent)))
    return index


def _ods_columns(parent):
    for node in parent:
        if node.tag == _COLUMN:
            yield node
        elif node.tag in {_T + "table-column-group", _T + "table-header-columns", _T + "table-columns"}:
            yield from _ods_columns(node)


def _ods_formula_from_input(value):
    tokens = Tokenizer(value).items
    for token in tokens:
        if token.type == "OPERAND" and token.subtype == "RANGE":
            sheet, sep, coord = token.value.rpartition("!")
            coordinates = coord.split(":")
            if all(re.fullmatch(r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}", cell) for cell in coordinates):
                prefix = "$" + sheet + "." if sep else "."
                token.value = "[" + prefix + ":.".join(coordinates) + "]"
        elif token.type == "SEP" and token.subtype == "ARG":
            token.value = ";"
    return "of:=" + "".join(token.value for token in tokens)


def _ods_reference_parts(reference):
    previous_sheet = ""
    for endpoint in reference.split(":"):
        sheet, separator, cell = endpoint.rpartition(".")
        if sheet:
            previous_sheet = sheet
        yield sheet + separator, cell, previous_sheet


def _ods_formula_display(formula):
    before, sep, body = formula.partition("=")
    if not sep:
        return "=" + before

    def display(match):
        parts = list(_ods_reference_parts(match[1]))
        coordinates = []
        prior = ""
        for _, cell, sheet in parts:
            prefix = sheet.removeprefix("$") + "!" if sheet and sheet != prior else ""
            coordinates.append(prefix + cell)
            prior = sheet
        return ":".join(coordinates)

    # Разделитель аргументов в строковых литералах сохраняется.
    pieces = re.split(r'("(?:[^"]|"")*")', body)
    for index in range(0, len(pieces), 2):
        pieces[index] = _ODS_REFERENCE.sub(display, pieces[index]).replace(";", ",")
    return "=" + "".join(pieces)


def _ods_shift_formula(formula, current, target, axis, first, count):
    def shift(match):
        result = []
        for prefix, cell, sheet in _ods_reference_parts(match[1]):
            name = sheet.removeprefix("$").strip("'").replace("''", "'") if sheet else current
            if name == target:
                cell = _indent_reference(cell, axis, first, count)
            result.append(prefix + cell)
        return "[" + ":".join(result) + "]"

    pieces = re.split(r'("(?:[^"]|"")*")', formula)
    for index in range(0, len(pieces), 2):
        pieces[index] = _ODS_REFERENCE.sub(shift, pieces[index])
    return "".join(pieces)


def _ods_find(nodes, repeat, position):
    for first, end, node in xmlfiles._runs(nodes, repeat):
        if first <= position < end:
            return node
    return None


def _ods_insert(parent, nodes, tag, repeat, first, count, inserted=None):
    added = inserted if inserted is not None else xml.Element(tag)
    xmlfiles._set_repeat(added, repeat, count)
    previous = None
    end = 1
    for start, end, node in xmlfiles._runs(nodes, repeat):
        if first < end:
            if first == start:
                node.addprevious(added)
            else:
                tail = deepcopy(node)
                xmlfiles._set_repeat(tail, repeat, end - first)
                xmlfiles._set_repeat(node, repeat, first - start)
                node.addnext(tail)
                tail.addprevious(added)
            return added
        previous = node
    gap = max(0, first - end)
    if gap:
        blank = xml.Element(tag)
        xmlfiles._set_repeat(blank, repeat, gap)
        if previous is None:
            parent.append(blank)
        else:
            previous.addnext(blank)
        previous = blank
    if previous is not None:
        previous.addnext(added)
    elif tag == _COLUMN:
        row = next(xmlfiles._ods_rows(parent), None)
        if row is None:
            parent.insert(0, added)
        else:
            top = row
            while top.getparent() is not parent:
                top = top.getparent()
            top.addprevious(added)
    else:
        parent.append(added)
    return added


def _ods_append_run(parent, tag, count):
    if count:
        child = xml.SubElement(parent, tag)
        xmlfiles._set_repeat(child, _COLS, count)


def _ods_trim_runs(nodes, repeats, limit):
    for start, end, node in list(xmlfiles._runs(nodes, repeats)):
        if end <= limit + 1:
            continue
        retained = limit - start + 1
        if retained > 0:
            xmlfiles._set_repeat(node, repeats, retained)
        else:
            node.getparent().remove(node)


class _ODS:
    def __init__(self, package):
        self.content = xmlfiles._tree(package, "content.xml")
        self.sheets = xmlfiles._ods_sheets(self.content)
        self.auto_styles = self.content.find(_O + "automatic-styles")
        self.styles = {}
        if "styles.xml" in package.namelist():
            self._load_styles(xmlfiles._tree(package, "styles.xml"))
        self._load_styles(self.content)
        self.style_cache = {}
        self.changed = False
        self.recalculate = False
        self._dimensions = {}

    def _load_styles(self, root):
        for node in root.iter(_STYLE + "style"):
            name = node.get(_STYLE + "name")
            if name:
                self.styles[(node.get(_STYLE + "family"), name)] = node

    def changes(self):
        if self.recalculate:
            # Формулы могут ссылаться на другие листы, поэтому сбрасываем кэш всей книги.
            for sheet in self.sheets.values():
                for cell in sheet.iter(_CELL):
                    if cell.get(_T + "formula"):
                        xmlfiles._replace_ods(cell, "")
        return {"content.xml": self.content} if self.changed else {}

    def dimensions(self, name):
        if name not in self._dimensions:
            rows, cols = 0, 0
            for first, end, row in xmlfiles._runs(xmlfiles._ods_rows(self.sheets[name]), _ROWS):
                has_content = False
                for c_start, c_end, cell in xmlfiles._runs(xmlfiles._ods_cells(row), _COLS):
                    # LibreOffice часто хранит хвост из повторов пустых строк и ячеек.
                    if self._used(cell):
                        has_content = True
                        cols = max(cols, c_end - 1)
                if has_content or (end - first == 1 and row.get(_T + "style-name")):
                    rows = end - 1
            for _, end, column in xmlfiles._runs(_ods_columns(self.sheets[name]), _COLS):
                if column.get(_T + "style-name") in {
                    label for family, label in self.styles if family == "table-column"
                }:
                    cols = max(cols, end - 1)
            self._dimensions[name] = min(rows, _MAX_ROWS), min(cols, _MAX_COLS)
        return self._dimensions[name]

    @staticmethod
    def _used(cell):
        return (cell.tag == _COVERED or bool(len(cell)) or cell.get(_T + "formula") is not None
                or cell.get(_O + "value-type") is not None
                or (cell.get(_T + "style-name") is not None and cell.get(_COLS) is None))

    def _get_cell(self, name, row, col):
        record = _ods_find(xmlfiles._ods_rows(self.sheets[name]), _ROWS, row)
        if record is None:
            return None
        return _ods_find(xmlfiles._ods_cells(record), _COLS, col)

    def _column_style(self, name, col):
        column = _ods_find(_ods_columns(self.sheets[name]), _COLS, col)
        return column

    def _properties(self, family, style, kind, key):
        seen = set()
        while style and style not in seen:
            seen.add(style)
            node = self.styles.get((family, style))
            if node is None:
                break
            properties = node.find(_STYLE + kind)
            if properties is not None and properties.get(key) is not None:
                return properties.get(key)
            style = node.get(_STYLE + "parent-style-name")
        return None

    def cell(self, name, row, col):
        cell = self._get_cell(name, row, col)
        if cell is None or cell.tag == _COVERED:
            return {"value": ""}
        formula = cell.get(_T + "formula")
        value = _ods_formula_display(formula) if formula else (xmlfiles._ods_value(cell) or "")
        style = cell.get(_T + "style-name")
        row_node = cell.getparent()
        if not style:
            style = row_node.get(_T + "default-cell-style-name")
        if not style:
            column = self._column_style(name, col)
            if column is not None:
                style = column.get(_T + "default-cell-style-name")
        family = "table-cell"
        align = self._properties(family, style, "paragraph-properties", _FO + "text-align")
        return {
            "value": value,
            "bold": self._properties(family, style, "text-properties", _FO + "font-weight") == "bold",
            "italic": self._properties(family, style, "text-properties", _FO + "font-style") == "italic",
            "align": {"start": "left", "end": "right"}.get(align, align or "general"),
        }

    def _updated(self, name):
        self.changed = True
        self._dimensions.pop(name, None)

    def _edit_cell(self, name, row, col, formatting=False):
        sheet = self.sheets[name]
        record = xmlfiles._target(xmlfiles._ods_rows(sheet), sheet, _ROW, _ROWS, row)
        cell = xmlfiles._target(xmlfiles._ods_cells(record), record, _CELL, _COLS, col)
        if cell.tag == _COVERED:
            if formatting:
                return None
            raise ValueError("Ячейка входит в объединённый диапазон.")
        if not formatting and any(cell.get(_T + key) is not None
                                  for key in ("number-matrix-columns-spanned", "number-matrix-rows-spanned")):
            raise ValueError("Ячейка входит в формулу диапазона.")
        self._updated(name)
        return cell

    def set_cell(self, name, row, col, value, value_type):
        kind, text = _input(value, value_type)
        formula = _ods_formula_from_input(text) if kind == "formula" else None
        cell = self._edit_cell(name, row, col)
        cell.attrib.pop(_T + "formula", None)
        self.recalculate = True
        xmlfiles._replace_ods(cell, text if formula is None else "")
        if kind in {"number", "date", "bool"}:
            attr, field = {"number": ("float", "value"), "date": ("date", "date-value"),
                           "bool": ("boolean", "boolean-value")}[kind]
            cell.set(_O + "value-type", attr)
            cell.set(_O + field, text)
        elif formula is not None:
            if "of" not in cell.nsmap:
                # В формулах OpenFormula префикс должен быть объявлен в XML.
                xml.cleanup_namespaces(self.content, top_nsmap={"of": "urn:oasis:names:tc:opendocument:xmlns:of:1.2"},
                                       keep_ns_prefixes=[prefix for prefix in self.content.nsmap if prefix] + ["of"])
            cell.set(_T + "formula", formula)

    def _style_container(self):
        if self.auto_styles is None:
            self.auto_styles = xml.Element(_O + "automatic-styles")
            self.content.find(_O + "body").addprevious(self.auto_styles)
        return self.auto_styles

    def _style_name(self):
        occupied = {node.get(_STYLE + "name") for node in self._style_container()}
        occupied.update(name for _, name in self.styles)
        index = len(occupied) + 1
        while f"TabelGrid{index}" in occupied:
            index += 1
        return f"TabelGrid{index}"

    def _make_style(self, family, style_name, attrs):
        cache_key = family, style_name, tuple(sorted(attrs.items()))
        if cache_key in self.style_cache:
            return self.style_cache[cache_key]
        label = self._style_name()
        previous = self.styles.get((family, style_name))
        style = deepcopy(previous) if previous is not None else xml.Element(_STYLE + "style")
        style.set(_STYLE + "name", label)
        style.set(_STYLE + "family", family)
        if "width" in attrs:
            _ods_property(style, "table-column-properties", _STYLE + "column-width",
                          f'{(attrs["width"] * 7 + 5) / 96:.5f}in')
        for key, category, attr, convert in (
            ("bold", "text-properties", _FO + "font-weight", lambda value: "bold" if value else "normal"),
            ("italic", "text-properties", _FO + "font-style", lambda value: "italic" if value else "normal"),
            ("underline", "text-properties", _STYLE + "text-underline-style", lambda value: "solid" if value else "none"),
            ("color", "text-properties", _FO + "color", lambda value: "#" + value.lstrip("#")),
            ("fill", "table-cell-properties", _FO + "background-color", lambda value: "#" + value.lstrip("#")),
            ("font_size", "text-properties", _FO + "font-size", lambda value: f"{value}pt"),
            ("wrap", "table-cell-properties", _FO + "wrap-option", lambda value: "wrap" if value else "no-wrap"),
            ("align", "paragraph-properties", _FO + "text-align",
             lambda value: {"left": "start", "right": "end", "general": "start"}.get(value, value)),
        ):
            if key in attrs:
                _ods_property(style, category, attr, convert(attrs[key]))
        if attrs.get("number_format") is not None:
            self._make_number_style(style, label, attrs["number_format"])
        self._style_container().append(style)
        self.styles[family, label] = style
        self.style_cache[cache_key] = label
        return label

    def _make_number_style(self, style, label, code):
        if code.lower() == "general":
            style.attrib.pop(_STYLE + "data-style-name", None)
            return
        if code.lower() in {"yyyy-mm-dd", "dd.mm.yyyy"}:
            node = xml.Element(_NUMBER_STYLE + "date-style")
            tags = ("year", "month", "day") if "-" in code else ("day", "month", "year")
            for index, tag in enumerate(tags):
                if index:
                    xml.SubElement(node, _NUMBER_STYLE + "text").text = "-" if "-" in code else "."
                xml.SubElement(node, _NUMBER_STYLE + tag, {_NUMBER_STYLE + "style": "long"})
        else:
            match = re.fullmatch(r"(#,##)?0(?:\.(0+))?(%)?", code)
            if match is None:
                raise ValueError("Числовой формат не поддерживается в ODS.")
            grouping, decimals, percent = match.groups()
            node = xml.Element(_NUMBER_STYLE + ("percentage-style" if percent else "number-style"))
            xml.SubElement(node, _NUMBER_STYLE + "number", {
                _NUMBER_STYLE + "min-integer-digits": "1",
                _NUMBER_STYLE + "decimal-places": str(len(decimals or "")),
                _NUMBER_STYLE + "grouping": "true" if grouping else "false",
            })
            if percent:
                xml.SubElement(node, _NUMBER_STYLE + "text").text = "%"
        number_name = label + "Number"
        node.set(_STYLE + "name", number_name)
        self._style_container().append(node)
        style.set(_STYLE + "data-style-name", number_name)

    def format_range(self, name, row, col, end_row, end_col, style):
        for r in range(row, end_row + 1):
            for c in range(col, end_col + 1):
                target = self._edit_cell(name, r, c, formatting=True)
                if target is not None:
                    previous = target.get(_T + "style-name") or target.getparent().get(_T + "default-cell-style-name")
                    if not previous:
                        column = self._column_style(name, c)
                        if column is not None:
                            previous = column.get(_T + "default-cell-style-name")
                    style_name = self._make_style("table-cell", previous, style)
                    target.set(_T + "style-name", style_name)

    def width(self, name, col):
        column = self._column_style(name, col)
        if column is None:
            return None
        raw = self._properties("table-column", column.get(_T + "style-name"), "table-column-properties",
                               _STYLE + "column-width")
        match = re.fullmatch(r"([0-9.]+)(in|cm|mm|pt|pc|px)", raw or "")
        if match is None:
            return None
        amount, unit = match.groups()
        pixels = float(amount) * {"in": 96, "cm": 96 / 2.54, "mm": 96 / 25.4, "pt": 96 / 72, "pc": 16, "px": 1}[unit]
        return max(1, (pixels - 5) / 7)

    def set_width(self, name, col, width):
        sheet = self.sheets[name]
        if next(_ods_columns(sheet), None) is None:
            _ods_insert(sheet, iter(()), _COLUMN, _COLS, col, 1)
        column = xmlfiles._target(_ods_columns(sheet), sheet, _COLUMN, _COLS, col)
        style = self._make_style("table-column", column.get(_T + "style-name"), {"width": width})
        column.set(_T + "style-name", style)
        self._updated(name)

    def insert(self, name, axis, first, count):
        sheet = self.sheets[name]
        rows = list(xmlfiles._runs(xmlfiles._ods_rows(sheet), _ROWS))
        crossing = []
        for start_row, _, row in rows:
            for start_col, _, cell in xmlfiles._runs(xmlfiles._ods_cells(row), _COLS):
                if cell.tag != _CELL:
                    continue
                row_span = int(cell.get(_T + "number-rows-spanned", "1"))
                col_span = int(cell.get(_T + "number-columns-spanned", "1"))
                matrix = int(cell.get(_T + f"number-matrix-{'rows' if axis == 'row' else 'columns'}-spanned", "1"))
                start = start_row if axis == "row" else start_col
                span = row_span if axis == "row" else col_span
                if start < first < start + matrix:
                    raise ValueError("Вставка проходит через формулу диапазона ODS.")
                if start < first < start + span:
                    field = "number-rows-spanned" if axis == "row" else "number-columns-spanned"
                    crossing.append((cell, field, span + count, start_row, row_span, start_col, col_span))
        for cell, field, length, *_ in crossing:
            cell.set(_T + field, str(length))
        if axis == "row":
            inserted = xml.Element(_ROW)
            position = 1
            for start_col, span in sorted((entry[5], entry[6]) for entry in crossing):
                _ods_append_run(inserted, _CELL, start_col - position)
                _ods_append_run(inserted, _COVERED, span)
                position = start_col + span
            _ods_insert(sheet, xmlfiles._ods_rows(sheet), _ROW, _ROWS, first, count, inserted)
            _ods_trim_runs(xmlfiles._ods_rows(sheet), _ROWS, _MAX_ROWS)
        else:
            _ods_insert(sheet, _ods_columns(sheet), _COLUMN, _COLS, first, count)
            _ods_trim_runs(_ods_columns(sheet), _COLS, _MAX_COLS)
            for start_row, _, row in rows:
                covered = any(top <= start_row < top + span for _, _, _, top, span, _, _ in crossing)
                inserted = xml.Element(_COVERED if covered else _CELL)
                _ods_insert(row, xmlfiles._ods_cells(row), _CELL, _COLS, first, count, inserted)
                _ods_trim_runs(xmlfiles._ods_cells(row), _COLS, _MAX_COLS)
        for sheet_name, root in self.sheets.items():
            for cell in root.iter(_CELL):
                value = cell.get(_T + "formula")
                if value:
                    cell.set(_T + "formula", _ods_shift_formula(value, sheet_name, name, axis, first, count))
        self._updated(name)
        self.recalculate = True


def _ods_property(style, category, attr, value):
    child = style.find(_STYLE + category)
    if child is None:
        child = xml.SubElement(style, _STYLE + category)
    child.set(attr, value)
