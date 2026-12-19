"""Форма сверки двух получателей перед сохранением записки."""
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from ...core import documents
from ..reestr.parser import parse_ipsu
from . import FEATURE_KEY, movement, service


class MovementWindow(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.transient(parent)
        dept = parent.departments[parent.active_unit]
        label = service.department_label(dept)
        self.title("Приём и снятие — " + label)
        match = re.search(r"№\s*(\d+)", label)
        self.unit = match[1] if match else str(dept.get("id", ""))
        self.manager = dept.get("responsible_fio")
        self.records = []
        self.loaded = False
        self.columns = [[tk.StringVar(self) for _ in range(10)] for _ in range(2)]
        for col in (1, 2):
            self.columnconfigure(col, weight=1)
        ttk.Button(self, text="Принять · проект ИППСУ…", command=self.load_project).grid(row=0,column=1,pady=8)
        ttk.Button(self, text="Снять · отчёт ИППСУ…", command=self.load_report).grid(row=0,column=2,pady=8)
        self.choice = ttk.Combobox(self, state="readonly")
        self.choice.grid(row=1,column=2,sticky="ew",padx=6)
        self.choice.bind("<<ComboboxSelected>>", self.select)
        for row, title in enumerate(("ФИО", "Дата рождения", "Адрес", "Дата выдачи ИППСУ", "№ ИППСУ",
                                     "Оплата и № договора", "Сектор", "Соцработник", "Ставка", "Дата ДД.ММ.ГГГГ")):
            ttk.Label(self,text=title).grid(row=row+2,column=0,sticky="w",padx=6)
            for col, fields in enumerate(self.columns, 1):
                options = {6: ["городской сектор", "частный сектор"], 7: parent.employees}
                widget = (ttk.Combobox(self, textvariable=fields[row], values=options[row], width=28)
                          if row in options else ttk.Entry(self, textvariable=fields[row], width=28))
                widget.grid(row=row+2,column=col,padx=6,pady=3,sticky="ew")
        ttk.Label(self,text="Причина снятия").grid(row=12,column=0,sticky="w",padx=6)
        self.reason = ttk.Combobox(self, state="readonly", values=movement.REASONS)
        self.reason.grid(row=12,column=2,padx=6,sticky="ew")
        ttk.Button(self,text="Формировать DOCX…",command=self.save).grid(row=13,column=0,columnspan=3,pady=10)
        self.minsize(660,460)

    def fill(self, index, values):
        for field in self.columns[index]:
            field.set("")
        for field, value in zip(self.columns[index], values):
            field.set(value)

    def load_project(self):
        path = filedialog.askopenfilename(parent=self,filetypes=[("Проект ИППСУ","*.odt *.rtf")])
        if path:
            try:
                self.fill(0, movement.project(path))
                self.loaded = True
            except Exception as exc:
                self.loaded = False
                messagebox.showerror("Проект ИППСУ",str(exc),parent=self)

    def load_report(self):
        path = filedialog.askopenfilename(parent=self,filetypes=[("Отчёт ИППСУ","*.xls")])
        if path:
            self.records = []
            self.choice.set("")
            self.choice.configure(values=[])
            self.fill(1, [])
            try:
                self.records = parse_ipsu(path,require_headers=True)
                if not self.records:
                    raise ValueError("В отчёте нет получателей.")
                self.choice.configure(values=[f"{r.fio} · {r.birth} · № {r.ipsu_num}" for r in self.records])
            except Exception as exc:
                messagebox.showerror("Отчёт ИППСУ",str(exc),parent=self)

    def select(self, event):
        r = self.records[self.choice.current()]
        self.fill(1, [r.fio,r.birth,r.address,r.issue_date,r.ipsu_num])

    def save(self):
        try:
            if not self.loaded or self.choice.current() < 0:
                raise ValueError("Откройте проект и выберите снимаемого получателя из отчёта.")
            incoming, outgoing = [[v.get().strip() for v in group] for group in self.columns]
            doc = movement.create(self.unit,self.manager,incoming,outgoing,self.reason.get())
            path = filedialog.asksaveasfilename(parent=self,initialfile=movement.filename(incoming[0]),
                                                defaultextension=".docx",filetypes=[("Word","*.docx")])
            if path:
                doc.save(path)
                documents.save_file(FEATURE_KEY,path,{"date": incoming[-1]})
                messagebox.showinfo("Служебная записка","Записка сохранена.",parent=self)
        except Exception as exc:
            messagebox.showerror("Служебная записка",str(exc),parent=self)
