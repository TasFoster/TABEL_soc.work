"""Адресное чтение и редактирование CSV, ODS и XLSX."""

import codecs
import csv
import io
import posixpath
import re
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

from lxml import etree as xml
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter, range_boundaries

_X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_P = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_ROW = _T + "table-row"
_CELL = _T + "table-cell"
_COVERED = _T + "covered-table-cell"
_ROWS = _T + "number-rows-repeated"
_COLS = _T + "number-columns-repeated"
_MAX_CELLS = 100_000
_ADDRESS = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}")
_RECORD_END = re.compile(r"(?:\r\n|\n|\r)\Z")
_NUMBER = re.compile(r"[+-]?(?:\d+(?:[.]\d*)?|[.]\d+)(?:[Ee][+-]?\d+)?")


def _position(address):
    if not _ADDRESS.fullmatch(address):
        raise ValueError(f"Неверный адрес ячейки: {address}")
    row, column = coordinate_to_tuple(address)
    if row > 1_048_576 or column > 16_384:
        raise ValueError(f"Адрес вне области листа: {address}")
    return row, column


def _addr(row, column):
    return f"{get_column_letter(column)}{row}"


def _sheet_changes(changes, sheets):
    grouped = {}
    for address, value in changes.items():
        sheet, separator, cell = address.rpartition("!")
        if not separator or sheet not in sheets:
            raise ValueError(f"Лист не найден: {address}")
        grouped.setdefault(sheet, {})[_position(cell)] = value
    return grouped


def _remember(result, key, value):
    if value not in (None, ""):
        if len(result) >= _MAX_CELLS:
            raise ValueError("В таблице слишком много заполненных ячеек для просмотра.")
        result[key] = value


def _read_csv(path):
    raw = path.read_bytes()
    encoding = "utf-8"
    for marker, candidate in ((codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
                              (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"),
                              (codecs.BOM_UTF8, "utf-8")):
        if raw.startswith(marker):
            encoding = candidate
            break
    else:
        marker = b""
    raw = raw[len(marker):]
    try:
        body = raw.decode(encoding)
    except UnicodeDecodeError:
        if marker:
            raise
        encoding = "cp1251"
        body = raw.decode(encoding)
    if "\x00" in body:
        raise ValueError("Не удалось распознать текстовую кодировку CSV.")
    try:
        dialect = csv.Sniffer().sniff(body[:65536], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
        for delimiter in (";", "\t", ",", "|"):
            if delimiter in body.partition("\n")[0]:
                dialect = type("CSVDialect", (csv.excel,), {"delimiter": delimiter})
                break
    stream = io.StringIO(body, newline="")
    rows = []
    records = []
    start = 0
    for row in csv.reader(stream, dialect, strict=True, doublequote=True):
        end = stream.tell()
        rows.append(row)
        records.append(body[start:end])
        start = end
    return rows, records, marker, encoding, dialect


def _inspect_csv(path):
    rows, *_ = _read_csv(path)
    result = {}
    for row, cells in enumerate(rows, 1):
        for column, value in enumerate(cells, 1):
            _remember(result, _addr(row, column), value)
    return result


def _write_csv(source, destination, changes):
    rows, records, marker, encoding, dialect = _read_csv(source)
    edited = set()
    max_column = max((len(row) for row in rows), default=0) + 1
    max_row = len(rows) + 1
    for address, value in changes.items():
        row, column = _position(address)
        if row > max_row or column > max_column:
            raise ValueError(f"Адрес вне области CSV: {address}")
        if row > len(rows):
            rows.append([])
        cells = rows[row - 1]
        cells.extend([""] * (column - len(cells)))
        cells[column - 1] = value
        edited.add(row - 1)

    endings = [_RECORD_END.search(record) for record in records]
    newline = next((ending[0] for ending in endings if ending), "\n")
    default_final = newline if not records or endings[-1] else ""
    stream = io.StringIO(newline="")
    # CRLF в писателе экранирует оба возможных символа внутри поля.
    quoting = csv.QUOTE_ALL if dialect.skipinitialspace else csv.QUOTE_MINIMAL
    writer = csv.writer(stream, dialect, lineterminator="\r\n", doublequote=True, quoting=quoting)
    output = []
    for index, row in enumerate(rows):
        ending = endings[index] if index < len(endings) else None
        suffix = ending[0] if ending else default_final if index == len(rows) - 1 else newline
        if index in edited:
            writer.writerow(row)
            output.append(stream.getvalue().removesuffix("\r\n") + suffix)
            stream.seek(0)
            stream.truncate()
        else:
            record = records[index]
            output.append(record if ending else record + suffix)
    destination.write_bytes(marker + "".join(output).encode(encoding))


def _tree(package, name):
    return xml.fromstring(package.read(name), xml.XMLParser(resolve_entities=False, no_network=True))


def _copy_package(package, destination, updated):
    with ZipFile(destination, "w") as output:
        output.comment = package.comment
        for item in package.infolist():
            root = updated.get(item.filename)
            data = package.read(item) if root is None else xml.tostring(root.getroottree(), encoding="UTF-8", xml_declaration=True)
            output.writestr(item, data)


def _xlsx_sheets(package):
    workbook = _tree(package, "xl/workbook.xml")
    links = _tree(package, "xl/_rels/workbook.xml.rels")
    paths = {}
    strings = []
    for link in links.findall(_REL + "Relationship"):
        if link.get("TargetMode") == "External":
            continue
        target = link.get("Target")
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(f"xl/{target}")
        kind = link.get("Type").rsplit("/", 1)[-1]
        if kind == "worksheet":
            paths[link.get("Id")] = path
        elif kind == "sharedStrings":
            strings = [_xlsx_string(value) for value in _tree(package, path).findall(_X + "si")]
    sheets = {sheet.get("name"): paths[sheet.get(_R + "id")]
              for sheet in workbook.findall(f"{_X}sheets/{_X}sheet") if sheet.get(_R + "id") in paths}
    return sheets, strings


def _xlsx_string(container):
    if container is None:
        return ""
    parts = container.findall(_X + "t") + container.findall(f"{_X}r/{_X}t")
    return "".join(part.text or "" for part in parts)


def _xlsx_value(cell, strings):
    if cell.find(_X + "f") is not None:
        return None
    kind = cell.get("t")
    value = cell.findtext(_X + "v")
    if kind == "s" and value is not None:
        return strings[int(value)]
    if kind == "inlineStr":
        return _xlsx_string(cell.find(_X + "is"))
    return value


def _inspect_xlsx(package):
    sheets, strings = _xlsx_sheets(package)
    result = {}
    for sheet, part in sheets.items():
        for cell in _tree(package, part).iterfind(f"{_X}sheetData/{_X}row/{_X}c"):
            address = cell.get("r")
            if address:
                _remember(result, f"{sheet}!{address}", _xlsx_value(cell, strings))
    return result


def _xlsx_row_cells(data):
    rows = {}
    cells = {}
    for row in data.findall(_X + "row"):
        for cell in row.findall(_X + "c"):
            address = cell.get("r")
            if address is None:
                raise ValueError("Лист XLSX содержит ячейки без явного адреса.")
            row_no, column = _position(address)
            cells[row_no, column] = cell
        if row.get("r") is None:
            raise ValueError("Лист XLSX содержит строки без явного адреса.")
        rows[int(row.get("r"))] = row
    return rows, cells


def _insert_sorted(parent, node, siblings, position):
    following = min((index for index in siblings if index > position), default=None)
    if following is not None:
        siblings[following].addprevious(node)
    elif siblings:
        siblings[max(siblings)].addnext(node)
    else:
        parent.insert(0, node)
    siblings[position] = node


def _replace_xlsx(cell, value):
    old_value = cell.findtext(_X + "v")
    kind = cell.get("t", "n")
    for child in list(cell):
        if child.tag in {_X + "v", _X + "is"}:
            cell.remove(child)
    if not value:
        cell.attrib.pop("t", None)
    elif old_value is not None and kind == "n" and _NUMBER.fullmatch(value):
        cell.set("t", "n")
        xml.SubElement(cell, _X + "v").text = str(Decimal(value))
    elif kind == "b" and value in ("0", "1"):
        xml.SubElement(cell, _X + "v").text = value
    else:
        cell.set("t", "inlineStr")
        content = xml.SubElement(cell, _X + "is")
        text = xml.SubElement(content, _X + "t")
        text.set(_SPACE, "preserve")
        text.text = value


def _apply_xlsx(root, changes):
    data = root.find(_X + "sheetData")
    rows, cells = _xlsx_row_cells(data)
    protected = []
    for merge in root.iterfind(f"{_X}mergeCells/{_X}mergeCell"):
        protected.append((range_boundaries(merge.get("ref")), True))
    for formula in data.iter(_X + "f"):
        if formula.get("ref"):
            protected.append((range_boundaries(formula.get("ref")), False))

    for (row_no, column), value in changes.items():
        address = _addr(row_no, column)
        cell = cells.get((row_no, column))
        if cell is not None and cell.find(_X + "f") is not None:
            raise ValueError(f"Нельзя заменить формулу в ячейке {address}.")
        for (left, top, right, bottom), allow_first in protected:
            if left <= column <= right and top <= row_no <= bottom:
                if not allow_first or (row_no, column) != (top, left):
                    raise ValueError(f"Ячейка {address} входит в объединённый диапазон или формулу.")
        if cell is None:
            if not value:
                continue
            row = rows.get(row_no)
            if row is None:
                row = xml.Element(_X + "row", r=str(row_no))
                _insert_sorted(data, row, rows, row_no)
            cell = xml.Element(_X + "c", r=address)
            columns = {col: item for (index, col), item in cells.items() if index == row_no}
            _insert_sorted(row, cell, columns, column)
            cells[row_no, column] = cell
            row.attrib.pop("spans", None)
        _replace_xlsx(cell, value)

    dimension = root.find(_X + "dimension")
    if dimension is not None and cells:
        left, top, right, bottom = range_boundaries(dimension.get("ref"))
        row_ids, column_ids = zip(*cells)
        first = _addr(min(top, min(row_ids)), min(left, min(column_ids)))
        last = _addr(max(bottom, max(row_ids)), max(right, max(column_ids)))
        dimension.set("ref", f"{first}:{last}" if first != last else first)


def _write_xlsx(package, destination, changes):
    sheets, _ = _xlsx_sheets(package)
    updated = {}
    for name, cells in _sheet_changes(changes, sheets).items():
        part = sheets[name]
        root = _tree(package, part)
        _apply_xlsx(root, cells)
        updated[part] = root
    _copy_package(package, destination, updated)


def _ods_sheets(root):
    return {sheet.get(_T + "name"): sheet
            for sheet in root.iterfind(f"{_O}body/{_O}spreadsheet/{_T}table")}


def _ods_rows(parent):
    for node in parent:
        if node.tag == _ROW:
            yield node
        elif node.tag in {_T + "table-row-group", _T + "table-header-rows", _T + "table-rows"}:
            yield from _ods_rows(node)


def _ods_cells(row):
    return (node for node in row if node.tag in {_CELL, _COVERED})


def _runs(nodes, attribute):
    first = 1
    for node in nodes:
        length = int(node.get(attribute, "1"))
        if length < 1:
            raise ValueError("Неверное число повторов строк или ячеек в ODS.")
        yield first, first + length, node
        first += length


def _ods_text(node):
    parts = [node.text or ""]
    for child in node:
        if child.tag == _P + "s":
            parts.append(" " * int(child.get(_P + "c", "1")))
        elif child.tag == _P + "tab":
            parts.append("\t")
        elif child.tag == _P + "line-break":
            parts.append("\n")
        else:
            parts.append(_ods_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _ods_value(cell):
    if cell.tag == _COVERED or cell.get(_T + "formula") is not None:
        return None
    for attr in ("value", "date-value", "time-value", "boolean-value", "string-value"):
        value = cell.get(_O + attr)
        if value is not None:
            return value
    return "\n".join(_ods_text(p) for p in cell.findall(_P + "p"))


def _inspect_ods(root):
    result = {}
    for name, sheet in _ods_sheets(root).items():
        for first_row, end_row, row in _runs(_ods_rows(sheet), _ROWS):
            for first_column, end_column, cell in _runs(_ods_cells(row), _COLS):
                value = _ods_value(cell)
                if value in (None, ""):
                    continue
                if len(result) + (end_row - first_row) * (end_column - first_column) > _MAX_CELLS:
                    raise ValueError("В таблице слишком много заполненных ячеек для просмотра.")
                for row_no in range(first_row, end_row):
                    for column in range(first_column, end_column):
                        result[f"{name}!{_addr(row_no, column)}"] = value
    return result


def _set_repeat(node, attribute, count):
    if count == 1:
        node.attrib.pop(attribute, None)
    else:
        node.set(attribute, str(count))


def _target(nodes, parent, tag, repeat, position):
    end = 1
    last = None
    for first, end, node in _runs(nodes, repeat):
        last = node
        if position >= end:
            continue
        for count, insert in ((position - first, node.addprevious), (end - position - 1, node.addnext)):
            if count:
                copy = deepcopy(node)
                _set_repeat(copy, repeat, count)
                insert(copy)
        _set_repeat(node, repeat, 1)
        return node

    if position > end:
        gap = xml.Element(tag)
        _set_repeat(gap, repeat, position - end)
        if last is None:
            parent.append(gap)
        else:
            last.addnext(gap)
        last = gap
    node = xml.Element(tag)
    if last is None:
        parent.append(node)
    else:
        last.addnext(node)
    return node


def _replace_ods(cell, value):
    kind = cell.get(_O + "value-type")
    currency = cell.get(_O + "currency")
    numeric = kind in {"float", "currency", "percentage"} and _NUMBER.fullmatch(value)
    boolean = kind == "boolean" and value in ("true", "false")
    for attr in list(cell.attrib):
        if attr.startswith(_O) or attr.endswith("}value-type"):
            del cell.attrib[attr]
    for p in cell.findall(_P + "p"):
        cell.remove(p)
    if not value:
        return
    if numeric:
        cell.set(_O + "value-type", kind)
        cell.set(_O + "value", str(Decimal(value)))
        if kind == "currency" and currency:
            cell.set(_O + "currency", currency)
    elif boolean:
        cell.set(_O + "value-type", kind)
        cell.set(_O + "boolean-value", value)
    else:
        cell.set(_O + "value-type", "string")

    paragraph = xml.Element(_P + "p")
    cell.insert(0, paragraph)
    last = None
    for part in re.split(r"( +|\t|\n)", value):
        if part.startswith(" "):
            last = xml.SubElement(paragraph, _P + "s", {_P + "c": str(len(part))})
        elif part == "\t":
            last = xml.SubElement(paragraph, _P + "tab")
        elif part == "\n":
            last = xml.SubElement(paragraph, _P + "line-break")
        elif last is None:
            paragraph.text = part
        else:
            last.tail = part


def _write_ods(package, destination, changes):
    root = _tree(package, "content.xml")
    sheets = _ods_sheets(root)
    for name, cells in _sheet_changes(changes, sheets).items():
        sheet = sheets[name]
        for (row_no, column), value in cells.items():
            row = _target(_ods_rows(sheet), sheet, _ROW, _ROWS, row_no)
            cell = _target(_ods_cells(row), row, _CELL, _COLS, column)
            if (cell.tag == _COVERED or cell.get(_T + "formula") is not None
                    or cell.get(_T + "number-matrix-columns-spanned") is not None
                    or cell.get(_T + "number-matrix-rows-spanned") is not None):
                raise ValueError(f"Нельзя изменить формулу или объединённую ячейку {name}!{_addr(row_no, column)}.")
            _replace_ods(cell, value)
    _copy_package(package, destination, {"content.xml": root})


def inspect_file(path):
    """Возвращает заполненные ячейки без формул с адресами A1 или Лист!A1."""
    path = Path(path)
    kind = path.suffix.lower()
    if kind == ".csv":
        return _inspect_csv(path)
    if kind == ".xls":
        from .grid_engine import open_grid

        result = {}
        for address, value in open_grid(path).backend.values():
            _remember(result, address, value)
        return result
    if kind in {".xlsx", ".ods"}:
        with ZipFile(path) as package:
            if kind == ".xlsx":
                return _inspect_xlsx(package)
            return _inspect_ods(_tree(package, "content.xml"))
    raise ValueError(f"Формат таблицы не поддерживается: {kind}")


def write_file(source, destination, changes):
    """Записывает изменения в отдельный файл, сохраняя исходный документ."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve() or (destination.exists() and destination.samefile(source)):
        raise ValueError("Выберите отдельный файл для сохранения результата.")
    kind = source.suffix.lower()
    if kind == ".xls":
        from .grid_engine import open_grid, write_file as write_grid

        grid = open_grid(source)
        actions = [dict(type="set_cell", sheet=sheet, row=row - 1, col=col - 1, value=value,
                        value_type="text" if value.startswith("=") else None)
                   for sheet, cells in _sheet_changes(changes, grid.sheet_names).items()
                   for (row, col), value in cells.items()]
        write_grid(source, destination, actions)
    elif not changes and kind in {".csv", ".xlsx", ".ods"}:
        destination.write_bytes(source.read_bytes())
    elif kind == ".csv":
        _write_csv(source, destination, changes)
    elif kind in {".xlsx", ".ods"}:
        with ZipFile(source) as package:
            if any("signature" in name.lower() for name in package.namelist()):
                raise ValueError("Подписанные таблицы нельзя редактировать.")
            writer = _write_xlsx if kind == ".xlsx" else _write_ods
            writer(package, destination, changes)
    else:
        raise ValueError(f"Формат таблицы не поддерживается: {kind}")
