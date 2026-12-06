"""Recolour's Stir… window (side panel Stir… beside New shuffle, panel_recolour.py; notes/recolour.py stirred; a
user's request 2026-11-02, the user picked its own window): Turn, Twist and the Centre point bend the colours the
selected shapes have now, no colour made or thrown away. Works on top of any Recolour mode, also Off (then the shape's
Recolour is mode KEEP: the dropdown still shows Off). Stays open and follows the selection like Shares…; each knob
turn / wheel run / typed number is one undo step; Reset = no stir (one step). The Centre point is also a dot on the
piano roll while this window is open (roll_centre.py)."""

import math
import tkinter as tk
from tkinter import font as tkfont, messagebox, simpledialog, ttk

import numpy as np

from files.lang import tr
from files.mathexpr import calc, fmt
from notes.recolour import (DRAWN, KEEP, LEAST_REACH, LEAST_RIPPLE_LEN, LEAST_STRETCH, MAKE_SHAPE_POINTS, MOST_BULGE,
                            MOST_RIPPLE, MOST_RIPPLE_LEN, MOST_SKEW, MOST_SLICES, MOST_STIRS, MOST_WRING, RIPPLE_KINDS,
                            ROUND_EDGES, STIR_MOVES, FIT_WAYS, SHAPE_EDGES, bends, flip_of_matters, MOST_REACH_INSIDE,
                            MOST_SMOOTH, MOST_STRETCH, MOST_TIGHT, MOST_TURN, NEW_SMOOTH, FLIP_BY, FLIP_IN, FLIP_OF,
                            MIRROR, SIZE_OF, SPOT_LEAST, SPOT_MOST, STIR_AREAS, STIR_EDGES, STIR_SETS, area_from_box,
                            centre_at, clean_area_shape, clean_recolour, full_stir, most_reach, new_seed, one_stir,
                            size_scale, stir_removed, stirs_of, without_recolour)
from notes.shape_bend import colour_part, shape_tabs
from roll.roll_live import STROKE_TOOLS
from window.drawer_library import clean_name
from window.widgets import help_page  # (THE CONTROL SCHEME)
from window import look
from window import stir_presets as sp
from window.default_pin import DefaultPin
from window.drawer import shape_path
from window.drawer_library import library_choices
from window.edit_line import EditLine
from window.shares_window import AngleKnob, HeldKnobs
from window.tool_window import Knob, ThinBar
from window.widgets import (Scrub, ShortLabel, Tooltip, bad, centre_over, good, grid_shown, name_index, name_list,
                            open_or_lift, remember_place, set_names, show_mixed, unhighlight)
from window.widgets_tips import greyed_why

TWIST_KNOB = 5.0  # turns at the Twist knob's ends (the box goes up to MOST_TIGHT)
BULGE_KNOB = 200.0  # % at the Bulge knob's ends (the box goes up to MOST_BULGE, user 11-07)
AREA_KEPT = ("hard", "reverse", "area_turn", "area_twist", "area_squeeze", "area_bulge", "area_polar", "area_ripple",
             "area_kaleido", "area_wring", "round_edge", "flip_in", "mirror", "size_of")  # (brought back with an area)
OUTLINE_KEPT_MOST = 200_000  # notes: larger shapes aren't checked for "this bend doesn't change the outline"
BEND_BOXES = ("polar", "ripple", "ripple_len", "kaleido", "kaleido_turn", "wring", "wring_angle")


def stirred_rc(old, stir, held=0):
    """A shape's Recolour (clean, or None = Off) with its Stir = stir (one stir, a list of them: stacked, or None =
    none; held = tabs kept in the order when they all are at their defaults)."""
    rc = {k: v for k, v in (old or {}).items() if k not in ("stir", "stir_held")}
    if stir:
        rc["stir"] = stir
    if held:
        rc["stir_held"] = held  # (clean_recolour drops it when a stir is left)
    if not old:
        rc.update(mode=KEEP, seed=new_seed())
    return clean_recolour(rc)


def stir_at(rc, i):
    """Stir number i (0 = the first) of a Recolour, every setting filled in (none there yet: the defaults)."""
    stack = stirs_of(rc)
    return stack[i] if i < len(stack) else full_stir(None)


def library_area(app, name):
    """A library drawing as a Stir area's own copy (recolour stir["shape"]): its filled loops (as Fill sees them) in
    its 0..1 box, its proportions as drawn; None when it has no inside (only open lines) or can't be read."""
    from notes.custom import fill_plan
    tpl = app.custom_template(name)
    if not tpl:
        return None
    strokes, drawn = tpl[0], tpl[1] or 1.0
    try:
        polys = fill_plan(app.new_custom(strokes, 0, 0, 1, 1, drawn=drawn))["polys"]
    except (ValueError, MemoryError):
        return None
    loops = [np.asarray(p, np.float64).reshape(-1, 2) for p in polys]
    loops = [p for p in loops if len(p) >= 3]
    total = sum(len(p) for p in loops)
    if total > MAKE_SHAPE_POINTS:  # (a very busy drawing: every k-th point, enough for an area's fade)
        k = -(-total // MAKE_SHAPE_POINTS)
        loops = [p[::k] for p in loops if len(p[::k]) >= 3]
    return clean_area_shape({"name": name, "loops": [p.tolist() for p in loops], "aspect": float(drawn)})


def with_stir(old, i, change):
    """old's Recolour with stir number i = change(that stir, filled in) (the stack padded with plain stirs up to it;
    change None = that stir taken out of the stack). Tabs all back at their defaults (knobs to 0, Reset, typed 0)
    keep their places in the colour steps' order ("stir_held", user 2026-11-10: a stir at 0 went to the end and the
    user couldn't tell which effect was hidden); only × takes a tab's place away."""
    stack = stirs_of(old)
    had = len(stack)
    stack += [full_stir(None)] * (i + 1 - len(stack))
    if change is None:
        if i >= had:
            return old
        del stack[i]
        if old:  # (its own place in the colour steps' order goes too: the later tabs keep theirs)
            old = dict(old, order=stir_removed(old, i))
    else:
        was = stack[i]
        if was == full_stir(None):  # (a stir made now: Smooth corners on from the start; old files keep their 0)
            was = dict(was, smooth=NEW_SMOOTH, bend_smooth=NEW_SMOOTH)
        stack[i] = change(dict(was))
        if stack[i] == was:  # (nothing changed: old as it is, no plain stir padded in, hunt 11-04 8)
            return old
    return stirred_rc(old, stack or None, held=len(stack) if had else 0)


def reset_stir(old, i):
    """old's Recolour with stir number i back to its start (its place in the order kept, with_stir)."""
    return with_stir(old, i, lambda st: full_stir(None))


LEFT_OUT = ("centre", "spot", "shape", "seen", "size_mix")  # (never in a default: placed on the piano roll / measured)


def stir_mine(v):
    """A stir as a "use as default" holds it: only settings not at the program's own, nothing placed on the piano roll
    (a drawn area = no area kind: its loops are left out); None = nothing of its own."""
    s = one_stir(v) if isinstance(v, dict) else None
    if not s:
        return None
    s = {k: x for k, x in s.items() if k not in LEFT_OUT}
    if s.get("area") == DRAWN:
        s.pop("area")
    return s or None


class StirWindow(DefaultPin, HeldKnobs, tk.Toplevel):
    notes_pass = True  # (its clicks / keys don't wait for notes made in the background: notes_wait.pass_window)
    KEY = "stir"  # (its section in shape-defaults.ini)
    ATTR = "stir_window"

    # ---- the user's own default ("use as default" pin, window/default_pin.py; user 2026-11-23): the TAB SHOWN; a
    # shape's first tab (put on when the window opens on shapes without a Stir) and every new tab ("+") start from it.
    # Reset = no stir, as before.

    @classmethod
    def clean_saved(cls, v):
        return stir_mine(v)

    @classmethod
    def default_title(cls):
        return tr("stir.title")

    @classmethod
    def editor_class(cls):
        return stir_editor(cls)

    def can_save_default(self):
        return bool(self.targets())

    def default_now(self):
        self.take_typing()
        shown = self.stirs()
        return (stir_mine(shown[0]) or {}) if shown else None  # ({} = the program's own: forgotten)

    @classmethod
    def program_default(cls):
        return {}

    @classmethod
    def describe_default(cls, v, ppq):
        st = full_stir(v)
        words = []
        if st["turn"]:
            words.append(f"{tr('stir.turn')} {fmt(round(st['turn'], 1))}°")
        if st["twist"]:
            words.append(f"{tr('stir.twist')} {fmt(round(st['twist'], 2))}")
        if st["moves"] == "shape":
            words.append(tr("stir.moves_shape"))
        return ", ".join(words) or tr("defaults.own_settings")

    def change_rc(self, change, name, push=True, own_order=False):
        """The selected shapes' Recolour changed (one undo step, App.change_recolour)."""
        return self.app.change_recolour(change, name, push, own_order)

    def put_mine(self, i):
        """Tab i of every selected shape without one = the user's default (one undo step); False: none saved."""
        mine = self.saved_default()
        if not mine or self.drawing:
            return False
        self.change_rc(lambda old, sh: with_stir(old, i, lambda st: dict(st, **mine))
                       if i >= len(stirs_of(old)) else old, tr("stir.undo"))
        return True

    def __init__(self, app):
        super().__init__(app)
        self.withdraw()
        self.app = app
        setattr(app, self.ATTR, self)
        self.title(tr("stir.title"))
        self.transient(app)
        self.resizable(False, False)
        self.hold = None
        self.wheel = None
        self.twist_real, self.twist_at, self.zeroing = 0.0, 0.0, False  # (sync: the Twist shown, its knob's place)
        self.bulge_real, self.bulge_at = 0.0, 0.0  # (the same for Bulge)
        self.boxes = {}  # name -> {var, entry, shown, lo, hi}
        box = ttk.Frame(self, padding=12)
        box.pack(fill="both", expand=True)
        # (cut with "…" + the whole name in a tip: a long name never makes the window wider, hunt 11-05 7)
        self.what = ShortLabel(box, text="", foreground=look.HINT)
        self.what.pack(anchor="w", fill="x")
        self._build_presets(box)
        self._build_tabs(box)
        self._build_draw_bar(box)
        # (PLAN A, user 2026-11-05: ONE grid, so labels, boxes and buttons line up with the rows above and below;
        # Area and Flip and reverse fold away, a grey line then says what they're set to. The columns keep the width
        # they need with everything shown (fix_columns), so opening or folding a part never moves anything sideways.
        # Columns: 0 = a part's arrow, 1 = the row's name (ticks start here too), 2 / 3 / 4 = its controls.)
        form = self.form = ttk.Frame(box)
        form.pack(anchor="w", fill="x", pady=(8, 0))
        self.grid_row, self.parts, self.gap = 0, {}, int(8 * app.scale)
        self.picks = {}  # key -> {row, box, tip, choices}
        self._build_moves(form)
        self._build_knobs(form)
        self._build_centre(form)
        self._build_bends(form)
        self._build_area(form)
        self._build_flips(form)
        self._build_bottom(box)
        self.bind("<Escape>", lambda e: self.close())
        help_page(self, self.app, "stir")  # (THE CONTROL SCHEME: F1 = this window's page)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.fix_columns()
        if not self.editing_default and not any(stirs_of(clean_recolour(t.get("recolour"))) for t in self.targets()):
            self.put_mine(0)  # (a default saved: on at once, user 2026-11-23, like the note tool pages)
        self.sync()
        centre_over(self, app)
        remember_place(self, "stir")
        app.centre_first = "stir"  # (its dots win over Clumps' on one spot: roll_centre.centre_boxes)
        self.bind("<FocusIn>", lambda e: setattr(app, "centre_first", "stir"), add="+")
        self.deiconify()

    def _build_presets(self, box):
        """The presets row above the tabs (user 2026-11-16): the list, Save…, Delete, "Save all tabs"."""
        row = ttk.Frame(box)
        row.pack(anchor="w", fill="x", pady=(6, 0))
        ttk.Label(row, text=tr("stir.preset")).pack(side="left")
        self.preset_box = name_list(ttk.Combobox(row, state="readonly", width=22,
                                                 postcommand=self.fill_presets))
        self.preset_box.pack(side="left", padx=(6, 0))
        self.preset_box.bind("<<ComboboxSelected>>", lambda e: self.on_preset())
        self.preset_tip = Tooltip(self.preset_box, tr("stir.preset_tip"))
        self.preset_box.bind("<Configure>", lambda e: self.show_preset_name(), add="+")
        self.preset_save = ttk.Button(row, text=tr("stir.preset_save"), command=self.save_preset)
        self.preset_save.pack(side="left", padx=(6, 0))
        Tooltip(self.preset_save, tr("stir.preset_save_tip"))
        self.preset_del = ttk.Button(row, text=tr("stir.preset_delete"), command=self.delete_preset)
        self.preset_del.pack(side="left", padx=(4, 0))
        Tooltip(self.preset_del, tr("stir.preset_delete_tip"))
        # (default off, user; remembered while Spiderweb runs)
        self.all_tabs = tk.BooleanVar(value=getattr(self.app, "stir_preset_all", False))
        tick = ttk.Checkbutton(row, text=tr("stir.preset_all"), variable=self.all_tabs,
                               command=lambda: setattr(self.app, "stir_preset_all", self.all_tabs.get()))
        tick.pack(side="left", padx=(8, 0))
        Tooltip(tick, tr("stir.preset_all_tip"))
        self.preset_tick = tick
        self.presets = sp.load_presets()
        self.preset_shown = None  # (the preset the box names: the shown tab(s) are it)

    def fill_presets(self):
        """The list as the file has it now, newest first."""
        self.presets = sp.load_presets()
        set_names(self.preset_box, [], [sp.preset_label(p) for p in reversed(self.presets)])

    def found_preset(self, tgts):
        """The newest preset the shown tab (and the ones after it, for a preset of several) of EVERY selected shape
        is, or None."""
        if not tgts or self.fresh or not self.presets:
            return None
        seen = [sp.seen_tabs(clean_recolour(t.get("recolour"))) for t in tgts]  # (as they look: flips undone)
        for p in reversed(self.presets):
            want = [full_stir(s) for s in p["stirs"]]
            if all(sp.preset_tabs(s, self.tab, len(want)) == want for s in seen):
                return p
        return None

    def sync_presets(self, tgts):
        on = bool(tgts) and not self.drawing
        self.preset_shown = self.found_preset(tgts) if on else None
        self.show_preset_name()
        self.preset_box.config(state="readonly" if on and self.presets else "disabled")
        self.preset_save.state(["!disabled" if on else "disabled"])
        self.preset_tick.state(["!disabled" if on else "disabled"])
        self.preset_del.state(["!disabled" if self.presets and not self.drawing else "disabled"])
        off = tr("stir.why_drawing") if self.drawing else tr("deform.why_select")  # (QoL H)
        greyed_why(self.preset_box, off if not on else tr("stir.why_no_presets"))
        greyed_why(self.preset_save, off)
        greyed_why(self.preset_tick, off)
        greyed_why(self.preset_del, off if self.drawing else tr("stir.why_no_presets"))

    def show_preset_name(self):
        """The box's text: the preset named (a long name cut with "…", "(n tabs)" kept, the whole name in the tip)."""
        p, box = self.preset_shown, self.preset_box
        if not p:
            text = tr("stir.preset_none") if self.presets else tr("stir.preset_empty")
            full = None
        else:
            font = tkfont.Font(font=box.cget("font") or "TkTextFont")
            room = (box.winfo_width() if box.winfo_width() > 1 else box.winfo_reqwidth()) - box.winfo_height() - 8
            full = sp.preset_label(p)
            text = sp.fitted_label(p, lambda t: font.measure(t) <= room)
        if box.get() != text:
            box.set(text)
        self.preset_tip.set_text(tr("stir.preset_tip") if not full or text == full else
                                 full + "\n\n" + tr("stir.preset_tip"))

    def on_preset(self):
        """A preset picked: its stirs in place of the shown tab on every selected shape (one undo step)."""
        unhighlight(self.preset_box)
        k = name_index(self.preset_box)
        names = list(reversed(self.presets))
        if self.drawing or not 0 <= k < len(names):
            return self.sync()
        p = names[k]
        tgts = self.targets()
        i, n = self.tab, len(p["stirs"])
        # (the list named a preset here: all its tabs swapped for the new one, hunt 11-17: tabs piled up)
        named = self.found_preset(tgts)  # (looked up now: the shapes may have changed since the box was shown)
        count = len(named["stirs"]) if named else 1
        if any(sp.tab_count_after(clean_recolour(t.get("recolour")), i, n, count) > MOST_STIRS for t in tgts):
            messagebox.showinfo(tr("stir.preset"), tr("stir.preset_too_many", name=p["name"], n=n, most=MOST_STIRS),
                                parent=self)
            return self.sync()
        self.wheel = None
        for b in self.boxes.values():  # (half-typed numbers thrown away, like Reset)
            if b["var"].get() != b["shown"]:
                b["var"].set(b["shown"])
                good(b["entry"])
        # (the tabs after it move along; the shown tab's remembered area forgotten: the preset brings its own)
        self.area_mem = {t + (n - count if t >= i + count else 0): m for t, m in self.area_mem.items()
                         if not i <= t < i + count}
        self.change_rc(lambda old, sh: sp.with_preset(old, i, p["stirs"], stirred_rc, count),
                                 tr("stir.undo_preset", name=p["name"]), own_order=True)
        self.fresh = False
        self.sync()

    def save_preset(self):
        """The shown tab's stir (every tab with "Save all tabs") kept as a preset under a name (asked)."""
        tgts = self.targets()
        if not tgts or self.drawing:
            return
        self.take_typing()
        # (kept as they LOOK: a flipped / turned shape's stir numbers count where it was before, hunt 11-17)
        seen = [sp.seen_tabs(clean_recolour(t.get("recolour"))) for t in tgts]
        if self.all_tabs.get():
            stacks = [s or [full_stir(None)] for s in seen]
        else:
            stacks = [sp.preset_tabs(s, self.tab, 1) for s in seen]
        if any(s != stacks[0] for s in stacks):
            messagebox.showinfo(tr("stir.preset_save_title"), tr("stir.preset_differ"), parent=self)
            return
        stirs = [one_stir(s) or {} for s in stacks[0]]
        if not sp.clean_stirs(stirs):  # (a tab at its defaults: an empty preset would match every unstirred shape)
            messagebox.showinfo(tr("stir.preset_save_title"), tr("stir.preset_nothing"), parent=self)
            return
        name = self.preset_shown["name"] if self.preset_shown else ""
        while True:
            name = simpledialog.askstring(tr("stir.preset_save_title"), tr("stir.preset_save_prompt"), parent=self,
                                          initialvalue=name)
            if not self.winfo_exists():  # (the window closed while the name was asked: nothing saved)
                return
            if not name or not name.strip():
                return
            name = clean_name(name)  # (any character; cut to NAME_MAX letters: hunt 11-24)
            self.presets = sp.load_presets()
            if not any(sp.same_name(p, name) for p in self.presets) or messagebox.askyesno(
                    tr("stir.preset_save_title"), tr("stir.preset_replace", name=name), parent=self):
                break
        if sp.change_presets(name, stirs, self):
            self.presets = sp.load_presets()
        self.sync()

    def delete_preset(self):
        """The preset the box names deleted from the list; when it names none, a menu of them to pick from (hunt
        11-17: a preset had to be put on a shape to delete it)."""
        if self.preset_shown:
            return self.delete_named(self.preset_shown)
        self.presets = sp.load_presets()
        if not self.presets:
            return self.sync()
        m = tk.Menu(self, tearoff=0)
        for p in reversed(self.presets):
            m.add_command(label=sp.preset_label(p), command=lambda p=p: self.delete_named(p))
        b = self.preset_del
        m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def delete_named(self, p):
        """Preset p deleted from the list (asked first; the stirs on the shapes stay)."""
        if not self.winfo_exists() or not messagebox.askyesno(tr("stir.preset_delete_title"), tr("stir.preset_delete_ask",
                                                                              name=p["name"]), parent=self):
            return
        if sp.change_presets(p["name"], None, self):
            self.presets = sp.load_presets()
        self.sync()

    def _build_tabs(self, box):
        """The Stir n tabs row with its "+" (and a × per tab, sync)."""
        app = self.app
        # STACKED STIRS (BMC tester 11-03): a tab per stir, in order; "+" shows a new one (saved once a setting
        # changes, like the note tool pages), × takes the shown one away. The tabs scroll sideways under a thin bar
        # once they don't fit, like Claw / Strum's (the window never grows with them, hunt 11-05 7)
        self.tab, self.fresh, self.tab_count = 0, False, 0
        self.tab_var = tk.IntVar(value=0)
        self.tab_row = ttk.Frame(box)
        self.tab_row.pack(anchor="w", fill="x", pady=(6, 0))
        self.tab_view = tk.Canvas(self.tab_row, width=1, height=1, highlightthickness=0, borderwidth=0,
                                  background=ttk.Style().lookup("TFrame", "background") or "#f0f0f0")
        self.tab_view.pack(fill="x")
        self.tab_bar = ThinBar(self.tab_row, self.tab_view.xview, app.scale)
        self.tab_view.config(xscrollcommand=self.tab_bar.set)
        self.tab_buttons = ttk.Frame(self.tab_view)
        self.tab_view.create_window(0, 0, window=self.tab_buttons, anchor="nw")
        for w in (self.tab_buttons, self.tab_view):
            w.bind("<Configure>", lambda e: self.fit_tabs())
            self.tab_wheel(w)
        self.tab_add = ttk.Button(self.tab_buttons, text="+", width=3, command=self.on_add)
        self.tab_add.pack(side="left", padx=(4, 0))
        self.tab_wheel(self.tab_add)
        Tooltip(self.tab_add, tr("stir.add_tip", most=MOST_STIRS))
        # (each tab has its own × right after it, like Claw / Strum's pages, user 11-05; was one × at the right end)
        self.tab_drops, self.drop_live = [], False

    def _build_draw_bar(self, box):
        """The bar shown while an area is being drawn on the piano roll."""
        app = self.app
        # (Area "Draw one…", PLAN C3: shown while an area is being drawn on the piano roll)
        self.drawing = None
        self.draw_bar = ttk.Frame(box)
        self.draw_text = ttk.Label(self.draw_bar, text=tr("stir.draw_hint"), foreground=look.HINT,
                                   wraplength=int(300 * app.scale), justify="left")
        self.draw_text.pack(anchor="w", fill="x")
        self.draw_save = tk.BooleanVar(value=False)
        w = ttk.Checkbutton(self.draw_bar, text=tr("stir.draw_save"), variable=self.draw_save)
        w.pack(anchor="w", pady=(4, 0))
        Tooltip(w, tr("stir.draw_save_tip"))
        row = ttk.Frame(self.draw_bar)
        row.pack(fill="x", pady=(4, 0))
        self.draw_use = ttk.Button(row, text=tr("stir.draw_use"), command=self.on_draw_use)
        self.draw_use.pack(side="left")
        Tooltip(self.draw_use, tr("stir.draw_use_tip"))
        w = ttk.Button(row, text=tr("stir.draw_cancel"), command=self.end_draw)
        w.pack(side="left", padx=(6, 0))
        Tooltip(w, tr("stir.draw_cancel_tip"))

    def _build_moves(self, form):
        """Moves: Colours / Shape at the top (PLAN.md "Deform shapes", user 2026-11-16: one choice per tab, no
        window of its own; Shape = the tab bends the shape itself, notes/shape_bend.py)."""
        word = ttk.Label(form, text=tr("stir.moves"))
        # (Colours bend too, user 2026-11-17: a tick in Stir / Warp / Liquify, on by default; live on Shape tabs)
        self.bend_colours = tk.BooleanVar(value=True)
        self.bend_colours_tick = ttk.Checkbutton(
            form, text=tr("stir.bend_colours"), variable=self.bend_colours,
            command=lambda: self.set_stir("bend_colours", bool(self.bend_colours.get())))
        Tooltip(self.bend_colours_tick, tr("stir.bend_colours_tip"))
        self._put(None, (1, word), (2, self._pick(form, "moves", STIR_MOVES, word)), (3, self.bend_colours_tick, 2),
                  pady=0)
        # (Cut notes where bent, user 2026-11-17: a tick per tab under Moves, on by default; live on Shape tabs of
        # drawn shapes: their notes bent + cut like pasted notes; off = the outline bent, notes laid again in it)
        self.chop = tk.BooleanVar(value=True)
        self.chop_tick = ttk.Checkbutton(form, text=tr("stir.chop"), variable=self.chop,
                                         command=lambda: self.set_stir("chop", bool(self.chop.get()),
                                                                       tr("stir.undo_chop")))
        Tooltip(self.chop_tick, tr("stir.chop_tip"))
        self._put(None, (2, self.chop_tick, 3), pady=2)

    def _build_knobs(self, form):
        """Turn / Twist / Bulge knobs with their boxes, and At the edges + Bend's Smooth corners beside them."""
        app = self.app
        knobs = ttk.Frame(form)
        # (Bulge, BMC tester 11-07: a third knob, -BULGE_KNOB..BULGE_KNOB across its turn, the box up to
        # MOST_BULGE like Twist's; user picked the Area as its reach instead of size boxes of its own)
        for name, unit, lo, hi in (("turn", "°", -MOST_TURN, MOST_TURN), ("twist", "", -MOST_TIGHT, MOST_TIGHT),
                                   ("bulge", "", -MOST_BULGE, MOST_BULGE)):
            cell = ttk.Frame(knobs, padding=(0, 0, 14, 0))
            cell.pack(side="left", anchor="n")
            word = ttk.Label(cell, text=tr(f"stir.{name}_head"))  # (the unit in the name: both boxes alike, user 11-05)
            word.pack()
            turned = lambda v, done, name=name: self.on_turned(name, v, done)
            if name == "turn":
                knob = self.turn_knob = AngleKnob(cell, app.scale, turned, self.knob_pressed, MOST_TURN)
            elif name == "twist":
                knob = self.twist_knob = Knob(cell, app.scale, turned, look.KNOB_GREEN, 40, self.knob_pressed)
            else:
                knob = self.bulge_knob = Knob(cell, app.scale, turned, look.KNOB_GREEN, 40, self.knob_pressed)
            knob.pack()
            if name == "twist":  # (middle-click: back to 0 itself, also from past the knob's end)
                knob.bind("<ButtonPress-2>", lambda e: self.twist_to_zero())
            elif name == "bulge":
                knob.bind("<ButtonPress-2>", lambda e: self.bulge_to_zero())
            r = ttk.Frame(cell)
            r.pack()
            # (Turn goes past +-360 now: room for "-1234.567" whole, hunt 11-04; Twist as wide, centred, user 11-05)
            self._number_box(r, name, lo, hi, word, 10, alone=True)
            for w in (word, knob):
                Tooltip(w, tr(f"stir.{name}_tip"))
        # (a user's feedback 2026-11-02, recolour.stir_from / stirred: At the edges beside the knobs, where the
        # user's picture asked, name over the dropdown)
        cell = ttk.Frame(knobs)
        cell.pack(side="left", anchor="n")
        self._pick(cell, "edge", STIR_EDGES, ttk.Label(cell, text=tr("stir.edge"))).pack(anchor="w", pady=(4, 0))
        self.picks["edge"]["word"].pack(anchor="w", before=self.picks["edge"]["box"])
        # (a Shape tab's own At the edges in the same spot, PLAN.md "Never escape" (user 2026-11-24): shown instead
        # of the colours' list on Shape tabs, sync swaps them; both as wide so nothing moves)
        self._pick(cell, "shape_edge", SHAPE_EDGES, None)
        self.picks["shape_edge"]["word"] = self.picks["edge"]["word"]
        wide = max(int(self.picks[k]["box"].cget("width")) for k in ("edge", "shape_edge"))
        for k in ("edge", "shape_edge"):
            self.picks[k]["box"].config(width=wide)
        # (Bend with the outline's Smooth corners, under its dropdown: live only with Bend, Chinese tester 11-05)
        self.bend_smooth_cell = self._cell(cell, "bend_smooth", 0, MOST_SMOOTH, "stir.bend_smooth",
                                           "stir.bend_smooth_tip", "%")
        self.bend_smooth_cell.pack(anchor="w", pady=(4, 0))
        # (Fit inside's way, in Smooth corners' spot on Shape tabs (user: Keep proportions by default))
        self.fit_cell = ttk.Frame(cell)
        word = ttk.Label(self.fit_cell, text=tr("stir.fit_way"))
        word.pack(side="left")
        self._pick(self.fit_cell, "fit_way", FIT_WAYS, word).pack(side="left", padx=(6, 0))
        self.edge_cell = cell
        self._put(None, (1, knobs, 4), pady=8)

    def show_shape_edges(self, shape):
        """A Shape tab shows its own At the edges + Fit way, a Colours tab the colours' list + Smooth corners."""
        if getattr(self, "_shape_edges", None) == shape:
            return
        self._shape_edges = shape
        old, new = ("edge", "shape_edge") if shape else ("shape_edge", "edge")
        self.picks[old]["box"].pack_forget()
        self.picks[new]["box"].pack(anchor="w", in_=self.edge_cell, after=self.picks["edge"]["word"])
        (self.bend_smooth_cell if shape else self.fit_cell).pack_forget()
        (self.fit_cell if shape else self.bend_smooth_cell).pack(anchor="w", pady=(4, 0), in_=self.edge_cell)

    def _build_centre(self, form):
        """The Centre point row (+ Middle), the squeeze tick and the Colour sets row."""
        word = ttk.Label(form, text=tr("stir.centre"))
        Tooltip(word, tr("stir.centre_tip"))
        self.middle = ttk.Button(form, text=tr("stir.middle"), command=self.on_middle)  # (BMC tester 11-04)
        Tooltip(self.middle, tr("stir.middle_tip"))
        self._put(None, (1, word), (2, self._pair(form, "centre", SPOT_LEAST, SPOT_MOST)),
                  (3, self._pair(form, "centre", SPOT_LEAST, SPOT_MOST, 1)),
                  (4, self.middle), pady=8)
        self.squeeze = tk.BooleanVar(value=True)  # (BMC tester 11-03: off = the point only says where it turns)
        self.squeeze_tick = ttk.Checkbutton(form, text=tr("stir.squeeze"), variable=self.squeeze,
                                            command=self.on_squeeze)
        Tooltip(self.squeeze_tick, tr("stir.squeeze_tip"))
        self._put(None, (1, self.squeeze_tick, 4), pady=6)
        # (Bulge reaches past the box, user 2026-11-17: on for Shape tabs by default (a square's / circle's outline
        # sat outside Bulge's oval = nothing moved), off for Colours; live only with a Bulge over the whole shape)
        self.bulge_out = tk.BooleanVar(value=False)
        self.bulge_out_tick = ttk.Checkbutton(form, text=tr("stir.bulge_out"), variable=self.bulge_out,
                                              command=lambda: self.set_stir("bulge_out", bool(self.bulge_out.get())))
        Tooltip(self.bulge_out_tick, tr("stir.bulge_out_tip"))
        self._put(None, (1, self.bulge_out_tick, 4), pady=2)
        # (Colour sets: only while a shape has 2+ sets, sync)
        word = ttk.Label(form, text=tr("stir.sets"))
        self.sets_row = [word, self._pick(form, "sets", STIR_SETS, word)]
        self._put(None, (1, word), (2, self.sets_row[1], 3), pady=6)

    def _build_bends(self, form):
        """The More bends fold."""
        # ---- More bends (user 11-07, picked a fold of its own: every bend usable in one tab; recolour.bent)
        self._part("bends")
        word = ttk.Label(form, text=tr("stir.polar"))
        Tooltip(word, tr("stir.polar_tip"))
        cell = ttk.Frame(form)
        self._number_box(cell, "polar", 0, 100, word)
        ttk.Label(cell, text="%").pack(side="left")
        self._put("bends", (1, word), (2, cell))
        word = ttk.Label(form, text=tr("stir.ripple"))
        Tooltip(word, tr("stir.ripple_tip"))
        self._put("bends", (1, word),
                  (2, self._cell(form, "ripple", -MOST_RIPPLE, MOST_RIPPLE, "stir.ripple_height", "stir.ripple_tip", "%")),
                  (3, self._cell(form, "ripple_len", LEAST_RIPPLE_LEN, MOST_RIPPLE_LEN, "stir.ripple_len",
                                 "stir.ripple_len_tip", "%")),
                  (4, self._pick(form, "ripple_kind", RIPPLE_KINDS, None)))
        word = ttk.Label(form, text=tr("stir.kaleido"))
        Tooltip(word, tr("stir.kaleido_tip"))
        self._put("bends", (1, word),
                  (2, self._cell(form, "kaleido", 0, MOST_SLICES, "stir.kaleido_slices", "stir.kaleido_tip", "")),
                  (3, self._cell(form, "kaleido_turn", -360, 360, "stir.kaleido_turn", "stir.kaleido_turn_tip",
                                 "°")))
        word = ttk.Label(form, text=tr("stir.wring"))
        Tooltip(word, tr("stir.wring_tip"))
        self._put("bends", (1, word),
                  (2, self._cell(form, "wring", -MOST_WRING, MOST_WRING, "stir.wring_turns", "stir.wring_tip", "")),
                  (3, self._cell(form, "wring_angle", -360, 360, "stir.wring_angle", "stir.wring_angle_tip", "°")))
        cell = ttk.Frame(form)  # (its long name on one line with the dropdown: column 1 stays narrow)
        word = ttk.Label(cell, text=tr("stir.round_edge"))
        word.pack(side="left")
        self._pick(cell, "round_edge", ROUND_EDGES, word).pack(side="left", padx=(6, 0))
        self._put("bends", (1, cell, 4))

    def _build_area(self, form):
        """The Area fold."""
        # ---- Area (BMC tester 11-03 + the user's own idea 11-04: the stir only inside a circle / square / diamond /
        # a drawing round the Centre point; Size = its width in % of the box; Whole shape = no area)
        self._part("area")
        self.forget_area(every=True)
        self.shown_plain, self.area_kept = None, False  # (sync: when the shown stir became reset, and how)
        word = ttk.Label(form, text=tr("stir.area"))
        Tooltip(word, tr("stir.area_tip"))
        self.areas = ("whole",) + STIR_AREAS
        # (then, below a divider, the shape library's drawings: a drawn area, PLAN C2, user 11-04)
        self.library = []
        names = [tr("stir.area_" + a) for a in self.areas]
        self.area_box = ttk.Combobox(form, values=names, state="readonly", width=max(len(n) for n in names) + 4,
                                     postcommand=self.refresh_areas)
        name_list(self.area_box)
        self.refresh_areas()
        self.area_box.bind("<<ComboboxSelected>>", lambda e: self.on_area())
        self.area_tip = Tooltip(self.area_box, tr("stir.area_tip"))
        self._put("area", (1, word), (2, self.area_box),
                  (3, self._cell(form, "reach", LEAST_REACH, MOST_REACH_INSIDE, "stir.reach_size", "stir.reach_tip",
                                 "%")),  # (each shape stops at its own most: set_stir)
                  (4, self._pick(form, "size_of", SIZE_OF, None)))  # (PLAN D: "% of the circle inside")
        # (PLAN C1, user 11-04: unticked = the area keeps its own spot, a square on the piano roll; Turn / Twist
        # still go round the Centre point)
        self.tied = tk.BooleanVar(value=True)
        self.tied_tick = ttk.Checkbutton(form, text=tr("stir.tied"), variable=self.tied, command=self.on_tied)
        Tooltip(self.tied_tick, tr("stir.tied_tip"))
        self._put("area", (1, self.tied_tick, 4))
        word = ttk.Label(form, text=tr("stir.spot"))  # (the own spot as numbers too, user 11-04)
        Tooltip(word, tr("stir.spot_tip"))
        self._put("area", (1, word), (2, self._pair(form, "spot", SPOT_LEAST, SPOT_MOST)),
                  (3, self._pair(form, "spot", SPOT_LEAST, SPOT_MOST, 1)))
        # (BMC tester's round 3 answers 11-04: a hard edge, what the area limits, the tracks' order reversed inside)
        self.area_ticks = {}
        self._put("area", (1, self._area_tick(form, "hard", False, tr("stir.hard_tip")), 4))
        word = ttk.Label(form, text=tr("stir.affects"))
        Tooltip(word, tr("stir.affects_tip"))
        row = ttk.Frame(form)  # (one line, side by side: the columns spread them too far, user 11-07)
        for k, key in enumerate(("area_turn", "area_twist", "area_squeeze", "area_bulge")):
            self._area_tick(row, key, True, tr("stir.affects_tip")).pack(side="left", padx=(0 if k == 0 else 12, 0))
        self._put("area", (1, word), (2, row, 3))
        row = ttk.Frame(form)  # (the more bends' ticks on a second line, user 11-07)
        for k, key in enumerate(("area_polar", "area_ripple", "area_kaleido", "area_wring")):
            self._area_tick(row, key, True, tr("stir.affects_tip")).pack(side="left", padx=(0 if k == 0 else 12, 0))
        self._put("area", (2, row, 3), pady=2)
        # (proportion, user's own idea 11-04: the area round as the piano roll shows it when ticked, + Stretch;
        # the spin round as seen too)
        self.rounds = {}
        for key in ("round", "spin"):
            var = tk.BooleanVar(value=False)
            tick = ttk.Checkbutton(form, text=tr("stir." + key), variable=var,
                                   command=lambda key=key: self.on_round(key))
            Tooltip(tick, tr(f"stir.{key}_tip"))
            self.rounds[key] = (var, tick)
        # (Stretch across + up on one row, user 11-06: Size = the base, each side stretched from it)
        cell = ttk.Frame(form)
        word = ttk.Label(cell, text=tr("stir.stretch"))
        word.pack(side="left")
        Tooltip(word, tr("stir.stretch_tip"))
        for key, text in (("stretch", "stir.stretch_across"), ("stretch_up", "stir.stretch_up")):
            w = ttk.Label(cell, text=tr(text))
            w.pack(side="left", padx=(4 if key == "stretch" else 6, 0))
            Tooltip(w, tr("stir.stretch_tip"))
            self._number_box(cell, key, LEAST_STRETCH, MOST_STRETCH, w)
            ttk.Label(cell, text="%").pack(side="left")
        self._put("area", (1, self.rounds["round"][1]), (2, cell, 2),
                  (4, self._cell(form, "tilt", -360, 360, "stir.angle", "stir.angle_tip", "°")))  # (PLAN C2b)
        # (Slant under Angle, user 11-06: a slant made on the piano roll showed nowhere, Reset seemed to keep it)
        self._put("area", (1, self.rounds["spin"][1], 3),
                  (4, self._cell(form, "skew", -100 * MOST_SKEW, 100 * MOST_SKEW, "stir.slant", "stir.slant_tip",
                                 "%")))
        # (user 11-04: a button takes the piano roll's look again, for both ticks; zoom alone never does)
        self.match = ttk.Button(form, text=tr("stir.match"), command=self.on_match)
        Tooltip(self.match, tr("stir.match_tip"))
        self.to_shape = ttk.Button(form, text=tr("stir.to_shape"), command=self.on_to_shape)  # (user 11-04)
        Tooltip(self.to_shape, tr("stir.to_shape_tip"))
        self._put("area", (1, self.match), (2, self.to_shape, 3))

    def _build_flips(self, form):
        """The Flip and reverse fold."""
        # ---- Flip and reverse (colour flips at this stir's step, BMC tester 11-04: notes stay, colours mirrored)
        self._part("flips")
        word = ttk.Label(form, text=tr("stir.flip"))
        Tooltip(word, tr("stir.flip_tip"))
        self.flips = {}
        for key in ("flip_side", "flip_up"):
            var = tk.BooleanVar(value=False)
            tick = ttk.Checkbutton(form, text=tr("stir." + key), variable=var,
                                   command=lambda key=key: self.on_flip(key))
            Tooltip(tick, tr("stir.flip_tip"))
            self.flips[key] = (var, tick)
        self._put("flips", (1, word), (2, self.flips["flip_side"][1]), (3, self.flips["flip_up"][1]))
        word = ttk.Label(form, text=tr("stir.flip_of"))  # (Chinese tester 11-05: the stirred pattern flipped)
        self._put("flips", (1, word), (2, self._pick(form, "flip_of", FLIP_OF, word), 3))
        word = ttk.Label(form, text=tr("stir.flip_in"))
        self._put("flips", (1, word), (2, self._pick(form, "flip_in", FLIP_IN, word), 3))
        self.flip_in = self.picks["flip_in"]
        for key, choices in (("mirror", MIRROR), ("flip_by", FLIP_BY)):  # (PLAN C / B, tester 11-04)
            word = ttk.Label(form, text=tr("stir." + key))
            self._put("flips", (1, word), (2, self._pick(form, key, choices, word), 3))
            if key == "mirror":  # (Smooth corners right under it: the line the flips mirror at, how sharp it
                # turns; Chinese tester 11-05, user picked the place)
                word = ttk.Label(form, text=tr("stir.smooth"))
                Tooltip(word, tr("stir.smooth_tip"))
                cell = ttk.Frame(form)
                self._number_box(cell, "smooth", 0, MOST_SMOOTH, word)
                self.boxes["smooth"]["entry"].pack_configure(padx=(0, 1))  # (lined up with the dropdowns above)
                ttk.Label(cell, text="%").pack(side="left")
                self._put("flips", (1, word), (2, cell))
        self._put("flips", (1, self._area_tick(form, "reverse", False, tr("stir.reverse_tip")), 4))

    def _build_bottom(self, box):
        """The hint, the warning line, the edit line and the Reset / Close row."""
        app = self.app
        self.hint =ttk.Label(box, text=tr("stir.hint"), foreground=look.HINT, wraplength=int(300 * app.scale),
                              justify="left")
        self.hint.pack(anchor="w", fill="x", pady=(8, 0))
        # (why a stir shows nothing: Channels not Multi channel / one colour; shown only then, hunt 2026-11-02)
        self.warn = ttk.Label(box, text="", foreground=look.WARN, wraplength=int(300 * app.scale), justify="left")
        self.edit_line = EditLine(box, app, "stir", self.hint, 320)  # (later colour steps hidden: PLAN.md stage C)
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(10, 0))
        self.bottom_row = row
        self.close_button = ttk.Button(row, text=tr("shares.close"), command=self.close)
        self.close_button.pack(side="right")
        right = ttk.Frame(row)
        right.pack(side="right", padx=(0, 6))
        self.pin_row(right)
        self.reset = ttk.Button(row, text=tr("stir.reset"), command=self.on_reset)
        self.reset.pack(side="left")
        Tooltip(self.reset, tr("stir.reset_tip"))

    # (what picking an area on a whole-shape stir brings back, hunt 11-04: the last one shown, EACH TAB ITS OWN
    # (hunt 11-06: tab 1's slant showed up on tab 2); forgotten = a plain area: Size 50, no stretch / angle / slant)
    PLAIN_AREA = {"round": False, "stretch": 100.0, "stretch_up": 100.0, "seen": None, "spot": None, "tilt": 0.0,
                  "skew": 0.0}

    @property
    def reach_last(self):
        return self.area_mem.get(self.tab, {}).get("reach", 50.0)

    @reach_last.setter
    def reach_last(self, v):
        self.area_mem.setdefault(self.tab, {})["reach"] = v

    @property
    def area_last(self):
        return self.area_mem.get(self.tab, {}).get("look", self.PLAIN_AREA)

    @area_last.setter
    def area_last(self, v):
        self.area_mem.setdefault(self.tab, {})["look"] = v

    def forget_area(self, every=False):
        """The shown tab's remembered area back to a plain one (every: all tabs; at the start). Also whenever its
        stir is shown reset, however it got there (Reset, its undo / redo, the History: hunt 11-06)."""
        if every:
            self.area_mem = {}
        else:
            self.area_mem.pop(self.tab, None)

    def _area_tick(self, parent, key, start, tip):
        """A tick for an area setting (only stirs with an area take it), its own undo step."""
        var = tk.BooleanVar(value=start)
        tick = ttk.Checkbutton(parent, text=tr("stir." + key), variable=var,
                               command=lambda: self.on_area_tick(key))
        Tooltip(tick, tip)
        self.area_ticks[key] = (var, tick)
        return tick

    def _put(self, part, *cells, pady=4):
        """One row of the window's grid: cells = (column, widget[, columns it spans]); part = the fold-away part it
        belongs to (None = always shown)."""
        r = self.grid_row
        self.grid_row += 1
        for cell in cells:
            col, w, span = (cell + (1,))[:3]
            w.grid(row=r, column=col, columnspan=span, sticky="w", pady=(pady, 0),
                   padx=(0, self.gap if col + span < 5 else 0))
            if part:
                self.parts[part]["rows"].append(w)

    def _part(self, name):
        """A fold-away part's header: a line across, then ▶ / ▼ + its name + (folded) a grey line of what it's set
        to; a click anywhere on it folds / unfolds (remembered, autosave)."""
        line = ttk.Separator(self.form)
        line.grid(row=self.grid_row, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        self.grid_row += 1
        # (the arrow in a spot of its own: ▶ and ▼ differ in width, the name must not jump; the grey line right
        # after the name, cut with "…" + a tip if long: it never makes the window wider)
        head = ttk.Frame(self.form, cursor="hand2")
        head.grid(row=self.grid_row, column=1, columnspan=4, sticky="ew", pady=(6, 0))
        self.grid_row += 1
        arrow = ttk.Label(head, width=2, cursor="hand2")
        arrow.pack(side="left")
        word = ttk.Label(head, text=tr("stir.part_" + name), font=look.font(9, "bold"), cursor="hand2")
        word.pack(side="left")
        short = ShortLabel(head, foreground=look.HINT, cursor="hand2")
        short.pack(side="left", fill="x", expand=True, padx=(self.gap, 0))
        for w in (head, arrow, word, short):
            Tooltip(w, tr("stir.fold_tip"))
            w.bind("<Button-1>", lambda e: self.on_fold(name))
        self.parts[name] = {"rows": [], "arrow": arrow, "short": short}

    def on_fold(self, name):
        self.take_typing()
        self.app.stir_open ^= {name}
        self.sync()

    def _pick(self, parent, key, choices, word):
        """A dropdown of choices for stir setting key (not placed yet), word = its name beside it."""
        names = [tr(f"stir.{key}_{c}") for c in choices]
        cb = ttk.Combobox(parent, values=names, state="readonly", width=max(len(n) for n in names) + 1)
        cb.bind("<<ComboboxSelected>>", lambda e: self.on_pick(key))
        if word is not None:
            Tooltip(word, tr(f"stir.{key}_tip"))
        self.picks[key] = {"word": word, "box": cb, "tip": Tooltip(cb, tr(f"stir.{key}_tip")), "choices": choices}
        return cb

    def _pair(self, parent, name, lo, hi, k=0):
        """One side of a spot (k 0 = across, 1 = up) as a word + a % box: number box name + k."""
        cell = ttk.Frame(parent)
        w = ttk.Label(cell, text=tr("shares.centre_" + ("across", "up")[k]))
        w.pack(side="left")
        self._number_box(cell, name + str(k), lo, hi, w)
        ttk.Label(cell, text="%").pack(side="left")
        return cell

    def _cell(self, parent, name, lo, hi, word, tip, unit):
        """A word + number box name + its unit, in one cell of the grid."""
        cell = ttk.Frame(parent)
        w = ttk.Label(cell, text=tr(word))
        w.pack(side="left")
        Tooltip(w, tr(tip))
        self._number_box(cell, name, lo, hi, w)
        ttk.Label(cell, text=unit).pack(side="left")
        return cell

    def fix_columns(self):
        """Every column keeps the width it needs with every part shown (user 2026-11-05: nothing may move sideways
        when a part opens or folds); the lines under the grid wrap at its width."""
        form = self.form
        for part in self.parts.values():
            for w in part["rows"]:
                grid_shown(w, True)
        for w in self.sets_row:
            grid_shown(w, True)
        form.update_idletasks()
        for c in range(5):
            form.columnconfigure(c, minsize=form.grid_bbox(c, 0, c, self.grid_row - 1)[2])
        form.columnconfigure(4, weight=1)
        width = max(form.winfo_reqwidth(), int(300 * self.app.scale))
        for w in (self.hint, self.warn, self.draw_text):
            w.config(wraplength=width)

    def sync_parts(self, sts, areas):
        """The fold-away parts shown or folded; folded, the grey line says what the part is set to."""
        app, mixed = self.app, tr("widgets.mixed")
        for name, p in self.parts.items():
            shown = name in app.stir_open
            if p["arrow"].cget("text") != ("▼" if shown else "▶"):
                p["arrow"].config(text="▼" if shown else "▶")
            for w in p["rows"]:
                grid_shown(w, shown)
            if shown == bool(p["short"].winfo_manager()):
                if shown:
                    p["short"].pack_forget()
                else:
                    p["short"].pack(side="left", fill="x", expand=True, padx=(self.gap, 0))

        def every(key, among):
            return bool(among) and all(s[key] for s in among)

        texts = {"area": "", "flips": "", "bends": ""}
        if sts:
            words = [tr("stir.short_" + key) for key in ("polar", "wring", "ripple", "kaleido")
                     if all(s[key] and (key != "kaleido" or s[key] >= 2) for s in sts)]
            # (a bend only some selected shapes have: "Mixed" after the shared ones, like the Flip line, hunt 11-07)
            on = lambda s, key: bool(s[key] >= 2 if key == "kaleido" else s[key])
            if any(any(on(s, key) for s in sts) and not all(on(s, key) for s in sts)
                   for key in ("polar", "wring", "ripple", "kaleido")):
                words.append(mixed)
            text = ", ".join(words) or tr("stir.short_off")
            texts["bends"] = text[:1].upper() + text[1:]
            name = self.area_box.get()
            sizes = {s["reach"] for s in areas}
            inner = every("round", areas) and all(s["size_of"] == "inside" for s in areas)
            outer = bool(areas) and all(s["size_of"] == "around" for s in areas)
            words = [tr("stir.short_size_inside" if inner else "stir.short_size_around" if outer else
                        "stir.short_size", name=name,
                        size=fmt(next(iter(sizes)))) if areas and len(sizes) == 1 and name != mixed else name]
            if every("spot", areas):
                words.append(tr("stir.short_spot"))
            for key in ("hard", "round"):
                if every(key, areas):
                    words.append(tr("stir.short_" + key))
            # (stretch / angle / slant made on the piano roll show folded too, hunt 11-06)
            for word, set_ in (("stretched", lambda s: s["stretch"] != 100 or s["stretch_up"] != 100),
                               ("turned", lambda s: s["tilt"] % 360), ("slanted", lambda s: s["skew"])):
                if areas and all(set_(s) for s in areas):
                    words.append(tr("stir.short_" + word))
            if every("spin", sts):
                words.append(tr("stir.short_spin"))
            texts["area"] = ", ".join(words)
            sides = {(s["flip_side"], s["flip_up"]) for s in sts}
            words = []
            if len(sides) > 1:
                words.append(mixed)
            elif sides != {(False, False)}:
                side, up = next(iter(sides))
                words.append(tr("stir.short_both" if side and up else "stir.short_side" if side else "stir.short_up"))
                if side and all(s["flip_by"] == "order" for s in sts):
                    words.append(tr("stir.short_order"))
                if all(s["flip_of"] == "after" for s in sts):
                    words.append(tr("stir.short_after"))
                where = {s["flip_in"] for s in areas}
                if len(where) == 1 and where != {"whole"}:
                    words.append(tr("stir.short_" + next(iter(where))))
                    if all(s["mirror"] == "area" for s in areas):
                        words.append(tr("stir.short_mirror"))
            if every("reverse", areas):
                words.append(tr("stir.short_reverse"))
            text = ", ".join(words) or tr("stir.short_off")
            texts["flips"] = text[:1].upper() + text[1:]
        for name, p in self.parts.items():
            if p["short"].cget("text") != texts[name]:
                p["short"].config(text=texts[name])

    def on_area_tick(self, key):
        self.wheel = None
        self.set_stir(key, bool(self.area_ticks[key][0].get()))
        self.sync()

    def _number_box(self, parent, name, lo, hi, word, width=7, alone=False):
        """A number box (text centred, user 11-05); alone = under a knob, no word beside it."""
        var = tk.StringVar()
        e = ttk.Entry(parent, textvariable=var, width=width, justify="center")
        e.pack(side="left", padx=0 if alone else (4, 1))
        self.boxes[name] = {"var": var, "entry": e, "shown": "", "lo": lo, "hi": hi}
        e.bind("<Return>", lambda ev: self.on_box(name))
        e.bind("<FocusOut>", lambda ev: self.on_box(name))
        scrub = Scrub(self.app, [(e, var, lambda: self.on_box(name))], (1, 10, 0.1), lo, hi, label=word)
        if name == "kaleido":  # (whole slices, and 1 = off: a drag / wheel / arrow from 0 goes straight to 2 and
            # from 2 down to 0, else every step up landed on 1 = 0 again and the drag stuck there, user 11-07)
            scrub.steps = (1, 4, 1)

            def step_for(v, n, state):
                to = v + n * scrub.step_size(state)
                to = max(to, 2) if n > 0 and v < 2 else 0 if n < 0 and to < 2 else to
                return (to - v) / n
            scrub.step_for = step_for
        self.boxes[name]["scrub"] = scrub

    # ---- what the selection holds

    def targets(self):
        """The selected shapes the window stirs; while an area is drawn: the ones it stirred when drawing began."""
        d, shapes = self.drawing, self.app.shapes
        if d:
            self.follow()
            return [shapes[i] for i in d["idx"]]
        return self.app.recolour_targets()

    def follow(self):
        """While drawing / picking an area: the stirred shapes' places (d["idx"]) and the drawn strokes' places
        (d["made_at"]) brought up to date. The shapes themselves are followed (deleting one before them shifts every
        place, hunt 11-04 3); when Ctrl+Z / Y made every shape anew, by their last places (hunt C 4), then followed
        again from there. d keeps the shapes themselves, so their id()s can't go to a new shape."""
        d, shapes = self.drawing, self.app.shapes
        pos = {id(s): i for i, s in enumerate(shapes)}
        if any(id(t) in pos for t in d["tg"]) or any(id(m) in pos for m in d["made"]):
            d["idx"] = [pos[id(t)] for t in d["tg"] if id(t) in pos]
            d["made"] = [m for m in d["made"] if id(m) in pos]
            d["made_at"] = [pos[id(m)] for m in d["made"]]
        else:
            n = len(shapes)
            d["idx"] = [i for i in d["idx"] if i < n]
            d["tg"] = [shapes[i] for i in d["idx"]]
            d["made"] = [shapes[i] for i in d["made_at"] if i < n and i not in d["idx"]]

    def took(self, sh):
        """A shape just drawn on the piano roll (App.add_shape): while drawing an area it goes into the area (only
        drawn ones: a duplicate / join / paste never does, hunt 11-04 6)."""
        d = self.drawing
        if d and not d["pick"]:
            d["made"].append(sh)
            d["made_at"].append(len(self.app.shapes) - 1)

    def stirs(self):
        """The shown tab's stir of each selected shape (filled in)."""
        return [stir_at(clean_recolour(t.get("recolour")), self.tab) for t in self.targets()]

    def shown_stir(self, rc):
        """The stir of Recolour rc this window shows (its tab's), filled in: the piano roll's dot + circle."""
        return stir_at(rc, self.tab)

    def sync_tabs(self, tgts):
        """The tab row: one tab per stir (the most any selected shape has, at least one; a new tab from "+" shown
        until something else is picked)."""
        rcs = [clean_recolour(t.get("recolour")) for t in tgts]
        count = max([len(stirs_of(r)) for r in rcs] + [1])
        if self.fresh and self.tab == count and count < MOST_STIRS:
            count += 1
        else:
            self.fresh = False
            self.tab = min(self.tab, count - 1)
        if count != self.tab_count:
            for w in self.tab_buttons.winfo_children():
                if w is not self.tab_add:
                    w.destroy()
            self.tab_add.pack_forget()
            self.tab_drops = []
            for i in range(count):
                b = ttk.Radiobutton(self.tab_buttons, text=tr("stir.tab", n=i + 1), variable=self.tab_var, value=i,
                                    style="Toolbutton", command=self.on_tab)
                b.pack(side="left")
                self.tab_wheel(b)
                x = ttk.Label(self.tab_buttons, text="×", foreground=look.CLOSE, cursor="hand2", padding=(2, 0, 6, 0))
                x.pack(side="left")
                self.tab_wheel(x)
                x.bind("<Enter>", lambda e, x=x: self.drop_live and x.config(foreground=look.CLOSE_HOT))
                x.bind("<Leave>", lambda e, x=x: x.config(foreground=look.CLOSE if self.drop_live else
                                                          look.LABEL_OFF))
                x.bind("<ButtonRelease-1>", lambda e, i=i: self.drop_tab(e, i))
                Tooltip(x, tr("stir.drop_tip"))
                self.tab_drops.append(x)
            self.tab_add.pack(side="left", padx=(4, 0))
            self.tab_count = count
            self.after_idle(lambda: (self.fit_tabs(), self.see_tab()) if self.winfo_exists() else None)
        elif self.tab_var.get() != self.tab:
            self.after_idle(lambda: self.see_tab() if self.winfo_exists() else None)
        self.tab_var.set(self.tab)
        # (a tab set to Shape on any selected shape: "Stir n ◇", user 2026-11-17)
        stacks = [stirs_of(r) for r in rcs]
        radios = [w for w in self.tab_buttons.winfo_children() if isinstance(w, ttk.Radiobutton)]
        for i, w in enumerate(radios):
            text = tr("stir.tab_shape" if any(i < len(s) and s[i]["moves"] == "shape" for s in stacks)
                      else "stir.tab", n=i + 1)
            if w.cget("text") != text:
                w.config(text=text)
        on = bool(tgts) and not self.drawing  # (an area being drawn: the whole window waits, hunt C 6)
        for w in self.tab_buttons.winfo_children():
            if isinstance(w, ttk.Radiobutton):
                w.state(["!disabled" if on else "disabled"])
        self.tab_add.state(["!disabled" if on and count < MOST_STIRS and not self.fresh else "disabled"])
        off = tr("stir.why_drawing") if self.drawing else tr("deform.why_select")  # (QoL H)
        for w in self.tab_buttons.winfo_children():
            if isinstance(w, ttk.Radiobutton):
                greyed_why(w, off)
        greyed_why(self.tab_add, off if not on else tr("stir.why_most") if count >= MOST_STIRS
                   else tr("stir.why_fresh"))
        shown = self.stirs()
        # (a tab held at its defaults keeps a place in the order: × takes it away)
        self.drop_live = on and (count > 1 or any(s != full_stir(None) for s in shown)
                                 or any((r or {}).get("stir_held") for r in rcs))
        for x in self.tab_drops:
            x.config(foreground=look.CLOSE if self.drop_live else look.LABEL_OFF,
                     cursor="hand2" if self.drop_live else "")

    def tab_wheel(self, w):
        """The mouse wheel over the tabs scrolls them sideways (like Claw / Strum's)."""
        w.bind("<MouseWheel>", lambda e: self.tab_view.xview_scroll(-1 if e.delta > 0 else 1, "units"))

    def fit_tabs(self):
        """The tab row as tall as its tabs; the thin bar shows only while they're wider than the window."""
        v, t = self.tab_view, self.tab_buttons
        w, h = t.winfo_reqwidth(), t.winfo_reqheight()
        if int(v.cget("height")) != h:
            v.config(height=h)
        v.config(scrollregion=(0, 0, w, h))
        if w > v.winfo_width() > 1:
            if not self.tab_bar.winfo_manager():
                self.tab_bar.pack(fill="x", pady=(2, 0))
        elif self.tab_bar.winfo_manager():
            self.tab_bar.pack_forget()
            v.xview_moveto(0)
        self.see_tab()  # (here too: the row laid out at last, a new tab's place is known)

    def see_tab(self):
        """The shown tab (with its ×; the "+" while a new one waits) scrolled into view."""
        if not self.winfo_exists():
            return
        self.tab_buttons.update_idletasks()  # (the tabs' places settled first: else a new tab sat at 0)
        kids = [w for w in self.tab_buttons.winfo_children() if w is not self.tab_add]
        whole = self.tab_buttons.winfo_reqwidth()
        if whole <= 0:
            return
        if self.fresh or 2 * self.tab + 1 >= len(kids):
            b = end = self.tab_add
        else:
            b, end = kids[2 * self.tab], kids[2 * self.tab + 1]
        v = self.tab_view
        left, room = v.canvasx(0), v.winfo_width()
        x0, x1 = b.winfo_x(), end.winfo_x() + end.winfo_width()
        if x0 < left:
            v.xview_moveto(x0 / whole)
        elif x1 > left + room:
            v.xview_moveto((x1 - room) / whole)

    def drop_tab(self, e, i):
        """A tab's × let go on (like a button): that stir goes."""
        if self.drop_live and 0 <= e.x < e.widget.winfo_width() and 0 <= e.y < e.widget.winfo_height():
            if self.tab != i:
                self.take_typing()
                self.tab, self.fresh = i, self.fresh and i == self.tab_count - 1
                self.tab_var.set(i)
            self.on_drop()

    def on_tab(self):
        self.take_typing()
        if self.fresh and self.tab_var.get() != self.tab:
            self.fresh = False
        self.tab = self.tab_var.get()
        self.wheel = None
        self.app.colour_edit_leave("stir", keep=("stir", self.tab))  # (another tab: the later steps come back)
        self.sync()

    def show_tab(self, i):
        """Stir tab i shown (the Colour effects window's click on "Stir i + 1")."""
        if self.drawing or i == self.tab and not self.fresh:
            return
        self.take_typing()
        self.tab, self.fresh = i, False
        self.tab_var.set(i)
        self.wheel = None
        self.app.colour_edit_leave("stir", keep=("stir", i))
        self.sync()

    def on_add(self):
        """A new stir after the others (saved once one of its settings changes; with a default saved: at once)."""
        self.take_typing()
        self.tab, self.fresh = self.tab_count, True
        self.wheel = None
        self.app.colour_edit_leave("stir")
        if self.put_mine(self.tab):
            self.fresh = False
        self.sync()

    def on_drop(self):
        """The shown stir taken away from every selected shape that has it (one undo step)."""
        if self.drawing:  # (the selection is the drawing then, hunt C 6)
            return
        self.take_typing()
        i = self.tab
        if self.fresh:
            self.fresh = False
        else:
            self.wheel = None
            self.change_rc(
                lambda old, sh: with_stir(old, i, None)
                if i < len(stirs_of(old)) else old, tr("stir.undo_drop"))
        # (each tab's remembered area moves down with its tab)
        self.area_mem = {t - (t > i): m for t, m in self.area_mem.items() if t != i}
        self.tab = max(0, i - 1)
        self.sync()

    def sync(self):
        """Show the selected shapes' Stir (a held knob stays where the mouse put it, its box follows): a box where
        they differ is blank; boxes being typed in keep the typing."""
        app = self.app
        held = self.held_knob()
        tgts = self.targets()
        self.sync_tabs(tgts)
        self.sync_presets(tgts)
        sts = self.stirs()
        self.what.config(text=tr("stir.nothing") if not tgts else
                         tr("stir.shape", name=app.shape_label(tgts[0])) if len(tgts) == 1 else
                         tr("stir.n_shapes", n=len(tgts)))
        on = bool(tgts) and not self.drawing
        self._sync_knobs(held, sts, on)
        self._sync_picks(sts, on)
        self._sync_area_box(sts, on)
        self._sync_reach(sts, on)
        areas = [s for s in sts if s["reach"] is not None]  # (Round as seen + Stretch: only with an area)
        self._sync_looks(sts, areas, on)
        self._sync_live(sts, areas, on)
        self._sync_ticks(sts, tgts, areas, on)
        shape = self._sync_shape(sts, tgts, areas, on)
        self.reset.state(["!disabled" if on and any(s != full_stir(None) for s in sts) else "disabled"])
        self._sync_why(sts, on, shape)
        self._sync_pick_warn(tgts, sts, shape)

    def _sync_knobs(self, held, sts, on):
        for name, knob, vals in (("turn", self.turn_knob, [s["turn"] for s in sts]),
                                 ("twist", self.twist_knob, [s["twist"] for s in sts]),
                                 ("bulge", self.bulge_knob, [s["bulge"] for s in sts]),
                                 ("centre0", None, [s["centre"][0] for s in sts]),
                                 ("centre1", None, [s["centre"][1] for s in sts])):
            if knob is held:  # (the twist's place from the press stays too: on_turned counts from it)
                pass
            elif knob is self.turn_knob:
                knob.set(round(vals[0], 1) if vals else 0.0)
            elif knob is self.bulge_knob:
                self.bulge_real = vals[0] if vals else 0.0
                self.bulge_at = round(max(-100.0, min(100.0, self.bulge_real / BULGE_KNOB * 100)), 1)
                knob.set(self.bulge_at)
            elif knob:
                self.twist_real = vals[0] if vals else 0.0
                self.twist_at = round(max(-100.0, min(100.0, self.twist_real / TWIST_KNOB * 100)), 1)
                knob.set(self.twist_at)
            if knob and knob is not held:
                knob.on(on)
            b = self.boxes[name]
            text = fmt(vals[0]) if vals and len(set(vals)) == 1 else ""
            if self.focus_get() is not b["entry"] or b["var"].get() == b["shown"]:
                b["var"].set(text)
            b["shown"] = text
            b["entry"].config(state="normal" if on else "disabled")

    def _sync_picks(self, sts, on):
        with_area = [s for s in sts if s["reach"] is not None]
        for key, p in self.picks.items():
            # (the area's own settings: only stirs with an area, like the ticks beside them; a shape without one
            # made them "Mixed" for good, hunt 11-05 5)
            among = with_area if key in ("flip_in", "mirror", "size_of", "round_edge") and with_area else sts
            vals = {s[key] for s in among}
            if len(vals) == 1:
                p["box"].current(p["choices"].index(next(iter(vals))))
            show_mixed(p["box"], len(vals) > 1, p["tip"], tr(f"stir.{key}_tip"))
            p["box"].config(state="readonly" if on else "disabled")

    def _sync_area_box(self, sts, on):
        drawn = {id(s["shape"]): s["shape"] for s in sts if s["reach"] is not None and s["area"] == DRAWN}
        # (equal drawings are one object: recolour.clean_area_shape; no writing every one out, hunt C 8)
        kinds = {"whole" if s["reach"] is None else s["area"] if s["area"] != DRAWN else id(s["shape"])
                 for s in sts}
        if len(kinds) == 1:
            kind = next(iter(kinds))
            if kind in self.areas:
                self.area_box.current(self.areas.index(kind))
            else:  # (a drawn area: its name, also when the library has none by it any more)
                self.area_box.set(drawn[kind]["name"] or tr("stir.area_drawn"))
        elif not kinds:
            self.area_box.current(0)
        show_mixed(self.area_box, len(kinds) > 1, self.area_tip, tr("stir.area_tip"))
        self.area_box.config(state="readonly" if on else "disabled")
        # (the shown stir BECAME reset by Reset / undo / redo / History / another shape: nothing of the old area
        # comes back, hunt 11-06; not when Whole shape did it: an area-only stir is no stir then, but Whole shape
        # and back keeps the look, hunt 11-04)
        plain = bool(sts) and all(s == full_stir(None) for s in sts)
        if plain and self.shown_plain == (self.tab, False) and not self.area_kept:
            self.forget_area()
        self.shown_plain, self.area_kept = (self.tab, plain), False

    def _sync_reach(self, sts, on):
        reaches = [s["reach"] for s in sts]
        sizes = {r for r in reaches if r is not None}
        if len(sizes) == 1:
            self.reach_last = next(iter(sizes))
        b = self.boxes["reach"]
        text = fmt(next(iter(sizes))) if len(sizes) == 1 else "" if sizes else fmt(self.reach_last)
        if self.focus_get() is not b["entry"] or b["var"].get() == b["shown"]:
            b["var"].set(text)
        b["shown"] = text
        b["entry"].config(state="normal" if on and sizes else "disabled")

    def _sync_looks(self, sts, areas, on):
        looks = {(s["round"], s["stretch"], s["stretch_up"], s["seen"] if s["round"] else None,
                  tuple(s["spot"] or ()), s["tilt"], s["skew"]) + tuple(s[k] for k in AREA_KEPT) for s in areas}
        if len(looks) == 1:  # (what picking an area again brings back; the round-3 settings too, hunt 11-04 5)
            r, w, wu, v, p, t, k, *more = next(iter(looks))
            self.area_last = {"round": r, "stretch": w, "stretch_up": wu, "seen": v, "spot": list(p) or None,
                              "tilt": t, "skew": k, **dict(zip(AREA_KEPT, more))}
        tied = {s["spot"] is None for s in areas}
        self.tied.set(tied != {False})
        self.tied_tick.state(["alternate" if len(tied) > 1 else "!alternate",
                              "!disabled" if on and areas else "disabled"])
        for key, (var, tick) in self.rounds.items():
            vals = {s[key] for s in (areas if key == "round" else sts)}
            var.set(vals == {True})
            live = on and (bool(areas) or key == "spin")
            tick.state(["alternate" if len(vals) > 1 else "!alternate", "!disabled" if live else "disabled"])
        self.match.state(["!disabled" if on and any(s["spin"] or (s["round"] and s["reach"] is not None)
                                                    for s in sts) else "disabled"])
        spots = [s for s in areas if s["spot"]]
        for k in (0, 1):
            b = self.boxes["spot" + str(k)]
            vals = {s["spot"][k] for s in spots}
            text = fmt(next(iter(vals))) if len(vals) == 1 else ""
            if self.focus_get() is not b["entry"] or b["var"].get() == b["shown"]:
                b["var"].set(text)
            b["shown"] = text
            b["entry"].config(state="normal" if on and spots else "disabled")
        self.to_shape.state(["!disabled" if on and areas else "disabled"])
        for key, (var, tick) in self.area_ticks.items():
            vals = {s[key] for s in areas}
            var.set(vals == {True} if vals else key.startswith("area_"))
            tick.state(["alternate" if len(vals) > 1 else "!alternate", "!disabled" if on and areas else "disabled"])
        self.flip_in["box"].config(state="readonly" if on and areas else "disabled")

    def _sync_live(self, sts, areas, on):
        # (Mirror across: only flips in / outside the area; Size of: with any area since the circle around differs
        # without Round as seen too, 11-05 (the circle inside alone is the box then); Sideways by: only with the
        # sideways flip)
        live = {"mirror": any(s["flip_in"] != "whole" for s in areas),
                "size_of": bool(areas), "flip_by": any(s["flip_side"] for s in sts),
                "flip_of": any(flip_of_matters(s) for s in sts),
                "round_edge": any(s["polar"] or s["kaleido"] >= 2 for s in areas),
                "ripple_kind": any(s["ripple"] for s in sts)}
        for key, ok in live.items():
            self.picks[key]["box"].config(state="readonly" if on and ok else "disabled")
        # (Smooth corners: the flips' one live with a flip by time / upside down, Bend's only with Bend; a shape
        # with no stir yet shows what a new stir starts with)
        for key, live_ in (("smooth", any((s["flip_side"] and s["flip_by"] == "time") or s["flip_up"] for s in sts)),
                           ("bend_smooth", any(s["edge"] == "bend" for s in sts))):
            b = self.boxes[key]
            vals = {s[key] for s in sts if s != full_stir(None)} or {NEW_SMOOTH}
            text = fmt(next(iter(vals))) if len(vals) == 1 else ""
            if self.focus_get() is not b["entry"] or b["var"].get() == b["shown"]:
                b["var"].set(text)
            b["shown"] = text
            b["entry"].config(state="normal" if on and live_ else "disabled")
        for key, empty in (("stretch", 100), ("stretch_up", 100), ("tilt", 0), ("skew", 0)):
            b = self.boxes[key]
            vals = {round(s[key] * 100, 2) if key == "skew" else s[key] for s in areas}  # (slant: in % of the height)
            text = fmt(next(iter(vals))) if len(vals) == 1 else "" if vals else fmt(empty)
            if self.focus_get() is not b["entry"] or b["var"].get() == b["shown"]:
                b["var"].set(text)
            b["shown"] = text
            b["entry"].config(state="normal" if on and areas else "disabled")
        # (the more bends' numbers; a bend's second number live only while that bend is on)
        second = {"ripple_len": "ripple", "kaleido_turn": "kaleido", "wring_angle": "wring"}
        for key in BEND_BOXES:
            b = self.boxes[key]
            vals = {s[key] for s in sts}
            text = fmt(next(iter(vals))) if len(vals) == 1 else ""
            if self.focus_get() is not b["entry"] or b["var"].get() == b["shown"]:
                b["var"].set(text)
            b["shown"] = text
            live = key not in second or any(s[second[key]] for s in sts)
            b["entry"].config(state="normal" if on and live else "disabled")

    def _sync_ticks(self, sts, tgts, areas, on):
        # (Cut notes where bent: drawn shapes' Shape tabs only (pasted notes are always cut); Colours bend too only
        # where the outline bends (a tab not cut), user 2026-11-17)
        # (a tab cut anyway: pasted notes / funnels / Glissandos..., or an earlier Shape tab already cuts: shown
        # ticked + greyed, hunt 2026-11-17 #3 / #5)
        from notes.shape_bend import always_cut, cut_before
        shaped = [(s, t) for s, t in zip(sts, tgts) if s["moves"] == "shape"]
        drawn = [s for s, t in shaped if not always_cut(t)
                 and not cut_before(clean_recolour(t.get("recolour")), t, "stir", self.tab)]
        chops = {s["chop"] for s in drawn} | ({True} if len(drawn) < len(shaped) or not shaped else set())
        self.chop.set(chops == {True})
        self.chop_tick.state(["alternate" if len(chops) > 1 else "!alternate",
                              "!disabled" if on and drawn else "disabled"])
        laid = [s for s in drawn if not s["chop"]]
        bends_ = {s["bend_colours"] for s in laid} or {True}
        self.bend_colours.set(bends_ == {True})
        self.bend_colours_tick.state(["alternate" if len(bends_) > 1 else "!alternate",
                                      "!disabled" if on and laid else "disabled"])
        outs = {s["bulge_out"] for s in sts}
        self.bulge_out.set(outs == {True})
        live = any(s["bulge"] and not (s["reach"] is not None and s["area_bulge"]) for s in sts)
        self.bulge_out_tick.state(["alternate" if len(outs) > 1 else "!alternate",
                                   "!disabled" if on and live else "disabled"])
        squeezes = {s["squeeze"] for s in sts}
        self.squeeze.set(squeezes != {False})
        self.squeeze_tick.state(["alternate" if len(squeezes) > 1 else "!alternate",
                                 "!disabled" if on else "disabled"])
        for key, (var, tick) in self.flips.items():
            vals = {s[key] for s in sts}
            var.set(vals == {True})
            tick.state(["alternate" if len(vals) > 1 else "!alternate", "!disabled" if on else "disabled"])
        self.middle.state(["!disabled" if on and any(s["centre"] != [50.0, 50.0] for s in sts) else "disabled"])

    def _sync_shape(self, sts, tgts, areas, on):
        app = self.app
        owns = [app.colour_owns(t, then=lambda: self.winfo_exists() and self.sync()) for t in tgts]
        if all(o is not None for o in owns):  # (notes not made yet: the row stays as it is until they are)
            many = any(len(o) > 1 for o in owns)
            for w in self.sets_row:
                grid_shown(w, many)
        # (a Shape tab, user 2026-11-16: the settings that only change colours do nothing there: greyed)
        shape = bool(sts) and all(s["moves"] == "shape" for s in sts)
        self.show_shape_edges(shape)
        # (Fit way: live only while a tab fits inside)
        self.picks["fit_way"]["box"].config(
            state="readonly" if on and any(s["shape_edge"] == "fit" for s in sts) else "disabled")
        if shape:
            for key in ("edge", "sets", "flip_of", "flip_in", "mirror", "flip_by"):
                self.picks[key]["box"].config(state="disabled")
            for key in ("bend_smooth", "smooth"):
                self.boxes[key]["entry"].config(state="disabled")
            self.squeeze_tick.state(["disabled"])
            for _, tick in self.flips.values():
                tick.state(["disabled"])
            for key in ("reverse", "area_squeeze"):
                self.area_ticks[key][1].state(["disabled"])
        if tgts and all("picture" in t or "picture_notes" in t for t in tgts):  # (pictures: Shape greyed, user)
            self.picks["moves"]["box"].config(state="disabled")
        hint = tr("stir.hint_shape" if shape else "stir.hint")
        if self.hint.cget("text") != hint:
            self.hint.config(text=hint)
        self.sync_parts(sts, areas)
        return shape

    def _sync_why(self, sts, on, shape):
        # (greyed controls say why, QoL H user 2026-11-23: the window waiting first, then a Shape tab, then each
        # control's own reason, the same conditions as above)
        off = tr("stir.why_drawing") if self.drawing else tr("deform.why_select")

        def put(w, own, colours_only=False):
            greyed_why(w, off if not on else tr("stir.why_shape") if shape and colours_only else own)
        for key, b in self.boxes.items():
            own = {"reach": "stir.why_area", "spot0": "stir.why_spot", "spot1": "stir.why_spot",
                   "smooth": "stir.why_smooth", "bend_smooth": "stir.why_bend_smooth", "stretch": "stir.why_area",
                   "stretch_up": "stir.why_area", "tilt": "stir.why_area", "skew": "stir.why_area",
                   "ripple_len": "stir.why_second", "kaleido_turn": "stir.why_second",
                   "wring_angle": "stir.why_second"}.get(key, "stir.why_second")
            put(b["entry"], tr(own), key in ("bend_smooth", "smooth"))
        for key, p in self.picks.items():
            own = {"mirror": "stir.why_mirror", "size_of": "stir.why_area", "flip_by": "stir.why_flip_by",
                   "flip_of": "stir.why_flip_of", "round_edge": "stir.why_round_edge",
                   "ripple_kind": "stir.why_ripple", "flip_in": "stir.why_area", "fit_way": "stir.why_fit_way",
                   "moves": "deform.why_pictures"}.get(key, "stir.why_shape")
            put(p["box"], tr(own), key in ("edge", "sets", "flip_of", "flip_in", "mirror", "flip_by"))
        put(self.area_box, off)
        put(self.tied_tick, tr("stir.why_area"))
        for key, (var, tick) in self.rounds.items():
            put(tick, tr("stir.why_area"))
        put(self.match, tr("stir.why_match"))
        put(self.to_shape, tr("stir.why_area"))
        for key, (var, tick) in self.area_ticks.items():
            put(tick, tr("stir.why_area"), key in ("reverse", "area_squeeze"))
        put(self.chop_tick, tr("deform.why_chop"))
        put(self.bend_colours_tick, tr("deform.why_bend_colours"))
        put(self.bulge_out_tick, tr("stir.why_bulge_out"))
        put(self.squeeze_tick, off, True)
        for _, tick in self.flips.values():
            put(tick, off, True)
        put(self.middle, tr("stir.why_middle"))
        put(self.reset, tr("stir.why_reset"))

    def _sync_pick_warn(self, tgts, sts, shape):
        app = self.app
        d = self.drawing
        if d and d["pick"] and app.sels:  # (a shape clicked while picking: its outline = the area; a selection
            # from anything else (Ctrl+Z / Ctrl+A / the Shapes list) picks nothing and is let go, hunt 11-04 1)
            if app.roll.left_down:
                self.after_idle(self.on_picked)
            else:
                self.after_idle(lambda: self.drawing and self.drawing["pick"] and app.select(None))
        lonely, single = app.recolour_trouble(tgts, [clean_recolour(t.get("recolour")) or {"mode": KEEP}
                                                     for t in tgts])
        # (a Shape tab bends the shape in every mode, with any colours: nothing to warn about)
        if shape:  # (user 2026-11-17: a circle round the Centre point stayed itself under Turn / Twist, unexpected)
            text = tr("stir.shape_same") if self.outline_kept(tgts, sts) else ""
        else:
            text = tr("stir.needs") if lonely else tr("stir.one") if single else ""
        if text != self.warn.cget("text"):
            self.warn.config(text=text)
            if text:
                self.warn.pack(anchor="w", fill="x", pady=(6, 0), after=self.hint)
            else:
                self.warn.pack_forget()
        app.roll.request_redraw()  # (the Centre point dots: roll_centre.py)

    def outline_kept(self, tgts, sts):
        """Whether the shown Shape tabs bend something (Turn / Twist / Bulge / a more bend) yet every selected shape's
        notes come out as without its Shape tabs (to 1/32 beat) (a circle round the Centre point under Turn / Twist). Shapes
        past OUTLINE_KEPT_MOST notes aren't checked (a second making of them)."""
        if not any(s["turn"] or s["twist"] or s["bulge"] or bends(s) for s in sts):
            return False
        return outline_kept_soon(self.app, self, tgts, lambda r, t: shape_tabs(r, t.get("off")))

    # ---- changes

    def set_stir(self, key, value, name=None, push=True):
        """Each selected shape's shown stir (its tab's) key = value (centre0 / centre1: one side of the Centre
        point); one undo step (push False: part of the step taken before). Size / Stretch only go to stirs with an
        area, Match the screen ("seen") only to stirs with a round tick on (hunt 11-04, like the area line's drag):
        the others are left exactly as they are (no stir padded in either)."""
        def change(st, sh):
            if key == "centre":  # (the Middle button)
                st["centre"] = [50.0, 50.0]
            elif key == "size_of":  # (the area stays as big as it is: only Size is counted the new way, hunt 11-05 8)
                k = self.shape_k(sh, st)
                before = size_scale(st, k)
                st["size_of"] = value
                st["reach"] = round(max(st["reach"] * before / size_scale(st, k), LEAST_REACH), 3)
            elif key in ("round", "spin"):  # (ticked: the piano roll's look right now, kept; zoom never changes it;
                # only for stirs that didn't have the tick: a half-ticked box keeps the others' look, hunt 11-04)
                if value and not st[key]:
                    st["seen"] = self.seen_now()
                st[key] = value
            elif key == "area":  # (None = Whole shape; an area on a whole-shape stir starts at the last size, Round
                # as seen / Stretch / look as last shown too, hunt 11-04)
                if value is None:
                    st["reach"] = None
                else:
                    if isinstance(value, dict):  # (a library drawing's own copy)
                        st["area"], st["shape"] = DRAWN, value
                    else:
                        st["area"], st["shape"] = value, None
                    if st["reach"] is None:
                        st["reach"] = self.reach_last
                        last = self.area_last
                        st["stretch"], st["stretch_up"] = last["stretch"], last.get("stretch_up", 100.0)
                        st["spot"] = last["spot"]
                        st["tilt"], st["skew"] = last.get("tilt", 0.0), last.get("skew", 0.0)
                        st.update({k: last[k] for k in AREA_KEPT if k in last})
                        if last["round"] and last["seen"]:
                            st["round"] = True
                            if not st["spin"]:  # (a look already used by the spin tick stays)
                                st["seen"] = last["seen"]
            elif key == "tied":  # (unticked: the area stays where it is now, on its own spot)
                if value:
                    st["spot"] = None
                elif not st["spot"]:
                    st["spot"] = list(st["centre"])
            elif key == "moves":  # (Bulge reaches past the box follows the new kind's default: on for Shape)
                from notes.shape_bend import can_bend
                if value == "shape" and sh is not None and not can_bend(sh):  # (a picture keeps its colour stir:
                    return st                                                  # hunt 2026-11-17)
                st["moves"], st["bulge_out"] = value, None
            elif key == "kaleido":  # (whole slices; 1 = off like 0)
                st["kaleido"] = int(round(value)) if round(value) >= 2 else 0
            elif key == "skew":  # (the box shows % of the area's height)
                st["skew"] = round(value / 100, 4)
            elif key.startswith("spot"):
                c = list(st["spot"])
                c[int(key[-1])] = value
                st["spot"] = c
            elif key.startswith("centre"):
                c = list(st["centre"])
                c[int(key[-1])] = value
                st["centre"] = c
            else:
                st[key] = value
            # (never past 200 % of the box, however Size is counted, hunt 11-05 8 + user 11-06; the shape's proportions only
            # looked up for the settings that change that limit)
            if st["reach"] is not None and key in ("reach", "area", "round", "spin", "seen", "size_of"):
                most = most_reach(st, self.shape_k(sh, st))  # (the roll's drags use the same rule)
                st["reach"] = min(st["reach"], round(most, 3))
            return st
        if self.drawing:  # (an area being drawn: the selection is the drawing, not the stirred shapes)
            return False
        self.area_kept = key == "area" and value is None  # (Whole shape: the look stays remembered, sync)
        only = {"reach": lambda st: st["reach"] is not None, "stretch": lambda st: st["reach"] is not None,
                "stretch_up": lambda st: st["reach"] is not None,
                "tied": lambda st: st["reach"] is not None, "tilt": lambda st: st["reach"] is not None,
                "skew": lambda st: st["reach"] is not None,
                **{k: lambda st: st["reach"] is not None for k in AREA_KEPT},
                "spot0": lambda st: st["reach"] is not None and st["spot"],
                "spot1": lambda st: st["reach"] is not None and st["spot"],
                "seen": lambda st: st["spin"] or (st["round"] and st["reach"] is not None)}.get(key)
        self.fresh = False
        i = self.tab
        return self.change_rc(
            lambda old, sh: with_stir(old, i, lambda st: change(st, sh)) if only is None or only(stir_at(old, i))
            else old, name or tr("stir.undo"), push)

    def shape_k(self, sh, st):
        """The Stir area's (kx, ky) on shape sh (its box as seen, Round as seen), (1, 1) without notes."""
        made = self.app.roll.stir_made(sh) if sh is not None else None
        return self.app.roll.area_k(made, st) if made else (1.0, 1.0)

    def on_turned(self, name, v, done):
        knob = {"turn": self.turn_knob, "twist": self.twist_knob, "bulge": self.bulge_knob}[name]
        if name == "bulge":  # (typed past the knob's end: the knob moves it from there, like Twist)
            if abs(self.bulge_real) > BULGE_KNOB and not self.zeroing:
                v = self.bulge_real + (v - self.bulge_at) / 100 * BULGE_KNOB
                v = round(max(-MOST_BULGE, min(MOST_BULGE, v)), 3)
            else:
                v = round(v / 100 * BULGE_KNOB, 3)
        elif name == "twist":
            if abs(self.twist_real) > TWIST_KNOB and not self.zeroing:
                # (typed past the knob's end: the knob moves it from there, no jump to its end, hunt 2026-11-02)
                v = self.twist_real + (v - self.twist_at) / 100 * TWIST_KNOB
                v = round(max(-MOST_TIGHT, min(MOST_TIGHT, v)), 3)
            else:
                v = round(v / 100 * TWIST_KNOB, 3)
        self.on_turn(knob, done, lambda: self.set_stir(name, v))

    def bulge_to_zero(self):
        self.zeroing = True
        try:
            self.bulge_knob.turn_to(0, True)
        finally:
            self.zeroing = False

    def twist_to_zero(self):
        self.zeroing = True
        try:
            self.twist_knob.turn_to(0, True)
        finally:
            self.zeroing = False

    def on_box(self, name):
        b = self.boxes[name]
        if b["var"].get() == b["shown"] or str(b["entry"].cget("state")) == "disabled":
            return
        try:
            v = round(calc(b["var"].get().strip().rstrip("%°")), 3)
            ok = b["lo"] <= v <= b["hi"]
        except ValueError:
            ok = False
        if not ok:
            b["var"].set(b["shown"])
            return bad(b["entry"])
        good(b["entry"])
        self.wheel = None
        b["shown"] = b["var"].get()
        self.set_stir(name, v)
        self.sync()

    def on_pick(self, key):
        p = self.picks[key]
        i = p["box"].current()
        unhighlight(p["box"])
        if i >= 0:
            self.wheel = None
            self.set_stir(key, p["choices"][i])
            self.sync()

    def seen_now(self):
        """Beats per key as the piano roll shows them now (a key is as tall as this many beats are wide)."""
        roll = self.app.roll
        return roll.sy / roll.sx if roll.sx and roll.sy else 1.0

    def on_round(self, key):
        self.wheel = None
        self.set_stir(key, bool(self.rounds[key][0].get()), tr("stir.undo_round"))
        self.sync()

    def on_match(self):
        """Match the screen: the round ticks take the piano roll's look right now (one undo step)."""
        self.wheel = None
        self.set_stir("seen", self.seen_now(), tr("stir.undo_match"))
        self.sync()

    def refresh_areas(self):
        """The Area dropdown's choices: Whole shape and the built-in areas, then the shape library's drawings (the
        built-in Circle / Square left out: the areas above are those exactly)."""
        top, saved, folders = library_choices()
        top = [n for n in top if shape_path(n) or n.lower() not in ("circle", "square")]
        self.library = top + saved + [n for _, _, names in folders for n in names]  # (the order shown)
        shown = self.area_box.get()
        set_names(self.area_box, [tr("stir.area_" + a) for a in self.areas] + [tr("stir.area_draw"),
                                                                                tr("stir.area_pick")], top + saved,
                  folders)
        self.area_box.set(shown)

    def on_area(self):
        i = name_index(self.area_box)
        unhighlight(self.area_box)
        if i < 0:
            return self.sync()
        self.wheel = None
        if i < len(self.areas):
            self.set_stir("area", self.areas[i] if i else None, tr("stir.undo_area"))
        elif i in (len(self.areas), len(self.areas) + 1):
            return self.on_draw(pick=i > len(self.areas))
        else:
            name = self.library[i - len(self.areas) - 2]
            shape = library_area(self.app, name)
            if shape is None:  # (only open lines, or the file can't be read: nothing to stir inside)
                self.app.status.config(text=tr("stir.area_no_inside", name=name))
                return self.sync()
            self.set_stir("area", shape, tr("stir.undo_area"))
        self.sync()

    def on_tied(self):
        self.wheel = None
        self.set_stir("tied", bool(self.tied.get()), tr("stir.undo_tied"))
        self.sync()

    def on_squeeze(self):
        self.wheel = None
        self.set_stir("squeeze", bool(self.squeeze.get()))
        self.sync()

    def on_flip(self, key):
        self.wheel = None
        self.set_stir(key, bool(self.flips[key][0].get()), tr("stir.undo_flip"))
        self.sync()

    def on_middle(self):
        """The shown stir's Centre point back to the middle (50 / 50), one undo step."""
        self.take_typing()
        self.wheel = None
        self.set_stir("centre", None, tr("stir.undo_centre"))
        self.sync()

    def on_reset(self):
        """The shown stir back to its start (one stir: no stir at all, as before stacking)."""
        if self.drawing:
            return
        self.wheel = None
        i = self.tab
        for b in self.boxes.values():  # (half-typed numbers thrown away: else they went in after Reset, hunt 11-06)
            if b["var"].get() != b["shown"]:
                b["var"].set(b["shown"])
                good(b["entry"])
        self.forget_area()  # (else picking an area after Reset brought the old slant / Size back, user 11-06)
        self.change_rc(
            lambda old, sh: reset_stir(old, i) if old and i < len(stirs_of(old)) else old,
            tr("stir.undo_reset"))
        self.sync()

    def take_typing(self):
        for name, b in self.boxes.items():
            if b["var"].get() != b["shown"]:
                self.on_box(name)

    # ---- Area "Draw one…" / "Pick a shape…" (PLAN C3, user 11-04; rebuilt after hunt C)

    def on_draw(self, pick=False):
        """Drawing an area (pick: picking a shape for it): the stirred shapes kept aside by their places, nothing
        selected, the window greyed. Drawing: Live shape OFF (user: confusing; strokes went into old shapes) and a
        drawing tool picked; every shape drawn from now on (it lands after the old ones) makes the area. Picking:
        the Select tool; a clicked shape lends its outline."""
        app = self.app
        tgts = list(self.targets())
        if not tgts or self.drawing:  # (picked again while drawing: nothing, hunt C 5)
            return self.sync()
        self.take_typing()
        idx = [i for i, s in enumerate(app.shapes) if any(s is t for t in tgts)]
        self.drawing = {"idx": idx, "tg": [app.shapes[i] for i in idx], "made": [], "made_at": [], "tab": self.tab,
                        "live": app.live.get(), "tool": app.tool.get(), "pick": pick}
        app.select(None)
        app.live.set(False)
        if pick:
            app.tool.set("select")
        elif app.tool.get() not in STROKE_TOOLS:
            app.tool.set(app.draw_tool if app.draw_tool in STROKE_TOOLS else "poly")
        self.draw_text.config(text=tr("stir.pick_hint" if pick else "stir.draw_hint"))
        if pick:
            self.draw_use.pack_forget()
        elif not self.draw_use.winfo_manager():
            self.draw_use.pack(side="left", before=self.draw_use.master.winfo_children()[-1])
        self.draw_bar.pack(anchor="w", fill="x", pady=(8, 0), after=self.tab_row)
        app.status.config(text=tr("stir.pick_status" if pick else "stir.draw_status"))
        self.sync()

    def end_draw(self, select=True):
        """Drawing an area over: Live shape and the tool as they were, the stirred shapes selected again (Cancel:
        the strokes stay, Ctrl+Z takes them back)."""
        d = self.drawing
        if not d:
            return
        self.follow()
        idx = set(d["idx"])
        self.drawing = None
        self.draw_bar.pack_forget()
        app = self.app
        app.live.set(d["live"])
        if app.tool.get() != d["tool"]:  # (the tool from before drawing: Select for the area's box)
            app.tool.set(d["tool"])
        if select and idx:
            app.select_many(idx, min(idx))
        self.sync()

    def on_draw_use(self):
        """Use as the area: every shape drawn since Draw one… (never one that was there before, hunt C 2) becomes
        the area; the strokes go."""
        app, d = self.app, self.drawing
        if not d:
            return
        app.roll.cancel_draft()  # (a stroke half made: finished first, it counts)
        self.follow()
        if len(d["idx"]) != len(d["tg"]) or not d["idx"]:  # (a stirred shape deleted meanwhile)
            app.status.config(text=tr("stir.draw_lost"))
            return self.end_draw()
        drawn = list(d["made_at"])
        if not drawn:
            app.status.config(text=tr("stir.draw_none"))
            return
        self.area_from([app.shapes[i] for i in drawn], drawn, "stir.draw_none", tr("stir.undo_drawn"))

    def on_picked(self):
        """A shape clicked while picking: its outline becomes the area, where it is; it stays as it is."""
        app, d = self.app, self.drawing
        if not d or not d["pick"] or not app.sels:
            return
        roll = app.roll
        i = getattr(roll, "grabbed", None)
        i = i if i in app.sels else min(app.sels)
        if (roll.drag or ("",))[0] == "move":  # (the click picks; it doesn't move the shape)
            roll.drag = None
        if i >= len(app.shapes):
            return app.select(None)
        # (the stirred shape itself may lend its own outline too, hunt 11-04 7)
        self.area_from([app.shapes[i]], (), "stir.pick_none", tr("stir.undo_picked"))

    def area_from(self, olds, drop, why, name):
        """The outline of shapes olds (several = one live shape, like Turn into live shape; open ends closed like
        Fill) becomes the stirred shapes' area where it is: its box turned into each one's middle / Size / Stretch /
        Angle (round as seen); shapes at places drop go (the drawn strokes); one undo step. Saved to the library too
        when ticked. why: the status text when it has no inside."""
        from notes.convert import to_live
        from notes.custom import drawing_in_box, fill_plan
        from notes.engine import cached_strokes
        app, d = self.app, self.drawing
        tgts, roll = self.targets(), app.roll
        try:
            sh = olds[0] if len(olds) == 1 and olds[0]["kind"] == "custom" and olds[0].get("strokes") else to_live(
                olds, [cached_strokes(s) for s in olds], app.defaults, app.custom_defaults, self.seen_now())
            held, _, box = drawing_in_box(sh)  # (the drawing as its shown box holds it, like saving it does)
            loops = [np.asarray(p, np.float64).reshape(-1, 2) for p in
                     fill_plan(app.new_custom(held, 0, 0, 1, 1))["polys"]]
        except (ValueError, KeyError, TypeError, IndexError, MemoryError):
            loops, box = [], None
        loops = [p for p in loops if len(p) >= 3]
        if box is not None:
            (b0, p0), (b1, p1), (b2, p2) = box
            wpx = math.hypot((b1 - b0) * roll.sx, (p1 - p0) * roll.sy)
            hpx = math.hypot((b2 - b0) * roll.sx, (p2 - p0) * roll.sy)
        if not loops or box is None or wpx < 1 or hpx < 1:
            app.status.config(text=tr(why))
            if d["pick"]:
                app.select(None)
            return
        total = sum(len(p) for p in loops)
        if total > MAKE_SHAPE_POINTS:
            k = -(-total // MAKE_SHAPE_POINTS)
            loops = [p[::k] for p in loops if len(p[::k]) >= 3]
        seen, i = self.seen_now(), d["tab"]
        loops = [p.tolist() for p in loops]
        shape = clean_area_shape({"name": "", "loops": loops, "aspect": wpx / hpx})
        puts = {}
        for t in tgts:
            made = roll.stir_made(t)
            if made is None:
                continue
            st = dict(stir_at(made[0], i), area=DRAWN, shape=shape, round=True, seen=seen, stretch_up=100.0)
            st["reach"] = st["reach"] or self.reach_last
            pcts = [centre_at(made[0], made[1], made[2], b * app.ppq, p) for b, p in box]
            got = area_from_box(st, *pcts, roll.area_k(made, st), keep="stretch")  # (Size = its height)
            if got is None:
                continue
            mid = got["middle"]
            own = st["spot"] or any(v < 0 or v > 100 for v in mid)  # (drawn past the box: its own spot, hunt C 7)
            lo, hi = SPOT_LEAST, SPOT_MOST
            middle = [round(min(max(v, lo), hi), 3) for v in mid]
            puts[id(t)] = dict(area=DRAWN, round=True, seen=seen,
                               reach=round(min(max(got["reach"], LEAST_REACH),
                                               most_reach(st, roll.area_k(made, st))), 3),
                               stretch=round(min(max(got["stretch"], LEAST_STRETCH), MOST_STRETCH), 3),
                               stretch_up=100.0,
                               tilt=round(got["tilt"], 3),  # (slant kept in its limit: past it, saving lost it)
                               skew=round(min(max(got["skew"], -MOST_SKEW), MOST_SKEW), 4),
                               **({"spot": middle} if own else {"centre": middle}))
        if not puts:  # (no stirred shape has notes: nothing would change, the strokes stay, hunt C 9)
            app.status.config(text=tr("stir.draw_no_notes"))
            return
        label = tr("stir.area_drawn")
        if self.draw_save.get():
            before = sh.get("name")
            app.save_to_library(sh)
            if sh.get("name") != before:
                label = sh["name"]
        elif d["pick"]:
            label = app.shape_label(olds[0])
        shape = clean_area_shape({"name": label, "loops": loops, "aspect": wpx / hpx})
        app.push_undo(name=name)
        app.select(None)  # (before the strokes go: nothing may point at them)
        for j in sorted(drop, reverse=True):
            del app.shapes[j]
        self.end_draw()
        self.change_rc(lambda old, s: with_stir(old, i, lambda st: dict(st, shape=shape, **puts[id(s)]))
                            if id(s) in puts else old, None, False)
        app.shapes_changed()
        self.sync()

    def on_to_shape(self):
        """Area to a shape: each stirred shape's area (the shown tab's) put on the piano roll as a drawn custom shape
        where the area is (its box = the area's box); one undo step, the new shapes selected."""
        from notes.recolour import area_outlines
        app, roll = self.app, self.app.roll
        if self.drawing:
            return
        self.take_typing()
        new = []
        for t in self.targets():
            made = roll.stir_made(t)
            st = self.shown_stir(made[0]) if made else None
            if not st or st["reach"] is None:
                continue
            box = roll.area_box(made, least=0)
            if not box:
                continue
            frame = box[0]
            if st["area"] == DRAWN and st["shape"]:
                loops, aspect, label = st["shape"]["loops"], st["shape"]["aspect"], st["shape"]["name"]
            else:  # (a built-in area: its outline, in its own box)
                lines = area_outlines(dict(st, tilt=0.0, skew=0.0, stretch=100.0, stretch_up=100.0), 72)
                loops = [[[(x + 1) / 2, (y + 1) / 2] for x, y in zip(*ln)] for ln in lines]
                aspect, label = 1.0, tr("stir.area_" + st["area"])
            strokes = [{"kind": "poly", "pts": [list(map(float, p)) for p in lp] + [list(map(float, lp[0]))]}
                       for lp in loops]
            sh = app.new_custom(strokes, 0, 0, 1, 1, drawn=aspect)
            sh["pts"] = [list(map(float, p)) for p in frame]
            sh["name"] = label or tr("stir.area_drawn")
            new.append(sh)
        if not new:
            return
        roll.cancel_draft()
        app.push_undo(name=tr("stir.undo_to_shape"))
        app.shapes.extend(new)
        n = len(app.shapes)
        app.select_many(set(range(n - len(new), n)), n - len(new))
        app.shapes_changed()
        self.sync()

    def close(self):
        if self.drawing:
            self.end_draw()
        if self.hold:
            self.call_off(self.hold)
        self.take_typing()
        setattr(self.app, self.ATTR, None)
        self.app.colour_edit_leave("stir")  # (a Stir's later colour steps worked out again, PLAN.md stage C)
        self.app.colour_window_closed()  # (quick Stir changes' kept work: only while a window needs it, hunt 11-07)
        roll = self.app.roll
        if (roll.drag or ("",))[0] == "rccentre":  # (a Centre point dot held: let go, what it moved kept)
            roll.drag = None
        self.destroy()
        self.app.roll.focus_set()
        self.app.roll.request_redraw()


def stir_editor(cls):
    """The Stir window changing the user's DEFAULT only (Settings → User set defaults; like
    default_pin.default_editor): one tab on a stand-in line no one sees (no shape, selection or undo step touched),
    "+" / × / drawing or picking an area / Area to a shape / Match the screen do nothing; OK saves, Close changes
    nothing."""
    class Editor(cls):
        ATTR = cls.ATTR + "_defaults"
        editing_default = True

        def __init__(self, app, done=None):
            self.done = done
            self.fake = cls.stand_in()
            mine = self.saved_default()
            if mine:
                self.fake["recolour"] = with_stir(None, 0, lambda st: dict(st, **mine))
            super().__init__(app)
            self.title(tr("defaults.edit_title", name=cls.default_title()))
            ttk.Button(self.bottom_row, text=tr("range_window.ok"), command=self.ok).pack(side="right", padx=(0, 6),
                                                                                        before=self.close_button)
            self.close_button.config(command=self.cancel)
            self.protocol("WM_DELETE_WINDOW", self.cancel)
            self.bind("<Escape>", lambda e: self.cancel())
            self.tidy_editor()

        def targets(self):
            return [self.fake]

        def pin_row(self, row):
            """(no pin here: OK is what saves)"""

        def change_rc(self, change, name, push=True, own_order=False):
            old = clean_recolour(self.fake.get("recolour"))
            new = change(old, self.fake)
            new = clean_recolour(new) if new else None
            if new == old:
                return False
            if new:
                self.fake["recolour"] = new
            else:
                self.fake.pop("recolour", None)
            self.sync()
            return True

        def on_add(self):
            """(one tab: the default)"""

        def on_drop(self):
            """(the tab stays)"""

        def on_draw(self, pick=False):
            """(nothing drawn on the piano roll here)"""

        def on_to_shape(self):
            """(no shape made here)"""

        def on_match(self):
            """(no screen look here)"""

        def sync(self):
            super().sync()
            self.what.config(text="")
            for b in (self.tab_add, self.to_shape, self.match, self.middle):
                b.state(["disabled"])
                greyed_why(b, tr("deform.why_default_shape"))
            for k in ("centre0", "centre1", "spot0", "spot1"):  # (placed on the piano roll: never in a default)
                self.boxes[k]["entry"].config(state="disabled")
                greyed_why(self.boxes[k]["entry"], tr("deform.why_default_shape"))
            self.warn.pack_forget()  # (Channels / colours: about real shapes)

        def ok(self):
            self.take_typing()
            self.save_default()
            self.cancel()

        def cancel(self):
            if self.hold:
                self.call_off(self.hold)
            setattr(self.app, self.ATTR, None)
            self.destroy()
    Editor.__name__ = cls.__name__ + "Default"
    return Editor


def outline_kept(app, tgts, has):
    """Whether every selected shape tgts with a Shape step (has(its recolour, it): Stir tabs / the Warp set to Shape)
    makes the same notes as without its Shape steps (to 1/32 beat): the bend leaves the outline as it was (the
    orange line in the Stir / Warp window). Shapes past OUTLINE_KEPT_MOST notes aren't checked. Shapes whose notes
    are CUT where bent (pastes, Cut notes where bent) aren't either: no outline to keep, and it made all their notes
    on the window's thread (2.6 M at Twist 50: 1.4 s a change before the background thread began; user 2026-11-17)."""
    pairs = outline_pairs(tgts, has)
    if pairs is None:
        return False
    seen = False
    for t, bare in pairs:
        notes = app.notes_of(t)
        if len(notes) > OUTLINE_KEPT_MOST:
            return False
        plain = app.notes_of(bare)
        if len(plain) != len(notes):
            return False
        a, b = np.asarray(notes)[:, :3], np.asarray(plain)[:, :3]
        a, b = a[np.lexsort((a[:, 0], a[:, 2]))], b[np.lexsort((b[:, 0], b[:, 2]))]  # (by key, then start)
        # (same rows, each end within 1/32 beat: a bent curve is fitted again, a few ticks off)
        if (a[:, 2] != b[:, 2]).any() or np.abs(a[:, :2] - b[:, :2]).max(initial=0) > max(app.ppq // 32, 1):
            return False
        seen = True
    return seen


def outline_pairs(tgts, has):
    """(shape, the same without its Shape steps) for outline_kept's shapes; None = no answer but False (notes cut
    where bent)."""
    from notes.shape_bend import cuts_notes
    out = []
    for t in tgts:
        r = t.get("recolour")
        if not isinstance(r, dict) or not has(r, t):
            continue
        if cuts_notes(r, t):
            return None
        rest = colour_part(r)
        out.append((t, dict(t, recolour=rest) if rest else without_recolour(t)))
    return out


def outline_kept_soon(app, win, tgts, has):
    """outline_kept for a window's orange line without making notes on the window's thread (Stir / Warp / Liquify
    sync): the answer when the notes are remembered; else the line as it was, the notes made in the background
    (after the ones being made after an edit), then win.sync() once more."""
    pairs = outline_pairs(tgts, has)
    if not pairs:
        win._outline_same = False
        return False
    need = [s for p in pairs for s in p]
    if all(app.remembered_count(s) is not None for s in need):
        win._outline_same = outline_kept(app, tgts, has)
        return win._outline_same
    keys = tuple(app.notes_cache_key(s)[2] for s in need)
    if getattr(win, "_outline_tried", None) == keys:  # (made once and still not remembered: no loop)
        return False
    win._outline_tried = keys

    def again():
        if win.winfo_exists():
            win.sync()
    app.after_notes(lambda: app.notes_soon(need, again, "outline"))
    return getattr(win, "_outline_same", False)


def open_stir(app):
    if open_or_lift(app, "stir_window", lambda: StirWindow(app)):
        app.tips.show("stir", wait=True)  # (the first time: what it does, Help → Stir)
