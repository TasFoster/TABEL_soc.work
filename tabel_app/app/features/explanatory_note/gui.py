"""Окно формирования пояснительной записки."""

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from xlrd import XLRDError

from ...core import checklist_gui, documents, feedback, ui_state
from . import FEATURE_KEY, FEATURE_TITLE, service


class NoteWindow(tk.Toplevel):
    def __init__(self, master=None):
        super().__init__(master)
        self.title(FEATURE_TITLE)
        self.geometry("820x640")
        self.minsize(680, 540)
        self.records = []
        self.record = None
        self.source = tk.StringVar(value="Отчёт ИППСУ не выбран")
        self.query = tk.StringVar()
        self.reason = tk.StringVar()
        self.end = tk.StringVar()
        self.dative = tk.StringVar()

        source_bar = ttk.Frame(self, padding=(10, 8))
        source_bar.pack(fill="x")
        ttk.Button(source_bar, text="Открыть отчёт ИППСУ…", command=self.open_report).pack(side="left")
        ttk.Label(source_bar, textvariable=self.source).pack(side="left", padx=8, fill="x", expand=True)

        lookup = ttk.Frame(self, padding=(10, 0, 10, 6))
        lookup.pack(fill="x")
        ttk.Label(lookup, text="Поиск по ФИО или номеру ИППСУ").pack(side="left")
        ttk.Entry(lookup, textvariable=self.query).pack(side="left", fill="x", expand=True, padx=(8, 0))

        results = ttk.Frame(self, padding=(10, 0))
        results.pack(fill="x")
        columns = ("fio", "number", "issued", "end")
        self.tree = ttk.Treeview(results, columns=columns, show="headings", height=6, selectmode="browse")
        for key, caption, width in zip(columns, ("ФИО", "№ ИППСУ", "Дата выдачи", "Окончание"), (250, 90, 105, 105)):
            self.tree.heading(key, text=caption)
            self.tree.column(key, width=width, stretch=key == "fio")
        scroll = ttk.Scrollbar(results, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="x", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select_record)

        form = ttk.Frame(self, padding=(10, 8))
        form.pack(fill="x")
        ttk.Label(form, text="Причина").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(form, values=tuple(service.REASONS), state="readonly", textvariable=self.reason).grid(
            row=0, column=1, sticky="ew", padx=(8, 0))
        ttk.Label(form, text="Дата окончания (ДД.ММ.ГГГГ)").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.end).grid(row=1, column=1, sticky="ew", padx=(8, 0))
        ttk.Label(form, text="ФИО в дательном падеже").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.dative).grid(row=2, column=1, sticky="ew", padx=(8, 0))
        form.columnconfigure(1, weight=1)

        footer = ttk.Frame(self, padding=(10, 8))
        footer.pack(side="bottom", fill="x")
        feedback.add_button(footer, self, FEATURE_TITLE, side="left")
        checklist_gui.add_button(footer, self, FEATURE_KEY, FEATURE_TITLE, side="left", padx=6)
        self.save_button = ttk.Button(footer, text="Сохранить ODT…", command=self.save)
        self.save_button.pack(side="right")

        preview = ttk.LabelFrame(self, text="Предпросмотр", padding=6)
        preview.pack(fill="both", expand=True, padx=10)
        self.preview = ScrolledText(preview, wrap="word", height=5, state="disabled", padx=6, pady=6)
        self.preview.pack(fill="both", expand=True)
        self.query.trace_add("write", self.refresh_rows)
        self.reason.trace_add("write", self.refresh_preview)
        self.end.trace_add("write", self.refresh_preview)
        self.dative.trace_add("write", self.refresh_preview)
        self.refresh_preview()

    def open_report(self):
        selected = filedialog.askopenfilename(
            parent=self, title="Отчёт по формированию реестра ИППСУ",
            initialdir=ui_state.last_dir("open") or None, filetypes=[("Excel 97–2003", "*.xls")],
        )
        if not selected:
            return
        try:
            records = service.load_report(selected)
        except (ValueError, OSError, XLRDError) as exc:
            messagebox.showerror("Ошибка чтения отчёта", str(exc), parent=self)
            return
        self.records = records
        self.record = None
        self.end.set("")
        self.query.set("")
        self.source.set(f"{Path(selected).name} · записей: {len(records)}")
        ui_state.set_last_dir(selected, "open")

    def refresh_rows(self, *_):
        self.tree.delete(*self.tree.get_children())
        query = self.query.get().strip().casefold()
        for index, record in enumerate(self.records):
            if query in record.fio.casefold() or query in record.ipsu_num.casefold():
                self.tree.insert("", "end", iid=str(index),
                                 values=(record.fio, record.ipsu_num, record.issue_date, service.default_end(record)))
        self.record = None
        self.end.set("")

    def select_record(self, _event):
        selected = self.tree.selection()
        self.record = self.records[int(selected[0])] if selected else None
        self.dative.set(service.inflect_name(self.record.fio, case="dative") if self.record else "")
        self.end.set(service.default_end(self.record) if self.record else "")

    def refresh_preview(self, *_):
        ready = False
        if self.record is None:
            preview = "Откройте отчёт и выберите получателя."
        else:
            try:
                body = service.compose(self.record, self.reason.get(), self.end.get(), dative_name=self.dative.get())
            except ValueError as exc:
                preview = str(exc)
            else:
                ready = True
                preview = "\n".join((*service.RECIPIENT, "", service.TITLE, "", body, "",
                                     f"Директор\t{service.DIRECTOR}"))
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", preview)
        self.preview.configure(state="disabled")
        self.save_button.configure(state="normal" if ready else "disabled")

    def save(self):
        if self.record is None:
            return
        try:
            body = service.compose(self.record, self.reason.get(), self.end.get(), dative_name=self.dative.get())
            target = filedialog.asksaveasfilename(
                parent=self, initialdir=ui_state.last_dir("save") or None,
                initialfile=service.default_filename(self.record), defaultextension=".odt",
                filetypes=[("Документ OpenDocument", "*.odt")],
            )
            if target:
                service.save_note(target, body)
                documents.save_file(FEATURE_KEY, target, {"date": self.end.get(), "reason": self.reason.get()})
                ui_state.set_last_dir(target, "save")
                messagebox.showinfo(FEATURE_TITLE, f"Записка сохранена.\n{target}", parent=self)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Ошибка сохранения", str(exc), parent=self)


def open_explanatory_note(master):
    return NoteWindow(master)
