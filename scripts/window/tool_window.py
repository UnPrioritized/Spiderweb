"""What the Claw machine, Strum and Chop windows share: a window that changes the selected shapes' notes through
pages of theirs (sh["fx"], notes/fx.py), shown live on the piano roll. A row on top: one tab per page of this tool
(numbered by its place among all the shape's pages) and "+", picked when the window opens: a new page, added as
soon as a setting changes (user, 2026-10-06). Accept keeps the change (one undo step), X / Esc puts the notes back,
Reset sets the page back to "does nothing". The main window can be used while it's open: the window follows the
selection, and before anything else changes there, the change being tried out is kept as its own undo step
(settle). Also the round Knob both use."""

import json
import math
import time
import tkinter as tk
from tkinter import ttk

from files.lang import tr
from notes.fx import copied, is_page, pages
from notes.recolour import clean_recolour, page_added, page_removed
from notes.sliced import steps_kept
from window import look
from window.default_pin import DefaultPin
from window.edit_line import page_tab
from window.widgets import REDO_KEYS, UNDO_KEYS, LocalUndo, Tooltip, fit_screen, greyed_why, placed, wheel_ready, wheel_turns

NEW = "new"


def page_place_added(sh, n_pages):
    """Sets sh's colour order for a new page after its n_pages pages. Changes sh."""
    rc = clean_recolour(sh.get("recolour"))
    if rc:
        new = page_added(rc, n_pages)
        if new != rc:
            sh["recolour"] = dict(sh["recolour"], **({"order": new["order"]} if "order" in new else {}))
            if "order" not in new:
                sh["recolour"].pop("order", None)


def page_place_gone(sh, j, n_pages):
    """Takes page j (of n_pages) out of sh's colour order. Changes sh."""
    rc = clean_recolour(sh.get("recolour"))
    if rc:
        new = page_removed(rc, j, n_pages)
        if new != rc:
            sh["recolour"] = dict(sh["recolour"], **({"order": new["order"]} if "order" in new else {}))
            if "order" not in new:
                sh["recolour"].pop("order", None)


def put_colours(shapes, rcs):
    """rcs maps shape index to its Recolour (None removes it)."""
    for i, r in rcs.items():
        if i < len(shapes):
            if r:
                shapes[i]["recolour"] = r
            else:
                shapes[i].pop("recolour", None)
def _same_kind(d, x):
    """Is x the same kind of value as the program's default d?"""
    if d is None:
        return True
    if isinstance(d, bool):
        return isinstance(x, bool)
    if isinstance(d, (int, float)):
        return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    return isinstance(x, type(d))


TOOL_WINDOWS = ("claw_window", "strum_window", "chop_window", "trim_window", "path_window")
TAB_STYLE = "ToolTab.Toolbutton"  # text centred (the + sat at the left otherwise)

ORANGE = look.KNOB_ORANGE
GREEN = look.KNOB_GREEN


class Knob(tk.Canvas):
    """Round dial from -100 to 100 (0 = straight up). Drag, wheel, arrows or right button turn it; middle-click = 0.
    Calls changed(value, done) on each turn and pressed(knob) when one starts; on(False) greys it."""

    TURN = 180  # degrees each way
    STICK = 10  # pixels of drag that stay at 0

    def __init__(self, parent, scale, changed, color=ORANGE, size=44, pressed=None):
        self.size = size = round(size * scale)
        super().__init__(parent, width=size, height=size, highlightthickness=0, takefocus=True,
                         background=ttk.Style().lookup("TFrame", "background") or "#f0f0f0")
        self.value, self.changed, self.drag, self.color, self.enabled = 0.0, changed, None, color, True
        self._wheel = True  # read by widgets.wheel_widget: the wheel turns it once clicked
        self.mark_changed = self.draw  # called by widgets.took when the mark moves
        self.pressed = pressed
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", self.move)
        self.bind("<ButtonRelease-1>", lambda e: self.release())
        self.bind("<ButtonPress-2>", lambda e: self.turn_to(0, True))  # also when greyed out
        self.pointing = False  # right button is turning it; False again when called off (Ctrl+Z)
        self.bind("<ButtonPress-3>", self.point_press)
        self.bind("<B3-Motion>", lambda e: self.pointing and self.point(e))
        self.bind("<ButtonRelease-3>", lambda e: self.point_release())
        self.bind("<MouseWheel>", self.wheel)
        for key, d in (("Up", 1), ("Right", 1), ("Down", -1), ("Left", -1)):
            self.bind(f"<{key}>", lambda e, d=d: self.step(d * (1 if e.state & 1 else 5)))
        self.bind("<FocusIn>", lambda e: self.draw())
        self.bind("<FocusOut>", lambda e: self.draw())
        self.draw()

    def set(self, value):
        self.value = value
        self.draw()

    def on(self, enabled):
        if enabled != self.enabled:
            self.enabled = enabled
            self.config(takefocus=enabled)
            self.draw()

    def draw(self):
        self.delete("all")
        s, m = self.size, max(3, self.size // 9)
        ring = look.KNOB_RING_FOCUS if wheel_ready(self) else look.KNOB_RING  # lit = the wheel turns it
        self.create_oval(m, m, s - m, s - m, outline=ring, width=max(2, m // 2))
        if self.value:
            self.create_arc(m, m, s - m, s - m, start=90, extent=-self.value / 100 * self.TURN, style="arc",
                            outline=self.color if self.enabled else look.KNOB_RING_OFF, width=max(2, m // 2))
        c, r = s / 2, s / 2 - m * 1.8
        a = math.radians(90 - self.value / 100 * self.TURN)
        self.create_oval(c - r, c - r, c + r, c + r, fill=look.KNOB_BODY if self.enabled else look.KNOB_BODY_OFF, outline="")
        self.create_line(c, c, c + r * math.cos(a), c - r * math.sin(a), fill=look.KNOB_POINTER, width=2)

    def held(self):
        """Is the left or right mouse button turning it?"""
        return bool(self.drag or self.pointing)

    def call_off(self):
        """Ends the turn: the held mouse turns nothing more (Ctrl+Z while held)."""
        self.drag, self.pointing = None, False

    def wheel(self, e):
        """Turns it once clicked (widgets.wheel_ready); else, or when greyed, the window under it scrolls."""
        if not wheel_ready(self) or not self.enabled:
            return None
        if wheel_turns(self, e):
            self.step(5 if e.delta > 0 else -5)
        return "break"

    def step(self, d):
        if self.enabled:
            v = self.value + d
            self.turn_to(0 if v * self.value < 0 else v)

    def point(self, e):
        """Right button: point the dial at the mouse."""
        if not self.enabled:
            return
        self.focus_set()
        c = self.size / 2
        if (e.x - c) ** 2 + (e.y - c) ** 2 > 4:  # no direction at the middle
            self.turn_to(math.degrees(math.atan2(e.x - c, c - e.y)) / self.TURN * 100)

    def point_press(self, e):
        if self.enabled and self.pressed and not self.held():
            self.pressed(self)
        self.pointing = self.enabled
        self.point(e)

    def point_release(self):
        if self.pointing:
            self.pointing = False
            self.changed(self.value, True)

    def press(self, e):
        if not self.enabled:
            return
        self.focus_set()
        if self.pressed and not self.held():
            self.pressed(self)
        self.drag = (e.y,self.value + math.copysign(self.STICK, self.value) if self.value else 0.0)

    def move(self, e):
        if self.drag:  # raw value: STICK extra on each side of 0
            y, r = self.drag
            r = max(-100.0 - self.STICK, min(100.0 + self.STICK, r + (y - e.y) * (0.2 if e.state & 1 else 1)))
            self.drag = (e.y, r)
            self.turn_to(0 if abs(r) <= self.STICK else r - math.copysign(self.STICK, r))

    def release(self):
        if self.drag:
            self.drag = None
            self.changed(self.value, True)

    def turn_to(self, value, done=False):
        value = round(max(-100.0, min(100.0, value)), 1)
        if value != self.value:
            self.set(value)
            self.changed(value, done)
        elif done:
            self.changed(value, True)


class ThinBar(tk.Canvas):
    """Thin sideways scrollbar: drag the bar or click beside it. scroll = the widget's xview; set = its
    xscrollcommand."""

    def __init__(self, parent, scroll, scale):
        super().__init__(parent, width=1, height=max(5, round(6 * scale)), highlightthickness=0, borderwidth=0,
                         background=look.TAB_TROUGH)
        self.scroll, self.lo, self.hi, self.drag = scroll, 0.0, 1.0, None
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", self.move)
        self.bind("<ButtonRelease-1>", lambda e: (setattr(self, "drag", None), self.draw()))
        self.bind("<Configure>", lambda e: self.draw())

    def set(self, lo, hi):
        self.lo, self.hi = float(lo), float(hi)
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        self.create_rectangle(self.lo * w, 0, self.hi * w, h, outline="",
                              fill=look.TAB_THUMB_HELD if self.drag else look.TAB_THUMB)

    def press(self, e):
        f = e.x / max(1, self.winfo_width())
        if self.lo <= f <= self.hi:
            self.drag = (e.x, self.lo)
            self.draw()
        else:
            self.scroll("scroll", -1 if f < self.lo else 1, "pages")

    def move(self, e):
        if self.drag:
            x, lo = self.drag
            self.scroll("moveto", lo + (e.x - x) / max(1, self.winfo_width()))


class ToolWindow(DefaultPin, tk.Toplevel):
    """Shared base of the note tool windows. Subclasses set KEY, DEFAULTS, ATTR, POS and define clean(settings),
    build(box) (row 0 is taken) and show(); put(key, value, done) = a setting changed."""

    KEY, ATTR, POS, DEFAULTS = "", "", "", {}
    notes_pass = True  # clicks and keys don't wait for background notes (notes_wait.pass_window)
    LEFT_OUT = ()  # settings never saved as a default: ones placed on the piano roll

    # ---- the user's own default ("use as default" pin, window/default_pin.py; user 2026-11-23): what a NEW page
    # ("+" tab, or the window opening) starts with the user's default; pages made before keep theirs; Reset = does
    # nothing.

    @classmethod
    def clean_saved(cls, v):
        """A saved page's settings: only this tool's, each of the program default's kind (clean() makes them valid when
        used)."""
        if not isinstance(v, dict):
            return None
        out = {k: v[k] for k, d in cls.DEFAULTS.items()
               if k in v and k not in cls.LEFT_OUT and _same_kind(d, v[k])}
        return cls.checked(out) or None

    TEST_PAGES = ({},)  # settings that make a page act, so checked() sees each one

    @classmethod
    def checked(cls, out):
        """Each saved setting through the tool's clean(): a changed value is replaced by its cleaned one; a value
        clean() never shows back is kept only if it is the program's default or window-only."""
        def cleaned(cfg):
            try:
                return cls.clean(cls, cfg)  # clean() never reads self
            except Exception:  # a value clean() can't read counts as none
                return None
        seen = set()
        for base in cls.TEST_PAGES:
            got = cleaned(dict(cls.DEFAULTS, **base))
            seen |= set(got or ())
        good = {}
        for k, v in out.items():
            for base in ({},) + tuple(cls.TEST_PAGES):
                got = cleaned(dict(cls.DEFAULTS, **dict(base, **{k: v})))
                if got and k in got:
                    good[k] = got[k]
                    break
            else:
                if k not in seen or v == cls.DEFAULTS[k]:
                    good[k] = v
        return good

    @classmethod
    def default_title(cls):
        return tr(f"{cls.KEY}.window_title")

    @classmethod
    def editor_class(cls):
        return page_editor(cls)

    @classmethod
    def program_default(cls):
        return {k: v for k, v in copied(dict(cls.DEFAULTS)).items() if k not in cls.LEFT_OUT}  # as default_now

    def start_cfg(self):
        """What a new page starts with: the user's default, else the program's."""
        return dict(self.DEFAULTS, **copied(self.saved_default() or {}))

    def can_save_default(self):
        return True

    def default_now(self):
        self.catch_up()
        return {k: v for k, v in copied(self.cfg).items() if k in self.DEFAULTS and k not in self.LEFT_OUT}

    def accept_row(self, row, text):
        """The pin and Accept at the right of the bottom row."""
        right = ttk.Frame(row)
        right.pack(side="right")
        self.pin_row(right)
        ttk.Button(right, text=text, command=self.accept).pack(side="left")

    def pick_targets(self):
        return sorted(self.app.note_tool_sels())  # not pictures

    @classmethod
    def open(cls, app):
        if not app.note_tool_sels():  # pictures take no note tools
            return
        for attr in TOOL_WINDOWS:  # user: one at a time; another open one keeps its changes
            other = getattr(app, attr, None)
            if attr != cls.ATTR and other:
                other.accept()
        w = getattr(app, cls.ATTR)
        if w:
            w.lift()
        else:
            w = cls(app)
            setattr(app, cls.ATTR, w)
        w.focus_set()

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title(tr(f"{self.KEY}.window_title"))
        self.transient(app)
        self.resizable(False, False)
        if placed(self, getattr(app, self.POS)):  # not off every screen
            self.geometry(placed(self, getattr(app, self.POS)))
        fit_screen(self)  # once made: whole on the screen
        self.cfg = self.start_cfg()
        self.at = None  # page shown: {shape number: its place in fx}; None = "+" (a new page)
        self.late, self.took = None, 0.0  # late = the delayed preview call; took = seconds the last preview took
        box = ttk.Frame(self, padding=10)
        box.pack(fill="both", expand=True)
        top = ttk.Frame(box)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        head = ttk.Frame(top)
        head.pack(fill="x")
        self.what = ttk.Label(head, text="", foreground=look.HINT)
        self.what.pack(side="left")
        self.build_tabs(top, head)
        from window.edit_line import EditLine  # the "Hidden while you edit this one" line and Preview all
        self.edit_line = EditLine(top, app, "fx", None, order=False)
        self.build(box)
        self.targets = []
        self.undo = LocalUndo(self, self.undo_state, self.put_state, main=app.last_step)
        self.turning = None  # a knob held: (knob, window state at the press, undo steps then)
        for k in UNDO_KEYS + REDO_KEYS:  # replaces LocalUndo's keys; a held knob is handled first
            self.bind(k, lambda e, d=-1 if k in UNDO_KEYS else 1: (self.undo_key(d), "break")[1])
        self.bind("<Control-Key>", lambda e: "break")  # piano roll's shortcuts wait until it's closed
        self.bind("<F1>", lambda e: (app.open_help(self.KEY), "break")[1])
        self.bind("<Escape>", lambda e: self.cancel())
        self.bind("<Return>", lambda e: self.accept())
        self.bind("<Configure>", self.remember, add="+")
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.retarget()
        if not self.editing_default:
            self.after_idle(lambda: app.tips.show(self.KEY, parent=self))
            if self.saved_default() is not None and not self.has_pages():  # a saved default: preview at once, as Chop
            # does on unchopped shapes (user 2026-11-23)
                self.preview()

    def knob_pressed(self, knob):
        """A knob's turn starts: saved for Ctrl+Z while it's held."""
        self.catch_up()
        self.undo.key = None  # the turn is its own undo step, not part of the wheel steps before it
        self.turning = (knob, self.undo_state(), list(self.undo.states), self.undo.at)

    def undo_key(self, d):
        """Ctrl+Z / Ctrl+Y (d -1 / 1). While a knob is held, Ctrl+Z restores the state at its press (no step); Ctrl+Y
        does nothing."""
        t, self.turning = self.turning, None
        if t and t[0].held():
            if d < 0:
                knob, state, states, at = t
                knob.call_off()
                if self.late:
                    self.after_cancel(self.late)
                    self.late = None
                self.undo.states, self.undo.at, self.undo.key = states, at, None
                self.put_state(state)
            else:
                self.turning = t
            return
        self.undo.press_key(d)

    def ppq_changed(self):
        """PPQ changed: redraw, so tick numbers show it."""
        self.show()

    def build(self, box):
        raise NotImplementedError

    def show(self):
        raise NotImplementedError

    def clean(self, cfg):
        raise NotImplementedError

    # ---- the pages

    def build_tabs(self, parent, head):
        """The tab row, whole window wide; On goes on head. Each tab has a × that removes its page (user: no Remove page
        button). Tabs scroll sideways once they don't fit, so the window never grows (user)."""
        ttk.Style().configure(TAB_STYLE, anchor="center")
        self.on = tk.BooleanVar(value=True)
        self.on_box = ttk.Checkbutton(head, text=tr("tool_window.on"), variable=self.on, command=self.on_off)
        self.on_box.pack(side="right")
        Tooltip(self.on_box, tr("tool_window.tip_on"))
        greyed_why(self.on_box, tr("tool_window.why_on"))  # the + tab: no page to switch yet
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(6, 0))
        self.strip = ttk.Frame(row)
        self.strip.pack(side="left", fill="x", expand=True)
        self.tab_view = tk.Canvas(self.strip, width=1, height=1, highlightthickness=0, borderwidth=0,
                                  background=ttk.Style().lookup("TFrame", "background") or "#f0f0f0")
        self.tab_view.pack(fill="x")
        self.tab_bar = ThinBar(self.strip, self.tab_view.xview, self.app.scale)
        self.tab_view.config(xscrollcommand=self.tab_bar.set)
        self.tabs = ttk.Frame(self.tab_view)
        self.tab_view.create_window(0, 0, window=self.tabs, anchor="nw")
        for w in (self.tabs, self.tab_view):
            w.bind("<Configure>", lambda e: self.fit_tabs())
            self.wheel(w)
        self.tab = tk.StringVar(value=NEW)
        self.differ = ttk.Label(row, text=tr("tool_window.differ"), foreground=look.HINT)
        self.shown_tabs = None
        self.tab_buttons = []

    def wheel(self, w):
        """The mouse wheel over the tabs scrolls them sideways."""
        w.bind("<MouseWheel>", lambda e: self.tab_view.xview_scroll(-1 if e.delta > 0 else 1, "units"))

    def fit_tabs(self):
        """The scrollbar shows only while the tabs are wider than their room."""
        v = self.tab_view
        w, h = self.tabs.winfo_reqwidth(), self.tabs.winfo_reqheight()
        if int(v.cget("height")) != h:
            v.config(height=h)
        v.config(scrollregion=(0, 0, w, h))
        if w > v.winfo_width() > 1:
            if not self.tab_bar.winfo_manager():
                self.tab_bar.pack(fill="x", pady=(2, 0))
        elif self.tab_bar.winfo_manager():
            self.tab_bar.pack_forget()
            v.xview_moveto(0)

    def see_tab(self):
        """The picked tab scrolled into view."""
        if not self.winfo_exists():
            return
        b = next((w for w in self.tab_buttons if str(w.cget("value")) == self.tab.get()), None)
        whole = self.tabs.winfo_reqwidth()
        if b is None or whole <= 0:
            return
        v = self.tab_view
        left, room = v.canvasx(0), v.winfo_width()
        row = self.tabs.winfo_children()
        end = row[row.index(b) + 1] if b is not row[-1] else b  # its × counts as the end
        x0, x1 = b.winfo_x(), end.winfo_x() + end.winfo_width()
        if x0 < left:
            v.xview_moveto(x0 / whole)
        elif x1 > left + room:
            v.xview_moveto((x1 - room) / whole)

    def first_fx(self):
        """The first selected shape's steps (its pages are the tabs)."""
        return (self.app.shapes[self.targets[0]].get("fx") or []) if self.targets else []

    def same(self):
        """Do all selected shapes have the same steps? Else only + can be picked."""
        fx = [json.dumps(self.alike(self.app.shapes[i].get("fx") or [])) for i in self.targets]
        return len(set(fx)) <= 1

    def alike(self, fx):
        """The steps as compared by same(); a window can ignore its own settings here."""
        return fx

    def page_cfg(self, i, cfg):
        """The page's settings for shape i (the same for all, unless a window overrides this)."""
        return cfg

    def order_text(self, fx):
        """Every step of a shape in order, for the tabs' tooltip."""
        parts, n = [], 0
        for st in fx:
            if is_page(st):
                n += 1
                parts.append(page_tab(st, n) + (tr("tool_window.off_mark") if st.get("off") else ""))
            elif st["tool"] == "turn":
                parts.append(tr("tool_window.turn_cw" if st["deg"] > 0 else "tool_window.turn_ccw",
                                deg=f"{round(abs(st['deg']), 1):g}"))
            else:
                parts.append(tr(f"tool_window.{st['tool']}" + (f"_{st['axis']}" if st["tool"] == "flip" else "")))
        return tr("tool_window.order", steps=" → ".join(parts))

    def sync_tabs(self):
        """Shows the first shape's pages of this tool when all selected shapes match."""
        fx = self.first_fx() if self.same() else []
        tabs = []
        n = 0
        for k, st in enumerate(fx):
            if is_page(st):
                n += 1
                if st["tool"] == self.KEY:
                    tabs.append((k, page_tab(st, n), st.get("off", False)))
        if self.at is None:
            self.tab.set(NEW)
        else:
            self.tab.set(str(self.at[self.targets[0]]))
        shown = (tabs, self.order_text(fx), self.same())
        if shown != self.shown_tabs:
            self.shown_tabs = shown
            for w in self.tabs.winfo_children():
                w.destroy()
            self.tab_buttons = []  # tabs only, without their ×
            for k, text, off in tabs:
                b = ttk.Radiobutton(self.tabs, text=text + (tr("tool_window.off_mark") if off else ""),
                                    variable=self.tab, value=str(k), style=TAB_STYLE,
                                    command=lambda k=k: self.pick_page(k))
                b.pack(side="left")
                b.bind("<ButtonPress-3>", lambda e, k=k: self.page_menu(e, k))
                Tooltip(b, shown[1])
                self.wheel(b)
                self.tab_buttons.append(b)
                x = ttk.Label(self.tabs, text="×", foreground=look.CLOSE, cursor="hand2", padding=(2, 0, 6, 0))
                x.pack(side="left")
                x.bind("<Enter>", lambda e, x=x: x.config(foreground=look.CLOSE_HOT))
                x.bind("<Leave>", lambda e, x=x: x.config(foreground=look.CLOSE))
                x.bind("<ButtonRelease-1>", lambda e, k=k: self.remove_tab(e, k))
                Tooltip(x, tr("tool_window.tip_remove"))
                self.wheel(x)
            b = ttk.Radiobutton(self.tabs, text="+", variable=self.tab, value=NEW, style=TAB_STYLE, width=3,
                                command=self.new_page)
            b.pack(side="left")
            self.tab_buttons.append(b)
            Tooltip(b, tr("tool_window.tip_new") + ("\n\n" + shown[1] if fx else ""))
            self.wheel(b)
            if self.same():
                self.differ.pack_forget()
            else:
                self.differ.pack(side="left", after=self.strip)
        self.after_idle(lambda: (self.fit_tabs(), self.see_tab()) if self.winfo_exists() else None)
        page = self.page_step()
        self.on_box.state(["!disabled"] if page else ["disabled"])
        if self.on.get() != (not (page or {}).get("off", False)):
            self.on.set(not (page or {}).get("off", False))

    def page_step(self, i=None):
        """Shape i's page shown (default: the first target), or None ("+")."""
        if self.at is None or not self.targets:
            return None
        i = self.targets[0] if i is None else i
        fx = self.app.shapes[i].get("fx") or []
        k = self.at.get(i)
        return fx[k] if k is not None and k < len(fx) else None

    def pick_page(self, k):
        """A tab clicked: its page shows and changes from now on, on every selected shape."""
        self.catch_up()
        self.app.colour_edit_leave("fx", keep=("fx", k))
        self.at = {i: k for i in self.targets}
        st = self.page_step()
        self.cfg = dict(self.DEFAULTS, **copied(st.get("cfg") or {}))
        self.show()
        self.sync_tabs()
        self.keep_page()

    def new_page(self):
        """"+": the settings start from the defaults (the user's own if saved); the page is added once one changes."""
        self.catch_up()
        self.app.colour_edit_leave("fx")
        self.at = None
        self.cfg = self.start_cfg()
        self.show()
        self.sync_tabs()
        self.keep_page()

    def keep_page(self):
        """Ctrl+Z goes back from the page picked now; picking a page is no undo step."""
        u = self.undo
        if json.loads(u.states[u.at])["fx"] == json.loads(self.undo_state())["fx"]:
            u.states[u.at] = self.undo_state()

    def page_menu(self, e, k):
        self.pick_page(k)
        m = tk.Menu(self, tearoff=0)
        off = self.page_step().get("off", False)
        m.add_command(label=tr("tool_window.turn_on") if off else tr("tool_window.turn_off"), command=self.flip_on)
        m.add_command(label=tr("tool_window.remove"), command=self.remove_page)
        m.tk_popup(e.x_root, e.y_root)

    def flip_on(self):
        self.on.set(not self.on.get())
        self.on_off()

    def on_off(self):
        """The On tick: switches the page shown on or off (kept, idle while off)."""
        if self.at is None:
            return
        self.change_steps(lambda fx, k: fx[:k] + [dict({a: b for a, b in fx[k].items() if a != "off"},
                                                       **({} if self.on.get() else {"off": True}))] + fx[k + 1:])
        self.undo.mark()

    def remove_tab(self, e, k):
        """A tab's × clicked and let go on it: that page is removed."""
        if 0 <= e.x < e.widget.winfo_width() and 0 <= e.y < e.widget.winfo_height():
            self.pick_page(k)
            self.remove_page()

    def remove_page(self):
        """Remove: takes the page shown off the selected shapes; "+" is picked after."""
        if self.at is None:
            return
        for i in self.targets:  # also its place in the colour effects' order
            sh = self.app.shapes[i]
            fx = sh.get("fx") or []
            k = self.at[i]
            if k < len(fx) and is_page(fx[k]):
                page_place_gone(sh, len(pages(fx[:k])), len(pages(fx)))
        self.change_steps(lambda fx, k: fx[:k] + fx[k + 1:])
        self.at = None
        self.cfg = self.start_cfg()
        self.show()
        self.sync_tabs()
        self.undo.mark()

    def change_steps(self, fn):
        """Each selected shape's steps become fn(steps, place of the page shown), then shown on the piano roll."""
        self.app.colour_edit_leave()  # a page change ends a colour step being edited, so the page shows
        for i in self.targets:
            sh = self.app.shapes[i]
            fx = fn(copied(sh.get("fx") or []), self.at[i])
            self.put_fx(sh, fx)
        self.now = self.settings()
        self.app.shapes_changed()  # big projects: in the background, preview
        self.sync_tabs()

    @staticmethod
    def put_fx(sh, fx):
        """sh's steps set to fx; steps before the first page are dropped, except on a piece whose notes come from its
        whole's pages (its own flips / turns; user 2026-10-07); none left: no "fx"."""
        while fx and not is_page(fx[0]) and not steps_kept(sh):
            fx = fx[1:]
        if fx:
            sh["fx"] = fx
        else:
            sh.pop("fx", None)

    def settings(self):
        """The selected shapes' steps, by shape number."""
        return {i: self.app.shapes[i].get("fx") for i in self.targets if i < len(self.app.shapes)}

    def colour_orders(self):
        """The selected shapes' Recolour, by shape number."""
        return {i: self.app.shapes[i].get("recolour") for i in self.targets if i < len(self.app.shapes)}

    def undo_state(self):
        """Ctrl+Z snapshot: page shown, its settings, every selected shape's steps and Recolour."""
        return json.dumps({"at": self.at, "cfg": self.cfg, "fx": self.settings(), "rc": self.colour_orders()},
                          sort_keys=True)

    def put_state(self, state):
        self.app.colour_edit_leave()  # ends a colour step being edited
        s = json.loads(state)
        self.at = {int(i): k for i, k in s["at"].items()} if s["at"] is not None else None
        self.cfg = s["cfg"]
        for i, fx in s["fx"].items():
            sh = self.app.shapes[int(i)]
            if fx:
                sh["fx"] = fx
            else:
                sh.pop("fx", None)
        put_colours(self.app.shapes, {int(i): r for i, r in (s.get("rc") or {}).items()})
        self.now = self.settings()
        self.show()
        self.sync_tabs()
        self.app.shapes_changed()  # big projects: in the background, preview

    def retarget(self):
        """Works on the selected shapes, on a new page ("+")."""
        app = self.app
        self.targets = self.pick_targets()
        self.saved_sel = app.sel_state()
        self.before = self.now = self.settings()  # before: put back by X / Esc; now: as this window last left them
        self.before_rc = self.colour_orders()
        self.at = None
        self.cfg = self.start_cfg()
        n = len(self.targets)
        self.what.config(text="" if self.editing_default else tr(f"{self.KEY}.nothing") if not n else
                         tr(f"{self.KEY}.n_shapes", n=n) if n > 1 else
                         tr(f"{self.KEY}.shape", shape_label=app.shape_label(app.shapes[self.targets[0]])))
        self.show()
        self.sync_tabs()
        self.undo.reset()

    def has_pages(self):
        """Do the selected shapes already have pages of this tool?"""
        return any(st["tool"] == self.KEY for i in self.targets for st in pages(self.app.shapes[i].get("fx")))

    def sync(self):
        """The main window changed the selection or the shapes."""
        at, now = self.at, self.now
        if self.pick_targets() != self.targets:
            self.settle()
            at = None
        elif self.settings() == self.now:
            return
        self.retarget()
        k = next(iter(at.values())) if at and len(set(at.values())) == 1 else None
        if k is not None and self.same() and all(
                i in at and (now.get(i) or [])[k:k + 1] == (self.app.shapes[i].get("fx") or [])[k:k + 1] != []
                for i in self.targets):
            self.pick_page(k)  # the page shown is still there, the same: it stays picked (user)

    def pending(self):
        """Is there a change tried here that settle would keep?"""
        self.catch_up()
        return self.now != self.before and self.settings() == self.now

    def put_back(self, saved):
        """Puts the pages back as before the change tried here, on saved (a copy of the shapes)."""
        for i, fx in self.before.items():
            if i >= len(saved):
                continue
            if fx:
                saved[i]["fx"] = fx
            else:
                saved[i].pop("fx", None)
        put_colours(saved, self.before_rc)

    def settle(self, also=()):
        """Keeps the change tried so far as its own undo step (X / Esc then puts back only later changes); also: the
        other windows' tries, kept in the same step."""
        if self.pending():
            # takes back only the steps tried here; a shape moved on the piano roll meanwhile keeps its own
            saved = json.loads(json.dumps(self.app.shapes))
            for w in (self, *also):
                w.put_back(saved)
            sel = self.saved_sel
            self.saved_sel, self.before = self.app.sel_state(), self.now
            self.before_rc = self.colour_orders()
            self.app.add_undo_step(json.dumps(saved), tr(f"{self.KEY}.step"), sel)
            self.undo.seen()  # a step made after it on the piano roll is undone first

    def put(self, key, value, done=True):
        """A setting changed: show it on the piano roll."""
        self.cfg[key] = value
        self.show()
        self.preview(done)
        self.undo.mark(key, end=done)

    def preview(self, now=True):
        """Shows the settings on the piano roll ("+" adds a new page); a slow drag only moves the window until the mouse
        rests."""
        if self.late:
            self.after_cancel(self.late)
            self.late = None
        if not now and self.took > 0.15:
            self.late = self.after(250, self.preview)
            return
        started = time.perf_counter()
        cl = self.clean(self.cfg)
        cl = dict(cl) if cl else None
        if self.at is None:
            if cl is None or not self.targets:  # a new page changing nothing isn't added
                return
            self.app.colour_edit_leave()  # ends a colour step being edited, so the new page shows
            self.at = {}
            for i in self.targets:
                sh = self.app.shapes[i]
                fx = copied(sh.get("fx") or [])
                self.at[i] = len(fx)
                page_place_added(sh, len(pages(fx)))  # also its place in the colour effects' order
                sh["fx"] = fx + [{"tool": self.KEY, "cfg": self.page_cfg(i, cl)}]
        else:
            for i in self.targets:
                sh = self.app.shapes[i]
                fx = copied(sh.get("fx") or [])
                k = self.at[i]
                fx[k] = dict(fx[k], cfg=self.page_cfg(i, cl))  # None = changes nothing yet: dropped on close
                sh["fx"] = fx
            # the steps after the page being edited are skipped until the user leaves it; pages at different places:
            # none skipped
            ks = set(self.at.values())
            self.app.colour_edit_set(("fx", ks.pop()) if len(ks) == 1 else None)
        self.now = self.settings()
        self.sync_tabs()
        app = self.app
        app.shapes_changed()  # big projects: the notes are made in the background; the window keeps answering
        app.update_idletasks()  # the piano roll is redrawn now, so the time counts it
        self.took = time.perf_counter() - started
        if app._bg_notes:  # includes the background note making
            self.took = max(self.took, app._make_time + app._mask_time)

    def catch_up(self):
        """Runs a preview left for later, now."""
        if self.late:
            self.preview()

    def tidy(self):
        """Drops pages doing nothing (the selected shapes' notes stay the same)."""
        for i in self.targets:
            if i < len(self.app.shapes):
                sh = self.app.shapes[i]
                fx = sh.get("fx") or []
                if any(is_page(st) and not st.get("cfg") for st in fx):
                    ps = pages(fx)
                    n = len(ps)
                    for j in reversed([j for j, st in enumerate(ps) if not st.get("cfg")]):
                        page_place_gone(sh, j, n)  # also their places in the colour effects' order
                        n -= 1
                    self.put_fx(sh, [st for st in fx if not is_page(st) or st.get("cfg")])
        self.now = self.settings()

    def reset(self):
        self.cfg = dict(self.DEFAULTS)
        self.show()
        self.preview()
        self.undo.mark()

    def accept(self):
        self.catch_up()
        self.tidy()
        self.settle()
        self.close()

    def cancel(self):
        app = self.app
        if self.late:
            self.after_cancel(self.late)
            self.late = None
        for i, fx in self.before.items():
            if fx:
                app.shapes[i]["fx"] = fx
            else:
                app.shapes[i].pop("fx", None)
        put_colours(app.shapes, self.before_rc)
        app.colour_edit_drop("fx")  # a page being edited goes whole again
        app.shapes_changed()
        self.close()

    def remember(self, e):
        if e.widget is self:
            setattr(self.app, self.POS, f"+{self.winfo_x()}+{self.winfo_y()}")

    def drop_jobs(self):
        """Cancels this window's pending timers, so none calls a freed command or a new window's."""
        mine, todo = set(), [self]
        while todo:
            w = todo.pop()
            mine.update(getattr(w, "_tclCommands", None) or ())
            todo.extend(w.winfo_children())
        for job in self.tk.splitlist(self.tk.call("after", "info")):
            try:
                # the job's first word is its command (text, tuple or Tcl object)
                script = self.tk.splitlist(self.tk.splitlist(self.tk.call("after", "info", job))[0])
            except tk.TclError:
                continue
            if script and str(script[0]) in mine:
                self.tk.call("after", "cancel", job)

    def close(self):
        if self.late:
            self.after_cancel(self.late)
        self.drop_jobs()
        setattr(self.app, self.ATTR, None)
        self.app.colour_edit_leave("fx")  # a page being edited: its later steps are worked out again
        self.destroy()
        self.app.roll.focus_set()


def page_editor(cls):
    """Window editing the user's DEFAULT page only (Settings → User set defaults): nothing is previewed; Accept saves, X
    / Esc changes nothing."""
    class Editor(cls):
        ATTR = cls.ATTR + "_defaults"
        editing_default = True

        def __init__(self, app, done=None):
            self.done = done
            super().__init__(app)
            self.title(tr("defaults.edit_title", name=cls.default_title()))
            self.tidy_editor()

        def pick_targets(self):
            return []

        def pin_row(self, row):
            """No pin here: Accept is what saves."""

        def sync(self):
            """The main window's selection is ignored here."""

        def settle(self, also=()):
            """Nothing tried on shapes is kept here."""

        def accept(self):
            self.catch_up()
            self.save_default()
            self.close()

        def cancel(self):
            self.close()

        def close(self):
            if self.late:
                self.after_cancel(self.late)
            self.drop_jobs()
            setattr(self.app, self.ATTR, None)
            self.destroy()
    Editor.__name__ = cls.__name__ + "Default"
    return Editor
