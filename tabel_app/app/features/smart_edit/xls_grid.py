"""Редактирование BIFF8 с сохранением исходных записей книги."""

from datetime import datetime
from io import StringIO
from math import isfinite
from struct import error as StructError, iter_unpack, pack, pack_into, unpack_from

import xlrd
import xlwt
from openpyxl.styles.numbers import is_date_format
from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH, to_excel
from xlrd import biffh as biff
from xlrd.compdoc import CompDoc, CompDocError, SIGNATURE
from xlrd.formula import FMLA_TYPE_ARRAY, FMLA_TYPE_CELL, FMLA_TYPE_SHARED, FormulaError, decompile_formula
from xlwt import BIFFRecords, CompoundDoc, ExcelFormulaParser

from .sheets import _addr

LIMITS = 65_536, 256
_BOF, _EOF, _CONTINUE = 0x0809, 0x000A, biff.XL_CONTINUE
_BOUND_SHEET, _DIMENSIONS, _ROW = 0x0085, 0x0200, 0x0208
_INDEX, _DB_CELL, _DEFAULT_WIDTH, _COL_INFO = 0x020B, 0x00D7, 0x0055, 0x007D
_EXT_SST, _SST, _PALETTE = 0x00FF, 0x00FC, 0x0092
_SUP_BOOK, _EXTERN_SHEET, _RECALC_ID = 0x01AE, 0x0017, 0x01C1
_XF_CRC, _STYLE_EXT = 0x087C, 0x0892
_FORMULA = 0x0006
_CELL_CODES = {biff.XL_BLANK, biff.XL_BOOLERR, biff.XL_LABEL, biff.XL_LABELSST, biff.XL_NUMBER,
               biff.XL_RK, biff.XL_RSTRING, _FORMULA}
_GROUP_CODES = {biff.XL_SHRFMLA, biff.XL_ARRAY, biff.XL_TABLEOP}
_ALIGN = ("general", "left", "center", "right")
_STANDARD_STREAMS = {"Workbook", "Book", "\x01CompObj", "\x01Ole",
                     "\x05SummaryInformation", "\x05DocumentSummaryInformation"}


def _record(code, data):
    return pack("<HH", code, len(data)) + data


def _records(stream, start=0, *, substream=False):
    """Итератор также учитывает вложенные потоки диаграмм в листе."""
    depth = 0
    pos = start
    while pos < len(stream):
        code, size = unpack_from("<HH", stream, pos)
        data = stream[pos + 4:pos + 4 + size]
        if len(data) != size:
            raise ValueError("Повреждённая запись BIFF8.")
        yield pos, code, data, depth
        pos += size + 4
        if code == _BOF:
            depth += 1
        elif code == _EOF:
            depth -= 1
            if substream and depth == 0:
                return
    if substream:
        raise ValueError("В файле отсутствует конец раздела BIFF8.")


def _continued(records, start):
    end = start + 1
    while end < len(records) and records[end][1] == _CONTINUE:
        end += 1
    return end


def _formula_text(book, data, row, col, kind, offset):
    try:
        length, = unpack_from("<H", data, offset - 2)
        expression = decompile_formula(book, data[offset:offset + length], length, kind, row, col)
        if expression:
            return "=" + expression
    except (AssertionError, FormulaError, IndexError, KeyError, StructError, ValueError, xlrd.XLRDError):
        pass
    return "[формула Excel]"


class _StringTable(BIFFRecords.SharedStringTable):
    """Разбиение UTF-16 на Continue без разрыва суррогатных пар."""

    def _add_to_sst(self, value):
        data = BIFFRecords.upack2(value, self.encoding)
        wide = bool(data[2])
        atom = 5 if wide else 4
        if wide and len(data) >= 5 and 0xD8 <= data[4] <= 0xDB:
            atom += 2
        self._save_atom(data[:atom])
        tail = memoryview(data)[atom:]
        while tail:
            available = 8224 - len(self._current_piece)
            if len(tail) <= available:
                self._current_piece += tail.tobytes()
                break
            if wide:
                available &= ~1
                if available and 0xD8 <= tail[available - 1] <= 0xDB:
                    available -= 2
            self._current_piece += tail[:available].tobytes()
            self._new_piece()
            self._current_piece += bytes((wide,))
            tail = tail[available:]


def _sst_index(pieces):
    """Позиции строк ExtSST. Внутри строки Continue начинает новый флаг кодировки."""
    unique, = unpack_from("<I", pieces[0][1], 4)
    per_set = max(unique // 128 + 1, 8)
    result = [pack("<H", per_set)]
    index, pos = 0, 8
    for number in range(unique):
        while pos >= len(pieces[index][1]):
            pos -= len(pieces[index][1])
            index += 1
        absolute, data = pieces[index]
        if number % per_set == 0:
            result.append(pack("<IHH", absolute + 4 + pos, 4 + pos, 0))
        length, options = unpack_from("<HB", data, pos)
        pos += 3
        tail = 0
        if options & 8:
            tail = 4 * unpack_from("<H", data, pos)[0]
            pos += 2
        if options & 4:
            tail += unpack_from("<I", data, pos)[0]
            pos += 4
        while True:
            size = 1 + (options & 1)
            available = (len(data) - pos) // size
            if length <= available:
                pos += length * size + tail
                break
            length -= available
            index += 1
            data = pieces[index][1]
            options, pos = data[0], 1
    return b"".join(result)


def _xf_checksum(styles):
    """MsoCrc32Compute из MS-OSHARED, начальное значение 0 для XFCRC."""
    checksum = 0
    for value in b"".join(styles):
        checksum ^= value << 24
        for _ in range(8):
            polynomial = 0xAF if checksum & 0x80000000 else 0
            checksum = ((checksum << 1) ^ polynomial) & 0xFFFFFFFF
    return checksum


class _Sheet:
    def __init__(self, sheet, records):
        self.sheet = sheet
        self.records = records
        self.cells = {}
        self.rows = {}
        self.formula_groups = {}
        self.cols = {}
        self.overrides = {}
        self.changed = False
        self.row_count, self.col_count = sheet.nrows, sheet.ncols
        for col, info in sheet.colinfo_map.items():
            if col < LIMITS[1]:
                self.col_count = max(self.col_count, col + 1)
                self.cols[col] = info.width
        index = 0
        while index < len(records):
            _, code, data, depth = records[index]
            index += 1
            if depth != 1:
                continue
            if code == _ROW:
                row, = unpack_from("<H", data)
                self.rows[row] = data
            elif code in (biff.XL_MULRK, biff.XL_MULBLANK):
                row, col = unpack_from("<HH", data)
                unit, single = (6, biff.XL_RK) if code == biff.XL_MULRK else (2, biff.XL_BLANK)
                for offset in range(4, len(data) - 2, unit):
                    cell = pack("<HH", row, col) + data[offset:offset + unit]
                    self.cells.setdefault(row, {})[col] = [(single, cell)]
                    col += 1
            elif code in _CELL_CODES:
                row, col = unpack_from("<HH", data)
                group = [(code, data)]
                while index < len(records) and records[index][1] in {_CONTINUE, biff.XL_STRING, *_GROUP_CODES}:
                    _, next_code, payload, _ = records[index]
                    if next_code in _GROUP_CODES:
                        self.formula_groups[row, col] = next_code, payload
                    group.append((next_code, payload))
                    index += 1
                self.cells.setdefault(row, {})[col] = group

    def cell_records(self, row, col):
        return self.cells.get(row, {}).get(col)

    def put(self, row, col, cell_records):
        self.changed = True
        self.cells.setdefault(row, {})[col] = cell_records
        self.row_count = max(self.row_count, row + 1)
        self.col_count = max(self.col_count, col + 1)

    def column_records(self, overrides):
        widths = {}
        for _, code, data, depth in self.records:
            if depth == 1 and code == _COL_INFO:
                first, last = unpack_from("<HH", data)
                widths.update((col, data[4:]) for col in range(first, min(last, 255) + 1))
        for col, width in overrides.items():
            data = widths.get(col, pack("<4H", 0, 15, 0, 0))
            widths[col] = pack("<H", width) + data[2:]
        return [_record(_COL_INFO, pack("<HH", col, col) + data) for col, data in sorted(widths.items())]

    def write(self, absolute, *, recalc):
        if not self.changed and not recalc:
            start = self.records[0][0]
            return b"".join(_record(code, _shift_index(data, absolute - start) if code == _INDEX and depth == 1
                                    else data) for _, code, data, depth in self.records)

        rows = sorted(set(self.rows) | self.cells.keys())
        first_row, end_row = (rows[0], rows[-1] + 1) if rows else (0, 0)
        cols = [col for cells in self.cells.values() for col in cells]
        dim = pack("<IIHHH", first_row, end_row, min(cols, default=0), max(cols, default=-1) + 1, 0)
        blocks = [[] for _ in range((end_row - first_row + 31) // 32)]
        for row in rows:
            entries = self.cells.get(row, {})
            cells = b"".join(self._encode_cell(group, recalc) for _, group in sorted(entries.items()))
            header = self.rows.get(row, pack("<H5HI", row, 0, 0, 0x80FF, 0, 0, 0x100))
            header = header[:2] + pack("<HH", min(entries, default=0), max(entries, default=-1) + 1) + header[6:]
            blocks[(row - first_row) // 32].append((_record(_ROW, header), cells))

        table, rel = [], []
        table_size = 0
        index_size = 20 + 4 * len(blocks)
        for block in blocks:
            headers = b"".join(header for header, _ in block)
            values = [cells for _, cells in block if cells]
            offsets = [len(headers) - len(block[0][0]), *(len(cells) for cells in values[:-1])] if values else []
            if any(offset > 0xFFFF for offset in offsets):
                break
            payload = headers + b"".join(values)
            rel.append(table_size + len(payload))
            db = _record(_DB_CELL, pack("<I", len(payload) if values else 0) +
                         b"".join(pack("<H", offset) for offset in offsets))
            table.extend((payload, db))
            table_size += len(payload) + len(db)
        else:
            offsets = None
        if offsets is not None:
            # У строки с длинными формулами смещение может превышать предел DBCell.
            table = [b"".join(header + cells for header, cells in block) for block in blocks]
            index_size = 0

        overrides = {col: width for col, width in self.cols.items()
                     if col not in self.sheet.colinfo_map or width != self.sheet.colinfo_map[col].width}
        prefix, suffix = [], []
        before_table = True
        default_width_pos = 0
        skip_cell_data = False
        for _, code, data, depth in self.records[1:]:
            if depth == 1:
                if code in _CELL_CODES | {_ROW, _DB_CELL, _INDEX, biff.XL_MULRK, biff.XL_MULBLANK}:
                    skip_cell_data = code in _CELL_CODES
                    continue
                if skip_cell_data and code in {_CONTINUE, biff.XL_STRING, *_GROUP_CODES}:
                    continue
                skip_cell_data = False
                if code == _COL_INFO and overrides:
                    continue
                if code == _DEFAULT_WIDTH:
                    default_width_pos = absolute + len(self.bof) + index_size + sum(map(len, prefix))
                if code == _DIMENSIONS:
                    if overrides:
                        prefix.extend(self.column_records(overrides))
                    prefix.append(_record(code, dim))
                    before_table = False
                    continue
            (prefix if before_table else suffix).append(_record(code, data))
        if before_table:
            suffix = prefix[-1:]
            prefix[-1:] = [_record(_DIMENSIONS, dim)]
        index = b""
        if index_size:
            table_start = absolute + len(self.bof) + index_size + sum(map(len, prefix))
            index = _record(_INDEX, pack("<4I", 0, first_row, end_row, default_width_pos) +
                            b"".join(pack("<I", table_start + offset) for offset in rel))
        return b"".join((self.bof, index, *prefix, *table, *suffix))

    @property
    def bof(self):
        return _record(*self.records[0][1:3])

    @staticmethod
    def _encode_cell(group, recalc):
        code, data = group[0]
        if recalc and code == _FORMULA:
            flags, = unpack_from("<H", data, 14)
            return _record(code, data[:14] + pack("<H", flags | 1) + data[16:]) + b"".join(
                _record(code, data) for code, data in group[1:])
        return b"".join(_record(code, data) for code, data in group)


def _shift_index(data, shift):
    return data[:12] + b"".join(pack("<I", pos + shift if pos else 0) for pos, in iter_unpack("<I", data[12:]))


def _sector_chain(sectors, first):
    seen = set()
    while first >= 0:
        if first in seen or first >= len(sectors):
            raise ValueError("Повреждена цепочка секторов XLS.")
        seen.add(first)
        yield first
        first = sectors[first]


def _replace_workbook(compound, stream):
    """Обновить поток Workbook, сохранив свойства и остальные потоки OLE2."""
    if compound is None or compound.sec_size != 512 or len(compound.mem) % 512:
        return None
    node = next((item for item in compound.dirlist
                 if item.parent == 0 and item.etype == 2 and item.name in {"Workbook", "Book"}), None)
    if node is None or node.tot_size < compound.min_size_std_stream:
        return None
    result = bytearray(compound.mem)
    chain = list(_sector_chain(compound.SAT, node.first_SID))
    directory = list(_sector_chain(compound.SAT, compound.dir_first_sec_sid))
    directory_sector, entry = divmod(node.DID, 4)
    size_field = 512 * (directory[directory_sector] + 1) + entry * 128 + 120
    required = (len(stream) + 511) // 512
    if required <= len(chain):
        # Сохраняем длину цепочки FAT при уменьшении потока.
        pack_into("<Q", result, size_field, max(node.tot_size, len(stream)))
        padded = stream.ljust(len(chain) * 512, b"\x00")
    else:
        padded = stream.ljust(required * 512, b"\x00")
        current = compound.mem_data_secs
        chain.extend(range(current, current + required - len(chain)))
        data_sectors = chain[-1] + 1
        fats, difats = 0, 0
        while True:
            new_fats = (data_sectors + fats + difats + 127) // 128
            new_difats = max(0, (new_fats - 109 + 126) // 127)
            if (new_fats, new_difats) == (fats, difats):
                break
            fats, difats = new_fats, new_difats
        fat_ids = list(range(data_sectors, data_sectors + fats))
        difat_ids = list(range(data_sectors + fats, data_sectors + fats + difats))
        fat = compound.SAT[:current] + [-1] * (fats * 128 - current)
        for sector, kind in enumerate(compound.seen):
            if kind in {1, 2}:  # старые DIFAT и FAT
                fat[sector] = -1
        for sector, next_sector in zip(chain, [*chain[1:], -2]):
            fat[sector] = next_sector
        for sector in fat_ids:
            fat[sector] = -3
        for sector in difat_ids:
            fat[sector] = -4
        pack_into("<I", result, 44, fats)
        pack_into("<iI", result, 68, difat_ids[0] if difat_ids else -2, difats)
        first_fats = fat_ids[:109]
        pack_into("<109i", result, 76, *first_fats, *([-1] * (109 - len(first_fats))))
        pack_into("<Q", result, size_field, len(stream))
        result.extend(b"\x00" * ((data_sectors - current) * 512))
        for index in range(0, len(fat), 128):
            result.extend(pack("<128i", *fat[index:index + 128]))
        for index, next_sector in enumerate([*difat_ids[1:], -2] if difats else []):
            part = fat_ids[109 + index * 127:109 + (index + 1) * 127]
            result.extend(pack("<128i", *part, *([-1] * (127 - len(part))), next_sector))
    for block, sector in enumerate(chain):
        start = 512 * (sector + 1)
        result[start:start + 512] = padded[block * 512:(block + 1) * 512]
    return result


class XlsGrid:
    limits = LIMITS
    can_insert = False

    def __init__(self, path, parse_input):
        self.parse_input = parse_input
        self.book = None
        try:
            raw = path.read_bytes()
            self.compound = CompDoc(raw, logfile=StringIO()) if raw.startswith(SIGNATURE) else None
            self.book = xlrd.open_workbook(file_contents=raw, formatting_info=True, on_demand=True,
                                          ragged_rows=True, logfile=StringIO())
            if self.book.biff_version != 80:
                raise ValueError("Поддерживается XLS Excel 97–2003 (BIFF8).")
            mem, base, size = self.book.mem, self.book.base, self.book.stream_len
            stream = mem[base:base + size]
            self.globals = list(_records(stream, substream=True))
            self.parts = {}
            self.sheets = {}
            self.sheet_indexes = {}
            for index, (_, _, data, _) in enumerate(item for item in self.globals if item[1] == _BOUND_SHEET):
                pos, = unpack_from("<I", data)
                records = list(_records(stream, pos, substream=True))
                if data[5] == 0:
                    sheet = self.book.sheet_by_index(len(self.sheets))
                    part = self.sheets[sheet.name] = _Sheet(sheet, records)
                    self.sheet_indexes[sheet.name.casefold()] = index
                else:
                    part = records
                self.parts[pos] = part
            self.strings = {value: index for index, value in enumerate(self.book._sharedstrings)
                            if index not in self.book._rich_text_runlist_map}
            self.string_count = len(self.book._sharedstrings)
        except (AssertionError, CompDocError, IndexError, StructError, UnicodeError, xlrd.XLRDError) as exc:
            raise ValueError("Не удалось прочитать XLS. Проверьте формат файла и защиту паролем.") from exc
        finally:
            if self.book is not None:
                self.book.release_resources()

        self.new_strings = _StringTable("utf-8")
        self.string_delta = 0
        self.fonts = [data for _, code, data, _ in self.globals if code == biff.XL_FONT]
        self.fonts[4:4] = [None]
        self.styles = [data for _, code, data, _ in self.globals if code == biff.XL_XF]
        self.formats = {key: fmt.format_str for key, fmt in self.book.format_map.items()}
        self.new_formats = {}
        self.colours = self.book.colour_map.copy()
        self.used_colours = set(self.book.colour_indexes_used) | set(range(8))
        self.palette_changed = False
        self.format_cache = {}
        self.refs = list(self.book._externsheet_info)
        self.internal_ref = self.book._supbook_locals_inx
        self.recalc = False

    def dimensions(self, name):
        sheet = self.sheets[name]
        return sheet.row_count, sheet.col_count

    def width(self, name, col):
        width = self.sheets[name].sheet.computed_column_width(col - 1)
        return self.sheets[name].cols.get(col - 1, width) / 256

    def xf_index(self, sheet, row, col, group):
        if group:
            return unpack_from("<H", group[0][1], 4)[0]
        row_info = sheet.sheet.rowinfo_map.get(row)
        col_info = sheet.sheet.colinfo_map.get(col)
        if row_info is not None and row_info.has_default_xf_index:
            return row_info.xf_index
        if col_info is not None and col_info.xf_index != 0xFFF:
            return col_info.xf_index
        return 15

    def cell(self, name, row, col):
        sheet = self.sheets[name]
        row, col = row - 1, col - 1
        group = sheet.cell_records(row, col)
        xf = self.styles[self.xf_index(sheet, row, col, group)]
        font, number = unpack_from("<HH", xf)
        _, options, _, weight = unpack_from("<4H", self.fonts[font])
        value = sheet.overrides.get((row, col))
        if value is None:
            value = self._original_value(sheet, row, col, group)
        return dict(value=value, bold=weight >= 700 or bool(options & 1), italic=bool(options & 2),
                    underline=bool(self.fonts[font][10]), wrap=bool(xf[6] & 8),
                    align=(_ALIGN + ("general",) * 4)[xf[6] & 7], number_format=self.formats.get(number, ""))

    def _original_value(self, sheet, row, col, group):
        if not group:
            return ""
        code, data = group[0]
        if code == _FORMULA:
            if data[22:23] == b"\x01" and len(data) == 27:
                anchor = unpack_from("<HH", data, 23)
                code, payload = sheet.formula_groups.get(anchor, (None, b""))
                if code == biff.XL_SHRFMLA:
                    return _formula_text(self.book, payload, row, col, FMLA_TYPE_SHARED, 10)
                if code == biff.XL_ARRAY:
                    return _formula_text(self.book, payload, row, col, FMLA_TYPE_ARRAY, 14)
                return "[формула Excel]"
            if data[22:23] == b"\x02":
                return "[таблица подстановки Excel]"
            return _formula_text(self.book, data, row, col, FMLA_TYPE_CELL, 22)
        if row >= sheet.sheet.nrows or col >= sheet.sheet.row_len(row):
            return ""
        cell = sheet.sheet.cell(row, col)
        if cell.ctype == xlrd.XL_CELL_BOOLEAN:
            return "TRUE" if cell.value else "FALSE"
        if cell.ctype == xlrd.XL_CELL_DATE:
            try:
                value = xlrd.xldate_as_datetime(cell.value, self.book.datemode)
                return value.isoformat() if value.time() != datetime.min.time() else value.date().isoformat()
            except (OverflowError, ValueError):
                pass
        if cell.ctype == xlrd.XL_CELL_ERROR:
            return xlrd.error_text_from_code.get(cell.value, "#ERROR!")
        if cell.ctype in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE) and isfinite(cell.value) and int(cell.value) == cell.value:
            return int(cell.value)
        return cell.value

    def values(self):
        """Ячейки со значениями для шаблонов с адресами Лист!A1."""
        for name, sheet in self.sheets.items():
            for row, cells in sheet.cells.items():
                for col, group in cells.items():
                    if group[0][0] != _FORMULA and self._editable_position(sheet, row, col):
                        yield f"{name}!{_addr(row + 1, col + 1)}", str(self._original_value(sheet, row, col, group))

    @staticmethod
    def _editable_position(sheet, row, col):
        return not any(top <= row < bottom and left <= col < right and (row, col) != (top, left)
                       for top, bottom, left, right in sheet.sheet.merged_cells)

    def set_cell(self, name, row, col, value, value_type):
        sheet = self.sheets[name]
        row, col = row - 1, col - 1
        group = sheet.cell_records(row, col)
        if not self._editable_position(sheet, row, col):
            raise ValueError("Ячейка входит в объединённый диапазон.")
        if group and group[0][0] == _FORMULA and (group[0][1][22:23] in {b"\x01", b"\x02"} or
                                                 (row, col) in sheet.formula_groups):
            raise ValueError("Ячейка входит в общую формулу, формулу массива или таблицу подстановки.")

        kind, display = self.parse_input(value, value_type)
        xf = self.xf_index(sheet, row, col, group)
        if kind == "text":
            if len(display.encode("utf-16-le")) // 2 > 32_767:
                raise ValueError("В ячейке XLS допускается до 32 767 символов UTF-16.")
            string = self.strings.get(display)
            if string is None:
                string = self.string_count + self.new_strings.add_str(display)
            code, payload = biff.XL_LABELSST, pack("<I", string)
        elif kind == "formula":
            code, payload = _FORMULA, b"\x03\x00\x00\x00\x00\x00\xff\xff" + pack("<HI", 1, 0) + self._compile(display[1:])
        elif kind == "bool":
            display = display.upper()
            code, payload = biff.XL_BOOLERR, pack("<BB", display == "TRUE", 0)
        elif kind in {"number", "date"}:
            if kind == "date":
                date = datetime.fromisoformat(display)
                epoch = MAC_EPOCH if self.book.datemode else WINDOWS_EPOCH
                if date.tzinfo is not None:
                    raise ValueError("В формате XLS дата не может содержать часовой пояс.")
                number = to_excel(date, epoch)
                num_format = self.formats.get(unpack_from("<H", self.styles[xf], 2)[0], "")
                if not is_date_format(num_format):
                    xf = self._style(xf, {"number_format": "yyyy-mm-dd" if "T" not in display else "yyyy-mm-dd hh:mm:ss"})
            else:
                number = float(display)
                if not isfinite(number):
                    raise ValueError("Число выходит за пределы формата XLS.")
            code, payload = biff.XL_NUMBER, pack("<d", number)
        else:
            code, payload = biff.XL_BLANK, b""
        self.string_delta += (code == biff.XL_LABELSST) - bool(group and group[0][0] == biff.XL_LABELSST)
        sheet.put(row, col, [(code, pack("<HHH", row, col, xf) + payload)])
        sheet.overrides[row, col] = display
        self.recalc = True

    def _sheet_number(self, name):
        index = self.sheet_indexes.get(name.casefold().replace("''", "'"))
        return int(name) if index is None and name.isdigit() else index

    def _compile(self, expression):
        try:
            formula = xlwt.Formula(expression)
            # Парсер xlwt допускает завершение выражения перед лишней скобкой или запятой.
            formula._Formula__parser.match(ExcelFormulaParser.EOF)
            refs, external = formula.get_references()
            if external:
                raise ValueError("Надстройки Excel в новых формулах XLS не поддерживаются.")
            sup = self.internal_ref if self.internal_ref is not None else self.book._supbook_count
            updated_refs = self.refs.copy()
            patches = []
            for first, last, offset in refs:
                first, last = self._sheet_number(first), self._sheet_number(last)
                if first is None or last is None or not 0 <= first <= last < len(self.parts):
                    raise ValueError("Некорректная ссылка на лист.")
                ref = sup, first, last
                if ref not in updated_refs:
                    updated_refs.append(ref)
                patches.append((offset, updated_refs.index(ref)))
            formula.patch_references(patches)
            rpn = formula.rpn()
        except Exception as exc:
            # xlwt поднимает также обычный Exception для неизвестной функции и неверного адреса.
            raise ValueError("Не удалось записать формулу XLS. Проверьте выражение и ссылки на листы.") from exc
        if len(rpn) > 8224 - 20:
            raise ValueError("Формула слишком длинная для XLS.")
        if refs:
            self.internal_ref = sup
            self.refs = updated_refs
        return rpn

    def _colour(self, value):
        rgb = tuple(bytes.fromhex(value.lstrip("#")))
        for index in range(8, 64):
            if self.colours[index] == rgb:
                self.used_colours.add(index)
                return index
        free = next((index for index in range(63, 7, -1) if index not in self.used_colours), None)
        if free is None:
            raise ValueError("В палитре XLS закончились свободные цвета.")
        self.used_colours.add(free)
        self.colours[free] = rgb
        self.palette_changed = True
        return free

    def _style(self, index, rules):
        key = index, tuple(sorted(rules.items()))
        if key in self.format_cache:
            return self.format_cache[key]
        xf = bytearray(self.styles[index])
        if xf[4] & 4:
            # Создаём формат ячейки из формата стиля, сохраняя его индекс как родительский.
            pack_into("<H", xf, 4, (index << 4) | (xf[4] & 3))
            xf[9] ^= 0xFC
        font, = unpack_from("<H", xf)
        if rules.keys() & {"bold", "italic", "underline", "color", "font_size"}:
            raw = bytearray(self.fonts[font])
            for field, bit in (("bold", 1), ("italic", 2), ("underline", 4)):
                if field in rules:
                    raw[2] = (raw[2] & ~bit) | (bit if rules[field] else 0)
            if "bold" in rules:
                pack_into("<H", raw, 6, 700 if rules["bold"] else 400)
            if "underline" in rules:
                raw[10] = 1 if rules["underline"] else 0
            if "color" in rules:
                pack_into("<H", raw, 4, self._colour(rules["color"]))
            if "font_size" in rules:
                pack_into("<H", raw, 0, round(float(rules["font_size"]) * 20))
            if raw not in self.fonts:
                if len(self.fonts) >= 1024:
                    raise ValueError("В книге XLS слишком много шрифтов.")
                self.fonts.append(bytes(raw))
            pack_into("<H", xf, 0, self.fonts.index(raw))
            xf[9] |= 0x08
        if "align" in rules:
            xf[6] = (xf[6] & ~7) | _ALIGN.index(rules["align"])
        if "wrap" in rules:
            xf[6] = (xf[6] & ~8) | (8 if rules["wrap"] else 0)
        if "align" in rules or "wrap" in rules:
            xf[9] |= 0x10
        if "fill" in rules:
            xf[17] = (xf[17] & 3) | 4
            xf[18] = (xf[18] & 0x80) | self._colour(rules["fill"])
            xf[9] |= 0x40
        if "number_format" in rules:
            fmt = rules["number_format"] or "General"
            number = next((number for number, label in self.formats.items() if label == fmt), None)
            if number is None:
                if len(fmt.encode("utf-16-le")) // 2 > 255:
                    raise ValueError("Числовой формат XLS не может быть длиннее 255 символов.")
                number = next((num for num in range(164, 65536) if num not in self.formats), None)
                if number is None:
                    raise ValueError("В книге XLS слишком много числовых форматов.")
                self.new_formats[number] = self.formats[number] = fmt
            pack_into("<H", xf, 2, number)
            xf[9] |= 4
        if xf not in self.styles:
            if len(self.styles) >= 4050:
                raise ValueError("В книге XLS слишком много форматов ячеек.")
            self.styles.append(bytes(xf))
        result = self.styles.index(xf)
        self.format_cache[key] = result
        return result

    def format_range(self, name, row, col, end_row, end_col, rules):
        sheet = self.sheets[name]
        updates = []
        for r in range(row - 1, end_row):
            for c in range(col - 1, end_col):
                if self._editable_position(sheet, r, c):
                    group = sheet.cell_records(r, c)
                    old = self.xf_index(sheet, r, c, group)
                    style = self._style(old, rules)
                    code, data = group[0] if group else (biff.XL_BLANK, pack("<HHH", r, c, old))
                    updates.append((r, c, [(code, data[:4] + pack("<H", style) + data[6:]), *(group or [])[1:]]))
        for r, c, group in updates:
            sheet.put(r, c, group)

    def insert(self, name, axis, first, count):
        raise ValueError("Вставка строк и столбцов в XLS недоступна.")

    def set_width(self, name, col, width):
        sheet = self.sheets[name]
        sheet.cols[col - 1] = max(1, round(width * 256))
        sheet.col_count = max(sheet.col_count, col)
        sheet.changed = True

    def _global_records(self):
        records = self.globals
        additions = {}
        for code, payloads in ((biff.XL_FONT, [data for data in self.fonts[len(self.book.font_list):]]),
                               (biff.XL_XF, self.styles[len(self.book.xf_list):])):
            if payloads:
                last = max(index for index, item in enumerate(records) if item[1] == code)
                additions[last] = [(code, item) for item in payloads]
        if self.new_formats:
            limit = min(index for index, item in enumerate(records) if item[1] == biff.XL_XF) - 1
            additions.setdefault(limit, []).extend(
                (biff.XL_FORMAT, BIFFRecords.NumberFormatRecord(key, label).get()[4:])
                for key, label in self.new_formats.items())
        if self.palette_changed:
            palette = pack("<H", 56) + b"".join(bytes((*self.colours[index], 0)) for index in range(8, 64))
            if not any(code == _PALETTE for _, code, _, _ in records):
                after = max(index for index, item in enumerate(records)
                            if item[1] in {biff.XL_XF, biff.XL_STYLE, _STYLE_EXT})
                additions.setdefault(after, []).append((_PALETTE, palette))
        if self.refs != self.book._externsheet_info:
            index = next((i for i, item in enumerate(records) if item[1] == _EXTERN_SHEET), None)
            after = (index - 1 if index is not None else
                     max(i for i, item in enumerate(records) if item[1] in {_SUP_BOOK, _BOUND_SHEET, 0x008C}))
            pending = additions.setdefault(after, [])
            if self.book._supbook_locals_inx is None:
                pending.append((_SUP_BOOK, pack("<HH", len(self.parts), 0x0401)))
            pending.extend((code, data) for _, code, data, _ in
                           _records(BIFFRecords.ExternSheetRecord(self.refs).get()))

        sst_add = list(_records(self.new_strings.get_biff_record()))
        _, new_unique = unpack_from("<II", sst_add[0][2])
        sst_index = next((i for i, item in enumerate(records) if item[1] == _SST), None)
        ext_index = next((i for i, item in enumerate(records) if item[1] == _EXT_SST), None)
        if new_unique and sst_index is None:
            before = ext_index if ext_index is not None else len(records) - 1
            additions.setdefault(before - 1, []).extend((code, data) for _, code, data, _ in sst_add)
        output = []
        index = 0
        while index < len(records):
            _, code, data, _ = records[index]
            if (code == _RECALC_ID and self.recalc) or code == _EXT_SST:
                pass
            elif code == _EXTERN_SHEET and self.refs != self.book._externsheet_info:
                index = _continued(records, index)
                continue
            elif code == _SST:
                total, unique = unpack_from("<II", data)
                end = _continued(records, index)
                counts = pack("<II", max(total + self.string_delta, unique + new_unique), unique + new_unique)
                if not unique and new_unique:
                    output.append((code, counts + sst_add[0][2][8:]))
                    output.extend(item[1:3] for item in sst_add[1:])
                else:
                    output.append((code, counts + data[8:]))
                    output.extend(item[1:3] for item in records[index + 1:end])
                    if new_unique:
                        output.extend((_CONTINUE, extra[8:] if kind == _SST else extra)
                                      for _, kind, extra, _ in sst_add)
                index = end
                continue
            else:
                if code == _PALETTE and self.palette_changed:
                    data = palette
                if code == _XF_CRC and len(self.styles) != len(self.book.xf_list):
                    data = data[:14] + pack("<HI", len(self.styles), _xf_checksum(self.styles))
                output.append((code, data))
            output.extend(additions.get(index, ()))
            index += 1

        sst_index = next((i for i, item in enumerate(output) if item[0] == _SST), None)
        if sst_index is not None:
            position = sum(len(data) + 4 for _, data in output[:sst_index])
            pieces = []
            end = sst_index
            while end < len(output) and output[end][0] in {_SST, _CONTINUE}:
                data = output[end][1]
                pieces.append((position, data))
                position += len(data) + 4
                end += 1
            output.insert(end, (_EXT_SST, _sst_index(pieces)))
        return output

    def save(self, path):
        if self.compound and any(item.etype not in {0, 5} and
                                 (item.etype != 2 or item.name not in _STANDARD_STREAMS)
                                 for item in self.compound.dirlist):
            raise ValueError("Нельзя сохранить книгу XLS с макросами, подписью или вложенными файлами.")
        records = self._global_records()
        absolute = sum(len(data) + 4 for _, data in records)
        sheet_positions = {}
        parts = []
        for old_pos, sheet in sorted(self.parts.items()):
            sheet_positions[old_pos] = absolute
            if isinstance(sheet, _Sheet):
                part = sheet.write(absolute, recalc=self.recalc and any(
                    group[0][0] == _FORMULA for cells in sheet.cells.values() for group in cells.values()))
            else:
                part = b"".join(_record(code, data) for _, code, data, _ in sheet)
            parts.append(part)
            absolute += len(part)
        header = []
        for code, data in records:
            if code == _BOUND_SHEET:
                data = pack("<I", sheet_positions[unpack_from("<I", data)[0]]) + data[4:]
            header.append(_record(code, data))
        stream = b"".join((*header, *parts))
        compound = _replace_workbook(self.compound, stream)
        if compound is not None:
            path.write_bytes(compound)
        else:
            with path.open("wb") as output:
                CompoundDoc.XlsDoc().save(output, stream)
