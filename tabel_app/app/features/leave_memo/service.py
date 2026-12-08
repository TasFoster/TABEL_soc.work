"""Получатели из платёжного реестра и записка о временном закреплении."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from odf.opendocument import OpenDocumentText
from odf.style import ParagraphProperties, Style, TextProperties
from odf.text import P

from ..reestr.parser import parse_registry

TITLE = "О закреплении получателей социальных услуг за социальными работниками"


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


def compose(department, vacationer, assignments, start, days, issued, number):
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
    except ValueError as exc:
        raise ValueError("Укажите продолжительность отпуска в календарных днях.") from exc
    groups = defaultdict(list)
    for client, worker in assignments:
        if worker == vacationer:
            raise ValueError("Выберите другого сотрудника для замещения отпускника.")
        groups[worker].append(client.fio)
    if not groups:
        raise ValueError("Закрепите хотя бы одного получателя за замещающим сотрудником.")
    unit = department_label(department)
    manager = department.get("responsible_fio") or ""
    manager_position = department.get("responsible_position") or "Заведующая отделением"
    intro = (f"На период ежегодного отпуска социального работника ({vacationer}, {unit}) "
             f"с {start} на {days} календ. дн. закрепить получателей социальных услуг "
             "за следующими сотрудниками:")
    paragraphs = [
        ("to", "Директору филиала по Заводскому району"),
        ("to", "Е. И. Колесниченко"),
        ("to", f"{unit}, {manager}" if manager else unit),
        ("title", f"Служебная записка № {number.strip() or '______'} от {issued}"),
        ("title", TITLE),
        ("body", intro),
    ]
    for worker, clients in groups.items():
        paragraphs.extend(("item", "▪ " + client) for client in clients)
        paragraphs.append(("body", f"За социальным работником — {worker}."))
    paragraphs.append(("signature", f"{manager_position}  ____________  {manager}"))
    return paragraphs


def save(path, paragraphs):
    path = Path(path)
    if path.suffix.casefold() != ".odt":
        raise ValueError("Укажите расширение .odt.")
    doc = OpenDocumentText()
    styles = {}
    for name, align, bold, left, before in (
        ("to", "right", False, "0cm", "0cm"),
        ("title", "center", True, "0cm", "0.3cm"),
        ("body", "start", False, "0cm", "0.2cm"),
        ("item", "start", False, "1cm", "0cm"),
        ("signature", "start", True, "0cm", "0.6cm"),
    ):
        style = Style(name=name, family="paragraph")
        style.addElement(ParagraphProperties(textalign=align, marginleft=left, margintop=before,
                                            marginbottom="0cm",
                                            keepwithnext="always" if name == "item" else "auto"))
        style.addElement(TextProperties(fontfamily="PT Astra Serif", fontsize="14pt",
                                        fontweight="bold" if bold else "normal"))
        doc.styles.addElement(style)
        styles[name] = style
    for name, content in paragraphs:
        doc.text.addElement(P(stylename=styles[name], text=content))
    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "memo.odt"
        doc.save(str(staged))
        staged.replace(path)
