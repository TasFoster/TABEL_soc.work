"""Контроллер функции «Планы».

Берёт фиксированный шаблон месяца, сдвигает год во всех датах на нужный (единый
offset от базового года шаблонов) и подставляет соцработника «Заслушивания», затем
пишет .odt. Список задач не меняется — из года в год меняются только год и соцработник.
"""

import copy
import re

from ...core.names import inflect_name
from . import storage
from .writer import generate as _write

MONTHS_NOM = ["", "январь", "февраль", "март", "апрель", "май", "июнь",
              "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]


# Фамилии с инициалами из должностных и кадровых строк исходного отделения.
_SHORT_NAME = re.compile(r"(?:[А-ЯЁ][а-яё-]+\s+[А-ЯЁ]\.\s*[А-ЯЁ]\."
                         r"|[А-ЯЁ]\.\s*[А-ЯЁ]\.\s*[А-ЯЁ][а-яё-]+)")


def month_num(name):
    n = (name or "").strip().lower()
    for i, m in enumerate(MONTHS_NOM):
        if i and m == n:
            return i
    return 0


def shift_years(text, offset):
    """Сдвинуть все годы в тексте на offset: 4-значные 20XX и 2-значные в датах ДД.ММ.ГГ."""
    if not offset or not text:
        return text
    # 4-значный год 20XX (границы — «не цифра», т.к. \b не срабатывает после «_»,
    # напр. в строке подписи «________2025 г.»)
    text = re.sub(r"(?<!\d)(20\d\d)(?!\d)",
                  lambda m: str(int(m.group(1)) + offset), text)

    def yy(m):
        ny = (2000 + int(m.group("yy")) + offset) % 100
        return "%s%02d" % (m.group("pre"), ny)

    # 2-значный год в дате ДД.ММ.ГГ
    return re.sub(r"(?<!\d)(?P<pre>\d{1,2}\.\d{1,2}\.)(?P<yy>\d{2})(?!\d)", yy, text)


def effective_worker(dept, year, month):
    """Соцработник для (отд, год, месяц): запомненный, иначе из шаблона."""
    saved = storage.worker_load(dept, year, month)
    if saved:
        return saved
    if str(dept) not in storage.load_templates()["departments"]:
        people = storage.department_records().get(str(dept), {}).get("employees", [])
        return next((p["fio"] for p in people if "работник" in (p.get("position") or "").lower()), "")
    return storage.default_worker(dept, month)


def report_row_text(plan, worker):
    prefix = plan.get("sign_prefix") or "Заслушивание отчёта социального работника "
    suffix = plan.get("sign_suffix", "")
    fio = inflect_name(worker, case="genitive")
    sep = " " if fio and suffix[:1] not in (" ", "") else ""
    return f"{prefix}{fio}{sep}{suffix}".rstrip()


def build_plan(dept, month, year):
    """Собрать данные плана: копия шаблона со сдвинутым годом и подставленным соцработником."""
    saved = storage.plan_load(dept, year, month)
    if saved is not None:
        return copy.deepcopy(saved)
    tpl = storage.month_template(dept, month)
    offset = int(year) - storage.baseline_year()
    plan = copy.deepcopy(tpl)

    records = storage.department_records()
    record = records.get(str(dept), {})
    own_template = str(dept) in storage.load_templates()["departments"]
    if not own_template:
        placeholder = f"[сотрудник ОСОД № {dept}]"
        for section in plan["sections"]:
            for row in section["rows"]:
                row[:] = [_SHORT_NAME.sub(placeholder, cell) for cell in row]
        plan["footer"] = [f"Заведующая ОСОД № {dept} _________________"]
    # подстановка соцработника «Заслушивания» (prefix + ФИО + suffix)
    pos = tpl.get("sign_pos")
    if pos:
        worker = effective_worker(dept, year, month)
        si, ri = pos
        plan["sections"][si]["rows"][ri][1] = report_row_text(tpl, worker)

    # сдвиг года по всему документу
    plan["header"] = [shift_years(x, offset) for x in plan.get("header", [])]
    plan["footer"] = [shift_years(x, offset) for x in plan.get("footer", [])]
    for sec in plan.get("sections", []):
        sec["rows"] = [[shift_years(c, offset) for c in row] for row in sec["rows"]]
    source_dept = str(dept) if own_template else "9"
    for key in ("header", "footer"):
        plan[key] = [re.sub(r"№\s*0*" + source_dept + r"(?!\d)", "№ " + str(dept), line)
                     for line in plan.get(key, [])]
    if record.get("responsible_fio"):
        plan["footer"] = [f"Заведующая ОСОД № {dept} _________________ {record['responsible_fio']}"]
    return plan


def has_sign(dept, month):
    """Есть ли в этом месяце пункт «Заслушивание» (редактируемый соцработник)."""
    return bool(storage.month_template(dept, month).get("sign_pos"))


def generate(out_path, dept, month, year):
    """Сформировать план месяца в .odt. Соцработник берётся из БД/шаблона."""
    plan = build_plan(dept, month, year)
    _write(out_path, plan)
    return out_path
