"""Выбор отпускника и распределение получателей по сотрудникам."""

import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from xlrd import XLRDError

from ...core import checklist_gui, db, documents, feedback, ui_state
from . import FEATURE_KEY, FEATURE_TITLE, service


class LeaveMemoWindow(tk.Toplevel):
    def __init__(self, master=None):
        super().__init__(master)
        self.title(FEATURE_TITLE)
        self.geometry("940x660")
        self.minsize(760, 540)
        self.departments = db.departments_load()["departments"]
        self.employees = []
        self.clients = []
        self.assigned = {}
        self.replacement_forms = {}
        self.replacement_form = tk.StringVar()
        self.active_unit = -1
        self.active_worker = -1
        today = date.today().strftime("%d.%m.%Y")
        self.issued = tk.StringVar(value=today)
        self.start = tk.StringVar(value=today)
        self.days = tk.StringVar()
        self.number = tk.StringVar()
        self.query = tk.StringVar()
        self.all_clients = tk.BooleanVar(value=False)
        self.source = tk.StringVar(value="Реестр по оплате не выбран")
        self.status = tk.StringVar()

        form = ttk.Frame(self, padding=(10, 6))
        form.pack(fill="x")
        self.unit = ttk.Combobox(form, state="readonly", values=[service.department_label(d) for d in self.departments])
        self.vacationer = ttk.Combobox(form, state="readonly")
        self.unit.bind("<<ComboboxSelected>>", self.change_unit)
        self.vacationer.bind("<<ComboboxSelected>>", self.change_worker)
        for row, (label, widget) in enumerate((("Отделение", self.unit), ("Отпускник", self.vacationer))):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=3)
            widget.grid(row=row, column=1, sticky="ew", padx=(8, 0), pady=3)
        form.columnconfigure(1, weight=1)

        dates = ttk.Frame(self, padding=(10, 0))
        dates.pack(fill="x")
        for label, value, width in (
                ("Дата записки", self.issued, 11), ("Начало отпуска", self.start, 11),
                ("Дней", self.days, 5), ("№ записки", self.number, 10)):
            ttk.Label(dates, text=label).pack(side="left")
            ttk.Entry(dates, textvariable=value, width=width).pack(side="left", padx=(4, 12))

        report = ttk.Frame(self, padding=10)
        report.pack(fill="x")
        ttk.Button(report, text="Приём и снятие…", command=self.movement).pack(side="right")
        ttk.Button(report, text="Открыть реестр по оплате…", command=self.open_report).pack(side="left")
        ttk.Label(report, textvariable=self.source).pack(side="left", padx=8, fill="x", expand=True)

        filters = ttk.Frame(self, padding=(10, 0, 10, 6))
        filters.pack(fill="x")
        ttk.Label(filters, text="Поиск по ФИО").pack(side="left")
        ttk.Entry(filters, textvariable=self.query).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Checkbutton(filters, text="Все получатели реестра", variable=self.all_clients,
                        command=self.refresh).pack(side="right")

        footer = ttk.Frame(self, padding=10)
        footer.pack(side="bottom", fill="x")
        feedback.add_button(footer, self, FEATURE_TITLE, side="left")
        checklist_gui.add_button(footer, self, FEATURE_KEY, FEATURE_TITLE, side="left", padx=6)
        ttk.Button(footer, text="Сохранить ODT…", command=self.save).pack(side="right")
        actions = ttk.Frame(self, padding=(10, 8, 10, 0))
        actions.pack(side="bottom", fill="x")
        self.replacement = ttk.Combobox(actions, state="readonly", width=27)
        ttk.Label(actions, text="Замещающий").pack(side="left")
        self.replacement.pack(side="left", padx=6)
        self.replacement.bind("<<ComboboxSelected>>", self.show_replacement_form)
        ttk.Button(actions, text="Закрепить выделенных", command=self.assign).pack(side="left")
        ttk.Button(actions, text="Снять закрепление", command=self.unassign).pack(side="left", padx=6)
        case = ttk.Frame(self, padding=(10, 4, 10, 0))
        case.pack(side="bottom", fill="x")
        ttk.Label(case, text="ФИО замещающего в творительном падеже").pack(side="left")
        ttk.Entry(case, textvariable=self.replacement_form).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Label(self, textvariable=self.status, padding=(10, 4)).pack(side="bottom", fill="x")

        table = ttk.Frame(self, padding=(10, 0))
        table.pack(fill="both", expand=True)
        columns = ("fio", "details", "worker")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="extended", height=8)
        for key, title, width in zip(columns, ("Получатель", "Дата рождения и адрес", "Закреплён за"), (205, 285, 200)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=90)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill="both", expand=True)
        self.query.trace_add("write", self.refresh)
        if self.departments:
            self.unit.current(0)
            self.change_unit()
        self.refresh()

    def movement(self):
        from .movement_gui import MovementWindow
        if self.active_unit < 0:
            messagebox.showinfo(FEATURE_TITLE, "Выберите отделение.", parent=self)
            return
        MovementWindow(self)

    def allow_reset(self):
        return not self.assigned or messagebox.askyesno(
            FEATURE_TITLE, "Сбросить текущее распределение?", parent=self,
        )

    def change_unit(self, _event=None):
        if not self.allow_reset():
            self.unit.current(self.active_unit)
            return
        self.active_unit = self.unit.current()
        self.assigned.clear()
        self.employees = list(dict.fromkeys(
            e["fio"].strip() for e in self.departments[self.active_unit]["employees"] if e["fio"].strip()
        ))
        self.vacationer.configure(values=self.employees)
        self.vacationer.set("")
        self.active_worker = -1
        self.change_worker()

    def change_worker(self, _event=None):
        if not self.allow_reset():
            self.vacationer.current(self.active_worker)
            return
        self.assigned.clear()
        self.replacement_forms.clear()
        self.active_worker = self.vacationer.current()
        self.replacement.configure(values=[name for name in self.employees if name != self.vacationer.get()])
        self.replacement.set("")
        self.show_replacement_form()
        self.refresh()

    def open_report(self):
        path = filedialog.askopenfilename(
            parent=self, title="Реестр по оплате за оказанные социальные услуги",
            initialdir=ui_state.last_dir("open") or None, filetypes=[("Excel 97–2003", "*.xls")],
        )
        if not path or not self.allow_reset():
            return
        try:
            clients = service.load_registry(path)
        except (ValueError, OSError, XLRDError) as exc:
            messagebox.showerror("Ошибка чтения реестра", str(exc), parent=self)
            return
        self.clients = clients
        self.assigned.clear()
        self.source.set(Path(path).name)
        ui_state.set_last_dir(path, "open")
        self.refresh()

    def relevant(self):
        worker = self.vacationer.get()
        return {i for i, (_, workers) in enumerate(self.clients) if worker and any(
            service.worker_matches(name, worker) for name in workers
        )}

    def refresh(self, *_):
        self.tree.delete(*self.tree.get_children())
        scope = self.relevant()
        query = self.query.get().strip().casefold()
        for i, (client, _) in enumerate(self.clients):
            if not (self.all_clients.get() or i in scope or i in self.assigned):
                continue
            if query not in client.fio.casefold():
                continue
            details = " · ".join(filter(None, (client.birth, client.address)))
            self.tree.insert("", "end", iid=str(i), values=(client.fio, details, self.assigned.get(i, "")))
        if self.clients and self.vacationer.get() and not scope and not self.all_clients.get():
            self.status.set("Получатели не найдены по ФИО отпускника. Включите «Все получатели реестра» для выбора.")
        else:
            self.status.set(f"Получателей по отпускнику: {len(scope)}. Закреплено: {len(self.assigned)}.")

    def show_replacement_form(self, _event=None):
        worker = self.replacement.get()
        self.replacement_form.set(self.replacement_forms.get(worker) or service.inflect_name(worker))

    def assign(self):
        replacement = self.replacement.get()
        if not self.vacationer.get() or not replacement or not self.tree.selection():
            messagebox.showinfo(FEATURE_TITLE, "Выберите отпускника, замещающего и строки получателей.", parent=self)
            return
        self.replacement_forms[replacement] = self.replacement_form.get().strip()
        for item in self.tree.selection():
            self.assigned[int(item)] = replacement
        self.refresh()

    def unassign(self):
        for item in self.tree.selection():
            self.assigned.pop(int(item), None)
        self.refresh()

    def save(self):
        try:
            if self.active_unit < 0:
                raise ValueError("Выберите отделение.")
            assignments = [(self.clients[i][0], self.assigned[i]) for i in sorted(self.assigned)]
            forms = self.replacement_forms.copy()
            if self.replacement.get() and self.replacement_form.get().strip():
                forms[self.replacement.get()] = self.replacement_form.get().strip()
            paragraphs = service.compose(self.departments[self.active_unit], self.vacationer.get(), assignments,
                                         self.start.get(), self.days.get(), self.issued.get(), self.number.get(),
                                         instrumental=forms)
            remaining = len(self.relevant() - self.assigned.keys())
            if remaining and not messagebox.askyesno(
                FEATURE_TITLE, f"У отпускника осталось получателей без замещения: {remaining}. Сохранить записку?",
                parent=self,
            ):
                return
            target = filedialog.asksaveasfilename(
                parent=self, initialdir=ui_state.last_dir("save") or None, defaultextension=".odt",
                initialfile=service.default_filename(self.vacationer.get()), filetypes=[("Документ OpenDocument", "*.odt")],
            )
            if target:
                service.save(target, paragraphs)
                documents.save_file(FEATURE_KEY, target, {"date": self.issued.get(), "number": self.number.get()})
                ui_state.set_last_dir(target, "save")
                messagebox.showinfo(FEATURE_TITLE, f"Записка сохранена.\n{target}", parent=self)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Сохранение записки", str(exc), parent=self)


def open_leave_memo(master):
    return LeaveMemoWindow(master)
