"""Окно правки документа и управления шаблонами."""

import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from app.core import checklist_gui, feedback

from . import FEATURE_KEY, FEATURE_TITLE
from . import service

FILE_TYPES = (
    ("Поддерживаемые файлы", "*.docx *.odt *.xlsx *.ods *.csv"),
    ("Текстовые документы", "*.docx *.odt"),
    ("Электронные таблицы", "*.xlsx *.ods *.csv"),
    ("Все файлы", "*"),
)
HELP = """1. Откройте текстовый документ или электронную таблицу.
2. Выберите абзац, фрагмент или ячейку в списке. При необходимости воспользуйтесь поиском.
   Чтобы заполнить пустую ячейку, нажмите «Указать ячейку…» и введите её адрес.
3. Измените значение в поле «Новое значение». Переход к другой строке запоминает правку. «Вернуть исходное» отменяет правку выбранной строки.
4. Нажмите «Предпросмотр», чтобы проверить исходные и новые значения.
5. Выберите «Сохранить копию…» и укажите имя нового файла.

Чтобы повторять правки, сохраните их под именем через «Сохранить шаблон…». На похожем файле выберите шаблон и нажмите «Загрузить шаблон». Можно скорректировать правки, добавить новые и снова сохранить шаблон. Введите другое имя для отдельного шаблона или подтвердите обновление существующего.

После сохранения откройте копию в Word, Excel или LibreOffice и проверьте результат.
"""


class SmartEditWindow(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title(FEATURE_TITLE)
        self.geometry("920x670")
        self.minsize(690, 500)
        self.path = None
        self.original = {}
        self.edits = {}
        self.loaded_values = {}
        self.active_key = None
        self.saved_edits = []
        self.visible_keys = []

        self.source = tk.StringVar(self, "Выберите исходный файл.")
        self.template_name = tk.StringVar(self)
        self.query = tk.StringVar(self)
        self.status = tk.StringVar(self, "Откройте файл, чтобы начать редактирование.")
        self.field_name = tk.StringVar(self, "Выберите строку слева.")

        toolbar = ttk.Frame(self, padding=(8, 8, 8, 0))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="Открыть файл…", command=self.open_source).pack(side="left")
        ttk.Button(toolbar, text="Помощь", command=self.show_help).pack(side="right")
        feedback.add_button(toolbar, self, FEATURE_TITLE, side="right", padx=6)
        checklist_gui.add_button(toolbar, self, FEATURE_KEY, FEATURE_TITLE, side="right", padx=6)
        ttk.Label(self, textvariable=self.source, padding=(8, 5)).pack(fill="x")

        templates = ttk.Frame(self, padding=(8, 0, 8, 8))
        templates.pack(fill="x")
        ttk.Label(templates, text="Шаблон").pack(side="left")
        self.templates = ttk.Combobox(templates, textvariable=self.template_name, state="readonly")
        self.templates.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(templates, text="Загрузить шаблон", command=self.load_template).pack(side="left")
        ttk.Button(templates, text="Сохранить шаблон…", command=self.save_template).pack(side="left", padx=(6, 0))

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="Сохранить копию…", command=self.save_copy).pack(side="right")
        ttk.Button(bottom, text="Предпросмотр", command=self.preview).pack(side="right", padx=6)
        ttk.Label(bottom, textvariable=self.status, wraplength=345).pack(side="left", fill="x")

        workspace = ttk.Panedwindow(self, orient="horizontal")
        workspace.pack(fill="both", expand=True, padx=8)
        navigation = ttk.Frame(workspace, padding=(0, 0, 6, 0))
        workspace.add(navigation, weight=1)
        search = ttk.Frame(navigation)
        search.pack(fill="x", pady=(0, 5))
        ttk.Label(search, text="Поиск").pack(side="left", padx=(0, 6))
        self.cell_button = ttk.Button(search, text="Указать ячейку…", command=self.add_cell, state="disabled")
        self.cell_button.pack(side="right", padx=(6, 0))
        ttk.Entry(search, textvariable=self.query, width=8).pack(side="left", fill="x", expand=True)

        table = ttk.Frame(navigation)
        table.pack(fill="both", expand=True)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=("position", "value"), show="headings", selectmode="browse")
        self.tree.heading("position", text="Место в файле")
        self.tree.heading("value", text="Значение")
        self.tree.column("position", width=120, minwidth=70)
        self.tree.column("value", width=190, minwidth=100)
        self.tree.grid(sticky="nsew")
        vertical = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tree.bind("<<TreeviewSelect>>", self.select_field)

        editor = ttk.Frame(workspace, padding=(6, 0, 0, 0))
        workspace.add(editor, weight=2)
        header = ttk.Frame(editor)
        header.pack(fill="x")
        ttk.Label(header, textvariable=self.field_name, wraplength=260).pack(side="left")
        ttk.Button(header, text="Вернуть исходное", command=self.reset_field).pack(side="right")
        ttk.Label(editor, text="Исходное значение").pack(anchor="w", pady=(5, 1))
        self.before = ScrolledText(editor, wrap="word", width=32, height=4, state="disabled")
        self.before.pack(fill="both", expand=True)
        ttk.Label(editor, text="Новое значение").pack(anchor="w", pady=(6, 1))
        self.after_text = ScrolledText(editor, wrap="word", width=32, height=6, undo=True, state="disabled")
        self.after_text.pack(fill="both", expand=True)
        self.query.trace_add("write", lambda *_: self.refresh_fields())

        self.refresh_templates()
        self.protocol("WM_DELETE_WINDOW", self.close)

    def show_help(self):
        self.show_text("Помощь — " + FEATURE_TITLE, HELP)

    def show_text(self, title, content):
        window = tk.Toplevel(self)
        window.title(title)
        window.geometry("730x500")
        window.transient(self)
        text = ScrolledText(window, wrap="word", padx=8, pady=8)
        text.pack(fill="both", expand=True)
        text.insert("1.0", content)
        text.configure(state="disabled")
        ttk.Button(window, text="Закрыть", command=window.destroy).pack(pady=8)

    def show_error(self, action, error):
        messagebox.showerror(action, str(error), parent=self)

    def refresh_templates(self):
        try:
            self.templates.configure(values=service.list_templates())
        except (OSError, ValueError) as error:
            self.show_error("Список шаблонов", error)

    def open_source(self):
        source = filedialog.askopenfilename(parent=self, filetypes=FILE_TYPES)
        if not source:
            return
        path = Path(source)
        try:
            values = service.inspect_file(path)
        except (OSError, ValueError) as error:
            self.show_error("Открытие файла", error)
            return
        if not self.confirm_discard():
            return
        self.path = path
        self.source.set(path.name)
        self.original = values
        self.cell_button.state(["!disabled"] if path.suffix.lower() in {".xlsx", ".ods", ".csv"} else ["disabled"])
        self.edits.clear()
        self.loaded_values.clear()
        self.saved_edits.clear()
        self.show_field(None)
        self.query.set("")
        self.status.set(f"Доступно для редактирования: {len(values)}.")

    def add_cell(self):
        csv_file = self.path.suffix.lower() == ".csv"
        example = "A1" if csv_file else "Лист1!A1"
        address = simpledialog.askstring(
            "Указать ячейку", f"Введите адрес ячейки, например {example}.", parent=self,
        )
        if address is None:
            return
        sheet, separator, cell = address.strip().rpartition("!")
        if (not re.fullmatch(r"[A-Z]+[1-9][0-9]*", cell.upper())
                or (csv_file and separator) or (not csv_file and not sheet)):
            self.show_error("Указать ячейку", f"Используйте формат {example}.")
            return
        key = sheet + separator + cell.upper()
        self.remember_field()
        self.original.setdefault(key, "")
        self.show_field(key)
        self.query.set("")
        self.after_text.focus_set()

    def display_value(self, key):
        if key in self.edits:
            return self.loaded_values.get(key, self.edits[key]["after"])
        return self.original[key]

    def table_values(self, key):
        value = self.display_value(key).replace("\n", " ↵ ")
        marked_key = f"✎ {key}" if key in self.edits else key
        return marked_key, value if len(value) <= 160 else value[:159] + "…"

    def refresh_fields(self):
        self.remember_field()
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        query = self.query.get().strip().casefold()
        self.visible_keys = [
            key for key, original in self.original.items()
            if not query or any(query in value.casefold() for value in (key, original, self.display_value(key)))
        ]
        for index, key in enumerate(self.visible_keys):
            self.tree.insert("", "end", iid=str(index), values=self.table_values(key))
        if self.active_key in self.visible_keys:
            index = str(self.visible_keys.index(self.active_key))
            self.tree.selection_set(index)
            self.tree.see(index)
        elif self.visible_keys:
            self.tree.selection_set("0")
            self.show_field(self.visible_keys[0])
        else:
            self.show_field(None)

    def select_field(self, _event):
        selection = self.tree.selection()
        if selection:
            key = self.visible_keys[int(selection[0])]
            if key != self.active_key:
                self.remember_field()
                self.show_field(key)

    def show_field(self, key):
        self.active_key = key
        self.field_name.set(key or "Выберите строку слева.")
        self.before.configure(state="normal")
        self.before.delete("1.0", "end")
        self.after_text.configure(state="normal")
        self.after_text.delete("1.0", "end")
        if key is not None:
            self.before.insert("1.0", self.original[key])
            self.after_text.insert("1.0", self.display_value(key))
        else:
            self.after_text.configure(state="disabled")
        self.after_text.edit_reset()
        self.before.configure(state="disabled")

    def remember_field(self):
        key = self.active_key
        if key is None:
            return
        value = self.after_text.get("1.0", "end-1c")
        if value == self.display_value(key):
            return
        self.loaded_values.pop(key, None)
        if value == self.original[key]:
            self.edits.pop(key, None)
        else:
            self.edits[key] = {"key": key, "before": self.original[key], "after": value}
        if key in self.visible_keys:
            self.tree.item(str(self.visible_keys.index(key)), values=self.table_values(key))
        self.status.set(f"Изменено строк: {len(self.edits)}.")

    def reset_field(self):
        key = self.active_key
        if key is None:
            return
        self.edits.pop(key, None)
        self.loaded_values.pop(key, None)
        self.show_field(key)
        if key in self.visible_keys:
            self.tree.item(str(self.visible_keys.index(key)), values=self.table_values(key))
        self.status.set(f"Изменено строк: {len(self.edits)}.")

    def current_edits(self):
        self.remember_field()
        return self.sorted_edits()

    def confirm_discard(self):
        edits = self.current_edits()
        return not edits or edits == self.saved_edits or messagebox.askyesno(
            FEATURE_TITLE, "Заменить несохранённые правки?", parent=self,
        )

    def close(self):
        if self.confirm_discard():
            self.destroy()

    def require_source(self):
        if self.path is None:
            messagebox.showinfo(FEATURE_TITLE, "Сначала откройте исходный файл.", parent=self)
            return False
        return True

    def require_edits(self):
        if not self.require_source():
            return []
        edits = self.current_edits()
        if not edits:
            messagebox.showinfo(FEATURE_TITLE, "Сначала внесите правки или загрузите шаблон.", parent=self)
        return edits

    def load_template(self):
        if not self.require_source():
            return
        name = self.template_name.get()
        if not name:
            messagebox.showinfo(FEATURE_TITLE, "Выберите сохранённый шаблон из списка.", parent=self)
            return
        try:
            edits = service.load_template(name, self.path)
            values = service.preview_edits(self.path, edits)
        except (OSError, ValueError) as error:
            self.show_error("Загрузка шаблона", error)
            return
        if not self.confirm_discard():
            return
        self.edits = {edit["key"]: edit for edit in edits}
        for key in self.edits:
            self.original.setdefault(key, "")
        self.loaded_values = {key: values[key] for key in self.edits}
        self.saved_edits = self.sorted_edits()
        self.show_field(self.active_key)
        self.refresh_fields()
        self.status.set(f"Загружен шаблон «{name}». Изменено строк: {len(self.edits)}.")

    def sorted_edits(self):
        return [self.edits[key] for key in self.original if key in self.edits]

    def save_template(self):
        edits = self.require_edits()
        if not edits:
            return
        name = simpledialog.askstring("Сохранение шаблона", "Имя шаблона", initialvalue=self.template_name.get(), parent=self)
        if name is None:
            return
        name = name.strip()
        try:
            try:
                service.save_template(name, self.path, edits)
            except FileExistsError:
                if not messagebox.askyesno("Сохранение шаблона", f"Обновить шаблон «{name}»?", parent=self):
                    return
                service.save_template(name, self.path, edits, overwrite=True)
        except (OSError, ValueError) as error:
            self.show_error("Сохранение шаблона", error)
            return
        self.saved_edits = edits
        self.refresh_templates()
        self.template_name.set(name)
        self.status.set(f"Сохранён шаблон «{name}».")

    def preview(self):
        edits = self.require_edits()
        if not edits:
            return
        try:
            values = service.preview_edits(self.path, edits)
        except (OSError, ValueError) as error:
            self.show_error("Предпросмотр", error)
            return
        blocks = []
        for edit in edits:
            key = edit["key"]
            blocks.append(f"{key}\nИсходное значение\n{self.original[key]}\nНовое значение\n{values[key]}")
        self.show_text("Предпросмотр изменений", "\n\n".join(blocks))

    def save_copy(self):
        edits = self.require_edits()
        if not edits:
            return
        suffix = self.path.suffix
        target = filedialog.asksaveasfilename(
            parent=self, initialdir=self.path.parent, initialfile=f"{self.path.stem} — правки{suffix}",
            defaultextension=suffix, filetypes=[(suffix.upper().lstrip("."), "*" + suffix)],
        )
        if not target:
            return
        try:
            service.apply_edits(self.path, Path(target), edits)
        except (OSError, ValueError) as error:
            self.show_error("Сохранение копии", error)
            return
        self.saved_edits = edits
        self.status.set(f"Сохранён файл «{Path(target).name}».")


def open_smart_edit(master):
    return SmartEditWindow(master)
