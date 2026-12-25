"""What the piano roll's parts (and the velocity pane) share: colours, key names, modifier keys, shape outline
caches."""

import bisect
import ctypes
import functools
import math
import os
import time
from tkinter import TclError

import numpy as np

from files.about import ICONS
from files.colours import mix, rgb
from files.system import ALT  # re-exported for the roll parts

from notes.engine import OWN0, cached_path, cached_strokes  # re-exported for the roll parts
from window import look

PREVIEW_LIMIT = 200_000  # notes above this: a shape or funnel being drawn previews as its outline only
PICK = 10  # screen pixels the mouse may be off a shape's line / stroke / funnel part to pick it
LONG_STROKE = 64  # points a freehand stroke shows until picked (see shown_points)


VIEW_REST = 0.5  # seconds the hand-moved view rests before playing turns its page again


def even_rows(app):
    """Settings "Even key rows" (user 2026-11-25): True = every key row a whole number of pixels tall."""
    return bool(getattr(getattr(app, "even_rows", None), "get", lambda: False)())


KEY_BUTTON_STEP = 1.1  # zoom per +/- click without Even key rows (user 2026-11-26: 1.25 was too big)


def key_button_f(sy, f, even):
    """zoom factor of a +/- click at row height sy (f > 1 = in); with Even key rows, one pixel (user 2026-11-26)"""
    if even:
        return max(1.0, round(sy) + (1 if f > 1 else -1)) / sy
    return KEY_BUTTON_STEP if f > 1 else 1 / KEY_BUTTON_STEP


def own_roll(app):
    """Spiderweb's own piano roll, even while Draw on Domino points app.roll at its overlay (follows Domino's rows,
    never snaps)."""
    return getattr(getattr(app, "companion", None), "main_roll", None) or app.roll


def whole_row(sy, most, old=None, px=None, rows=None):
    """Whole key row height in pixels, 1..most. old = height before a zoom (each step moves 1 px at least); px / rows =
    room and rows to fit; never round up past it (else the bottom keys get cut off)."""
    top = max(1, math.floor(most + 1e-9))
    h = round(sy)
    if old is not None:
        was = round(old)
        if sy > old + 1e-9:
            h = max(h, was + 1)
        elif sy < old - 1e-9:
            h = min(h, was - 1)
    if px is not None and rows and sy * rows <= px + 1e-6:
        h = min(h, math.floor(px / rows + 1e-9))
    return float(max(1, min(top, h)))


def whole_fit(px, rows, most):
    """Biggest whole row height where rows fit in px pixels, at most most."""
    return whole_row(max(1.0, math.floor(px / max(1, rows) + 1e-9)), most)


class PlayFollow:
    """Play line follows the view only while the user isn't moving it (user 2026-10-23). A view change not made by
    free() counts as the user's, as does App.view_held."""

    def __init__(self, app):
        self.app, self.seen, self.touched = app, None, 0.0

    def free(self, view, start=False):
        """view = (start, zoom) now. True: the page may turn to the play line now."""
        now = time.perf_counter()
        if start:
            self.touched = 0.0
        elif self.seen is not None and view != self.seen:
            self.touched = now
        self.seen = view
        return not self.app.view_held and now - self.touched >= VIEW_REST

    def turned(self, view):
        self.seen = view


def shown_points(n, picked):
    """Point indexes a stroke of n points shows: all if picked or short, else up to LONG_STROKE evenly spread, ends
    included."""
    if picked or n <= LONG_STROKE:
        return range(n)
    step = -(-(n - 1) // (LONG_STROKE - 1))
    return sorted({*range(0, n, step), n - 1})


class _MouseMovePoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("time", ctypes.c_uint32),
                ("extra", ctypes.c_size_t)]


try:
    _get_trail = ctypes.windll.user32.GetMouseMovePointsEx
    _get_trail.argtypes = [ctypes.c_uint, ctypes.POINTER(_MouseMovePoint), ctypes.POINTER(_MouseMovePoint),
                           ctypes.c_int, ctypes.c_uint]
except (AttributeError, OSError):
    _get_trail = None


def mouse_trail(x_root, y_root, since):
    """Mouse moves on the way to (x_root, y_root) as [(x, y, time)], oldest first, after since (ms); [] if unknown.
    Windows keeps only 64; a busy program gets just the last one, so this keeps freehand bends."""
    if _get_trail is None:
        return []
    now = _MouseMovePoint(x_root & 0xFFFF, y_root & 0xFFFF, 0, 0)
    buf = (_MouseMovePoint * 64)()
    n = _get_trail(ctypes.sizeof(_MouseMovePoint), ctypes.byref(now), buf, 64, 1)  # 1 = screen pixels
    out = []
    for p in buf[:max(n, 0)]:  # newest first
        if since is not None and not 0 < (p.time - since) & 0xFFFFFFFF < 0x80000000:
            break  # time wraps every 49 days: compare modulo 2**32
        # left of / above the main screen: coordinates past 32767 are negative
        out.append((p.x - 65536 if p.x > 32767 else p.x, p.y - 65536 if p.y > 32767 else p.y, p.time))
        if since is None:
            break
    return out[::-1]


BLACK = {1, 3, 6, 8, 10}
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# 31-EDO: 31 rows an octave, row 0 = C-1. ^ = half sharp, v = half flat
EDO = 31
EDO_NAMES = ["C", "C^", "C#", "Db", "Dv", "D", "D^", "D#", "Eb", "Ev", "E", "E^", "Fv", "F", "F^", "F#", "Gb", "Gv",
             "G", "G^", "G#", "Ab", "Av", "A", "A^", "A#", "Bb", "Bv", "B", "B^", "Cv"]
EDO_WHITE = {0, 5, 10, 13, 18, 23, 28}
EDO_BLACK = {2, 3, 7, 8, 15, 16, 20, 21, 25, 26}  # sharps and flats (the other 14 rows: half sharps / flats)
EDO_PIANO = range(54, 256)  # A0 up to the top row (C8 is past it)
# Note colours by channel, blue first: 1-9, 11-16 (engine.CHANNELS); the 16th = channel 10, only when it is used.
SLOT_COLORS = [("#7ea6f5", "#1f3a93"), ("#f58e8e", "#8f1f1f"), ("#8fd68f", "#1f6f1f"), ("#e6c65c", "#7a5f00"),
               ("#c79bf2", "#5a2a8f"), ("#6fd6d6", "#136b6b"), ("#f2a36b", "#8a4310"), ("#b0b0b0", "#404040"),
               ("#f59ad0", "#8f1f63"), ("#c2e36b", "#4f6b0f"), ("#9aa0f5", "#2a2f8f"), ("#c9a27e", "#5c3a1a"),
               ("#7fd6b0", "#135c3f"), ("#e38ae3", "#7a1f7a"), ("#8fb8d6", "#1f4a6b"), ("#3fae9f", "#0f4f47")]
CH10 = 15  # SLOT_COLORS place of channel 10's colour
# slot -> SLOT_COLORS place: slot % len(table), channel 10 skipped or used (engine.slot_track_channel)
COLOURS_15 = np.arange(15, dtype=np.int64)
COLOURS_16 = np.array(list(range(9)) + [CH10] + list(range(9, 15)), np.int64)


def slot_colours(use10):
    """Slot -> colour table: COLOURS_16 when channel 10 is used."""
    return COLOURS_16 if use10 else COLOURS_15


def note_colours(slots, cols):
    """SLOT_COLORS places of notes on these slots; hand-made tracks (slot >= OWN0) take their channel's colour
    (fastloops.paint_order must match)."""
    slots = np.asarray(slots, np.int64)
    out = cols[slots % len(cols)]
    hand = slots >= OWN0
    return np.where(hand, COLOURS_16[slots & 15], out) if hand.any() else out


SELECTED_COLOR = ("#ffb65c", "#9a4b00")
DRAFT_COLOR = ("#9be39b", "#1d6b1d")
if look.DARK:  # dark look's own, lighter colours (look.NOTES_DARK)
    SLOT_COLORS, SELECTED_COLOR, DRAFT_COLOR = list(look.NOTES_DARK), look.SELECTED_DARK, look.DRAFT_DARK

SHIFT, CTRL = 0x1, 0x4
# Select tool pointer: a cross whose middle is the spot pointed at, with a small dotted box
SELECT_CURSOR = "{@" + os.path.join(ICONS, "select.cur").replace("\\", "/") + "}"
GRAB_CURSOR = "{@" + os.path.join(ICONS, "grab.cur").replace("\\", "/") + "}"
PENCIL_CURSOR = "{@" + os.path.join(ICONS, "pencil.cur").replace("\\", "/") + "}"  # tip = the spot pointed at


def set_cursor(widget, name):
    """Set the pointer, only when it changes. A pointer file Tk can't read (Linux) = a built-in one."""
    if getattr(widget, "_cursor", None) == name:
        return
    widget._cursor = name
    try:
        widget.config(cursor=name)
    except Exception:  # a pointer file Tk can't read
        widget.config(cursor={SELECT_CURSOR: "arrow", PENCIL_CURSOR: "pencil"}.get(name, "arrow"))


def recheck_pointer(widget, check, app=None):
    """Once idle after a redraw, re-run check for where the mouse rests (user 2026-11-20: stale pointers); not while a
    button is held."""
    if getattr(widget, "_pointer_due", False):
        return
    widget._pointer_due = True
    widget.after_idle(lambda: _recheck(widget, check, app))


def _recheck(widget, check, app):
    from types import SimpleNamespace
    from window import lost_release
    widget._pointer_due = False
    seen = lost_release.last_move
    if seen is None or seen[0] is not widget or seen[1] is None or lost_release.any_held():
        return
    try:
        if not widget.winfo_viewable():
            return
        x, y = seen[1] - widget.winfo_rootx(), seen[2] - widget.winfo_rooty()
        if not (0 <= x < widget.winfo_width() and 0 <= y < widget.winfo_height()):
            return
    except TclError:
        return
    e = SimpleNamespace(x=x, y=y, x_root=seen[1], y_root=seen[2], state=lost_release.mods, widget=widget,
                        type="Motion", num="??", delta=0, keysym="??", char="", time=0, serial=0, recheck=True)
    app = app or getattr(widget, "app", None)
    stale = app is not None and hasattr(app, "stale_ok")
    if stale:
        app.stale_ok += 1
    try:
        check(e)
    except TclError:
        pass
    finally:
        if stale:
            app.stale_ok -= 1


PIANO_88 = range(21, 109)  # A0 to C8
BOX_STILL = 4  # px: a Select box moved less than this is still a click
BOX_SCROLL_MS = 100  # ms between edge scrolls of a dragged Select box (3 keys each)
RULER_TOP = 1000.5  # top of a Select box made on the ruler; no box dragged on the roll gets this high (see ruler_boxes)
VEL_TOP = 2000.5  # top of a Select box made in the velocity pane (the ruler isn't black under it; user 2026-10-22)
# px per beat, zoom limits (both rolls); low enough for Fit view on any song (0.05 was not)
MIN_SX, MAX_SX = 1e-5, 100000.0


def even_cols(app):
    """Settings "Even tick columns" (user 2026-11-28): True = time zoom only at whole-tick sizes."""
    return bool(getattr(getattr(app, "even_cols", None), "get", lambda: False)())


COL_GAP_MOST = 2.0  # max ratio between divisor zoom sizes; wider gaps get extra sizes between (PPQ 97)


@functools.lru_cache(maxsize=16)
def _ppq_divisors(ppq):
    """Ticks per pixel column up to one beat: the divisors of ppq, plus about x1.25 steps where gaps are too wide (beats
    may alternate by a pixel at those sizes only; user took pick A 2026-11-28)."""
    ppq = max(1, int(ppq))
    small = [d for d in range(1, math.isqrt(ppq) + 1) if ppq % d == 0]
    divs = sorted(set(small + [ppq // d for d in small]))
    out = [divs[0]]
    for b in divs[1:]:
        a = out[-1]
        if b / a > COL_GAP_MOST:
            x = float(a)
            while x * 1.25 * 1.12 < b:  # no size squeezed against b
                x *= 1.25
                k = round(x)
                if out[-1] < k < b:
                    out.append(k)
        out.append(b)
    return tuple(out)


# Zoom levels: v >= 0 = v + 1 px a tick; v < 0 = d[-v] ticks a px, d = PPQ's divisors ascending (d[0] = 1 = level 0);
# then whole beats a px (user 2026-11-28).

def _col_ticks(v, ppq):
    """Ticks a pixel at zoom level v < 0."""
    d = _ppq_divisors(ppq)
    i = -v
    return d[i] if i < len(d) else (i - len(d) + 2) * int(ppq)


def _col_level(k, ppq):
    """Zoom level of k ticks a pixel (a PPQ divisor or whole beats)."""
    d = _ppq_divisors(ppq)
    if k <= d[-1]:
        return -d.index(k)
    return -(len(d) - 2 + k // int(ppq))


def _col_sx(v, ppq):
    """Zoom level v as pixels a beat."""
    return ppq * (v + 1) if v >= 0 else ppq / _col_ticks(v, ppq)


def _col_sizes(sx, ppq):
    """The two zoom levels around sx (smaller, bigger); the same twice when sx is exact."""
    x = sx / ppq
    if x >= 1 - 1e-9:
        return math.floor(x + 1e-9) - 1, math.ceil(x - 1e-9) - 1
    t, d = 1 / x, _ppq_divisors(ppq)
    if t <= d[-1] * (1 + 1e-9):
        hi = bisect.bisect_left(d, t * (1 - 1e-9))  # first divisor >= t: the smaller zoom
        lo = bisect.bisect_right(d, t * (1 + 1e-9)) - 1  # last divisor <= t: the bigger zoom
        return _col_level(d[min(hi, len(d) - 1)], ppq), _col_level(d[max(lo, 0)], ppq)
    j = t / int(ppq)
    return (_col_level(int(ppq) * math.ceil(j - 1e-9), ppq),
            _col_level(int(ppq) * max(1, math.floor(j + 1e-9)), ppq))


def _col_ends(ppq, most, least):
    """Smallest and biggest zoom levels within least .. most pixels a beat."""
    a, b = _col_sizes(most, ppq)
    top = b if _col_sx(b, ppq) <= most * (1 + 1e-9) else a
    a, b = _col_sizes(least, ppq)
    low = a if _col_sx(a, ppq) >= least * (1 - 1e-9) else b
    return low, max(low, top)


def whole_ticks(sx, ppq, old=None, fit=False, most=None, least=None):
    """sx (px a beat) as the nearest Even tick columns zoom. old = zoom before a step (the step moves at least one
    size); fit = biggest size not over sx."""
    most, least = MAX_SX if most is None else most, MIN_SX if least is None else least
    lo, hi = _col_sizes(sx, ppq)
    if fit:
        v = lo
    else:
        v = lo if abs(math.log(sx / _col_sx(lo, ppq))) <= abs(math.log(_col_sx(hi, ppq) / sx)) else hi
    if old is not None:
        a, b = _col_sizes(old, ppq)
        was = a if abs(math.log(old / _col_sx(a, ppq))) <= abs(math.log(_col_sx(b, ppq) / old)) else b
        if sx > old * (1 + 1e-9):
            v = max(v, was + 1)
        elif sx < old * (1 - 1e-9):
            v = min(v, was - 1)
    low, top = _col_ends(ppq, most, least)
    return float(_col_sx(min(top, max(low, v)), ppq))


def col_phase(sx, ppq):
    """Screen x of tick 0 mod 1 under Even tick columns: a quarter tick off the middle (on the pixel when zoomed in), so
    note ends never round half way (same-length notes gave 0 or 2 px)."""
    k = round(ppq / sx) if sx < ppq * (1 - 1e-9) else 1
    return 0.25 / k if k > 1 else 0.0


def col_shift(sx, ppq, x0):
    """Pixels to move x0 onto col_phase: in (-0.5, 0.5]."""
    d = (x0 - col_phase(sx, ppq)) % 1.0
    return d - 1.0 if d > 0.5 else d


def grid_span(a, b, step, step_b=None):
    """Beats (lo, hi) of a Select box from press a to drag b on the snap grid (step 0 = none; step_b = b's own step).
    Corners go to the line before a / after b (right) / before b (left), not the nearest (user)."""
    step_b = step if step_b is None else step_b
    if step:
        a = math.floor(a / step + 1e-9) * step
    least = step_b or step or 0  # never thinner than a step
    if b < a:
        return min(math.floor(b / step_b + 1e-9) * step_b if step_b else b, a - least), a
    return a, max(math.ceil(b / step_b - 1e-9) * step_b if step_b else b, a + least)


def grab_while_panning(widget):
    """Closed-hand pointer while the middle button is held (scrolls the view), then the old pointer. Bind after the
    widget's own middle bindings."""
    def press(e):
        widget._before_grab = widget.cget("cursor")
        widget.config(cursor=GRAB_CURSOR)

    def release(e):
        if getattr(widget, "_before_grab", None) is not None:
            widget.config(cursor=widget._before_grab)
            widget._before_grab = None
    widget.bind("<ButtonPress-2>", press, add="+")
    widget.bind("<ButtonRelease-2>", release, add="+")


def bind_double_right(widget, single, double):
    """Right clicks: single(e); double(e) on every 2nd click, as many MIDI programs do (user; Tk alone makes each one a
    double)."""
    widget._right_paired = False

    def press(e):
        widget._right_paired = False
        return single(e)

    def twice(e):
        widget._right_paired = not widget._right_paired
        return double(e) if widget._right_paired else single(e)
    widget.right_twice = twice  # for clicks passed on from another window
    widget.bind("<ButtonPress-3>", press)
    widget.bind("<Double-Button-3>", twice)


def line_touches_box(px, py, x0, y0, x1, y1):
    """Does a line through the points (px, py arrays) touch the box x0 < x1, y0 < y1? One point: is it inside."""
    if len(px) == 1:
        return x0 <= px[0] <= x1 and y0 <= py[0] <= y1
    # Liang-Barsky clip per piece: any part left = touches
    ax, ay, dx, dy = px[:-1], py[:-1], np.diff(px), np.diff(py)
    t0, t1, out = np.zeros(len(ax)), np.ones(len(ax)), np.zeros(len(ax), bool)
    with np.errstate(divide="ignore", invalid="ignore"):
        for p, q in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
            out |= (p == 0) & (q < 0)
            r = q / p
            t0 = np.where(p < 0, np.maximum(t0, r), t0)
            t1 = np.where(p > 0, np.minimum(t1, r), t1)
    return bool((~out & (t0 <= t1)).any())


def box_upright(area):
    """Box corners (time, pitch, time, pitch) -> (left, top, right, bottom)."""
    return min(area[0], area[2]), max(area[1], area[3]), max(area[0], area[2]), min(area[1], area[3])


def box_side(rect, x, y, reach):
    """Where (x, y) is on the box (x0, y0, x1, y1): (sx, sy) with -1 / 1 for left / right and top / bottom, 0 = neither
    ((0, 0) = inside); None = off it. reach: px counted as a side."""
    x0, y0, x1, y1 = rect
    if not (x0 - reach <= x <= x1 + reach and y0 - reach <= y <= y1 + reach):
        return None
    sx = 0 if min(abs(x - x0), abs(x - x1)) > reach else -1 if abs(x - x0) < abs(x - x1) else 1
    sy = 0 if min(abs(y - y0), abs(y - y1)) > reach else -1 if abs(y - y0) < abs(y - y1) else 1
    if not sx and not sy and not (x0 <= x <= x1 and y0 <= y <= y1):
        return None
    return sx, sy


def boxes_side(rects, x, y, reach):
    """box_side for kept-together boxes: sides count only on the outline of all of them; inside any = (0, 0)."""
    if len(rects) == 1:
        return box_side(rects[0], x, y, reach)
    if not any(box_side(r, x, y, reach) for r in rects):
        return None
    side = box_side(boxes_around(rects), x, y, reach)
    if side and side != (0, 0):
        return side
    return (0, 0) if any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rects) else None


def boxes_around(rects):
    """Boxes (x0, y0, x1, y1) -> the one box around them all."""
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def ruler_boxes(boxes):
    """Boxes made on the ruler (top >= RULER_TOP). Never kept together with roll boxes (user): starting one kind drops
    the other."""
    return [a for a in boxes or () if a[1] >= RULER_TOP - 0.5]


def black_bands(boxes):
    """ruler_boxes outside the velocity pane: the ruler blackens only under them."""
    return [a for a in ruler_boxes(boxes) if a[1] < VEL_TOP - 0.5]


def box_kind(a):
    """'vel', 'ruler' or 'box' by where it was made. A new box drops kept boxes of other kinds, Ctrl too (user
    2026-10-22)."""
    return "vel" if a[1] >= VEL_TOP - 0.5 else "ruler" if a[1] >= RULER_TOP - 0.5 else "box"


def boxes_upright(areas):
    """box_upright for several boxes, and the box around them all."""
    boxes = [box_upright(a) for a in areas]
    return boxes, (min(b[0] for b in boxes), max(b[1] for b in boxes), max(b[2] for b in boxes),
                   min(b[3] for b in boxes))


def _cut(lo, hi, spans):
    """lo..hi minus the spans [(a, b)]."""
    out = [(lo, hi)]
    for a, b in spans:
        out = [p for c, d in out for p in ((c, min(d, a)), (max(c, b), d)) if p[1] - p[0] > 1e-9]
    return out


def boxes_outline(rects):
    """Outline of several boxes as straight pieces [(x0, y0, x1, y1)]; touching or overlapping boxes join (user)."""
    out = []
    for i, (x0, y0, x1, y1) in enumerate(rects):
        others = rects[:i] + rects[i + 1:]
        for y, up in ((y0, True), (y1, False)):  # a piece is dropped where another box covers that side
            spans = [(r[0], r[2]) for r in others if (r[1] < y <= r[3] if up else r[1] <= y < r[3])]
            out += [(a, y, b, y) for a, b in _cut(x0, x1, spans)]
        for x, left in ((x0, True), (x1, False)):
            spans = [(r[1], r[3]) for r in others if (r[0] < x <= r[2] if left else r[0] <= x < r[2])]
            out += [(x, a, x, b) for a, b in _cut(y0, y1, spans)]
    return out


def draw_boxes(canvas, rects, left, top, scale, **kw):
    """boxes_outline drawn as solid lines centred on the edges, cut left of x / above y. 3 px at 100% (user: 2 was hard
    to see)."""
    width = max(3, round(3 * scale))
    for x0, y0, x1, y1 in boxes_outline(rects):
        if x1 < left or y1 < top:
            continue
        canvas.create_line(max(x0, left), max(y0, top), max(x1, left), max(y1, top), fill=look.SELECT_BOX, width=width,
                           capstyle="projecting", **kw)


# pointer for box_side results (side / corner / inside)
BOX_CURSORS = {(-1, 0): "sb_h_double_arrow", (1, 0): "sb_h_double_arrow", (0, -1): "sb_v_double_arrow",
               (0, 1): "sb_v_double_arrow", (-1, -1): "size_nw_se", (1, 1): "size_nw_se", (1, -1): "size_ne_sw",
               (-1, 1): "size_ne_sw", (0, 0): "fleur"}


def fade(color, amount=0.72):
    """colour mixed toward the roll background (white in the light look)"""
    return mix(color, look.ROLL_BG, amount)


FILL_LEVEL = 22  # shade of the colour itself (velocity // 4 = shade); louder = deeper, up to 31.


def velocity_shades(color):
    """32 fills of a note colour by velocity // 4 (user 2026-11-01, like Domino): from the background up to a deeper
    shade at 127; the colour itself at FILL_LEVEL, louder if going deeper would clip a channel."""
    r, g, b = rgb(color)
    to = rgb(look.ROLL_BG)
    k = 31 / FILL_LEVEL  # scale so the colour sits at FILL_LEVEL
    for c, t in zip((r, g, b), to):
        if c != t:
            k = min(k, ((255 if c > t else 0) - t) / (c - t))
    deep = [t + (c - t) * max(k, 1) for c, t in zip((r, g, b), to)]
    return ["#%02x%02x%02x" % tuple(round(t + (d - t) * level / 31) for d, t in zip(deep, to))
            for level in range(32)]


def note_name(p, edo=False):
    if edo:  # Cv sits just under the next C; row 0 = C-1 = MIDI key 0 (user 2026-11-10).
        return f"{EDO_NAMES[p % EDO]}{p // EDO - 1 + (p % EDO == EDO - 1)}"
    return f"{NOTE_NAMES[p % 12]}{p // 12 - 1}"


_KEY_FONTS = {}  # font -> (descent, cap height), for key_name_y


def key_name_y(font, y0, y1, sy):
    """Canvas y for the key name, anchored at its bottom (anchor s), or None when the rows are too short (user
    2026-11-27: hidden then). Judged by floor(sy), the shortest row at this zoom, so neighbouring rows show the same
    names."""
    m = _KEY_FONTS.get(font)
    if m is None:
        import tkinter.font as tkfont
        f = tkfont.Font(font=font)
        # capital height ~0.65 of the ascent (measured, dev/scratch/key_names.py)
        m = _KEY_FONTS[font] = (f.metrics("descent"), f.metrics("ascent") * 0.65)
    descent, cap = m
    if math.floor(sy + 1e-9) - 2 < cap:  # round letters like C reach 1 px past the capitals
        return None
    base = min((y0 + y1 + cap) / 2, y1 - 1)  # kept 1 px above the line at y1
    return round(base) + descent
