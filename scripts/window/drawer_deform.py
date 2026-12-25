"""The drawer's Deform… (PLAN.md "Drawer deformation"): a small window bending the selected strokes (all but locked
ones when none are picked) with Turn, Twist, Bulge / Pinch and Ripple round a Centre mark, inside an area like
Stir's (notes/deform.py does the maths). Live on the board while it's open (each stroke shown as a fine bent line,
quick); Apply bends them for real (curves stay curves: deform.bent_stroke) as ONE undo step, Cancel / Esc / closing
puts everything back. Opens at the defaults every time (user). While it's open the drawer's other controls wait
(the board's mouse and keys only look: the view still scrolls and zooms)."""

import json
import math
import tkinter as tk
from tkinter import messagebox, ttk

import numpy as np

from files.lang import tr, trn
from files.mathexpr import fmt
from notes import deform
from notes import recolour as rc
from notes.custom import stroke_points
from window.widgets import bind_class_owned, enter_presses
from window import look
from window.drawer_mirror import mirror_fns
from window.layers import pasted
from window.widgets_tips import greyed_why
from window.widgets import (LocalUndo, Scrub, Tooltip, bad, good, name_index, name_list, name_place, read_number,
                            remember_place, set_names)

# text key, slider low / high, box low / high, default
SLIDERS = {"turn": ("deform.turn", -360.0, 360.0, -rc.MOST_TURN, rc.MOST_TURN, 0.0),
           "twist": ("deform.twist", -5.0, 5.0, -rc.MOST_TIGHT, rc.MOST_TIGHT, 0.0),
           "bulge": ("deform.bulge", -200.0, 200.0, -rc.MOST_BULGE, rc.MOST_BULGE, 0.0),
           "ripple": ("deform.ripple", 0.0, 20.0, 0.0, rc.MOST_RIPPLE, 0.0),
           "ripple_len": ("deform.ripple_len", 1.0, 50.0, rc.LEAST_RIPPLE_LEN, rc.MOST_RIPPLE_LEN, 10.0),
           "size": ("deform.size", 1.0, 200.0, rc.LEAST_REACH, rc.MOST_REACH, 50.0)}
MOST_COPIES = 360  # one copy a degree at most
BOXES = {"stretch": (rc.LEAST_STRETCH, rc.MOST_STRETCH, 100.0), "stretch_up": (rc.LEAST_STRETCH, rc.MOST_STRETCH, 100.0),
         "tilt": (-360.0, 360.0, 0.0), "slant": (-100 * rc.MOST_SKEW, 100 * rc.MOST_SKEW, 0.0),
         "copies": (1.0, float(MOST_COPIES), 1.0), "pos_u": (-100.0, 200.0, 50.0), "pos_v": (-100.0, 200.0, 50.0)}
POS = {"pos_u": 0, "pos_v": 1}  # the area's middle in % of the board (user 2026-11-24)
# step, Shift step, Ctrl step
STEPS = {"copies": (1, 4, 1), "pos_u": (1, 10, 0.1), "pos_v": (1, 10, 0.1),"turn": (1, 15, 0.1), "twist": (0.05, 0.5, 0.01), "bulge": (1, 10, 0.1), "ripple": (0.1, 1, 0.01),
         "ripple_len": (0.5, 5, 0.1), "size": (1, 10, 0.1), "stretch": (1, 10, 0.1), "stretch_up": (1, 10, 0.1),
         "tilt": (1, 15, 0.1), "slant": (1, 10, 0.1)}
STICKY = ("turn", "twist", "bulge")  # a knob dragged near 0 sticks there (user 2026-11-16)
STICK_PX = 6  # how near, in pixels along the slider
AREAS = ("whole", "circle", "square", "diamond")
REST_MS = 300  # sliders at rest this long before the area colours are worked out again
BLOCK = "DrawerDeformBlock"  # the board's bind tag while open: its clicks / keys wait
BLOCKED = ("<Double-Button-1>", "<ButtonRelease-3>", "<Double-Button-3>", "<KeyRelease>")
GRAB = 8  # px: how near the Centre mark / area line the mouse must be to grab it
BOX_LEAST = 40  # px: smaller area boxes aren't shown; their line sizes them
RING_POINTS = 72  # pieces in a round area's line
TURN_STEP = 15  # degrees per step; Shift = free
CORNERS = ((0, 0), (1, 0), (1, 1), (0, 1))  # box corners in order, in its own (across, up)


class DrawerDeform:
    """The drawer's side of Deform…"""
    deform_win = None
    areas_wait = False  # area colours wait until the sliders rest (drawer_areas.area_image)

    def deform_targets(self):
        """The picked strokes the board can change, else all unlocked strokes (hidden ones too, user)."""
        if self.chosen():
            return self.movable()
        return [i for i in range(len(self.strokes)) if not self.is_locked(i)]

    def open_deform(self):
        win = self.deform_win
        if win is not None and win.winfo_exists():
            return win.lift()
        if self.draft or self.holding() or self.lasso_holding() or self.knife or self.lasso:
            return messagebox.showinfo(tr("drawer.spiderweb"), tr("deform.busy"), parent=self)
        if not self.deform_targets():
            return messagebox.showinfo(tr("drawer.spiderweb"),
                                       tr("deform.all_locked" if self.strokes else "deform.nothing"), parent=self)
        # focus on the board: it ignores keys while open
        self.canvas.focus_set()
        self.deform_win = DeformWindow(self)

    def deform_key(self, e):
        """Esc cancels; Ctrl+Z / Ctrl+Y step the window's own undo (user 2026-11-24); other keys wait."""
        win = self.deform_win
        if e.keysym == "Escape" and win:
            win.cancel()
        elif win and e.state & 0x0004 and e.keysym.lower() in ("z", "y") and win.steps:
            win.undo_key(e.keysym.lower() == "y" or bool(e.state & 0x0001))
        return "break"


class DeformWindow(tk.Toplevel):
    def __init__(self, dr):
        super().__init__(dr)
        self.dr = dr
        self.s = dr.scale
        self.title(tr("deform.title"))
        self.transient(dr)
        self.resizable(False, False)
        remember_place(self, "drawer_deform")
        # the drawing as it was: every change is worked out from it
        self.base_snap = dr.snap()
        self.base_strokes, self.base_areas = json.loads(self.base_snap)
        self.base_sel = dr.sel_state()
        self.base_dirty = dr.dirty
        self.idx = dr.deform_targets()
        self.whole = not dr.chosen()
        mirror = dr.mirror_mode() != "off"
        self.leads = dr.one_per_link(self.idx) if mirror else list(self.idx)
        table = dr.mirror_table()
        self.remade = {k for i in self.leads for k in dr.partners(i, table)} - set(self.leads)
        self.bend_idx = [i for i in self.idx if i not in self.remade]
        moved = sorted(set(self.bend_idx) | self.remade)
        self.going = [True] * len(self.base_areas) if self.whole else dr.carried_areas(moved)
        self.mirror_ways = mirror_fns(dr.mirror_mode())
        pts = np.asarray([p for i in self.idx for p in stroke_points(self.base_strokes[i])], float).reshape(-1, 2)
        mid = ((pts.min(0) + pts.max(0)) / 2).tolist() if len(pts) else [0.5, 0.5]
        self.mid = list(mid)  # where the Centre mark starts; right-click puts it back
        self.centre, self.area_middle = list(mid), list(mid)
        self.grab = None  # what the mouse holds: Centre mark, area or a box handle
        self.shape = None  # library drawing picked as the area
        self.vars, self.scales, self.boxes = {}, {}, {}
        self.holding = None  # slider whose knob the mouse holds
        self._job = self._rest = None
        self._curves = None  # (settings, {stroke: bent curve}); Apply reuses them
        self._touched = None  # points stuck on other bent strokes, worked out once
        self.applied = False
        # own Ctrl+Z / Ctrl+Y (user 2026-11-16): each change a step, a drag one step; Apply stays one drawer step
        self.steps = None
        self._restoring = False
        self._gesture = None  # a board drag: one step
        self._shapes = {}  # area dropdown place -> the library drawing it lent (undo)
        self.newpos = None  # stroke places before -> after, from cut_strokes
        self._dead, self._pressed = False, None  # a board drag called off by Ctrl+Z
        self._build()
        self.steps = LocalUndo(self, self.state_text, self.put_state)
        from window.widgets import REDO_KEYS, UNDO_KEYS
        for keys, redo in ((UNDO_KEYS, False), (REDO_KEYS, True)):  # the window's own keys too: a board drag held is
        # called off, never undone under the mouse
            for k in keys:
                self.bind(k, lambda e, r=redo: (self.undo_key(r), "break")[1])
        self.block(True)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda e: self.cancel())
        self.bind("<F1>", lambda e: (dr.app.open_help("drawer_deform"), "break")[1])
        self.after_idle(lambda: self.winfo_exists() and dr.app.tips.show("drawer_deform", parent=self, wait=True))
        self.after_idle(self.focus_first)

    # ------------------------------------------------------------ building

    def _build(self):
        s = self.s
        top = ttk.Frame(self, padding=(int(10 * s), int(8 * s)))
        top.pack(fill="both", expand=True)
        n = len(self.idx)
        what = trn("deform.what_all" if self.whole else "deform.what_some", n, n=n)
        if self.whole and any(self.dr.is_locked(i) for i in range(len(self.base_strokes))):
            what += " " + tr("deform.what_locked")
        if self.remade:
            what += " " + tr("deform.what_mirror")
        wrap = int(330 * s)  # fixed: the window is as big as its content (wrap_to_room would loop)
        self.what = ttk.Label(top, text=what, justify="left", wraplength=wrap)
        bends = ttk.LabelFrame(top, text=tr("deform.bends"), padding=(int(6 * s), int(2 * s), int(6 * s), int(4 * s)))
        bends.pack(fill="x")
        for row, key in enumerate(("turn", "twist", "bulge", "ripple", "ripple_len")):
            self.slider_row(bends, row, key)
        ttk.Label(bends, text=tr("deform.ripple_kind")).grid(row=5, column=0, sticky="w", pady=(2, 0))
        names = [tr("deform.ripple_" + k) for k in deform.RIPPLE_KINDS]
        self.kind = ttk.Combobox(bends, values=names, state="readonly", width=max(map(len, names)) + 1)
        self.kind.current(0)
        self.kind.grid(row=5, column=1, columnspan=2, sticky="w", padx=(int(6 * s), 0), pady=(2, 0))
        self.kind.bind("<<ComboboxSelected>>", lambda e: self.changed())
        Tooltip(self.kind, tr("deform.ripple_kind_tip"))

        # turned copies in one go, e.g. a wheel's spokes (user 2026-11-24)
        copies = ttk.LabelFrame(top, text=tr("deform.copies_box"),
                                padding=(int(6 * s), int(2 * s), int(6 * s), int(4 * s)))
        copies.pack(fill="x", pady=(int(8 * s), 0))
        lab = ttk.Label(copies, text=tr("deform.copies"))
        lab.grid(row=0, column=0, sticky="w")
        Tooltip(lab, tr("deform.copies_tip"))
        box = self.number_box(copies, "copies", grid=(0, 1), label=lab)
        box.grid_configure(padx=(int(6 * s), int(6 * s)))
        Tooltip(box, tr("deform.copies_tip"))
        ttk.Label(copies, text=tr("deform.copies_hint"), foreground=look.HINT).grid(row=0, column=2, sticky="w")
        if self.dr.mirror_mode() != "off":  # copies of linked Mirror strokes are not worked out: greyed
            box.state(["disabled"])
            greyed_why(box, tr("deform.why_copies_mirror"))

        area = ttk.LabelFrame(top, text=tr("deform.area_box"), padding=(int(6 * s), int(2 * s), int(6 * s), int(4 * s)))
        area.pack(fill="x", pady=(int(8 * s), 0))
        ttk.Label(area, text=tr("deform.area")).grid(row=0, column=0, sticky="w")
        self.area = name_list(ttk.Combobox(area, state="readonly", width=16))
        self.area_names()
        self.area.current(0)
        self.area.grid(row=0, column=1, columnspan=2, sticky="w", padx=(int(6 * s), 0))
        self.area.bind("<<ComboboxSelected>>", lambda e: self.area_picked(), add="+")
        Tooltip(self.area, tr("deform.area_tip"))
        self.area_parts = [self.slider_row(area, 1, "size")]
        for row, (text, keys) in enumerate((("deform.position", ("pos_u", "pos_v")),
                                            ("deform.stretch", ("stretch", "stretch_up"))), 2):
            r = ttk.Frame(area)
            r.grid(row=row, column=0, columnspan=3, sticky="w", pady=(2, 0))
            lab = ttk.Label(r, text=tr(text))
            lab.pack(side="left")
            Tooltip(lab, tr(text + "_tip"))
            for key, word in zip(keys, ("deform.stretch_across", "deform.stretch_up")):
                w = ttk.Label(r, text=tr(word))
                w.pack(side="left", padx=(int(8 * s), int(3 * s)))
                self.area_parts.append(self.number_box(r, key, label=w))
        for key, j in POS.items():  # start at the strokes' middle
            self.boxes[key].value = round(self.area_middle[j] * 100, 3)
            self.vars[key].set(fmt(self.boxes[key].value))
        r = ttk.Frame(area)
        r.grid(row=4, column=0, columnspan=3, sticky="w", pady=(2, 0))
        for key, label in (("tilt", "deform.angle"), ("slant", "deform.slant")):
            lab = ttk.Label(r, text=tr(label))
            lab.pack(side="left", padx=(0 if key == "tilt" else int(12 * s), int(3 * s)))
            Tooltip(lab, tr(label + "_tip"))
            self.area_parts.append(self.number_box(r, key, label=lab))
        self.hard = tk.BooleanVar(value=False)
        b = ttk.Checkbutton(area, text=tr("deform.hard"), variable=self.hard, command=self.changed)
        b.grid(row=5, column=0, columnspan=3, sticky="w", pady=(4, 0))
        Tooltip(b, tr("deform.hard_tip"))
        self.area_parts.append(b)
        # the area's line is the boundary; only bent strokes are cut (user 2026-11-24); greyed with Mirror on
        self.cut_off = tk.BooleanVar(value=False)
        b = self.cut_tick = ttk.Checkbutton(area, text=tr("deform.cut_off"), variable=self.cut_off,
                                            command=lambda: self.changed("cut_off"))
        b.grid(row=6, column=0, columnspan=3, sticky="w", pady=(2, 0))
        Tooltip(b, tr("deform.cut_off_tip"))
        self.area_parts.append(b)
        self.area_line = ttk.Label(area, text="", foreground=look.WARN_DARK, justify="left", wraplength=wrap)
        self.area_line.grid(row=7, column=0, columnspan=3, sticky="we")
        self.show_area_parts()

        self.what.pack(fill="x", pady=(int(8 * s), 0))
        ttk.Label(top, text=tr("deform.board_hint"), foreground=look.HINT, justify="left",
                  wraplength=wrap).pack(fill="x", pady=(int(4 * s), 0))
        self.heavy = ttk.Label(top, text="", foreground=look.WARN_DARK, justify="left", wraplength=wrap)
        self.heavy.pack(fill="x")
        btns = ttk.Frame(top)
        btns.pack(fill="x", pady=(int(8 * s), 0))
        ttk.Button(btns, text=tr("deform.cancel"), command=self.cancel).pack(side="right")
        ttk.Button(btns, text=tr("deform.apply"), command=self.apply).pack(side="right", padx=(0, int(6 * s)))
        enter_presses(self, lambda: next((b for b in btns.winfo_children() if b.cget("text") == tr("deform.apply")), None))

    def slider_row(self, parent, row, key):
        """Label, slider, number box: the slider the usual range, the box the whole range."""
        text, lo, hi, blo, bhi, plain = SLIDERS[key]
        lab = ttk.Label(parent, text=tr(text))
        lab.grid(row=row, column=0, sticky="w")
        Tooltip(lab, tr(text + "_tip"))
        var = tk.DoubleVar(value=plain)
        scale = ttk.Scale(parent, from_=lo, to=hi, variable=var, length=int(200 * self.s),
                          command=lambda v, k=key: self.slid(k, float(v)))
        scale.grid(row=row, column=1, padx=(int(6 * self.s), int(6 * self.s)), pady=1)
        # middle-click resets, not double-click (user 2026-11-16)
        scale.bind("<ButtonPress-2>", lambda e, k=key: (self.put(k, SLIDERS[k][5]), self.step_done(k), "break")[2])
        scale.bind("<ButtonPress-1>", lambda e, k=key, sc=scale: setattr(
            self, "holding", k if "slider" in str(sc.identify(e.x, e.y)) else None), add="+")
        scale.bind("<ButtonRelease-1>", lambda e, k=key: (setattr(self, "holding", None), self.step_done(k)),
                   add="+")
        self.scales[key] = (scale, var)
        box = self.number_box(parent, key, grid=(row, 2), label=lab)
        return box

    def number_box(self, parent, key, grid=None, label=None):
        """Number box: typing, Up / Down, wheel, sideways drag (Shift = big, Ctrl = fine; user 2026-11-16)."""
        lo, hi, plain = (SLIDERS[key][3:] if key in SLIDERS else BOXES[key])
        var = self.vars[key] = tk.StringVar(value=fmt(plain))
        e = ttk.Entry(parent, textvariable=var, width=7, justify="center")
        if grid:
            e.grid(row=grid[0], column=grid[1], sticky="w")
        else:
            e.pack(side="left")
        good(e)
        e.bind("<Return>", lambda ev, k=key: self.typed(k))
        e.bind("<FocusOut>", lambda ev, k=key: self.typed(k))
        self.boxes[key] = e
        e.value = plain
        Scrub(self.dr.app, [(e, var, lambda k=key: self.typed(k))], STEPS[key], lo, hi, label=label,
              no_undo=True)
        return e

    def area_names(self):
        from window.drawer_library import library_choices  # folders are grey headings
        top, saved, folders = library_choices()
        self.library = list(top) + list(saved) + [n for _, _, names in folders for n in names]  # (same order as the
        # dropdown: area_picked indexes it)
        set_names(self.area, [tr("deform.area_" + k) for k in AREAS], list(top) + list(saved), folders)

    def focus_first(self):
        if self.winfo_exists():
            self.boxes["turn"].focus_set()

    # ------------------------------------------------------------ values

    def value(self, key):
        return self.boxes[key].value

    def put(self, key, v):
        """Set a value: the slider and box show it, the board updates."""
        lo, hi, _ = SLIDERS[key][3:] if key in SLIDERS else BOXES[key]
        v = min(max(float(v), lo), hi)
        if key == "copies":
            v = float(math.floor(v + 0.5))
        e = self.boxes[key]
        e.value = v
        self.vars[key].set(fmt(round(v, 3)))
        good(e)
        if key in self.scales:
            self.scales[key][1].set(v)
        if key in POS:
            self.area_middle[POS[key]] = round(v / 100, 5)
        self.changed(key)

    def show_middle(self):
        """Position boxes show the area's middle (a board drag moves it too)."""
        for key, j in POS.items():
            v = round(self.area_middle[j] * 100, 3)
            e = self.boxes[key]
            if v != e.value:
                e.value = v
                self.vars[key].set(fmt(v))
                good(e)

    def slid(self, key, v):
        if self.holding == key and key in STICKY:  # a drag near 0 stays at 0
            _, lo, hi = SLIDERS[key][:3]
            if abs(v) <= (hi - lo) * STICK_PX * self.s / max(self.scales[key][0].winfo_width(), 1):
                v = 0.0
                self.scales[key][1].set(0.0)
        if abs(v - self.value(key)) > 1e-12:
            self.put(key, round(v, 3))

    def typed(self, key):
        lo, hi, _ = SLIDERS[key][3:] if key in SLIDERS else BOXES[key]
        e = self.boxes[key]
        if key == "copies":  # halves round up, then the range: 2.5 = 3, 0.6 = 1
            v = read_number(self.vars[key].get())
            v = None if v is None else math.floor(v + 0.5)
            v = v if v is not None and lo <= v <= hi else None
        else:
            v = read_number(self.vars[key].get(), lo, hi)
        if v is None:
            return bad(e)
        if v != e.value:
            self.put(key, v)
        else:
            good(e)

    def area_kind(self):
        k = name_index(self.area)
        if 0 <= k < len(AREAS):
            return AREAS[k]
        return rc.DRAWN if k >= len(AREAS) and self.shape else "whole"

    def area_picked(self):
        k = name_index(self.area)
        self.area_line.config(text="")
        if k >= len(AREAS):
            from window.stir_window import library_area
            name = self.library[k - len(AREAS)]
            shape = library_area(self.dr.app, name)
            if not shape:
                self.area_line.config(text=tr("deform.no_inside", name=name))
                self.area.current(0)
            self.shape = shape
            if shape:
                self._shapes[k] = shape
        self.show_area_parts()
        self.changed()

    def show_area_parts(self):
        on = self.area_kind() != "whole"
        for w in self.area_parts:
            w.state(["!disabled"] if on else ["disabled"])
        if self.dr.mirror_mode() != "off":  # cut pieces of linked Mirror strokes are not worked out: greyed
            self.cut_tick.state(["disabled"])
            greyed_why(self.cut_tick, tr("deform.why_cut_mirror"))
        else:
            greyed_why(self.cut_tick, tr("deform.why_cut_area"))
        scale = self.scales["size"][0]
        scale.state(["!disabled"] if on else ["disabled"])

    def settings(self):
        """The window's settings for notes/deform.py, cleaned."""
        d = {k: self.value(k) for k in ("turn", "twist", "bulge", "ripple", "ripple_len")}
        d["ripple_kind"] = deform.RIPPLE_KINDS[max(self.kind.current(), 0)]
        d["centre"] = self.centre
        kind = self.area_kind()
        if kind != "whole":
            d["area"] = {"kind": kind, "shape": self.shape, "middle": self.area_middle, "size": self.value("size"),
                         "stretch": self.value("stretch"), "stretch_up": self.value("stretch_up"),
                         "tilt": self.value("tilt"), "skew": self.value("slant") / 100, "hard": self.hard.get()}
        return deform.clean(d)

    def copy_settings(self, d):
        """Settings per copy: one copy = d; more = copy k turned k times Turn (the first has Turn 0)."""
        n = 1 if self.dr.mirror_mode() != "off" else int(self.value("copies"))
        if n <= 1:
            return [d]
        return [deform.clean(dict(d, turn=k * d["turn"])) for k in range(n)]

    def bent(self, d, final, first, skip=()):
        """{stroke: bent by d}: for real if final (first keeps the curves), else fine preview lines; skip stays as
        is."""
        done = self.bent_curves(d) if final and first else {}
        new = {}
        for i in self.bend_idx:
            st = self.base_strokes[i]
            if i in skip:
                new[i] = st
            elif i in done:
                new[i] = done[i]
            elif final:
                new[i] = deform.bent_stroke(st, d)
            else:
                new[i] = {k: st[k] for k in deform.PLAIN_KEEP if k in st}
                new[i].update(kind="poly", pts=deform.preview_points(st, d).tolist())
        # stuck points back exactly on their lines, live too: no new red dots or closing lines (user)
        return deform.keep_touching(new, self.touched(), d)

    @staticmethod
    def turned_copy(st, d):
        """A bent stroke (points only: bent_stroke makes circles / arcs / formulas points) turned by d, exactly."""
        p = np.asarray(st["pts"], np.float64).reshape(-1, 2)
        x, y = deform.bend(p[:, 0], p[:, 1], d)
        return dict(st, pts=np.column_stack((x, y)).tolist())

    # ------------------------------------------------------------ the board

    # ---- the window's own undo (LocalUndo): the settings as a text, put back

    def state_text(self):
        # not the Position boxes: middle is the area's; show_middle catches them up
        return json.dumps({"v": {k: self.boxes[k].value for k in self.boxes if k not in POS}, "kind": self.kind.current(),
                           "area": name_place(self.area), "hard": self.hard.get(), "cut": self.cut_off.get(),
                           "centre": self.centre,
                           "middle": self.area_middle})

    def put_state(self, text):
        s = json.loads(text)
        self._restoring = True
        try:
            for k, v in s["v"].items():
                self.put(k, v)
            self.kind.current(s["kind"])
            self.area.current(s["area"])  # the dropdown's own place (divider rows count)
            self.area.set(self.area.get().lstrip(" "))  # a folder's shape shown without its indent
            self.area.shown_at = s["area"]  # that very row: another row may share the name
            self.shape = self._shapes.get(name_index(self.area))
            self.area_line.config(text="")
            self.hard.set(s["hard"])
            self.cut_off.set(s.get("cut", False))
            self.centre, self.area_middle = list(s["centre"]), list(s["middle"])
            self.show_area_parts()
        finally:
            self._restoring = False
        self.changed()

    def step_done(self, key):
        """A gesture ended: its changes were one step; the next is new."""
        if self.steps and not self._restoring:
            self.steps.mark(key, end=True)

    def changed(self, key=None):
        """Redraw the board once things settle. key: what changed (same thing in a row = one undo step)."""
        if self.steps and not self._restoring:
            self.steps.mark(self._gesture or key)
        if self._job is None:
            self._job = self.after_idle(self.show)

    def show(self, final=False):
        """Draw the drawing bent by the settings; final = for real, else fine preview lines."""
        self._job = None
        self.show_middle()
        dr, d = self.dr, self.settings()
        sets = self.copy_settings(d)
        strokes = list(self.base_strokes)
        # Turn + Twist with no area: copies turned from the first, no bending again; order doesn't matter
        rigid = len(sets) > 1 and d["area"] is None and not (d["bulge"] or d["ripple"])
        first = on_top = None
        # hidden strokes bend, get no copies; a cut preview would renumber the list
        copied = [i for i in self.bend_idx if not (self.base_strokes[i].get("layer") or {}).get("hidden")]
        # strokes the area doesn't reach: copies would only lie on them, so left out unbent
        alone = {i for i in copied if deform.left_alone(self.base_strokes[i], d)} if len(sets) > 1 else set()
        for k, dk in enumerate(sets):
            if not deform.moves(dk) or k and not copied:  # a copy turned by whole turns would lie on the strokes
                continue
            if rigid and first is not None and all("pts" in st for st in first.values()):
                turn = deform.clean({"turn": (k - 1) * d["turn"], "centre": d["centre"]})
                new = {i: self.turned_copy(st, turn) for i, st in first.items()}
            else:
                new = self.bent(dk, final, k == 0, skip=alone if k else ())
                if k == 1:
                    first = new
            if k == 0:
                for i, st in new.items():
                    strokes[i] = st
            else:  # copies go on top, out of any group, like pastes
                if on_top is None:
                    on_top = deform.OnTop(strokes)
                for i in copied:  # a copy lying exactly on a stroke already there is left out
                    if i in alone:  # (a circle turned round its middle, whole turns, strokes the area leaves alone)
                        continue
                    st = new[i]
                    if not on_top.covered(st):
                        on_top.add(st)
                        strokes.append(pasted(st))
        strokes = self.cut_strokes(strokes, d)
        dr.strokes = strokes
        dr.mirror_from(self.leads)
        dr.areas = self.moved_areas(sets[0])
        if final:  # Apply: changed() draws it once
            return
        if self._rest is not None:
            self.after_cancel(self._rest)
        self._rest = self.after(REST_MS, self.rested)
        dr.areas_wait = True
        dr.redraw()

    def cutting(self, d):
        return (self.cut_off.get() and d["area"] is not None and self.dr.mirror_mode() == "off"
                and str(self.cut_tick.cget("state")) != "disabled")

    def cut_strokes(self, strokes, d):
        """Cut bent strokes and copies at the area's line, pieces in place; sets self.newpos = {before: [after]} (None
        when not cutting)."""
        was, self.newpos = self.newpos, None
        if not self.cutting(d):
            if was is not None:  # unticked: the picks as they were
                self.dr.sel, picks, _ = self.base_sel
                self.dr.picks = set(picks)
            return strokes
        n = len(self.base_strokes)
        # only strokes the area reaches, judged before the bend; far strokes stay whole when nothing is picked (user
        # 2026-11-24)
        idx = list(self.bend_idx)
        bent = {i for i, yes in zip(idx, deform.reached([self.base_strokes[i] for i in idx], d["area"])) if yes}
        out, newpos = [], {}
        which = [j for j in range(len(strokes)) if j in bent or j >= n]
        cut = dict(zip(which, deform.cut_many([strokes[j] for j in which], d["area"])))  # all at once (faster)
        for j, st in enumerate(strokes):
            pieces = cut.get(j, [st])
            newpos[j] = list(range(len(out), len(out) + len(pieces)))
            out.extend(pieces)
        self.newpos = newpos
        dr = self.dr  # picks follow the preview: never past the strokes
        picks = {k for i in self.base_sel[1] for k in newpos.get(i, ())}
        dr.picks = picks
        dr.sel = max(picks) if picks else None
        return out

    def rested(self):
        """Sliders rested: redo the area colours and the heavy-curve count for the bent drawing."""
        self._rest = None
        dr = self.dr
        dr.areas_wait = False
        d = self.copy_settings(self.settings())[0]
        done = self.bent_curves(d) if deform.moves(d) else {}
        n = sum(1 for i, st in done.items() if st["kind"] != "curve")
        self.heavy.config(text=trn("deform.heavy", n, n=n) if n else "")
        dr.redraw()

    def touched(self):
        """deform.touches of the bent strokes (points stuck on each other); worked out once (the base drawing never
        changes)."""
        if self._touched is None:
            self._touched = deform.touches(self.base_strokes, self.bend_idx)
        return self._touched

    def bent_curves(self, d):
        """Curves bent for these settings, cached by their key."""
        key = json.dumps(d)
        if self._curves is None or self._curves[0] != key:
            got = {i: deform.bent_stroke(self.base_strokes[i], d) for i in self.bend_idx
                   if self.base_strokes[i]["kind"] == "curve"}
            self._curves = (key, got)
        return self._curves[1]

    def moved_areas(self, d):
        """Area spots bent with the drawing; mirror-side spots bend as mirror images."""
        if not deform.moves(d):
            return json.loads(json.dumps(self.base_areas))
        out = []
        for (u, v, c), go in zip(self.base_areas, self.going):
            if go:
                fn = next((f for f in self.mirror_ways if not self.dr.mirror_side(*f(u, v))), None) \
                    if self.mirror_ways and self.dr.mirror_side(u, v) else None
                p = fn(u, v) if fn else (u, v)
                x, y = deform.bend([p[0]], [p[1]], d)
                p = (float(x[0]), float(y[0]))
                u, v = fn(*p) if fn else p
            out.append([round(u, 5), round(v, 5), c])
        return out

    def block(self, on):
        """Hold the drawer's bars and panel, and stop the board's clicks and keys while open."""
        dr = self.dr
        c = dr.canvas
        for w in dr.winfo_children():
            if w is c or isinstance(w, tk.Toplevel):
                continue
            try:
                if on:
                    self.tk.call("tk", "busy", "hold", w, "-cursor", "arrow")
                else:
                    self.tk.call("tk", "busy", "forget", w)
            except tk.TclError:
                pass
        tags = [t for t in c.bindtags() if t != BLOCK]
        if on:
            for seq in BLOCKED:
                bind_class_owned(self, BLOCK, seq, lambda e: "break")
            for seq, fn in (("<Key>", dr.deform_key), ("<ButtonPress-1>", self.board_press), ("<B1-Motion>", self.board_drag),
                            ("<ButtonRelease-1>", self.board_release), ("<Motion>", self.board_hover),
                            ("<ButtonPress-3>", self.board_right)):
                bind_class_owned(self, BLOCK, seq, lambda e, fn=fn: (fn(e), "break")[1])
            # Middle drag still pans (this empty binding keeps <Motion> from eating it); a middle click adds no curve
            # point.
            bind_class_owned(self, BLOCK, "<B2-Motion>", lambda e: None)
            bind_class_owned(self, BLOCK, "<ButtonRelease-2>", lambda e: (setattr(dr, "_pan", None), self.pan_done(), "break")[2])
            tags.insert(0, BLOCK)
        c.bindtags(tuple(tags))

    def pan_done(self):
        """Middle let go: give back the cursor from before the pan (the board's own let-go never runs here)."""
        c = self.dr.canvas
        was = getattr(c, "_before_grab", None)
        if was is not None:
            c._before_grab = None
            c.config(cursor=was)

    # ------------------------------------------------------------ Centre mark + area on the board (stage D)

    def area_now(self):
        """The area as set now, or None for the whole drawing."""
        return self.settings()["area"]

    def area_rings(self, a):
        """Area outlines on the board: (n, 2) arrays of (u, v), one per loop."""
        st = deform.as_stir(a)
        out = []
        for dx, dy in rc.area_outlines(st, RING_POINTS):
            gx, gy = rc.area_global(dx, dy, st, deform.ONE)
            out.append(np.column_stack((a["middle"][0] + gx, a["middle"][1] + gy)))
        return out

    def area_corners(self, a):
        """The area's box corners (u, v), from its (-, -) corner round."""
        dx, dy = rc.area_corners(deform.as_stir(a), deform.ONE)
        m = a["middle"]
        return [(m[0] + float(dx[i]), m[1] + float(dy[i])) for i in range(4)]

    def screen_box(self, a):
        """Box corners on screen, or None when a side is shorter than BOX_LEAST."""
        c = [self.dr.to_screen(*p) for p in self.area_corners(a)]
        if min(math.dist(c[0], c[1]), math.dist(c[0], c[3])) < BOX_LEAST * self.s:
            return None
        return c

    def draw_marks(self, board):
        """Draw the area's dashed line, its box and the Centre mark on the board."""
        dr, s = self.dr, self.s
        line = max(1, round(2 * s))
        band = line + 2 * max(1, round(s))
        a = self.area_now()
        if a is not None:
            for ring in self.area_rings(a):
                coords = dr.screen_points(ring.tolist())
                board.create_line(*coords, fill=look.ROLL_BG, width=band)
                board.create_line(*coords, fill=look.STIR_RING, width=line, dash=(6, 4))
            c = self.screen_box(a)
            if c:
                coords = [v for p in c + c[:1] for v in p]
                board.create_line(*coords, fill=look.STIR_BOX_BAND, width=band)
                board.create_line(*coords, fill=look.STIR_BOX, width=line)
                for (hx, hy), hr in [(p, 6 * s) for p in c] + [(p, 5 * s) for p in self.side_middles(c)]:
                    board.create_oval(hx - hr, hy - hr, hx + hr, hy + hr, outline=look.STIR_BOX_BAND,
                                      fill=look.STIR_BOX_FILL, width=line + 1)
        x, y = map(round, dr.to_screen(*self.centre))  # whole pixels: otherwise the dot sits half a pixel off its ring.
        r = round(6 * s)
        q = round(r * 0.4)
        board.create_oval(x - r, y - r, x + r, y + r, outline=look.PATH_LINE, fill=look.ROLL_BG, width=line)
        board.create_oval(x - q, y - q, x + q, y + q, outline="", fill=look.PATH_LINE)

    @staticmethod
    def side_middles(c):
        return [((c[i][0] + c[(i + 1) % 4][0]) / 2, (c[i][1] + c[(i + 1) % 4][1]) / 2) for i in range(4)]

    def hit(self, e):
        """The part under the mouse: ("centre",), ("corner" / "side" / "turn" / "skew", k), ("size",), ("move",) or
        None."""
        dr, s = self.dr, self.s
        x, y = dr.to_screen(*self.centre)
        near_centre = math.hypot(x - e.x, y - e.y)
        a = self.area_now()
        if a is None:
            return ("centre",) if near_centre <= GRAB * s else None
        c = self.screen_box(a)
        line = min(self.line_near(dr.screen_points(r.tolist()), e.x, e.y) for r in self.area_rings(a))
        if near_centre <= GRAB * s and near_centre <= line:  # Near both the mark and a small area's line: the nearer
        # wins.
            return ("centre",)
        if c:
            dist = lambda p: math.hypot(p[0] - e.x, p[1] - e.y)
            mids = self.side_middles(c)
            k = min(range(4), key=lambda i: dist(c[i]))
            m = min(range(4), key=lambda i: dist(mids[i]))
            if dist(c[k]) <= 9 * s:
                return ("corner", k)
            if dist(mids[m]) <= 8 * s:
                return ("side", m)
            if not self.inside(c, e.x, e.y):
                if dist(mids[m]) <= 20 * s and dist(mids[m]) < dist(c[k]):
                    return ("skew", m)
                if dist(c[k]) <= 22 * s:
                    return ("turn", k)
        elif line <= GRAB * s:
            return ("size",)
        if near_centre <= GRAB * s:
            return ("centre",)
        u, v = dr.from_screen(e.x, e.y)
        if line <= GRAB * s or any(self.inside(r, u, v) for r in self.area_rings(a)):
            return ("move",)
        return None

    @staticmethod
    def line_near(coords, x, y):
        """Pixel distance from x, y to the polyline coords (flat x0, y0, x1, y1 ...)."""
        p = np.asarray(coords, np.float64).reshape(-1, 2)
        if len(p) < 2:
            return math.inf
        a, d = p[:-1], p[1:] - p[:-1]
        t = np.clip(((x - a[:, 0]) * d[:, 0] + (y - a[:, 1]) * d[:, 1]) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
        return float(np.hypot(a[:, 0] + t * d[:, 0] - x, a[:, 1] + t * d[:, 1] - y).min())

    @staticmethod
    def inside(poly, x, y):
        """Whether x, y is inside the closed polygon poly."""
        p = np.asarray(poly, np.float64).reshape(-1, 2)
        a, b = p, np.roll(p, -1, axis=0)
        cross = (a[:, 1] > y) != (b[:, 1] > y)
        if not cross.any():
            return False
        a, b = a[cross], b[cross]
        xs = a[:, 0] + (y - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
        return bool((xs > x).sum() % 2)

    def on_grid(self, u, v, e):
        """Snap a board spot to the drawer's grid (user 2026-11-24); Shift = free, like drawing."""
        if e.state & 0x0001:
            return round(u, 5), round(v, 5)
        n = int(self.dr.grid_n.get())
        return round(round(u * n) / n, 5), round(round(v * n) / n, 5)

    def board_hover(self, e):
        h = self.hit(e)
        cursor = "crosshair"
        if h and h[0] in ("side", "skew"):
            cursor = "sb_h_double_arrow" if (h[1] % 2) == (h[0] == "side") else "sb_v_double_arrow"
        elif h:
            cursor = {"centre": "fleur", "move": "fleur", "turn": "exchange"}.get(h[0], "sizing")
        if str(self.dr.canvas.cget("cursor")) != cursor:
            self.dr.canvas.config(cursor=cursor)

    def undo_key(self, redo):
        """Ctrl+Z / Ctrl+Y: while a board drag is held, Ctrl+Z cancels it and the press is dead until let go; Ctrl+Y
        does nothing (user 2026-11-24)."""
        if self.grab is not None or self._dead:
            if not redo and not self._dead:
                self.grab, self._dead = None, True
                if self.state_text() != self._pressed:
                    self.steps.press_key(-1)
            return
        self.steps.press_key(1 if redo else -1)

    def board_press(self, e):
        h = self.hit(e)
        self.grab = None
        self._dead = False
        if h is None:
            return
        self._pressed = self.state_text()  # state at the press; a Ctrl+Z mid drag goes back here.
        self._gesture = "board"  # the whole drag is one undo step.
        a = self.area_now()
        at = self.dr.from_screen(e.x, e.y)
        if h[0] == "centre":
            self.grab = (h, (at[0] - self.centre[0], at[1] - self.centre[1]))
        elif h[0] == "move":
            self.grab = (h, (at[0] - self.area_middle[0], at[1] - self.area_middle[1]))
        else:
            self.grab = (h, at, a, self.area_corners(a))

    def board_drag(self, e):
        if not self.grab:
            return
        h = self.grab[0]
        u, v = self.dr.from_screen(e.x, e.y)
        if h[0] in ("centre", "move"):
            off = self.grab[1]
            spot = list(self.on_grid(u - off[0], v - off[1], e))  # Centre and middle land on grid points.
            if h[0] == "centre":
                self.centre = spot
            else:
                self.area_middle = spot
            return self.changed()
        at, a, c = self.grab[1:]
        m = a["middle"]
        if h[0] != "turn":  # Corners, sides and lines snap to the grid; turn does not.
            u, v = self.on_grid(u, v, e)
        if h[0] == "size":  # Small area's line: Size grows with the mouse's distance from the middle.
            d0 = math.hypot(at[0] - m[0], at[1] - m[1])
            if d0 > 1e-9:
                self.put("size", round(a["size"] * math.hypot(u - m[0], v - m[1]) / d0, 3))
            return
        if h[0] == "turn":
            turn = math.degrees(math.atan2(v - m[1], u - m[0]) - math.atan2(at[1] - m[1], at[0] - m[0]))
            if not e.state & 0x0001:  # Shift = free turn; else TURN_STEP steps.
                turn = round(turn / TURN_STEP) * TURN_STEP
            return self.put("tilt", self.angle(a["tilt"] + turn))
        p0, pu, pv = (np.asarray(p, np.float64) for p in (c[0], c[1], c[3]))
        if h[0] == "skew":  # Skew: the side's two corners slide along it.
            k = h[1]
            j = (k + 1) % 4
            along = np.asarray(c[j], np.float64) - np.asarray(c[k], np.float64)
            along /= max(float(np.hypot(*along)), 1e-12)
            shift = along * float(np.dot((u - at[0], v - at[1]), along))
            new = [np.asarray(p, np.float64) + (shift if i in (k, j) else 0) for i, p in enumerate(c)]
            return self.box_to_area(a, new[0], new[1], new[3], "size")
        # Opposite corner (or side) stays; the held one follows the mouse in the box's own axes.
        A = np.column_stack((pu - p0, pv - p0))
        try:
            fa, fb = np.linalg.solve(A, np.array([u, v]) - p0)
        except np.linalg.LinAlgError:
            return
        k = h[1]
        if h[0] == "corner":
            cu, cv = CORNERS[k]
        else:  # side k runs corner k to k + 1; it moves one way only.
            cu, cv = ((None, 0), (1, None), (None, 1), (0, None))[k]
        ctrl = h[0] == "corner" and e.state & 0x0004
        if ctrl:  # Ctrl corner: both ways by one share; proportions kept, Size changes.
            f = ((fa - (1 - cu)) / (2 * cu - 1) + (fb - (1 - cv)) / (2 * cv - 1)) / 2
            fa, fb = (1 - cu) + f * (2 * cu - 1), (1 - cv) + f * (2 * cv - 1)
        lo = 0.02  # never flat or inside out.
        ua = (0.0, 1.0) if cu is None else ((0.0, max(fa, lo)) if cu else (min(fa, 1 - lo), 1.0))
        va = (0.0, 1.0) if cv is None else ((0.0, max(fb, lo)) if cv else (min(fb, 1 - lo), 1.0))
        P = lambda s, t: p0 + s * (pu - p0) + t * (pv - p0)
        self.box_to_area(a, P(ua[0], va[0]), P(ua[1], va[0]), P(ua[0], va[1]), "stretch" if ctrl else "size")

    def box_to_area(self, a, p0, pu, pv, keep):
        """Box dragged on the board -> area middle, Size, Stretch, Angle, Slant; out of limits = no change."""
        st = deform.as_stir(a)
        got = rc.area_from_box(st, *(np.asarray(p) * 100 for p in (p0, pu, pv)), deform.ONE, keep=keep)
        if got is None:
            return
        ok = (rc.LEAST_REACH <= got["reach"] <= rc.MOST_REACH and abs(got["skew"]) <= rc.MOST_SKEW
              and all(rc.LEAST_STRETCH <= got[k] <= rc.MOST_STRETCH for k in ("stretch", "stretch_up")))
        if not ok:
            return
        self.area_middle = [round(v / 100, 5) for v in got["middle"]]
        if keep == "stretch":
            self.put("size", round(got["reach"], 3))
        for key, v in (("stretch", got["stretch"]), ("stretch_up", got["stretch_up"]),
                       ("tilt", self.angle(got["tilt"])), ("slant", 100 * got["skew"])):
            self.put(key, round(v, 3))

    @staticmethod
    def angle(v):
        """Angle wrapped into -180..180."""
        return (v + 180) % 360 - 180

    def board_release(self, e):
        self.grab = None
        self._dead = False
        if self._gesture:
            self.step_done(self._gesture)
            self._gesture = None

    def board_right(self, e):
        """Right-click on the Centre mark: back to the strokes' middle."""
        if self.hit(e) == ("centre",):
            self.centre = list(self.mid)
            self.changed()

    # ------------------------------------------------------------ done

    def apply(self):
        for key in self.boxes:  # a typed number counts without Enter.
            if str(self.focus_get()) == str(self.boxes[key]):
                self.typed(key)
        if not any(deform.moves(d) for d in self.copy_settings(self.settings())):
            return self.cancel()
        self.show(final=True)
        dr = self.dr
        n = len(self.base_strokes)
        if self.newpos is not None:  # cut: the pieces of the strokes and copies get picked.
            if not self.whole:
                picks = {k for i in self.idx for k in self.newpos.get(i, ())}
                picks |= {k for i, ks in self.newpos.items() if i >= n for k in ks}
                dr.picks, dr.boxes = picks, []
                dr.sel = max(picks) if picks else None
            else:
                dr.picks, dr.boxes, dr.sel = set(), [], None
        elif len(dr.strokes) > n and not self.whole:  # copies move with the picked strokes.
            dr.picks, dr.boxes = set(self.idx) | set(range(n, len(dr.strokes))), []
            dr.sel = len(dr.strokes) - 1
        dr.push_undo(before=self.base_snap)
        self.applied = True
        self.finish()
        dr.changed(settle=False)

    def cancel(self):
        dr = self.dr
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        if not self.applied:
            dr.load_snap(self.base_snap)
            dr.sel, picks, dr.boxes = self.base_sel
            dr.picks = set(picks)
            dr.dirty = self.base_dirty
        self.finish()
        if dr.winfo_exists():
            dr.redraw()

    def finish(self):
        for job in (self._job, self._rest):
            if job is not None:
                self.after_cancel(job)
        self._job = self._rest = None
        dr = self.dr
        dr.areas_wait = False
        if dr.winfo_exists():
            self.block(False)
            dr.set_board_cursor(dr.board_cursor())
            dr.canvas.focus_set()
        dr.deform_win = None
        self.destroy()
