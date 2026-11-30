"""Shapes' own names (QoL 20, user 2026-11-30): sh["own_name"], typed by the user. The Shapes list shows
"<own name> (<kind>)"; rename = right-click → Rename, F2, or a slow second click on the picked row (like Windows'
file lists), a box over the row (Enter / a click elsewhere = kept, Esc = not); Properties' Name box too. Empty or
the automatic name typed = no own name. One undo step; no note changes (engine.shape_key_made leaves it out)."""
import tkinter as tk
from tkinter import ttk

from files.lang import tr
from files.system import double_click_ms
from notes.engine import clean_own_name
from window.notes_wait import never_waits
from window.widgets import REDO_KEYS, TYPING, UNDO_KEYS, menu_click, popup_menu

SLOW_CLICK_MS = double_click_ms()  # (a second click later than a double-click on the picked row = rename)


def own_name(sh):
    """The user's own name for sh, or None."""
    v = sh.get("own_name") if isinstance(sh, dict) else None
    return v if isinstance(v, str) and v else None


def with_own_name(sh, label):
    """label with the shape's own name in front: "Left wing (Custom: Circle)"."""
    own = own_name(sh)
    return tr("names.with_own", name=own, label=label) if own else label


def rename_shapes(app, idxs, typed):
    """Shapes idxs get the typed name (empty / their automatic name = no own name), one undo step. True = changed."""
    new = clean_own_name(typed)
    todo = []
    for i in idxs:
        if not 0 <= i < len(app.shapes):
            continue
        sh = app.shapes[i]
        want = None if new is None or new == app.shape_label(sh, named=False) else new
        if own_name(sh) != want:
            todo.append((sh, want))
    if not todo:
        return False
    app.push_undo(name=tr("names.undo_rename" if any(w for _, w in todo) else "names.undo_clear"))
    for sh, want in todo:
        if want:
            sh["own_name"] = want
        else:
            sh.pop("own_name", None)
    app.shapes_changed()
    app.sync_panel()
    app.schedule_autosave()
    return True


class ShapeListNames:
    """The main window's Shapes list: right-click menu, slow-click / F2 rename box."""

    def __init__(self, app):
        self.app = app
        self.box = None  # (the rename box while typing)
        self._slow = None  # (the timer of a slow second click)
        self._armed = None  # ((row, shape) pressed while it was the only one picked: the wait starts at its let go)
        lb = app.listbox
        lb.bind("<ButtonPress-1>", self.press, add="+")
        lb.bind("<ButtonRelease-1>", self.release, add="+")
        lb.bind("<ButtonPress-3>", self.menu)
        # (any other press or key anywhere calls a waiting slow-click rename off: the box never pops up late and
        # takes the keyboard; the list's own press runs first and starts nothing; hunt 2026-11-30)
        # (never_waits: reads no notes, so a key on a big project never waits for them; release check 2026-11-30)
        app.bind_all("<ButtonPress>", never_waits(self.stop_slow), add="+")
        app.bind_all("<KeyPress>", never_waits(self.stop_slow), add="+")
        # (F2 anywhere in the main window but a text box: the picked shape's row; the toplevel's own bind tag)
        app.bind("<F2>", self.f2, add="+")
        lb.bind("<Configure>", lambda e: self.end(True), add="+")  # (the list resized / redrawn: the box goes)
        lb.bind("<MouseWheel>", lambda e: self.end(True), add="+")
        # (the list scrolled any way (scrollbar, keys, Linux wheel): the box goes too, name kept; hunt 2026-11-30)
        sb = lb.cget("yscrollcommand")
        lb.config(yscrollcommand=lambda a, b: (self.view_moved(), lb.tk.call(*lb.tk.splitlist(sb), a, b)))

    def row_at(self, y):
        """The list row at height y, or None (below the rows)."""
        lb = self.app.listbox
        r = lb.nearest(y)
        box = lb.bbox(r) if r >= 0 else None
        return r if box and box[1] <= y < box[1] + box[3] else None

    def press(self, e):
        """A click on the row that is already the only one picked: renamed after the double-click time unless a
        second click comes (then it's a double-click: jump to the shape)."""
        self.stop_slow()
        self._armed = None
        if menu_click(e):
            return
        r = self.row_at(e.y)
        if r is not None and not e.state & 0x5 and self.app.listbox.curselection() == (r,):
            self._armed = (r, self.row_shape(r))

    def release(self, e):
        """The let go of that press, on the same row: the wait for a second click starts (holding the button longer
        than a double-click no longer opens the box under the held mouse)."""
        armed, self._armed = self._armed, None
        if armed and self.row_at(e.y) == armed[0]:
            self._slow = self.app.after(SLOW_CLICK_MS, lambda: self.slow_rename(*armed))

    def row_shape(self, r):
        rows = self.app.shape_rows()
        i = rows[r][0] if 0 <= r < len(rows) else None
        return self.app.shapes[i] if i is not None and i < len(self.app.shapes) else None

    def slow_rename(self, r, sh):
        """The slow click's rename, only if that row still holds that shape and is still the only one picked."""
        self._slow = None
        if sh is not None and self.row_shape(r) is sh and self.app.listbox.curselection() == (r,):
            self.start(r)

    def view_moved(self):
        box = self.box
        if box is not None and self.app.listbox.yview()[0] != box.top:
            self.end(True)

    def f2(self, e):
        """F2: rename the selected shape (its row; the list's first picked row when the list has the keyboard)."""
        if e.widget.winfo_class() in TYPING:
            return
        app = self.app
        if e.widget is not app.listbox:
            rows = app.shape_rows()
            r = next((r for r, row in enumerate(rows) if app.sel in row), None)
            if r is None:
                return
            self.start(r)
        else:
            self.start()
        return "break"

    def stop_slow(self, e=None):
        if self._slow:
            self.app.after_cancel(self._slow)
            self._slow = None

    def menu(self, e):
        """Right-click on a row (THE CONTROL SCHEME): Rename, Clear the name (only when it has one), Properties… last.
        A row not picked yet is picked alone first, like a file list."""
        app, lb = self.app, self.app.listbox
        self.stop_slow()
        self.end(True)
        r = self.row_at(e.y)
        rows = app.shape_rows()
        if r is None or r >= len(rows):
            return
        if r not in lb.curselection():
            lb.selection_clear(0, "end")
            lb.selection_set(r)
            app.on_list_select(None)
        m = tk.Menu(lb, tearoff=False)
        m.add_command(label=tr("names.rename"), accelerator="F2", command=lambda: self.start(r))
        if own_name(app.shapes[rows[r][0]]):
            m.add_command(label=tr("names.clear"), command=lambda: rename_shapes(app, rows[r][:1], ""))
        from window.properties_window import open_properties
        m.add_separator()  # (Properties… ALWAYS last, after a line, like the piano roll's menus: user 2026-11-30)
        m.add_command(label=tr("names.properties"), accelerator=tr("props.key"), command=lambda: open_properties(app))
        popup_menu(m, lb, e)

    def start(self, r=None):
        """The rename box over row r (None: the first picked row)."""
        self._slow = None
        app, lb = self.app, self.app.listbox
        if self.box is not None:
            return
        if r is None:
            got = lb.curselection()
            if not got:
                return
            r = got[0]
        rows = app.shape_rows()
        if not 0 <= r < len(rows) or rows[r][0] >= len(app.shapes):
            return
        i = rows[r][0]
        sh = app.shapes[i]
        lb.see(r)
        lb.update_idletasks()
        bbox = lb.bbox(r)
        if not bbox:
            return
        x, y, w, h = bbox
        box = self.box = ttk.Entry(lb)
        box.shape = sh
        box.insert(0, own_name(sh) or app.shape_label(sh, named=False))
        box.select_range(0, "end")
        box.icursor("end")
        box.place(x=0, y=y - 3, relwidth=1, height=h + 6)
        box.top = lb.yview()[0]  # (where the list was scrolled: moved = the box goes, view_moved)
        box.focus_set()
        for seq in UNDO_KEYS + REDO_KEYS:  # (Ctrl+Z / Y while typing: nothing to the project, the name kept; hunt)
            box.bind(seq, lambda e: "break")
        box.bind("<Return>", lambda e: (self.end(True), app.roll.focus_set(), "break")[2])
        box.bind("<Escape>", lambda e: (self.end(False), app.roll.focus_set(), "break")[2])
        box.bind("<FocusOut>", lambda e: self.end(True))

    def end(self, keep):
        """The rename box goes; keep = its text is the shape's name now (if the shape is still there)."""
        box, self.box = self.box, None
        if box is None:
            return
        typed = box.get()
        sh = box.shape
        box.destroy()
        if keep:
            app = self.app
            at = next((i for i, s in enumerate(app.shapes) if s is sh), None)
            if at is not None:
                rename_shapes(app, [at], typed)
