"""Пути приложения, встроенные ресурсы и доступ к пользовательским данным."""

import json
import os
import sys


def _is_frozen():
    return getattr(sys, "frozen", False)


def app_base_dir():
    """Базовая папка пользовательских данных."""
    if _is_frozen():
        if sys.platform == "linux":
            xdg_data = os.environ.get("XDG_DATA_HOME", "")
            if not os.path.isabs(xdg_data):
                xdg_data = os.path.join(os.path.expanduser("~"), ".local", "share")
            package = "tabel-lite" if os.path.basename(sys.executable) == "tabel-lite" else "tabel"
            return os.path.join(xdg_data, package)
        return os.path.dirname(os.path.abspath(sys.executable))
    # app/core/storage.py -> core -> app -> tabel_app
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _meipass():
    return getattr(sys, "_MEIPASS", app_base_dir())


def feature_resource_dir(feature, dev_package_dir):
    """Папка ресурсов функции (шаблоны, значения по умолчанию), только для чтения.

    dev_package_dir — путь к пакету функции (из исходников); для .exe ресурсы
    лежат в _MEIPASS/features/<feature>.
    """
    if _is_frozen():
        return os.path.join(_meipass(), "features", feature)
    return dev_package_dir


def legacy_data_path(feature, name):
    return os.path.join(app_base_dir(), "data", feature, name)


def load_resource_json(feature, dev_package_dir, name):
    path = os.path.join(feature_resource_dir(feature, dev_package_dir), "data", name)
    with open(path, encoding="utf-8-sig") as source:
        return json.load(source)


def load_legacy_json(feature, dev_package_dir, name):
    """Только для первоначальной миграции старого справочника."""
    try:
        with open(legacy_data_path(feature, name), encoding="utf-8-sig") as source:
            return json.load(source)
    except FileNotFoundError:
        return load_resource_json(feature, dev_package_dir, name)


def load_json(feature, dev_package_dir, name):
    from . import db

    missing = object()
    result = db.feature_load(feature, name, missing)
    return load_resource_json(feature, dev_package_dir, name) if result is missing else result


def save_json(feature, name, obj):
    from . import db

    db.feature_save_many(feature, {name: obj})


def template_path(feature, dev_package_dir, filename):
    return os.path.join(feature_resource_dir(feature, dev_package_dir), "templates", filename)
