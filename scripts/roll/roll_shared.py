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
from files.system import ALT  # (used from here by the piano roll's parts)

from notes.engine import OWN0, cached_path, cached_strokes  # (used from here by the piano roll's parts)
from window import look

PREVIEW_LIMIT = 200_000  # a custom shape / funnel being drawn with more notes than this previews as its outline only
PICK = 10  # how near (screen pixels) the mouse must be to a shape's line / stroke / funnel part to pick it
LONG_STROKE = 64  # a stroke with more points than this (freehand) shows only some of them until it's picked


VIEW_REST = 0.5  # seconds the view must rest (scrolled / zoomed by hand) before playing turns its page again


def even_rows(app):
    """Settings → Piano roll "Even key rows" (user 2026-11-25): every key row the same whole number of pixels tall,
    in the main piano roll and the Hz window."""
    return bool(getattr(getattr(app, "even_rows", None), "get", lambda: False)())


KEY_BUTTON_STEP = 1.1  # the up / down "+" / "-" buttons' zoom a click without "Even key rows" (user 2026-11-26: 1.25 too big)


def key_button_f(sy, f, even):
    """The zoom factor for an up / down "+" / "-" click (f > 1 = in) at row height sy: with "Even key rows" on,
    exactly one pixel taller / shorter a click (user 2026-11-26); else a small step."""
    if even:
        return max(1.0, round(sy) + (1 if f > 1 else -1)) / sy
    return KEY_BUTTON_STEP if f > 1 else 1 / KEY_BUTTON_STEP


def own_roll(app):
    """Spiderweb's own piano roll, also while Draw on Domino has app.roll pointing at its overlay (which follows
    Domino's rows and never snaps: hunt 2026-11-26)."""
    return getattr(getattr(app, "companion", None), "main_roll", None) or app.roll


def whole_row(sy, most, old=None, px=None, rows=None):
    """A key row height as a whole number of pixels, 1..most (rounded down). old = the height before an up / down
    zoom: each zoom step then moves at least 1 px (more when the zoom jumps further: the nearest whole height).
    px / rows = the room and the rows the view can show: a height where they all fit never rounds up past the
    biggest one that still fits (hunt 2026-11-26: "every key shown" lost the bottom keys)."""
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
    """The biggest whole row height where rows rows fit in px pixels (at least 1 px, at most most)."""
    return whole_row(max(1.0, math.floor(px / max(1, rows) + 1e-9)), most)


class PlayFollow:
    """While playing, a view follows the play line only when the user isn't moving it (user 2026-10-23, like
    Domino: scrolled while playing, it fought the mouse; once they stop, it snaps back to the line). Any change of
    the view not made by free() itself counts as the user's, and a mouse button held on the view (App.view_held)."""

    def __init__(self, app):
        self.app, self.seen, self.touched = app, None, 0.0

    def free(self, view, start=False):
        """view: (where it starts, its zoom) now. True: the page may be turned to the play line now."""
        now = time.perf_counter()
        if start:
            self.touched = 0.0
        elif self.seen is not None and view != self.seen:
            self.touched = now
        self.seen = view
        return not self.app.view_held and now - self.touched >= VIEW_REST

    def turned(self, view):
        """The page was turned to view (not the user's move)."""
        self.seen = view


def shown_points(n, picked):
    """Point numbers a stroke of n points shows: all when picked or short, else evenly spread ones (at most
    LONG_STROKE, both ends included), so every stroke has some to grab."""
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
    """Where the mouse was on the way to (x_root, y_root) on the screen: [(x, y, time)], oldest first, only moves
    after time `since` (ms). Windows keeps the last 64 positions; while the program is busy (redrawing) it only
    hands over the latest one, so a fast freehand stroke would lose its bends without this. since None: just the
    latest position (to start from). [] if unknown (e.g. the cursor was put there by a program, not moved)."""
    if _get_trail is None:
        return []
    now = _MouseMovePoint(x_root & 0xFFFF, y_root & 0xFFFF, 0, 0)
    buf = (_MouseMovePoint * 64)()
    n = _get_trail(ctypes.sizeof(_MouseMovePoint), ctypes.byref(now), buf, 64, 1)  # 1 = screen pixels
    out = []
    for p in buf[:max(n, 0)]:  # newest first
        if since is not None and not 0 < (p.time - since) & 0xFFFFFFFF < 0x80000000:
            break  # not newer than `since` (the clock wraps after 49 days)
        # a screen left of / above the main one gives coordinates past 32767
        out.append((p.x - 65536 if p.x > 32767 else p.x, p.y - 65536 if p.y > 32767 else p.y, p.time))
        if since is None:
            break
    return out[::-1]


BLACK = {1, 3, 6, 8, 10}
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# The 31-EDO view (256 keys + its tick): 31 rows an octave, row 0 = C0. ^ = half sharp, v = half flat
EDO = 31
EDO_NAMES = ["C", "C^", "C#", "Db", "Dv", "D", "D^", "D#", "Eb", "Ev", "E", "E^", "Fv", "F", "F^", "F#", "Gb", "Gv",
             "G", "G^", "G#", "Ab", "Av", "A", "A^", "A#", "Bb", "Bv", "B", "B^", "Cv"]
EDO_WHITE = {0, 5, 10, 13, 18, 23, 28}  # the 7 plain notes
EDO_BLACK = {2, 3, 7, 8, 15, 16, 20, 21, 25, 26}  # sharps and flats (the other 14 rows: half sharps / half flats)
EDO_PIANO = range(54, 256)  # A0 .. the top row (C8 is past it), a real 88-key piano's range (row 0 = C-1)
# Note colours per channel, blue first: the first 15 = channels 1-9, 11-16 (a slot's channel, engine.CHANNELS), so
# a colour always means the same channel; the 16th (CH10) = channel 10's, used only when channel 10 is ("Use
# channel 10" / an image's own tick: slot_colours)
SLOT_COLORS = [("#7ea6f5", "#1f3a93"), ("#f58e8e", "#8f1f1f"), ("#8fd68f", "#1f6f1f"), ("#e6c65c", "#7a5f00"),
               ("#c79bf2", "#5a2a8f"), ("#6fd6d6", "#136b6b"), ("#f2a36b", "#8a4310"), ("#b0b0b0", "#404040"),
               ("#f59ad0", "#8f1f63"), ("#c2e36b", "#4f6b0f"), ("#9aa0f5", "#2a2f8f"), ("#c9a27e", "#5c3a1a"),
               ("#7fd6b0", "#135c3f"), ("#e38ae3", "#7a1f7a"), ("#8fb8d6", "#1f4a6b"), ("#3fae9f", "#0f4f47")]
CH10 = 15  # SLOT_COLORS' place of channel 10's colour
# slot -> SLOT_COLORS place: slot % len(table) looked up (channel 10 skipped / used, engine.slot_track_channel)
COLOURS_15 = np.arange(15, dtype=np.int64)
COLOURS_16 = np.array(list(range(9)) + [CH10] + list(range(9, 15)), np.int64)


def slot_colours(use10):
    """The slot -> colour table (COLOURS_16 while channel 10 is used: slot k = channel k)."""
    return COLOURS_16 if use10 else COLOURS_15


def note_colours(slots, cols):
    """The SLOT_COLORS places of notes on these slots (cols = slot_colours): a track added by hand (engine.OWN0)
    takes its channel's colour (COLOURS_16; fastloops.paint_order works it out alike)."""
    slots = np.asarray(slots, np.int64)
    out = cols[slots % len(cols)]
    hand = slots >= OWN0
    return np.where(hand, COLOURS_16[slots & 15], out) if hand.any() else out


SELECTED_COLOR = ("#ffb65c", "#9a4b00")
DRAFT_COLOR = ("#9be39b", "#1d6b1d")
if look.DARK:  # (the dark look's own, lighter: look.NOTES_DARK)
    SLOT_COLORS, SELECTED_COLOR, DRAFT_COLOR = list(look.NOTES_DARK), look.SELECTED_DARK, look.DRAFT_DARK

SHIFT, CTRL = 0x1, 0x4
# the Select tool's mouse pointer: a cross (its middle = the spot pointed at) with a small dotted box
SELECT_CURSOR = "{@" + os.path.join(ICONS, "select.cur").replace("\\", "/") + "}"
GRAB_CURSOR = "{@" + os.path.join(ICONS, "grab.cur").replace("\\", "/") + "}"  # a closed hand
PENCIL_CURSOR = "{@" + os.path.join(ICONS, "pencil.cur").replace("\\", "/") + "}"  # its tip = the spot pointed at


def set_cursor(widget, name):
    """widget's mouse pointer (kept in widget._cursor, set only when it changes); one of our own files that can't be
    read (Linux) = a built-in one instead."""
    if getattr(widget, "_cursor", None) == name:
        return
    widget._cursor = name
    try:
        widget.config(cursor=name)
    except Exception:  # (tk.TclError: the pointer's file can't be read)
        widget.config(cursor={SELECT_CURSOR: "arrow", PENCIL_CURSOR: "pencil"}.get(name, "arrow"))


def recheck_pointer(widget, check, app=None):
    """Call after widget redrew: once the program is idle, check(e) (the pointer part of its mouse-move handler)
    runs again for where the mouse rests, so the pointer fits what is under it now. Pointers were worked out only
    when the mouse moved: after undo / Delete / a change made elsewhere the old one stayed (user 2026-11-20: the
    move pointer over a shape that was gone). Nothing while a mouse button is held, or when the mouse last moved
    over another widget / outside this one. e = a made-up mouse move (x, y, x_root, y_root, state = the keys
    held), read with the notes on screen (notes_wait: never waits for notes being made)."""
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
    except TclError:  # (the widget is gone)
        return
    e = SimpleNamespace(x=x, y=y, x_root=seen[1], y_root=seen[2], state=lost_release.mods, widget=widget,
                        type="Motion", num="??", delta=0, keysym="??", char="", time=0, serial=0, recheck=True)
    app = app or getattr(widget, "app", None)
    stale = app is not None and hasattr(app, "stale_ok")
    if stale:
        app.stale_ok += 1
    try:
        check(e)
    except TclError:  # (closed meanwhile)
        pass
    finally:
        if stale:
            app.stale_ok -= 1


PIANO_88 = range(21, 109)  # A0 to C8, the keys of a real piano
BOX_STILL = 4  # a Select box moved less than this many pixels from where it started is still a click
BOX_SCROLL_MS = 100  # a Select box dragged past the edge scrolls the view a beat (3 keys up / down) this often
RULER_TOP = 1000.5  # the top of a Select box made along the ruler (every key; no box dragged on a piano roll gets
#                     this high, so the two kinds stay apart: ruler_boxes; both piano rolls)
VEL_TOP = 2000.5  # the same made in the velocity pane: the ruler isn't black under it (user 2026-10-22)
# px per beat: how far the wheel / bars / buttons zoom time (both rolls). Low enough for Fit view on any song (at
# 0.05 a very long one went past it, and "-" then zoomed in)
MIN_SX, MAX_SX = 1e-5, 100000.0


def even_cols(app):
    """Settings → Piano roll "Even tick columns" (user 2026-11-28): time zoom only at sizes where every pixel column
    is a whole number of ticks (or, zoomed far in, every tick a whole number of pixels), both piano rolls."""
    return bool(getattr(getattr(app, "even_cols", None), "get", lambda: False)())


COL_GAP_MOST = 2.0  # dividing sizes further apart than this get whole-tick sizes between them (hunt 2026-11-28: PPQ 97)


@functools.lru_cache(maxsize=16)
def _ppq_divisors(ppq):
    """The ticks a pixel column may hold up to one beat, smallest first (1 .. ppq): every whole number dividing ppq,
    and where two of them are more than COL_GAP_MOST apart (prime / odd PPQs: 97 jumped from 1 tick to a whole beat),
    whole numbers about x1.25 apart between them (beats may then alternate by a pixel at those sizes only; user
    took the hunt's pick A 2026-11-28)."""
    ppq = max(1, int(ppq))
    small = [d for d in range(1, math.isqrt(ppq) + 1) if ppq % d == 0]
    divs = sorted(set(small + [ppq // d for d in small]))
    out = [divs[0]]
    for b in divs[1:]:
        a = out[-1]
        if b / a > COL_GAP_MOST:
            x = float(a)
            while x * 1.25 * 1.12 < b:  # (no in-between size squeezed right against b)
                x *= 1.25
                k = round(x)
                if out[-1] < k < b:
                    out.append(k)
        out.append(b)
    return tuple(out)


# ZOOM SIZES (user 2026-11-28, picked "sizes that divide the PPQ" after 80-tick notes alternated 6 / 7 px at 12 ticks
# a pixel): level v >= 0 = v + 1 pixels a tick; v < 0 = the (-v)th divisor of the PPQ ticks a pixel (divisor 0 = 1
# tick = level 0), past the PPQ whole beats a pixel (2, 3, ... x PPQ). Beats are then always whole pixels.

def _col_ticks(v, ppq):
    """Ticks a pixel of zoom level v < 0."""
    d = _ppq_divisors(ppq)
    i = -v
    return d[i] if i < len(d) else (i - len(d) + 2) * int(ppq)


def _col_level(k, ppq):
    """Zoom level of k ticks a pixel (k a divisor of the PPQ or whole beats)."""
    d = _ppq_divisors(ppq)
    if k <= d[-1]:
        return -d.index(k)
    return -(len(d) - 2 + k // int(ppq))


def _col_sx(v, ppq):
    """Zoom level v as pixels a beat."""
    return ppq * (v + 1) if v >= 0 else ppq / _col_ticks(v, ppq)


def _col_sizes(sx, ppq):
    """The two zoom levels (smaller, bigger) around sx; the same twice when sx is one."""
    x = sx / ppq
    if x >= 1 - 1e-9:
        return math.floor(x + 1e-9) - 1, math.ceil(x - 1e-9) - 1
    t, d = 1 / x, _ppq_divisors(ppq)
    if t <= d[-1] * (1 + 1e-9):
        hi = bisect.bisect_left(d, t * (1 - 1e-9))  # (first divisor >= t: the smaller zoom)
        lo = bisect.bisect_right(d, t * (1 + 1e-9)) - 1  # (last divisor <= t: the bigger zoom)
        return _col_level(d[min(hi, len(d) - 1)], ppq), _col_level(d[max(lo, 0)], ppq)
    j = t / int(ppq)
    return (_col_level(int(ppq) * math.ceil(j - 1e-9), ppq),
            _col_level(int(ppq) * max(1, math.floor(j + 1e-9)), ppq))


def _col_ends(ppq, most, least):
    """The smallest and biggest zoom level inside least .. most pixels a beat."""
    a, b = _col_sizes(most, ppq)
    top = b if _col_sx(b, ppq) <= most * (1 + 1e-9) else a
    a, b = _col_sizes(least, ppq)
    low = a if _col_sx(a, ppq) >= least * (1 - 1e-9) else b
    return low, max(low, top)


def whole_ticks(sx, ppq, old=None, fit=False, most=None, least=None):
    """sx (pixels a beat) as an "Even tick columns" zoom: the nearest size where every pixel column holds a number
    of ticks dividing the PPQ (or whole beats), or every tick a whole number of pixels. old = the zoom before a
    wheel / button step: the step
    then moves at least one size. fit = the biggest size not over sx (Fit view: everything still fits)."""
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
    """Where tick 0 sits inside its pixel with "Even tick columns" on (screen x of tick 0, mod 1): a pixel column
    of k ticks puts every tick a quarter tick off a pixel's middle, so a note's ends never round half way (half
    to even rounding gave notes of the same length 0 or 2 px). Zoomed in (whole pixels a tick): on the pixel."""
    k = round(ppq / sx) if sx < ppq * (1 - 1e-9) else 1
    return 0.25 / k if k > 1 else 0.0


def col_shift(sx, ppq, x0):
    """How many pixels to move tick 0's screen x (x0) so it sits on col_phase: in (-0.5, 0.5]."""
    d = (x0 - col_phase(sx, ppq)) % 1.0
    return d - 1.0 if d > 0.5 else d


def grid_span(a, b, step, step_b=None):
    """The beats (lo, hi) a Select box covers, pressed at a and dragged to b, on the snap grid. The pressed corner
    is the grid line before a, whichever way the box goes (user: it jumped a step when dragged leftwards); the
    mouse's corner goes out to the grid line after b (right of it) / before b (left of it), so it jumps a whole
    grid step as soon as the mouse crosses a line (the pencil goes to the NEAREST line instead). step 0 / None =
    not snapped. step_b = b's own step (user, Shift pressed or let go while dragging changes only the mouse's
    corner, the first one stays as Shift was at the press)."""
    step_b = step if step_b is None else step_b
    if step:
        a = math.floor(a / step + 1e-9) * step
    least = step_b or step or 0  # (never thinner than a step)
    if b < a:
        return min(math.floor(b / step_b + 1e-9) * step_b if step_b else b, a - least), a
    return a, max(math.ceil(b / step_b - 1e-9) * step_b if step_b else b, a + least)


def grab_while_panning(widget):
    """A closed hand while the middle button is held down on the widget (it scrolls the view), then the pointer
    it had. Call after the widget's own middle button bindings."""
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
    """Right clicks on the widget: single(e), and double(e) for a double right click. Clicks spammed in a row go in
    pairs (user, like many MIDI programs: every 2nd click is a double click; Tk alone makes every click after the
    first one a double click)."""
    widget._right_paired = False

    def press(e):
        widget._right_paired = False
        return single(e)

    def twice(e):
        widget._right_paired = not widget._right_paired
        return double(e) if widget._right_paired else single(e)
    widget.right_twice = twice  # (a double right-click made by hand: clicks passed on from another window)
    widget.bind("<ButtonPress-3>", press)
    widget.bind("<Double-Button-3>", twice)


def line_touches_box(px, py, x0, y0, x1, y1):
    """A line through the screen points (px, py: arrays) touches the box x0 < x1, y0 < y1 (one point: is in it)."""
    if len(px) == 1:
        return x0 <= px[0] <= x1 and y0 <= py[0] <= y1
    # each piece clipped to the box (Liang-Barsky): something is left = it touches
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
    """A Select box's (time, pitch, time, pitch) corners in order: (left, top, right, bottom)."""
    return min(area[0], area[2]), max(area[1], area[3]), max(area[0], area[2]), min(area[1], area[3])


def box_side(rect, x, y, reach):
    """Where (x, y) is on a Select box shown at rect (x0, y0, x1, y1): (sx, sy), sx -1 its left side / 1 its right
    side / 0 neither, sy -1 its top / 1 its bottom / 0 neither ((0, 0) = inside), or None (not on it). reach: how
    close to a side counts (px)."""
    x0, y0, x1, y1 = rect
    if not (x0 - reach <= x <= x1 + reach and y0 - reach <= y <= y1 + reach):
        return None
    sx = 0 if min(abs(x - x0), abs(x - x1)) > reach else -1 if abs(x - x0) < abs(x - x1) else 1
    sy = 0 if min(abs(y - y0), abs(y - y1)) > reach else -1 if abs(y - y0) < abs(y - y1) else 1
    if not sx and not sy and not (x0 <= x <= x1 and y0 <= y <= y1):
        return None
    return sx, sy


def boxes_side(rects, x, y, reach):
    """box_side for several Select boxes kept together (Ctrl+drag adds one): inside any of them = (0, 0); a side
    counts only on the outside of them all (the box around them all), where one of them reaches."""
    if len(rects) == 1:
        return box_side(rects[0], x, y, reach)
    if not any(box_side(r, x, y, reach) for r in rects):
        return None
    side = box_side(boxes_around(rects), x, y, reach)
    if side and side != (0, 0):
        return side
    return (0, 0) if any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rects) else None


def boxes_around(rects):
    """The one box (x0, y0, x1, y1) around several (x0 < x1, y0 < y1 each)."""
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def ruler_boxes(boxes):
    """The Select boxes made along the ruler (top RULER_TOP: every key): the ruler is black under them. They and
    boxes dragged on the piano roll are never kept together (user): starting one kind drops the other."""
    return [a for a in boxes or () if a[1] >= RULER_TOP - 0.5]


def black_bands(boxes):
    """The ruler_boxes made along the ruler itself (not in the velocity pane): the ruler is black only under them."""
    return [a for a in ruler_boxes(boxes) if a[1] < VEL_TOP - 0.5]


def box_kind(a):
    """"vel" (made in the velocity pane), "ruler" (along the ruler) or "box" (dragged on the piano roll). Making a
    box of one kind drops the kept ones of the others, Ctrl too (user 2026-10-22)."""
    return "vel" if a[1] >= VEL_TOP - 0.5 else "ruler" if a[1] >= RULER_TOP - 0.5 else "box"


def boxes_upright(areas):
    """Several Select boxes' (time, pitch, time, pitch) corners as box_upright, and the one around them all."""
    boxes = [box_upright(a) for a in areas]
    return boxes, (min(b[0] for b in boxes), max(b[1] for b in boxes), max(b[2] for b in boxes),
                   min(b[3] for b in boxes))


def _cut(lo, hi, spans):
    """The pieces of lo..hi left when the spans [(a, b)] are taken out of it."""
    out = [(lo, hi)]
    for a, b in spans:
        out = [p for c, d in out for p in ((c, min(d, a)), (max(c, b), d)) if p[1] - p[0] > 1e-9]
    return out


def boxes_outline(rects):
    """The outline of several Select boxes on screen as one shape (user: boxes that touch or overlap are joined,
    the lines inside gone): [(x0, y0, x1, y1)] straight pieces."""
    out = []
    for i, (x0, y0, x1, y1) in enumerate(rects):
        others = rects[:i] + rects[i + 1:]
        for y, up in ((y0, True), (y1, False)):  # (a piece goes where another box covers the side just past it)
            spans = [(r[0], r[2]) for r in others if (r[1] < y <= r[3] if up else r[1] <= y < r[3])]
            out += [(a, y, b, y) for a, b in _cut(x0, x1, spans)]
        for x, left in ((x0, True), (x1, False)):
            spans = [(r[1], r[3]) for r in others if (r[0] < x <= r[2] if left else r[0] <= x < r[2])]
            out += [(x, a, x, b) for a, b in _cut(y0, y1, spans)]
    return out


def draw_boxes(canvas, rects, left, top, scale, **kw):
    """The Select boxes' joined outline (boxes_outline), a solid black line centred on the box's edges (user), cut
    off left of x = left / above y = top. 3 px at 100% (user: 2 was hard to see on dense shapes)."""
    width = max(3, round(3 * scale))
    for x0, y0, x1, y1 in boxes_outline(rects):
        if x1 < left or y1 < top:
            continue
        canvas.create_line(max(x0, left), max(y0, top), max(x1, left), max(y1, top), fill=look.SELECT_BOX, width=width,
                           capstyle="projecting", **kw)


# the pointer on a Select box's side / corner / inside (box_side)
BOX_CURSORS = {(-1, 0): "sb_h_double_arrow", (1, 0): "sb_h_double_arrow", (0, -1): "sb_v_double_arrow",
               (0, 1): "sb_v_double_arrow", (-1, -1): "size_nw_se", (1, 1): "size_nw_se", (1, -1): "size_ne_sw",
               (-1, 1): "size_ne_sw", (0, 0): "fleur"}


def fade(color, amount=0.72):
    """color mixed towards the piano roll's background (white in the light look)"""
    return mix(color, look.ROLL_BG, amount)


FILL_LEVEL = 22  # velocity shade (velocity // 4) drawn in the colour itself; louder = deeper, up to shade 31


def velocity_shades(color):
    """The 32 fills of a note colour, velocity // 4 each (user 2026-11-01, like Domino): a straight line from
    the background (velocity 0-3) to a deeper shade of the colour at 127; the colour itself at FILL_LEVEL (~90),
    or louder when going deeper would clip a channel (the hue would change: dark look's light colours)."""
    r, g, b = rgb(color)
    to = rgb(look.ROLL_BG)
    k = 31 / FILL_LEVEL  # (the colour pushed away from the background as far again)
    for c, t in zip((r, g, b), to):
        if c != t:
            k = min(k, ((255 if c > t else 0) - t) / (c - t))
    deep = [t + (c - t) * max(k, 1) for c, t in zip((r, g, b), to)]
    return ["#%02x%02x%02x" % tuple(round(t + (d - t) * level / 31) for d, t in zip(deep, to))
            for level in range(32)]


def note_name(p, edo=False):
    if edo:  # (Cv sits just under the next octave's C; row 0 = C-1 = MIDI key 0 on a channel group's first channel,
        # as the 31-EDO template plays it, user 2026-11-10)
        return f"{EDO_NAMES[p % EDO]}{p // EDO - 1 + (p % EDO == EDO - 1)}"
    return f"{NOTE_NAMES[p % 12]}{p // 12 - 1}"


_KEY_FONTS = {}  # font -> (descent, capital letters' height), for key_name_y


def key_name_y(font, y0, y1, sy):
    """Where a key's name goes on the keyboard (both piano rolls): canvas y of the text's bottom, anchor "s*", or
    None when rows at this zoom (sy px a key) are too short for it (user 2026-11-27: hidden then, never reaching
    into the row above or onto the line under it). Decided by the SHORTEST row at this zoom, floor(sy), never by
    this row's own rounded height: rows of 9 and 10 px side by side showed some names and not others (user). Its
    capitals are centred on the key row y0..y1, 1 px clear of the line drawn at y1."""
    m = _KEY_FONTS.get(font)
    if m is None:
        import tkinter.font as tkfont
        f = tkfont.Font(font=font)
        # (capitals ~ 0.65 of the ascent, which holds the font's leading; checked: dev/scratch/key_names.py)
        m = _KEY_FONTS[font] = (f.metrics("descent"), f.metrics("ascent") * 0.65)
    descent, cap = m
    if math.floor(sy + 1e-9) - 2 < cap:  # (+1: round letters like C reach a pixel past the capitals' height)
        return None
    base = min((y0 + y1 + cap) / 2, y1 - 1)  # (the letters' baseline)
    return round(base) + descent
