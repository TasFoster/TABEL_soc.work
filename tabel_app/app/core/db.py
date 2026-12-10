"""Общая SQLite приложения: схема, миграции, резервные копии и перенос данных."""

import datetime
import json
import logging
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from . import storage as _storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    ext_id               TEXT,
    name                 TEXT NOT NULL,
    organization         TEXT,
    responsible_fio      TEXT,
    responsible_position TEXT,
    sort_order           INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS employees (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dept_id     INTEGER NOT NULL REFERENCES departments(id) ON DELETE CASCADE,
    n           INTEGER,
    fio         TEXT NOT NULL,
    tab_number  TEXT,
    oklad       REAL,
    position    TEXT,
    sort_order  INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings_kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS feature_data (
    feature TEXT NOT NULL,
    name    TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (feature, name)
);

CREATE TABLE IF NOT EXISTS smart_edit_templates (
    name   TEXT PRIMARY KEY,
    format TEXT NOT NULL,
    edits  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feature_checklists (
    feature_key TEXT PRIMARY KEY,
    version     INTEGER NOT NULL,
    items       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calendar_years (
    year       INTEGER PRIMARY KEY,
    holidays   TEXT,
    short_days TEXT,
    work_days  TEXT          -- перенесённые РАБОЧИЕ дни (рабочая суббота/среда), MM-DD
);

-- ---- Функция «Приложение к табелю» -------------------------------------
-- Постоянная нагрузка сотрудника (стандартное число обслуживаемых в день
-- по каждому сектору) + норма. Не зависит от месяца, редактируется.
CREATE TABLE IF NOT EXISTS pril_load_default (
    employee_id INTEGER PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
    load_gor    REAL DEFAULT 0,
    load_chast  REAL DEFAULT 0,
    norma_gor   REAL DEFAULT 10,
    norma_chast REAL DEFAULT 8,
    active      INTEGER DEFAULT 1
);

-- Помесячные переопределения нагрузки по периодам дат (блоками).
-- Если на (employee, year, month, sector) есть строки — они задают значения
-- по дням; иначе берётся постоянная нагрузка из pril_load_default.
CREATE TABLE IF NOT EXISTS pril_period (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL,
    sector      TEXT NOT NULL,          -- 'gor' | 'chast'
    day_from    INTEGER NOT NULL,
    day_to      INTEGER NOT NULL,
    value       REAL NOT NULL
);

-- Отсутствия (импортируются из Табеля, правятся вручную здесь).
CREATE TABLE IF NOT EXISTS pril_absence (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL,
    day_from    INTEGER NOT NULL,
    day_to      INTEGER NOT NULL,
    code        TEXT
);

-- Ручное перераспределение чел/дней: на дни day_from..day_to по сектору
-- передать value человек/день от одного сотрудника другому.
CREATE TABLE IF NOT EXISTS pril_redistribution (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    year             INTEGER NOT NULL,
    month            INTEGER NOT NULL,
    sector           TEXT NOT NULL,
    from_employee_id INTEGER REFERENCES employees(id) ON DELETE CASCADE,
    to_employee_id   INTEGER REFERENCES employees(id) ON DELETE CASCADE,
    day_from         INTEGER NOT NULL,
    day_to           INTEGER NOT NULL,
    value            REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- ---- Функция «Реестр»: клиенты и их группы (соцработники) --------------
-- Соцработники (группы) и их порядок отображения в реестре.
CREATE TABLE IF NOT EXISTS reestr_workers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fio         TEXT NOT NULL UNIQUE,
    employee_id INTEGER REFERENCES employees(id) ON DELETE SET NULL,  -- связь по ФИО
    sort_order  INTEGER DEFAULT 0
);

-- Клиенты и закреплённый за ними соцработник (по ФИО).
CREATE TABLE IF NOT EXISTS reestr_clients (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fio         TEXT NOT NULL UNIQUE,
    worker_fio  TEXT,
    sort_order  INTEGER DEFAULT 0
);

-- Служебные блобы Реестра в JSON (напр. данные прошлого месяца).
CREATE TABLE IF NOT EXISTS reestr_kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- ---- Функция «Проверка качества»: телефоны клиентов (по ФИО) -----------
-- В реестре телефонов нет; вводятся вручную и запоминаются, чтобы подставлять
-- в следующий раз. Ключ — ФИО клиента (нормализовано по пробелам, регистр сохранён).
CREATE TABLE IF NOT EXISTS pk_phones (
    client_fio TEXT PRIMARY KEY,
    phone      TEXT
);

-- ---- Функция «Планы»: соцработник «Заслушивания» по (отд, год, месяц) --------
-- План задач фиксирован; из года в год меняется только год в датах и соцработник,
-- чей отчёт заслушивается. Здесь запоминаем выбранного соцработника, чтобы не
-- вводить заново; ключ — отделение + год + месяц. Пусто => берётся из шаблона.
CREATE TABLE IF NOT EXISTS plany_workers (
    dept   TEXT,
    year   INTEGER,
    month  INTEGER,
    worker TEXT,
    PRIMARY KEY (dept, year, month)
);

-- ---- Архив сформированных документов (все функции) --------------------
-- Копия каждого сгенерированного файла + параметры, чтобы открыть/пересохранить
-- позже и (в будущем) переиспользовать настройки.
CREATE TABLE IF NOT EXISTS documents (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    feature    TEXT NOT NULL,      -- ключ функции (timesheet/reestr/.../grafiki)
    title      TEXT,               -- человекочитаемое имя
    filename   TEXT,               -- имя файла с расширением
    created_at TEXT,               -- дата/время формирования (ISO)
    params     TEXT,               -- JSON параметров (период/отделение и т.п.)
    content    BLOB                -- содержимое файла
);
CREATE INDEX IF NOT EXISTS idx_documents_feature_latest
    ON documents(feature, created_at DESC, id DESC);
"""


def db_path():
    return os.path.join(_storage.app_base_dir(), "data", "app.db")


def backup_dir():
    d = os.path.join(_storage.app_base_dir(), "data", "backups")
    os.makedirs(d, exist_ok=True)
    return d


_UNIFIED_DATA = "unified_feature_data"
_LEGACY_JSON = {
    "_app": ("ui_state.json",),
    "proezd": ("settings.json", "lexicon.json", "worker_forms.json"),
    "reestr": ("settings.json",),
    "gos_zadanie": ("services_seed.json",),
    "protokol": ("plan.json", "draft_*.json", "history_*.json"),
    "file_completion": ("rules.json", "rules_*.json"),
}


def _has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _old_protocol_rows(conn):
    if not _has_table(conn, "transfer_files"):
        return None
    rows = []
    for name, content in conn.execute("SELECT name, content FROM transfer_files"):
        if not re.fullmatch(r"(?:draft_[A-Za-z0-9_]+|history_[a-f0-9]+)\.json", name):
            raise ValueError("Недопустимое имя файла в копии.")
        rows.append(("protokol", name, json.dumps(json.loads(content), ensure_ascii=False)))
    return rows


def _migrate_feature_data(conn):
    _insert_feature_rows(conn, _old_protocol_rows(conn) or ())
    data = Path(db_path()).parent
    for feature, patterns in _LEGACY_JSON.items():
        for pattern in patterns:
            for path in sorted((data / feature).glob(pattern)):
                if not path.is_file():
                    continue
                try:
                    value = json.loads(path.read_text(encoding="utf-8-sig"))
                except (UnicodeError, ValueError):
                    logging.getLogger(__name__).warning("Пропущен повреждённый файл %s", path.name)
                    continue
                _insert_feature_rows(conn, [(feature, path.name, json.dumps(value, ensure_ascii=False))])
    old_templates = data / "smart_edit" / "templates.sqlite3"
    if old_templates.is_file():
        with closing(_readonly(old_templates)) as source:
            if _has_table(source, "templates"):
                conn.executemany("INSERT OR IGNORE INTO smart_edit_templates VALUES (?, ?, ?)",
                                 source.execute("SELECT name, format, edits FROM templates"))
    conn.execute("DROP TABLE IF EXISTS transfer_files")
    _meta_set(conn, _UNIFIED_DATA, "1")


def _insert_feature_rows(conn, rows):
    conn.executemany("INSERT INTO feature_data VALUES (?, ?, ?) ON CONFLICT(feature,name) DO NOTHING", rows)


def feature_load(feature, name, default=None):
    ensure_seeded()
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT value FROM feature_data WHERE feature=? AND name=?", (feature, name)).fetchone()
    return json.loads(row[0]) if row else default


def feature_list(feature, pattern):
    ensure_seeded()
    with closing(get_conn()) as conn:
        rows = conn.execute("SELECT value FROM feature_data WHERE feature=? AND name GLOB ? ORDER BY name",
                            (feature, pattern))
        return [json.loads(row[0]) for row in rows]


def feature_save_many(feature, items):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        conn.executemany(
            "INSERT INTO feature_data VALUES (?, ?, ?) "
            "ON CONFLICT(feature,name) DO UPDATE SET value=excluded.value",
            ((feature, name, json.dumps(value, ensure_ascii=False)) for name, value in items.items()),
        )


def feature_update_mapping(feature, name, key, value):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM feature_data WHERE feature=? AND name=?", (feature, name)).fetchone()
        items = json.loads(row[0]) if row else {}
        items[key] = value
        conn.execute(
            "INSERT INTO feature_data VALUES (?, ?, ?) "
            "ON CONFLICT(feature,name) DO UPDATE SET value=excluded.value",
            (feature, name, json.dumps(items, ensure_ascii=False)),
        )


def _copy_sqlite(src, dest):
    with closing(_readonly(src)) as source, closing(sqlite3.connect(dest)) as target:
        source.backup(target)


def _snapshot(dest, *, replace=True):
    fd, temporary = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(dest)), suffix=".db")
    os.close(fd)
    try:
        _copy_sqlite(db_path(), temporary)
        if replace:
            os.replace(temporary, dest)
        else:
            try:
                os.link(temporary, dest)
            except FileExistsError:
                pass
            except OSError:
                # Например, диск с FAT. Один файл на дату и на таких носителях.
                if not os.path.exists(dest):
                    os.replace(temporary, dest)
    finally:
        Path(temporary).unlink(missing_ok=True)


def backup_db(keep=10, *, reason="daily"):
    """Резервная копия SQLite. Автоматическая — одна на календарную дату."""
    src = db_path()
    if not os.path.isfile(src) or not os.path.getsize(src):
        return None
    now = datetime.datetime.now()
    if reason == "before-migration":
        filename = "app-before-unified.db"
    elif reason == "before-import":
        filename = f"app-import-{now:%Y%m%d-%H%M%S-%f}.db"
    else:
        filename = f"app-{now:%Y%m%d}.db"
    try:
        folder = backup_dir()
        dest = os.path.join(folder, filename)
        if os.path.exists(dest):
            return dest
        _snapshot(dest, replace=False)
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).exception("Не удалось создать резервную копию SQLite")
        return None
    if reason == "daily":
        files = sorted(p for p in Path(folder).glob("app-????????.db")
                       if re.fullmatch(r"app-\d{8}\.db", p.name))
        for old in files[:-max(1, keep)]:
            try:
                os.remove(old)
            except OSError:
                pass
    return dest


def export_db(dest):
    """Экспортировать согласованную копию всех данных приложения."""
    ensure_seeded()
    if os.path.realpath(dest) == os.path.realpath(db_path()):
        raise ValueError("Выберите отдельный файл для экспорта.")
    _snapshot(dest)
    return dest


def import_db(src):
    """Проверить и заменить общую базу, сохранив данные, которых нет в старой копии."""
    if os.path.realpath(src) == os.path.realpath(db_path()):
        raise ValueError("Нельзя импортировать рабочую базу в саму себя.")
    with closing(_readonly(src)) as source:
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Повреждённая база данных.")
        source.execute("SELECT 1 FROM departments LIMIT 1")
        _old_protocol_rows(source)
    ensure_seeded()
    if backup_db(reason="before-import") is None:
        raise OSError("Не удалось создать резервную копию. Импорт отменён.")
    with tempfile.TemporaryDirectory(dir=Path(db_path()).parent) as folder:
        staged = Path(folder) / "incoming.db"
        _copy_sqlite(src, staged)
        with closing(sqlite3.connect(staged)) as incoming, closing(get_conn()) as previous:
            incoming.row_factory = sqlite3.Row
            if not (_has_table(incoming, "meta") and _meta_get(incoming, _UNIFIED_DATA)):
                bundled = _old_protocol_rows(incoming)
                init_db(incoming)
                with incoming:
                    rows = previous.execute("SELECT feature, name, value FROM feature_data")
                    _insert_feature_rows(incoming, (
                        tuple(row) for row in rows if bundled is None or row[0] != "protokol"
                        or not row[1].startswith(("draft_", "history_"))
                    ))
                    _insert_feature_rows(incoming, bundled or ())
                    incoming.executemany("INSERT OR IGNORE INTO smart_edit_templates VALUES (?, ?, ?)",
                                         previous.execute("SELECT name, format, edits FROM smart_edit_templates"))
                    incoming.execute("DROP TABLE IF EXISTS transfer_files")
                    _meta_set(incoming, _UNIFIED_DATA, "1")
        os.replace(staged, db_path())
    global _ENSURED
    _ENSURED = False
    return True


def get_conn():
    path = db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn=None):
    own = conn is None
    conn = conn or get_conn()
    try:
        conn.executescript(SCHEMA)
        _migrate_schema(conn)
        conn.commit()
    finally:
        if own:
            conn.close()


def _migrate_schema(conn):
    """Безопасные доработки схемы на уже существующих базах (ADD COLUMN)."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(calendar_years)")}
    if "work_days" not in cols:
        conn.execute("ALTER TABLE calendar_years ADD COLUMN work_days TEXT")


# ----------------------------------------------------------------- засев
def _meta_get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def _meta_set(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


_ENSURED = False


def ensure_seeded():
    """Создать схему, засеять справочники и однократно перенести данные из JSON.

    Состоит из независимых идемпотентных шагов, каждый со своим флагом в meta:
      • seeded        — первичный засев из JSON Табеля (только на чистой базе);
      • ts_migrated   — однократный перенос правок состава/настроек/календаря,
                        сделанных в «Табеле» в JSON после засева, в базу;
      • reestr_seeded — однократная загрузка клиентов/групп «Реестра» в базу.
      • otd2_restored — однократное добавление отсутствующего отделения № 2;
      • unified_feature_data — перенос личных шаблонов и данных из прежних файлов.
    В рамках процесса выполняется один раз (далее — пустышка).
    """
    global _ENSURED
    if _ENSURED == db_path():
        return
    if os.path.isfile(db_path()) and os.path.getsize(db_path()):
        with closing(_readonly(db_path())) as old:
            needs_backup = not (_has_table(old, "meta") and
                                old.execute("SELECT 1 FROM meta WHERE key=?", (_UNIFIED_DATA,)).fetchone())
        if needs_backup and backup_db(reason="before-migration") is None:
            raise OSError("Не удалось сохранить копию базы перед обновлением.")
    conn = get_conn()
    try:
        init_db(conn)  # создаст и новые таблицы (CREATE TABLE IF NOT EXISTS)
        conn.execute("BEGIN IMMEDIATE")
        fresh = not _meta_get(conn, "seeded")
        if fresh:
            _seed_departments_employees(conn)
            _seed_settings(conn)
            _seed_calendar(conn)
            _seed_pril_loads(conn)
            _meta_set(conn, "seeded", "1")
            _meta_set(conn, "ts_migrated", "1")  # свежая база уже из актуального JSON
        if not _meta_get(conn, "ts_migrated"):
            _migrate_timesheet_from_json(conn)
            _meta_set(conn, "ts_migrated", "1")
        if not _meta_get(conn, "otd2_restored"):
            _restore_otd2(conn)
            _meta_set(conn, "otd2_restored", "1")
        if not _meta_get(conn, "reestr_seeded"):
            _seed_reestr(conn)
            _meta_set(conn, "reestr_seeded", "1")
        if not _meta_get(conn, _UNIFIED_DATA):
            _migrate_feature_data(conn)
        conn.commit()
    finally:
        conn.close()
    _ENSURED = db_path()
    backup_db()


def _timesheet_package():
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "features", "timesheet",
    )


def _read_timesheet_json(name):
    """Прочитать JSON Табеля (из data/timesheet или из значений по умолчанию)."""
    try:
        return _storage.load_legacy_json("timesheet", _timesheet_package(), name)
    except Exception:  # noqa: BLE001 — нет файла/значения по умолчанию
        return None


def _seed_departments_employees(conn):
    data = _read_timesheet_json("departments.json")
    if not data:
        return
    for order, department in enumerate(data.get("departments", [])):
        _insert_seed_department(conn, department, order)


def _insert_seed_department(conn, department, order):
    cursor = conn.execute(
        "INSERT INTO departments(ext_id,name,organization,responsible_fio,"
        "responsible_position,sort_order) VALUES(?,?,?,?,?,?)",
        (department.get("id"), department.get("name", ""), department.get("organization", ""),
         department.get("responsible_fio", ""), department.get("responsible_position", ""), order),
    )
    for order, employee in enumerate(department.get("employees", [])):
        conn.execute(
            "INSERT INTO employees(dept_id,n,fio,tab_number,oklad,position,sort_order)"
            " VALUES(?,?,?,?,?,?,?)",
            (cursor.lastrowid, employee.get("n", order + 1), employee.get("fio", ""),
             str(employee.get("tab_number", "")), _num(employee.get("oklad")),
             employee.get("position", ""), order),
        )
    return cursor.lastrowid


def _restore_otd2(conn):
    """Добавить восстановленный состав только при отсутствии отделения № 2."""
    for department in conn.execute("SELECT ext_id, name FROM departments"):
        ext_id = (department["ext_id"] or "").strip().casefold()
        name = department["name"]
        if ext_id in {"otd2", "2"} or re.search(r"^\s*(?:отделение\b|отд\.)[^№\d]*№?\s*0*2\b", name, re.I):
            return

    resource_dir = _storage.feature_resource_dir("timesheet", _timesheet_package())
    with open(os.path.join(resource_dir, "data", "departments.json"), encoding="utf-8") as source:
        departments = json.load(source)["departments"]
    seed = next(department for department in departments if department["id"] == "otd2")
    order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM departments").fetchone()[0]
    department_id = _insert_seed_department(conn, seed, order)
    _seed_pril_loads(conn, department_id=department_id)


def _seed_settings(conn):
    data = _read_timesheet_json("settings.json")
    if not data:
        return
    for key, value in data.items():
        conn.execute(
            "INSERT INTO settings_kv(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO NOTHING",
            (key, json.dumps(value, ensure_ascii=False)),
        )


def _seed_calendar(conn):
    data = _read_timesheet_json("calendar.json")
    if not data:
        return
    for year, ydata in data.items():
        conn.execute(
            "INSERT INTO calendar_years(year,holidays,short_days,work_days) "
            "VALUES(?,?,?,?) ON CONFLICT(year) DO NOTHING",
            (int(year),
             json.dumps(ydata.get("holidays", []), ensure_ascii=False),
             json.dumps(ydata.get("short_days", []), ensure_ascii=False),
             json.dumps(ydata.get("work_days", []), ensure_ascii=False)),
        )


def _seed_pril_loads(conn, *, department_id=None):
    """Засеять постоянную нагрузку соцработников из loads_seed.json (по ФИО)."""
    pkg = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "features", "prilozhenie",
    )
    seed = None
    try:
        seed = _storage.load_legacy_json("prilozhenie", pkg, "loads_seed.json")
    except Exception:  # noqa: BLE001
        seed = None
    by_fio = {}
    if seed:
        for item in seed:
            by_fio[_norm_fio(item.get("fio", ""))] = item
    if department_id is None:
        rows = conn.execute("SELECT id, fio FROM employees")
    else:
        rows = conn.execute("SELECT id, fio FROM employees WHERE dept_id=?", (department_id,))
    for row in rows:
        item = by_fio.get(_norm_fio(row["fio"]))
        if item is None:
            # Зав. отделения и не найденные — нагрузка 0, не активны в приложении.
            conn.execute(
                "INSERT OR IGNORE INTO pril_load_default(employee_id,load_gor,"
                "load_chast,norma_gor,norma_chast,active) VALUES(?,?,?,?,?,?)",
                (row["id"], 0, 0, 10, 8, 0),
            )
            continue
        conn.execute(
            "INSERT OR IGNORE INTO pril_load_default(employee_id,load_gor,"
            "load_chast,norma_gor,norma_chast,active) VALUES(?,?,?,?,?,?)",
            (row["id"], _num(item.get("load_gor", 0)), _num(item.get("load_chast", 0)),
             _num(item.get("norma_gor", 10)) or 10, _num(item.get("norma_chast", 8)) or 8, 1),
        )


def _num(v):
    if v in (None, ""):
        return None
    try:
        f = float(v)
        return int(f) if f == int(f) else f
    except (TypeError, ValueError):
        return None


def _norm_fio(s):
    return " ".join(str(s).split()).strip().lower()


# ===================================================================== миграция
def _migrate_timesheet_from_json(conn):
    """Однократно влить правки состава/настроек/календаря из JSON Табеля в базу.

    Состав сверяется по табельному номеру/ФИО, поэтому id существующих сотрудников
    (а значит и привязанные к ним данные «Приложения») сохраняются. Настройки и
    календарь перезаписываются значениями из JSON (актуальная версия — у Табеля).
    """
    data = _read_timesheet_json("departments.json")
    if data and data.get("departments"):
        replace_departments(conn, data["departments"], match_by_fio=True)
    settings = _read_timesheet_json("settings.json")
    if settings:
        write_settings(conn, settings)
    calendar = _read_timesheet_json("calendar.json")
    if calendar:
        write_calendar(conn, calendar)


def _seed_reestr(conn):
    """Однократно загрузить клиентов и группы «Реестра» в базу.

    Берём пользовательский worker_map.json (сохранит сделанные назначения), иначе
    зашитый grouping_seed.json. prev_month.json, если есть, кладём в reestr_kv.
    """
    wm = None
    user_wm = _storage.legacy_data_path("reestr", "worker_map.json")
    if os.path.exists(user_wm):
        try:
            with open(user_wm, "r", encoding="utf-8") as f:
                wm = json.load(f)
        except Exception:  # noqa: BLE001
            wm = None
    if wm is None:
        pkg = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "features", "reestr",
        )
        try:
            wm = _storage.load_legacy_json("reestr", pkg, "grouping_seed.json")
        except Exception:  # noqa: BLE001
            wm = None
    if wm:
        reestr_save_map(conn, {
            "worker_order": list(wm.get("worker_order", [])),
            "client_worker": dict(wm.get("client_worker", {})),
        })
    prev_path = _storage.legacy_data_path("reestr", "prev_month.json")
    if os.path.exists(prev_path):
        try:
            with open(prev_path, "r", encoding="utf-8") as f:
                reestr_set_kv(conn, "prev_month", json.load(f))
        except Exception:  # noqa: BLE001
            pass


# ============================================================ помощники (conn)
def replace_departments(conn, departments, match_by_fio=False):
    """Привести таблицы departments/employees к переданному составу.

    departments — список словарей формы timesheet.storage.load_departments
    ({_db_id, id, name, organization, responsible_fio, responsible_position,
      employees:[{_db_id, n, fio, tab_number, oklad, position}]}).
    Сотрудник опознаётся по _db_id; при match_by_fio (перенос из JSON, где _db_id
    нет) — по табельному номеру, затем по ФИО. Это сохраняет id и привязанные к нему
    данные «Приложения» (pril_* с ON DELETE CASCADE). Отсутствующие — удаляются.
    """
    seen_dept_ids = []
    for di, dept in enumerate(departments):
        dept_id = dept.get("_db_id")
        ext_id = dept.get("id") or None
        name = dept.get("name", "")
        if dept_id is None and match_by_fio:
            row = None
            if ext_id:
                row = conn.execute(
                    "SELECT id FROM departments WHERE ext_id=?", (ext_id,)).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id FROM departments WHERE name=?", (name,)).fetchone()
            if row is not None:
                dept_id = row["id"]
        exists = dept_id is not None and conn.execute(
            "SELECT 1 FROM departments WHERE id=?", (dept_id,)).fetchone()
        if exists:
            conn.execute(
                "UPDATE departments SET ext_id=?, name=?, organization=?, "
                "responsible_fio=?, responsible_position=?, sort_order=? WHERE id=?",
                (ext_id, name, dept.get("organization", ""),
                 dept.get("responsible_fio", ""), dept.get("responsible_position", ""),
                 di, dept_id),
            )
        else:
            cur = conn.execute(
                "INSERT INTO departments(ext_id,name,organization,responsible_fio,"
                "responsible_position,sort_order) VALUES(?,?,?,?,?,?)",
                (ext_id, name, dept.get("organization", ""),
                 dept.get("responsible_fio", ""), dept.get("responsible_position", ""), di),
            )
            dept_id = cur.lastrowid
        seen_dept_ids.append(dept_id)
        _replace_employees(conn, dept_id, dept.get("employees", []), match_by_fio)
    if seen_dept_ids:
        q = ",".join("?" * len(seen_dept_ids))
        conn.execute(
            f"DELETE FROM departments WHERE id NOT IN ({q})", tuple(seen_dept_ids))
    else:
        conn.execute("DELETE FROM departments")


def _replace_employees(conn, dept_id, employees, match_by_fio):
    existing = conn.execute(
        "SELECT id, tab_number, fio FROM employees WHERE dept_id=?", (dept_id,)).fetchall()
    by_tab, by_fio = {}, {}
    for r in existing:
        if r["tab_number"]:
            by_tab.setdefault(str(r["tab_number"]).strip(), r["id"])
        by_fio.setdefault(_norm_fio(r["fio"]), r["id"])
    seen = []
    for ei, emp in enumerate(employees):
        eid = emp.get("_db_id")
        fio = emp.get("fio", "")
        tab = str(emp.get("tab_number", "") or "").strip()
        if eid is None and match_by_fio:
            if tab and tab in by_tab:
                eid = by_tab[tab]
            elif _norm_fio(fio) in by_fio:
                eid = by_fio[_norm_fio(fio)]
        n = emp.get("n", ei + 1)
        oklad = _num(emp.get("oklad"))
        pos = emp.get("position", "")
        exists = eid is not None and conn.execute(
            "SELECT 1 FROM employees WHERE id=? AND dept_id=?", (eid, dept_id)).fetchone()
        if exists:
            conn.execute(
                "UPDATE employees SET n=?, fio=?, tab_number=?, oklad=?, position=?, "
                "sort_order=? WHERE id=?", (n, fio, tab, oklad, pos, ei, eid))
        else:
            cur = conn.execute(
                "INSERT INTO employees(dept_id,n,fio,tab_number,oklad,position,sort_order)"
                " VALUES(?,?,?,?,?,?,?)", (dept_id, n, fio, tab, oklad, pos, ei))
            eid = cur.lastrowid
            active = 0 if "зав" in (pos or "").lower() else 1
            conn.execute(
                "INSERT OR IGNORE INTO pril_load_default(employee_id,load_gor,load_chast,"
                "norma_gor,norma_chast,active) VALUES(?,?,?,?,?,?)",
                (eid, 0, 0, 10, 8, active))
        seen.append(eid)
    if seen:
        q = ",".join("?" * len(seen))
        conn.execute(
            f"DELETE FROM employees WHERE dept_id=? AND id NOT IN ({q})", (dept_id, *seen))
    else:
        conn.execute("DELETE FROM employees WHERE dept_id=?", (dept_id,))


def _departments_to_dict(conn):
    out = []
    depts = conn.execute("SELECT * FROM departments ORDER BY sort_order, id").fetchall()
    employees_by_department = {}
    for emp in conn.execute("SELECT * FROM employees ORDER BY dept_id, sort_order, n, id"):
        employees_by_department.setdefault(emp["dept_id"], []).append(emp)
    for d in depts:
        emps = employees_by_department.get(d["id"], [])
        out.append({
            "_db_id": d["id"],
            "id": d["ext_id"] or "",
            "name": d["name"],
            "organization": d["organization"] or "",
            "responsible_fio": d["responsible_fio"] or "",
            "responsible_position": d["responsible_position"] or "",
            "employees": [{
                "_db_id": e["id"],
                "n": e["n"] if e["n"] is not None else i + 1,
                "fio": e["fio"],
                "tab_number": e["tab_number"] or "",
                "oklad": e["oklad"] if e["oklad"] is not None else "",
                "position": e["position"] or "",
            } for i, e in enumerate(emps)],
        })
    return {"departments": out}


def read_settings(conn):
    rows = conn.execute("SELECT key, value FROM settings_kv").fetchall()
    out = {}
    for r in rows:
        try:
            out[r["key"]] = json.loads(r["value"])
        except (ValueError, TypeError):
            out[r["key"]] = r["value"]
    return out


def write_settings(conn, data):
    for key, value in data.items():
        conn.execute(
            "INSERT INTO settings_kv(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)))


def read_calendar(conn):
    rows = conn.execute(
        "SELECT year, holidays, short_days, work_days FROM calendar_years").fetchall()
    out = {}
    for r in rows:
        out[str(r["year"])] = {
            "holidays": json.loads(r["holidays"] or "[]"),
            "short_days": json.loads(r["short_days"] or "[]"),
            "work_days": json.loads(r["work_days"] or "[]"),
        }
    return out


def write_calendar(conn, data):
    conn.execute("DELETE FROM calendar_years")
    for year, yd in data.items():
        conn.execute(
            "INSERT INTO calendar_years(year,holidays,short_days,work_days) "
            "VALUES(?,?,?,?)",
            (int(year),
             json.dumps(yd.get("holidays", []), ensure_ascii=False),
             json.dumps(yd.get("short_days", []), ensure_ascii=False),
             json.dumps(yd.get("work_days", []), ensure_ascii=False)))


def reestr_load_map(conn):
    workers = conn.execute(
        "SELECT fio FROM reestr_workers ORDER BY sort_order, id").fetchall()
    clients = conn.execute(
        "SELECT fio, worker_fio FROM reestr_clients ORDER BY sort_order, id").fetchall()
    return {
        "worker_order": [r["fio"] for r in workers],
        "client_worker": {r["fio"]: r["worker_fio"] for r in clients},
    }


def reestr_save_map(conn, obj):
    """Полностью заменить клиентов и группы (зависимостей по FK нет)."""
    conn.execute("DELETE FROM reestr_clients")
    conn.execute("DELETE FROM reestr_workers")
    emp_by_fio = {_norm_fio(r["fio"]): r["id"]
                  for r in conn.execute("SELECT id, fio FROM employees").fetchall()}
    for i, fio in enumerate(obj.get("worker_order", [])):
        if not fio:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO reestr_workers(fio, employee_id, sort_order) "
            "VALUES(?,?,?)", (fio, emp_by_fio.get(_norm_fio(fio)), i))
    for i, (cfio, wfio) in enumerate(obj.get("client_worker", {}).items()):
        if not cfio:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO reestr_clients(fio, worker_fio, sort_order) "
            "VALUES(?,?,?)", (cfio, wfio, i))


def reestr_get_kv(conn, key, default=None):
    r = conn.execute("SELECT value FROM reestr_kv WHERE key=?", (key,)).fetchone()
    if not r:
        return default
    try:
        return json.loads(r["value"])
    except (ValueError, TypeError):
        return default


def reestr_set_kv(conn, key, obj):
    conn.execute(
        "INSERT INTO reestr_kv(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(obj, ensure_ascii=False)))


# ============================================ публичный API для функций (своё conn)
def departments_load():
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        return _departments_to_dict(conn)


def departments_save(data):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        replace_departments(conn, data.get("departments", []))
        conn.commit()


def settings_load():
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        return read_settings(conn)


def settings_save(data):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        write_settings(conn, data)
        conn.commit()


def calendar_load():
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        return read_calendar(conn)


def calendar_save(data):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        write_calendar(conn, data)
        conn.commit()


def reestr_map_load():
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        return reestr_load_map(conn)


def reestr_map_save(obj):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        reestr_save_map(conn, obj)
        conn.commit()


def reestr_kv_load(key, default=None):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        return reestr_get_kv(conn, key, default)


def reestr_kv_save(key, obj):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        reestr_set_kv(conn, key, obj)
        conn.commit()


def employee_worker_fios():
    """ФИО соцработников из единой базы (для списков выбора в «Реестре»)."""
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        rows = conn.execute(
            "SELECT fio, position FROM employees ORDER BY sort_order, n, id").fetchall()
    return [r["fio"] for r in rows if "работник" in (r["position"] or "").lower()]


# =================================== телефоны клиентов «Проверки качества»
def _pk_key(fio):
    """Ключ телефона: нормализуем только пробелы, регистр сохраняем (в отличие от
    _norm_fio, который приводит к нижнему регистру — тут ФИО должно остаться читаемым)."""
    return " ".join(str(fio or "").split())


def pk_phone_load(client_fio):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        r = conn.execute("SELECT phone FROM pk_phones WHERE client_fio=?",
                         (_pk_key(client_fio),)).fetchone()
    return r["phone"] if r and r["phone"] else ""


def pk_phone_save(client_fio, phone):
    key = _pk_key(client_fio)
    if not key:
        return
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        conn.execute(
            "INSERT INTO pk_phones(client_fio, phone) VALUES(?,?) "
            "ON CONFLICT(client_fio) DO UPDATE SET phone=excluded.phone",
            (key, (phone or "").strip()))
        conn.commit()


def pk_phones_load_all():
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        rows = conn.execute("SELECT client_fio, phone FROM pk_phones ORDER BY client_fio").fetchall()
    return {r["client_fio"]: r["phone"] for r in rows}


def pk_phone_delete(client_fio):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        conn.execute("DELETE FROM pk_phones WHERE client_fio=?", (_pk_key(client_fio),))
        conn.commit()


# =================================== соцработники «Заслушивания» функции «Планы»
def plany_worker_load(dept, year, month):
    """Сохранённый соцработник для (отд, год, месяц) или '' если не задан."""
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        r = conn.execute(
            "SELECT worker FROM plany_workers WHERE dept=? AND year=? AND month=?",
            (str(dept), int(year), int(month))).fetchone()
    return r["worker"] if r and r["worker"] else ""


def plany_worker_save(dept, year, month, worker):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        conn.execute(
            "INSERT INTO plany_workers(dept, year, month, worker) VALUES(?,?,?,?) "
            "ON CONFLICT(dept, year, month) DO UPDATE SET worker=excluded.worker",
            (str(dept), int(year), int(month), (worker or "").strip()))
        conn.commit()


def plany_workers_load_all(dept, year):
    """Все заданные соцработники за год как {месяц: соцработник}."""
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        rows = conn.execute(
            "SELECT month, worker FROM plany_workers WHERE dept=? AND year=?",
            (str(dept), int(year))).fetchall()
    return {int(r["month"]): r["worker"] for r in rows if r["worker"]}


# ======================================================= архив документов
def documents_add(feature, title, filename, params, content):
    """Сохранить сформированный документ (копию файла + параметры) в базу."""
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        conn.execute(
            "INSERT INTO documents(feature,title,filename,created_at,params,content) "
            "VALUES(?,?,?,?,?,?)",
            (feature, title, filename,
             datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             json.dumps(params or {}, ensure_ascii=False), content))
        conn.commit()


def documents_add_batch(feature, files, params):
    ensure_seeded()
    created = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payload = json.dumps(params or {}, ensure_ascii=False)
    with closing(get_conn()) as conn, conn:
        conn.executemany(
            "INSERT INTO documents(feature,title,filename,created_at,params,content) VALUES(?,?,?,?,?,?)",
            ((feature, filename, filename, created, payload, content) for filename, content in files.items()),
        )


def documents_last_params(feature):
    """Только параметры последнего документа функции, без загрузки всего архива."""
    ensure_seeded()
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT params FROM documents WHERE feature=? "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (feature,)).fetchone()
    return row["params"] if row else None


def documents_list():
    """Список документов (без содержимого), новые сверху."""
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        rows = conn.execute(
            "SELECT id, feature, title, filename, created_at, params, length(content) AS size "
            "FROM documents ORDER BY created_at DESC, id DESC").fetchall()
    return [dict(r) for r in rows]


def documents_get(doc_id):
    """(filename, content_bytes) по id или (None, None)."""
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        r = conn.execute(
            "SELECT filename, content FROM documents WHERE id=?", (doc_id,)).fetchone()
    return (r["filename"], r["content"]) if r else (None, None)


def documents_delete(doc_id):
    ensure_seeded()
    with closing(get_conn()) as conn, conn:
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        conn.commit()
