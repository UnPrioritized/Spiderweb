"""Recolour's Warp (user 2026-11-09, PLAN.md; like image editors' Warp): a grid of points over a shape's colours;
dragging a point bends the colours with it like rubber. Notes never move or change length; only which colour each
one has changes, like the Stir and the Liquify.

THE GRID (rc["warp"]): cols x rows cells over the shape's colour box (recolour.unit_xy's 0..1 box: flipped / turned
with the shape, a piece's whole's box), so (cols + 1) x (rows + 1) points, each one moved by an offset [dx, dy] in
that box. Cells across and up are set apart (Custom grid size, user 2026-11-09: long thin shapes). Saved as the
points, never baked (dragged again later; the colours under it can change and they bend the same way). Applied after
every stir, before the Liquify (user 2026-11-09: fixed order Stir -> Warp -> Liquify; "order added" = its own rework
later, planned-features.md).

Saved as {"cols": cells across, "rows": cells up, "pts": [[dx, dy], ...] row by row from the bottom left ((cols + 1)
x (rows + 1) of them), "smooth": False (only for Straight cells), "strength": % (only != 100), "on": False (only when
hidden), "edge": STIR_EDGES (only != "escape"), "edges": "smooth" (only for Colour edges: Smooth), "folds": "under"
(only for Folds: pulled part underneath), "moves": "shape" (only when it bends the shape, not the colours;
+ "bend_colours": False when Colours bend too is off), "h": [[point, side, dx, dy], ...] (only curve handles dragged: each
cell then a bicubic patch, net / _inner), "corners": [point, ...] (its handles move alone), "in": [[cell, slot, dx,
dy], ...] (only after a split that needs them: a cell's inner controls off _inner's rule), "xs" / "ys": the inner
grid lines' places across / up in the box (only when not evenly spaced: Split, user 2026-11-09), "preset": [name,
bend %, way] (the preset that laid the points; shown only while they still are its, warp_presets.matches)}. No point moved
and even lines = no Warp (clean_warp: None). Never released before this layout: no older layout is read (user
2026-11-09).

SPLIT (user 2026-11-09, PLAN.md "Warp Split"): grid lines may sit anywhere (MIN_GAP apart). Every bend works on the
EVEN grid of the same counts: a spot is first moved to its place there (_to_even: each cell stretched to 1/n, the
slopes times that stretch), so even grids keep today's very sums. split() adds a line keeping the bend (each patch
cut in two exactly: de Casteljau), remove_line() takes one away (re-fit, like a size change).

THE BEND: a point moved = the colour that was at its place is now shown where it went (forward, like the editors).
Between the points the offsets are blended, each cell from its own 4 corners only, so a moved point bends just the
4 cells round it: Smooth = eased curved patches (the editors' Warp: the point's surroundings move with it, smooth
across grid lines; user 2026-11-09 after Catmull-Rom's wider reach was "much, much laggier"), Straight cells =
bilinear (folds along the grid lines). Each spot needs where its colour comes FROM, so the bend is turned round
(Newton steps on a fine grid, inverse_map) into a Liquify-style "where it comes from" map, and the Liquify's lookup
(liquify._where / found / _taken / _apart) does the rest: At the edges, colour sets, Per chord / run, two notes on
a key kept apart, the gate flip's shown places alike. EDGES (user 2026-11-09: "make it a setting"): Sharp (default,
user after Smooth lagged) = the nearest note (stair steps on stretched cells) / Smooth = liquify.found's vote
(stretched spots: looks round where it fetches from; squashed: the most common colour over what the note covers).

FOLDS (user 2026-11-09, PLAN C4): a point dragged past its neighbours folds the grid over itself, so a spot there
gets its colour from two (or more) places. Newton alone took whichever it landed on = torn patches. Now, where any
cell folds (_folds: a piece of it turned over), each spot there is solved in EVERY piece covering it and one rule
picks: the PULLED part (the cell whose 4 corner points moved farther, all told; inside one folded cell the piece
that moved farther) on top ("top", default) or underneath ("under"); like folded paper. Never hangs on drag history.
Grids without a fold: unchanged. (Image editors' Warp: the cell drawn later covers; no choice.)
"""

import json

import numpy as np

from files.speed import compiled
from notes import basics

MOST_CELLS = 20  # cells across / up: the window's Custom boxes and files too
MOST_MOVE = 4.0  # a point moves at most this many box units
MOST_STRENGTH = 400.0
DEFAULTS = {"smooth": True, "strength": 100.0, "on": True, "edge": "escape", "edges": "sharp", "folds": "top"}
EDGES = ("sharp", "smooth")  # the window's Edges dropdown; Sharp is the default (user 2026-11-09: Smooth lagged)
FOLDS = ("top", "under")  # the window's Folds dropdown: pulled part on top / underneath
PER_CELL = 32  # map steps per cell (inverse map)
MOST_MAP = 257  # map steps a side at most; 20 x 20 at 513 took 0.37 s a move
STEPS = 25  # Newton steps at most (most spots settle in 3-5)
NEWTON_FAST = 64  # from this many spots, the compiled steps (fastloops.warp_newton); fewer use NumPy
_MAPS = {}  # json -> its inverse map (last few kept)
DIGITS = 9  # decimal places kept in saved numbers
MIN_GAP = 0.005  # grid lines at least this far apart, and from the edges (box units)
TINY = 1e-12  # a handle this close to untouched isn't saved
IN_TINY = 1e-8  # an inner control this close to _inner's isn't saved (DIGITS rounding noise)


def number(x):
    return basics.number(x, finite=True)


def _kept(v):
    """Saved offset clamped to MOST_MOVE, rounded to DIGITS."""
    return round(min(max(float(v), -MOST_MOVE), MOST_MOVE), DIGITS) + 0.0


def clean_warp(d, keep=False):
    """saved warp -> its clean form, or None when nothing moved or unreadable; keep: a fresh grid stays too"""
    if not isinstance(d, dict):
        return None
    c, r, pts = d.get("cols"), d.get("rows"), d.get("pts")
    if not (cells_ok(c) and cells_ok(r)) or not isinstance(pts, list):
        return None
    c, r = int(c), int(r)
    if len(pts) != (c + 1) * (r + 1) or not all(isinstance(p, list) and len(p) == 2 and all(number(v) for v in p)
                                                for p in pts):
        return None
    clean = [[_kept(v) for v in p] for p in pts]
    out ={"cols": c, "rows": r, "pts": clean}
    xs, ys = _clean_lines(d.get("xs"), c), _clean_lines(d.get("ys"), r)
    if xs:
        out["xs"] = xs
    if ys:
        out["ys"] = ys
    if d.get("smooth") is False:
        out["smooth"] = False
    s = d.get("strength")
    if number(s) and round(float(s), 3) != DEFAULTS["strength"]:
        out["strength"] = round(min(max(float(s), 0.0), MOST_STRENGTH), 3)
    if d.get("on") is False:
        out["on"] = False
    from notes.recolour import STIR_EDGES
    if d.get("edge") in STIR_EDGES and d["edge"] != DEFAULTS["edge"]:
        out["edge"] = d["edge"]
    if d.get("edges") == "smooth":
        out["edges"] = "smooth"
    if d.get("folds") == "under":
        out["folds"] = "under"
    if d.get("moves") == "shape":  # bends the outline (notes/shape_bend.py); bend_colours False = colours stay put
        out["moves"] = "shape"
        if d.get("bend_colours") is False:
            out["bend_colours"] = False
        if d.get("chop") is False:  # cut notes where bent off (user 2026-11-17)
            out["chop"] = False
    h = _clean_handles(d.get("h"), c, r)
    inner = _clean_inner(d.get("in"), c, r)
    preset = None
    if d.get("preset") is not None:  # preset that laid the points; kept while they still match it
        from notes.warp_presets import ok
        preset = ok(d["preset"])
    # a preset at Bend 0 % is kept: its Bend box stays live
    if (not keep and not (preset and preset[1] == 0) and not xs and not ys and not any(v for p in clean for v in p)
            and not any(e[2] or e[3] for e in h) and not inner):
        return None
    if h:
        out["h"] = h
        k = d.get("corners")
        if isinstance(k, list):
            k = sorted({int(v) for v in k if number(v) and v == int(v) and 0 <= v < len(clean)})
            if k:
                out["corners"] = k
    if inner:
        out["in"] = inner
    if preset:
        out["preset"] = preset
    return out


def _clean_lines(v, n):
    """saved xs / ys -> clean list of the n - 1 inner line places, or None when evenly spaced or unreadable"""
    if n < 2 or not isinstance(v, list) or len(v) != n - 1 or not all(number(x) for x in v):
        return None
    v = [round(float(x), DIGITS) + 0.0 for x in v]
    ends = [0.0] + v + [1.0]
    if any(b - a < MIN_GAP - 1e-9 for a, b in zip(ends, ends[1:])):
        return None
    if all(abs(x - (k + 1) / n) < 1e-9 for k, x in enumerate(v)):
        return None
    return v


def _clean_inner(v, c, r):
    """saved in -> [[cell, slot, dx, dy], ...]; cell row by row from bottom left, slot 0..3 = inner controls; [] when
    none"""
    if not isinstance(v, list):
        return []
    got = {}
    for e in v:
        if not (isinstance(e, list) and len(e) == 4 and all(number(x) for x in e)):
            continue
        k, s = e[0], e[1]
        if k != int(k) or s != int(s) or not (0 <= k < c * r) or not (0 <= s < 4):
            continue
        got[(int(k), int(s))] = [_kept(x) for x in e[2:]]
    return [[k, s] + got[(k, s)] for k, s in sorted(got) if any(got[(k, s)])]


def _clean_handles(h, c, r):
    """saved h -> clean [[point, side, dx, dy], ...], sorted, one per handle, last wins; [] when none"""
    if not isinstance(h, list):
        return []
    got = {}
    for e in h:
        if not (isinstance(e, list) and len(e) == 4 and all(number(v) for v in e)):
            continue
        k, s = e[0], e[1]
        if k != int(k) or s != int(s) or not (0 <= k < (c + 1) * (r + 1)) or not (0 <= s < 4):
            continue
        k, s = int(k), int(s)
        if not side_ok(k % (c + 1), k // (c + 1), s, c, r):
            continue
        got[(k, s)] = [_kept(v) for v in e[2:]]
    return [[k, s] + got[(k, s)] for k, s in sorted(got)]


SIDES = ((-1, 0), (1, 0), (0, -1), (0, 1))  # left, right, down, up


def side_ok(i, j, s, c, r):
    """point (i across, j up), side s -> whether a neighbour lies that way"""
    di, dj = SIDES[s]
    return 0 <= i + di <= c and 0 <= j + dj <= r


def cells_ok(v):
    """whether v is a whole cell count, 1..MOST_CELLS"""
    return number(v) and v == int(v) and 1 <= v <= MOST_CELLS


def full(wp):
    """clean Warp with every default filled in"""
    return dict(DEFAULTS, **wp)


def size(wp):
    """warp -> (cells across, cells up)"""
    return wp["cols"], wp["rows"]


def _ends(v, n):
    """saved xs / ys -> the n + 1 line places in box units (None = even)"""
    return np.arange(n + 1) / n if v is None else np.array([0.0] + list(v) + [1.0])


def lines(wp):
    """warp -> (X, Y) line places across / up, 0..1"""
    c, r = size(wp)
    return _ends(wp.get("xs"), c), _ends(wp.get("ys"), r)


def uneven(wp):
    """lines for the maths: None when both ways are even, else (X or None, Y or None)"""
    c, r = size(wp)
    xs, ys = wp.get("xs"), wp.get("ys")
    if xs is None and ys is None:
        return None
    return (None if xs is None else _ends(xs, c)), (None if ys is None else _ends(ys, r))


def _at(L, k, n):
    """line k's place of n cells: k / n when even"""
    return k / n if L is None else float(L[k])


def _to_even(v, L):
    """spots one way -> (place on the even grid, stretch du / dv); past the box: unchanged. Twin: fastloops._even_at"""
    v = np.asarray(v, np.float64)
    n = len(L) - 1
    i = np.clip(np.searchsorted(L, v, "right") - 1, 0, n - 1)
    w = L[i + 1] - L[i]
    inside = (v >= 0.0) & (v <= 1.0)
    u = np.where(inside, (i + (v - L[i]) / w) / n, v)
    return u, np.where(inside, 1.0 / (n * w), 1.0)


def _cells_seen(L, n):
    """even cells' worth of steps a way needs so its thinnest cell gets an even cell's share"""
    if L is None:
        return n
    return max(n, int(np.ceil(1.0 / np.diff(L).min() - 1e-9)))


def empty(cols, rows):
    """a grid of cols x rows cells, nothing moved (the window's start)"""
    cols, rows = int(cols), int(rows)
    return {"cols": cols, "rows": rows, "pts": [[0.0, 0.0] for _ in range((cols + 1) * (rows + 1))]}


def offsets(wp, strength=True):
    """clean Warp -> point offsets array (rows + 1, cols + 1, 2), times Strength when asked"""
    c, r = size(wp)
    P = np.asarray(wp["pts"], np.float64).reshape(r + 1, c + 1, 2)
    if strength:
        P = P * (full(wp)["strength"] / 100.0)
    return P


NET = 2  # bend kind for a control net (dragged handles); 1 / True = Smooth, 0 = Straight


def untouched(P, smooth):
    """offsets P -> each handle's offset from its point when never dragged (SIDES order); Smooth 0, Straight a third of
    the way to the neighbour, past the edge 0"""
    R = np.zeros(P.shape[:2] + (4, 2))
    if not smooth:
        R[:, 1:, 0] = (P[:, :-1] - P[:, 1:]) / 3.0
        R[:, :-1, 1] = (P[:, 1:] - P[:, :-1]) / 3.0
        R[1:, :, 2] = (P[:-1] - P[1:]) / 3.0
        R[:-1, :, 3] = (P[1:] - P[:-1]) / 3.0
    return R


def handle_rel(wp, strength=False):
    """warp -> each handle's offset from its point (SIDES order); dragged ones as saved; strength: times it"""
    c, r = size(wp)
    R = untouched(offsets(wp, strength=False), full(wp)["smooth"])
    for k, s, dx, dy in wp.get("h", ()):
        R[k // (c + 1), k % (c + 1), s] = (dx, dy)
    if strength:
        R = R * (full(wp)["strength"] / 100.0)
    return R


def net(wp, strength=True):
    """clean Warp -> control net (3 rows + 1, 3 cols + 1, 2): 16 controls per cell (4 corners, 8 side handles, 4
    inner)"""
    c, r = size(wp)
    P, R = offsets(wp, strength), handle_rel(wp, strength)
    C = np.zeros((3 * r + 1, 3 * c + 1, 2))
    C[::3, ::3] = P
    C[::3, 1::3] = P[:, :-1] + R[:, :-1, 1]
    C[::3, 2::3] = P[:, 1:] + R[:, 1:, 0]
    C[1::3, ::3] = P[:-1] + R[:-1, :, 3]
    C[2::3, ::3] = P[1:] + R[1:, :, 2]
    _inner(C, c, r)
    if wp.get("in"):  # inner controls a split saved off _inner's rule, as saved
        f = full(wp)["strength"] / 100.0 if strength else 1.0
        for k, s, dx, dy in wp["in"]:
            j, i = divmod(k, c)
            b, a = divmod(s, 2)
            C[3 * j + 1 + b, 3 * i + 1 + a] += np.array([dx, dy]) * f
    return C


def netted(wp):
    """whether the bend comes from the control net (dragged handles or inner controls)"""
    return bool(wp.get("h") or wp.get("in"))


IN_NEAR, IN_FAR = 2.0 / 3.0, 1.0 / 3.0  # weights in _inner: near side 2/3, far side 1/3


def _inner(C, c, r):
    """fill each cell's 4 inner controls of net C from its side handles, both ways averaged; untouched = today's bends
    (warp_maths checks)"""
    def q(a, b):
        return C[b:3 * r + b:3, a:3 * c + a:3]
    for b in (1, 2):
        bs, bf = (0, 3) if b == 1 else (3, 0)
        for a in (1, 2):
            as_, af = (0, 3) if a == 1 else (3, 0)
            u = q(as_, b) + (q(a, bs) - q(as_, bs)) * IN_NEAR + (q(a, bf) - q(as_, bf)) * IN_FAR
            v = q(a, bs) + (q(as_, b) - q(as_, bs)) * IN_NEAR + (q(af, b) - q(af, bs)) * IN_FAR
            q(a, b)[...] = (u + v) * 0.5


def _factor(wp):
    """share of an offset the colours move by (Strength %; 0 counts as 100 %)"""
    s = full(wp)["strength"] / 100.0
    return s if s > 0 else 1.0


def handle_vecs(wp):
    """warp -> every handle as shown (box units, SIDES order) and which ones exist (rows + 1, cols + 1, 4)"""
    c, r = size(wp)
    R = handle_rel(wp) * _factor(wp)
    jj, ii = np.mgrid[0:r + 1, 0:c + 1]
    has = np.zeros((r + 1, c + 1, 4), bool)
    for s, (di, dj) in enumerate(SIDES):
        has[:, :, s] = (ii + di >= 0) & (ii + di <= c) & (jj + dj >= 0) & (jj + dj <= r)
    R += _thirds(wp)
    return R, has


def _thirds(wp):
    """warp -> each handle's place from its point before any bend: a third of its own cell that way (0 where no cell)"""
    c, r = size(wp)
    T = np.zeros((r + 1, c + 1, 4, 2))
    xs, ys = wp.get("xs"), wp.get("ys")
    if xs is None and ys is None:  # (even: today's exact sums, keep this branch)
        for s, (di, dj) in enumerate(SIDES):
            T[:, :, s, 0] = di / (3.0 * c)
            T[:, :, s, 1] = dj / (3.0 * r)
        return T
    X, Y = lines(wp)
    wx, wy = np.diff(X) / 3.0, np.diff(Y) / 3.0
    T[:, 1:, 0, 0] = -wx
    T[:, :-1, 1, 0] = wx
    T[1:, :, 2, 1] = -wy[:, None]
    T[:-1, :, 3, 1] = wy[:, None]
    if xs is None:  # (even way keeps today's exact sums)
        T[:, :, 0, 0], T[:, :, 1, 0] = -1 / (3.0 * c), 1 / (3.0 * c)
    if ys is None:
        T[:, :, 2, 1], T[:, :, 3, 1] = -1 / (3.0 * r), 1 / (3.0 * r)
    return T


def set_handle(wp, k, s, vec, alt=False, scale=(1.0, 1.0)):
    """wp with point k's side-s handle dragged to vec (box units); the opposite handle turns with it unless alt (alt: a
    corner, this handle alone); scale = screen size of one box unit (across, up); not cleaned (a drag goes on)"""
    c, r = size(wp)
    k, s = int(k), int(s)
    i, j = k % (c + 1), k // (c + 1)
    if not side_ok(i, j, s, c, r):
        return wp
    V, has = handle_vecs(wp)
    f = _factor(wp)
    T = _thirds(wp)
    base = T[j, i, s]
    got = {(e[0], e[1]): e for e in wp.get("h", ())}
    vec = np.asarray(vec, np.float64)
    got[(k, s)] = [k, s] + ((vec - base) / f).tolist()
    corners = set(wp.get("corners", ()))
    if alt:
        corners.add(k)
    o = s ^ 1  # left <-> right, down <-> up
    if k not in corners and has[j, i, o]:
        sc = np.abs(np.asarray(scale, np.float64))
        length = float(np.hypot(*(V[j, i, o] * sc)))
        seen = float(np.hypot(*(vec * sc)))
        if seen > 0 and length > 0:
            ob = T[j, i, o]
            got[(k, o)] = [k, o] + ((-vec * (length / seen) - ob) / f).tolist()
    out = dict(wp, h=[got[key] for key in sorted(got)])
    if corners:
        out["corners"] = sorted(corners)
    return out


def reset_handle(wp, k, s):
    """wp with side s's handle back untouched (right-click); the point turns smooth when its last dragged handle goes"""
    h = [e for e in wp.get("h", ()) if (e[0], e[1]) != (k, s)]
    out = {key: v for key, v in wp.items() if key != "h"}
    if h:
        out["h"] = h
    if not any(e[0] == k for e in h):
        out = smooth_point(out, k)
    if not h:
        out.pop("corners", None)
    return out


def smooth_point(wp, k):
    """wp with point k no longer a corner"""
    left = [c for c in wp.get("corners", ()) if c != k]
    out = {key: v for key, v in wp.items() if key != "corners"}
    if left:
        out["corners"] = left
    return out


def shape_of(wp, strength=True):
    """wp -> (array the bend reads, its kind): offsets with Smooth / Straight, or the control net (NET) with dragged
    handles"""
    if netted(wp):
        return net(wp, strength), NET
    return offsets(wp, strength), full(wp)["smooth"]


def _bern(v, n, slopes):
    """spots v along n cells -> (cell, 4 weights, 4 slopes or None); past the box: the edge's"""
    v = np.asarray(v, np.float64)
    f = np.clip(v, 0.0, 1.0) * n
    i = np.minimum(f.astype(np.int64), n - 1)
    t = f - i
    u = 1.0 - t
    w = (u * u * u, 3.0 * t * u * u, 3.0 * t * t * u, t * t * t)
    if not slopes:
        return i, w, None
    m = ((v >= 0.0) & (v <= 1.0)) * float(n)
    return i, w, (-3.0 * u * u * m, 3.0 * u * (u - 2.0 * t) * m, 3.0 * t * (2.0 * u - t) * m, 3.0 * t * t * m)


def _net(C, x, y, slopes=False):
    """offsets at spots (x, y) from control net C; slopes: (value, d/dx, d/dy), 0 past the box; same sums as
    fastloops._net_at"""
    c, r = (C.shape[1] - 1) // 3, (C.shape[0] - 1) // 3
    i, wx, dx = _bern(x, c, slopes)
    j, wy, dy = _bern(y, r, slopes)
    W = C.shape[1]
    rows = [3 * j * W + 3 * i + b * W for b in range(4)]
    got = []
    for way in (0, 1):
        F = np.ascontiguousarray(C[..., way]).ravel()
        val = ddx = ddy = 0.0
        for b in range(4):
            e = [F.take(rows[b] + a) for a in range(4)]
            rb = ((e[0] * wx[0] + e[1] * wx[1]) + e[2] * wx[2]) + e[3] * wx[3]
            val = val + rb * wy[b]
            if slopes:
                sb = ((e[0] * dx[0] + e[1] * dx[1]) + e[2] * dx[2]) + e[3] * dx[3]
                ddx = ddx + sb * wy[b]
                ddy = ddy + rb * dy[b]
        got.append((val, ddx, ddy))
    val = np.stack([got[0][0], got[1][0]], -1)
    if not slopes:
        return val
    return val, np.stack([got[0][1], got[1][1]], -1), np.stack([got[0][2], got[1][2]], -1)


def _eased(P, x, y, slopes=False):
    """Smooth bend at spots (x, y): offsets P (rows, cols, 2), each cell eased from its 4 corners; not Catmull-Rom (user
    2026-11-09: its wider reach lagged); slopes: (value, d/dx, d/dy) for Newton's steps"""
    gy, gx = P.shape[:2]

    def parts(v, g):
        v = np.asarray(v, np.float64)
        f = np.clip(v, 0.0, 1.0) * (g - 1)
        i = np.minimum(f.astype(np.int64), g - 2)
        t = f - i
        s = t * t * (3.0 - 2.0 * t)
        if not slopes:
            return i, s, None
        return i, s, 6.0 * t * (1.0 - t) * ((v >= 0.0) & (v <= 1.0)) * float(g - 1)
    i, sx, dx = parts(x, gx)
    j, sy, dy = parts(y, gy)
    sx_, sy_ = sx[..., None], sy[..., None]
    a, b, c, d = P[j, i], P[j, i + 1], P[j + 1, i], P[j + 1, i + 1]
    lo, hi = a + (b - a) * sx_, c + (d - c) * sx_
    out = lo + (hi - lo) * sy_
    if not slopes:
        return out
    ddx = ((b - a) + ((d - c) - (b - a)) * sy_) * dx[..., None]
    ddy = (hi - lo) * dy[..., None]
    return out, ddx, ddy


def _straight(P, x, y):
    """Straight bend at spots (x, y): (value, d/dx, d/dy), exact, never finite-difference steps (user 2026-11-09: a fold
    picked other layers); same sums as liquify.sample"""
    gy, gx = P.shape[:2]
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    fx = np.clip(x, 0.0, 1.0) * (gx - 1)
    fy = np.clip(y, 0.0, 1.0) * (gy - 1)
    i0 = np.minimum(fx.astype(np.int64), gx - 2)
    j0 = np.minimum(fy.astype(np.int64), gy - 2)
    tx, ty = (fx - i0)[..., None], (fy - j0)[..., None]
    a, b, c, d = P[j0, i0], P[j0, i0 + 1], P[j0 + 1, i0], P[j0 + 1, i0 + 1]
    lo, hi = a * (1 - tx) + b * tx, c * (1 - tx) + d * tx
    mx = (((x >= 0.0) & (x <= 1.0)) * float(gx - 1))[..., None]
    my = (((y >= 0.0) & (y <= 1.0)) * float(gy - 1))[..., None]
    return lo * (1 - ty) + hi * ty, ((b - a) * (1 - ty) + (d - c) * ty) * mx, (hi - lo) * my


def bend_at(P, x, y, smooth=True, L=None):
    """how far spots (x, y) move under offsets P (forward: where their colour goes); smooth = the kind (shape_of); L =
    uneven(wp)"""
    if L is not None:
        if L[0] is not None:
            x = _to_even(x, L[0])[0]
        if L[1] is not None:
            y = _to_even(y, L[1])[0]
    if smooth == NET:
        return _net(P, x, y)
    if smooth:
        return _eased(P, x, y)
    from notes.liquify import sample
    return sample(P, x, y)


def _with_slopes(P, x, y, smooth, L=None):
    """(value, d/dx, d/dy) of the bend at spots (x, y), exact."""
    fx = fy = None
    if L is not None:
        if L[0] is not None:
            x, fx = _to_even(x, L[0])
        if L[1] is not None:
            y, fy = _to_even(y, L[1])
    d0, dx, dy = (_net(P, x, y, slopes=True) if smooth == NET else _eased(P, x, y, slopes=True) if smooth
                  else _straight(P, x, y))
    if fx is not None:
        dx = dx * fx[:, None]
    if fy is not None:
        dy = dy * fy[:, None]
    return d0, dx, dy


def map_size(wp):
    """Grid size (across, up) of a Warp's map, capped at MOST_MAP."""
    c, r = size(wp)
    L = uneven(wp) or (None, None)
    return (min(MOST_MAP, PER_CELL * _cells_seen(L[0], c) + 1), min(MOST_MAP, PER_CELL * _cells_seen(L[1], r) + 1))


def inverse_map(wp, quick=False):
    """Read-only map (up, across, 2): how far each grid spot's colour comes from, box units; a fold = the nearest
    settled answer. quick (while dragging): only spots the moved points reach are worked out again; never for the notes,
    or colours would hang on how the shape was edited."""
    f = full(wp)
    key = json.dumps([size(wp), wp["pts"], f["smooth"], f["strength"], f["folds"], wp.get("h"), wp.get("in"),
                      wp.get("xs"), wp.get("ys")])
    got = _MAPS.get(key)
    if got is not None:
        return got
    P, smooth = shape_of(wp)
    L = uneven(wp)
    top = f["folds"] == "top"
    fold = _folds(P, smooth, top, L=L)  # None = nothing folds.
    gx, gy = map_size(wp)
    lkey = (size(wp), smooth, top, tuple(wp.get("xs") or ()), tuple(wp.get("ys") or ()))
    last = _LAST.get(lkey) if quick else None
    # a fold can move far spots to another layer: whole map, not just the reach.
    parts = _reach(last[0], P, smooth, gx, gy, L) if last is not None and fold is None and not last[2] else None
    if parts is None:
        jj, ii = np.mgrid[0:gy, 0:gx]
        px, py = (ii / (gx - 1)).ravel(), (jj / (gy - 1)).ravel()
        bx, by = _solve(P, px, py, smooth, fold, L)
        m = np.stack([bx - px, by - py], 1).reshape(gy, gx, 2)
    else:  # each moved point's reach; parts may overlap.
        m = np.array(last[1])
        want = np.zeros((gy, gx), bool)
        for part in parts:
            want[part] = True
        jj, ii = np.nonzero(want)
        if len(jj):
            px, py = ii / (gx - 1), jj / (gy - 1)
            bx, by = _solve(P, px, py, smooth, fold, L)
            m[jj, ii] = np.stack([bx - px, by - py], 1)
    m[np.abs(m) < 1e-12] = 0.0  # spots the bend never reached map to themselves exactly.
    m.setflags(write=False)
    if quick:
        _LAST.clear()
        _LAST[lkey] = (P, m, fold is not None)
        return m
    if len(_MAPS) > 8:
        _MAPS.pop(next(iter(_MAPS)))
    _MAPS[key] = m
    return m


_LAST = {}  # last quick map: (offsets, map, folded)
_SOLVERS = {}


def solver(wp):
    """(offsets, smooth, folds, lines), or None when hidden or unmoved."""
    if not wp or wp.get("on") is False or not wp.get("strength", 100.0):
        return None
    f = full(wp)
    key = json.dumps([size(wp), wp["pts"], f["smooth"], f["strength"], f["folds"], wp.get("h"), wp.get("in"),
                      wp.get("xs"), wp.get("ys")])
    got = _SOLVERS.get(key)
    if got is None:
        P, smooth = shape_of(wp)
        L = uneven(wp)
        got = (P, smooth, _folds(P, smooth, f["folds"] == "top", L=L), L)
        if len(_SOLVERS) > 8:
            _SOLVERS.pop(next(iter(_SOLVERS)))
        _SOLVERS[key] = got
    return got


def exact_offsets(ex, a, x, y):
    """Exact (ox, oy) per spot (x, y), Newton from the map's answer (user 2026-11-09: map steps looked blocky); NaN =
    map stands. Live and let go both use this: same colours."""
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    n = len(x)
    ox, oy = np.full(n, np.nan), np.full(n, np.nan)
    if ex is None or not n:
        return ox, oy
    from notes.liquify import sample
    P, smooth, fold, L = ex
    gy, gx = a.shape[:2]
    near = _near_cells(fold, gy, gx)
    fast = compiled("warp_exact") if n >= NEWTON_FAST else None
    if fast:  # compiled twin: fastloops.warp_exact, same sums.
        to = np.ascontiguousarray
        X, Y = L or (None, None)
        fast.warp_exact(to(P, np.float64), _kind(smooth), to(X, np.float64) if X is not None else np.zeros(0),
                        to(Y, np.float64) if Y is not None else np.zeros(0), to(a, np.float64),
                        near.ravel() if near is not None else np.zeros(0, np.uint8), to(x), to(y), STEPS, ox, oy)
        return ox, oy
    k = np.flatnonzero(~_landed(near, gy, gx, x, y))  # fold spots keep the map's answer.
    xk, yk = x[k], y[k]
    d = sample(a, xk, yk)
    sx, sy, err = _newton(P, xk, yk, smooth, xk + d[:, 0], yk + d[:, 1], L=L)
    ok = err < 1e-7  # same settle test as _solve.
    ox[k[ok]], oy[k[ok]] = sx[ok] - xk[ok], sy[ok] - yk[ok]
    return ox, oy


def _near_cells(fold, gy, gx):
    """The map cells a folded piece's landing reaches (uint8 mask), or None if no fold."""
    if fold is None or not len(fold["fixed"]):
        return None
    near = np.zeros((gy - 1, gx - 1), np.uint8)
    for x0, x1, y0, y1 in fold["fixed"]:
        i0, i1 = (int(np.clip(np.floor(v * (gx - 1)), 0, gx - 2)) for v in (max(x0, -1.0), min(x1, 2.0)))
        j0, j1 = (int(np.clip(np.floor(v * (gy - 1)), 0, gy - 2)) for v in (max(y0, -1.0), min(y1, 2.0)))
        near[j0:j1 + 1, i0:i1 + 1] = 1
    return near


def _landed(near, gy, gx, x, y):
    """Which spots (x, y) fall in a near cell (see _near_cells)."""
    if near is None:
        return np.zeros(len(x), bool)
    i = np.minimum((np.clip(x, 0.0, 1.0) * (gx - 1)).astype(np.int64), gx - 2)
    j = np.minimum((np.clip(y, 0.0, 1.0) * (gy - 1)).astype(np.int64), gy - 2)
    return near.ravel()[j * (gx - 1) + i] != 0


LAZY = 1e-6  # error under which a Newton step is final, no more looks (_newton_lazy).


def exact3_offsets(ex, a, x, y, tx, ty, kx, ky):
    """exact_offsets for a spot and its two arrow ends, 3 per spot (user 2026-11-10: a big drag was ~0.3 s a move).
    tx/ty, kx/ky: number or per spot. Compiled twin: fastloops.warp_soft2, same sums; a note on a colour edge can
    tip."""
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    n = len(x)
    ox, oy = np.full(3 * n, np.nan), np.full(3 * n, np.nan)
    if ex is None or not n:
        return ox, oy
    from notes.liquify import sample
    P, smooth, fold, L = ex
    gy, gx = a.shape[:2]
    near = _near_cells(fold, gy, gx)
    k = np.flatnonzero(~_landed(near, gy, gx, x, y))
    d = sample(a, x[k], y[k])
    sx, sy, err, J = _newton_lazy(P, x[k], y[k], smooth, x[k] + d[:, 0], y[k] + d[:, 1], L)
    ok = err < 1e-7
    k, sx, sy, J = k[ok], sx[ok], sy[ok], J[ok]
    ox[3 * k], oy[3 * k] = sx - x[k], sy - y[k]
    det = J[:, 0] * J[:, 3] - J[:, 1] * J[:, 2]
    turn = np.abs(det) > 1e-6
    k, sx, sy, J, det = k[turn], sx[turn], sy[turn], J[turn], det[turn]
    for q, (vx, vy) in enumerate(((tx, ty), (kx, ky))):
        vx = np.broadcast_to(np.asarray(vx, np.float64), (n,))
        vy = np.broadcast_to(np.asarray(vy, np.float64), (n,))
        px, py = x + vx, y + vy
        todo = ~_landed(near, gy, gx, px, py)
        g = todo[k]  # ends start from the middle's answer.
        kg, wx, wy, Jg, dg = k[g], vx[k[g]], vy[k[g]], J[g], det[g]
        ux, uy = (Jg[:, 3] * wx - Jg[:, 1] * wy) / dg, (Jg[:, 0] * wy - Jg[:, 2] * wx) / dg
        ex_, ey_, e = _newton_lazy(P, px[kg], py[kg], smooth, sx[g] + ux, sy[g] + uy, L)[:3]
        got = e < 1e-7
        ox[3 * kg[got] + 1 + q], oy[3 * kg[got] + 1 + q] = ex_[got] - px[kg[got]], ey_[got] - py[kg[got]]
        todo[kg[got]] = False
        r = np.flatnonzero(todo)  # the rest start from the map's answer.
        d = sample(a, px[r], py[r])
        ex_, ey_, e = _newton_lazy(P, px[r], py[r], smooth, px[r] + d[:, 0], py[r] + d[:, 1], L)[:3]
        got = e < 1e-7
        ox[3 * r[got] + 1 + q], oy[3 * r[got] + 1 + q] = ex_[got] - px[r[got]], ey_[got] - py[r[got]]
    return ox, oy


def _reach(P0, P, smooth, gx, gy, L=None):
    """[(rows slice, columns slice), ...] of map spots that can change going from P0 to P; None = all."""
    if P0.shape != P.shape:
        return None
    if smooth == NET:
        return _reach_net(P0, P, gx, gy, L)
    moved = np.argwhere((P0 != P).any(2))
    if len(moved) > 4:
        return None
    return [_reach_one(P0, P, j, i, gx, gy, L) for j, i in moved]


def _reach_one(P0, P, j, i, gx, gy, L=None):
    """_reach's part for one moved point (j, i)."""
    rows, cols = P.shape[0] - 1, P.shape[1] - 1
    X, Y = L or (None, None)
    j0, i0 = j - 1, i - 1
    j1, i1 = j + 1, i + 1
    # the bend stays within the cells' corners: no overshoot.
    near = (slice(max(j0, 0), j1 + 1), slice(max(i0, 0), i1 + 1))
    both = np.concatenate([P0[near].reshape(-1, 2), P[near].reshape(-1, 2), np.zeros((1, 2))])
    lo, hi = both.min(0), both.max(0)  # how far colours from here can land, each way.
    u0, u1 = _at(X, max(i0, 0), cols) + lo[0], _at(X, min(i1, cols), cols) + hi[0]
    v0, v1 = _at(Y, max(j0, 0), rows) + lo[1], _at(Y, min(j1, rows), rows) + hi[1]
    if j0 <= 0:  # the edge's bend holds past the box, so spots out there count.
        v0 = -np.inf
    if i0 <= 0:
        u0 = -np.inf
    if j1 >= rows:
        v1 = np.inf
    if i1 >= cols:
        u1 = np.inf

    return _span(v0, v1, gy), _span(u0, u1, gx)


def _span(a, b, g):
    """Map spots a..b (box units) of g, widened one each way."""
    lo = int(np.floor(max(a, 0.0) * (g - 1))) - 1
    hi = int(np.ceil(min(b, 1.0) * (g - 1))) + 2
    return slice(max(lo, 0), min(hi, g))


MOST_REACH_CELLS = 24  # more changed cells = whole map.


def _reach_net(P0, P, gx, gy, L=None):
    """_reach for control nets: one part per cell with a changed control."""
    r, c = (P.shape[0] - 1) // 3, (P.shape[1] - 1) // 3
    X, Y = L or (None, None)
    ch = (P0 != P).any(2)
    cells = np.zeros((r, c), bool)
    for b in range(4):
        for a in range(4):
            cells |= ch[b:3 * r + b:3, a:3 * c + a:3]
    got = np.argwhere(cells)
    if len(got) > MOST_REACH_CELLS:
        return None
    parts = []
    for j, i in got:
        near = (slice(3 * j, 3 * j + 4), slice(3 * i, 3 * i + 4))
        both = np.concatenate([P0[near].reshape(-1, 2), P[near].reshape(-1, 2), np.zeros((1, 2))])
        lo, hi = both.min(0), both.max(0)
        u0 = -np.inf if i == 0 else _at(X, i, c) + lo[0]
        u1 = np.inf if i == c - 1 else _at(X, i + 1, c) + hi[0]
        v0 = -np.inf if j == 0 else _at(Y, j, r) + lo[1]
        v1 = np.inf if j == r - 1 else _at(Y, j + 1, r) + hi[1]
        parts.append((_span(v0, v1, gy), _span(u0, u1, gx)))
    return parts


def _solve(P, px, py, smooth, fold=None, L=None):
    """Colour source (bx, by) for each spot (px, py), with s + bend(s) = p; folded spots go to the fold rule."""
    d = bend_at(P, px, py, smooth, L)
    bx, by, err = _newton(P, px, py, smooth, px - d[:, 0], py - d[:, 1], L=L)
    # lost spots (Newton never settled) are solved piece by piece too.
    lost = err > 1e-7
    if fold is not None or lost.any():
        _fold_pick(P, px, py, smooth, fold or _folds(P, smooth, True, always=True, L=L), bx, by, lost, L)
    return bx, by


FOLD_LOOK = 9  # spots per cell side that _folds checks.
FOLD_PIECES = 4  # pieces a side of a folded cell (two layers can come from one cell).
FAR = 8.0  # how far past the box an edge cell's colours reach.
BOUND_IN = 1e-12  # how far inside a piece's edges Newton is kept.
GIVE_UP_STEP, GIVE_UP_FAR = 6, 0.02  # a piece's spot still this far off after these steps is out.


def _folds(P, smooth, top, always=False, L=None):
    """Fold pieces of offsets P, or None if none. Dict: units (solved pieces), land (their colour boxes), rank (fold
    order), fixed (folded landings)."""
    is_net = smooth == NET
    step = 3 if is_net else 1
    rows, cols = (P.shape[0] - 1) // step, (P.shape[1] - 1) // step
    n = FOLD_LOOK
    t = np.linspace(0.0, 1.0, n)
    LX, LY = L or (None, None)
    # a cell whose picture turns over (area <= 0) is a fold.
    cu = ((np.arange(cols)[:, None] + t[None]) / cols if LX is None
          else LX[:-1, None] + t[None] * np.diff(LX)[:, None])
    cv = ((np.arange(rows)[:, None] + t[None]) / rows if LY is None
          else LY[:-1, None] + t[None] * np.diff(LY)[:, None])
    X = np.broadcast_to(cu[None, None, :, :], (rows, n, cols, n))  # axes: rows, up, cols, across.
    Y = np.broadcast_to(cv[:, :, None, None], (rows, n, cols, n))
    d = bend_at(P, X.ravel(), Y.ravel(), smooth, L).reshape(rows, n, cols, n, 2)
    fx, fy = X + d[..., 0], Y + d[..., 1]
    ax, ay = fx[:, :-1, :, 1:] - fx[:, :-1, :, :-1], fy[:, :-1, :, 1:] - fy[:, :-1, :, :-1]
    bx, by = fx[:, 1:, :, :-1] - fx[:, :-1, :, :-1], fy[:, 1:, :, :-1] - fy[:, :-1, :, :-1]
    area = ax * by - ay * bx
    flipped = (area <= 0).any((1, 3))
    if not flipped.any() and not always:
        return None
    pts = P[::step, ::step]
    moved = np.hypot(pts[..., 0], pts[..., 1])
    # rank: corner moves, summed smallest first so mirrored twins tie; ties share a place (user 2026-11-09).
    c4 = np.sort(np.stack([moved[:-1, :-1], moved[:-1, 1:], moved[1:, :-1], moved[1:, 1:]]), 0)
    rank = (c4[0] + c4[1]) + (c4[2] + c4[3])
    if is_net:  # ties: the cell whose 16 controls moved more ranks higher (sorted, so mirrored twins match).
        h = np.hypot(P[..., 0], P[..., 1])
        sixteen = np.stack([h[b:3 * rows + b:3, a:3 * cols + a:3] for b in range(4) for a in range(4)])
        more = np.sort(sixteen, 0).sum(0)
        key = np.stack([rank.ravel(), more.ravel()], 1)
        order = np.unique(key, axis=0, return_inverse=True)[1].reshape(-1).astype(np.int64)
    else:
        order = np.unique(rank.ravel(), return_inverse=True)[1].reshape(-1).astype(np.int64)
    k = FOLD_PIECES
    units, land, ranks, fixed = [], [], [], []
    per = (n - 1) // k  # looks per piece side (n - 1 must divide by FOLD_PIECES).
    for j in range(rows):
        for i in range(cols):
            base = order[j * cols + i] * (k * k + 1)
            x0, x1, y0, y1 = _at(LX, i, cols), _at(LX, i + 1, cols), _at(LY, j, rows), _at(LY, j + 1, rows)
            if not flipped[j, i]:
                pieces = [(0, n - 1, 0, n - 1, 0)]
            else:  # inside a folded cell, pieces rank by how far they moved.
                mv = np.hypot(d[j, :, i, :, 0], d[j, :, i, :, 1])
                pieces = []
                for b in range(k):
                    for a in range(k):
                        pieces.append((a * per, (a + 1) * per, b * per, (b + 1) * per,
                                       float(mv[b * per:(b + 1) * per + 1, a * per:(a + 1) * per + 1].mean())))
                # equal moves (to 9 places) share a place (mirrored twins differ in the last bits).
                inner = np.unique(np.round([p[4] for p in pieces], 9), return_inverse=True)[1].reshape(-1)
                pieces = [p[:4] + (int(r) + 1,) for p, r in zip(pieces, inner)]
            for a0, a1, b0, b1, sub in pieces:
                px_ = fx[j, b0:b1 + 1, i, a0:a1 + 1]
                py_ = fy[j, b0:b1 + 1, i, a0:a1 + 1]
                pad = 0.02 / max(cols, rows)  # pad: the curved patch bulges a hair between looks.
                L = [px_.min() - pad, px_.max() + pad, py_.min() - pad, py_.max() + pad]
                u = [x0 + (x1 - x0) * a0 / (n - 1), x0 + (x1 - x0) * a1 / (n - 1),
                     y0 + (y1 - y0) * b0 / (n - 1), y0 + (y1 - y0) * b1 / (n - 1)]
                # edge pieces reach past the box: the edge bend holds there.
                if a0 == 0 and i == 0:
                    u[0], L[0] = -FAR, -np.inf
                if a1 == n - 1 and i == cols - 1:
                    u[1], L[1] = 1 + FAR, np.inf
                if b0 == 0 and j == 0:
                    u[2], L[2] = -FAR, -np.inf
                if b1 == n - 1 and j == rows - 1:
                    u[3], L[3] = 1 + FAR, np.inf
                units.append(u)
                land.append(L)
                ranks.append(base + sub)
                if flipped[j, i]:
                    fixed.append(L)
    ranks = np.asarray(ranks, np.int64)
    return {"units": np.asarray(units), "land": np.asarray(land), "rank": ranks if top else -ranks,
            "fixed": np.asarray(fixed)}


def _fold_pick(P, px, py, smooth, fold, bx, by, lost=None, L=None):
    """Solve spots landing in folded pieces (and lost ones) in every piece landing there; highest rank wins; bx, by
    updated in place."""
    F = fold["fixed"]
    inside = np.zeros(len(px), bool) if lost is None else lost.copy()
    for x0, x1, y0, y1 in F:
        inside |= (px >= x0) & (px <= x1) & (py >= y0) & (py <= y1)
    s = np.flatnonzero(inside)
    if not len(s):
        return
    U, LAND, R = fold["units"], fold["land"], fold["rank"]
    qx, qy = px[s], py[s]

    def landing(k):  # spots piece k lands on (indexes into s).
        x0, x1, y0, y1 = LAND[k]
        return np.flatnonzero((qx >= x0) & (qx <= x1) & (qy >= y0) & (qy <= y1))

    # one-piece spots keep Newton's answer; 2+ pieces or lost spots are solved per piece (quick while dragging).
    count = np.zeros(len(s), np.int64)
    for k in range(len(U)):
        count[landing(k)] += 1
    many = count >= 2
    if lost is not None:
        many |= lost[s]
    if not many.any():
        return
    # pairs solved in batches of FOLD_BATCH: all at once ran out of memory (audit 2026-12-06).
    best_r = np.full(len(px), np.iinfo(np.int64).min, np.int64)
    best_d = np.full(len(px), np.inf)
    sp, up, held = [], [], 0
    for k in range(len(U)):
        m = landing(k)
        m = m[many[m]]
        if len(m):
            sp.append(s[m])
            up.append(np.full(len(m), k))
            held += len(m)
        if held >= FOLD_BATCH or (k == len(U) - 1 and held):
            _fold_solve(P, px, py, smooth, U, R, np.concatenate(sp), np.concatenate(up), L, bx, by, best_r,
                        best_d)
            sp, up, held = [], [], 0


FOLD_BATCH = 1 << 20  # spot / piece pairs per batch.


def _fold_solve(P, px, py, smooth, U, R, sp, up, L, bx, by, best_r, best_d):
    """Solve the (spot, piece) pairs; keep each spot's highest-rank answer, ties to the smaller colour travel."""
    lo_x, hi_x, lo_y, hi_y = U[up, 0], U[up, 1], U[up, 2], U[up, 3]
    # start at the piece's middle, clipped to the box.
    cx = (np.clip(lo_x, 0, 1) + np.clip(hi_x, 0, 1)) / 2
    cy = (np.clip(lo_y, 0, 1) + np.clip(hi_y, 0, 1)) / 2
    # kept just inside the piece: on a cell line Newton took the neighbour's slopes.
    sx, sy, err = _newton(P, px[sp], py[sp], smooth, cx, cy,
                          (lo_x + BOUND_IN, hi_x - BOUND_IN, lo_y + BOUND_IN, hi_y - BOUND_IN), L)
    ok = (err < 1e-7) & (sx >= lo_x - 1e-9) & (sx <= hi_x + 1e-9) & (sy >= lo_y - 1e-9) & (sy <= hi_y + 1e-9)
    if not ok.any():
        return
    sp, sx, sy, r = sp[ok], sx[ok], sy[ok], R[up[ok]]
    # best rank first, then shorter colour travel (keeps mirrored Warps mirrored).
    d = np.hypot(sx - px[sp], sy - py[sp])
    o = np.lexsort((d, -r, sp))
    sp, sx, sy, r, d = sp[o], sx[o], sy[o], r[o], d[o]
    first = np.ones(len(sp), bool)
    first[1:] = sp[1:] != sp[:-1]
    sp, sx, sy, r, d = sp[first], sx[first], sy[first], r[first], d[first]
    win = (r > best_r[sp]) | ((r == best_r[sp]) & (d < best_d[sp]))  # equal: earlier pair kept.
    sp, sx, sy = sp[win], sx[win], sy[win]
    best_r[sp], best_d[sp] = r[win], d[win]
    bx[sp], by[sp] = sx, sy


def _kind(smooth):
    """Bend kind for the compiled loop: 0 Straight, 1 Smooth, NET (2) control net."""
    return NET if smooth == NET else 1 if smooth else 0


def _newton(P, px, py, smooth, sx, sy, bounds=None, L=None):
    """Newton from (sx, sy) to s + bend(s) = p: (x, y, error) of each spot's best answer. bounds: keep inside (a fold's
    piece)."""
    sx, sy = np.array(sx, np.float64), np.array(sy, np.float64)
    fast = compiled("warp_newton") if len(px) >= NEWTON_FAST else None
    if fast:  # compiled twin: fastloops.warp_newton, same steps; user 2026-11-09: heavy per-spot work compiled.
        to = np.ascontiguousarray
        n = len(px)
        bnd = to(np.column_stack(bounds), np.float64) if bounds is not None else np.zeros((1, 4))
        bx, by, best = np.empty(n), np.empty(n), np.empty(n)
        X, Y = L or (None, None)
        lx = to(X, np.float64) if X is not None else np.zeros(0)  # empty = evenly spaced lines.
        ly = to(Y, np.float64) if Y is not None else np.zeros(0)
        fast.warp_newton(to(P, np.float64), to(px, np.float64), to(py, np.float64), _kind(smooth), lx, ly, sx, sy,
                         bnd, bounds is not None, STEPS, GIVE_UP_STEP, GIVE_UP_FAR, bx, by, best)
        return bx, by, best
    best = np.full(len(px), np.inf)
    bx, by = sx.copy(), sy.copy()
    live = np.arange(len(px))
    for step in range(STEPS):
        x, y = sx[live], sy[live]
        # values and slopes from one lookup.
        d0, dx, dy = _with_slopes(P, x, y, smooth, L)
        rx, ry = x + d0[:, 0] - px[live], y + d0[:, 1] - py[live]
        err = np.sqrt(rx * rx + ry * ry)  # sqrt, not hypot: same bits as the compiled twin.
        better = err < best[live]
        k = live[better]
        best[k], bx[k], by[k] = err[better], x[better], y[better]
        go = err > 1e-9
        if bounds is not None and step == GIVE_UP_STEP:  # a spot outside its piece gives up at this step if still far
        # off.
            go &= err < GIVE_UP_FAR
        if not go.any():
            break
        live, x, y, rx, ry, d0 = live[go], x[go], y[go], rx[go], ry[go], d0[go]
        dx, dy = dx[go], dy[go]
        a, b, c, e = 1 + dx[:, 0], dy[:, 0], dx[:, 1], 1 + dy[:, 1]
        det = a * e - b * c
        ok = np.abs(det) > 1e-6
        safe = np.where(ok, det, 1.0)
        ux = np.where(ok, (e * rx - b * ry) / safe, rx)
        uy = np.where(ok, (a * ry - c * rx) / safe, ry)
        far = np.sqrt(ux * ux + uy * uy)
        cut = np.where(far > 0.2, 0.2 / np.maximum(far, 1e-300), 1.0)
        nx, ny = x - ux * cut, y - uy * cut
        if bounds is not None:
            nx = np.clip(nx, bounds[0][live], bounds[1][live])
            ny = np.clip(ny, bounds[2][live], bounds[3][live])
        sx[live], sy[live] = nx, ny
    return bx, by, best


def _newton_lazy(P, px, py, smooth, sx, sy, L=None):
    """_newton for exact3_offsets: (x, y, error, J), J = slope matrix at the best point; a step within LAZY is final."""
    sx, sy = np.array(sx, np.float64), np.array(sy, np.float64)
    n = len(px)
    best = np.full(n, np.inf)
    bx, by = sx.copy(), sy.copy()
    J = np.tile(np.array([1.0, 0.0, 0.0, 1.0]), (n, 1))
    live = np.arange(n)
    for step in range(STEPS):
        if not len(live):
            break
        x, y = sx[live], sy[live]
        d0, dx, dy = _with_slopes(P, x, y, smooth, L)
        rx, ry = x + d0[:, 0] - px[live], y + d0[:, 1] - py[live]
        err = np.sqrt(rx * rx + ry * ry)
        a, b, c, e = 1 + dx[:, 0], dy[:, 0], dx[:, 1], 1 + dy[:, 1]
        better = err < best[live]
        k = live[better]
        best[k], bx[k], by[k] = err[better], x[better], y[better]
        J[k] = np.column_stack([a[better], b[better], c[better], e[better]])
        go = err > 1e-9
        live, x, y, rx, ry, err = live[go], x[go], y[go], rx[go], ry[go], err[go]
        a, b, c, e = a[go], b[go], c[go], e[go]
        det = a * e - b * c
        ok = np.abs(det) > 1e-6
        safe = np.where(ok, det, 1.0)
        ux = np.where(ok, (e * rx - b * ry) / safe, rx)
        uy = np.where(ok, (a * ry - c * rx) / safe, ry)
        far = np.sqrt(ux * ux + uy * uy)
        cut = np.where(far > 0.2, 0.2 / np.maximum(far, 1e-300), 1.0)
        nx, ny = x - ux * cut, y - uy * cut
        lazy = ok & (err <= LAZY)
        f = live[lazy]
        bx[f], by[f], best[f] = nx[lazy], ny[lazy], err[lazy] * err[lazy]
        live, nx, ny = live[~lazy], nx[~lazy], ny[~lazy]
        sx[live], sy[live] = nx, ny
    return bx, by, best, J


def warped(notes, at, low, now, rc, which, pals, pick, box, own, laps=None):
    """rc's Warp applied to the colours `now`: each note takes its fetch's colour. Hidden or strength 0: now as it
    is."""
    from notes import liquify as lq
    from notes.recolour import carry, leaders
    wp = clean_warp(rc.get("warp"))
    if not shows(wp) or not len(at):
        return now
    a = inverse_map(wp)
    shown = lq.shown_places(notes, at, rc)
    f = full(wp)
    w = lq._where(shown, rc, box, own, {"strength": 100.0, "on": True, "edge": f["edge"],
                                       "soft": f["edges"] == "smooth"}, now)
    w["exact"] = solver(wp)  # each note's exact fetch, not the map's blend (exact_offsets)
    idx = np.flatnonzero(lq.touched(a, w["x"], w["y"]))
    if not len(idx):
        return now
    src = lq.found(w, a, shown, idx, w["x"][idx], w["y"][idx], rc, box, own, now)
    new = np.array(now)
    new[idx] = lq._taken(now, idx, src, pals, rc)
    lead = leaders(at, rc["by"]) if rc.get("by") else None
    if lead is not None:
        new = new[lead]
    carry(laps, src, idx, lead)
    return lq._apart(notes, low, new, pals, pick)


GRIDS = ((3, 3), (4, 4), (5, 5))  # (across, up) sizes in the window's list; Custom… for others


def refit(wp, cols, rows):
    """A clean Warp re-fitted onto a cols x rows grid, bend as close as the grid allows (user 2026-11-09: nothing lost).
    None when there's no Warp. New lines are even."""
    wp = clean_warp(wp)
    if not wp:
        return None
    cols, rows = int(cols), int(rows)
    if (cols, rows) == size(wp) and uneven(wp) is None:
        return wp
    return _fit(wp, None, None, cols, rows)


def _fit(wp, X, Y, cols, rows):
    """Least-squares refit onto cols x rows cells, lines X / Y (None = even); handles and inner controls left out. None
    when nothing is left."""
    c0, r0 = size(wp)
    L0 = uneven(wp) or (None, None)
    smooth = full(wp)["smooth"]
    sx = REFIT_STEPS * max(_cells_seen(X, cols), _cells_seen(L0[0], c0)) + 1
    sy = REFIT_STEPS * max(_cells_seen(Y, rows), _cells_seen(L0[1], r0)) + 1
    yy, xx = np.mgrid[0:sy, 0:sx]
    x, y = (xx / (sx - 1)).ravel(), (yy / (sy - 1)).ravel()
    G, kind = shape_of(wp, strength=False)
    want = bend_at(G, x, y, kind, uneven(wp))  # (sy * sx spots, 2 = x and y)
    wp = {k: v for k, v in wp.items() if k not in ("h", "corners", "in", "xs", "ys")}
    # bend = points x weight across x weight up, so each way solves on its own
    Bx = _weights(xx[0] / (sx - 1), cols, smooth, X)
    By = _weights(yy[:, 0] / (sy - 1), rows, smooth, Y)
    W = want.reshape(sy, sx, 2)
    px, py = np.linalg.pinv(Bx), np.linalg.pinv(By)
    P = np.einsum("aj,jkd,bk->abd", py, W, px)
    out = dict(wp, cols=cols, rows=rows, pts=P.reshape(-1, 2).tolist())
    if X is not None:
        out["xs"] = X[1:-1].tolist()
    if Y is not None:
        out["ys"] = Y[1:-1].tolist()
    return clean_warp(out)


def _weights(t, cells, smooth, L=None):
    """Weight of each point of a 1-D grid of `cells` cells (lines L, None = even) at spots t (0..1); shape (len(t),
    cells + 1)."""
    m = cells + 1
    out = np.empty((len(t), m))
    for i in range(m):
        unit = np.zeros((1, m, 2))
        unit[0, i, 0] = 1.0
        out[:, i] = bend_at(np.repeat(unit, 2, 0), t, np.zeros_like(t), smooth, None if L is None else (L, None))[:, 0]
    return out


def _cut(C, k, t):
    """C with the cubic of columns 3k .. 3k + 3 cut in two at t (de Casteljau); 3 columns more."""
    p0, p1, p2, p3 = (C[:, 3 * k + a] for a in range(4))
    a, b, c = p0 + (p1 - p0) * t, p1 + (p2 - p1) * t, p2 + (p3 - p2) * t
    d, e = a + (b - a) * t, b + (c - b) * t
    f = d + (e - d) * t
    mid = np.stack([a, d, f, e, c], 1)
    return np.concatenate([C[:, :3 * k + 1], mid, C[:, 3 * k + 3:]], 1)


def split(wp, way, at):
    """wp with a new grid line at `at` (0..1 box units): way "x" = up the box (one more column), "y" = across (one more
    row). Bend kept exactly (user 2026-11-09: nothing moves). None at the cell limit or within MIN_GAP of a line or the
    edge; numbers rounded to DIGITS."""
    w = clean_warp(wp, keep=True)
    if not w or way not in ("x", "y"):
        return None
    across = way == "x"
    c, r = size(w)
    n = c if across else r
    if n >= MOST_CELLS or not number(at):
        return None
    L = lines(w)[0 if across else 1]
    at = round(float(at), DIGITS) + 0.0
    if np.abs(L - at).min() < MIN_GAP - 1e-12:
        return None
    k = int(np.searchsorted(L, at, "right") - 1)
    t = (at - L[k]) / (L[k + 1] - L[k])
    new_l = [float(v) for v in L[1:k + 1]] + [at] + [float(v) for v in L[k + 1:-1]]
    c2, r2 = (c + 1, r) if across else (c, r + 1)

    def renumber(p):
        i, j = p % (c + 1), p // (c + 1)
        if across:
            i += i > k
        else:
            j += j > k
        return j * (c2 + 1) + i
    out = {key: v for key, v in w.items() if key not in ("h", "corners", "in", "pts")}
    out.update(cols=c2, rows=r2, **{("xs" if across else "ys"): new_l})
    if not netted(w) and not full(w)["smooth"]:  # straight cells: new points on the straight line
        P = offsets(w, strength=False)
        if not across:
            P = P.transpose(1, 0, 2)
        P = np.concatenate([P[:, :k + 1], (P[:, k] * (1 - t) + P[:, k + 1] * t)[:, None], P[:, k + 1:]], 1)
        if not across:
            P = P.transpose(1, 0, 2)
        return clean_warp(dict(out, pts=P.reshape(-1, 2).tolist()), keep=True)
    C = net(w, strength=False)
    C = _cut(C, k, t) if across else _cut(C.transpose(1, 0, 2), k, t).transpose(1, 0, 2)
    P = C[::3, ::3]
    R = np.zeros(P.shape[:2] + (4, 2))
    R[:, :-1, 1] = C[::3, 1::3] - P[:, :-1]
    R[:, 1:, 0] = C[::3, 2::3] - P[:, 1:]
    R[:-1, :, 3] = C[1::3, ::3] - P[:-1]
    R[1:, :, 2] = C[2::3, ::3] - P[1:]
    smooth = full(w)["smooth"]
    off = np.abs(R - untouched(P, smooth)).max(3) > TINY
    h = [[int(j * (c2 + 1) + i), int(s), float(R[j, i, s, 0]), float(R[j, i, s, 1])]
         for j, i, s in np.argwhere(off) if side_ok(i, j, s, c2, r2)]
    out["pts"] = P.reshape(-1, 2).tolist()
    if h:
        out["h"] = h
    if w.get("corners"):
        out["corners"] = [renumber(p) for p in w["corners"]]
    got = clean_warp(out, keep=True)
    if got is None:
        return None
    # inner controls the new sides need; saved as "in"
    B = net(got, strength=False)
    inner = []
    for j in range(r2):
        for i in range(c2):
            for s in range(4):
                b, a = divmod(s, 2)
                d = C[3 * j + 1 + b, 3 * i + 1 + a] - B[3 * j + 1 + b, 3 * i + 1 + a]
                if np.abs(d).max() > IN_TINY:
                    inner.append([j * c2 + i, s, float(d[0]), float(d[1])])
    if inner:
        got = clean_warp(dict(got, **{"in": inner}), keep=True)
    return got


def split_mirrored(wp, way, at):
    """split() at `at` and at its mirror 1 - at (user 2026-11-09: adds both lines; near the middle, one line on the
    middle). None when either can't be made (user 2026-11-10: never a lopsided grid under Mirror)."""
    if not number(at):
        return None
    if abs(float(at) - 0.5) < MIN_GAP / 2:
        return split(wp, way, 0.5)
    got = split(wp, way, at)
    if got is None:
        return None
    other = round(1.0 - round(float(at), DIGITS), DIGITS) + 0.0
    X, Y = lines(got)
    if np.any(np.abs((X if way == "x" else Y) - other) < 1e-7):
        return got
    return split(got, way, other)


def remove_line(wp, way, k):
    """wp without inner grid line k (1 .. n - 1, counted from the left / bottom edge) of way "x" or "y", the bend
    re-fitted onto the rest. None when there's no such line or nothing's left."""
    w = clean_warp(wp, keep=True)
    if not w or way not in ("x", "y"):
        return None
    across = way == "x"
    c, r = size(w)
    n = c if across else r
    if not number(k) or k != int(k) or not 1 <= k <= n - 1:
        return None
    X, Y = lines(w)
    L = np.delete(X if across else Y, int(k))
    even = np.allclose(L, np.arange(n) / (n - 1), atol=1e-9, rtol=0)
    if across:
        X = None if even else L
        Y = uneven(w)[1] if uneven(w) else None
        cols, rows = c - 1, r
    else:
        Y = None if even else L
        X = uneven(w)[0] if uneven(w) else None
        cols, rows = c, r - 1
    return _fit(w, X, Y, cols, rows)


def remove_mirrored(wp, way, k):
    """remove_line() of line k and its mirror n - k (when different)."""
    w = clean_warp(wp, keep=True)
    if not w or way not in ("x", "y"):
        return None
    n = size(w)[0 if way == "x" else 1]
    if not number(k) or k != int(k) or not 1 <= k <= n - 1:
        return None
    got = remove_line(w, way, k)
    if n - k == k:
        return got
    if got is None:  # None = nothing left moved: the line comes off a flat grid instead
        c, r = size(w)
        got = dict(empty(c - (way == "x"), r - (way == "y")),
                   **{key: w[key] for key in ("smooth", "strength", "on", "edge", "edges", "folds", "xs", "ys")
                      if key in w and key != ("xs" if way == "x" else "ys")})
        L = lines(w)[0 if way == "x" else 1]
        got["xs" if way == "x" else "ys"] = [float(v) for v in np.delete(L, int(k))[1:-1]]
    # mirror's number on the grid left (one less past k); None = no Warp left
    m = n - k - 1 if n - k > k else n - k
    return remove_line(got, way, m)


REFIT_STEPS = 8


KIND_KEYS = ("moves", "bend_colours", "chop")  # keys kept: moves (Shape), bend_colours (Colours, user 2026-11-17), chop
# (Cut notes where bent)


def kind_kept(new, old):
    """new Warp with old's KIND_KEYS added; new as it is when it has moves already"""
    if not new or not isinstance(old, dict) or "moves" in new:
        return new
    return dict(new, **{k: old[k] for k in KIND_KEYS if k in old})


def shows(d):
    """d if it bends anything shown (on, strength above 0, not a flat 0 % preset), else None."""
    if not d or d.get("on") is False or d.get("strength", DEFAULTS["strength"]) == 0:
        return None
    p = d.get("preset")
    if (p and p[1] == 0 and not d.get("h") and not d.get("in")
            and not any(v for q in d.get("pts", ()) for v in q)):  # preset at Bend 0 %: nothing bends
        return None
    return d


def blend(x, y, f):
    """Step f (0 = x, 1 = y) between two Warps (None = unmoved, so the other fades in / out); points blended on the
    nearer end's grid, strength blended. None when nothing's moved."""
    x, y = clean_warp(x), clean_warp(y)
    if not x and not y:
        return None
    near = (x if f < 0.5 else y) or x or y
    c, r = size(near)
    jj, ii = np.mgrid[0:r + 1, 0:c + 1]
    if uneven(near) is None:
        u, v = (ii / c).ravel(), (jj / r).ravel()
    else:  # split grid: its points at its own lines
        X, Y = lines(near)
        u, v = X[ii].ravel(), Y[jj].ravel()

    def alike(d):  # same grid as the nearer end: taken as they are
        return size(d) == (c, r) and d.get("xs") == near.get("xs") and d.get("ys") == near.get("ys")

    def on_grid(d):
        if not d:
            return np.zeros((r + 1, c + 1, 2))
        if alike(d):
            return offsets(d, strength=False)
        G, kind = shape_of(d, strength=False)
        return bend_at(G, u, v, kind, uneven(d)).reshape(r + 1, c + 1, 2)
    # hidden / 0 % ends count as unmoved (else their bend showed up halfway); both such ends are blended as they are
    xs, ys = shows(x), shows(y)
    if xs or ys:
        x, y = xs, ys
    px, py = on_grid(x), on_grid(y)
    P = px * (1 - f) + py * f
    sx = (x or y).get("strength", DEFAULTS["strength"])
    sy = (y or x).get("strength", DEFAULTS["strength"])
    out = {k: v for k, v in near.items() if k not in ("h", "corners", "in")}
    smooth = full(near)["smooth"]
    if netted(x or {}) or netted(y or {}):  # handles blended like the points; an end without them, or on another grid,
        # counts as untouched; inner controls too
        def rel(d, Pd):
            return handle_rel(d) if d and alike(d) else untouched(Pd, smooth)
        R = rel(x, px) * (1 - f) + rel(y, py) * f
        diff = np.abs(R - untouched(P, smooth)).max(3) > 1e-9
        h = [[int(j * (c + 1) + i), int(s), float(R[j, i, s, 0]), float(R[j, i, s, 1])]
             for j, i, s in np.argwhere(diff) if side_ok(i, j, s, c, r)]
        if h:
            out["h"] = h
            if near.get("corners"):
                out["corners"] = near["corners"]

        def ins(d):
            D = np.zeros((r * c, 4, 2))
            for k, s, dx, dy in ((d or {}).get("in", ()) if d and alike(d) else ()):
                D[k, s] = dx, dy
            return D
        D = ins(x) * (1 - f) + ins(y) * f
        inner = [[int(k), int(s), float(D[k, s, 0]), float(D[k, s, 1])] for k, s in np.argwhere(np.abs(D).max(2) > 0)]
        if inner:
            out["in"] = inner
    return clean_warp(dict(out, pts=P.reshape(-1, 2).tolist(), strength=sx + (sy - sx) * f))
