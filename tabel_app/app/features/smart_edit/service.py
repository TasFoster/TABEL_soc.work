"""Запись правок, их проверка на другом документе и хранение личных шаблонов."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from ...core.storage import feature_data_dir
from . import sheets, word


def _adapter(path):
    suffix = Path(path).suffix.lower()
    if suffix in {".docx", ".odt"}:
        return word
    if suffix in {".csv", ".ods", ".xlsx"}:
        return sheets
    raise ValueError("Поддерживаются DOCX, ODT, CSV, ODS и XLSX.")


def inspect_file(path):
    return _adapter(path).inspect_file(path)


def _validate(edits):
    result = []
    for edit in edits:
        if not isinstance(edit, dict) or not all(isinstance(edit.get(k), str)
                                                  for k in ("key", "before", "after")):
            raise ValueError("Повреждена запись правки.")
        if not edit["key"]:
            raise ValueError("У правки отсутствует адрес.")
        result.append({k: edit[k] for k in ("key", "before", "after")})
    return result


def _replay(values, edits, *, allow_blank_cells=False):
    updated = values.copy()
    for edit in _validate(edits):
        key, before, after = edit["key"], edit["before"], edit["after"]
        if key not in updated:
            if not allow_blank_cells or before:
                raise ValueError(f"В файле отсутствует позиция «{key}».")
            updated[key] = ""
        current = updated[key]
        if current == before:
            updated[key] = after
        elif current != after:
            # Фрагмент можно заменить в изменившемся абзаце, если он встречается
            # ровно один раз. Чужой текст вокруг него остаётся на месте.
            if not allow_blank_cells and before and current.count(before) == 1:
                updated[key] = current.replace(before, after, 1)
            else:
                raise ValueError(f"«{key}»: исходное значение отличается. Проверьте файл и шаблон.")
    return updated


def preview_edits(path, edits):
    return _replay(inspect_file(path), edits, allow_blank_cells=_adapter(path) is sheets)


def apply_edits(path, dest, edits):
    source, target = Path(path), Path(dest)
    if source.resolve() == target.resolve() or (target.exists() and source.samefile(target)):
        raise ValueError("Сохраните результат в отдельный файл.")
    if source.suffix.lower() != target.suffix.lower():
        raise ValueError("Расширение копии должно совпадать с расширением исходного файла.")
    values = inspect_file(source)
    updated = _replay(values, edits, allow_blank_cells=_adapter(source) is sheets)
    changes = {key: value for key, value in updated.items() if values.get(key, "") != value}
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=target.suffix, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        _adapter(source).write_file(source, temporary, changes)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _connect():
    path = Path(feature_data_dir("smart_edit")) / "templates.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS templates "
                 "(name TEXT PRIMARY KEY, format TEXT NOT NULL, edits TEXT NOT NULL)")
    return conn


def list_templates():
    with closing(_connect()) as conn:
        return sorted((row[0] for row in conn.execute("SELECT name FROM templates")), key=str.casefold)


def save_template(name, source_path, edits, *, overwrite=False):
    name = name.strip()
    if not name:
        raise ValueError("Введите название шаблона.")
    _adapter(source_path)
    edits = _validate(edits)
    if not edits:
        raise ValueError("Добавьте хотя бы одну правку.")
    payload = json.dumps(edits, ensure_ascii=False)
    with closing(_connect()) as conn, conn:
        statement = "INSERT INTO templates (name,format,edits) VALUES (?,?,?)"
        if overwrite:
            statement += " ON CONFLICT(name) DO UPDATE SET format=excluded.format, edits=excluded.edits"
        try:
            conn.execute(statement, (name, Path(source_path).suffix.lower(), payload))
        except sqlite3.IntegrityError as exc:
            raise FileExistsError(f"Шаблон «{name}» уже существует.") from exc


def load_template(name, source_path=None):
    with closing(_connect()) as conn:
        row = conn.execute("SELECT format, edits FROM templates WHERE name=?", (name,)).fetchone()
    if row is None:
        raise ValueError("Шаблон не найден.")
    if source_path and Path(source_path).suffix.lower() != row[0]:
        raise ValueError(f"Для этого шаблона нужен файл формата {row[0]}.")
    return _validate(json.loads(row[1]))
