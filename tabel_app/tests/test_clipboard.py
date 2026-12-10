"""Горячие клавиши для полей ввода на Windows и Ubuntu."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
import tkinter as tk

from app.core import clipboard


class ClipboardTest(TestCase):
    def test_non_latin_keycodes_follow_platform(self):
        for platform, copy, paste in (("x11", 54, 55), ("win32", 67, 86)):
            with self.subTest(platform=platform):
                widget = Mock()
                widget.tk.call.return_value = platform
                event = SimpleNamespace(widget=widget, state=4, keysym="??", keycode=copy)
                self.assertEqual(clipboard._control_key(event), "break")
                widget.event_generate.assert_called_once_with("<<Copy>>")
                event.keycode = paste
                self.assertEqual(clipboard._control_key(event), "break")
                widget.event_generate.assert_called_with("<<Paste>>")
                event.keysym = "v"
                self.assertIsNone(clipboard._control_key(event))
                event.keysym = "Cyrillic_em"
                event.state |= clipboard._ALT_MASK[platform]
                self.assertIsNone(clipboard._control_key(event))

    def test_cyrillic_copy_paste_and_select_all_in_text(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        source, target = tk.Text(root), tk.Text(root)
        source.pack()
        target.pack()
        root.update()
        source.insert("1.0", "Текст")
        event = SimpleNamespace(widget=source, state=4, keysym="Cyrillic_ef", keycode=0)
        self.assertEqual(clipboard._control_key(event), "break")
        self.assertEqual(source.get("sel.first", "sel.last"), "Текст")
        event.keysym = "Cyrillic_es"
        self.assertEqual(clipboard._control_key(event), "break")
        event.widget = target
        event.keysym = "Cyrillic_em"
        self.assertEqual(clipboard._control_key(event), "break")
        self.assertEqual(target.get("1.0", "end-1c"), "Текст")
