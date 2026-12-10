"""Глобальные горячие клавиши редактирования во всех окнах приложения.

Работают на ЛЮБОЙ раскладке (латиница, русская ЙЦУКЕН и др.):
  • Копировать / Вставить / Вырезать — Ctrl+C / Ctrl+V / Ctrl+X;
  • Выделить всё — Ctrl+A;
  • Отменить / Повторить — Ctrl+Z / Ctrl+Y.

На латинице обрабатываются стандартные события Tk. На русской раскладке
действие определяется по символу или коду физической клавиши своей платформы.

Отмена/повтор: у tk.Entry/ttk-полей своей истории нет — ведём стек снимков значения
(и на латинице привязываем его к штатным <<Undo>>/<<Redo>>, а на прочих раскладках —
через keycode); у tk.Text включаем родную отмену (undo=True) при фокусе.

Вызывается один раз при запуске — enable_hotkeys(root) в shell.py.
"""

import tkinter as tk

# Linux/X11 и Windows используют разные коды физических клавиш.
_ACTIONS = {
    "copy": ("c", "cyrillic_es", 67, 54),
    "paste": ("v", "cyrillic_em", 86, 55),
    "cut": ("x", "cyrillic_che", 88, 53),
    "all": ("a", "cyrillic_ef", 65, 38),
    "undo": ("z", "cyrillic_ya", 90, 52),
    "redo": ("y", "cyrillic_en", 89, 29),
}
_LATIN = {latin for latin, _, _, _ in _ACTIONS.values()}
_CYRILLIC = {keysym: action for action, (_, keysym, _, _) in _ACTIONS.items()}
_KEYCODES = {
    "win32": {win: action for action, (_, _, win, _) in _ACTIONS.items()},
    "x11": {x11: action for action, (_, _, _, x11) in _ACTIONS.items()},
}
_ALT_MASK = {"win32": 0x20000, "x11": 0x0008}
_VIRTUAL = {"copy": "<<Copy>>", "paste": "<<Paste>>", "cut": "<<Cut>>"}

# Классы однострочных полей ввода (там ведём свою отмену/повтор и выделение).
_ENTRY_CLASSES = ("Entry", "TEntry", "Spinbox", "TSpinbox", "TCombobox")
_UNDO_LIMIT = 300


# ------------------------------------------------------------------ значения
def _entry_get(w):
    try:
        return w.get()
    except Exception:  # noqa: BLE001
        return None


def _entry_set(w, val):
    try:
        w.delete(0, "end")
        w.insert(0, val)
    except Exception:  # noqa: BLE001
        pass


def _is_text(w):
    try:
        return w.winfo_class() == "Text"
    except tk.TclError:
        return False


# ------------------------------------------------------------- выделить всё
def _select_all(event):
    w = event.widget
    try:
        if _is_text(w):
            w.tag_add("sel", "1.0", "end-1c")
            w.mark_set("insert", "end-1c")
        else:
            w.selection_range(0, "end")
            w.icursor("end")
    except tk.TclError:
        return None
    return "break"


# ----------------------------------------------- отмена/повтор для полей ввода
def _snapshot(w):
    val = _entry_get(w)
    if val is None:
        return
    u = getattr(w, "_undo_stack", None)
    if u is None:
        u = w._undo_stack = []
        w._redo_stack = []
    if not u or u[-1] != val:
        u.append(val)
        del u[:-_UNDO_LIMIT]
        w._redo_stack.clear()


def _on_key(event):
    # снимок значения ДО изменения (KeyPress срабатывает раньше вставки символа)
    _snapshot(event.widget)


def _undo(event):
    w = event.widget
    u = getattr(w, "_undo_stack", None)
    cur = _entry_get(w)
    if u is None or cur is None:
        return "break"
    while u and u[-1] == cur:              # отбросить снимки, равные текущему
        u.pop()
    if u:
        w._redo_stack.append(cur)
        _entry_set(w, u[-1])
    return "break"


def _redo(event):
    w = event.widget
    r = getattr(w, "_redo_stack", None)
    if not r:
        return "break"
    val = r.pop()
    getattr(w, "_undo_stack", []).append(val)
    _entry_set(w, val)
    return "break"


def _text_native(w, virt):
    try:
        w.event_generate(virt)
    except tk.TclError:
        pass
    return "break"


def _enable_text_undo(event):
    # родная отмена tk.Text работает только при undo=True — включаем при фокусе
    try:
        if not int(event.widget.cget("undo")):
            event.widget.configure(undo=True, autoseparators=True, maxundo=-1)
    except tk.TclError:
        pass


# --------------------------------------------- единый обработчик Ctrl+<клавиша>
def _control_key(event):
    """Ctrl+<клавиша> по keycode — ТОЛЬКО для не-латинских раскладок. На латинице
    возвращает None: там всё делает штатный механизм Tk (виртуальные события) плюс наши
    привязки <<Undo>>/<<Redo>>/<<SelectAll>> (см. enable_hotkeys)."""
    w = event.widget
    platform = w.tk.call("tk", "windowingsystem")
    if event.state & _ALT_MASK.get(platform, 0):
        return None
    keysym = event.keysym.lower()
    if keysym in _LATIN:
        return None
    act = _CYRILLIC.get(keysym) or _KEYCODES.get(platform, {}).get(event.keycode)
    if act is None:
        return None
    if act == "all":
        return _select_all(event)
    if act == "undo":
        return _text_native(w, "<<Undo>>") if _is_text(w) else _undo(event)
    if act == "redo":
        return _text_native(w, "<<Redo>>") if _is_text(w) else _redo(event)
    return _text_native(w, _VIRTUAL[act])  # copy/paste/cut


# ------------------------------------------------------------------- монтаж
def enable_hotkeys(root):
    """Включить горячие клавиши редактирования во всём приложении (один вызов).

    Привязки классовые (bind_class) — действуют на все окна интерпретатора Tk,
    включая Toplevel каждой функции."""
    # 1) Единый обработчик Ctrl+<клавиша> для НЕ-латинских раскладок — по keycode.
    for cls in _ENTRY_CLASSES + ("Text",):
        root.bind_class(cls, "<Control-KeyPress>", _control_key, add="+")
    # 2) Латиница: у полей ввода нет своей отмены/повтора и «выделить всё» — привязываем
    #    к штатным виртуальным событиям (Ctrl+Z/Y/A на латинице их триггерят по умолчанию).
    for cls in _ENTRY_CLASSES:
        root.bind_class(cls, "<Key>", _on_key, add="+")          # снимки для отмены
        root.bind_class(cls, "<<Undo>>", _undo, add="+")
        root.bind_class(cls, "<<Redo>>", _redo, add="+")
        root.bind_class(cls, "<<SelectAll>>", _select_all, add="+")
    # 3) Многострочный Text — включить родную отмену при получении фокуса.
    root.bind_class("Text", "<FocusIn>", _enable_text_undo, add="+")


# Обратная совместимость со старым именем.
enable_cyrillic_clipboard = enable_hotkeys
