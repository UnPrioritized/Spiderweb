"""Bézier curves with anchors and handles (a pen tool), as used by Curve shapes, the drawer's curves and the funnel's curves:
sampling, adding / removing anchors, pen tool editing, symmetric curves, and fitting a curve with as few anchors as
possible to a list of points.

A curve is a flat list of points [anchor, handle, handle, anchor, handle, handle, anchor, ...]: every third point
(0, 3, 6, ...) is an anchor the curve goes through, and the two points between two anchors are the handles: the
out handle of the anchor before and the in handle of the anchor after."""

import math

import numpy as np


def anchor_count(pts):
    return (len(pts) - 1) // 3 + 1


def seg_point(p0, p1, p2, p3, t):
    mt = 1 - t
    a, b, c, d = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
    return (a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1])


def segments(pts):
    return [pts[i:i + 4] for i in range(0, len(pts) - 3, 3)]


def sample(pts, n=48):
    """Points along the curve, n per segment; must match seg_point exactly (same sum order, a test checks it). NumPy:
    500 long curves took 15 s point by point."""
    out = [tuple(pts[0])]
    segs = (len(pts) - 1) // 3
    if segs < 1:
        return out
    p = np.asarray(pts[:3 * segs + 1], float)
    p0, p1, p2, p3 = (p[k:3 * segs + k:3][:, None, :] for k in range(4))
    t = (np.arange(1, n + 1) / n)[None, :, None]
    mt = 1 - t
    a, b, c, d = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
    got = a * p0 + b * p1 + c * p2 + d * p3
    return out + list(map(tuple, got.reshape(-1, 2).tolist()))


def _lerp(a, b, t):
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]


def split(pts, s, t):
    """New anchor at t (0..1) on segment s; the shape stays exactly the same."""
    p0, p1, p2, p3 = pts[3 * s:3 * s + 4]
    a, b, c = _lerp(p0, p1, t), _lerp(p1, p2, t), _lerp(p2, p3, t)
    d, e = _lerp(a, b, t), _lerp(b, c, t)
    return [list(p) for p in pts[:3 * s + 1]] + [a, d, _lerp(d, e, t), e, c] + [list(p) for p in pts[3 * s + 3:]]


def remove_anchor(pts, a):
    """Without anchor a and its two handles (not the ends)."""
    i = 3 * a
    return [list(p) for p in pts[:i - 1] + pts[i + 2:]]


def handle_anchor(i):
    """The anchor a handle point belongs to."""
    return i - 1 if i % 3 == 1 else i + 1


# ---------------------------------------------------------------- symmetric curves
# Symmetric curve: odd anchor count, point i pairs with len-1-i. turn = S shape, mirror = arch, flip = closed curve
# across its start's x line. axis: 0 = time, 1 = pitch (zoom-proof), None = exact mirror (only for a board with the same
# scale both ways, like the drawer).

class Symmetry:
    def __init__(self, pts, mode, axis):
        (ax, ay), (bx, by) = pts[0], pts[-1]
        self.mode = mode
        self.m = ((ax + bx) / 2, (ay + by) / 2)
        d = self.d = ((bx - ax) / 2, (by - ay) / 2)
        self.w = (1.0, 0.0) if axis == 0 else (0.0, 1.0) if axis == 1 else (-d[1], d[0])
        self.det = d[0] * self.w[1] - d[1] * self.w[0]
        self.ok = abs(self.det) > 1e-12 if mode == "mirror" else True
        if mode == "flip":
            self.m = (ax, ay)

    def split(self, v):
        """Vector v as (alpha, beta): its parts along d and along w (w = mirror line)."""
        d, w = self.d, self.w
        return (v[0] * w[1] - v[1] * w[0]) / self.det, (d[0] * v[1] - d[1] * v[0]) / self.det

    def join(self, alpha, beta):
        return [alpha * self.d[0] + beta * self.w[0], alpha * self.d[1] + beta * self.w[1]]

    def reflect(self, p):
        m = self.m
        if self.mode == "turn":
            return [2 * m[0] - p[0], 2 * m[1] - p[1]]
        if self.mode == "flip":
            return [p[0], 2 * m[1] - p[1]]
        alpha, beta = self.split((p[0] - m[0], p[1] - m[1]))
        v = self.join(-alpha, beta)
        return [m[0] + v[0], m[1] + v[1]]

    def onto_line(self, p):
        """Nearest spot for the middle anchor: the middle point (turn) or the mirror line."""
        if self.mode == "turn":
            return list(self.m)
        if self.mode == "flip":
            return [p[0], self.m[1]]
        _, beta = self.split((p[0] - self.m[0], p[1] - self.m[1]))
        v = self.join(0, beta)
        return [self.m[0] + v[0], self.m[1] + v[1]]

    def flat(self, anchor, h):
        """Middle handle on a mirrored curve: along the ends' direction, so an arch's top is round (flip: straight up or
        down)."""
        if self.mode == "flip":
            return [anchor[0], h[1]]
        alpha, _ = self.split((h[0] - anchor[0], h[1] - anchor[1]))
        v = self.join(alpha, 0)
        return [anchor[0] + v[0], anchor[1] + v[1]]


def symmetric(pts, sharp, mode, axis, source=0):
    """Copies one half (source 0 = from the start, 1 = from the end) onto the other; returns (pts, sharp)."""
    n = len(pts)
    if n < 7 or (n - 1) % 6:
        return pts, sharp
    sym = Symmetry(pts, mode, axis)
    if not sym.ok:
        return pts, sharp
    pts = [list(p) for p in pts]
    c = (n - 1) // 2
    mid = c // 3
    last = anchor_count(pts) - 1
    mine = range(1, c - 1) if source == 0 else range(c + 2, n - 1)
    for i in mine:
        pts[n - 1 - i] = sym.reflect(pts[i])
    new = sym.onto_line(pts[c])
    h = c - 1 if source == 0 else c + 1
    hp = [pts[h][0] + new[0] - pts[c][0], pts[h][1] + new[1] - pts[c][1]]
    pts[c] = new
    smooth_mid = mode == "turn" or mid not in sharp
    if mode in ("mirror", "flip") and smooth_mid:
        hp = sym.flat(new, hp)
    pts[h] = hp
    pts[2 * c - h] = sym.reflect(hp)
    side = [a for a in sharp if (a < mid if source == 0 else a > mid)]
    sharp = sorted(set(side + [last - a for a in side] + ([] if smooth_mid else [mid])))
    return pts, sharp


def make_symmetric(pts, sharp, mode, axis, source=0):
    """Like symmetric, first adding a middle anchor if there is none."""
    segs = len(segments(pts))
    if segs % 2:
        s = segs // 2
        pts = split(pts, s, 0.5)
        sharp = [a + 1 if a > s else a for a in sharp]
    return symmetric(pts, sharp, mode, axis, source)


# ---------------------------------------------------------------- pen tool editing
# Curve dict: "pts", optional "sharp" (corner anchors), "sym", "gaps" (undrawn segments), "splits" (section starts).
# to_screen / from_screen map points to the screen and back; exact: exact mirror.

def piece_ends(c):
    """Anchors that end a piece: the two ends and both sides of each gap."""
    last = anchor_count(c["pts"]) - 1
    return {0, last} | {g for g in c.get("gaps", ())} | {g + 1 for g in c.get("gaps", ())}


def fixed_anchors(c):
    """Anchors that can't be removed: piece ends and section starts."""
    return piece_ends(c) | set(c.get("splits", ()))


def shift_marks(c, after, d):
    """Moves gap and split numbers after `after` by d."""
    for key in ("gaps", "splits"):
        if c.get(key):
            c[key] = [a + d if a > after else a for a in c[key]]

def set_sharp(c, sharp):
    if sharp:
        c["sharp"] = sorted(set(sharp))
    else:
        c.pop("sharp", None)


def sym_axis(pts, to_screen, exact=False):
    """Mirror line direction as seen on screen: 1 = up and down, 0 = left to right; None if exact."""
    if exact:
        return None
    (ax, ay), (bx, by) = to_screen(pts[0]), to_screen(pts[-1])
    return 1 if abs(bx - ax) >= abs(by - ay) else 0


def held_axis(c, to_screen, exact=False):
    """Mirror line direction before an edit: the one the curve is mirrored across now (user: the other half jumped after
    a zoom); screen direction only when that can't be told."""
    pts = c["pts"]
    screen = sym_axis(pts, to_screen, exact)
    n = len(pts)
    if exact or c.get("sym") != "mirror" or n < 7 or (n - 1) % 6:
        return screen
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    near = 1e-7 * max(1.0, max(xs) - min(xs), max(ys) - min(ys), *map(abs, xs + ys))
    fits = []
    for axis in (0, 1):
        sym = Symmetry(pts, "mirror", axis)
        mid = pts[(n - 1) // 2]
        if sym.ok and math.dist(sym.onto_line(mid), mid) <= near and all(
                math.dist(sym.reflect(pts[j]), pts[n - 1 - j]) <= near for j in range(1, (n - 1) // 2)):
            fits.append(axis)
    return fits[0] if len(fits) == 1 else screen


def keep_symmetric(c, i, to_screen, exact=False, axis="screen"):
    """Copies the half point i is in onto the other half; True if the curve is symmetric. axis: from held_axis, or
    "screen"."""
    if not c.get("sym"):
        return False
    source = 1 if i > (len(c["pts"]) - 1) // 2 else 0
    if axis == "screen":
        axis = sym_axis(c["pts"], to_screen, exact)
    c["pts"], sharp = symmetric(c["pts"], c.get("sharp", []), c["sym"], axis, source)
    set_sharp(c, sharp)
    return True


def drag_point(c, i, new, alt, to_screen, from_screen, exact=False):
    """Drags point i to new: an anchor takes its handles along; on a smooth anchor the other handle turns to match (alt:
    sharp corner, this handle alone)."""
    axis = held_axis(c, to_screen, exact)
    pts, sharp = c["pts"], c.get("sharp", [])
    n = len(pts)
    if i % 3 == 0:
        d = [new[0] - pts[i][0], new[1] - pts[i][1]]
        if alt:
            for j in (i - 1, i + 1):
                if 0 <= j < n:
                    s = 1 if j > i else -1
                    pts[j] = [pts[i][0] + s * d[0], pts[i][1] + s * d[1]]
            set_sharp(c, [a for a in sharp if a != i // 3])
        else:
            for j in (i - 1, i, i + 1):
                if 0 <= j < n:
                    pts[j] = [pts[j][0] + d[0], pts[j][1] + d[1]]
    else:
        pts[i] = list(new)
        a = handle_anchor(i)
        if 0 < a < n - 1 and a // 3 not in sharp:
            if alt:
                set_sharp(c, sharp + [a // 3])
            else:
                other = 2 * a - i
                (ax, ay), (hx, hy), (ox, oy) = to_screen(pts[a]), to_screen(new), to_screen(pts[other])
                d, length = math.hypot(hx - ax, hy - ay), math.hypot(ox - ax, oy - ay)
                if d > 0 and length > 0:
                    pts[other] = list(from_screen(ax - (hx - ax) / d * length, ay - (hy - ay) / d * length))
    keep_symmetric(c, i, to_screen, exact, axis)


def add_anchor(c, seg, t, new, to_screen, exact=False):
    """New anchor at t on segment seg, moved to new; a symmetric curve gets one on the other half too. False if nothing
    was added."""
    if t in (0, 1):
        return False
    axis = held_axis(c, to_screen, exact)
    pts, sharp = c["pts"], c.get("sharp", [])
    splits = [(seg, t)]
    if c.get("sym"):
        splits.append((len(segments(pts)) - 1 - seg, 1 - t))
    at = 3 * (seg + 1)
    if seg in c.get("gaps", ()):
        return False
    for s, tt in sorted(splits, reverse=True):  # Later cut first, so the earlier keeps its number.
        pts = split(pts, s, tt)
        sharp = [a + 1 if a > s else a for a in sharp]
        shift_marks(c, s, 1)
        if s < seg:
            at += 3
    d = [new[0] - pts[at][0], new[1] - pts[at][1]]
    for j in (at - 1, at, at + 1):
        pts[j] = [pts[j][0] + d[0], pts[j][1] + d[1]]
    c["pts"] = pts
    set_sharp(c, sharp)
    keep_symmetric(c, at, to_screen, exact, axis)
    return True


def add_anchor_pair(c, seg, t, new, fn):
    """add_anchor for a self-mirrored curve: fn(u, v) gives the mirror point, and the mirror anchor is added too."""
    pts, sharp = c["pts"], c.get("sharp", [])
    if t in (0, 1) or seg in c.get("gaps", ()):
        return False
    s2, t2 = len(segments(pts)) - 1 - seg, 1 - t
    if (s2, t2) == (seg, t):  # Middle segment's one anchor: it lies on the mirror line.
        m = fn(*new)
        return add_anchor(c, seg, t, ((new[0] + m[0]) / 2, (new[1] + m[1]) / 2), None, exact=True)
    if s2 == seg:  # Both on the middle segment: later cut first, the earlier one rescaled to what is left.
        cuts = [(seg, max(t, t2)), (seg, min(t, t2) / max(t, t2))]
    else:
        cuts = sorted([(seg, t), (s2, t2)], reverse=True)
    for s, tt in cuts:
        pts = split(pts, s, tt)
        sharp = [a + 1 if a > s else a for a in sharp]
        shift_marks(c, s, 1)
    at = 3 * (seg + 1 + ((s2, t2) < (seg, t)))
    d = [new[0] - pts[at][0], new[1] - pts[at][1]]
    for j in (at - 1, at, at + 1):
        pts[j] = [pts[j][0] + d[0], pts[j][1] + d[1]]
        pts[len(pts) - 1 - j] = list(fn(*pts[j]))
    c["pts"] = pts
    set_sharp(c, sharp)
    return True


def can_delete(c, i):
    """What right-click on point i does: "anchor" removed, "handle" pulled back in, "middle" kept (symmetric), None =
    ends and their handles."""
    n = len(c["pts"])
    a = handle_anchor(i) if i % 3 else i
    if not 0 < a < n - 1 or a // 3 in piece_ends(c) or not i % 3 and a // 3 in fixed_anchors(c):
        return None
    if i % 3:
        return "handle"
    return "middle" if c.get("sym") and a == (n - 1) // 2 else "anchor"


def delete_point(c, i, to_screen, exact=False):
    """Right-click on point i: removes an anchor (and its mirror partner), or pulls a handle back into its anchor as a
    sharp corner."""
    what = can_delete(c, i)
    axis = held_axis(c, to_screen, exact)
    pts, sharp = c["pts"], c.get("sharp", [])
    if what == "anchor":
        a = i // 3
        for k in sorted({a} | ({anchor_count(pts) - 1 - a} if c.get("sym") else set()), reverse=True):
            pts = remove_anchor(pts, k)
            sharp = [b - 1 if b > k else b for b in sharp if b != k]
            shift_marks(c, k, -1)
        c["pts"] = pts
        set_sharp(c, sharp)
    elif what == "handle":
        a = handle_anchor(i)
        pts[i] = list(pts[a])
        set_sharp(c, sharp + [a // 3])
    else:
        return
    keep_symmetric(c, i, to_screen, exact, axis)


def set_symmetry(c, mode, source, to_screen, exact=False):
    """Symmetric halves on (mode "mirror" / "turn") or off (None); half `source` (0 = start, 1 = end) keeps its
    shape."""
    if mode is None:
        c.pop("sym", None)
        return
    pts, sharp = make_symmetric(c["pts"], c.get("sharp", []), mode, sym_axis(c["pts"], to_screen, exact),
                                source)
    c["pts"], c["sym"] = pts, mode
    set_sharp(c, sharp)


def half_at(pts, to_screen, x, y):
    """Half (0 = start, 1 = end) nearest to screen point (x, y)."""
    seg, t, _ = nearest(pts, to_screen, x, y)
    return 1 if (seg + t) * 2 > len(segments(pts)) else 0


def pen_handles(pts, selected=True, gaps=()):
    """[(point number, "ctrl" / "anchor" / "end")] to draw in order: handles (between anchors only when pulled out),
    anchors, ends; only the ends when not selected. gaps: undrawn segments."""
    n = len(pts)
    ends = {0, n - 1} | {3 * g for g in gaps} | {3 * g + 3 for g in gaps}
    if not selected:
        return [(i, "end") for i in sorted(ends)]
    ctrls = [(i, "ctrl") for i in range(n) if i % 3 and (i - 1) // 3 not in gaps and
             (handle_anchor(i) in ends or pts[i] != pts[handle_anchor(i)])]
    return ctrls + [(i, "anchor") for i in range(3, n - 1, 3) if i not in ends] + [(i, "end") for i in sorted(ends)]


def handle_lines(pts, gaps=()):
    """Handle lines to draw, as (anchor point, handle point) pairs."""
    return [(pts[handle_anchor(i)], p) for i, p in enumerate(pts)
            if i % 3 and (i - 1) // 3 not in gaps and p != pts[handle_anchor(i)]]


def nearest(pts, to_screen, x, y, n=64, gaps=()):
    """(segment, t, distance) of the nearest sampled point to screen (x, y); gaps: segments skipped."""
    best = None
    for s, seg in enumerate(segments(pts)):
        if s in gaps:
            continue
        for i in range(n + 1):
            sx, sy = to_screen(seg_point(*seg, i / n))
            d = math.hypot(sx - x, sy - y)
            if best is None or d < best[2]:
                best = (s, i / n, d)
    return best


def nearest_exact(pts, to_screen, x, y, n=64, gaps=()):
    """Like nearest, but each sampled dip is refined: 64 samples can miss the true nearest on a big spiral (case
    671275067)."""
    def dist(seg, t):
        sx, sy = to_screen(seg_point(*seg, t))
        return math.hypot(sx - x, sy - y)
    dips, low = [], math.inf
    for s, seg in enumerate(segments(pts)):
        if s in gaps:
            continue
        xy = [to_screen(seg_point(*seg, i / n)) for i in range(n + 1)]
        d = [math.hypot(sx - x, sy - y) for sx, sy in xy]
        step = max(math.dist(xy[i], xy[i + 1]) for i in range(n))  # The true nearest is at most one step nearer than
        # its sample.
        low = min(low, min(d))
        dips += [(d[i] - step, s, seg, i) for i in range(n + 1)
                 if not ((i and d[i - 1] < d[i]) or (i < n and d[i + 1] < d[i]))]
    best = None
    for reach, s, seg, i in sorted(dips, key=lambda x: x[0]):
        if reach > low or (best is not None and reach > best[2]):
            continue
        lo, hi = max(0.0, (i - 1) / n), min(1.0, (i + 1) / n)
        for _ in range(40):  # Golden-section search.
            m1, m2 = hi - (hi - lo) * 0.618034, lo + (hi - lo) * 0.618034
            if dist(seg, m1) < dist(seg, m2):
                hi = m2
            else:
                lo = m1
        t = (lo + hi) / 2
        got = (s, t, dist(seg, t))
        if best is None or got[2] < best[2]:
            best = got
    return best


def resample(points, n=300):
    """The polyline as n+1 points evenly spaced along its length."""
    lens = [0.0]
    for a, b in zip(points, points[1:]):
        lens.append(lens[-1] + math.dist(a, b))
    total = lens[-1]
    if total == 0:
        return [tuple(points[0]), tuple(points[-1])]
    out, j = [], 0
    for i in range(n + 1):
        L = total * i / n
        while j < len(lens) - 2 and lens[j + 1] < L:
            j += 1
        seg = lens[j + 1] - lens[j]
        t = 0.0 if seg == 0 else (L - lens[j]) / seg
        out.append(tuple(_lerp(points[j], points[j + 1], t)))
    return out


def difference(pts_a, pts_b):
    """Largest distance between two curves, compared at 100 even points along each."""
    a, b = resample(sample(pts_a), 100), resample(sample(pts_b), 100)
    return max(math.dist(p, q) for p, q in zip(a, b))


# ---------------------------------------------------------------- fitting (Philip Schneider's algorithm)

FIT_SAMPLES = (300, 20000)  # Points the fit samples: at least FIT_SAMPLES[0], about FIT_SAMPLES[1] at most (points
# added between the given ones).


def _fill_in(pts, tol):
    """Adds points between far-apart ones (given points kept, so tips stay); none added when there are many (spreading
    lost loops)."""
    if len(pts) >= FIT_SAMPLES[1]:
        return pts
    gaps = np.hypot(*(pts[1:] - pts[:-1]).T)
    total = gaps.sum()
    step = max(min(tol * 2, total / FIT_SAMPLES[0]), total / FIT_SAMPLES[1])
    cuts = np.maximum(1, np.ceil(gaps / step).astype(int))
    t = np.concatenate([np.arange(c) / c for c in cuts])
    at = np.repeat(np.arange(len(gaps)), cuts)
    return np.vstack([pts[at] + (pts[at + 1] - pts[at]) * t[:, None], pts[-1:]])


FIT_CORNER = math.radians(50)  # Turns above this within a short stretch are sharp corners.


def _directions(pts, w):
    """Unit vectors (come, go) per point: the path's direction in and out, looking w along it."""
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*(pts[1:] - pts[:-1]).T))])

    def along(d):
        t = np.clip(s + d, 0.0, s[-1])
        return np.stack([np.interp(t, s, pts[:, 0]), np.interp(t, s, pts[:, 1])], 1)
    come, go = _unit_rows(pts - along(-w)), _unit_rows(along(w) - pts)
    come[0], go[-1] = go[0], come[-1]
    return come, go


def _corners(come, go, pts, w):
    """Point numbers of sharp turns: the sharpest point of each turn."""
    turn = np.arccos(np.clip((come * go).sum(1), -1.0, 1.0))
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*(pts[1:] - pts[:-1]).T))])
    out = []
    taken = np.zeros(len(pts), bool)  # Points within w of a found corner are skipped.
    for i in np.argsort(-turn, kind="stable"):
        if turn[i] <= FIT_CORNER:
            break
        if 0 < i < len(pts) - 1 and not taken[i]:
            out.append(int(i))
            taken[np.searchsorted(s, s[i] - w, "left"):np.searchsorted(s, s[i] + w, "right")] = True
    return sorted(out)


def _fit_one(part, t_left, t_right, tol):
    """One curve piece through the points, ends along the given directions; returns (piece, max error)."""
    u = _chord_params(part)
    bez = _generate(part, u, t_left, t_right)
    err, _ = _max_error(part, bez, u)
    if tol < err < tol * 16:
        for _ in range(8):
            u = _newton(bez, part, u)
            bez = _generate(part, u, t_left, t_right)
            before, (err, _) = err, _max_error(part, bez, u)
            if err <= tol or err > before * 0.9:  # Stop when it fits or stops improving.
                break
    return bez, err


def fit(points, tol=0.003, sharp=None, end_dir=None):
    """Flat curve through the first and last point, within tol of all points, with few anchors; corners go into sharp if
    given; end_dir = direction at the end, if known."""
    pts = [tuple(points[0])]
    for p in points[1:]:
        if math.dist(p, pts[-1]) > 1e-9:
            pts.append(tuple(p))
    if len(pts) < 2:
        p = pts[0]
        return [list(p), list(p), list(p), list(p)]
    pts = _fill_in(np.array(pts, float), tol)
    w = tol * 4
    come, go = _directions(pts, w)
    if end_dir is not None and math.hypot(*end_dir) > 1e-12:
        come[-1] = np.asarray(end_dir, float) / math.hypot(*end_dir)
    corners = _corners(come, go, pts, w)
    ends = [0] + corners + [len(pts) - 1]
    smooth = _unit_rows(come + go)
    out = [pts[0].tolist()]
    reach = 4  # How far the last piece reached: the next one likely reaches about as far.
    for first, last in zip(ends, ends[1:]):
        a = first
        while a < last:
            t_left = go[a] if a == first else smooth[a]

            def attempt(b):
                t_right = -(come[b] if b == last else smooth[b])
                if b - a == 1:
                    d = math.dist(pts[a], pts[b]) / 3
                    return [pts[a], pts[a] + t_left * d, pts[b] + t_right * d, pts[b]], 0.0
                return _fit_one(pts[a:b + 1], t_left, t_right, tol)
            good, got, bad = a + 1, None, None
            b = min(a + reach, last)
            while True:  # start from the last piece's reach
                piece = attempt(b)
                if piece[1] <= tol:
                    good, got = b, piece
                    if b == last or bad is not None:
                        break
                    b = min(a + (b - a) * 2, last)
                else:
                    bad = b
                    if b - a <= 1 or good > a + 1:
                        break
                    b = a + max(1, (b - a) // 2)
                    if b == a + 1:
                        break
            if got is None:
                got = attempt(a + 1)
            while bad is not None and bad - good > max(1, (good - a) // 10):
                b = (good + bad) // 2
                piece = attempt(b)
                if piece[1] <= tol:
                    good, got = b, piece
                else:
                    bad = b
            out += [np.asarray(got[0][1]).tolist(), np.asarray(got[0][2]).tolist(), pts[good].tolist()]
            reach = max(2, good - a)
            a = good
        if last != len(pts) - 1 and sharp is not None:
            sharp.append(anchor_count(out) - 1)
    return out


SYM_MODES = ("mirror", "turn", "flip")


def symmetry_of(points, tol, modes=SYM_MODES):
    """Symmetry mode the points have within tol (mirror, turn or flip), or None."""
    a = np.asarray(points, float).reshape(-1, 2)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(a, axis=0).T))])
    if len(a) < 2 or s[-1] <= 0:
        return None
    # resample evenly, at least as finely as the points (400 made a lopsided loop look symmetric)
    at = np.linspace(0.0, s[-1], max(401, min(len(a), 400001)))
    a = np.column_stack([np.interp(at, s, a[:, 0]), np.interp(at, s, a[:, 1])])
    b, (ax, ay), (bx, by) = a[::-1], a[0], a[-1]
    closed = math.hypot(bx - ax, by - ay) <= tol
    for mode in modes:
        if mode == "mirror" and not closed and abs(by - ay) <= tol:
            want = np.column_stack([ax + bx - a[:, 0], a[:, 1]])
        elif mode == "turn":
            want = [ax + bx, ay + by] - a
        elif mode == "flip" and closed:
            want = np.column_stack([a[:, 0], 2 * ay - a[:, 1]])
        else:
            continue
        if np.hypot(*(b - want).T).max() <= tol:
            return mode
    return None


def fit_symmetric(points, tol=0.003, sharp=None, modes=SYM_MODES):
    """Fit, but a symmetric curve is fitted once for its first half and mirrored; returns (curve, mode), mode None =
    plain fit."""
    mode = symmetry_of(points, tol / 4, modes) if modes else None
    if mode is None:
        return fit(points, tol, sharp), None
    pts = [tuple(points[0])]
    for p in points[1:]:
        if math.dist(p, pts[-1]) > 1e-9:
            pts.append(tuple(p))
    a = np.array(pts, float)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(a, axis=0).T))])
    half = s[-1] / 2
    j = int(np.searchsorted(s, half))
    mid = [float(np.interp(half, s, a[:, 0])), float(np.interp(half, s, a[:, 1]))]
    first = pts[:j] + [tuple(mid)]

    def at(d):
        return [float(np.interp(half + d, s, a[:, 0])) - mid[0], float(np.interp(half + d, s, a[:, 1])) - mid[1]]
    back = min(half, tol * 4)
    (bx, by), (fx, fy) = at(-back), at(back)
    tip = False
    if mode != "turn":  # sharp tip in the middle (turn is always smooth there)
        across = abs(by) if mode == "mirror" else abs(bx)  # smooth: level (mirror) or vertical (flip) at the middle
        tip = math.hypot(bx, by) > 1e-12 and across > math.hypot(bx, by) * math.sin(FIT_CORNER / 2)
    corners = []
    got = fit(first, tol, corners, None if tip else (fx - bx, fy - by))  # smooth middle: keep the direction the curve
    # has there
    sym = Symmetry([pts[0], pts[-1]], mode, 1)
    n = anchor_count(got) - 1
    out = got + [sym.reflect(p) for p in reversed(got[:-1])]
    out[-1] = list(pts[-1])
    marks = corners + [2 * n - c for c in corners] + ([n] if tip else [])
    out, marks = symmetric(out, sorted(set(marks)), mode, 1)
    if sharp is not None:
        sharp += marks
    return out, mode


def _unit_rows(v):
    n = np.hypot(*v.T)[:, None]
    return np.where(n > 1e-12, v / np.where(n > 1e-12, n, 1.0), 0.0)


def _chord_params(pts):
    u = np.concatenate([[0.0], np.cumsum(np.hypot(*(pts[1:] - pts[:-1]).T))])
    return u / u[-1]


def _basis(u):
    mt = 1 - u
    return mt ** 3, 3 * mt * mt * u, 3 * mt * u * u, u ** 3


def _at(bez, u):
    b0, b1, b2, b3 = _basis(u)
    return b0[:, None] * bez[0] + b1[:, None] * bez[1] + b2[:, None] * bez[2] + b3[:, None] * bez[3]


def _generate(pts, u, t_left, t_right):
    """Handles for the given end directions, least squares."""
    p0, p3 = pts[0], pts[-1]
    b0, b1, b2, b3 = _basis(u)
    a0, a1 = b1[:, None] * t_left, b2[:, None] * t_right
    c00, c01, c11 = (a0 * a0).sum(), (a0 * a1).sum(), (a1 * a1).sum()
    tmp = pts - ((b0 + b1)[:, None] * p0 + (b2 + b3)[:, None] * p3)
    x0, x1 = (a0 * tmp).sum(), (a1 * tmp).sum()
    det = c00 * c11 - c01 * c01
    length = math.dist(p0, p3)
    path = float(np.hypot(*(pts[1:] - pts[:-1]).T).sum())
    al = ar = 0.0
    if abs(det) > 1e-12:
        al, ar = (x0 * c11 - x1 * c01) / det, (c00 * x1 - c01 * x0) / det
    if al < 1e-6 * length or ar < 1e-6 * length or max(al, ar) > path:  # fall back to a third of the stretch when a
    # handle is out of range
        al = ar = max(length, path / 2) / 3
    return [p0, p0 + t_left * al, p3 + t_right * ar, p3]


def _max_error(pts, bez, u):
    """Largest distance from the points to the curve, and its index (ends excluded)."""
    d = np.hypot(*(_at(bez, u) - pts).T)[1:-1]
    at = int(d.argmax())
    return float(d[at]), at + 1


def _newton(bez, pts, u):
    """One Newton step per t toward the curve's nearest point."""
    p0, p1, p2, p3 = (np.asarray(p) for p in bez)
    q = _at(bez, u) - pts
    mt = (1 - u)[:, None]
    t = u[:, None]
    d1 = 3 * (mt * mt * (p1 - p0) + 2 * mt * t * (p2 - p1) + t * t * (p3 - p2))
    d2 = 6 * (mt * (p2 - 2 * p1 + p0) + t * (p3 - 2 * p2 + p1))
    num = (q * d1).sum(1)
    den = (d1 * d1).sum(1) + (q * d2).sum(1)
    safe = np.where(den == 0, 1.0, den)
    return np.clip(np.where(den == 0, u, u - num / safe), 0.0, 1.0)
