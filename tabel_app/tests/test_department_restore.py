import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.core import db, storage


class DepartmentRestoreTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.enterContext(patch.object(storage, "app_base_dir", return_value=folder))
        self.enterContext(patch.object(db, "_ENSURED", False))

    def test_fresh_database_has_both_departments(self):
        departments = db.departments_load()["departments"]
        self.assertEqual({d["id"]: len(d["employees"]) for d in departments}, {"otd9": 17, "otd2": 15})

    def test_upgrade_adds_department_and_preserves_existing_rows(self):
        legacy = self.root / "data" / "timesheet" / "departments.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({"departments": [{
            "id": "otd9", "name": "Отделение № 9", "employees": [{"fio": "Тестовый сотрудник"}],
        }]}), encoding="utf-8")
        db.init_db()
        with closing(db.get_conn()) as conn, conn:
            conn.execute("INSERT INTO departments (id, ext_id, name) VALUES (11, 'otd9', 'Мой справочник № 9')")
            conn.execute("INSERT INTO employees (id, dept_id, fio, tab_number) VALUES (50, 11, 'Тестовый', '0001')")
            conn.execute("INSERT INTO pril_load_default (employee_id, load_gor, active) VALUES (50, 7, 1)")
            db.write_settings(conn, {"test": "saved"})
            for flag in ("seeded", "ts_migrated", "reestr_seeded"):
                db._meta_set(conn, flag, "1")

        for _ in range(2):
            db._ENSURED = False
            departments = db.departments_load()["departments"]
            self.assertEqual([(d["id"], len(d["employees"])) for d in departments], [("otd9", 1), ("otd2", 15)])
            self.assertEqual(departments[0]["name"], "Мой справочник № 9")
            self.assertEqual(departments[0]["employees"][0]["_db_id"], 50)
        with closing(db.get_conn()) as conn:
            self.assertEqual(conn.execute("SELECT load_gor FROM pril_load_default WHERE employee_id=50").fetchone()[0], 7)
            self.assertEqual(db.read_settings(conn), {"test": "saved"})
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        backups = sorted((self.root / "data" / "backups").glob("*.db"))
        with closing(sqlite3.connect(backups[0])) as before:
            self.assertEqual(before.execute("SELECT ext_id FROM departments").fetchall(), [("otd9",)])

    def test_existing_department_with_custom_id_keeps_local_roster(self):
        db.init_db()
        with closing(db.get_conn()) as conn, conn:
            conn.execute("INSERT INTO departments (id, ext_id, name) VALUES (12, 'local', 'Отделение №2')")
            conn.execute("INSERT INTO employees (id, dept_id, fio) VALUES (51, 12, 'Местная запись')")
            for flag in ("seeded", "ts_migrated", "reestr_seeded"):
                db._meta_set(conn, flag, "1")
        departments = db.departments_load()["departments"]
        self.assertEqual(len(departments), 1)
        self.assertEqual(departments[0]["employees"][0]["_db_id"], 51)
