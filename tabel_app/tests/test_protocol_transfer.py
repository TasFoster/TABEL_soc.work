"""Перенос и восстановление всех рабочих данных на изолированной базе."""

import datetime
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.core import db, storage
from app.features.protokol import storage as protocol
from app.features.smart_edit import service as smart_edit


class ProtocolTransferTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(storage, "app_base_dir", return_value=str(self.root)))
        self.enterContext(patch.object(db, "_ENSURED", False))
        self.draft_name = "draft_db_7_2026_11.json"
        self.dept = {"number": "2", "_db_id": 7}

    def legacy_json(self, feature, name, value):
        path = self.root / "data" / feature / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_migrate_export_backup_and_restore(self):
        draft = self.legacy_json("protokol", self.draft_name, {"agenda": "Первая"})
        self.legacy_json("protokol", "history_ab12.json",
                         {"department": "2", "created": "2026-11-25", "draft": {"agenda": "История"}})
        self.legacy_json("proezd", "lexicon.json", {"routes": ["Пункт А"]})
        self.legacy_json("file_completion", "rules_20261209.json", {"test": "Правила"})
        self.legacy_json("_app", "ui_state.json", {"dept": "2"})

        path = self.root / "data" / "smart_edit" / "templates.sqlite3"
        path.parent.mkdir()
        edit = {"key": "A1", "before": "1", "after": "2"}
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE templates (name TEXT, format TEXT, edits TEXT)")
            conn.execute("INSERT INTO templates VALUES (?, ?, ?)", ("Пример", ".csv", json.dumps([edit])))

        target = self.root / "export.db"
        db.export_db(target)
        first_backup = Path(db.backup_db())
        self.assertEqual(Path(db.backup_db()), first_backup)
        self.assertEqual(len(list(first_backup.parent.glob("app-[0-9]*.db"))), 1)
        with closing(sqlite3.connect(first_backup)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM feature_data").fetchone()[0], 5)

        draft.unlink()
        path.unlink()
        protocol.save_draft(self.dept, 2026, 11, {"agenda": "Вторая"})
        smart_edit.save_template("Другой", "data.csv", [edit])
        db.import_db(target)
        self.assertEqual(protocol.load_draft(self.dept, 2026, 11), {"agenda": "Первая"})
        self.assertEqual(protocol.load_history(self.dept)[0]["draft"], {"agenda": "История"})
        self.assertEqual(smart_edit.list_templates(), ["Пример"])
        self.assertEqual(smart_edit.load_template("Пример", "data.csv"), [edit])
        self.assertEqual(db.feature_load("proezd", "lexicon.json"), {"routes": ["Пункт А"]})
        self.assertEqual(db.feature_load("_app", "ui_state.json"), {"dept": "2"})
        self.assertTrue(list(first_backup.parent.glob("app-import-*.db")))
        self.assertFalse(draft.exists())
        self.assertFalse(path.exists())

    def test_next_day_gets_a_new_snapshot(self):
        real_datetime = datetime.datetime

        class NextDay(real_datetime):
            @classmethod
            def now(cls):
                return real_datetime.today() + datetime.timedelta(days=1)

        db.ensure_seeded()
        today = Path(db.backup_db())
        db.feature_save_many("test", {"setting": 42})
        next_day = NextDay.now()
        with patch.object(db.datetime, "datetime", NextDay):
            tomorrow = Path(db.backup_db())
            self.assertEqual(tomorrow, Path(db.backup_db()))
        self.assertEqual(tomorrow.name, f"app-{next_day:%Y%m%d}.db")
        self.assertNotEqual(today, tomorrow)
        with closing(sqlite3.connect(tomorrow)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM feature_data").fetchone()[0], "42")

    def test_legacy_import_with_optional_protocol_bundle(self):
        protocol.save_draft(self.dept, 2026, 11, {"agenda": "Текущая"})
        db.feature_save_many("test", {"key": 123})
        legacy = self.root / "legacy.db"
        db.export_db(legacy)
        with closing(sqlite3.connect(legacy)) as conn, conn:
            conn.execute("DROP TABLE feature_data")
            conn.execute("DROP TABLE smart_edit_templates")
            conn.execute("DELETE FROM meta WHERE key='unified_feature_data'")
        db.import_db(legacy)
        self.assertEqual(protocol.load_draft(self.dept, 2026, 11), {"agenda": "Текущая"})
        with closing(sqlite3.connect(legacy)) as conn, conn:
            conn.execute("CREATE TABLE transfer_files (name TEXT, content BLOB)")
            conn.execute("INSERT INTO transfer_files VALUES (?, ?)",
                         (self.draft_name, json.dumps({"agenda": "Из старой копии"})))
        db.import_db(legacy)
        self.assertEqual(protocol.load_draft(self.dept, 2026, 11), {"agenda": "Из старой копии"})
        self.assertEqual(db.feature_load("test", "key"), 123)

    def test_bad_bundle_does_not_change_data(self):
        source = self.root / "bad.db"
        with closing(sqlite3.connect(source)) as conn, conn:
            conn.execute("CREATE TABLE departments (id INTEGER)")
            conn.execute("CREATE TABLE transfer_files (name TEXT, content BLOB)")
            conn.execute("INSERT INTO transfer_files VALUES (?, ?)", ("../escape.json", b"{}"))
        with self.assertRaises(ValueError):
            db.import_db(source)
        self.assertFalse(Path(db.db_path()).exists())
