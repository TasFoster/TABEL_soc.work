"""Проверка доступности кнопок на минимальном размере окна Tk."""
import gc
import sys
import tempfile
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import db, feedback, storage
from app.features.file_completion import act_gui
from app.features.file_completion.gui import open_file_completion
from app.features.registry import get_features
from app.features.smart_edit import gui as smart_gui
from app.reference_gui import open_reference


def buttons(widget):
    if isinstance(widget, ttk.Notebook):
        yield from buttons(widget.nametowidget(widget.select()))
        return
    for child in widget.winfo_children():
        if isinstance(child, (tk.Toplevel, tk.Canvas)):
            continue
        if isinstance(child, (ttk.Button, tk.Button)):
            yield child
        yield from buttons(child)


class WindowLayoutTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(folder)
        self.addCleanup(gc.collect)
        self.addCleanup(self.root.destroy)
        self.enterContext(patch.object(storage, "app_base_dir", return_value=folder))
        self.enterContext(patch.object(db, "_ENSURED", False))

    def assert_buttons_fit(self, window):
        self.root.update()
        if all(window.resizable()):
            width, height = window.wm_minsize()
            window.geometry(f"{width}x{height}")
            self.root.update()
        action_buttons = list(buttons(window))
        self.assertTrue(action_buttons, window.title())
        for button in action_buttons:
            with self.subTest(window=window.title(), button=button.cget("text")):
                self.assertTrue(button.winfo_ismapped(), "Кнопка не отображается")
                width, height = button.winfo_width(), button.winfo_height()
                self.assertGreaterEqual(width, button.winfo_reqwidth())
                self.assertGreaterEqual(height, button.winfo_reqheight())
                parent = button.master
                while parent is not None:
                    x = button.winfo_rootx() - parent.winfo_rootx()
                    y = button.winfo_rooty() - parent.winfo_rooty()
                    self.assertGreaterEqual(x, 0)
                    self.assertGreaterEqual(y, 0)
                    self.assertLessEqual(x + width, parent.winfo_width())
                    self.assertLessEqual(y + height, parent.winfo_height())
                    if parent is window:
                        break
                    parent = parent.master

    def test_main_windows(self):
        for key, open_window in [*((feature.key, feature.open) for feature in get_features()),
                                 ("reference", open_reference)]:
            with self.subTest(section=key):
                window = open_window(self.root)
                try:
                    self.assert_buttons_fit(window)
                    if key == "protokol":
                        notebook = next(child for child in window.winfo_children()
                                        if isinstance(child, ttk.Notebook))
                        for tab in notebook.tabs()[1:]:
                            notebook.select(tab)
                            self.assert_buttons_fit(window)
                finally:
                    window.destroy()

    def test_restored_department_is_visible_and_can_activate_workers(self):
        open_window = next(feature.open for feature in get_features() if feature.key == "prilozhenie")
        window = open_window(self.root)
        try:
            captions = list(window.dept_combo["values"])
            self.assertIn("ОСОД № 2", captions)
            window.dept_combo.current(captions.index("ОСОД № 2"))
            window._recompute()
            self.assertTrue(window.tree.get_children())
            worker = window.visible_workers[0]
            window.tree.selection_set(str(worker.employee_id))
            self.assertEqual(window._selected_worker(), worker)
        finally:
            window.destroy()

    def test_subdialogs(self):
        for open_window, action in ((open_file_completion, "Правила"),
                                    (open_file_completion, "Редактор актов…"),
                                    (open_reference, "Экспорт / импорт данных…")):
            with self.subTest(action=action):
                window = open_window(self.root)
                try:
                    button = next(button for button in buttons(window) if button.cget("text") == action)
                    button.invoke()
                    dialog, = (child for child in window.winfo_children() if isinstance(child, tk.Toplevel))
                    self.assert_buttons_fit(dialog)
                finally:
                    window.destroy()
        dialog = feedback.open_feedback_dialog(self.root, "Проверка")
        self.assert_buttons_fit(dialog)

    def test_smart_edit_reuses_and_extends_template_and_saves_copy(self):
        source = self.folder / "исходный.csv"
        another = self.folder / "другой.csv"
        target = self.folder / "копия.csv"
        source.write_text("Сумма;Город\n5;Москва\n", encoding="utf-8")
        another.write_text("Сумма;Город\n5;Воронеж\n", encoding="utf-8")
        window = smart_gui.open_smart_edit(self.root)

        def activate(label):
            button = next(button for button in buttons(window) if button.cget("text") == label)
            button.invoke()
            self.root.update()

        def edit(row, column, value):
            window.editor.activate((row, column))
            window.editor.formula.delete(0, "end")
            window.editor.formula.insert(0, value)

        with (patch.object(smart_gui.filedialog, "askopenfilename", side_effect=[str(source), str(another)]),
              patch.object(smart_gui.filedialog, "asksaveasfilename", return_value=str(target)),
              patch.object(smart_gui.simpledialog, "askstring", side_effect=["Сумма", "Сумма"]),
              patch.object(smart_gui.messagebox, "askyesno", return_value=True) as confirm,
              patch.object(smart_gui.messagebox, "showerror") as error):
            activate("Открыть файл…")
            self.assert_buttons_fit(window)
            edit(1, 0, "12")
            activate("Сохранить шаблон…")

            activate("Открыть файл…")
            activate("Применить шаблон")
            window.editor.activate((1, 0))
            self.assertEqual(window.editor.formula.get(), "12")
            edit(1, 2, "Да")
            activate("Сохранить шаблон…")
            activate("Сохранить копию…")
            confirm.assert_called_once()
            error.assert_not_called()
        self.assertEqual(smart_gui.service.inspect_file(another)["A2"], "5")
        data = smart_gui.service.inspect_file(target)
        self.assertEqual([data[key] for key in ("A2", "B2", "C2")], ["12", "Воронеж", "Да"])
        actions = smart_gui.service.load_template("Сумма")
        self.assertEqual([(edit["row"], edit["col"]) for edit in actions], [(1, 0), (1, 2)])

    def test_smart_edit_preserves_changes_if_switch_is_cancelled_or_template_conflicts(self):
        source = self.folder / "исходный.csv"
        another = self.folder / "другой.csv"
        source.write_text("5;Москва\n", encoding="utf-8")
        another.write_text("5;Воронеж\n", encoding="utf-8")
        broken = self.folder / "повреждённый.xlsx"
        broken.write_bytes(b"incorrect ZIP data")
        smart_gui.service.save_template("Конфликт", source, [
            {"key": "B1", "before": "Казань", "after": "Тула"},
        ])
        window = smart_gui.open_smart_edit(self.root)
        self.addCleanup(window.destroy)
        with (patch.object(smart_gui.filedialog, "askopenfilename",
                           side_effect=[str(source), str(another), str(broken)]),
              patch.object(smart_gui.messagebox, "askyesno", side_effect=[False, True, True]) as confirm,
              patch.object(smart_gui.messagebox, "showerror") as error):
            window.open_source()
            self.root.update()
            editor = window.editor
            editor.formula.delete(0, "end")
            editor.formula.insert(0, "12")
            window.open_source()
            self.assertIs(window.editor, editor)
            self.assertEqual(window.path, source)

            window.template_name.set("Конфликт")
            window.apply_button.invoke()
            self.assertEqual(confirm.call_count, 2)
            error.assert_called_once()
            self.assertIs(window.editor, editor)
            self.assertEqual(window.editor.formula.get(), "12")
            self.assertEqual(window.actions[0]["value"], "12")

            window.open_source()
            self.assertEqual(error.call_count, 2)
            self.assertIs(window.editor, editor)
            self.assertEqual(window.path, source)

    def test_act_editor_uses_current_fields_on_each_batch(self):
        act_gui.open_editor(self.root)
        dialog, = self.root.winfo_children()
        button, = buttons(dialog)
        period, signing_date, worker, director = (
            child for child in dialog.winfo_children() if isinstance(child, ttk.Entry)
        )
        paths = ("исходный-ноябрь.rtf", "исходный-октябрь.docx")
        folder = Path("результаты")
        targets = (folder / "Получатель Первый акт.rtf", folder / "Получатель Второй акт.docx")
        finished = tk.BooleanVar(dialog)

        with (patch.object(act_gui.filedialog, "askopenfilenames", return_value=paths),
              patch.object(act_gui.filedialog, "askdirectory", return_value=str(folder)),
              patch.object(act_gui, "prepare", side_effect=targets * 2) as prepare,
              patch.object(act_gui.messagebox, "showinfo", side_effect=lambda *a, **k: finished.set(True)) as report):
            for expected in ((None, None, "", director.get()),
                             (date(2026, 12, 1), date(2026, 12, 30), "Работник Р.Р.", director.get())):
                if expected[0] is not None:
                    period.insert(0, "12.2026")
                    signing_date.insert(0, "30.12.2026")
                    worker.insert(0, "Работник Р.Р.")
                finished.set(False)
                button.invoke()
                timeout = dialog.after(3000, lambda: finished.set(False))
                dialog.wait_variable(finished)
                dialog.after_cancel(timeout)
                self.assertTrue(finished.get(), "Редактор не показал результаты")
                self.assertFalse(button.instate(["disabled"]))
                self.assertEqual([call.args for call in prepare.call_args_list[-2:]],
                                 [(Path(path), folder, *expected) for path in paths])
                self.assertIn(f"{paths[0]} → {targets[0].name}", report.call_args.args[1])
