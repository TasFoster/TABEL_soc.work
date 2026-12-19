"""Приём и снятие с обслуживания по проекту и реестру ИППСУ."""
import re
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.shared import Pt, Twips
from odf import opendocument, teletype, text

from ...core.names import inflect_name, manager_names
from ..file_completion.rtf import parse

REASONS = ("личное заявление", "смерть")


def project(path):
    path = Path(path)
    if path.suffix.lower() == ".rtf":
        source = parse(path.read_bytes())[0]
    elif path.suffix.lower() == ".odt":
        source = " ".join(teletype.extractText(p) for p in
                          opendocument.load(str(path)).getElementsByType(text.P))
    else:
        raise ValueError("Выберите проект ИППСУ RTF или ODT.")
    source = " ".join(source.split())
    def field(pattern):
        match = re.search(pattern, source, re.I)
        if not match:
            raise ValueError("Не удалось прочитать ФИО, дату рождения или адрес в проекте ИППСУ.")
        return match[1].strip(" .:_")
    name = field(r"1\.\s*Фамилия,? имя,? отчество(?:\s*\(при наличии\))?\s*(.*?)\s*2\.\s*Статус")
    birth = field(r"4\.\s*Дата рождения\s*:?\s*(\d{2}\.\d{2}\.\d{4})")
    address = field(r"5\.\s*Адрес места жительства(?:\s*\(пребывания\))?\s*:?\s*(.*?)(?:телефон|6\.\s*Адрес)")
    number = re.search(r"программа предоставления социальных услуг\s*(\d{2}\.\d{2}\.\d{4})?\s*№\s*([\w/-]+)?", source, re.I)
    return [name, birth, address, *(number.groups("") if number else ("", ""))]


def filename(name):
    return "Служебная записка " + re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)[:120] + ".docx"


def create(unit, manager, incoming, outgoing, reason):
    if reason not in REASONS:
        raise ValueError("Выберите причину снятия.")
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Twips(16838), Twips(11906)
    section.left_margin = section.right_margin = Twips(1134)
    section.top_margin, section.bottom_margin = Twips(0), Twips(283)
    style = doc.styles["Normal"]
    style.font.name, style.font.size = "PT Astra Serif", Pt(12)
    style.paragraph_format.space_after = Pt(0)
    style.paragraph_format.line_spacing = 1.0
    addressee, signature = manager_names(manager)
    for remove, values in enumerate((incoming, outgoing)):
        name, birth, address, issue, number, payment, sector, worker, rate, day = values
        if not all((name, birth, address, worker, day, sector)):
            raise ValueError("Заполните ФИО, дату рождения, адрес, работника, сектор и дату в обеих колонках.")
        for value in (day, birth, issue):
            if value:
                try:
                    datetime.strptime(value, "%d.%m.%Y")
                except ValueError:
                    raise ValueError("Проверьте формат даты ДД.ММ.ГГГГ.") from None
        if remove:
            doc.add_page_break()
        header = doc.add_table(rows=6, cols=2)
        header.autofit = False
        for row, line in zip(header.rows, ("Директору филиала", "ГАУ СО «КЦСОН г. Саратова»",
                                          "по Заводскому району", "Колесниченко Е.И.",
                                          f"от заведующей отделением № {unit}", addressee)):
            row.cells[0].width = Twips(10635)
            row.cells[1].width = Twips(3935)
            row.cells[1].text = line
        title = "О снятии" if remove else "О приеме"
        doc.add_paragraph().add_run(f"      Служебная записка от  {day}        {title}").bold = True
        doc.add_paragraph().add_run(
            "Прошу снять с социального обслуживания на дому следующих граждан:" if remove else
            "Прошу рассмотреть заявление граждан с просьбой о приеме на социальное обслуживание на дому").bold = True
        heads = ["№\nп/п" if remove else "П/п", "Фамилия, имя, отчество", "Год\nрожд.", "Адрес",
                 "Сумма\nоплаты", "Сектор"]
        fields = ["1", name, birth, address, payment.replace(" №", "\n№"), sector]
        if remove:
            heads += ["Причина снятия", "Дата\nснятия"]
            fields += [reason, "С " + day]
            widths = [555,2655,1358,2462,1518,1307,1245,1620,1950]
        else:
            heads.append("Дата\nпостановки на учет")
            fields.append(datetime.strptime(day, "%d.%m.%Y").strftime("%d.%m.%y"))
            widths = [465,2640,1335,2325,1755,1395,1845,2505]
        heads.append("№ ИППСУ")
        fields.append(f"От {issue}\n№ {number}")
        table = doc.add_table(rows=2, cols=len(heads))
        table.style = "Table Grid"
        table.autofit = False
        for col, width in zip(table.columns, widths):
            col.width = Twips(width)
        for index, data in enumerate((heads, fields)):
            for cell, width, value in zip(table.rows[index].cells, widths, data):
                cell.width = Twips(width)
                p = cell.paragraphs[0]
                p.alignment = 1
                p.add_run(value).bold = index == 0
        doc.add_paragraph("О распределении  получателей социальных услуг")
        gen = inflect_name(name, "genitive")
        parts = gen.split()
        short = parts[0] + " " + " ".join(x[0]+"." for x in parts[1:])
        if remove:
            body = (f"В связи со снятием с обслуживания в отделении социального обслуживания на дому № {unit} "
                    f"{gen}, {birth[-4:]} года рождения прошу Вас снять обязанности по обслуживанию "
                    f"{short} с социального работника {inflect_name(worker, 'genitive')}")
        else:
            body = (f"В связи с принятием на обслуживание в отделение социального обслуживания на дому № {unit} "
                    f"{gen}, {birth[-4:]} года рождения, прошу закрепить {short} за социальным работником "
                    f"{inflect_name(worker)}")
        doc.add_paragraph(f"{body} с {day} г. ({rate} ст) {sector}.").alignment = 3
        doc.add_paragraph(f"\nЗаведующая ОСОД № {unit}___________________ {signature}")
    return doc
