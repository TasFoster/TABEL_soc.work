"""Подстановка данных из отчёта ИППСУ и сохранение записки в ODT."""

import re
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from odf.opendocument import OpenDocumentText
from odf.style import (FontFace, MasterPage, PageLayout, PageLayoutProperties, ParagraphProperties,
                       Style, TabStop, TabStops, TextProperties)
from odf.text import P, Tab

from ...core.names import inflect_name
from ..peresmotr.service import end_date
from ..reestr.parser import parse_ipsu

RECIPIENT = ("Заместителю директора ГКУ СО", "«КСПН г. Саратова»", "П. С. Диеву")
ORGANIZATION = "Филиал ГАУ СО «КЦСОН г. Саратова» по Заводскому району"
DIRECTOR = "Е. И. Колесниченко"
TITLE = "Пояснительная записка"
REASONS = {
    "В связи с необходимостью пересмотра": (
        ", в связи с необходимостью пересмотра ИППСУ, предусмотренного статьёй 16 "
        "Федерального закона от 28 декабря 2013 г. № 442-ФЗ "
        "«Об основах социального обслуживания граждан в Российской Федерации»"
    ),
    "В связи со смертью": ", в связи со смертью получателя социальных услуг",
    "Выполнено полностью": "",
    "В связи с изменением услуг": ", в связи с изменением услуг",
    "По личной инициативе": ", по личной инициативе",
}


def load_report(path):
    records = parse_ipsu(path, require_headers=True)
    if not records:
        raise ValueError("В отчёте ИППСУ нет строк с получателями.")
    return records


def _date(text, name):
    for fmt in ("%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(text.strip(), fmt).strftime("%d.%m.%Y")
        except ValueError:
            continue
    raise ValueError(f"{name}. Укажите дату в формате ДД.ММ.ГГГГ.")


def default_end(record):
    date = end_date(record.srok)
    return date.strftime("%d.%m.%Y") if date else ""


def compose(record, reason, end, *, dative_name=None):
    if reason not in REASONS:
        raise ValueError("Выберите причину окончания обслуживания.")
    for value, title in ((record.fio, "ФИО"), (record.address, "адрес"), (record.ipsu_num, "номер ИППСУ")):
        if not value.strip():
            raise ValueError(f"В выбранной строке отчёта отсутствует {title}.")
    born = _date(record.birth, "Проверьте дату рождения в отчёте")
    issued = _date(record.issue_date, "Проверьте дату выдачи ИППСУ в отчёте")
    end = _date(end, "Проверьте дату окончания обслуживания")
    completion = "частично" if REASONS[reason] else "полностью"
    fio = (dative_name or "").strip() or inflect_name(record.fio, case="dative")
    # Отчёт обычно содержит отчество. Ручная форма ФИО помогает в редких случаях.
    patronymic = record.fio.rsplit(maxsplit=1)[-1].casefold()
    resident = "проживающему" if patronymic.endswith(("ич", "ыч")) else "проживающей"
    suffix = f"(ИППСУ № {record.ipsu_num} от {issued})"
    if reason == "В связи с необходимостью пересмотра":
        suffix = f", {suffix}"
    else:
        suffix = " " + suffix
    return (
        f"{ORGANIZATION} сообщает, что предоставление социальных услуг {fio}, {born} г. р., "
        f"{resident} по адресу: {record.address.rstrip(' .')} выполнено {completion} по {end}"
        f"{REASONS[reason]}{suffix}."
    )


def default_filename(record):
    surname = record.fio.strip().split(maxsplit=1)[0] if record.fio.strip() else ""
    surname = re.sub(r'[^\w-]', '', surname)[:80]
    return f"{TITLE} — {surname}.odt" if surname else f"{TITLE}.odt"


def save_note(path, body):
    path = Path(path)
    if path.suffix.casefold() != ".odt":
        raise ValueError("Укажите имя файла с расширением .odt.")
    doc = OpenDocumentText()
    doc.fontfacedecls.addElement(FontFace(name="PT Astra Serif", fontfamily="PT Astra Serif",
                                         fontfamilygeneric="roman"))
    layout = PageLayout(name="NoteA4")
    layout.addElement(PageLayoutProperties(pagewidth="21cm", pageheight="29.7cm",
                                           marginleft="2cm", marginright="2cm",
                                           margintop="2cm", marginbottom="2cm"))
    doc.automaticstyles.addElement(layout)
    page = MasterPage(name="NotePage", pagelayoutname=layout)
    doc.masterstyles.addElement(page)

    def paragraph_style(name, *, bold=False, first=False, **properties):
        style = Style(name=name, family="paragraph", masterpagename=page if first else None)
        style.addElement(ParagraphProperties(**properties))
        style.addElement(TextProperties(fontname="PT Astra Serif", fontsize="14pt",
                                        fontweight="bold" if bold else "normal"))
        doc.styles.addElement(style)
        return style

    to_first = paragraph_style("RecipientFirst", first=True, bold=True, marginleft="8.5cm")
    to = paragraph_style("Recipient", bold=True, marginleft="8.5cm")
    title = paragraph_style("NoteTitle", bold=True, textalign="center", margintop="1cm", marginbottom="0.6cm")
    content = paragraph_style("NoteBody", textalign="justify", textindent="1.25cm", lineheight="120%")
    signature = paragraph_style("Signature", bold=True, margintop="0.8cm")
    stops = TabStops()
    stops.addElement(TabStop(position="17cm", type="right"))
    signature.getElementsByType(ParagraphProperties)[0].addElement(stops)

    doc.text.addElement(P(stylename=to_first, text=RECIPIENT[0]))
    for line in RECIPIENT[1:]:
        doc.text.addElement(P(stylename=to, text=line))
    doc.text.addElement(P(stylename=title, text=TITLE))
    doc.text.addElement(P(stylename=content, text=body))
    sign = P(stylename=signature, text="Директор")
    sign.addElement(Tab())
    sign.addText(DIRECTOR)
    doc.text.addElement(sign)
    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "note.odt"
        doc.save(str(staged))
        staged.replace(path)
