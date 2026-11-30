"""Редактирование текста и таблиц непосредственно на странице документа."""

import math
import tkinter as tk
from dataclasses import dataclass, replace
from tkinter import font, ttk

from . import page_engine


_ALIGNMENTS = {
    "left": "По левому краю", "center": "По центру", "right": "По правому краю",
    "justify": "По ширине",
}


@dataclass(frozen=True)
class _Style:
    family: str | None = None
    size: float | None = None
    bold: bool = False
    italic: bool = False
    underline: bool = False


class _Paragraph(tk.Text):
    def __init__(self, master, editor, number, paragraph):
        super().__init__(
            master, wrap="word", height=1, width=1, undo=False, relief="flat", borderwidth=0,
            highlightthickness=0, padx=3, pady=2, background="white", exportselection=False,
            font=editor.default_font, insertwidth=2,
        )
        self.editor = editor
        self.number = number
        self.align = paragraph.get("align", "left")
        self.typing_style = {}
        self._resize_id = None
        self._width = None
        self._widget_command = self._w + "_paragraph"
        self.tk.call("rename", self._w, self._widget_command)
        self.tk.createcommand(self._w, self._dispatch)
        self._call("insert", "1.0", paragraph["text"])
        for run in paragraph.get("runs", ()):
            properties = {key: run[key] for key in _Style.__dataclass_fields__ if key in run}
            self._add_style(self.at(run["start"]), self.at(run["end"]), _Style(**properties))
        self.set_align(self.align)
        self.bind("<Configure>", self._width_changed)
        self.bind("<FocusIn>", lambda event: editor.activate(self))
        self.bind("<ButtonRelease-1>", self._cursor_changed)
        self.bind("<KeyRelease>", self._cursor_changed)
        self.bind("<KeyPress>", self._replace_typed_selection)
        self.bind("<Return>", lambda event: self._replace_selection("\n"))
        self.bind("<<Paste>>", self._paste_selection)
        self.bind("<Control-a>", self._select_all)
        for key in ("Left", "Right", "Up", "Down"):
            self.bind(f"<{key}>", lambda event, key=key: self._navigate(event, key))
        for key, field in (("b", "bold"), ("i", "italic"), ("u", "underline")):
            self.bind(f"<Control-{key}>", lambda event, field=field: editor.toggle(field))
        editor.bind_scroll(self)

    def destroy(self):
        if self._resize_id:
            self.after_cancel(self._resize_id)
        self.tk.deletecommand(self._w)
        super().destroy()

    def _call(self, *args):
        return self.tk.call(self._widget_command, *args)

    def _dispatch(self, command, *args):
        # Фиксируем точную позицию, даже если рядом есть одинаковые символы.
        if command == "insert" and len(args) == 2:
            index = self._bounded_index(args[0])
            self._edit(index, index, args[1])
            return ""
        if command in ("delete", "replace") and len(args) in (1, 2, 3):
            if command == "delete" and len(args) == 3:
                return self._call(command, *args)
            start = self._bounded_index(args[0])
            end = self._bounded_index(args[1] if len(args) > 1 else f"{start} + 1 chars")
            self._edit(start, end, args[2] if command == "replace" else "")
            return ""
        return self._call(command, *args)

    def _bounded_index(self, index):
        return self.index("end - 1 chars" if self.compare(index, ">", "end - 1 chars") else index)

    def at(self, offset):
        # В Tcl 8.6 символы вне BMP могут занимать два столбца.
        prefix = self.get("1.0", "end - 1 chars")[:offset]
        line = prefix.count("\n") + 1
        column = self.tk.call("string", "length", prefix.rsplit("\n", maxsplit=1)[-1])
        return f"{line}.{column}"

    def offset(self, index):
        return len(self.get("1.0", index))

    def selection(self):
        ranges = self.tag_ranges("sel")
        if ranges:
            return str(ranges[0]), self._bounded_index(ranges[1])
        index = self.index("insert")
        return index, index

    def style_at(self, index):
        for tag in self.tag_names(index):
            if tag in self.editor.styles:
                return self.editor.styles[tag]
        return _Style()

    def caret_style(self):
        index = self.index("insert")
        if self.compare(index, ">", "1.0"):
            index = self.index(f"{index} - 1 chars")
        return replace(self.style_at(index), **self.typing_style)

    def _add_style(self, start, end, style):
        if style != _Style():
            tag, tag_font = self.editor.font_for(style)
            self.tag_configure(tag, font=tag_font)
            self.tag_add(tag, start, end)

    def format_range(self, start, end, properties):
        if self.compare(start, "==", end):
            return
        boundaries = {self.offset(start), self.offset(end)}
        tags = tuple(tag for tag in self.tag_names() if tag in self.editor.styles)
        for tag in tags:
            for index in self.tag_ranges(tag):
                if self.compare(start, "<", index) and self.compare(index, "<", end):
                    boundaries.add(self.offset(index))
        indices = [self.at(offset) for offset in sorted(boundaries)]
        for first, last in zip(indices, indices[1:]):
            style = replace(self.style_at(first), **properties)
            for tag in tags:
                self.tag_remove(tag, first, last)
            self._add_style(first, last, style)
        self.tag_raise("sel")
        self.resize_later()

    def set_align(self, alignment):
        self.align = alignment
        self.tag_configure("paragraph_align", justify=alignment if alignment != "justify" else "left")
        self.tag_add("paragraph_align", "1.0", "end")

    def _edit(self, start, end, text, record=True):
        if self.compare(start, ">", end):
            return
        before = self.get(start, end)
        if before == text:
            return
        first, last = self.offset(start), self.offset(end)
        style_at = start if before or first == 0 else self.index(f"{start} - 1 chars")
        inherited_style = self.style_at(style_at)
        if before:
            self._call("delete", start, end)
        if text:
            self._call("insert", start, text, "")
            end = self.at(first + len(text))
            self._add_style(start, end, inherited_style)
            if record and self.typing_style:
                self.format_range(start, end, self.typing_style)
        self.set_align(self.align)
        self.tag_raise("sel")
        self.resize_later()
        if record:
            self.editor.record({"paragraph": self.number, "start": first, "end": last,
                                "before": before, "text": text})
            if text and self.typing_style:
                self.editor.record({"paragraph": self.number, "start": first, "end": first + len(text),
                                    **self.typing_style})

    def replay(self, action):
        start, end = self.at(action["start"]), self.at(action["end"])
        if "text" in action:
            self._edit(start, end, action["text"], record=False)
            end = self.at(action["start"] + len(action["text"]))
        if "align" in action:
            self.set_align(action["align"])
        properties = {key: action[key] for key in _Style.__dataclass_fields__ if key in action}
        if properties:
            self.format_range(start, end, properties)

    def _width_changed(self, event):
        if event.width != self._width:
            self._width = event.width
            self.resize_later()

    def resize_later(self):
        if self._resize_id is None:
            self._resize_id = self.after_idle(self._resize)

    def _resize(self):
        self._resize_id = None
        # Высота Text задаётся строками основного шрифта, а размеры фрагментов различаются.
        pixels = self._call("count", "-update", "-ypixels", "1.0", "end")
        lines = max(1, math.ceil(int(pixels or 0) / self.editor.default_line_height))
        if lines != int(self.cget("height")):
            self.configure(height=lines)
        self.yview_moveto(0)

    def _cursor_changed(self, event):
        if getattr(event, "keysym", "") in ("Left", "Right", "Up", "Down", "Home", "End") or event.num == 1:
            self.typing_style.clear()
        self.editor.refresh_format_controls()

    def _replace_selection(self, text):
        start, end = self.selection()
        if start != end:
            offset = self.offset(start)
            self._edit(start, end, text)
            self.mark_set("insert", self.at(offset + len(text)))
            self.tag_remove("sel", "1.0", "end")
            self.editor.refresh_format_controls()
            return "break"
        return None

    def _replace_typed_selection(self, event):
        if event.char and event.char.isprintable():
            return self._replace_selection(event.char)
        return None

    def _paste_selection(self, event):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            return "break"
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if self._replace_selection(text) is None:
            self.insert("insert", text)
        self.editor.refresh_format_controls()
        return "break"

    def _select_all(self, event):
        self.tag_add("sel", "1.0", "end - 1 chars")
        self.editor.refresh_format_controls()
        return "break"

    def _navigate(self, event, key):
        if event.state & 0x0005:  # Shift и Control сохраняют стандартное поведение выделения и движения.
            return None
        edge = {
            "Left": ("insert", "1.0"), "Right": ("insert", "end - 1 chars"),
            "Up": ("insert display linestart", "1.0"),
            "Down": ("insert display lineend", "end - 1 chars"),
        }[key]
        if self.compare(edge[0], "==", edge[1]):
            step = -1 if key in ("Left", "Up") else 1
            if self.editor.focus_paragraph(self.number + step, at_end=step < 0):
                return "break"
        return None


class Editor(ttk.Frame):
    def __init__(self, master, path, actions, on_change):
        paragraphs = page_engine.read_file(path)
        super().__init__(master)
        self.actions = actions
        self.on_change = on_change
        self.active = None
        self.paragraphs = []
        self.styles = {}
        self._style_fonts = {}
        self._pending_change = None
        self.default_font = font.Font(root=self, family="Times New Roman", size=12)
        self.default_line_height = self.default_font.metrics("linespace")
        self._create_toolbar()

        viewport = ttk.Frame(self)
        viewport.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(viewport, background="#e6e9ef", highlightthickness=0, yscrollincrement=16)
        vertical = ttk.Scrollbar(viewport, orient="vertical", command=self.canvas.yview)
        vertical.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=vertical.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.sheet = tk.Frame(self.canvas, background="white", padx=30, pady=28)
        self._sheet_window = self.canvas.create_window(0, 14, window=self.sheet, anchor="n")
        self.canvas.bind("<Configure>", self._layout_sheet)
        self.sheet.bind("<Configure>", self._layout_sheet)
        for widget in (self.canvas, self.sheet):
            self.bind_scroll(widget)
        self._populate(paragraphs)
        for action in actions:
            self.paragraphs[action["paragraph"]].replay(action)
        self.active = self.paragraphs[0] if self.paragraphs else None
        self.refresh_format_controls()

    def destroy(self):
        if self._pending_change is not None:
            self.after_cancel(self._pending_change)
        super().destroy()

    def font_for(self, style):
        cached = self._style_fonts.get(style)
        if cached is None:
            fonts = self.default_font.actual()
            tag = f"font_{len(self.styles)}"
            tag_font = font.Font(
                root=self, family=style.family or fonts["family"],
                size=max(1, round(style.size)) if style.size else fonts["size"],
                weight="bold" if style.bold else "normal", slant="italic" if style.italic else "roman",
                underline=style.underline,
            )
            cached = self._style_fonts[style] = (tag, tag_font)
            self.styles[tag] = style
        return cached

    def _create_toolbar(self):
        toolbar = ttk.Frame(self, padding=(0, 0, 0, 6))
        toolbar.pack(fill="x")
        families = sorted(set(font.families(self)), key=str.casefold)
        self.family = ttk.Combobox(toolbar, width=19, values=families)
        self.size = ttk.Combobox(toolbar, width=4, values=(8, 9, 10, 11, 12, 14, 16, 18, 20, 24, 28, 36, 48, 72))
        for widget, field in ((self.family, "family"), (self.size, "size")):
            widget.pack(side="left", padx=(0, 4))
            widget.bind("<<ComboboxSelected>>", lambda event, field=field: self._apply_font(field))
            widget.bind("<Return>", lambda event, field=field: self._apply_font(field))
        self.flags = {}
        for caption, field in (("Жирный", "bold"), ("Курсив", "italic"), ("Подчеркнуть", "underline")):
            value = self.flags[field] = tk.BooleanVar(toolbar)
            ttk.Checkbutton(toolbar, text=caption, variable=value,
                            command=lambda field=field: self.toggle(field)).pack(side="left", padx=(0, 4))
        self.alignment = ttk.Combobox(toolbar, width=15, state="readonly", values=list(_ALIGNMENTS.values()))
        self.alignment.pack(side="left", padx=(4, 0))
        self.alignment.bind("<<ComboboxSelected>>", self._apply_alignment)

    def _populate(self, paragraphs):
        tables = {}
        cells = {}

        def cell_for(placement):
            coordinate = tuple(placement["table"])
            table_id, row, column = coordinate
            if coordinate in cells:
                return cells[coordinate]
            if table_id not in tables:
                above = placement.get("table_parent")
                parent = cell_for(above) if above else self.sheet
                table = tables[table_id] = tk.Frame(parent, background="#a8adb7")
                table.pack(fill="x", pady=5)
                self.bind_scroll(table)
            table = tables[table_id]
            cell = cells[coordinate] = tk.Frame(table, background="white", padx=3, pady=2)
            colspan = placement.get("colspan", 1)
            cell.grid(row=row, column=column, columnspan=colspan, rowspan=placement.get("rowspan", 1),
                      padx=1, pady=1, sticky="nsew")
            for cell_column in range(column, column + colspan):
                table.columnconfigure(cell_column, weight=1, uniform="cells")
            self.bind_scroll(cell)
            return cell

        for number, paragraph in enumerate(paragraphs):
            parent = cell_for(paragraph) if paragraph.get("table") is not None else self.sheet
            widget = _Paragraph(parent, self, number, paragraph)
            widget.pack(fill="x")
            self.paragraphs.append(widget)

    def _layout_sheet(self, event):
        width = self.canvas.winfo_width()
        sheet_width = min(790, max(1, width - 28))
        self.canvas.itemconfigure(self._sheet_window, width=sheet_width)
        self.canvas.coords(self._sheet_window, width // 2, 14)
        self.canvas.configure(scrollregion=(0, 0, width, self.sheet.winfo_height() + 28))

    def bind_scroll(self, widget):
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(event, self._scroll)
        widget.bind("<Prior>", lambda event: self._page(-1))
        widget.bind("<Next>", lambda event: self._page(1))

    def _scroll(self, event):
        if event.num in (4, 5):
            units = -3 if event.num == 4 else 3
        elif event.delta:
            units = -3 * int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
        else:
            return "break"
        self.canvas.yview_scroll(units, "units")
        return "break"

    def _page(self, pages):
        self.canvas.yview_scroll(pages, "pages")
        return "break"

    def activate(self, paragraph):
        if self.active is not None and self.active is not paragraph:
            self.active.tag_remove("sel", "1.0", "end")
            self.active.typing_style.clear()
        self.active = paragraph
        self.refresh_format_controls()

    def focus_paragraph(self, number, at_end):
        if not 0 <= number < len(self.paragraphs):
            return False
        paragraph = self.paragraphs[number]
        paragraph.mark_set("insert", "end - 1 chars" if at_end else "1.0")
        paragraph.focus_set()
        top = paragraph.winfo_rooty() - self.canvas.winfo_rooty()
        bottom = top + paragraph.winfo_height()
        viewport_height = self.canvas.winfo_height()
        if top < 0:
            self.canvas.yview_scroll(top // 16, "units")
        elif bottom > viewport_height:
            self.canvas.yview_scroll(math.ceil((bottom - viewport_height) / 16), "units")
        return True

    def refresh_format_controls(self):
        if self.active is None:
            return
        paragraph = self.active
        start, end = paragraph.selection()
        style = paragraph.style_at(start) if start != end else paragraph.caret_style()
        self.family.set(style.family or self.default_font.actual("family"))
        self.size.set(f"{style.size or self.default_font.cget('size'):g}")
        for field, value in self.flags.items():
            value.set(getattr(style, field))
        self.alignment.set(_ALIGNMENTS.get(paragraph.align, _ALIGNMENTS["left"]))

    def _apply_font(self, field):
        value = getattr(self, field).get().strip()
        if field == "size":
            try:
                value = float(value.replace(",", "."))
            except ValueError:
                value = 0
            if not 1 <= value <= 400:
                self.bell()
                self.refresh_format_controls()
                return "break"
        if value:
            self._apply_style(field, value)
        return "break"

    def toggle(self, field):
        if self.active is not None:
            start, end = self.active.selection()
            style = self.active.style_at(start) if start != end else self.active.caret_style()
            self._apply_style(field, not getattr(style, field))
        return "break"

    def _apply_style(self, field, value):
        paragraph = self.active
        if paragraph is None:
            return
        start, end = paragraph.selection()
        if start == end:
            paragraph.typing_style[field] = value
        else:
            paragraph.format_range(start, end, {field: value})
            self.record({"paragraph": paragraph.number, "start": paragraph.offset(start),
                         "end": paragraph.offset(end), field: value})
        paragraph.focus_set()
        self.refresh_format_controls()

    def _apply_alignment(self, event):
        paragraph = self.active
        if paragraph is None:
            return
        alignment = list(_ALIGNMENTS)[self.alignment.current()]
        if paragraph.align != alignment:
            paragraph.set_align(alignment)
            self.record({"paragraph": paragraph.number, "start": 0, "end": 0, "align": alignment})
        paragraph.focus_set()

    def record(self, action):
        self.actions.append(action)
        if self._pending_change is None:
            self._pending_change = self.after_idle(self._notify)

    def _notify(self):
        self._pending_change = None
        self.on_change()

    def flush(self):
        if self._pending_change is not None:
            self.after_cancel(self._pending_change)
            self._notify()
