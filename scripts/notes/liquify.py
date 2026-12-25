"""Recolour's Liquify (user 2026-11-07, PLAN.md; like image editors' Liquify): a brush pushes the colours inside a
shape around. Notes never move or change length; only which colour each one has changes, like the Stir.

THE BEND MAP (rc["liquify"]["map"]): one grid over the shape's colour box (recolour.unit_xy's 0..1 box: flipped /
turned with the shape, a piece's whole's box), each grid point saying how far (in that box) the colour seen there is
fetched from: a spot p shows the colour found at p + strength * map(p) (between grid points: blended). Kept with the
shape, so it is applied again after every edit (never baked): the colours under it (Recolour mode, Stir, Warp) can
change and they flow along the same bends. Applied LAST, after every stir and the Warp (recolour.all_stirred; the
Warp reuses this file's lookup: notes/warp.py). One map per shape, no list
of strokes (user: like the editors; mistakes are fixed with Restore / undo).

Saved as {"grid": [across, up], "map": text (zlib + base64 of int16 pairs, 1 / SCALE of the box each), "frozen":
text (zlib + base64 of uint8 per grid point, 255 = fully frozen), "strength": % (only != 100), "on": False (only when
hidden), "edge": STIR_EDGES (only != "escape"), "moves": "shape" (only when it bends the shape itself, Deform
shapes stage G; + "bend_colours": False when Colours bend too is off; + "forward": True = its map says where each
point GOES, dab_fwd), "span":[x0, y0, x1, y1] (only when the map
grew past the colour box: where it lies in the box's units, span_of; its pushes stay in the box's units)}. "map" / "frozen" only when something is pushed / frozen; neither = no
Liquify (clean_liquify: None).

THE FREEZE MASK (stage D, image editors' Freeze / Thaw Mask): spots the brushes leave alone (partly frozen = partly
left alone), drawn as a see-through red tint while the Liquify window is open. It never changes a colour by itself:
engine.made_from leaves it out, so freezing / thawing never makes the notes again.

THE BRUSHES (dab): each mouse step changes the map near the brush, the brush measured on screen (J: the colour box's
units per screen pixel there, so a round brush stays round however the shape is stretched / turned). The map is a
"where it comes from" map, so each dab is put on top of the one before by looking the old map up at the moved spot.
"""

import base64
import json
import math
import weakref
import zlib

import numpy as np

from files.speed import compiled
from notes.basics import number

SCALE = 4096  # map steps per colour box (1 / SCALE is the finest push)
MOST_PUSH = 8.0  # boxes a spot looks away at most (int16 limit)
GRID_LONG = 256  # grid points along the longer side at a shape's first stroke
GRID_SHORT = 16  # grid points along the shorter side, at least
MOST_GRID = 1024
SAMPLE_FAST = 2000  # from this many spots the compiled loop does the map lookup
MOST_STRENGTH = 400.0  # Strength in % at most (user 2026-11-07)
DEFAULTS = {"strength": 100.0, "on": True, "edge": "escape"}
TOOLS = ("push", "restore", "smooth", "twirl", "pinch", "bulge", "freeze", "thaw")
MASK_TOOLS = ("freeze", "thaw")
OPPOSITE = {"pinch": "bulge", "bulge": "pinch", "freeze": "thaw", "thaw": "freeze"}  # Alt held (Twirl: turns back)

_DECODED = {}  # map text -> its array, read-only; the last few kept
_MASKS = {}  # frozen text -> its array 0..1, read-only


def decode(grid, text):
    """map text -> (up, across, 2) float array in colour box units; None when it doesn't fit."""
    got = _DECODED.get(text)
    if got is not None and got.shape[:2] == (grid[1], grid[0]):
        return got
    try:
        raw = zlib.decompress(base64.b64decode(text.encode("ascii"), validate=True))
    except (ValueError, zlib.error, UnicodeEncodeError):
        return None
    gx, gy = grid
    if len(raw) == gx * gy * 4:
        kind = "<i2"
    elif len(raw) == gx * gy * 8:  # wide map (int32 steps, Shape Liquify)
        kind = "<i4"
    else:
        return None
    a = np.frombuffer(raw, kind).astype(np.float64).reshape(gy, gx, 2) / SCALE
    a.setflags(write=False)
    if len(_DECODED) > 16:
        _DECODED.pop(next(iter(_DECODED)))
    _DECODED[text] = a
    return a


WIDE_MOST = 2 ** 31 - 1  # int32 limit of a wide map's steps
MOST_PUSH_WIDE = WIDE_MOST / SCALE


def _steps(a, wide=False):
    """map -> whole 1 / SCALE steps, clipped to int16 (int32 when wide)"""
    top = WIDE_MOST if wide else 32767
    return np.clip(np.rint(np.asarray(a, np.float64) * SCALE), -top, top)


def encode(a, level=6, wide=False):
    """map array (up, across, 2) -> zlib + base64 text; wide: int32 steps (Shape maps divide moves by Strength, int16
    clips them); level 1 during a stroke (user 2026-11-17)"""
    st = _steps(a, wide)
    text = base64.b64encode(zlib.compress(st.astype("<i4" if wide else "<i2").tobytes(), level)).decode("ascii")
    got = st / SCALE
    got.setflags(write=False)
    if len(_DECODED) > 16:
        _DECODED.pop(next(iter(_DECODED)))
    _DECODED[text] = got
    return text


def rounded(a):
    """map as decode(encode(a)) gives it back"""
    return _steps(a) / SCALE


def decode_mask(grid, text):
    """frozen text -> (up, across) float array 0..1, read-only; None when it doesn't fit."""
    got = _MASKS.get(text)
    if got is not None and got.shape == (grid[1], grid[0]):
        return got
    try:
        raw = zlib.decompress(base64.b64decode(text.encode("ascii"), validate=True))
    except (ValueError, zlib.error, UnicodeEncodeError):
        return None
    gx, gy = grid
    if len(raw) != gx * gy:
        return None
    m = np.frombuffer(raw, np.uint8).astype(np.float64).reshape(gy, gx) / 255
    m.setflags(write=False)
    if len(_MASKS) > 16:
        _MASKS.pop(next(iter(_MASKS)))
    _MASKS[text] = m
    return m


def mask_steps(m):
    """mask -> whole 1 / 255 steps, as saved"""
    return np.clip(np.rint(np.asarray(m, np.float64) * 255), 0, 255)


def encode_mask(m):
    return base64.b64encode(zlib.compress(mask_steps(m).astype(np.uint8).tobytes(), 6)).decode("ascii")


def map_of(lq):
    """clean Liquify -> its map array (zeros when nothing is pushed)"""
    if lq.get("map"):
        return decode(lq["grid"], lq["map"])
    return empty(lq["grid"])


_LARGEST = {}  # map text -> largest push (across, up); the last few kept


def largest_of(lq):
    """clean Liquify -> largest |push| (across, up), Strength left out; cached per map"""
    text = lq.get("map")
    if not text:
        return np.zeros(2)
    key = (text, tuple(lq["grid"]))
    got = _LARGEST.get(key)
    if got is None:
        got = np.abs(map_of(lq)).reshape(-1, 2).max(0)
        got.setflags(write=False)
        if len(_LARGEST) > 16:
            _LARGEST.pop(next(iter(_LARGEST)))
        _LARGEST[key] = got
    return got


def mask_of(lq):
    """clean Liquify -> freeze mask (up, across) 0..1, or None"""
    return decode_mask(lq["grid"], lq["frozen"]) if lq and lq.get("frozen") else None


def with_arrays(lq, a, m, level=6):
    """lq's settings with map a and mask m (None: nothing frozen) -> clean Liquify or None; level: encode's"""
    keep = {k: v for k, v in (lq or {}).items() if k not in ("grid", "map", "frozen")}
    out = dict(keep, grid=[a.shape[1], a.shape[0]])
    if np.rint(a * SCALE).any():
        out["map"] = encode(a, level, wide=keep.get("moves") == "shape" and keep.get("forward") is True)
    if m is not None and mask_steps(m).any():
        out["frozen"] = encode_mask(m)
    return clean_liquify(out)


def clean_liquify(d):
    """saved rc["liquify"] -> clean form, or None when nothing is pushed or frozen"""
    if not isinstance(d, dict):
        return None
    g, text, fz = d.get("grid"), d.get("map"), d.get("frozen")
    if not (isinstance(g, list) and len(g) == 2 and all(number(v) and v == int(v) and 2 <= v <= MOST_GRID for v in g)):
        return None
    g = [int(v) for v in g]
    out = {"grid": g}
    if isinstance(text, str) and text:
        a = decode(g, text)
        if a is not None and a.any():
            out["map"] = text
    if isinstance(fz, str) and fz:
        m = decode_mask(g, fz)
        if m is not None and m.any():
            out["frozen"] = fz
    if len(out) == 1:
        return None
    s = d.get("strength")
    if number(s) and round(float(s), 3) != DEFAULTS["strength"]:
        out["strength"] = round(min(max(float(s), 0.0), MOST_STRENGTH), 3)
    if d.get("on") is False:
        out["on"] = False
    from notes.recolour import STIR_EDGES
    if d.get("edge") in STIR_EDGES and d["edge"] != DEFAULTS["edge"]:
        out["edge"] = d["edge"]
    if d.get("moves") == "shape":  # bends the outline too (notes/shape_bend.py)
        out["moves"] = "shape"
        if d.get("bend_colours") is False:
            out["bend_colours"] = False
        if d.get("chop") is False:  # chop False: notes not cut where the outline bends (user 2026-11-17)
            out["chop"] = False
        # Shape maps say where each point goes (forward); older ones open unbent (user 2026-11-17)
        if d.get("forward") is True and "map" in out:
            out["forward"] = True
        else:
            out.pop("map", None)
            if "frozen" not in out:
                return None
    span = _clean_span(d.get("span"))
    if span:
        out["span"] = span
    return out


SPAN = (0.0, 0.0, 1.0, 1.0)  # the colour box itself, in its units
MOST_SPAN = 4.0  # boxes past each side a grown map reaches, at most


def span_of(lq):
    """saved span (x0, y0, x1, y1) in colour box units; the box itself unless the map grew past it (user 2026-11-17:
    brush the part pushed out)"""
    s = (lq or {}).get("span")
    return tuple(s) if s else SPAN


def to_map(x, y, span):
    """box spots -> the map's own 0..1 (same numbers while the map is the box)"""
    if span == SPAN:
        return x, y
    return (np.asarray(x, np.float64) - span[0]) / (span[2] - span[0]), \
        (np.asarray(y, np.float64) - span[1]) / (span[3] - span[1])


def map_scale(span):
    """span -> colour box units per map unit, (across, up); pushes stay in box units, only grid places use it"""
    return np.array([span[2] - span[0], span[3] - span[1]])


def _clean_span(v):
    """saved span -> 4 numbers (grown at most MOST_SPAN), or None for the box"""
    if not (isinstance(v, list) and len(v) == 4 and all(number(x) for x in v)):
        return None
    x0, y0, x1, y1 = (float(x) for x in v)  # not rounded: rounding moved grid points a hair and flipped a row end
    x0, y0 = max(min(x0, 0.0), -MOST_SPAN), max(min(y0, 0.0), -MOST_SPAN)
    x1, y1 = min(max(x1, 1.0), 1 + MOST_SPAN), min(max(y1, 1.0), 1 + MOST_SPAN)
    return None if (x0, y0, x1, y1) == SPAN else [x0, y0, x1, y1]


def grown_span(old, want, shape):
    """span holding want, grown from old by whole grid steps (old grid points stay) -> (span, (left, down, right, up)
    steps)"""
    gy, gx = shape[:2]
    sx, sy = (old[2] - old[0]) / (gx - 1), (old[3] - old[1]) / (gy - 1)
    lo_x = max(0, math.ceil((old[0] - max(want[0], -MOST_SPAN)) / sx - 1e-9))
    hi_x = max(0, math.ceil((min(want[2], 1 + MOST_SPAN) - old[2]) / sx - 1e-9))
    lo_y = max(0, math.ceil((old[1] - max(want[1], -MOST_SPAN)) / sy - 1e-9))
    hi_y = max(0, math.ceil((min(want[3], 1 + MOST_SPAN) - old[3]) / sy - 1e-9))
    room_x, room_y = MOST_GRID - gx, MOST_GRID - gy  # past MOST_GRID: the steps shared out, far side cut first
    if lo_x + hi_x > room_x:
        lo_x, hi_x = min(lo_x, room_x - min(hi_x, room_x // 2)), min(hi_x, room_x // 2 if lo_x else room_x)
    if lo_y + hi_y > room_y:
        lo_y, hi_y = min(lo_y, room_y - min(hi_y, room_y // 2)), min(hi_y, room_y // 2 if lo_y else room_y)
    lo_x, hi_x, lo_y, hi_y = (max(0, v) for v in (lo_x, hi_x, lo_y, hi_y))
    span = (old[0] - lo_x * sx, old[1] - lo_y * sy, old[2] + hi_x * sx, old[3] + hi_y * sy)
    return span, (lo_x, lo_y, hi_x, hi_y)


def regrid(a, m, old, new):
    """map a (and mask m) moved onto span new: old points kept, new ones take the old edge's values"""
    gy, gx = a.shape[:2]
    sx, sy = (old[2] - old[0]) / (gx - 1), (old[3] - old[1]) / (gy - 1)
    lo_x, lo_y = int(round((old[0] - new[0]) / sx)), int(round((old[1] - new[1]) / sy))
    hi_x, hi_y = int(round((new[2] - old[2]) / sx)), int(round((new[3] - old[3]) / sy))
    pad = ((lo_y, hi_y), (lo_x, hi_x))
    b = np.pad(np.asarray(a, np.float64), pad + ((0, 0),), mode="edge")
    mm = None if m is None else np.pad(np.asarray(m, np.float64), pad, mode="edge")
    return b, mm


def full(lq):
    """clean Liquify -> with the DEFAULTS filled in"""
    return dict(DEFAULTS, **lq)


def new_grid(width_px, height_px):
    """screen size in px -> [across, up] grid points"""
    w, h = max(float(width_px), 1.0), max(float(height_px), 1.0)
    if w >= h:
        return [GRID_LONG, int(min(GRID_LONG, max(GRID_SHORT, round(GRID_LONG * h / w))))]
    return [int(min(GRID_LONG, max(GRID_SHORT, round(GRID_LONG * w / h)))), GRID_LONG]


def empty(grid):
    return np.zeros((grid[1], grid[0], 2), np.float64)


def least_radius(shape, J, r):
    """r px or more: reaches one grid step each way (smaller brushes change nothing)"""
    gy, gx = shape[:2]
    J = np.asarray(J, np.float64)
    ex, ey = float(np.hypot(J[0, 0], J[0, 1])), float(np.hypot(J[1, 0], J[1, 1]))
    need = [1.0 / (e * (g - 1)) for e, g in ((ex, gx), (ey, gy)) if e > 0 and np.isfinite(e)]
    return max([r] + need)


def _runs(idx, gap=3):
    """sorted grid numbers -> (first, last) runs; numbers less than gap apart join"""
    idx = [int(v) for v in idx]
    out = []
    for v in idx:
        if out and v - out[-1][1] < gap:
            out[-1][1] = v
        else:
            out.append([v, v])
    return [tuple(r) for r in out]


def finer(a, m, r, J, cells=2.0):
    """map a and mask m on a finer grid when a brush of r px reaches under `cells` steps (each step cut into equal
    parts, at most MOST_GRID points)"""
    gy, gx = a.shape[:2]
    J = np.asarray(J, np.float64)

    def k_for(g, e):
        if not (e > 0 and np.isfinite(e)):
            return 1
        k = int(np.ceil(cells / e / (g - 1)))
        return max(1, min(k, (MOST_GRID - 1) // (g - 1)))
    kx = k_for(gx, r * float(np.hypot(J[0, 0], J[0, 1])))
    ky = k_for(gy, r * float(np.hypot(J[1, 0], J[1, 1])))
    if kx == 1 and ky == 1:
        return a, m
    nx, ny = (gx - 1) * kx + 1, (gy - 1) * ky + 1
    jj, ii = np.mgrid[0:ny, 0:nx]
    u, v = ii / (nx - 1), jj / (ny - 1)
    a2 = np.array(sample(a, u, v), np.float64)
    m2 = None if m is None else np.array(sample(np.asarray(m, np.float64)[..., None], u, v)[..., 0])
    return a2, m2


def sample(a, x, y):
    """map a at spots (x, y) of the box, blended between grid points; past the edge: the edge's"""
    if np.ndim(x) == 1 and len(x) >= SAMPLE_FAST and a.shape[2] == 2:
        from files.speed import loops
        fast = loops()
        if fast:  # compiled twin: same sums, same order (files/fastloops.liquify_sample)
            out = np.empty((len(x), 2), np.float64)
            fast.liquify_sample(np.ascontiguousarray(a, np.float64), np.ascontiguousarray(x, np.float64),
                                np.ascontiguousarray(y, np.float64), out)
            return out
    gy, gx = a.shape[:2]
    fx = np.clip(np.asarray(x, np.float64), 0.0, 1.0) * (gx - 1)
    fy = np.clip(np.asarray(y, np.float64), 0.0, 1.0) * (gy - 1)
    i0 = np.minimum(fx.astype(np.int64), gx - 2)
    j0 = np.minimum(fy.astype(np.int64), gy - 2)
    tx, ty = (fx - i0)[..., None], (fy - j0)[..., None]
    return ((a[j0, i0] * (1 - tx) + a[j0, i0 + 1] * tx) * (1 - ty)
            + (a[j0 + 1, i0] * (1 - tx) + a[j0 + 1, i0 + 1] * tx) * ty)


def touched(a, x, y):
    """spots (x, y) in a cell with a pushed corner; the rest fetch from themselves"""
    nz = (a != 0).any(2)
    cell = nz[:-1, :-1] | nz[1:, :-1] | nz[:-1, 1:] | nz[1:, 1:]
    gy, gx = a.shape[:2]
    i = np.minimum((np.clip(x, 0.0, 1.0) * (gx - 1)).astype(np.int64), gx - 2)
    j = np.minimum((np.clip(y, 0.0, 1.0) * (gy - 1)).astype(np.int64), gy - 2)
    return cell[j, i]


def _where(at, rc, box, own, lq=None, colours=None):
    """first half of liquify_from: settings, each note's (x, y) in the box, edge data; colours: each note's colour
    now"""
    from notes.recolour import BOUNCES, WRAPS, rows_of, unit_xy
    lq = lq or full(clean_liquify(rc.get("liquify")) or {})
    s, e, k = (np.asarray(at[:, c], np.float64) for c in (0, 1, 2))
    mid = (s + e) / 2
    # soft: Edges: Smooth of a Warp (set in lq, or rc "_soft")
    w = {"lq": lq, "edge": lq["edge"], "rows": None, "t0": 0.0, "t1": 0.0, "rep": None,
         "soft": bool(lq.get("soft") or rc.get("_soft"))}
    if w["edge"] in WRAPS or w["edge"] == "bend":
        w["rows"] = rows_of(at, 0.0)
        w["t0"], w["t1"] = float(at[:, 0].min()), float(at[:, 1].max())
        if w["edge"] == "repeat" and colours is not None and len(at):
            w["rep"] = w["rows"].repeat_of(at, colours)
        elif w["edge"] in BOUNCES and colours is not None and len(at):  # bounce: lines on the colours' runs
            w["rep"] = w["rows"].bounce_of(at, colours, w["edge"] == "bounce2")
    if w["edge"] == "bend":
        mid = w["rows"].stretched(mid, k, w["t0"], w["t1"])
    w["x"], w["y"] = unit_xy(mid, k, rc, box, own)
    return w


def _fetched(w, a, x, y, rc, box, own, exact=None):
    """(middle in ticks, key) of spots (x, y) fetching under map a; exact: the Warp's exact fetches (NaN = the map's)"""
    sp = span_of(w["lq"])
    if sp == SPAN:
        d = sample(a, x, y) * (w["lq"]["strength"] / 100)
    else:  # grown map: looked up in its own units; pushes stay in box units
        d = sample(a, *to_map(x, y, sp)) * (w["lq"]["strength"] / 100)
    if exact is not None:
        ox, oy = exact
        got = ~np.isnan(ox)
        d[got, 0], d[got, 1] = ox[got], oy[got]
    return _placed(w, x + d[:, 0], y + d[:, 1], rc, box, own)


def _arrows(w, at, idx, x, y, rc, box, own):
    """(tx, ty, kx, ky, h): each note's two arrows across the box (half length h ticks, half a key up), as box
    offsets"""
    s, e, k = (np.asarray(at[idx, c], np.float64) for c in (0, 1, 2))
    m, h = (s + e) / 2, np.maximum((e - s) / 2, 0.5)
    if w["edge"] == "bend":
        xb, yb = _unit(w, m + h, k, rc, box, own)
        xd, yd = _unit(w, m, k + 0.5, rc, box, own)
        return xb - x, yb - y, xd - x, yd - y, h
    bx, by = _unit(w, np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), rc, box, own)
    return (bx[1] - bx[0]) * h, (by[1] - by[0]) * h, (bx[2] - bx[0]) * 0.5, (by[2] - by[0]) * 0.5, h


def _placed(w, x, y, rc, box, own):
    """spots (x, y) -> (middle in ticks, key) after the edge rule"""
    from notes.recolour import WRAPS, from_unit
    edge = w["edge"]
    if edge in WRAPS:  # left as is: Rows.wrapped fixes it by the repeat (user 2026-11-10)
        pass
    elif edge != "escape":
        out = lambda v: (v < -1e-9) | (v > 1 + 1e-9)  # noqa: E731 (a hair past the edge stays on it)
        x = np.clip(np.where(out(x), np.mod(x, 1.0), x), 0, 1)
        y = np.clip(np.where(out(y), np.mod(y, 1.0), y), 0, 1)
    else:
        x, y = np.clip(x, 0, 1), np.clip(y, 0, 1)
    mid, key = from_unit(np.asarray(x, np.float64), np.asarray(y, np.float64), rc, box, own)
    if edge in WRAPS:
        mid, key = w["rows"].wrapped(mid, key, w.get("rep"), edge)
    elif edge == "bend":
        mid = w["rows"].unstretched(mid, key, w["t0"], w["t1"])
    return mid, key


def _unit(w, mid, k, rc, box, own):
    """(middle in ticks, key) -> box (x, y); Bend stretches the row first"""
    from notes.recolour import unit_xy
    if w["edge"] == "bend":
        mid = w["rows"].stretched(mid, k, w["t0"], w["t1"])
    return unit_xy(mid, k, rc, box, own)


SOFT_MOST = 4  # looks per side on a squashed spot
SOFT_SQUASHED = 1.25  # squashed: covers more than this many notes' worth of the colours' area
# looks reach SOFT_REACH key heights out, from 0 (not stretched) to full (a key twice as tall)
SOFT_REACH = 1.0
_RING = [(0.0, 0.0, 1.0)] + [(0.5 * np.cos(t), 0.5 * np.sin(t), 0.7) for t in np.arange(6) * np.pi / 3] + \
    [(np.cos(t), np.sin(t), 0.35) for t in np.arange(6) * np.pi / 3 + np.pi / 6]  # looks: across, up, weight
# same looks for the compiled pick (fastloops.warp_soft): look 0 the middle, 1-6 the inner ring


def _cover_looks(nt, nk):
    """nt x nk looks (shares along the note, across its key), nearest the middle first"""
    a = (np.arange(nt) + 0.5) / nt - 0.5
    b = (np.arange(nk) + 0.5) / nk - 0.5
    A, B = (v.ravel() for v in np.meshgrid(a, b))
    order = np.argsort(np.hypot(A, B), kind="stable")
    return A[order], B[order]


def _cover_table():
    """every look count in one table for the compiled vote: (starts, across shares, up shares)"""
    start, ta, tb = [0], [], []
    for nt in range(1, SOFT_MOST + 1):
        for nk in range(1, SOFT_MOST + 1):
            A, B = _cover_looks(nt, nk)
            ta.extend(A.tolist())
            tb.extend(B.tolist())
            start.append(len(ta))
    return np.asarray(start, np.int64), np.asarray(ta, np.float64), np.asarray(tb, np.float64)


def _place_numbers(w, rc, box, own):
    """_placed's numbers for the compiled votes (fastloops._unit_back); None for Bend (NumPy only)"""
    edge = w["edge"]
    if edge == "bend":
        return None
    from notes.recolour import BOUNCES, WRAPS, whole_shares
    f = rc.get("frame")
    turned = bool(f and f[1])
    t0, t1, k0, k1 = own if turned else box
    (a0, a1), (b0, b1) = whole_shares(rc) if turned else ((0.0, 1.0), (0.0, 1.0))
    fp = np.array([0 if edge == "escape" else 2 if edge in WRAPS else 1, turned, a0, a1 - a0, b0,
                   b1 - b0, b1 > b0, f[1] if turned else 1, f[2] if turned else 1, t0, max(t1 - t0, 1.0), k0,
                   k1 - k0, k1 > k0], np.float64)
    if edge in WRAPS:  # Repeat: repeat_of's ends; bounce: 2.0, bounce2: 3.0 (with its lines)
        rows = w["rows"]
        if not len(rows.keys):
            return None
        rep = w.get("rep")
        if edge in BOUNCES:  # + the lowest / highest key line
            if rep is None:
                rep = rows.bounce_of(None, None, edge == "bounce2")
            aw, bw = rep[:2]
            more = [[float(rep[2]), float(rep[3])]]
        else:
            aw, bw = (rows.a, rows.bw) if rep is None else rep[:2]
            more = [[rep[2]]] if rep is not None and rep[2] is not None else []
        fp = np.concatenate([fp, [{"bounce": 2.0, "bounce2": 3.0}.get(edge, 1.0), float(len(rows.keys))],
                             np.asarray(rows.keys, np.float64),
                             np.asarray(aw, np.float64), np.asarray(bw, np.float64)] + more)
    return fp


_COVER_LOOKS = _cover_table()


def found(w, a, at, idx, x, y, rc, box, own, now, kept=None):
    """notes idx at spots (x, y) -> each takes its colour from under map a: nearest note, or Smooth's vote (user
    2026-11-09); live and let go must match"""
    from notes.recolour import _sorted_notes, nearest
    s100 = w["lq"]["strength"] / 100
    ox = oy = None
    ends = None
    il = None  # exact fetches, interleaved as warp_soft takes them, or None
    if w.get("exact") is not None:  # Warp: each spot's exact fetch (warp.exact_offsets)
        from notes.warp import exact_offsets, exact3_offsets
        if w.get("soft") and len(idx):
            # Smooth: the arrows' ends fetch exactly too (from the map they made slivers). Not Bend with the outline:
            # arrows of its own. Live and let go take the same path, whatever the count.
            if w["edge"] != "bend":
                got = _soft_fused(w, a, at, idx, x, y, rc, box, own, now, kept, s100)
                if got is not None:
                    return got
            arrows = _arrows(w, at, idx, x, y, rc, box, own)
            tx, ty, kx, ky = arrows[:4]
            if w["edge"] != "bend":
                il = exact3_offsets(w["exact"], a, x, y, tx, ty, kx, ky)
            else:
                X, Y = np.empty(3 * len(x)), np.empty(3 * len(x))
                X[0::3], Y[0::3] = x, y
                np.add(x, tx, out=X[1::3])
                np.add(y, ty, out=Y[1::3])
                np.add(x, kx, out=X[2::3])
                np.add(y, ky, out=Y[2::3])
                il = exact_offsets(w["exact"], a, X, Y)
            ox, oy = il[0][0::3], il[1][0::3]
            ends = arrows + ((il[0][1::3], il[1][1::3]), (il[0][2::3], il[1][2::3]))
        else:
            ox, oy = exact_offsets(w["exact"], a, x, y)
    fp = _place_numbers(w, rc, box, own) if len(idx) else None
    fast = compiled("warp_soft") if fp is not None else None
    if fast:  # compiled pick, note by note: same sums as below (files/fastloops.warp_soft); user 2026-11-09: heavy work
        # compiled
        kept = kept or _sorted_notes(at)
        to = np.ascontiguousarray
        _, _, o, _, ms, keys, first, last, line, base, top, gap = kept
        bx, by = _unit(w, np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), rc, box, own)
        kx, ky = (bx[2] - bx[0]) * 0.5, (by[2] - by[0]) * 0.5
        c = np.array([bx[1] - bx[0], by[1] - by[0], kx, ky, np.hypot(kx, ky) * 2, s100, SOFT_SQUASHED, SOFT_REACH,
                      0.0 if w.get("soft") else 1.0, 0.0 if ends is None else 1.0], np.float64)
        out = np.empty(len(idx), np.int64)
        none = np.zeros(0)
        ox_c, oy_c = il if il is not None else (ox, oy)  # interleaved: middle, then the two arrow ends, per spot
        fast.warp_soft(to(at, np.int64), to(idx, np.int64), to(x, np.float64), to(y, np.float64),
                       to(ox_c, np.float64) if ox_c is not None else none, to(oy_c, np.float64) if oy_c is not None else none,
                       to(a, np.float64), c, fp, np.asarray(_RING, np.float64), *_COVER_LOOKS, to(keys, np.int64), to(first, np.int64),
                       to(last, np.int64), to(line, np.float64), to(ms, np.float64), to(o, np.int64), float(base),
                       float(top), float(gap), to(now, np.int64), out)
        return out
    d = sample(a, x, y) * s100
    if ox is not None:
        got = ~np.isnan(ox)
        d[got, 0], d[got, 1] = ox[got], oy[got]
    sx, sy = x + d[:, 0], y + d[:, 1]
    mid, key = _placed(w, sx, sy, rc, box, own)
    if not w.get("soft") or not len(idx):
        return nearest(at, mid, key, own=False, kept=kept)
    kept = kept or _sorted_notes(at)
    now = np.asarray(now)
    tx, ty, kx, ky, h = (ends or _arrows(w, at, idx, x, y, rc, box, own))[:5]
    if ends is not None:
        m1, k1 = _fetched(w, a, x + tx, y + ty, rc, box, own, ends[5])
        m3, k3 = _fetched(w, a, x + kx, y + ky, rc, box, own, ends[6])
    else:
        m1, k1 = _fetched(w, a, x + tx, y + ty, rc, box, own)
        m3, k3 = _fetched(w, a, x + kx, y + ky, rc, box, own)
    vt = np.stack([m1 - mid, k1 - key], 1) * 2  # along the note, in ticks / keys
    vk = np.stack([m3 - mid, k3 - key], 1) * 2
    # in notes' worth (time / note length); a slant alone is not squashed (spread looks gave noise)
    ut, uk = vt[:, 0] / (2 * h), vt[:, 1]
    wt, wk = vk[:, 0] / (2 * h), vk[:, 1]
    area = np.abs(ut * wk - uk * wt)
    # arrow lengths in notes' worth; sqrt, not hypot (same bits as the compiled twin)
    rt, rk = np.sqrt(ut * ut + uk * uk), np.sqrt(wt * wt + wk * wk)
    out = np.empty(len(idx), np.int64)
    flat = area <= SOFT_SQUASHED
    # stretched: reach grows from 0 (a key tall or less) to SOFT_REACH keys (a key twice as tall or more)
    grow = np.clip(1.0 / np.sqrt(np.maximum(area, 1e-12)) - 1.0, 0.0, 1.0)
    f = np.flatnonzero(flat & (grow < 0.05))
    if len(f):
        out[f] = nearest(at, mid[f], key[f], own=False, kept=kept)
    f = np.flatnonzero(flat & (grow >= 0.05))
    if len(f):
        one = np.hypot(kx, ky) * 2  # one key's height in the box (per note with Bend)
        r = (one[f] if np.ndim(one) else one) * SOFT_REACH * grow[f]
        out[f] = _round_vote(w, at, kept, sx[f], sy[f], r, rc, box, own, now)
    q = np.flatnonzero(~flat)
    if len(q):
        nt = np.clip(np.ceil(rt[q]), 1, SOFT_MOST).astype(np.int64)
        nk = np.clip(np.ceil(rk[q]), 1, SOFT_MOST).astype(np.int64)
        for a_ in range(1, SOFT_MOST + 1):
            for b_ in range(1, SOFT_MOST + 1):
                g = q[(nt == a_) & (nk == b_)]
                if len(g):
                    out[g] = _covered(at, kept, mid[g], key[g], vt[g], vk[g], a_, b_, now)
    return out


def _soft_fused(w, a, at, idx, x, y, rc, box, own, now, kept, s100):
    """Warp's Edges: Smooth in one compiled pass (found()'s way); no per-spot lists (~180 MB a move at 2 M notes). None
    without the compiled loop."""
    from notes.recolour import _sorted_notes
    from notes.warp import _kind, _near_cells, STEPS, LAZY
    fp = _place_numbers(w, rc, box, own)
    fast = compiled("warp_soft2") if fp is not None else None
    if not fast:
        return None
    kept = kept or _sorted_notes(at)
    to = np.ascontiguousarray
    _, _, o, _, ms, keys, first, last, line, base, top, gap = kept
    P, smooth, fold, L = w["exact"]
    X, Y = L or (None, None)
    bx, by = _unit(w, np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), rc, box, own)
    kx, ky = (bx[2] - bx[0]) * 0.5, (by[2] - by[0]) * 0.5
    c = np.array([bx[1] - bx[0], by[1] - by[0], kx, ky, np.hypot(kx, ky) * 2, s100, SOFT_SQUASHED, SOFT_REACH, 0.0,
                  1.0], np.float64)
    near = _near_cells(fold, a.shape[0], a.shape[1])
    out = np.empty(len(idx), np.int64)
    fast.warp_soft2(to(at, np.int64), to(idx, np.int64), to(x, np.float64), to(y, np.float64), to(a, np.float64), c,
                    fp, np.asarray(_RING, np.float64), *_COVER_LOOKS, to(keys, np.int64), to(first, np.int64),
                    to(last, np.int64), to(line, np.float64), to(ms, np.float64), to(o, np.int64), float(base),
                    float(top), float(gap), to(now, np.int64), to(P, np.float64), _kind(smooth),
                    to(X, np.float64) if X is not None else np.zeros(0),
                    to(Y, np.float64) if Y is not None else np.zeros(0),
                    near.ravel() if near is not None else np.zeros(0, np.uint8), STEPS, LAZY, out)
    return out


def _round_vote(w, at, kept, sx, sy, r, rc, box, own, now):
    """Edges: Smooth on a stretched spot: the looks in a round patch vote, nearer ones weighing more, so a stripe's
    staircase comes out as a slant. The middle + outer ring first: all one colour = done (user 2026-11-09: "quite
    laggy"). Live and let go share this path."""
    from notes.recolour import nearest
    n = len(sx)
    ring = np.asarray(_RING, np.float64)
    r = np.broadcast_to(np.asarray(r, np.float64), (n,))[:, None]

    def looks(rows, which):
        L = ring[which]
        mid, key = _placed(w, (sx[rows, None] + L[:, 0] * r[rows]).ravel(),
                           (sy[rows, None] + L[:, 1] * r[rows]).ravel(), rc, box, own)
        return nearest(at, mid, key, own=False, kept=kept).reshape(len(rows), len(L))
    outer = np.r_[0, 7:len(ring)]
    first = looks(np.arange(n), outer)
    c = now[first]
    mixed = np.flatnonzero((c != c[:, :1]).any(1))
    out = first[:, 0].copy()
    if not len(mixed):
        return out
    got = np.empty((len(mixed), len(ring)), np.int64)
    got[:, outer] = first[mixed]
    got[:, 1:7] = looks(mixed, slice(1, 7))
    n = len(mixed)
    col = now[got]
    K = int(col.max()) + 1
    rows = np.arange(n)[:, None] * K
    score = np.bincount((rows + col).ravel(), weights=np.broadcast_to(ring[:, 2], col.shape).ravel(),
                        minlength=n * K).reshape(n, K)
    score[np.arange(n), col[:, 0]] += 1e-6  # a tie: the middle's colour
    best = np.argmax(score, 1)
    pos = np.argmax(col == best[:, None], 1)  # the first look with that colour (nearest the middle)
    out[mixed] = got[np.arange(n), pos]
    return out


def _covered(at, kept, mid, key, vt, vk, nt, nk, now):
    """Edges: Smooth on a squashed spot: nt x nk looks over the covered area vote; most common colour wins, a tie to the
    one nearest the middle."""
    from notes.recolour import nearest
    A, B = _cover_looks(nt, nk)
    n, s = len(mid), len(A)
    pm = mid[:, None] + A[None] * vt[:, None, 0] + B[None] * vk[:, None, 0]
    pk = key[:, None] + A[None] * vt[:, None, 1] + B[None] * vk[:, None, 1]
    got = nearest(at, pm.ravel(), pk.ravel(), own=False, kept=kept).reshape(n, s)
    if s == 1:
        return got[:, 0]
    col = now[got]  # colours are small whole numbers (bincount)
    K = int(col.max()) + 1
    rows = np.arange(n)[:, None] * K
    count = np.bincount((rows + col).ravel(), minlength=n * K).reshape(n, K)
    first = np.zeros((n, K), np.int64)
    for j in range(s - 1, -1, -1):  # backwards, so each colour's first look is written last
        first[np.arange(n), col[:, j]] = j
    best = np.argmax(count * (s + 1) - first, 1)  # most common colour; a tie: nearest the middle
    return got[np.arange(n), first[np.arange(n), best]]


def liquify_from(at, rc, box, own, colours=None):
    """(places in at, middle in ticks, key) of the notes rc's Liquify moves; unmoved notes left out."""
    lq = full(clean_liquify(rc.get("liquify")))
    a = map_of(lq)
    w = _where(at, rc, box, own, colours=colours)
    idx = np.flatnonzero(touched(a, *to_map(w["x"], w["y"], span_of(lq))))
    mid, key = _fetched(w, a, w["x"][idx], w["y"][idx], rc, box, own)
    return idx, mid, key


def _taken(now, idx, src, pals, rc):
    """Colours idx take from the found notes src: theirs, or with 2+ colour sets the same place in the note's block
    (Stir's "stay")."""
    if len(pals) < 2:
        return now[src]
    from notes.recolour import MOST
    per = rc.get("most", MOST)
    pool = np.concatenate(pals)
    o = np.argsort(pool, kind="stable")
    want = now[idx] // per * per + now[src] % per
    i = o[np.clip(np.searchsorted(pool[o], want), 0, len(pool) - 1)]
    return np.where(pool[i] == want, want, now[src])


def _apart(notes, low, new, pals, pick):
    """New colours with notes sounding together on a key kept apart per colour set (recolour.kept_apart); new may be
    changed."""
    from notes.recolour import kept_apart
    if len(pals) < 2:
        return kept_apart(notes, low, new, pals[0], pick) if len(pals[0]) >= 2 else new
    pool = np.concatenate(pals)
    set_of = np.repeat(np.arange(len(pals)), [len(p) for p in pals])
    o = np.argsort(pool, kind="stable")
    mine = set_of[o[np.clip(np.searchsorted(pool[o], new), 0, len(pool) - 1)]]
    for s, p in enumerate(pals):
        m = np.flatnonzero(mine == s)
        if len(p) >= 2 and len(m):
            new[m] = kept_apart(notes[m], low[m], new[m], p, pick[m])
    return new


def shown_places(notes, at, rc):
    """Places the map acts on: where notes show, not their gate-flipped places (user 2026-11-07: a gate-flipped shape
    bent on the wrong side)."""
    if not rc.get("_gate"):
        return at
    from notes.recolour import box_of, places_of
    return places_of(notes, rc, False, box_of(notes))


def liquified(notes, at, low, now, rc, which, pals, pick, box, own, laps=None):
    """Colours after rc's Liquify (recolour.stirred's way); now as it is when hidden or nothing pushed. Live must match
    this."""
    from notes.recolour import carry, leaders, nearest
    lq = clean_liquify(rc.get("liquify"))
    if not lq or not lq.get("map") or lq.get("on") is False or not len(at) or not lq.get("strength", 100.0):
        return now
    lv = _LIVE_KEPT.get("live")
    lv = lv() if lv is not None and laps is None else None  # Live keeps no laps: carried ones are worked out whole.
    if lv is not None:  # Live already worked these colours out for this stroke.
        got = lv.done_colours(notes, at, now, rc, box, own, map_of(full(lq)))
        if got is not None:
            return got
    shown = shown_places(notes, at, rc)
    idx, mid, key = liquify_from(shown, rc, box, own, now)
    if not len(idx):
        return now
    # own=False: spots are only some notes'; an unmoved spot finds its own note anyway.
    src = nearest(shown, mid, key, own=False)
    new = np.array(now)
    new[idx] = _taken(now, idx, src, pals, rc)
    lead = leaders(at, rc["by"]) if rc.get("by") else None
    if lead is not None:
        new = new[lead]
    carry(laps, src, idx, lead)
    return _apart(notes, low, new, pals, pick)


_LIVE_KEPT = {}  # "got": (weak refs to notes, at, now), key, parts of the last shape brushed


def _forget_live(_ref=None):
    _LIVE_KEPT.clear()


def _live_key(rc, box, own, grid):
    """Key for Live's kept parts: the rule (not its map, frozen mask or grid), the boxes, own and the grid shape."""
    lq = {k: v for k, v in (rc.get("liquify") or {}).items() if k not in ("map", "frozen", "grid")}
    rest = {k: v for k, v in rc.items() if k != "liquify"}
    return json.dumps([rest, lq], sort_keys=True, default=repr), repr(box), repr(own), tuple(grid)


class Live:
    """Brush stroke colours while dragging: liquified's result, worked out only where the map changed (user 2026-11-07).
    Groups and whole bursts round a change follow (kept_apart looks at nothing else), so it equals liquified."""

    def __init__(self, notes, at, low, now, rc, which, pals, pick, box, own, a, exact=None):
        self.notes, self.at, self.low, self.now, self.rc = notes, at, low, now, rc
        self.pals, self.pick, self.box, self.own = pals, pick, box, own
        # kept for the next stroke too (a press on 7.7 M notes took ~1 s)
        key = _live_key(rc, box, own, a.shape[:2])
        got = _LIVE_KEPT.get("got")
        if got is None or any(r() is not x for r, x in zip(got[0], (notes, at, now))) or got[1] != key:
            got = None
            parts = self._parts(notes, at, now, rc, box, own, a.shape[:2])
            try:
                _LIVE_KEPT["got"] = (tuple(weakref.ref(x, _forget_live) for x in (notes, at, now)), key, parts)
            except TypeError:  # a view can't be linked weakly: not kept
                _LIVE_KEPT.clear()
        else:
            parts = got[2]
        self.__dict__.update(parts)
        # Warp drag: own copy of w (the kept parts are shared with the next stroke)
        self.w = dict(self.w, exact=exact)
        self.at_in, self.key = at, key
        self.out = np.array(now)  # colours as brushed so far; let go returns these
        _LIVE_KEPT["live"] = weakref.ref(self)
        self.a = np.zeros_like(a)
        self.F = np.array(now)  # colours taken, before groups / kept_apart
        self.P = self.F if self.lead is None else self.F[self.lead]
        self.ever = np.zeros(len(self.at), bool)
        self.zero = True
        self.update(a, exact)

    @classmethod
    def _parts(cls, notes, at, now, rc, box, own, grid):
        """Live's parts that stay the same while brushing and between strokes on the same notes."""
        from notes.recolour import _sorted_notes, leaders
        p = {}
        groups_at, at = at, shown_places(notes, at, rc)  # groups by the places, the map by where notes show
        p["at"] = at
        p["w"] = _where(at, rc, box, own, colours=now)
        lq = p["w"]["lq"]
        p["off"] = lq.get("on") is False or not lq.get("strength") or not len(at)
        # kept contiguous: nearest copies a non-contiguous key column at each update (~4 ms at 3 M notes)
        p["kept"] = tuple(np.ascontiguousarray(v) if isinstance(v, np.ndarray) else v
                          for v in _sorted_notes(at)) if len(at) else None
        lead = p["lead"] = leaders(groups_at, rc["by"]) if rc.get("by") and len(at) else None
        if lead is not None:
            p["by_lead"] = np.argsort(lead, kind="stable")
            p["lead_sorted"] = lead[p["by_lead"]]
        gy, gx = grid
        cx = np.minimum((np.clip(p["w"]["x"], 0.0, 1.0) * (gx - 1)).astype(np.int64), gx - 2)
        cy = np.minimum((np.clip(p["w"]["y"], 0.0, 1.0) * (gy - 1)).astype(np.int64), gy - 2)
        from files.speed import key_sort
        p["cell_of"] = cy * (gx - 1) + cx  # each note's cell, as touched() counts it
        p["every_note"] = np.arange(len(cy), dtype=np.int64)
        p["cells"] = cells = key_sort(cy, cx) if len(cy) else np.zeros(0, np.int64)
        p["cx"] = cx[cells]
        p["row_at"] = np.searchsorted(cy[cells], np.arange(gy))  # each cell row's first place in cells
        p["bursts"] = cls._bursts(notes)
        p["grid"] = (gy, gx)
        # notes whose group colour differs from theirs; they change once anything is pushed
        p["base"] = np.flatnonzero(now[lead] != now) if lead is not None else np.zeros(0, np.int64)
        return p

    @staticmethod
    def _spread(first, size):
        """The places first[i] .. first[i] + size[i] - 1 of every i, one after another."""
        return np.repeat(first - np.cumsum(size) + size, size) + np.arange(int(size.sum()))

    @staticmethod
    def _bursts(notes):
        """Bursts of overlapping notes on a key: (burst of each note, first place, size, key/start order), or None."""
        from files.speed import key_sort
        if len(notes) < 2:
            return None
        s, e, k = (np.asarray(notes[:, c], np.int64) for c in (0, 1, 2))
        o = key_sort(k, s)
        ks, ss, es = k[o], s[o], e[o]
        reach = np.maximum.accumulate(es + ks * (1 << 40))
        over = np.zeros(len(o), bool)
        over[1:] = (ss[1:] + ks[1:] * (1 << 40) < reach[:-1]) & (ks[1:] == ks[:-1])
        if not over.any():
            return None
        burst = np.cumsum(~over) - 1
        of = np.empty(len(o), np.int64)
        of[o] = burst
        return of, np.flatnonzero(~over), np.bincount(burst), o

    def update(self, a, exact=None):
        """Map is now: (notes whose colour may have changed, their colours), or None. exact: Warp drag's solver for this
        map."""
        self.w["exact"] = exact
        got = self._update(a)
        if got is not None:
            self.out[got[0]] = got[1]
        return got

    def done_colours(self, notes, at, now, rc, box, own, a):
        """This stroke's liquified result for these notes and map, else None (a let go on 7.7 M notes took ~0.4 s to
        redo)."""
        if (self.off or self.notes is not notes or self.at_in is not at or self.now is not now
                or a.shape != self.a.shape or self.key != _live_key(rc, box, own, a.shape[:2])
                or not np.array_equal(a, self.a)):
            return None
        return self.out.copy()

    def _update(self, a):
        if self.off:
            self.a = a
            return None
        diff = (a != self.a).any(2)
        self.a = a
        if not diff.any():
            return None
        A = self._changed(a, diff)
        zero = not a.any()
        if zero:  # nothing pushed: every note back to its colour before the Liquify
            if self.zero:
                return None
            self.zero = True
            B = np.flatnonzero(self.ever)
            self.ever[:] = False
            return B, self.now[B]
        if self.zero:
            self.zero = False
            A = np.union1d(A, self.base)
        if not len(A):
            return None
        B = A
        if self.bursts is not None:  # whole bursts: kept_apart changes their colours
            of, first, size, o = self.bursts
            mark = np.zeros(len(first), bool)  # np.unique(of[A]) without the sort
            mark[of[A]] = True
            b = np.flatnonzero(mark)
            B = o[self._spread(first[b], size[b])]
        if self.bursts is None:  # no overlaps: kept_apart changes nothing
            new = self.P[B]
        else:
            new = _apart(self.notes[B], self.low[B], self.P[B].copy(), self.pals, self.pick[B])
        self.ever[B] = True
        return B, new

    def _changed(self, a, diff):
        """Notes whose colour before kept_apart changed since the map changed at diff's grid points; updates F and P."""
        gy, gx = self.grid
        none = np.zeros(0, np.int64)
        rows, cols = np.flatnonzero(diff.any(1)), np.flatnonzero(diff.any(0))
        # a cell reads its 4 corners; separate changes (a mirrored Warp drag's twins) get a box each
        boxes = [(r0, r1, c0, c1) for r0, r1 in _runs(rows) for c0, c1 in _runs(cols)
                 if diff[r0:r1 + 1, c0:c1 + 1].any()]
        spans = [(max(r0 - 1, 0), min(r1, gy - 2), max(c0 - 1, 0), min(c1, gx - 2)) for r0, r1, c0, c1 in boxes]
        reach = np.zeros((gy - 1, gx - 1), bool)
        for j0, j1, i0, i1 in spans:
            reach[j0:j1 + 1, i0:i1 + 1] = True
        every = bool(reach.all())  # every cell changed (4-way mirrored Warp drag): all notes, no lists
        if every:
            D = self.every_note
        else:
            parts = []
            for j0, j1, i0, i1 in spans:
                for j in range(j0, j1 + 1):
                    lo, hi = int(self.row_at[j]), int(self.row_at[j + 1]) if j + 1 < gy else len(self.cells)
                    c = self.cx[lo:hi]
                    parts.append(self.cells[lo + int(np.searchsorted(c, i0)):
                                            lo + int(np.searchsorted(c, i1, "right"))])
            D = np.concatenate(parts) if parts else none
            if len(boxes) > 1:  # boxes may overlap: mark each note once, then read in order
                mark = np.zeros(len(self.at), bool)
                mark[D] = True
                D = np.flatnonzero(mark)
        if not len(D):
            return none
        X, Y = (self.w["x"], self.w["y"]) if every else (self.w["x"][D], self.w["y"][D])
        if a.shape[:2] == (gy, gx):  # cells kept from _parts: touched's sums, no gathers
            nz = (a != 0).any(2)
            cell = (nz[:-1, :-1] | nz[1:, :-1] | nz[:-1, 1:] | nz[1:, 1:]).ravel()
            hot = cell[self.cell_of if every else self.cell_of[D]]
        else:
            hot = touched(a, X, Y)
        if hot.all():  # every note in a pushed cell: none keeps its colour
            src = found(self.w, a, self.at, D, X, Y, self.rc, self.box, self.own, self.now, self.kept)
            got = _taken(self.now, D, src, self.pals, self.rc)
        else:
            got = self.now[D]
            if hot.any():
                H = D[hot]
                src = found(self.w, a, self.at, H, X[hot], Y[hot], self.rc, self.box, self.own, self.now, self.kept)
                got[hot] = _taken(self.now, H, src, self.pals, self.rc)
        if every:
            D = np.flatnonzero(got != self.F)
            if not len(D):
                return none
            self.F[D] = got[D]
        else:
            moved = got != self.F[D]
            D = D[moved]
            if not len(D):
                return none
            self.F[D] = got[moved]
        if self.lead is None:
            return D
        heads = D[self.lead[D] == D]  # a group's colour is its first note's: only first notes count
        if not len(heads):
            return none
        lo = np.searchsorted(self.lead_sorted, heads)
        hi = np.searchsorted(self.lead_sorted, heads, "right")
        A = self.by_lead[self._spread(lo, hi - lo)]
        self.P[A] = self.F[self.lead[A]]
        return A


def blend(x, y, f):
    """Liquify between two ends at step f (0 = x, 1 = y; None = nothing pushed): maps blended; None when nothing pushed
    remains."""
    x, y = clean_liquify(x), clean_liquify(y)
    if not x and not y:
        return None
    near = (x if f < 0.5 else y) or x or y
    if x and y and (x.get("moves") == "shape") != (y.get("moves") == "shape"):
        # Shape maps (where points go) and Colours maps (where colours come from) never mix: the other kind counts as
        # nothing pushed.
        if near is x:
            y = None
        else:
            x = None
    if x and y and span_of(x) != span_of(y):  # maps with different spans: the nearer end's, whole
        return near
    g = near["grid"]
    gx, gy = g
    jj, ii = np.mgrid[0:gy, 0:gx]
    u, v = ii / (gx - 1), jj / (gy - 1)

    def on_grid(d):
        if not d:
            return np.zeros((gy, gx, 2))
        a = map_of(d)
        return a if d["grid"] == g else sample(a, u, v)
    # a hidden or 0 % end bends nothing: counts as unpushed, else its bends showed halfway
    def shows(d):
        return d if d and d.get("on") is not False and d.get("strength", DEFAULTS["strength"]) != 0 else None
    xs, ys = shows(x), shows(y)
    if xs or ys:
        x, y = xs, ys
    a = on_grid(x) * (1 - f) + on_grid(y) * f
    sx = (x or y).get("strength", DEFAULTS["strength"])
    sy = (y or x).get("strength", DEFAULTS["strength"])
    # freeze mask: the nearer end's
    return with_arrays(dict(near, strength=sx + (sy - sx) * f), a, mask_of(near))


# ---- brushes ----

def weight(q, density):
    """Brush strength at q = distance / radius: full to the density % hard part, then smooth fade to 0 at the rim."""
    hard = min(max(density / 100.0, 0.0), 1.0)
    q = np.asarray(q, np.float64)
    if hard >= 1.0:
        return (q <= 1.0).astype(np.float64)
    f = np.clip((q - hard) / (1.0 - hard), 0.0, 1.0)
    return np.where(q <= 1.0, 1.0 - f * f * (3 - 2 * f), 0.0)


def _reach(shape, c, r, J):
    """Grid slices a brush of radius r px at c can touch, or None."""
    gy, gx = shape[:2]
    ex = r * float(np.hypot(J[0][0], J[0][1]))
    ey = r * float(np.hypot(J[1][0], J[1][1]))
    i0, i1 = int(np.floor((c[0] - ex) * (gx - 1))), int(np.ceil((c[0] + ex) * (gx - 1)))
    j0, j1 = int(np.floor((c[1] - ey) * (gy - 1))), int(np.ceil((c[1] + ey) * (gy - 1)))
    i0, j0 = max(i0, 0), max(j0, 0)
    i1, j1 = min(i1, gx - 1), min(j1, gy - 1)
    if i0 > i1 or j0 > j1:
        return None
    return slice(j0, j1 + 1), slice(i0, i1 + 1)


def _under(shape, c, r, J, density):
    """Grid points under the brush: (rows, cols, strength, spot x/y, offsets in box units and px), or None."""
    gy, gx = shape[:2]
    got = _reach(shape, c, r, J)
    if got is None:
        return None
    rs, cs = got
    jj, ii = np.mgrid[rs, cs]
    px, py = ii / (gx - 1), jj / (gy - 1)
    ux, uy = px - c[0], py - c[1]
    try:
        Ji = np.linalg.inv(J)
    except np.linalg.LinAlgError:
        return None
    sx, sy = Ji[0, 0] * ux + Ji[0, 1] * uy, Ji[1, 0] * ux + Ji[1, 1] * uy
    w = weight(np.hypot(sx, sy) / max(r, 1e-9), density)
    return rs, cs, w, px, py, ux, uy, sx, sy


def mask_dab(m, c, r, J, pressure=50.0, density=50.0, freeze=True):
    """Freeze mask m after one Freeze / Thaw dab, as a new array; pressure: % a dab adds or takes away."""
    m = np.array(m, np.float64)
    got = _under(m.shape, c, r, np.asarray(J, np.float64), density)
    if got is None:
        return m
    rs, cs, w = got[:3]
    k = w * min(max(pressure / 100.0, 0.0), 1.0)
    old = m[rs, cs]
    m[rs, cs] = old + (1.0 - old) * k if freeze else old * (1.0 - k)
    return m


def dab(a, tool, c, r, J, pressure=50.0, density=50.0, vec=(0.0, 0.0), turn=1, frozen=None):
    """Map a after one brush dab (new array). tool: TOOLS; c: brush middle (box units); r: radius (px); J: px-to-box
    matrix; pressure, density: %; vec: mouse move px (Push); turn: +1 / -1 (twirl way); frozen: freeze mask or None."""
    a = np.array(a, np.float64)
    J = np.asarray(J, np.float64)
    got = _under(a.shape, c, r, J, density)
    if got is None:
        return a
    rs, cs, w, px, py, ux, uy, sx, sy = got
    if frozen is not None:
        w = w * (1.0 - np.clip(frozen[rs, cs], 0.0, 1.0))
    if not w.any():
        return a
    p = pressure / 100.0
    old = a[rs, cs]
    if tool == "restore":
        a[rs, cs] = old * (1.0 - (w * min(0.25 * p, 1.0))[..., None])
        return a
    if tool == "smooth":
        pad = np.pad(a, ((1, 1), (1, 1), (0, 0)), mode="edge")
        blur = sum(pad[rs.start + dj:rs.stop + dj, cs.start + di:cs.stop + di] for dj in (0, 1, 2) for di in (0, 1, 2)) / 9
        a[rs, cs] = old + (blur - old) * (w * min(0.5 * p, 1.0))[..., None]
        return a
    if tool == "push":
        vx = J[0, 0] * vec[0] + J[0, 1] * vec[1]
        vy = J[1, 0] * vec[0] + J[1, 1] * vec[1]
        k = w * min(p * 1.0, 1.0)
        qx, qy = px - k * vx, py - k * vy
    elif tool == "twirl":
        ang = turn * w * 0.12 * p  # radians a dab, most in the middle
        ca, sa = np.cos(ang), np.sin(ang)
        rx, ry = sx * ca - sy * sa, sx * sa + sy * ca  # turned on screen so the brush stays round
        qx = c[0] + J[0, 0] * rx + J[0, 1] * ry
        qy = c[1] + J[1, 0] * rx + J[1, 1] * ry
    elif tool in ("pinch", "bulge"):
        f = w * 0.06 * p
        f = 1.0 - f if tool == "bulge" else 1.0 + f  # bulge: each spot looks inward
        qx, qy = c[0] + ux * f, c[1] + uy * f
    else:
        return a
    d = sample(a, qx, qy)  # old map at the moved spot (a changes only below)
    a[rs, cs, 0] = qx + d[..., 0] - px
    a[rs, cs, 1] = qy + d[..., 1] - py
    return a


# ---- the Shape brush: a "where each point goes" map (PLAN.md Liquify Shape rebuild, user 2026-11-17: "what liquify
# does in common image editors reliably"). Point p shows at p + s x F(p); a dab moves the points under the brush now;
# between grid points: blended.

FOLD_SAFE = 0.5  # max move of a point per Push step (share of the brush slope): no folds
MOST_SUBSTEPS = 32


def sample_fwd(a, x, y):
    """Where each point goes at (x, y) of the 0..1 span; past its edge nothing moves. The edge itself never moves: a
    stroke reaching it grows the map first (roll_liquify.liquify_grow)."""
    return np.asarray(sample(a, np.asarray(x, np.float64), np.asarray(y, np.float64)), np.float64)


def _seg_dist(ax, ay, bx, by):
    """Distance from (0, 0) to each segment (ax, ay) - (bx, by)."""
    ex, ey = bx - ax, by - ay
    ee = ex * ex + ey * ey
    t = np.clip(-(ax * ex + ay * ey) / np.where(ee > 1e-300, ee, 1.0), 0.0, 1.0)
    return np.hypot(ax + t * ex, ay + t * ey)


def long_lines(a, J, r, strength=100.0, scale=None):
    """Grid lines a push stretched past half a brush of radius r px: (rows a, cols a, rows b, cols b). Restore / Smooth
    count points under them (user 2026-11-17). Found once a stroke; Restore / Smooth only shorten lines, so that list
    stays valid."""
    gy, gx = a.shape[:2]
    J = np.asarray(J, np.float64)
    try:
        Ji = np.linalg.inv(J)
    except np.linalg.LinAlgError:
        z = np.zeros(0, np.int64)
        return z, z, z, z
    S = np.ones(2) if scale is None else np.asarray(scale, np.float64)
    s = strength / 100.0 if strength > 1e-6 else 1.0
    X = np.arange(gx)[None, :] / (gx - 1) + s * a[..., 0] / S[0]
    Y = np.arange(gy)[:, None] / (gy - 1) + s * a[..., 1] / S[1]
    SX, SY = Ji[0, 0] * X + Ji[0, 1] * Y, Ji[1, 0] * X + Ji[1, 1] * Y
    moved = (a[..., 0] != 0) | (a[..., 1] != 0)
    out = [[], [], [], []]
    for sa, sb, dj, di in (((slice(None), slice(None, -1)), (slice(None), slice(1, None)), 0, 1),
                           ((slice(None, -1), slice(None)), (slice(1, None), slice(None)), 1, 0)):
        dx, dy = SX[sb] - SX[sa], SY[sb] - SY[sa]
        jj, ii = np.nonzero((dx * dx + dy * dy > (0.5 * r) ** 2) & (moved[sa] | moved[sb]))
        for k, v in enumerate((jj, ii, jj + dj, ii + di)):
            out[k].append(v)
    return tuple(np.concatenate(v).astype(np.int64) for v in out)


def _fwd_points(a, c, r, J, Ji, s, S, more=(0.0, 0.0), lines=None):
    """Grid points a brush at c may touch: (rows, cols, screen px from its middle); only where they show (user
    2026-11-17)."""
    gy, gx = a.shape[:2]
    hx, hy = 1.0 / (gx - 1), 1.0 / (gy - 1)
    ex = r * float(np.hypot(J[0, 0], J[0, 1])) + abs(more[0])
    ey = r * float(np.hypot(J[1, 0], J[1, 1])) + abs(more[1])
    i0, i1 = max(int(np.floor((c[0] - ex) * (gx - 1))), 0), min(int(np.ceil((c[0] + ex) * (gx - 1))), gx - 1)
    j0, j1 = max(int(np.floor((c[1] - ey) * (gy - 1))), 0), min(int(np.ceil((c[1] + ey) * (gy - 1))), gy - 1)
    base = (np.arange(j0, j1 + 1)[:, None] * gx + np.arange(i0, i1 + 1)[None, :]).ravel() \
        if i0 <= i1 and j0 <= j1 else np.zeros(0, np.int64)
    moved = np.flatnonzero((a[..., 0] != 0) | (a[..., 1] != 0))
    mj, mi = np.divmod(moved, gx)

    def screen(j, i):
        ux = i * hx + s * a[j, i, 0] / S[0] - c[0]
        uy = j * hy + s * a[j, i, 1] / S[1] - c[1]
        return Ji[0, 0] * ux + Ji[0, 1] * uy, Ji[1, 0] * ux + Ji[1, 1] * uy
    reach = r + float(np.hypot(*(Ji @ np.asarray(more, np.float64))))
    if len(moved):
        mx, my = screen(mj, mi)
        moved = moved[np.hypot(mx, my) <= reach]
    idx = np.union1d(base, moved)
    j, i = np.divmod(idx, gx)
    dx, dy = screen(j, i)
    d = np.hypot(dx, dy)
    if lines is not None and len(lines[0]):
        ja, ia, jb, ib = lines
        ax, ay = screen(ja, ia)
        bx, by = screen(jb, ib)
        e = _seg_dist(ax, ay, bx, by)
        ok = e <= reach
        if ok.any():
            add = np.concatenate((ja[ok] * gx + ia[ok], jb[ok] * gx + ib[ok]))
            idx = np.concatenate((idx, add))
            d = np.concatenate((d, e[ok], e[ok]))
            o = np.lexsort((d, idx))  # one entry per point, at its nearest.
            idx, d = idx[o], d[o]
            first = np.r_[True, idx[1:] != idx[:-1]]
            idx, d = idx[first], d[first]
            j, i = np.divmod(idx, gx)
    keep = d <= reach
    return j[keep], i[keep], d[keep]


def dab_fwd(a, tool, c, r, J, pressure=50.0, density=50.0, vec=(0.0, 0.0), turn=1, frozen=None, strength=100.0,
            scale=None, copy=True, lines=None, info=None):
    """One brush dab on Shape map a, forwards; returns a. copy False edits a in place; info["changed"] = map changed in
    saved steps, nothing to redo otherwise (user 2026-11-17)."""
    if info is not None:
        info["changed"] = False
    a = np.array(a, np.float64) if copy else a
    S = np.ones(2) if scale is None else np.asarray(scale, np.float64)
    J = np.asarray(J, np.float64)
    try:
        Ji = np.linalg.inv(J)
    except np.linalg.LinAlgError:
        return a
    s = strength / 100.0 if strength > 1e-6 else 1.0  # 0 % counts as 100 %.
    if tool not in ("push", "restore", "smooth", "twirl", "pinch", "bulge"):
        return a
    p = pressure / 100.0
    n = 1
    if tool == "push":  # Long Push moves split into steps: a steep edge never folds the map over.
        hard = min(max(density / 100.0, 0.0), 1.0)
        if hard < 1.0:
            slope = 1.5 / ((1.0 - hard) * max(r, 1e-9))
            n = int(min(MOST_SUBSTEPS, max(1, math.ceil(math.hypot(*vec) * min(p, 1.0) * slope / FOLD_SAFE))))
    v = J @ np.asarray(vec, np.float64) * min(p, 1.0) if tool == "push" else np.zeros(2)  # map units, whole dab.
    # Found once per dab, counting the whole Push move.
    if tool in ("restore", "smooth") and lines is None:
        lines = long_lines(a, J, r, strength, S)
    j, i, d = _fwd_points(a, c, r, J, Ji, s, S, more=tuple(v), lines=lines if tool in ("restore", "smooth") else None)
    if not len(j):
        return a
    gy, gx = a.shape[:2]
    px, py = i / (gx - 1), j / (gy - 1)
    free = 1.0 if frozen is None else 1.0 - np.clip(frozen[j, i], 0.0, 1.0)
    before = a[j, i].copy()

    def done():
        if info is not None:
            info["changed"] = bool((np.rint(a[j, i] * SCALE) != np.rint(before * SCALE)).any())
        return a
    if tool in ("restore", "smooth"):
        w = weight(d / max(r, 1e-9), density) * free
        on = w > 0
        if not on.any():
            return a
        j, i, w, before = j[on], i[on], w[on], before[on]
        old = before
        if tool == "restore":  # less than half a saved step left = zero.
            new = old * (1.0 - (w * min(0.25 * p, 1.0))[:, None])
            new[np.abs(new) < 0.5 / SCALE] = 0.0
            a[j, i] = new
        else:  # toward the 3 x 3 average round it; grid edge repeated.
            blur = sum(a[np.clip(j + dj, 0, gy - 1), np.clip(i + di, 0, gx - 1)]
                       for dj in (-1, 0, 1) for di in (-1, 0, 1)) / 9
            a[j, i] = old + (blur - old) * (w * min(0.5 * p, 1.0))[:, None]
        return done()
    step = v / n
    for _ in range(n):
        old = a[j, i]
        X, Y = px + s * old[:, 0] / S[0], py + s * old[:, 1] / S[1]  # where they show now, map units.
        ux, uy = X - c[0], Y - c[1]
        sx, sy = Ji[0, 0] * ux + Ji[0, 1] * uy, Ji[1, 0] * ux + Ji[1, 1] * uy
        w = weight(np.hypot(sx, sy) / max(r, 1e-9), density) * free
        on = w > 0  # rest keep their numbers: no round-off.
        if not on.any():
            return done()
        if tool == "push":
            NX, NY = X + w * step[0], Y + w * step[1]
        elif tool == "twirl":  # dab turns the colours by +ang, so points show turned by -ang.
            ang = -turn * w * 0.12 * p
            ca, sa = np.cos(ang), np.sin(ang)
            rx, ry = sx * ca - sy * sa, sx * sa + sy * ca  # turned on screen, so it stays round.
            NX = c[0] + J[0, 0] * rx + J[0, 1] * ry
            NY = c[1] + J[1, 0] * rx + J[1, 1] * ry
        else:  # Pinch divides by 1 + f; Bulge divides by 1 - f.
            f = w * 0.06 * p
            g = 1.0 / (1.0 + f) if tool == "pinch" else 1.0 / np.maximum(1.0 - f, 0.05)
            NX, NY = c[0] + ux * g, c[1] + uy * g
        a[j[on], i[on], 0] = ((NX - px) / s * S[0])[on]
        a[j[on], i[on], 1] = ((NY - py) / s * S[1])[on]
    return done()


def mask_dab_fwd(m, a, c, r, J, pressure=50.0, density=50.0, freeze=True, strength=100.0, scale=None):
    """mask_dab for a Shape map a: paints freeze mask m on the points showing under the brush; returns a new array."""
    m = np.array(m, np.float64)
    J = np.asarray(J, np.float64)
    try:
        Ji = np.linalg.inv(J)
    except np.linalg.LinAlgError:
        return m
    S = np.ones(2) if scale is None else np.asarray(scale, np.float64)
    s = strength / 100.0 if strength > 1e-6 else 1.0
    j, i, d = _fwd_points(a, c, r, J, Ji, s, S)
    if not len(j):
        return m
    k = weight(d / max(r, 1e-9), density) * min(max(pressure / 100.0, 0.0), 1.0)
    old = m[j, i]
    m[j, i] = old + (1.0 - old) * k if freeze else old * (1.0 - k)
    return m


def shown_mask(m, a, u, v, strength=100.0, scale=None):
    """Freeze mask m of Shape map a as it shows at spots (u, v), 0..1."""
    from notes.shape_bend import LiquifyBend
    S = np.ones(2) if scale is None else np.asarray(scale, np.float64)
    s = strength / 100.0 if strength > 1e-6 else 1.0
    b = LiquifyBend.from_map(np.asarray(a, np.float64) / S * s)
    shape = np.shape(u)
    x, y = b._from(np.ravel(np.asarray(u, np.float64)), np.ravel(np.asarray(v, np.float64)))
    return sample(np.asarray(m, np.float64)[..., None], x, y)[..., 0].reshape(shape)


def straight(a, b, spacing):
    """Dab spots from a to b (screen px) every spacing px; a left out."""
    n = max(1, int(np.ceil(np.hypot(b[0] - a[0], b[1] - a[1]) / max(spacing, 1e-9))))
    return [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(1, n + 1)]
