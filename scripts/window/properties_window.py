"""The Properties window (PLAN.md "Properties", user 2026-11-11): Properties… = the LAST item of a shape's right-click
menu (roll_menu.properties_item), Alt+Enter, and the Properties… button in every step's window (edit_line.EditLine).
It replaced the Effect order window. One window that follows the selection and stays open beside the piano roll.

It shows the selected shape (several selected: listed on the left like the Settings window's pages, the ones picked
there shown together: differing values empty / "Mixed", steps only some have marked "2 of 3"; stage E) in the Settings
window's look (settings_window.Form): its basics at the top (kind / name / "Made by", place and size, gate and
velocity, colours and channel), then ONE ordered list of every step done to its notes (notes/steps.py order_of):
the fixed ones greyed at the top (the notes as drawn; Single channel's own overlap fix) and each movable one a line
with a drag grip, an on / off tick, its name (click = its own window, on that tab), its main number in a box and ×.
Every change is one undo step; typing a step's number = editing that step (the steps after it are hidden until the
user leaves it: PLAN.md stage C, App.colour_edit). Add ▾ opens the existing tool windows."""

import importlib
import threading
import time
import tkinter as tk
import weakref
from tkinter import ttk

import numpy as np

from files.lang import tr, trn
from files.mathexpr import calc, fmt
from notes import steps as S
from notes.custom import SPAM_FILLS, gate_ticks, library_lower, row_edges_can, row_edges_of, with_row_edges
from notes.fx import is_page
from notes.recolour import (MODES, clean_recolour, edited_step, new_seed, ordered, order_of as rc_order, shape_order,
                            tags_of as rc_tags)
from window.widgets import help_page
from window.shape_names import own_name, rename_shapes
from window import look
from window.edit_line import is_shape_tag, names_line, tag_name
from window.props_text import (channel_text, clumps_hidden, colours_text, fill_text, is_custom, kind_text, made_like,
                               made_text, number_of, place_in, removed, settle_steps, step_keys, with_number)
from window.settings_window import ScrollPage
from window.widgets import (ListTip, ShortLabel, Tooltip, bad, good, leave_box, read_number, remember_place, unchanged,
                            unhighlight)
from window.widgets_tips import greyed_why

LIST_CHARS = 22  # width in letters; longer names are cut, with the whole name in a tip
SHORT_CHARS = 32  # grey summary line's width in letters; the window may be a bit wider (user 2026-11-12 OK)
TIP_MOST = 12  # shapes listed in a Mixed value's tip, at most
DRAG_PX = 4  # a press moving less than this is a click
LIST_MOST = 330  # tallest step list at 100 % size, in pixels; longer lists scroll
WRAP = 320  # grey lines' width at 100 % size
START_AMOUNT = {"shuffle": 100.0, "scatter": 50.0, "clumps": 20.0}  # default Amount per step, as in the side panel's
# dropdown
PAGE_WINDOWS = {"claw": ("window.claw_window", "open_claw", "claw_window"),
                "strum": ("window.strum_window", "open_strum", "strum_window"),
                "chop": ("window.chop_window", "open_chop", "chop_window"),
                "trim": ("window.trim_window", "open_trim", "trim_window"),
                "path": ("window.path_window", "open_path", "path_window")}
ADD_TOOLS = ("claw", "strum", "chop", "trim", "path")
EDGE_KEYS = {"lines": "props.edges_lines", "middles": "props.edges_middles"}  # choices of the Top and bottom box
NUDGE_SHAPES = 16  # Length / Highest key typed: at most this many shapes, nudged until their notes land
NUDGE_TRIES = 10  # note makes per shape while nudging
# (unit key, lowest, highest) of a step's main number; None = no box, a click opens the step
NUMBERS = {"mode": ("props.unit_pct", 0.0, 100.0), "stir": ("props.unit_deg", -360000.0, 360000.0),
           "warp": ("props.unit_pct", 0.0, 400.0), "liquify": ("props.unit_pct", 0.0, 400.0),
           "sustain": ("unit.ticks", 0.0, 10 ** 7), "extend": ("unit.ticks", 0.0, 10 ** 7),
           "subtract": ("unit.ticks", 0.0, 10 ** 7)}


def open_properties(app):
    w = getattr(app, "properties_window", None)
    if w is not None and w.winfo_exists():
        w.sync()
        w.deiconify()
        w.lift()
    else:
        PropertiesWindow(app)


class PropertiesWindow(tk.Toplevel):
    notes_pass = True  # clicks and keys don't wait for background notes (notes_wait.pass_window)
    def __init__(self, app):
        super().__init__(app)
        self.withdraw()
        self.app = app
        app.properties_window = self
        self.editing = None  # kind of step whose number was typed here last: being edited
        self.busy = False  # a change is starting from here: boxes take no input meanwhile
        self.title(tr("props.title"))
        self.transient(app)
        self.resizable(False, False)
        s = app.scale
        self.listed = []  # shapes in the list on the left (the selection)
        self.picked = []  # the ones shown, picked in that list
        self.our_sels = None  # a selection made by Add ▾: the list keeps its place
        self.keys_of = {}  # each picked shape's steps as keys (step_keys)
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        side = self.side = ttk.Frame(outer)  # list on the left, shown for 2+ shapes (user 2026-11-11)
        head_lb = ttk.Label(side, text=tr("props.shapes_head"))
        head_lb.pack(anchor="w")
        Tooltip(head_lb, tr("props.list_tip"))
        lrow = ttk.Frame(side)
        lrow.pack(fill="both", expand=True, pady=(4, 0))
        self.shape_list = tk.Listbox(lrow, activestyle="none", exportselection=False, selectmode="extended",
                                     width=LIST_CHARS, height=8, highlightthickness=1,
                                     font=look.font(look.USUAL_SIZE))
        sb = ttk.Scrollbar(lrow, orient="vertical", command=self.shape_list.yview)
        self.shape_list.config(yscrollcommand=sb.set)
        self.shape_list.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.shape_list.bind("<<ListboxSelect>>", self.on_pick)
        ListTip(self.shape_list)
        self.like = ttk.Button(side, text=tr("props.like_this"), command=self.make_like)
        self.like.pack(anchor="w", fill="x", pady=(6, 0))
        self.like_tip = Tooltip(self.like, tr("props.like_this_tip"))
        box = self.box = ttk.Frame(outer)
        box.pack(side="right", fill="both", expand=True)
        self.what = ShortLabel(box, least=30, text="")
        self.what.pack(anchor="w", fill="x")
        self.more = ttk.Label(box, text="", foreground=look.HINT, wraplength=int(WRAP * s), justify="left")
        self.basics = ttk.Frame(box)
        self.basics.pack(anchor="w", fill="x", pady=(6, 0))
        self.basics.columnconfigure(1, weight=1)
        self.build_basics()
        head = self.steps_head = ttk.Frame(box)
        head.pack(anchor="w", fill="x", pady=(14, 0))
        ttk.Label(head, text=tr("props.steps")).pack(side="left")
        self.steps_hint = Tooltip(head.winfo_children()[0], tr("props.steps_tip"))
        self.steps_line = ttk.Separator(box)
        self.steps_line.pack(fill="x", pady=(3, 6))
        self.fixed = ttk.Frame(box)
        self.fixed.pack(anchor="w", fill="x")
        self.scroll = ScrollPage(box, padding=(0, 0, 0, 0))
        self.scroll.most = int(LIST_MOST * s)
        self.scroll.pack(anchor="w", fill="x")
        self.list = self.scroll.page
        self.rows = []  # one dict per step line, in order
        self.pool = []  # every line made so far, reused
        self.shown = None  # what the list shows; rebuilt only when it changes
        self.drop_line = tk.Frame(self.list, height=2, background=look.HANDLE)
        self.press = None
        self.empty = ttk.Label(self.list, text=tr("props.no_steps"), foreground=look.HINT)
        self.hidden = ttk.Frame(box)  # line of steps hidden while one is edited, plus Preview all
        self.hidden_text = ttk.Label(self.hidden, text="", foreground=look.HINT, wraplength=int(WRAP * s),
                                     justify="left")
        self.hidden_text.pack(side="left", fill="x", expand=True)
        b = ttk.Button(self.hidden, text=tr("edit.preview_all"), command=self.preview_all)
        b.pack(side="right", padx=(6, 0))
        Tooltip(b, tr("edit.preview_all_tip"))
        self.status = ttk.Label(box, text="", foreground=look.WARN, wraplength=int(WRAP * s), justify="left")
        row = self.buttons = ttk.Frame(box)
        row.pack(anchor="w", fill="x", pady=(8, 0))
        self.add = ttk.Menubutton(row, text=tr("props.add"))
        self.add.pack(side="left")
        Tooltip(self.add, tr("props.add_tip"))
        self.add_menu = tk.Menu(self.add, tearoff=False, postcommand=self.fill_add)
        self.add["menu"] = self.add_menu
        self.hz_button = ttk.Button(row, text=tr("props.hz_settings"), command=self.open_hz)
        Tooltip(self.hz_button, tr("props.hz_settings_tip"))
        ttk.Button(row, text=tr("merge_window.close"), command=self.close).pack(side="right")
        self.edit_line = self  # App.sync_edit_lines calls sync() on it
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda e: self.close())
        help_page(self, self.app, "properties")  # F1 opens this window's help page
        self.bind("<MouseWheel>", self.scroll.wheel)
        self.sync()
        remember_place(self, "properties")
        self.deiconify()
        tips = getattr(app, "tips", None)
        if tips is not None:
            tips.show("properties", parent=self, wait=True)  # first time only: what the window does

    # ---- the basics (settings_window.Form's look: a heading with a line, "Name:" + its control)

    def build_basics(self):
        f = self.basics
        self.r = 0
        self.parts = {}  # row name -> its widgets (shown / hidden by sync)
        self.vars, self.entries = {}, {}
        self.tips, self.tip_base = {}, {}  # a value's / box's own tip; each shape's value is added when Mixed

        self.group_of, self.want, self.shorts, self.arrows = {}, {}, {}, {}
        self.group = None

        def head(key, group):
            """A fold-away group's header: arrow, name, grey summary line; a click folds it (user 2026-11-12). Folded at
            first. Arrow has a fixed width: ▶ and ▼ differ, so the name would jump."""
            hd = ttk.Frame(f, cursor="hand2")
            hd.grid(row=self.r, column=0, columnspan=2, sticky="ew", pady=(6 if self.r else 0, 0))
            arrow = ttk.Label(hd, width=2, cursor="hand2")
            arrow.pack(side="left")
            word = ttk.Label(hd, text=tr(key), cursor="hand2")
            word.pack(side="left")
            short = ShortLabel(hd, least=SHORT_CHARS, foreground=look.HINT, cursor="hand2")
            short.pack(side="left", fill="x", expand=True, padx=(8, 0))
            for w in (hd, arrow, word):
                Tooltip(w, tr("props.fold_tip"))
            for w in (hd, arrow, word, short):
                w.bind("<Button-1>", lambda e, g=group: self.on_fold(g))
            self.arrows[group], self.shorts[group] = arrow, short
            self.group = group
            sep = ttk.Separator(f)
            sep.grid(row=self.r + 1, column=0, columnspan=2, sticky="ew", pady=(3, 4))
            self.parts["sep_" + group] = [sep]
            self.group_of["sep_" + group] = group
            self.r += 2
            return [hd]

        def row(name, label, widget, tip=None):
            lb = ttk.Label(f, text=tr(label))
            lb.grid(row=self.r, column=0, sticky="w", padx=(0, 8), pady=2)
            widget.grid(row=self.r, column=1, sticky="w", pady=2)
            if tip:
                Tooltip(lb, tr(tip))
            if not isinstance(widget, ttk.Frame):
                self.tips[name] = Tooltip(widget, tr(tip) if tip else "")
                self.tip_base[name] = tr(tip) if tip else ""
            self.parts[name] = [lb, widget]
            self.group_of[name] = self.group
            self.r += 1
            return widget

        def value(name, label, tip=None):
            return row(name, label, ttk.Label(f, text="", wraplength=int(WRAP * self.app.scale), justify="left"), tip)

        def number(name, label, unit, tip, fn, two=None):
            fr = ttk.Frame(f)
            boxes = []
            for k, key in enumerate((name,) + ((two,) if two else ())):
                if k:
                    ttk.Label(fr, text="→").pack(side="left", padx=3)
                var = self.vars[key] = tk.StringVar()
                e = ttk.Entry(fr, textvariable=var, width=8 if not two else 5)
                e.pack(side="left")
                e.bind("<Return>", lambda ev, key=key: fn(key))
                leave_box(self.app, e, var, lambda left=False, key=key, e=e: fn(key, left and e))
                boxes.append(e)
                self.entries[key] = e
                self.tips[key] = Tooltip(e, tr(tip))
                self.tip_base[key] = tr(tip)
            word = ttk.Label(fr, text=tr(unit) if unit else "", foreground=look.HINT)
            word.pack(side="left", padx=(5, 0))
            row(name, label, fr, tip)
            fr.boxes, fr.word = boxes, word
            return fr

        self.heads = {"shape": head("props.head_shape", "shape")}
        self.kind = value("kind", "props.kind")
        # the user's own name, typed here too (user 2026-11-30); empty = automatic name
        var = self.vars["name"] = tk.StringVar()
        e = self.entries["name"] = ttk.Entry(f, textvariable=var, width=26)
        e.bind("<Return>", lambda ev: self.on_name())
        leave_box(self.app, e, var, lambda left=False, e=e: self.on_name(left and e))
        self.name = row("name", "props.name", e, "props.name_tip")
        self.made = value("made", "props.made_by", "props.made_by_tip")
        self.heads["place"] = head("props.head_place", "place")
        self.start = number("start", "props.start", "unit.ticks", "props.start_tip", self.on_place)
        self.length = number("length", "props.length", "unit.ticks", "props.length_tip", self.on_place)
        # Highest key above Lowest, like the keyboard (user 2026-11-20)
        self.high = number("high", "props.high", None, "props.high_tip", self.on_place)
        self.low = number("low", "props.low", None, "props.low_tip", self.on_place)
        # top / bottom on key lines or key middles (user 2026-11-24)
        self.edges = row("edges", "props.edges", ttk.Combobox(
            f, state="readonly", width=max(len(tr(k)) for k in EDGE_KEYS.values()) + 2,
            values=[tr(k) for k in EDGE_KEYS.values()]), "props.edges_tip")
        self.edges.bind("<<ComboboxSelected>>", lambda e: self.on_edges())
        self.heads["gate"] = head("props.head_gate", "gate")
        self.inside = value("inside", "props.inside", "props.inside_tip")
        self.gate = number("gate", "props.gate", "unit.ticks", "props.gate_tip", self.on_gate)
        self.vel = number("vel0", "props.velocity", None, "props.velocity_tip", self.on_velocity, two="vel1")
        self.vel_note = ttk.Label(f, text=tr("props.velocity_drawn"), foreground=look.HINT,
                                  wraplength=int(WRAP * self.app.scale), justify="left")
        self.vel_note.grid(row=self.r, column=1, sticky="w")
        self.parts["vel_note"] = [self.vel_note]
        self.group_of["vel_note"] = self.group
        self.r += 1
        self.heads["colours"] = head("props.head_colours", "colours")
        self.colours = value("colours", "props.colours", "props.colours_tip")
        self.channel = value("channel", "props.channel", "props.channel_tip")
        for name in self.parts:
            self.want[name] = name.startswith("sep_")

    def show_part(self, name, on):
        """Shows or hides a row; it also needs its group unfolded."""
        self.want[name] = on
        on = on and self.group_of.get(name) in self.app.props_open
        for w in self.parts[name]:
            if on and not w.winfo_manager():
                w.grid()
            elif not on and w.winfo_manager():
                w.grid_remove()

    def on_fold(self, group):
        """Folds / unfolds a group; a number typed in its boxes is taken in first."""
        app = self.app
        if group in app.props_open:
            app.commit_typing()
        app.props_open ^= {group}
        self.sync_folds()

    def sync_folds(self):
        """Refreshes arrows, rows and grey summaries after a fold change."""
        app = self.app
        for group, arrow in self.arrows.items():
            shown = group in app.props_open
            if arrow.cget("text") != ("▼" if shown else "▶"):
                arrow.config(text="▼" if shown else "▶")
            short = self.shorts[group]
            if shown == bool(short.winfo_manager()):
                if shown:
                    short.pack_forget()
                else:
                    short.pack(side="left", fill="x", expand=True, padx=(8, 0))
        for name in self.parts:
            self.show_part(name, self.want.get(name, False))

    # ---- what it shows

    def shape(self):
        """(index, shape) of the first shape shown, or (None, None)."""
        got = self.picks()
        return got[0] if got else (None, None)

    def picks(self):
        """[(index, shape)] shown together: the picked ones, or the selection."""
        shapes = self.app.shapes
        return [(i, shapes[i]) for i in self.picked if i < len(shapes)]

    def follow(self):
        """List follows the selection; picks stay while still listed, else all shown."""
        app = self.app
        sels = sorted(i for i in app.sels if i < len(app.shapes))
        if self.our_sels is not None and frozenset(app.sels) == self.our_sels:
            listed = [i for i in self.listed if i < len(app.shapes)]
        else:
            self.our_sels = None
            listed = sels
        if listed != self.listed:
            self.listed = listed
            self.picked = listed[:]  # MY PICK: several selected = all shown together.
        else:
            there = set(listed)
            keep = [i for i in self.picked if i in there]
            self.picked = keep or listed[:]
        self.sync_list()

    def sync_list(self):
        """Shows the left list for 2+ shapes, with current names and picks."""
        app = self.app
        many = len(self.listed) > 1
        if many != bool(self.side.winfo_manager()):
            if many:
                self.side.pack(side="left", fill="y", padx=(0, 14), before=self.box)
            else:
                self.side.pack_forget()
        if not many:
            return
        lb = self.shape_list
        names = tuple(tr("props.list_row", n=i + 1, name=app.shape_label(app.shapes[i])) for i in self.listed)
        if names != getattr(self, "_names", None):
            self._names = names
            lb.delete(0, "end")
            lb.insert("end", *names)
        place = {i: k for k, i in enumerate(self.listed)}
        want = sorted(place[i] for i in self.picked if i in place)
        if list(lb.curselection()) != want:
            lb.selection_clear(0, "end")
            for k in want:
                lb.selection_set(k)
            if want:
                lb.see(want[0])
        one = len(self.picked) == 1
        self.like.state(["!disabled" if one else "disabled"])
        self.like_tip.text = tr("props.like_this_tip" if one else "props.like_this_one")
        self.like_tip.why = tr("props.like_this_one")  # the tip says why while greyed

    def on_pick(self, e=None):
        got = [self.listed[k] for k in self.shape_list.curselection() if k < len(self.listed)]
        if not got or got == self.picked:
            return
        self.app.commit_typing()
        self.picked = got
        self.shown = None
        self.sync(follow=False)

    def after_notes(self):
        """Refreshes the numbers after the notes are made again."""
        if self.winfo_exists():
            self.sync()

    def sync(self, follow=True):
        if not self.winfo_exists():
            return
        if follow:
            self.follow()
        else:
            self.sync_list()
        picks = self.picks()
        if self.status.winfo_manager() and tuple(id(s) for _, s in picks) != getattr(self, "said_for", None):
            self.say("")  # other shapes shown now: clear the line about the old ones
        i, sh = picks[0] if picks else (None, None)
        n = len(picks)
        # one shape: no title line; its Shape group names it (user 2026-11-12)
        self.what.config(text=tr("props.nothing") if sh is None else "" if n == 1 else tr("props.shapes", n=n))
        more = tr("props.several", n=n) if n > 1 else ""
        if more != self.more.cget("text"):
            self.more.config(text=more)
        # Parts packed in this order; Tk keeps a frame's size when its rows go, so whole parts are removed.
        order = ((self.what, n != 1, dict(anchor="w", fill="x")), (self.more, bool(more), dict(anchor="w", fill="x")),
                 (self.basics, sh is not None, dict(anchor="w", fill="x", pady=(6 if n != 1 else 0, 0))),
                 (self.steps_head, sh is not None, dict(anchor="w", fill="x", pady=(10, 0))),
                 (self.steps_line, sh is not None, dict(fill="x", pady=(3, 6))),
                 (self.fixed, sh is not None, dict(anchor="w", fill="x")),
                 (self.scroll, sh is not None, dict(anchor="w", fill="x")))
        for k, (part, on, kw) in enumerate(order):
            if not on:
                if part.winfo_manager():
                    part.pack_forget()
                continue
            if part is self.basics and part.winfo_manager() and getattr(self, "_basics_pad", None) != kw["pady"]:
                part.pack_configure(pady=kw["pady"])
            if part is self.basics:
                self._basics_pad = kw["pady"]
            if part.winfo_manager():
                continue
            after = [p for p, o, _ in order[k + 1:] if o and p.winfo_manager()]
            after += [w for w in (self.hidden, self.status) if w.winfo_manager()]
            part.pack(before=after[0] if after else self.buttons, **kw)
        self.sync_basics(picks)
        self.sync_steps(picks)
        self.sync_hidden(picks)
        hz = any(s.get("hz") for _, s in picks)
        if hz != bool(self.hz_button.winfo_manager()):
            if hz:
                self.hz_button.pack(side="left", padx=(6, 0))
            else:
                self.hz_button.pack_forget()
        self.add.state(["!disabled" if sh is not None else "disabled"])
        greyed_why(self.add, tr("deform.why_select"))

    def put(self, key, text):
        """Sets a box's text unless the user is typing in it."""
        var, e = self.vars[key], self.entries[key]
        if self.focus_get() is e and var.get() != text:
            return
        self.app._loading = True
        try:
            var.set(text)
        finally:
            self.app._loading = False
        e.config(style="TEntry")
        good(e)

    def put_all(self, key, pairs):
        """Box text for several shapes: the shared text, else blank with the Mixed tip; typing sets them all."""
        texts = {t for _, t in pairs}
        self.put(key, texts.pop() if len(texts) == 1 else "")
        self.tip_for(key, pairs)

    def show_value(self, name, widget, pairs):
        """Read-only value for several shapes: the common text, or Mixed."""
        texts = {t for _, t in pairs}
        widget.config(text=next(iter(texts)) if len(texts) == 1 else tr("widgets.mixed"))
        self.tip_for(name, pairs)

    def tip_for(self, name, pairs):
        tip = self.tips.get(name)
        if tip is None:
            return
        base = self.tip_base.get(name, "")
        tip.text = (mixed_text(pairs) + ("\n\n" + base if base else "")) if len({t for _, t in pairs}) > 1 else base

    def place_of(self, sh, i=None):
        """(first tick, length in ticks, lowest key, highest key) of a shape's notes as shown; None if not known yet;
        never makes notes."""
        app = self.app
        view = app.edit_view(sh, i)
        got = app.notes_known(view) if view is not sh else None
        if got is None:
            got = app.notes_known(sh)
        if got is None:
            return None
        notes = got[0]
        if not isinstance(notes, np.ndarray):
            notes = np.asarray(notes)
            return place_in(notes)
        places = self.__dict__.setdefault("_places", {})  # per notes array, weakly referenced
        hit = places.get(id(notes))
        if hit is not None and hit[0]() is notes:
            return hit[1]
        out = place_in(notes)
        if len(places) > 4 * max(64, len(self.picked)):
            for k in [k for k, v in places.items() if v[0]() is None]:
                del places[k]
        places[id(notes)] = (weakref.ref(notes), out)
        return out

    def sync_basics(self, picks):
        app = self.app
        for w in self.basics.winfo_children():
            if not picks and w.winfo_manager():
                w.grid_remove()
        if not picks:
            return
        for name in self.heads:
            for w in self.heads[name]:
                if not w.winfo_manager():
                    w.grid()
        self.show_value("kind", self.kind, [(i, kind_text(sh)) for i, sh in picks])
        self.put_all("name", [(i, own_name(sh) or app.shape_label(sh, named=False)) for i, sh in picks])
        self.show_part("kind", True)
        self.show_part("name", True)
        made = [(i, made_text(sh)) for i, sh in picks]
        self.show_value("made", self.made, made)
        self.show_part("made", any(t for _, t in made))
        places = [(i, sh, self.place_of(sh, i)) for i, sh in picks]
        known = [(i, sh, p) for i, sh, p in places if p is not None]
        for k, (key, fr) in enumerate(zip(("start", "length", "low", "high"),
                                          (self.start, self.length, self.low, self.high))):
            self.show_part(key, True)
            self.put_all(key, [(i, fmt(p[k])) for i, _, p in known])
            ok = [1 for _, sh, _ in known if not (key in ("length", "high") and sh.get("hz"))]
            fr.boxes[0].config(state="normal" if ok else "disabled")
            greyed_why(fr.boxes[0], tr("props.why_hz"))
        from roll.roll_shared import note_name
        for k, fr in ((2, self.low), (3, self.high)):
            names = {note_name(p[k]) for _, _, p in known}
            fr.word.config(text=names.pop() if len(names) == 1 else "")
        lib = library_lower() if any(sh.get("kind") == "custom" for _, sh in picks) else set()
        boxed = [(i, sh) for i, sh in picks if row_edges_can(sh, lib)]
        self.show_part("edges", bool(boxed))
        if boxed:
            now = {row_edges_of(sh) for _, sh in boxed}
            self.edges.set(tr(EDGE_KEYS[now.pop()]) if len(now) == 1 and None not in now else "")
            pairs = [(i, tr(EDGE_KEYS[w]) if w else tr("props.edges_neither")) for i, sh in boxed
                     for w in (row_edges_of(sh),)]
            self.tip_for("edges", pairs)
            if now == {None}:  # neither edge on: blank, the tip says why
                self.tips["edges"].text = tr("props.edges_neither") + "\n\n" + self.tip_base["edges"]
        custom =[(i, sh) for i, sh in picks if is_custom(sh)]
        self.show_part("inside", bool(custom))
        if custom:
            self.show_value("inside", self.inside, [(i, fill_text(sh)) for i, sh in custom])
        spam = [(i, sh) for i, sh in custom if sh.get("fill") in SPAM_FILLS and not sh.get("hz")]
        self.show_part("gate", bool(spam))
        if spam:
            self.put_all("gate", [(i, fmt(gate_ticks(sh["gate"], app.ppq))) for i, sh in spam])
        self.show_part("vel0", True)
        self.put_all("vel0", [(i, fmt(sh.get("vel0", 100))) for i, sh in picks])
        self.put_all("vel1", [(i, fmt(sh.get("vel1", 100))) for i, sh in picks])
        self.show_part("vel_note", any(sh.get("vel_env") for _, sh in picks))
        cols = [(i, colours_text(sh)) for i, sh in picks]
        chans = [(i, channel_text(app, sh)) for i, sh in picks]
        self.show_value("colours", self.colours, cols)
        self.show_part("colours", True)
        self.show_value("channel", self.channel, chans)
        self.show_part("channel", True)
        # grey summaries of folded groups; Mixed where shapes differ
        mixed = tr("widgets.mixed")

        def one(pairs):
            texts = {t for _, t in pairs}
            return next(iter(texts)) if len(texts) == 1 else mixed

        names = [(i, app.shape_label(sh)) for i, sh in picks]
        shorts = {"shape": one(names)}
        if known:
            got = [one([(i, fmt(p[k])) for i, _, p in known]) for k in range(2)]
            keys = [one([(i, note_name(p[k])) for i, _, p in known]) for k in (2, 3)]
            shorts["place"] = tr("props.place_short", start=got[0], length=got[1], low=keys[0], high=keys[1])
        else:
            shorts["place"] = ""
        gate = []
        if custom:
            gate.append(one([(i, fill_text(sh)) for i, sh in custom]))
        if spam:
            ticks = {gate_ticks(sh["gate"], app.ppq) for _, sh in spam}
            if len(ticks) == 1:
                t = ticks.pop()
                gate.append(trn("props.gate_short", t, n=fmt(t)))
            else:
                gate.append(mixed)
        gate.append(tr("props.vel_short", a=one([(i, fmt(sh.get("vel0", 100))) for i, sh in picks]),
                       b=one([(i, fmt(sh.get("vel1", 100))) for i, sh in picks])))
        shorts["gate"] = ", ".join(gate)
        shorts["colours"] = ", ".join((one(cols), one(chans)))
        for group, text in shorts.items():
            if self.shorts[group].cget("text") != text:
                self.shorts[group].config(text=text)
        self.sync_folds()

    # ---- the steps

    def step_lines(self, picks):
        """Each step of the shown shapes in order: [(key, [(index, shape, tag)])]; also sets self.keys_of."""
        where, order = {}, []
        self.keys_of = {}
        for i, sh in picks:
            tags = S.order_of(sh)
            keys = step_keys(sh, tags)
            self.keys_of[i] = keys
            if not order:
                order = list(keys)
                for k, t in zip(keys, tags):
                    where[k] = [(i, sh, t)]
                continue
            prev = None
            for k, t in zip(keys, tags):
                if k in where:
                    where[k].append((i, sh, t))
                else:
                    order.insert(order.index(prev) + 1 if prev is not None else 0, k)
                    where[k] = [(i, sh, t)]
                prev = k
        # Shape-tab steps run before every step, so they go first.
        self.shape_keys = {k for k in order if is_shape_tag(where[k][0][1], where[k][0][2])}
        order = [k for k in order if k in self.shape_keys] + [k for k in order if k not in self.shape_keys]
        return [(k, where[k]) for k in order]

    def sync_steps(self, picks):
        lines = self.step_lines(picks)
        hidden = self.hidden_keys(picks)
        names = tuple(tag_name(h[0][1], h[0][2]) for _, h in lines)
        offs = tuple(tuple(S.is_off(sh, t) for _, sh, t in h) for _, h in lines)
        shown = (tuple(id(sh) for _, sh in picks), tuple(k for k, _ in lines), tuple(len(h) for _, h in lines), names,
                 offs, tuple(sorted(hidden, key=repr)), self.fixed_lines(picks),
                 tuple(number_spec(h[0][1], h[0][2]) for _, h in lines))  # a unit switch rebuilds the lines (the word
                 # included)
        if shown != self.shown:
            self.shown = shown
            self.build_fixed(picks)
            self.build(picks, lines, names, hidden)
        else:
            for r, (k, h) in zip(self.rows, lines):
                r["holders"] = h
                r["tag"] = h[0][2]
        for r in self.rows:
            if r["box"] is not None:
                self.put_number(r)

    def fixed_lines(self, picks):
        """Fixed lines at the top, which can't move: notes as drawn, plus Single channel's overlap fix."""
        if not picks:
            return ()
        out = ["props.fixed_drawn"]
        if self.app.channel_mode.get() == "single" and any(not sh.get("hz") for _, sh in picks):
            out.append("props.fixed_single")
        return tuple(out)

    def build_fixed(self, picks):
        for w in self.fixed.winfo_children():
            w.destroy()
        for key in self.fixed_lines(picks):
            lb = ttk.Label(self.fixed, text=tr(key), foreground=look.LABEL_OFF)
            lb.pack(anchor="w", padx=(20, 0), pady=1)
            Tooltip(lb, tr(key + "_tip"))

    def make_row(self, p):
        """Line p's widgets, made once and kept."""
        fr = ttk.Frame(self.list)
        grip = ttk.Label(fr, text="≡", foreground=look.HINT, cursor="fleur", padding=(0, 0, 4, 0))
        grip.pack(side="left")
        Tooltip(grip, tr("props.drag_tip"))
        var = tk.BooleanVar()
        tick = ttk.Checkbutton(fr, variable=var, command=lambda: self.on_tick(p))
        tick.pack(side="left")
        lb = ttk.Label(fr, text="")
        lb.pack(side="left")
        count = ttk.Label(fr, text="", foreground=look.HINT, padding=(6, 0, 0, 0))
        x = ttk.Label(fr, text="×", foreground=look.CLOSE, cursor="hand2", padding=(8, 0, 2, 0))
        x.pack(side="right")
        x.bind("<Enter>", lambda e: x.config(foreground=look.CLOSE_HOT))
        x.bind("<Leave>", lambda e: x.config(foreground=look.CLOSE))
        x.bind("<ButtonRelease-1>", lambda e: self.on_remove(e, p))
        Tooltip(x, tr("props.remove_tip"))
        word = ttk.Label(fr, text="", foreground=look.HINT, padding=(4, 0, 0, 0),
                         width=self.unit_width())  # boxes line up in one column, whatever the unit
        boxvar = tk.StringVar()
        entry = ttk.Entry(fr, textvariable=boxvar, width=7)
        entry.bind("<Return>", lambda e: self.on_number(p))
        leave_box(self.app, entry, boxvar, lambda left=False: self.on_number(p, left and entry))
        for w in (fr, grip, lb, count):
            w.bind("<ButtonPress-1>", lambda e: self.on_press(e, p))
            w.bind("<B1-Motion>", self.on_motion)
            w.bind("<ButtonRelease-1>", self.on_release)
        return {"tag": None, "key": None, "holders": [], "frame": fr, "grip": grip, "name": lb, "count": count,
                "tick": tick, "var": var, "box": None, "entry": entry, "boxvar": boxvar, "word": word, "x": x,
                "tick_tip": Tooltip(tick, ""), "name_tip": Tooltip(lb, ""), "box_tip": Tooltip(entry, ""),
                "count_tip": Tooltip(count, "")}

    def build(self, picks, lines, names, hidden):
        """Fills the row pool with these lines; spare rows are hidden."""
        self.empty.pack_forget()
        n = len(lines)
        for r in self.pool[n:]:
            if r["frame"].winfo_manager():
                r["frame"].pack_forget()
        self.rows = []
        if not picks:
            self.scroll.fit()
            return
        if not lines:
            self.empty.pack(anchor="w", padx=(20, 0))
        clumps = {}  # steps hidden by Split: Clumps, per shape
        for p, ((key, holders), name) in enumerate(zip(lines, names)):
            if p == len(self.pool):
                self.pool.append(self.make_row(p))
            r = self.pool[p]
            if not r["frame"].winfo_manager():
                r["frame"].pack(anchor="w", fill="x", pady=1)
            _, sh, tag = holders[0]
            r["tag"], r["key"], r["holders"] = tag, key, holders
            offs = [S.is_off(s, t) for _, s, t in holders]
            off = all(offs)
            r["var"].set(not any(offs))  # half ticked (some off): a click switches them all on
            can_off = tag[0] != S.FX or is_page((sh.get("fx") or [])[tag[1]])
            r["tick"].state(["!disabled" if can_off else "disabled",
                             "alternate" if any(offs) and not off else "!alternate"])
            r["tick_tip"].text = tr("props.tick_tip" if can_off else "props.tick_never") + (
                "\n\n" + tr("props.tick_mixed") if any(offs) and not off else "")
            r["tick_tip"].why = tr("props.tick_never")
            some_clumps = any(t in clumps.setdefault(i, clumps_hidden(s)) for i, s, t in holders)
            grey = off or key in hidden or some_clumps
            opens = self.opens(sh, tag)
            r["name"].config(text=name, foreground=look.LABEL_OFF if grey else "", cursor="hand2" if opens else "fleur")
            r["name_tip"].text = (tr("props.hidden_tip") if key in hidden else tr("props.clumps_hidden")
                                  if some_clumps else tr("props.open_tip") if opens else tr("props.no_window_tip"))
            count = r["count"]
            if len(picks) > 1 and len(holders) < len(picks):
                count.config(text=tr("props.count", n=len(holders), of=len(picks)))
                r["count_tip"].text = tr("props.count_tip", names=names_line(
                    [tr("props.list_row", n=i + 1, name=self.app.shape_label(s)) for i, s, _ in holders]))
                if not count.winfo_manager():
                    count.pack(side="left", after=r["name"])
            elif count.winfo_manager():
                count.pack_forget()
            spec = number_spec(sh, tag)
            word, entry = r["word"], r["entry"]
            if spec is None:
                r["box"] = None
                if entry.winfo_manager():
                    entry.pack_forget()
                    word.pack_forget()
            else:
                r["box"] = entry
                word.config(text=tr(spec[0]))
                r["box_tip"].text = tr("props.number_tip." + tag[0])
                if not entry.winfo_manager():
                    word.pack(side="right")
                    entry.pack(side="right", padx=(10, 0))
            self.rows.append(r)
        self.update_idletasks()
        s = self.app.scale  # short screen: the list is shorter, so Close stays visible
        rest = self.box.winfo_reqheight() - self.scroll.winfo_reqheight()
        self.scroll.most = min(int(LIST_MOST * s), max(int(100 * s), self.winfo_screenheight() - rest - int(120 * s)))
        self.scroll.fit()

    def unit_width(self):
        """Width in letters of the longest unit word, in any language."""
        return max(len(tr(k)) for k in {spec[0] for spec in NUMBERS.values()} | {"props.unit_pct"})

    def put_number(self, r):
        """Sets line r's box: the shared number, or empty when shapes differ (each one's in the tip)."""
        ppq = self.app.ppq
        pairs = []
        for i, sh, tag in r["holders"]:
            v = number_of(sh, tag, ppq)
            pairs.append((i, "" if v is None else fmt(round(v, 3))))
        texts = {t for _, t in pairs}
        text = texts.pop() if len(texts) == 1 else ""
        base = tr("props.number_tip." + r["tag"][0])
        r["box_tip"].text = (mixed_text([(i, t or "–") for i, t in pairs]) + "\n\n" + base
                             if len({t for _, t in pairs}) > 1 else base)
        if self.focus_get() is r["box"] and r["boxvar"].get() != text:
            return
        self.app._loading = True
        try:
            r["boxvar"].set(text)
        finally:
            self.app._loading = False
        good(r["box"])

    def hidden_keys(self, picks):
        """Keys of the steps hidden while a shown shape is being edited."""
        out = set()
        for i, sh in picks:
            t = self.app.edit_tag(sh, i)
            if t is not None:
                keys = step_keys(sh, S.order_of(sh))
                tags = S.order_of(sh)
                gone = set(S.hidden_after(sh, t))
                out.update(k for k, tg in zip(keys, tags) if tg in gone)
        return out

    def sync_hidden(self, picks):
        tags, sh = [], None
        for i, s in picks:  # the shape hiding the most sets the line, as App.edit_hidden_steps does
            t = self.app.edit_tag(s, i)
            got = S.hidden_after(s, t) if t is not None else []
            if len(got) > len(tags):
                tags, sh = got, s
        text = tr("edit.hidden", names=names_line([tag_name(sh, t) for t in tags])) if tags else ""
        if text != self.hidden_text.cget("text"):
            self.hidden_text.config(text=text)
        if bool(text) != bool(self.hidden.winfo_manager()):
            if text:
                self.hidden.pack(anchor="w", fill="x", pady=(6, 0), before=self.buttons)
            else:
                self.hidden.pack_forget()

    def preview_all(self):
        self.app.colour_edit_leave()
        self.sync()

    # ---- drag to reorder, click to open

    def on_press(self, e, p):
        self.press = {"row": p, "y": e.y_root, "moved": False, "to": p}

    def place_at(self, y_root):
        for p, r in enumerate(self.rows):
            f = r["frame"]
            if y_root < f.winfo_rooty() + f.winfo_height() / 2:
                return p
        return len(self.rows)

    def on_motion(self, e):
        pr = self.press
        if pr is None:
            return
        if not pr["moved"] and abs(e.y_root - pr["y"]) < DRAG_PX:
            return
        pr["moved"] = True
        slot = self.place_at(e.y_root)
        pr["to"] = slot - (slot > pr["row"])
        if self.rows:
            ref = self.rows[min(slot, len(self.rows) - 1)]["frame"]
            y = ref.winfo_y() - 1 if slot < len(self.rows) else ref.winfo_y() + ref.winfo_height()
            self.drop_line.place(x=0, y=y, relwidth=1.0)
            self.drop_line.lift()

    def on_release(self, e):
        pr, self.press = self.press, None
        self.drop_line.place_forget()
        if pr is None:
            return
        if pr["moved"]:
            if pr["to"] != pr["row"]:
                self.move(pr["row"], pr["to"])
        else:
            self.open_step(pr["row"])

    def opens(self, sh, tag):
        """True if the step has its own window (a click on its name opens it)."""
        kind, n = tag
        if kind == S.FX:
            fx = sh.get("fx") or []
            return n < len(fx) and is_page(fx[n]) and fx[n]["tool"] in PAGE_WINDOWS
        return kind in ("mode", "stir", "warp", "liquify", "sustain", "extend", "subtract")

    def open_step(self, p):
        if not 0 <= p < len(self.rows) or not self.rows[p]["holders"]:
            return
        i, sh, (kind, n) = self.rows[p]["holders"][0]  # several shapes: the first one having the step decides
        app = self.app
        if kind == S.FX:
            fx = sh.get("fx") or []
            if n < len(fx) and is_page(fx[n]):
                open_page(app, sh, sum(1 for st in fx[:n] if is_page(st)))
        elif kind == "mode":
            app.open_shares()
        elif kind == "stir":
            app.open_stir()
            if app.stir_window:
                app.stir_window.show_tab(n)
        elif kind == "warp":
            app.open_warp()
        elif kind == "liquify":
            app.open_liquify()
        elif kind in ("sustain", "extend", "subtract"):
            mod = importlib.import_module(f"window.{kind}_window")
            getattr(mod, "open_" + kind)(app)

    def begin(self, name):
        """Start of a change: takes typed numbers elsewhere, then one undo step. Own boxes ignore input while it runs
        (busy): the box typed in is this change; asking again went round and round."""
        app = self.app
        self.busy = True
        try:
            app.commit_typing()
        finally:
            self.busy = False
        if app.notes_late:
            app.shapes_changed(now=True)
        app.push_undo(name=name)

    def take_typed(self):
        """Enters a number typed but not entered yet, as its own undo step, before the change that follows."""
        try:
            w = self.focus_get()
        except KeyError:
            return
        fn = self.app.leave_boxes.get(w)
        if fn is not None and str(w).startswith(str(self)):
            fn()

    def done(self, step=None, targets=None):
        """After a change: refreshes notes, panel and windows; the step counts only when the targets are the whole
        selection."""
        app = self.app
        if step is not None and targets is not None and set(targets) != set(app.sels):
            step = None
        app.colour_edit_set(step)
        app.shapes_changed()
        app.sync_recolour()
        app.sync_panel()
        app.schedule_autosave()
        self.sync()

    def same_list(self, r):
        """Shown shapes whose step list matches the first one having line r's step, and how many are left out (moving /
        × go to them only, user 2026-11-11)."""
        ref = self.keys_of.get(r["holders"][0][0])
        picks = self.picks()
        out = [(i, sh) for i, sh in picks if self.keys_of.get(i) == ref]
        return out, len(picks) - len(out)

    def skipped_line(self, done, left):
        """Text for how many shapes a move / × reached and why the rest didn't follow; empty when all did."""
        return trn("props.done_on", done, n=done) + " " + trn("props.skipped", left, left=left) if left else ""

    def move(self, a, b):
        """Moves line a to place b on every shape with the same list (one undo step); says why when the order can't be
        kept."""
        if not (0 <= a < len(self.rows) and 0 <= b < len(self.rows)):
            return
        self.take_typed()  # first: typed numbers may change the shapes the order is worked out on
        if not (0 <= a < len(self.rows) and 0 <= b < len(self.rows)):
            return
        r = self.rows[a]
        keys = [x["key"] for x in self.rows]
        key = keys.pop(a)
        keys.insert(b, key)
        shapes = getattr(self, "shape_keys", set())
        if key in shapes:  # Shape tabs run first, so they can't move.
            return self.say(tr("props.shape_first"))
        targets, left = self.same_list(r)
        own = self.keys_of[targets[0][0]]
        mine = set(own)
        ra = own.index(key)
        # its place among the non-Shape steps, then the same place in the full order
        p = [k for k in keys if k in mine and k not in shapes].index(key)
        rest = [k for k in own if k != key]
        plain = [k for k in rest if k not in shapes]
        rb = rest.index(plain[p]) if p < len(plain) else len(rest)
        if ra == rb:
            return self.say(tr("props.move_nothing") if left else "")
        news = []
        for i, sh in targets:
            new = S.moved(sh, ra, rb)
            if new is None:
                return self.say(tr("props.cant_move"))
            news.append((sh, new))
        self.say(self.skipped_line(len(targets), left))
        self.editing = None
        self.begin(tr("props.undo_move"))
        for sh, new in news:
            sh.clear()
            sh.update(new)
        self.done()

    def say(self, text):
        """The orange line under the list; sync clears it when the shown shapes change."""
        self.said_for = tuple(id(sh) for _, sh in self.picks())
        self.status.config(text=text)
        if bool(text) != bool(self.status.winfo_manager()):
            if text:
                self.status.pack(anchor="w", fill="x", pady=(6, 0), before=self.buttons)
            else:
                self.status.pack_forget()

    def on_tick(self, p):
        """On / off for every shown shape having that step; a half tick (some off) switches all on."""
        if not 0 <= p < len(self.rows):
            return
        off = not self.rows[p]["var"].get()  # read first: taking a typed number may refill the ticks
        self.take_typed()
        if not 0 <= p < len(self.rows):
            return
        r = self.rows[p]
        change = [(sh, tag) for _, sh, tag in r["holders"] if S.is_off(sh, tag) != off]
        if not change:
            return self.sync(follow=False)
        self.editing = None
        self.begin(tr("props.undo_off" if off else "props.undo_on"))
        for sh, tag in change:
            S.with_off(sh, tag, off)
        self.done()

    def on_remove(self, e, p):
        if not (0 <= e.x < e.widget.winfo_width() and 0 <= e.y < e.widget.winfo_height()):
            return  # released off the ×: no action, as with a button
        if not 0 <= p < len(self.rows):
            return
        self.take_typed()
        if not 0 <= p < len(self.rows):
            return
        r = self.rows[p]
        targets, left = self.same_list(r)
        tag = r["holders"][0][2]
        self.say(self.skipped_line(len(targets), left))
        self.editing = None
        self.begin(tr("props.undo_remove", name=tag_name(r["holders"][0][1], tag)))
        for _, sh in targets:
            removed(self.app, sh, tag)
        self.done()

    def on_number(self, p, left=None):
        """A step's main number typed (Enter or box left): shapes with that step and the same unit get it; that step is
        being edited."""
        if self.app._loading or self.busy or not 0 <= p < len(self.rows):
            return
        r = self.rows[p]
        if left is not None and unchanged(left):
            return
        holders = r["holders"]
        if not holders:
            return
        tag0 = holders[0][2]
        spec = number_spec(holders[0][1], tag0)
        text = r["boxvar"].get().strip().rstrip("%°")
        if not text and len({number_of(sh, t, self.app.ppq) for _, sh, t in holders}) > 1:
            return good(r["box"])  # empty Mixed box: nothing typed; empty Sustain: removes the limit
        try:
            v = None if not text and tag0[0] == "sustain" else float(calc(text))
            if v is not None and not spec[1] <= v <= spec[2]:
                raise ValueError
        except (ValueError, ZeroDivisionError):
            return bad(r["box"])
        good(r["box"])
        ppq = self.app.ppq
        changes, other_unit, step, tags = [], 0, None, set()
        for i, sh, tag in holders:
            if number_spec(sh, tag) != spec:  # other units are skipped (Gate extend in % vs ticks)
                other_unit += 1
                continue
            old = number_of(sh, tag, ppq)
            if old is not None and v is not None and abs(old - v) < 1e-9 or old is None and v is None:
                continue
            if tag[0] in S.COLOURS:
                rc = clean_recolour(sh.get("recolour"))
                new = ordered(rc, clean_recolour(with_number(sh, tag, v, ppq)["recolour"]))
                if new == rc:
                    continue
                changes.append((i, sh, "recolour", new))
                step = step or edited_step(rc, new) or tag
            else:
                changes.append((i, sh, tag[0], with_number(sh, tag, v, ppq)[tag[0]]))
                step = step or tag
            tags.add(tuple(tag))
        self.say(trn("props.other_unit", other_unit, n=other_unit) if other_unit else "")
        if not changes:
            return
        self.editing = tag0[0]
        self.begin(tr("props.undo_number", name=tag_name(holders[0][1], tag0)))
        for _, sh, k, val in changes:
            sh[k] = val
        self.done(step if len(tags) == 1 else None, [i for i, *_ in changes])

    # ---- the basics typed

    def number_in(self, key, lo, hi):
        """The number typed in basics box key; None if wrong (the box goes back)."""
        var, e = self.vars[key], self.entries[key]
        v = read_number(var.get(), lo, hi)
        if v is None:
            bad(e)
            return None
        good(e)
        return v

    def on_place(self, key, left=None):
        """Start / Length / Lowest / Highest key typed: moves or sizes the shapes (one undo step)."""
        app = self.app
        if app._loading or self.busy or left is not None and unchanged(left):
            return
        if self.blank(key):
            return
        if app._grid_finish:  # a sizing typed just before is put on first
            typed = self.vars[key].get()
            app._grid_finish()
            self.vars[key].set(typed)  # putting it on refills the boxes: the typed number is restored
        t_lo, p_lo, p_hi = app.point_limits()
        lo_hi = {"start": (t_lo, 10 ** 9), "low": (p_lo, p_hi), "length": (1, 10 ** 9)}.get(key, (p_lo, p_hi))
        v = self.number_in(key, *lo_hi)
        if v is None:
            return
        v, ppq = round(v), app.ppq
        changes = []  # several shown: each moves / sizes the same way (user 2026-11-11)
        for i, sh in self.picks():
            got = self.place_of(sh, i)
            if got is None or key in ("length", "high") and sh.get("hz"):
                continue
            a, n, lo, hi = got
            if key == "start":
                change = None if v == a else ("move", (v - a) / ppq, 0)
            elif key == "low":
                change = None if v == lo or v + hi - lo > p_hi else ("move", 0, v - lo)
            elif key == "length":
                change = None if v == n or not n else ("size", a / ppq, v / n, lo - 0.5, 1.0)
            else:
                change = (None if v == hi or v < lo or hi == lo else
                          ("size", 0.0, 1.0, lo - 0.5, (v - lo + 1) / (hi - lo + 1)))
            if change is not None:
                changes.append((sh, change))
        if not changes:
            return self.sync(follow=False)
        nudge = len(changes) <= NUDGE_SHAPES

        def news_of():
            news = []
            for sh, change in changes:
                if change[0] == "move":
                    db, dp = change[1], change[2]
                    news.append((sh, dict(sh, pts=[[b + db, p + dp] for b, p in sh["pts"]])))
                else:
                    news.append((sh, self.sized(sh, change, key, v) if nudge else app.stretched(sh, *change[1:])))
            return news

        def put_on(news):
            self.begin(tr("props.undo_place"))
            for sh, new in news:
                sh.clear()
                sh.update(new)
            app.roll.box_kept = None  # a kept Select box would sit at the old place
            self.done()
        # slow shapes: sizing runs in a thread; put on once found, if the shapes are unchanged
        slow = nudge and sum(app._shape_took.get(id(sh), 0.0) for sh, c in changes if c[0] == "size") > 0.02
        if not slow or not app.count_later_ok():
            return put_on(news_of())
        from notes.engine import shape_key
        was = [shape_key(sh) for sh, _ in changes]
        got = {}

        def work():
            try:
                got["news"] = news_of()
            except Exception:  # on error the usual way below runs and tells
                pass

        def settle():
            """Put the sizing on if the shapes are unchanged, else make the notes as after an edit."""
            if app._grid_finish is not finish:
                return
            app._grid_finish = None
            if (self.winfo_exists() and all(any(s is sh for s in app.shapes) for sh, _ in changes)
                    and [shape_key(sh) for sh, _ in changes] == was):
                put_on(got["news"] if "news" in got else news_of())
            else:
                app.shapes_changed()  # ends the "Making notes…" wait as after any edit

        def check():
            if app._grid_finish is not finish:
                return
            if worker.is_alive():
                self.after(15, check)
                return
            settle()

        def finish():
            worker.join()
            settle()
        worker = threading.Thread(target=work, daemon=True, name="notes")
        app._grid_finish = finish  # clicks, undo and typed numbers wait for it; the newest one wins
        if not app._bg_notes:  # shows the Making notes box from Enter on, as after an edit
            app._bg_since = time.perf_counter()
            app.after(160, app.roll.request_redraw)
        app.notes_late = app._bg_notes = True
        from window import notes_wait
        app._bg_serial = notes_wait.last_event  # other Enter bindings don't wait for it
        worker.start()
        self.after(15, check)

    def sized(self, sh, change, key, v):
        """Stretch sh so its notes' Length / Highest key match v as near as possible; returns the new shape."""
        from notes.engine import shape_notes_tracks
        app = self.app
        _, ab, kx, ap, ky = change
        k0 = kx if key == "length" else ky

        def made(k):
            new = app.stretched(sh, ab, k, ap, 1.0) if key == "length" else app.stretched(sh, ab, 1.0, ap, k)
            try:
                got = place_in(np.asarray(shape_notes_tracks(new, app.ppq, app.keys)[0]).reshape(-1, 4))
            except Exception:
                got = None
            return new, None if got is None else got[1] if key == "length" else got[3]

        best, tried = None, []

        def keep(k):
            nonlocal best
            new, r = made(k)
            tried.append((k, r))
            if r is not None and (best is None or (abs(r - v), abs(k - 1)) < (abs(best[1] - v), abs(best[2] - 1))):
                best = (new, r, k)
            return r

        k = k0
        for _ in range(NUDGE_TRIES):
            r = keep(k)
            if r is None or r == v:
                break
            lo = [t for t in tried if t[1] is not None and t[1] < v]
            hi = [t for t in tried if t[1] is not None and t[1] > v]
            if lo and hi:  # halfway between the nearest under and over
                k = (max(lo, key=lambda t: t[1])[0] + min(hi, key=lambda t: t[1])[0]) / 2
            else:
                k = k * (v / max(r, 1) if key == "length" else (v + 0.5 - ap) / max(0.5, r + 0.5 - ap))
            if any(abs(k - t[0]) < 1e-9 for t in tried):
                break
        return best[0] if best is not None else made(k0)[0]

    def blank(self, key):
        """Empty box on Mixed: nothing typed; True when it was empty (then resync)."""
        if self.vars[key].get().strip():
            return False
        good(self.entries[key])
        self.sync(follow=False)
        return True

    def on_edges(self):
        """Top and bottom: each shown straight box snaps to the key lines (half a key out / in; off both = nearest), one
        undo step (user 2026-11-24)."""
        unhighlight(self.edges)
        app = self.app
        if app._loading or self.busy:
            return
        text = self.edges.get()
        to = next((w for w, k in EDGE_KEYS.items() if tr(k) == text), None)
        lib = library_lower()
        news = [(sh, with_row_edges(sh, to)) for _, sh in self.picks() if to and row_edges_can(sh, lib)]
        news = [(sh, pts) for sh, pts in news if pts is not None]
        if not news:
            return self.sync(follow=False)
        self.begin(tr("props.undo_edges"))
        for sh, pts in news:
            sh["pts"] = pts
        app.roll.box_kept = None  # kept Select box would be at the old place
        self.done()

    def on_gate(self, key, left=None):
        app = self.app
        if app._loading or self.busy or left is not None and unchanged(left):
            return
        if self.blank(key):
            return
        v = self.number_in(key, 0.5, 10 ** 7)
        if v is None:
            return
        beats = int(v + 0.5) / app.ppq
        spam = [sh for _, sh in self.picks() if is_custom(sh) and sh.get("fill") in SPAM_FILLS and not sh.get("hz")
                and not (abs(sh["gate"] - beats) < 1e-12 and not sh.get("range"))]
        if not spam:
            return self.sync(follow=False)
        if not app.confirm_big([dict(sh, gate=beats) for sh in spam]):
            return self.sync(follow=False)
        self.begin(tr("panel_custom.spam_gate"))
        for sh in spam:
            sh["gate"] = beats
            if sh.get("range"):  # a typed gate = one flat gate; the range is kept as range_kept for the Range window,
            # as in the panel
                sh["range_kept"] = sh.pop("range")
        self.done()

    def on_name(self, left=None):
        """Name typed: every picked shape gets it; empty = automatic name back; one undo step."""
        app = self.app
        if app._loading or self.busy or left is not None and unchanged(left):
            return
        picks = self.picks()
        typed = self.vars["name"].get()
        if not typed.strip() and len({own_name(sh) or app.shape_label(sh, named=False) for _, sh in picks}) > 1:
            return self.blank("name")
        self.busy = True
        try:
            app.commit_typing()
        finally:
            self.busy = False
        rename_shapes(app, [i for i, _ in picks], typed)
        self.sync(follow=False)

    def on_velocity(self, key, left=None):
        app = self.app
        if app._loading or self.busy or left is not None and unchanged(left):
            return
        if self.blank(key):
            return
        v = self.number_in(key, 1, 127)
        if v is None:
            return
        v = int(round(v))
        # same number = nothing, so a paste's own velocities survive Enter (2026-12-18)
        shapes = [sh for _, sh in self.picks() if sh.get(key, 100) != v or sh.get("vel_env")]
        if not shapes:
            return self.sync(follow=False)
        from notes.fx import typed_velocity
        self.begin(tr("app.velocity"))
        for sh in shapes:
            sh[key] = v
            sh.pop("vel_env", None)
            sh.pop("own_vel", None)
            if sh.get("fx"):  # a velocity line kept as a step: fx.typed_velocity fixes it
                sh["fx"] = typed_velocity(sh["fx"], sh.get("vel0", 100), sh.get("vel1", 100))
                if sh["fx"] is None:
                    del sh["fx"]
        self.done()

    # ---- Add ▾ / Hz bass settings…

    def fill_add(self):
        m = self.add_menu
        m.delete(0, "end")
        app = self.app
        i, sh = self.shape()
        if sh is None:
            return
        # Add goes to every shown shape (user 2026-11-11); greyed = worked out on the shown ones
        picks = self.picks()
        was = (set(app.sels), app.sel)
        app.sels, app.sel = {i for i, _ in picks}, picks[0][0]
        try:
            tools = bool(app.note_tool_sels())
            sus = [bool(importlib.import_module("window.sustain_window").sustain_targets(app)),
                   bool(importlib.import_module("window.subtract_window").subtract_targets(app))]
            gf = app.gate_flip_state()
            colours = bool(app.recolour_targets())
            rev = bool(app.reverse_targets())
        finally:
            app.sels, app.sel = was
        go = self.to_picked
        for tool in ADD_TOOLS:
            mod, fn, _ = PAGE_WINDOWS[tool]
            m.add_command(label=tr("props.add_" + tool), state="normal" if tools else "disabled",
                          command=go(lambda mod=mod, fn=fn: getattr(importlib.import_module(mod), fn)(app)))
        m.add_command(label=tr("roll_menu.glue"), command=go(app.glue_selected), state="normal" if tools else "disabled")
        m.add_separator()
        for kind in ("sustain", "extend", "subtract"):
            mod = importlib.import_module(f"window.{kind}_window")
            ok = sus[0] if kind == "sustain" else sus[1]
            m.add_command(label=tr(kind + ".menu"), state="normal" if ok else "disabled",
                          command=go(lambda mod=mod, kind=kind: getattr(mod, "open_" + kind)(app)))
        if gf:
            m.add_command(label=tr("app.gate_flip"), command=go(app.gate_flip),
                          state="normal" if gf[0] and not gf[1] else "disabled")
        if not colours:
            return
        m.add_separator()
        has = set()
        for _, s in picks:
            rc = clean_recolour(s.get("recolour"))
            if rc and "mode" in rc_order(rc):
                has.add("mode")
        for mode in MODES:  # one Shuffle / Split per shape: greyed while it has one
            m.add_command(label=tr("recolour." + mode), command=go(lambda mode=mode: self.add_mode(mode)),
                          state="disabled" if "mode" in has else "normal")
        m.add_command(label=tr("stir.button"), command=go(self.add_stir))
        m.add_command(label=tr("warp.button"), command=go(app.open_warp))
        m.add_command(label=tr("liquify.button"), command=go(app.open_liquify))
        last = rc_tags(shape_order(sh))[-1:]
        twice = bool(last) and last[0][0] == "turned"
        m.add_command(label=tr("order.add_reverse_last" if twice else "join_split.reverse_tracks"),
                      command=go(app.reverse_tracks), state="normal" if rev and not twice else "disabled")

    def to_picked(self, fn):
        """Wrap fn to run on the shown shapes, selecting them first if only some are picked; the list on the left stays
        as it is (our_sels)."""
        def run():
            app = self.app
            want = {i for i, _ in self.picks()}
            if want and want != set(app.sels):
                listed = list(self.listed)
                self.our_sels = frozenset(want)
                app.select_many(want, self.picks()[0][0])
                self.listed = listed
                self.our_sels = frozenset(app.sels)
            fn()
        return run

    def add_mode(self, mode):
        self.editing = None
        self.app.change_recolour(lambda old, t: old if old and old["mode"] in MODES else
                                 dict(old or {"seed": new_seed()}, mode=mode, amount=START_AMOUNT[mode]),
                                 tr("order.undo_add"))
        self.sync()

    def add_stir(self):
        """Adds a new Stir tab at the end, as the Stir window's + does."""
        app = self.app
        app.open_stir()
        w = app.stir_window
        i, sh = self.shape()
        if w and not w.fresh and sh is not None and rc_order(clean_recolour(sh.get("recolour"))).count("stir"):
            w.on_add()

    def make_like(self):
        """Copy this shape's steps to every other listed shape, one undo step (user 2026-11-11); steps a shape can't
        have are left out and counted."""
        app = self.app
        picks = self.picks()
        if len(picks) != 1 or len(self.listed) < 2:
            return
        i, src = picks[0]
        others = [app.shapes[j] for j in self.listed if j != i and j < len(app.shapes)]
        if not others:
            return
        self.editing = None
        app.commit_typing()
        app.colour_edit_leave()
        self.begin(tr("props.undo_like"))
        left_out = 0
        for sh in others:
            left_out += made_like(sh, src)
            settle_steps(app, sh)
        self.say(trn("props.like_left_out", left_out, n=left_out) if left_out else "")
        self.done()

    def open_hz(self):
        from window.hz_window import open_hz
        open_hz(self.app)

    def close(self):
        app = self.app
        app.properties_window = None
        if self.editing is not None and not app.edit_window_open(self.editing):
            app.colour_edit_leave(self.editing)  # its number was edited here: later steps come back
        self.editing = None
        self.destroy()
        app.roll.focus_set()


# ---- the words and numbers it shows (the rest: window/props_text.py)

def number_spec(sh, tag):
    """Return (unit key, lowest, highest) of the tag's number box, or None."""
    kind = tag[0]
    if kind == "mode":
        rc = clean_recolour(sh.get("recolour")) or {}
        return NUMBERS[kind] if rc.get("mode") in MODES else None
    if kind == "extend" and (sh.get("extend") or {}).get("unit") == "pct":
        return "props.unit_pct", 0.0, 1000.0
    return NUMBERS.get(kind)


def open_page(app, sh, n):
    """Open the n-th note tool page of sh on its tab."""
    fx = sh.get("fx") or []
    at = [k for k, st in enumerate(fx) if is_page(st)]
    if n >= len(at) or fx[at[n]]["tool"] not in PAGE_WINDOWS:
        return
    mod, fn, attr = PAGE_WINDOWS[fx[at[n]]["tool"]]
    getattr(importlib.import_module(mod), fn)(app)
    w = getattr(app, attr, None)
    if w and w.targets and w.same() and w.app.shapes[w.targets[0]] is sh:
        w.pick_page(at[n])


# ---- several shapes (stage E)

def mixed_text(pairs):
    """Tip text: the shared sentence, then each shape's value, up to TIP_MOST values (then a "more" line)."""
    lines = [tr("props.value_of", n=i + 1, value=t) for i, t in pairs[:TIP_MOST]]
    if len(pairs) > TIP_MOST:
        lines.append(trn("props.more_values", len(pairs) - TIP_MOST, n=len(pairs) - TIP_MOST))
    return tr("widgets.mixed_tip") + "\n\n" + "\n".join(lines)
