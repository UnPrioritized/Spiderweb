"""The Sustain window (right-click "Sustain..."; sustain.py): the selected shapes' notes held on, for lagging out MIDI
players. "Sustain notes" on / off, how long a gap may be and still be held over (Auto, worked out from each shape's
own notes, or typed), each note's longest length, and where the sustain stops (every N, or points put by hand: the
piano roll shows them as lines while the shape is selected, roll_sustain.py). Lengths are kept in beats (a PPQ
change keeps the look) and shown in ticks or beats (the user's pick, settings.ini).

Opening it puts Sustain on (the menu item is how it's put on). Changes show on the piano roll at once. The piano roll
can be used while it's open: the window follows the selection, and before anything else changes there, the change
being tried out is kept as its own undo step (settle, like the note tool windows). OK keeps it (one undo step),
Cancel / Esc / X puts back what changed since. Ctrl+Z / Ctrl+Y step through the changes made in it (on the piano roll
too while it's open: the stops are dragged there)."""

import json
import math
import tkinter as tk
from tkinter import ttk

import numpy as np

from files import settings
from files.lang import tr, trn
from files.mathexpr import calc, fmt
from notes.sustain import (MOST_GAP, MOST_PAST, MOST_PIECES, MOST_POINTS, auto_gap, clean_sustain, is_sustained,
                           stop_share, stop_tick, carry_shares, stop_ticks, sustained, too_many_pieces)
from window.widgets import help_page
from window import look
from window.default_pin import DefaultPin
from window.widgets import LocalUndo, Scrub, Tooltip, remember_place, traced, unit_text
from window.widgets_tips import greyed_why


def target_indices(app):
    """Indices of the selected shapes Sustain works on: no Hz bass (repeats would ruin its sound), no image (its notes
    are its picture, user's decision)."""
    return [i for i in sorted(app.sels)
            if i < len(app.shapes) and not app.shapes[i].get("hz") and "picture" not in app.shapes[i]]


def sustain_targets(app):
    return [app.shapes[i] for i in target_indices(app)]


def bare_notes(app, sh):
    """Shape sh's notes without its Sustain (the hand-put stops are shares of these)."""
    return np.asarray(app.notes_of({k: v for k, v in sh.items() if k != "sustain"}))


def carry_stops(app, olds, news):
    """Moves hand-put stops from old shapes to new ones (Slice, Join, merges) as shares of each new shape's notes; a
    piece keeps only its own stops."""
    got = [((o.get("sustain") or {}).get("stops") or {}).get("at") for o in olds]
    if not any(got):
        return
    old = [(at, bare_notes(app, o)) for at, o in zip(got, olds) if at]
    top = max((int(n[:, 1].max()) for _, n in old if len(n)), default=0)
    for sh in news:
        st = (sh.get("sustain") or {}).get("stops")
        if isinstance(st, dict):
            st["at"] = carry_shares(old, bare_notes(app, sh), top)


def own_part(sh):
    """The part this window changes: the Sustain and the Add between mark ("-": none)."""
    return [sh.get("sustain"), (sh.get("between") or {}).get("sus", "-")]


def put_own(sh, part):
    sus, mark = part
    if sus is None:
        sh.pop("sustain", None)
    else:
        sh["sustain"] = sus
    b = sh.get("between")
    if isinstance(b, dict):
        if mark == "-":
            b.pop("sus", None)
        else:
            b["sus"] = mark


LENGTHS = ("gap", "most", "every")  # lengths in beats; "from" goes with "every"


def without_points(sus):
    """A Sustain as a default holds it: hand-put stops left out (user 2026-11-23), the ticks kept."""
    sus = dict(sus)
    if isinstance(sus.get("stops"), dict):
        sus["stops"] = dict(sus["stops"], at=[])
    return sus


class SustainWindow(DefaultPin, tk.Toplevel):
    notes_pass = True  # clicks don't wait for background notes (notes_wait.pass_window)
    KEY = "sustain"  # shape-defaults.ini section name
    ATTR = "sustain_window"

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        setattr(app, self.ATTR, self)
        self.title(tr("sustain.title"))
        self.transient(app)
        self.resizable(False, False)
        self.closed = False
        self.ppq = app.ppq
        self.idx = []  # shape numbers in app.shapes
        self.shown_beats = str(settings.get("sustain", "unit", "")).strip().lower() == "beats"
        self.unit = tk.StringVar(value="beats" if self.shown_beats else "ticks")
        self.units, self.scrubs = [], []  # [Scrub, its lowest in ticks]
        box = ttk.Frame(self, padding=10)
        box.pack(fill="both", expand=True)
        self.what = ttk.Label(box, text=tr("sustain.nothing"), foreground=look.HINT)
        self.on_var = tk.BooleanVar(value=True)
        self.on_tick = ttk.Checkbutton(box, text=tr("sustain.on"), variable=self.on_var,
                                       command=lambda: self.put_all("on"))
        self.on_tick.pack(anchor="w")
        Tooltip(self.on_tick, tr("sustain.on_tip"))
        ttk.Label(box, text=tr("sustain.hold")).pack(anchor="w", pady=(8, 2))
        self.mode = tk.StringVar(value="")
        self.auto_btn = ttk.Radiobutton(box, text="", value="auto", variable=self.mode, command=self.put_mode)
        self.auto_btn.pack(anchor="w", padx=(int(16 * app.scale), 0))
        Tooltip(self.auto_btn, tr("sustain.auto_tip"))
        row = ttk.Frame(box)
        row.pack(anchor="w", padx=(int(16 * app.scale), 0), pady=(2, 0))
        self.own_btn = ttk.Radiobutton(row, text="", value="own", variable=self.mode, command=self.put_mode)
        self.own_btn.pack(side="left")
        self.gap_var = tk.StringVar(value="")
        e = self.gap_box = ttk.Entry(row, textvariable=self.gap_var, width=8)
        e.pack(side="left")
        e.bind("<Return>", lambda ev: (self.on_gap(), "break")[1])  # Enter here only applies the box; the window stays
        # open.
        e.bind("<FocusOut>", lambda ev: self.on_gap())
        lb = self.gap_unit = self.unit_label(row, self.gap_var)
        self.scrub(e, self.gap_var, self.on_gap, lb, 0)
        for w in (self.own_btn, e, lb):
            Tooltip(w, tr("sustain.own_tip"))
        ttk.Separator(box).pack(fill="x", pady=(10, 6))
        self.rows = {}  # key -> [tick var, box var, box, tick widget, last-used text] (tick None for "from")
        self.length_row(self.new_row(box), "most")
        row = self.new_row(box)
        self.length_row(row, "every")
        self.length_row(row, "from", tick=False)
        self.points = []  # each shape's hand-put stops, as shares
        self.stops_on = tk.BooleanVar(value=False)
        self.past = tk.BooleanVar(value=False)
        row = self.new_row(box)
        self.stops_tick = ttk.Checkbutton(row, text=tr("sustain.stops"), variable=self.stops_on,
                                          command=lambda: self.put_all("stops"))
        self.stops_tick.pack(side="left")
        Tooltip(self.stops_tick, tr("sustain.stops_tip"))
        self.add_btn = ttk.Button(row, text=tr("sustain.add_stop"), command=self.add_stop)
        self.add_btn.pack(side="left", padx=(6, 0))
        Tooltip(self.add_btn, tr("sustain.add_stop_tip"))
        self.clear_btn = ttk.Button(row, text=tr("sustain.clear_stops"), command=self.clear_stops)
        self.clear_btn.pack(side="left", padx=(4, 0))
        self.count = ttk.Label(row, text="")
        self.count.pack(side="left", padx=(6, 0))
        row = self.new_row(box)
        self.past_tick = ttk.Checkbutton(row, text=tr("sustain.past"), variable=self.past,
                                         command=lambda: self.put_all("past"))
        self.past_tick.pack(side="left", padx=(int(16 * app.scale), 0))
        Tooltip(self.past_tick, tr("sustain.past_tip"))
        self.warn = ttk.Label(box, text="", foreground=look.WARN)  # shown only while stops can't be put on
        self.memo = []  # [(notes, what, value)]: cached while a shape's notes stay the same
        ttk.Separator(box).pack(fill="x", pady=(10, 6))
        self.warn_after = box.winfo_children()[-1]
        row = self.new_row(box)
        ttk.Label(row, text=tr("sustain.unit")).pack(side="left")
        for value in ("ticks", "beats"):
            ttk.Radiobutton(row, text=tr("sustain.unit_" + value), value=value, variable=self.unit,
                            command=self.set_unit).pack(side="left", padx=(6, 0))
        from window.edit_line import EditLine
        self.edit_line = EditLine(box, app, "sustain", row, order=False)
        row = ttk.Frame(box)
        row.pack(anchor="e", pady=(10, 0))
        self.pin_row(row)
        ttk.Button(row, text=tr("range_window.ok"), command=self.ok).pack(side="left")
        ttk.Button(row, text=tr("range_window.cancel"), command=self.cancel).pack(side="left", padx=(4, 0))
        self.bind("<Escape>", lambda ev: self.cancel())
        help_page(self, self.app, "sustain")  # F1 = this window's help page
        self.bind("<Return>", lambda ev: self.ok())
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.on, self.vals, self.offs, self.pasts = [], {k: [] for k in LENGTHS + ("from",)}, [], []
        self.hist = LocalUndo(self, self.state, self.put_state, main=app.last_step)
        self.bind("<Control-Key>", lambda e: "break")  # piano roll shortcuts wait until it's closed
        self.retarget(start=True)
        self.update_idletasks()
        self.geometry(f"+{app.winfo_rootx() + 160}+{app.winfo_rooty() + 160}")
        remember_place(self, "sustain")
        self.focus_set()

    @property
    def tgts(self):
        return [self.app.shapes[i] for i in self.idx if i < len(self.app.shapes)]

    def targets(self):
        return target_indices(self.app)

    # ---- the user's own default ("use as default" pin, window/default_pin.py)

    @classmethod
    def clean_saved(cls, v):
        v = clean_sustain(v)
        return None if v is None else without_points(v)

    def can_save_default(self):
        return bool(self.idx) and any(self.on)

    def default_now(self):
        """The first shape's Sustain, hand-put stops left out."""
        if not self.idx:
            return None
        self.take_typing()
        i = next((i for i, on in enumerate(self.on) if on), 0)
        sus = self.tgts[i].get("sustain") if i < len(self.tgts) else None
        return without_points(sus) if isinstance(sus, dict) else None

    @classmethod
    def program_default(cls):
        return {}  # Auto hold, nothing else set

    @classmethod
    def describe_default(cls, v, ppq):
        def ticks(beats):
            n = int(round(beats * ppq))
            return trn("n.ticks", n, n=fmt(n))
        words = [f"{tr('sustain.hold')} {tr('defaults.auto') if 'gap' not in v else ticks(v['gap'])}"]
        if "most" in v:
            words.append(f"{tr('sustain.most')} {ticks(v['most'])}")
        if "every" in v:
            words.append(f"{tr('sustain.every')} {ticks(v['every'])}"
                         + (f" {tr('sustain.from')} {ticks(v['from'])}" if v.get("from") else ""))
        stops = v.get("stops") or {}
        if stops and not stops.get("off"):
            words.append(tr("sustain.stops"))
        if stops.get("past"):
            words.append(tr("sustain.past"))
        return ", ".join(words)

    def editor_greyed(self):
        return [self.on_tick, self.add_btn, self.clear_btn]  # hand-put stops aren't kept in a default

    def new_row(self, box):
        row = ttk.Frame(box)
        row.pack(anchor="w", pady=(2, 0))
        return row

    def unit_label(self, row, var):
        """Unit label beside a box ("1 tick" at 1)."""
        lb = ttk.Label(row)
        lb.pack(side="left", padx=(4, 0))
        self.units.append((lb, var))
        traced(self, var, lambda *_: self.put_units())
        self.put_units()
        return lb

    def put_units(self):
        key = "sustain." + self.unit.get()
        for lb, var in self.units:
            text = unit_text(var.get(), key, key[:-1])  # singular key: sustain.tick
            if lb.cget("text") != text:
                lb.config(text=text)

    def scrub(self, e, var, apply, lb, lo):
        """Steps the box by drag, Up / Down or wheel; lo: its lowest, in ticks."""
        s = Scrub(self.app, [(e, var, apply)], self.steps, lo, MOST_GAP, label=lb, no_undo=True,
                  text=lambda v: self.text_of(v if self.shown_beats else v / self.app.ppq))
        self.scrubs.append((s, lo))
        self.put_limits()

    def steps(self):
        """Steps (plain, Shift, Ctrl) in the shown unit: ticks 1/10/1, beats 1/4/1/one tick."""
        return (0.25, 1, 1 / self.app.ppq) if self.shown_beats else (1, 10, 1)

    def put_limits(self):
        ppq = 1 if self.shown_beats else self.app.ppq
        for s, lo in self.scrubs:
            s.lo, s.hi = lo / self.app.ppq * ppq, MOST_GAP * ppq

    def length_row(self, row, key, tick=True):
        """Builds a length row for sh["sustain"][key] (beats): ticked while any shape has it, box empty when they
        differ; tick=False: no tick box."""
        on = tk.BooleanVar(value=False) if tick else None
        var = tk.StringVar(value="")
        if tick:
            w = ttk.Checkbutton(row, text=tr("sustain." + key), variable=on, command=lambda: self.tick_length(key))
        else:
            w = ttk.Label(row, text=tr("sustain." + key))
        w.pack(side="left", padx=(0 if tick else 6, 0))
        e = ttk.Entry(row, textvariable=var, width=8)
        e.pack(side="left", padx=(4, 0))
        e.bind("<Return>", lambda ev: (self.on_length(key), "break")[1])
        e.bind("<FocusOut>", lambda ev: self.on_length(key))
        lb = self.unit_label(row, var)
        self.scrub(e, var, lambda: self.on_length(key), lb, 1 if tick else 0)
        for x in (w, e, lb):
            Tooltip(x, tr("sustain.%s_tip" % key))
        # field 5: the box, its unit and the word before it; greyed while the tick is off
        self.rows[key] = [on, var, e, w if tick else None, "", [e, lb] + ([] if tick else [w])]

    # ---- the shapes worked on

    def sus_now(self):
        return json.dumps([t.get("sustain") for t in self.tgts])

    def own_now(self):
        return json.dumps([own_part(t) for t in self.tgts])

    def retarget(self, start=False):
        """Works on the selected shapes; start: opened (puts Sustain on)."""
        self.idx = self.targets()
        self.saved_sel = self.app.sel_state()  # for the undo step
        self.before = self.sus_now()
        self.kept = self.own_now()  # put back by Cancel
        self.now = self.before  # store() compares against this; opening makes no step
        self.load(start)
        if start and self.idx:
            self.store()
        else:
            self.now = self.before  # as this window last left them
            self.show()
        self.hist.reset()

    def load(self, start):
        """Each shape's settings, then the boxes and ticks; shapes without Sustain start from the user's default pin."""
        sus = [t.get("sustain") if is_sustained(t) else None for t in self.tgts]
        self.on = [start or s is not None for s in sus]
        mine = self.saved_default()
        if mine is not None:
            sus = [mine if s is None else s for s in sus]
        # None = none; shapes keep their own values until that row changes
        self.vals = {k: [(s or {}).get(k) for s in sus] for k in LENGTHS}
        self.vals["from"] = [(s or {}).get("from", 0) if "every" in (s or {}) else None for s in sus]
        self.load_stops(show=False)
        self.show_controls()

    def load_stops(self, show=True):
        mine = (self.saved_default() or {}).get("stops")  # shapes without Sustain: the default's ticks, no points
        stops = [(t.get("sustain") or {}).get("stops") if is_sustained(t) else mine for t in self.tgts]
        self.points = [list(s["at"]) if s else [] for s in stops]
        self.offs = [None if not s else bool(s.get("off")) for s in stops]  # None: no stops of its own
        self.pasts = [bool(s and s.get("past")) for s in stops]
        if show:
            self.show_controls()

    def show_controls(self):
        """Ticks and boxes from the shapes: ticked if all have it, half-ticked if some do; a box shows the shared
        number, else empty."""
        def tick(var, w, flags):
            var.set(bool(flags) and all(flags))
            w.state(["alternate"] if any(flags) and not all(flags) else ["!alternate"])

        def shared(values, empty=""):
            got = {v for v in values if v is not None}
            return self.text_of(got.pop()) if len(got) == 1 and None not in values else empty
        tick(self.on_var, self.on_tick, self.on)
        gaps = self.vals["gap"]
        self.mode.set("auto" if all(g is None for g in gaps) else "own" if None not in gaps else "")
        got = {g for g in gaps if g is not None}
        self.gap_var.set(self.text_of(got.pop()) if len(got) == 1 else "")
        for key, r in self.rows.items():
            vals = self.vals[key]
            if r[0] is not None:
                tick(r[0], r[3], [v is not None for v in vals])
                r[1].set(shared(vals))
            else:
                r[1].set(shared([v for v in vals if v is not None]) if any(v is not None for v in vals) else "0")
        tick(self.stops_on, self.stops_tick, [o is False for o in self.offs])
        tick(self.past, self.past_tick, self.pasts)

    def sync(self):
        """Main window changed the selection or shapes (sync_panel)."""
        if self.closed:
            return
        if target_indices(self.app) != self.idx:
            self.settle()
            self.retarget()
        elif self.sus_now() != self.now:  # undo, a file opened
            self.retarget()
        else:
            self.show_auto()

    def fresh(self):
        """True while the shapes worked on are still as this window left them."""
        return (not self.closed and bool(self.idx) and self.idx[-1] < len(self.app.shapes)
                and self.sus_now() == self.now)

    def pending(self):
        """True if a try here would be kept by settle()."""
        return self.fresh() and self.now != self.before

    def put_back(self, saved):
        """Puts the Sustain from before this window's try onto saved (a copy of the shapes)."""
        for i, part in zip(self.idx, json.loads(self.kept)):
            if i < len(saved):
                put_own(saved[i], part)

    def settle(self, also=()):
        """Keeps the try so far as its own undo step before the main window changes; also: other windows whose tries
        this step takes back too."""
        if self.fresh():
            self.hist.reset()  # its steps would undo nothing new
        if not self.pending():
            return
        saved = json.loads(json.dumps(self.app.shapes))  # the step takes back only this window's try
        for w in (self, *also):
            w.put_back(saved)
        sel, self.saved_sel, self.before = self.saved_sel, self.app.sel_state(), self.now
        self.kept = self.own_now()
        self.app.add_undo_step(json.dumps(saved), tr("sustain.step"), sel)
        self.hist.seen()  # a later piano roll step is undone first (local_step)

    def ppq_changed(self):
        """New PPQ: boxes keep the same lengths in the new ticks; nothing else restarts."""
        old = self.ppq
        if self.app.ppq == old:
            return
        self.ppq = self.app.ppq
        texts = [self.gap_var] + [r[1] for r in self.rows.values()]
        got = [self.read(v.get(), 0, old) for v in texts]
        seen = [self.read(t, 0, old) for t in [self.seen] + [r[4] for r in self.rows.values()]]
        for v, b in zip(texts, got):
            if b is not None:
                v.set(self.text_of(b))
        if seen[0] is not None:
            self.seen = self.text_of(seen[0])
        for r, b in zip(self.rows.values(), seen[1:]):
            if b is not None:
                r[4] = self.text_of(b)
        self.put_limits()
        self.show_auto()

    def stops_changed(self, key=None):
        """Piano roll moved, added or removed a hand-put stop (roll_sustain.py); key: one drag = one step."""
        self.load_stops()
        self.now = self.sus_now()
        self.show()
        self.hist.mark(key)

    def local_step(self, redo):
        """Ctrl+Z / Ctrl+Y on the piano roll: this window's steps first; False when none are left. Lets go of a held
        stop."""
        roll = self.app.roll
        if roll.drag and roll.drag[0] == "sustop":
            roll.drag = None
        u = self.hist
        if u.main_newer():  # a shape changed on the piano roll since: that step first
            u.reset()
            return False
        if u.get() != u.states[u.at]:
            u.mark()
        if not (u.at < len(u.states) - 1 if redo else u.at > 0):
            return False
        u.step(1 if redo else -1)
        return True

    # ---- lengths: kept in beats, shown in ticks or beats

    def text_of(self, beats):
        """Beats -> the box text (whole ticks)."""
        ppq = self.app.ppq
        ticks = int(round(beats * ppq))
        if not self.shown_beats:
            return fmt(ticks)
        return f"{ticks / ppq:.{len(str(ppq))}f}".rstrip("0").rstrip(".")  # enough decimals for every tick

    def read(self, text, lo, ppq=None):
        """Typed text -> beats (whole ticks, at most MOST_GAP), or None if invalid or under lo ticks; ppq: the one typed
        for."""
        ppq = ppq or self.app.ppq
        try:
            v = calc(text)
        except (ValueError, ZeroDivisionError):
            return None
        if not math.isfinite(v):
            return None
        ticks = v * ppq if self.shown_beats else v
        if ticks < lo:
            return None
        return min(max(math.floor(ticks + 0.5), 0) / ppq, MOST_GAP)

    def set_unit(self):
        """Switches ticks <-> beats in every box; remembered."""
        beats = self.unit.get() == "beats"
        if beats == self.shown_beats:
            return
        texts = [self.gap_var] + [r[1] for r in self.rows.values()]
        got = [self.read(v.get(), 0) for v in texts]
        seen = [self.read(t, 0) for t in [self.seen] + [r[4] for r in self.rows.values()]]
        self.shown_beats = beats
        for v, b in zip(texts, got):
            if b is not None:
                v.set(self.text_of(b))
        if seen[0] is not None:
            self.seen = self.text_of(seen[0])
        for r, b in zip(self.rows.values(), seen[1:]):
            if b is not None:
                r[4] = self.text_of(b)
        self.put_units()
        self.put_limits()
        settings.put_quiet("sustain", "unit", self.unit.get())

    def put_all(self, what):
        """A tick changed (on, stops, past): every shape takes it; a click on a half-tick sets all on."""
        if not self.idx:
            return
        n = len(self.idx)
        if what == "on":
            self.on = [self.on_var.get()] * n
        elif what == "stops":  # unticked: stops kept for ticking again
            on = self.stops_on.get()
            self.offs = [not on if o is not None or on else None for o in self.offs]
        else:
            self.pasts = [self.past.get()] * n
        self.show_controls()
        self.store()
        self.hist.mark()

    def put_mode(self):
        """Auto or typed gap for every shape; empty typed box = first shape's Auto gap."""
        if not self.idx:
            return
        if self.mode.get() == "auto":
            self.vals["gap"] = [None] * len(self.idx)
        else:
            gap = self.gap()
            if gap is None:
                gap = self.auto_of(self.tgts[0]) / self.app.ppq
            self.vals["gap"] = [gap] * len(self.idx)
        self.show_controls()
        self.store()
        self.hist.mark()

    def tick_length(self, key):
        """Ticked: every shape gets the box's number; with an empty box, shapes without it get 1 beat and the others
        keep theirs."""
        on, var = self.rows[key][:2]
        if not self.idx:
            return
        vals = self.vals[key]
        if not on.get():
            vals[:] = [None] * len(vals)
            if key == "every":
                self.vals["from"] = [None] * len(vals)
        else:
            beats = self.length(key)
            vals[:] = [v if v is not None and beats is None else beats or 1.0 for v in vals]
            if key == "every":
                self.vals["from"] = [f or 0 for f in self.vals["from"]]
        self.show_controls()
        self.store()
        self.hist.mark()

    def length(self, key):
        """Row's typed length in beats, at least a tick ("from" row: 0 too); None when empty or not a number."""
        return self.read(self.rows[key][1].get(), 0 if self.rows[key][0] is None else 0.5)

    def on_length(self, key):
        """A typed or stepped length goes to every shape and ticks the row (a row without a tick: the row it belongs
        to)."""
        on, var, box = self.rows[key][:3]
        if self.closed or str(box.cget("state")) == "disabled":
            return
        beats = self.length(key)
        if beats is None:  # bad number: the box shows the stored value again
            return self.show_controls()
        own = key if on is not None else "every"
        if None in self.vals[own]:  # shapes with no value yet start at 1.0
            self.vals[own] = [v if v is not None else 1.0 for v in self.vals[own]]
        if own == "every":
            self.vals["from"] = [f or 0 for f in self.vals["from"]]
        self.vals[key] = [beats] * len(self.idx)
        self.show_controls()
        self.store()
        self.hist.mark(key)

    def gap(self):
        """Typed gap in beats, or None when empty or not a number."""
        return self.read(self.gap_var.get(), 0)

    # ---- stops put by hand

    def add_stop(self):
        """Adds a stop on the next snap line after each shape's last usable one; past its end only if "Allow past the
        shape's end" is ticked."""
        snap, added = self.app.snap_ticks(), False
        for t, pts, past in zip(self.tgts, self.points, self.pasts):
            notes = bare_notes(self.app, t)
            if not len(notes) or len(pts) >= MOST_POINTS:
                continue
            hi = int(notes[:, 1].max())
            used = [stop_tick(notes, f) for f in pts if f < 1 or past]
            ref = max(used) if used else int(notes[:, 0].min())
            tick = (ref // snap + 1) * snap
            if tick == hi and past:  # a stop on the end does nothing: one snap further
                tick += snap
            f = stop_share(notes, tick)
            if f is None or (tick >= hi and not past) or f > MOST_PAST:
                continue
            pts.append(f)
            pts.sort()
            added = True
        if not added:
            return self.app.status.show(tr("sustain.no_room"))
        self.offs = [False] * len(self.offs)  # turns "Stop at my points" back on for every shape
        self.show_controls()
        self.store()
        self.hist.mark()

    def clear_stops(self):
        for pts in self.points:
            pts.clear()
        self.store()
        self.hist.mark()

    # ---- showing

    def show_auto(self):
        """Sets the Auto button's text: the shapes' own gap, or "each" when they differ."""
        got = {self.auto_of(t) for t in self.tgts}
        n = got.pop() if len(got) == 1 else None
        self.auto_btn.config(text=tr("sustain.auto_each") if n is None else tr("sustain.auto_one") if n == 1 else
                             tr("sustain.auto", n=n))

    def remembered(self, notes, what, make):
        """Cached result of make(), per notes array and key; keeps the last 16 (big shapes took 0.3 s each time)."""
        for arr, w, value in self.memo:
            if arr is notes and w == what:
                return value
        value = make()
        self.memo.append((notes, what, value))
        del self.memo[:-16]
        return value

    def too_many(self, t):
        """True when shape t's stops would cut its notes into more pieces than the engine makes (then it leaves them
        whole)."""
        sus = t.get("sustain")
        if not is_sustained(t) or not sus or not ("every" in sus or sus.get("stops")):
            return False
        notes = bare_notes(self.app, t)
        if not len(notes):
            return False
        stops = stop_ticks(notes, sus, self.app.ppq)
        rows = self.remembered(notes, "rows", lambda: len(np.unique(notes[:, 2])))
        if len(notes) + rows * len(stops) <= MOST_PIECES:  # estimate: notes plus one piece per key row and stop
            return False
        key = ("cut", json.dumps(sus, sort_keys=True), self.app.ppq)

        def count():
            reach = int(stops[-1]) if len(stops) and stops[-1] > notes[:, 1].max() else None
            return too_many_pieces(sustained(notes, sus, self.app.ppq, reach), stops)
        return self.remembered(notes, key, count)

    def auto_of(self, t):
        """Auto gap in ticks for shape t, from its notes without Sustain and glue."""
        from notes.engine import unglued
        notes = bare_notes(self.app, unglued(t) or t)
        return self.remembered(notes, "auto", lambda: auto_gap(notes))

    def show(self):
        """Refreshes the window: stop count, and which controls are greyed and why."""
        n = sum(len(p) for p in self.points)
        self.count.config(text=tr("sustain.stops_n", n=n) if n != 1 else tr("sustain.stops_one"))
        self.seen = self.gap_var.get()  # the box as shown: a number typed without Enter counts on OK
        for r in self.rows.values():
            r[4] = r[1].get()
        if self.idx:
            self.what.pack_forget()
        elif not self.what.winfo_manager():  # nothing to work on: the message row shows, all greyed
            self.what.pack(anchor="w", before=self.on_tick, pady=(0, 6))
        self.on_tick.state(["!disabled"] if self.idx else ["disabled"])  # state(), not config(state=): config drops the
        # half-ticked state
        greyed_why(self.on_tick, tr("sustain.why_none"))
        on = any(self.on) and bool(self.idx)  # any shape on (half-ticked counts): settings can be changed

        off_why = tr("sustain.why_off" if self.idx else "sustain.why_none")

        def put(widgets, ok=True, why=None):
            for w in widgets:
                if not isinstance(w, ttk.Label):
                    greyed_why(w, off_why if not on else why or off_why)
                if isinstance(w, ttk.Checkbutton):  # state(): config(state=) drops a half-tick
                    w.state(["!disabled"] if on and ok else ["disabled"])
                else:
                    w.config(state="normal" if on and ok else "disabled")
                if isinstance(w, ttk.Label):
                    w.config(foreground="" if on and ok else look.LABEL_OFF)
        put([self.auto_btn, self.own_btn, self.stops_tick, self.add_btn, self.clear_btn, self.past_tick] +
            [r[3] for r in self.rows.values() if r[3]])
        # shown only while its way is picked or its row ticked (user)
        put([self.gap_box, self.gap_unit], any(g is not None for g in self.vals["gap"]), tr("sustain.why_gap"))
        for key, r in self.rows.items():  # some shapes have it: typing sets all
            put(r[5], any(v is not None for v in self.vals[key if r[0] is not None else "every"]),
                tr("sustain.why_row"))
        self.show_auto()
        stuck = on and any(self.too_many(t) for t in self.tgts)
        if stuck and not self.warn.winfo_manager():
            self.warn.config(text=tr("sustain.too_many"))
            self.warn.pack(anchor="w", before=self.warn_after, pady=(4, 0))
        elif not stuck and self.warn.winfo_manager():
            self.warn.pack_forget()

    def state(self):
        return json.dumps([self.on, self.vals, self.points, self.offs, self.pasts])

    def put_state(self, state):
        on, vals, points, offs, pasts = json.loads(state)
        self.on, self.vals, self.offs, self.pasts = on, vals, offs, pasts
        for pts, was in zip(self.points, points):
            pts[:] = was
        self.show_controls()
        self.store()

    def store(self):
        """Writes the settings onto each shape, then shows them."""
        had = [is_sustained(t) for t in self.tgts]
        was = getattr(self, "now", None)
        for i, t in enumerate(self.tgts):
            if not self.on[i]:
                t.pop("sustain", None)
                continue
            sus = {k: self.vals[k][i] for k in LENGTHS if self.vals[k][i] is not None}
            if "every" in sus and self.vals["from"][i]:
                sus["from"] = self.vals["from"][i]
            pts, off = self.points[i], self.offs[i]
            if off is not None or pts:  # unticked: stops kept, so ticking again restores them
                sus["stops"] = dict({"at": list(pts)}, **({"past": True} if self.pasts[i] else {}),
                                    **({"off": True} if off else {}))
            t["sustain"] = sus
        self.now = self.sus_now()
        self.show()
        if self.editing_default:  # stand-in shape: the main window stays as it is
            return
        # settings changed on shapes that keep it: the steps after it are skipped until the user leaves it; put on /
        # taken off: all steps
        if self.now != was:
            edited = had and all(had) and all(is_sustained(t) for t in self.tgts)
            self.app.colour_edit_set(("sustain", 0) if edited else None)
        self.app.shapes_changed()

    def on_gap(self):
        """A typed or stepped gap goes to every shape."""
        if self.closed or str(self.gap_box.cget("state")) == "disabled":
            return
        gap = self.gap()
        if gap is None:  # bad number: the box shows the stored value again
            return self.show_controls()
        self.vals["gap"] = [gap] * len(self.idx)
        self.show_controls()
        self.store()
        self.hist.mark("gap")

    # ---- closing

    def take_typing(self):
        """Numbers typed without Enter count too."""
        if self.gap_var.get() != self.seen and any(self.on):
            self.on_gap()
        for k, r in self.rows.items():
            if r[1].get() != r[4] and any(self.on):
                self.on_length(k)

    def ok(self):
        self.take_typing()
        self.settle()
        self.close()
        if any(self.on) and self.idx:
            self.app.tips.show("sustain", wait=True)  # the first time: the tip explains the window

    def cancel(self):
        if self.idx and self.idx[-1] < len(self.app.shapes) and self.own_now() != self.kept:
            # back to the kept settings; the roll's draft is dropped first
            self.app.roll.cancel_draft()
            for i, part in zip(self.idx, json.loads(self.kept)):
                put_own(self.app.shapes[i], part)
        self.app.colour_edit_drop("sustain")  # steps whole again: shapes_changed() below remakes them
        self.close()
        self.app.shapes_changed()

    def close(self):
        self.closed = True
        setattr(self.app, self.ATTR, None)
        self.app.colour_edit_leave("sustain")  # later steps are worked out again
        roll = self.app.roll
        if roll.drag and roll.drag[0] == "sustop":  # a stop being dragged: let go, its moves kept
            roll.stop_tidy()
            roll.drag = None
        self.destroy()
        roll.focus_set()


def open_sustain(app):
    w = app.sustain_window
    if w:  # already open: follows the selection; the menu item turns Sustain on
        w.sync()
        if w.idx and not all(w.on):
            w.on_var.set(True)
            w.put_all("on")
        w.lift()
        w.focus_set()
    elif target_indices(app):
        SustainWindow(app)


def any_sustained(app):
    return any(is_sustained(app.shapes[i]) for i in app.sels if i < len(app.shapes))
