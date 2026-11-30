"""Адресное редактирование текста в копиях DOCX и ODT."""

from bisect import bisect_right
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import partial
from pathlib import Path
import re
import tempfile
from typing import Callable
from zipfile import ZipFile

from lxml import etree


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_ODT_PART = "content.xml"
_DOCX_PART = "word/document.xml"
_ODT_SPECIAL = re.compile(r"[\n\t]| +")


@dataclass(frozen=True)
class _Slot:
    text: str
    write: Callable[[str], None]


def _docx_replace(node, text):
    """Заменить текст внутри того же форматированного фрагмента (w:r)."""
    parent = node.getparent()
    index = parent.index(node)
    parts = re.split(r"([\t\n])", text)
    for part in parts:
        if not part:
            continue
        if part == "\t":
            replacement = etree.Element(_W + "tab")
        elif part == "\n":
            replacement = etree.Element(_W + "br")
        else:
            replacement = etree.Element(_W + "t")
            replacement.text = part
            replacement.set(_XML_SPACE, "preserve")
        parent.insert(index, replacement)
        index += 1
    parent.remove(node)


def _docx_slots(paragraph):
    for node in paragraph.iterdescendants():
        if not isinstance(node.tag, str):
            continue
        if next(node.iterancestors(_W + "p"), None) is not paragraph:
            continue
        if node.tag == _W + "t" and node.text:
            yield _Slot(node.text, partial(_docx_replace, node))
        elif node.tag == _W + "tab":
            yield _Slot("\t", partial(_docx_replace, node))
        elif node.tag == _W + "br" and node.get(_W + "type", "textWrapping") == "textWrapping":
            yield _Slot("\n", partial(_docx_replace, node))


def _odt_insert(parent, index, text):
    """Вставить текст с явными пробелами, табуляцией и переносами ODT."""
    previous = parent[index - 1] if index else None
    for part in re.split(r"([\t\n]| +)", text):
        if not part:
            continue
        if _ODT_SPECIAL.fullmatch(part):
            if part == "\t":
                previous = etree.Element(_TEXT + "tab")
            elif part == "\n":
                previous = etree.Element(_TEXT + "line-break")
            else:
                previous = etree.Element(_TEXT + "s")
                if len(part) > 1:
                    previous.set(_TEXT + "c", str(len(part)))
            parent.insert(index, previous)
            index += 1
        elif previous is None:
            parent.text = (parent.text or "") + part
        else:
            previous.tail = (previous.tail or "") + part


def _odt_replace_text(node, text, *, tail=False):
    if tail:
        parent = node.getparent()
        node.tail = None
        _odt_insert(parent, parent.index(node) + 1, text)
    else:
        node.text = None
        _odt_insert(node, 0, text)


def _odt_replace_control(node, text):
    parent = node.getparent()
    index = parent.index(node)
    tail = node.tail or ""
    parent.remove(node)
    _odt_insert(parent, index, text + tail)


def _odt_slots(node):
    if node.text:
        yield _Slot(node.text, partial(_odt_replace_text, node))
    for child in node:
        if child.tag in (_TEXT + "span", _TEXT + "a", _TEXT + "meta"):
            yield from _odt_slots(child)
        elif child.tag == _TEXT + "s":
            text = " " * int(child.get(_TEXT + "c", "1"))
            yield _Slot(text, partial(_odt_replace_control, child))
        elif child.tag == _TEXT + "tab":
            yield _Slot("\t", partial(_odt_replace_control, child))
        elif child.tag == _TEXT + "line-break":
            yield _Slot("\n", partial(_odt_replace_control, child))
        if child.tail:
            yield _Slot(child.tail, partial(_odt_replace_text, child, tail=True))


def _location_number(first, count):
    return str(first) if count == 1 else f"{first}–{first + count - 1}"


def _paragraph_nodes(root, *, odt):
    if odt:
        paragraph_tags = (_TEXT + "p", _TEXT + "h")
        table_tag, row_tag, cell_tag = (_TABLE + tag for tag in ("table", "table-row", "table-cell"))
    else:
        paragraph_tags = (_W + "p",)
        table_tag, row_tag, cell_tag = (_W + tag for tag in ("tbl", "tr", "tc"))

    counters = {}

    def count(key, increment=1):
        value = counters.get(key, 1)
        counters[key] = value + increment
        return value

    def walk(parent, location=""):
        for node in parent:
            if node.tag == table_tag:
                table = count("table")
                yield from walk(node, f"Таблица {table} / ")
            elif node.tag == row_tag:
                repeat = int(node.get(_TABLE + "number-rows-repeated", "1"))
                row = count((location, "row"), repeat)
                row_number = _location_number(row, repeat)
                if not odt:
                    grid_before = node.find(f"{_W}trPr/{_W}gridBefore")
                    if grid_before is not None:
                        counters[(f"{location}строка {row_number} / ", "cell")] = (
                            int(grid_before.get(_W + "val", "0")) + 1
                        )
                yield from walk(node, f"{location}строка {row_number} / ")
            elif node.tag in (cell_tag, _TABLE + "covered-table-cell"):
                repeat = int(node.get(_TABLE + "number-columns-repeated", "1"))
                grid_span = None if odt else node.find(f"{_W}tcPr/{_W}gridSpan")
                width = repeat if grid_span is None else int(grid_span.get(_W + "val", "1"))
                cell = count((location, "cell"), width)
                yield from walk(node, f"{location}ячейка {_location_number(cell, repeat)} / ")
            elif node.tag in paragraph_tags:
                number = count((location, "paragraph"))
                caption = "абзац" if location else "Абзац"
                key = f"{location}{caption} {number}"
                yield key, node
                yield from walk(node, key + " / ")
            else:
                yield from walk(node, location)

    return walk(root)


def _paragraphs(root, *, odt):
    slots = _odt_slots if odt else _docx_slots
    return ((key, list(slots(node))) for key, node in _paragraph_nodes(root, odt=odt))


def _read(archive, path):
    suffix = Path(path).suffix.lower()
    if suffix not in (".docx", ".odt"):
        raise ValueError(f"Неподдерживаемый формат документа: {suffix}")
    part = _ODT_PART if suffix == ".odt" else _DOCX_PART
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.fromstring(archive.read(part), parser)
    body = root.find(f"{_OFFICE}body/{_OFFICE}text" if suffix == ".odt" else _W + "body")
    if body is None:
        raise ValueError("В документе отсутствует текстовая часть")
    return part, root, dict(_paragraphs(body, odt=suffix == ".odt"))


def _text(slots):
    return "".join(slot.text for slot in slots)


def inspect_file(path) -> dict[str, str]:
    """Прочитать непустые текстовые абзацы основного содержимого."""
    with ZipFile(path) as archive:
        _, _, paragraphs = _read(archive, path)
    return {key: text for key, slots in paragraphs.items() if (text := _text(slots))}


def _replace(slots, new_text):
    """Сохранить оформление неизменённых символов и начала заменяемого текста."""
    old_text = _text(slots)
    if old_text == new_text:
        return
    boundaries = [0]
    for slot in slots:
        boundaries.append(boundaries[-1] + len(slot.text))
    result = [""] * len(slots)
    for operation, start, end, new_start, new_end in SequenceMatcher(
        None, old_text, new_text, autojunk=False
    ).get_opcodes():
        index = min(bisect_right(boundaries, start) - 1, len(slots) - 1)
        if operation == "equal":
            while start < end:
                limit = min(end, boundaries[index + 1])
                result[index] += old_text[start:limit]
                index += 1
                start = limit
        elif new_start < new_end:
            result[index] += new_text[new_start:new_end]
    for slot, value in reversed(list(zip(slots, result))):
        if slot.text != value:
            slot.write(value)


def write_file(source, destination, changes: dict[str, str]) -> None:
    """Сохранить копию с изменениями по ключам из inspect_file."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve() or (
        destination.exists() and source.samefile(destination)
    ):
        raise ValueError("Выберите отдельный файл для исправленной копии")

    with ZipFile(source) as archive:
        part, root, paragraphs = _read(archive, source)
        modified = False
        for key, text in changes.items():
            slots = paragraphs.get(key)
            if not slots:
                raise ValueError(f"Абзац отсутствует в документе: {key}")
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            if text != _text(slots):
                _replace(slots, text)
                modified = True

        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            with ZipFile(temporary, "w") as output:
                output.comment = archive.comment
                for entry in archive.infolist():
                    data = archive.read(entry)
                    if entry.filename == part and modified:
                        data = etree.tostring(root.getroottree(), encoding="UTF-8", xml_declaration=True)
                    output.writestr(entry, data)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
