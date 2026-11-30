"""Адресные правки текста и оформления DOCX и ODT для редактора документа."""

from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile

from lxml import etree

from .word import (
    _DOCX_PART, _ODT_PART, _OFFICE, _TABLE, _TEXT, _W,
    _docx_replace, _odt_insert, _odt_replace_control, _odt_replace_text, _paragraph_nodes,
)

_STYLE = "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}"
_FO = "{urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0}"
_ALIGN = {"left", "center", "right", "justify"}
_STYLE_KEYS = ("bold", "italic", "underline", "size", "family")
_DEFAULT = dict.fromkeys(_STYLE_KEYS, False) | {"size": None, "family": None}


@dataclass(frozen=True)
class _Slot:
    node: etree._Element
    text: str
    tail: bool = False

    @property
    def container(self):
        return self.node.getparent() if self.tail else self.node


def _docx_slots(paragraph):
    for node in paragraph.iterdescendants(_W + "t", _W + "tab", _W + "br", _W + "cr"):
        if next(node.iterancestors(_W + "p"), None) is not paragraph:
            continue
        if node.getparent().tag != _W + "r":
            continue
        if node.tag == _W + "t" and node.text:
            yield _Slot(node, node.text)
        elif node.tag == _W + "tab":
            yield _Slot(node, "\t")
        elif node.tag == _W + "cr" or (
            node.tag == _W + "br" and node.get(_W + "type", "textWrapping") == "textWrapping"
        ):
            yield _Slot(node, "\n")


def _odt_slots(node):
    if node.text:
        yield _Slot(node, node.text)
    for child in node:
        if child.tag in (_TEXT + "span", _TEXT + "a", _TEXT + "meta"):
            yield from _odt_slots(child)
        elif child.tag == _TEXT + "s":
            yield _Slot(child, " " * int(child.get(_TEXT + "c", "1")))
        elif child.tag == _TEXT + "tab":
            yield _Slot(child, "\t")
        elif child.tag == _TEXT + "line-break":
            yield _Slot(child, "\n")
        if child.tail:
            yield _Slot(child, child.tail, tail=True)


def _parse(archive, name):
    return etree.fromstring(archive.read(name), etree.XMLParser(resolve_entities=False, no_network=True))


def _child(parent, tag, *, first=False):
    node = parent.find(tag)
    if node is None:
        node = etree.Element(tag)
        parent.insert(0 if first else len(parent), node)
    return node


def _attr(node, name, default=None):
    return default if node is None else node.get(name, default)


def _docx_style_values(properties):
    if properties is None:
        return {}
    values = {}
    for key, tag in (("bold", "b"), ("italic", "i"), ("underline", "u")):
        flag = properties.find(_W + tag)
        if flag is not None:
            values[key] = flag.get(_W + "val", "true") not in {"false", "off", "0", "none"}
    size = _attr(properties.find(_W + "sz"), _W + "val")
    if size and size.isdigit():
        values["size"] = int(size) / 2
    fonts = properties.find(_W + "rFonts")
    family = _attr(fonts, _W + "hAnsi") or _attr(fonts, _W + "ascii")
    if family:
        values["family"] = family
    return values


def _odt_style_values(properties, fonts):
    if properties is None:
        return {}
    values = {}
    for key, attr, enabled in (
        ("bold", _FO + "font-weight", "bold"),
        ("italic", _FO + "font-style", "italic"),
    ):
        if attr in properties.attrib:
            values[key] = properties.get(attr) in {enabled, "oblique"} if key == "italic" else properties.get(attr) == enabled
    if _STYLE + "text-underline-style" in properties.attrib:
        values["underline"] = properties.get(_STYLE + "text-underline-style") != "none"
    size = properties.get(_FO + "font-size", "")
    if re.fullmatch(r"\d+(?:\.\d+)?pt", size):
        values["size"] = float(size[:-2])
    font_name = properties.get(_STYLE + "font-name")
    family = fonts.get(font_name, font_name) or properties.get(_FO + "font-family")
    if family:
        values["family"] = family.strip("'\"")
    return values


def _set_docx_properties(properties, styles):
    for key, value in styles.items():
        if key in ("bold", "italic", "underline"):
            tag = {"bold": "b", "italic": "i", "underline": "u"}[key]
            flag = ("single" if value else "none") if key == "underline" else ("1" if value else "0")
            _child(properties, _W + tag).set(_W + "val", flag)
        elif key == "size":
            for size in ("sz", "szCs"):
                _child(properties, _W + size).set(_W + "val", str(round(value * 2)))
        elif key == "family":
            fonts = _child(properties, _W + "rFonts", first=True)
            for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
                fonts.attrib.pop(_W + attr, None)
            for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
                fonts.set(_W + attr, value)


def _set_odt_properties(properties, styles):
    for key, value in styles.items():
        if key == "bold":
            properties.set(_FO + "font-weight", "bold" if value else "normal")
        elif key == "italic":
            properties.set(_FO + "font-style", "italic" if value else "normal")
        elif key == "underline":
            properties.set(_STYLE + "text-underline-style", "solid" if value else "none")
            properties.set(_STYLE + "text-underline-type", "single" if value else "none")
        elif key == "size":
            properties.set(_FO + "font-size", f"{value:g}pt")
        elif key == "family":
            properties.attrib.pop(_STYLE + "font-name", None)
            properties.set(_FO + "font-family", value)


def _docx_format(slot, start, end, styles):
    node = slot.node
    run = node.getparent()
    parent = run.getparent()
    properties = run.find(_W + "rPr")
    before, middle, after = slot.text[:start], slot.text[start:end], slot.text[end:]
    following = list(node.itersiblings())
    position = run.index(node)
    has_prefix = bool(before or any(child is not properties for child in list(run)[:position]))

    def new_run(index):
        fragment = etree.Element(run.tag, attrib=run.attrib)
        if properties is not None:
            fragment.append(deepcopy(properties))
        parent.insert(index, fragment)
        return fragment

    selected = new_run(parent.index(run) + 1) if has_prefix else run
    if after or following:
        suffix = new_run(parent.index(selected) + 1)
        if after:
            placeholder = etree.SubElement(suffix, _W + "t")
            _docx_replace(placeholder, after)
        suffix.extend(following)
    if has_prefix:
        selected.append(deepcopy(node))
        _docx_replace(node, before)
        node = selected[-1]
    if middle != slot.text:
        _docx_replace(node, middle)
    _set_docx_properties(_child(selected, _W + "rPr", first=True), styles)


def _odt_format(slot, start, end, style):
    node = slot.node
    tail = ""
    if slot.tail:
        parent = node.getparent()
        index = parent.index(node) + 1
        node.tail = None
    elif node.tag in (_TEXT + "s", _TEXT + "tab", _TEXT + "line-break"):
        parent = node.getparent()
        index = parent.index(node)
        tail = node.tail or ""
        parent.remove(node)
    else:
        parent, index = node, 0
        node.text = None
    before = slot.text[:start]
    _odt_insert(parent, index, before)
    # Явные пробелы и переносы ODT добавляют отдельные дочерние узлы.
    index += len(re.findall(r"[\t\n]| +", before))
    span = etree.Element(_TEXT + "span", {_TEXT + "style-name": style})
    parent.insert(index, span)
    _odt_insert(span, 0, slot.text[start:end])
    _odt_insert(parent, index + 1, slot.text[end:] + tail)


def _replace_slot(slot, text, odt):
    if not odt:
        _docx_replace(slot.node, text)
    elif slot.tail or slot.node.tag not in (_TEXT + "s", _TEXT + "tab", _TEXT + "line-break"):
        _odt_replace_text(slot.node, text, tail=slot.tail)
    else:
        _odt_replace_control(slot.node, text)


def _positioned(slots):
    offset = 0
    for slot in slots:
        end = offset + len(slot.text)
        yield offset, end, slot
        offset = end


def _parts(slots, start, end):
    return [
        (slot, max(start - first, 0), min(end - first, last - first))
        for first, last, slot in _positioned(slots)
        if first < end and start < last
    ]


def _replace_text(paragraph, slots, start, end, text, odt):
    if start == end:
        for first, last, slot in _positioned(slots):
            if first <= start <= last:
                at = start - first
                _replace_slot(slot, slot.text[:at] + text + slot.text[at:], odt)
                return
        if odt:
            _odt_insert(paragraph, len(paragraph), text)
        else:
            run = etree.SubElement(paragraph, _W + "r")
            _docx_replace(etree.SubElement(run, _W + "t"), text)
        return
    parts = _parts(slots, start, end)
    for index in range(len(parts) - 1, -1, -1):
        slot, first, last = parts[index]
        _replace_slot(slot, slot.text[:first] + (text if index == 0 else "") + slot.text[last:], odt)


def _alignment(value):
    return {
        "both": "justify", "left": "left", "start": "left", "center": "center",
        "end": "right", "right": "right", "justify": "justify",
        "distribute": "justify",
    }.get(value)


def _table_coordinates(body, odt):
    table_tag, row_tag, cell_tag = (
        (_TABLE + "table", _TABLE + "table-row", _TABLE + "table-cell")
        if odt else (_W + "tbl", _W + "tr", _W + "tc")
    )
    coordinates = {}
    for table_id, table in enumerate(body.iter(table_tag)):
        parent = coordinates.get(next(table.iterancestors(cell_tag), None))
        row_index = 0
        vertical = {}
        for row in table.iterdescendants(row_tag):
            if next(row.iterancestors(table_tag)) is not table:
                continue
            before = row.find(f"{_W}trPr/{_W}gridBefore")
            column_index = int(_attr(before, _W + "val", "0"))
            for cell in row:
                if cell.tag not in (cell_tag, _TABLE + "covered-table-cell"):
                    continue
                info = {"table": (table_id, row_index, column_index)}
                if parent is not None:
                    info["table_parent"] = parent
                if odt:
                    info["colspan"] = int(cell.get(_TABLE + "number-columns-spanned", "1"))
                    info["rowspan"] = int(cell.get(_TABLE + "number-rows-spanned", "1"))
                    # Охваченные ячейки ODT занимают собственные позиции в XML.
                    width = int(cell.get(_TABLE + "number-columns-repeated", "1"))
                else:
                    span = cell.find(f"{_W}tcPr/{_W}gridSpan")
                    width = info["colspan"] = int(_attr(span, _W + "val", "1"))
                    info["rowspan"] = 1
                    merge = cell.find(f"{_W}tcPr/{_W}vMerge")
                    if merge is None:
                        vertical.pop(column_index, None)
                    elif _attr(merge, _W + "val") == "restart":
                        vertical[column_index] = info
                    elif column_index in vertical:
                        vertical[column_index]["rowspan"] += 1
                coordinates[cell] = info
                column_index += width
            row_index += int(row.get(_TABLE + "number-rows-repeated", "1"))
    return cell_tag, coordinates


class _Document:
    def __init__(self, archive, path):
        suffix = Path(path).suffix.lower()
        if suffix not in (".docx", ".odt"):
            raise ValueError(f"Неподдерживаемый формат документа: {suffix}")
        self.odt = suffix == ".odt"
        self.part = _ODT_PART if self.odt else _DOCX_PART
        self.root = _parse(archive, self.part)
        self.body = self.root.find(f"{_OFFICE}body/{_OFFICE}text" if self.odt else _W + "body")
        if self.body is None:
            raise ValueError("В документе отсутствует текстовая часть")
        self.paragraphs = list(_paragraph_nodes(self.body, odt=self.odt))
        style_part = "styles.xml" if self.odt else "word/styles.xml"
        external = _parse(archive, style_part) if style_part in archive.namelist() else etree.Element("styles")
        if self.odt:
            self.styles = {
                node.get(_STYLE + "name"): node
                for root in (external, self.root) for node in root.iter(_STYLE + "style")
            }
            self.defaults = {
                node.get(_STYLE + "family"): node
                for node in external.iter(_STYLE + "default-style")
            }
            self.fonts = {
                node.get(_STYLE + "name"): node.get(_FO + "font-family")
                for root in (external, self.root) for node in root.iter(_STYLE + "font-face")
            }
            self.generated_style_count = 0
            self.generated_styles = {}
        else:
            self.styles = {
                node.get(_W + "styleId"): node for node in external.iter(_W + "style")
            }
            self.defaults = {
                node.get(_W + "type"): node.get(_W + "styleId")
                for node in self.styles.values() if node.get(_W + "default") in ("1", "true")
            }
            self.doc_defaults = external.find(_W + "docDefaults")

    def slots(self, paragraph):
        return list(_odt_slots(paragraph) if self.odt else _docx_slots(paragraph))

    def _style_chain(self, name):
        visited = set()
        while name in self.styles and name not in visited:
            node = self.styles[name]
            visited.add(name)
            yield node
            name = (
                node.get(_STYLE + "parent-style-name")
                if self.odt else _attr(node.find(_W + "basedOn"), _W + "val")
            )

    def _odt_defaults(self, paragraph):
        style_name = paragraph.get(_TEXT + "style-name")
        paragraph_default = self.defaults.get("paragraph")
        styles = [paragraph_default] if paragraph_default is not None else []
        return styles + list(reversed(list(self._style_chain(style_name))))

    def _docx_defaults(self, paragraph):
        properties = paragraph.find(_W + "pPr")
        style = _attr(properties.find(_W + "pStyle") if properties is not None else None, _W + "val")
        return properties, list(reversed(list(self._style_chain(style or self.defaults.get("paragraph")))))

    def alignment(self, paragraph):
        if self.odt:
            styles = self._odt_defaults(paragraph)
            properties = [node.find(_STYLE + "paragraph-properties") for node in styles]
            values = (_attr(node, _FO + "text-align") for node in reversed(properties))
        else:
            direct, styles = self._docx_defaults(paragraph)
            default = self.doc_defaults.find(f"{_W}pPrDefault/{_W}pPr") if self.doc_defaults is not None else None
            properties = [default] + [node.find(_W + "pPr") for node in styles] + [direct]
            values = (
                _attr(node.find(_W + "jc"), _W + "val")
                for node in reversed(properties) if node is not None
            )
        return next((align for value in values if (align := _alignment(value))), "left")

    def character_style(self, paragraph, slot):
        values = _DEFAULT.copy()
        if self.odt:
            styles = self._odt_defaults(paragraph)
            inline = [slot.container, *slot.container.iterancestors()]
            inline = inline[:inline.index(paragraph)]
            for node in reversed(inline):
                styles.extend(reversed(list(self._style_chain(node.get(_TEXT + "style-name")))))
            for node in styles:
                values.update(_odt_style_values(node.find(_STYLE + "text-properties"), self.fonts))
        else:
            default = self.doc_defaults.find(f"{_W}rPrDefault/{_W}rPr") if self.doc_defaults is not None else None
            values.update(_docx_style_values(default))
            _, styles = self._docx_defaults(paragraph)
            properties = slot.node.getparent().find(_W + "rPr")
            style = _attr(properties.find(_W + "rStyle") if properties is not None else None, _W + "val")
            styles.extend(reversed(list(self._style_chain(style or self.defaults.get("character")))))
            for node in styles:
                values.update(_docx_style_values(node.find(_W + "rPr")))
            values.update(_docx_style_values(properties))
        return values

    def _odt_style(self, family, parent_name, styles):
        key = family, parent_name, tuple(sorted(styles.items()))
        if key in self.generated_styles:
            return self.generated_styles[key]
        while True:
            self.generated_style_count += 1
            name = f"TabelEdit{self.generated_style_count}"
            if name not in self.styles:
                break
        automatic = self.root.find(_OFFICE + "automatic-styles")
        if automatic is None:
            automatic = etree.Element(_OFFICE + "automatic-styles")
            self.root.insert(self.root.index(self.body.getparent()), automatic)
        existing = self.styles.get(parent_name)
        if existing is not None and existing.getparent() is automatic:
            node = deepcopy(existing)
            automatic.append(node)
        else:
            node = etree.SubElement(automatic, _STYLE + "style")
            if parent_name:
                node.set(_STYLE + "parent-style-name", parent_name)
        node.set(_STYLE + "name", name)
        node.set(_STYLE + "family", family)
        if family == "paragraph":
            properties = _child(node, _STYLE + "paragraph-properties", first=True)
            properties.set(_FO + "text-align", styles["align"])
        else:
            _set_odt_properties(_child(node, _STYLE + "text-properties"), styles)
        self.styles[name] = node
        self.generated_styles[key] = name
        return name

    def _set_alignment(self, paragraph, align):
        if self.odt:
            name = self._odt_style("paragraph", paragraph.get(_TEXT + "style-name"), {"align": align})
            paragraph.set(_TEXT + "style-name", name)
        else:
            properties = _child(paragraph, _W + "pPr", first=True)
            alignment = _child(properties, _W + "jc")
            # Свойства марки конца абзаца и раздела идут после выравнивания.
            for trailing in ("textDirection", "textAlignment", "textboxTightWrap", "outlineLvl",
                             "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"):
                node = properties.find(_W + trailing)
                if node is not None and properties.index(alignment) > properties.index(node):
                    node.addprevious(alignment)
            alignment.set(_W + "val", "both" if align == "justify" else align)

    def apply(self, action):
        index = action.get("paragraph")
        if type(index) is not int or not 0 <= index < len(self.paragraphs):
            raise ValueError(f"Абзац отсутствует в документе: {index}")
        _, paragraph = self.paragraphs[index]
        slots = self.slots(paragraph)
        old = "".join(slot.text for slot in slots)
        start, end = action.get("start", 0), action.get("end", len(old))
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(old):
            raise ValueError(f"Недопустимый диапазон в абзаце {index + 1}")
        if "before" in action and action["before"] != old[start:end]:
            raise ValueError(f"Исходный текст не совпадает в абзаце {index + 1}")
        styles = {key: action[key] for key in _STYLE_KEYS if key in action}
        for key in ("bold", "italic", "underline"):
            if key in styles and type(styles[key]) is not bool:
                raise ValueError(f"Недопустимое значение свойства: {key}")
        if "size" in styles:
            value = styles["size"]
            if type(value) not in (int, float) or not 1 <= value <= 1638 or not isfinite(value):
                raise ValueError("Недопустимый размер шрифта")
        if "family" in styles and (not isinstance(styles["family"], str) or not styles["family"].strip()):
            raise ValueError("Укажите название шрифта")
        if "align" in action:
            if action["align"] not in _ALIGN:
                raise ValueError("Недопустимое выравнивание")
            self._set_alignment(paragraph, action["align"])
        if "text" in action:
            text = action["text"]
            if not isinstance(text, str):
                raise ValueError("Правка абзаца должна содержать текст")
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            if text != old[start:end]:
                _replace_text(paragraph, slots, start, end, text, self.odt)
                slots = self.slots(paragraph)
                end = start + len(text)
        if styles:
            name = self._odt_style("text", None, styles) if self.odt and start < end else None
            for slot, first, last in reversed(_parts(slots, start, end)):
                if self.odt:
                    _odt_format(slot, first, last, name)
                else:
                    _docx_format(slot, first, last, styles)


def read_file(path):
    """Вернуть абзацы с оформлением и координатами ячеек для редактора."""
    with ZipFile(path) as archive:
        document = _Document(archive, path)
    cell_tag, tables = _table_coordinates(document.body, document.odt)
    result = []
    for _, paragraph in document.paragraphs:
        slots = document.slots(paragraph)
        runs = []
        for start, end, slot in _positioned(slots):
            style = document.character_style(paragraph, slot)
            if runs and all(runs[-1][key] == value for key, value in style.items()):
                runs[-1]["end"] = end
            else:
                runs.append({"start": start, "end": end, **style})
        entry = {
            "text": "".join(slot.text for slot in slots),
            "runs": runs,
            "align": document.alignment(paragraph),
        }
        cell = next(paragraph.iterancestors(cell_tag), None)
        entry.update(tables.get(cell, {}))
        result.append(entry)
    return result


def legacy_indexes(path):
    """Сопоставить ключи текстовых шаблонов с номерами абзацев редактора."""
    with ZipFile(path) as archive:
        document = _Document(archive, path)
    return {key: index for index, (key, _) in enumerate(document.paragraphs)}


def write_file(source, destination, actions):
    """Проверить и последовательно применить правки к отдельной копии."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve() or (
        destination.exists() and source.samefile(destination)
    ):
        raise ValueError("Выберите отдельный файл для исправленной копии")
    with ZipFile(source) as archive:
        document = _Document(archive, source)
        for action in actions:
            document.apply(action)
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            with ZipFile(temporary, "w") as output:
                output.comment = archive.comment
                for entry in archive.infolist():
                    data = archive.read(entry)
                    if entry.filename == document.part and actions:
                        data = etree.tostring(document.root.getroottree(), encoding="UTF-8", xml_declaration=True)
                    output.writestr(entry, data)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
