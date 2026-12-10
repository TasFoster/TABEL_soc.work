"""Получатели из платёжного реестра и записка о временном закреплении."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from odf.opendocument import OpenDocumentText
from odf.style import ParagraphProperties, Style, TabStop, TabStops, TextProperties
from odf.text import P, Tab

from ..reestr.parser import parse_registry

TITLE = ("О закреплении получателей социальных услуг", "за социальными работниками")
_VOWELS = "аеёиоуыэюя"
_SOFT = "жчшщц"


@dataclass(frozen=True)
class Client:
    fio: str
    birth: str
    address: str


def _key(value):
    return " ".join(value.casefold().replace("ё", "е").split())


def load_registry(path):
    clients = {}
    try:
        report = parse_registry(path, "gos")
    except IndexError as exc:
        raise ValueError("В XLS не найдена таблица реестра по оплате.") from exc
    for row in report.records:
        key = tuple(_key(value) for value in (row.fio, row.birth, row.address))
        if not key[0]:
            continue
        _, workers = clients.setdefault(key, (Client(row.fio, row.birth, row.address), set()))
        if row.worker:
            workers.add(row.worker)
    if not clients:
        raise ValueError("В реестре по оплате нет получателей услуг. Проверьте исходный XLS.")
    return list(clients.values())


def worker_matches(report_name, employee):
    """Сопоставить полное ФИО или фамилию с двумя инициалами из реестра."""
    report_words = re.findall(r"[а-яa-z-]+", _key(report_name))
    full_words = re.findall(r"[а-яa-z-]+", _key(employee))
    if report_words == full_words:
        return True
    if len(full_words) != 3 or not report_words or report_words[0] != full_words[0]:
        return False
    initials = "".join(word[0] for word in full_words[1:])
    return "".join(report_words[1:]) == initials


def _date(s):
    return datetime.strptime(s.strip(), "%d.%m.%Y").strftime("%d.%m.%Y")


def department_label(department):
    name = department["name"]
    number = re.search(r"\d+", str(department.get("id", ""))) or re.search(r"№\s*(\d+)", name)
    if number and "№" not in name:
        return f"{name} № {number.group()}"
    return name


def _surname_case(word, female, case):
    if not word:
        return word
    low = word.casefold()
    instrumental = case == "instrumental"
    if low.endswith(("их", "ых")):
        return word
    if low.endswith(("ская", "цкая", "ая")):
        return word[:-2] + "ой"
    if low.endswith("яя"):
        return word[:-2] + "ей"
    if low.endswith(("ова", "ева", "ёва", "ина", "ына")):
        return word[:-1] + "ой"
    if low.endswith("а") and len(low) > 1 and low[-2] not in _VOWELS:
        if case == "genitive":
            return word[:-1] + ("и" if low[-2] in "гкхжчшщ" else "ы")
        if case == "dative":
            return word[:-1] + "е"
        return word[:-1] + ("ей" if low[-2] in _SOFT else "ой")
    if not female:
        if low.endswith(("ский", "цкий")):
            return word[:-2] + ("им" if instrumental else "ого")
        if low.endswith(("ый", "ой")):
            return word[:-2] + ("ым" if instrumental else "ого")
        if low.endswith(("ов", "ев", "ёв", "ин", "ын")):
            return word + ("ым" if instrumental else "а")
        if low.endswith(("й", "ь")):
            return word[:-1] + ("ем" if instrumental else "я")
        if low[-1] not in _VOWELS:
            return word + ("ом" if instrumental else "а")
    return word


def inflect_name(full_name, case="instrumental"):
    """Подставить падеж для ФИО из справочника, сохраняя сокращённые записи."""
    words = full_name.split()
    if len(words) != 3 or not all(word.replace("-", "").isalpha() for word in words):
        return full_name
    surname, name, patronymic = words
    female = patronymic.casefold().endswith(("вна", "чна", "шна"))
    if not female and not patronymic.casefold().endswith(("ич", "ыч")):
        return full_name
    instrumental = case == "instrumental"
    surname = _surname_case(surname, female, case)
    lower_name = name.casefold()
    if lower_name.endswith("я"):
        name = name[:-1] + ("ей" if instrumental else "и")
    elif lower_name.endswith("а"):
        soft = lower_name[-2:-1] in _SOFT
        suffix = ("ей" if soft else "ой") if instrumental else (
            "и" if lower_name[-2:-1] in "гкхжчшщ" else "ы")
        name = name[:-1] + suffix
    elif female and lower_name.endswith("ь"):
        name = name + "ю" if instrumental else name[:-1] + "и"
    elif not female and lower_name.endswith(("й", "ь")):
        name = name[:-1] + ("ем" if instrumental else "я")
    elif not female and lower_name[-1] not in _VOWELS:
        name += "ом" if instrumental else "а"
    if female:
        patronymic = patronymic[:-1] + ("ой" if instrumental else "ы")
    else:
        patronymic += "ем" if instrumental else "а"
    return " ".join((surname, name, patronymic))


def _manager_names(full_name):
    if not full_name:
        return "________________", "________________"
    initials_first = re.fullmatch(r"\s*((?:[А-ЯЁ]\.\s*){1,2})([А-ЯЁа-яё-]+)\s*", full_name)
    surname_first = re.fullmatch(r"\s*([А-ЯЁа-яё-]+)\s+((?:[А-ЯЁ]\.\s*){1,2})", full_name)
    female = True
    if initials_first:
        initials, surname = initials_first.groups()
    elif surname_first:
        surname, initials = surname_first.groups()
    else:
        words = full_name.split()
        surname = words[0]
        initials = "".join(w[:1] + "." for w in words[1:3])
        female = not (len(words) > 2 and words[2].endswith(("ич", "ыч")))
    initials = "".join(initials.split())
    # В шапке инициалы следуют за фамилией, в подписи — перед ней.
    dative = _surname_case(surname, female, "dative") if female else _male_dative(surname)
    return f"{dative} {initials}".rstrip(), f"{initials}{surname}"


def _male_dative(surname):
    low = surname.casefold()
    if low.endswith(("ский", "цкий", "ый", "ой")):
        return surname[:-2] + "ому"
    if low.endswith(("их", "ых")):
        return surname
    if low.endswith(("й", "ь")):
        return surname[:-1] + "ю"
    if low[-1] not in _VOWELS:
        return surname + "у"
    return _surname_case(surname, False, "dative")


def _calendar_days(days):
    if 11 <= days % 100 <= 14:
        return f"{days} календарных дней"
    endings = {1: "календарный день", 2: "календарных дня", 3: "календарных дня", 4: "календарных дня"}
    return f"{days} {endings.get(days % 10, 'календарных дней')}"


def default_filename(vacationer):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", vacationer).strip(" .")[:120]
    return f"Служебная записка на отпуск — {safe}.odt" if safe else "Служебная записка на отпуск.odt"


def compose(department, vacationer, assignments, start, days, issued, number, *, instrumental=None):
    if not vacationer:
        raise ValueError("Выберите сотрудника, уходящего в отпуск.")
    try:
        start, issued = _date(start), _date(issued)
    except ValueError as exc:
        raise ValueError("Укажите даты записки и начала отпуска в формате ДД.ММ.ГГГГ.") from exc
    try:
        days = int(days)
        if days < 1:
            raise ValueError
        finish = (datetime.strptime(start, "%d.%m.%Y") + timedelta(days=days - 1)).strftime("%d.%m.%Y")
    except (ValueError, OverflowError) as exc:
        raise ValueError("Укажите продолжительность отпуска в календарных днях.") from exc
    groups = defaultdict(list)
    for client, worker in assignments:
        if worker == vacationer:
            raise ValueError("Выберите другого сотрудника для замещения отпускника.")
        groups[worker].append(client.fio)
    if not groups:
        raise ValueError("Закрепите хотя бы одного получателя за замещающим сотрудником.")
    unit = department_label(department)
    unit = unit[0].lower() + unit[1:]
    manager_to, manager_sign = _manager_names(department.get("responsible_fio") or "")
    unit_detail = unit.removeprefix("отделение ").lstrip()
    if unit_detail.startswith("№"):
        unit_detail = f"социального обслуживания на дому {unit_detail}"
    worker_name = inflect_name(vacationer, "genitive")
    intro = (f"На период ежегодного отпуска социального работника отделения {unit_detail} "
             f"{worker_name} с {start} года на {_calendar_days(days)}")
    paragraphs = [
        ("to", "Директору филиала"),
        ("to", "по Заводскому району"),
        ("to_name", "Колесниченко Е.И."),
        ("to", "заведующей отделением"),
        ("to", unit_detail),
        ("to_name", manager_to),
        ("title_first", f"Служебная записка № {number.strip() or '______'}"),
        ("title", f"от {issued}"),
        ("title", TITLE[0]),
        ("title", TITLE[1]),
        ("period", f"в период с {start} по {finish}."),
        ("intro", intro),
        ("body", "Закрепить:"),
    ]
    instrumental = instrumental or {}
    for worker, clients in groups.items():
        paragraphs.extend(("item", "▪ " + client) for client in clients)
        name = instrumental.get(worker) or inflect_name(worker)
        paragraphs.append(("body", f"за социальным работником отделения {unit_detail} {name}."))
    paragraphs.append(("signature", f"Заведующая отделением\t/_{manager_sign}_/"))
    return paragraphs


def save(path, paragraphs):
    path = Path(path)
    if path.suffix.casefold() != ".odt":
        raise ValueError("Укажите расширение .odt.")
    doc = OpenDocumentText()
    styles = {}
    for name, align, bold, left, before in (
        ("to", "start", False, "8.2cm", "0cm"),
        ("to_name", "start", True, "8.2cm", "0cm"),
        ("title_first", "center", True, "0cm", "0.45cm"),
        ("title", "center", True, "0cm", "0cm"),
        ("period", "start", False, "0cm", "0.2cm"),
        ("intro", "start", False, "0cm", "0.35cm"),
        ("body", "start", False, "0cm", "0.2cm"),
        ("item", "start", False, "1cm", "0cm"),
        ("signature", "start", True, "0cm", "0.6cm"),
    ):
        style = Style(name=name, family="paragraph")
        properties = ParagraphProperties(textalign=align, marginleft=left, margintop=before,
                                         marginbottom="0cm", textindent="1.25cm" if name == "intro" else "0cm",
                                         keepwithnext="always" if name == "item" else "auto")
        if name == "signature":
            tabs = TabStops()
            tabs.addElement(TabStop(position="16cm", type="right"))
            properties.addElement(tabs)
        style.addElement(properties)
        style.addElement(TextProperties(fontfamily="PT Astra Serif", fontsize="14pt",
                                        fontweight="bold" if bold else "normal"))
        doc.styles.addElement(style)
        styles[name] = style
    for name, content in paragraphs:
        text, tab, ending = content.partition("\t")
        paragraph = P(stylename=styles[name], text=text)
        if tab:
            paragraph.addElement(Tab())
            paragraph.addText(ending)
        doc.text.addElement(paragraph)
    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "memo.odt"
        doc.save(str(staged))
        staged.replace(path)
