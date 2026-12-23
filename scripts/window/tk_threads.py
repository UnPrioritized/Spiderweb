"""Tk objects let go of on another thread (user's freeze 2026-11-19, merge / slice / undo "sometimes"): Python's
garbage collector runs in whatever thread happens to be making objects, so a Tk variable / image / font caught in
a reference cycle can be deleted inside the notes thread. Its __del__ calls Tk, which hands the call to Tk's thread
and waits; Tk's thread was waiting for the notes thread (App.notes_made's join) = both wait for ever. Here those
__del__s, on any thread but Tk's, only note the object down; Tk's thread lets it go at its next callback
(notes_wait._call -> tidy). Pillow's ImageTk.PhotoImage has the same __del__: wrapped too (wrap_pillow, also
called when speed.pillow() first imports Pillow).

The same goes for a function Windows calls in the middle of a Tk call (a file dragged over the window: dropfiles):
the collector running inside it called Tk there, tkinter lost its thread state and the next Tk callback ended the
program (2026-12-23, seen in the test windows). Such functions are named with called_by_windows; a __del__ under
one is held back like another thread's."""

import collections
import sys
import threading
import tkinter as tk
from tkinter import font as tkfont

_main = threading.main_thread()
_owed = collections.deque()  # (the class's own __del__, the object): appended by other threads, emptied on Tk's
_outside = set()  # (the code of the functions Windows calls mid Tk call: called_by_windows)


def called_by_windows(*fns):
    """fns are called by Windows itself, maybe in the middle of a Tk call: no Tk object is deleted inside them."""
    _outside.update(f.__code__ for f in fns)


def _in_windows_call():
    f = sys._getframe(2) if _outside else None
    while f is not None:
        if f.f_code in _outside:
            return True
        f = f.f_back
    return False


def _later(orig):
    def __del__(self):
        if threading.current_thread() is _main and not _in_windows_call():
            orig(self)
        else:  # (kept alive until Tk's thread runs it: Python calls __del__ only once, so it's run by hand there)
            _owed.append((orig, self))
    __del__.__doc__ = orig.__doc__
    __del__._tk_threads = True
    return __del__


def _wrap(classes):
    for cls in classes:
        orig = cls.__dict__.get("__del__")
        if orig is not None and not getattr(orig, "_tk_threads", False):
            cls.__del__ = _later(orig)


def wrap_pillow():
    """Pillow's ImageTk.PhotoImage / BitmapImage have their own __del__ calling Tk (same freeze). Only does
    something once Pillow's ImageTk is loaded (files/speed.pillow calls this after importing it)."""
    mod = sys.modules.get("PIL.ImageTk")
    if mod is not None:
        _wrap([c for c in (getattr(mod, "PhotoImage", None), getattr(mod, "BitmapImage", None)) if c])


def install():
    """Called once by App (before its notes thread first runs)."""
    _wrap((tk.Variable, tk.Image, tkfont.Font))
    wrap_pillow()


def tidy():
    """On Tk's thread: the objects held back (other threads, functions Windows calls), deleted now."""
    while _owed:
        orig, obj = _owed.popleft()
        try:
            orig(obj)
        except Exception:  # noqa: BLE001 (window closed meanwhile: nothing left to delete in Tk)
            pass
