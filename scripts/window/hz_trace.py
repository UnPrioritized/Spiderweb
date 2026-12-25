"""The Hz bass window's "Hz shape…" window (user, 2026-10-10, was "Wave shape…"; notes/CLAUDE.md "HZ SHAPE WINDOW";
Note length rows under the drawing since 2026-10-13: length_rows): a line drawn
through one wave of the Hz bass (left to right) over its keys (bottom to top); every key row hits wherever the line
crosses it (hzbass.trace_hits). Straight lines from point to point. The line is stretched to all the keys, so the
key rows are drawn between its lowest and highest point, each with a dot where it hits.

Mouse: drag a point; a press on the line = a new point there, dragged; a press elsewhere = a new point at the line's
end; right-click / double-click a point = gone (2 stay). Each piece has a round dot in its middle (user, 2026-10-10):
dragged = the piece bends into a curve through it, right-click / double-click = straight again. Snapped to the grid
(1/16 each way), Shift = free. One undo step of the Hz bass window per change, on release; Ctrl+Z / Esc while held =
back to the press (HzMouse.held_fx). Each shown key row's notes are faint bars from its hits to their ends (the
Note length; wrapping past the right edge; ticks counted at the Hz bass's own key): drag any bar's end = every note
that whole % of a wave (user 2026-10-13), one step on release like the box. Under the drawing: preview strips at a
few pitches (draw_strips). With no Hz bass to hold it yet (nothing made, a spam shape without notes) a
change makes no step there: this window undoes those itself (local_step), so Ctrl+Z never lands on a step of the
piano roll's. The shape is the Hz bass's (its picked layer's) sound setting hz["trace"], kept in the Hz bass
window's `extra`."""

import copy
import math
import tkinter as tk
from tkinter import messagebox, ttk

import numpy as np

from files.lang import tr
from files.mathexpr import calc
from notes.hz_settings import clean_trace
from notes.hzbass import (FULL_LENGTH, HZ_DEFAULTS, START_TRACE, TRACE_POINTS, clean_extra, hz_gate,
                          key_range, length_ticks, trace_hits, trace_line)
from roll.roll_shared import SLOT_COLORS
from window.widgets import bind_double
from window import look
from window.hz_gates import LENGTH_UNITS
from window.hz_layers import layer_colour
from window.widgets import Scrub, Tooltip, long_line, menu_click, popup_menu, name_list, no_spaces, remember_place, set_names

GRID = 16  # grid cells each way
PAD = 14  # px round the drawing, times the UI scale
GRAB = 7  # px: how near a press grabs a point or the line (times the UI scale)
ROWS_SHOWN = 64  # more key rows than this: some drawn (every nth); the rest still hit
MAX_BARS = 3000  # bars drawn stay under this; more bars means fewer rows drawn
QUICK_BARS = 600  # more bars than this while dragging: drawn once the mouse rests (rest_draw)
STRIP_H = 110  # px tall, the preview strips (times the UI scale; user 2026-10-13: how it looks low and high)
STRIP_ROWS = 32  # key rows per strip drawn at most this many; the rest skipped
STRIP_GAP = 6  # px between strips (times the UI scale)
STRIP_WAVES = 48  # most waves the highest strip shows
STRIP_WAIT = 120  # ms: strips drawn again once the mouse rests this long while it holds something
FIXED_STRIPS = (21, 33, 45, 57)  # keys shown while the Hz bass has no notes (an octave apart)
# starting shapes of the Shapes ▾ menu (my picks): the saw hits each key once a wave, the others twice
SHAPES = {"straight": [list(p) for p in START_TRACE],  # as it starts; Reset shows it
          "saw": [[0.0, 0.0], [1.0, 1.0]],
          "triangle": [[0.0, 0.0], [0.5, 1.0], [1.0, 0.0]],
          "sine": [[i / 32, round(0.5 - 0.5 * math.cos(2 * math.pi * i / 32), 6)] for i in range(33)],
          "square": [[0.0, 0.0], [0.0, 1.0], [0.5, 1.0], [0.5, 0.0], [1.0, 0.0]]}


def read_named(folder, clean_points):
    """Saved lines [{name, points, path}] of a presets folder, oldest first, one file each. Also the LFO shape bank.
    clean_points gives the kept points or None (file left out)."""
    def clean(s):
        name, pts = clean_shape_name(str(s["name"])), clean_points(s["points"])
        return name and pts and {"name": name, "points": pts}
    return [dict(item, path=p) for p, item in folder.found(clean)]


def add_named(folder, name, points):
    """Saves a new line as the newest, its name made free; returns that name. OSError if it can't be written."""
    name = free_shape_name(name, [s for _, s in folder.found(lambda s: s)])  # every file's name, usable or not
    folder.save({"name": name, "points": points})
    return name


def trace_points(raw):
    """Cleaned points of a saved line; the start shape if it holds that; else None."""
    return clean_trace(raw) or ([list(p) for p in START_TRACE] if raw == [list(p) for p in START_TRACE] else None)


def load_shapes():
    """Saved lines (read_named), newest last, from user/presets/Hz shape lines/."""
    from window import preset_files
    return read_named(preset_files.HZ_LINES, trace_points)


def clean_shape_name(name):
    from window.drawer import clean_name
    return clean_name(name)


def built_in_name(name):
    """True if the name is a ready-made shape's: its id or shown name, any capitals."""
    low = name.casefold()
    return any(low in (k.casefold(), tr("hz.trace_" + k).casefold()) for k in SHAPES)


def free_shape_name(name, items):
    """name, or "name (2)", "(3)"... when taken (any capitals); cut to fit NAME_MAX."""
    from window.drawer import NAME_MAX
    used = {s["name"].casefold() for s in items}
    out, k = name, 2
    while out.casefold() in used:
        end = f" ({k})"
        out, k = name[:NAME_MAX - len(end)].rstrip() + end, k + 1
    return out


def length_box(app, parent, var, apply, label=None):
    """Note length box frame (not placed): .entry, .unit (LENGTH_UNITS dropdown), .scrub. apply() on Enter, focus out,
    scrub steps and unit picks."""
    f = ttk.Frame(parent)
    f.entry = ttk.Entry(f, textvariable=var, width=7)
    f.entry.pack(side="left", padx=(0, 4))
    names = [tr("hz.length_" + u) for u in LENGTH_UNITS]
    f.unit = ttk.Combobox(f, values=names, state="readonly", width=max(map(len, names)) + 1)
    f.unit.current(0)
    f.unit.pack(side="left")
    f.unit.bind("<<ComboboxSelected>>", lambda e: apply())
    f.entry.bind("<Return>", lambda e: apply())
    f.entry.bind("<FocusOut>", lambda e: no_spaces(var) or apply())
    f.scrub = Scrub(app, [(f.entry, var, apply)], (1, 10, 1), 1, 100, label=label)
    wave = lambda: LENGTH_UNITS[max(0, f.unit.current())] == "wave"
    f.scrub.read = lambda text: wave_percent(text) if wave() else calc(text)  # a typed 1/8 = 12.5 % of a wave

    def step_for(value, n, state):  # % of a wave: 0.1 steps at 1 % and under, so 0.1..1 % can be reached
        step = f.scrub.step_size(state)
        return 0.1 if wave() and (value < 1 - 1e-9 or (value <= 1 + 1e-9 and n < 0)) else step
    f.scrub.step_for = step_for
    for w in (f.entry, f.unit):
        Tooltip(w, tr("hz.length_tip"))
    return f


def wave_percent(text):
    """A "% of a wave" text as %: a fraction up to 1 ("1/8") is its share (12.5)."""
    v = float(calc(text))
    return v * 100 if "/" in text and 0 < v <= 1 else v


def note_share(length, gap, wave, ppq, whole=False):
    """Note length in ticks, as hzbass.note_lengths makes them: gap = to the key's next hit, wave = one wave; whole:
    whole ticks, at least 1."""
    if "beats" in length:
        new = np.minimum(length_ticks(length, ppq), gap)
    elif "wave" in length:
        new = np.minimum(np.floor(wave * length["wave"] + 0.5) if whole else wave * length["wave"], gap)
    else:
        new = np.floor(gap * length["pct"] / 100.0 + 0.5) if whole else gap * length["pct"] / 100.0
    return np.maximum(new, 1) if whole else new


def row_hits(line, n):
    """Hits of each of n key rows in a wave (0..1), lowest row first; same-moment hits merge."""
    return [sorted({round(x, 9) for x in trace_hits(line, (k + 0.5) / n)}) for k in range(n)]


def gaps(hits):
    """Distance (waves) from each hit to its row's next hit, wrapping; a hit at 0 and one at 1 count as one."""
    at = sorted({round(x % 1.0, 9) for x in hits})
    to = {x: (at[(i + 1) % len(at)] - x) % 1.0 or 1.0 for i, x in enumerate(at)}
    return [to[round(x % 1.0, 9)] for x in hits]


def row_notes(hits, wave, span, length, ppq):
    """Start and end ticks of a key row's notes over span (hits 0..1 per wave, wave in ticks). Starts can be below 0:
    notes from the wave before still sound."""
    n = np.arange(-1, int(span / wave) + 3)
    s = np.unique(np.round((n[:, None] + np.asarray(hits, float)[None, :]) * wave).astype(np.int64).ravel())
    s, gap = s[:-1], np.diff(s)
    e = s + note_share(length, gap, wave, ppq, whole=True).astype(np.int64)
    keep = (s < span) & (e > 0)
    return s[keep], e[keep]


def open_trace(hz):
    """Shows the Hz shape window (made hidden with the Hz bass window); returns it."""
    if hz.trace_win is not None and hz.trace_win.winfo_exists():
        hz.sync()  # so its Note length rows match the Hz bass
        hz.trace_win.deiconify()
        hz.trace_win.lift()
    else:
        hz.trace_win = TraceWindow(hz)
    hz.trace_win.refresh()
    return hz.trace_win


def own_trace(pts):
    """The line to keep on its own: None when it is the start shape."""
    pts = [list(p) for p in pts]
    return None if pts == [list(p) for p in START_TRACE] else pts


def shown_trace(extra, hz=None):
    """The wave shape to play: extra's own, else the Hz bass's main one, else the start shape; a list of [x, y]."""
    return [list(p) for p in extra.get("trace") or (hz or {}).get("main_trace") or START_TRACE]


class TraceWindow(tk.Toplevel):
    def __init__(self, hz, hidden=False):
        """hidden: made with the Hz bass window; open_trace shows it."""
        super().__init__(hz)
        if hidden:
            self.withdraw()
        self.hz, self.app = hz, hz.app
        s = self.s = hz.app.scale
        self.title(tr("hz.trace_title"))
        self.transient(hz)
        self.geometry(f"{round(460 * s)}x{round(660 * s)}")
        self.minsize(round(360 * s), round(640 * s))  # keeps the drawing ~200 px tall under the strips
        self.pts = shown_trace(hz.extra, (hz.target() or {}).get("hz"))
        self.drag = None  # {"i": point, "was": old points, "before": fx state} while a point is held
        self.bar = None  # while a note end is dragged: {"x": press x, "from": length in waves, "pct": now}
        self.ends = []  # each note end drawn: (x, y, length in waves)
        self.strips_timer = None
        self.resting = False  # True while rest_draw draws everything
        self.placed = False  # last press added a point
        self.local, self.local_redo = [], []  # undo / redo shapes for changes no Hz bass held (local_step)
        self.local_for = None  # what the local undo was made for (waiting_for)
        self.drawn = None  # what the drawing shows (look_now)
        hint = ttk.Label(self, text=tr("hz.trace_hint"), foreground=look.HINT, padding=(8, 0, 8, 8))
        hint.pack(side="bottom", fill="x")  # packed first: they stay visible when the window is small
        hint.bind("<Configure>", lambda e: hint.config(wraplength=max(1, e.width - round(16 * s))))
        self.length_rows(hz)
        f = self.own_row(self, "trace", hz.on_trace_all, hz.on_trace_back)
        f.pack(side="bottom", fill="x", padx=8, pady=(0, 6))
        hz.trace_own_row = f.parts
        bar = ttk.Frame(self, padding=(8, 2, 8, 2))
        bar.pack(side="bottom", fill="x")
        b = ttk.Button(bar, text=tr("hz.trace_reset"), command=self.reset, takefocus=False)
        b.pack(side="left")
        Tooltip(b, tr("hz.trace_reset_tip"))
        self.saved = []  # saved lines as the box lists them, newest first (fill_shapes)
        self.pick = None  # the box's pick: ("ready", id), ("saved", index in saved), or None (show_pick)
        box = self.shapes_box = name_list(ttk.Combobox(bar, state="readonly", width=14, takefocus=False,
                                                       postcommand=self.fill_shapes))
        box.pack(side="left", padx=(6, 0))
        box.bind("<<ComboboxSelected>>", lambda e: self.on_pick())
        Tooltip(box, tr("hz.trace_shapes_tip"))
        b = ttk.Button(bar, text=tr("hz.trace_save"), command=self.save_shape, takefocus=False)
        b.pack(side="left", padx=(6, 0))
        Tooltip(b, tr("hz.trace_save_tip"))
        b = self.delete_btn = ttk.Button(bar, text=tr("hz.trace_delete"), command=self.delete_shape, takefocus=False)
        b.pack(side="left", padx=(6, 0))
        Tooltip(b, tr("hz.trace_delete_tip"))
        self.says = ttk.Label(self, text="", foreground=look.INFO, padding=(8, 0, 8, 0))  # own line: the bar is full
        # with the shapes box, Save… and Delete
        self.says.pack(side="bottom", fill="x")
        self.fill_shapes()
        st = self.strips = tk.Canvas(self, background=look.CHART_BG, highlightthickness=0, height=round(STRIP_H * s))
        st.pack(side="bottom", fill="x", padx=8, pady=(0, 4))
        st.bind("<Configure>", lambda e: self.draw_strips())
        Tooltip(st, tr("hz.trace_strips_tip"))
        c = self.canvas = tk.Canvas(self, background=look.CHART_BG, highlightthickness=0, takefocus=True)
        c.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        c.bind("<Configure>", lambda e: self.draw())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        bind_double(c, self.on_double, self.on_press)
        c.bind("<ButtonPress-3>", self.on_right)
        c.bind("<Motion>", self.on_motion)
        c.bind("<Escape>", lambda e: self.cancel_drag())
        self.bind("<F1>", lambda e: (self.app.open_help("hz_shape"), "break")[1])  # its help page; the hint is short
        self.protocol("WM_DELETE_WINDOW", self.close)
        remember_place(self, "hz_shape")  # not hz_trace: the window grew for the strips, and an old size would squash
        # it

    def length_rows(self, hz):
        """Note length box and its own row (user 2026-10-13: moved here from Settings; user 2026-10-14: a layer can have
        its own). Widgets are the Hz bass window's, kept alive because the window is only hidden when closed; changes
        are its undo steps."""
        app = self.app
        box = ttk.Frame(self, padding=(8, 0, 8, 6))
        box.pack(side="bottom", fill="x")
        lb = ttk.Label(box, text=tr("hz.length"))
        lb.grid(row=0, column=0, sticky="e", padx=(0, 8), pady=2)
        hz.length_row = length_box(app, box, hz.length_var, hz.on_length, lb)
        hz.length_row.grid(row=0, column=1, sticky="w", pady=2)
        Tooltip(lb, tr("hz.length_tip"))
        box.columnconfigure(1, weight=1)
        f = self.own_row(box, "length", hz.on_length_all, hz.on_length_back)
        f.grid(row=1, column=1, sticky="we", pady=(0, 2))
        hz.length_own_row = f.parts
        hz.stick_box = ttk.Checkbutton(box, text=tr("hz.stick"), variable=hz.stick, command=hz.on_stick,
                                       takefocus=False)
        hz.stick_box.grid(row=2, column=1, sticky="w", pady=2)
        hz.stick_tip = Tooltip(hz.stick_box, tr("hz.stick_tip"))

    def own_row(self, parent, what, every, back):
        """Layer line under the bar / Note length box: whose setting it is, Use for all layers, Back to the main (what =
        "length" or "trace"). Always button-tall so nothing moves (user 2026-10-14)."""
        f = ttk.Frame(parent)
        mark = ttk.Label(f, text="")
        Tooltip(mark, tr(f"hz.{what}_layer_tip"))
        b1 = ttk.Button(f, text=tr("hz.use_for_all"), command=every, takefocus=False)
        Tooltip(b1, tr(f"hz.{what}_all_tip"))
        b2 = ttk.Button(f, text=tr(f"hz.{what}_back"), command=back, takefocus=False)
        Tooltip(b2, tr(f"hz.{what}_back_tip"))
        f.config(height=b1.winfo_reqheight())
        f.pack_propagate(False)
        f.parts = (f, mark, b1, b2)
        return f

    # ------------------------------------------------------------ where things are

    def area(self):
        """Drawing area (left, top, width, height) in px."""
        pad = PAD * self.s
        w, h = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        return pad, pad, max(1.0, w - 2 * pad), max(1.0, h - 2 * pad)

    def xy(self, p):
        x0, y0, w, h = self.area()
        return x0 + p[0] * w, y0 + (1.0 - p[1]) * h

    def point_at(self, e, snap=True):
        """Mouse spot as [x, y] in 0..1, snapped to the grid unless Shift is held."""
        x0, y0, w, h = self.area()
        x, y = (e.x - x0) / w, 1.0 - (e.y - y0) / h
        if snap and not e.state & 0x1:
            x, y = round(x * GRID) / GRID, round(y * GRID) / GRID
        return [min(1.0, max(0.0, x)), min(1.0, max(0.0, y))]

    def grabbed(self, e):
        """Number of the point under the mouse, or None."""
        best, near = None, GRAB * self.s
        for i, p in enumerate(self.pts):
            x, y = self.xy(p)
            d = max(abs(x - e.x), abs(y - e.y))
            if d <= near:
                best, near = i, d
        return best

    def middle(self, i):
        """Where piece i's round dot sits: halfway, moved by its bend."""
        a, b = self.pts[i - 1], self.pts[i]
        bx, by = (b[2], b[3]) if len(b) >= 4 else (0.0, 0.0)
        return [(a[0] + b[0]) / 2 + bx, (a[1] + b[1]) / 2 + by]

    def dots(self):
        """Numbers of the pieces that get a dot: bent ones, and straight ones long enough on screen."""
        out = []
        for i in range(1, len(self.pts)):
            (ax, ay), (bx, by) = self.xy(self.pts[i - 1]), self.xy(self.pts[i])
            if len(self.pts[i]) >= 4 or ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 >= 4 * GRAB * self.s:
                out.append(i)
        return out

    def bend_at(self, e):
        """Number of the piece whose dot is under the mouse, or None."""
        best, near = None, GRAB * self.s
        for i in self.dots():
            x, y = self.xy(self.middle(i))
            d = ((x - e.x) ** 2 + (y - e.y) ** 2) ** 0.5
            if d <= near:
                best, near = i, d
        return best

    def on_line(self, e):
        """(point number, 0..1 along the piece) under the mouse, or None."""
        best, near = None, GRAB * self.s
        for i in range(1, len(self.pts)):
            line = [self.xy(p) for p in trace_line([self.pts[i - 1], self.pts[i]])]
            for k, ((ax, ay), (bx, by)) in enumerate(zip(line, line[1:])):
                dx, dy = bx - ax, by - ay
                t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((e.x - ax) * dx + (e.y - ay) * dy) / (dx * dx + dy * dy)))
                d = ((ax + t * dx - e.x) ** 2 + (ay + t * dy - e.y) ** 2) ** 0.5
                if d <= near:
                    best, near = (i, (k + t) / (len(line) - 1)), d
        return best

    def split(self, i, t, p):
        """Puts point p into piece i at t along it; a bent piece keeps its curve on both sides."""
        a, b = self.pts[i - 1], self.pts[i]
        if len(b) < 4:
            self.pts.insert(i, p)
            return
        cx, cy = 2 * b[2] + (a[0] + b[0]) / 2, 2 * b[3] + (a[1] + b[1]) / 2  # the curve's pull point
        l = [a[0] + t * (cx - a[0]), a[1] + t * (cy - a[1])]  # pull points of the left and right halves
        r = [cx + t * (b[0] - cx), cy + t * (b[1] - cy)]
        self.pts[i] = [b[0], b[1], (r[0] - (p[0] + b[0]) / 2) / 2, (r[1] - (p[1] + b[1]) / 2) / 2]
        self.pts.insert(i, [p[0], p[1], (l[0] - (a[0] + p[0]) / 2) / 2, (l[1] - (a[1] + p[1]) / 2) / 2])
        self.pull_in(i)
        self.pull_in(i + 1)

    def rows(self):
        """Key rows of the shown Hz bass: its keys, or the default range when it has none."""
        sh = self.hz.target()
        if sh is not None and sh["kind"] in ("custom", "funnel") and sh.get("pts"):
            lo, hi = key_range(sh)
        else:
            lo, hi = self.app.hz_defaults["lo"], self.app.hz_defaults["hi"]
        return max(1, hi - lo + 1)

    def length_now(self):
        """Note length shown: the layer's own, else the Hz bass's (100 % if none); while an end is dragged, that % of a
        wave."""
        if self.bar is not None and self.bar["pct"] is not None:
            return {"wave": self.bar["pct"] / 100.0}
        sh = self.hz.length_target()
        if sh is None:
            return FULL_LENGTH
        return self.hz.extra.get("own_length") or sh["hz"].get("own_length") or sh["hz"].get("length") or FULL_LENGTH

    def bpm(self):
        sh = self.hz.target()
        return (sh["hz"]["bpm"] if sh is not None and sh.get("hz") else None) or self.app.current_bpm() or 120.0

    def main_wave(self):
        """One wave of the Hz bass's own tone, in ticks (from its Pitch key)."""
        sh = self.hz.target()
        hz = sh["hz"] if sh is not None and sh.get("hz") else HZ_DEFAULTS
        return hz_gate(hz, self.bpm()) * self.app.ppq

    def strip_keys(self):
        """Pitches for the strips, low to high: lowest, middle and highest note of the shown layer; FIXED_STRIPS if
        none."""
        ps = sorted({round(t["key"] + t.get("cents", 0.0) / 100.0, 6) for t in self.hz.tones or []})
        if not ps:
            return FIXED_STRIPS
        return tuple(sorted({ps[0], ps[len(ps) // 2], ps[-1]}))

    def note_colour(self):
        """(fill, edge) colours of the strips' notes: the shown layer's."""
        hz = (self.hz.target() or {}).get("hz") or {}
        return layer_colour(hz, hz.get("layer", 0)) if hz.get("layers") else SLOT_COLORS[0]

    # ------------------------------------------------------------ drawing

    def refresh(self):
        """Takes the shape from the Hz bass window unless a point is held; redraws only when what it shows changed."""
        if self.drag is None:
            self.pts = shown_trace(self.hz.extra, (self.hz.target() or {}).get("hz"))
        if self.drawn != self.look_now():
            self.draw()
        sh = self.hz.target()
        hz = (sh or {}).get("hz") or {}
        title = (tr("hz.trace_title_layer", layer=self.hz.layers.name_of(hz, hz.get("layer", 0)))
                 if hz.get("layers") else tr("hz.trace_title"))  # layer name in the title (user 2026-10-14)
        if self.title() != title:
            self.title(title)

    def check_local(self):
        """Forgets its own undo steps when their shape changed or a Hz bass now holds the line."""
        if self.local_for != self.waiting_for() or (self.hz.target() or {}).get("hz"):
            self.local, self.local_redo = [], []

    def look_now(self):
        """What the drawing shows; refresh() skips draw() when this is unchanged."""
        return ([list(p) for p in self.pts], self.rows(), self.canvas.winfo_width(), self.canvas.winfo_height(),
                self.length_now(), self.main_wave(), self.app.ppq, self.strip_keys(), self.note_colour())

    def draw(self):
        c, s = self.canvas, self.s
        c.delete("all")
        self.drawn = self.look_now()
        x0, y0, w, h = self.area()
        for i in range(GRID + 1):  # quarter lines stronger
            colour = look.CHART_GRID_STRONG if i % (GRID // 4) == 0 else look.CHART_GRID
            c.create_line(x0 + i * w / GRID, y0, x0 + i * w / GRID, y0 + h, fill=colour)
            c.create_line(x0, y0 + i * h / GRID, x0 + w, y0 + i * h / GRID, fill=colour)
        line = trace_line(self.pts)
        lo, hi = min(p[1] for p in line), max(p[1] for p in line)
        for a, b in ((hi, 1.0), (0.0, lo)):  # bands outside the line's height: no keys there
            if b - a > 1e-9:
                c.create_rectangle(x0, y0 + (1 - b) * h, x0 + w, y0 + (1 - a) * h, fill=look.CHART_BAND, outline="",
                                   stipple="gray50")
        n = self.rows()
        hits_of = row_hits(line, n)  # same-moment hits: one note
        total = sum(map(len, hits_of))
        every = max(1, -(-n // ROWS_SHOWN))
        while every < n and sum(len(x) for x in hits_of[::every]) > MAX_BARS:  # fewer rows until under MAX_BARS
            every += 1
        # while a point is held over many bars: only the line until the mouse rests
        quick = self.drag is not None and not self.resting and sum(len(x) for x in hits_of[::every]) > QUICK_BARS
        r = 2.5 * s
        length, wave, ppq = self.length_now(), self.main_wave(), self.app.ppq
        bh = max(2.0, min(8 * s, 0.6 * every * (hi - lo) * h / n))  # bar height, within its row's room
        self.ends = []
        dots = []
        for k, hits in enumerate(hits_of):
            if k % every or quick:
                continue
            y = (k + 0.5) / n
            py = y0 + (1 - (lo + y * (hi - lo))) * h if hi - lo > 1e-12 else y0 + (1 - lo) * h
            if hi - lo > 1e-12:
                c.create_line(x0, py, x0 + w, py, fill=look.CHART_BAND)
            for x, gap in zip(hits, gaps(hits)):  # each note faint, from its hit to its end; wraps past the right edge
                size = float(note_share(length, gap * wave, wave, ppq)) / wave
                end = x + size
                for a, b in ((x, min(end, 1.0)), (0.0, end - 1.0)):
                    if b - a > 1e-9:
                        c.create_rectangle(x0 + a * w, py - bh / 2, x0 + b * w, py + bh / 2, fill=look.HZ_NOTE_BAR,
                                           outline=look.HZ_NOTE_BAR_EDGE)  # edged: touching notes stay apart (user)
                self.ends.append((x0 + (end if end <= 1.0 + 1e-9 else end - 1.0) * w, py, size, size >= gap - 1e-9))
                dots.append((x0 + x * w, py))
        for px, py in dots:  # on top of the bars
            c.create_oval(px - r, py - r, px + r, py + r, fill=look.HZ_GREEN, outline="")
        c.create_rectangle(x0, y0, x0 + w, y0 + h, outline=look.CHART_FRAME)
        long_line(c, [v for p in line for v in self.xy(p)], fill=look.CHART_LINE, width=max(1, round(2 * s)))
        q = 3.5 * s
        for i in self.dots():  # each piece's round dot: drag to bend the piece
            x, y = self.xy(self.middle(i))
            c.create_oval(x - q, y - q, x + q, y + q, fill=look.CHART_POINT if len(self.pts[i]) < 4 else look.CHART_LINE,
                          outline=look.CHART_LINE)
        for p in self.pts:
            x, y = self.xy(p)
            c.create_rectangle(x - q, y - q, x + q, y + q, fill=look.CHART_POINT, outline=look.CHART_LINE)
        self.show_pick()
        times = total / n
        if abs(times - 1.0) < 1e-9:
            self.says.config(text=tr("hz.trace_same"), foreground=look.INFO)
        else:
            self.says.config(text=tr("hz.trace_times", times=f"{times:.2f}".rstrip("0").rstrip(".")),
                             foreground=look.WARN if times > 1.0 else look.INFO)
        if self.strips_timer:
            self.after_cancel(self.strips_timer)
            self.strips_timer = None
        if (self.drag is not None or self.bar is not None) and not self.resting:  # held: strips, and bars if quick,
        # drawn once the mouse rests
            self.strips_timer = self.after(STRIP_WAIT, self.rest_draw if quick else self.draw_strips)
        else:
            self.draw_strips()

    def rest_draw(self):
        """Mouse rests holding a point: draws the bars and dots left out while it moved."""
        self.strips_timer = None
        if not self.canvas.winfo_exists():
            return
        self.resting = True
        try:
            self.draw()
        finally:
            self.resting = False

    def draw_strips(self):
        """Preview strips (user 2026-10-13): notes at a few pitches, low to high, like the piano roll, over the same
        time span. Only the drawing and Note length count, not effects."""
        c, s = self.strips, self.s
        self.strips_timer = None
        if not c.winfo_exists():  # a pending timer after the window closed
            return
        c.delete("all")
        cw, ch = c.winfo_width(), c.winfo_height()
        if cw < 10 or ch < 10:
            return
        keys, ppq, bpm = self.strip_keys(), self.app.ppq, self.bpm()
        waves = [hz_gate({"key": k, "cents": 0.0}, bpm) * ppq for k in keys]
        span = min(4 * waves[0], STRIP_WAVES * waves[-1])  # 4 waves of the lowest, or fewer when the highest would draw
        # too many
        n = self.rows()
        every = max(1, -(-n // STRIP_ROWS))
        rows = row_hits(trace_line(self.pts), n)[::every]
        length = self.length_now()
        fill, edge = self.note_colour()
        gap = STRIP_GAP * s
        sw = (cw - gap * (len(keys) - 1)) / len(keys)
        rh = (ch - 1) / len(rows)
        for i, wave in enumerate(waves):
            left = i * (sw + gap)
            c.create_rectangle(left, 0, left + sw - 1, ch - 1, fill=look.HZ_BG, outline="")
            for j, hits in enumerate(rows):
                top = ch - 1 - (j + 1) * rh
                if rh >= 4 and j:
                    c.create_line(left, top + rh, left + sw - 1, top + rh, fill=look.HZ_ROW_LINE)
                starts, ends = row_notes(hits, wave, span, length, ppq)
                a = np.floor(left + np.maximum(starts, 0) / span * (sw - 1)).astype(int)
                b = np.maximum(a + 1, np.ceil(left + np.minimum(ends, span) / span * (sw - 1)).astype(int))
                if not len(a):
                    continue
                first = np.flatnonzero(np.concatenate([[True], a[1:] != a[:-1]]))  # each note its own, edge and all
                a, b = a[first], np.minimum(np.maximum.reduceat(b, first), int(left + sw - 1))  # like the piano roll
                line = edge if rh >= 3 else ""  # user: touching notes drawn as one looked like a long note; edges only
                # when rows are 3 px or taller
                for p, q in zip(a.tolist(), b.tolist()):  # a note in one pixel: one
                    c.create_rectangle(p, top + 1, q, top + rh, fill=fill, outline=line)
            c.create_rectangle(left, 0, left + sw - 1, ch - 1, outline=look.CHART_FRAME)

    # ------------------------------------------------------------ the mouse

    def bar_at(self, e):
        """the note's end under the mouse (length in waves), or None; where an end sits on the line, the line wins"""
        if self.hz.length_target() is None:
            return None
        best, near = None, GRAB * self.s
        line = None
        for x, y, size, full in self.ends:
            d = max(abs(x - e.x), abs(y - e.y) / 1.5)
            if d <= near and full:
                if line is None:
                    line = self.on_line(e) is not None
                if line:
                    continue
            if d <= near:
                best, near = size, d
        return best

    def box_share(self):
        """the Note length as a share of a wave (where a bar drag starts from; not the drawn bar, a next hit may cut it
        short)"""
        length = self.length_now()
        if "wave" in length:
            return length["wave"]
        if "beats" in length:
            return min(1.0, length_ticks(length, self.app.ppq) / self.main_wave())
        return length["pct"] / 100.0

    def on_motion(self, e):
        """over a note's end: sideways arrows (drag changes every note's length)"""
        want = "sb_h_double_arrow" if self.drag is None and self.grabbed(e) is None and not self.bend_at(e) and (
            self.bar is not None or self.bar_at(e) is not None) else ""
        if str(self.canvas.cget("cursor")) != want:
            self.canvas.config(cursor=want)

    def length_box(self):
        """the Note length box: (variable, row, apply)"""
        hz = self.hz
        return hz.length_var, hz.length_row, hz.on_length

    def on_press(self, e):
        self.canvas.focus_set()
        if self.drag is not None or self.bar is not None or menu_click(self.canvas):  # the click that closed a menu:
        # nothing
            return
        was = [list(p) for p in self.pts]
        i = self.grabbed(e)
        bend = i is None and self.bend_at(e)
        if bend:
            i = bend
        if i is None and self.bar_at(e) is not None:  # a note's end: every note's length follows (user)
            var, row, _ = self.length_box()
            self.bar = {"x": e.x, "from": self.box_share(), "pct": None, "was": (var.get(), row.unit.current())}
            self.placed = True  # a double click there takes nothing out
            return
        self.placed = i is None  # a double click on the new point doesn't take it out again
        if i is None:
            if len(self.pts) >= TRACE_POINTS:
                return self.bell()
            got = self.on_line(e)
            if got is None:
                i = len(self.pts)
                self.pts.append(self.point_at(e))
            else:
                i = got[0]
                self.split(i, got[1], self.point_at(e))
        self.drag = {"i": i, "bend": bool(bend), "was": was, "before": self.hz.fx.state(), "at": (e.x, e.y),
                     "moved": False, "start": [list(p) for p in self.pts]}  # the points at the press, new point in
        self.draw()

    def on_drag(self, e):
        if self.bar is not None:
            return self.drag_bar(e)
        d = self.drag
        if d is None:
            return
        if not d["moved"] and max(abs(e.x - d["at"][0]), abs(e.y - d["at"][1])) < 3:
            return  # under 3 px is still a click
        d["moved"] = True
        i, p = d["i"], self.point_at(e)
        if d["bend"]:  # the round dot: the piece bends so its middle sits there
            a, b = self.pts[i - 1], self.pts[i]
            bx, by = p[0] - (a[0] + b[0]) / 2, p[1] - (a[1] + b[1]) / 2
            self.pts[i] = b[:2] + ([bx, by] if max(abs(bx), abs(by)) > 1e-9 else [])
        else:  # a point: the bends on both sides kept, pulled in so their dots stay inside
            self.pts = [list(q) for q in d["start"]]
            self.pts[i] = p + self.pts[i][2:]
            for j in (i, i + 1):
                self.pull_in(j)
        self.draw()

    def pull_in(self, i):
        """Shrinks the bend coming into point i so its round dot stays inside the drawing."""
        if not 0 < i < len(self.pts) or len(self.pts[i]) < 4:
            return
        a, b = self.pts[i - 1], self.pts[i]
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        bx, by = min(1.0, max(0.0, mx + b[2])) - mx, min(1.0, max(0.0, my + b[3])) - my
        self.pts[i] = b[:2] + ([bx, by] if max(abs(bx), abs(by)) > 1e-9 else [])

    def drag_bar(self, e):
        """A note's end dragged: sets every note's length in whole % of a wave (1..100); notes made on release."""
        b = self.bar
        if abs(e.x - b["x"]) < 3:  # under 3 px is a click: the box goes back to what was typed
            if b["pct"] is not None:
                var, row, _ = self.length_box()
                var.set(b["was"][0])
                row.unit.current(b["was"][1])
                b["pct"] = None
                self.draw()
            return
        pct = min(100, max(1, round((b["from"] + (e.x - b["x"]) / self.area()[2]) * 100)))
        if pct == b["pct"]:
            return
        b["pct"] = pct
        var, row, _ = self.length_box()
        row.unit.current(LENGTH_UNITS.index("wave"))
        var.set(str(pct))
        self.draw()

    def on_release(self, e):
        if self.bar is not None:
            b, self.bar = self.bar, None
            if b["pct"] is not None:
                self.length_box()[2]()  # one undo step, as typed in the box
            self.draw()
            return
        d, self.drag = self.drag, None
        if d is None:
            return
        if self.pts != d["was"]:
            self.save(d["before"], d["was"])
        self.draw()

    def on_double(self, e):
        """Double-click straightens a bent piece, never deletes (a point: nothing; user 2026-11-23)."""
        if not self.placed and self.grabbed(e) is None:
            j = self.bent_at(e)
            if j is not None:
                self.straighten(j)

    def on_right(self, e):
        """Right-click menu: Delete point (not the ends) on a point, Straight on a bent piece."""
        if self.drag is not None or self.bar is not None:
            return
        i = self.grabbed(e)
        m = tk.Menu(self.canvas, tearoff=0)
        if i is not None:
            m.add_command(label=tr("graph_window.delete_point"), command=lambda: self.delete_point(i),
                          state="disabled" if i in (0, len(self.pts) - 1) else "normal")
        else:
            j = self.bent_at(e)
            if j is None:
                return
            m.add_command(label=tr("speed_graph.straight"), command=lambda: self.straighten(j))
        popup_menu(m, self.canvas, e)

    def bent_at(self, e):
        """The bent piece under the mouse (by its round dot, or the piece itself: the dot may sit on a point), or
        None."""
        j = self.bend_at(e)
        if j is None:
            got = self.on_line(e)
            j = got and got[0]
        return j if j and len(self.pts[j]) >= 4 else None

    def straighten(self, j):
        """Makes the piece ending at point j straight (one undo step)."""
        if not 0 < j < len(self.pts) or len(self.pts[j]) < 4:
            return
        was, before = [list(p) for p in self.pts], self.hz.fx.state()
        self.pts[j] = self.pts[j][:2]
        self.save(before, was)
        self.draw()

    def delete_point(self, i):
        """Removes point i; the ends stay; one undo step."""
        if not 0 < i < len(self.pts) - 1:
            return self.bell()
        was, before = [list(p) for p in self.pts], self.hz.fx.state()
        del self.pts[i]
        self.pts[i] = self.pts[i][:2]  # the next point's piece is now straight from further back
        self.save(before, was)
        self.draw()

    def cancel_drag(self):
        """Ctrl+Z / Esc while holding: back to the press, no undo step."""
        if self.bar is not None:
            var, row, _ = self.length_box()
            var.set(self.bar["was"][0])
            row.unit.current(self.bar["was"][1])
            self.bar = None
            self.draw()
        if self.drag is not None:
            self.pts = self.drag["was"]
            self.drag = None
            self.draw()

    def held(self):
        """The cancel for a held point or note end (HzMouse.held_fx), or None."""
        return self.cancel_drag if self.drag is not None or self.bar is not None else None

    def reset(self):
        """Back to straight up at the wave's start; the layer's Note length back to the main one (one layer: 100 %; user
        2026-10-14). One undo step."""
        if self.drag is not None or self.bar is not None:
            return
        if not self.hz.reset_shape():
            self.use(START_TRACE)
        self.refresh()

    def use(self, pts):
        """Replaces the line with these points (one undo step; none if same)."""
        if self.drag is not None:
            return
        was, before = [list(p) for p in self.pts], self.hz.fx.state()
        self.pts = [list(p) for p in pts]
        self.save(before, was)
        self.draw()

    # ------------------------------------------------------------ the shapes box (user 2026-10-14)

    def fill_shapes(self):
        """Refills the shapes box: ready-made shapes, a divider, then saved lines newest first."""
        self.saved = list(reversed(load_shapes()))
        set_names(self.shapes_box, [tr("hz.trace_" + k) for k in SHAPES], [s["name"] for s in self.saved])
        self.pick = None if self.pick and self.pick[0] == "saved" else self.pick  # saved pick: its place may have moved
        self.show_pick()

    def on_pick(self):
        k, n = self.shapes_box.current(), len(SHAPES)
        if k < 0:
            return
        if k < n:
            key = list(SHAPES)[k]
            self.pick, pts = ("ready", key), SHAPES[key]
        elif self.saved and k > n:
            self.pick, pts = ("saved", k - n - 1), self.saved[k - n - 1]["points"]
        else:
            return
        self.use(pts)
        self.show_pick()

    def show_pick(self):
        """Shows the shape the line is (empty for a line of its own); Delete only on a saved shape."""
        def points(pick):
            return SHAPES[pick[1]] if pick[0] == "ready" else self.saved[pick[1]]["points"]
        now = [list(p) for p in self.pts]
        if self.pick is None or points(self.pick) != now:
            self.pick = next((("ready", k) for k in SHAPES if SHAPES[k] == now), None) or next(
                (("saved", j) for j, s in enumerate(self.saved) if s["points"] == now), None)
        box = self.shapes_box
        if self.pick is None:
            box.set("")
        elif self.pick[0] == "ready":
            box.current(list(SHAPES).index(self.pick[1]))
        else:
            box.current(len(SHAPES) + 1 + self.pick[1])
        box.name_before = box.get()
        self.delete_btn.state(["!disabled"] if self.pick and self.pick[0] == "saved" else ["disabled"])

    def save_shape(self):
        """Saves the line under a name (ready-made names asked again; taken names get " (2)", " (3)"...)."""
        from window.settings_window import ask_name
        if self.drag is not None or self.bar is not None:
            return
        name = ask_name(self, tr("hz.trace_save_title"), tr("hz.trace_save_ask"),
                        check=lambda n: tr("hz.trace_built_in", name=n) if built_in_name(n) else None)
        if name is None:
            return
        from window import preset_files
        try:
            name = add_named(preset_files.HZ_LINES, name, [list(p) for p in self.pts])
        except OSError as e:
            return messagebox.showerror(tr("hz.trace_title"), tr("hz.trace_not_saved", e=e), parent=self)
        self.fill_shapes()
        self.pick = ("saved", 0)  # newest, on top
        self.show_pick()
        self.says.config(text=tr("hz.trace_saved", name=name), foreground=look.INFO)

    def delete_shape(self):
        """Sends the picked saved line's file to the Recycle Bin (asked first; only its own file, even if names match);
        the line drawn stays."""
        from window import preset_files
        if not self.pick or self.pick[0] != "saved" or self.drag is not None or self.bar is not None:
            return
        s = self.saved[self.pick[1]]
        if not messagebox.askyesno(tr("hz.trace_delete_title"), tr("hz.trace_delete_ask", name=s["name"]),
                                   parent=self):
            return
        preset_files.bin_file(s["path"], s["name"], self, tr("hz.trace_delete_title"))
        self.pick = None
        self.fill_shapes()

    def save(self, before, was):
        """Puts the line into the Hz bass (one undo step there; else this window's own local_step)."""
        hz, app = self.hz, self.app
        if hz.length_target() is not None:  # a Hz bass holds it: its main line or the layer's own (user 2026-10-14)
            self.local, self.local_redo = [], []
            return hz.put_trace([list(p) for p in self.pts])
        hz.extra = clean_extra(dict(hz.extra, trace=own_trace(self.pts)))
        if hz.fx.now() == before:
            return
        top = app.undo_stack[-1] if app.undo_stack else None
        hz.fx.tidy()
        hz.commit(tr("hz.step_wave"), copy.deepcopy(hz.tones), before)
        if (app.undo_stack[-1] if app.undo_stack else None) is not top:
            self.local, self.local_redo = [], []  # a real step: the Hz bass holds the shape now
        else:
            if self.local_for != self.waiting_for():
                self.local = []
            self.local.append(was)
            self.local_redo, self.local_for = [], self.waiting_for()

    def waiting_for(self):
        """Id of the shape shown (for changes with no undo step), or None."""
        sh = self.hz.target()
        return id(sh) if sh is not None else None

    def local_step(self, redo=False):
        """Ctrl+Z / Ctrl+Y here: undo / redo a change no Hz bass held; False if none (main undo goes on)."""
        self.check_local()
        src, dst = (self.local_redo, self.local) if redo else (self.local, self.local_redo)
        if not src or self.drag is not None:
            return False
        dst.append([list(p) for p in self.pts])
        self.pts = src.pop()
        self.hz.extra = clean_extra(dict(self.hz.extra, trace=own_trace(self.pts)))
        self.hz.fx.tidy()
        self.draw()
        return True

    def close(self):
        self.cancel_drag()
        self.withdraw()
