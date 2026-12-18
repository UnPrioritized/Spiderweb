"""
The velocity pane under the piano roll: one bar per note at its start, a cap as long as its gate.
Drag a line (or draw with the pencil) to set velocities. With a shape selected only its notes change,
the others are faded; with nothing selected every note under the drag changes. The Formula tool is a line with a
pattern (pattern.py: Wave, Zigzag, ...) swinging up and down around it (velocity_formula.py: its settings).
"""

import tkinter as tk
from types import SimpleNamespace

import numpy as np

from files import speed
from files.lang import tr
from notes.envelope import env_at, env_values, paint_env, tidy_env, velocity_env
from notes.custom import pack_notes, unpack_notes
from notes.fx import pages, with_velocity
from notes.gateflip import is_pasted_flipped, mirrored_runs
from notes.pattern import SOFT_DEFAULT, flattened, loop_points
from notes.pen import band_reach
from notes.ripples import free_span, grows_free
from notes.sliced import note_drawn, source
from notes.tumour import LINE_KINDS
from roll.roll_shared import (ALT, CTRL, DRAFT_COLOR, PENCIL_CURSOR, SELECT_CURSOR, SHIFT, SELECTED_COLOR, SLOT_COLORS,
                              bind_double_right, box_kind, cached_path, draw_boxes, fade, grab_while_panning, note_colours, ruler_boxes,
                              recheck_pointer, set_cursor, slot_colours)
from window import look, sizing
from window.notes_wait import stale_ok
from window.widgets import long_line
from window.canvas_keep import KeepsItems

LEVELS = (127, 96, 64, 32, 0)
CURVE_STEPS = 48
FORMULA_POINTS = 4000  # the most points a Formula line has, up to FORMULA_POINTS / FEWEST_PER_LOOP loops
FEWEST_PER_LOOP = 4  # (user: a little rougher is fine; 8 made 60,000 points at 10,000 loops, 2.5 MB per undo step)


# Bar colours, lowest first (higher ones are drawn on top): faded slots, normal slots, selected shape, shape being drawn
LAYERS = ([(fade(f), fade(b, 0.55)) for f, b in SLOT_COLORS] + list(SLOT_COLORS) + [SELECTED_COLOR, DRAFT_COLOR])
NORMAL, SELECTED, DRAFT = len(SLOT_COLORS), 2 * len(SLOT_COLORS), 2 * len(SLOT_COLORS) + 1


def bars_into(top, x0, x1, y, layer, iw, n):
    """VelocityPane.bar_arrays' bars (image columns x0 / x1, top y, layer; n layers): each column + layer's highest
    into top (iw * n, kept lowest y) -> their gate caps (y, x0, x1 cut to the picture, layer) of those 2+ px long.
    fastloops.vel_bars = this for the notes shown, from their ticks."""
    bar = x0 >= 0
    np.minimum.at(top, x0[bar] * n + layer[bar], y[bar])
    long = x1 - x0 >= 2
    return y[long], np.maximum(x0[long], 0), np.minimum(x1[long], iw - 1), layer[long]


def time_span(sh, ppq):
    """(first, last) beat a shape's velocity line runs over: its drawing's, or its Ripples rings' when they grow
    past it (engine makes the notes' velocities over the same span)."""
    got = free_span(sh, ppq) if grows_free(sh) else band_reach(sh, ppq)  # (or a wide pen's band past its ends)
    if got:
        return got[0] / ppq, got[1] / ppq
    bs = [b for b, _ in cached_path(sh)]
    if max(bs) - min(bs) < 1e-6 and sh.get("cut") and sh["kind"] in LINE_KINDS:
        # (a piece whose own outline shrank to a point has no time of its own: its line runs over its whole's, where
        # the engine reads it, or a line drawn on it had no room and flattened its other notes)
        got = source(sh)
        if got:
            bs = [b for b, _ in cached_path(got[0])]
    return min(bs), max(bs)


def with_lead(sh, base, pts):
    """base (a velocity line) with pts (in its u, sorted) drawn over it, tidied. A sliced piece keeps the line from
    before its start (u < 0, joined.piece_velocity: a note cut in two reads its velocity where it started) while the
    drawing leaves its start alone; drawn over its start, the drawing goes for those notes too."""
    full = paint_env(base, pts)
    if not sh.get("cut") or not any(p[0] < 0 or p[0] > 1 for p in base):
        return tidy_env(full)
    out = _with_lead_front(base, pts, full) if any(p[0] < 0 for p in base) else tidy_env(full)
    # (the line past the piece's end too, joined.piece_velocity: a note of the piece starting there reads it. tidy_env
    # cut it off after the drawing, so every note past the end took the drawing's last value; a line drawn over part
    # of a piece changes only the notes under it, case 711188125)
    last = max(1.0, pts[-1][0], out[-1][0] if out else 1.0)
    return out + [list(p) for p in full if p[0] > last]


def _with_lead_front(base, pts, env):
    """with_lead's line for a piece with a lead before its start (env = base painted over by pts)."""
    ua = pts[0][0]
    # (a drawing wholly in the lead (before the piece's start: it only reaches notes a cut shortened) keeps the lead
    # around it too: tidy_env cut the drawing away and flattened the line before it, sweep 572319412)
    if ua > 0 or pts[-1][0] < 0:
        return [p for p in env if p[0] < 0] + tidy_env([p for p in env if p[0] >= 0])
    env = [p for p in env if p[0] >= ua]
    if len(env) > 1 and env[0][0] == env[1][0]:  # (paint_env's value just before the drawing: not wanted)
        env.pop(0)
    return tidy_env(env)


def own_places(sh, rows, ppq, way=None, shown=None):
    """Where each stored note of a shape keeping its own velocities (rows: unpack_notes) shows: (start, end) ticks as
    floats, flipped runs too; own_repainted's (a line changes the notes starting under it) and leftover_bars'. way:
    the shape's own overlaps fixed so (engine.heard_way): each note where the piece holding its own start shows.
    shown: the shape's notes as made (App.notes_of): Gate subtract's start side moves starts later, each note then
    goes where it shows (user 2026-11-12: a line drawn over a note's shown start reaches it)."""
    start, end = _own_places(sh, rows, ppq, way)
    if shown is not None and len(rows) and starts_moved(sh):
        start, end = shown_starts(sh, rows, ppq, start, end, shown)
    return start, end


def bent_notes(sh):
    """Is sh a notes shape (pasted / merged) a Shape step bends (a Stir tab, the Warp or the Liquify set to Shape)?
    Its notes then show elsewhere than they're stored."""
    from notes.shape_bend import can_bend, has_shape
    return "notes" in sh and can_bend(sh) and has_shape(sh.get("recolour"))


def flip_runs(sh):
    """Is sh's Gate aware flip mirroring its pasted notes' runs now (not switched off in Properties, not skipped while
    an earlier step is edited)? Switched off it showed them unmirrored and a line missed them (sweep 75423057)."""
    if not is_pasted_flipped(sh):
        return False
    from notes.steps import hidden_after, is_off
    if is_off(sh, ("gate_flip", 0)):
        return False
    u = sh.get("_upto")
    return u is None or ("gate_flip", 0) not in hidden_after(sh, tuple(u))


def starts_moved(sh):
    """True when a step moves the shape's notes' starts after they're laid (Gate subtract's start side, on)."""
    from notes.steps import is_off
    from notes.subtract import is_subtracted, side_used
    return is_subtracted(sh) and side_used(sh["subtract"].get("start")) and not is_off(sh, ("subtract", 0))


def shown_starts(sh, rows, ppq, start, end, shown):
    """own_places' (start, end) moved to the notes as made: on each key the n-th note laid = the n-th note shown
    (Gate subtract keeps their order); a key where the counts differ (merged...) stays as laid."""
    from notes.custom import block_notes
    try:
        made = block_notes(sh, ppq)
    except Exception as e:  # noqa: BLE001 (anything odd: as laid; logged)
        from files import errors
        errors.write_log(type(e), e, e.__traceback__, "(velocity: the notes' shown places)")
        return start, end
    shown = np.asarray(shown)
    if len(made) != len(rows) or not len(shown):
        return start, end
    start, end = start.copy(), end.copy()
    keys = made[:, 2].astype(np.int64)
    sk = shown[:, 2].astype(np.int64)
    o = np.lexsort((np.arange(len(rows)), start, keys))
    so = np.lexsort((shown[:, 1], shown[:, 0], sk))
    ku, kn = np.unique(keys[o], return_counts=True)
    su, sn = np.unique(sk[so], return_counts=True)
    count = dict(zip(su.tolist(), sn.tolist()))
    at = dict(zip(su.tolist(), np.r_[0, np.cumsum(sn)[:-1]].tolist()))
    pos = 0
    for k, n in zip(ku.tolist(), kn.tolist()):
        mine = o[pos:pos + n]
        if count.get(k) == n:
            theirs = so[at[k]:at[k] + n]
            start[mine] = shown[theirs, 0]
            end[mine] = shown[theirs, 1]
        elif k in count:  # (stacked exact copies show as one note: matched by place, sweep 392761329)
            places = np.stack([start[mine], end[mine]], axis=1)
            uniq, which = np.unique(places, axis=0, return_inverse=True)
            theirs = so[at[k]:at[k] + count[k]]
            if len(uniq) == count[k]:
                start[mine] = shown[theirs[which.ravel()], 0]
                end[mine] = shown[theirs[which.ravel()], 1]
            else:  # (copies merged in part: each laid note -> the first shown one starting at or after it (the
                # start side only moves starts later); sweep 305535209)
                ss = shown[theirs, 0]
                j = np.minimum(np.searchsorted(ss, start[mine], "left"), len(ss) - 1)
                start[mine] = shown[theirs[j], 0]
                end[mine] = shown[theirs[j], 1]
        pos += n
    return start, end


def _own_places(sh, rows, ppq, way=None):
    (b0, p0), (b1, _), (b2, _) = sh["pts"]
    t_all, k_all = float(rows[:, 1].max()), float(rows[:, 2].max() + 1)
    v = (rows[:, 2] + 0.5) / k_all
    a, b = ((b0 + (rows[:, c] / t_all) * (b1 - b0) + v * (b2 - b0)) * ppq for c in (0, 1))
    # (halves up like the notes are made, never NumPy's halves-to-even: a stretched paste's note on x.5 was read a
    # tick off)
    start, end = np.floor(np.minimum(a, b) + 0.5), np.floor(np.maximum(a, b) + 0.5)
    if way and len(rows) > 1:
        return heard_places(sh, rows, start, end, way, ppq)
    if flip_runs(sh):  # (each run on a key mirrored inside itself: a note shows where its partner was)
        base = np.column_stack([start, np.maximum(end, start + 1), rows[:, 2], rows[:, 3],
                                np.arange(len(rows))]).astype(np.int64)
        lens = _lengths_before_flip(sh, base, ppq)
        got = mirrored_runs(lens, None, True)[0]
        start, end = got[:, 0].astype(float), got[:, 1].astype(float)
    return start, end


def _lengths_before_flip(sh, notes, ppq):
    """notes (start, end, key, velocity, ...) with the Gate extend / subtract its step order runs BEFORE the Gate
    aware flip (Properties) done to them: the flip mirrors the runs of the notes as they are then (sweep 292796160: a
    line read places from runs before Gate extend and set the wrong notes). Rows keep their order."""
    from notes.steps import GATE_FLIP, off_tags, order_of
    if sh.get("order") is None:
        return notes
    tags, off = order_of(sh), off_tags(sh)
    if (GATE_FLIP, 0) not in tags:
        return notes
    for t in tags[:tags.index((GATE_FLIP, 0))]:
        if t in off or not isinstance(sh.get(t[0]), dict):
            continue
        if t[0] == "extend":
            from notes.extend import extended, is_extended
            if is_extended(sh):
                notes = extended(notes, sh["extend"], ppq)
        elif t[0] == "subtract":
            from notes.subtract import is_subtracted, subtracted
            if is_subtracted(sh):
                notes = subtracted(notes, sh["subtract"], ppq)
    return notes


def heard_places(sh, rows, start, end, way, ppq):
    """own_places for a shape whose own overlaps are fixed as shown (engine.heard_notes, the same steps: fixed as
    unflipped when flipped sideways, then gate flipped runs mirrored): each stored note's (start, end) = the piece
    holding its own start (overlap hunt 2026-11-08: a flipped stretched note showed before its own start, and a line
    over it missed it). A note merged into another starting with it: that one's place."""
    from notes.custom import block_notes
    from notes.engine import resolve_overlaps, split_overlaps
    n = len(rows)
    s, e = start.astype(np.int64), np.maximum(end.astype(np.int64), start.astype(np.int64) + 1)
    try:  # (the very ticks the notes are made on: a tick off here changed a gate flip's runs, sweep 47903102)
        made = block_notes(sh, ppq)
    except Exception as e:  # noqa: BLE001 (anything odd: the worked-out places; logged)
        from files import errors
        errors.write_log(type(e), e, e.__traceback__, "(velocity: the notes' own places)")
        made = None
    if made is not None and len(made) == n:
        s, e = made[:, 0].astype(np.int64), np.maximum(made[:, 1].astype(np.int64), made[:, 0].astype(np.int64) + 1)
    pts = sh["pts"]
    back = pts[1][0] < pts[0][0]
    hi = int(e.max())
    low = int(s.min())
    fs, fe = (hi - e, hi - s) if back else (s - low, e - low)
    track = rows[:, 4] if rows.shape[1] > 4 else np.zeros(n, np.int64)
    who = np.unique(track, return_inverse=True)[1].ravel()
    fix = np.column_stack([fs, fe, rows[:, 2], np.zeros(n, np.int64), who, np.arange(n)]).astype(np.int64)
    got = split_overlaps(fix) if way == "split" else resolve_overlaps(fix)
    # (each note's own piece: the first one (its start), unflipped)
    o = np.lexsort((got[:, 0], got[:, 5]))
    got = got[o]
    first = np.r_[True, got[1:, 5] != got[:-1, 5]]
    mine = got[first]
    ps, pe = fs.copy(), fe.copy()
    ps[mine[:, 5]], pe[mine[:, 5]] = mine[:, 0], mine[:, 1]
    has = np.zeros(n, bool)  # (the notes with no piece of their own, in order: setdiff1d sorted all n, ~0.7 s at 2 M)
    has[mine[:, 5]] = True
    lost = np.flatnonzero(~has)
    partner = None
    if len(lost):  # (merged into a note starting with it on its key + track: that one's place, set at the end)
        code = (mine[:, 0] * 256 + mine[:, 2]) * (int(who.max()) + 1) + mine[:, 4]
        order = np.argsort(code)
        q = (fs[lost] * 256 + rows[lost, 2]) * (int(who.max()) + 1) + who[lost]
        i = np.minimum(np.searchsorted(code[order], q), len(order) - 1)
        hit = code[order][i] == q
        partner = (lost[hit], mine[order[i[hit]], 5])
    if back:
        ps, pe = hi - pe, hi - ps
    else:
        ps, pe = ps + low, pe + low
    if flip_runs(sh):  # (Gate aware flip: the fixed notes' runs mirrored, each piece where its partner was)
        every = got.copy()
        every[:, :2] = (hi - every[:, [1, 0]]) if back else every[:, :2] + low
        idx = np.full(len(every), -1, np.int64)
        idx[np.flatnonzero(first)] = got[first, 5]
        base = np.column_stack([every[:, :3], rows[every[:, 5], 3], np.arange(len(every))]).astype(np.int64)
        # (Gate extend / subtract ordered before the flip: done first, as made; sweep 206592156)
        flip = mirrored_runs(_lengths_before_flip(sh, base, ppq), None, True)[0]
        mark = idx >= 0
        ps[idx[mark]], pe[idx[mark]] = flip[mark, 0], flip[mark, 1]
    if partner is not None:
        ps[partner[0]], pe[partner[0]] = ps[partner[1]], pe[partner[1]]
    return ps.astype(float), pe.astype(float)


def own_repainted(sh, text, drawn, ppq, way=None, shown=None):
    """Packed notes text (custom.pack_notes) of a shape keeping its notes' own velocities (pasted / Extract: sh
    ["own_vel"]) after velocities drawn ([[beat, v]]): only the notes starting under the drawn stretch change, the
    others keep theirs. text = the notes to start from. Returns text itself when no note changed. shown: own_places'."""
    rows = unpack_notes(text)
    if not len(rows) or not drawn:
        return text
    start, end = own_places(sh, rows, ppq, way, shown)
    # (a note across beat 0 reads the line at beat 0, where it shows; wholly before it: its own, user 2026-11-08)
    start = np.where((start < 0) & (end > 0), 0.0, start)
    beat = start / ppq
    lo, hi = drawn[0][0], drawn[-1][0]
    hit = (beat >= lo - 1e-9) & (beat <= hi + 1e-9)
    if not hit.any():
        return text
    vels = np.clip(np.rint(np.interp(beat[hit], [p[0] for p in drawn], [p[1] for p in drawn])), 1, 127)
    if np.array_equal(vels.astype(np.int64), rows[hit, 3]):
        return text
    new = rows.copy()
    new[hit, 3] = vels
    return pack_notes(new)


def segment(a, b, pad):
    """A straight drag from a to b (beat, velocity) as envelope points, reaching pad beats past both ends."""
    if a[0] > b[0]:
        a, b = b, a
    if a[0] == b[0]:
        return [[a[0] - pad, b[1]], [a[0] + pad, b[1]]]
    return [[a[0] - pad, a[1]], [a[0], a[1]], [b[0], b[1]], [b[0] + pad, b[1]]]


def curve_env(a, b, c, pad, lo=1.0, hi=127.0):
    """A curve from a to b bent towards c (beat, velocity) as envelope points, reaching pad beats past both ends;
    values kept in lo..hi."""
    if a[0] > b[0]:
        a, b = b, a
    if a[0] == b[0]:
        return segment(a, b, pad)
    cx = min(max(c[0], a[0]), b[0])
    pts = []
    for i in range(CURVE_STEPS + 1):
        t = i / CURVE_STEPS
        s = 1 - t
        pts.append([s * s * a[0] + 2 * s * t * cx + t * t * b[0],
                    max(lo, min(hi, s * s * a[1] + 2 * s * t * c[1] + t * t * b[1]))])
    return [[a[0] - pad, a[1]]] + pts + [[b[0] + pad, b[1]]]


def formula_env(a, b, pat, pad, ppq=None):
    """The straight line from a to b (beat, velocity) with the pattern pat on it (its sizes in velocity steps, its
    loops between a and b), as envelope points reaching pad beats past both ends. Just the line if pat can't be
    worked out. Many loops: at least FEWEST_PER_LOOP points each, and (ppq given) no more points than the line has
    ticks (notes only start on whole ticks: more can't change one)."""
    if a[0] > b[0]:
        a, b = b, a
    if a[0] == b[0]:
        return segment(a, b, pad)
    try:
        u, v = loop_points(pat)
    except ValueError:
        return segment(a, b, pad)
    loops = pat["loops"]
    count = max(1, int(np.ceil(loops - 1e-9)))
    per = max(FEWEST_PER_LOOP, min(len(u) - 1, FORMULA_POINTS // count))
    if ppq:  # (a loop only a few ticks long: rougher)
        per = max(2, min(per, int((b[0] - a[0]) * ppq // count)))
    t = np.linspace(0.0, 1.0, per + 1)
    uu, vv = np.interp(t, np.linspace(0.0, 1.0, len(u)), u), np.interp(t, np.linspace(0.0, 1.0, len(v)), v)
    along = np.concatenate([np.tile(uu[:-1], count) + np.repeat(np.arange(count), per), [count - 1 + uu[-1]]])
    side = np.concatenate([np.tile(vv[:-1], count), [vv[-1]]])
    if pat.get("flatten"):  # (a saved pattern's Flatten: the same pressed bumps as on a curve)
        side = flattened(side, float(np.max(np.abs(v))) if len(v) else 0.0, pat["flatten"],
                         pat.get("soft", SOFT_DEFAULT))
    along = np.maximum.accumulate(np.clip(along / loops, 0.0, None))  # (a loop drawn going back: straight up)
    keep = along <= 1.0
    if not keep.all():  # a part of a loop at the end: up to b exactly
        i = int(np.argmax(~keep))
        f = (1.0 - along[i - 1]) / max(1e-12, along[i] - along[i - 1])
        end = side[i - 1] + (side[i] - side[i - 1]) * f
        along, side = np.append(along[:i], 1.0), np.append(side[:i], end)
    beats = a[0] + (b[0] - a[0]) * along
    vel = np.clip(a[1] + (b[1] - a[1]) * along + side, 1.0, 127.0)
    pts = np.column_stack([beats, vel]).tolist()
    return [[a[0] - pad, pts[0][1]]] + pts + [[b[0] + pad, pts[-1][1]]]


def limit_bend(a, b, c, lo=1, top=127):
    """c with its velocity pulled in just enough that the curve a -> b stays inside lo..top (same shape, no flat
    top)."""
    hi = top + ((top - a[1]) * (top - b[1])) ** 0.5
    low = lo - ((a[1] - lo) * (b[1] - lo)) ** 0.5
    return [c[0], min(max(c[1], low), hi)]


def curve_mid(a, b, c):
    """The point halfway along the curve (where its handle is drawn)."""
    return [(a[0] + 2 * c[0] + b[0]) / 4, (a[1] + 2 * c[1] + b[1]) / 4]


class VelocityPane(KeepsItems, tk.Canvas):
    def __init__(self, parent, app, scale):
        super().__init__(parent, bg=look.ROLL_BG, highlightthickness=0)
        set_cursor(self, PENCIL_CURSOR)
        self.band_drag = False  # the Select tool's press went to the piano roll's ruler band (pane_press)
        self.app = app
        self.scale = scale
        self.top = int(7 * scale)  # gap above velocity 127
        self.img = None
        self._pic = None  # what that picture shows (see redraw)
        self.edit = None  # the drag in progress
        self.curve = None  # the last curve drawn, while its handle can still bend it
        self.mouse = None  # (x, y, key state) of the drag's last mouse move: follow_mouse
        app.vel_tool.trace_add("write", lambda *_: self.request_redraw())
        self.last_tool = "line"  # the drawing tool a double right-click goes back to
        app.vel_tool.trace_add("write", lambda *_: self.remember_tool())
        self._pan = None
        self._redraw_pending = False

        # (the window's edge dragged: window/sizing.py)
        self.bind("<Configure>", lambda e: sizing.live(self.app, self.redraw) or self.request_redraw())
        self.bind("<Map>", lambda e: self.request_redraw())  # shown again: it skipped redraws while hidden
        self.bind("<ButtonPress-1>", self.on_press)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", self.on_release)
        self.bind("<Motion>", self.on_motion)
        bind_double_right(self, self.on_right, self.on_double_right)
        self.bind("<ButtonPress-2>", self.start_pan)
        self.bind("<B2-Motion>", self.pan_to)
        grab_while_panning(self)
        self.bind("<MouseWheel>", self.on_wheel)

    # ------------------------------------------------------------ coordinates

    def bottom(self):
        """Where velocity 0 sits: a gap above the pane's edge, so dragging to the bottom is easy (like 127 at the top)."""
        return self.winfo_height() - 1 - self.top

    def v2y(self, v):
        bot = self.bottom()
        return round(bot - v / 127 * (bot - self.top))

    def y2v(self, y):
        bot = self.bottom()
        return max(1.0, min(127.0, (bot - y) / max(1, bot - self.top) * 127))

    def event_pt(self, e):
        return [self.app.roll.x2t(e.x), self.y2v(e.y)]

    def trail_pt(self, e):
        """The mouse position for the red drag line (beat, y), kept inside the velocity range."""
        return (self.app.roll.x2t(e.x), min(max(e.y, self.v2y(127)), self.v2y(1)))

    # ------------------------------------------------------------ editing

    def mark(self, seg, only=None):
        """Show the velocities seg gives the editable rendered notes starting inside it (later marks win) and note
        their shapes."""
        ed, ppq = self.edit, self.app.ppq
        lo, hi = seg[0][0] * ppq, seg[-1][0] * ppq
        first, end = self.app.roll.visible_range(lo, hi)
        notes = self.app.roll.sorted_notes()[first:end]
        owners = only if only is not None else self.app.sels or None
        ok = (notes[:, 0] >= lo) & (notes[:, 0] <= hi) & (notes[:, 5] < len(self.app.shapes))  # (no faint tracks)
        if owners is not None:
            ok &= np.isin(notes[:, 5], list(owners))
        rows = np.nonzero(ok)[0]
        # (notes kept past the keys / before beat 0, "Keep notes made there": their shapes take the line too, user
        # 2026-11-08; they show on the piano roll only, so no bars here)
        off = self.app.off_drawn
        if len(off):
            hit = (off[:, 0] >= lo) & (off[:, 0] <= hi)
            if owners is not None:
                hit &= np.isin(off[:, 5], list(owners))
            for i in np.unique(off[hit, 5]).tolist():
                ed["owners"].setdefault(int(i), True)
        if not len(rows):
            return
        if ed["preview"] is None:  # velocity per row of roll.sorted_notes(), -1 = not drawn over
            ed["preview"] = np.full(len(self.app.roll.sorted_notes()), -1, np.int64)
        ed["preview"][rows + first] = np.clip(np.round(env_values(seg, notes[rows, 0] / ppq)), 1, 127)
        shapes = notes[rows, 5]
        _, at = np.unique(shapes, return_index=True)
        for i in shapes[np.sort(at)].tolist():
            ed["owners"].setdefault(i, True)

    def pad(self):
        return 0.5 / self.app.roll.sx  # half a pixel either side of a drag

    def on_press(self, e):
        roll = self.app.roll
        if roll.sx is None or e.x < roll.kb_w:
            return
        self.app.vel_formula_bar.take_typing()  # (a Formula number typed without Enter: for the line drawn last)
        roll.cancel_draft()
        roll.focus_set()  # so Space / Ctrl+C etc. keep working
        self.app.key_pane = None  # (Delete is the piano roll's again)
        if self.app.vel_tool.get() == "select":  # (user: the box over every key, moved in time like the ruler's)
            self.curve, self.band_drag = None, True
            roll.pane_press(e.x, e.state)
            self.request_redraw()
            return
        self.mouse = (e.x, e.y, e.state)
        pt = self.event_pt(e)
        cv = self.live_curve()
        which = self.near_handle(cv, e) if cv else None
        if which:
            self.edit = {"handle": cv, "which": which, "drawn": None, "preview": None, "owners": {}, "trail": []}
            return
        self.curve = None
        tool = self.app.vel_tool.get()
        if tool != "pencil":
            pt = [self.snap_time(pt[0], e), pt[1]]
        self.edit = {"start": pt, "last": pt, "drawn": None, "preview": None, "owners": {}, "trail": [self.trail_pt(e)],
                     "kind": tool}
        if tool == "pencil":
            self.extend(pt)
        else:
            self.draw_curve(pt, pt, pt)

    def on_drag(self, e):
        if e.state & 0x200 and self._pan:  # (the middle button too: Tk sends both-button moves here) pans
            self.mouse = (e.x, e.y, e.state & ~0x200)
            return self.pan_to(e)
        if self.band_drag:
            self.app.roll.on_drag(SimpleNamespace(x=e.x, y=0, state=e.state))
            self.request_redraw()
            return
        self.on_motion(e)
        ed = self.edit
        if not ed:
            return
        self.mouse = (e.x, e.y, e.state)
        pt = self.event_pt(e)
        if "handle" in ed:
            cv = ed["handle"]
            a, b, c = cv["a"], cv["b"], cv["c"]
            if ed["which"] == "mid":
                lo, hi = min(a[0], b[0]), max(a[0], b[0])
                mx = min(max(pt[0], (3 * lo + hi) / 4), (lo + 3 * hi) / 4)  # keeps the bend between the two ends
                c = [2 * mx - (a[0] + b[0]) / 2, 2 * pt[1] - (a[1] + b[1]) / 2]
            else:  # an end moved: the bend keeps its place (a line stays straight)
                other = b if ed["which"] == "a" else a
                pt = [self.snap_time(pt[0], e, notes=True), other[1] if e.state & CTRL else pt[1]]
                if abs(pt[0] - other[0]) < 1e-9:
                    return
                a, b = (pt, b) if ed["which"] == "a" else (a, pt)
                if cv["kind"] != "curve":
                    c = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
            self.draw_curve(a, b, c)  # (an end moved over other shapes takes them too, user)
        elif ed["kind"] == "pencil":
            ed["trail"].append(self.trail_pt(e))
            self.extend(pt)
        else:
            a = ed["start"]
            pt = [self.snap_time(pt[0], e), pt[1]]
            if ed["kind"] == "curve":
                self.draw_curve(a, pt, [(a[0] + pt[0]) / 2, a[1]])  # starts flat, like an ease-in
            else:
                if e.state & CTRL:  # perfectly flat
                    pt = [pt[0], a[1]]
                self.draw_curve(a, pt, [(a[0] + pt[0]) / 2, (a[1] + pt[1]) / 2])  # a straight line (+ a pattern)

    def snap_time(self, b, e, notes=False):
        """b on a whole tick, no grid (user 2026-10-22: like many MIDI programs, never a fraction of a tick). notes
        (a line's end moved afterwards): onto the nearest note start within 10 px (only notes it can change), Shift
        = ticks only. Starts only: a note's velocity lives at its start."""
        ppq = self.app.ppq
        t = max(0.0, round(b * ppq) / ppq)
        if not notes or e.state & SHIFT:
            return t
        roll, r = self.app.roll, 10 * self.scale / self.app.roll.sx
        rows = roll.starting_in((b - r) * ppq, (b + r) * ppq)
        rows = rows[rows[:, 5] < len(self.app.shapes)]  # (the track list's faint tracks: not editable here)
        if self.app.sels:
            rows = rows[np.isin(rows[:, 5], list(self.app.sels))]
        if not len(rows):
            return t
        s = rows[:, 0]
        return float(s[np.abs(s - b * ppq).argmin()]) / ppq

    def extend(self, pt):
        """Add the stretch from the last mouse point to pt to the drag (later stretches win)."""
        ed = self.edit
        seg = segment(ed["last"], pt, self.pad())
        ed["drawn"] = seg if ed["drawn"] is None else paint_env(ed["drawn"], seg)
        self.mark(seg)
        ed["last"] = pt
        self.request_redraw()

    def kind(self):
        ed = self.edit
        return ed["handle"]["kind"] if "handle" in ed else ed["kind"]

    def shape_env(self, kind, a, b, c, pad):
        """The envelope of a line / curve / formula line from a to b."""
        if kind == "formula":
            return formula_env(a, b, self.app.vel_pattern, pad, self.app.ppq)
        return curve_env(a, b, c, pad)

    def draw_curve(self, a, b, c, only=None):
        """Make the drag the curve a -> b bent towards c (a line with a pattern for the Formula tool)."""
        ed = self.edit
        c = limit_bend(a, b, c)
        ed["curve"] = (a, b, c)
        ed["drawn"] = self.shape_env(self.kind(), a, b, c, self.pad())
        ed["preview"], ed["owners"] = None, {}
        self.mark(ed["drawn"], only)
        self.request_redraw()

    def on_release(self, e):
        if self.band_drag:
            self.band_drag = False
            # (a click, inside the band or not: the play line there, as the Tempo pane's; user 2026-10-22)
            roll, ev = self.app.roll, SimpleNamespace(x=e.x, y=0, state=e.state)
            if roll.drag and roll.drag[0] == "seek" and not self.app.player.running:  # (not dragged into a band: a
                self.app.set_playhead(roll.event_pt(ev)[0])  # click; playing: the play line stays, user 2026-10-23)
            roll.on_release(ev)
            self.request_redraw()
            return
        ed, self.edit = self.edit, None
        if not ed or not ed["drawn"]:
            self.request_redraw()
            return
        if "handle" in ed:
            cv = ed["handle"]
            if self.live_curve() is cv:
                cv["a"], cv["b"], cv["c"] = ed["curve"]
                # same undo step as the curve itself (shapes it no longer reaches get back what they had)
                self.commit(ed["drawn"], {**cv["done"], **ed["owners"]}, cv)
            return
        if not ed["owners"]:
            self.request_redraw()
            return
        self.app.push_undo(name=tr("velocity.draw_velocity"))
        done = self.commit(ed["drawn"], ed["owners"])
        if "curve" in ed and ed["curve"][0][0] != ed["curve"][1][0]:
            a, b, c = ed["curve"]
            # its handles can move its ends (and bend a curve) until something else changes
            self.curve = {"a": a, "b": b, "c": c, "done": done, "kind": ed["kind"]}
            self.request_redraw()

    def commit(self, drawn, owners, cv=None):
        """Write the drawn velocities into each owner shape. Returns {shape: (dict, envelope, before, span, its note
        tool pages before)}; bending a curve again (cv) starts over from the velocities it had before the curve. A
        shape with note tool pages also gets them as a step after its pages (they replace the pages' velocities
        there, fx.py)."""
        app = self.app
        bases = cv["done"] if cv else None
        dus = [p[0] for p in drawn]
        done = {}
        for i in owners:
            sh = app.shapes[i]
            had = bases.get(i) if bases else None  # (a shape the end was moved over: from what it has now)
            fx = had[4] if had else sh.get("fx")
            lo, hi = time_span(sh, app.ppq)
            merged = bool(sh.get("merge")) and "notes" in sh
            # (a piece whose WHOLE has the pages (user 2026-11-13): its notes are the whole's paged notes, shown where
            # the pages put them, so the same velocity step after them; read off its own line, a note a Strum moved
            # before the drawing read the line where the drawing starts, sweep 306594237)
            # (drawn pieces only: a line piece reads the whole's paged notes at their own starts already, and a step of
            # its own made it a piece with pages of its own (Gate subtract done on it alone again, case 73407007))
            whole_paged = sh["kind"] == "custom" and isinstance(sh.get("cut"), dict) and not pages(fx) and pages(
                ((sh["cut"].get("whole") or {}).get("fx")))
            # (notes holding a velocity step already, a merged shape's handed on by Properties' "Make the others like
            # this": that step wins over the notes, so the line goes on as a step too, else it did nothing; 2026-11-26)
            stepped = "notes" in sh and any(st.get("tool") == "vel" for st in fx or ())
            # (notes bent by a Shape step (Stir tab / Warp / Liquify set to Shape) show elsewhere than stored: the line
            # goes on as a step after the bend, on the notes where they show; sweep case 90118072)
            merged = merged or stepped or bent_notes(sh)
            if pages(fx) or merged or whole_paged:
                # note tool pages: only a velocity step after them, on the notes as they show (user 2026-11-02: a
                # Chop piece past the line kept its velocity; the notes under the pages are left as they are); a
                # merged shape too (its notes are made again from its parts when flipped / reshaped: a line written
                # into them was lost, overlap hunt 2026-11-08)
                pts = [[(b - lo) / (hi - lo), v] for b, v in drawn] if hi > lo else \
                    [[0.0, env_at(drawn, dus, lo)], [1.0, env_at(drawn, dus, lo)]]
                sh["fx"] = with_velocity(fx, pts, always=merged or whole_paged)
                done[i] = (sh, sh["fx"], None, (lo, hi), fx)
                continue
            if sh.get("own_vel") and "notes" in sh:
                # pasted / Extract notes: only the notes under the drawn stretch change, the rest keep their own
                base = had[2] if had else sh["notes"]
                shown = app.notes_of(sh) if starts_moved(sh) else None  # (Gate subtract's start side: where shown)
                sh["notes"] = own_repainted(sh, base, drawn, app.ppq, app.heard_way_of(sh), shown)
                done[i] = (sh, sh["notes"], base, (lo, hi), fx)
                continue
            base = had[2] if had else velocity_env(sh)
            if hi > lo:
                pts = [[(b - lo) / (hi - lo), v] for b, v in drawn]
                env = with_lead(sh, base, pts)
            else:
                env = [[0.0, float(max(1, min(127, round(env_at(drawn, dus, lo)))))]]  # every note is at the start
                pts = [[0.0, env[0][1]], [1.0, env[0][1]]]
            sh["vel_env"] = env
            if isinstance(sh.get("cut"), dict) and hi > lo:  # (a piece: where it was drawn, for its cut halves:
                if had and sh["cut"].get("drawn"):           # sliced.drawn_spots; bent again = the same line)
                    sh["cut"]["drawn"] = sh["cut"]["drawn"][:-1]
                note_drawn(sh, pts[0][0], pts[-1][0])
            us = [u for u, _ in env]
            sh["vel0"], sh["vel1"] = (max(1, min(127, round(env_at(env, us, u)))) for u in (0.0, 1.0))
            if fx:
                sh["fx"] = with_velocity(fx, pts)
            done[i] = (sh, env, base, (lo, hi), fx)
        if cv is not None:
            cv["done"] = done
            app.changed_in_step()  # (the line's own step: after a save, unsaved now)
        app.shapes_changed()
        app.sync_panel()
        return done

    def live_curve(self):
        """The last line / curve drawn, if its shapes haven't changed since (then its handles can still change it)."""
        cv = self.curve
        if cv is None or self.app.vel_tool.get() != cv["kind"]:
            return None
        shapes = self.app.shapes
        for i, (sh, env, base, span, fx0) in list(cv["done"].items()):
            if i >= len(shapes) or shapes[i] is not sh:
                break
            if all(sh.get(k) is not env for k in ("vel_env", "notes", "fx")):
                if sh.get("fx") is None or sh["fx"] != env:
                    break
                # (its steps rebuilt as an equal copy after the line, e.g. a shape with pages + Warp: still the line's
                # own, so its handles stay; case 206580853)
                cv["done"][i] = (sh, sh["fx"], base, span, fx0)
            if time_span(sh, self.app.ppq) != span:
                break
        else:
            return cv
        self.curve = None
        return None

    def formula_changed(self):
        """The Formula tool's settings changed: the last formula line drawn (while it can still be changed) takes
        them, in the same undo step."""
        cv = self.live_curve()
        if cv and cv["kind"] == "formula" and not self.edit:
            self.commit(formula_env(cv["a"], cv["b"], self.app.vel_pattern, self.pad(), self.app.ppq), cv["done"], cv)
            self.request_redraw()

    def confirm(self):
        """Done with the last line / curve: its handles go away. True if there was one."""
        if self.curve is None:
            return False
        self.app.vel_formula_bar.take_typing()  # (a number typed without Enter is still for this line)
        self.curve = None
        self.request_redraw()
        return True

    def drop(self):
        """The line being dragged is thrown away (Ctrl+Z / Esc while the mouse holds it): nothing changes. Moving a
        handle: the line stays as it was before the press."""
        if not self.edit:
            return
        self.edit = None
        set_cursor(self, PENCIL_CURSOR)
        self.request_redraw()

    def follow_mouse(self):
        """The view moved under the held mouse (wheel, middle-drag): the line's end goes to the mouse at once."""
        if self.edit and self.mouse and self.app.roll.sx is not None:
            x, y, state = self.mouse
            self.on_drag(SimpleNamespace(x=x, y=y, state=state))

    def near_handle(self, cv, e):
        """Which of the curve's handles the mouse is on: "mid" (the bend), "a" / "b" (its ends), or None."""
        roll = self.app.roll
        for which, (b, v) in (("mid", curve_mid(cv["a"], cv["b"], cv["c"])), ("a", cv["a"]), ("b", cv["b"])):
            if which == "mid" and cv["kind"] != "curve":
                continue  # a line stays straight
            if abs(roll.t2x(b) - e.x) <= 7 * self.scale and abs(self.v2y(v) - e.y) <= 7 * self.scale:
                return which
        return None

    def on_motion(self, e):
        roll = self.app.roll
        text = None
        if roll.sx is not None and e.x >= roll.kb_w:
            text = roll.time_text(e.x) + tr("velocity.velocity", y2v=round(self.y2v(e.y)))
        self.app.show_position(text)
        if self.band_drag:
            return
        if self.app.vel_tool.get() == "select":
            want = "sb_h_double_arrow" if roll.sx is not None and roll.ruler_band(
                SimpleNamespace(x=e.x, y=0), roll.kept_box(), vel=True) else SELECT_CURSOR  # (on the box: moves
            # in time)
        else:
            cv = None if self.edit else self.live_curve()
            want = "fleur" if cv and self.near_handle(cv, e) else PENCIL_CURSOR
        if not (self.edit and "handle" in self.edit):
            set_cursor(self, want)

    def on_right(self, e):
        self.edit = None
        self.curve = None
        self.app.select(None)

    def remember_tool(self):
        tool = self.app.vel_tool.get()
        if tool != "select":
            self.last_tool = tool

    def on_double_right(self, e):
        """Double right-click: Select <-> the tool used last (like the piano roll). Nothing while the left button
        is down (the drag goes on)."""
        if e.state & 0x100 or self.band_drag:
            return
        tool = self.app.vel_tool
        tool.set(self.last_tool if tool.get() == "select" else "select")
        self.on_motion(e)  # (the pointer at once)

    def start_pan(self, e):
        self._pan = (e.x, self.app.roll.view_t)

    def pan_to(self, e):
        roll = self.app.roll
        if self._pan and roll.sx is not None:
            roll.view_t = self._pan[1] - (e.x - self._pan[0]) / roll.sx
            roll.clamp_view()
            roll.request_redraw()
            self.follow_mouse()

    def on_wheel(self, e):
        """Wheel scrolls sideways, Ctrl+wheel = the next / previous track, Ctrl+Shift / Ctrl+Alt zoom time (same as
        the piano roll)."""
        roll = self.app.roll
        if roll.sx is None:
            return
        up = e.delta > 0
        if e.state & CTRL and not e.state & (SHIFT | ALT):
            return self.app.track_list.step_track(-1 if up else 1)
        if e.state & CTRL:  # (the piano roll's own zoom: "Even tick columns" snaps it too)
            roll.zoom_x(1.25 if up else 0.8, e.x)
        else:
            roll.view_t += (-1 if up else 1) * 120 / roll.sx
        roll.clamp_view()
        roll.request_redraw()
        self.follow_mouse()

    # ------------------------------------------------------------ drawing

    def request_redraw(self):
        if not self._redraw_pending:
            self._redraw_pending = True
            self.after_idle(self.redraw)

    def forget_pictures(self):
        """(the pane hidden) What the last picture showed and the leftover check's notes go: they held the notes of
        that moment (a whole old copy after the next edit). Shown again = everything painted afresh."""
        self._pic = None
        self.img = None
        self._leftovers = None

    @stale_ok  # (notes being made in the background: the ones on screen, notes_wait.py)
    def redraw(self):
        self._redraw_pending = False
        if not self.winfo_ismapped():
            return
        self.keep_begin()  # (items made the same way as last time stay: canvas_keep.KeepsItems; was a wipe)
        try:
            self._redraw()
        finally:
            self.keep_finish()
        recheck_pointer(self, self.recheck_pointer)  # (what's under a resting mouse may have changed)

    def recheck_pointer(self, e):
        if not self.band_drag and not self.edit:
            self.on_motion(e)

    def _redraw(self):
        roll = self.app.roll
        w, h = self.winfo_width(), self.winfo_height()
        kb = int(roll.kb_w)
        if roll.sx is None or w - kb < 2 or h < 2 * self.top + 4:
            return
        # the picture shows exactly this: when nothing here changed (the piano roll moved up or down, a shape is
        # dragged and its notes catch up later), it's shown again as it is
        # (the notes the piano roll shows: with a track highlighted in the track list, only its, hunt 2026-10-23)
        pic = None if self.edit or roll.draft_notes() is not None else (
            self.app.drawn, (frozenset(self.app.sels), roll.sx, roll.view_t, roll.kb_w, w, h, self.top,
                                tuple(roll.grid_cols(w)), roll.loaded_mark(),  # (+ a loaded MIDI's exact pictures)
                                getattr(self.app, "off_version", 0), self.off_fade()))  # (+ kept notes: kept_bars)
        if pic and self.img is not None and self._pic and self._pic[0] is pic[0] and self._pic[1] == pic[1]:
            self.create_image(kb, 0, image=self.img, anchor="nw")
        else:
            self.paint(w, h, kb)
            self._pic = pic
        self.create_rectangle(0, 0, kb, h, fill=look.RULER_BG, outline="")
        self.create_line(kb - 1, 0, kb - 1, h, fill=look.ROLL_EDGE)
        for v in LEVELS:
            y = min(max(self.v2y(v), 6 * self.scale), h - 6 * self.scale)
            self.create_text(kb - 5, y, text=str(v), anchor="e", fill=look.LABEL, font=look.font(7))
        ed = self.edit
        lw = max(1, round(self.scale))
        cv = ed.get("curve") if ed else None
        if cv:
            self.draw_curve_line(*cv, lw, kind=self.kind())
        elif ed and len(ed["trail"]) >= 2:
            long_line(self, [c for b, y in ed["trail"] for c in (roll.t2x(b), y)], fill=look.CHART_LINE, width=lw)
        cv = None if ed else self.live_curve()
        if cv:
            self.draw_curve_line(cv["a"], cv["b"], cv["c"], lw, kind=cv["kind"])
        self.draw_bands(h, kb)
        self.draw_playhead()

    def draw_bands(self, h, kb):
        """The boxes made here (the piano roll keeps them, over every key): the pane's whole height. The ruler's own
        bands don't show here (user 2026-10-22: kept apart)."""
        roll = self.app.roll
        if roll.drag and roll.drag[0] == "box" and roll.box_ruler:
            boxes = roll.box_more + [b for b in (roll.box_area(),) if b]
        else:
            boxes = roll.kept_box() or []
        rects = [(roll.t2x(a[0]), 1, roll.t2x(a[2]), h - 2) for a in ruler_boxes(boxes) if box_kind(a) == "vel"]
        if rects:
            draw_boxes(self, rects, kb, 0, self.scale, tags="band")

    def draw_playhead(self):
        self.delete("playhead")
        roll = self.app.roll
        if roll.sx is None or not self.winfo_ismapped():
            return
        x = roll.play_x()
        if roll.kb_w <= x <= self.winfo_width():
            self.create_line(x, 0, x, self.winfo_height(), fill=look.PLAY_LINE, width=max(1, round(self.scale)),
                             tags="playhead")

    def draw_curve_line(self, a, b, c, lw, kind="curve"):
        """The red line / curve with square handles on its ends and a curve's round handle in the middle."""
        roll = self.app.roll
        bend = kind == "curve"
        pts = self.shape_env(kind, a, b, c, 0)[1:-1]
        if len(pts) < 2:
            return
        long_line(self, [q for b_, v in pts for q in (roll.t2x(b_), self.v2y(v))], fill=look.CHART_LINE, width=lw)
        if a[0] != b[0]:
            r = 4 * self.scale
            if bend:
                m = curve_mid(a, b, c)
                x, y = roll.t2x(m[0]), self.v2y(m[1])
                self.create_oval(x - r, y - r, x + r, y + r, fill=look.CHART_POINT, outline=look.CHART_LINE, width=lw)
            for b_, v in (a, b):
                x, y = roll.t2x(b_), self.v2y(v)
                self.create_rectangle(x - r, y - r, x + r, y + r, fill=look.CHART_POINT, outline=look.CHART_LINE, width=lw)

    def bars(self, w, kb):
        """Visible notes -> {(x, layer): top y} for the bars and {(y, x0, x1, layer)} for the gate caps."""
        (tx, tl, ty), caps = self.bar_arrays(w, kb)
        caps = np.unique(np.column_stack(caps), axis=0) if len(caps[0]) else np.zeros((0, 4), np.int64)
        return dict(zip(zip(tx.tolist(), tl.tolist()), ty.tolist())), set(map(tuple, caps.tolist()))

    def bar_arrays(self, w, kb):
        """bars as arrays: ((x, layer, top y) one per column and layer, (y, x0, x1, layer) of the gate caps, repeats
        left in)."""
        app, roll, ppq = self.app, self.app.roll, self.app.ppq
        iw = w - kb
        ax, bx = roll.sx / ppq, roll.kb_w - roll.view_t * roll.sx - kb  # image x = tick * ax + bx
        sels = app.sels
        preview = self.edit["preview"] if self.edit else None
        ys = np.array([self.v2y(v) for v in range(128)], np.int64)

        t_lo, t_hi = roll.x2t(kb) * ppq, roll.x2t(w) * ppq
        first, end = roll.visible_range(t_lo, t_hi)
        notes = roll.sorted_notes()[first:end]
        vel = notes[:, 3].copy()
        ghost = vel == -1  # (hidden by a mask: drawn at their real velocity, they still play, hunt 10-27)
        if ghost.any():
            vel[ghost] = self.ghost_vels(notes[ghost])
        if preview is not None:  # velocities being drawn right now
            drawn = preview[first:end]
            vel = np.where(drawn >= 0, drawn, vel)
        if len(vel) and vel.min() < -1:  # (the track list's faint tracks behind the highlighted one: not here)
            mine = vel >= -1
            notes, vel = notes[mine], vel[mine]
        cols = slot_colours(getattr(self.app, "picture_use10", False))
        slot = note_colours(notes[:, 4], cols)
        if sels:
            layer = np.where(np.isin(notes[:, 5], list(sels)), NORMAL + slot, slot)  # (own colours, others faded)
        else:
            layer = NORMAL + slot
        left = self.leftover_bars(notes)  # (split around's leftovers: greyed, they follow their note's start)
        if left is not None:
            layer = np.where(left, layer + len(LAYERS), layer)
        s, e = notes[:, 0], notes[:, 1]
        d = roll.draft_notes()
        if d is not None:
            s, e = np.concatenate([s, d[:, 0]]), np.concatenate([e, d[:, 1]])
            vel = np.concatenate([vel, d[:, 3]])
            layer = np.concatenate([layer, np.full(len(d), DRAFT)])
        # (layers: [0, L) = kept notes, greyed and BEHIND everything; [L, 2L) the usual ones; [2L, 3L) greyed on top
        # (split around's leftovers): a column shows its highest layer's colour)
        n, half = 3 * len(LAYERS), len(LAYERS)
        top = np.full(iw * n, 1 << 30, np.int64)  # (each bar (column and layer): its highest note)
        fast = speed.compiled("vel_bars")
        if fast is not None:  # (the notes in one pass: ~20 NumPy passes over every note shown, 2026-12-18)
            caps = [fast.vel_bars(*(np.ascontiguousarray(v, np.int64) for v in (s, e, vel, layer)), float(ax),
                                  float(bx), iw, ys, n, half, top)]
        else:  # (the same sums as one note at a time, so the same pixels)
            x0, x1 = np.round(s * ax + bx).astype(np.int64), np.round(e * ax + bx).astype(np.int64)
            on = ~((x1 < 0) | (x0 >= iw))
            caps = [bars_into(top, x0[on], x1[on], ys[vel[on]], layer[on] + half, iw, n)]
        lx, lv, lg = self.loaded_starts(iw)  # (a loaded MIDI's notes: faded, behind, can't be changed)
        if len(lx):
            caps.append(bars_into(top, lx, lx, ys[lv], lg + half, iw, n))
        kx0, kx1, ky, kl = self.kept_bars(ax, bx, iw, ys, cols)  # (kept notes: greyed, behind, view only)
        if len(kx0):
            caps.append(bars_into(top, kx0, kx1, ky, kl, iw, n))
        found = np.nonzero(top < 1 << 30)[0]
        caps = [np.concatenate(c) for c in zip(*caps)] if len(caps) > 1 else caps[0]
        return (found // n, found % n, top[found]), tuple(caps)

    @staticmethod
    def off_fade():
        from roll.roll_draw import OFF_FADE
        return OFF_FADE[0]

    def kept_bars(self, ax, bx, iw, ys, cols):
        """The kept notes the piano roll shows (App.off_drawn; Settings → Piano roll "Keep notes made there"): before
        beat 0 in the grey part, past the top / bottom key among the real bars (user 2026-11-08), as greyed bars
        BEHIND the real ones: image columns x0 / x1, top y, layers in the first third (the layer a real note would
        get, bars draws real notes one third up). Only to see: the velocity line takes them by their own rule."""
        none = (np.zeros(0, np.int64),) * 4
        off = getattr(self.app, "off_drawn", None)
        if off is None or not len(off):
            return none
        off = off[off[:, 3] >= 0]
        if not len(off):
            return none
        x0, x1 = np.round(off[:, 0] * ax + bx).astype(np.int64), np.round(off[:, 1] * ax + bx).astype(np.int64)
        on = ~((x1 < 0) | (x0 >= iw))
        off, x0, x1 = off[on], x0[on], x1[on]
        slot = note_colours(off[:, 4], cols)
        sels = self.app.sels
        layer = np.where(np.isin(off[:, 5], list(sels)), NORMAL + slot, slot) if sels else NORMAL + slot
        return x0, x1, ys[np.minimum(off[:, 3], 127)], layer

    def leftover_bars(self, notes):
        """Which of these shown notes (sorted_notes rows) are "split around" leftovers (Single's "Split around instead
        of stretching" / Multi's Remove overlaps without Cut + stretch): the part of an earlier note coming back after
        a later one. A velocity line never reaches them (their note's velocity is set where it starts), so they're
        drawn greyed (overlap hunt 2026-11-08, user took A). None: no such way picked / nothing found."""
        app = self.app
        if (app.heard_rule() or {}).get("way") != "split" or not len(notes):
            return None
        ren = app.rendered
        cache = getattr(self, "_leftovers", None)
        if cache is None or cache[0] is not ren or cache[1] != app.shapes_gen:
            cache = self._leftovers = (ren, app.shapes_gen, self.note_starts())
        if cache[2] is None:
            return None
        codes, mine = cache[2]
        if not len(codes):
            return None
        n = len(app.shapes) + 1
        own = np.isin(notes[:, 5], mine) & (notes[:, 0] >= 0) & (notes[:, 0] < (1 << 52) // (256 * n))
        q = (notes[:, 0] * 256 + np.clip(notes[:, 2], 0, 255)) * n + np.clip(notes[:, 5], 0, n - 1)
        i = np.minimum(np.searchsorted(codes, q), len(codes) - 1)
        out = own & (codes[i] != q)
        return out if out.any() else None

    def note_starts(self):
        """leftover_bars' sorted codes of every note start a velocity line can reach: each shape's notes as made
        (before the overlaps between them are fixed); a shape keeping its own velocities: its stored notes where they
        show (own_places). Shapes sampled (turned / taller) or held are left out (none of theirs greyed)."""
        from notes.custom import notes_resampled
        from notes.sustain import sustain_on
        app = self.app
        n = len(app.shapes) + 1
        parts, mine = [], []
        for o, sh in enumerate(app.shapes):
            try:
                if sustain_on(sh) or sh.get("held") is True or sh.get("hz") or "picture" in sh:
                    continue
                if sh.get("own_vel") and "notes" in sh and not bent_notes(sh):  # (bent: where they show, below)
                    if notes_resampled(sh):
                        continue
                    rows = unpack_notes(sh["notes"])
                    if not len(rows):
                        continue
                    start = own_places(sh, rows, app.ppq, app.heard_way_of(sh),
                                       app.notes_of(sh) if starts_moved(sh) else None)[0]
                    (_, p0), _, (_, p2) = sh["pts"]
                    k_all = float(rows[:, 2].max() + 1)
                    key = np.floor(p0 + (rows[:, 2] + 0.5) / k_all * (p2 - p0) + 1e-9)
                    got = np.column_stack([start, key]).astype(np.int64)
                else:
                    got = np.asarray(app.notes_of(sh))[:, [0, 2]].astype(np.int64)
            except Exception:  # (anything unusual: not greyed, never a broken pane)
                continue
            got = got[(got[:, 0] >= 0) & (got[:, 0] < (1 << 52) // (256 * n))]
            parts.append((got[:, 0] * 256 + np.clip(got[:, 1], 0, 255)) * n + o)
            mine.append(o)
        if not parts:
            return None
        return np.sort(np.concatenate(parts)), np.array(mine, np.int64)

    def ghost_vels(self, notes):
        """The real velocity of notes a mask hides (shown as velocity -1 rows), found by start, key and shape in the
        notes that play; one not found = -2 (left out)."""
        app = self.app
        ren, covered = app.rendered, app.mask_covered
        cache = getattr(self, "_ghosts", None)
        if cache is None or cache[0] is not ren or cache[1] is not covered:
            n = len(app.shapes) + 1
            g = ren[np.isin(ren[:, 5], list(covered))] if covered else ren[:0]
            if len(g) and (g[:, 0].min() < 0 or g[:, 0].max() >= (1 << 52) // (256 * n)):
                g = g[:0]  # (ticks too far out for one number: left out)
            keys = (g[:, 0] * 256 + g[:, 2]) * n + g[:, 5]
            order = np.argsort(keys, kind="stable")
            cache = self._ghosts = (ren, covered, n, keys[order], g[order, 3])
        n, keys, vels = cache[2:]
        if not len(keys):
            return np.full(len(notes), -2, np.int64)
        q = (notes[:, 0] * 256 + notes[:, 2]) * n + notes[:, 5]
        i = np.minimum(np.searchsorted(keys, q), len(keys) - 1)
        return np.where(keys[i] == q, vels[i], -2)

    def loaded_starts(self, iw):
        """A loaded MIDI's note starts in the view as the piano roll's exact picture has them (Load MIDI step 13:
        shown, never changed): (columns, velocities, faded colour layers). Each pixel = the note drawn on top there
        (velocity to within 4). Nothing while the piano roll shows the overview (zoomed far out)."""
        none = (np.zeros(0, np.int64),) * 3
        roll = self.app.roll
        got = roll.loaded_view(None) if self.app.loaded is not None else None
        if got is None:
            return none
        lm, _, (ax, bx, W, _, _, _, _, order, faint) = got
        found = roll._exact_for(roll.loaded_style(lm, order, faint), ax, bx, W)
        if found is None:
            return none
        e, d = found
        n = min(W, iw)
        tab, marks = e.tab[:, d:d + n], e.marks[:, d:d + n]
        k, x = np.nonzero((marks & 1) & (tab >= 0) & (tab < 16 * 32))  # (faint tracks' colours: left out)
        code = tab[k, x]
        return x.astype(np.int64), np.minimum(127, (code % 32) * 4 + 2), (code // 32).astype(np.int64)

    def paint(self, w, h, kb):
        """Grid and bars as one picture, built row by row from the top (bars only ever start, going down)."""
        iw = w - kb
        rgb = {}

        def px(color):
            if color not in rgb:
                rgb[color] = bytes.fromhex(color[1:])
            return rgb[color]

        # (kept notes, kept_bars, and split around's leftovers: each layer see-through on the grey like the piano
        # roll's, OFF_FADE; layers as bars makes them: kept behind, usual, leftovers on top)
        from files.colours import mix
        from roll.roll_draw import OFF_FADE
        grey, share = look.space_shade(look.ROLL_BG), 1 - OFF_FADE[0] / 100
        faded_f = [px(mix(f, grey, share)) for f, _ in LAYERS]
        faded_b = [px(mix(b, grey, share)) for _, b in LAYERS]
        fills = faded_f + [px(f) for f, _ in LAYERS] + faded_f
        borders = faded_b + [px(b) for _, b in LAYERS] + faded_b
        row_color = {self.v2y(v): look.CHART_GRID for v in (96, 64, 32)}
        row_color[self.v2y(127)] = row_color[self.v2y(0)] = look.CHART_GRID_STRONG
        row_color[h - 1] = look.ROLL_EDGE
        cols = [(int(x) - kb, px(c)) for x, c in self.app.roll.grid_cols(w) if 0 <= int(x) - kb < iw]

        # (Space before the start, Settings → General: left of beat 0 every colour darker, like the piano roll)
        dark = min(iw, max(0, round(self.app.roll.t2x(0.0)) - kb))
        rows = {}  # row colour -> the current row: that colour, grid lines, and every bar started so far
        for color in {look.ROLL_BG, *row_color.values()}:
            line = bytearray(px(color) * iw)
            if color != look.ROLL_EDGE:
                for x, c in cols:
                    line[x * 3:x * 3 + 3] = c
                if dark:
                    shaded = bytearray(px(look.space_shade(color)) * dark)
                    for x, c in cols:
                        if x < dark:
                            shaded[x * 3:x * 3 + 3] = px(look.space_shade("#" + c.hex()))
                    line[:dark * 3] = shaded
            rows[color] = line

        # (the whole picture at once, the same pixels as going down it row by row did: 1 M long notes 780 -> 95 ms;
        # dev/scratch/vel_paint_same.py)
        colors = list(rows)
        img = np.frombuffer(b"".join(rows[c] for c in colors), np.uint8).reshape(len(colors), iw, 3)
        which = np.full(h, colors.index(look.ROLL_BG), np.int64)
        for y, c in row_color.items():
            if y == int(y) and 0 <= int(y) < h:
                which[int(y)] = colors.index(c)
        img = img[which]  # (h, iw, 3): each row's colour, grid lines, the dark part before beat 0
        fill_rgb = np.frombuffer(b"".join(fills), np.uint8).reshape(-1, 3)
        border_rgb = np.frombuffer(b"".join(borders), np.uint8).reshape(-1, 3)

        (tx, tl, ty), (cy, c0, c1, cl) = self.bar_arrays(w, kb)
        ty = np.maximum(ty, 0)
        on = ty < h
        tx, tl, ty = tx[on], tl[on], ty[on]
        # the top layer of bar in each column, going down: a bar fills its column from its top to the bottom
        active = np.full((h, iw), -1, np.int64)
        np.maximum.at(active, (ty, tx), tl)
        active = np.maximum.accumulate(active, axis=0)
        bar = active >= 0
        img[bar] = fill_rgb[active[bar]]
        top = active[ty, tx] == tl  # dark top of the bar (only the top layer's, where it starts)
        img[ty[top], tx[top]] = border_rgb[tl[top]]
        # gate caps: in each pixel the highest layer's cap, drawn where no higher bar is
        on = (cy >= 0) & (cy < h)
        cy, c0, c1, cl = cy[on], c0[on], c1[on], cl[on]
        cap = np.full((h, iw), -1, np.int64)
        W = iw + 1
        for layer in np.unique(cl).tolist():  # (lowest first: a higher one drawn over it)
            k = cl == layer
            ys, r = np.unique(cy[k], return_inverse=True)
            m = len(ys) * W
            d = np.bincount(r * W + c0[k], minlength=m) - np.bincount(r * W + c1[k] + 1, minlength=m)
            got = np.cumsum(d.reshape(-1, W), axis=1)[:, :iw] > 0
            part = cap[ys]
            part[got] = layer
            cap[ys] = part
        show = (cap >= 0) & (cap >= active)
        img[show] = border_rgb[cap[show]]

        data = b"P6 %d %d 255\n" % (iw, h) + img.tobytes()
        if self.img is None or (self.img.width(), self.img.height()) != (iw, h):
            self.img = tk.PhotoImage(master=self, width=iw, height=h)
        self.img.configure(data=data, format="ppm")
        self.create_image(kb, 0, image=self.img, anchor="nw")
