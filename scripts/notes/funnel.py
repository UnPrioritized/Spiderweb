"""Funnels: lines leading to a wall, opening along curves, filled with spam or long notes."""

import bisect
import copy
import json
import math

import numpy as np

from notes.bezier import anchor_count, fit, handle_anchor, sample
from notes.custom import chop, row_spans_all, spam_gate
from notes.gaterange import clean_range, y_gate
from notes.hzbass import heard_layers
from notes.paths import EDGE, pitch_of, top_key
from notes.pattern import clean_pattern, clean_shape_formula, formed_path, has_formula, moved_formulas

# ---------------------------------------------------------------- funnels
# pts: line start, line end, wall end 1, wall end 2, then more lines. starts: a curve to each wall end. Points [u, f] in
# a curve's box: S + u*U + f*V.
# curve: pts (Bezier from [0, 0] to [1, 1]), sharp corners, link group, flip; rev: formulas run from the wall end.
# Keys play inside a curve's area or on the line, wall or curve. fill: spam or long; gate in beats; range sets the gate
# along the funnel.
# follow: curve = how many keys play, halves = steps only halve / double. wall: in = notes stop at the wall, past = one
# column beyond it. hz: one Hz bass for the whole funnel (user).
# Hz bass: long-note stretches chopped into repeats; Inside / gate / Range don't count; tones count from the funnel's
# first beat.
# Old gate0 / gate1 files: turned into a range on load.

FUNNEL_FILLS = ("spam", "long")
WALL_MODES = ("in", "past")
FUNNEL_DEFAULTS = {"fill": "spam", "gate": 0.0625, "wall": "in"}
FUNNEL_BEND = [0.75, 0.2]
MAX_BENDS = 32
OLD_GRAPH_POINTS = 16  # straight pieces in an old funnel's gate graph


def clean_funnel(sh):
    """Funnel settings of sh (fill, wall, gate, range) made valid; not its lines or curves."""
    out = {}
    for key, choices in (("fill", FUNNEL_FILLS), ("wall", WALL_MODES)):
        out[key] = sh.get(key) if sh.get(key) in choices else FUNNEL_DEFAULTS[key]
    if "gate0" in sh and "gate" not in sh:
        out.update(old_gates(sh))
    else:
        out["gate"] = max(1e-6, float(sh.get("gate", FUNNEL_DEFAULTS["gate"])))
        for key in ("range", "range_kept"):
            rg = funnel_range(sh.get(key))
            if rg:
                out[key] = rg
    return out


def funnel_range(r):
    """Range r made valid for a funnel (line start to wall; no keys, rows or fit)."""
    r = clean_range(r)
    return r and {k: v for k, v in dict(r, dir="time", rows=False, join=False, fit=False).items() if k != "exact"}


def old_gates(sh):
    """Gate settings of an older funnel as a gate + range, the gate sliding from gate0 to gate1 along the curve."""
    g0 = max(1e-6, float(sh["gate0"]))
    g1 = max(1e-6, float(sh.get("gate1", g0)))
    vary = bool(sh["vary"]) if "vary" in sh else abs(g0 - g1) > 1e-9  # older files with two gates meant them to vary
    if not vary or abs(g1 - g0) < 1e-9:
        return {"gate": g0}
    if sh.get("fill") == "long":  # long notes only used the wall gate
        return {"gate": g1}
    n = OLD_GRAPH_POINTS
    graph = [[i / n, (g0 * (g1 / g0) ** (i / n) - g0) / (g1 - g0)] for i in range(n + 1)]
    return {"gate": g0, "range": funnel_range({"to": g1, "graph": graph, "halves": sh.get("change") != "smooth",
                                               "follow": sh.get("follow")})}


def clean_starts(starts, lines):
    out = []
    old_twins = []
    for st in starts or []:
        raw = (list(st.get("ends") or []) + [None, None])[:2]
        ends = [clean_curve(c) for c in raw]
        line = int(st.get("line", 0))
        if any(ends) and 0 <= line < lines:
            out.append({"line": line, "at": min(1.0, max(0.0, float(st.get("at", 0)))), "ends": ends})
            if all(ends) and any(isinstance(c, list) for c in raw):
                old_twins.append(ends)  # old files: a start's two curves always moved together
    for ends in old_twins:
        link = next_link({"starts": out})
        for c in ends:
            c["link"], c["flip"] = link, False
    return sorted(out, key=lambda st: (st.get("line", 0), st["at"]))


def clean_curve(c):
    """A curve from a file made valid (None stays None); old bend lists become anchors and handles."""
    if not c:
        return None
    if isinstance(c, list):
        return new_curve(fit(old_curve_points(clean_bends(c))))
    pts = [[float(u), float(f)] for u, f in c.get("pts", [])]
    if len(pts) < 4 or (len(pts) - 1) % 3:
        return new_curve()
    pts[0], pts[-1] = [0.0, 0.0], [1.0, 1.0]
    n = anchor_count(pts)
    out = {"pts": pts, "sharp": sorted({int(a) for a in c.get("sharp", ()) if 0 < int(a) < n - 1})}
    if c.get("link") is not None:
        out["link"], out["flip"] = int(c["link"]), bool(c.get("flip"))
    pat, form = clean_pattern(c.get("pattern")), clean_shape_formula(c.get("shape"))
    if pat:
        out["pattern"] = pat
    if form:
        out["shape"] = form
    if (pat or form) and c.get("rev"):
        out["rev"] = True
    return out


def new_curve(pts=None):
    return {"pts": [list(p) for p in (pts or DEFAULT_CURVE)], "sharp": []}


def all_curves(sh):
    """(start, wall end, curve) for every curve in sh."""
    return [(k, end, c) for k, st in enumerate(sh.get("starts", ())) for end, c in enumerate(st["ends"]) if c]


def next_link(sh):
    return 1 + max((c["link"] for _, _, c in all_curves(sh) if c.get("link") is not None), default=0)


def partners(sh, k, end):
    """Curves linked to (k, end) as (start, wall end, flipped vs it)."""
    c = sh["starts"][k]["ends"][end]
    if not c or c.get("link") is None:
        return []
    return [(k2, e2, c2.get("flip", False) != c.get("flip", False)) for k2, e2, c2 in all_curves(sh)
            if (k2, e2) != (k, end) and c2.get("link") == c["link"]]


def turned(pts):
    """Points turned end to end (steep part to the other end)."""
    return [[1 - u, 1 - f] for u, f in reversed(pts)]


FORMULA_KEYS = ("shape", "pattern", "rev")


def curve_shape(c):
    """Curve's look (points, corners, formulas) without its link."""
    out = {"pts": [list(p) for p in c["pts"]], "sharp": list(c["sharp"])}
    out.update({key: copy.deepcopy(c[key]) for key in FORMULA_KEYS if c.get(key)})
    return out


def turned_curve(c, flip=True):
    """Curve as its partner gets it: turned end to end if flip."""
    out = curve_shape(c)
    if flip:
        n = anchor_count(c["pts"])
        out.update(pts=turned(c["pts"]), sharp=sorted(n - 1 - a for a in c["sharp"]))
        if has_formula(out):  # formulas run the other way
            out["rev"] = not out.get("rev")
            if not out["rev"]:
                del out["rev"]
    return out


def inside_out(c):
    """Curve with u and f swapped: bulges the other way."""
    out = dict(curve_shape(c), pts=[[f, u] for u, f in c["pts"]])
    moved_formulas(out, lambda u, f: (f, u))
    return out


def set_shape(c, shape):
    """Copy points, corners and formulas of shape onto curve c; keeps its link."""
    c["pts"] = [list(p) for p in shape["pts"]]
    c["sharp"] = list(shape["sharp"])
    for key in FORMULA_KEYS:
        if shape.get(key):
            c[key] = copy.deepcopy(shape[key])
        else:
            c.pop(key, None)


def curve_points(c, n=64):
    """[(u, f)] along curve c, formulas applied."""
    return formed_path(sample(c["pts"], n), c)


# ---------------------------------------------------------------- the first version's bends (for old projects)

def clean_bends(bends):
    out = []
    for u, f in sorted(clamp_bend(u, f) for u, f in bends)[:MAX_BENDS]:
        if not out or u > out[-1][0] + 1e-4:
            out.append([u, f])
    return out


def old_curve_points(bends):
    """[(u, f)] along old bends: one bend = 1/x curve through it; more = monotone cubic."""
    us = {i / 400 for i in range(401)}
    if len(bends) == 1:
        us |= {funnel_u(bends[0], i / 400) for i in range(401)}
        return [(u, funnel_f(bends[0], u)) for u in sorted(us)]
    fn = _smooth_curve([0.0] + [u for u, _ in bends] + [1.0], [0.0] + [f for _, f in bends] + [1.0])
    return [(u, fn(u)) for u in sorted(us)]


def old_funnel(sh):
    """First-version funnel (pts + sides) -> (pts, starts) in the current format."""
    (b0, p0), (b1, p1) = sh["pts"]
    bend = clamp_bend(*(sh.get("bend") or FUNNEL_BEND))
    if sh.get("sides") == "one":
        return [[b0, p0], [b1, p0], [b1, p1], [b1, p0]], [{"line": 0, "at": 0.0, "ends": [[bend], None]}]
    h = abs(p1 - p0)
    return [[b0, p0], [b1, p0], [b1, p0 + h], [b1, p0 - h]], [{"line": 0, "at": 0.0, "ends": [[bend], [bend]]}]


def clamp_bend(u, f):
    return [min(0.99, max(0.01, float(u))), min(0.999, max(0.001, float(f)))]


def _bend_curve(bend):
    """(a, mirrored) of the 1/x curve through the bend; None if straight."""
    u, f = clamp_bend(*bend)
    if abs(u - f) < 1e-4:
        return None
    if f < u:
        return f * (1 - u) / (u - f), False
    return (1 - f) * u / (f - u), True


def funnel_f(bend, u):
    """Openness f (0..1) of a one-bend curve at u (0 start, 1 wall)."""
    c = _bend_curve(bend)
    if c is None:
        return u
    a, mirrored = c
    if mirrored:
        u = 1 - u
    y = a * u / (1 + a - u)
    return 1 - y if mirrored else y


def funnel_u(bend, y):
    """u (0..1) where a one-bend curve reaches openness y (inverse of funnel_f)."""
    c = _bend_curve(bend)
    if c is None:
        return y
    a, mirrored = c
    if mirrored:
        y = 1 - y
    u = y * (1 + a) / (a + y) if a + y > 0 else 0.0
    return 1 - u if mirrored else u


def _smooth_curve(xs, ys):
    """Monotone cubic through (xs, ys) (Fritsch-Carlson); returns fn(u)."""
    n = len(xs)
    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    d = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
    m = [0.0] * n
    for i in range(1, n - 1):
        if d[i - 1] * d[i] > 0:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])

    def end_slope(h0, h1, d0, d1):
        s = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
        if s * d0 <= 0:
            return 0.0
        if d0 * d1 <= 0 and abs(s) > 3 * abs(d0):
            return 3 * d0
        return s

    m[0] = end_slope(h[0], h[1], d[0], d[1])
    m[-1] = end_slope(h[-1], h[-2], d[-1], d[-2])

    def fn(u):
        i = min(max(bisect.bisect_right(xs, u) - 1, 0), n - 2)
        t = (u - xs[i]) / h[i]
        t2, t3 = t * t, t * t * t
        return ((2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h[i] * m[i]
                + (3 * t2 - 2 * t3) * ys[i + 1] + (t3 - t2) * h[i] * m[i + 1])
    return fn


def remove_funnel_parts(sh, lines, curves):
    """Remove lines (numbers) and curves ((start, wall end)); curves on removed lines go too. False if no line is
    left."""
    old = funnel_lines(sh)
    keep = [n for n in range(len(old)) if n not in lines]
    if not keep:
        return False
    for k, end in curves:
        sh["starts"][k]["ends"][end] = None
    new_number = {n: i for i, n in enumerate(keep)}
    sh["pts"] = ([list(p) for p in old[keep[0]]] + [list(p) for p in sh["pts"][2:4]]
                 + [list(p) for n in keep[1:] for p in old[n]])
    sh["starts"] = [dict(st, line=new_number[st.get("line", 0)]) for st in sh["starts"]
                    if st.get("line", 0) in new_number and any(st["ends"])]
    return True


def funnel_lines(sh):
    """[(start, end)] of every line (not the wall)."""
    pts = [tuple(p) for p in sh["pts"]]
    return [(pts[0], pts[1])] + [(pts[i], pts[i + 1]) for i in range(4, len(pts) - 1, 2)]


def line_index(line):
    return 0 if line == 0 else 2 + 2 * line


def start_point(sh, at, line=0):
    i = line_index(line)
    (b0, p0), (b1, p1) = sh["pts"][i:i + 2]
    return b0 + (b1 - b0) * at, p0 + (p1 - p0) * at


def curve_box(sh, at, end, line=0):
    """(S, U, V) box of the curve from a start to a wall end; None if nothing to open. Point = S + u*U + f*V."""
    if len(sh["pts"]) < 4:
        return None
    s = start_point(sh, at, line)
    i = line_index(line)
    (b0, p0), (b1, p1) = sh["pts"][i:i + 2]
    w0, w1 = sh["pts"][2:4]
    e = sh["pts"][2 + end]
    d1, d2 = (b1 - b0, p1 - p0), (w1[0] - w0[0], w1[1] - w0[1])
    ex, ey = e[0] - s[0], e[1] - s[1]
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) > 1e-6 * math.hypot(*d1) * math.hypot(*d2) > 0:
        x, y = (ex * d2[1] - ey * d2[0]) / det, (d1[0] * ey - d1[1] * ex) / det
        u, v = (x * d1[0], x * d1[1]), (y * d2[0], y * d2[1])
    else:  # parallel line and wall: plain time / pitch box
        u, v = (ex, 0.0), (0.0, ey)
    if abs(u[0] * v[1] - u[1] * v[0]) < 1e-9:
        return None
    return s, u, v


def box_point(box, u, f):
    (sb, sp), (ub, up), (vb, vp) = box
    return sb + u * ub + f * vb, sp + u * up + f * vp


def box_uf(box, b, p):
    """(u, f) of (beat, pitch) in a curve's box."""
    (sb, sp), (ub, up), (vb, vp) = box
    det = ub * vp - up * vb
    x, y = b - sb, p - sp
    return (x * vp - y * vb) / det, (ub * y - up * x) / det


def funnel_curves(sh, short=False):
    """[(start index, wall end, points (beat, pitch), corner where the line meets the wall)]; short: stop just inside
    the last key, so that key is reached only on the wall (notes starting on the wall)."""
    out = []
    for k, st in enumerate(sh.get("starts", ())):
        for end, c in enumerate(st["ends"]):
            box = curve_box(sh, st["at"], end, st.get("line", 0)) if c else None
            # Walls flatter than a beat a key are not pulled back: half a key there is a long way in time.
            if box and short and abs(box[2][1]) > 2 * EDGE and abs(box[2][0]) <= abs(box[2][1]):
                s_, u_, v_ = box
                k_ = 1 - EDGE / abs(v_[1])
                box = s_, u_, (v_[0] * k_, v_[1] * k_)
            if box:
                corner = box_point(box, 1, 0)
                out.append((k, end, [box_point(box, u, f) for u, f in curve_points(c)], corner))
    return out


def funnel_origins(sh):
    """Origin paths (beat, pitch) of curves with formulas, drawn dashed."""
    out = []
    for k, end, c in all_curves(sh):
        st = sh["starts"][k]
        box = curve_box(sh, st["at"], end, st.get("line", 0)) if has_formula(c) else None
        if box:
            out.append([box_point(box, u, f) for u, f in sample(c["pts"], 64)])
    return out


def new_start(sh, at, line=0):
    """New start at `at` on a line with a curve to each wall end that can open; None if none. Its curves are linked."""
    ends = [new_curve() if curve_box(sh, at, end, line) else None for end in (0, 1)]
    if all(ends):
        link = next_link(sh)
        for c in ends:
            c["link"], c["flip"] = link, False
    return {"line": line, "at": at, "ends": ends} if any(ends) else None


def funnel_handles(sh):
    """[(beat, pitch, id)] of the starts, handles pulled off their anchor, and anchors between the ends."""
    out, ctrls, anchors = [], [], []
    for k, st in enumerate(sh.get("starts", ())):
        out.append((*start_point(sh, st["at"], st.get("line", 0)), ("start", k)))
        for end, c in enumerate(st["ends"]):
            box = curve_box(sh, st["at"], end, st.get("line", 0)) if c else None
            if not box:
                continue
            pts = c["pts"]
            for i, (u, f) in enumerate(pts):
                if i % 3 and pts[i] != pts[handle_anchor(i)]:
                    ctrls.append((*box_point(box, u, f), ("ctrl", k, end, i)))
                elif i % 3 == 0 and 0 < i < len(pts) - 1:
                    anchors.append((*box_point(box, u, f), ("anchor", k, end, i)))
    return out + ctrls + anchors


def funnel_handle_lines(sh):
    """Handle lines to draw: (anchor, handle, (start, wall end)) as (beat, pitch)."""
    out = []
    for k, end, c in all_curves(sh):
        st = sh["starts"][k]
        box = curve_box(sh, st["at"], end, st.get("line", 0))
        if box:
            pts = c["pts"]
            out += [(box_point(box, *pts[handle_anchor(i)]), box_point(box, *pts[i]), (k, end))
                    for i in range(len(pts)) if i % 3 and pts[i] != pts[handle_anchor(i)]]
    return out


def funnel_strokes(sh):
    """Lines, wall and curves as (beat, pitch) polylines."""
    return [list(seg) for seg in funnel_segments(sh)] + [c for _, _, c, _ in funnel_curves(sh)]


def funnel_segments(sh):
    """straight parts: first line, the wall, other lines"""
    pts = [tuple(p) for p in sh["pts"]]
    return funnel_lines(sh)[:1] + ([(pts[2], pts[3])] if len(pts) >= 4 else []) + funnel_lines(sh)[1:]


def funnel_polys(sh, short=False):
    """Area of each curve: the curve, then back along the wall and line."""
    return [curve + [corner, curve[0]] for _, _, curve, corner in funnel_curves(sh, short)]


def funnel_contains(sh, b, p):
    """Is (beat, pitch) inside a curve area?"""
    for poly in funnel_polys(sh):
        inside = False
        for (xa, ya), (xb, yb) in zip(poly, poly[1:]):
            if (ya <= p) != (yb <= p) and b < xa + (xb - xa) * (p - ya) / (yb - ya):
                inside = not inside
        if inside:
            return True
    return False


def line_band(a, b, q):
    """(first beat, last beat) where line a -> b sits on key q; None if never."""
    (ta, ya), (tb, yb) = a, b
    if ya == yb:
        return (min(ta, tb), max(ta, tb)) if pitch_of(ya) == q else None
    u0, u1 = sorted(((q - 0.5 - ya) / (yb - ya), (q + 0.5 - ya) / (yb - ya)))
    u0, u1 = max(u0, 0.0), min(u1, 1.0)
    if u0 > u1:
        return None
    return tuple(sorted((ta + (tb - ta) * u0, ta + (tb - ta) * u1)))


def to_wall(sh, a, b):
    """Part of a -> b on the start's side of the endless wall; past it, no notes (user)."""
    pts = sh["pts"]
    if len(pts) < 4:
        return a, b
    (wb0, wp0), (wb1, wp1) = pts[2], pts[3]

    def side(p):
        return (wb1 - wb0) * (p[1] - wp0) - (wp1 - wp0) * (p[0] - wb0)
    sa, sb = side(a), side(b)
    if sa * sb >= 0:  # no crossing: keep both ends
        return a, b
    t = sa / (sa - sb)
    return a, (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _keys(ps):
    return range(max(0, pitch_of(min(ps))), min(top_key(), pitch_of(max(ps))) + 1)


def funnel_sides(sh):
    """[(half, main)]: lines on both sides of the wall split into two halves; the first line's side is main (it owns the
    wall's notes and setting)."""
    pts = sh["pts"]
    lines = funnel_lines(sh)
    if len(pts) < 4 or len(lines) < 2:
        return [(sh, True)]
    (wb0, wp0), (wb1, wp1) = pts[2], pts[3]

    def side(line):
        (b0, p0), (b1, p1) = line
        return (wb1 - wb0) * ((p0 + p1) / 2 - wp0) - (wp1 - wp0) * ((b0 + b1) / 2 - wb0) > 0

    main = side(lines[0])
    out = []
    for keep in (main, not main):
        ns = [n for n, line in enumerate(lines) if side(line) == keep]
        if not ns:
            continue
        number = {n: i for i, n in enumerate(ns)}
        half = dict(sh, pts=[list(p) for p in lines[ns[0]]] + [list(p) for p in pts[2:4]]
                    + [list(p) for n in ns[1:] for p in lines[n]],
                    starts=[dict(st, line=number[st.get("line", 0)]) for st in sh.get("starts", ())
                            if st.get("line", 0) in number])
        out.append((half, keep == main))
    return out


def funnel_key_spans(sh, main=True):
    """{key: [[first beat, last beat], ...]} where each key plays; the non-main side skips the wall."""
    pieces = {}
    segs = [to_wall(sh, a, b) for a, b in funnel_lines(sh)]
    if main and len(sh["pts"]) >= 4:
        segs.append(tuple(tuple(p) for p in sh["pts"][2:4]))
    for a, b in segs:
        for q in _keys((a[1], b[1])):
            s = line_band(a, b, q)
            if s:
                pieces.setdefault(q, []).append(s)
    for poly in funnel_polys(sh, main and sh.get("wall") == "past"):
        keys = _keys([p for _, p in poly])
        got = row_spans_all([poly], keys.start, keys.stop - 1)  # all rows at once (same result as row_spans)
        for q in keys:
            pieces.setdefault(q, []).extend(tuple(s) for s in got.get(q, ()))
    out = {}
    for q, spans in pieces.items():
        merged = []
        for a, b in sorted(spans):
            if merged and a <= merged[-1][1] + 1e-9:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        if merged:
            out[q] = merged
    return out


def wall_meet(sh):
    """Where the endless first line meets the endless wall, (beat, pitch); None without a wall or when they run side by
    side."""
    pts = sh["pts"]
    if len(pts) < 4:
        return None
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = pts[:4]
    d1, d2 = (bx - ax, by - ay), (dx - cx, dy - cy)
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if not abs(det) > 1e-6 * math.hypot(*d1) * math.hypot(*d2) > 0:
        return None
    t = ((cx - ax) * d2[1] - (cy - ay) * d2[0]) / det
    return ax + t * d1[0], ay + t * d1[1]


def axis_ref(sh, ppq):
    """Beat the note grid runs to: where the line meets the wall (user 2026-11-14; the middle squeezed the Range or
    flipped the funnel), else the wall's middle; None = upright line (meets it under a tick, or 1/32 of all the points'
    time spread, from its start; a hair off upright left only a sliver of Range)."""
    pts = sh["pts"]
    if len(pts) < 4:
        ref = pts[1][0]
    else:
        m = wall_meet(sh)
        ref = m[0] if m else (pts[2][0] + pts[3][0]) / 2
    beats = [p[0] for p in pts]
    if abs(ref - pts[0][0]) < max(1.0 / ppq, (max(beats) - min(beats)) / 32):
        return None
    return ref


def funnel_axis(sh, spans, ppq):
    """(t0, sign, length) in beats: grid start, direction (-1 = reverse funnel), distance to the wall."""
    pts = sh["pts"]
    ref = axis_ref(sh, ppq)
    if ref is not None:
        return pts[0][0], (1 if ref > pts[0][0] else -1), abs(ref - pts[0][0])
    lo = min(a for s in spans.values() for a, _ in s)
    hi = max(b for s in spans.values() for _, b in s)
    if hi - lo < 1e-9:  # upright line: wall gate column ends on it
        return lo, -1, wall_gate(sh)
    return lo, 1, hi - lo  # line and wall start together (turned funnel): left to right


def funnel_reversed(sh, ppq):
    """Does the wall come before the line start in time?"""
    ref = axis_ref(sh, ppq) if len(sh["pts"]) >= 4 else None
    return ref is not None and ref < sh["pts"][0][0]


def funnel_layout(sh, ppq, main=True):
    """(spans, walls, length in ticks, t0, sign) in grid distance (ticks from the line start towards the wall); None if
    no notes. Not main: nothing past the wall."""
    spans = funnel_key_spans(sh, main)
    if not spans:
        return None
    t0, sign, length = funnel_axis(sh, spans, ppq)
    t0 *= ppq

    def dist(beat):
        return sign * (beat * ppq - t0)

    # grid order, not beat order: a reverse funnel's grid runs back in time
    dspans = {q: sorted(sorted((dist(a), dist(b))) for a, b in s) for q, s in spans.items()}
    walls = {}
    if len(sh["pts"]) >= 4:
        w0, w1 = (tuple(p) for p in sh["pts"][2:4])
        for q in _keys((w0[1], w1[1])):
            s = line_band(w0, w1, q)
            if s:
                walls[q] = sorted((dist(s[0]), dist(s[1])))
    if not main:
        for q in list(dspans):
            if q in walls:
                cut = [[a, min(b, walls[q][1])] for a, b in dspans[q] if a <= walls[q][1]]
                if cut:
                    dspans[q] = cut
                else:
                    del dspans[q]
        if not dspans:
            return None
    return dspans, walls, max(length * ppq, 1.0), t0, sign


def funnel_openness(dspans):
    """w(d): 0..1, how many keys play at grid distance d (1 key = 0, most keys = 1)."""
    events = sorted([(a, 1) for s in dspans.values() for a, _ in s] + [(b, -1) for s in dspans.values() for _, b in s])
    xs, counts, c = [], [], 0
    for x, step in events:
        c += step
        if xs and xs[-1] == x:
            counts[-1] = c
        else:
            xs.append(x)
            counts.append(c)
    top = max(counts, default=0)

    def w(d):
        i = bisect.bisect_right(xs, d) - 1
        n = counts[i] if i >= 0 else 0
        return min(1.0, max(0.0, (n - 1) / (top - 1))) if top > 1 else 0.0
    return w


def gate_ticks(gate, ppq):
    """A gate in beats as whole ticks (at least 1), rounded like the spam gate (user: also after a PPQ change)."""
    return max(1, math.floor(gate * ppq + 0.5))


def wall_gate(sh):
    """The gate (beats) of the wall column: its Range end for spam with a Range, else the gate. Long notes: always the
    gate."""
    return sh["range"]["to"] if sh.get("range") and sh["fill"] == "spam" else sh["gate"]


def funnel_grid(sh, ppq, dspans, length):
    """Shared grid of a spam funnel as grid distances, line start to past the wall; a leftover under half a gate joins
    the last note. -> (marks, gate per mark)"""
    a = gate_ticks(sh["gate"], ppq)
    r = sh.get("range")
    if r:
        b = gate_ticks(r["to"], ppq)
        us, ys = [p[0] for p in r["graph"]], [p[1] for p in r["graph"]]
        opened = funnel_openness(dspans) if r.get("follow") == "curve" else None

    def gate(d):
        if not r:
            return a
        u = 1.0 if d >= length else opened(d) if opened else min(1.0, max(0.0, d / length))
        i = min(max(bisect.bisect_right(us, u) - 1, 0), len(us) - 2)  # same as np.interp, quicker
        k = (u - us[i]) / (us[i + 1] - us[i]) if us[i + 1] > us[i] else 1.0
        return y_gate(a, b, ys[i] + (ys[i + 1] - ys[i]) * min(1.0, max(0.0, k)), r["halves"])

    lo = min(x for s in dspans.values() for x, _ in s)
    hi = max(y for s in dspans.values() for _, y in s)
    marks, d = [0.0], 0.0
    gates = [gate(0.0)]
    while d + 1.5 * gates[-1] <= length:
        d += gates[-1]
        marks.append(d)
        gates.append(gate(d))
    marks.append(length)  # leftover joins the last note, keeping its gate
    gates.append(gate(length))
    while marks[-1] < hi:
        marks.append(marks[-1] + gates[-1])
        gates.append(gate(marks[-1]))
    marks.append(marks[-1] + gates[-1])  # room for the wall column
    gates.append(gates[-1])
    first, before, x = gates[0], [], marks[0]
    while x > lo:  # built in one go: one by one took a minute at 768 k steps; subtract in this same order so the
    # numbers stay the same
        x -= first
        before.append(x)
    before.reverse()
    return before + marks, [first] * len(before) + gates


def _nearest(xs, x):
    i = bisect.bisect_left(xs, x)
    if i and (i == len(xs) or x - xs[i - 1] <= xs[i] - x):
        i -= 1
    return i


def funnel_cells(sh, ppq, main=True, gates=None, raw=False, pasts=None):
    """(grid ticks, [(key, first, last)]); long: (None, [(key, start, end)]). gates: gets each grid line's gate. raw:
    long notes as is (wall key: start = end). pasts: per long note, past column on it? Then left out (Hz bass: one
    repeat)."""
    lay = funnel_layout(sh, ppq, main)
    if not lay:
        return None, []
    dspans, walls, length, t0, sign = lay
    past = main and sh["wall"] == "past"
    g1 = gate_ticks(wall_gate(sh), ppq)

    def at_wall(q, d):
        w = walls.get(q)
        return w is not None and w[0] - 1 <= d <= w[1] + 1

    def tick(d):
        return math.floor(t0 + sign * d + 0.5)

    if sh["fill"] == "long":
        out = []
        for q, spans in dspans.items():
            for a, b in spans:
                far = tick(b) + (sign * g1 if past and at_wall(q, b) else 0)  # wall column's gate, past the wall
                if pasts is not None:
                    pasts.append(bool(past and at_wall(q, b)))
                    far = tick(b)
                s, e = sorted((tick(a), far))
                out.append((q, s, e if raw else max(e, s + 1)))
        return None, out
    marks, cut = funnel_grid(sh, ppq, dspans, length)
    ticks, ds, gs = [], [], []
    for d, g in zip(marks, cut):
        t = tick(d)
        if not ticks or t != ticks[-1]:
            ticks.append(t)
            ds.append(sign * (t - t0))
            gs.append(g)
    if gates is not None:
        gates[:] = gs
    out = []
    for q, spans in dspans.items():
        ranges = []
        for a, b in spans:
            i, j = _nearest(ds, a), _nearest(ds, b)
            if past and at_wall(q, b):
                j = min(j + 1, len(ds) - 1)  # one note past the wall; a key reached on the wall gets just that
            elif at_wall(q, b) and j > 0:
                # ends on the wall: starts one column earlier, so keys near it don't pile into the last column
                i = max(min(i, j) - 1, 0)
            elif j <= i:  # shorter than a note: the note it sits in
                j = min(max(bisect.bisect_left(ds, (a + b) / 2 - 1e-9), 1), len(ds) - 1)
                i = j - 1
            if ranges and i <= ranges[-1][1]:
                ranges[-1][1] = max(ranges[-1][1], j)
            else:
                ranges.append([i, j])
        out += [(q, i, j) for i, j in ranges]
    return ticks, out


_STRETCHES = {}  # (ppq, funnel without its Hz bass) -> hz_stretches' answer


def hz_stretches(sh, ppq):
    """Stretches as (start, end, key) ticks -> (stretches, side, past, inner): side 1 = wall at end, -1 = at start, 0 =
    none; past = column past the wall goes there; inner = wall tick inside a stretch, -1 = none. Kept per funnel:
    tracing is slow (~0.1 s)."""
    key = (ppq, json.dumps({k: v for k, v in sh.items() if k not in ("hz", "before_hz")
                            and not isinstance(v, np.ndarray)}, sort_keys=True, default=str))
    got = _STRETCHES.get(key)
    if got is None:
        got = _hz_stretches(sh, ppq)
        for a in got:
            a.setflags(write=False)
        if len(_STRETCHES) >= 8:  # window and background note making share this cache
            _STRETCHES.clear()
        _STRETCHES[key] = got
    return got


def _hz_stretches(sh, ppq):
    got = []  # rows: [start, end, key, side, past]; wall tick added later
    for half, main in funnel_sides(dict(sh, fill="long")):
        lay = funnel_layout(half, ppq, main)
        pasts = []
        cells = funnel_cells(half, ppq, main, raw=True, pasts=pasts)[1] if lay else []
        got += [[s, e, q, lay[4], p] for (q, s, e), p in zip(cells, pasts)]
    got.sort(key=lambda r: (r[2], r[0], r[1]))
    out = []
    for r in got:  # both sides on one key: one stretch with the wall's tick inside
        last = out[-1] if out else None
        if last and last[2] == r[2] and r[0] <= last[1] + 1 and last[3] != r[3]:  # a tick apart counts as touching
        # (rounding)
            last[5] = last[1] if last[3] > 0 else r[0]
            last[1], last[3], last[4] = max(last[1], r[1]), 0, False
        else:
            out.append(list(r) + [-1])
    a = np.asarray([r[:4] + [r[5]] for r in out], np.int64).reshape(-1, 5)
    return a[:, :3], a[:, 3], np.asarray([r[4] for r in out], bool), a[:, 4]


def _squares(g, q, s, e):
    """The repeats (start, end ticks) of key q around s..e; g = spam_gate's grid (float or object)."""
    if isinstance(g, float):
        k = np.arange(math.floor(s / g) - 1, math.floor(e / g) + 2)
        return np.column_stack([np.floor(k * g + 0.5), np.floor((k + 1) * g + 0.5)]).astype(np.int64)
    return np.asarray(g.squares(q) if hasattr(g, "squares") else g, np.int64).reshape(-1, 2)


def hz_notes(sh, ppq):
    """Hz bass funnel's notes (one layer): stretches cut into repeats, none across the wall (user: no notes past it). A
    key slightly in gets the repeat nearest the wall; none = silence. Notes start on it: one more repeat starting on the
    wall, also where no placed note reaches past it (user)."""
    st, side, past, inner = hz_stretches(sh, ppq)
    g = spam_gate(sh, ppq)
    if isinstance(g, float):  # a key's stretch too short for one grid step: none (as custom.chop_even)
        none = np.ceil(st[:, 1] / g - 0.5) - np.ceil(st[:, 0] / g - 0.5) <= 0
    else:
        none = chop(sh, st, g, True) == 0
    ok = np.flatnonzero(~none)
    notes = chop(sh, st[ok], g)
    owner = np.repeat(ok, chop(sh, st[ok], g, True))
    for i in np.flatnonzero(none).tolist():
        s, e, q = st[i].tolist()
        sq = _squares(g, q, s, e)
        # on the wall (start = end): the repeat on the funnel's side
        at = sq[(sq[:, 0] < e) & (sq[:, 1] > s)] if e > s else sq[(sq[:, 0] < e) & (sq[:, 1] >= s) if side[i] > 0
                                                                   else (sq[:, 0] <= e) & (sq[:, 1] > s)]
        if len(at):
            best = at[-1] if side[i] > 0 else at[0]  # nearest the wall
            notes = np.concatenate([notes, [[best[0], best[1], q]]]).astype(np.int64)
            owner = np.append(owner, i)
    end, start = side[owner] > 0, side[owner] < 0  # cut at the wall
    notes[end, 1] = np.minimum(notes[end, 1], st[owner[end], 1])
    notes[start, 0] = np.maximum(notes[start, 0], st[owner[start], 0])
    w = inner[owner]  # a repeat across the wall of a key on both sides: cut in two there
    cross = (w >= 0) & (notes[:, 0] < w) & (notes[:, 1] > w)  # so no note crosses the wall and no gap opens
    if cross.any():
        second = notes[cross].copy()
        second[:, 0] = w[cross]
        notes[cross, 1] = w[cross]
        notes = np.concatenate([notes, second])
    more = []
    for i in np.flatnonzero(past).tolist():  # column past the wall: one more repeat on the wall, as long as the one
    # sounding there
        s, e, q = st[i].tolist()
        w = e if side[i] > 0 else s
        sq = _squares(g, q, w, w)
        at = sq[(sq[:, 0] < w) & (sq[:, 1] >= w)] if side[i] > 0 else sq[(sq[:, 0] <= w) & (sq[:, 1] > w)]
        if len(at):  # length of the one sounding at the wall
            n = int(at[-1][1] - at[-1][0]) if side[i] > 0 else int(at[0][1] - at[0][0])
            more.append([w, w + n, q] if side[i] > 0 else [w - n, w, q])
    if more:
        notes = np.concatenate([notes, np.asarray(more, np.int64)])
    return notes[notes[:, 1] > notes[:, 0]]


def funnel_note_count(sh, ppq):
    """How many notes the funnel makes (quick); None for a sliced piece (cut)."""
    if sh.get("cut"):
        return None
    if sh.get("hz"):  # each heard layer makes its own (engine.layered_notes)
        return sum(len(hz_notes(dict(sh, hz=hz), ppq)) for hz in heard_layers(sh["hz"]))
    count = 0
    for half, main in funnel_sides(sh):
        ticks, cells = funnel_cells(half, ppq, main)
        count += len(cells) if ticks is None else sum(j - i for _, i, j in cells)
    return count


def funnel_notes(sh, ppq):
    if sh.get("hz"):  # one layer; engine.layered_notes hands each its own
        return hz_notes(sh, ppq)
    return np.concatenate([_side_notes(*funnel_cells(half, ppq, main)) for half, main in funnel_sides(sh)])


def funnel_gates(sh, ppq):
    """The gate (ticks) each spam note was cut with, in funnel_notes' order (Range window's Notes per gate)."""
    out = []
    for half, main in funnel_sides(sh):
        gs = []
        ticks, cells = funnel_cells(half, ppq, main, gs)
        if ticks is not None and cells:
            q, i, j = np.asarray(cells, np.int64).reshape(-1, 3).T
            n = np.maximum(j - i, 0)
            at = np.repeat(i, n) + np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
            out.append(np.asarray(gs, np.int64)[at])
    return np.concatenate(out) if out else np.zeros(0, np.int64)


def _side_notes(ticks, cells):
    cells = np.asarray(cells, np.int64).reshape(-1, 3)
    if ticks is None:
        return cells[:, [1, 2, 0]]
    # one note per grid step, from each key's first line to its last
    q, i, j = cells.T
    n = np.maximum(j - i, 0)
    at = np.repeat(i, n) + np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    ticks = np.asarray(ticks, np.int64)
    a, b = ticks[at], ticks[at + 1]
    return np.column_stack([np.minimum(a, b), np.maximum(a, b), np.repeat(q, n)])


# Default curve: slow start, opening fast near the wall; two end anchors and their handles.
DEFAULT_CURVE = [[0.0, 0.0], [0.7, 0.06], [0.94, 0.3], [1.0, 1.0]]
