"""Визуальная сетка электронных таблиц."""

import tkinter as tk
from pathlib import Path
from tkinter import font, messagebox, simpledialog, ttk

from openpyxl.utils.cell import get_column_letter, range_boundaries

from .grid_engine import open_grid

_ROW_HEIGHT = 24
_HEADER_WIDTH = 54
_HEADER_HEIGHT = 26


class Editor(ttk.Frame):
    def __init__(self, master, path, actions, on_change):
        super().__init__(master)
        self.path = Path(path)
        self.actions = actions
        self.on_change = on_change
        self.csv = self.path.suffix.lower() == ".csv"
        self.positions = {}
        self.entry = None
        self.original_value = ""
        self.rows = []
        self.columns = []
        self.anchor = self.active = (0, 0)
        self.first = (0, 0)
        self.sheet = None
        self.address = tk.StringVar(self)
        self.value = tk.StringVar(self)

        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 5))
        if not self.csv:
            for name, key in (("Жирный", "bold"), ("Курсив", "italic")):
                ttk.Button(toolbar, text=name, command=lambda k=key: self.toggle_format(k)).pack(side="left")
            self.alignment = ttk.Combobox(
                toolbar, state="readonly", width=11, values=("Слева", "По центру", "Справа"),
            )
            self.alignment.set("Выравнивание")
            self.alignment.pack(side="left", padx=4)
            self.alignment.bind("<<ComboboxSelected>>", self.change_alignment)
        self.insert_buttons = (
            ttk.Button(toolbar, text="+ Строка", command=lambda: self.insert(0)),
            ttk.Button(toolbar, text="+ Столбец", command=lambda: self.insert(1)),
        )
        for button in self.insert_buttons:
            button.pack(side="left")
        if not self.csv:
            ttk.Button(toolbar, text="Ширина столбца…", command=self.change_width).pack(side="left")

        formula = ttk.Frame(self)
        formula.pack(fill="x", pady=(0, 5))
        address = ttk.Entry(formula, width=12, textvariable=self.address)
        address.pack(side="left")
        address.bind("<Return>", self.go_to_address)
        ttk.Label(formula, text="Значение / формула").pack(side="left", padx=6)
        self.formula = ttk.Entry(formula, textvariable=self.value)
        self.formula.pack(side="left", fill="x", expand=True)
        self.formula.bind("<Return>", self.finish_formula)
        self.formula.bind("<Escape>", self.cancel_edit)

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(frame, background="white", highlightthickness=0, takefocus=True)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbars = (
            ttk.Scrollbar(frame, orient="vertical", command=lambda *args: self.scroll(0, *args)),
            ttk.Scrollbar(frame, orient="horizontal", command=lambda *args: self.scroll(1, *args)),
        )
        self.scrollbars[0].grid(row=0, column=1, sticky="ns")
        self.scrollbars[1].grid(row=1, column=0, sticky="ew")

        self.tabs = ttk.Notebook(self, height=1)
        self.tabs.pack(fill="x", pady=(3, 0))
        self.tabs.bind("<<NotebookTabChanged>>", self.change_sheet)
        base_font = font.nametofont("TkDefaultFont")
        self.fonts = {}
        for bold in (False, True):
            for italic in (False, True):
                cell_font = base_font.copy()
                cell_font.configure(weight="bold" if bold else "normal", slant="italic" if italic else "roman")
                self.fonts[bold, italic] = cell_font
        self.char_width = max(5, base_font.measure("0"))

        self.canvas.bind("<Configure>", lambda _event: self.draw())
        self.canvas.bind("<Button-1>", self.click)
        self.canvas.bind("<Shift-Button-1>", lambda event: self.click(event, extend=True))
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<Double-Button-1>", self.double_click)
        self.canvas.bind("<KeyPress>", self.keypress)
        self.canvas.bind("<MouseWheel>", self.wheel)
        self.canvas.bind("<Shift-MouseWheel>", lambda event: self.wheel(event, axis=1))
        self.canvas.bind("<Button-4>", self.wheel)
        self.canvas.bind("<Button-5>", self.wheel)
        self.canvas.bind("<Shift-Button-4>", lambda event: self.wheel(event, axis=1))
        self.canvas.bind("<Shift-Button-5>", lambda event: self.wheel(event, axis=1))
        try:
            self.reload()
        except Exception:
            self.destroy()
            raise

    def reload(self):
        """Отобразить текущий список действий, включая загруженный шаблон."""
        model = open_grid(self.path)
        if self.actions:
            model.apply(self.actions)
        names = tuple(model.sheet_names)
        if not names:
            raise ValueError("В файле нет листов.")
        self.model = model
        for button in self.insert_buttons:
            button.configure(state="normal" if model.can_insert else "disabled")
        self.extents = {}
        self.widths = {}
        self.dismiss_entry()
        if names != getattr(self, "names", ()):
            self.names = names
            for tab in self.tabs.tabs():
                self.nametowidget(tab).destroy()
            for name in names:
                page = ttk.Frame(self.tabs, height=1)
                self.tabs.add(page, text=name or "CSV")
        self.sheet = self.sheet if self.sheet in names else names[0]
        self.tabs.select(names.index(self.sheet))
        self.ensure_visible()
        self.show_value()
        self.draw()

    def change_sheet(self, _event):
        name = self.names[self.tabs.index("current")]
        if name == self.sheet:
            return
        if not self.commit_pending():
            self.tabs.select(self.names.index(self.sheet))
            return
        self.positions[self.sheet] = (self.active, self.anchor, self.first)
        self.sheet = name
        self.active, self.anchor, self.first = self.positions.get(name, ((0, 0),) * 3)
        self.show_value()
        self.draw()

    def dimensions(self):
        if self.sheet not in self.extents:
            self.extents[self.sheet] = self.model.dimensions(self.sheet)
        rows, cols = self.extents[self.sheet]
        max_rows, max_cols = self.limits()
        return (min(max_rows, max(30, rows + 8, self.active[0] + 8, self.first[0] + 8)),
                min(max_cols, max(14, cols + 5, self.active[1] + 5, self.first[1] + 5)))

    def limits(self):
        return self.model.limits

    def col_pixels(self, col):
        key = self.sheet, col
        if key not in self.widths:
            width = 13 if self.csv else (self.model.width(*key) or 13)
            self.widths[key] = max(25, int(float(width) * self.char_width) + 10)
        return self.widths[key]

    def draw(self):
        if self.sheet is None:
            return
        canvas = self.canvas
        canvas.delete("grid")
        self.columns = []
        self.rows = []
        row_count, col_count = self.dimensions()
        height, width = canvas.winfo_height(), canvas.winfo_width()
        y = _HEADER_HEIGHT
        for row in range(self.first[0], row_count):
            if y >= height:
                break
            self.rows.append((row, y, y + _ROW_HEIGHT))
            y += _ROW_HEIGHT
        x = _HEADER_WIDTH
        for col in range(self.first[1], col_count):
            if x >= width:
                break
            right = x + self.col_pixels(col)
            self.columns.append((col, x, right))
            x = right

        self.draw_cell(0, 0, _HEADER_WIDTH, _HEADER_HEIGHT, "", "#edf1f5")
        for row, top, bottom in self.rows:
            self.draw_cell(0, top, _HEADER_WIDTH, bottom, str(row + 1), "#edf1f5")
        for col, left, right in self.columns:
            self.draw_cell(left, 0, right, _HEADER_HEIGHT, get_column_letter(col + 1), "#edf1f5")

        (top_row, left_col), (bottom_row, right_col) = self.selection()
        for row, top, bottom in self.rows:
            for col, left, right in self.columns:
                data = self.model.cell(self.sheet, row, col)
                active = (row, col) == self.active
                selected = top_row <= row <= bottom_row and left_col <= col <= right_col
                self.draw_cell(left, top, right, bottom,
                               self.cell_text(data.get("value")).replace("\n", " ↵ "),
                               "#dbeafe" if selected else "white", data, active)
        for axis, cells in enumerate((self.rows, self.columns)):
            size = (row_count, col_count)[axis]
            self.scrollbars[axis].set(self.first[axis] / size, min(1, (self.first[axis] + len(cells)) / size))
        if self.entry is not None:
            self.place_entry()

    def draw_cell(self, left, top, right, bottom, value, fill, data=None, active=False):
        canvas = self.canvas
        canvas.create_rectangle(left, top, right, bottom, fill=fill, outline="#d5dce3", tags="grid")
        if active:
            canvas.create_rectangle(left + 1, top + 1, right - 1, bottom - 1,
                                    outline="#2563a6", width=2, tags="grid")
        if not value:
            return
        data = data or {}
        cell_font = self.fonts[bool(data.get("bold")), bool(data.get("italic"))]
        available = right - left - 10
        if cell_font.measure(value) > available:
            low, high = 0, min(len(value), available)
            while low < high:
                middle = (low + high + 1) // 2
                if cell_font.measure(value[:middle] + "…") <= available:
                    low = middle
                else:
                    high = middle - 1
            value = value[:low] + "…"
        alignment = data.get("align") or ("center" if fill == "#edf1f5" else "left")
        x, anchor = {"left": (left + 5, "w"), "right": (right - 5, "e"),
                     "center": ((left + right) / 2, "center")}.get(alignment, (left + 5, "w"))
        canvas.create_text(x, (top + bottom) / 2, text=value, anchor=anchor,
                           fill="#243648", font=cell_font, tags="grid")

    @staticmethod
    def cell_text(value):
        return "" if value is None else str(value)

    @staticmethod
    def label(cell):
        row, col = cell
        return f"{get_column_letter(col + 1)}{row + 1}"

    def show_value(self):
        first, last = self.selection()
        self.address.set(self.label(first) if first == last else f"{self.label(first)}:{self.label(last)}")
        data = self.model.cell(self.sheet, *self.active)
        self.original_value = self.cell_text(data.get("value"))
        self.value.set(self.original_value)

    def selection(self):
        return (tuple(map(min, self.anchor, self.active)),
                tuple(map(max, self.anchor, self.active)))

    def pick(self, x, y):
        row = next((row for row, top, bottom in self.rows if top <= y < bottom), None)
        col = next((col for col, left, right in self.columns if left <= x < right), None)
        if row is not None and col is not None:
            return row, col
        return None

    def click(self, event, extend=False):
        cell = self.pick(event.x, event.y)
        if cell is not None and self.commit_pending():
            self.activate(cell, extend)
            self.canvas.focus_set()
        return "break"

    def drag(self, event):
        cell = self.pick(event.x, event.y)
        if cell is not None and cell != self.active and self.entry is None and self.value.get() == self.original_value:
            self.activate(cell, extend=True)
        return "break"

    def double_click(self, event):
        cell = self.pick(event.x, event.y)
        if cell is not None and self.commit_pending():
            self.activate(cell)
            self.begin_edit()
        return "break"

    def go_to_address(self, _event):
        try:
            left, top, right, bottom = range_boundaries(self.address.get().strip().upper())
            max_rows, max_cols = self.limits()
            if not all((left, top, right, bottom)) or not (
                left <= right <= max_cols and top <= bottom <= max_rows
            ):
                raise ValueError
        except ValueError:
            messagebox.showerror("Адрес ячейки", "Введите адрес ячейки или диапазон, например B12:C14.", parent=self)
            return "break"
        if self.commit_pending():
            self.anchor = (top - 1, left - 1)
            self.activate((bottom - 1, right - 1), extend=True)
            self.canvas.focus_set()
        return "break"

    def activate(self, cell, extend=False):
        self.active = cell
        if not extend:
            self.anchor = cell
        self.ensure_visible()
        self.show_value()
        self.draw()

    def ensure_visible(self):
        first_row, first_col = self.first
        row, col = self.active
        row_slots = max(1, (self.canvas.winfo_height() - _HEADER_HEIGHT) // _ROW_HEIGHT)
        if row < first_row or row >= first_row + row_slots:
            first_row = max(0, row - row_slots + 1) if row >= first_row else row
        if col < first_col:
            first_col = col
        else:
            available = self.canvas.winfo_width() - _HEADER_WIDTH
            # Обход ограничен шириной окна даже при переходе на далёкий столбец.
            used = 0
            for index in range(col, first_col - 1, -1):
                used += self.col_pixels(index)
                if used > available:
                    first_col = min(col, index + 1)
                    break
        self.first = first_row, first_col

    def scroll(self, axis, operation, value, what=None):
        if not self.commit_pending():
            return
        size = self.dimensions()[axis]
        first = list(self.first)
        if operation == "moveto":
            first[axis] = int(float(value) * size)
        else:
            page = max(1, len((self.rows, self.columns)[axis]) - 1) if what == "pages" else 1
            first[axis] += int(value) * page
        first[axis] = max(0, min(size - 1, first[axis]))
        self.first = tuple(first)
        self.draw()

    def wheel(self, event, axis=0):
        up = event.num == 4 or (event.num != 5 and event.delta > 0)
        self.scroll(axis, "scroll", -3 if up else 3, "units")
        return "break"

    def keypress(self, event):
        directions = {"Up": (-1, 0), "Down": (1, 0), "Left": (0, -1), "Right": (0, 1)}
        if event.keysym in directions:
            if self.commit_pending():
                self.move(*directions[event.keysym], extend=bool(event.state & 1))
        elif event.keysym in {"Return", "F2"}:
            self.begin_edit()
        elif event.keysym in {"Delete", "BackSpace"}:
            self.value.set("")
            self.commit_pending()
        elif event.char.isprintable() and not event.state & 4:
            self.begin_edit(event.char)
        else:
            return None
        return "break"

    def move(self, row_delta, col_delta, extend=False):
        row, col = self.active
        max_rows, max_cols = self.limits()
        self.activate((min(max_rows - 1, max(0, row + row_delta)),
                       min(max_cols - 1, max(0, col + col_delta))), extend)

    def begin_edit(self, initial=None):
        if self.entry is not None or not self.commit_pending():
            return
        self.ensure_visible()
        self.draw()
        self.entry = ttk.Entry(self.canvas, textvariable=self.value)
        self.entry.bind("<Escape>", self.cancel_edit)
        self.entry.bind("<Return>", lambda _event: self.finish_formula(row_delta=1))
        self.entry.bind("<Tab>", lambda _event: self.finish_formula(col_delta=1))
        self.entry.bind("<Shift-Tab>", lambda _event: self.finish_formula(col_delta=-1))
        self.place_entry()
        self.entry.focus_set()
        if initial is not None:
            self.value.set(initial)
        self.entry.icursor("end")

    def place_entry(self):
        row, col = self.active
        top = next((top for index, top, _ in self.rows if index == row), None)
        left = next((left for index, left, _ in self.columns if index == col), None)
        if top is not None and left is not None:
            width = min(self.canvas.winfo_width() - left, max(130, self.col_pixels(col)))
            self.entry.place(x=left, y=top, width=width, height=_ROW_HEIGHT)
        else:
            self.entry.place_forget()

    def dismiss_entry(self):
        if self.entry is not None:
            self.entry.destroy()
            self.entry = None

    def finish_formula(self, _event=None, row_delta=0, col_delta=0):
        if self.commit_pending():
            self.move(row_delta, col_delta)
            self.canvas.focus_set()
        return "break"

    def cancel_edit(self, _event):
        self.dismiss_entry()
        self.show_value()
        self.canvas.focus_set()
        return "break"

    def commit_pending(self, *, show_error=True):
        value = self.value.get()
        if value != self.original_value and not self.apply(
            "set_cell", show_error=show_error, row=self.active[0], col=self.active[1], value=value,
        ):
            return False
        self.dismiss_entry()
        return True

    def flush(self):
        """Подтвердить активную правку перед сохранением или предпросмотром."""
        if not self.commit_pending(show_error=False):
            raise ValueError(self.last_error)

    def apply(self, action_type, *, show_error=True, **details):
        action = {"type": action_type, "sheet": self.sheet, **details}
        try:
            self.model.apply([action])
        except (OSError, ValueError) as error:
            self.last_error = str(error)
            if show_error:
                messagebox.showerror("Правка таблицы", str(error), parent=self)
            return False
        self.actions.append(action)
        self.extents.pop(self.sheet, None)
        if action_type in {"set_col_width", "insert_cols"}:
            self.widths.clear()
        self.show_value()
        self.draw()
        self.on_change()
        return True

    def toggle_format(self, key):
        if self.commit_pending():
            value = self.model.cell(self.sheet, *self.active).get(key)
            self.format_range({key: not value})

    def change_alignment(self, _event):
        if self.commit_pending():
            self.format_range({"align": ("left", "center", "right")[self.alignment.current()]})

    def format_range(self, settings):
        (row, col), (end_row, end_col) = self.selection()
        self.apply("format_range", row=row, col=col, end_row=end_row, end_col=end_col, format=settings)

    def insert(self, axis):
        if self.commit_pending():
            first, last = self.selection()
            count = last[axis] - first[axis] + 1
            kind, index = ("insert_rows", "row") if axis == 0 else ("insert_cols", "col")
            self.apply(kind, count=count, **{index: first[axis]})

    def change_width(self):
        if not self.commit_pending():
            return
        col = self.active[1]
        width = simpledialog.askfloat(
            "Ширина столбца", f"Ширина столбца {get_column_letter(col + 1)} в символах",
            initialvalue=self.model.width(self.sheet, col) or 13, minvalue=1, maxvalue=255, parent=self,
        )
        if width is not None:
            self.apply("set_col_width", col=col, width=width)
