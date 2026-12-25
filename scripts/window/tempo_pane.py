"""
The Tempo pane under the piano roll (below the velocity pane when both are shown): the project's tempo line
(notes/tempo.py) on a doubling scale, sharing the piano roll's time axis.

Tools in the bar (user 2026-10-21): Select (a toggle: off = the pencil), then Linear / Curve / Formula (pencil
kinds; none pressed = plain points). Pencil: a click adds a point (held, it follows the mouse), a drag on a point /
catch-up line moves it; Linear / Curve / Formula drag a part from the press to the let-go (points between are
replaced). Select: click picks a point / catch-up line / part, a box picks many, dragging moves what's picked (time
snaps to the grid, BPM to the BPM snap; Shift free). Double-click a point: type its BPM. Right-click a point / line:
delete it (all picked ones when it's picked); elsewhere a menu: Add catch-up BPM here. A catch-up line starts the
catch-up, which ends at the next point; picked, the bar shows its shape and the BPM it works out (red when it
can't). The wheel over the numbers on the left zooms up / down (Shift scrolls), dragging them scrolls; elsewhere the
wheel works as on the piano roll.
"""

import bisect
import copy
import json
import math
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import numpy as np

from files.colours import BLACK, WHITE, mix
from files.lang import tr, trn
from files.mathexpr import calc, calc_int, fmt
from files.midi_read import MidiError
from files.system import double_click_ms
from notes.tempo import (BEND, CATCH_BEND, CURVES, EVERY, FORMULA, MAX_BPM, MIN_BPM, SCALES, SHAPES, bend_of, bpm_at,
                         bpm_text, clamp_bpm, curve, drawn_bpm, drawn_from, drop_loose, end_point, formula_fn,
                         catch_get, catch_set, heard_before, heard_line, heard_of, keep_off, keep_points, keep_runs, keeps, on_beat,
                         layout, plans, set_bend, shift_heard, shown_bpm, split_at, step_edges, stretches,
                         swap_part, tempo_key, tempo_text)
from notes.tempo import changed as tempo_edited, keep_heard, far_beat, hold as hold_tempo, version as tempo_version
from notes.tempo import catch_step, own_step, set_heard, set_step, stamp_steps, step_of
from notes.loaded import file_tempos
from notes.loaded_shown import anchors_shown, map_key
from notes import loaded_map
from notes.meter import bar_beat_tick, from_bar_beat_tick, sigs_of
from notes.tempo_file import FileTempo, limit_spots, loaded_part, sorted_union
from roll.roll_draw import screen_lines
from roll.zoombar import add_zoom_bars
from roll.roll_shared import (ALT, BOX_STILL, CTRL, PENCIL_CURSOR, SELECT_CURSOR, SHIFT, bind_double_right, draw_boxes,
                              grab_while_panning,
                              recheck_pointer, set_cursor)
from window.widgets import bind_double
from window import look, sizing
from window.notes_wait import stale_ok
from window.canvas_keep import KeepsItems
from window.conductor_marks import ROW, ConductorMarks
from window.rebar_marks import RebarMarks
from window.melody_window import open_melody
from window.widgets import REDO_KEYS, UNDO_KEYS, Scrub, ShortLabel, Tooltip, centre_over, long_line, unit_word

BPM_SNAPS = (0, 0.1, 1, 5, 10)  # 0 = off
NICE = (0.01, 0.05, 0.1, 0.5, 1, 5, 10, 50, 100, 500, 1000, 5000, 10000, 50000, 100000, 500000, 1000000, 5000000,
        10000000)  # Steps of the left numbers when zoomed.
LABEL_GAP = 15  # px between two left numbers, scaled with the window.
DOUBLE_MS = double_click_ms()  # ms: the system's double-click time.
MENU_CLICK_S = 0.25  # Windows: a press this soon after a menu closed is the click that closed it.
OFF_CLICK_S = 0.5  # A press this soon on the same out-of-view arrow is its double-click's second.
AREA_SHADE = 0.08  # How far tick lines on a coloured area move toward black (white in dark look), at full strength.
KEEP_SHADE = 0.14  # Keep timing parts' purple (user 2026-10-24: 0.08 was too faint there).


def area_shade(colour, by):
    """Tick line colour on a coloured area: darker (lighter in dark look); by = how strong (user 2026-10-24)."""
    k = (KEEP_SHADE if colour == look.TEMPO_KEEP_BG else AREA_SHADE) * by
    return mix(colour, WHITE if look.DARK else BLACK, k)


def ids(items):
    """Set of the ids of items, for fast membership tests."""
    return {id(it) for it in items}


def ask_domino(parent, n, notes, marks=False):
    """Ask how to paste Domino tempo changes: returns "replace", "add", "notes" or None. notes: offer the notes-only
    choice; marks: also ask about time / key signatures."""
    win = tk.Toplevel(parent)
    win.withdraw()
    win.title(tr("tempo.domino_title"))
    win.resizable(False, False)
    win.transient(parent.winfo_toplevel())
    body = ttk.Frame(win, padding=(14, 14, 14, 8))
    body.pack(fill="both", expand=True)
    ttk.Label(body, image="::tk::icons::question").grid(row=0, column=0, sticky="n", padx=(0, 12))
    text = (tr("tempo.domino_ask_marks") if marks else trn("tempo.domino_ask", n, n=n)) + "\n\n" + tr(
        "tempo.domino_how") + (
        "\n" + tr("tempo.domino_how_notes") if notes else "")
    ttk.Label(body, text=text, wraplength=440, justify="left").grid(row=0, column=1, sticky="w")
    btns = ttk.Frame(win, padding=(14, 4, 14, 12))
    btns.pack(fill="x")
    answer = [None]

    def close(how):
        answer[0] = how
        win.destroy()
    ttk.Button(btns, text=tr("tempo.domino_cancel"), command=lambda: close(None)).pack(side="right")
    if notes:
        ttk.Button(btns, text=tr("tempo.domino_notes"), command=lambda: close("notes")).pack(side="right", padx=(0, 6))
    ttk.Button(btns, text=tr("tempo.domino_add"), command=lambda: close("add")).pack(side="right", padx=(0, 6))
    first = ttk.Button(btns, text=tr("tempo.domino_replace"), command=lambda: close("replace"))
    first.pack(side="right", padx=(0, 6))
    win.bind("<Return>", lambda e: e.widget.invoke() if isinstance(e.widget, ttk.Button) else close("replace"))
    win.bind("<Escape>", lambda e: close(None))
    win.protocol("WM_DELETE_WINDOW", lambda: close(None))
    from window.widgets import remember_place
    centre_over(win, parent.winfo_toplevel())
    remember_place(win, "domino_tempo")
    win.deiconify()
    old = win.grab_current()
    win.grab_set()
    first.focus_set()
    win.wait_window()
    from window.big_ask import give_back
    give_back(old)
    return answer[0]


def joined(spans):
    """Sorted (first, last beat) spans; touching or overlapping ones joined (a shared edge used to lose a jump)."""
    out = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1] + 1e-9:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


DENSE_WAIT_MS = 300  # ms of calm after the tempo / notes stop changing, before Keep timing notes are worked out.
DENSE_POLL_MS = 40  # ms between looks at the worker thread until it is done.
DENSE_THREAD_FROM = 1 << 20  # Work size (note ticks + CC + beats) from which the work runs on a thread.
REBAR_KINDS = ("rebar_dense", "rebar_cc", "rebar_round")  # Spot kinds TempoPane.rebar_marks shows (Change visual time
# signature's spots).
LIMIT_JOIN = 12  # px: limit spots closer than this on screen share one band and one text.
DRAWS = {"line": "line", "formula": "formula"}  # Pencil kind -> curve a drawn part gets (bent by its handle).


def part_kind(p, scale):
    """What a new point's part takes from part p (None: before the first point); its own Interval, not its offset."""
    if p is None:
        return ["hold", "", scale, False, list(BEND)]
    step = own_step(p)
    return [p[2], p[3], p[4], keeps(p), list(bend_of(p))] + (
        [copy.deepcopy(p[7]) if heard_of(p) else None, step[0]] if step else
        [copy.deepcopy(p[7])] if heard_of(p) else [])


KEEP_HOW = ("off", "audio", "visual")  # Dropdown values for a part's Keep timing (user's names: Keep the audio / the
# visual).


def keep_how(p):
    if not keeps(p):
        return "off"
    h = heard_of(p)
    return "visual" if h and h.get("visual") else "audio"


class TempoBox(ttk.Frame):
    """Tempo pane controls: the bar, then the picked row and the hint."""

    def __init__(self, parent, app, scale):
        super().__init__(parent)
        self.app = app
        bar = self.bar = ttk.Frame(self, padding=(2, 2))
        bar.pack(fill="x")
        ttk.Label(bar, text=tr("tempo.tempo")).pack(side="left", padx=(2, 4))
        # Exact BPM at the play line (user 2026-10-22); heard tempo in purple brackets after it, only in Keep timing
        # parts (user 2026-10-24). Fixed-width box: playing never moves the tools after it.
        nums = self.play_box = ttk.Frame(bar)
        nums.pack(side="left", padx=(0, 4))
        self.play_bpm = ttk.Label(nums, text="", foreground=look.INFO)
        self.play_bpm.pack(side="left")
        Tooltip(self.play_bpm, tr("tempo.play_bpm_tip"))
        self.play_heard = ttk.Label(nums, text="", foreground=look.TEMPO_KEEP)
        self.play_heard.pack(side="left", padx=(4, 0))
        Tooltip(self.play_heard, tr("tempo.play_heard_tip"))
        most = f"{60_000_000:,.2f}"
        font = tkfont.Font(root=self, font=ttk.Style(self).lookup("TLabel", "font") or "TkDefaultFont")
        nums.configure(width=font.measure(f"{most} ({most})") + 8, height=self.play_bpm.winfo_reqheight())
        nums.pack_propagate(False)
        # One tool is always down (user 2026-10-22): Line's click adds a point; no pencil-only mode.
        self.tool = tk.StringVar(value="line")
        self.last_pencil = "line"  # Last pencil tool; double right-click toggles Select with it.
        self.tool_vars = {}
        for key, label in (("select", tr("app.select")), (None, None), ("line", tr("tempo.line_tool")),
                           ("formula", tr("app.formula"))):
            if key is None:
                ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=5)
                continue
            var = self.tool_vars[key] = tk.BooleanVar(value=key == "line")
            ttk.Checkbutton(bar, text=label, variable=var, style="Toolbutton", takefocus=False,
                            command=lambda k=key: self.pick_tool(k)).pack(side="left", padx=1)
        # Which line the tools draw: two buttons only (user 2026-10-24); no key, Tab is the track list's.
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=5)
        ttk.Label(bar, text=tr("tempo.draw")).pack(side="left", padx=(0, 4))
        self.mode = "visual"
        self.mode_vars, self.mode_btns = {}, {}
        for key in ("visual", "heard"):
            var = self.mode_vars[key] = tk.BooleanVar(value=key == "visual")
            b = self.mode_btns[key] = ttk.Checkbutton(bar, text=tr("tempo.draw_" + key), variable=var,
                                                      style="Toolbutton", takefocus=False,
                                                      command=lambda k=key: self.set_mode(k))
            b.pack(side="left", padx=1)
            Tooltip(b, tr("tempo.draw_%s_tip" % key))
        lb = ttk.Label(bar, text=tr("tempo.every"))
        lb.pack(side="left", padx=(10, 0))
        self.every_var = tk.StringVar(value=str(EVERY))
        self.every_box = ttk.Entry(bar, textvariable=self.every_var, width=6)
        self.every_box.pack(side="left", padx=(4, 0))
        self.every_box.bind("<Return>", lambda e: (self.typed_every(), app.roll.focus_set()))
        self.every_box.bind("<FocusOut>", lambda e: self.left_box(self.typed_every))
        unit_word(ttk.Label(bar), self.every_var, "unit.ticks").pack(side="left", padx=(2, 0))
        for w in (lb, self.every_box):
            Tooltip(w, tr("tempo.every_tip"))
        # Scrub like every number box: drag the word, Up / Down or the wheel (user 2026-10-22).
        Scrub(app, [(self.every_box, self.every_var, self.typed_every)], (1, 10, 1), 1, 65535, label=lb)
        ttk.Label(bar, text=tr("tempo.bpm_snap")).pack(side="left", padx=(10, 0))
        self.snap = ttk.Combobox(bar, state="readonly", width=5,
                                 values=[tr("tempo.off") if s == 0 else fmt(s) for s in BPM_SNAPS])
        self.snap.current(BPM_SNAPS.index(1))
        self.snap.pack(side="left", padx=(4, 10))
        self.snap.bind("<<ComboboxSelected>>", lambda e: app.roll.focus_set())
        self.bars_var = tk.BooleanVar(value=True)
        b = ttk.Checkbutton(bar, text=tr("tempo.bars"), variable=self.bars_var, takefocus=False,
                            command=self.picked_bars)
        b.pack(side="left", padx=(0, 10))
        Tooltip(b, tr("tempo.bars_tip"))
        # Second row: the one picked row, and the hint.
        row2 = self.row2 = ttk.Frame(self, padding=(2, 0, 2, 2))
        row2.pack(fill="x")
        tall = max(self.every_box.winfo_reqheight(), self.snap.winfo_reqheight())
        self.tall = ttk.Frame(row2, width=1, height=tall)  # Keeps the row's height when nothing is picked.
        self.tall.pack(side="left")
        self.point_row = row = ttk.Frame(row2)
        lb = ttk.Label(row, text=tr("tempo.bpm"))
        lb.pack(side="left")
        self.bpm_var = tk.StringVar()
        self.bpm_box = ttk.Entry(row, textvariable=self.bpm_var, width=10)
        self.bpm_box.pack(side="left", padx=(4, 0))
        self.bpm_box.bind("<Return>", lambda e: (self.typed_bpm(), app.roll.focus_set()))
        self.bpm_box.bind("<FocusOut>", lambda e: self.left_box(self.typed_bpm))
        self.bpm_box.bind("<FocusIn>", lambda e: self.typing_for())
        # Scrub like every number box (user 2026-10-22); several BPMs: from the first.
        sc = Scrub(app, [(self.bpm_box, self.bpm_var, self.scrubbed_bpm)], (1, 10, 0.01), MIN_BPM, MAX_BPM, label=lb)
        sc.read = lambda text: calc(str(text).replace(",", ""))  # Blank: the first point's own number.
        # Several points picked: Keep timing for each part they start (user 2026-10-24).
        self.keeps_label = ttk.Label(row, text=tr("tempo.keep"))
        self.keeps_box = ttk.Combobox(row, state="readonly", width=15,
                                      values=[tr("tempo.keep_" + k) for k in KEEP_HOW])
        self.keeps_box.bind("<<ComboboxSelected>>", lambda e: self.picked_keeps())
        for w in (self.keeps_label, self.keeps_box):
            Tooltip(w, tr("tempo.keeps_tip"))
        self.part_row = row = ttk.Frame(row2)
        ttk.Label(row, text=tr("tempo.curve")).pack(side="left")
        self.curve = ttk.Combobox(row, state="readonly", width=20, values=[tr("tempo.curve_" + k) for k in CURVES])
        self.curve.pack(side="left", padx=(4, 0))
        self.curve.bind("<<ComboboxSelected>>", lambda e: self.picked_curve())
        self.scale_box = ttk.Combobox(row, state="readonly", width=12, values=[tr("tempo.scale_" + k) for k in SCALES])
        self.scale_box.pack(side="left", padx=(4, 0))
        self.scale_box.bind("<<ComboboxSelected>>", lambda e: self.picked_scale())
        Tooltip(self.scale_box, tr("tempo.scale_tip"))
        # Keep timing: Off / audio / visual (user 2026-10-24); switching swaps the lines.
        self.keep_label = ttk.Label(row, text=tr("tempo.keep"))
        self.keep_label.pack(side="left", padx=(8, 0))
        self.keep_box = ttk.Combobox(row, state="readonly", width=15,
                                     values=[tr("tempo.keep_" + k) for k in KEEP_HOW])
        self.keep_box.pack(side="left", padx=(4, 0))
        self.keep_box.bind("<<ComboboxSelected>>", lambda e: self.picked_keep())
        for w in (self.keep_label, self.keep_box):
            Tooltip(w, tr("tempo.keep_tip"))
        self.draw_scale = "lin"  # Scale for new drawn parts (the last one picked).
        self.catch_row = row = ttk.Frame(row2)
        ttk.Label(row, text=tr("tempo.catch")).pack(side="left")
        self.shape = ttk.Combobox(row, state="readonly", width=12, values=[tr("tempo.shape_" + k) for k in SHAPES])
        self.shape.pack(side="left", padx=(4, 0))
        self.shape.bind("<<ComboboxSelected>>", lambda e: self.picked_shape())
        self.wheeled = False  # Drawn picked by wheel: its window doesn't open by itself (as Speed: Custom).
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):  # Runs before the dropdown's own wheel step.
            self.shape.bind(seq, lambda e: self.wheel_pick(), add="+")
        self.graph_button = ttk.Button(row, text=tr("path.graph"), command=self.open_graph)  # Shown for Drawn catch-ups
        # only.
        self.graph_window = None  # The drawn catch-up's window while open (catch_graph.py).
        self.fit_tall()
        self.formula_var = tk.StringVar()
        self.formula_box = ttk.Entry(row2, textvariable=self.formula_var, width=16)
        self.formula_box.bind("<Return>", lambda e: self.typed_formula())
        self.formula_box.bind("<FocusOut>", lambda e: self.left_box(self.typed_formula))
        self.formula_box.bind("<FocusIn>", lambda e: self.typing_for(formula=True))
        self._typed_for = None  # What the BPM / Formula box types into: what was picked when clicked.
        self._committed = False
        self.formula_tip = Tooltip(self.formula_box, "")
        self.draw_formula = FORMULA
        self.result = ttk.Label(row2, text="", font=look.font(9))
        fit = ttk.Button(bar, text=tr("tempo.fit"), command=lambda: (self.pane.fit_view(), app.roll.focus_set()))
        fit.pack(side="right", padx=(6, 2))
        Tooltip(fit, tr("tempo.fit_tip"))
        self.graph = ttk.Combobox(bar, state="readonly", width=11, values=[tr("tempo.scale_" + k) for k in SCALES])
        self.graph.current(0)
        self.graph.pack(side="right")
        self.graph.bind("<<ComboboxSelected>>", lambda e: (self.pane.set_scale(self.graph.current() == 1),
                                                           app.roll.focus_set()))
        lb = ttk.Label(bar, text=tr("tempo.graph"))
        lb.pack(side="right", padx=(6, 4))
        for w in (lb, self.graph):
            Tooltip(w, tr("tempo.graph_tip"))
        self.hint = ShortLabel(row2, least=8, text=tr("tempo.hint_draw"), foreground=look.HINT, font=look.font(8))
        self.hint.pack(side="left", fill="x", expand=True, padx=(2, 0))
        holder = tk.Frame(self)
        holder.pack(fill="both", expand=True)
        self.pane = TempoPane(holder, self, app, scale)
        add_zoom_bars(holder, self.pane, axes=(False,), up="bpm")  # Up / down only: time is the piano roll's.
        self._shown = None

    def pick_tool(self, key):
        """Pressed tool goes down (others up); pressing it again keeps it down."""
        for k, var in self.tool_vars.items():
            var.set(k == key)
        self.tool.set(key)
        if self.tool.get() != "select":
            self.last_pencil = self.tool.get()
        self.pane.confirm()  # Finish the line just drawn.
        self.pane.placing = None  # Cancel adding a catch-up.
        self.pick_tool_hint()
        self.pane.drag = None
        self.sync()
        self.pane.request_redraw()
        self.app.roll.focus_set()

    def toggle_select(self):
        """Double right-click: switch between Select and the last pencil (Line or Formula)."""
        self.pick_tool(self.last_pencil if self.tool.get() == "select" else "select")

    def tool_hint_key(self):
        return "tempo.hint_" + ("draw" if self.tool.get() in DRAWS else self.tool.get())

    def pick_tool_hint(self, spot=None):
        """Hint line for the spot under the mouse: its tempo.hint_ suffix (e.g. "on_band"), or (suffix, places); else
        for the picked tool."""
        spot, places = spot if isinstance(spot, tuple) else (spot, {})  # spot may be (key, places), e.g. ("on_ramp",
        # {"n": 36}).
        key = "tempo.hint_" + spot if spot else self.tool_hint_key()
        mark = (key, tuple(sorted(places.items())))
        if spot is None or getattr(self, "_hint_mark", None) != mark:  # Mouse moves: only when the hint changes.
            self._hint_key, self._hint_mark = key, mark
            self.hint.config(text=tr(key, **places))

    # ------------------------------------------------------------ the bar follows what's picked

    def sync(self):
        """Show the row for what's picked and fill its values; call after every change."""
        pane, tempo = self.pane, self.pane.ed()
        pick = pane.picked()
        kind = pick[0] if pick else None
        rows = {"point": [self.point_row], "part": [self.part_row]}.get(kind, [])
        j = pane.bar_catch()  # Catch-up row: picked, in the Select box beside the points, or at the play line.
        formula = False
        mine = self.focus_get() if not getattr(self, "_rewrite", False) else None  # The box being typed in, if any.
        self._rewrite = False
        if kind == "point":
            if mine is not self.bpm_box:
                self.sync_bpm([tempo["points"][i] for i in pick[1]])
            many = self.mode == "visual" and len(pick[1]) > 1
            if many != bool(self.keeps_box.winfo_manager()):
                for w in (self.keeps_label, self.keeps_box):
                    w.pack(side="left", padx=(8 if w is self.keeps_label else 4, 0)) if many else w.pack_forget()
            if many:
                hows = {keep_how(tempo["points"][i]) for i in pick[1][:-1]}
                self.keeps_box.set(tr("tempo.keep_" + hows.pop()) if len(hows) == 1 else "")
        elif kind == "part":
            p = tempo["points"][pick[1]]
            last = pick[1] == len(tempo["points"]) - 1  # After the last point: it holds on; only Keep timing applies.
            self.curve.current(CURVES.index(p[2]))
            self.curve.state(["disabled"] if last else ["!disabled"])
            self.scale_box.current(SCALES.index(p[4]))
            self.scale_box.state(["disabled"] if p[2] == "hold" or last else ["!disabled"])
            heard = self.mode == "heard"  # A heard line's parts have no Keep timing of their own.
            if heard != (not self.keep_box.winfo_manager()):
                for w in (self.keep_label, self.keep_box):
                    w.pack_forget() if heard else w.pack(side="left", padx=(8 if w is self.keep_label else 4, 0))
            if not heard:
                self.keep_box.current(KEEP_HOW.index(keep_how(p)))
            formula = p[2] == "formula"
            text, tip = p[3] or FORMULA, tr("tempo.formula_tip")
        if j is not None:
            rows.append(self.catch_row)
            c = tempo["catch"][j]
            self.shape.current(SHAPES.index(c[1]))
            drawn = c[1] == "drawn"
            if drawn != bool(self.graph_button.winfo_manager()):
                self.graph_button.pack(side="left", padx=(4, 0)) if drawn else self.graph_button.pack_forget()
            formula = c[1] == "formula" and pick is not None  # The play line's row never shows the box.
            text, tip = c[2] or FORMULA, tr("tempo.catch_formula_tip")
        if not formula and kind is None and self.tool.get() == "formula":
            formula, text, tip = True, self.draw_formula, tr("tempo.formula_tip")
        if formula:
            if mine is not self.formula_box:
                self.formula_var.set(text)
            self.formula_tip.set_text(tip)
            rows.append(self.formula_box)
        if j is not None:
            res, bad = pane.catch_result(j)
            self.result.config(text=res, foreground=look.ERROR if bad else look.TEMPO_CATCH)
            rows.append(self.result)
        if mine is not self.every_box:
            self.every_var.set(self.every_shown())
        self.bars_var.set(self.app.tempo.get("bars", True))
        can = bool(keep_runs(self.app.tempo))  # Heard tempo only while some part keeps timing.
        self.mode_btns["heard"].state(["!disabled"] if can else ["disabled"])
        if self.mode == "heard" and not can:
            return self.set_mode("visual")
        if self.graph_window:
            self.graph_window.sync()
        shown = tuple(map(str, rows))
        if shown != self._shown:  # Repack only when the shown rows change (no flashing while dragging).
            self.fit_tall()
            for w in (self.point_row, self.part_row, self.catch_row, self.formula_box, self.result):
                w.pack_forget()
            for w in rows:
                w.pack(side="left", padx=(0, 8), before=self.hint)
            self._shown = shown

    def forget_typing(self):
        """Undo, redo or a History jump: boxes show the line as it is; text typed in them is dropped."""
        self._typed_for = None
        self._committed = False
        self._rewrite = True

    def fit_tall(self):
        """Second row as tall as its tallest box or button (user 2026-10-24: the Graph button made the pane jump);
        measured again when rows change."""
        h = max(w.winfo_reqheight() for w in (self.every_box, self.snap, self.bpm_box, self.keeps_box, self.curve,
                                              self.shape, self.graph_button))
        if int(self.tall.cget("height")) != h:
            self.tall.configure(height=h)

    def bpm_snap(self):
        return BPM_SNAPS[max(0, self.snap.current())]

    def typing_for(self, formula=False):
        """A box clicked: typing goes to what's picked now. formula: the Formula box; with points picked it takes the
        catch-up the bar shows."""
        pick = self.pane.picked()
        tempo = self.pane.ed()
        j = self.pane.bar_catch() if formula and pick and pick[0] == "point" else None
        if j is not None:
            self._typed_for = ("catch", tempo["catch"][j])
        elif pick and pick[0] == "point":
            self._typed_for = ("point", [tempo["points"][i] for i in pick[1]])
        elif pick:
            self._typed_for = (pick[0], tempo["points" if pick[0] == "part" else "catch"][pick[1]])
        else:
            self._typed_for = None
        self._committed = False

    def target(self):
        """(kind, item(s)) that typing goes to: the typed-for item while still in the line, else what's picked."""
        tempo = self.pane.ed()
        alive = ids(tempo["points"] + tempo["catch"])
        if self._typed_for:
            kind, it = self._typed_for
            if kind == "point":
                pts = [p for p in it if id(p) in alive]
                if pts:
                    return kind, pts
            elif id(it) in alive:
                return kind, it
        pick = self.pane.picked()
        if not pick:
            return None
        if pick[0] == "point":
            return "point", [tempo["points"][i] for i in pick[1]]
        return pick[0], tempo["points" if pick[0] == "part" else "catch"][pick[1]]

    def commit_typing(self):
        """Pane press: a box typed without Enter is committed first."""
        focus = self.focus_get()
        for box, done in ((self.bpm_box, self.typed_bpm), (self.formula_box, self.typed_formula),
                          (self.every_box, self.typed_every)):
            if focus is box:
                done()
                self._committed = True

    def left_box(self, done):
        """Box lost focus: commit what's typed, unless a pane press already did."""
        if self._committed:
            self._committed = False
            self._typed_for = None
            return self.sync()
        done()
        self._typed_for = None

    def typed_bpm(self):
        """Apply the BPM box to every picked point."""
        got = self.target()
        if not got or got[0] != "point":
            return
        pts = got[1]
        try:
            v = calc(self.bpm_var.get().replace(",", ""))
            if not (isinstance(v, (int, float)) and math.isfinite(v) and v > 0):
                raise ValueError
        except (ValueError, ArithmeticError, TypeError, SyntaxError):
            self.sync_bpm(pts)
            return
        v = clamp_bpm(v)
        if any(p[1] != v for p in pts):
            self.app.push_undo(name=tr("tempo.step_bpm"))
            for p in pts:
                p[1] = v
            self.app.tempo_changed()
        self.sync_bpm(pts)

    def scrubbed_bpm(self):
        """Apply a dragged or wheeled BPM to what's picked (the box being typed in keeps its target)."""
        if self.focus_get() is not self.bpm_box:
            self._typed_for = None
        self.typed_bpm()

    def sync_bpm(self, pts):
        vals = {p[1] for p in pts}
        self.bpm_box.blank_from = pts[0][1] if len(vals) > 1 else None  # Dragging the word starts from the first
        # point's BPM.
        self.bpm_var.set(bpm_text(vals.pop()) if len(vals) == 1 else "")

    def picked_curve(self):
        pick = self.pane.picked()
        if pick and pick[0] == "part":
            p = self.pane.ed()["points"][pick[1]]
            kind = CURVES[self.curve.current()]
            if kind != p[2]:
                self.app.push_undo(name=tr("tempo.step_curve"))
                p[2] = kind
                if kind == "formula" and not p[3]:
                    p[3] = FORMULA
                self.app.tempo_changed()
        self.app.roll.focus_set()

    def picked_scale(self):
        pick = self.pane.picked()
        if pick and pick[0] == "part":
            p = self.pane.ed()["points"][pick[1]]
            scale = SCALES[self.scale_box.current()]
            self.draw_scale = scale
            if scale != p[4]:
                self.app.push_undo(name=tr("tempo.step_curve"))
                p[4] = scale
                self.app.tempo_changed()
        self.app.roll.focus_set()

    def picked_keep(self):
        pick = self.pane.picked()
        if pick and pick[0] == "part" and self.mode == "visual":
            i = pick[1]  # A Keep timing run is one part: the whole run changes (user 2026-10-24); Off: only the picked
            # part (user 2026-10-30).
            want = KEEP_HOW[max(0, self.keep_box.current())]
            s, t = next((r for r in keep_runs(self.app.tempo) if r[0] <= i <= r[1]), (i, i))
            self.set_keep([i] if want == "off" else list(range(s, t + 1)), want)
        self.app.roll.focus_set()

    def picked_keeps(self):
        """Keep timing on the picked points' parts, except the last point's part."""
        pick = self.pane.picked()
        if pick and pick[0] == "point" and len(pick[1]) > 1 and self.mode == "visual" and \
                self.keeps_box.current() >= 0:
            self.set_keep(pick[1][:-1], KEEP_HOW[self.keeps_box.current()])
        self.app.roll.focus_set()

    def set_keep(self, idx, want):
        """Keep timing Off / audio / visual for the parts of points idx (one undo step); audio <-> visual swaps each
        run's two lines."""
        tempo = self.app.tempo
        pts = tempo["points"]
        if not idx or all(keep_how(pts[i]) == want for i in idx):
            return
        base, ppq = self.pane.base(), self.app.ppq
        if want != "off":  # Refused inside a catch-up's yellow area (user 2026-10-24).
            was = [keeps(pts[i]) for i in idx]
            for i in idx:
                pts[i].extend([False] * (6 - len(pts[i])))
                pts[i][5] = True
            offs = keep_off(tempo, stretches(tempo, base))
            # Refused in bars changed over the loaded MIDI: its notes can't keep exact time there (user 2026-11-14).
            moved = loaded_map.keep_clash(self.app.loaded_map, tempo, ppq) if self.app.loaded_map else None
            for i, w in zip(idx, was):
                pts[i][5] = w
            ends = [pts[i + 1][0] if i + 1 < len(pts) else math.inf for i in idx]
            if any(a < e2 - 1e-9 and pts[i][0] < b - 1e-9 for i, e2 in zip(idx, ends) for a, b in offs):
                self.app.status.config(text=tr("tempo.keep_in_catch_refused"))
                return self.sync()
            if moved:
                self.app.status.config(text=tr("tempo.keep_in_moved_refused"))
                return self.sync()
            from window import rebar_edit  # Refused in an editable time signature change: never both (user 2026-11-14).
            clash = rebar_edit.keep_clash(self.app, [(pts[i][0], e2) for i, e2 in zip(idx, ends)])
            if clash is not None:
                self.app.status.config(text=tr("tempo.keep_in_change_refused", bar=clash))
                return self.sync()
        self.app.push_undo(name=tr("tempo.step_keep"))
        picked = [pts[i] for i in idx]
        newly = set()
        for p in picked:
            p.extend([False] * (6 - len(p)))
            if want != "off" and not keeps(p):
                newly.add(id(p))
            p[5] = want != "off"  # Only the tick changes: the bend and the heard line after it stay.
        tempo_edited()
        if want != "off":
            mine = ids(picked)
            for s, t in reversed(keep_runs(tempo)):  # Backwards, so the indices before stay right.
                if not any(id(q) in mine for q in pts[s:t + 1]):
                    continue
                if keep_how(pts[s]) != want:
                    swap_part(tempo, base, ppq, s, t)
                elif any(id(q) in newly for q in pts[s:t + 1]):
                    end_point(tempo, base, ppq, t)
                tempo_edited()
        self.app.tempo_changed()

    def set_mode(self, key):
        """Switches Draw: Visual / Heard tempo; the other line can't be clicked (user decided on 2026-10-24)."""
        for k, var in self.mode_vars.items():
            var.set(k == key)
        if key == "heard" and not keep_runs(self.app.tempo):
            key = "visual"
            self.mode_vars["visual"].set(True)
            self.mode_vars["heard"].set(False)
        if key != self.mode:
            self.pane.confirm()
            self.pane.cancel_placing()
            self.pane.drag, self.pane.bands, self.pane.sel, self.pane.part = None, [], [], None
            self.mode = key
            self.pane._ed = None  # Visual line may have changed: work the parts out again.
            pane = self.pane  # Run at the play line first, else the first run.
            run = pane.run_at(self.app.playhead) or (pane.runs() or [None])[0] if key == "heard" else None
            pane.run = run and run[0]
        self.sync()
        self.pick_tool_hint()
        self.pane.request_redraw()
        self.app.roll.focus_set()

    def picked_bars(self):
        tempo = self.app.tempo
        if self.bars_var.get() != tempo.get("bars", True):
            self.app.push_undo(name=tr("tempo.step_bars"))
            tempo["bars"] = self.bars_var.get()
            self.app.tempo_changed()
        self.app.roll.focus_set()

    def picked_ramps(self):
        """The picked ramps whose Interval the box shows / sets: picked part, curved points, curved catch-ups; [] = new
        ramps (user decided on 2026-11-12)."""
        pane, tempo = self.pane, self.pane.ed()
        pick = pane.picked()
        pts = tempo["points"]

        def ramp(i):
            return i + 1 < len(pts) and pts[i][2] != "hold"
        if not pick:
            return []
        if pick[0] == "part":
            return [pts[pick[1]]] if ramp(pick[1]) else []
        out = [pts[i] for i in pick[1] if ramp(i)] if pick[0] == "point" else []
        return out + [c for j in pane.sel_idx("catch") for c in (tempo["catch"][j],) if c[1] != "flat"]

    def every_shown(self):
        """The Interval box's text: the picked ramps' Interval, empty when they differ, else the one new ramps get."""
        every = self.app.tempo.get("every", EVERY)
        got = {catch_step(r, every) if isinstance(r[1], str) else step_of(r, every)[0] for r in self.picked_ramps()}
        return str(got.pop()) if len(got) == 1 else "" if got else str(every)

    def typed_every(self):
        tempo = self.app.tempo
        ramps = self.picked_ramps()
        try:
            v = calc_int(self.every_var.get())  # Whole numbers only: 2.9 is refused, not cut to 2.
            if not 1 <= v <= 65535:
                raise ValueError
        except (ValueError, ArithmeticError, TypeError, SyntaxError, OverflowError):
            self.every_var.set(self.every_shown())
            return
        every = tempo.get("every", EVERY)
        if ramps:  # Picked ramps step every v ticks from their own start; the box for new ones stays.
            if any((catch_step(r, every) if isinstance(r[1], str) else step_of(r, every)) != (
                    v if isinstance(r[1], str) else (v, 0)) for r in ramps):
                self.app.push_undo(name=tr("tempo.step_every"))
                for r in ramps:
                    catch_set(r, 7, v) if isinstance(r[1], str) else set_step(r, v)
                self.app.tempo_changed()
            return
        if v != every:  # Ramps already drawn keep their Interval (user 2026-11-12).
            self.app.push_undo(name=tr("tempo.step_every"))
            stamp_steps(tempo, every)
            tempo["every"] = v
            self.app.tempo_changed()

    def picked_shape(self):
        j = self.pane.bar_catch()  # Picked in the Select box or at the play line.
        if j is not None:
            c = self.pane.ed()["catch"][j]
            shape = SHAPES[self.shape.current()]
            if shape != c[1]:
                self.app.push_undo(name=tr("tempo.step_catch_shape"))
                if shape == "drawn" and catch_get(c, 6) is None:  # Starts from the shape picked before;
                    catch_set(c, 6, drawn_from(c[1], c[2], catch_get(c, 5)))  # a drawn one from earlier is kept.
                c[1] = shape
                if shape == "formula" and not c[2]:
                    c[2] = FORMULA
                self.app.tempo_changed()
            wheeled, self.wheeled = self.wheeled, False
            if shape == "drawn" and not wheeled:
                return self.open_graph()
        self.app.roll.focus_set()

    def wheel_pick(self):
        """The Catch-up shape wheel step: picked_shape must not open the graph window."""
        self.wheeled = True
        self.after_idle(lambda: setattr(self, "wheeled", False))

    def open_graph(self):
        """Opens (or lifts) the drawn catch-up's window."""
        from window.catch_graph import CatchGraph
        if not self.graph_window:
            self.graph_window = CatchGraph(self)
        self.graph_window.lift()
        self.graph_window.focus_set()

    def typed_formula(self):
        got = self.target()
        text = self.formula_var.get().strip()
        if got and got[0] == "point" and self.pane.bar_catch() is not None:  # Picked points with a catch-up row beside
        # them: edit that catch-up.
            got = ("catch", self.pane.ed()["catch"][self.pane.bar_catch()])
        if not got or got[0] not in ("part", "catch"):
            if self.tool.get() == "formula" and text != self.draw_formula:
                if formula_fn(text) is None:
                    self.app.status.config(text=tr("tempo.formula_bad"))
                    self.formula_var.set(self.draw_formula)
                else:
                    self.draw_formula = text
            return
        pick, item = got
        pick = (pick,)
        at = 3 if pick[0] == "part" else 2
        if text == (item[at] or FORMULA):
            return
        if formula_fn(text) is None:
            self.app.status.config(text=tr("tempo.formula_bad"))
            self.formula_var.set(item[at] or FORMULA)
            return
        self.app.push_undo(name=tr("tempo.step_curve" if pick[0] == "part" else "tempo.step_catch_shape"))
        item[at] = text
        if pick[0] == "part":
            self.draw_formula = text
        self.app.tempo_changed()


class TempoPane(RebarMarks, ConductorMarks, KeepsItems, tk.Canvas):
    def __init__(self, parent, box, app, scale):
        super().__init__(parent, bg=look.ROLL_BG, highlightthickness=0)
        self.box, self.app, self.scale = box, app, scale
        self.bars = ()  # Scrollbars beside the pane (add_zoom_bars).
        set_cursor(self, PENCIL_CURSOR)
        self.pad = int(8 * scale)  # Room above the top number / below the bottom one.
        self.log = False  # Scale: linear (False) or exponential (True).
        self.view = None  # (lowest, highest) shown, in the scale's units; None = fitted on first draw.
        self.sel = []  # Picked points and catch-up lines; own lists keep their place when sorted.
        self.part = None  # Picked part, as its first point's list.
        self.placing = None  # Adding a catch-up: step 1 = drag the yellow area; step 2 holds a, b, hover.
        self.bands = []  # Kept Select boxes [(first, last beat)], full height; Ctrl+drag adds one.
        self.live = None  # The line just drawn, ends still movable: {base, ends, first, seen}.
        self.fill_preview = None  # Fill's faint preview: {tempo, worked, span} (melody_window).
        self._dense = (None, [])  # (what it was for, beats where Keep timing notes are too close).
        self._limits = {"dense": [], "gave": [], "unfit": [], "moved": []}  # Spots of the limit texts
        # (tempo_file.limit_spots).
        self._dense_job = None
        self.drag = None
        self._pan = None
        self._redraw_pending = False
        self._laid_ok = None  # Beats of the line when in order with no loose point (laid_window); reset per tempo
        # change.
        self._typing = None  # The BPM box over a point, while typing.
        self.run = None  # Heard tempo: the Keep timing run being edited (its first point).
        self._ed = None  # (first point, its line, the line as a tempo line, the run's points).
        self._runs = (None, [])
        self.bind("<Configure>", lambda e: sizing.live(self.app, self.redraw) or self.request_redraw())
        self.bind("<Map>", lambda e: self.request_redraw())
        self.bind("<ButtonPress-1>", self.on_press)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", self.on_release)
        bind_double(self, self.on_double, self.on_quick_click)
        self.bind("<Motion>", self.on_motion)
        self.bind("<Leave>", lambda e: (self.rebar_hover(None), self.drag or self.placing or self.box.pick_tool_hint()))
        bind_double_right(self, self.on_right, self.on_double_right)
        self.winfo_toplevel().bind("<Escape>", self.rebar_escape, add="+")  # Esc drops a held time signature change.
        self.menu_wait = None  # Right-click on empty space: its menu, waiting for a double click.
        self.menu_shut = 0.0  # When the right-click menu last closed (perf_counter).
        self.bind("<ButtonPress-2>", self.start_pan)
        self.bind("<B2-Motion>", self.pan_to)
        self.bind("<MouseWheel>", self.on_wheel)
        grab_while_panning(self)
        self.handle_tip = Tooltip(self, "")  # Tip shown on a bend handle while the mouse rests there.
        self.handle_tip.spot = lambda: (self.winfo_pointerx() + 12, self.winfo_pointery() + 20)

    # ------------------------------------------------------------ the line the tools edit (user 2026-10-24)

    # Visual tempo = the project's line; Heard tempo = one run's heard line as a tempo line of its own; write_heard puts
    # it back.

    def runs(self):
        """Keep timing runs as (first point, points, first beat, end beat or None)."""
        tempo = self.app.tempo
        key = tempo_key(tempo)
        if self._runs[0] is not key:  # Same key object = line unchanged: keep the cached runs.
            pts = tempo["points"]
            self._runs = (key, [(pts[i], pts[i:j + 1], pts[i][0], pts[j + 1][0] if j + 1 < len(pts) else None)
                                for i, j in keep_runs(tempo)])
        return self._runs[1]

    def run_at(self, b):
        """The Keep timing run at beat b, end beat included; None if none."""
        return next((r for r in self.runs() if r[2] - 1e-9 <= b and (r[3] is None or b <= r[3] + 1e-9)), None)

    def ed(self):
        """The tempo line the tools edit: the project's, or in Heard tempo the picked run's heard line (empty if none
        picked)."""
        if self.box.mode != "heard":
            return self.app.tempo
        got = self._ed
        p = self.run
        if got is not None and got[0] is p and p is not None:
            h = heard_of(p)
            if h is None or h["line"] is got[1]:
                return got[2]
        run = next((r for r in self.runs() if r[0] is p), None) if p is not None else None
        if run is None:
            self.run = self._ed = None
            return {"points": [], "catch": [], "every": self.app.tempo.get("every", EVERY)}
        line = heard_of(p)["line"] if heard_of(p) else []
        # Points past its ends stay until a real edit cuts them off (opening alone changes nothing).
        self._ed = (p, line, {"points": line, "catch": [], "every": self.app.tempo.get("every", EVERY)},
                    list(run[1]))
        return self._ed[2]

    def ed_base(self):
        """BPM the edited line plays from before its first point (the tempo heard before its run)."""
        got = self._ed if self.box.mode == "heard" else None
        if got is None:
            return self.base()
        tempo_edited()  # Its line may have changed in place.
        pts = self.app.tempo["points"]
        at = {id(q): k for k, q in enumerate(pts)}
        ks = [at[id(q)] for q in got[3] if id(q) in at]
        return heard_before(self.app.tempo, self.base(), self.app.ppq, ks[0], ks[-1]) if ks else self.base()

    def run_span(self):
        """(first, end beat) of the run being edited; inf = song end; None outside Heard tempo."""
        got = self._ed if self.box.mode == "heard" else None
        if got is None:
            return None
        pts = self.app.tempo["points"]
        at = {id(q): k for k, q in enumerate(pts)}
        ks = [at[id(q)] for q in got[3] if id(q) in at and keeps(q)]
        if not ks or id(got[0]) not in at:
            return None
        return got[0][0], pts[ks[-1] + 1][0] if ks[-1] + 1 < len(pts) else math.inf

    def in_run(self, b):
        """b clamped into the run being edited; b as it is outside Heard tempo."""
        span = self.run_span()
        return b if span is None else min(max(b, span[0]), span[1])

    def write_heard(self):
        """Puts the edited heard line back into its run, cut at its ends; each part gets its own copy."""
        got = self._ed if self.box.mode == "heard" else None
        span = self.run_span()
        if got is None or span is None:
            return
        p, line, _, members = got
        tempo_edited()
        a, e = span
        base = self.ed_base()
        for q in line:  # Pasted from the drawn line: no Keep timing or line of their own; own Interval kept.
            q.extend([False] * (6 - len(q)))
            q[5] = False
            set_heard(q, None)
        if any(q[0] < a - 1e-9 for q in line):
            split_at(line, a, base)
            line[:] = [q for q in line if q[0] >= a - 1e-9]
        if e != math.inf and any(q[0] > e + 1e-9 for q in line):
            split_at(line, e, base)
            line[:] = [q for q in line if q[0] <= e + 1e-9]
        if not self.drag:  # During a drag this waits for the release, like the drawn line.
            drop_loose(line)
        h = heard_of(p)
        if h is not None and h.get("end") is not None and e != math.inf:
            # Follows where the heard line ends until the user changes it (user decided on 2026-10-24).
            at = [q for q in self.app.tempo["points"] if abs(q[0] - e) < 1e-9]
            if not at or abs(at[-1][1] - h["end"]) > 1e-9 * h["end"]:
                del h["end"]
            else:
                hl = copy.deepcopy(line)
                split_at(hl, e, base)
                v = clamp_bpm(next(q[1] for q in hl if abs(q[0] - e) < 1e-9))
                at[-1][1] = h["end"] = v
        if h is None and line:
            set_heard(p, h := {"line": line})
        elif h is not None and not line and not h.get("visual") and h.get("end") is None:
            set_heard(p, None)
            h = None
        alive = ids(self.app.tempo["points"])
        for q in members:
            if q is not p and id(q) in alive and keeps(q):
                set_heard(q, copy.deepcopy(h) if h is not None else None)

    # ------------------------------------------------------------ coordinates

    def base(self):
        """The project's BPM from the box; 120 if the box holds no good number."""
        try:
            v = calc(self.app.pvar["bpm"].get())
            if 4 <= v <= 100000:
                return float(v)
        except (ValueError, ArithmeticError, TypeError, SyntaxError):
            pass
        return 120.0

    def view_bpm(self):
        """Tempo at the piano roll's left edge: the drawn line's, 2 decimals like the bar's Tempo (the file's
        microseconds make 90 read 89.99995) (user 2026-10-30)."""
        b = max(0.0, self.app.roll.x2t(self.app.roll.kb_w))
        return round(float(drawn_bpm(self.app.tempo, self.base(), [b])[0]), 2)

    def area(self):
        return self.pad, self.winfo_height() - 1 - self.pad

    # Up / down scale: linear by default (user decided on 2026-10-21), or exponential; view in BPM or log2 BPM.

    def ax(self, v):
        return np.log2(np.maximum(v, 1e-9)) if self.log else np.asarray(v, float)

    def unax(self, u):
        return 2.0 ** u if self.log else u

    def limits(self):
        """(lowest, highest) the view can show: 0 BPM linear, the slowest a file holds exponential; up to the
        fastest."""
        return (math.log2(MIN_BPM), math.log2(MAX_BPM)) if self.log else (0.0, MAX_BPM)

    def least_span(self):
        return 0.02 if self.log else 0.5

    def b2y(self, v):
        lo, hi = self.view
        top, bot = self.area()
        return bot - (self.ax(v) - lo) / (hi - lo) * (bot - top)

    def y2u(self, y):
        lo, hi = self.view
        top, bot = self.area()
        return lo + (bot - y) / max(1, bot - top) * (hi - lo)

    def y2b(self, y):
        return clamp_bpm(self.unax(self.y2u(y)))

    def set_scale(self, log):
        """Switches the scale and fits the whole line into it."""
        if log != self.log:
            self.log = log
            self.fit_view()

    def set_view(self, lo, hi):
        """Sets the shown BPMs within the limits; zoomed out past both: all of it (the user decided it stops there)."""
        floor, roof = self.limits()
        span = min(max(hi - lo, self.least_span()), roof - floor)
        lo = min(max(lo, floor), roof - span)
        self.view = (lo, lo + span)
        for bar in self.bars:
            bar.refresh()

    # Scrollbar right of the pane (roll/zoombar.py), measured down from the fastest tempo.

    def bar_view(self, across):
        if self.view is None:
            return None
        floor, roof = self.limits()
        return roof - self.view[1], roof - self.view[0], roof - floor

    def bar_move(self, across, a):
        lo, hi = self.view
        roof = self.limits()[1]
        self.set_view(roof - a - (hi - lo), roof - a)
        self.request_redraw()

    def bar_limits(self, across):
        """(shortest, longest) span a dragged scrollbar end may ask for."""
        return self.least_span() * 1.000001, math.inf

    def bar_zoom(self, across, a, b, which):
        roof = self.limits()[1]
        if b - a > self.least_span():
            self.set_view(roof - b, roof - a)
            self.request_redraw()

    def zoom_step(self, across, f):
        """The + / - buttons: zoom around the middle; f > 1 zooms in."""
        lo, hi = self.view
        mid, half = (lo + hi) / 2, (hi - lo) / 2 / f
        if 2 * half > self.least_span():
            self.set_view(mid - half, mid + half)
            self.request_redraw()

    def fit_view(self, redraw=True):
        """Zooms so the whole tempo line, catch-ups included, fits with some room."""
        tempo, base = self.app.tempo, self.base()
        vals = [base] + [p[1] for p in tempo["points"]] + [q[1] for p in tempo["points"] for q in heard_line(p)]
        vals += [pl["bpm"] for _, pl in plans(tempo, base, self.app.ppq) if pl["ok"]]
        if self.log:
            lo, hi = math.log2(min(vals)), math.log2(max(vals))
            if hi - lo < 2:  # At least two doublings shown, so a flat line sits in the middle.
                mid = (hi + lo) / 2
                lo, hi = mid - 1, mid + 1
            self.set_view(lo - 0.35, hi + 0.35)
        else:
            lo, hi = min(vals), max(vals)
            pad = max((hi - lo) * 0.15, hi * 0.1, 1.0)
            self.set_view(max(0.0, lo - pad), hi + pad)
        if redraw:
            self.request_redraw()

    # ------------------------------------------------------------ what's picked

    def is_sel(self, item):
        """True if item is picked; a set by id, rebuilt only when self.sel changes."""
        got = getattr(self, "_sel_ids", None)
        if got is None or got[0] is not self.sel or got[1] != len(self.sel):
            got = self._sel_ids = (self.sel, len(self.sel), {id(s) for s in self.sel})
        return id(item) in got[2]

    def sel_idx(self, key):
        """Indices of picked items in tempo[key] ("points" or "catch")."""
        if not self.sel:  # Nothing picked: skip the walk through thousands of points.
            return []
        self.is_sel(None)
        got = self._sel_ids[2]
        return [i for i, it in enumerate(self.ed()[key]) if id(it) in got]

    def picked(self):
        """Picked: ("point", [indices]), ("part", i), ("catch", j) or None."""
        tempo = self.ed()
        had = len(self.sel)
        if self.sel:
            alive = ids(tempo["points"] + tempo["catch"])
            if any(id(s) not in alive for s in self.sel):
                self.sel = [s for s in self.sel if id(s) in alive]
        if self.bands and len(self.sel) < had:  # After undo brings new lists back, the boxes pick what's in them again.
            self.sel = self.in_spans(self.bands)
        pts = tempo["points"]
        if self.part is not None:
            at = [i for i, p in enumerate(pts) if p is self.part]
            if at:
                return ("part", at[0])
            self.part = None
        points, lines = self.sel_idx("points"), self.sel_idx("catch")
        if points:
            return ("point", points)
        if len(lines) == 1:
            return ("catch", lines[0])
        return None

    def bar_catch(self):
        """The catch-up whose row the bar shows (picked, the only one in the Select box, or the one the play line is in
        while stopped); None otherwise (user 2026-10-24)."""
        if self.box.mode != "visual":
            return None
        pick = self.picked()
        if pick and pick[0] == "catch":
            return pick[1]
        if pick and pick[0] == "point":
            lines = self.sel_idx("catch")
            return lines[0] if self.bands and len(lines) == 1 else None
        if pick or self.app.player.running or self.drag or self.placing:  # Not while the mouse is held (the user
        # decided this).
            return None
        at = self.app.playhead
        for j, (st, _) in enumerate(plans(self.app.tempo, self.base(), self.app.ppq)):
            if st["end"] is not None and min(st["from"], st["line"]) <= at < st["end"]:
                return j
        return None

    def select_all(self):
        """Ctrl+A: picks every point and catch-up line in one Select box, so Delete clears the line (user decided on
        2026-10-22)."""
        tempo = self.ed()
        items = tempo["points"] + tempo["catch"]
        if self.drag or self.placing:
            return
        lo, hi = min((it[0] for it in items), default=0), max((it[0] for it in items), default=0)
        self.bands = [(lo, hi)] if hi - lo > 1e-9 else []
        self.set_sel(items)

    def drop_picks(self):
        """Esc: picks nothing and removes the Select boxes (user decided on 2026-10-22)."""
        if self.drag:
            return
        self.bands = []
        self.set_sel([])

    def set_sel(self, items, part=None):
        self.sel, self.part = list(items), part
        self.box.sync()
        self.request_redraw()

    # ------------------------------------------------------------ finding things under the mouse

    def point_at(self, x, y):
        """The point index under (x, y), or None (also None while the dots are too crowded to draw)."""
        roll, r = self.app.roll, 7 * self.scale
        pts = self.ed()["points"]
        kb, w = roll.kb_w, self.winfo_width()
        i0, i1 = self.shown_points(kb - 4 * self.scale, w + 4 * self.scale, pts)
        if (i1 - i0) * 3 > w - kb:
            return None
        best = None
        j0, j1 = self.shown_points(x - r - 2, x + r + 2, pts)
        for i in range(j0, j1):
            b, v = pts[i][0], pts[i][1]
            d = math.hypot(roll.t2x(b) - x, float(self.b2y(v)) - y)
            if d <= r and (best is None or d < best[0]):
                best = (d, i)
        return best and best[1]

    def catch_at(self, x):
        roll = self.app.roll
        for i, c in enumerate(self.ed()["catch"]):
            if abs(roll.t2x(c[0]) - x) <= 5 * self.scale:
                return i
        return None

    def start_at(self, x):
        """Index of the catch-up whose yellow area's left edge is at x, or None."""
        roll = self.app.roll
        for j, (st, _) in enumerate(plans(self.ed(), self.base(), self.app.ppq)):
            if st["end"] is not None and st["from"] < st["line"] and abs(roll.t2x(st["from"]) - x) <= 4 * self.scale:
                return j
        return None

    def zone_at(self, x):
        """Index of the catch-up whose yellow or teal area is at x (the later one where two meet), or None."""
        b, got = self.app.roll.x2t(x), None
        for j, (st, _) in enumerate(plans(self.ed(), self.base(), self.app.ppq)):
            if st["end"] is not None and min(st["from"], st["line"]) <= b < st["end"]:
                got = j
        return got

    def bad_why(self, x):
        """The reason (plan's "why") a catch-up at x can't work, or None."""
        roll, b = self.app.roll, self.app.roll.x2t(x)
        got = None
        for st, plan in plans(self.ed(), self.base(), self.app.ppq):
            if plan["ok"] or not plan.get("why"):
                continue
            if st["end"] is not None and min(st["from"], st["line"]) <= b < st["end"] or \
                    st["end"] is None and 0 <= x - roll.t2x(st["line"]) <= 80 * self.scale:
                got = plan["why"]
        return got

    def zones(self, skip=None):
        """[(first beat, end beat)] of the catch-ups' yellow + teal areas; skip: leave out that catch-up."""
        return [(min(st["from"], st["line"]), st["end"]) for j, (st, _) in
                enumerate(plans(self.ed(), self.base(), self.app.ppq))
                if st["end"] is not None and (skip is None or self.ed()["catch"][j] is not skip)]

    def room(self, b, skip=None):
        """(first, last) beat free of other catch-ups' areas around b; None when b is inside one (user 2026-10-24: a
        catch-up stops at another's edge)."""
        lo, hi = 0.0, math.inf
        for a, e in self.zones(skip):
            if a - 1e-9 <= b < e - 1e-9 and not abs(b - a) < 1e-9:
                return None
            if e <= b + 1e-9:
                lo = max(lo, e)
            elif a >= b - 1e-9:
                hi = min(hi, a)
        return lo, hi

    def edge_at(self, x):
        """("start", j) / ("end", j) for the catch-up edge under x; where two touch, the area under the mouse decides
        (user 2026-10-24)."""
        s, n = self.start_at(x), self.end_at(x)
        if s is not None and n is not None and s != n:
            st = plans(self.ed(), self.base(), self.app.ppq)[s][0]
            return ("start", s) if x >= self.app.roll.t2x(st["from"]) else ("end", n)
        return ("start", s) if s is not None else ("end", n) if n is not None else None

    def pins(self, tempo=None, worked=None):
        """[(beat, 3 = yellow start / 4 = teal end, catch-up)] of the thick lines shown; all edges while their line is
        dragged (user 2026-10-24)."""
        tempo = self.ed() if tempo is None else tempo
        worked = plans(tempo, self.base(), self.app.ppq) if worked is None else worked
        d = self.drag if isinstance(self.drag, dict) else {}
        held = {id(s) for s, _, v in d.get("orig", ()) if v is None}
        out = []
        for c, (st, _) in zip(tempo["catch"], worked):
            always = id(c) in held or st["end"] is None
            for k, waiting in ((3, st["pin"]), (4, st["pin_end"])):
                at = catch_get(c, k) if always else waiting
                if at is not None:
                    out.append((at, k, c))
        return out

    def pin_at(self, x):
        """(catch-up, 3 or 4) of the thick line under x, or None."""
        roll = self.app.roll
        return next(((c, k) for at, k, c in self.pins() if abs(roll.t2x(at) - x) <= 4 * self.scale), None)

    def forget_pin(self, c, k):
        """Thick line edge back to automatic, one undo step."""
        self.app.push_undo(name=tr("tempo.step_catch_start" if k == 3 else "tempo.step_catch_end"))
        catch_set(c, k, None)
        self.app.tempo_changed()

    def end_at(self, x):
        """Index of the catch-up whose teal area's right edge is at x, or None."""
        roll = self.app.roll
        for j, (st, _) in enumerate(plans(self.ed(), self.base(), self.app.ppq)):
            if st["end"] is not None and abs(roll.t2x(st["end"]) - x) <= 4 * self.scale:
                return j
        return None

    # ------------------------------------------------------------ adding a catch-up: two drags (user 2026-10-21)

    def start_placing(self):
        """Add a catch-up: drag the yellow area, then the teal one; a kept Select box already is the yellow area."""
        if self.bands:  # Kept boxes come back if cancelled.
            a, b = self.bands_reach()
            if not self.catch_free(a, b):
                return
            self.placing = {"step": 2, "a": a, "b": b, "hover": None, "bands": self.bands}
            self.bands = []
        else:
            self.placing = {"step": 1}
        self.box.hint.config(text=tr("tempo.hint_catch%d" % self.placing["step"]))
        self.app.roll.focus_set()  # So Esc reaches it whatever had the keyboard.
        self.request_redraw()

    def start_fill(self):
        """Fill with tempo jumps: open its window over the kept Select box; no box needed if jump areas were picked last
        time, else drag one first."""
        if self.bands or getattr(self.app, "melody_at", None) == "clicks":
            return open_melody(self.app)
        self.placing = {"step": 1, "fill": True}
        self.box.hint.config(text=tr("melody.hint_area"))
        self.app.roll.focus_set()
        self.request_redraw()

    def catch_free(self, a, b):
        """True when beats a..b touch no catch-up's area (user 2026-10-24: one catch-up per area); else the status line
        says so."""
        for st, _ in plans(self.ed(), self.base(), self.app.ppq):
            if st["end"] is not None and min(st["from"], st["line"]) < b and a < st["end"]:
                self.app.status.config(text=tr("tempo.catch_overlap"))
                return False
        return True

    def cancel_placing(self):
        """Called off: nothing left drawn, the kept Select box comes back."""
        if self.placing:
            self.bands = self.placing.get("bands") or self.bands
            self.placing = None
            if self.drag and self.drag["kind"] in ("catch1", "fill1"):
                self.drag = None
            self.box.pick_tool_hint()
            self.request_redraw()

    def place_catch(self, e):
        """Step 2's press: make the catch-up where the yellow area ends; its end follows the mouse."""
        p, tempo = self.placing, self.ed()
        tick = 1.0 / max(1, self.app.ppq)
        line = max(p["b"], tick)
        if any(abs(c[0] - line) < 1e-9 for c in tempo["catch"]) or not self.catch_free(min(p["a"], line),
                                                                                         line + tick):
            return self.cancel_placing()
        self.app.push_undo(name=tr("tempo.step_catch_add"))
        item = [line, "flat", ""]
        catch_set(item, 3, p["a"] if p["a"] < line else None)
        end = min(self.snap_beat(self.app.roll.x2t(e.x), e), (self.room(line) or (0, math.inf))[1])
        catch_set(item, 4, max(end, line + tick))  # Stops before the next catch-up's area (user 2026-10-24).
        tempo["catch"].insert(sum(1 for c in tempo["catch"] if c[0] < line), item)
        self.placing = None
        self.box.pick_tool_hint()
        self.sel, self.part = [item], None
        self.drag = {"kind": "end", "item": item, "x": e.x, "pushed": True}
        self.app.tempo_changed()

    def part_at(self, beat):
        """Index of the part at beat (the last one after the final point)."""
        pts = self.ed()["points"]
        for i in range(len(pts)):
            if pts[i][0] <= beat and (i == len(pts) - 1 or beat < pts[i + 1][0]):
                return i
        return None

    # ------------------------------------------------------------ a line part's bend handle (user 2026-10-21)

    def handle_pos(self, i):
        """(beat, BPM) of part i's bend handle; None when it has none or a working catch-up hides it (user: the handle
        must not hang in the air)."""
        pts = self.ed()["points"]
        if (i is None or i + 1 >= len(pts) or pts[i][2] not in ("line", "s") or pts[i][1] == pts[i + 1][1]
                or pts[i + 1][0] <= pts[i][0]):  # Glide arrivals have no part of their own.
            return None
        p, q = pts[i], pts[i + 1]
        cx, cy = bend_of(p)
        x, y = (2 * cx + 1) / 4, (2 * cy + 1) / 4
        if p[2] == "s":
            x, y = x / 2, y / 2
        b = p[0] + (q[0] - p[0]) * x
        if any(plan["ok"] and st["line"] <= b < st["end"] for st, plan in plans(self.ed(), self.base(),
                                                                                 self.app.ppq)):
            return None
        return b, self.along_bpm(p, q, y)

    def catch_handle_pos(self, j):
        """(beat, BPM) of catch-up j's bend handle, None when it has none."""
        st, plan = plans(self.ed(), self.base(), self.app.ppq)[j]
        if st["shape"] not in ("ease", "rise") or not plan["ok"]:
            return None
        cx, cy = st["bend"] or CATCH_BEND
        return (st["line"] + (st["end"] - st["line"]) * (2 * cx + 1) / 4,
                clamp_bpm(st["base"] * 2 ** (plan["push"] * (2 * cy + 1) / 4)))

    def handles(self):
        """(("part", i) or ("catch", j), (beat, BPM)) for the picked one's bend handle, or None."""
        pick = self.picked()
        if pick and pick[0] in ("part", "catch"):
            at = (self.handle_pos if pick[0] == "part" else self.catch_handle_pos)(pick[1])
            if at is not None:
                return pick, at
        return None

    def along_bpm(self, p, q, f):
        """BPM f of the way from p to q: linear, or by doubling for exp parts."""
        if p[4] == "exp":
            return 2 ** (math.log2(p[1]) + (math.log2(q[1]) - math.log2(p[1])) * f)
        return p[1] + (q[1] - p[1]) * f

    def handle_at(self, x, y):
        """("part", i) / ("catch", j) when the mouse is on the picked one's bend handle, else None."""
        got = self.handles()
        if got is None:
            return None
        hx, hy = self.app.roll.t2x(got[1][0]), float(self.b2y(got[1][1]))
        return got[0] if math.hypot(hx - x, hy - y) <= 7 * self.scale else None

    def bend_to(self, d, e):
        """Drag the handle to the mouse, kept between the part's two ends; a catch-up's BPM uses its push from the
        press."""
        kind, i = d["handle"]
        if kind == "catch":
            st = d["st"]
            fx = (self.app.roll.x2t(e.x) - st["line"]) / max(1e-12, st["end"] - st["line"])
            fy = math.log2(max(MIN_BPM, self.y2b(e.y)) / st["base"]) / d["push"] if d["push"] else 0.5
            catch_set(self.ed()["catch"][i], 5, [min(1.0, max(0.0, 2 * fx - 0.5)),
                                                      min(1.0, max(0.0, 2 * fy - 0.5))])
            return
        pts = self.ed()["points"]
        p, q = pts[i], pts[i + 1]
        fx = (self.app.roll.x2t(e.x) - p[0]) / max(1e-12, q[0] - p[0])
        v = self.y2b(e.y)
        if p[4] == "exp":
            fy = (math.log2(v) - math.log2(p[1])) / (math.log2(q[1]) - math.log2(p[1]))
        else:
            fy = (v - p[1]) / (q[1] - p[1])
        if p[2] == "s":
            fx, fy = fx * 2, fy * 2
        set_bend(p, [min(1.0, max(0.0, 2 * fx - 0.5)), min(1.0, max(0.0, 2 * fy - 0.5))])

    def toggle_s(self, i):
        """Part's S-curve on or off, one undo step."""
        p = self.ed()["points"][i]
        self.app.push_undo(name=tr("tempo.step_s"))
        p[2] = "line" if p[2] == "s" else "s"
        self.app.tempo_changed()

    def unbend(self, n, line=False):
        """Straighten a part's bend (line: also drops the S-curve), or a catch-up's own curve; one undo step."""
        if n[0] == "catch":
            c = self.ed()["catch"][n[1]]
            if catch_get(c, 5) is not None:
                self.app.push_undo(name=tr("tempo.step_catch_bend"))
                catch_set(c, 5, None)
                self.app.tempo_changed()
            return
        p = self.ed()["points"][n[1]]
        if bend_of(p) != BEND or line and p[2] == "s":
            self.app.push_undo(name=tr("tempo.step_bend"))
            set_bend(p, list(BEND))
            if line:
                p[2] = "line"
            self.app.tempo_changed()

    def handle_menu(self, e, n):
        """Right-click menu of a bend handle: straight / S-curve, or own curve / delete for a catch-up (user
        2026-10-24)."""
        tempo = self.ed()
        menu = tk.Menu(self, tearoff=0)
        if n[0] == "part":
            p = tempo["points"][n[1]]
            menu.add_command(label=tr("tempo.handle_straight"), command=lambda: self.unbend(n, True),
                             state="normal" if bend_of(p) != BEND or p[2] == "s" else "disabled")
            self._s_var = tk.BooleanVar(self, value=p[2] == "s")
            menu.add_checkbutton(label=tr("tempo.handle_s"), variable=self._s_var,
                                 command=lambda: self.toggle_s(n[1]))
        else:
            c = tempo["catch"][n[1]]
            menu.add_command(label=tr("tempo.handle_own"), command=lambda: self.unbend(n),
                             state="disabled" if catch_get(c, 5) is None else "normal")
            menu.add_separator()
            menu.add_command(label=tr("tempo.delete_catch"), command=lambda: self.delete_items([c]))
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()
            self.menu_shut = time.perf_counter()  # So the click that closed the menu does nothing.

    def handle_hover(self, handle, e):
        """Tip box on the bend handle while the mouse rests on it (user 2026-10-24: double-click was hard to find)."""
        tip = self.handle_tip
        text = "" if handle is None or self.drag else tr("tempo.handle_tip" if handle[0] == "part"
                                                         else "tempo.catch_handle_tip")
        if text != tip.text:
            tip.hide()
            tip.text = text
            if text and not e.state & tip.BUTTONS:  # Not counted as used, like other tips: the handle shows only after
            # a click on its part.
                tip.schedule()

    def snap_beat(self, b, e):
        """Beat snapped to the grid; Shift snaps to whole ticks only, never between them (user 2026-11-10)."""
        if e.state & SHIFT:
            ppq = max(1, self.app.ppq)
            return max(0.0, round(b * ppq) / ppq)
        sb = self.app.snap_beats()
        return max(0.0, round(b / sb) * sb) if sb else max(0.0, b)

    def tick_beat(self, b, skip=(), free=False):
        """b on a whole tick (user 2026-10-22: no grid), or the exact beat of a tempo point within 6 px but never past
        one Interval step (user 2026-10-24); free: not kept inside the run being edited."""
        ppq, roll = max(1, self.app.ppq), self.app.roll
        if roll.sx:
            r = min(6 * self.scale / roll.sx, max(1, int(self.ed().get("every", EVERY))) / ppq)
            near = [p[0] for p in self.ed()["points"] if abs(p[0] - b) <= r and not any(p is s for s in skip)]
            ends = [x for _, _, a, e in self.runs() for x in (a, e) if x is not None] if free and \
                self.box.mode == "heard" else self.run_span() or ()
            near += [x for x in ends if abs(x - b) <= r]  # Heard tempo: the parts' ends too.
            if near:
                return min(near, key=lambda pb: abs(pb - b))
        b = max(0.0, round(b * ppq) / ppq)
        return b if free else self.in_run(b)

    def move_beat(self, b, e, skip=(), beats=None):
        """Beat of a moved point: snapped to a nearby note edge or tempo point (10 px), else a whole tick; Shift: ticks
        only (user 2026-10-22: tempo changes belong there)."""
        roll, ppq = self.app.roll, max(1, self.app.ppq)
        if e.state & SHIFT or roll.sx is None:
            return max(0.0, round(b * ppq) / ppq)
        if beats is None and self.run_span() is not None:  # Heard tempo: the part's ends too.
            beats = [p[0] for p in self.ed()["points"] if not any(p is s for s in skip)] + [
                x for x in self.run_span() if x != math.inf]
        r = 10 * self.scale / roll.sx
        lo, hi = (b - r) * ppq, (b + r) * ppq
        first, end = roll.visible_range(lo, hi)
        rows = roll.sorted_notes()[first:end]
        # The track list's faint tracks are only shown: no snapping to them.
        rows = rows[rows[:, 5] < len(self.app.shapes)]
        near = np.concatenate([rows[:, 0], rows[:, 1]]).astype(float)
        near = near[(near >= lo) & (near <= hi)] / ppq
        if beats is None:
            beats = [p[0] for p in self.ed()["points"] if not any(p is s for s in skip)]
        near = np.concatenate([near, np.array([pb for pb in beats if abs(pb - b) <= r], float)])
        if not len(near):
            return max(0.0, round(b * ppq) / ppq)
        return float(near[np.abs(near - b).argmin()])

    def snap_bpm(self, v, e):
        step = self.box.bpm_snap()
        if e.state & SHIFT or not step:
            return clamp_bpm(v)
        return clamp_bpm(max(step, round(v / step) * step))

    # ------------------------------------------------------------ mouse

    def on_press(self, e):
        roll, tempo = self.app.roll, self.ed()
        self.close_typing(True)
        if roll.sx is None or self.view is None:
            return
        if time.perf_counter() - self.menu_shut < MENU_CLICK_S:  # The click closing a right-click menu.
            return
        self.box.commit_typing()  # A typed BPM / formula without Enter counts first.
        roll.focus_set()  # So Space and Ctrl+Z keep working.
        self.app.key_pane = self  # Delete acts on the points picked here.
        if e.x < roll.kb_w:  # The numbers at the left: drag to scroll.
            self.drag = {"kind": "view", "y": e.y, "view": self.view}
            return
        got = self.off_mark_at(e.x, e.y)
        if got is not None:  # An arrow to an off-screen line: scroll there.
            self._off_click = (time.perf_counter(), e.x, e.y)
            return self.scroll_to_off(got)
        got = self.limit_arrow_at(e.x, e.y)
        if got is not None:  # An arrow to an off-screen Keep timing limit: scroll there.
            self._off_click = (time.perf_counter(), e.x, e.y)
            return self.scroll_to_limit(got)
        if self.after_off_click(e):  # The second click after an arrow: nothing to act on.
            return
        w = self.edges_on()
        if w is not None:  # Jump areas: a press grabs an edge, held drags it.
            self.cancel_placing()
            if self.live_line() is not None:
                self.live = None
            self.drag = {"kind": "edge"}
            w.edge_press(e)
            return
        if self.placing:  # Adding a catch-up: yellow area, then teal.
            if self.placing["step"] == 1:
                kind = "fill1" if self.placing.get("fill") else "catch1"  # Fill with tempo jumps: its area.
                self.drag = {"kind": kind, "x": e.x, "x1": e.x, "b0": roll.x2t(e.x),
                             "shift0": bool(e.state & SHIFT), "span": None}
            else:
                self.place_catch(e)
            return
        live_end = self.live_end_at(e.x, e.y)  # A line just drawn can end outside the parts.
        if live_end is None and self.point_at(e.x, e.y) is None and self.handle_at(e.x, e.y) is None:
            got = self.rebar_at(e.x, e.y)  # A change's line or its end: held drags it.
            if got is not None:
                self.drag = self.rebar_press(got, e)
                return
            if self.sig_mark_at(e.x, e.y) is not None:  # A signature's mark: the first click draws or moves nothing (a
            # double-click opens the box).
                self.drag = None
                return
        if self.box.mode == "heard" and live_end is None:  # Heard tempo, inside the Keep timing parts: a press picks
        # the run.
            run = self.run_at(roll.x2t(e.x))
            if run is None and self.box.tool.get() in DRAWS:  # Drawing may start anywhere;
                self.confirm()  # only what lands in the parts is kept (user 2026-10-24).
                self.bands = []
                b, v = self.tick_beat(roll.x2t(e.x), free=True), self.snap_bpm(self.y2b(e.y), e)
                self.drag = {"kind": "draw", "b0": b, "v0": v, "b1": b, "v1": v, "x": e.x, "y": e.y}
                return
            if run is None:
                return
            if run[0] is not self.run:
                self.confirm()
                self.run, self.sel, self.part, self.bands = run[0], [], None, []
                self.box.sync()
                self.request_redraw()
        tool = self.box.tool.get()
        self.picked()
        if live_end is not None:  # The live line's end square: moves that end.
            self.drag = {"kind": "live_end", "end": live_end}
            return
        if self.handle_at(e.x, e.y) is None:  # A bend handle keeps the line live; otherwise the edit is confirmed.
            self.confirm()
        if tool == "select" and e.state & CTRL and self.in_band(e.x):
            self.start_move(e, None, pushed=False)  # Ctrl+drag inside the Select box copies.
            self.drag["copy"] = True
            return
        if tool == "select" and self.in_band(e.x):  # Inside a kept Select box the box moves in time only, even when
        # pressed on a point.
            return self.start_move(e, None, pushed=False)
        i, j = self.point_at(e.x, e.y), self.catch_at(e.x)
        item = tempo["points"][i] if i is not None else tempo["catch"][j] if j is not None else None
        n = self.handle_at(e.x, e.y) if item is None else None
        if n is not None:
            self.drag = {"kind": "bend", "handle": n, "x": e.x, "y": e.y, "pushed": False}
            if n[0] == "catch":
                self.drag["st"], plan = plans(tempo, self.base(), self.app.ppq)[n[1]]
                self.drag["push"] = plan["push"]
            return
        if item is not None:
            if tool == "select" and e.state & CTRL:
                self.bands = []
                if self.is_sel(item):  # Ctrl+click on a picked one unpicks it.
                    return self.set_sel([s for s in self.sel if s is not item])
                self.set_sel(self.sel + [item])
            elif not (tool == "select" and self.is_sel(item)):
                self.bands = []
                self.set_sel([item])
            return self.start_move(e, item, pushed=False)
        edge = self.edge_at(e.x)
        if edge is not None:  # A catch-up's yellow left edge or teal right edge.
            kind, j = edge
            self.bands = []
            self.set_sel([tempo["catch"][j]])
            self.drag = {"kind": kind, "item": tempo["catch"][j], "x": e.x, "pushed": False}
            return
        b, v = self.tick_beat(roll.x2t(e.x), free=tool != "select"), self.snap_bpm(self.y2b(e.y), e)
        if tool == "select":
            beat = roll.x2t(e.x)
            if self.in_band(e.x) and not e.state & CTRL:
                return self.start_move(e, None, pushed=False)  # Inside a box: all picked items move in time.
            ctrl = bool(e.state & CTRL)  # Ctrl: a new box added to the kept ones (user 2026-10-22).
            was = (list(self.bands), self.part)  # Ctrl+Z during the drag restores these.
            self.part, more, self.bands = None, self.bands if ctrl else [], []
            self.drag = {"kind": "box", "x": e.x, "x1": e.x, "b0": beat, "shift0": bool(e.state & SHIFT),
                         "span": None, "before": list(self.sel), "ctrl": ctrl, "more": more, "was": was}
            self.request_redraw()
            return
        self.bands = []  # Line / Formula: click makes a point, drag makes a part.
        self.drag = {"kind": "draw", "b0": b, "v0": v, "b1": b, "v1": v, "x": e.x, "y": e.y}
        self.request_redraw()

    def start_move(self, e, item, pushed):
        """Hold the picked items for a move, time and BPM, Select too (user 2026-10-22); item is the one under the mouse
        (None: the Select box), pushed: the undo step is already made."""
        band = list(self.bands) or None
        pts = self.ed()["points"]
        pid = ids(pts)
        held = [s for s in self.sel if id(s) in pid]
        held_beats = {s[0] for s in held}
        self.drag = {"kind": "move", "grab": item, "x": e.x, "y": e.y, "pushed": pushed,
                     "orig": [(s, s[0], s[1] if id(s) in pid else None) for s in self.sel],
                     # A jump's other point moves in time too, keeping its BPM (user 2026-10-22).
                     "mates": [(p, p[0]) for p in pts if not self.is_sel(p) and p[0] in held_beats],
                     # Hand-set catch-up edges move along when many items move.
                     "starts": [(s, k, s[k]) for s in self.sel if id(s) not in pid and (band or len(self.sel) > 1)
                                for k in (3, 4) if catch_get(s, k) is not None],
                     "press": self.app.roll.x2t(e.x), "band": band, "ref": item[0] if item is not None else self.bands_reach()[0],
                     "time_only": self.box.tool.get() == "select",
                     "v0": item[1] if item is not None and self.is_point(item) else None, "db": 0.0}
        # Every catch-up's area as it is now: a move stops before areas collide or lose their yellow (user 2026-10-24).
        cs = self.ed()["catch"]
        self.drag["zones"] = {id(cs[j]): (min(st["from"], st["line"]), st["line"], st["end"]) for j, (st, _) in
                              enumerate(plans(self.ed(), self.base(), self.app.ppq)) if st["end"] is not None}
        # Heard tempo lines move with the box only when it holds a whole Keep timing part (a partial move would split
        # the part).
        moving = [s for s, _, v in self.drag["orig"] if v is not None] + [m for m, _ in self.drag["mates"]]
        got = ids(moving)
        whole = {id(q) for _, members, _, _ in self.runs() if all(id(q) in got for q in members) for q in members}
        self.drag["heards"] = [(s, [q[0] for q in heard_line(s)]) for s in moving
                               if id(s) in whole and heard_line(s)] if band else []

    def copy_drag(self, d):
        """A Ctrl+drag's first move: copies of the Select box's contents move; the originals stay."""
        self.app.push_undo(name=tr("tempo.step_copy_drag"))
        d["pushed"] = True
        # On let go, the copies are laid in like a paste.
        d["clip"] = self.clip_of(spans=self.bands) if self.bands else None
        tempo, pairs = self.ed(), []
        for s, b, v in d["orig"]:
            c = copy.deepcopy(s)
            tempo["points" if v is not None else "catch"].append(c)
            pairs.append((s, c))
        swap = {id(s): c for s, c in pairs}
        d["orig"] = [(swap[id(s)], b, v) for s, b, v in d["orig"]]
        d["starts"] = [(swap[id(s)], k, a) for s, k, a in d["starts"]]
        d["heards"] = [(swap[id(s)], bs) for s, bs in d["heards"] if id(s) in swap]
        d["copies"] = [c for _, c in pairs]
        self.sel = list(d["copies"])
        for key in ("points", "catch"):
            tempo[key].sort(key=lambda it: it[0])

    def copies_at(self, d):
        """the clip with its BPM moved along, and the beat it's laid from; None if not moved."""
        dv = next((s[1] - v for s, _, v in d["orig"] if v is not None), 0.0)
        clip = d.get("clip")
        if not (self.bands and clip and (abs(d["db"]) > 1e-12 or abs(dv) > 1e-12)):
            return None
        clip = dict(clip, points=[[p[0], clamp_bpm(p[1] + dv)] + p[2:] for p in clip["points"]])
        return clip, joined(d["band"])[0][0] + d["db"]

    def copies_preview(self):
        """While a Ctrl+drag is held: the line and its copies as letting go would lay them, or None."""
        d = self.drag
        if not d or d["kind"] != "move" or d.get("copies") is None:
            return None
        laid = self.copies_at(d)
        if laid is None:
            d.pop("laid", None)
            return None
        tempo, cop = self.ed(), ids(d["copies"])
        work = dict(tempo, **{key: [copy.deepcopy(it) for it in tempo[key] if id(it) not in cop]
                              for key in ("points", "catch")})
        new_p, new_c, spans, _ = self.lay_copies(work, *laid, self.ed_base())
        d["laid"] = spans  # where draw_drag draws the box if let go now
        return work, new_p + new_c

    def is_point(self, item):
        return any(item is p for p in self.ed()["points"])

    def on_drag(self, e):
        if e.state & 0x200 and self._pan:  # middle button pans too
            return self.pan_to(e)
        d = self.drag
        if not d:
            return
        if d["kind"] == "rebar":  # an editable time signature change held
            return self.rebar_drag(d, e)
        roll = self.app.roll
        if d["kind"] == "view":
            lo, hi = d["view"]
            top, bot = self.area()
            shift = (e.y - d["y"]) / max(1, bot - top) * (hi - lo)
            self.set_view(lo + shift, hi + shift)
            return self.request_redraw()
        if d["kind"] == "box":
            d["x1"] = e.x
            d["span"] = self.box_span(d, e)
            if d["span"] and roll.box_kept:  # one place's boxes at a time: the piano roll's / velocity pane's go
                roll.box_kept = None  # the user decided on 2026-10-22 that the other place's boxes go
                roll.request_redraw()
            inside = self.in_span(d["span"]) if d["span"] else []
            self.sel = d["before"] * d["ctrl"] + [s for s in inside if not (d["ctrl"] and
                                                                            any(s is o for o in d["before"]))]
            self.box.sync()
            return self.request_redraw()
        if d["kind"] == "edge":
            w = self.edges_on()
            if w is not None:
                w.edge_drag(e)
            return self.show_position(e)
        if d["kind"] == "live_end":
            if self.live_line() is not None:
                self.live_end_to(d["end"], e)
            return self.show_position(e)
        if d["kind"] == "draw":
            d["b1"], d["v1"] = self.tick_beat(roll.x2t(e.x), free=True), self.snap_bpm(self.y2b(e.y), e)
            d["moved"] = d.get("moved") or abs(e.x - d["x"]) >= 3 or abs(e.y - d["y"]) >= 3
            self.show_position(e)
            return self.request_redraw()
        if d["kind"] == "catch1":
            d["x1"] = e.x
            d["span"] = self.box_span(d, e)
            room = self.room(d["b0"]) if d["span"] else None  # the user decided: stops dead at another catch-up's edge
            if d["span"] and room is not None:
                lo, hi = max(d["span"][0], room[0]), min(d["span"][1], room[1])
                d["span"] = (lo, hi) if hi - lo > 1e-9 else None
            elif d["span"]:
                d["span"] = None
            return self.request_redraw()
        if d["kind"] == "fill1":  # Fill's area: anywhere, catch-ups too (they get replaced)
            d["x1"] = e.x
            d["span"] = self.box_span(d, e)
            return self.request_redraw()
        if d["kind"] == "bend":
            if not d["pushed"]:
                if abs(e.x - d["x"]) < 3 and abs(e.y - d["y"]) < 3:
                    return
                self.app.push_undo(name=tr("tempo.step_bend" if d["handle"][0] == "part" else "tempo.step_catch_bend"))
                d["pushed"] = True
            live = self.live_line()
            self.bend_to(d, e)
            kind, i = d["handle"]
            if live is not None and kind == "part" and self.ed()["points"][i] is live["first"]:
                self.live_seen()  # the live line's own bend keeps it live
            self.app.tempo_changed()
            return self.show_position(e)
        if d["kind"] in ("start", "end"):  # catch-up's yellow left edge (start) / teal right edge (end)
            if not d["pushed"]:
                if abs(e.x - d["x"]) < 3:
                    return
                self.app.push_undo(name=tr("tempo.step_catch_" + d["kind"]))
                d["pushed"] = True
            c, tick = d["item"], 1.0 / max(1, self.app.ppq)
            b = self.move_beat(roll.x2t(e.x), e)
            room = self.room(c[0], skip=c)  # the user decided: not into another catch-up's area, it stops at its edge
            if room is not None:
                b = min(max(b, room[0]), room[1])
            catch_set(c, 3, min(b, c[0] - tick)) if d["kind"] == "start" else catch_set(c, 4, max(b, c[0] + tick))
            self.app.tempo_changed()
            return self.show_position(e)
        if not d["pushed"] and d.get("copy"):
            if abs(e.x - d["x"]) < 3:
                return
            self.copy_drag(d)
        if not d["pushed"]:
            if abs(e.x - d["x"]) < 3 and abs(e.y - d["y"]) < 3:
                return
            one = d["orig"][0][2] is not None if len(d["orig"]) == 1 else None
            self.app.push_undo(name=tr("tempo.step_move_many" if one is None else "tempo.step_move" if one
                                       else "tempo.step_catch_move"))
            d["pushed"] = True
        self.move_to(d, e)
        self.app.tempo_changed()
        self.show_position(e)

    def move_to(self, d, e):
        """Moves the held items to the mouse: all by the same beats and BPM; the grabbed one snaps."""
        roll, tempo = self.app.roll, self.ed()
        one = 1.0 / max(1, self.app.ppq)
        # the user decided on 2026-10-22: a grabbed point / line goes to the mouse itself; the box keeps its distance
        at = roll.x2t(e.x) if d["grab"] is not None else d["ref"] + roll.x2t(e.x) - d["press"]
        held = [s for s, _, _ in d["orig"]] + [s for s, _ in d.get("mates", ())]
        if "to" in d:  # a place typed in the double-click box: exactly there, BPM kept
            db = d["to"] - d["ref"]
        else:
            db = (self.move_beat(at, e, held) if d["grab"] is not None else self.snap_beat(at, e)) - d["ref"]
        db = max([db] + [-b for _, b, _ in d["orig"]] + [-lo for lo, _ in d["band"] or ()])  # not before beat 0
        # the user decided on 2026-10-22 that a grabbed point / line moves BPM too, and on 2026-10-24 that the Select
        # box moves time only, like Domino
        if "to" in d:
            dv = 0.0
        elif d["v0"] is not None:
            dv = self.snap_bpm(self.y2b(e.y), e) - d["v0"]
        elif d["band"]:
            dv = 0.0
        else:
            dv = self.snap_bpm(self.y2b(e.y), e) - self.snap_bpm(self.y2b(d["y"]), e)
        vs = [v for _, _, v in d["orig"] if v is not None]
        if vs and dv:  # stops at the slowest / fastest BPM a file holds; gaps kept
            dv = min(max(dv, MIN_BPM - min(vs)), MAX_BPM - max(vs))

        def place(shift):
            for s, b, v in d["orig"]:
                s[0] = max(b + shift, 0.0 if v is not None else one)
                if v is not None:
                    s[1] = clamp_bpm(v + dv) if dv else v
            for s, b in d.get("mates", ()):
                s[0] = max(b + shift, 0.0)
            for s, k, a in d["starts"]:  # a catch-up's hand-set edges move along
                s[k] = max(0.0, a + shift)
            for s, bs in d.get("heards", ()):  # heard tempo lines move with a Select box
                for q, b in zip(heard_line(s), bs):
                    q[0] = max(0.0, b + shift)
            # the user decided on 2026-10-24: a line dragged past its hand-set edge keeps that edge where it was
            order = d.setdefault("order", {})  # two on one beat: keep the order they last had, so going back gives the
            # same line
            for key in ("points", "catch"):
                tempo[key].sort(key=lambda it: (it[0], order.get(id(it), 0)))

        moved ={id(s) for s, _, _ in d["orig"]} | {id(s) for s, _ in d.get("mates", ())}

        def clash():
            """Two points on one beat where something moved: a jump's two may share a beat, never three; points not
            moved are never touched. True when the move clashes and must stop."""
            span = self.run_span()
            if span and any(id(p) in moved and not span[0] - 1e-9 <= p[0] <= span[1] + 1e-9 for p in tempo["points"]):
                return True
            zs0 = d.get("zones")
            for c in tempo["catch"] if zs0 else ():  # a moved line inside another's area (as at the press) clashes
                if id(c) in moved and any(oid != id(c) and oid not in moved and oa + 1e-9 < c[0] < oe - 1e-9
                                          for oid, (oa, _, oe) in zs0.items()):
                    return True
            if zs0:  # a catch-up's area running into another's, or one losing its yellow area
                tempo_edited()  # the user decided on 2026-10-24: it stops where it last fitted; points too
                after = dict(tempo, points=[list(p) for p in tempo["points"]])  # the tempo as it will be when let go, a
                # point left on another tidied
                drop_loose(after["points"])
                for j, (st, _) in enumerate(plans(after, self.base(), self.app.ppq)):
                    if st["end"] is None:
                        continue
                    cid, a, e = id(tempo["catch"][j]), min(st["from"], st["line"]), st["end"]
                    was = zs0.get(cid)
                    if was and was[0] < was[1] - 1e-9 and a >= st["line"] - 1e-9 and cid not in moved:
                        return True
                    for oid, (oa, _, oe) in zs0.items():
                        if oid != cid and a < oe - 1e-9 and oa < e - 1e-9 and not (
                                was and was[0] < oe - 1e-9 and oa < was[2] - 1e-9):  # already overlapping before: not a
                                # clash
                            return True
            for key in ("points", "catch"):
                its = tempo[key]
                k = 0
                while k < len(its):  # runs of items less than half a tick apart
                    m = k
                    while m + 1 < len(its) and its[m + 1][0] - its[m][0] < one / 2:
                        m += 1
                    run = its[k:m + 1]
                    k = m + 1
                    if len(run) < 2 or not any(id(it) in moved for it in run):
                        continue
                    if key == "catch" or len(run) > 2:
                        return True
                    a, b = run
                    if id(b) in moved and id(a) not in moved:
                        b[0] = a[0]
                    elif id(a) in moved and id(b) not in moved:
                        a[0] = b[0]
            return False

        place(db)
        if d.get("copies") is not None:  # copies replace what they land on: never a clash
            d["db"] = db
        elif clash():
            place(d["db"])
            clash()  # back to the old spot's exact beat
        else:
            d["db"] = db
            d["order"] = {id(it): k for key in ("points", "catch") for k, it in enumerate(tempo[key])}
        if d["band"]:
            self.bands = [(lo + d["db"], hi + d["db"]) for lo, hi in d["band"]]

    def box_span(self, d, e):
        """The Select box being dragged as (first, last beat), both on the nearest grid line; None while a click."""
        if abs(d["x1"] - d["x"]) < BOX_STILL:
            return None
        tick, step = 1 / max(1, self.app.ppq), self.app.snap_beats()
        s0, s1 = (tick if sh else step or tick for sh in (d["shift0"], e.state & SHIFT))
        b0 = round(d["b0"] / s0) * s0
        b1 = round(self.app.roll.x2t(d["x1"]) / s1) * s1
        lo, hi = sorted((max(0.0, b0), max(0.0, b1)))
        return (lo, hi) if hi - lo > 1e-9 else None

    def in_span(self, span):
        """The points and catch-up lines between the span's beats, at any BPM."""
        lo, hi = span
        tempo = self.ed()
        return [it for it in tempo["points"] + tempo["catch"] if lo - 1e-9 <= it[0] <= hi + 1e-9]

    def in_spans(self, spans):
        """Points and catch-up lines in any of spans, each once."""
        tempo = self.ed()
        return [it for it in tempo["points"] + tempo["catch"]
                if any(lo - 1e-9 <= it[0] <= hi + 1e-9 for lo, hi in spans)]

    def bands_reach(self):
        """First and last beat the kept Select boxes cover."""
        return min(lo for lo, _ in self.bands), max(hi for _, hi in self.bands)

    def on_release(self, e):
        d, self.drag = self.drag, None
        if not d:
            return
        if d["kind"] == "rebar":  # an editable time signature change let go
            return self.rebar_let_go(d)
        roll = self.app.roll  # the ruler's tempo marks, kept as they were during a big drag
        self.after_idle(lambda: roll.draw_tempo_marks(roll.kept_box() or []))
        live = self.live_line()
        if drop_loose(self.ed()["points"]):  # a jump's first point left with nothing gliding in: dropped
            self.app.tempo_changed()
        if live is not None and d["kind"] in ("live_end", "bend"):
            self.live_seen()
        if d["kind"] == "edge":
            w = self.edges_on()
            if w is not None:
                w.edge_release()
        elif d["kind"] == "box":
            if d["span"] is None:  # the user decided on 2026-10-21: a click puts the part there and the play line there
                part = self.part_at(self.app.roll.x2t(e.x))
                pts = self.ed()["points"]
                self.bands = d["more"]  # a Ctrl+click changes nothing
                self.set_sel(d["before"] if d["ctrl"] else [], None if part is None else pts[part])
                if not d["ctrl"]:
                    self.move_line(e)
            else:
                self.bands = d["more"] + [d["span"]]  # the box stays, like the piano roll's
                self.request_redraw()
        elif d["kind"] == "draw":
            self.draw_part(d)
        elif d["kind"] == "catch1":
            if d["span"] is not None and not self.catch_free(*d["span"]):  # over another catch-up: called off
                self.cancel_placing()
            elif d["span"] is not None:  # a click does nothing: waits for a drag
                self.placing = {"step": 2, "a": d["span"][0], "b": d["span"][1], "hover": None}
                self.box.hint.config(text=tr("tempo.hint_catch2"))
            self.request_redraw()
        elif d["kind"] == "fill1":
            if d["span"] is not None:  # the area becomes a kept Select box
                self.placing, self.bands, self.sel, self.part = None, [d["span"]], [], None
                self.box.pick_tool_hint()
                self.request_redraw()
                open_melody(self.app)
        elif d["kind"] in ("start", "end", "bend"):
            if d["pushed"]:
                self.app.settle_history()
        elif d["kind"] == "move":
            if any(v is None for _, _, v in d["orig"]):  # a catch-up line let go: its edges' thick lines go
                self.request_redraw()
            if d.get("copies") is not None:  # Ctrl+drag let go: copies replace what they land on, as a paste does
                tempo, cop = self.ed(), ids(d["copies"])
                laid = self.copies_at(d)
                for key in ("points", "catch"):  # the copies only showed it: remove them, then lay them in like a paste
                    tempo[key][:] = [it for it in tempo[key] if id(it) not in cop]
                from window import rebar_paste
                if laid is not None and rebar_paste.count(laid[0]):  # signatures and editable changes come along
                    self.app.tempo_changed()
                    rebar_paste.put(self.app, *laid, tr("tempo.step_copy_drag"), push=False)
                elif laid is not None:
                    self.put_copies(*laid, None, push=False)
                else:
                    self.bands = list(d["band"] or [])
                    self.sel = self.in_spans(self.bands)
                    self.app.tempo_changed()
            if d["pushed"]:
                self.app.settle_history()
            elif d["time_only"] and not e.state & CTRL:  # a Select click: the play line there too
                if d["grab"] is not None:  # a click on one of many: select just it
                    self.bands = []
                    self.set_sel([d["grab"]])
                self.move_line(e)
        if d["kind"] not in ("box", "view", "catch1", "fill1"):
            self.app.let_go()  # tells the Hz bass the tempo changed

    def move_line(self, e):
        """Select click: moves the play line there unless playing (the user decided on 2026-10-23: it stays while
        playing)"""
        app = self.app
        if not app.player.running:
            app.set_playhead(self.snap_beat(app.roll.x2t(e.x), e))

    def end_drag(self):
        """Ctrl+Z while dragging: lets go; True if only something with no undo step yet was called off."""
        d, self.drag = self.drag, None
        only = bool(self.placing) or bool(d) and d["kind"] in ("box", "draw", "catch1", "fill1", "view") or \
            bool(d) and d.get("pushed") is False
        self.cancel_placing()
        if d and d["kind"] == "edge" and self.edges_on() is not None:  # Ctrl+Z on an edge: its last edge goes, unless
        # only pressed (then just let go)
            ch = self.edges_on().live_chain()
            only = only or ch is not None and not ch.moved
            self.edges_on().edge_release()
        if d and d["kind"] == "rebar":  # a held time signature change makes its step only at let-go: nothing earlier
        # undone
            only = True
            self.rebar_tint(None)
            self.app.status.config(text="")
        if d and d["kind"] == "box":  # restores the picks and boxes from before the press
            self.sel = list(d["before"])
            self.bands, self.part = d["was"]
            self.box.sync()
        if d:
            self.request_redraw()
        return only

    def on_quick_click(self, e):
        """A 3rd, 5th... quick click: a press, unless the BPM box a double-click just opened is open."""
        if self._typing:
            return "break"
        return self.on_press(e)

    def on_double(self, e):
        """Double-click on a point: type its BPM; elsewhere a plain press."""
        roll = self.app.roll
        if roll.sx is None or self.view is None or e.x < roll.kb_w:
            return
        if self.off_mark_at(e.x, e.y) is not None or self.limit_arrow_at(e.x, e.y) is not None or \
                self.after_off_click(e):  # a double-click on an out-of-view arrow only scrolls
            return
        if self.edges_on() is not None:  # Jump areas: a plain press, never a point's box
            return self.on_press(e)
        i = self.point_at(e.x, e.y)
        n = self.handle_at(e.x, e.y) if i is None else None
        if n is not None:  # the bend handle: back to straight / the catch-up's own curve
            self.drag = None
            return self.unbend(n)
        hit = self.rebar_at(e.x, e.y) if i is None else None
        if hit is not None:  # an editable time signature change: edit it
            self.drag = None
            return self.rebar_edit(hit[0])
        mark = self.sig_mark_at(e.x, e.y) if i is None else None
        if mark is not None:  # a time / key signature: its box, the user decided on 2026-10-26
            self.drag = None
            return self.edit_time_sig(mark[0][0]) if mark[1] == 0 else self.edit_key_sig(mark[0][0], mark[0])
        if i is None and self.box.tool.get() == "select" and getattr(self.app, "tempo_clip", None) \
                and self.catch_at(e.x) is None:  # Select double-click on empty space: pastes the copy there, snapped
                # like the piano roll's
            self.drag = None  # the user decided on 2026-10-22: Shift leaves it free
            self.app.key_pane = self
            return self.paste(self.snap_beat(roll.x2t(e.x), e))
        if i is None:
            return self.on_press(e)
        self.drag = None
        self.open_typing(i)

    def glide_end(self, b, pts=None):
        """The lone point on beat b where a curve arrives, or None. pts: the line (default: the one edited)."""
        pts = self.ed()["points"] if pts is None else pts
        on = [i for i, p in enumerate(pts) if abs(p[0] - b) < 1e-9]
        if len(on) != 1 or on[0] == 0:
            return None
        p, q = pts[on[0] - 1], pts[on[0]]
        return q if p[2] != "hold" and p[1] != q[1] else None

    def add_point(self, b, v):
        """Adds a held step at beat b with BPM v, like a Domino click, the part around it unchanged (user 2026-10-24; a
        jump on a glide's end: 2026-10-22); returns it, or None if nothing changes."""
        pts = self.ed()["points"]
        end = self.glide_end(b)
        if end is not None and abs(end[1] - clamp_bpm(v)) < 1e-9:
            return None
        if end is None and any(abs(p[0] - b) < 1e-9 for p in pts):
            item = [p for p in pts if abs(p[0] - b) < 1e-9][-1]
            if abs(item[1] - clamp_bpm(v)) < 1e-9:
                return None
            self.app.push_undo(name=tr("tempo.step_bpm"))
            item[1] = clamp_bpm(v)
            drop_loose(pts)
            self.sel = [item] if any(p is item for p in pts) else []
            self.part = None
            self.app.tempo_changed()
            return item
        self.app.push_undo(name=tr("tempo.step_add"))
        before = [p for p in pts if p[0] < b]
        after = [p for p in pts if p[0] > b]
        if end is None and before and after:  # inside a part: the part stays as it was around the click
            owner, nxt = before[-1], after[0]
            if owner[2] != "hold" and owner[1] != nxt[1]:  # a ramp: the click lasts up to its next step
                ppq = max(1, self.app.ppq)
                every, off = step_of(owner, max(1, int(self.ed().get("every", EVERY))))  # the ramp's own steps
                a, t = math.ceil(owner[0] * ppq - 1e-9), round(b * ppq)
                a += off - (every if off else 0)
                back = (a + ((t - a) // every + 1) * every) / ppq
                if back < nxt[0] - 1e-9:
                    split_at(pts, back, self.ed_base())
            split_at(pts, b, self.ed_base())
        at = sum(1 for p in pts if p[0] < b + 1e-9)
        kind = part_kind(pts[at - 1] if at > 0 else None, self.box.draw_scale)
        kind[0], kind[1], kind[4] = "hold", "", list(BEND)
        if end is not None:  # a jump: the ramp leaving there goes on from the new BPM, the user decided on 2026-10-24
            kind = copy.deepcopy(end[2:])
            end[2], end[3], end[6] = "hold", "", list(BEND)
        item = [float(end[0] if end is not None else b), clamp_bpm(v), *kind]
        pts.insert(at, item)
        drop_loose(pts)  # the cut point counts as an arrival only where a ramp comes in
        self.sel, self.part = [item], None
        self.app.tempo_changed()
        return item

    def draw_part(self, d):
        """Linear / Curve / Formula let go: lays a part from the press to here."""
        b0, v0, b1, v1 = d["b0"], d["v0"], d["b1"], d["v1"]
        if b1 < b0:
            b0, v0, b1, v1 = b1, v1, b0, v0
        kind = DRAWS[self.box.tool.get()]
        text = self.box.draw_formula if kind == "formula" else ""
        if not d.get("moved") or b1 - b0 < 0.5 / max(1, self.app.ppq):  # a click: adds one point, the user decided on
        # 2026-10-22
            b0, v0 = d["b0"], d["v0"]
            if self.box.mode != "heard" or self.run_at(b0) is not None:  # heard tempo: only inside the parts
                self.add_point(b0, v0)
            return
        if self.box.mode == "heard":  # heard tempo: each Keep timing part crossed keeps its own stretch, cut where it
            # starts / ends; the rest is dropped (the user decided on 2026-10-24)
            got = [r[0] for r in self.runs() if r[2] < b1 - 1e-9 and (r[3] is None or r[3] > b0 + 1e-9)]
            if not got:
                return self.request_redraw()
            if len(got) > 1:  # several parts: laid in at once, one undo step, not live
                self.app.push_undo(name=tr("tempo.step_draw"))
                for p in got:
                    self.run, self.sel, self.part, self._ed = p, [], None, None
                    self.lay_part(b0, v0, b1, v1, kind, text)
                self.box.sync()
                return
            if got[0] is not self.run:
                self.run, self.sel, self.part, self.bands = got[0], [], None, []
                self.box.sync()
        pts = self.ed()["points"]
        self.app.push_undo(name=tr("tempo.step_draw"))
        base = copy.deepcopy(pts)
        first = self.lay_part(b0, v0, b1, v1, kind, text)
        # live until Enter / Esc / a click elsewhere (the user decided on 2026-10-22): its end squares move it, laid
        # again over the points as they were before
        self.live = {"base": base, "ends": [[b0, v0], [b1, v1]], "first": first}
        self.live_seen()

    def lay_part(self, b0, v0, b1, v1, kind, text, like=None, beats=None):
        """Lays a part (b0, v0) to (b1, v1) over the points there; returns its first point."""
        pts = self.ed()["points"]
        first = self.laid(pts, b0, v0, b1, v1, kind, text, self.ed_base(), like, True, beats)[1]
        self.sel, self.part = [], first
        self.app.tempo_changed()
        return first

    def laid(self, pts, b0, v0, b1, v1, kind, text, base, like=None, inplace=False, beats=None):
        """Returns (pts with the part laid in, its first point); only its own stretch changes, a copy unless inplace
        (the user decided on 2026-10-24). Speed: only the points near b0..b1 are copied (a 35,000-point line took 0.3 s
        a drag step)."""
        if b1 < b0:
            b0, v0, b1, v1 = b1, v1, b0, v0
        lo, hi = self.laid_window(pts, b0, b1, beats)
        if inplace:
            win = pts[lo:hi]
            first = self._laid(win, b0, v0, b1, v1, kind, text, base, like)
            pts[lo:hi] = win
            return pts, first
        win = copy.deepcopy(pts[lo:hi])
        first = self._laid(win, b0, v0, b1, v1, kind, text, base, like)
        return pts[:lo] + win + pts[hi:], first

    def window_beats(self, pts):
        """The points' beats if laid() may work on a window of them (sorted, no loose point), else None; cached per
        tempo change."""
        key = (id(pts), len(pts), tempo_version())
        ok = self._laid_ok
        if ok is None or ok[0] != key:
            beats = [p[0] for p in pts]
            fine = all(a <= b for a, b in zip(beats, beats[1:]))
            if fine:
                test = [p[:3] for p in pts]
                fine = not drop_loose(test)
            ok = self._laid_ok = (key, beats if fine else None)
        return ok[1]

    def laid_window(self, pts, b0, b1, beats=None):
        """(lo, hi): the points laid() works on for a part b0..b1; the whole line when it must."""
        n = len(pts)
        known = beats is not None
        if not known:
            beats = self.window_beats(pts)
        if beats is None or n < 64 or len(beats) != n:
            return 0, n
        lo = max(0, bisect.bisect_right(beats, b0 + 1e-9) - 3)  # two points before the one holding at b0
        hi = min(n, bisect.bisect_right(beats, b1 + 1e-9) + 2)  # two points after the one holding at b1
        # never cut through points sharing one beat
        while lo > 0 and (beats[lo - 1] == beats[lo] or lo + 1 < n and beats[lo] == beats[lo + 1]):
            lo -= 1
        while hi < n and beats[hi] == beats[hi - 1]:
            hi += 1
        if any(pts[k][0] != beats[k] for k in range(lo, hi)):  # a cached window for another line: worked out again
            if known:
                return self.laid_window(pts, b0, b1)
            self._laid_ok = None
            beats = [p[0] for p in pts]
            if all(a <= b for a, b in zip(beats, beats[1:])) and not drop_loose([p[:3] for p in pts]):
                return self.laid_window(pts, b0, b1, beats)
            return 0, n
        return lo, hi

    def _laid(self, work, b0, v0, b1, v1, kind, text, base, like):
        """Lay one tempo part from b0 to b1 over work (in place); returns its first point."""
        held = [p for p in work if p[0] <= b0 + 1e-9]
        first = [float(b0), clamp_bpm(v0), kind, text, self.box.draw_scale, bool(held) and keeps(held[-1]),
                 list(BEND)]
        if first[5] and heard_of(held[-1]):  # copy the heard line along inside a Keep timing run
            first.append(copy.deepcopy(held[-1][7]))
        if like is not None:
            first[2:] = copy.deepcopy(like[2:])
        under = [p for p in work if p[0] <= b1 + 1e-9]
        owner = under[-1] if under else None
        on_end = owner is not None and abs(owner[0] - b1) < 1e-9  # the end lands on a point of its own: it plays on
        steady = owner is None or owner[2] == "hold" or not any(p[0] > b1 + 1e-9 for p in work)
        kind_after = part_kind(owner, self.box.draw_scale)
        kind_after[0], kind_after[1], kind_after[4] = "hold", "", list(BEND)
        last = [float(b1), clamp_bpm(v1), *kind_after]
        # where Keep timing or its heard line changes: a point keeps what was there
        was, edges = (first[5], heard_line(first)), []
        for p in work:
            if b0 + 1e-9 < p[0] < b1 - 1e-9 and (keeps(p), heard_line(p)) != was:
                was = keeps(p), heard_line(p)
                edges.append((p[0], keeps(p), copy.deepcopy(p[7]) if keeps(p) and heard_of(p) else None))
        had = ids(work)
        self.lay_points(work, [first, last], [(b0, b1)], base)
        if steady and not on_end and any(p is last for p in work):  # a held tempo carries on past the end: drop the
            # extra points there
            work[:] = [p for p in work if not (abs(p[0] - b1) < 1e-9 and id(p) not in had and p is not last)]
            drop_loose(work)
        for x, keep, heard in edges:
            p = split_at(work, x, base)
            p[5] = keep
            set_heard(p, heard)
        return first

    # ------------------------------------------------------------ the line just drawn, live (user 2026-10-22)

    def live_line(self):
        """The live line if the tempo is unchanged since it was drawn, else None."""
        lv = self.live
        if lv is not None and tempo_text(self.ed()) != lv["seen"]:
            self.live = lv = None
        return lv

    def live_seen(self, said=False):
        """Mark the live line's change done. said: App.tempo_changed already ran."""
        if self.live is not None:
            if not said:
                tempo_edited()
            self.live["seen"] = tempo_text(self.ed())

    def live_end_at(self, x, y):
        """0 / 1 when the mouse is on the live line's start / end square, else None."""
        lv = self.live_line()
        if lv is None:
            return None
        roll, r = self.app.roll, 7 * self.scale
        for k, (b, v) in enumerate(lv["ends"]):
            if abs(roll.t2x(b) - x) <= r and abs(float(self.b2y(v)) - y) <= r:
                return k
        return None

    def live_end_to(self, k, e):
        """Drag the live line's end k to the mouse (snapped), then lay it again."""
        lv = self.live
        # heard tempo may pass the part's ends: cut off there afterwards
        b = self.move_beat(self.app.roll.x2t(e.x), e, beats=[p[0] for p in lv["base"]] + [
            x for x in self.run_span() or () if x != math.inf])
        ends = [list(p) for p in lv["ends"]]
        ends[k] = [b, self.snap_bpm(self.y2b(e.y), e)]
        if abs(ends[0][0] - ends[1][0]) < 0.5 / max(1, self.app.ppq):
            return
        was = lv["ends"]
        lv["ends"] = ends
        old = lv["first"]
        # restore just the stretch the line was and will be laid over (copying all was slow)
        base, pts = lv["base"], self.ed()["points"]
        if "beats" not in lv:
            lv["beats"] = self.window_beats(base)
        span = [ends[0][0], ends[1][0], was[0][0], was[1][0]]
        lo, hi = self.laid_window(base, min(span), max(span), lv["beats"])
        pts[lo:len(pts) - (len(base) - hi)] = copy.deepcopy(base[lo:hi])
        (b0, v0), (b1, v1) = ends
        lv["first"] = self.lay_part(b0, v0, b1, v1, old[2], old[3], like=old, beats=lv["beats"])
        self.live_seen(said=True)
        self.app.changed_in_step()  # the line's own undo step: the file counts as changed

    def dense_key(self):
        app = self.app
        return (tempo_key(app.tempo), self.base(), app.ppq, app.beats, id(app.rendered), id(app.loaded),
                map_key(app.loaded_map))

    def dense_now(self):
        """Beats where notes are too close for a Keep timing tempo; re-worked shortly after changes stop."""
        if self._dense[0] != self.dense_key() and self._dense_job is None:
            self._dense_job = self.after(DENSE_WAIT_MS, self.work_dense)
        return self._dense[1]

    def dense_at(self, x):
        """True when x is within 3 px of a "notes too close" line."""
        dense, roll, r = self._dense[1], self.app.roll, 3 * self.scale
        if not dense or roll.sx is None:
            return False
        i = bisect.bisect_left(dense, roll.x2t(x - r))
        return i < len(dense) and roll.t2x(dense[i]) <= x + r

    def work_dense(self):
        self._dense_job = None
        if self.drag or getattr(self.app, "notes_late", False):  # wait while dragging or notes are late
            self._dense_job = self.after(DENSE_WAIT_MS, self.work_dense)
            return
        key, app = self.dense_key(), self.app
        if key == self._dense[0] or not self.winfo_ismapped():  # hidden: the next drawing asks again
            return
        notes = app.rendered
        # notes only: CC messages give way in the export
        ticks = np.concatenate([notes[:, 0], notes[:, 1]]) if len(notes) else np.zeros(0, np.int64)
        lm, loose = app.loaded, None
        if lm is not None and any(len(p) > 5 and p[5] is True for p in app.tempo["points"]):
            if lm._anchors is None:  # read the loaded MIDI's note ticks first, on a thread
                self.read_anchors(lm)
                return
            # as the export writes them: the loaded MIDI's notes and CC messages + the shapes'
            cc = app.cc_messages(app.ppq, self.base())
            anchors = anchors_shown(lm, app.loaded_map)  # as shown, after Change visual time signature
            ticks = sorted_union([anchors[0], ticks.astype(np.int64)])  # sorted union; faster than np.union1d
            loose = sorted_union([anchors[1], np.array([m[0] for ms in cc.values() for m in ms], np.int64)])
        limits = {"dense": [], "gave": [], "unfit": [], "moved": []}
        if any(len(p) > 5 and p[5] is True for p in app.tempo["points"]):
            # loaded MIDI: notes keep their file time; tempo as shown when bars were changed
            heard = loaded_map.heard(app.loaded_map, file_tempos(lm)) if lm is not None else None
            if loose is None:  # CC messages give way a tick (shown in orange)
                cc = app.cc_messages(app.ppq, self.base())
                loose = np.array([m[0] for ms in cc.values() for m in ms], np.int64)
            # worked out on a thread (huge songs froze the window); _dense_job stays set until the marks are drawn
            far = max([int(ticks.max()) // max(1, app.ppq) if len(ticks) else 0]
                      + [int(p[0]) for p in app.tempo["points"]])  # far: the furthest beat (notes count one bar each)
            if len(ticks) + len(loose) + far < DENSE_THREAD_FROM:  # a usual song: worked out at once
                try:
                    limits = limit_spots(app.tempo, self.base(), app.ppq, app.beats, ticks, heard, loose)
                except (MemoryError, MidiError):
                    pass
                self.put_limits(key, limits)
                return
            job = self._dense_job = {"done": False, "got": None}
            args = (copy.deepcopy(app.tempo), self.base(), app.ppq, app.beats, ticks, heard, loose)

            def run():
                try:
                    job["got"] = limit_spots(*args)
                except (MemoryError, MidiError):  # MidiError: a Keep timing part too long to work out; the export says
                # why.
                    pass
                except Exception as e:  # logged like any error; no marks
                    job["error"] = e
                job["done"] = True
            threading.Thread(target=run, daemon=True, name="keep timing marks").start()
            self.after(DENSE_POLL_MS, lambda: self.dense_done(job, key))
            return
        self.put_limits(key, limits)

    def dense_done(self, job, key):
        """Thread finished? Draw its marks (if nothing changed), else poll again."""
        if not job["done"]:
            if self._dense_job is job:
                self.after(DENSE_POLL_MS, lambda: self.dense_done(job, key))
            return
        if self._dense_job is job:
            self._dense_job = None
        if "error" in job:
            raise job["error"]
        self.put_limits(key, job["got"] or {"dense": [], "gave": [], "unfit": [], "moved": []})

    def put_limits(self, key, limits):
        self._limits = {k: sorted(set(v)) for k, v in limits.items()}
        self._dense = (key, self._limits["dense"])
        self.request_redraw()

    def read_anchors(self, lm):
        """Read the loaded MIDI's note ticks on a thread, then work out the lines."""
        if getattr(lm, "_anchor_job", None) is None:
            job = lm._anchor_job = {"done": False}

            def run():
                try:
                    lm.anchors()
                except Exception as e:  # file changed or gone: no lines; anything else is logged
                    from files.midi_read import Cancelled, MidiError
                    if not isinstance(e, (OSError, MidiError, Cancelled)):
                        from files import errors
                        errors.write_log(type(e), e, e.__traceback__, "(reading the loaded MIDI's note ticks)")
                job["done"] = True
            threading.Thread(target=run, daemon=True, name="loaded note ticks").start()
        if lm._anchor_job["done"]:
            lm._anchor_job = None
            if lm._anchors is None:
                return
            self._dense_job = self.after_idle(self.work_dense)
        else:
            self._dense_job = self.after(100, lambda: self.read_anchors(lm))

    def edges_on(self):
        """The Fill with tempo jumps window if it's in "Where I click" mode, else None."""
        w = getattr(self.app, "melody_window", None)
        return w if w is not None and w.edge_window() else None

    def confirm(self):
        """Finish the live line or Jump areas chain; True if there was one."""
        w = self.edges_on()
        if w is not None and w.finish_chain():
            return True
        if self.live_line() is None:
            self.live = None
            return False
        self.live = None
        self.request_redraw()
        return True

    def add_catch(self, b):
        cs = self.ed()["catch"]
        b = max(float(b), 1.0 / max(1, self.app.ppq))
        if any(abs(c[0] - b) < 1e-9 for c in cs):
            return
        self.app.push_undo(name=tr("tempo.step_catch_add"))
        item = [b, "flat", ""]
        cs.insert(sum(1 for c in cs if c[0] < b), item)
        self.sel, self.part = [item], None
        self.app.tempo_changed()

    def on_right(self, e):
        roll = self.app.roll
        self.close_typing(True)
        if roll.sx is None or self.view is None or e.x < roll.kb_w or self.drag:
            return
        if self.placing:  # right-click cancels adding a catch-up
            return self.cancel_placing()
        w = self.edges_on()
        if w is not None and w.finish_chain():  # Jump areas: right-click finishes the chain
            return
        self.app.key_pane = self
        if self.box.mode == "heard":  # another part's heard line: pick that part first
            run = self.run_at(roll.x2t(e.x))
            if run is not None and run[0] is not self.run:
                self.confirm()
                self.run, self.sel, self.part, self.bands = run[0], [], None, []
                self.box.sync()
        self.picked()
        n = self.handle_at(e.x, e.y)
        if n is not None:  # the bend handle has its own menu
            return self.handle_menu(e, n)
        tempo = self.ed()
        i, j = self.point_at(e.x, e.y), self.catch_at(e.x)
        item = tempo["points"][i] if i is not None else tempo["catch"][j] if j is not None else None
        pin = self.pin_at(e.x) if item is None else None
        if pin is not None:  # thick line: offer to forget it
            return self.pin_menu(e, *pin)
        on_edge = item is None and self.edge_at(e.x) is not None
        on_edge = on_edge or item is None and (self.sig_mark_at(e.x, e.y) is not None  # a signature's mark or an
        # editable change's line
                                               or self.rebar_at(e.x, e.y) is not None)
        if item is None and not on_edge and not self.in_band(e.x):  # empty space: the menu waits to see if it's a
        # double right-click
            self.drop_menu_wait()  # a double right-click (user)
            self.menu_wait = self.after(DOUBLE_MS, lambda: self.right_menu(e, None))
            return
        self.right_menu(e, item)

    def in_band(self, x):
        beat = self.app.roll.x2t(x)
        return any(lo <= beat <= hi for lo, hi in self.bands)

    def ramp_step_at(self, x):
        """Ramp Interval (ticks) under pixel x, its own else the box's; None if no ramp."""
        tempo = self.ed()
        pts = tempo["points"]
        b = self.app.roll.x2t(x)
        i = bisect.bisect_right(pts, b, key=lambda p: p[0]) - 1
        if 0 <= i < len(pts) - 1 and pts[i][2] != "hold" and pts[i][1] != pts[i + 1][1] and b < pts[i + 1][0]:
            return step_of(pts[i], tempo.get("every", EVERY))[0]
        return None

    def band_at(self, x):
        """(first, last beat) of the Select box group under pixel x (touching boxes joined); None outside."""
        beat = self.app.roll.x2t(x)
        on = [b for b in self.bands if b[0] <= beat <= b[1]]
        if not on:
            return None
        lo, hi = min(b[0] for b in on), max(b[1] for b in on)
        grew = True
        while grew:
            grew = False
            for a, b in self.bands:
                if a <= hi + 1e-9 and b >= lo - 1e-9 and (a < lo or b > hi):
                    lo, hi, grew = min(lo, a), max(hi, b), True
        return lo, hi

    def drop_menu_wait(self):
        if self.menu_wait:
            self.after_cancel(self.menu_wait)
            self.menu_wait = None

    def on_double_right(self, e):
        """Double right-click toggles Select and the last pencil (user, like the piano roll); not in a Select box or
        with the left button held."""
        if self.drag or e.state & 0x100:
            return
        if self.placing or self.in_band(e.x) or e.x < self.app.roll.kb_w:
            return self.on_right(e)
        self.drop_menu_wait()
        self.box.toggle_select()
        self.on_motion(e)

    def right_menu(self, e, item):
        """Right-click menu: add catch-up here, edge back to automatic, delete."""
        self.menu_wait = None
        tempo = self.ed()
        menu = tk.Menu(self, tearoff=0)
        def sep():  # a line between groups, not at the top (user 2026-10-24)
            if menu.index("end") is not None:
                menu.add_separator()
        on_mark = item is None and self.sig_menu_items(menu, e)  # time / key signature marks: their own items
        if not on_mark and item is None and self.bands and self.in_band(e.x) and self.box.mode == "visual":
            sep()  # Change visual time signature: only from a kept Select box (user 2026-11-12)
            self.rebar_item(menu, self.band_at(e.x))
        zone = self.zone_at(e.x) if item is None and not on_mark else None
        if not on_mark and self.box.mode == "visual" and zone is None:  # catch-ups: visual tempo only, not inside
        # another's area
            sep()  # never inside another one's area (user)
            menu.add_command(label=tr("tempo.add_catch"), command=self.start_placing)
        if not on_mark and item is None and self.box.mode == "visual":  # tempo jumps that follow the melody
            menu.add_command(label=tr("melody.menu"), command=self.start_fill)
        edge =self.edge_at(e.x) if item is None else None
        worked = plans(tempo, self.base(), self.app.ppq) if edge else []
        for k, kind, key in ((3, "start", "tempo.catch_auto"), (4, "end", "tempo.catch_end_auto")):
            n = edge[1] if edge and edge[0] == kind else None
            # an edge set by hand and used (a waiting one has its own menu)
            if n is not None and worked[n][0]["manual" if k == 3 else "manual_end"]:
                sep()
                menu.add_command(label=tr(key), command=lambda c=tempo["catch"][n], k=k: self.auto_edge(c, k))
        if zone is not None:  # anywhere in its yellow / teal area (user 2026-10-24: the line was hard to hit)
            sep()
            menu.add_command(label=tr("tempo.delete_catch"),
                             command=lambda c=tempo["catch"][zone]: self.delete_items([c]))
        if item is not None:  # right-click doesn't delete (user)
            gone = self.sel if self.is_sel(item) else [item]
            sep()
            menu.add_command(label=tr("tempo.delete"), command=lambda: self.delete_items(gone))
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()
            # Windows: the menu waits here; the click that closed it reaches the pane and only closes the menu (user
            # 2026-10-23)
            self.menu_shut = time.perf_counter()

    def pin_menu(self, e, c, k):
        """Right-click menu of a thick line (a waiting edge set by hand): forget it."""
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=tr("tempo.forget_pin"), command=lambda: self.forget_pin(c, k))
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()
            self.menu_shut = time.perf_counter()

    def auto_edge(self, c, k):
        """Put a catch-up's yellow start (k=3) or teal end (k=4) back to automatic."""
        if catch_get(c, k) is not None:
            self.app.push_undo(name=tr("tempo.step_catch_start" if k == 3 else "tempo.step_catch_end"))
            catch_set(c, k, None)
            self.app.tempo_changed()

    def delete_items(self, gone, name=None):
        """Delete these points / catch-up lines in one undo step; name overrides the default."""
        tempo = self.ed()
        alive = ids(tempo["points"] + tempo["catch"])
        gone = [g for g in gone if id(g) in alive]
        if not gone:
            return
        if name is None and len(gone) > 1:
            name = tr("tempo.step_delete_many")
        elif name is None:
            name = tr("tempo.step_delete" if self.is_point(gone[0]) else "tempo.step_catch_delete")
        self.app.push_undo(name=name)
        out = ids(gone)
        for key in ("points", "catch"):
            tempo[key][:] = [it for it in tempo[key] if id(it) not in out]
        self.sel = [s for s in self.sel if id(s) not in out]
        self.app.tempo_changed()

    def delete_picked(self):
        """Delete key while this pane was clicked last: always takes the key (never the piano roll's shapes, which may
        be off screen); picked items and boxes go; nothing during a drag (user 2026-10-22)"""
        self.picked()
        if self.drag:
            return True
        tempo = self.ed()
        if self.sel and len(self.sel) == len(tempo["points"]) + len(tempo["catch"]):  # all picked, e.g. Ctrl+A: delete
        # them all
            self.delete_items(list(self.sel), tr("tempo.step_delete_many"))
        elif self.bands and self.sel:  # empty the boxes' stretch; the tempo around it kept, as a cut
            self.empty_spans(self.bands, tr("tempo.step_delete_many"))
        elif self.sel:
            self.delete_items(list(self.sel))
        if self.bands:
            self.bands = []
            self.request_redraw()
        return True

    # ------------------------------------------------------------ copy / paste (user 2026-10-21, like Domino)

    # A copy holds the tempo cut at its boxes' edges; a paste changes only the stretch between them, and the pasted part
    # meets the edges as copied (a jump if they differ); Cut / Delete with a box only take points out (user 2026-10-22,
    # 2026-10-26)

    def clip_of(self, spans=None, items=None):
        """Copy from boxes (spans) or picked items; None if nothing; beats from the copy's start; signature / key /
        rebar extras (user 2026-11-15)"""
        tempo, base = self.ed(), self.ed_base()
        more = None
        if spans:
            from window import rebar_paste
            more = rebar_paste.extras(self.app, joined(spans))
            if not rebar_paste.count(more):
                more = None
        if spans:
            spans = joined(spans)
            src = copy.deepcopy(tempo["points"])
            if src:
                for lo, hi in spans:
                    split_at(src, lo, base)
                    split_at(src, hi, base)
            pts = []
            for lo, hi in spans:
                at = [p for p in src if lo - 1e-9 <= p[0] <= hi + 1e-9]
                first = [p for p in at if abs(p[0] - lo) < 1e-9]
                last = [p for p in at if abs(p[0] - hi) < 1e-9] if hi - lo > 1e-9 else []
                pts += first[-1:] + [p for p in at if lo + 1e-9 < p[0] < hi - 1e-9] + last[:1]
            cs = self.in_spans(spans)
        else:
            alive = ids(items)
            pts = [copy.deepcopy(p) for p in tempo["points"] if id(p) in alive]
            cs = [c for c in tempo["catch"] if id(c) in alive]
            beats = [it[0] for it in pts + cs]
            if not beats:
                return None
            lo, hi = min(beats), max(beats)
            if hi - lo > 1e-9:  # picked edge pairs: keep only the tempo leaving the start and arriving at the end
                at_lo = [p for p in pts if abs(p[0] - lo) < 1e-9]
                at_hi = [p for p in pts if abs(p[0] - hi) < 1e-9]
                gone = ids(at_lo[:-1] + at_hi[1:])
                pts = [p for p in pts if id(p) not in gone]
            spans = [(lo, hi)]
        pid = ids(tempo["points"])
        cs = [c for c in cs if id(c) not in pid]
        if not pts and not cs and more is None:
            return None
        lo = spans[0][0]
        clip_c = []
        for c in cs:
            item = [c[0] - lo] + list(c[1:3])
            for k in (3, 4):
                catch_set(item, k, None if catch_get(c, k) is None else catch_get(c, k) - lo)
            for k in (5, 6, 7):
                catch_set(item, k, catch_get(c, k))
            clip_c.append(item)
        out = [[p[0] - lo] + copy.deepcopy(p[1:]) for p in pts]
        for p in out:  # heard tempo lines move with the copy's start
            shift_heard(p, -lo, None)
        # every: the Interval box's value now; ramps without their own step as copied (user 2026-11-12)
        clip = {"from": lo, "length": spans[-1][1] - lo, "points": out, "catch": clip_c,
                "spans": [(a - lo, b - lo) for a, b in spans], "every": self.app.tempo.get("every", EVERY)}
        if more is not None:
            clip.update(more)
        return clip

    def copy(self, domino=None):
        """Copy boxes, picked items or the picked part; domino: True = Copy to Domino, None = if the Ctrl+C option is
        ticked (user 2026-11-01)"""
        pts, pick = self.ed()["points"], self.picked()
        if self.bands:
            clip = self.clip_of(spans=self.bands)
        elif self.sel:
            clip = self.clip_of(items=self.sel)
        elif pick and pick[0] == "part" and pick[1] + 1 < len(pts):  # a part picked: copy from its start to its end
            clip = self.clip_of(spans=[(pts[pick[1]][0], pts[pick[1] + 1][0])])
        else:
            clip = None
        if clip is None:
            self.app.status.config(text=tr("tempo.copy_nothing"))
            return False
        clip["n"] = self.app.copy_stamp()  # newer than shape copies, so the track list's Ctrl+V pastes this
        self.app.tempo_clip = clip
        self.app.drop_own_copy()  # drop Spiderweb's older copy from the clipboard
        n = len(clip["points"]) + len(clip["catch"])
        from window.rebar_paste import count
        m = count(clip)
        self.app.status.config(text=trn("tempo.copied_marks", n + m, n=n + m) if m else trn("tempo.copied", n, n=n))
        if domino or domino is None and self.app.copy_domino.get():
            self.app.tempo_to_domino(clip, quiet=not domino)
        return True

    def cut(self):
        """Ctrl+X: copy, then empty the boxes (or delete the picked ones) in one undo step."""
        if not self.copy():
            return
        if self.bands:
            self.empty_spans(self.bands, tr("tempo.step_cut"))
        else:
            self.delete_items(list(self.sel), tr("tempo.step_cut"))

    def empty_spans(self, spans, name, push=True):
        """Empties the boxes: the tempo arriving at each start holds on to the next point, a curve is cut there first so
        the line before stays (user 2026-10-26). push False = in the caller's undo step."""
        tempo, base = self.ed(), self.ed_base()
        spans = [(lo, hi) for lo, hi in joined(spans) if hi - lo > 1e-9]
        if not spans:
            return
        if push:
            self.app.push_undo(name=name)
        tempo["catch"][:] = [c for c in tempo["catch"] if not any(lo - 1e-9 <= c[0] < hi - 1e-9 for lo, hi in spans)]
        pts = tempo["points"]
        for lo, hi in spans:
            if not any(lo - 1e-9 <= p[0] < hi - 1e-9 for p in pts):
                continue
            keep = None
            before = [p for p in pts if p[0] < lo - 1e-9]
            if before and before[-1][2] != "hold":  # a curve arriving at or crossing the start is held from there
                on = [p for p in pts if abs(p[0] - lo) < 1e-9]
                keep = on[0] if on else split_at(pts, lo, base)
                keep[2:4] = ["hold", ""]
            pts[:] = [p for p in pts if p is keep or not lo - 1e-9 <= p[0] < hi - 1e-9]
        alive = ids(pts + tempo["catch"])
        self.sel = [s for s in self.sel if id(s) in alive]
        self.app.tempo_changed()

    def paste(self, at=None):
        """Paste the copied tempo at the play line (or at: a beat), gaps kept, replacing what was there."""
        clip = getattr(self.app, "tempo_clip", None)
        if not clip:
            self.app.status.config(text=tr("tempo.paste_nothing"))
            return
        if at is None:
            at, sb = self.app.playhead, self.app.snap_beats()
            if sb:
                at = round(at / sb) * sb
        at = self.tick_beat(at, skip=self.ed()["points"])
        from window import rebar_paste
        if rebar_paste.count(clip):  # signatures / editable changes go along (user 2026-11-15)
            rebar_paste.put(self.app, clip, at, tr("tempo.step_paste"))
            return
        self.put_copies(clip, at, tr("tempo.step_paste"))

    def put_copies(self, clip, at, name, push=True, stay=False, teal=True):
        """Pastes clip at beat at, replacing what its boxes hold there. push: own undo step. stay: first point stays.
        teal: a start inside a catch-up's teal area moves to its end."""
        if push:
            self.app.push_undo(name=name)
        new_p, new_c, spans, note = self.lay_copies(self.ed(), clip, at, self.ed_base(), stay, teal)
        if note:
            self.app.status.config(text=tr(note))
        self.bands, self.sel, self.part = [(lo, hi) for lo, hi in spans if hi > lo], new_p + new_c, None
        self.app.tempo_changed()

    def lay_copies(self, tempo, clip, at, base, stay=False, teal=True):
        """Pastes clip onto tempo in place; returns (new points, new catch-ups, stretches, status key or None). base:
        BPM before the first point. teal: a start inside a catch-up's teal area moves to its end (user 2026-10-24: the
        copy had replaced its end point); not for Domino pastes."""
        one, note = 1.0 / max(1, self.app.ppq), None
        for _ in range(len(tempo["catch"]) + 1) if teal else ():
            hit = next(((st, c) for st, c in zip(stretches(tempo, self.base()), tempo["catch"])
                        if st["end"] is not None and st["line"] + 1e-9 < at <= st["end"] + 1e-9), None)
            if hit is None:
                break
            st, c = hit
            if at < st["end"] - 1e-9:
                at, note = st["end"], "tempo.paste_after_catch"
            if catch_get(c, 4) is None and clip["points"]:  # Replaces the point at the end: keeps the catch-up's end by
                # hand. Not for a catch-up-only copy.
                catch_set(c, 4, st["end"])
            if at >= st["end"] - 1e-9:
                break
        spans = joined([(at + a, at + b) for a, b in clip.get("spans") or [(0.0, clip["length"])]])
        new_p = [[max(0.0, p[0] + at)] + copy.deepcopy(p[1:]) for p in clip["points"]]
        for p in new_p:
            shift_heard(p, at)
        new_c = []
        cs = clip["catch"]
        if cs and self.box.mode == "heard":
            cs, note = [], "tempo.paste_no_catch"
        for c in cs:
            item = [max(one, c[0] + at)] + list(c[1:3])
            for k in (3, 4):
                v = catch_get(c, k)
                catch_set(item, k, None if v is None else max(0.0, v + at))
            for k in (5, 6, 7):
                catch_set(item, k, catch_get(c, k))
            new_c.append(item)
        was = clip.get("every")  # Copied ramp steps are kept when Interval has changed since.
        if was is not None and was != self.app.tempo.get("every", EVERY):
            stamp_steps({"points": new_p, "catch": new_c}, was)
        inside = lambda x: any(lo - 1e-9 <= x <= hi + 1e-9 for lo, hi in spans)
        areas = [(min(st["from"], st["line"]), st["end"]) for st, c in zip(stretches(tempo, self.base()),
                                                                          tempo["catch"])
                 if st["end"] is not None and not inside(c[0])]
        over = [it for it in new_c if any(lo - 1e-9 <= it[0] < hi - 1e-9 for lo, hi in areas)]
        if over:  # One catch-up per area (user's rule): a copy landing in another's area would take its job over.
            new_c = [it for it in new_c if not any(it is o for o in over)]
            note = "tempo.paste_catch_overlap"
        kept = [it for it in tempo["catch"] if not inside(it[0])]
        tempo["catch"][:] = sorted(kept + new_c, key=lambda it: it[0])
        if new_p:
            new_p = self.lay_points(tempo["points"], new_p, spans, base, stay)
        return new_p, new_c, spans, note

    def put_domino(self, tempos, at, length, how, push):
        """Puts Domino tempo points [(beat from the paste's start, BPM)] in at beat at; each holds to the next. replace:
        the stretch at..at+length swapped for them, its end tempo restored; add: inserted among the points. push: own
        undo step. Always the visual tempo (user 2026-10-24: the heard line stays)."""
        if self.box.mode != "visual":
            self.box.set_mode("visual")
        new = [[b, bpm, "hold", "", "lin", False, list(BEND)] for b, bpm in tempos]
        if how == "replace":
            clip = {"length": length, "points": new, "catch": [], "spans": [(0.0, length)]}
            self.put_copies(clip, at, tr("project.paste_from_domino"), push, stay=True, teal=False)
            # Nothing picked afterwards (user 2026-10-23: a pasted song looked all selected).
            self.bands, self.sel, self.part = [], [], None
            self.request_redraw()
            return
        if push:
            self.app.push_undo(name=tr("project.paste_from_domino"))
        pts, base = self.ed()["points"], self.base()
        beats = [q[0] for q in pts]  # beats: the points' beats when in order, else None.
        if any(x > y for x, y in zip(beats, beats[1:])):
            beats = None
        for p in new:
            p[0] += at
            split_at(pts, p[0], base, beats)
            on = on_beat(pts, p[0], beats)
            if len(on) == 2:
                del pts[on[1]]
                if beats is not None:
                    del beats[on[1]]
            p[0] = pts[on[0]][0]  # On that beat: the new point takes the first point's beat exactly.
            pts.insert(on[0] + 1, p)
            if beats is not None:
                beats.insert(on[0] + 1, p[0])
        drop_loose(pts)
        self.bands, self.sel, self.part = [], [], None
        self.app.tempo_changed()

    @staticmethod
    def lay_points(pts, new, spans, base, stay=False):
        """Puts new among pts in place over spans, replacing what lies inside; returns the new points kept. stay: new's
        first point is kept even at the BPM box's value (user 2026-10-22: a Domino paste's start tempo)."""
        had = ids(pts)
        if pts:
            for lo, hi in spans:
                if hi - lo > 1e-9:
                    split_at(pts, lo, base)
                    split_at(pts, hi, base)
        edges = [p for p in pts if id(p) not in had]  # Edge points made here: dropped again if they change nothing.
        for lo, hi in spans:
            on_lo = [p for p in new if abs(p[0] - lo) < 1e-9]
            on_hi = [p for p in new if abs(p[0] - hi) < 1e-9] if hi - lo > 1e-9 else []
            edges += on_lo[:1] + on_hi[-1:]
        first, last = {}, {}  # beat -> the first / last point there.
        for p in pts:
            k = round(p[0], 9)
            first.setdefault(k, p)
            last[k] = p
        rank, keep = {}, []
        starts = sorted(spans)
        for p in pts:
            j = bisect.bisect_right(starts, (p[0] + 1e-9, math.inf)) - 1
            lo, hi = starts[j] if j >= 0 else (math.inf, math.inf)
            if not lo - 1e-9 <= p[0] <= hi + 1e-9:
                keep.append(p)
            elif hi - lo <= 1e-9:  # One-beat span: the point leaving it is replaced; an arrival is kept.
                if p is not last[round(p[0], 9)] or not new:
                    keep.append(p)
                    rank[id(p)] = 0
            elif abs(p[0] - lo) < 1e-9 and p is first[round(lo, 9)]:
                keep.append(p)
                rank[id(p)] = 0
            elif abs(p[0] - hi) < 1e-9 and p is last[round(hi, 9)]:
                keep.append(p)
                rank[id(p)] = 2
        pts[:] = sorted(keep + new, key=lambda it: (it[0], rank.get(id(it), 1)))
        drop_loose(pts)
        for p in edges:  # An edge point repeating the hold before it: removed.
            i = next((k for k, q in enumerate(pts) if q is p), None)
            if i is None or p[2] != "hold" or (i + 1 < len(pts) and pts[i + 1][0] == p[0]) \
                    or (i > 0 and pts[i - 1][0] == p[0]):
                continue
            prev = pts[i - 1] if i > 0 else None
            if (prev is None and p[1] == clamp_bpm(base) and not keeps(p) and not (stay and p is new[0])) or \
                    (prev is not None and prev[2] == "hold" and prev[1] == p[1] and keeps(prev) == keeps(p)
                     and heard_of(prev) == heard_of(p)):
                del pts[i]
        alive = ids(pts)
        return [p for p in new if id(p) in alive]

    def forget(self):
        """Clears the Select box, picks and a catch-up being added (window hidden or another project opened)."""
        self.placing, self.drag, self.bands, self.sel, self.part, self.live = None, None, [], [], None, None
        self.box.pick_tool_hint()
        if getattr(self.app, "key_pane", None) is self:
            self.app.key_pane = None

    def pick_state(self):
        """Returns the picks as JSON for an undo step: bands, point / catch-up indexes, part index, heard run index."""
        part = self.picked()
        run = None  # heard run: index of the run's first point.
        if self.box.mode == "heard" and self.run is not None:
            run = next((k for k, p in enumerate(self.app.tempo["points"]) if p is self.run), None)
        return json.dumps({"bands": [list(s) for s in self.bands], "points": self.sel_idx("points"),
                           "catch": self.sel_idx("catch"), "part": part[1] if part and part[0] == "part" else None,
                           "heard": run})

    def restore_pick(self, text):
        """Puts back an undo step's picks from its JSON; picks made on the other line are dropped."""
        try:
            got = json.loads(text)
            run, pts = got.get("heard"), self.app.tempo["points"]
            if (run is not None) != (self.box.mode == "heard"):
                got = {}
            elif run is not None:
                self.run = pts[run] if 0 <= run < len(pts) and keeps(pts[run]) else None
            tempo = self.ed()
            self.bands = [tuple(s) for s in got.get("bands") or ([got["band"]] if got.get("band") else [])]
            self.sel = [tempo[key][i] for key in ("points", "catch") for i in got.get(key, ())
                        if 0 <= i < len(tempo[key])]
            part = got.get("part")
            self.part = tempo["points"][part] if part is not None and 0 <= part < len(tempo["points"]) else None
        except (ValueError, TypeError, KeyError, AttributeError):
            self.bands, self.sel, self.part = [], [], None

    def on_motion(self, e):
        self.show_position(e)
        roll = self.app.roll
        if roll.sx is None or self.view is None:
            return
        if self.placing and self.placing["step"] == 2:  # The teal area follows the mouse before the press.
            stop = (self.room(self.placing["b"]) or (0, math.inf))[1]  # The hover stops at the next catch-up's area.
            self.placing["hover"] = min(self.snap_beat(roll.x2t(e.x), e), stop)
            self.request_redraw()
        # Pointer and hint: only what works right here (user 2026-10-22: the full list was a wall of text).
        hint = None
        handle = self.handle_at(e.x, e.y)
        self.handle_hover(None if self.point_at(e.x, e.y) is not None or self.placing else handle, e)
        rebar = self.rebar_hover(None if self.drag or self.placing else e)  # An editable time signature change.
        w = self.edges_on()
        if e.x < roll.kb_w:
            want, hint = "sb_v_double_arrow", "numbers"
        elif self.off_mark_at(e.x, e.y) is not None:
            want, hint = "hand2", "off_view"
        elif self.limit_arrow_at(e.x, e.y) is not None:
            want, hint = "hand2", "limit_arrow_" + self.limit_arrow_at(e.x, e.y)[1]
        elif w is not None:  # Jump areas: a click makes an edge; near one, drag it.
            ch = w.live_chain()
            want, hint = ("sb_h_double_arrow", "on_area_edge") if ch and ch.edge_near(e.x) is not None else \
                (PENCIL_CURSOR, "areas")
        elif self.placing:
            want = "sb_h_double_arrow"  # While placing, the hint doesn't change.
        elif self.live_end_at(e.x, e.y) is not None:
            want, hint = "fleur", "on_live_end"
        elif self.box.mode == "heard" and self.run_at(roll.x2t(e.x)) is None:
            if self.box.tool.get() in DRAWS:  # Drawing can start anywhere.
                want, hint = PENCIL_CURSOR, "heard_out_draw"
            else:
                want, hint = "arrow", "heard_out"  # Outside the Keep timing parts: nothing to click.
        elif self.point_at(e.x, e.y) is not None:
            want, hint = "fleur", "on_point"
        elif handle is not None:
            want, hint = "fleur", "on_handle" if handle[0] == "part" else "on_catch_handle"
        elif rebar is not None:  # Ends: sideways arrow (drag); line: hand.
            want, hint = ("sb_h_double_arrow" if rebar[1] != "line" else "hand2"), "on_rebar"
        elif self.sig_mark_at(e.x, e.y) is not None:  # Time / key signature (user 2026-10-26: was not obvious).
            mark, row = self.sig_mark_at(e.x, e.y)
            want, hint = "hand2", "on_key_sig" if row else "on_time_sig" if mark[0] > 0 else "on_first_sig"
        elif self.catch_at(e.x) is not None:
            want, hint = "sb_h_double_arrow", "on_catch"
        elif self.pin_at(e.x) is not None:  # A thick line: says what it is.
            want, hint = "arrow", "on_pin"
        elif self.edge_at(e.x) is not None:  # Which edge: the hint says it (user 2026-10-24).
            want, hint = "sb_h_double_arrow", "on_" + self.edge_at(e.x)[0]
        elif self.bad_why(e.x) is not None:  # A catch-up that can't work: says why (user 2026-10-24).
            want, hint = PENCIL_CURSOR if self.box.tool.get() != "select" else SELECT_CURSOR, \
                "why_" + self.bad_why(e.x)
        elif any(a <= roll.x2t(e.x) < b for a, b in self.keep_offs()):  # Keep timing off here: says why.
            want, hint = PENCIL_CURSOR if self.box.tool.get() != "select" else SELECT_CURSOR, "on_keep_off"
        elif self.limit_at(e.x, e.y) is not None:  # Limit text / mark: says what it means.
            want, hint = PENCIL_CURSOR if self.box.tool.get() != "select" else SELECT_CURSOR, \
                "on_limit_" + self.limit_at(e.x, e.y)
        elif self.dense_at(e.x):  # Orange line: says what it means.
            want, hint = PENCIL_CURSOR if self.box.tool.get() != "select" else SELECT_CURSOR, "on_dense"
        elif self.box.tool.get() != "select":
            want = PENCIL_CURSOR
        elif self.in_band(e.x):
            want, hint = "fleur", "on_band"  # Moves the box's picks: time and BPM.
        elif self.ramp_step_at(e.x) is not None:  # Ramp: says its Interval step (user 2026-11-12).
            want, hint = SELECT_CURSOR, ("on_ramp", {"n": self.ramp_step_at(e.x)})
        else:
            want = SELECT_CURSOR
        if hint is None and not self.placing and self.live_line() is not None:
            hint = "live"  # Line just drawn: says how to change / finish it.
        if not self.drag:
            set_cursor(self, want)
            if not self.placing and (hint or getattr(self.box, "_hint_key", None) != self.box.tool_hint_key()):
                self.box.pick_tool_hint(hint)

    def show_position(self, e):
        roll = self.app.roll
        text = None
        if roll.sx is not None and self.view is not None and e.x >= roll.kb_w:
            text = roll.time_text(e.x) + tr("tempo.position", bpm=bpm_text(self.y2b(e.y)))
        self.app.show_position(text)

    def start_pan(self, e):
        self._pan = (e.x, e.y, self.app.roll.view_t, self.view)

    def pan_to(self, e):
        roll = self.app.roll
        if not self._pan or roll.sx is None or self.view is None:
            return
        x0, y0, t0, (lo, hi) = self._pan
        roll.view_t = t0 - (e.x - x0) / roll.sx
        roll.clamp_view()
        top, bot = self.area()
        shift = (e.y - y0) / max(1, bot - top) * (hi - lo)
        self.set_view(lo + shift, hi + shift)
        roll.request_redraw()

    def on_wheel(self, e):
        """Over the BPM numbers: zoom (Shift: scroll). Elsewhere: as the piano roll."""
        roll = self.app.roll
        if roll.sx is None or self.view is None:
            return
        up = e.delta > 0
        if e.x < roll.kb_w:
            lo, hi = self.view
            if e.state & SHIFT:
                step = (hi - lo) * 0.1 * (1 if up else -1)
                self.set_view(lo + step, hi + step)
            else:
                at = self.y2u(e.y)
                f = 0.8 if up else 1.25
                if hi - lo > self.least_span() or not up:
                    self.set_view(at - (at - lo) * f, at + (hi - at) * f)
            return self.request_redraw()
        if e.state & CTRL and not e.state & (SHIFT | ALT):  # Ctrl alone: next / previous track.
            return self.app.track_list.step_track(-1 if up else 1)
        if e.state & CTRL:  # Ctrl: zoom time as the piano roll ("Even tick columns" snaps it too).
            roll.zoom_x(1.25 if up else 0.8, e.x)
        else:
            roll.view_t += (-1 if up else 1) * 120 / roll.sx
        roll.clamp_view()
        roll.request_redraw()

    # ------------------------------------------------------------ typing a BPM on a point

    def open_typing(self, i):
        """Opens the BPM and bar:beat:tick boxes over point i. Enter keeps both, Esc drops both, Tab moves between them.
        (user 2026-10-25: a typed place moves the point like a drag.)"""
        self.close_typing(True)
        item = self.ed()["points"][i]
        self.set_sel([item])
        b, v = item[:2]
        var, place = tk.StringVar(value=bpm_text(v)), tk.StringVar(value=self.place_text(b))
        frame = tk.Frame(self)
        boxes = [tk.Entry(frame, textvariable=w, width=12, font=look.font(9), relief="solid", bd=1)
                 for w in (var, place)]
        for box in boxes:
            box.pack(fill="x")
            box.bind("<Return>", lambda e: self.close_typing(True))
            box.bind("<KP_Enter>", lambda e: self.close_typing(True))
            box.bind("<Escape>", lambda e: self.close_typing(False))
            box.bind("<FocusOut>", lambda e: self.after_idle(self.typing_left))
            for k in UNDO_KEYS:  # The box's own undo, not the main one (user 2026-11-10: the main undo took a step out
            # of sight).
                box.bind(k, lambda e, b=box: (self.typing_undo(b), "break")[1])
            for k in REDO_KEYS:
                box.bind(k, lambda e, b=box: (self.typing_redo(b), "break")[1])
        for box, other in zip(boxes, boxes[::-1]):  # Tab / Shift+Tab only cycle the two rows.
            for key in ("<Tab>", "<Shift-Tab>", "<ISO_Left_Tab>"):
                box.bind(key, lambda e, o=other: (o.focus_set(), o.select_range(0, "end"), "break")[-1])
        Tooltip(boxes[1], tr("tempo.place_tip"))
        frame.update_idletasks()
        x, y = self.app.roll.t2x(b), float(self.b2y(v))
        w, h = frame.winfo_reqwidth(), frame.winfo_reqheight()
        frame.place(x=min(max(x + 8, 0), max(0, self.winfo_width() - w)),
                    y=max(0, min(y - h - 6, self.winfo_height() - h)))
        boxes[0].select_range(0, "end")
        boxes[0].focus_set()
        self._typing = (frame, var, item, place, place.get())
        self._typing_rows = (boxes, (var.get(), place.get()), None)  # boxes, text as opened, text Ctrl+Z took back.

    def typing_undo(self, box):
        """Ctrl+Z in the box: rows back to how they opened; nothing typed closes it like Esc. (user 2026-11-10: the box
        stays open, nothing saved.)"""
        boxes, opened, _ = self._typing_rows
        now = tuple(b.get() for b in boxes)
        if now == opened:
            return self.close_typing(False)
        for b, text in zip(boxes, opened):
            b.delete(0, "end")
            b.insert(0, text)
        self._typing_rows = (boxes, opened, now)
        self.typing_pick(box, [i for i in range(2) if now[i] != opened[i]])

    def typing_redo(self, box):
        """Ctrl+Y in the box: puts back what Ctrl+Z took, if nothing was typed since."""
        boxes, opened, undone = self._typing_rows
        if undone is None or tuple(b.get() for b in boxes) != opened:
            return
        for b, text in zip(boxes, undone):
            b.delete(0, "end")
            b.insert(0, text)
        self._typing_rows = (boxes, opened, None)
        self.typing_pick(box, [i for i in range(2) if undone[i] != opened[i]])

    def typing_pick(self, box, changed):
        """Focuses the one changed row (text selected); with both changed, the box the key came from."""
        boxes = self._typing_rows[0]
        b = box if len(changed) != 1 else boxes[changed[0]]
        b.focus_set()
        b.select_range(0, "end")
        b.icursor("end")

    def place_text(self, b):
        """Beat -> "bar:beat:tick" text, e.g. "5:3:240" (bars and beats from 1, ticks from 0)."""
        ppq = max(1, self.app.ppq)
        return "%d:%d:%d" % bar_beat_tick(sigs_of(self.app.tempo), round(b * ppq), ppq)

    def typed_place(self, text):
        """Typed bar:beat:tick (or shorter) -> beats; None if unreadable, "far" past what a point can keep."""
        try:
            nums = [int(s) for s in text.replace(" ", "").split(":")]
        except ValueError:
            return None
        if not 1 <= len(nums) <= 3:
            return None
        bar, beat, tick = nums + [1, 0][len(nums) - 1:]
        if bar < 1 or beat < 1 or tick < 0:
            return None
        ppq = max(1, self.app.ppq)
        far = far_beat(ppq)  # Past this, an export would write a damaged MIDI file.
        if max(bar, beat, tick / ppq) > far:  # Checked before the maths: huge numbers froze the pane.
            return "far"
        b = round(from_bar_beat_tick(sigs_of(self.app.tempo), bar, beat, tick, ppq) * ppq) / ppq
        return "far" if b > far else b

    def typing_left(self):
        """Focus left a box: staying in the pair keeps it open; else it is kept and closed."""
        if self._typing and str(self.focus_get() or "").startswith(str(self._typing[0])):
            return
        self.close_typing(True)

    def close_typing(self, keep):
        if not self._typing:
            return
        frame, var, p, place, was = self._typing
        self._typing = None
        try:
            if keep and any(p is q for q in self.ed()["points"]):
                self.take_typed(p, var.get(), place.get(), was)
        finally:  # The box is always removed, even on an error.
            frame.destroy()
            self.app.roll.focus_set()

    def take_typed(self, p, bpm, place, was):
        """Applies the typed BPM and place to point p as one undo step, named for what changed; none if nothing did."""
        v = None
        try:
            v = calc(bpm.replace(",", ""))
            if not (isinstance(v, (int, float)) and math.isfinite(v) and v > 0 and clamp_bpm(v) != p[1]):
                v = None
        except (ValueError, ArithmeticError, TypeError, SyntaxError):
            pass
        b = self.typed_place(place) if place.strip() != was else None
        status = None
        if b is None and place.strip() != was:
            status = "tempo.place_bad"
        elif b == "far":
            b, status = None, "tempo.place_refused"
        elif b is not None and abs(b - p[0]) < 1e-9:
            b = None
        if v is not None or b is not None:
            app = self.app
            app.push_undo(name=tr("tempo.step_bpm"))
            if v is not None:
                p[1] = clamp_bpm(v)
            if b is not None:
                if self.move_typed(p, b):
                    st = app.undo_stack[-1]
                    app.undo_stack[-1] = (st[0], tr("tempo.step_move")) + tuple(st[2:])
                else:
                    status = "tempo.place_refused"
            app.tempo_changed()
            app.settle_history()  # A refused move with no BPM change: the empty step is dropped, redo kept.
        if status:
            self.app.status.config(text=tr(status))

    def move_typed(self, p, b):
        """Moves point p to beat b by drag rules (jump partner along). Returns False if it did not move."""
        x = self.app.roll.t2x(p[0])
        e = type("Typed", (), {"x": x, "y": float(self.b2y(p[1])), "state": 0})()
        self.set_sel([p])
        self.start_move(e, p, pushed=True)
        d, self.drag = self.drag, None
        d["to"] = b
        start = p[0]
        self.move_to(d, e)
        drop_loose(self.ed()["points"])
        return abs(p[0] - start) > 1e-9

    # ------------------------------------------------------------ the catch-up's words in the bar

    def catch_result(self, j, tempo=None):
        """Catch-up line j -> (text, can't): its BPM, or why it can't work."""
        tempo, base = tempo or self.ed(), self.base()
        st, plan = plans(tempo, base, self.app.ppq)[j]
        if plan["empty"]:
            return tr("tempo.catch_empty"), True
        if not plan["ok"]:
            if plan["latest"] is not None and plan["latest"] < st["line"]:
                return tr("tempo.catch_bad", where=self.app.bar_text(plan["latest"])), True
            return tr("tempo.catch_cant"), True
        key = "tempo.catch_bpm" if st["shape"] == "flat" else (
            "tempo.catch_top" if plan["bpm"] >= st["base"] else "tempo.catch_low")
        return tr(key, bpm=bpm_text(plan["bpm"])), False

    # ------------------------------------------------------------ drawing

    def request_redraw(self):
        if not self._redraw_pending:
            self._redraw_pending = True
            self.after_idle(self.redraw)

    def labels(self):
        """Left-side numbers as [(bpm, bold)]: the view's tempo first, the limits, then rounder steps that fit."""
        lo, hi = self.view
        top, bot = self.area()
        per = (bot - top) / max(1e-9, hi - lo)  # Pixels per BPM (per doubling if log).
        gap = LABEL_GAP * self.scale
        placed = []

        def a(v):
            return float(self.ax(v))

        spots = []  # Each number's place on the scale, found once.

        def room(v):
            av = a(v)
            return all(abs(av - q) * per >= gap for q in spots)

        def put(v, strong=False):
            placed.append((v, strong))
            spots.append(a(v))

        base = self._view_bpm if getattr(self, "_view_bpm", None) is not None else self.view_bpm()
        if lo <= a(base) <= hi:
            put(base, True)
        if not self.log and lo <= 0 and room(0):  # Linear: 0 BPM at the bottom, as the velocity pane.
            put(0)
        for v in (MIN_BPM, MAX_BPM):  # The faint red lines' places.
            if lo - 1e-9 <= a(v) <= hi + 1e-9 and room(v):
                put(v)
        if self.log:
            for n in range(math.floor(lo - math.log2(15)), math.ceil(hi - math.log2(15)) + 1):
                v = 15 * 2.0 ** n
                if lo <= a(v) <= hi and MIN_BPM <= v <= MAX_BPM and room(v):
                    put(v)
        lo_v, hi_v = self.unax(lo), self.unax(hi)
        for step in reversed(NICE):
            if step > hi_v:
                continue
            k0, k1 = math.ceil(lo_v / step - 1e-9), math.floor(hi_v / step + 1e-9)
            if k1 - k0 > 400:
                break
            for k in range(max(1 if self.log else 0, k0), k1 + 1):
                v = k * step
                if room(v):
                    put(v)
        return placed

    def heard_xy(self, heard, x0, x1):
        """Loaded MIDI's tempo [(tick, us)] between x0 and x1 -> stepped line points."""
        roll, ppq = self.app.roll, self.app.ppq
        t0, t1 = roll.x2t(x0) * ppq, roll.x2t(x1) * ppq
        i = max(0, bisect.bisect_right(heard, t0, key=lambda h: h[0]) - 1)
        u = heard[i][1] if heard and heard[i][0] <= t0 else 500000
        pts, x = [], x0
        for t, v in heard[i:]:
            if t > t1:
                break
            if t > t0:
                xt = roll.t2x(t / ppq)
                y = float(self.b2y(60_000_000 / u))
                pts += [x, y, xt, y]
                x = xt
            u = v
        y = float(self.b2y(60_000_000 / u))
        return pts + [x, y, x1, y]

    def shown_points(self, x0, x1, pts=None):
        """(first, end) indices of the points between x0 and x1; pts defaults to the project's."""
        pts, roll = self.app.tempo["points"] if pts is None else pts, self.app.roll
        b0, b1 = roll.x2t(x0), roll.x2t(x1)
        return (bisect.bisect_left(pts, b0 - 1e-9, key=lambda p: p[0]),
                bisect.bisect_right(pts, b1 + 1e-9, key=lambda p: p[0]))

    def draw_off_marks(self, lines, w, kb, h, base):
        """Draw the out-of-view arrows (user 2026-10-29: Fill's faint preview gets one too); lines: [(xs, beats, ys,
        tempo, worked, preview)]."""
        s, ppq = self.scale, self.app.ppq
        marks = []
        for up in (True, False):
            spots = []  # (x, farthest BPM on the pane's scale, line)
            for n, (xs, beats, ys, tempo, worked, _) in enumerate(lines):
                off = np.flatnonzero(ys < 0 if up else ys > h)
                if not len(off):
                    continue
                us = self.ax(shown_bpm(tempo, base, beats[off], worked, ppq)).tolist()  # once per line, not per point
                # (speed)
                spots += [(float(xs[k]), u, n) for k, u in zip(off.tolist(), us)]
            spots.sort()
            group = []
            for spot in spots + [None]:
                if group and (spot is None or spot[0] - group[-1][0] > 30 * s):
                    us = [g[1] for g in group]
                    x = min(max((group[0][0] + group[-1][0]) / 2, kb + 8 * s), w - 8 * s)
                    marks.append((x, up, max(us) if up else min(us), all(g[2] and lines[g[2]][5] for g in group)))
                    group = []
                if spot is not None:
                    group.append(spot)
        self._off_marks = marks
        for x, up, _, faint in marks:
            y0, y1 = (2 * s, 11 * s) if up else (h - 2 * s, h - 11 * s)
            self.create_polygon(x, y0, x + 6 * s, y1, x - 6 * s, y1, outline=look.ABOVE_EDGE, tags="off_mark",
                                fill=look.MELODY_PREVIEW if faint else look.TEMPO_LINE)

    def off_mark_at(self, x, y):
        """The (up, farthest BPM) of the arrow at x, y, or None."""
        s, h = self.scale, self.winfo_height()
        for mx, up, u, _ in getattr(self, "_off_marks", ()):
            if abs(mx - x) <= 8 * s and (0 <= y <= 14 * s if up else h - 14 * s <= y <= h):
                return up, u
        return None

    def after_off_click(self, e):
        """True if e is the second click of a double-click on an arrow (ignored); else False."""
        at = getattr(self, "_off_click", None)
        s = 8 * self.scale
        if at is not None and time.perf_counter() - at[0] < OFF_CLICK_S and abs(e.x - at[1]) <= s \
                and abs(e.y - at[2]) <= s:
            self._off_click = None
            return True
        return False

    def scroll_to_off(self, got):
        """Scroll (same zoom) so the arrow's farthest BPM shows, with a little room past it; got = (up, u)."""
        up, u = got
        lo, hi = self.view
        span = hi - lo
        top, bot = self.area()
        room = span * 12 * self.scale / max(1, bot - top) + span * 0.05
        if up:
            self.set_view(u + room - span, u + room)
        else:
            self.set_view(u - room, u - room + span)
        self.request_redraw()

    def rebar_marks(self, spots, a, b):
        """Show the spots ({kind: beats}) on bars a..b until the next step (user 2026-11-12: where notes / CC rounded or
        came under a tick apart)."""
        self._rebar = {"spots": {k: sorted(set(v)) for k, v in spots.items()}, "a": a, "b": b,
                       "step": self.app.last_step()}  # the step object itself (a full History keeps the count at 300)
        self.request_redraw()

    def rebar_now(self):
        """rebar_marks' spots while no other step was made since, else None."""
        got = getattr(self, "_rebar", None)
        if got is not None and got["step"] is not self.app.last_step():
            got = self._rebar = None
        return got

    def all_limits(self):
        """All limit spots by kind: Keep timing's (self._limits) plus rebar_now's."""
        got = self.rebar_now()
        return dict(self._limits, **got["spots"]) if got else self._limits

    def draw_limit_arrows(self, words, kb, w, h):
        """Arrows at a part's edge in view when limit spots lie out of view past it (user 2026-10-30: not everywhere, it
        would clutter); words: draw_all's [x0, x1, too close, run, end beat, start beat] per part."""
        roll, s = self.app.roll, self.scale
        vl, vr = roll.x2t(kb), roll.x2t(w)
        arrows = []
        for x0, x1, _, _, b1, b0 in words:
            near = {}
            for kind in ("dense", "unfit", "gave", "moved") + REBAR_KINDS:
                spots = self.all_limits().get(kind) or []
                i = bisect.bisect_left(spots, vl - 1e-9)
                if i > 0 and spots[i - 1] >= b0 - 1e-9 and (near.get("left") is None or spots[i - 1] > near["left"][0]):
                    near["left"] = (spots[i - 1], kind)
                j = bisect.bisect_right(spots, vr + 1e-9)
                if j < len(spots) and spots[j] <= b1 + 1e-9 and (near.get("right") is None or
                                                                spots[j] < near["right"][0]):
                    near["right"] = (spots[j], kind)
            for side, (b, kind) in near.items():
                x = x0 + 9 * s if side == "left" else x1 - 9 * s
                arrows.append((x, h - 10 * s, side == "left", b, kind))
        self._limit_arrows = arrows
        for x, y, left, _, kind in arrows:
            d = -1 if left else 1
            self.create_polygon(x + 6 * s * d, y, x - 4 * s * d, y - 6 * s, x - 4 * s * d, y + 6 * s,
                                fill=look.ERROR if kind in ("dense", "unfit", "rebar_dense") else look.WARN,
                                outline=look.ROLL_BG,
                                tags="limit_arrow")

    def limit_arrow_at(self, x, y):
        """The (beat, kind) of the arrow at x, y, or None."""
        r = 9 * self.scale
        for ax, ay, _, b, kind in getattr(self, "_limit_arrows", ()):
            if abs(ax - x) <= r and abs(ay - y) <= r:
                return b, kind
        return None

    def scroll_to_limit(self, got):
        """Scroll the piano roll's time (same zoom) so the spot is in the middle."""
        roll = self.app.roll
        roll.view_t = got[0] - (self.winfo_width() - roll.kb_w) / 2 / roll.sx
        roll.clamp_view()
        roll.request_redraw()

    def line_xy(self, worked, w, kb, tempo=None, base=None):
        """The tempo line from x = kb to w as (xs, beats, ys), every 2 px plus upright jumps; tempo and base default to
        the project's."""
        roll = self.app.roll
        tempo, base = (self.app.tempo, self.base()) if tempo is None else (tempo, base)
        xs = list(np.arange(kb, w + 2, 2, dtype=float))
        beats = [roll.x2t(x) for x in xs]
        i0, i1 = self.shown_points(kb - 2, w + 4, tempo["points"])
        jumps = {p[0] for p in tempo["points"][i0:i1]} | {st["line"] for st, _ in worked}
        jumps |= {st["end"] for st, _ in worked if st["end"] is not None}
        ppq = self.app.ppq
        t0, t1 = roll.x2t(kb) * ppq, roll.x2t(w + 2) * ppq
        for a, b, _, _, _, every, o in step_edges(tempo, worked, ppq):  # each ramp's own interval
            if every > 1 and every / ppq * roll.sx >= 3:  # its steps too, upright, once 3 px or wider
                o = a if o is None else o
                k0 = max(math.ceil((t0 - o) / every), (a - o) // every + 1)  # after the part's first tick
                for t in range(o + k0 * every, min(b, int(t1) + 1), every):
                    jumps.add(t / ppq)
        for b in jumps:
            x = round(roll.t2x(b))
            if kb <= x <= w + 2:
                xs += [x, x]
                beats += [b - 1e-9 * max(1.0, b), b]
        order = sorted(range(len(xs)), key=lambda k: (xs[k], beats[k]))
        xs, beats = np.array(xs)[order], np.array(beats)[order]
        vals = shown_bpm(tempo, base, beats, worked, ppq)
        return xs, beats, np.clip(self.b2y(vals), -50, self.winfo_height() + 50)

    def keep_offs(self, worked=None):
        """[(first, end beat)] where a catch-up switches a Keep timing part off."""
        tempo = self.app.tempo
        worked = plans(tempo, self.base(), self.app.ppq) if worked is None else worked
        offs = keep_off(tempo, [st for st, _ in worked])
        pts, out = tempo["points"], []
        if not offs:  # skip the walk when nothing is off: a loaded MIDI has thousands of points
            return out
        for i in keep_points(pts):
            a, e = pts[i][0], pts[i + 1][0] if i + 1 < len(pts) else math.inf
            out += [(max(a, lo), min(e, hi)) for lo, hi in offs if max(a, lo) < min(e, hi) - 1e-9]
        return out

    def drag_preview(self):
        """The tempo as letting go gives it during a Line / Formula drag: {"tempo": ...} or {"heard": ...}, else None
        (user 2026-10-24: no old line left dangling)."""
        d, ppq = self.drag, max(1, self.app.ppq)
        got = self.copies_preview() if self.box.mode == "heard" and self._ed is not None else None
        if got is not None:  # Ctrl+drag in Heard tempo: the line as letting go gives it
            return {"heard": {id(m): got[0]["points"] for m in self._ed[3]}}
        if not d or d["kind"] != "draw" or not d.get("moved") or abs(d["b1"] - d["b0"]) < 0.5 / ppq:
            return None
        kind = DRAWS.get(self.box.tool.get(), "line")
        text = self.box.draw_formula if kind == "formula" else ""
        args = (d["b0"], d["v0"], d["b1"], d["v1"], kind, text)
        if self.box.mode != "heard":
            return {"tempo": dict(self.app.tempo, points=self.laid(self.app.tempo["points"], *args, self.base())[0])}
        lo, hi = sorted((d["b0"], d["b1"]))
        out, tempo, moved = {}, self.app.tempo, {}
        at = {id(q): k for k, q in enumerate(tempo["points"])}
        for p, members, a, e in self.runs():
            if a < hi - 1e-9 and (e is None or e > lo + 1e-9):
                line = self.ed()["points"] if p is self.run else heard_line(p)
                base = heard_before(tempo, self.base(), self.app.ppq, at[id(members[0])], at[id(members[-1])])
                new = self.laid(line, *args, base)[0]
                out.update({id(m): new for m in members})
                h = heard_of(p)  # the point after the heard line's end moves too, as write_heard does on let go
                if h and h.get("end") is not None and e is not None:
                    on = [q for q in tempo["points"] if abs(q[0] - e) < 1e-9]
                    if on and abs(on[-1][1] - h["end"]) <= 1e-9 * h["end"]:
                        hl = copy.deepcopy(new)
                        split_at(hl, e, base)
                        moved[id(on[-1])] = clamp_bpm(next(q[1] for q in hl if abs(q[0] - e) < 1e-9))
        if not moved:
            return {"heard": out}
        pts = [[q[0], moved[id(q)]] + q[2:] if id(q) in moved else q for q in tempo["points"]]
        return {"heard": out, "tempo": dict(tempo, points=pts)}

    def heard_lines(self, keep_spans, w, kb, preview=None):
        """Each Keep timing piece's heard line as (xs, beats, ys, point index), cut to the piece; preview: {id(point):
        line} drawn instead during a drag."""
        out, pts = [], self.app.tempo["points"]
        every = self.app.tempo.get("every", EVERY)
        for x0, x1, u, b0, b1, i in keep_spans:
            got = (preview or {}).get(id(pts[i]))
            line = {"points": heard_line(pts[i]) if got is None else got, "catch": [], "every": every}
            xa, xb = max(kb, math.floor(x0)), min(w, math.ceil(x1))
            if xb - xa < 1:
                continue
            xs, beats, ys = self.line_xy([], xb, xa, line, 60_000_000 / u)
            on = (beats >= b0 - 1e-9) & (beats < b1)
            out.append((xs[on], beats[on], ys[on], i))
        return out

    @stale_ok  # may run while notes are made in the background
    def redraw(self):
        recheck_pointer(self, self.recheck_pointer)  # what's under a still mouse may have changed
        got = self.copies_preview() if self.box.mode != "heard" else None
        if got is None:
            return self.draw_all()
        keep = self.app.tempo, self.sel  # Ctrl+drag held: draw everything as letting go gives it
        self.app.tempo, self.sel = got
        hold_tempo(got[0])  # the line's text is worked out once for this drawing
        try:
            self.draw_all()
        finally:
            self.app.tempo, self.sel = keep
            hold_tempo(None)

    def recheck_pointer(self, e):
        """Re-run the hover check for a resting mouse after a redraw; not while a catch-up is being placed (it would
        loop)."""
        if not self.drag and not self.placing:
            self.on_motion(e)

    def draw_all(self):
        self._redraw_pending = False
        if not self.winfo_ismapped():
            return
        self.keep_begin()  # keep items drawn the same way as last time (canvas_keep)
        try:
            self._draw_all()
        finally:
            self.keep_finish()
            hold_tempo(None)  # release the preview hold_tempo held

    def _draw_all(self):
        self._off_marks = []
        self._limit_arrows = []
        roll, app = self.app.roll, self.app
        w, h = self.winfo_width(), self.winfo_height()
        kb = int(roll.kb_w)
        if roll.sx is None or w - kb < 2 or h < 2 * self.pad + 10:
            return
        self._view_bpm = self.view_bpm()  # the bold BPM number and its line: worked out once per drawing
        if self.view is None:
            self.fit_view(False)
        tempo, base = app.tempo, self.base()
        top, bot = self.area()
        lw = max(1, round(self.scale))
        worked = plans(tempo, base, self.app.ppq)
        ppq = self.app.ppq
        heard_mode = self.box.mode == "heard"  # Draw: Heard tempo: heard lines full, the drawn line faded
        # later pieces draw over earlier ones
        areas, dark = self._draw_areas(roll, kb, w, h, lw, worked)
        keep_spans, run_of = self._keep_spans(roll, app, tempo, base, ppq, kb, w)
        self._draw_keep_areas(roll, keep_spans, areas, worked, kb, w, h, lw, top, heard_mode)
        self._draw_grid(roll, areas, dark, kb, w, h, lw)
        self._draw_keep_words(roll, keep_spans, run_of, kb, w, h, lw, top)
        xs, beats, ys, preview = self._draw_tempo_line(tempo, base, worked, kb, w, h, lw, heard_mode)
        heard = self._draw_heard(roll, app, tempo, base, ppq, worked, keep_spans, preview, kb, w, lw, heard_mode)
        self._draw_picked_part(heard, xs, beats, ys, lw, heard_mode)
        self._draw_catch_lines(roll, tempo, worked, kb, w, h, lw, top)
        self.draw_drag(lw)
        mw = self.edges_on()
        if mw is not None and mw.live_chain() is not None:  # Jump areas: edges and their "Area 1, 2..." labels
            mw.chain.draw(self, lw)
        self._draw_points(roll, tempo, worked, preview, kb, w, lw, heard_mode)
        lines = [(xs, ys)] + [(hx, hy) for hx, _, hy, _ in heard]
        self.draw_limits(lines, kb, w, h, lw)
        self._draw_numbers(kb, h)
        self.draw_rebar_tip()  # a time signature change tip under the pointer, drawn over everything
        self.draw_playhead()
        for bar in self.bars:
            bar.refresh()

    def _draw_areas(self, roll, kb, w, h, lw, worked):
        """Draw the coloured areas; returns (areas, dark): areas = (x0, x1, colour) each, later ones on top; dark =
        where the space before the start ends."""
        areas = []
        dark = round(roll.t2x(0.0))  # space before the start: darker (Settings → General)
        if dark > kb:
            self.create_rectangle(kb, 0, dark, h, fill=look.space_shade(look.ROLL_BG), outline="")
            areas.append((kb, dark, look.space_shade(look.ROLL_BG)))
        # the held part (amber) and its catch-up (teal; red when it can't work)
        for st, plan in worked:
            x1 = roll.t2x(st["line"])
            if st["end"] is not None and st["from"] < st["line"]:  # its left edge drags: where it counts from
                x0 = roll.t2x(st["from"])
                self.create_rectangle(max(kb, x0), 0, max(kb, x1), h, fill=look.TEMPO_DRAWN_BG, outline="")
                areas.append((x0, x1, look.TEMPO_DRAWN_BG))
                if x0 >= kb:
                    self.create_line(x0, 0, x0, h, fill=look.TEMPO_DRAWN_EDGE, width=lw * (2 if st["manual"] else 1),
                                     dash=() if st["manual"] else (3, 3))
            if st["end"] is not None:
                xe = roll.t2x(st["end"])
                fill = look.TEMPO_CATCH_BG if plan["ok"] else look.TEMPO_BAD_BG
                self.create_rectangle(max(kb, x1), 0, max(kb, xe), h, outline="", fill=fill)
                areas.append((x1, xe, fill))
                if st["manual_end"] and xe >= kb:  # set by hand: solid line (its right edge drags)
                    self.create_line(xe, 0, xe, h, fill=look.TEMPO_CATCH, width=lw * 2)
        zone_starts = {round(min(st["from"], st["line"]), 9) for st, _ in worked if st["end"] is not None}
        for st, _ in worked:  # two catch-up areas touching: a thin gap between them (user 2026-10-24)
            if st["end"] is not None and round(st["end"], 9) in zone_starts:
                x = roll.t2x(st["end"])
                if kb <= x <= w:
                    self.create_rectangle(x - 1.5 * lw, 0, x + 1.5 * lw, h, fill=look.ROLL_BG, outline="",
                                          tags="catch_gap")
                    areas.append((x - 1.5 * lw, x + 1.5 * lw, None))
        return areas, dark

    def _keep_spans(self, roll, app, tempo, base, ppq, kb, w):
        """The Keep timing parts on screen as (keep_spans, run_of); side-by-side parts of one run are joined unless a
        MIDI is loaded or a drag runs."""
        keep_spans = [(max(kb, roll.t2x(a / ppq)), w if e is None else min(w, roll.t2x(e / ppq)), u, a / ppq,
                       math.inf if e is None else e / ppq, i) for i, a, e, u in layout(tempo, base, ppq)["keeps"]]
        keep_spans = [s for s in keep_spans if s[1] > s[0]]
        run_of = {k: n for n, (s, t) in enumerate(keep_runs(tempo)) for k in range(s, t + 1)}
        if app.loaded is None and not self.drag:  # joined when side by side in one run at one heard tempo: a box per
            # part is slow with thousands of jumps (user 2026-10-29)
            joined_spans = []
            for s in keep_spans:
                p = joined_spans[-1] if joined_spans else None
                if p is not None and run_of.get(p[5]) is not None and run_of.get(p[5]) == run_of.get(s[5]) \
                        and abs(p[4] - s[3]) < 1e-9 and p[2] == s[2]:
                    joined_spans[-1] = (p[0], s[1], p[2], p[3], s[4], p[5])
                else:
                    joined_spans.append(s)
            keep_spans = joined_spans
        return keep_spans, run_of

    def _draw_keep_areas(self, roll, keep_spans, areas, worked, kb, w, h, lw, top, heard_mode):
        """Draw the Keep timing areas and their off marks, plus faded stretches outside them (Heard tempo); adds to
        areas."""
        for x0, x1, *_ in keep_spans:  # Keep timing parts (purple): notes there keep the tempo heard before
            self.create_rectangle(x0, 0, x1, h, fill=look.TEMPO_KEEP_BG, outline="")
            areas.append((x0, x1, look.TEMPO_KEEP_BG))
        offs = self.keep_offs(worked)  # Keep timing inside a catch-up's yellow area is off (user 2026-10-24)
        for a, b in offs:
            x0, x1 = max(kb, roll.t2x(a)), min(w, roll.t2x(b))
            for x in (x0, x1):
                if kb <= x <= w:
                    self.create_line(x, 0, x, h, fill=look.TEMPO_KEEP, dash=(4, 3), width=lw)
            if x1 - x0 > 150 * self.scale:
                self.create_text((x0 + x1) / 2, top + 8 * self.scale, text=tr("tempo.keep_in_catch"),
                                 fill=look.ERROR, font=look.font(8, "bold"), tags="keep_off")
        if heard_mode:  # outside the Keep timing parts: faded, not clickable
            x = kb
            for _, _, a, e in self.runs() + [(None, None, math.inf, None)]:
                xa = min(w, roll.t2x(a)) if a != math.inf else w
                if xa > x:
                    self.create_rectangle(x, 0, xa, h, fill=look.TEMPO_OUT_BG, outline="", tags="heard_out")
                    areas.append((x, xa, look.TEMPO_OUT_BG))
                x = max(x, w if e is None else roll.t2x(e))
                if x >= w:
                    break

    def _draw_grid(self, roll, areas, dark, kb, w, h, lw):
        """Draw the grid lines, BPM labels, signature marks, slowest / fastest limits, the 0 line and the bold BPM
        number's dashed line."""
        by = roll.tick_by() or 1.0
        for x, c in roll.grid_cols(w):
            if x >= kb:
                if c not in (look.GRID_BEAT, look.GRID_BAR, look.REBAR_EDGE):  # tick lines take the shade of their
                    # area; time signature change bar lines are faint purple
                    c = next((area_shade(f, by) if f else c for x0, x1, f in reversed(areas) if x0 <= x < x1), c)
                elif x < dark:
                    c = look.space_shade(c)
                self.create_line(x, 0, x, h, fill=c)
        for v, strong in self.labels():
            y = round(float(self.b2y(v)))
            self.create_line(kb, y, w, y, fill=look.CHART_GRID_STRONG if strong else look.CHART_GRID)
        self.draw_sig_marks()
        for v, past in ((MIN_BPM, h), (MAX_BPM, 0)):  # the slowest / fastest a file holds; beyond them faint red
            y = round(float(self.b2y(v)))
            if 0 <= y <= h:
                self.create_rectangle(kb, y, w, past, fill=look.TEMPO_BAD_BG, outline="")
                self.create_line(kb, y, w, y, fill=look.TEMPO_LIMIT, width=lw)
        if not self.log:  # 0 BPM: at the bottom, like the velocity pane
            y = round(float(self.b2y(0)))
            if 0 <= y <= h:
                self.create_line(kb, y, w, y, fill=look.CHART_GRID_STRONG)
        y = float(self.b2y(self._view_bpm))
        self.create_line(kb, y, w, y, fill=look.TEMPO_BASE, dash=(4, 3), width=lw)

    def _draw_keep_words(self, roll, keep_spans, run_of, kb, w, h, lw, top):
        """Draw the Keep timing words and too-close marks, then the limit arrows."""
        dense = self.dense_now()
        words = []  # per part: [x0, x1, too close, run, end beat, start beat]; side-by-side pieces of one run count as
        # one part
        # one word per part (user's choice)
        for x0, x1, u, b0, b1, i in keep_spans:
            # dashed orange line on each too-close spot, one per pixel (user 2026-10-22: shown while editing, not only
            # at export)
            bad = bisect.bisect_left(dense, b0 - 1e-9) < bisect.bisect_right(dense, b1 + 1e-9)
            shown = dense[bisect.bisect_left(dense, max(b0, roll.x2t(x0)) - 1e-9):
                          bisect.bisect_right(dense, min(b1, roll.x2t(x1)) + 1e-9)]
            for x in np.unique(np.round(roll.t2x(np.asarray(shown, float)))).tolist() if shown else ():
                self.create_line(x, 0, x, h, fill=look.WARN, dash=(3, 3), width=lw)
            if words and words[-1][3] == run_of.get(i) and abs(words[-1][4] - b0) < 1e-9:
                words[-1][1], words[-1][2], words[-1][4] = x1, words[-1][2] or bad, b1
            else:
                words.append([x0, x1, bad, run_of.get(i), b1, b0])
        for x0, x1, bad, *_ in words:
            text, colour = (tr("tempo.keep_dense"), look.WARN) if bad else (tr("tempo.keep"), look.TEMPO_KEEP)
            if x1 - x0 > 70 * self.scale:
                self.create_text((x0 + x1) / 2, top + 8 * self.scale, text=text, fill=colour,
                                 font=look.font(8, "bold"))
        marks = self.rebar_now()  # time signature change spots get arrows too
        if marks and roll.t2x(marks["b"]) > kb and roll.t2x(marks["a"]) < w:
            words.append([max(kb, roll.t2x(marks["a"])), min(w, roll.t2x(marks["b"])), False, None, marks["b"],
                          marks["a"]])
        self.draw_limit_arrows(words, kb, w, h)

    def _draw_tempo_line(self, tempo, base, worked, kb, w, h, lw, heard_mode):
        """Draw the tempo line, Fill's faint preview and the out-of-view arrows; returns (xs, beats, ys, preview)."""
        # the line itself, faded while the heard line is drawn (user 2026-10-24)
        preview = self.drag_preview()  # the drawn line as letting go gives it
        if preview and "tempo" in preview:
            pt = preview["tempo"]
            hold_tempo(pt)  # its text worked out once for this drawing
            line_of = (pt, plans(pt, base, self.app.ppq))
            xs, beats, ys = self.line_xy(line_of[1], w, kb, pt, base)
        else:
            line_of = (tempo, worked)
            xs, beats, ys = self.line_xy(worked, w, kb)
        # first / lowest / highest / last point per pixel column: a thick line of many points paints very slowly
        for coords, _ in screen_lines(np.column_stack([xs, ys]), 1.0, 0.0, 1.0, 0.0, (-10, -10, w + 10, h + 10)):
            self.create_line(*coords, width=lw + 1, fill=look.TEMPO_FADED if heard_mode else look.TEMPO_LINE)
        fp = self.fill_preview
        lines = [(xs, beats, ys, *line_of, False)]
        if fp is not None and not heard_mode:  # Fill's preview: faint, over its span only
            px, pb, py = self.line_xy(fp["worked"], w, kb, fp["tempo"], base)
            on = (pb >= fp["span"][0] - 1e-9) & (pb <= fp["span"][1] + 1e-9)
            if on.sum() >= 2:
                self.create_line(*np.column_stack([px[on], py[on]]).ravel().tolist(), fill=look.MELODY_PREVIEW,
                                 width=lw + 1, tags="fill_preview")
                lines.append((px[on], pb[on], py[on], fp["tempo"], fp["worked"], True))
        self.draw_off_marks(lines, w, kb, h, base)
        return xs, beats, ys, preview

    def _draw_heard(self, roll, app, tempo, base, ppq, worked, keep_spans, preview, kb, w, lw, heard_mode):
        """Draw the heard tempo of Keep timing notes and the dotted jump lines at part ends; returns heard_lines'
        list."""
        # dashed; solid in Heard tempo
        dash = () if heard_mode else (6, 3)
        loaded = (loaded_map.heard(app.loaded_map, file_tempos(app.loaded))
                  if app.loaded is not None and keep_spans else None)  # as shown: the moved bars' tempo
        heard = self.heard_lines(keep_spans, w, kb, preview and preview.get("heard"))
        lay = layout(tempo, base, ppq) if loaded is not None else None
        known = FileTempo(loaded, lay) if loaded is not None else None  # one reading for all parts shown
        by_point = {}  # each point's pieces, in order: a lookup per point, not a scan per part
        for n, (j, a, e, _) in enumerate(lay["keeps"] if lay is not None else ()):
            by_point.setdefault(j, []).append((n, a, e))
        for hx, hb, hy, i in heard:
            if loaded is not None and not heard_line(tempo["points"][i]) and len(hb):
                # a loaded MIDI: the file's tempo, from the tempo before the part when that was changed
                n = next((n for n, a, e in by_point.get(i, ()) if a / ppq <= hb[0] + 1e-9
                          and (e is None or hb[0] < e / ppq)), None)
                if n is None:
                    continue
                e = lay["keeps"][n][2]
                part = loaded_part(loaded, lay, n, 2 ** 62 if e is None else e, known)
                events = [(0, part[0][2])] + [(x, u) for x, _, u in part[1:]] if part else loaded
                x0, x1 = max(kb, hx[0]), hx[-1]
                long_line(self, self.heard_xy(events, x0, x1), fill=look.TEMPO_KEEP, dash=dash, width=lw + 1)
            elif len(hx) >= 2:
                self.create_line(*np.column_stack([hx, hy]).ravel().tolist(), fill=look.TEMPO_KEEP, dash=dash,
                                 width=lw + 1)
        starts = {round(b0, 9): k for k, (_, _, _, b0, _, _) in enumerate(keep_spans)}
        catches = {round(st["line"], 9) for st, _ in worked}
        for k, (hx, hb, hy, i) in enumerate(heard):
            b1 = keep_spans[k][4]
            x = roll.t2x(b1)
            if not len(hy) or b1 == math.inf or not kb <= x <= w or round(b1, 9) in catches:
                continue
            after = starts.get(round(b1, 9))
            if after is not None:
                nxt = next((g for g in heard if g[3] == keep_spans[after][5] and len(g[2])), None)
                y1 = nxt[2][0] if nxt is not None else None
            else:
                y1 = float(self.b2y(shown_bpm(tempo, base, [b1], worked, ppq)[0]))
            if y1 is not None and abs(y1 - hy[-1]) >= 1:
                self.create_line(x, hy[-1], x, y1, fill=look.TEMPO_KEEP, dash=(2, 2), width=lw)
        return heard

    def _draw_picked_part(self, heard, xs, beats, ys, lw, heard_mode):
        """Draw the picked part thicker (on the run's heard line in Heard tempo)."""
        pick = self.picked()
        if pick and pick[0] == "part":
            pts = self.ed()["points"]
            a, b = pts[pick[1]][0], pts[pick[1] + 1][0] if pick[1] + 1 < len(pts) else math.inf
            if heard_mode:
                span = self.run_span() or (0, 0)
                a, b = max(a, span[0]), min(b, span[1])
                got = [g for g in heard if len(g[1]) and span[0] - 1e-9 <= g[1][0] < span[1]]
                px = np.concatenate([g[0] for g in got]) if got else np.zeros(0)
                pb = np.concatenate([g[1] for g in got]) if got else np.zeros(0)
                py = np.concatenate([g[2] for g in got]) if got else np.zeros(0)
            else:
                px, pb, py = xs, beats, ys
            on = (pb >= a) & (pb < b)
            if on.sum() >= 2:
                self.create_line(*np.column_stack([px[on], py[on]]).ravel().tolist(), fill=look.TEMPO_PICKED,
                                 width=lw + 3)

    def _draw_catch_lines(self, roll, tempo, worked, kb, w, h, lw, top):
        """Draw the pinned edges, then each catch-up's line, latest point, triangle and words."""
        for at, k, _ in self.pins(tempo, worked):
            if kb <= roll.t2x(at) <= w:
                self.create_line(roll.t2x(at), 0, roll.t2x(at), h, width=lw * 4, tags="catch_pin",
                                 fill=look.TEMPO_DRAWN_EDGE if k == 3 else look.TEMPO_CATCH)
        for j, (st, plan) in enumerate(worked):
            ok = plan["ok"]
            col = look.TEMPO_CATCH if ok else look.ERROR
            picked = self.is_sel(tempo["catch"][j])
            if plan["latest"] is not None and (picked or not ok):  # dashed red: how far the line can go
                xl = roll.t2x(plan["latest"])
                if kb <= xl <= w:
                    self.create_line(xl, 0, xl, h, fill=look.ERROR, dash=(4, 3), width=lw)
            x = roll.t2x(st["line"])
            if x < kb - 5 or x > w + 5:
                continue
            self.create_line(x, 0, x, h, fill=col, width=lw * (3 if picked else 2))
            r = 5 * self.scale
            self.create_polygon(x - r, 0, x + r, 0, x, r * 1.4, fill=col, outline=col)
            text = bpm_text(plan["bpm"]) + " BPM" if ok else tr("tempo.not_possible") + (
                tr("tempo.why_" + plan["why"]).join((": ", "")) if plan.get("why") else "")  # reason text shown (user
                # 2026-10-24)
            xe = roll.t2x(st["end"]) if st["end"] is not None else x + 80 * self.scale
            item = self.create_text((x + min(xe, w)) / 2, top + 8 * self.scale, text=text, fill=col,
                                    font=look.font(8, "bold"))
            box = self.bbox(item)
            if box and box[0] < x + 2 * self.scale:  # wider than its area: starts just right of the line
                self.itemconfig(item, anchor="w")
                self.coords(item, x + 4 * self.scale, top + 8 * self.scale)
                box = self.bbox(item)
            if box and box[2] > w - 2:  # past the pane's right edge: text goes left of the line instead
                self.itemconfig(item, anchor="e")
                self.coords(item, x - 4 * self.scale, top + 8 * self.scale)

    def _draw_points(self, roll, tempo, worked, preview, kb, w, lw, heard_mode):
        """Draws the tempo points, the bend handle and the live line's end squares."""
        ends = {st["end"] for st, _ in worked if st["end"] is not None}
        r = 4 * self.scale
        if heard_mode:  # heard points of every run, the one being edited included
            span = self.run_span() or (0.0, -1.0)  # points past its ends are hidden (cut on the next edit)
            shown = (preview or {}).get("heard") or {}  # a line being drawn: its points as letting go gives them
            mine = [q for q in shown.get(id(self.run), self.ed()["points"]) if span[0] - 1e-9 <= q[0] <= span[1] + 1e-9]
            groups = [(mine, look.TEMPO_KEEP)] + [
                ([p for p in shown.get(id(q), heard_line(q)) if a - 1e-9 <= p[0] and (e is None or p[0] <= e + 1e-9)],
                 look.TEMPO_KEEP) for q, _, a, e in self.runs() if q is not self.run]
        else:
            groups = [(preview["tempo"]["points"] if preview and "tempo" in preview else tempo["points"], None)]
        for pts, col in groups:
            i0, i1 = self.shown_points(kb - r, w + r, pts)
            drawn = set()  # same-pixel dots drawn once: thousands of jumps would redraw one spot
            # more than one dot per 3 px: none until zoomed in; the line and a Select box still show them (user
            # 2026-10-29: thousands drew on every redraw)
            if (i1 - i0) * 3 > w - kb:
                continue
            for p in pts[i0:i1]:
                b, v = p[0], p[1]
                x, y = roll.t2x(b), float(self.b2y(v))
                if x < kb - r or x > w + r:
                    continue
                on = self.is_sel(p)
                edge = col or (look.TEMPO_CATCH if b in ends else look.TEMPO_LINE)
                spot = (round(x), round(y), on, edge)
                if spot in drawn:
                    continue
                drawn.add(spot)
                self.create_oval(x - r, y - r, x + r, y + r, fill=look.TEMPO_PICKED if on else look.CHART_POINT,
                                 outline=edge, width=lw + 1)
        got = self.handles()
        if got is not None:
            at = got[1]
            x, y, r = roll.t2x(at[0]), float(self.b2y(at[1])), 5 * self.scale
            self.create_oval(x - r, y - r, x + r, y + r, fill=look.CHART_POINT, outline=look.TEMPO_PICKED,
                             width=lw + 1)
        live = self.live_line()
        for b, v in live["ends"] if live is not None else ():
            x, y, r = roll.t2x(b), float(self.b2y(v)), 5 * self.scale
            self.create_rectangle(x - r, y - r, x + r, y + r, fill=look.CHART_POINT, outline=look.TEMPO_PICKED,
                                  width=lw + 1)

    def _draw_numbers(self, kb, h):
        """Draws the BPM numbers in the left strip."""
        self.create_rectangle(0, 0, kb, h, fill=look.RULER_BG, outline="")
        self.create_line(kb - 1, 0, kb - 1, h, fill=look.ROLL_EDGE)
        for v, strong in self.labels():
            y = float(self.b2y(v))
            if 5 * self.scale <= y <= h - 5 * self.scale:
                self.create_text(kb - 5, y, text=bpm_text(v), anchor="e", fill=look.LABEL,
                                 font=look.font(7, "bold") if strong else look.font(7))

    def draw_limits(self, lines, kb, w, h, lw):
        """Texts and bars for what the file can't do under Keep timing (user 2026-10-24): red = notes too close or no
        time signature fits, orange = CC or bar lines moved. Spots close on screen join into one band (user 2026-11-12:
        thousands of spots lagged); one text where a band starts in view."""
        roll, s = self.app.roll, self.scale
        font = look.font(8, "bold")
        th = 13 * s
        sig_x = [roll.t2x(b) for b, _, _, _ in self.sig_marks()]
        taken = []  # (x0, x1, y0, y1) of each text placed
        lims = self.all_limits()
        t0, t1 = roll.x2t(kb), roll.x2t(w)
        texts = []
        for kind, colour in (("gave", look.WARN), ("moved", look.WARN), ("rebar_cc", look.WARN),
                             ("rebar_round", look.WARN), ("dense", look.ERROR), ("unfit", look.ERROR),
                             ("rebar_dense", look.ERROR)):  # bar lines written a little off (BAR CARRY-OVER, the user's
                             # name for it)
            spots = lims.get(kind) or []
            lo = bisect.bisect_left(spots, t0)
            hi = bisect.bisect_right(spots, t1)
            if hi <= lo:
                continue
            xs = np.asarray(roll.t2x(np.asarray(spots[lo:hi], float)), float)
            cut = np.flatnonzero(np.diff(xs) > LIMIT_JOIN * s) + 1
            for a, b in zip(np.concatenate([[0], cut]).tolist(), np.concatenate([cut, [len(xs)]]).tolist()):
                xa, xb = float(xs[a]), float(xs[b - 1])
                if kind != "dense":  # dense spots already have their orange dashed lines
                    if xb - xa < 1:
                        self.create_line(xa, h - 8 * s, xa, h, fill=colour, width=lw * 2,
                                         tags=("limit", "limit_" + kind))
                    else:
                        self.create_rectangle(xa - lw, h - 8 * s, xb + lw, h, fill=colour, outline="",
                                              tags=("limit", "limit_" + kind))
                texts.append((kind, colour, max(xa, kb), xb - xa >= 1 and kind != "dense"))
        tws = {}
        free = {}
        for kind, colour, x, band in sorted(texts, key=lambda t: t[2]):  # left to right: later texts go on top
            text = tr("tempo.limit_" + kind)
            if kind not in tws:
                tws[kind] = tkfont.Font(font=font).measure(text)
            tw = tws[kind]
            if x < free.get(kind, -math.inf):
                continue
            x0, x1 = x + 3 * s, x + 3 * s + tw
            free[kind] = x1 + 20 * s
            low = any(self.crosses(lx, ly, x0, x1, h - th - 4 * s, h) for lx, ly in lines)
            # low texts (a line runs through): at the top, under the Keep timing words, lower still under a signature
            # mark
            y = (2 * ROW * s + 12 * s if any(x0 - 4 * s <= sx <= x1 for sx in sig_x) else 24 * s) if low \
                else h - th - (10 if band else 2) * s  # a band's text sits above its bar
            while any(a < x1 and x0 < b2 and abs(y - y0) < th for a, b2, y0, _ in taken):
                y = y + th if low else y - th
            taken.append((x0, x1, y, y + th))
            self.create_rectangle(x0 - 2 * s, y, x1 + 2 * s, y + th, fill=look.ROLL_BG, outline="",
                                  tags=("limit", "limit_" + kind))
            self.create_text(x0, y + th / 2, text=text, anchor="w", fill=colour, font=font,
                             tags=("limit", "limit_" + kind))

    @staticmethod
    def crosses(lx, ly, x0, x1, y0, y1):
        """True when the polyline (lx, ly) passes through the box; each piece is tested by its ends' box."""
        if len(lx) < 2:
            return False
        ax, bx, ay, by = lx[:-1], lx[1:], ly[:-1], ly[1:]
        on = (np.maximum(ax, bx) >= x0) & (np.minimum(ax, bx) <= x1)
        return bool(np.any(on & (np.maximum(ay, by) >= y0) & (np.minimum(ay, by) <= y1)))

    def limit_at(self, x, y):
        """Limit kind ("dense", "unfit", "gave") under the mouse, or None."""
        for item in self.find_overlapping(x - 1, y - 1, x + 1, y + 1)[::-1]:
            for tag in self.gettags(item):
                if tag.startswith("limit_"):
                    return tag[6:]
        return None

    def draw_drag(self, lw):
        """Draws the drag in progress: a select box or the pencil's line."""
        d, roll = self.drag, self.app.roll
        h, kb = self.winfo_height(), roll.kb_w
        p = self.placing
        areas = []  # catch-up drag: the yellow area, then the teal one up to the mouse
        if d and d["kind"] == "catch1" and d["span"]:
            areas.append((d["span"][0], d["span"][1], look.TEMPO_DRAWN_BG, look.TEMPO_DRAWN_EDGE))
        elif p and p["step"] == 2:
            areas.append((p["a"], p["b"], look.TEMPO_DRAWN_BG, look.TEMPO_DRAWN_EDGE))
            if p["hover"] is not None and p["hover"] > p["b"]:
                areas.append((p["b"], p["hover"], look.TEMPO_CATCH_BG, look.TEMPO_CATCH))
        for a, b, fill, edge in areas:
            x0, x1 = max(kb, roll.t2x(a)), max(kb, roll.t2x(b))
            self.create_rectangle(x0, 0, x1, h, fill=fill, outline="", stipple="gray50")
            for x in (x0, x1):
                self.create_line(x, 0, x, h, fill=edge, width=2, dash=(4, 3))
        spans = d["more"] + [d["span"]] * bool(d["span"]) if d and d["kind"] == "box" else self.bands
        if d and d["kind"] == "fill1":  # fill with tempo jumps: drawn as the select box it becomes
            spans = [d["span"]] if d["span"] else []
        if d and d["kind"] == "move" and d.get("copies") is not None and d.get("laid"):
            spans = [(a, b) for a, b in d["laid"] if b > a]
        if spans:
            h = self.winfo_height()
            draw_boxes(self, [(roll.t2x(a), 1, roll.t2x(b), h - 2) for a, b in spans], roll.kb_w, 0, self.scale)
        if not d:
            return
        if d["kind"] == "draw" and d["b1"] != d["b0"]:
            b0, v0, b1, v1 = d["b0"], d["v0"], d["b1"], d["v1"]
            if b1 < b0:
                b0, v0, b1, v1 = b1, v1, b0, v0
            kind = DRAWS.get(self.box.tool.get(), "line")
            t = np.linspace(0, 1, 129)
            c = curve(kind, self.box.draw_formula, t)
            if self.box.draw_scale == "exp":
                vals = 2 ** (math.log2(v0) + (math.log2(v1) - math.log2(v0)) * c)
            else:
                vals = np.clip(v0 + (v1 - v0) * c, MIN_BPM, MAX_BPM)
            xs = [roll.t2x(b0 + (b1 - b0) * k) for k in t]
            ys = self.b2y(vals)
            long_line(self, np.column_stack([xs, ys]).ravel().tolist(), fill=look.TEMPO_PICKED, width=lw + 2)
            if self.box.mode == "heard":  # parts outside Keep timing: faded, they get dropped
                bs = b0 + (b1 - b0) * t
                inside = np.zeros(len(t), bool)
                for _, _, a, e in self.runs():
                    inside |= (bs >= a) & (bs <= (math.inf if e is None else e))
                k = 0
                while k < len(t):
                    if inside[k]:
                        k += 1
                        continue
                    j = k
                    while j + 1 < len(t) and not inside[j + 1]:
                        j += 1
                    lo, hi = max(0, k - 1), min(len(t) - 1, j + 1)  # extend to the edge samples so no gap shows
                    seg = np.column_stack([xs[lo:hi + 1], ys[lo:hi + 1]]).ravel().tolist()
                    if len(seg) >= 4:
                        long_line(self, seg, fill=look.TEMPO_FADED, width=lw + 2)
                    k = j + 1

    def show_play_bpm(self):
        app = self.app
        if not self.box.winfo_ismapped():  # worked out only while the box shows (it runs each frame while playing)
            return
        t = math.floor(app.playhead * app.ppq + 1e-9)
        v = bpm_at(app.tempo, self.base(), app.ppq, t)
        # play line in or out of a catch-up area: asked only when stopped with nothing picked (else 14 ms a frame)
        idle = not (app.player.running or self.sel or self.part is not None or self.drag or self.placing)
        bar = (app.player.running, self.bar_catch() if idle else None)
        if bar != getattr(self, "_bar_catch", bar):
            self.box.sync()
        self._bar_catch = bar
        text = f"{v:,.2f}"  # bare number, no BPM (user 2026-10-22)
        if self.box.play_bpm.cget("text") != text:
            self.box.play_bpm.config(text=text)
        heard = self.heard_bpm_at(t)
        heard = f"({heard:,.2f})" if heard is not None and f"{heard:,.2f}" != text else ""
        if self.box.play_heard.cget("text") != heard:
            self.box.play_heard.config(text=heard)

    def heard_bpm_at(self, t):
        """Heard tempo at tick t inside a Keep timing part, else None."""
        app = self.app
        lay = layout(app.tempo, self.base(), app.ppq)
        for n, (_, a, e, _) in enumerate(lay["keeps"]):
            if a <= t and (e is None or t < e):
                u = np.asarray(keep_heard(lay, n, t, t + 1)).ravel()[0]
                return 60_000_000 / float(u)
        return None

    def draw_playhead(self):
        self.show_play_bpm()
        self.delete("playhead")
        roll = self.app.roll
        if roll.sx is None or not self.winfo_ismapped():
            return
        x = roll.play_x()
        if roll.kb_w <= x <= self.winfo_width():
            self.create_line(x, 0, x, self.winfo_height(), fill=look.PLAY_LINE, width=max(1, round(self.scale)),
                             tags="playhead")
