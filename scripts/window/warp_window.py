"""Recolour's Warp… window (side panel Warp… between Stir… and Liquify…, panel_recolour.py; notes/warp.py; user
2026-11-09, PLAN.md: "like Liquify": a small window of its own, the grid dragged on the piano roll). Follows the
selection like Liquify….
The window holds Grid size (3 x 3 / 4 x 4 / 5 x 5 cells, or Custom…: cells across and up apart, 1..20 each in two
number boxes; user 2026-11-09, long thin shapes), Preset + its Bend % + Across / Up (notes/warp_presets.py, user
2026-11-10), Cells (Smooth / Straight cells; was "Bend:") and At the edges (Stir's choices),
plus Reset. Each one is the shapes' own (one undo step, only shapes with a Warp change; several picked and different
= blank); a shape with no Warp yet takes the window's picks (settings.ini [warp]) when its first point is dragged.
Grid size on a warped shape RE-FITS its bend onto the new grid (user 2026-11-09: nothing lost); sizes changed one
after another re-fit from the bend before the first of them (_fit), so 4 x 4 -> 12 x 3 -> 4 x 4 gives the bend back.
Mirror: ONE dropdown Off / Sideways / Up / down / 4-way / Half turn (user 2026-11-09, PLAN C3 + C5; like the drawer's)
= a drawing aid in settings.ini [warp] mirror, read by roll_warp at every drag move."""

import json
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from files import settings
from files.lang import tr
from files.mathexpr import calc, fmt
from notes import warp as wp_
from notes import warp_presets as pr
from notes.recolour import KEEP, STIR_EDGES, clean_recolour, new_seed
from window.drawer_library import clean_name
from window.widgets import help_page
from window import look
from window.default_pin import DefaultPin
from window.edit_line import EditLine
from window.widgets import Scrub, ShortLabel, Tooltip, bad, good, leave_box, open_or_lift, remember_place, \
    same_or_blank, unchanged
from window.widgets_tips import greyed_why
from window import warp_own as wo
from window.widgets import name_index, name_list, set_names, unhighlight

BENDS = (True, False)  # index = place in the Cells dropdown: Smooth first
CELLS = ("cols", "rows")  # Custom boxes: cells across, then cells up
MIRRORS = ("off", "side", "up", "both", "half")  # Mirror dropdown order; both = 4-way, half = Half turn
SPLITS = ("across", "down", "both")  # Split buttons: across = side to side, down = top to bottom, both


def put(name, value):
    """Writes a setting to settings.ini only for mirror: the other picks are not kept (user 2026-11-23)."""
    if name == "mirror":
        settings.put_quiet("warp", name, value)


# Picks for a shape with no Warp yet; the user's pinned default overrides these.
PROGRAM = {"cols": 4, "rows": 4, "custom": False, "smooth": True, "edge": "escape", "edges": wp_.DEFAULTS["edges"],
           "folds": wp_.DEFAULTS["folds"], "moves": "colours", "bend_colours": True, "chop": True, "preset": "arc",
           "preset_bend": 50.0, "preset_way": "across"}


def clean_picks(v):
    """Saved default -> only its usable picks, or None if none are left."""
    if not isinstance(v, dict):
        return None
    out = {}
    for k in ("cols", "rows"):
        if isinstance(v.get(k), int) and not isinstance(v[k], bool) and wp_.cells_ok(v[k]):
            out[k] = v[k]
    for k in ("custom", "smooth", "bend_colours", "chop"):
        if isinstance(v.get(k), bool):
            out[k] = v[k]
    for k, ok in (("edge", STIR_EDGES), ("edges", wp_.EDGES), ("folds", wp_.FOLDS), ("moves", ("colours", "shape")),
                  ("preset", pr.PRESETS), ("preset_way", pr.WAYS)):
        if v.get(k) in ok:
            out[k] = v[k]
    b = v.get("preset_bend")
    if isinstance(b, (int, float)) and not isinstance(b, bool) and 0 < abs(b) <= pr.MOST_BEND:
        out["preset_bend"] = float(b)
    return out or None


def fit_key(w):
    """Warp -> a JSON key for _fit: all settings and points."""
    return json.dumps(wp_.clean_warp(w), sort_keys=True)


class WarpWindow(DefaultPin, tk.Toplevel):
    notes_pass = True  # Clicks and keys don't wait for notes made in the background (notes_wait).
    KEY = "warp"  # Section name in shape-defaults.ini.
    ATTR = "warp_window"

    # ---- the user's own default ("use as default" pin, window/default_pin.py): the picks a shape without a Warp
    # The pinned default holds the picks only: not points, handles, split lines, Strength, shown or Mirror.

    @classmethod
    def clean_saved(cls, v):
        return clean_picks(v)

    @classmethod
    def default_title(cls):
        return tr("warp.title")

    @classmethod
    def editor_class(cls):
        return warp_editor(cls)

    @classmethod
    def program_default(cls):
        return dict(PROGRAM)

    def can_save_default(self):
        return True

    def picks(self):
        return {"cols": self.cols, "rows": self.rows, "custom": self.custom, "smooth": self.smooth,
                "edge": self.edge, "edges": self.edges, "folds": self.folds, "moves": self.moves,
                "bend_colours": self.bend_colours_pick, "chop": self.chop_pick, "preset": self.preset,
                "preset_bend": self.preset_bend, "preset_way": self.preset_way}

    def default_now(self):
        """Settings of the first selected Warp, or the window's picks if it has none."""
        out = self.picks()
        tgts = self.targets()
        w = self.cleaned(tgts[0])[1] if tgts else None
        if w:
            for k in ("cols", "rows", "smooth", "edge", "edges", "folds"):
                out[k] = w[k]
            out["custom"] = (w["cols"], w["rows"]) not in wp_.GRIDS
            out["moves"] = self.kind_of(tgts[0])
            out["bend_colours"], out["chop"] = w.get("bend_colours", True), w.get("chop", True)
            p = self.preset_of(w)
            if p and p[1]:
                out["preset"], out["preset_bend"], out["preset_way"] = p
        return clean_picks(out)

    @classmethod
    def describe_default(cls, v, ppq):
        v = dict(PROGRAM, **v)
        words = [tr("warp.grid_n", cols=v["cols"], rows=v["rows"]),
                 tr("warp.smooth" if v["smooth"] else "warp.straight"),
                 tr("stir.moves_shape" if v["moves"] == "shape" else "stir.moves_colours"),
                 f"{tr('warp.preset')} {tr('warp.preset_' + v['preset'])} {fmt(v['preset_bend'])}%"]
        return ", ".join(words)

    def __init__(self, app):
        super().__init__(app)
        self.withdraw()
        self.app = app
        setattr(app, self.ATTR, self)
        self.title(tr("warp.title"))
        self.transient(app)
        self.resizable(False, False)
        # What a shape's first drag or preset takes: the program's own, or the pinned default.
        p = dict(PROGRAM, **(self.saved_default() or {}))
        self.cols, self.rows, self.custom, self.smooth = p["cols"], p["rows"], p["custom"], p["smooth"]
        self.edge, self.edges, self.folds = p["edge"], p["edges"], p["folds"]
        # Moves: Colours or Shape; the two ticks apply only under Shape.
        self.moves, self.bend_colours_pick, self.chop_pick = p["moves"], p["bend_colours"], p["chop"]
        self._fit = {}  # fit_key of a Warp after a size change -> the Warp before the first size change.
        # Last preset picked, with its Bend % and way, for shapes that have none yet.
        self.preset, self.preset_bend, self.preset_way = p["preset"], p["preset_bend"], p["preset_way"]
        self._warps = {}  # id(recolour) -> (recolour, its full Warp): cached so each one is cleaned once.
        self._keys = {}  # id(Warp) -> (Warp, its fit_key): cache.
        self._seen = {}  # fit_key -> the preset it matches, as the Preset row shows it.
        self._own_seen = {}  # (fit_key, frame) -> the user's own bend it matches (warp_own), or None.
        self.own = wo.load_presets()  # The user's own bends, newest last.
        box = ttk.Frame(self, padding=12)
        box.pack(fill="both", expand=True)
        self.what = ShortLabel(box, text="", foreground=look.HINT)
        self.what.pack(anchor="w", fill="x")
        form = ttk.Frame(box)
        form.pack(anchor="w", fill="x", pady=(8, 0))
        # Moves on row 0; the Colours bend tick matters only under Shape.
        word = ttk.Label(form, text=tr("stir.moves"))
        word.grid(row=0, column=0, sticky="w", pady=(0, 6))
        Tooltip(word, tr("warp.moves_tip"))
        top = ttk.Frame(form)
        top.grid(row=0, column=1, sticky="w", padx=(6, 0), pady=(0, 6))
        line = ttk.Frame(top)
        line.pack(anchor="w")
        values = [tr("stir.moves_colours"), tr("stir.moves_shape")]
        b = self.moves_box = ttk.Combobox(line, values=values, state="readonly", width=max(len(v) for v in values) + 1)
        b.pack(side="left")
        b.bind("<<ComboboxSelected>>", lambda e: self.on_moves())
        Tooltip(b, tr("warp.moves_tip"))
        self.bend_colours = tk.BooleanVar(value=True)
        t = self.bend_colours_tick = ttk.Checkbutton(line, text=tr("stir.bend_colours"), variable=self.bend_colours,
                                                     command=self.on_bend_colours)
        t.pack(side="left", padx=(12, 0))
        Tooltip(t, tr("warp.bend_colours_tip"))
        # Cut notes where bent: only under Shape.
        self.chop = tk.BooleanVar(value=True)
        t = self.chop_tick = ttk.Checkbutton(top, text=tr("stir.chop"), variable=self.chop, command=self.on_chop)
        t.pack(anchor="w", pady=(2, 0))
        Tooltip(t, tr("warp.chop_tip"))
        self.boxes = {}
        grids = [tr("warp.grid_n", cols=c, rows=r) for c, r in wp_.GRIDS] + [tr("warp.custom")]
        # Top to bottom: Grid size, Preset, Cells, edges, folds, At the edges. Cells was "Bend:" (user 2026-11-10).
        rows = (("grid", grids, self.on_grid, 0),
                ("preset", [tr(f"warp.preset_{k}") for k in pr.PRESETS], self.on_preset, 2),
                ("bend", [tr("warp.smooth"), tr("warp.straight")], self.on_bend, 4),
                ("edges", [tr(f"warp.edges_{c}") for c in wp_.EDGES], self.on_edges, 5),
                ("folds", [tr(f"warp.folds_{c}") for c in wp_.FOLDS], self.on_folds, 6),
                ("edge", [tr(f"stir.edge_{c}") for c in STIR_EDGES], self.on_edge, 7))
        for name, values, act, r in rows:
            word = ttk.Label(form, text=tr(f"warp.{name}"))
            word.grid(row=r + 1, column=0, sticky="w", pady=2)
            Tooltip(word, tr(f"warp.{name}_tip"))
            wide = values + ([tr("warp.preset_none"), tr("warp.preset_custom")] if name == "preset" else [])
            b = ttk.Combobox(form, values=values, state="readonly", width=max(len(v) for v in wide) + 1)
            b.grid(row=r + 1, column=1, sticky="w", padx=(6, 0), pady=2)
            b.bind("<<ComboboxSelected>>", lambda e, act=act: act())
            Tooltip(b, tr(f"warp.{name}_tip"))
            self.boxes[name] = b
        # Own bends at the top of the Preset list under a line (user 2026-11-23); Save and Delete beside it.
        b = name_list(self.boxes["preset"])
        b.config(postcommand=self.fill_presets)
        self.fill_presets()
        orow = ttk.Frame(form)  # Box and buttons share one row: a third column widened the whole window.
        orow.grid(row=3, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=2)
        b.grid_forget()
        b.pack(in_=orow, side="left")
        b.lift()  # Made before the row's frame, so lift() keeps it on top.
        self.own_save = ttk.Button(orow, text=tr("warp.own_save"), command=self.save_own)
        self.own_save.pack(side="left", padx=(6, 0))
        Tooltip(self.own_save, tr("warp.own_save_tip"))
        self.own_del = ttk.Button(orow, text=tr("warp.own_delete"), command=self.delete_own)
        self.own_del.pack(side="left", padx=(4, 0))
        Tooltip(self.own_del, tr("warp.own_delete_tip"))
        # Preset's Bend % (-100..100) and way (greyed for the round ones); each change lays the preset again as one undo
        # step.
        word = ttk.Label(form, text=tr("warp.amount"))
        word.grid(row=4, column=0, sticky="w", pady=2)
        Tooltip(word, tr("warp.amount_tip"))
        arow = ttk.Frame(form)
        arow.grid(row=4, column=1, sticky="w", padx=(6, 0), pady=2)
        self.amount_var = tk.StringVar()
        e = self.amount_entry = ttk.Entry(arow, textvariable=self.amount_var, width=6)
        e.pack(side="left")
        Tooltip(e, tr("warp.amount_tip"))
        Scrub(app, [(e, self.amount_var, self.on_amount)], (1, 10, 0.1), -pr.MOST_BEND, pr.MOST_BEND, label=word)
        ttk.Label(arow, text="%").pack(side="left", padx=(4, 0))
        e.bind("<Return>", lambda ev: self.on_amount())
        leave_box(app, e, self.amount_var, lambda left: self.on_amount(left and e))
        self.way_var = tk.StringVar(value=self.preset_way)
        self.way_buttons = []
        for k, way in enumerate(pr.WAYS):
            b = ttk.Radiobutton(arow, text=tr(f"warp.way_{way}"), value=way, variable=self.way_var,
                                command=self.on_way)
            b.pack(side="left", padx=(12 if not k else 6, 0))
            Tooltip(b, tr("warp.way_tip"))
            self.way_buttons.append(b)
        # Mirror (user 2026-11-09): a dragged point's twins move mirrored across the grid's middle; settings.ini only,
        # never the shapes.
        word = ttk.Label(form, text=tr("warp.mirror"))
        word.grid(row=9, column=0, sticky="w", pady=2)
        Tooltip(word, tr("warp.mirror_tip"))
        values = [tr(f"warp.mirror_{m}") for m in MIRRORS]
        b = ttk.Combobox(form, values=values, state="readonly", width=max(len(v) for v in values) + 1)
        b.grid(row=9, column=1, sticky="w", padx=(6, 0), pady=2)
        b.bind("<<ComboboxSelected>>", lambda e: self.on_mirror())
        Tooltip(b, tr("warp.mirror_tip"))
        self.boxes["mirror"] = b
        mode = settings.get("warp", "mirror", "off")
        self.mirror = mode if mode in MIRRORS else "off"
        b.current(MIRRORS.index(self.mirror))
        # Custom boxes: cells across and up, shown under Grid size.
        self.cells_row = ttk.Frame(form)
        self.cells = {}
        for k, name in enumerate(CELLS):
            word = ttk.Label(self.cells_row, text=tr(f"warp.{name}"))
            word.pack(side="left", padx=(0 if not k else 10, 4))
            Tooltip(word, tr("warp.cells_tip"))
            var = tk.StringVar()
            e = ttk.Entry(self.cells_row, textvariable=var, width=4)
            e.pack(side="left")
            Tooltip(e, tr("warp.cells_tip"))
            apply = lambda name=name: self.on_cells(name)  # noqa: E731
            Scrub(app, [(e, var, apply)], (1, 5, 1), 1, wp_.MOST_CELLS, label=word)
            e.bind("<Return>", lambda ev, name=name: self.on_cells(name))
            e.bind("<FocusOut>", lambda ev, name=name: self.on_cells(name), add="+")
            self.cells[name] = (e, var)
        self.cells_shown = False
        self.cells_said = {}  # What sync last put in each box; a box still showing it isn't being typed in.
        # Strength and shown are per shape (user 2026-11-09, kept in this window); several different = blank box / half
        # tick.
        word = ttk.Label(form, text=tr("warp.strength"))
        word.grid(row=10, column=0, sticky="w", pady=2)
        Tooltip(word, tr("warp.strength_tip"))
        srow = ttk.Frame(form)
        srow.grid(row=10, column=1, sticky="w", padx=(6, 0), pady=2)
        self.strength_var = tk.StringVar()
        e = self.strength_entry = ttk.Entry(srow, textvariable=self.strength_var, width=6)
        e.pack(side="left")
        Tooltip(e, tr("warp.strength_tip"))
        Scrub(app, [(e, self.strength_var, lambda: self.on_shown("strength"))], (1, 10, 0.1), 0, wp_.MOST_STRENGTH,
              label=word)
        ttk.Label(srow, text="%").pack(side="left", padx=(4, 0))
        e.bind("<Return>", lambda ev: self.on_shown("strength"))
        leave_box(app, e, self.strength_var, lambda left: self.on_shown("strength", left and e))
        self.shown = tk.BooleanVar(value=True)
        t = self.shown_tick = ttk.Checkbutton(srow, text=tr("warp.shown"), variable=self.shown,
                                              command=lambda: self.on_shown("on"))
        t.pack(side="left", padx=(12, 0))
        Tooltip(t, tr("warp.shown_tip"))
        # A picked Split button: the next click on a grid adds the line(s); one click lets go, as does a second click on
        # it or Esc.
        word = ttk.Label(form, text=tr("warp.split"))
        word.grid(row=11, column=0, sticky="w", pady=2)
        Tooltip(word, tr("warp.split_tip"))
        prow = ttk.Frame(form)
        prow.grid(row=11, column=1, sticky="w", padx=(6, 0), pady=2)
        self.split_mode = ""
        self.split_var = tk.StringVar(value="")
        self.split_buttons = {}
        for k, mode in enumerate(SPLITS):
            b = ttk.Radiobutton(prow, text=tr(f"warp.split_{mode}"), value=mode, variable=self.split_var,
                                style="Toolbutton", takefocus=False, command=lambda mode=mode: self.on_split(mode))
            b.pack(side="left", padx=(0 if not k else 4, 0))
            Tooltip(b, tr(f"warp.split_{mode}_tip"))
            self.split_buttons[mode] = b
        buttons = ttk.Frame(box)
        buttons.pack(anchor="w", fill="x", pady=(10, 0))
        b = self.reset_button = ttk.Button(buttons, text=tr("warp.reset"), command=self.on_reset)
        b.pack(side="left")
        Tooltip(b, tr("warp.reset_tip"))
        self.buttons = buttons
        right = ttk.Frame(buttons)
        right.pack(side="right")
        self.pin_row(right)
        self.hint = ttk.Label(box, text=tr("warp.hint"), foreground=look.HINT,
                              wraplength=int(280 * app.scale), justify="left")
        self.hint.pack(anchor="w", fill="x", pady=(10, 0))
        self.warn = ttk.Label(box, text="", foreground=look.WARN, wraplength=int(280 * app.scale), justify="left")
        self.edit_line = EditLine(box, app, "warp", self.hint, 200)  # Later colour steps hidden.
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda e: self.set_split("") if self.split_mode else self.close())
        help_page(self, self.app, "warp")  # F1 opens this window's help page.
        self.sync()
        remember_place(self, "warp")
        self.deiconify()

    def targets(self):
        return self.app.recolour_targets()

    def warps(self):
        """Warp per selected shape, full settings; None where there is none."""
        return [self.cleaned(t)[1] for t in self.targets()]

    def cleaned(self, t):
        """Returns (clean recolour, full Warp or None) of shape t, cached per recolour object: changes replace it, never
        edit it."""
        rc = t.get("recolour")
        memo = self._warps
        hit = memo.get(id(rc))
        if hit is None or hit[0] is not rc:
            c = clean_recolour(rc)
            got = (c or {}).get("warp")
            hit = memo[id(rc)] = (rc, c, wp_.full(got) if got else None)
            if len(memo) > 1000:
                memo.pop(next(iter(memo)))
        return hit[1:]

    def key_of(self, w):
        """fit_key(w), cached per Warp object."""
        hit = self._keys.get(id(w))
        if hit is None or hit[0] is not w:
            hit = self._keys[id(w)] = (w, fit_key(w))
            if len(self._keys) > 1000:
                self._keys.pop(next(iter(self._keys)))
        return hit[1]

    def hint_text(self):
        """Hint text: shape wording when the selected Warps (or the pick) are Shape, else colours wording."""
        kinds = set(self.kinds()) or {self.moves}
        return tr("warp.hint_shape" if kinds == {"shape"} else "warp.hint")

    def kind_of(self, sh):
        """What sh's Warp bends, 'colours' or 'shape': its own, else the window's pick; pictures are always
        'colours'."""
        from notes.shape_bend import can_bend
        if not can_bend(sh):
            return "colours"
        w = self.cleaned(sh)[1]
        return (w.get("moves") if w else self.moves) or "colours"

    def kinds(self):
        return [self.kind_of(t) for t in self.targets()]

    def kind_picks(self, sh=None):
        """Moves keys a new Warp takes: {} unless Moves is Shape; then moves=shape, plus bend_colours / chop=False for
        each tick off. {} for pictures."""
        from notes.shape_bend import can_bend
        if self.moves != "shape" or (sh is not None and not can_bend(sh)):
            return {}
        return {"moves": "shape", **({} if self.bend_colours_pick else {"bend_colours": False}),
                **({} if self.chop_pick else {"chop": False})}

    def on_moves(self):
        """Moves changed: selected Warps bend that way (one undo step); the pick goes to shapes with no Warp."""
        i = self.moves_box.current()
        if i < 0:
            return
        self.moves = ("colours", "shape")[i]
        put("moves", self.moves)

        from notes.shape_bend import can_bend

        def set_to(w, sh):
            if not can_bend(sh):  # A picture keeps its colour Warp.
                return w
            out = {k: v for k, v in w.items() if k not in wp_.KIND_KEYS}
            return dict(out, **self.kind_picks(sh)) if self.moves == "shape" else out  # Plus the window's two ticks.
        self._change(set_to, tr("warp.undo_moves"), keep_kind=False)

    def on_chop(self):
        v = bool(self.chop.get())
        self.chop_tick.state(["!alternate"])
        self.chop_pick = v
        put("chop", "1" if v else "0")

        def set_to(w, sh):
            if w.get("moves") != "shape":
                return w
            out = {k: x for k, x in w.items() if k != "chop"}
            return out if v else dict(out, chop=False)
        self._change(set_to, tr("warp.undo_chop"), keep_kind=False)

    def on_bend_colours(self):
        v = bool(self.bend_colours.get())
        self.bend_colours_tick.state(["!alternate"])
        self.bend_colours_pick = v
        put("bend_colours", "1" if v else "0")

        def set_to(w, sh):
            if w.get("moves") != "shape":
                return w
            out = {k: x for k, x in w.items() if k != "bend_colours"}
            return out if v else dict(out, bend_colours=False)
        self._change(set_to, tr("warp.undo_bend_colours"), keep_kind=False)

    def _change(self, set_to, name, keep_kind=True):
        """Applies set_to(warp, shape) -> new warp (None = none) to each selected Warp in one undo step; keep_kind keeps
        the old bend kind."""
        def change(old, sh):
            got = (old or {}).get("warp")
            if not got:
                return old
            new = set_to(got, sh)
            if keep_kind:
                new = wp_.kind_kept(new, got)
            out = dict(old)
            if new:
                out["warp"] = new
            else:
                out.pop("warp", None)
            return out
        self.app.change_recolour(change, name)
        self.sync()

    def _resize(self, cols=None, rows=None):
        """Sets selected warped shapes to cols x rows (None keeps that side), re-fitted from the bend before the first
        size change (a point dragged since starts from the bend now); drops the picked point."""
        self.app.roll.warp_drop_pick()

        def set_to(w, sh):
            c, r = wp_.size(w)
            p = self.preset_of(w)
            if p:  # A preset is laid again on the new grid, not re-fitted.
                flat = {k: v for k, v in w.items() if k not in ("xs", "ys")}
                return pr.make(dict(flat, cols=cols or c, rows=rows or r), *p)
            # Looked up by the Warp, not the shape: undo / redo makes new shape objects.
            base = self._fit.get(fit_key(w))
            src = base if base is not None else w
            # The other side as it is now, so sizes set one after another keep both.
            got = wp_.refit(src, cols or c, rows or r)
            if len(self._fit) > 200:
                self._fit.pop(next(iter(self._fit)))
            self._fit[fit_key(got)] = wp_.clean_warp(src)
            return got
        self._change(set_to, tr("warp.undo_grid"))

    def on_grid(self):
        i = self.boxes["grid"].current()
        if i < 0:
            return
        if i == len(wp_.GRIDS):  # Custom...: boxes show; nothing changes until a number is set.
            self.custom = True
            put("custom", "1")
            self.sync()
            self.cells["cols"][0].focus_set()
            return
        c, r = wp_.GRIDS[i]
        self.cols, self.rows, self.custom = c, r, False
        put("cols", c)
        put("rows", r)
        put("custom", "0")
        self._resize(c, r)

    def on_cells(self, name):
        e, var = self.cells[name]
        text = var.get().strip()
        if not text:  # Blank = shapes differ: left as they are.
            return
        try:
            v = calc(text)
            ok = wp_.cells_ok(v)
        except (ValueError, ZeroDivisionError):
            ok = False
        if not ok:  # Bad input: back to the last good value.
            good(e)
            sizes = {(w or {"cols": self.cols, "rows": self.rows})[name] for w in self.warps()} or {getattr(self, name)}
            var.set(fmt(sizes.pop()) if len(sizes) == 1 else "")
            self.cells_said[name] = var.get()
            return
        good(e)
        v = int(v)
        var.set(fmt(v))
        self.cells_said[name] = var.get()
        setattr(self, name, v)
        put(name, v)
        self._resize(**{name: v})

    def on_bend(self):
        i = self.boxes["bend"].current()
        if i < 0:
            return
        smooth = BENDS[i]
        self.smooth = smooth
        put("smooth", "1" if smooth else "0")
        self._change(lambda w, sh: dict(w, smooth=smooth), tr("warp.undo_bend"))

    # ---- presets (PLAN.md "Warp several points + presets" B, user 2026-11-10: a starting point, the editors' set)

    def preset_of(self, w):
        """[name, bend, way] of the preset the Warp still is, or None if edited or absent."""
        if not w:
            return None
        key = self.key_of(w)
        if key not in self._seen:
            if len(self._seen) > 200:
                self._seen.pop(next(iter(self._seen)))
            self._seen[key] = pr.matches(wp_.clean_warp(w))
        return self._seen[key]

    def _lay(self, name, bend, way, undo):
        """Lays the preset on each selected shape's grid, replacing hand edits; one undo step. bend / way None = each
        shape keeps its own."""
        self.preset = name
        put("preset", name)
        if bend:  # 0 % is not remembered: picking it then did nothing.
            self.preset_bend = bend
            put("preset_bend", fmt(bend))
        if way is not None:
            self.preset_way = way
            put("preset_way", way)
        self.app.roll.warp_drop_pick()

        def change(old, sh):
            got = (old or {}).get("warp")
            base = wp_.full(got) if got else dict(wp_.empty(self.cols, self.rows), smooth=self.smooth,
                                                     edge=self.edge, edges=self.edges, folds=self.folds,
                                                     **self.kind_picks(sh))  # A first Warp takes Moves like a drag.
            own = self.preset_of(got) or [name, self.preset_bend, self.preset_way]
            new = pr.make(base, name, own[1] if bend is None else bend, own[2] if way is None else way)
            new = wp_.kind_kept(new, base)
            out = dict(old) if old else {"mode": KEEP, "seed": new_seed()}
            if new:
                new.pop("on", None)  # A laid preset shows its bend again, like a drag.
                out["warp"] = new
            else:
                out.pop("warp", None)
            return out
        self.app.change_recolour(change, undo)
        self.sync()

    # ---- own bends (QoL K, user 2026-11-23; window/warp_own.py)

    def reload_own(self):
        """Re-reads the own bends from file and clears the shape matches made so far."""
        self.own = wo.load_presets()
        self._own_seen = {}

    def own_names(self):
        """Own bends as the list shows them: newest first."""
        return list(reversed(self.own))

    def fill_presets(self):
        """Fills the Preset list: own bends, a line, the ready-made presets."""
        self.reload_own()
        set_names(self.boxes["preset"], [p["name"] for p in self.own_names()],
                  [tr(f"warp.preset_{k}") for k in pr.PRESETS])

    def own_of(self, t):
        """The own bend t's Warp matches (newest match), or None."""
        rc, w = self.cleaned(t)
        if not w or not self.own:
            return None
        frame = tuple((rc or {}).get("frame") or ())
        key = (self.key_of(w), frame)  # forgotten on every reload_own
        if key not in self._own_seen:
            if len(self._own_seen) > 200:
                self._own_seen.pop(next(iter(self._own_seen)))
            seen = wo.to_seen(wo.bend_of(w), frame or None)
            self._own_seen[key] = next((p for p in self.own_names() if wo.same(seen, p["bend"])), None)
        return self._own_seen[key]

    def shown_own(self):
        """The one own bend all selected shapes are, else None."""
        got = [self.own_of(t) for t in self.targets()]
        return got[0] if got and got[0] and all(p is got[0] for p in got) else None

    def lay_own(self, p):
        """Lays own bend p on every selected shape in one undo step; each keeps its own settings."""
        self.app.roll.warp_drop_pick()

        def change(old, sh):
            got = (old or {}).get("warp")
            base = dict(wp_.empty(self.cols, self.rows), smooth=self.smooth, edge=self.edge, edges=self.edges,
                        folds=self.folds, **self.kind_picks(sh))
            new = wp_.kind_kept(wo.laid(wp_.full(got) if got else None, p["bend"], (old or {}).get("frame"), base),
                                base)
            out = dict(old) if old else {"mode": KEEP, "seed": new_seed()}
            if new:
                out["warp"] = new
            else:
                out.pop("warp", None)
            return out
        self.app.change_recolour(change, tr("warp.undo_own"))
        self.sync()

    def save_own(self):
        """Saves the selected shapes' bend as an own bend under a name asked for."""
        tgts = self.targets()
        if not tgts:
            return
        seen = []
        for t in tgts:
            rc, w = self.cleaned(t)
            seen.append(wo.to_seen(wo.bend_of(w), (rc or {}).get("frame")) if w else None)
        if not seen[0] or not wo.clean_bend(seen[0]):
            return messagebox.showinfo(tr("warp.own_save_title"), tr("warp.own_nothing"), parent=self)
        if not all(wo.same(s, seen[0]) for s in seen):
            return messagebox.showinfo(tr("warp.own_save_title"), tr("warp.own_differ"), parent=self)
        shown = self.shown_own()
        name = shown["name"] if shown else ""
        while True:
            name = simpledialog.askstring(tr("warp.own_save_title"), tr("warp.own_save_prompt"), parent=self,
                                          initialvalue=name)
            if not self.winfo_exists() or not name or not name.strip():
                return
            name = clean_name(name)  # any character; cut to NAME_MAX letters
            if any(name.casefold() == tr(f"warp.preset_{k}").casefold() for k in pr.PRESETS):
                messagebox.showinfo(tr("warp.own_save_title"), tr("warp.own_built_in", name=name), parent=self)
                continue
            self.reload_own()
            if not any(wo.same_name(p, name) for p in self.own) or messagebox.askyesno(
                    tr("warp.own_save_title"), tr("warp.own_replace", name=name), parent=self):
                break
        if wo.change_presets(name, wo.clean_bend(seen[0]), self):
            self.fill_presets()
        self.sync()

    def delete_own(self):
        """Deletes the named own bend (asked; shapes keep their Warps); none named = a menu to pick from."""
        p = self.shown_own()
        if p:
            return self.delete_named(p)
        self.reload_own()
        if not self.own:
            return self.sync()
        m = tk.Menu(self, tearoff=0)
        for p in self.own_names():
            m.add_command(label=p["name"], command=lambda p=p: self.delete_named(p))
        b = self.own_del
        m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def delete_named(self, p):
        if not self.winfo_exists() or not messagebox.askyesno(tr("warp.own_delete_title"),
                                                              tr("warp.own_delete_ask", name=p["name"]), parent=self):
            return
        if wo.change_presets(p["name"], None, self):
            self.fill_presets()
        self.sync()

    def on_preset(self):
        b = self.boxes["preset"]
        unhighlight(b)
        k = name_index(b)
        if k < 0:
            return self.sync()
        own = self.own_names()
        if k < len(own):
            return self.lay_own(own[k])
        name = pr.PRESETS[k - len(own)]
        way = "across" if name in pr.NO_WAY else self.way_var.get() or self.preset_way
        # At 0 % a bend would lay flat: the last bend picked is used instead.
        self._lay(name, self.shown_bend() or self.preset_bend, way, tr("warp.undo_preset"))

    def shown_bend(self):
        """The Bend % box's number, else the last one picked."""
        try:
            v = calc(self.amount_var.get().strip().rstrip("%"))
            if -pr.MOST_BEND <= v <= pr.MOST_BEND:
                return round(v, 3)
        except (ValueError, ZeroDivisionError):
            pass
        return self.preset_bend

    def shown_preset(self):
        """The one preset all selected shapes still are, else None."""
        got = {tuple(p[:1]) if p else None for p in (self.preset_of(w) for w in self.warps())}
        return next(iter(got))[0] if len(got) == 1 and None not in got else None

    def on_amount(self, left=None):
        """Bend % typed or stepped: lays the shown preset again at that bend."""
        if self.app._loading or (left is not None and unchanged(left)):
            return
        e, var = self.amount_entry, self.amount_var
        if not var.get().strip():
            return
        try:
            v = calc(var.get().strip().rstrip("%"))
            ok = -pr.MOST_BEND <= v <= pr.MOST_BEND
        except (ValueError, ZeroDivisionError):
            ok = False
        if not ok:
            return bad(e)
        good(e)
        name = self.shown_preset()
        if name is None:
            return
        self._lay(name, round(v, 3), None, tr("warp.undo_preset_bend"))

    def on_way(self):
        name = self.shown_preset()
        if name is None or name in pr.NO_WAY:
            return
        self._lay(name, None, self.way_var.get(), tr("warp.undo_preset_way"))

    def on_edges(self):
        i = self.boxes["edges"].current()
        if i < 0:
            return
        edges = wp_.EDGES[i]
        self.edges = edges
        put("edges", edges)
        self._change(lambda w, sh: dict(w, edges=edges), tr("warp.undo_edges"))

    def on_folds(self):
        i = self.boxes["folds"].current()
        if i < 0:
            return
        folds = wp_.FOLDS[i]
        self.folds = folds
        put("folds", folds)
        self._change(lambda w, sh: dict(w, folds=folds), tr("warp.undo_folds"))

    def on_edge(self):
        i = self.boxes["edge"].current()
        if i < 0:
            return
        edge = STIR_EDGES[i]
        self.edge = edge
        put("edge", edge)
        self._change(lambda w, sh: dict(w, edge=edge), tr("warp.undo_edge"))

    def mirrored(self):
        """The Mirror pick (from MIRRORS)."""
        return self.mirror

    def on_mirror(self):
        i = self.boxes["mirror"].current()
        if i < 0:
            return
        self.mirror = MIRRORS[i]
        put("mirror", self.mirror)
        if not getattr(self.app.roll, "wp", None):
            self.app.roll.draw_warp_grid()

    def on_split(self, mode):
        """Split button clicked: picks it, or lets go when it is already picked."""
        self.set_split("" if self.split_mode == mode else mode)

    def set_split(self, mode):
        """"" = none: sets the hint and the piano roll cursor."""
        self.split_mode = mode
        self.split_var.set(mode)
        self.hint.config(text=tr("warp.split_hint") if mode else self.hint_text())
        roll = self.app.roll
        roll.configure(cursor="crosshair" if mode else "")
        if mode:
            roll.focus_set()  # Esc on the piano roll lets go.

    def on_shown(self, what, left=None):
        """what: "on" (show tick) or "strength"; only shapes with a Warp change."""
        if self.app._loading or (left is not None and unchanged(left)):
            return
        if what == "on":
            self.shown_tick.state(["!alternate"])
            set_to = {"on": self.shown.get()}
        else:
            e, var = self.strength_entry, self.strength_var
            if not var.get().strip() and getattr(e, "blank_from", None):
                return
            try:
                s = calc(var.get().strip().rstrip("%"))
                ok = 0 <= s <= wp_.MOST_STRENGTH
            except (ValueError, ZeroDivisionError):
                ok = False
            if not ok:
                return bad(e)
            good(e)
            set_to = {"strength": round(s, 3)}
        self._change(lambda w, sh: wp_.clean_warp(dict(w, **set_to)),
                     tr("warp.undo_show" if what == "on" else "warp.undo_strength"))

    def on_reset(self):
        """Puts every point back (Warp gone); keeps the shared grid / bend / edge settings."""
        ws = [w for w in self.warps() if w]
        if not ws:
            return
        for key in ("cols", "rows", "smooth", "edge", "edges", "folds"):
            vals = {w[key] for w in ws}
            if len(vals) == 1:
                v = vals.pop()
                setattr(self, key, v)
                put(key, ("1" if v else "0") if key == "smooth" else v)
        self._change(lambda w, sh: None, tr("warp.undo_reset"))

    def sync(self):
        app = self.app
        app.roll.warp_check_pick()  # a picked point goes when the selection changed
        tgts = self.targets()
        self.what.config(text=tr("warp.nothing") if not tgts else
                         tr("warp.shape", name=app.shape_label(tgts[0])) if len(tgts) == 1 else
                         tr("warp.n_shapes", n=len(tgts)))
        rcs = [self.cleaned(t)[0] for t in tgts]
        ws = self.warps()
        # Moves: each shape's own; Shape greys the colour-only rows.
        each = self.kinds()
        kinds = set(each) or {self.moves}
        shape = kinds == {"shape"}
        if len(kinds) > 1:
            self.moves_box.set("")
        else:
            self.moves_box.current(("colours", "shape").index(next(iter(kinds))))
        # "Cut notes where bent": drawn shapes on Shape. "Colours bend too": only where the outline bends (user
        # 2026-11-17).
        # Always-cut shapes (pasted notes, funnels, Glissandos) or a Stir tab on Shape already cut: ticked and greyed.
        from notes.shape_bend import always_cut, cut_before
        shaped = [(w, t) for w, k, t in zip(ws, each, tgts) if k == "shape"]
        drawn = [(w, t) for w, t in shaped if not always_cut(t) and not cut_before(self.cleaned(t)[0], t, "warp")]
        chops = {w.get("chop", True) if w else self.chop_pick for w, _ in drawn} | (
            {True} if len(drawn) < len(shaped) else set()) or {self.chop_pick}
        self.chop.set(chops == {True})
        self.chop_tick.state(["alternate" if len(chops) > 1 else "!alternate",
                              "!disabled" if drawn or not tgts and self.moves == "shape" else "disabled"])
        laid = [w for w, _ in drawn if not (w.get("chop", True) if w else self.chop_pick)]
        bends_ = {w.get("bend_colours", True) if w else self.bend_colours_pick for w in laid} or {
            self.bend_colours_pick}
        self.bend_colours.set(bends_ == {True})
        self.bend_colours_tick.state(["alternate" if len(bends_) > 1 else "!alternate",
                                      "!disabled" if laid or not tgts and self.moves == "shape" and not self.chop_pick
                                      else "disabled"])
        pictures = tgts and all("picture" in t or "picture_notes" in t for t in tgts)  # Pictures: Shape greyed (user
        # decided).
        self.moves_box.config(state="readonly" if tgts and not pictures else "disabled")
        for name in ("edges", "folds", "edge"):  # Colour-taking boxes do nothing for a bent shape.
            self.boxes[name].config(state="disabled" if shape else "readonly")
            greyed_why(self.boxes[name], tr("deform.why_edges"))
        greyed_why(self.moves_box, tr("deform.why_select") if not tgts else tr("deform.why_pictures"))
        greyed_why(self.chop_tick, tr("deform.why_chop"))
        greyed_why(self.bend_colours_tick, tr("deform.why_bend_colours"))
        if not self.split_mode:
            text = tr("warp.hint_shape" if shape else "warp.hint")
            if self.hint.cget("text") != text:
                self.hint.config(text=text)
        if shape:  # Shape: the outline bends in any mode; orange when it stays as it was.
            from notes.shape_bend import warp_shape
            from window.stir_window import outline_kept_soon
            lonely = single = False
            same = outline_kept_soon(app, self, tgts, lambda r, t: warp_shape(r, t.get("off")) is not None)
        else:
            lonely, single = app.recolour_trouble(tgts, [r or {"mode": KEEP} for r in rcs])
            same = False
        zero = ws and all(w and w["strength"] == 0 for w in ws)
        text = (tr("warp.needs") if lonely else tr("warp.one") if single else tr("warp.zero") if zero else
                tr("warp.shape_same") if same else "")
        if text != self.warn.cget("text"):
            self.warn.config(text=text)
            if text:
                self.warn.pack(anchor="w", fill="x", pady=(6, 0), after=self.hint)
            else:
                self.warn.pack_forget()
        # Each box: the shapes' own; a shape without a Warp uses the window's picks.
        mine = {"cols": self.cols, "rows": self.rows, "smooth": self.smooth, "edge": self.edge, "edges": self.edges,
                "folds": self.folds}
        every = [w or mine for w in ws] or [mine]
        for name, key, values in (("bend", "smooth", BENDS), ("edges", "edges", wp_.EDGES),
                                  ("folds", "folds", wp_.FOLDS), ("edge", "edge", STIR_EDGES)):
            got = {w[key] for w in every}
            b = self.boxes[name]
            v = got.pop() if len(got) == 1 else None
            if v in values:
                b.current(values.index(v))
            else:
                b.set("")
        self.sync_preset(ws)
        sizes = {(w["cols"], w["rows"]) for w in every}
        # Split grid lines are uneven: show Custom with its counts.
        odd = any(s not in wp_.GRIDS for s in sizes) or any(w.get("xs") or w.get("ys") for w in every)
        show = self.custom or odd
        b = self.boxes["grid"]
        if show:
            b.current(len(wp_.GRIDS))
        elif len(sizes) == 1:
            b.current(wp_.GRIDS.index(next(iter(sizes))))
        else:
            b.set("")
        try:
            typing = self.focus_get()
        except (KeyError, tk.TclError):  # a pop-up's widget Tk can't name
            typing = None
        for k, name in enumerate(CELLS):
            vals = {s[k] for s in sizes}
            e, var = self.cells[name]
            text = fmt(vals.pop()) if len(vals) == 1 else ""
            if typing is not e or var.get() == self.cells_said.get(name):  # never over what is being typed
                var.set(text)
                self.cells_said[name] = text
        # Strength and tick greyed while no selected shape has a Warp (first drag starts at 100 %).
        have = [w for w in ws if w]
        e = self.strength_entry
        app._loading = True
        try:
            ons = {w["on"] for w in have} or {True}
            self.shown.set(ons == {True})
            self.shown_tick.state(["alternate" if len(ons) > 1 else "!alternate"])
            if typing is not e or unchanged(e):  # never over what is being typed
                same_or_blank(e, self.strength_var, [fmt(w["strength"]) for w in have] or ["100"])
        finally:
            app._loading = False
        for w in (e, self.shown_tick):
            w.state(["!disabled"] if have else ["disabled"])
            greyed_why(w, tr("warp.why_none_yet"))
        if show != self.cells_shown:
            self.cells_shown = show
            if show:
                self.cells_row.grid(row=2, column=1, sticky="w", padx=(6, 0), pady=2)
            else:
                self.cells_row.grid_remove()
        if not getattr(app.roll, "wp", None):
            app.roll.draw_warp_grid()

    def sync_preset(self, ws):
        """Preset row: the shared preset, "None", "Custom" (edited by hand) or blank (mixed)."""
        ps = [self.preset_of(w) for w in ws]
        kinds = {p[0] if p else ("custom" if w else "none") for p, w in zip(ps, ws)}
        b = self.boxes["preset"]
        one = next(iter(kinds)) if len(kinds) == 1 else None
        own = self.shown_own() if one == "custom" else None  # The own bend's name, if one is laid and not edited since.
        if one in pr.PRESETS:
            b.set(tr(f"warp.preset_{one}"))
        elif own:
            b.set(own["name"])
        else:
            b.set(tr("warp.preset_none") if one == "none" else tr("warp.preset_custom") if one == "custom" else "")
        live = one in pr.PRESETS
        tgts = bool(ws)
        self.own_save.state(["!disabled"] if tgts and one not in (None, "none") else ["disabled"])
        greyed_why(self.own_save, tr("warp.why_own_save"))
        self.own_del.state(["!disabled"] if self.own else ["disabled"])
        greyed_why(self.own_del, tr("warp.why_no_own"))
        e = self.amount_entry
        try:
            typing = self.focus_get()
        except (KeyError, tk.TclError):
            typing = None
        self.app._loading = True
        try:
            if typing is not e or unchanged(e):  # never over what is being typed
                same_or_blank(e, self.amount_var, [fmt(p[1]) for p in ps if p] if live else [fmt(self.preset_bend)])
            ways = {p[2] for p in ps if p} if live else {self.preset_way}
            self.way_var.set(next(iter(ways)) if len(ways) == 1 else "")
        finally:
            self.app._loading = False
        e.state(["!disabled"] if live else ["disabled"])
        why = tr("warp.why_own_bend") if own else tr("warp.why_bend")  # Own bends have no Bend % or way (user's pick).
        greyed_why(e, why)
        for w in self.way_buttons:
            w.state(["!disabled"] if live and one not in pr.NO_WAY else ["disabled"])
            greyed_why(w, why if not live else tr("warp.why_way"))

    def close(self):
        roll = self.app.roll
        if (roll.drag or ("",))[0] in ("warp", "warp_none"):
            roll.warp_release(None)
        # Typed numbers count without Enter, like the Stir window: closing never loses them.
        for name in CELLS:
            if self.cells[name][1].get() != self.cells_said.get(name):
                self.on_cells(name)
        if not unchanged(self.strength_entry):
            self.on_shown("strength", self.strength_entry)
        if not unchanged(self.amount_entry):  # Bend % too, as with Strength.
            self.on_amount(self.amount_entry)
        if self.split_mode:
            self.set_split("")
        roll.warp_drop_pick()  # No picked point survives a close.
        setattr(self.app, self.ATTR, None)
        self.app.colour_edit_leave("warp")  # Later colour steps are worked out anew.
        self.app.colour_window_closed()  # Quick drags' kept work is let go (memory; user 2026-11-10).
        self.destroy()
        roll.focus_set()
        roll.draw_warp_grid()


def warp_editor(cls):
    """Class for the default Warp editor (no shape; OK saves, Esc / X change nothing)."""
    class Editor(cls):
        ATTR = cls.ATTR + "_defaults"
        editing_default = True

        def __init__(self, app, done=None):
            self.done = done
            super().__init__(app)
            self.title(tr("defaults.edit_title", name=cls.default_title()))
            ok = ttk.Button(self.buttons, text=tr("range_window.ok"), command=self.ok)
            ok.pack(side="right")
            self.protocol("WM_DELETE_WINDOW", self.cancel)
            self.bind("<Escape>", lambda e: self.cancel())
            self.tidy_editor()

        def targets(self):
            return []

        def pin_row(self, row):
            """No pin row in a default: OK saves."""

        def _change(self, set_to, name, keep_kind=True):
            self.sync()  # No shape: only the picks change.

        def _lay(self, name, bend, way, undo):
            self.preset = name
            if bend:
                self.preset_bend = bend
            if way is not None:
                self.preset_way = way
            self.sync()

        def sync(self):
            super().sync()
            self.what.config(text="")
            self.moves_box.config(state="readonly")  # Greyed, as with nothing selected.
            for b in list(self.split_buttons.values()) + [self.reset_button]:
                b.state(["disabled"])
                greyed_why(b, tr("deform.why_default_shape"))
            self.boxes["mirror"].state(["disabled"])  # A drawing aid, never in a default.
            greyed_why(self.boxes["mirror"], tr("deform.why_default_brush"))
            for b in (self.own_save, self.own_del):  # Own bends are shape bends, never a default.
                b.state(["disabled"])
                greyed_why(b, tr("deform.why_default_shape"))

        def own_names(self):
            return []  # A default lays ready-made presets only.

        def sync_preset(self, ws):
            """The preset a shape without a Warp gets; its Bend % and way can change."""
            self.boxes["preset"].current(pr.PRESETS.index(self.preset))
            try:
                typing = self.focus_get() is self.amount_entry
            except (KeyError, tk.TclError):
                typing = False
            if not typing:  # never over what is being typed
                self.amount_var.set(fmt(self.preset_bend))
            self.way_var.set(self.preset_way)
            self.amount_entry.state(["!disabled"])
            for w in self.way_buttons:
                w.state(["disabled"] if self.preset in pr.NO_WAY else ["!disabled"])
                greyed_why(w, tr("warp.why_way"))

        def on_amount(self, left=None):
            try:
                v = calc(self.amount_var.get().strip().rstrip("%"))
            except (ValueError, ZeroDivisionError):
                return bad(self.amount_entry)
            if not 0 < abs(v) <= pr.MOST_BEND:
                return bad(self.amount_entry)
            good(self.amount_entry)
            self.preset_bend = round(v, 3)

        def on_way(self):
            self.preset_way = self.way_var.get()

        def ok(self):
            self.on_amount()
            self.save_default()
            self.cancel()

        def cancel(self):
            self.closed = True
            setattr(self.app, self.ATTR, None)
            self.destroy()
    Editor.__name__ = cls.__name__ + "Default"
    return Editor


def open_warp(app):
    if open_or_lift(app, "warp_window", lambda: WarpWindow(app)):
        app.tips.show("warp", wait=True)  # First time: shows the tip (Help → Warp).
