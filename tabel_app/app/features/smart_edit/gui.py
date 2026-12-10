"""Окно правки документа и управления шаблонами."""

import tkinter as tk
from copy import deepcopy
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from app.core import checklist_gui, documents, feedback

from . import FEATURE_KEY, FEATURE_TITLE, service

FILE_TYPES = (
    ("Поддерживаемые файлы", "*.docx *.odt *.xls *.xlsx *.ods *.csv"),
    ("Текстовые документы", "*.docx *.odt"),
    ("Электронные таблицы", "*.xls *.xlsx *.ods *.csv"),
    ("Все файлы", "*"),
)
HELP = """1. Откройте документ DOCX или ODT либо таблицу XLS, XLSX, ODS или CSV.
2. Внесите правки в документе или сетке таблицы. Результат виден в рабочей области.
3. Нажмите «Сохранить копию…» и укажите имя отдельного файла.
4. Откройте копию в Word, Excel или LibreOffice и проверьте результат.

Для XLS нужен LibreOffice Calc или Microsoft Excel в Windows. Копия сохраняется в формате Excel 97–2003.

Чтобы повторить правки на другом файле того же формата, сохраните их через «Сохранить шаблон…». Откройте другой файл, выберите шаблон и нажмите «Применить шаблон». При несовпадении исходных данных появится сообщение о конфликте.

Применённый шаблон можно дополнить. Используйте его имя для обновления или введите другое имя для нового шаблона.
"""


class SmartEditWindow(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title(FEATURE_TITLE)
        self.geometry("1050x740")
        self.minsize(760, 520)
        self.path = None
        self.editor = None
        self.editor_frame = None
        self.actions = []
        self.saved_actions = []
        self.active_template = ""

        self.source = tk.StringVar(self, "Выберите исходный файл.")
        self.template_name = tk.StringVar(self)
        self.status = tk.StringVar(self, "Откройте файл, чтобы начать редактирование.")

        toolbar = ttk.Frame(self, padding=(8, 8, 8, 0))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="Открыть файл…", command=self.open_source).pack(side="left")
        ttk.Button(toolbar, text="Помощь", command=self.show_help).pack(side="right")
        feedback.add_button(toolbar, self, FEATURE_TITLE, side="right", padx=6)
        checklist_gui.add_button(toolbar, self, FEATURE_KEY, FEATURE_TITLE, side="right", padx=6)
        self.source_label = ttk.Label(self, textvariable=self.source, padding=(8, 5))
        self.source_label.pack(fill="x")
        self.source_label.bind("<Configure>", self.wrap_label)

        templates = ttk.Frame(self, padding=(8, 0, 8, 8))
        templates.pack(fill="x")
        ttk.Label(templates, text="Шаблон").pack(side="left")
        self.templates = ttk.Combobox(templates, textvariable=self.template_name, state="readonly", width=18)
        self.templates.pack(side="left", fill="x", expand=True, padx=6)
        self.apply_button = ttk.Button(templates, text="Применить шаблон", command=self.load_template)
        self.apply_button.pack(side="left")
        self.save_template_button = ttk.Button(templates, text="Сохранить шаблон…", command=self.save_template)
        self.save_template_button.pack(side="left", padx=(6, 0))

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(side="bottom", fill="x")
        self.copy_button = ttk.Button(bottom, text="Сохранить копию…", command=self.save_copy)
        self.copy_button.pack(side="right", padx=(8, 0))
        status = ttk.Label(bottom, textvariable=self.status)
        status.pack(side="left", fill="x", expand=True)
        status.bind("<Configure>", self.wrap_label)

        self.workspace = ttk.Frame(self, padding=(8, 0))
        self.workspace.pack(fill="both", expand=True)
        self.empty = ttk.Label(self.workspace, text="DOCX, ODT, XLS, XLSX, ODS, CSV")
        self.empty.place(relx=0.5, rely=0.5, anchor="center")

        self.template_name.trace_add("write", self.update_buttons)
        self.refresh_templates()
        self.update_buttons()
        self.protocol("WM_DELETE_WINDOW", self.close)

    @staticmethod
    def wrap_label(event):
        event.widget.configure(wraplength=max(1, event.width - 16))

    def show_help(self):
        window = tk.Toplevel(self)
        window.title("Помощь — " + FEATURE_TITLE)
        window.geometry("730x450")
        window.transient(self)
        text = ScrolledText(window, wrap="word", padx=8, pady=8)
        text.pack(fill="both", expand=True)
        text.insert("1.0", HELP)
        text.configure(state="disabled")
        ttk.Button(window, text="Закрыть", command=window.destroy).pack(pady=8)

    def show_error(self, action, error):
        messagebox.showerror(action, str(error), parent=self)

    def refresh_templates(self):
        try:
            self.templates.configure(values=service.list_templates())
        except (OSError, ValueError) as error:
            self.show_error("Список шаблонов", error)

    def update_buttons(self, *_):
        has_source = self.path is not None
        can_apply = has_source and bool(self.template_name.get())
        self.apply_button.configure(state="normal" if can_apply else "disabled")
        self.save_template_button.configure(state="normal" if has_source else "disabled")
        self.copy_button.configure(state="normal" if has_source else "disabled")

    def on_change(self):
        note = " Есть несохранённые изменения." if self.actions != self.saved_actions else ""
        self.status.set(f"Записано правок: {len(self.actions)}.{note}")

    def replace_editor(self, path, actions, *, template=""):
        # Оставляем прежний редактор доступным, если новый файл или шаблон не прочитан.
        if path.suffix.lower() in {".docx", ".odt"}:
            from . import page_editor as module
        else:
            from . import grid_editor as module
        frame = ttk.Frame(self.workspace)

        def on_change():
            if self.editor_frame is frame:
                self.on_change()

        try:
            with service._document_errors():
                editor = module.Editor(frame, path, actions, on_change)
            editor.pack(fill="both", expand=True)
        except Exception:
            frame.destroy()
            raise
        previous = self.editor_frame
        self.editor, self.editor_frame = editor, frame
        self.path, self.actions = path, actions
        self.saved_actions = deepcopy(actions)
        self.active_template = template
        if previous is not None:
            previous.destroy()
        else:
            self.empty.destroy()
        frame.pack(fill="both", expand=True)
        self.source.set(str(path))
        self.update_buttons()

    def flush(self):
        if self.editor is None:
            return True
        try:
            return self.editor.flush() is not False
        except (OSError, ValueError) as error:
            self.show_error(FEATURE_TITLE, error)
            return False

    def confirm_discard(self):
        return self.flush() and (
            self.actions == self.saved_actions or messagebox.askyesno(
                FEATURE_TITLE, "Продолжить без сохранения текущих правок?", parent=self,
            )
        )

    def open_source(self):
        source = filedialog.askopenfilename(parent=self, filetypes=FILE_TYPES)
        if not source or not self.confirm_discard():
            return
        path = Path(source)
        try:
            if path.suffix.lower() not in {".docx", ".odt", ".xls", ".xlsx", ".ods", ".csv"}:
                raise ValueError("Поддерживаются DOCX, ODT, XLS, XLSX, ODS и CSV.")
            self.replace_editor(path, [])
        except (OSError, ValueError) as error:
            self.show_error("Открытие файла", error)
            return
        self.status.set("Файл открыт.")

    def close(self):
        if self.confirm_discard():
            self.destroy()

    def load_template(self):
        name = self.template_name.get()
        if self.path is None or not name or not self.confirm_discard():
            return
        try:
            actions = service.upgrade_actions(self.path, service.load_template(name, self.path))
            self.replace_editor(self.path, actions, template=name)
        except (OSError, ValueError) as error:
            self.show_error("Применение шаблона", error)
            return
        self.status.set(f"Применён шаблон «{name}». Записано правок: {len(actions)}.")

    def ready_to_save(self):
        if self.path is None or not self.flush():
            return False
        if self.actions:
            return True
        messagebox.showinfo(FEATURE_TITLE, "Внесите правки или примените шаблон.", parent=self)
        return False

    def save_template(self):
        if not self.ready_to_save():
            return
        name = simpledialog.askstring(
            "Сохранение шаблона", "Имя шаблона", initialvalue=self.active_template, parent=self,
        )
        if name is None:
            return
        name = name.strip()
        try:
            try:
                service.save_template(name, self.path, self.actions)
            except FileExistsError:
                if not messagebox.askyesno("Сохранение шаблона", f"Обновить шаблон «{name}»?", parent=self):
                    return
                service.save_template(name, self.path, self.actions, overwrite=True)
        except (OSError, ValueError) as error:
            self.show_error("Сохранение шаблона", error)
            return
        self.saved_actions = deepcopy(self.actions)
        self.active_template = name
        self.refresh_templates()
        self.template_name.set(name)
        self.status.set(f"Сохранён шаблон «{name}».")

    def save_copy(self):
        if not self.ready_to_save():
            return
        suffix = self.path.suffix
        target = filedialog.asksaveasfilename(
            parent=self, initialdir=self.path.parent, initialfile=f"{self.path.stem} — правки{suffix}",
            defaultextension=suffix, filetypes=[(suffix.upper().lstrip("."), "*" + suffix)],
            confirmoverwrite=True,
        )
        if not target:
            return
        try:
            service.apply_edits(self.path, Path(target), self.actions)
        except (OSError, ValueError) as error:
            self.show_error("Сохранение копии", error)
            return
        self.saved_actions = deepcopy(self.actions)
        archived = documents.save_file(FEATURE_KEY, target, {"template": self.template_name.get()})
        suffix = "" if archived else " Копию в архив добавить не удалось."
        self.status.set(f"Сохранён файл «{Path(target).name}».{suffix}")


def open_smart_edit(master):
    return SmartEditWindow(master)
