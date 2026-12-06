"""The spam gate Range window (the side panel's Range… button next to the gate; gaterange.py). Everything about the
Range is set here, not in the panel (user: room for more options later): on / off, the first and second gate (From
= the shape's spam gate, To = where the graph reaches the top), across time or keys (low to high or top to bottom),
each key row by itself (+ across gaps), Ends (leave / stretch to the edges / exact), and the graph: across the shape from the first gate to the second. Drag points, click to add one, right-click
one to delete it; presets. The pale steps behind the line = the whole-tick gates the notes really get. Beside it:
how many notes get each gate (counted from the picked shapes' real notes; red = a gate no note gets).

Opening it puts the Range on (the button is how it's put on). Changes show on the piano roll at once; OK keeps them
as one undo step, Cancel / Esc puts everything back. Ctrl+Z / Ctrl+Y step through the changes made in the window."""

import json
import math
import tkinter as tk
from tkinter import ttk

import numpy as np

from files.lang import tr, trn
from files.mathexpr import calc, fmt
from notes.custom import SPAM_FILLS, even_on, gate_ticks, range_gates
from notes.even_steps import range_restored, stores_snap
from notes.funnel import funnel_gates, funnel_range
from notes.gaterange import (DIRS, ENDS, STRAIGHT, clean_range, ends_of, exact_ok, few_steps, gate_steps, halved,
                             steps_to, with_ends, y_gate)
from window.widgets import help_page  # (THE CONTROL SCHEME)
from window import big_ask, look
from window.default_pin import DefaultPin
from window.panel_funnel import GATE_STEPS
from window.widgets import LocalUndo, PointGraph, Scrub, Tooltip, pair_grip, menu_click, chart_edges, remember_place, unit_word
from window.widgets_tips import greyed_why


def _power(k):
    return [[i / 8, (i / 8) ** k] for i in range(9)]


PRESETS = [("range_window.straight", STRAIGHT), ("range_window.short_longer", _power(2)),
           ("range_window.long_longer", _power(0.5)), ("range_window.hill", [[0, 0], [0.5, 1], [1, 0]]),
           ("range_window.valley", [[0, 1], [0.5, 0], [1, 1]])]
OFF_COLOR = look.CHART_OFF  # the graph while the Range is off
BAR, BAR_HOT, NONE = look.RANGE_BAR, look.RANGE_BAR_HOT, look.RANGE_NONE  # notes per gate: bars, the one pointed at, gates with none
BAR_PX = 3  # bars at least this wide: more gates than fit share a bar


class RangeGraph(DefaultPin, PointGraph, tk.Toplevel):
    notes_pass = True  # (its clicks / drags don't wait for notes made in the background: notes_wait.pass_window)
    KEY = "range"  # (its section in shape-defaults.ini; funnels: FunnelRangeGraph)
    ATTR = "range_graph"

    # ---- the user's own default ("use as default" pin, window/default_pin.py): the Range a shape without one starts
    # with (To in ticks as shown, across, ends, changes, rows, graph; From = the shape's own gate, never in it)

    @classmethod
    def clean_saved(cls, v):
        return clean_range(v)

    @classmethod
    def default_title(cls):
        return tr("range_window.title")

    @classmethod
    def editor_class(cls):
        return range_editor(cls)

    @classmethod
    def stand_in(cls):
        return {"kind": "custom", "fill": "spam", "gate": 0.0625}

    def can_save_default(self):
        return bool(self.on_var.get())

    def default_now(self):
        self.take_typing()
        return json.loads(json.dumps(self.memo[0])) if self.on_var.get() else None

    # (no program_own: the program's own To is 4 times EACH shape's gate, a saved To is a fixed amount for every
    # shape, so even an untouched save is a real default; hunt)

    @classmethod
    def describe_default(cls, v, ppq):
        n = int(round(v["to"] * ppq))
        words = [f"{tr('range_window.to')} {trn('n.ticks', n, n=fmt(n))}"]
        if v.get("dir", "time") != "time" or cls.KEY == "range":
            words.append(tr(f"range_window.{v.get('dir', 'time')}"))
        if cls.KEY == "range":
            words.append(tr(f"range_window.ends_{ends_of(v)}"))
            if v.get("dir") == "time" and v.get("rows"):
                words.append(tr("range_window.rows") + (" + " + tr("range_window.join") if v.get("join") else ""))
        words.append(tr("range_window.steps" if v.get("halves") else "range_window.smooth"))
        if v.get("follow") == "curve":
            words.append(tr("range_window.with_curve"))
        if v.get("graph") and [list(map(float, p)) for p in v["graph"]] != STRAIGHT:
            words.append(tr("defaults.own_graph"))
        return ", ".join(words)

    def __init__(self, app, tgts=None):
        super().__init__(app)
        self.app = app
        setattr(app, self.ATTR, self)
        self.title(tr("range_window.title"))
        self.transient(app)
        self.resizable(False, False)
        s = self.s = app.scale
        self.w, self.h, self.cw = int(440 * s), int(220 * s), int(300 * s)
        self.ml, self.mb = chart_edges(s, (trn("n.ticks", 99999, n=99999),), 56, 22)  # (wider fonts: room)
        self.mr, self.mt = int(12 * s), int(10 * s)
        self.chart_left = chart_edges(s, ("99999999",), 40, 0)[0]  # (the chart's note counts)
        self.tgts = tgts or app.custom_targets()
        # funnels (or the settings for new ones): from the line start to the wall, so no Across / rows / Fit; they
        # can follow the curve
        self.funnel = self.tgts[0] is app.funnel_defaults or self.tgts[0].get("kind") == "funnel"
        self.before = json.dumps(app.shapes)
        self.old = [json.loads(json.dumps(t)) for t in self.tgts]  # (whole: a sliced piece whose Range changes
        # becomes a shape of its own, sliced.moved_by; Cancel gives it back as a piece)
        # each shape's range, kept while it's switched off so switching on brings it back (sh["range_kept"] while
        # it's off; new: 4 times the gate; a funnel's in steps, as its gate first changed)
        clean = funnel_range if self.funnel else clean_range
        mine = self.saved_default()  # (shapes without one start from the user's own default, the pin)
        self.memo = [clean(json.loads(json.dumps(t.get("range") or t.get("range_kept") or mine or
                                                 {"to": t["gate"] * 4, "graph": STRAIGHT, "dir": "time",
                                                  "halves": self.funnel, "exact": not self.funnel})))
                     for t in self.tgts]
        for i, t in enumerate(self.tgts[1:], 1):  # (shapes without a Range on take the one shown: the first's)
            if not t.get("range"):
                self.memo[i] = json.loads(json.dumps(self.memo[0]))
        # Even steps on a shape (user 2026-11-17): every direction works; by keys its sides stay straight or
        # bend with the gates (the "even" dropdown), "Each key row by itself" is off (each row whole cut squares)
        self.even = not self.funnel and any(even_on(t) for t in self.tgts)
        self.dirs = DIRS
        self.closed = False
        self.drag, self.hover, self.bar_hover, self.counts = None, None, None, None
        self.held, self.drag_from = False, None  # (a drag's graph that would make too many notes: not used yet)
        # notes already said yes to: what the shapes make now (asked again only past that and the usual limit)
        self.big_ok = sum(app.note_count(t) or 0 for t in self.tgts if self.placed(t))
        box = ttk.Frame(self, padding=8)
        box.pack(fill="both", expand=True)
        self.on_var = tk.BooleanVar(value=True)
        self.on_tick = ttk.Checkbutton(box, text=tr("range_window.on"), variable=self.on_var,
                                       command=lambda: self.change(None))
        self.on_tick.pack(anchor="w")
        row = ttk.Frame(box)
        row.pack(anchor="w", pady=(6, 0))
        self.gate_vars, self.gate_boxes = {}, {}
        for key in ("from", "to"):
            lb = ttk.Label(row, text=tr(f"range_window.{key}"))
            lb.pack(side="left", padx=(0 if key == "from" else 8, 0))
            var = self.gate_vars[key] = tk.StringVar()
            e = self.gate_boxes[key] = ttk.Entry(row, textvariable=var, width=7)
            e.pack(side="left", padx=4)
            e.bind("<Return>", lambda ev, k=key: (self.on_gate(k), "break")[1])  # (not OK: the window stays)
            e.bind("<FocusOut>", lambda ev, k=key: self.on_gate(k))
            Scrub(app, [(e, var, lambda k=key: self.on_gate(k))], GATE_STEPS, 1, 10 ** 7, label=lb)
            for w in (lb, e):
                Tooltip(w, tr(f"range_window.{key}_tip"))
        # (between From's box and To: drags both, gap kept)
        pair_grip(app, row, [(self.gate_boxes[k], self.gate_vars[k], lambda k=k: self.on_gate(k)) for k in ("from", "to")],
                  GATE_STEPS, 1, 10 ** 7).pack(side="left", after=self.gate_boxes["from"])
        unit_word(ttk.Label(row, foreground=look.HINT), self.gate_vars["to"], "unit.ticks", "unit.tick").pack(
            side="left")
        row = ttk.Frame(box)
        row.pack(anchor="w", pady=(4, 0))
        ttk.Label(row, text=tr("range_window.across")).pack(side="left")
        self.dir_box = ttk.Combobox(row, values=[tr(f"range_window.{d}") for d in self.dirs], state="readonly",
                                    width=24)
        self.dir_box.pack(side="left", padx=4)
        self.dir_box.bind("<<ComboboxSelected>>", lambda e: self.change("dir", self.dirs[self.dir_box.current()]))
        Tooltip(self.dir_box, tr("range_window.dir_tip"))
        if self.funnel:  # (always from the line start to the wall)
            row.pack_forget()
        # Smooth / Steps (every shape), Evenly / With the curve (funnels only, greyed for others)
        self.choice_vars, self.choice_btns = {}, {}
        for key, choices in (("halves", (("smooth", False), ("steps", True))),
                             ("follow", (("evenly", "time"), ("with_curve", "curve")))):
            row = ttk.Frame(box)
            row.pack(anchor="w", pady=(4, 0))
            ttk.Label(row, text=tr(f"range_window.{key}")).pack(side="left", padx=(0, 4))
            var = self.choice_vars[key] = tk.StringVar()
            self.choice_btns[key] = []
            for name, value in choices:
                b = ttk.Radiobutton(row, text=tr(f"range_window.{name}"), value=name, variable=var,
                                    command=lambda key=key, value=value: self.change(key, value))
                b.pack(side="left", padx=(0, 6))
                Tooltip(b, tr(f"range_window.{name}_tip"))
                self.choice_btns[key].append(b)
        self.rows_var, self.join_var = tk.BooleanVar(), tk.BooleanVar()
        self.rows_check = ttk.Checkbutton(box, text=tr("range_window.rows"), variable=self.rows_var,
                                          command=lambda: self.change("rows", self.rows_var.get()))
        Tooltip(self.rows_check, tr("range_window.rows_tip"))
        self.join_check = ttk.Checkbutton(box, text=tr("range_window.join"), variable=self.join_var,
                                          command=lambda: self.change("join", self.join_var.get()))
        Tooltip(self.join_check, tr("range_window.join_tip"))
        ends_row = ttk.Frame(box)
        ttk.Label(ends_row, text=tr("range_window.ends")).pack(side="left")
        self.ends_box = ttk.Combobox(ends_row, values=[tr(f"range_window.ends_{e}") for e in ENDS], state="readonly",
                                     width=24)
        self.ends_box.pack(side="left", padx=4)
        self.ends_box.bind("<<ComboboxSelected>>", lambda e: self.change_ends(ENDS[self.ends_box.current()]))
        Tooltip(self.ends_box, tr("range_window.ends_tip"))
        even_row = ttk.Frame(box)  # (Even steps shapes, by keys: straight sides or bent with the gates)
        ttk.Label(even_row, text=tr("range_window.even")).pack(side="left")
        self.even_box = ttk.Combobox(even_row, values=[tr("range_window.even_straight"), tr("range_window.even_bend")],
                                     state="readonly", width=24)
        self.even_box.pack(side="left", padx=4)
        self.even_box.bind("<<ComboboxSelected>>", lambda e: self.change("even_bend", self.even_box.current() == 1))
        Tooltip(self.even_box, tr("range_window.even_tip"))
        if not self.funnel:
            self.rows_check.pack(anchor="w", pady=(4, 0))
            self.join_check.pack(anchor="w", padx=(int(20 * s), 0))
            ends_row.pack(anchor="w", pady=(4, 0))
            if self.even:
                even_row.pack(anchor="w", pady=(4, 0))
        self.info = ttk.Label(box, text="")
        self.info.pack(anchor="w", pady=(6, 0))
        row = ttk.Frame(box)
        row.pack(anchor="w", pady=4)
        cv = self.canvas = tk.Canvas(row, width=self.w, height=self.h, bg=look.CHART_BG, highlightthickness=1,
                                     highlightbackground=look.CHART_BORDER, cursor="crosshair")
        cv.pack(side="left")
        ch = self.chart = tk.Canvas(row, width=self.cw, height=self.h, bg=look.CHART_BG, highlightthickness=1,
                                    highlightbackground=look.CHART_BORDER)
        ch.pack(side="left", padx=(6, 0))
        ch.bind("<Motion>", lambda e: self.on_bar_hover(e.x))
        ch.bind("<Leave>", lambda e: self.on_bar_hover(None))
        row = ttk.Frame(box)
        row.pack(fill="x")
        self.preset_btns = []
        for key, pts in PRESETS:
            b = ttk.Button(row, text=tr(key), command=lambda pts=pts: self.set_points(pts))
            b.pack(side="left", padx=(0, 4))
            self.preset_btns.append(b)
        ttk.Label(box, text=tr("range_window.hint"), foreground=look.HINT, font=look.font(8), justify="left",
                  wraplength=self.w + self.cw).pack(anchor="w", pady=(6, 0))
        row = ttk.Frame(box)
        row.pack(anchor="e", pady=(6, 0))
        self.pin_row(row)
        ttk.Button(row, text=tr("range_window.ok"), command=self.ok).pack(side="left")
        ttk.Button(row, text=tr("range_window.cancel"), command=self.cancel).pack(side="left", padx=(4, 0))
        cv.bind("<ButtonPress-1>", self.press)
        cv.bind("<B1-Motion>", self.motion)
        cv.bind("<ButtonRelease-1>", self.release)
        cv.bind("<ButtonPress-3>", self.point_menu)
        cv.bind("<Motion>", self.on_hover)
        cv.bind("<Leave>", lambda e: self.on_hover(None))
        self.bind("<Escape>", lambda e: self.cancel())
        help_page(self, self.app, "funnel" if self.KEY == "funnel_range" else "fill")  # (THE CONTROL SCHEME: F1 = this window's page)
        self.bind("<Return>", lambda e: self.ok())
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        if not self.fits():  # (on at once, unless that's too many notes for the user)
            self.on_var.set(False)
        self.store()
        self.hist = LocalUndo(self, self.state, self.put_state)
        self.update_idletasks()
        self.geometry(f"+{app.winfo_rootx() + 120}+{app.winfo_rooty() + 120}")
        remember_place(self, "range")
        self.grab_set()  # (the shapes it works on stay picked while it's open)
        self.focus_set()

    # ---- the shapes

    @property
    def pts(self):
        return self.memo[0]["graph"]

    def placed(self, t):
        """Not the settings for new shapes."""
        return t is not self.app.custom_defaults and t is not self.app.funnel_defaults

    def gates(self):
        """The first and second gate in ticks (the first target's)."""
        return (max(1, math.floor(self.tgts[0]["gate"] * self.app.ppq + 0.5)),
                max(1, math.floor(self.memo[0]["to"] * self.app.ppq + 0.5)))

    def state(self):
        return json.dumps([self.on_var.get(), self.memo, [t["gate"] for t in self.tgts]])

    def put_state(self, state):
        self.drag, self.held = None, False
        on, self.memo, gates = json.loads(state)
        self.on_var.set(on)
        for t, g in zip(self.tgts, gates):
            t["gate"] = g
        self.store()

    def store(self):
        """Put the window's settings on the shapes and show them."""
        on = self.on_var.get()
        for t, m in zip(self.tgts, self.memo):
            before = dict(t)
            t.pop("range", None)
            t.pop("range_kept", None)
            t["range" if on else "range_kept"] = json.loads(json.dumps(m))
            if self.even and self.placed(t) and even_on(t) and stores_snap(t):  # (Even steps: stored for
                t["pts"], t["strokes"], free = range_restored(before, t, self.app.ppq)  # the new Range)
                if free:
                    t["even_free"] = free
        if not self.editing_default:  # (a stand-in shape: nothing in the main window changes)
            self.app.shapes_changed()
            self.app.sync_panel()  # (the panel's Range-on rows while the window is open, hunt 2026-11-17)
        self.count = sum(self.app.note_count(t) or 0 for t in self.tgts if self.placed(t))

        def counted():  # (the chart from notes made in the background when not remembered: App.notes_soon)
            if not self.winfo_exists():
                return
            self.counts = self.spread()
            self.show_boxes()
            self.draw_chart()
        self.show_boxes()
        self.draw()
        self.app.notes_soon(self.spread_shapes(), counted, "range")

    def spread_shapes(self):
        """The shapes whose notes spread reads (notes_of)."""
        if not self.on_var.get():
            return []
        out = []
        for t in self.tgts:
            if not self.placed(t) or not t.get("range"):
                continue
            if self.funnel:
                if t["fill"] == "spam" and t.get("cut"):
                    out.append(t)
            elif t.get("fill") in SPAM_FILLS:
                out.append(self.bare(t))
        return out

    @staticmethod
    def bare(t):
        """t as spread counts it: without Strum / Claw / Trim pages (they move notes, not their gates)."""
        bare = {k: v for k, v in t.items() if k != "fx"}
        fx = [st for st in t.get("fx") or () if st["tool"] not in ("strum", "claw", "trim")]
        if any(st["tool"] == "chop" for st in fx):
            bare["fx"] = fx
        return bare

    def spread(self):
        """How many notes get each gate from From to To (the first shape's; others' gates outside left out), or None
        while the Range is off. Counted without Strum / Claw pages (they move notes, not their gates)."""
        self.odd = 0  # (Exact: notes stretched / trimmed where the gates couldn't add up, for the info line)
        if not self.on_var.get():
            return None
        a, b = self.gates()
        n = abs(b - a) + 1
        out = np.zeros(n, np.int64)
        for t in self.tgts:
            if not self.placed(t) or not t.get("range"):
                continue
            if self.funnel:  # (a funnel's notes come with their gates: funnel.py)
                if t["fill"] == "spam":  # (a sliced piece: its own notes' lengths, the ones cut at its cut shorter)
                    gates = funnel_gates(t, self.app.ppq) if not t.get("cut") else np.diff(
                        self.app.notes_of(t)[:, :2], axis=1).ravel()
                    j = (gates - a) * (1 if b >= a else -1)
                    out += np.bincount(j[(j >= 0) & (j < n)], minlength=n)
                continue
            if t.get("fill") not in SPAM_FILLS:
                continue
            bare = self.bare(t)
            notes = self.app.notes_of(bare)
            if not len(notes):
                continue
            r = t["range"]
            if r.get("exact") and "fx" not in bare and exact_ok(r, a, b):  # (a Chop page cuts them shorter)
                real = notes[:, 1] - notes[:, 0]
                self.odd += int(((real < min(a, b)) | (real > max(a, b))).sum())
            j = (range_gates(bare, notes, self.app.ppq) - a) * (1 if b >= a else -1)
            out += np.bincount(j[(j >= 0) & (j < n)], minlength=n)
        return out

    def fits(self, trial=None, ask=True):
        """The picked shapes (trial: these instead, as they'd be) make few enough notes, or the user says go on
        (the same question as a typed gate; asked again only for more notes than they already said yes to)."""
        if trial is None:
            on = self.on_var.get()
            trial = [dict({k: v for k, v in t.items() if k != "range"}, **({"range": m} if on else {}))
                     for t, m in zip(self.tgts, self.memo) if self.placed(t)]
        total = sum(self.app.note_count(t) for t in trial)
        if total <= self.big_ok or not big_ask.trouble(self.app, "notes", total)[0]:
            return True
        if ask and big_ask.ask(self.app, "notes", total, parent=self):
            self.big_ok = total
            return True
        return False

    def change(self, key, value=None, mark=True):
        """key (to / dir / graph) set on every shape's range (None: only on / off changed). Too many notes: asked
        first (while a point is dragged: when it's let go, the graph alone moves till then)."""
        old = json.loads(json.dumps(self.memo))
        if key:
            for m in self.memo:
                m[key] = json.loads(json.dumps(value))
                if key == "follow" and value != "curve":  # (saved only when it follows the curve)
                    del m[key]
        if self.drag is not None and not self.fits(ask=False):
            self.held = True
            return self.draw()
        if self.drag is None and not self.fits():
            self.memo = old
            if key is None:
                self.on_var.set(not self.on_var.get())
            self.show_boxes()
            return self.draw()
        self.held = False
        self.store()
        if mark:
            self.hist.mark()

    def change_ends(self, ends):
        """Ends picked: Leave as is / Stretch to the edges (sh["range"]["fit"]) / Exact (sh["range"]["exact"])."""
        old = json.loads(json.dumps(self.memo))
        self.memo = [with_ends(m, ends) for m in self.memo]
        if not self.fits():
            self.memo = old
            return self.show_boxes()
        self.store()
        self.hist.mark()

    def set_points(self, pts):
        self.change("graph", [list(p) for p in pts])

    def show_boxes(self):
        on = self.on_var.get()
        a, b = self.gates()
        for key, beats in (("from", self.tgts[0]["gate"]), ("to", self.memo[0]["to"])):
            self.gate_vars[key].set(fmt(gate_ticks(beats, self.app.ppq)))  # (whole ticks, as the notes use)
            self.gate_boxes[key].config(style="TEntry", state="normal" if on else "disabled")
        self.dir_box.current(self.dirs.index(self.memo[0]["dir"]) if self.memo[0]["dir"] in self.dirs else 0)
        self.dir_box.config(state="readonly" if on else "disabled")
        time = on and self.memo[0]["dir"] == "time"  # (each key row by itself: left to right only)
        self.rows_var.set(self.memo[0]["rows"])
        self.even_box.current(1 if self.memo[0].get("even_bend") else 0)
        self.even_box.config(state="readonly" if on else "disabled")  # (time too: user 2026-11-17, the curve)
        time = time and not self.even  # (Even steps: every row whole cut squares, never its own graph)
        self.rows_check.config(state="normal" if time else "disabled")
        self.join_var.set(self.memo[0]["join"])
        self.join_check.config(state="normal" if time and self.memo[0]["rows"] else "disabled")
        ends = ends_of(self.memo[0])
        self.ends_box.current(ENDS.index(ends))
        self.ends_box.config(state="readonly" if on else "disabled")
        self.choice_vars["halves"].set("steps" if self.memo[0].get("halves") else "smooth")
        self.choice_vars["follow"].set("with_curve" if self.memo[0].get("follow") == "curve" else "evenly")
        for key, ok in (("halves", on), ("follow", on and self.funnel)):
            for btn in self.choice_btns[key]:
                btn.config(state="normal" if ok else "disabled")
        for btn in self.preset_btns:
            btn.config(state="normal" if on else "disabled")
        # (QoL H: greyed controls say why)
        off = tr("range_window.why_off")
        for w in (*self.gate_boxes.values(), self.dir_box, self.even_box, self.ends_box, *self.preset_btns,
                  *self.choice_btns["halves"]):
            greyed_why(w, off)
        for btn in self.choice_btns["follow"]:
            greyed_why(btn, off if not on else tr("range_window.why_follow"))
        greyed_why(self.rows_check, off if not on else tr("range_window.why_even") if self.even
                   else tr("range_window.why_rows"))
        greyed_why(self.join_check, off if not on else tr("range_window.why_even") if self.even
                   else tr("range_window.why_rows") if self.memo[0]["dir"] != "time" else tr("range_window.why_join"))
        self.info.config(text=tr("range_window.info", a=a, b=b) +
                         (trn("range_window.notes", self.count, n=self.count) if self.count else "") +
                         (tr("range_window.no_step") if on and self.memo[0].get("halves") and a != b
                          and not steps_to(a, b) else "") +  # (Steps: no halving / doubling fits)
                         (tr("range_window.no_exact") if on and not self.funnel and ends == "exact"
                          and not exact_ok(self.memo[0], a, b) else "") +
                         (trn("range_window.odd", self.odd, n=self.odd) if on and getattr(self, "odd", 0) else ""))

    def on_gate(self, key):
        """From (the spam gate itself) or To typed / stepped."""
        if self.closed or str(self.gate_boxes[key].cget("state")) == "disabled":
            return
        now = self.tgts[0]["gate"] if key == "from" else self.memo[0]["to"]
        try:
            ticks = calc(self.gate_vars[key].get())
            if not 0.5 <= ticks <= 10 ** 7:
                raise ValueError
        except (ValueError, ZeroDivisionError):  # (not a number, or out of range: the box goes back, user)
            return self.gate_vars[key].set(fmt(gate_ticks(now, self.app.ppq)))
        ticks = math.floor(ticks + 0.5)  # (whole ticks, user)
        self.gate_vars[key].set(fmt(ticks))
        if ticks == gate_ticks(now, self.app.ppq):  # (the same whole ticks: kept as it is, in beats)
            return
        beats = ticks / self.app.ppq
        placed = [(t, m) for t, m in zip(self.tgts, self.memo) if self.placed(t)]
        if key == "from":
            trial = [dict(t, gate=beats, range=m) for t, m in placed]
        else:
            trial = [dict(t, range=dict(m, to=beats)) for t, m in placed]
        if not self.fits(trial):
            return self.show_boxes()
        if key == "from":
            for t in self.tgts:
                t["gate"] = beats
            self.store()
            self.hist.mark("from")
        else:
            self.change("to", beats, mark=False)
            self.hist.mark("to")

    def take_typing(self):
        for key in self.gate_boxes:  # (a number typed without Enter counts too)
            self.on_gate(key)

    def ok(self):
        self.take_typing()
        self.closed = True
        if json.dumps(self.app.shapes) != self.before:
            self.app.add_undo_step(self.before, tr("range_window.step"))
        self.close()

    def cancel(self):
        self.closed = True
        self.app.stop_soon("range")  # (trial notes for settings now dropped; OK keeps its job: they're the shapes')
        for t, old in zip(self.tgts, self.old):
            t.clear()
            t.update(old)
        self.app.shapes_changed()
        self.close()

    def close(self):
        setattr(self.app, self.ATTR, None)
        self.grab_release()
        self.destroy()
        if self.editing_default:
            return
        if self.funnel:
            self.app.sync_funnel()
        else:
            self.app.sync_custom()

    # ---- drawing

    def draw(self):
        cv, s = self.canvas, self.s
        on = self.on_var.get()
        cv.delete("all")
        a, b = self.gates()
        x0, x1, top, bot = self.u2x(0), self.u2x(1), self.y2c(1), self.y2c(0)
        for j in range(1, 4):
            cv.create_line(self.u2x(j / 4), top, self.u2x(j / 4), bot, fill=look.CHART_GRID)
        halves = self.memo[0].get("halves")
        for k in range(5):  # gate labels at 0, 25 ... 100 % of the way
            y = k / 4
            g = y_gate(a, b, y, halves)
            cv.create_line(x0, self.y2c(y), x1, self.y2c(y), fill=look.CHART_GRID)
            cv.create_text(x0 - 4 * s, self.y2c(y), text=trn("n.ticks", g, n=g), anchor="e", fill=look.LABEL,
                           font=look.font(7))
        cv.create_rectangle(x0, top, x1, bot, outline=look.CHART_FRAME)
        ends = {"time": ("left", "right"), "keys": ("low", "high"), "keys_down": ("high", "low")}[self.memo[0]["dir"]]
        if self.memo[0]["dir"] == "time" and self.memo[0]["rows"]:
            ends = ("row_start", "row_end")
        if self.funnel:
            ends = ("line_start", "wall")
        cv.create_text(x0, bot + 4 * s, text=tr(f"range_window.{ends[0]}"), anchor="nw", fill=look.LABEL,
                       font=look.font(7))
        cv.create_text(x1, bot + 4 * s, text=tr(f"range_window.{ends[1]}"), anchor="ne", fill=look.LABEL,
                       font=look.font(7))
        # the whole-tick gates the notes get (pale steps)
        span = (b - a) or 1
        if on and few_steps(self.pts, a, b, halves):
            line = []
            for u0, u1, g in gate_steps(self.pts, a, b, halves):
                y = self.y2c((g - a) / span if b != a else 0)
                line += [self.u2x(u0), y, self.u2x(u1), y]
            if len(line) >= 4:
                cv.create_line(*line, fill=look.CHART_LINE_FAINT, width=max(1, round(2 * s)))
        lw = max(1, round(1.5 * s))
        colour = look.CHART_LINE if on else OFF_COLOR
        cv.create_line(*[c for u, y in self.pts for c in (self.u2x(u), self.y2c(y))], fill=colour, width=lw)
        r = 4 * s
        for i, (u, y) in enumerate(self.pts):
            x, yy = self.u2x(u), self.y2c(y)
            shape = cv.create_rectangle if i in (0, len(self.pts) - 1) else cv.create_oval
            shape(x - r, yy - r, x + r, yy + r, fill=look.CHART_POINT, outline=colour, width=lw)
        at = self.pts[self.drag] if self.drag is not None else self.hover
        if at is not None and on:
            g = y_gate(a, b, float(at[1]), halves)
            cv.create_text(x1 - 4 * s, top + 4 * s, text=tr("range_window.at", at=fmt(round(at[0] * 100, 1)),
                                                                 ticks=trn("n.ticks", g, n=g)),
                           anchor="ne", fill=look.VALUE, font=look.font(8))

    def chart_bins(self):
        """(gates per bar, notes in each bar, plot left, plot width)."""
        s = self.s
        left, width = self.chart_left, self.cw - self.chart_left - int(8 * s)
        per = max(1, math.ceil(len(self.counts) * BAR_PX * s / width))
        bins = np.add.reduceat(self.counts, np.arange(0, len(self.counts), per))
        return per, bins, left, width

    def can_get(self, per):
        """For each bar: does it hold a gate notes can get? (Steps: only the halvings; the rest left blank, not
        red.)"""
        a, b = self.gates()
        gates = a + (1 if b >= a else -1) * np.arange(len(self.counts))
        ok = np.ones(len(gates), bool) if not self.memo[0].get("halves") else halved(gates, a, b) == gates
        return np.add.reduceat(ok, np.arange(0, len(ok), per)) > 0

    def draw_chart(self):
        """Notes per gate: a bar for each gate from From (left) to To (right); red marks for gates no note gets."""
        ch, s = self.chart, self.s
        ch.delete("all")
        top, bot = int(22 * s), self.h - self.mb
        ch.create_text(int(6 * s), int(4 * s), text=tr("range_window.spread"), anchor="nw", fill=look.LABEL,
                       font=look.font(8))
        if self.counts is None:
            ch.create_rectangle(self.chart_left, top, self.cw - int(8 * s), bot, outline=OFF_COLOR)
            return
        a, b = self.gates()
        sign = 1 if b >= a else -1
        per, bins, left, width = self.chart_bins()
        most = max(1, int(bins.max()))
        for v in sorted({0, most, most // 2} if most >= 2 else {0, most}):
            y = bot - v / most * (bot - top)
            ch.create_line(left, y, left + width, y, fill=look.CHART_BAND)
            ch.create_text(left - 4 * s, y, text=str(v), anchor="e", fill=look.LABEL, font=look.font(7))
        bw = width / len(bins)
        gap = 1 if bw >= 4 else 0
        can = self.can_get(per)
        for i, v in enumerate(bins.tolist()):
            x0 = left + i * bw
            hot = i == self.bar_hover
            if v:
                ch.create_rectangle(x0, bot - v / most * (bot - top), x0 + bw - gap, bot, width=0,
                                    fill=BAR_HOT if hot else BAR)
            elif can[i]:
                ch.create_rectangle(x0, bot - max(2, round(3 * s)), x0 + bw - gap, bot, width=0,
                                    fill=BAR_HOT if hot else NONE)
        ch.create_line(left, bot, left + width, bot, fill=look.CHART_FRAME)
        marks = min(len(bins), 5)  # gate numbers under a few bars, both ends included
        for k in range(marks):
            i = round(k * (len(bins) - 1) / max(1, marks - 1))
            anchor = "nw" if k == 0 and marks > 1 else "ne" if k == marks - 1 and marks > 1 else "n"
            x = left + i * bw + (0 if anchor == "nw" else bw if anchor == "ne" else bw / 2)
            ch.create_text(x, bot + 4 * s, text=str(a + sign * i * per), anchor=anchor, fill=look.LABEL,
                           font=look.font(7))
        if self.bar_hover is not None and self.bar_hover < len(bins):
            i = self.bar_hover
            g0, g1 = a + sign * i * per, a + sign * min(len(self.counts) - 1, (i + 1) * per - 1)
            notes = trn("n.notes", int(bins[i]), n=int(bins[i]))
            text = (tr("range_window.spread_at", ticks=trn("n.ticks", g0, n=g0), notes=notes) if g0 == g1 else
                    tr("range_window.spread_at_many", g0=g0, g1=g1, notes=notes))
            ch.create_text(self.cw - 6 * s, int(4 * s), text=text, anchor="ne", fill=look.VALUE, font=look.font(8))

    def on_bar_hover(self, x):
        self.bar_hover = None
        if x is not None and self.counts is not None:
            per, bins, left, width = self.chart_bins()
            i = math.floor((x - left) / width * len(bins))
            self.bar_hover = i if 0 <= i < len(bins) else None
        self.draw_chart()

    # ---- mouse

    def press(self, e):
        if not self.on_var.get() or menu_click(e):  # (the click that closed the right-click menu: nothing)
            return
        i = self.point_at(e.x, e.y)
        self.drag_from = json.loads(json.dumps(self.memo))  # (put back if the notes it makes are too many)
        if i is None:
            u, y = self.snapped(e)
            if u <= 1e-9 or u >= 1 - 1e-9:
                return
            pts = [list(p) for p in self.pts]
            i = next(j for j, p in enumerate(pts) if p[0] > u)
            pts.insert(i, [u, y])
            self.drag = i
            self.change("graph", pts, mark=False)
        self.drag = i
        self.draw()

    def motion(self, e):
        i = self.drag
        if i is None:
            return
        u, y = self.snapped(e)
        pts = [list(p) for p in self.pts]
        if i in (0, len(pts) - 1):
            u = pts[i][0]  # (the ends stay at the shape's edges)
        else:
            u = min(max(u, pts[i - 1][0]), pts[i + 1][0])
        if [u, y] != pts[i]:
            pts[i] = [u, y]
            self.change("graph", pts, mark=False)

    def release(self, e):
        if self.drag is None:
            return
        self.drag = None
        if self.held:  # (the graph moved further than the notes: asked now)
            if not self.fits():
                self.memo = self.drag_from
            self.held = False
            self.store()
        self.draw()
        self.hist.mark()

    def points_editable(self):
        return self.on_var.get()

    def delete_point(self, i):
        """Right-click menu > Delete point (the ends stay: THE CONTROL SCHEME)."""
        if not self.on_var.get() or not 0 < i < len(self.pts) - 1 or self.drag is not None:  # (not mid-drag)
            return
        pts = [list(p) for p in self.pts]
        del pts[i]
        self.change("graph", pts)

    def on_hover(self, e):
        self.hover = None
        if e is not None and self.drag is None and self.ml <= e.x <= self.w - self.mr:
            u = self.x2u(e.x)
            self.hover = [u, float(np.interp(u, [p[0] for p in self.pts], [p[1] for p in self.pts]))]
        self.draw()


class FunnelRangeGraph(RangeGraph):
    """The same window on funnels: their own default (from the line start to the wall: no keys / rows / ends)."""
    KEY = "funnel_range"
    ATTR = "funnel_range_graph"

    @classmethod
    def clean_saved(cls, v):
        return funnel_range(v)

    @classmethod
    def default_title(cls):
        return tr("defaults.funnel_range")

    @classmethod
    def stand_in(cls):
        return {"kind": "funnel", "fill": "spam", "gate": 0.0625}


def range_editor(cls):
    """The Range window changing the user's DEFAULT only (Settings → User set defaults; like
    default_pin.default_editor): a stand-in shape, no note counts, From (the shape's own gate) and the on / off tick
    greyed; OK saves, Cancel changes nothing."""
    class Editor(cls):
        ATTR = cls.ATTR + "_defaults"
        editing_default = True

        def __init__(self, app, done=None):
            fake = cls.stand_in()
            saved = self.saved_default()
            if saved is not None:
                fake["range"] = saved
            self.done = done
            super().__init__(app, [fake])
            self.title(tr("defaults.edit_title", name=cls.default_title()))

        def placed(self, t):
            return False  # (no notes counted or asked about)

        def pin_row(self, row):
            """(no pin here: OK is what saves)"""

        def show_boxes(self):
            super().show_boxes()
            self.gate_boxes["from"].config(state="disabled")
            self.on_tick.state(["disabled"])
            greyed_why(self.gate_boxes["from"], tr("range_window.why_default_from"))
            greyed_why(self.on_tick, tr("range_window.why_default_on"))

        def ok(self):
            self.take_typing()
            self.save_default()
            self.closed = True
            self.close()

        def cancel(self):
            self.closed = True
            self.close()
    Editor.__name__ = cls.__name__ + "Default"
    return Editor


def open_range_graph(app):
    app.settle_windows()  # (a claw / sustain... being tried = its own step before this window's)
    tgts = app.skip_hz(app.custom_targets())  # (a Hz bass picked too: left out, after a warning)
    if tgts:
        RangeGraph(app, tgts)


def open_funnel_range(app):
    """The same window for the selected funnels (or the settings for new ones)."""
    app.settle_windows()
    tgts = app.skip_hz(app.funnel_targets())  # (a Hz bass funnel picked too: left out, after a warning)
    if tgts and not app.funnel_draft():
        FunnelRangeGraph(app, tgts)
