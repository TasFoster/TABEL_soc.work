"""Настройки интерфейса между сеансами."""

import os
import sqlite3

from . import db

_FEATURE = "_app"
_FILE = "ui_state.json"


def get(key, default=None):
    try:
        return db.feature_load(_FEATURE, _FILE, {}).get(key, default)
    except (OSError, ValueError, sqlite3.Error):
        return default


def set_key(key, value):
    try:
        db.feature_update_mapping(_FEATURE, _FILE, key, value)
    except (OSError, ValueError, sqlite3.Error):
        pass


# --- авто-обновление --------------------------------------------------------------
def skipped_update():
    return get("skipped_update")


def set_skipped_update(version):
    set_key("skipped_update", version)


# --- память папок/выбора (Фаза 3) -------------------------------------------------
def last_dir(kind="save"):
    """Последняя использованная папка (для filedialog initialdir)."""
    return get(f"last_dir_{kind}") or ""


def set_last_dir(path, kind="save"):
    if path:
        set_key(f"last_dir_{kind}", os.path.dirname(path) if os.path.splitext(path)[1] else path)


# --- память выбора отделения по функции (Фаза 4: автоподстановка) -----------------
def last_dept(feature):
    """Название последнего выбранного отделения для функции (или None)."""
    return get(f"dept_{feature}")


def set_last_dept(feature, name):
    if name:
        set_key(f"dept_{feature}", name)


def dept_index(feature, names, default=0):
    """Индекс запомненного отделения в списке names (или default)."""
    want = last_dept(feature)
    if want and want in names:
        return names.index(want)
    return default
