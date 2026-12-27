"""Custom shapes: drawings from the drawer placed on the roll, as outlines or filled with notes."""

import base64
import bisect
import functools
import heapq
import itertools
import json
import marshal
import math
import threading
import zlib

import numpy as np

from files.lang import tr
from files.speed import compiled
from files.unzip import unzip
from notes.arc import arc_k, arc_points, ellipse_bezier
from notes.areas import ALL_COLOURS, COLOURS, area_maps, area_map, inside_loops
from notes.faces import faces  # which parts count as inside (not plain even-odd)
from notes.gaterange import (RangeKeys, RangeRows, clean_range, halved, range_grid,  # spam gate ranges, one key to
# another
                             stretched)
from notes.bezier import sample
from notes.pattern import baked_path, clean_pattern, clean_shape_formula, formed_path, has_formula, moved_formulas
from notes.polygon import MIXES, clean_corners, formed_sides
from notes.smooth import clean_level, smooth_path
from notes.pen import THICK_MIN, band_of, clean_pen, clean_thick, clean_ink, joined_rows, pen_k
from notes.paths import (ROW_EDGE, top_key, dedupe, keep_longest, line_notes, loop_from_left, parts_notes, pitch_of,
                         stop_point, stretch_ends)
from notes.hzbass import HZ_DEFAULTS, KeyGrid, heard_layers, left_edge, own_channels, shifted_hz, squares
from notes.shrink import (SAMPLES, inner_rows, merge as shrink_merge, minus as shrink_minus, near_lines as shrink_near,
                          proportion as shrink_proportion, segments as shrink_segments)  # outline gate's even band
from notes import textfast
from notes.text import text_polys, threshold_spans

# Inside fill modes; spam gate in beats (1/64 = 60 ticks at PPQ 960); outline_spam = outline chopped to the gate, inside
# empty
FILLS = ("empty", "fill", "spam", "outline_spam")
SPAM_FILLS = ("spam", "outline_spam")  # fills that use the gate and spam start
# Spam start: auto = each stretch at its left edge; aligned = on the gate grid from tick 0; centred = leftover shared by
# both ends
ALIGNS = ("auto", "aligned", "centred")
# Spam ends: round = whole gate if at least half, else dropped; keep = shorter note; drop = dropped, too-short stretch
# stays one note; min = drop, no note under a quarter gate; stretch = gates stretched to fit. No saved value = drop.
ENDS = ("round", "keep", "drop", "min", "stretch")
CUSTOM_DEFAULTS = {"fill": "empty", "gate": 0.0625, "align": "auto", "ends": "round", "union": False,
                   "apart": False, "borders": False, "even": False}
# flags; union = overlaps filled too (off: even-odd cancel); apart = outline on its own channel, inside on another
# borders = with Outline and hand-coloured areas, colour edges count as outline; even = each key row steps by the same
# whole gates
CUSTOM_FLAGS = ("union", "apart", "borders", "even")
# sh['cycle'] = {by, n, every}: notes take turns over n channels (Multi channel: each turn its own colour). by: step,
# key (rows), time (note length from tick 0). every = steps / keys per channel; time's [a, b] = a/b of a whole note
# rows (step/time): True = each key row restarts, 'end' = counted back. shift [s, m] (step/time): every m keys, turns
# start s later
CYCLES = ("step", "key", "time")
CYCLE_MAX = 15  # 15 note colours; the Diagonal shift stays within them
CYCLE_ALL = 16  # channels to take turns over; 16 with Use channel 10
# Hidden '_rounds' key: each note's turn + ROUND x its round (0 = first pass through the colours)
ROUND = 1 << 32


def clean_cycle(c):
    """A saved cycle dict -> a valid one, or None (off)."""
    if not isinstance(c, dict) or c.get("by") not in CYCLES:
        return None
    try:
        n = max(2, min(CYCLE_ALL, int(c.get("n", 2))))
        every = c.get("every", 1)
        if c["by"] == "time":
            a, b = every if isinstance(every, (list, tuple)) and len(every) == 2 else (1, 4)
            every = [max(1, min(10 ** 4, int(a))), max(1, min(10 ** 4, int(b)))]
        else:
            every = max(1, min(10 ** 4, int(every)))
    except (TypeError, ValueError):
        return None
    out = {"by": c["by"], "n": n, "every": every}
    if c.get("rows"):
        out["rows"] = "end" if c["rows"] == "end" else True
    shift = c.get("shift")
    if isinstance(shift, (list, tuple)) and len(shift) == 2:
        try:
            s, m = max(-CYCLE_MAX, min(CYCLE_MAX, int(shift[0]))), max(1, min(10 ** 4, int(shift[1])))
            if [s, m] != [0, 1]:  # kept with any kind; By key ignores it
                out["shift"] = [s, m]
        except (TypeError, ValueError):
            pass
    return out


def custom_settings(cd, patterns=True):
    """Fill settings a new shape gets from cd; no Hz bass (user: new shapes start without it); patterns=False drops
    Nested / Tiles / Ripples"""
    out = {k: cd[k] for k in ("fill", "gate", "align", "ends")}
    out.update({k: True for k in CUSTOM_FLAGS if cd.get(k)})
    for key in ("nested", "tiles", "ripples"):  # drops at / turns: a new shape starts at its own middle
        if cd.get(key) and patterns:
            out[key] = {k: v for k, v in cd[key].items() if k not in ("at", "turns")}
    if cd.get("edge"):
        out["edge"] = cd["edge"]
    if cd.get("edge_mode") == "sideways":
        out["edge_mode"] = "sideways"
    rg = clean_range(cd.get("range"))
    if rg:
        out["range"] = rg
    return out


# ---------------------------------------------------------------- custom shapes
# Strokes sit in the shape's own box: u 0..1 left to right, v 0..1 bottom to top. A stroke is one of:
# {"kind": "poly", "pts": [[u, v], ...]}; a polygon's has "sides" too (polygon.py)
# {"kind": "curve", "pts": [anchor, handle, handle, anchor, ...]}, maybe "sharp" / "sym" (bezier.py)
# {"kind": "arc", "pts": [start, through, end], "k": how many u one v is, for it to be round} (arc.py)
# {"kind": "ellipse", "box": [u0, v0, u1, v1]}
# Curves and polygons can hold "shape" / "pattern" formulas (pattern.py).
# sh["pts"] = where three box corners are on the roll: (u0, v0), (u1, v0), (u0, v1); moving / turning only moves these.

ELLIPSE_STEPS = 360
CURVE_STEPS = 240
# role: none = outline and fill; edge = outline only, Fill / Spam ignore it; cut = fill line, no notes, splits the
# inside into areas
ROLES = ("edge", "cut")


def role_of(st):
    return st.get("role") if st.get("role") in ROLES else None


def colour_of(st):
    """A stroke's colour: 1..COLOURS as in areas.py, 0 = the shape's own."""
    return st.get("colour", 0) if st.get("role") != "cut" else 0


CENTRE_KEYS = ("nested", "tiles", "ripples")  # fills with centre points ('at'), kept in the box


def shelve_patterns(t, keep=None):
    """Takes the Inside patterns (Nested / Tiles / Ripples) off t except keep, saving their settings in
    t['patterns_kept'] (user 2026-10-18: a mouse wheel over Inside lost them; always a new dict, so a copy can be
    shelved safely). Centre points aren't kept."""
    kept = dict(t.get("patterns_kept") or {})
    for key in CENTRE_KEYS:
        if key != keep and key in t:
            c = t.pop(key)
            if c:
                kept[key] = {k: v for k, v in c.items() if k != "at"}
    if kept:
        t["patterns_kept"] = kept


def unshelve(t, key):
    """The settings kept for key on t (taken out of the kept ones), or None."""
    kept = dict(t.get("patterns_kept") or {})
    c = kept.pop(key, None)
    t.pop("patterns_kept", None)
    if kept:
        t["patterns_kept"] = kept
    return c


def moved_at(c, fn):
    """Fill settings c with their centre points moved by fn(u, v)."""
    at = c.get("at")
    if not at:
        return c
    if isinstance(at[0], (int, float)):
        return dict(c, at=list(fn(*at)))
    return dict(c, at=[list(fn(*p)) if p else None for p in at])


def clean_of_at(c, out):
    """A saved Nested / Tiles fill's 'of' (its own copy of a drawing) and 'at' (centre point), checked and put into
    out."""
    of = c.get("of")
    if isinstance(of, dict):
        strokes = clean_strokes(of.get("strokes"))
        if strokes:
            out["of"] = {"name": str(of.get("name", ""))[:100], "strokes": strokes}
    at = c.get("at")
    if isinstance(at, (list, tuple)) and len(at) == 2:
        try:
            u, v = float(at[0]), float(at[1])
            if math.isfinite(u) and math.isfinite(v):
                out["at"] = [u, v]
        except (TypeError, ValueError):
            pass


def clean_strokes(strokes):
    out = []
    for st in strokes or []:
        try:
            if st.get("kind") == "ellipse":
                box = [float(x) for x in st["box"]]
                if len(box) == 4:
                    out.append({"kind": "ellipse", "box": box})
            else:
                pts = [[float(u), float(v)] for u, v in st["pts"]]
                n = len(out)
                if st.get("kind") == "curve":
                    if len(pts) >= 4:
                        out.append(clean_curve(st, pts[:len(pts) - (len(pts) - 1) % 3]))
                elif st.get("kind") == "arc":
                    if len(pts) == 3:
                        out.append(clean_formulas(st, {"kind": "arc", "pts": pts, "k": arc_k(st)}))
                elif pts:
                    out.append({"kind": "poly", "pts": pts})
                    if st.get("free"):  # freehand, can be made perfect
                        out[-1].update(free=True, smooth=clean_level(st.get("smooth", 0)), k=arc_k(st))
                        ink = clean_ink(st.get("ink"), len(pts))
                        if ink:  # each point's width (from the hand's speed)
                            out[-1]["ink"] = ink
                    else:  # a line / polyline, or a polygon's sides (polygon.py)
                        if st.get("sides"):
                            out[-1]["sides"] = True
                            corners = clean_corners(st.get("corners"), len(pts))
                            if corners:
                                out[-1]["corners"] = corners
                        clean_formulas(st, out[-1])
                if len(out) > n and not out[-1].get("sides"):  # a wide pen on a line stroke (pen.py)
                    if "thick" in st and clean_thick(st["thick"]) > THICK_MIN:  # not a polygon's sides
                        out[-1]["thick"] = clean_thick(st["thick"])
                        if "pk" in st:  # the pen's own zoom
                            out[-1]["pk"] = pen_k(st)
                    pen = clean_pen(st.get("pen"))
                    if pen:
                        out[-1]["pen"] = pen
            if isinstance(st.get("src"), int) and out:  # which shape it came from (convert.py)
                out[-1]["src"] = st["src"]
            if st.get("role") in ROLES and out:
                out[-1]["role"] = st["role"]
            if isinstance(st.get("colour"), int) and 1 <= st["colour"] <= ALL_COLOURS and out:
                out[-1]["colour"] = st["colour"]
            layer = clean_layer(st.get("layer"))
            if layer and out:
                out[-1]["layer"] = layer
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return out


def clean_layer(layer):
    """A saved drawer layer -> a valid dict of its set keys (name, group, hidden, lock, mirror), or None."""
    if not isinstance(layer, dict):
        return None
    out = {}
    for key in ("name", "group"):
        text = layer.get(key)
        if isinstance(text, str):
            text = "".join(c for c in text if c >= " ").strip()[:100].strip()
            if text:
                out[key] = text
    for key in ("hidden", "lock"):
        if layer.get(key) is True:
            out[key] = True
    m = layer.get("mirror")  # mirror: id = linked strokes' number, ways = h / v / both, at = [u, v] mirrored across;
    try:  # way = which copy; edits on one are mirrored onto the others
        at = [float(m["at"][0]), float(m["at"][1])]
        if isinstance(m["id"], int) and m["ways"] in ("h", "v", "both") and all(abs(c) < 1e6 for c in at):
            out["mirror"] = {"id": m["id"], "ways": m["ways"], "at": at}  # abs < 1e6: no nan / inf
            if m.get("way") in ("", "h", "v", "hv"):
                out["mirror"]["way"] = m["way"]
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    return out or None


def clean_curve(st, pts):
    """A curve stroke from a file: points, sharp corners and symmetry checked."""
    out = {"kind": "curve", "pts": pts}
    last = (len(pts) - 1) // 3
    try:
        sharp = sorted({int(a) for a in st.get("sharp", ()) if 0 < int(a) < last})
    except (TypeError, ValueError):
        sharp = []
    if sharp:
        out["sharp"] = sharp
    if st.get("sym") in ("mirror", "turn") and last % 2 == 0:
        out["sym"] = st["sym"]
    return clean_formulas(st, out)


def clean_formulas(st, out):
    """out with st's shape / pattern formulas added, checked."""
    pat, form = clean_pattern(st.get("pattern")), clean_shape_formula(st.get("shape"))
    if pat:
        out["pattern"] = pat
    if form:
        out["shape"] = form
    if out.get("sides"):  # polygon's second pattern
        pat2 = clean_pattern(st.get("pattern2"))
        if pat2:
            out["pattern" if not pat else "pattern2"] = pat2
            if pat and st.get("mix") in MIXES:
                out["mix"] = st["mix"]
    return out


def takes_formula(st):
    """True for strokes that take formulas: lines, polylines, curves, arcs (not freehand or ellipses)."""
    return st["kind"] in ("curve", "arc") or st["kind"] == "poly" and not st.get("free")


@functools.lru_cache(maxsize=512)
def ellipse_points(u0, v0, u1, v1):
    """Ellipse points, cached: drag steps ask for them often."""
    cu, cv, ru, rv = (u0 + u1) / 2, (v0 + v1) / 2, (u1 - u0) / 2, (v1 - v0) / 2
    pts = [(cu - ru * math.cos(a), cv + rv * math.sin(a))
           for a in (2 * math.pi * i / ELLIPSE_STEPS for i in range(ELLIPSE_STEPS))]
    return tuple(pts + [pts[0]])


_POINTS = {}  # id(stroke) -> (stroke, copy, points): remembered curves / formulas
POINTS_KEPT = 4096
POINTS_MOST = 2_000_000  # points held in all: the memory cap (a count alone let old copies reach ~1 GB)
_JSON = {}  # id(strokes) -> (list, copy, JSON): see strokes_json
JSON_MOST = 16_000_000  # characters held in all
_held = [0, 0]  # [0] points in _POINTS, [1] characters in _JSON


def _remembers():
    """True on the window's own thread only: background jobs and undo work are never asked again."""
    return threading.current_thread() is threading.main_thread()


def strokes_json(strokes):
    """json.dumps(strokes), remembered while the list still equals the copy taken then."""
    k = _JSON.get(id(strokes))
    if k is not None and k[0] is strokes:
        try:
            if strokes == k[1]:
                return k[2]
        except Exception:  # noqa: BLE001 (a value that can't be compared: written out)
            pass
    text = json.dumps(strokes)
    if not _remembers():
        return text
    try:
        kept = marshal.loads(marshal.dumps(strokes))
    except ValueError:
        return text
    if len(_JSON) >= POINTS_KEPT or _held[1] + len(text) > JSON_MOST:
        _JSON.clear()
        _held[1] = 0
    old = _JSON.get(id(strokes))
    if old is not None:
        _held[1] -= len(old[2])
    _JSON[id(strokes)] = (strokes, kept, text)
    _held[1] += len(text)
    return text


def stroke_points(st):
    """A stroke as (u, v) points; ellipses start at the left and close; curves and formula strokes are remembered while
    unchanged."""
    if st["kind"] == "ellipse":
        return list(ellipse_points(*st["box"]))
    if not (st["kind"] in ("curve", "arc") or st.get("smooth") or has_formula(st)):
        return [tuple(p) for p in st["pts"]]
    k = _POINTS.get(id(st))
    if k is not None and k[0] is st:
        try:
            if st == k[1]:
                return list(k[2])
        except Exception:  # noqa: BLE001 (a value that can't be compared: worked out again)
            pass
    got = tuple(tuple(p) for p in _stroke_points(st))  # points as tuples: shared, never changed
    if not _remembers():
        return list(got)
    try:
        kept = marshal.loads(marshal.dumps(st))
    except ValueError:
        return list(got)
    if len(_POINTS) >= POINTS_KEPT or _held[0] + len(got) > POINTS_MOST:
        _POINTS.clear()
        _held[0] = 0
    old = _POINTS.get(id(st))
    if old is not None:
        _held[0] -= len(old[2])
    _POINTS[id(st)] = (st, kept, got)
    _held[0] += len(got)
    return list(got)


def _stroke_points(st):
    if st["kind"] == "curve":
        return formed_path(sample([tuple(p) for p in st["pts"]], CURVE_STEPS), st)
    if st["kind"] == "arc":
        return formed_path(arc_points(st["pts"], st.get("k", 1.0)), st)
    if st.get("smooth"):  # made-perfect freehand; drawn points stay
        return smooth_path(st["pts"], st["smooth"], st.get("k", 1.0))
    if st.get("sides") and has_formula(st):  # a polygon's sides with their shape / pattern
        out = []
        for side in formed_sides(st):
            out += side[1:] if out else side
        return out
    if not st.get("free") and has_formula(st):  # a line / polyline: formula along all of it, corners rounded
        return formed_path([tuple(p) for p in st["pts"]], st)
    return [tuple(p) for p in st["pts"]]


def plain_stroke(st):
    """The stroke without its formula keys."""
    return {key: v for key, v in st.items() if key not in ("shape", "pattern", "pattern2", "mix", "rev")}


def baked_stroke(st, modes, share=None):
    """The stroke as it looks with its formulas, as a plain curve (modes: symmetric halves it may get; share: how
    closely it follows)."""
    pts, sharp, sym = baked_path(st, None, modes, stroke_points(st), **({"share": share} if share else {}))
    out = {key: v for key, v in st.items()
           if key not in ("kind", "pts", "shape", "pattern", "pattern2", "mix", "corners", "sym", "rev", "k", "sides",
                          "sharp")}
    out.update(kind="curve", pts=pts)
    if sharp:
        out["sharp"] = sharp
    if sym:
        out["sym"] = sym
    return out


def path_closed(path):
    return len(path) >= 3 and math.dist(path[0], path[-1]) < 1e-6


def stroke_closed(st):
    return st["kind"] == "ellipse" or path_closed(st["pts"])


MEET = 1e-6  # ends this close count as one point


def join_paths(paths):
    """Point lists that meet end to end become one list."""
    def meet(a, b):
        return math.dist(a, b) < MEET

    done = [list(p) for p in paths if path_closed(p)]
    lines = {n: list(p) for n, p in enumerate(p for p in paths if not path_closed(p))}
    # same order as one-at-a-time joining; ends kept in a grid so only nearby lines are checked
    grid = {}  # (cell, end) -> sorted line numbers with that end there

    def cell(p):
        return math.floor(p[0] / MEET), math.floor(p[1] / MEET)

    def put(n, on):
        for end, p in ((0, lines[n][0]), (1, lines[n][-1])):
            got = grid.setdefault((cell(p), end), [])
            if on:
                bisect.insort(got, n)
            else:
                del got[bisect.bisect_left(got, n)]

    def cells(p):
        cu, cv = cell(p)
        return [(cu + du, cv + dv) for du in (-1, 0, 1) for dv in (-1, 0, 1)]

    def near(p):
        """Every line with an end in the cells round p."""
        for c in cells(p):
            for end in (0, 1):
                yield from grid.get((c, end), ())

    def first(n, p, end, best):
        """Lowest line below best, other than n, whose end (0 = start) meets p."""
        for c in cells(p):
            for m in grid.get((c, end), ()):
                if m >= best:
                    break
                if m != n and meet(p, lines[m][-end]):
                    best = m
                    break
        return best

    def partner(n):
        """The first line n meets, or None."""
        a = lines[n]
        best = first(n, a[-1], 0, math.inf)
        best = first(n, a[-1], 1, best)
        best = first(n, a[0], 0, best)
        return None if best == math.inf else best

    for n in lines:
        put(n, True)
    queue = [n for n in lines if partner(n) is not None]
    heapq.heapify(queue)
    # each line queued once; its partner is asked only at its turn
    queued = set(queue)
    while queue:
        i = queue[0]
        j = partner(i) if i in lines else None
        if j is None:
            heapq.heappop(queue)
            queued.discard(i)
            continue
        a, b = lines[i], lines[j]
        if meet(a[-1], b[0]):
            new = a + b[1:]
        elif meet(a[-1], b[-1]):
            new = a + b[-2::-1]
        else:
            new = a[::-1] + b[1:]
        put(i, False)
        put(j, False)
        del lines[j]
        lines[i] = new
        put(i, True)
        # only lines near the new ends can gain a partner; the others only lose one
        again = {i}
        again.update(near(new[0]))
        again.update(near(new[-1]))
        for m in again:
            if m in lines and m not in queued:
                queued.add(m)
                heapq.heappush(queue, m)
    return done + [lines[n] for n in sorted(lines)]


def stroke_span(st):
    """A stroke's [start, end] ends, or None if closed (curves by their points: sampling is slow)."""
    if st["kind"] == "curve" and not has_formula(st):
        pts = st["pts"]
        closed = math.dist(pts[0], pts[-1]) < 1e-6
    else:
        pts = stroke_points(st)
        closed = path_closed(pts)
    return None if closed else [tuple(pts[0]), tuple(pts[-1])]


def open_paths(strokes):
    """Open outlines of the drawing (u, v paths): a path whose both ends land on a line isn't one (user: no red dots
    there)."""
    plain = [st for st in strokes if not role_of(st)]
    spans = [s for s in map(stroke_span, plain) if s]
    paths = [path for path in join_paths(spans) if not path_closed(path)]
    if not paths:
        return paths
    pts = [np.asarray(stroke_points(st), float).reshape(-1, 2) for st in plain]
    pts = [p for p in pts if len(p) > 1]
    if not pts:
        return paths
    every = np.concatenate(pts)
    tol = max(np.ptp(every[:, 0]), np.ptp(every[:, 1]), 1e-12) * LAND_SHARE
    seg = np.concatenate([np.column_stack([p[:-1], p[1:]]) for p in pts])
    first = np.cumsum([0] + [len(p) - 1 for p in pts])
    loose = np.array([not path_closed(p) for p in pts])
    starts, ends = np.array([p[0] for p in pts]), np.array([p[-1] for p in pts])
    lo = np.minimum(seg[:, :2], seg[:, 2:]) - tol
    hi = np.maximum(seg[:, :2], seg[:, 2:]) + tol
    lox, loy, hix, hiy = (np.ascontiguousarray(a) for a in (lo[:, 0], lo[:, 1], hi[:, 0], hi[:, 1]))

    grid = _SegGrid(seg, tol) if len(paths) * len(seg) > GRID_FROM else None
    filed = {}  # stroke ends filed by spot, for lookup
    if grid is not None:
        for k in np.flatnonzero(loose):
            for p, piece in ((starts[k], first[k]), (ends[k], first[k + 1] - 1)):
                filed.setdefault((math.floor(p[0] / 1e-8), math.floor(p[1] / 1e-8)), []).append((p, piece))

    def lands(end):  # a stroke's own piece at this end doesn't count
        e = np.asarray(end, float)
        x, y = end
        if grid is not None:
            fx, fy = math.floor(x / 1e-8), math.floor(y / 1e-8)
            own = [piece for i in (-1, 0, 1) for j in (-1, 0, 1) for p, piece in filed.get((fx + i, fy + j), ())
                   if math.hypot(p[0] - x, p[1] - y) < 1e-9]
            return grid.near(e, np.asarray(own, np.int64)) <= tol
        own = np.r_[first[:-1][loose & (np.hypot(*(starts - e).T) < 1e-9)],
                    first[1:][loose & (np.hypot(*(ends - e).T) < 1e-9)] - 1]
        near = (lox <= x) & (hix >= x) & (loy <= y) & (hiy >= y)
        near[own] = False
        return nearest_on(end, seg[near], (1.0, 1.0))[0] <= tol

    return [path for path in paths if not (lands(path[0]) and lands(path[-1]))]


GRID_FROM = 200_000  # ends x pieces past this: open_paths uses the grid (_SegGrid)


class _SegGrid:
    """Line pieces ((m, 4): ax, ay, bx, by) cut into bits in a grid; near() gives the distance to the nearest one."""

    def __init__(self, seg, tol):
        a, b = seg[:, :2], seg[:, 2:]
        size = max(float(np.ptp(seg[:, [0, 2]])), float(np.ptp(seg[:, [1, 3]])), 1e-12)
        g = int(min(max(math.sqrt(len(seg)), 1), 256))
        bit = size / g  # longest bit
        n = np.maximum(np.ceil(np.hypot(*(b - a).T) / bit), 1).astype(np.int64)
        owner = np.repeat(np.arange(len(seg)), n)
        k = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        d = (b - a)[owner]
        t0, t1 = (k / n[owner])[:, None], ((k + 1) / n[owner])[:, None]
        p0, p1 = a[owner] + t0 * d, a[owner] + t1 * d
        p0[k == 0], p1[k == n[owner] - 1] = a[owner][k == 0], b[owner][k == n[owner] - 1]  # first / last bit: the
        # piece's exact ends
        self.cell = bit / 2 + tol  # cell size: bit / 2 + tol, so a point's 3x3 cells hold every bit within tol
        self.lo = np.minimum(seg[:, :2], seg[:, 2:]).min(0)
        key = self._key((p0 + p1) / 2)
        order = np.argsort(key, kind="stable")
        self.keys, self.bits, self.owner = key[order], np.column_stack([p0, p1])[order], owner[order]

    def _key(self, p):
        c = np.floor((np.asarray(p, float) - self.lo) / self.cell).astype(np.int64)
        return c[..., 0] * 1_000_003 + c[..., 1]

    def near(self, p, own):
        """Distance from p to the nearest piece not in own (piece ids); inf if none."""
        cx, cy = np.floor((p - self.lo) / self.cell).astype(np.int64)
        want = np.array([(cx + i) * 1_000_003 + cy + j for i in (-1, 0, 1) for j in (-1, 0, 1)], np.int64)
        lo, hi = np.searchsorted(self.keys, want), np.searchsorted(self.keys, want, side="right")
        idx = np.concatenate([np.arange(s, e) for s, e in zip(lo, hi)]) if (hi > lo).any() else np.zeros(0, np.int64)
        if len(own) and len(idx):
            idx = idx[~np.isin(self.owner[idx], own)]
        return nearest_on(p, self.bits[idx], (1.0, 1.0))[0] if len(idx) else math.inf


class _BoxGrid:
    """Boxes filed by grid cell: at(p) = boxes that may cover p (a superset; the widest are always included)."""
    FILED = 32

    def __init__(self, lox, loy, hix, hiy):
        self.lo = np.array([lox.min(), loy.min()])
        g = int(min(max(math.sqrt(len(lox)), 1), 512))
        self.cell = np.maximum((np.array([hix.max(), hiy.max()]) - self.lo) / g, 1e-12)
        c0, c1 = self._cell(np.column_stack([lox, loy])), self._cell(np.column_stack([hix, hiy]))
        w = c1 - c0 + 1
        cnt = w[:, 0] * w[:, 1]
        by = np.argsort(cnt, kind="stable")
        fits = np.cumsum(cnt[by]) <= self.FILED * len(cnt)
        self.wide = np.sort(by[~fits])
        ids = np.sort(by[fits])
        n = cnt[ids]
        owner = np.repeat(ids, n)
        k = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        key = (c0[owner, 0] + k // w[owner, 1]) * 1_000_003 + c0[owner, 1] + k % w[owner, 1]
        order = np.lexsort((owner, key))
        self.keys, self.owner = key[order], owner[order]

    def _cell(self, p):
        return np.floor((p - self.lo) / self.cell).astype(np.int64)

    def at(self, p):
        cx, cy = self._cell(np.asarray(p, float))
        k = cx * 1_000_003 + cy
        s, e = np.searchsorted(self.keys, k), np.searchsorted(self.keys, k, side="right")
        return np.sort(np.concatenate([self.owner[s:e], self.wide]))  # wide boxes are never also filed: no repeats


def nearest_on(p, seg, scale):
    """Distance from p to the nearest segment ((m, 4): ax, ay, bx, by) in scale units, and its spot; (inf, None) if
    none."""
    if not len(seg):
        return math.inf, None
    k = np.asarray(scale, float)
    a, b, q = seg[:, :2] * k, seg[:, 2:] * k, np.asarray(p, float) * k
    d = b - a
    ll = (d * d).sum(1)
    t = np.clip(((q - a) * d).sum(1) / np.where(ll == 0, 1, ll), 0, 1)
    at = a + t[:, None] * d
    dist = np.hypot(*(q - at).T)
    i = int(np.argmin(dist))
    return float(dist[i]), tuple((at[i] / k).tolist())


def strokes_closed(strokes):
    """True if there is an outline and no open paths."""
    return any(not role_of(st) for st in strokes) and not open_paths(strokes)


def fillable(strokes):
    """True if there are strokes: Fill / Spam close gaps with straight lines (fill_plan)."""
    return bool(strokes)


# Gap sizes for Fill / Spam, in beats / keys (not screen pixels, so zoom changes nothing).
TOUCH_BEATS, TOUCH_KEYS = 1 / 64, 1.0  # loose ends this close (beats, keys) count as touching
FLAT_KEYS, FLAT_BEATS = 0.5, 1 / 64  # an open part this flat (keys / beats from its closing line) has no inside
LAND_SHARE = 1e-4  # an end this share of the drawing's size from a line counts as on it
# box big enough that LAND_SHARE and TOUCH_* stay small (user: a small box joined far ends)
DRAWN_FRAME = [[0.0, 0.0], [TOUCH_BEATS / LAND_SHARE, 0.0], [0.0, TOUCH_KEYS / LAND_SHARE]]
ON_LINE = 0.01  # an end this close to a line (TOUCH_* units) needs no closer
SAME_SIZE = 0.98  # areas this close in size count as equal (row_done)
_plans = {}
_plan_chars = [0]  # rough size of the remembered plans (key lengths)
PLAN_CHARS = 20_000_000
_spans = {}
_faces_of = {}
_inner = {}
INNER_MOST = 4000


def _inner_room():
    """drops the oldest half of _inner past INNER_MOST (a smaller limit made edits slow)"""
    if len(_inner) > INNER_MOST:
        for k in list(_inner)[:len(_inner) // 2]:
            del _inner[k]


def near_ends(p, q):
    return abs(p[0] - q[0]) <= TOUCH_BEATS + 1e-9 and abs(p[1] - q[1]) <= TOUCH_KEYS + 1e-9


def close_gaps(opens, polys):
    """Joins touching loose ends, nearest first (ties: earlier part), until none touch; a part closing on itself goes to
    polys. -> (open parts left, closers)"""
    cell = TOUCH_BEATS + 1e-9, TOUCH_KEYS + 1e-9
    ends, grid = [], {}
    for a in opens:
        ends += [a[0], a[-1]]  # end 2i: part i's start, 2i + 1: its end
    for e, p in enumerate(ends):
        grid.setdefault((math.floor(p[0] / cell[0]), math.floor(p[1] / cell[1])), []).append(e)
    near = []
    for (cx, cy), here in grid.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for e in here:
                    for f in grid.get((cx + dx, cy + dy), ()):
                        p, q = ends[e], ends[f]
                        if e < f and near_ends(p, q):
                            near.append((max(abs(p[0] - q[0]) / TOUCH_BEATS, abs(p[1] - q[1]) / TOUCH_KEYS), e, f))
    near.sort()
    pts = dict(enumerate(opens))  # parts left, by place; a join keeps the earlier one's place
    first = {i: 2 * i for i in pts}
    last = {i: 2 * i + 1 for i in pts}
    owner = [e // 2 for e in range(len(ends))]  # part each end belongs to (updated on joins)
    used = [False] * len(ends)

    def order(e, f):  # same order as the old one-pair-at-a-time scan
        i, j = owner[e], owner[f]
        if i == j:
            return None if len(pts[i]) < 3 else (i, i, 0, last[i], first[i])
        if i > j:
            e, f, i, j = f, e, j, i
        return i, j, (1 if e == last[i] else 3) + (f == last[j]), e, f

    closers, k = [], 0
    while k < len(near):  # equally near pairs as one group; lowest order() first
        t = k
        while t < len(near) and near[t][0] == near[k][0]:
            t += 1
        group, k = near[k:t], t
        heap, by_end = [], {}
        for _, e, f in group:
            by_end.setdefault(e, []).append((e, f))
            by_end.setdefault(f, []).append((e, f))
            got = None if used[e] or used[f] else order(e, f)
            if got is not None:
                heap.append(got)
        heapq.heapify(heap)
        while heap:  # after a join, only pairs at its new ends go back in the heap
            best = heapq.heappop(heap)  # stale heap entries are skipped
            i, j, how, e, f = best  # no rescan of the whole group (that was quadratic on copies)
            if used[e] or used[f] or order(e, f) != best:
                continue
            used[e] = used[f] = True
            closers.append([ends[e], ends[f]])
            a = pts.pop(i)
            if how == 0:
                polys.append(a + [a[0]])
                continue
            b = pts.pop(j)
            a = a if how in (1, 2) else a[::-1]
            b = b if how in (1, 3) else b[::-1]
            pts[i] = a + b
            first[i] = last[i] if how in (3, 4) else first[i]
            last[i] = first[j] if how in (2, 4) else last[j]
            owner[last[i]] = i
            for end in {first[i], last[i]}:
                for e2, f2 in by_end.get(end, ()):
                    got = None if used[e2] or used[f2] else order(e2, f2)
                    if got is not None:
                        heapq.heappush(heap, got)
    return [pts[i] for i in sorted(pts)], closers


def flat_path(path):
    """True if the open path stays within FLAT_KEYS / FLAT_BEATS of its end-to-end line: no inside to fill."""
    a = np.asarray(path, float).reshape(-1, 2)
    (b0, p0), (b1, p1) = a[0], a[-1]
    db, dp = b1 - b0, p1 - p0
    for along, across, lim, d_along, d_across, s in ((0, 1, FLAT_KEYS, db, dp, b0), (1, 0, FLAT_BEATS, dp, db, p0)):
        if abs(d_along) < 1e-12:
            continue
        t = (a[:, along] - s) / d_along
        if ((t < -1e-9) | (t > 1 + 1e-9)).any():  # it goes back past its ends, so this axis can't be the line
            continue
        line = a[0, across] + t * d_across
        if (np.abs(a[:, across] - line) <= lim + 1e-9).all():
            return True
    return abs(db) < 1e-12 and abs(dp) < 1e-12


def fill_plan(sh):
    """Fill / Spam's view of a shape's outline (beats / pitch): polys (closed loops, the inside), closers (gap lines),
    flat (no inside, outline notes kept), attached (both ends on a line: walls between areas, outline notes kept;
    user)."""
    key = (strokes_json(sh["strokes"]), json.dumps(sh["pts"]))
    got = _plans.get(key)
    if got is not None:
        return got
    # also capped by size: copies with many pieces are each a new big outline
    if len(_plans) > 300 or _plan_chars[0] > PLAN_CHARS:
        _plans.clear()
        _plan_chars[0] = 0
    _plan_chars[0] += len(key[0]) + len(key[1])
    paths = join_paths(role_paths(sh)[None])
    polys = [p for p in paths if path_closed(p)]
    opens = [list(map(tuple, p)) for p in paths if not path_closed(p)]
    opens, closers = close_gaps(opens, polys)
    lines =[np.asarray(p, float).reshape(-1, 2) for p in polys + opens]
    seg = np.concatenate([np.column_stack([p[:-1], p[1:]]) for p in lines if len(p) > 1] or [np.zeros((0, 4))])
    first = np.cumsum([0] + [max(len(p) - 1, 0) for p in lines])
    scale = (1 / TOUCH_BEATS, 1 / TOUCH_KEYS)
    reach = np.array([TOUCH_BEATS, TOUCH_KEYS]) * (1 + 1e-9)  # segments whose box is within reach
    lox, loy = (np.minimum(seg[:, :2], seg[:, 2:]) - reach).T
    hix, hiy = (np.maximum(seg[:, :2], seg[:, 2:]) + reach).T
    # past GRID_FROM: ends test only the grid's nearby pieces (all pairs was quadratic)
    grid = _BoxGrid(lox, loy, hix, hiy) if len(opens) * len(seg) > GRID_FROM else None
    flat, attached, n_closed = [], [], len(polys)
    for i, path in enumerate(opens):
        k = n_closed + i
        ends = []
        far = np.hypot(*((np.asarray(path, float) - path[0]) * scale).T) > 1 + 1e-9
        out0 = int(np.argmax(far)) if far.any() else len(path) - 1  # first point out of an end's reach
        far = np.hypot(*((np.asarray(path, float) - path[-1]) * scale).T) > 1 + 1e-9
        out1 = len(path) - 1 - int(np.argmax(far[::-1])) if far.any() else -1
        # its own pieces near that end don't count (user: a small U landed on its own pieces); a line touching itself (a
        # 6) still lands
        for end, own in ((path[0], range(first[k], first[k] + out0)),
                         (path[-1], range(first[k] + max(out1, 0), first[k + 1]))):
            if grid is None:
                keep = (lox <= end[0]) & (hix >= end[0]) & (loy <= end[1]) & (hiy >= end[1])
                keep[list(own)] = False
                ends.append(nearest_on(end, seg[keep], scale))
                continue
            idx = grid.at(end)
            idx = idx[(lox[idx] <= end[0]) & (hix[idx] >= end[0]) & (loy[idx] <= end[1]) & (hiy[idx] >= end[1])
                      & ((idx < own.start) | (idx >= own.stop))]
            ends.append(nearest_on(end, seg[idx], scale))
        if all(d <= 1 for d, _ in ends):
            (d0, p0), (d1, p1) = ends
            for d, a, b in ((d0, p0, path[0]), (d1, path[-1], p1)):
                if d > ON_LINE:
                    closers.append([a, b])
            attached.append(([p0] if d0 > ON_LINE else []) + path + ([p1] if d1 > ON_LINE else []))
        elif flat_path(path):
            flat.append(path)
        else:
            polys.append(path + [path[0]])
            closers.append([path[-1], path[0]])
    got = _plans[key] = {"polys": polys, "closers": closers, "flat": flat, "attached": attached}
    return got


def gap_lines(sh):
    """Gap-closing straight lines of a custom shape for Fill / Spam (drawn dashed); none for text."""
    return [] if sh.get("text") else fill_plan(sh)["closers"]


def join_strokes(strokes):
    """Joins open plain lines that meet end to end (same role and colour); curves, circles, formula and thick lines stay
    as they are (joining thick lines lost their pen)."""
    def plain_line(st):
        return st["kind"] == "poly" and not stroke_closed(st) and not has_formula(st) \
            and not (st.get("thick") or 0) > THICK_MIN

    others = [st for st in strokes if not plain_line(st)]
    order = ("",) + ROLES
    kinds = sorted({(role_of(st) or "", colour_of(st)) for st in strokes if plain_line(st)},
                   key=lambda k: (order.index(k[0]), k[1]))
    for role, colour in kinds:
        lines = [[list(p) for p in st["pts"]] for st in strokes
                 if plain_line(st) and (role_of(st) or "") == role and colour_of(st) == colour]
        keep = dict(({"role": role} if role else {}), **({"colour": colour} if colour else {}))
        others += [dict({"kind": "poly", "pts": pts}, **keep) for pts in join_paths(lines)]
    return others


def custom_strokes(sh):
    if sh.get("text"):
        return text_polys(sh)
    # round away float noise in the frame (it gave stray notes)
    (b0, p0), (b1, p1), (b2, p2) = ([round(b, 9), round(p, 9)] for b, p in sh["pts"])
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    paths = [[(b0 + u * ub + v * vb, p0 + u * up + v * vp) for u, v in stroke_points(st)] for st in sh["strokes"]]
    lines = row_lines(sh)
    if lines is None:
        return paths
    lo, hi = lines
    la, lb, ha, hb, li, hi_in = lo - ROW_HOLD, lo + ROW_HOLD, hi - ROW_HOLD, hi + ROW_HOLD, lo + ROW_INSET, hi - ROW_INSET
    return [[(b, li if la < p < lb else hi_in if ha < p < hb else p) for b, p in path] for path in paths]  # inlined: a
    # call per point is slow on big outlines


ROW_INSET = 1e-4  # keys: how far inside a box's row line an outline on it is moved
ROW_HOLD = 0.02  # keys: outline points this near a row line are snapped onto it


def row_lines(sh):
    """(bottom, top) keys of an upright box lying on the lines between keys, else None. custom_strokes puts outline
    points this near them a hair inside, or the row past them gets stray notes."""
    pts = sh.get("pts")
    if not pts or len(pts) < 3 or "notes" in sh:
        return None
    (b0, p0), (_, p1), (b2, p2) = pts[:3]
    if p0 != p1 or b0 != b2 or abs(p2 - p0) <= 4 * ROW_HOLD:
        return None
    lo, hi = sorted((p0, p2))
    if abs(lo - math.floor(lo) - 0.5) > 1e-9 or abs(hi - math.floor(hi) - 0.5) > 1e-9:
        return None
    return lo, hi


def role_paths(sh):
    """Paths by role: {None: outline and fill, "edge": outline only, "cut": fill lines}; text: all under None."""
    paths = custom_strokes(sh)
    out = {None: [], "edge": [], "cut": []}
    if sh.get("text"):
        out[None] = paths
        return out
    for st, path in zip(sh["strokes"], paths):
        out[role_of(st)].append(path)
    return out


def box_frame(b0, p0, b1, p1):
    """Three frame points of the box from (b0, p0) to (b1, p1)."""
    bl, bh, pl, ph = min(b0, b1), max(b0, b1), min(p0, p1), max(p0, p1)
    return [[bl, pl], [bh, pl], [bl, ph]]


def normalize_strokes(strokes):
    """Strokes stretched to fill 0..1; also the width / height ratio (None if flat)."""
    pts = [p for st in strokes for p in stroke_points(st)]
    us, vs = [u for u, _ in pts], [v for _, v in pts]
    ul, vl = min(us), min(vs)
    w, h = max(us) - ul, max(vs) - vl

    def fix(u, v):
        return [round((u - ul) / w, 6) if w > 1e-9 else 0.5, round((v - vl) / h, 6) if h > 1e-9 else 0.5]

    out = []
    for st in strokes:
        if st["kind"] == "ellipse":
            u0, v0, u1, v1 = st["box"]
            out.append(dict(st, box=fix(u0, v0) + fix(u1, v1)))
        else:
            new = dict(st, pts=[fix(u, v) for u, v in st["pts"]])
            if (st["kind"] == "arc" or st.get("free")) and w > 1e-9 and h > 1e-9:
                new["k"] = st.get("k", 1.0) * h / w  # k scales with the ratio: arcs stay round
            if "pk" in st and w > 1e-9 and h > 1e-9:  # wide pen's own k (pen.pen_k), any line stroke
                new["pk"] = st["pk"] * h / w
            if w > 1e-9 and h > 1e-9:
                moved_formulas(new, lambda u, v: (u / w, v / h))
            out.append(new)
    return out, (w / h if w > 1e-9 and h > 1e-9 else None)


def normalize_areas(strokes, areas):
    """Areas (u, v, colour) moved as normalize_strokes moves strokes."""
    pts = [p for st in strokes for p in stroke_points(st)]
    if not pts or not areas:
        return []
    us, vs = [u for u, _ in pts], [v for _, v in pts]
    ul, vl = min(us), min(vs)
    w, h = max(us) - ul, max(vs) - vl
    return [[round((u - ul) / w, 6) if w > 1e-9 else 0.5, round((v - vl) / h, 6) if h > 1e-9 else 0.5, c]
            for u, v, c in areas]


# ---------------------------------------------------------------- live drawing
# With "Live shape" on, lines / curves / arcs / squares / circles drawn on the roll become strokes of one custom shape.

def frame_to_bp(pts):
    """Frame points -> function (u, v) -> (beat, pitch)."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    return lambda u, v: (b0 + u * ub + v * vb, p0 + u * up + v * vp)


def frame_to_uv(pts):
    """Frame points -> function (beat, pitch) -> (u, v); None if flat."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    det = ub * vp - up * vb
    if abs(det) < 1e-12:
        return None
    return lambda b, p: (((b - b0) * vp - (p - p0) * vb) / det, (ub * (p - p0) - up * (b - b0)) / det)


def uv_k(pts, k):
    """Screen ratio of the box's v edge to its u edge, with k beats per key."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    lu, lv = math.hypot((b1 - b0) / k, p1 - p0), math.hypot((b2 - b0) / k, p2 - p0)
    return lv / lu if lu > 1e-12 and lv > 1e-12 else 1.0


def frame_upright(pts):
    """True if the box isn't turned (u along time, v along pitch)."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    return abs(p1 - p0) < 1e-12 and abs(b2 - b0) < 1e-12


def map_stroke(st, fn, su=1.0, sv=1.0):
    """Stroke with every point moved by fn(u, v) -> (u, v); su, sv: how much wider / taller it gets (keeps arcs
    round)."""
    if st["kind"] == "ellipse":
        (a, b), (c, d) = fn(*st["box"][:2]), fn(*st["box"][2:])
        return dict(st, box=[min(a, c), min(b, d), max(a, c), max(b, d)])
    new = dict(st, pts=[list(fn(u, v)) for u, v in st["pts"]])
    if st["kind"] == "arc" or st.get("free"):  # freehand k works like an arc's
        new["k"] = st.get("k", 1.0) * abs(su / sv)
    if "pk" in st:  # wide pen's own k, scaled the same way
        new["pk"] = st["pk"] * abs(su / sv)
    moved_formulas(new, fn)  # formulas (a curve's) move too
    return new


def refit(sh, song_beats=False):
    """Refit the box around the drawing: strokes back to 0..1, frame moved, nothing moves on the roll. Hz tones follow
    the left edge (user); song_beats: they stay on their beats (Split)."""
    pts = [p for st in sh["strokes"] for p in stroke_points(st)]
    if not pts:
        return
    us, vs = [u for u, _ in pts], [v for _, v in pts]
    ul, vl = min(us), min(vs)
    w, h = max(us) - ul, max(vs) - vl
    if w < 1e-9:
        ul, w = ul - 0.5, 1.0
    if h < 1e-9:
        vl, h = vl - 0.5, 1.0
    if abs(ul) < 1e-12 and abs(vl) < 1e-12 and abs(w - 1) < 1e-12 and abs(h - 1) < 1e-12:
        if sh.get("fit"):  # refit a fitted box to the drawing
            fit_upright(sh)
        return
    to_bp = frame_to_bp(sh["pts"])
    left = left_edge(sh)
    sh["pts"] = [list(to_bp(ul, vl)), list(to_bp(ul + w, vl)), list(to_bp(ul, vl + h))]
    if sh.get("hz") and song_beats:  # Hz tones stay where they were (they count from the left edge)
        sh["hz"] = shifted_hz(sh["hz"], left - left_edge(sh))
    for st in sh["strokes"]:  # same dicts kept: a formula window may hold them
        new = map_stroke(st, lambda u, v: ((u - ul) / w, (v - vl) / h), 1 / w, 1 / h)
        st.clear()
        st.update(new)
    if sh.get("areas"):
        sh["areas"] = [[(u - ul) / w, (v - vl) / h, c] for u, v, c in sh["areas"]]
    for key in CENTRE_KEYS:  # centre points (Nested, Tiles, Ripples) stay put on the roll
        if sh.get(key):
            sh[key] = moved_at(sh[key], lambda u, v: ((u - ul) / w, (v - vl) / h))
    r = sh.get("round")
    if r:  # round scales with h / w, like an arc's k
        sh["round"] = r * h / w if isinstance(r, (int, float)) else [x * h / w for x in r]
    if sh.get("fit"):  # a fitted box hugs the drawing again
        fit_upright(sh)


def stroke_ends(strokes):
    """Points strokes can join onto: polyline points, curve / arc ends (with a formula: its ends as seen)."""
    out = []
    for st in strokes:
        if st["kind"] != "ellipse" and has_formula(st) and not st.get("sides"):  # polygons keep all their corners
            path = stroke_points(st)
            out += [list(path[0]), list(path[-1])]
        elif st["kind"] == "poly":
            out += st["pts"]
        elif st["kind"] in ("curve", "arc"):
            out += [st["pts"][0], st["pts"][-1]]
    return out


def bp_k(pts, k):
    """Beats per key on screen where one v of the box is k u; 1 if there is none."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    # solves uv_k = k for x = 1 / K²
    num, den = k * k * up * up - vp * vp, vb * vb - k * k * ub * ub
    x = num / den if abs(den) > 1e-18 else -1
    return 1 / math.sqrt(x) if x > 1e-18 else 1.0


def drawn_view(sh):
    """The view a custom shape was first drawn in, as (a, c): from its text box, its "round", or its first arc /
    freehand k; None if none (user: "first drawn proportion", at any angle)."""
    if sh.get("text"):
        x0, y0, x1, y1 = sh["text"]["bbox"]
        r = (y1 - y0) / (x1 - x0) if x1 > x0 and y1 > y0 else None
    else:
        r = sh.get("round")
        if r is None:
            r = next((st["k"] for st in sh["strokes"] if "k" in st and (st["kind"] == "arc" or st.get("free"))), None)
    if not r:
        return None
    m, n = (0.0, float(r)) if isinstance(r, (int, float)) else (float(r[0]), float(r[1]))
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    det = ub * vp - up * vb
    if abs(det) < 1e-12 or n <= 0:
        return None
    # one beat (e) and one key (f) in the box, then in the view
    (eu, ev), (fu, fv) = (vp / det, -up / det), (-vb / det, ub / det)
    e, f = (eu + m * ev, n * ev), (fu + m * fv, n * fv)
    s2 = 1 / (e[0] * e[0] + e[1] * e[1])
    a, c = s2 * (e[0] * f[0] + e[1] * f[1]), s2 * abs(e[0] * f[1] - e[1] * f[0])
    return (round(a, 12), round(c, 12)) if c > 1e-15 else None


def stroke_bp(sh, k):
    """Stroke k of custom shape sh in beats / pitch, the way add_stroke takes it."""
    st = sh["strokes"][k]
    to_bp = frame_to_bp(sh["pts"])
    if st["kind"] == "ellipse" and not frame_upright(sh["pts"]):
        st = dict({k: v for k, v in st.items() if k != "box"}, kind="curve", pts=ellipse_bezier(st["box"]))
    new = map_stroke(st, to_bp)
    if "k" in st:
        new["k"] = bp_k(sh["pts"], st["k"])
    if "pk" in st:  # pk: the pen's own k, converted the same way
        new["pk"] = bp_k(sh["pts"], st["pk"])
    return new


ADD_CELL = 1e-6  # grid cell in the box's u / v, wider than the joining distance 1e-7


def add_stroke(sh, st, at=None):
    """Add stroke st (beats / pitch) to custom shape sh at number at (default: last), join its ends to other strokes'
    points and refit the box. Returns that number."""
    to_uv = frame_to_uv(sh["pts"])
    if st["kind"] == "ellipse" and not frame_upright(sh["pts"]):  # turned box: an ellipse only fits as a curve
        st = dict({k: v for k, v in st.items() if k != "box"}, kind="curve", pts=ellipse_bezier(st["box"]))
    new = map_stroke(st, to_uv)
    if new.get("free") or new["kind"] == "arc":  # k in beats per key -> u per v of the box
        new["k"] = uv_k(sh["pts"], st.get("k", 1.0))
    if "pk" in st:  # pk: the pen's own k, converted the same way
        new["pk"] = uv_k(sh["pts"], st["pk"])
    if new["kind"] != "ellipse":
        grid = {}  # points filed by grid cell: a new point checks its own cell and the 8 round it
        for n, q in enumerate(stroke_ends(sh["strokes"])):
            grid.setdefault((math.floor(q[0] / ADD_CELL), math.floor(q[1] / ADD_CELL)), []).append((n, q))
        for i in (0, len(new["pts"]) - 1) if new["kind"] != "poly" else range(len(new["pts"])):
            p = new["pts"][i]
            cu, cv = math.floor(p[0] / ADD_CELL), math.floor(p[1] / ADD_CELL)
            best = min(((math.dist(p, q), n, q) for du in (-1, 0, 1) for dv in (-1, 0, 1)
                        for n, q in grid.get((cu + du, cv + dv), ())), default=None)
            if best is not None and best[0] < 1e-7:
                new["pts"][i] = list(best[2])
        if new["kind"] == "poly" and len(new["pts"]) >= 3 and math.dist(new["pts"][0], new["pts"][-1]) < 1e-7:
            new["pts"][-1] = list(new["pts"][0])
    at = len(sh["strokes"]) if at is None else at
    sh["strokes"].insert(at, new)
    refit(sh)
    return at


JOIN_CELL = 1e-3  # grid cell in beats / keys, for finding points to join


def plain_poly(st):
    """True for a plain polyline (no formula, freehand, smooth, sides or pen k): add_strokes' quick way."""
    return st["kind"] == "poly" and not st.get("free") and not st.get("smooth") and not st.get("sides") \
        and not has_formula(st) and "pk" not in st  # a wide pen's zoom goes through add_stroke


def add_strokes(sh, strokes):
    """add_stroke for each of strokes, with EXACTLY the same numbers (same sums, same order). Plain polylines into an
    empty plain shape take a faster path; anything else goes one by one. Check: dev/scratch/live_compare.py."""
    if sh["strokes"] or not all(plain_poly(st) for st in strokes) or any(
            sh.get(key) for key in ("hz", "areas", "fit") + CENTRE_KEYS):
        for st in strokes:
            add_stroke(sh, st)
        return
    bps = [[list(map(float, p)) for p in st["pts"]] for st in strokes]
    if bps:
        flat = [p for pts in bps for p in pts]
        reach = max(max(b for b, _ in flat) - min(b for b, _ in flat), max(p for _, p in flat) - min(p for _, p in flat))
        if reach * 1e-6 > JOIN_CELL:  # the joining distance must fit in a grid cell, else add one by one
            for st in strokes:
                add_stroke(sh, st)
            return
    maps = []  # (left, width, bottom, height) of each fit that moved points
    made = []  # per stroke: (points in u, v after joining, maps done then)
    low = high = None  # [u, v] of the lowest / highest point so far
    grid = {}  # beats / keys cell -> [(order, stroke, point)]
    cur = {}  # (stroke, point) -> [u, v, maps done]
    order = 0

    def now(j, i):
        c = cur.get((j, i))
        if c is None:
            u, v = made[j][0][i]
            c = cur[(j, i)] = [u, v, made[j][1]]
        for ul, w, vl, h in maps[c[2]:]:
            c[0], c[1] = (c[0] - ul) / w, (c[1] - vl) / h
        c[2] = len(maps)
        return c

    for j, st in enumerate(strokes):
        to_uv = frame_to_uv(sh["pts"])
        pts = [list(to_uv(u, v)) for u, v in st["pts"]]
        for i, p in enumerate(pts):  # join to the nearest point of earlier strokes, within 1e-7
            b, k = bps[j][i]
            cb, ck = math.floor(b / JOIN_CELL), math.floor(k / JOIN_CELL)
            best = None
            for db in (-1, 0, 1):
                for dk in (-1, 0, 1):
                    for o, jj, ii in grid.get((cb + db, ck + dk), ()):
                        q = now(jj, ii)
                        d = math.dist(p, q[:2])
                        if best is None or (d, o) < best[:2]:
                            best = (d, o, q)
            if best is not None and best[0] < 1e-7:
                pts[i] = [best[2][0], best[2][1]]
        if len(pts) >= 3 and math.dist(pts[0], pts[-1]) < 1e-7:
            pts[-1] = list(pts[0])
        made.append((pts, len(maps)))
        for i in range(len(pts)):
            b, k = bps[j][i]
            grid.setdefault((math.floor(b / JOIN_CELL), math.floor(k / JOIN_CELL)), []).append((order, j, i))
            order += 1
        # refit: the box round every point; old lowest / highest followed through the maps
        us = [p[0] for p in pts] + ([low[0], high[0]] if low else [])
        vs = [p[1] for p in pts] + ([low[1], high[1]] if low else [])
        if not us:
            continue
        ul, vl = min(us), min(vs)
        w, h = max(us) - ul, max(vs) - vl
        low, high = [ul, vl], [max(us), max(vs)]
        if w < 1e-9:
            ul, w = ul - 0.5, 1.0
        if h < 1e-9:
            vl, h = vl - 0.5, 1.0
        if abs(ul) < 1e-12 and abs(vl) < 1e-12 and abs(w - 1) < 1e-12 and abs(h - 1) < 1e-12:
            continue
        to_bp = frame_to_bp(sh["pts"])
        sh["pts"] = [list(to_bp(ul, vl)), list(to_bp(ul + w, vl)), list(to_bp(ul, vl + h))]
        maps.append((ul, w, vl, h))
        low = [(low[0] - ul) / w, (low[1] - vl) / h]
        high = [(high[0] - ul) / w, (high[1] - vl) / h]
        r = sh.get("round")
        if r:
            sh["round"] = r * h / w if isinstance(r, (int, float)) else [x * h / w for x in r]
    sizes = [len(pts) for pts, _ in made]
    at = np.array([p for pts, _ in made for p in pts], float).reshape(-1, 2)
    first = np.array([m for (pts, m) in made for _ in pts], np.int64)  # maps done when each point was put in
    # (ascending)
    for m, (ul, w, vl, h) in enumerate(maps):  # map m reaches the points put in before it
        e = int(np.searchsorted(first, m, "right"))
        at[:e, 0] = (at[:e, 0] - ul) / w
        at[:e, 1] = (at[:e, 1] - vl) / h
    rows = at.tolist()
    k = 0
    for st, n in zip(strokes, sizes):
        sh["strokes"].append(dict(st, pts=rows[k:k + n]))
        k += n


def new_live_shape(defaults, custom_defaults, k=None):
    """An empty custom shape to draw into, box 1 beat by 1 key. k: beats per key on screen, or a drawn_view (a, c)
    pair."""
    sh = dict(defaults, kind="custom", name=tr("custom.live_drawing"), strokes=[], **custom_settings(custom_defaults),
              pts=[[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    if isinstance(k, (tuple, list)):  # round: k alone when a = 0, else [a, c]
        k = k[1] if abs(k[0]) < 1e-12 else [k[0], k[1]]
    if k:
        sh["round"] = k
    return sh


# Fit box to drawing: frame and drawing stay, only the shown box changes (user: it must keep what the piano roll shows).
# sh["fit"]: the straight box round the drawing, three corners in the frame's u / v; moves carry it, box handles change
# the frame alike (roll_custom.box_frame)

def box_pts(sh):
    """Box shown round a custom shape as three corners: the fitted box, else sh["pts"]."""
    fit = sh.get("fit")
    if not fit:
        return sh["pts"]
    to_bp = frame_to_bp(sh["pts"])
    (b0, p0), (b1, p1), (b2, p2) = (to_bp(u, v) for u, v in fit)
    if abs(p1 - p0) < 1e-7:  # a straight box (within 1e-7) counts as exactly straight: rounding corners alone could
    # leave 1e-9 apart
        p1 = p0
    if abs(b2 - b0) < 1e-7:
        b2 = b0
    return [[round(b, 9) + 0.0, round(p, 9) + 0.0] for b, p in ((b0, p0), (b1, p1), (b2, p2))]


def drawing_in_box(sh):
    """(strokes, areas, box) of a custom shape in its shown box: as stored, or for a fitted box redrawn in it (ellipses,
    arcs, freehand and formulas become polylines). Saving to the library uses it (user: saved as shown)."""
    if not sh.get("fit"):
        return sh["strokes"], sh.get("areas", []), sh["pts"]
    to_box = frame_to_uv(sh["fit"])
    strokes = []
    for st in sh["strokes"]:
        if st["kind"] in ("poly", "curve") and not has_formula(st):
            strokes.append(map_stroke(st, to_box))
        else:
            own = {k: v for k, v in st.items() if k in ("role", "colour", "src")}
            strokes.append(dict(own, kind="poly", pts=[list(to_box(u, v)) for u, v in stroke_points(st)]))
    areas = [[*to_box(u, v), c] for u, v, c in sh.get("areas", ())]
    return strokes, areas, box_pts(sh)


def frame_in_box(sh):
    """The frame's points in the shown box's u / v, or None without a fitted box."""
    to_uv = frame_to_uv(box_pts(sh)) if sh.get("fit") else None
    return [list(to_uv(*p)) for p in sh["pts"]] if to_uv else None


def frame_from_box(box, inside):
    """Frame for a changed shown box; inside: frame_in_box from before the change."""
    to_bp = frame_to_bp(box)
    return [list(to_bp(u, v)) for u, v in inside]


def can_fit_upright(sh):
    """True when Fit box to drawing applies: a drawn custom shape, not text (its letters follow the box) or Hz bass (its
    keys and length follow it), whose shown box is turned or skewed."""
    return (sh["kind"] == "custom" and bool(sh.get("strokes")) and not sh.get("text") and "picture" not in sh
            and not sh.get("hz") and not frame_upright(box_pts(sh)))


def fit_upright(sh):
    """Set sh["fit"] to a straight box round the drawing. False (nothing changed) with no drawing or a flat frame."""
    to_uv = frame_to_uv(sh["pts"])
    pts = [p for path in custom_strokes(sh) for p in path]
    if to_uv is None or not pts:
        return False
    b0, b1 = min(b for b, _ in pts), max(b for b, _ in pts)
    p0, p1 = min(p for _, p in pts), max(p for _, p in pts)
    if b1 - b0 < 1e-9:
        b0, b1 = b0 - 0.5, b1 + 0.5
    if p1 - p0 < 1e-9:
        p0, p1 = p0 - 0.5, p1 + 0.5
    sh["fit"] = [list(to_uv(b, p)) for b, p in ((b0, p0), (b1, p0), (b0, p1))]
    return True


def outline_notes(sh, ppq, only=None, paths=None):
    """(start, end, pitch) notes along a custom shape's strokes (only: these stroke numbers; paths: custom_strokes(sh),
    if known). Fill lines make none."""
    paths = custom_strokes(sh) if paths is None else paths
    if only is None and sh.get("text"):
        got = textfast.outline(paths, ppq)  # text: all letters at once, same notes
        if got is not None:
            return got
    ks = range(len(paths)) if only is None else only
    if not sh.get("text"):
        ks = [k for k in ks if role_of(sh["strokes"][k]) != "cut"]
        wide = [k for k in ks if (sh["strokes"][k].get("thick") or 0) > THICK_MIN]
        if wide:  # strokes with a Thickness become bands (pen.py); the rest as lines
            ks = [k for k in ks if k not in wide]
            got = [paths_outline(join_paths([paths[k] for k in ks]), ppq)] if ks else []
            bands = []
            for k in wide:
                st, a = sh["strokes"][k], np.asarray(paths[k], float).reshape(-1, 2)
                bands.append(band_of(a * [ppq, 1], st, bp_k(sh["pts"], pen_k(st)), ppq, pen_k(st)))
            got.append(joined_rows(np.concatenate(bands)))  # bands overlapping on a key = one note, as pen.shape_band
            # joins them
            return keep_longest(np.concatenate(got))
    return paths_outline(join_paths([paths[k] for k in ks]), ppq)


def paths_outline(paths, ppq):
    """(start, end, pitch) notes along these paths, like lines."""
    got = _outline_compiled(paths, ppq)
    if got is not None:
        return keep_longest(got)
    raw = []
    for path in paths:
        closed = path_closed(path)
        path = dedupe(path)
        if len(path) < 2:
            t = math.floor(path[0, 0] * ppq + 0.5)
            raw.append(np.array([[t, t + 1, pitch_of(path[0, 1])]], np.int64))
            continue
        if closed:
            path = loop_from_left(path if (path[-1] == path[0]).all() else np.vstack([path, path[:1]]))
        else:
            if path[-1, 0] < path[0, 0]:
                path = path[::-1]
            path = stretch_ends(path)
        raw.append(line_notes(path * [ppq, 1]))
    return keep_longest(np.concatenate(raw) if raw else np.zeros((0, 3), np.int64))


def _outline_compiled(paths, ppq):
    """paths_outline's notes before keep_longest, from the compiled loop (outline.rs), or None for the NumPy way (its
    twin: the same notes in the same order)."""
    from files.speed import loops
    fast = loops()
    if not paths or getattr(fast, "outline_notes", None) is None:
        return None
    sizes = [len(p) for p in paths]
    try:
        pts = np.array(list(itertools.chain.from_iterable(paths)), float)
    except (TypeError, ValueError):
        return None
    if pts.shape != (sum(sizes), 2):
        return None
    offs = np.zeros(len(sizes) + 1, np.int64)
    np.cumsum(sizes, out=offs[1:])
    return fast.outline_notes(pts, offs, np.array([path_closed(p) for p in paths], bool), ppq)


def poly_edges(polys, loops=False):
    """Edges of the closed polygons as arrays (xa, ya, xb, yb), level edges dropped. loops: adds each edge's polygon
    number as a 5th array."""
    parts = [np.asarray(poly, float).reshape(-1, 2) for poly in polys]
    ids = [i for i, p in enumerate(parts) if len(p) > 1]
    parts = [parts[i] for i in ids]
    if not parts:
        return (np.zeros(0),) * 4 + ((np.zeros(0, np.int64),) if loops else ())
    a, b = np.concatenate([p[:-1] for p in parts]), np.concatenate([p[1:] for p in parts])
    keep = a[:, 1] != b[:, 1]
    out = tuple(np.ascontiguousarray(v[keep]) for v in (a[:, 0], a[:, 1], b[:, 0], b[:, 1]))
    if loops:
        lp = np.repeat(np.arange(len(parts), dtype=np.int64), [len(p) - 1 for p in parts])
        out += (np.ascontiguousarray(lp[keep]),)
    return out


def row_gaps(ya, yb, lo, hi):
    """Row lo..hi cut at every level an edge starts or ends at, so each gap is a straight piece -> (e, gap, y0, y1,
    mid): each edge with each gap it runs through, the gap's levels and middle. No middle-point test: near-equal levels
    lost edges."""
    ys = np.concatenate([ya, yb])
    levels = np.unique(np.concatenate([[lo, hi], ys[(ys > lo) & (ys < hi)]]))
    first = np.searchsorted(levels, np.maximum(np.minimum(ya, yb), lo))
    n = np.searchsorted(levels, np.minimum(np.maximum(ya, yb), hi)) - first
    e = np.repeat(np.arange(len(ya)), n)
    gap = np.repeat(first, n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    y0, y1 = levels[gap], levels[gap + 1]
    return e, gap, y0, y1, (y0 + y1) / 2


def row_spans(polys, q, edges=None):
    """Time ranges (beats) where the closed polygons' inside (even-odd) touches pitch row q. edges: poly_edges(polys),
    if already made."""
    lo, hi = q - 0.5, q + 0.5
    xa, ya, xb, yb = poly_edges(polys) if edges is None else edges
    here = np.flatnonzero((np.minimum(ya, yb) < hi) & (np.maximum(ya, yb) > lo))
    if not len(here):
        return []
    xa, ya, xb, yb = xa[here], ya[here], xb[here], yb[here]
    e, gap, y0, y1, mid = row_gaps(ya, yb, lo, hi)
    xa, ya, xb, yb = xa[e], ya[e], xb[e], yb[e]

    def x_at(y):
        return xa + (xb - xa) * (y - ya) / (yb - ya)

    order = np.lexsort((x_at(mid), gap))  # each gap left to right; ties keep the edges' order
    gap = gap[order]
    left, right = np.minimum(x_at(y0), x_at(y1))[order], np.maximum(x_at(y0), x_at(y1))[order]
    new = np.ones(len(gap), bool)
    new[1:] = gap[1:] != gap[:-1]
    at = np.arange(len(gap))
    rank = at - np.maximum.accumulate(np.where(new, at, 0))
    pair = np.flatnonzero((rank % 2 == 0) & np.append(~new[1:], False))  # pairs 1st with 2nd, 3rd with 4th, ...
    return merge_spans(left[pair], right[pair + 1])


def row_spans_all(polys, q0, q1):
    """{q: row_spans(polys, q)} for rows q0..q1 at once; rows with no span are left out."""
    xa, ya, xb, yb = poly_edges(polys)
    if q1 < q0 or not len(xa):
        return {}
    got = rows_gaps(xa, ya, xb, yb, q0, q1)
    if got is None:
        return {}
    e, gap, y0, y1, mid, lv_row = got
    xa, ya, xb, yb = xa[e], ya[e], xb[e], yb[e]

    def x_at(y):
        return xa + (xb - xa) * (y - ya) / (yb - ya)

    order = np.lexsort((x_at(mid), gap))  # each gap left to right; ties keep the edges' order
    gap = gap[order]
    left, right = np.minimum(x_at(y0), x_at(y1))[order], np.maximum(x_at(y0), x_at(y1))[order]
    new = np.ones(len(gap), bool)
    new[1:] = gap[1:] != gap[:-1]
    at = np.arange(len(gap))
    rank = at - np.maximum.accumulate(np.where(new, at, 0))
    pair = np.flatnonzero((rank % 2 == 0) & np.append(~new[1:], False))  # pairs 1st with 2nd, 3rd with 4th, ...
    a, b, q = left[pair], right[pair + 1], lv_row[gap[pair]]
    o = np.argsort(q, kind="stable")
    a, b, q = a[o], b[o], q[o]
    cut = np.flatnonzero(np.r_[True, q[1:] != q[:-1], True])
    out = {}
    for i, j in zip(cut[:-1].tolist(), cut[1:].tolist()):
        out[int(q[i])] = [[float(a[i]), float(b[i])]] if j - i == 1 else merge_spans(a[i:j], b[i:j])
    return out


def rows_spans(edges, q0, q1, ppq, wind=False):
    """[(pitch, start tick, end tick)] of rows q0..q1, in ticks like find_spans. wind: nonzero winding instead of
    even-odd. edges: poly_edges(polys, loops=True) (without the 5th array: same notes, slower)."""
    xa, ya, xb, yb = edges[:4]
    none = []
    if q1 < q0 or not len(xa):
        return none
    c = np.ascontiguousarray
    lp = c(edges[4], np.int64) if len(edges) > 4 else np.zeros(len(xa), np.int64)
    fast = compiled("rows_fill")
    if fast is not None:  # compiled loop: same result
        q, s, t = fast.rows_fill(c(xa, float), c(ya, float), c(xb, float), c(yb, float), lp, int(q0), int(q1),
                                 int(ppq), bool(wind))
        return list(zip(q.tolist(), s.tolist(), t.tolist()))
    got = _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, True)
    if isinstance(got, np.ndarray):  # rows whose crossings don't add up: redo them unsplit
        got = _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, True, got)
    if got is None or isinstance(got, np.ndarray):
        got = _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, False)
    return got


SLICES_MOST = 2_000_000  # NumPy edge x level entries per part (a memory cap); more = worked out in parts
# (_rows_spans_parts).


class _ManyGaps(Exception):
    """rows_gaps with more entries than asked: worked out in parts of gaps."""

    def __init__(self, e, first, n, levels, lv_row, cut=None):
        super().__init__()
        self.e, self.first, self.n, self.levels, self.lv_row, self.cut = e, first, n, levels, lv_row, cut


def _gap_entries(e, first, n, gaps):
    """Each entry's edge with each of its gaps -> (e, gap). gaps: None = all, or (g0, g1) = gaps g0..g1 - 1 only."""
    if gaps is not None:
        f = np.maximum(first, gaps[0])
        n = np.maximum(np.minimum(first + n, gaps[1]) - f, 0)
        first = f
    e = np.repeat(e, n)
    return e, np.repeat(first, n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)


def _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, split, whole=None):
    """rows_spans' NumPy way. split: rows with ROWS_SPLIT_FROM edges or more are cut at their groups' corners. -> spans;
    or the split rows that don't add up (redo as whole); None (unsplit ones don't: split off)."""
    none = []
    try:
        got = rows_gaps(xa, ya, xb, yb, q0, q1, split=split, loops=lp, whole=whole, crossings=True,
                        most=SLICES_MOST)
    except _ManyGaps as many:
        return _rows_spans_parts(many, xa, ya, xb, yb, lp, q0, q1, ppq, wind, split, whole)
    if got is None:
        return none
    pairs = _gap_pairs(xa, ya, xb, yb, got, wind)
    if pairs is None or pairs is True or isinstance(pairs, np.ndarray):
        return none if pairs is True else pairs
    el, er, gs, ge = _joined_runs(*pairs, pairs[2])
    gap, y0, y1 = got[1], got[2], got[3]
    bottom, top = np.empty(int(gap.max()) + 1), np.empty(int(gap.max()) + 1)  # each gap's bottom and top
    bottom[gap], top[gap] = y0, y1
    return _runs_spans(xa, ya, xb, yb, el, er, gs, ge, bottom[gs], top[ge], got[5], q0, q1, ppq)


def _rows_spans_parts(many, xa, ya, xb, yb, lp, q0, q1, ppq, wind, split, whole):
    """_rows_spans in parts of gaps of about SLICES_MOST entries each (never every edge at every level at once); the
    runs are joined across parts."""
    none = []
    nlev = len(many.levels)
    per = np.zeros(nlev + 1, np.int64)
    np.add.at(per, many.first, 1)
    np.add.at(per, many.first + many.n, -1)
    per = np.cumsum(per)[:nlev]
    decided = None
    if wind:  # _gap_pairs' fallback, decided for all gaps: a count not ending at 0 = even-odd
        d = np.zeros(nlev + 1, np.int64)
        s = np.sign(yb - ya)[many.e].astype(np.int64)
        np.add.at(d, many.first, s)
        np.add.at(d, many.first + many.n, -s)
        decided = not np.cumsum(d)[:nlev].any()
    cum = np.cumsum(per)
    cuts = np.unique(np.r_[0, np.searchsorted(cum, np.arange(1, int(cum[-1]) // SLICES_MOST + 1) * SLICES_MOST,
                                              side="right"), nlev])
    runs, odd = [], []
    for g0, g1 in zip(cuts[:-1].tolist(), cuts[1:].tolist()):
        got = rows_gaps(xa, ya, xb, yb, q0, q1, split=split, loops=lp, whole=whole, crossings=True, gaps=(g0, g1))
        if got is None:
            continue
        pairs = _gap_pairs(xa, ya, xb, yb, got, wind, decided)
        if pairs is None:
            return None
        if isinstance(pairs, np.ndarray):
            odd.append(pairs)
        elif pairs is not True and not odd:
            runs.append(_joined_runs(*pairs, pairs[2]))
    if odd:
        return np.unique(np.concatenate(odd))
    if not runs:
        return none
    el, er, gs, ge = _joined_runs(*(np.concatenate([r[i] for r in runs]) for i in range(4)))
    lv = many.levels
    return _runs_spans(xa, ya, xb, yb, el, er, gs, ge, lv[gs], lv[ge + 1], many.lv_row, q0, q1, ppq)


def _joined_runs(el, er, gs, ge):
    """Runs (left edge, right edge, first gap, last gap) -> joined when the next gap continues the same two edges."""
    o = np.lexsort((gs, er, el))
    el, er, gs, ge = el[o], er[o], gs[o], ge[o]
    start = np.ones(len(gs), bool)
    start[1:] = (el[1:] != el[:-1]) | (er[1:] != er[:-1]) | (gs[1:] != ge[:-1] + 1)
    s = np.flatnonzero(start)
    t = np.r_[s[1:], len(gs)] - 1
    return el[s], er[s], gs[s], ge[t]


def _runs_spans(xa, ya, xb, yb, el, er, gs, ge, ys, ye, lv_row, q0, q1, ppq):
    """Pieces of the runs between edges el and er (heights ys to ye) -> rows_merged."""

    def x_of(k, y):
        return xa[k] + (xb[k] - xa[k]) * (y - ya[k]) / (yb[k] - ya[k])
    l0, l1, r0, r1 = x_of(el, ys), x_of(el, ye), x_of(er, ys), x_of(er, ye)
    # two lines on top of each other: nothing between them, dropped
    keep = (np.abs(r0 - l0) > TWIN) | (np.abs(r1 - l1) > TWIN)
    a, b = np.minimum(l0, l1)[keep], np.maximum(r0, r1)[keep]
    return rows_merged(a, b, lv_row[gs][keep], q0, q1, ppq)


def _gap_pairs(xa, ya, xb, yb, got, wind, decided=None):
    """rows_gaps items -> filled (left, right, gap) pairs, True = none, or _split_same's answer. decided = caller's pick
    for nonzero."""
    e, gap, y0, y1, mid, lv_row = got[:6]
    cut_gap = got[6] if len(got) > 6 else None  # gaps lying in a split row
    exa, eya, exb, eyb = xa[e], ya[e], xb[e], yb[e]
    xa, ya, xb, yb = exa, eya, exb, eyb

    def x_at(y):
        return xa + (xb - xa) * (y - ya) / (yb - ya)

    order = np.lexsort((x_at(mid), gap))
    gap = gap[order]
    new = np.ones(len(gap), bool)
    new[1:] = gap[1:] != gap[:-1]
    at = np.arange(len(gap))
    first_at = np.maximum.accumulate(np.where(new, at, 0))
    if cut_gap is not None:
        st = _split_same(gap, new, eya[order], eyb[order], cut_gap, lv_row, wind)
        if st is not True:
            return st
    if wind:  # crossings in (count leaves 0) and out (back at 0)
        d = np.sign(yb - ya)[order].astype(np.int64)
        run = np.cumsum(d)
        run -= (run - d)[first_at]
        was = run - d
        ins, outs = np.flatnonzero((was == 0) & (run != 0)), np.flatnonzero((was != 0) & (run == 0))
        # nonzero when in and out balance (closed loops), else even-odd
        wind = len(ins) == len(outs) if decided is None else decided
        if wind:
            if not len(ins):
                return True
            lft, rgt = ins, outs
    if not wind:
        rank = at - first_at
        lft = np.flatnonzero((rank % 2 == 0) & np.append(~new[1:], False))
        if not len(lft):
            return True
        rgt = lft + 1
    # one piece per edge pair; slices with the same two edges join into one
    eo = e[order]
    return eo[lft], eo[rgt], gap[lft]


ROWS_SPLIT_FROM = 64  # rows with this many edges or more are split into side-by-side groups (as in fastloops)


def _split_same(gap, new, ya, yb, cut_gap, gap_row, wind):
    """Each gap's crossings add up to outside -> True; else the split rows that don't (keys), or None if an unsplit row
    doesn't."""
    starts = np.flatnonzero(new)
    g = gap[starts]
    if wind:
        odd = np.add.reduceat(np.where(yb > ya, 1, -1), starts) != 0
    else:
        odd = (np.diff(np.r_[starts, len(gap)]) % 2 == 1) & cut_gap[g]
    if not odd.any():
        return True
    if (odd & ~cut_gap[g]).any():
        return None
    return np.unique(gap_row[g[odd]])


def _row_groups(xa, ya, xb, yb, e, row, lp, whole=None):
    """(edge, row) entries -> their group in the row, and which rows were split. A polygon's edges stay together;
    polygons whose x room touches chain."""
    grp = np.zeros(len(e), np.int64)
    starts = np.flatnonzero(np.r_[True, row[1:] != row[:-1]])
    ends = np.r_[starts[1:], len(row)]
    split = np.zeros(len(e), bool)
    for s, t in zip(starts, ends):
        if t - s < ROWS_SPLIT_FROM or whole is not None and row[s] in whole:
            continue
        k = e[s:t]
        lo, hi = row[s] - 0.5, row[s] + 0.5
        a_, b_ = xa[k], xb[k]
        y0 = np.maximum(np.minimum(ya[k], yb[k]), lo)
        y1 = np.minimum(np.maximum(ya[k], yb[k]), hi)
        u0 = a_ + (b_ - a_) * (y0 - ya[k]) / (yb[k] - ya[k])
        u1 = a_ + (b_ - a_) * (y1 - ya[k]) / (yb[k] - ya[k])
        rlo, rhi = np.minimum(u0, u1), np.maximum(u0, u1)
        rlo = rlo - 1e-9 * np.maximum(1.0, np.abs(rlo))
        rhi = rhi + 1e-9 * np.maximum(1.0, np.abs(rhi))
        if not (np.isfinite(rlo).all() and np.isfinite(rhi).all()):
            continue
        ids, inv = np.unique(lp[k], return_inverse=True)
        llo, lhi = np.full(len(ids), np.inf), np.full(len(ids), -np.inf)
        np.minimum.at(llo, inv, rlo)
        np.maximum.at(lhi, inv, rhi)
        o = np.argsort(llo, kind="stable")
        reach = np.r_[-np.inf, np.maximum.accumulate(lhi[o])[:-1]]
        start = (llo[o] > reach) & (reach > -np.inf)
        if not start.any():
            continue
        g = np.empty(len(ids), np.int64)
        g[o] = np.cumsum(start)
        grp[s:t] = g[inv]
        split[s:t] = True
    return grp, split


def rows_gaps(xa, ya, xb, yb, q0, q1, split=False, loops=None, whole=None, crossings=False, most=None, gaps=None):
    """Rows q0..q1 -> (e, gap, y0, y1, mid, lv_row), None if no edge reaches. split: big rows as side-by-side groups
    (7th item: split flags). loops: polygons whole. crossings: levels at edge crossings. most: entry cap (_ManyGaps).
    gaps: only these."""
    mn, mx = np.minimum(ya, yb), np.maximum(ya, yb)

    def first_row(v, below):  # first row whose top is above v / last row whose bottom is below v
        q = np.floor(v + 0.5)
        if below:
            q = np.where(v < q - 0.5, q - 1, q)
            return np.where(v < q + 0.5, q, q + 1)
        q = np.where(v > q + 0.5, q + 1, q)
        return np.where(v > q - 0.5, q, q - 1)
    r0 = np.maximum(first_row(mn, True), q0).astype(np.int64)
    r1 = np.minimum(first_row(mx, False), q1).astype(np.int64)
    n = np.maximum(r1 - r0 + 1, 0)
    if not n.sum():
        return None
    e = np.repeat(np.arange(len(xa)), n)
    row = np.repeat(r0, n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    order = np.lexsort((e, row))
    e, row = e[order], row[order]
    if split:
        grp, cut = _row_groups(xa, ya, xb, yb, e, row, loops, whole)
        if cut.any():
            return _slot_gaps(xa, ya, xb, yb, e, row, grp, cut, mn, mx, most, gaps)
    # a row's levels: its bottom and top, and corners strictly inside
    rows = np.arange(q0, q1 + 1)
    ys = np.concatenate([ya, yb])
    vq = np.floor(ys + 0.5)
    lv_row, lv_val = [rows, rows], [rows - 0.5, rows + 0.5]
    for d in (-1, 0, 1):
        q = vq + d
        on = (ys > q - 0.5) & (ys < q + 0.5) & (q >= q0) & (q <= q1)
        lv_row.append(q[on].astype(np.int64))
        lv_val.append(ys[on])
    if crossings:
        ck, cy = _cross_levels(xa, ya, xb, yb, e, row, row)
        lv_row.append(ck)
        lv_val.append(cy)
    lv_row, lv_val = np.concatenate(lv_row), np.concatenate(lv_val)
    order = np.lexsort((lv_val, lv_row))
    lv_row, lv_val = lv_row[order], lv_val[order]
    keep = np.ones(len(lv_row), bool)
    keep[1:] = (lv_row[1:] != lv_row[:-1]) | (lv_val[1:] != lv_val[:-1])
    lv_row, levels = lv_row[keep], lv_val[keep]
    off = np.searchsorted(lv_row, rows)

    lo, hi = row - 0.5, row + 0.5

    def below(v):  # how many of its row's levels lie under v
        k = len(levels)
        allrow = np.concatenate([lv_row, row])
        allval = np.concatenate([levels, v])
        is_level = np.concatenate([np.ones(k, np.int64), np.zeros(len(v), np.int64)])
        o = np.lexsort((is_level, allval, allrow))  # queries sort before equal levels
        before = np.cumsum(is_level[o]) - is_level[o]
        got = np.empty(len(v), np.int64)
        q = o >= k
        got[o[q] - k] = before[q]
        return got - off[row - q0]
    first = below(np.maximum(mn[e], lo))
    n = below(np.minimum(mx[e], hi)) - first
    first += off[row - q0]
    if most is not None and int(n.sum()) > most:
        raise _ManyGaps(e, first, n, levels, lv_row)
    e, gap = _gap_entries(e, first, n, gaps)
    if not len(gap):
        return None
    y0, y1 = levels[gap], levels[gap + 1]
    return e, gap, y0, y1, (y0 + y1) / 2, lv_row


def _edge_xs(xa, ya, xb, yb, k, y):
    """x of edges k at heights y, exact at their ends"""
    with np.errstate(invalid="ignore", divide="ignore"):
        x = xa[k] + (xb[k] - xa[k]) * (y - ya[k]) / (yb[k] - ya[k])
    return np.where(y == ya[k], xa[k], np.where(y == yb[k], xb[k], x))


def _cross_levels(xa, ya, xb, yb, e, key, row):
    """Entries grouped by key -> (key, height) of each crossing of two edges inside their common part of the row; only
    pairs with touching x rooms."""
    none = np.zeros(0, np.int64), np.zeros(0)
    if len(e) < 2:
        return none
    lo, hi = row - 0.5, row + 0.5
    ea, eb, xa_, xb_ = ya[e], yb[e], xa[e], xb[e]
    with np.errstate(invalid="ignore", divide="ignore"):  # the edge's x span inside the row
        y0 = np.maximum(np.minimum(ea, eb), lo)
        y1 = np.minimum(np.maximum(ea, eb), hi)
        u0 = xa_ + (xb_ - xa_) * (y0 - ea) / (eb - ea)
        u1 = xa_ + (xb_ - xa_) * (y1 - ea) / (eb - ea)
    flat = ea == eb
    rlo = np.where(flat, np.minimum(xa_, xb_), np.minimum(u0, u1))
    rhi = np.where(flat, np.maximum(xa_, xb_), np.maximum(u0, u1))
    rlo = rlo - 1e-9 * np.maximum(1.0, np.abs(rlo))
    rhi = rhi + 1e-9 * np.maximum(1.0, np.abs(rhi))
    o = np.lexsort((rlo, key))
    n = len(o)
    ks, ls, hs = key[o], rlo[o], rhi[o]
    # partners per entry: rooms starting at or before its room's end (touching rooms count).
    allk, allv = np.concatenate([ks, ks]), np.concatenate([ls, hs])
    isq = np.r_[np.zeros(n, np.int64), np.ones(n, np.int64)]
    oo = np.lexsort((isq, allv, allk))
    data = 1 - isq[oo]
    before = np.cumsum(data) - data
    upto = np.empty(n, np.int64)
    q = oo >= n
    upto[oo[q] - n] = before[q]
    c = np.maximum(upto - np.arange(n) - 1, 0)
    if not c.sum():
        return none
    i = np.repeat(np.arange(n), c)
    t = i + 1 + np.arange(int(c.sum())) - np.repeat(np.cumsum(c) - c, c)
    f, g = e[o][i], e[o][t]
    lo_, hi_ = lo[o][i], hi[o][i]
    a = np.maximum(np.maximum(np.minimum(ya[f], yb[f]), np.minimum(ya[g], yb[g])), lo_)
    b = np.minimum(np.minimum(np.maximum(ya[f], yb[f]), np.maximum(ya[g], yb[g])), hi_)
    ok = a < b
    f, g, a, b, kk = f[ok], g[ok], a[ok], b[ok], ks[i][ok]
    da = _edge_xs(xa, ya, xb, yb, f, a) - _edge_xs(xa, ya, xb, yb, g, a)
    db = _edge_xs(xa, ya, xb, yb, f, b) - _edge_xs(xa, ya, xb, yb, g, b)
    sw = ((da < 0) & (db > 0)) | ((da > 0) & (db < 0))
    with np.errstate(invalid="ignore", divide="ignore"):
        y = a + (b - a) * (da / (da - db))
    sw &= (y > a) & (y < b)
    return kk[sw], y[sw]


def _slot_gaps(xa, ya, xb, yb, e, row, grp, cut, mn, mx, most=None, gaps=None):
    """rows_gaps' end for split rows: one slot per (row, group), its own corners and crossings as levels -> rows_gaps'
    items + per level, whether its row was split."""
    o = np.lexsort((e, grp, row))
    e, row, grp, cut = e[o], row[o], grp[o], cut[o]
    new = np.r_[True, (row[1:] != row[:-1]) | (grp[1:] != grp[:-1])]
    slot = np.cumsum(new) - 1
    ns = int(slot[-1]) + 1
    slot_row, slot_cut = row[new], cut[new]
    lo, hi = row - 0.5, row + 0.5
    ea, eb = ya[e], yb[e]
    ca, cb = (ea > lo) & (ea < hi), (eb > lo) & (eb < hi)
    every = np.arange(ns)
    ck, cy = _cross_levels(xa, ya, xb, yb, e, slot, row)
    lv_key = np.concatenate([every, every, slot[ca], slot[cb], ck])
    lv_val = np.concatenate([slot_row - 0.5, slot_row + 0.5, ea[ca], eb[cb], cy])
    order = np.lexsort((lv_val, lv_key))
    lv_key, lv_val = lv_key[order], lv_val[order]
    keep = np.ones(len(lv_key), bool)
    keep[1:] = (lv_key[1:] != lv_key[:-1]) | (lv_val[1:] != lv_val[:-1])
    lv_key, levels = lv_key[keep], lv_val[keep]
    off = np.searchsorted(lv_key, every)

    def below(v):
        k = len(levels)
        allkey = np.concatenate([lv_key, slot])
        allval = np.concatenate([levels, v])
        is_level = np.concatenate([np.ones(k, np.int64), np.zeros(len(v), np.int64)])
        o = np.lexsort((is_level, allval, allkey))
        before = np.cumsum(is_level[o]) - is_level[o]
        got = np.empty(len(v), np.int64)
        q = o >= k
        got[o[q] - k] = before[q]
        return got - off[slot]
    first = below(np.maximum(mn[e], lo))
    n = below(np.minimum(mx[e], hi)) - first
    first += off[slot]
    if most is not None and int(n.sum()) > most:
        raise _ManyGaps(e, first, n, levels, slot_row[lv_key], slot_cut[lv_key])
    e, gap = _gap_entries(e, first, n, gaps)
    if not len(gap):
        return None
    y0, y1 = levels[gap], levels[gap + 1]
    return e, gap, y0, y1, (y0 + y1) / 2, slot_row[lv_key], slot_cut[lv_key]


def rows_merged(a, b, q, q0, q1, ppq):
    """Beat stretches a..b on rows q -> [(pitch, start tick, end tick)], merged per row and rounded to ticks."""
    if not len(a):
        return []
    # merged per row: ends compared as ranks, so a row's ends never reach the next row
    order = np.lexsort((b, a, q))
    a, b, q = a[order], b[order], q[order]
    _, rk = np.unique(np.concatenate([a, b]), return_inverse=True)
    m = len(rk) + 1
    ka, kb = (q - q0) * m + rk[:len(a)], (q - q0) * m + rk[len(a):]
    new = np.ones(len(a), bool)
    new[1:] = (q[1:] != q[:-1]) | (ka[1:] > np.maximum.accumulate(kb)[:-1])
    at = np.flatnonzero(new)
    q, s, t = q[at], np.floor(a[at] * ppq + 0.5), np.floor(np.maximum.reduceat(b, at) * ppq + 0.5)
    # zero-length pieces kept only in rows with nothing longer
    some = np.zeros(q1 - q0 + 1, bool)
    some[q[t > s] - q0] = True
    keep = (t > s) | ~some[q - q0]
    s, t = s[keep].astype(np.int64), t[keep].astype(np.int64)
    return list(zip(q[keep].tolist(), s.tolist(), np.maximum(t, s + 1).tolist()))


TWIN = 1e-9  # beats: lines this close are the same line


def twin_pieces(x0, x1, pi):
    """Pieces pi (crossing pi to pi + 1) whose two lines lie on each other -> True: nothing to fill (user 2026-11-28).
    x0 / x1: each crossing line's x at the slice's bottom / top"""
    return (np.abs(x0[pi + 1] - x0[pi]) <= TWIN) & (np.abs(x1[pi + 1] - x1[pi]) <= TWIN)


def walled_rows(edges, q0, q1, ppq, test):
    """Walled rows q0..q1 -> [(pitch, start, end)]; test is asked once for all pieces' middles."""
    xa, ya, xb, yb = edges[:4]
    if q1 < q0 or not len(xa):
        return []
    got = rows_gaps(xa, ya, xb, yb, q0, q1)
    if got is None:
        return []
    e, gap, y0, y1, mid, lv_row = got
    xa, ya, xb, yb = xa[e], ya[e], xb[e], yb[e]

    def x_at(y):
        return xa + (xb - xa) * (y - ya) / (yb - ya)

    xm = x_at(mid)
    order = np.lexsort((xm, gap))
    gap, xm = gap[order], xm[order]
    x0, x1 = x_at(y0)[order], x_at(y1)[order]
    xl, xr = np.minimum(x0, x1), np.maximum(x0, x1)
    start = np.ones(len(gap), bool)
    start[1:] = gap[1:] != gap[:-1]
    pi = np.flatnonzero(~np.append(start[1:], True))  # piece index: crossing i to i + 1 in one slice
    if not len(pi):
        return []
    y = y0 + (y1 - y0) * 0.5  # each piece's middle height (where test is asked)
    xy = x_at(y)[order]
    filled = np.asarray(test(xy[pi] + (xy[pi + 1] - xy[pi]) * 0.5, y[order][pi]), bool).reshape(-1)
    filled &= ~twin_pieces(x0, x1, pi)
    joined = np.zeros(len(pi), bool)
    joined[1:] = pi[1:] == pi[:-1] + 1  # the previous piece is in the same slice
    left_full = np.zeros(len(pi), bool)
    left_full[1:] = joined[1:] & filled[:-1]
    right_full = np.zeros(len(pi), bool)
    right_full[:-1] = joined[1:] & filled[1:]
    left = np.where(left_full, xm[pi], xl[pi])
    right = np.where(right_full, xm[pi + 1], xr[pi + 1])
    return rows_merged(left[filled], right[filled], lv_row[gap[pi]][filled], q0, q1, ppq)


def merge_spans(a, b):
    """Ranges a[i]..b[i] -> [[start, end]] sorted, touching or overlapping ones merged."""
    if not len(a):
        return []
    order = np.lexsort((b, a))
    a, b = a[order], b[order]
    new = np.ones(len(a), bool)
    new[1:] = a[1:] > np.maximum.accumulate(b)[:-1]
    at = np.flatnonzero(new)
    return np.column_stack([a[at], np.maximum.reduceat(b, at)]).tolist()


def inside_spans(sh, ppq):
    """Shape -> [(pitch, start tick, end tick)] for each key's stretch inside it, remembered per shape and ppq."""
    from notes.engine import text_unanchored
    from notes.text import strokes_token
    token = strokes_token(sh["strokes"])  # a text's strokes as a fingerprint, not every point
    tx = sh.get("text")  # anchor left out: it never changes the notes
    key = (json.dumps([sh["strokes"] if token is None else "fp:" + str(token), sh["pts"],
                       text_unanchored(tx) if tx else tx]), bool(sh.get("union")), ppq)
    got = _spans.get(key)
    if got is None:
        if len(_spans) > 100:
            _spans.clear()
        got = _spans[key] = tuple(find_spans(sh, ppq))
    return got


def find_spans(sh, ppq):
    tx = sh.get("text")
    walled = fill_test(sh)
    polys = custom_strokes(sh) if tx else walls(sh) if walled else fill_plan(sh)["polys"]
    ps = [p for poly in polys for _, p in poly]
    if not ps:
        return []
    q0, q1 = max(0, pitch_of(min(ps))), min(top_key(), pitch_of(max(ps)))
    if walled:  # walled: each piece filled as the test says
        return walled_rows(poly_edges(polys), q0, q1, ppq, walled)
    if not tx:
        return rows_spans(poly_edges(polys, loops=True), q0, q1, ppq)
    out = []
    rows = None
    if tx:
        from notes import text as T
        if T.BATCH:  # all keys at once (textfast): same spans
            rows = textfast.threshold_rows(polys, q0, q1, tx["threshold"], T.SUB_ROWS)
    for q in range(q0, q1 + 1):
        row = [(math.floor(a * ppq + 0.5), math.floor(b * ppq + 0.5)) for a, b, *_ in (
            rows[q - q0] if rows is not None else
            threshold_spans(polys, q, tx["threshold"]))]
        # zero-length spans only in rows with nothing else (shared sides gave 1-tick columns)
        some = any(e > s for s, e in row)
        out += [(q, s, max(e, s + 1)) for s, e in row if e > s or not some]
    return out


def carried_fill(sh):
    """Shape -> (walls in u, v, (union, faces) or None) for frame_spans, or None if its box is flat. Not text."""
    walled = fill_test(sh)
    uv = [uv_points(sh["pts"], p) for p in (walls(sh) if walled else fill_plan(sh)["polys"])]
    fc = shape_faces(sh) if walled else None
    if any(p is None for p in uv) or walled and fc is None:
        return None
    return uv, (bool(sh.get("union")), fc) if walled else None


def frame_spans(carried, frame, ppq):
    """find_spans of a carried shape, its box moved to frame (moved, resized or turned)."""
    uv, walled = carried
    to_bp = frame_to_bp(frame)
    polys = [np.column_stack(to_bp(p[:, 0], p[:, 1])) for p in uv]
    edges = poly_edges(polys, loops=True)
    if not polys or not len(edges[0]):
        return []
    ys = np.concatenate([p[:, 1] for p in polys])
    q0, q1 = max(0, pitch_of(float(ys.min()))), min(top_key(), pitch_of(float(ys.max())))
    if not walled:
        return rows_spans(edges, q0, q1, ppq)
    union, fc = walled

    def test(x, y):  # fill_test's rule with the faces at hand
        x, y = np.asarray(x, float), np.asarray(y, float)
        if not x.size:
            return np.zeros(len(x), bool)
        at = uv_points(frame, np.column_stack([x.reshape(len(x), -1)[:, 0], y.reshape(len(y), -1)[:, 0]]))
        if at is None:
            return np.zeros(len(x), bool)
        d = fc.depth_at(at[:, 0], at[:, 1])
        return d >= 1 if union else d % 2 == 1
    return walled_rows(edges, q0, q1, ppq, test)


# areas coloured by hand (areas.py)

def has_areas(sh):
    """Fill / Spam with areas coloured by hand (sh["areas"]); Nested, Tiles and Ripples take precedence."""
    return (bool(sh.get("areas")) and sh.get("fill") in ("fill", "spam") and not sh.get("text") and "notes" not in sh
            and not has_nested(sh) and not has_tiles(sh) and not has_ripples(sh))


def even_kind(sh):
    """Drawn custom shape that could take Even steps with another Inside fill (not text, pasted notes, pictures, Hz
    bass); its tick shows greyed until then (user 2026-11-17)."""
    return (sh.get("kind", "custom") == "custom" and not sh.get("text") and "notes" not in sh
            and "picture" not in sh and not sh.get("hz"))


def even_can(sh):
    """Shape can use Even steps: even_kind, fill in SPAM_FILLS, no Tiles / Ripples."""
    return even_kind(sh) and sh.get("fill") in SPAM_FILLS and not sh.get("tiles") and not sh.get("ripples")


def even_on(sh):
    """True when Even steps are ticked and usable (kept but unused otherwise)."""
    return bool(sh.get("even")) and even_can(sh)


def has_nested(sh):
    """Fill / Spam cut into Nested steps (nested.py); not text, pasted notes or Hz bass."""
    return (bool(sh.get("nested")) and sh.get("fill") in ("fill", "spam") and not sh.get("text")
            and "notes" not in sh and not sh.get("hz"))


def has_tiles(sh):
    """Fill / Spam filled with a repeated shape (tiles.py); Nested wins if both are set."""
    return (bool(sh.get("tiles")) and sh.get("fill") in ("fill", "spam") and not sh.get("text")
            and "notes" not in sh and not sh.get("hz") and not sh.get("nested"))


def has_ripples(sh):
    """Fill / Spam filled with rings from the shapes inside (ripples.py); Nested / Tiles win if set too."""
    return (bool(sh.get("ripples")) and sh.get("fill") in ("fill", "spam") and not sh.get("text")
            and "notes" not in sh and not sh.get("hz") and not sh.get("nested") and not sh.get("tiles"))


def has_pattern(sh):
    """Nested, Tiles or Ripples fill: notes coloured like areas."""
    return has_nested(sh) or has_tiles(sh) or has_ripples(sh)


def coloured_spans(sh, ppq):
    """Shape -> (start, end, key, colour) for its coloured notes, or None."""
    if has_nested(sh):
        from notes.nested import nested_spans
        return nested_spans(sh, ppq)
    if has_tiles(sh):
        from notes.nested import centre_bp
        from notes.tiles import tiles_spans
        return tiles_spans(sh, ppq, centre_bp(sh, ppq))
    if has_ripples(sh):
        from notes.ripples import ripple_spans
        return ripple_spans(sh, ppq)
    return area_spans(sh, ppq) if has_areas(sh) else None


def uv_points(pts, path):
    """Points -> (u, v) in the box of pts (three corners), or None if the box is flat."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    det = ub * vp - up * vb
    if abs(det) < 1e-12:
        return None
    a = np.asarray(path, float).reshape(-1, 2)
    db, dp = a[:, 0] - b0, a[:, 1] - p0
    return np.column_stack([(db * vp - dp * vb) / det, (ub * dp - up * db) / det])


def shape_areas(sh):
    """Custom shape -> its AreaMap in its own box's u, v (None if flat)."""
    plan = fill_plan(sh)
    closers = [uv_points(sh["pts"], c) for c in plan["closers"]]
    if any(c is None for c in closers) or uv_points(sh["pts"], [[0, 0]]) is None:
        return None
    key = (json.dumps(sh["strokes"]), json.dumps([np.round(c, 6).tolist() for c in closers]))
    if key in area_maps:
        return area_maps[key]
    loops = [uv_points(sh["pts"], p) for p in plan["polys"] + plan["attached"]]
    cuts = [uv_points(sh["pts"], p) for p in area_cuts(sh)]
    return area_map(loops, cuts, key)


def walls(sh):
    """Lines walling areas in for Fill / Spam (beats / keys); fill lines not included."""
    plan = fill_plan(sh)
    return plan["polys"] + plan["attached"] + plan["flat"]


def shape_faces(sh):
    """faces.Faces of walls(sh) in the shape's box (u, v), or None if the box is flat."""
    key = (json.dumps(sh["strokes"]), json.dumps(sh["pts"]))
    got = _faces_of.get(key, _faces_of)  # read once: another thread may clear it; None is a stored value
    if got is not _faces_of:
        return got
    plan = fill_plan(sh)
    closers = [uv_points(sh["pts"], c) for c in plan["closers"]]
    if any(c is None for c in closers) or uv_points(sh["pts"], [[0, 0]]) is None:
        got = None
    else:
        got = faces([uv_points(sh["pts"], p) for p in walls(sh)])
    if len(_faces_of) > 300:
        _faces_of.clear()
    _faces_of[key] = got
    return got


def spot_colour(sh, u, v, sizes=False):
    """Colour per row of spots (u, v: (n, m) arrays): the colour most of each row is in; sizes: also that area's size.
    Uses the exact areas: map cells leave thin tips and pockets colourless (user)."""
    drawn = shape_areas({"strokes": sh["strokes"], "pts": DRAWN_FRAME})
    if drawn is None:
        got = np.full(u.shape, -1, np.int64)
        return (got[:, 0], np.ones(len(got))) if sizes else got[:, 0]
    lab = drawn.fine_at(u.ravel(), v.ravel())
    got = area_paint(sh, drawn)[lab].reshape(u.shape)
    out = row_most(got)
    if not sizes:
        return out
    return out, drawn.sizes()[row_most(lab.reshape(u.shape))]


def row_most(a):
    """Value most of each row of an (n, m) int array. Ties are worked out one row at a time."""
    a = np.asarray(a, np.int64).reshape(len(a), -1)
    if not a.size:
        return np.zeros(len(a), np.int64)
    out = a[:, 0].copy()
    mixed = np.flatnonzero((a != a[:, :1]).any(1))
    b = a[mixed]
    count = (b[:, :, None] == b[:, None, :]).sum(2)  # how many cells of its row equal each one
    top = count.max(1)
    out[mixed] = b[np.arange(len(b)), count.argmax(1)]
    tie = mixed[(count == top[:, None]).sum(1) != top]  # rows where more than one value has the top count
    for i in tie.tolist():
        row = a[i].tolist()
        out[i] = max(set(row), key=row.count)
    return out


def filled_uv(sh, u, v, fc=False):
    """Filled flags for spots (u, v arrays) in the shape's box. fc: shape_faces(sh), if already known."""
    fc = shape_faces(sh) if fc is False else fc
    if fc is None:
        return np.zeros(np.size(u), bool)
    d = fc.depth_at(u, v)
    return d >= 1 if sh.get("union") else d % 2 == 1


def plain_union(sh, plan):
    """True when union equals plain even-odd (no open lines, depth never above 1): the quick way."""
    if plan["attached"] or plan["flat"]:
        return False
    fc = shape_faces(sh)
    return fc is not None and fc.depth is not None and len(fc.depth) > 0 and int(fc.depth.max()) <= 1


def fill_test(sh):
    """test(x, y) for spots in beats / keys (each row's first decides), or None: plain even-odd. Union: every area
    closed in, overlaps and holes too (user); else areas an odd number of lines in (a line ending on lines keeps both
    sides, user)."""
    if sh.get("text"):
        return None
    plan = fill_plan(sh)
    if not (sh.get("union") or plan["attached"] or plan["flat"]):
        return None
    if sh.get("union") and plain_union(sh, plan):
        return None
    frame = sh["pts"]
    known = []  # shape_faces, looked up at the first question

    def test(x, y):
        x, y = np.asarray(x, float), np.asarray(y, float)
        if not x.size:
            return np.zeros(len(x), bool)
        uv = uv_points(frame, np.column_stack([x.reshape(len(x), -1)[:, 0], y.reshape(len(y), -1)[:, 0]]))
        if uv is None:
            return np.zeros(len(x), bool)
        if not known:
            known.append(shape_faces(sh))
        return filled_uv(sh, uv[:, 0], uv[:, 1], known[0])
    test.mode = "union" if sh.get("union") else "odd"  # shrink.field remembers results per mode
    return test


def as_normal(x, y):
    """Colour for row_pieces with nothing coloured: -1 (filled as normal) everywhere."""
    return np.full(len(x), -1, np.int64)


def carry_areas(old, new):
    """new["areas"] after lines moved: colours follow their areas (paired by most overlap). Unpaired colours keep their
    spot (back when areas part) and go first, so paired ones win a merged area. Returns the list."""
    areas = new.get("areas") or []
    a0, a1 = (shape_areas(old), shape_areas(new)) if areas else (None, None)
    if a0 is None or a1 is None:
        return areas

    def grid(m):  # middle of every fourth cell, in u, v
        ys, xs = np.mgrid[0:m.h:4, 0:m.w:4]
        return (np.column_stack([xs.ravel(), ys.ravel()]) + 0.5) / m.k + m.lo

    def moved(uv, src, dst):  # u, v in src's box -> in dst's box
        (b0, p0), (b1, p1), (b2, p2) = src
        u, v = uv[:, 0], uv[:, 1]
        return uv_points(dst, np.column_stack([b0 + u * (b1 - b0) + v * (b2 - b0), p0 + u * (p1 - p0) + v * (p2 - p0)]))

    g0, g1 = grid(a0), grid(a1)
    at1 = np.concatenate([moved(g0, old["pts"], new["pts"]), g1])  # the old grid moved into the new box, then the new
    # grid
    l0 = np.concatenate([a0.cell(*g0.T, off=a0.outside()), a0.cell(*moved(g1, new["pts"], old["pts"]).T,
                                                                   off=a0.outside())])
    l1 = a1.cell(*at1.T, off=a1.outside())
    ok = (l0 >= 0) & (l1 >= 0)
    l0, l1, at1 = l0[ok], l1[ok], at1[ok]
    n1 = a1.count
    both = np.bincount(l0 * n1 + l1, minlength=a0.count * n1)
    size1 = np.bincount(l1, minlength=n1)
    pairs = np.flatnonzero(both)
    i, j = pairs // n1, pairs % n1
    share = both[pairs] / size1[j]  # share of the new area that came from the old one
    match, taken = {}, set()
    for k in np.argsort(-share, kind="stable"):
        if i[k] not in match and j[k] not in taken:
            match[int(i[k])] = int(j[k])
            taken.add(int(j[k]))
    old_labs = a0.at(*np.asarray([a[:2] for a in old["areas"]], float).reshape(-1, 2).T)
    new_labs = a1.at(*np.asarray([a[:2] for a in areas], float).reshape(-1, 2).T)
    source = both.reshape(a0.count, n1).argmax(0)  # old area each new area mostly came from
    lost, out = [], []
    for a, lab0, lab1 in zip(areas, old_labs.tolist(), new_labs.tolist()):
        to = match.get(lab0) if lab0 >= 0 else None
        if to is None:
            lost.append(a)
        elif to == lab1 or lab1 >= 0 and lab1 not in taken and source[lab1] == lab0:  # or the area is a new piece of
        # its old one
            out.append(a)
        else:  # else move the spot into the area: the one nearest its middle
            pts = at1[l1 == to]
            mid = np.median(pts, axis=0)
            best = pts[np.argmin(np.hypot(*(pts - mid).T))]
            out.append([round(float(best[0]), 6), round(float(best[1]), 6), a[2]])
    return lost + out


def settled_areas(old, new):
    """new["areas"] after lines changed in one go: each colour goes to the new area most of its old one became; a colour
    with no such area is forgotten, not back on later lines there (user)."""
    areas = new.get("areas") or []
    a0, a1 = (shape_areas(old), shape_areas(new)) if areas else (None, None)
    if a0 is None or a1 is None:
        return areas
    ys, xs = np.mgrid[0:a1.h:2, 0:a1.w:2]  # every other cell's middle, in u, v
    pts = (np.column_stack([xs.ravel(), ys.ravel()]) + 0.5) / a1.k + a1.lo
    (b0, p0), (b1, p1), (b2, p2) = new["pts"]
    u, v = pts[:, 0], pts[:, 1]
    back = uv_points(old["pts"], np.column_stack([b0 + u * (b1 - b0) + v * (b2 - b0),
                                                  p0 + u * (p1 - p0) + v * (p2 - p0)]))
    l0, l1 = a0.cell(*back.T), a1.cell(u, v)
    ok = (l0 >= 0) & (l1 >= 0)
    l0, l1, pts = l0[ok], l1[ok], pts[ok]
    n1 = a1.count
    both = np.bincount(l0 * n1 + l1, minlength=a0.count * n1).reshape(a0.count, n1)
    labs = a0.at(*np.asarray([a[:2] for a in old["areas"]], float).reshape(-1, 2).T).tolist()
    best = {}  # new area -> (cells of its old area that went there, old index)
    for i, lab in enumerate(labs):
        if lab < 0:  # no cell under the spot: kept as is
            best[("as is", i)] = (0, i)
            continue
        if lab == a0.outside() or not both[lab].any():
            continue
        to = int(both[lab].argmax())
        if to != a1.outside() and (to not in best or both[lab, to] >= best[to][0]):
            best[to] = (int(both[lab, to]), i)
    out = []
    for to, (_, i) in sorted(best.items(), key=lambda t: t[1][1]):
        a = areas[i]
        if isinstance(to, tuple) or int(a1.at([a[0]], [a[1]])[0]) == to:
            out.append(a)
            continue
        here = pts[l1 == to]  # else move the spot into the area: the one nearest its middle
        mid = np.median(here, axis=0)
        spot = here[np.argmin(np.hypot(*(here - mid).T))]
        out.append([round(float(spot[0]), 6), round(float(spot[1]), 6), a[2]])
    return out


def split_areas(old, piece):
    """piece["areas"] for a piece cut off old: each area takes the colour of the old area most of it came from (user).
    Old area with more spots: the last in this piece's area, else the last one (the one that showed). Returns the areas
    list."""
    spots = old.get("areas") or []
    a0, a1 = (shape_areas(old), shape_areas(piece)) if spots else (None, None)
    if a0 is None or a1 is None:
        return []
    ys, xs = np.mgrid[0:a1.h:2, 0:a1.w:2]  # every other cell's middle, in u, v
    pts = (np.column_stack([xs.ravel(), ys.ravel()]) + 0.5) / a1.k + a1.lo
    l0, l1 = a0.cell(*pts.T), a1.cell(*pts.T)
    ok = (l0 >= 0) & (l0 != a0.outside()) & (l1 >= 0) & (l1 != a1.outside())
    l0, l1, pts = l0[ok], l1[ok], pts[ok]
    if not len(pts):
        return []
    n1 = a1.count
    both = np.bincount(l0 * n1 + l1, minlength=a0.count * n1).reshape(a0.count, n1)
    source = both.argmax(0)
    there = np.flatnonzero(both.sum(0))
    labs = a0.at(*np.asarray([a[:2] for a in spots], float).reshape(-1, 2).T).tolist()
    now = a1.at(*np.asarray([a[:2] for a in spots], float).reshape(-1, 2).T).tolist()
    out = []
    for j in there:
        mine = [i for i, lab in enumerate(labs) if lab >= 0 and lab == source[j]]
        if not mine:
            continue
        inside = [i for i in mine if now[i] == j]
        a = spots[(inside or mine)[-1]]
        if inside:
            out.append(list(a))
            continue
        here = pts[l1 == j]  # else move the spot into the area: the one nearest its middle
        mid = np.median(here, axis=0)
        spot = here[np.argmin(np.hypot(*(here - mid).T))]
        out.append([round(float(spot[0]), 6), round(float(spot[1]), 6), a[2]])
    return out


def carried_spots(strokes, idx, areas, frame):
    """Per area spot: True if strokes idx close its area tighter than the other strokes, so it goes along. frame: the
    strokes' box (pts)."""
    if len(idx) == len(strokes) or not areas:
        return [len(idx) == len(strokes)] * len(areas)
    u, v = [a[0] for a in areas], [a[1] for a in areas]

    def sizes(some):  # size (u x v) of each spot's area, with these strokes only; outside: inf
        amap = shape_areas({"strokes": some, "pts": frame}) if some else None
        if amap is None:
            return np.full(len(u), np.inf)
        labs = amap.at(u, v)
        cells = np.bincount(amap.labels[amap.labels >= 0].ravel(), minlength=amap.count + 1)
        size = cells[np.maximum(labs, 0)] / (amap.k[0] * amap.k[1])
        return np.where((labs < 0) | (labs == amap.outside()), np.inf, size)

    picked = set(idx)
    mine = sizes([st for i, st in enumerate(strokes) if i in picked])
    rest = sizes([st for i, st in enumerate(strokes) if i not in picked])
    return (np.isfinite(mine) & (mine < rest)).tolist()


def area_cuts(sh):
    """Lines that split areas without closing a loop (beats / keys): fill lines and too-flat outline lines (a side
    touching only partway is no wall, user)."""
    return role_paths(sh)["cut"] + fill_plan(sh)["flat"]


def area_spans(sh, ppq):
    """Ticks (start, end, key, colour) of every filled stretch of a has_areas shape; colour 0 = the shape's own."""
    key = ("areas", json.dumps([sh["strokes"], sh["pts"], sh["areas"]]), bool(sh.get("union")), ppq)
    got = _spans.get(key)
    if got is None:
        if len(_spans) > 100:
            _spans.clear()
        got = _spans[key] = find_area_spans(sh, ppq)
        got.flags.writeable = False
    return got


def spot_labels(areas, amap):
    """Each hand-coloured spot's area number twice: (by the map's cells, exact on the lines). They differ where lines
    are so close that the cells cut one area into scraps."""
    u, v = np.asarray([a[:2] for a in areas], float).reshape(-1, 2).T
    return amap.at(u, v).tolist(), amap.fine_at(u, v).tolist()


def area_paint(sh, amap):
    """Colour per area as given by hand (-1: as normal, 0: empty, k: colour k); the last one is for walls. The outside
    area never gets one."""
    paint = np.full(amap.count + 1, -1, np.int64)
    if not sh["areas"]:
        return paint
    out = amap.outside()
    cells, exact = spot_labels(sh["areas"], amap)
    for lab, a in zip(cells, sh["areas"]):
        if lab >= 0 and lab != out:
            paint[lab] = a[2]
    for lab, a in zip(exact, sh["areas"]):  # an area known by another scrap than its spot's: had no colour, no notes
        if lab >= 0 and lab != out and paint[lab] < 0:
            paint[lab] = a[2]
    return paint


def spot_paint(sh, u, v):
    """Colour given by hand at each spot (u, v arrays in the shape's box), as the drawer shows it (-1: as normal, 0:
    empty, k: colour k); every part keeps the colour clicked in the drawer (user)."""
    drawn = shape_areas({"strokes": sh["strokes"], "pts": DRAWN_FRAME})
    if drawn is None:
        return np.full(len(u), -1, np.int64)
    return area_paint(sh, drawn)[drawn.fine_at(u, v)]


def spot_state(sh, amap, u, v, exact=True):
    """Per spot: (filled, colour) as Fill / Spam make them; colour 0 = the shape's own. exact: faces.py's areas, else
    the map's cells."""
    lab = amap.fine_at(u, v) if exact else amap.at(u, v)
    paint = spot_paint(sh, u, v)
    filled = np.where(paint >= 0, paint > 0, np.append(areas_filled(sh, amap), False)[lab]) & (lab >= 0)
    return filled, np.where(filled & (paint > 0), paint, 0)


def areas_filled(sh, amap):
    """Which areas of amap Fill / Spam fill as normal (nothing coloured)."""
    return filled_spots(sh, amap.spots[:, 0], amap.spots[:, 1])


def filled_spots(sh, u, v):
    """Which spots (u, v arrays in the shape's box) are filled as normal."""
    if fill_test(sh):
        return filled_uv(sh, u, v)
    loops = [uv_points(sh["pts"], p) for p in fill_plan(sh)["polys"]]
    return inside_loops(u, v, loops)


def area_lines(sh):
    """Lines that cut areas, as (ax, ay, bx, by) in beats / keys."""
    return shrink_segments(fill_plan(sh)["polys"] + fill_plan(sh)["attached"] + area_cuts(sh))


def area_edges(sh, amap, borders_only=False):
    """Lines with a filled area on one side only (or two colours meeting), as (ax, ay, bx, by) in beats / keys.
    borders_only: only the lines between two colours."""
    seg = area_lines(sh)
    if not len(seg):
        return seg
    a, b = uv_points(sh["pts"], seg[:, :2]), uv_points(sh["pts"], seg[:, 2:])
    # cut long lines into pieces a few map cells long, since what's beside a line changes where others cross (user)
    cells = np.hypot(*((b - a) * amap.k).T)
    n = np.maximum(1, np.ceil(cells / 4).astype(np.int64))
    i = np.repeat(np.arange(len(seg)), n)
    t0 = (np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(n, n)
    t1 = t0 + 1 / np.repeat(n, n)
    seg = np.column_stack([seg[i, :2] + (seg[i, 2:] - seg[i, :2]) * t0[:, None],
                           seg[i, :2] + (seg[i, 2:] - seg[i, :2]) * t1[:, None]])
    a, b = a[i] + (b[i] - a[i]) * t0[:, None], a[i] + (b[i] - a[i]) * t1[:, None]
    d = (b - a) * amap.k  # in map cells
    ln = np.hypot(d[:, 0], d[:, 1])
    ok = ln > 1e-9
    n = np.column_stack([-d[:, 1], d[:, 0]]) / np.where(ok, ln, 1)[:, None] * 1.5 / amap.k
    mid = (a + b) / 2
    f1, c1 = spot_state(sh, amap, *(mid + n).T, exact=False)
    f2, c2 = spot_state(sh, amap, *(mid - n).T, exact=False)
    meet = f1 & f2 & (c1 != c2)
    differ = meet if borders_only else (f1 != f2) | (meet & bool(sh.get("borders")))
    keep = np.flatnonzero(ok & differ)
    if not len(keep):
        return seg[keep]
    # join kept pieces that follow each other on one line (fewer pieces: quicker)
    new = np.ones(len(keep), bool)
    new[1:] = (i[keep][1:] != i[keep][:-1]) | (keep[1:] != keep[:-1] + 1)
    first = keep[new]
    last = keep[np.append(np.flatnonzero(new)[1:] - 1, len(keep) - 1)]
    return np.column_stack([seg[first, :2], seg[last, 2:]])


def area_inner_lines(sh, ppq, g, keys):
    """Filled spans shrunk by g ticks, on SAMPLES lines per key: (heights, spans in beats per line)."""
    ys, on, edges, view = area_filled_lines(sh, tuple(keys))
    if edges is None:
        return ys, [[] for _ in ys]
    near = shrink_near(edges, ys, g / ppq, view)
    return ys, [shrink_merge(shrink_minus(spans, cut)) for spans, cut in zip(on, near)]


def area_filled_lines(sh, keys):
    """(heights, spans in beats per line, area_edges, view) for the keys; remembered, so each outline gate try reuses
    it."""
    key = ("filled", json.dumps([sh["strokes"], sh["pts"], sh["areas"]]), bool(sh.get("union")),
           bool(sh.get("borders")), keys, drawn_view(sh))
    got = _inner.get(key)
    if got is not None:
        return got
    ys = [(q - 0.5 + (j + 0.5) / SAMPLES) for q in keys for j in range(SAMPLES)]
    amap = shape_areas(sh)
    if amap is None:
        return ys, None, None, (0.0, 1.0)
    lines = area_lines(sh)
    ay, by = lines[:, 1], lines[:, 3]
    xs = []
    for y in ys:
        s = lines[(ay <= y) != (by <= y)]
        xs.append(np.sort(s[:, 0] + (s[:, 2] - s[:, 0]) * (y - s[:, 1]) / (s[:, 3] - s[:, 1])))
    # all lines' pieces asked at once (exact: a piece thinner than a cell is not free)
    mids = [np.column_stack([(x[:-1] + x[1:]) / 2, np.full(max(len(x) - 1, 0), y)]) for x, y in zip(xs, ys)]
    every = np.concatenate(mids) if mids else np.zeros((0, 2))
    on = np.zeros(0, bool)
    if len(every):
        uv = uv_points(sh["pts"], every)
        on = spot_state(sh, amap, uv[:, 0], uv[:, 1])[0]
    on = np.split(on, np.cumsum([len(m) for m in mids])[:-1])
    out = [list(zip(x[:-1][o].tolist(), x[1:][o].tolist())) for x, o in zip(xs, on)]
    _inner_room()
    got = _inner[key] = (ys, out, area_edges(sh, amap), drawn_view(sh) or
                         (0.0, shrink_proportion(fill_plan(sh)["polys"] + fill_plan(sh)["attached"] + area_cuts(sh))))
    return got


def area_inner(sh, ppq, g, keys):
    """inner_ticks for coloured areas: filled spans shrunk by g ticks, as (start, end, key) rows."""
    _, per = area_inner_lines(sh, ppq, g, keys)
    out = []
    for n, q in enumerate(keys):
        got = [p for spans in per[n * SAMPLES:(n + 1) * SAMPLES] for p in spans]
        row = []
        for a, b in shrink_merge(got):
            s, e = math.floor(a * ppq + 0.5), math.floor(b * ppq + 0.5)
            if e <= s:
                continue
            # close gaps narrower than g: at sloping colour borders they left 1-tick slivers (user)
            if row and s - row[-1][1] < g:
                row[-1] = (row[-1][0], max(row[-1][1], e), q)
            else:
                row.append((s, e, q))
        out += row
    return np.asarray(out, np.int64).reshape(-1, 3)


def outline_of_lines(ys, per, gap):
    """Outline segments (b0, k0, b1, k1, bi, ki) joining the spans on lines ys (going up); gaps narrower than gap are
    closed first."""
    def close(spans):
        out = []
        for a, b in spans:
            if out and a - out[-1][1] < gap:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
        return out

    per = [close(p) for p in per]
    dy = ys[1] - ys[0] if len(ys) > 1 else 1.0
    e = dy * 0.25  # distance of the inner-side spot from the piece
    segs = []
    lines = [(ys[0] - dy, [])] + list(zip(ys, per)) + [(ys[-1] + dy, [])]
    for (y0, below), (y1, above) in zip(lines, lines[1:]):
        over_b = [[i for i, q in enumerate(above) if q[0] < p[1] and q[1] > p[0]] for p in below]
        over_a = [[i for i, p in enumerate(below) if q[0] < p[1] and q[1] > p[0]] for q in above]
        for i, (a, b) in enumerate(below):
            o = over_b[i]
            if not o:  # no overlap above: across at the lower line
                segs.append((a, y0, b, y0, (a + b) / 2, y0 - e))
                continue
            first, last = above[o[0]], above[o[-1]]
            if over_a[o[0]][0] == i:
                segs.append((a, y0, first[0], y1, (a + first[0]) / 2 + e, (y0 + y1) / 2))
            if over_a[o[-1]][-1] == i:
                segs.append((b, y0, last[1], y1, (b + last[1]) / 2 - e, (y0 + y1) / 2))
            for q0, q1 in zip(o, o[1:]):  # gap between two upper spans, across the upper line
                x0, x1 = above[q0][1], above[q1][0]
                segs.append((x0, y1, x1, y1, (x0 + x1) / 2, y1 - e))
        for i, (a, b) in enumerate(above):
            o = over_a[i]
            if not o:  # no overlap below: across at the upper line
                segs.append((a, y1, b, y1, (a + b) / 2, y1 + e))
                continue
            for p0, p1 in zip(o, o[1:]):  # gap between two lower spans, across the lower line
                x0, x1 = below[p0][1], below[p1][0]
                segs.append((x0, y0, x1, y0, (x0 + x1) / 2, y0 + e))
    return np.asarray(segs, float).reshape(-1, 6)


def find_area_spans(sh, ppq):
    none = np.zeros((0, 4), np.int64)
    amap = shape_areas(sh)
    polys = fill_plan(sh)["polys"] + fill_plan(sh)["attached"]
    cuts = area_cuts(sh)
    ps = [p for path in polys + cuts for _, p in path]
    if amap is None or not ps:
        return none
    parts = [(np.asarray(p, float).reshape(-1, 2), i) for i, p in enumerate(polys)]
    parts += [(np.asarray(p, float).reshape(-1, 2), -1) for p in cuts]
    parts = [(p, i) for p, i in parts if len(p) > 1]
    if not parts:  # one-point lines only (from a file): nothing to fill
        return none
    a = np.concatenate([p[:-1] for p, _ in parts])
    b = np.concatenate([p[1:] for p, _ in parts])
    lid = np.concatenate([np.full(len(p) - 1, i) for p, i in parts])
    keep = a[:, 1] != b[:, 1]
    edges = (a[keep, 0], a[keep, 1], b[keep, 0], b[keep, 1], lid[keep])
    frame = sh["pts"]

    def colour(x, y, sizes=False):  # colour of each piece: the colour most of its spots are in
        uv = uv_points(frame, np.column_stack([x.ravel(), y.ravel()]))
        return spot_colour(sh, uv[:, 0].reshape(x.shape), uv[:, 1].reshape(x.shape), sizes)

    walled = fill_test(sh)
    rows = [(q, row_cut(edges, q)) for q in range(max(0, pitch_of(min(ps))), min(top_key(), pitch_of(max(ps))) + 1)]
    rows = [(q, cut) for q, cut in rows if cut]
    # all rows' spots asked at once (one row at a time was most of the time)
    asked = []
    for i in (1, 2):  # pieces' spots (i=1 also their areas' sizes) and the rows' middle-line spots
        stop_point()
        x = np.concatenate([cut[i][0] for _, cut in rows]) if rows else np.zeros((0, 3))
        y = np.concatenate([cut[i][1] for _, cut in rows]) if rows else np.zeros((0, 3))
        got = (np.zeros(0, np.int64), None, None)
        if len(x):
            c, size = colour(x, y, True) if i == 1 else (colour(x, y), None)
            got = (c, walled(x, y) if walled else None, size)
        ends = np.cumsum([len(cut[i][0]) for _, cut in rows])[:-1]
        asked.append([np.split(a, ends) if a is not None else [None] * len(rows) for a in got])
    out = []
    for j, (q, cut) in enumerate(rows):
        stop_point()  # stops a cancelled background job here
        row = [(math.floor(s * ppq + 0.5), math.floor(e * ppq + 0.5), g)
               for s, e, g in row_done(cut, asked[0][0][j], asked[0][1][j], asked[1][0][j], asked[1][1][j],
                                       asked[0][2][j])]
        some = any(e > s for s, e, _ in row)  # a sub-tick piece is kept only when the row has nothing else
        out += [(s, max(e, s + 1), q, g) for s, e, g in row if e > s or not some]
    return np.asarray(out, np.int64).reshape(-1, 4) if out else none


def row_pieces(edges, q, walled, colour):
    """Like row_spans, but each piece is filled as normal (walled) or by colour: [(start, end, colour)] in beats, merged
    per colour. Pieces meet where the line crosses the row's middle slice, as in row_spans (nothing coloured = same
    notes)."""
    cut = row_cut(edges, q)
    if not cut:
        return []
    (xs, ys), (cxs, cys) = cut[1:3]
    return row_done(cut, colour(xs, ys), walled(xs, ys) if walled else None,
                    colour(cxs, cys) if len(cxs) else np.zeros(0, np.int64),
                    walled(cxs, cys) if walled and len(cxs) else None)


def row_cut(edges, q):
    """Row q's pieces and their spots (for row_done), or None when the row has no pieces."""
    lo, hi = q - 0.5, q + 0.5
    xa, ya, xb, yb, lid = edges
    here = np.flatnonzero((np.minimum(ya, yb) < hi) & (np.maximum(ya, yb) > lo))
    if not len(here):
        return None
    xa, ya, xb, yb, lid = xa[here], ya[here], xb[here], yb[here], lid[here]
    near = (xa, ya, xb, yb, lid)  # for centre_spots: the row's middle line
    e, gap, y0, y1, mid = row_gaps(ya, yb, lo, hi)
    xa, ya, xb, yb, lid = xa[e], ya[e], xb[e], yb[e], lid[e]

    def x_at(y):
        return xa + (xb - xa) * (y - ya) / (yb - ya)

    xm = x_at(mid)
    order = np.lexsort((xm, gap))
    gap, lid, mid, xm = gap[order], lid[order], mid[order], xm[order]
    x0, x1 = x_at(y0)[order], x_at(y1)[order]
    xl, xr = np.minimum(x0, x1), np.maximum(x0, x1)
    m = len(gap)
    at = np.arange(m)
    start = np.ones(m, bool)
    start[1:] = gap[1:] != gap[:-1]
    step = (lid >= 0).astype(np.int64)
    run = np.cumsum(step)
    begin = np.maximum.accumulate(np.where(start, at, 0))
    depth = run - run[begin] + step[begin]  # crossings so far in the slice, this one included
    pi = np.flatnonzero(~np.append(start[1:], True))  # piece i runs from crossing i to i + 1 in the same slice
    if not len(pi):
        return None
    # 3 x 3 spots across each piece, so a spot near a line can't decide its area
    xs, ys = [], []
    for fy in (0.5, 0.2, 0.8):
        y = y0 + (y1 - y0) * fy
        xy = x_at(y)[order]
        for fx in (0.5, 0.2, 0.8):
            xs.append(xy[pi] + (xy[pi + 1] - xy[pi]) * fx)
            ys.append(y[order][pi])
    cx, clid, cxs, cys = centre_spots(near, q)
    pieces = (pi, depth, xm, xl, xr, (y1 - y0)[order], cx, clid, twin_pieces(x0, x1, pi))
    return pieces, (np.column_stack(xs), np.column_stack(ys)), (cxs, cys)


def smallest_cover(nb, ia, ib, which, size, groups):
    """Smallest piece size of each colour covering each bit (inf where none), via power-of-two blocks halved down to
    single bits."""
    out = np.full((nb, groups), np.inf)
    ln = ib - ia
    use = ln > 0
    if nb == 0 or not use.any():
        return out
    ia, ib, which, size, ln = ia[use], ib[use], which[use], size[use], ln[use]
    k = np.floor(np.log2(ln)).astype(np.int64)
    k = np.where(np.left_shift(1, k + 1) <= ln, k + 1, k)  # log2 can round either way: fix k
    k = np.where(np.left_shift(1, k) > ln, k - 1, k)
    top = int(k.max())
    tabs = [out] + [np.full((nb, groups), np.inf) for _ in range(top)]
    for lv in range(top + 1):
        s = k == lv
        if s.any():
            np.minimum.at(tabs[lv], (ia[s], which[s]), size[s])
            np.minimum.at(tabs[lv], (ib[s] - (1 << lv), which[s]), size[s])
    for lv in range(top, 0, -1):
        h, n = 1 << (lv - 1), nb - (1 << lv) + 1  # h: half a block; n: blocks of this length that fit
        src = tabs[lv][:n]
        np.minimum(tabs[lv - 1][:n], src, out=tabs[lv - 1][:n])
        np.minimum(tabs[lv - 1][h:h + n], src, out=tabs[lv - 1][h:h + n])
    return out


def row_done(cut, c, wall, cpaint, cwall, size=None):
    """Row_cut's pieces -> (start, end, colour) stretches. Where colours meet, the smaller area's notes cover the border
    (user: a small area looks like its shape drawn alone); about equal areas meet at the middle line."""
    pi, depth, xm, xl, xr, tall, cx, clid, twin = cut[0]
    filled = np.where(c >= 0, c > 0, wall if wall is not None else depth[pi] % 2 == 1) & ~twin
    group = np.where(c > 0, c, 0)
    size = np.ones(len(pi)) if size is None else np.asarray(size, float)
    joined = np.zeros(len(pi), bool)
    joined[1:] = pi[1:] == pi[:-1] + 1  # the piece before it is in the same slice
    left_full = np.zeros(len(pi), bool)
    left_full[1:] = joined[1:] & filled[:-1]
    right_full = np.zeros(len(pi), bool)
    right_full[:-1] = joined[1:] & filled[1:]
    left = np.where(left_full, xm[pi], xl[pi])
    right = np.where(right_full, xm[pi + 1], xr[pi + 1])
    b = np.flatnonzero(left_full & filled & np.r_[False, group[1:] != group[:-1]])  # pieces with a colour border on
    # their left
    if len(b):
        mine, theirs = size[b], size[b - 1]
        line = np.where(mine < theirs * SAME_SIZE, xl[pi[b]], np.where(theirs < mine * SAME_SIZE, xr[pi[b]],
                                                                       xm[pi[b]]))
        left[b], right[b - 1] = line, line
    lo_, hi_, k, tall, size = left[filled], right[filled], group[filled], tall[pi][filled], size[filled]
    if len(set(k.tolist())) <= 1:
        return [(s, e, int(k[0])) for s, e in merge_spans(lo_, hi_)] if len(k) else []
    # Overlapping colours: each bit goes to the colour with the most height there, slices added up; a thin sliver can't
    # take a row.
    at = np.unique(np.concatenate([lo_, hi_]))
    a, b = at[:-1], at[1:]
    m = (a + b) / 2
    # each piece adds its height where it starts and takes it off where it ends
    ia, ib = np.searchsorted(at, lo_), np.searchsorted(at, hi_)
    on = ia < ib
    names, which = np.unique(k, return_inverse=True)
    which = which.reshape(-1)
    step = np.zeros((len(at), len(names)))
    np.add.at(step, (ia[on], which[on]), tall[on])
    np.add.at(step, (ib[on], which[on]), -tall[on])
    height = np.cumsum(step, 0)[:-1]
    best = names[height.argmax(1)]
    count = np.zeros(len(at), np.int64)
    np.add.at(count, ia[on], 1)
    np.add.at(count, ib[on], -1)
    has = np.cumsum(count)[:-1] > 0
    # Where filled colours meet, the middle line's colour decides each bit.
    if len(cx) >= 2:
        inside = cwall if cwall is not None else np.cumsum(clid[:-1] >= 0) % 2 == 1
        cfill, cgroup = np.where(cpaint >= 0, cpaint > 0, inside), np.where(cpaint > 0, cpaint, 0)
        j = np.searchsorted(cx, m) - 1
        ok = (j >= 0) & (j < len(cx) - 1)
        ok[ok] &= cfill[j[ok]]
        best = np.where(ok, cgroup[np.clip(j, 0, max(0, len(cgroup) - 1))], best)
    # the smaller area wins every bit it reaches
    small = smallest_cover(len(m), ia, ib, which, size, len(names))
    if len(names) > 1:
        two = np.sort(small, 1)[:, :2]
        win = np.isfinite(two[:, 0]) & (two[:, 0] < two[:, 1] * SAME_SIZE)
        best = np.where(win, names[small.argmin(1)], best)
    out = []
    for s, e, c in zip(a[has].tolist(), b[has].tolist(), best[has].tolist()):
        if out and out[-1][2] == c and out[-1][1] >= s:
            out[-1] = (out[-1][0], e, c)
        else:
            out.append((s, e, c))
    return out


def colour_at(notes, spans, colours, none=None):
    """Colour of each (start, end, key) note: the stretch on its key holding its middle (else the nearest one before it,
    or 0; `none` if given, when nothing covers it)."""
    if not len(notes) or not len(spans):
        return np.zeros(len(notes), np.int64)
    order = np.lexsort((spans[:, 0], spans[:, 2]))
    sp, col = spans[order], colours[order]
    big = np.int64(1) << 40
    mid = (notes[:, 0] + notes[:, 1]) // 2
    i = np.searchsorted(sp[:, 2] * big + sp[:, 0], notes[:, 2] * big + mid, "right") - 1
    ok = (i >= 0) & (sp[np.maximum(i, 0), 2] == notes[:, 2])
    if none is None:
        return np.where(ok, col[np.maximum(i, 0)], 0).astype(np.int64)
    ok &= sp[np.maximum(i, 0), 1] > mid
    return np.where(ok, col[np.maximum(i, 0)], none).astype(np.int64)


def border_lines(sh, ppq):
    """Outline between colours: colour border lines (area_edges) as (start, end, key) notes, one per key row they cross
    (user: the outline follows its line, not colour numbers)."""
    amap = shape_areas(sh)
    seg = area_edges(sh, amap, borders_only=True) if amap is not None else np.zeros((0, 4))
    if not len(seg):
        return np.zeros((0, 3), np.int64)
    up = seg[:, 1] <= seg[:, 3]
    xa, ya = np.where(up, seg[:, 0], seg[:, 2]), np.where(up, seg[:, 1], seg[:, 3])  # a: the lower end
    xb, yb = np.where(up, seg[:, 2], seg[:, 0]), np.where(up, seg[:, 3], seg[:, 1])
    q0, q1 = np.floor(ya + 0.5).astype(np.int64), np.floor(yb + 0.5).astype(np.int64)  # rows it passes
    n = q1 - q0 + 1
    i = np.repeat(np.arange(len(seg)), n)
    q = q0[i] + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    flat = ya[i] == yb[i]
    lo, hi = np.maximum(ya[i], q - 0.5), np.minimum(yb[i], q + 0.5)
    keep = flat | (hi > lo)  # keep only lines inside the row, not just touching its edge
    i, q, lo, hi, flat = i[keep], q[keep], lo[keep], hi[keep], flat[keep]
    dy = np.where(flat, 1, yb[i] - ya[i])
    x0 = np.where(flat, xa[i], xa[i] + (xb[i] - xa[i]) * (lo - ya[i]) / dy)
    x1 = np.where(flat, xb[i], xa[i] + (xb[i] - xa[i]) * (hi - ya[i]) / dy)
    s = np.floor(np.minimum(x0, x1) * ppq + 0.5).astype(np.int64)
    e = np.maximum(np.floor(np.maximum(x0, x1) * ppq + 0.5).astype(np.int64), s + 1)
    return merged_rows(np.column_stack([s, e, q]))


def border_parts(spans, lines):
    """Parts of the filled stretches that the border lines cross."""
    return cut_out(spans, cut_out(spans, lines))


def touching_parts(spans, colours, lines):
    """Outline between colours: where two colours still touch after the lines are cut out (side by side or one over the
    other), the touching part of the shorter stretch, as (start, end, key) notes (user: the outline never lets two
    colours touch)."""
    if not len(spans):
        return np.zeros((0, 3), np.int64)
    parts = [merged_rows(cut_out(spans[colours == k], lines)) for k in np.unique(colours).tolist()]
    col = np.concatenate([np.full(len(p), k, np.int64) for p, k in zip(parts, np.unique(colours).tolist())])
    n = np.concatenate(parts) if parts else np.zeros((0, 3), np.int64)
    by = {}
    for (s, e, k), c in zip(n.tolist(), col.tolist()):
        by.setdefault(k, []).append((s, e, c))
    out = []
    for k, row in by.items():
        row.sort()
        for i, a in enumerate(row):  # side by side or one over the other
            for b in row[i + 1:]:
                if b[0] > a[1]:
                    break
                if a[2] != b[2]:
                    s, e, _ = min(a, b, key=lambda r: r[1] - r[0])
                    out.append((s, e, k))
        for a in row:  # touching the next key's stretches
            for b in by.get(k + 1, ()):
                s, e = max(a[0], b[0]), min(a[1], b[1])
                if e > s and a[2] != b[2]:
                    out.append((s, e, k if a[1] - a[0] <= b[1] - b[0] else k + 1))
    return np.asarray(out, np.int64).reshape(-1, 3)


def colour_edges(notes, lines):
    """Boolean mask: which notes a colour border line crosses."""
    return ~covered(notes, cut_out(notes, lines))


def centre_spots(edges, q):
    """Crossings of row q's middle line in x order, their loop numbers, and spots on each piece between two of them."""
    xa, ya, xb, yb, lid = edges
    c = (np.minimum(ya, yb) <= q) & (np.maximum(ya, yb) > q)
    x = xa[c] + (xb[c] - xa[c]) * (q - ya[c]) / (yb[c] - ya[c])
    o = np.argsort(x, kind="stable")
    x, lid = x[o], lid[c][o]
    if len(x) < 2:
        return x, lid, np.zeros((0, 3)), np.zeros((0, 3))
    spots = np.column_stack([x[:-1] + (x[1:] - x[:-1]) * f for f in (0.5, 0.2, 0.8)])
    return x, lid, spots, np.full((len(x) - 1, 3), float(q))


def merged_rows(spans):
    """Merges (start, end, key) stretches that touch on each key, whatever their colour."""
    ks, ss, es = merged_by_key(np.asarray(spans, np.int64).reshape(-1, 3))
    return np.column_stack([ss, es, ks]).astype(np.int64).reshape(-1, 3)


def library_lower():
    """Lower-case names of the shape library (a disk scan)."""
    from window.drawer_library import library_names  # late import: the library lives with the drawer
    return {n.lower() for n in library_names()}


def box_drawn(sh, names=None):
    """True when a custom shape is a plain box (Circle, polygon, library shape), not a live drawing; such boxes go on
    the lines between keys."""
    if sh.get("kind") != "custom" or sh.get("text") or "notes" in sh or sh.get("hz"):
        return False
    if sh.get("polygon"):
        return True
    name = sh.get("name", "")
    if name == tr("custom.live_drawing") or any("src" in st for st in sh.get("strokes", ())):
        return False
    if name == "Circle":
        return True
    return name.lower() in (library_lower() if names is None else names)


def row_edges_can(sh, names=None):
    """True when Properties' "Top and bottom" works on this shape: an upright box_drawn shape, not Even steps (user
    2026-11-24). names: library_lower(), read once for many shapes."""
    return (sh.get("kind") == "custom" and frame_upright(box_pts(sh)) and not even_on(sh)
            and box_drawn(sh, names))


def row_edges_of(sh):
    """"lines" or "middles" for a box's top and bottom, else None."""
    ps = sorted({p for _, p in box_pts(sh)})
    if len(ps) != 2:
        return None
    if all(abs(p - math.floor(p) - 0.5) < 1e-9 for p in ps):
        return "lines"
    if all(abs(p - round(p)) < 1e-9 for p in ps):
        return "middles"
    return None


def with_row_edges(sh, to):
    """sh's frame points with the box's top and bottom moved to "lines" or "middles"; None if nothing changes."""
    box = box_pts(sh)
    lo, hi = sorted({p for _, p in box})
    now = row_edges_of(sh)
    if now == to:
        return None
    if now is not None:
        d = 0.5 if to == "middles" else -0.5
        nlo, nhi = lo + d, hi - d
    elif to == "lines":
        nlo, nhi = round(lo - 0.5) + 0.5, round(hi - 0.5) + 0.5
    else:
        nlo, nhi = float(round(lo)), float(round(hi))
    if nhi - nlo < 1 - 1e-9:
        return None
    new = [[b, nlo if abs(p - lo) < 1e-9 else nhi] for b, p in box]
    inside = frame_in_box(sh)
    return frame_from_box(new, inside) if inside else new


def custom_note_count(sh, ppq):
    """How many notes a custom shape makes, counted without making them; None when not countable."""
    if "notes" in sh:
        return len(unpack_notes(sh["notes"]))
    if sh.get("even"):  # Even steps: use the even version (even_steps.py)
        from notes.even_steps import even_version
        sh = even_version(sh, ppq)
    if sh.get("apart") and sh["fill"] == "fill":
        return None  # Can't count apart fills: the outline cuts the long notes.
    if (sh.get("hz") or {}).get("layers") and not sh.get("cut"):  # each heard layer makes its own notes
        counts = [custom_note_count(dict(sh, hz=hz), ppq) for hz in heard_layers(sh["hz"])]
        return None if None in counts else sum(counts)
    if sh["fill"] == "outline_spam":
        return chop_count(sh, outline_groups(sh, ppq)[0], spam_gate(sh, ppq))
    if sh["fill"] == "empty" or not fillable(sh["strokes"]):
        return None
    flat = np.concatenate([flat_notes(sh, ppq), edge_notes(sh, ppq)])
    if has_areas(sh) or has_pattern(sh):
        spans = coloured_spans(sh, ppq)[:, :3]
        # Ripples rings that run before tick 0 or past the keys are dropped when made.
        spans = spans[(spans[:, 1] > 0) & (spans[:, 2] >= 0) & (spans[:, 2] <= _chop.KEY_TOP)]
        spans[:, 0] = np.maximum(spans[:, 0], 0)
        if sh["fill"] == "spam":  # chopped as whole stretches
            spans = merged_rows(spans)
    else:
        spans = np.asarray(inside_spans(sh, ppq), np.int64).reshape(-1, 3)[:, [1, 2, 0]]
    if sh["fill"] == "fill":
        return len(spans) + len(flat)
    g = spam_gate(sh, ppq)
    return chop_count(sh, spans, g) + chop_count(sh, flat, g)


def flat_notes(sh, ppq):
    """Outline notes of a filled shape's flat parts and line ends (fill_plan), except those on colour borders (they'd
    cut the colour beside them in two; user: a line across a filled area keeps its notes)."""
    flat = [] if sh.get("text") else fill_plan(sh)["flat"] + fill_plan(sh)["attached"]
    if not flat:
        return np.zeros((0, 3), np.int64)
    notes = paths_outline(flat, ppq)
    if has_areas(sh) and len(notes):  # border ticks widened by one tick each way
        near = border_lines(sh, ppq) + [-1, 1, 0]
        notes = notes[covered(notes, cut_out(notes, near))] if len(near) else notes
    return notes


def edge_notes(sh, ppq):
    """Notes of the outline-only strokes of a filled shape."""
    return edge_lines(sh, ppq)[0]


def edge_lines(sh, ppq):
    """edge_notes and each note's colour (colour_of; 0 = the shape's own)"""
    if sh.get("text"):
        return np.zeros((0, 3), np.int64), np.zeros(0, np.int64)
    paths = custom_strokes(sh)
    by = {}
    for st, path in zip(sh["strokes"], paths):
        if role_of(st) == "edge":
            by.setdefault(colour_of(st), []).append(path)
    parts = [(paths_outline(join_paths(ps), ppq), c) for c, ps in sorted(by.items())]
    if not parts:
        return np.zeros((0, 3), np.int64), np.zeros(0, np.int64)
    return (np.concatenate([n for n, _ in parts]),
            np.concatenate([np.full(len(n), c, np.int64) for n, c in parts]))


def custom_notes(sh, ppq):
    """Notes of a custom shape by fill mode: Empty = outline, Fill = one per stretch, Spam = back-to-back gate notes,
    Outline spam = chopped outline."""
    return custom_notes_groups(sh, ppq)[0]


def custom_notes_groups(sh, ppq):
    """custom_notes plus each note's group (None: one group; see outline_groups); with Colours cycling, each group is
    split into turns (Outline stays one group)."""
    if sh.get("even"):  # Even steps: from the even version
        from notes.even_steps import even_version
        sh = even_version(sh, ppq)
    notes, groups = _notes_groups(sh, ppq)
    if not cycling(sh) or not len(notes):
        return notes, (paint_rounds(sh, notes, groups, ppq) if sh.get("_rounds") else groups)
    n = sh["cycle"]["n"]
    turn = cycle_turns(sh, notes, ppq)
    if groups is None:
        return notes, turn
    lap, groups, turn_lap, turn = groups // ROUND, groups % ROUND, turn // ROUND, turn % ROUND
    if sh.get("apart") and sh["fill"] in ("fill", "spam"):  # 0 = outline, 1 = inside, 1 + k = colour k
        out = np.where(groups == 0, 0, 1 + (groups - 1) * n + turn).astype(np.int64)
        turn_lap = np.where(groups == 0, 0, turn_lap)  # outline takes no turns: one channel
    else:
        out = groups * n + turn
    most = sh.get("_most", COLOURS)  # set by App's all_notes: 16 with Use channel 10
    if has_pattern(sh) and len(np.unique(out)) > most:  # Too many pairs for the channels: pairs wrap round the colours,
        # not merged into one (user 2026-10-18).
        inner = groups != 0 if sh.get("apart") and sh["fill"] in ("fill", "spam") else np.ones(len(out), bool)
        room = most - 1 if not inner.all() else most  # the outline keeps colour 0 alone
        rank = np.unique(out[inner], return_inverse=True)[1].reshape(-1)  # every pair gets its own rank, none skipped
        out = out.copy()
        out[inner] = rank % room + (most - room)
    if lap.any() and len(turn_lap):  # Nested / Tiles rounds x Colours turns: each pair gets its own round number.
        lo = int(turn_lap.min())
        turn_lap = lap * (int(turn_lap.max()) - lo + 1) + turn_lap - lo
    return notes, out + turn_lap * ROUND


def paints(sh):
    """True for a custom shape with hand-picked area or stroke colours, not cycling or patterned."""
    return (sh.get("kind") == "custom" and not cycling(sh) and not has_pattern(sh)
            and (has_areas(sh) and any(a[2] > 0 for a in sh["areas"]) or coloured_strokes(sh)))


def paint_rounds(sh, notes, groups, ppq):
    """groups + ROUND x repeat: each separate hand-coloured piece after the first (by first note) gets the next repeat;
    the shape's own colour and outline never repeat (user 2026-10-19)."""
    if not paints(sh) or not len(notes):
        return groups
    outline = sh["fill"] in ("empty", "outline_spam") or not fillable(sh["strokes"])
    found = stroke_groups(sh) if outline else None  # group n = the n-th (source, colour)
    one = groups is None
    if one:  # all one group: outline colours still repeat
        if not outline:
            return groups
        groups = np.zeros(len(notes), np.int64)
    groups = np.asarray(groups, np.int64)
    if outline:
        colour = np.asarray([c for (_, c) in sorted(found)] if found else [colour_of(sh["strokes"][0])],
                            np.int64)[groups]
    else:
        colour = groups - 1 if sh.get("apart") and sh["fill"] in ("fill", "spam") else groups  # group 0 = outline, 1 =
        # own colour
    gap = gate_ticks(sh["gate"], ppq) if outline and sh["fill"] in SPAM_FILLS else 0
    rounds = np.zeros(len(notes), np.int64)
    for c in np.unique(colour[colour > 0]).tolist():
        mine = np.flatnonzero(colour == c)
        piece = touching_pieces(notes[mine], gap) if outline else paint_pieces(sh, notes[mine], c, ppq)
        first = np.full(int(piece.max()) + 1, np.iinfo(np.int64).max)
        np.minimum.at(first, piece, notes[mine, 0])
        rank = np.empty(len(first), np.int64)
        rank[np.argsort(first, kind="stable")] = np.arange(len(first))
        rounds[mine] = rank[piece]
    if one and not rounds.any():
        return None
    return groups + rounds * ROUND


_blobs = {}


def paint_blobs(sh):
    """(drawn map, blob per area, paint colour) for paint_pieces, or None; touching areas of one colour share a blob."""
    drawn = shape_areas({"strokes": sh["strokes"], "pts": DRAWN_FRAME})
    if drawn is None:
        return None
    key = (json.dumps(sh["strokes"]), json.dumps(sh["areas"]))
    got = _blobs.get(key)
    if got is not None and got[0] is drawn:
        return got
    paint = area_paint(sh, drawn)
    lab = drawn.labels
    h, w = lab.shape
    pairs = set()
    for dy in range(0, 3):  # neighbour cells up to 2 apart
        for dx in range(-2, 3):
            if dy == 0 and dx <= 0:
                continue
            a = lab[0:h - dy, max(0, -dx):w - max(0, dx)]
            b = lab[dy:h, max(0, dx):w - max(0, -dx)]
            ok = (a >= 0) & (b >= 0) & (a != b)
            a, b = a[ok], b[ok]
            same = (paint[a] == paint[b]) & (paint[a] > 0)
            pairs.update(zip(a[same].tolist(), b[same].tolist()))
    root = list(range(drawn.count))

    def top(i):
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i
    for a, b in pairs:
        root[top(a)] = top(b)
    blob = np.asarray([top(i) for i in range(drawn.count)] + [-1], np.int64)  # last entry: walls
    if len(_blobs) > 50:
        _blobs.clear()
    got = _blobs[key] = (drawn, blob, paint)
    return got


def paint_pieces(sh, notes, c, ppq):
    """Piece number of each area-colour c note: the drawn area its middle is in (paint_blobs; a gate pinching it or a
    Turn page must not change pieces); others join their neighbours' area, else their own piece."""
    piece = touching_pieces(notes)
    got = paint_blobs(sh)
    if got is None:
        return piece
    drawn, blob, paint = got
    uv = uv_points(sh["pts"], np.column_stack([(notes[:, 0] + notes[:, 1]) / 2 / ppq, notes[:, 2]]))
    if uv is None:
        return piece
    lab = drawn.fine_at(uv[:, 0], uv[:, 1])
    lab = np.where((lab >= 0) & (lab < drawn.count), lab, drawn.count)
    mine = np.where(paint[lab] == c, blob[lab], -1)
    pn = int(piece.max()) + 1
    has = mine >= 0
    if has.any():  # each piece takes the area most of its notes are in
        pair, count = np.unique(piece[has] * (drawn.count + 1) + mine[has], return_counts=True)
        o = np.lexsort((-count, pair // (drawn.count + 1)))
        o = o[np.r_[True, (pair[o] // (drawn.count + 1))[1:] != (pair[o] // (drawn.count + 1))[:-1]]]
        took = np.full(pn, -1, np.int64)
        took[pair[o] // (drawn.count + 1)] = pair[o] % (drawn.count + 1)
        mine = np.where(has, mine, took[piece])
    out = np.where(mine >= 0, mine, drawn.count + 1 + piece)
    return np.unique(out, return_inverse=True)[1].reshape(-1)


def touching_pieces(notes, gap=0):
    """Piece number of each (start, end, key) note: notes that overlap or sit within gap ticks, on one key or
    neighbouring keys, share a piece."""
    n = len(notes)
    if not n:
        return np.zeros(0, np.int64)
    o = np.lexsort((notes[:, 0], notes[:, 2]))
    s, e, k = notes[o, 0], notes[o, 1], notes[o, 2]
    # runs: touching notes on one key; reach = latest end so far
    new = np.r_[True, k[1:] != k[:-1]]
    reach = e.copy()
    at = np.flatnonzero(new)
    for a, b in zip(at.tolist(), np.r_[at[1:], n].tolist()):
        reach[a:b] = np.maximum.accumulate(e[a:b])
    new[1:] |= s[1:] > reach[:-1] + gap
    run = np.cumsum(new) - 1
    m = int(run[-1]) + 1
    rk = k[new]
    rs = s[new]
    re_ = np.zeros(m, np.int64)
    np.maximum.at(re_, run, e)
    lo = int(rs.min()) - gap - 1
    wide = int(re_.max()) - lo + 2 * gap + 2
    ks, ke = rk * wide + (rs - lo), rk * wide + (re_ - lo)
    first = np.searchsorted(ke, (rk + 1) * wide + (rs - lo - gap), "left")  # runs on the next key that touch this one
    cnt = np.maximum(np.searchsorted(ks, (rk + 1) * wide + (re_ - lo + gap), "right") - first, 0)
    a = np.repeat(np.arange(m), cnt)
    b = np.repeat(first, cnt) + np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    lab = np.arange(m)
    while len(a):  # same labelling as areas.AreaMap._label: smallest run number passed along
        low = np.minimum(lab[a], lab[b])
        new_lab = lab.copy()
        np.minimum.at(new_lab, a, low)
        np.minimum.at(new_lab, b, low)
        new_lab = new_lab[new_lab]
        if np.array_equal(new_lab, lab):
            break
        lab = new_lab
    out = np.empty(n, np.int64)
    out[o] = np.unique(lab, return_inverse=True)[1].reshape(-1)[run]
    return out


def cycling(sh):
    """True if the shape's notes take turns over channels (Colours); pasted notes keep their tracks, merged ones turn
    across both shapes (user)."""
    return bool(sh.get("cycle")) and ("notes" not in sh or bool(sh.get("merge")))


def range_steps(sh, notes, ppq):
    """Each note's step index in a shape with a gate Range (nearest gate start; Fit uses the note's middle). Time is the
    same for every key so columns line up; keys count along their own row."""
    grid = range_grid(sh, ppq)
    fit = stretched(sh["range"])
    if isinstance(grid, RangeRows):
        return row_steps(sh, notes, ppq, grid, fit)[0]
    s = (notes[:, 0] + notes[:, 1]) / 2 if fit else notes[:, 0]
    if not isinstance(grid, RangeKeys):
        return _nearest(grid[:, 0], s, fit)
    k = np.zeros(len(notes), np.int64)
    for key in np.unique(notes[:, 2]).tolist():
        rows = notes[:, 2] == key
        k[rows] = _nearest(grid.squares(key)[:, 0], s[rows], fit)
    return k


def _nearest(starts, s, fit):
    """Index of the square each spot falls in (Fit) or starts nearest to."""
    if fit:
        return np.maximum(np.searchsorted(starts, s, "right") - 1, 0)
    return np.searchsorted((starts[:-1] + starts[1:]) / 2, s, "right")


def range_stretches(sh, ppq):
    """The (start, end, key) stretches a spam shape's notes are chopped from."""
    if sh["fill"] == "outline_spam":
        return np.asarray(outline_groups(sh, ppq)[0], np.int64).reshape(-1, 3)
    if not fillable(sh["strokes"]):
        return np.zeros((0, 3), np.int64)
    if has_areas(sh) or has_pattern(sh):
        rows = merged_rows(coloured_spans(sh, ppq)[:, :3])
    else:
        rows = np.asarray(inside_spans(sh, ppq), np.int64).reshape(-1, 3)[:, [1, 2, 0]]
    return np.concatenate([rows, flat_notes(sh, ppq), edge_lines(sh, ppq)[0]]).astype(np.int64)


def row_steps(sh, notes, ppq, grid, fit):
    """Each note's square and gate along its key row (too short: step 0, first gate)."""
    k, g = np.zeros(len(notes), np.int64), np.full(len(notes), grid.a, np.int64)
    st = range_stretches(sh, ppq)
    if not len(st) or not len(notes):
        return k, g
    t0, t1 = range_spans(st, grid.join)
    j = stretch_of(st, notes)
    s = (notes[:, 0] + notes[:, 1]) / 2 if fit else notes[:, 0]
    has = np.flatnonzero(j >= 0)
    for length, rows in _same((t1 - t0)[j[has]]):  # squares depend only on the length
        idx, w = has[rows], j[has[rows]]
        sq = grid.squares(0, length)
        kk = _nearest(sq[:, 0], s[idx] - t0[w], fit)
        gg = sq[kk, 1] - sq[kk, 0]
        if not fit:  # too short: first gate
            short = chop_grid(np.column_stack([st[w, 0] - t0[w], st[w, 1] - t0[w], w]), sq, True) == 0
            kk, gg = np.where(short, 0, kk), np.where(short, grid.a, gg)
        k[idx], g[idx] = kk, gg
    return k, g


def exact_named(sh, g, ppq):
    """The gates as Exact counts them: a stretched or trimmed note counts as the nearest real gate."""
    r = sh["range"]
    if not r.get("exact") or not len(g):
        return g
    a = max(1, math.floor(sh["gate"] * ppq + 0.5))
    b = max(1, math.floor(r["to"] * ppq + 0.5))
    lo, hi = sorted((a, b))
    near = np.clip(g, lo, hi)
    return halved(near, a, b) if r.get("halves") else near


def range_gates(sh, notes, ppq):
    """The gate (ticks) each note of a shape with a gate Range is cut with (Fit: row ends count as their step's
    gate)."""
    grid = range_grid(sh, ppq)
    if isinstance(grid, RangeRows):
        return exact_named(sh, row_steps(sh, notes, ppq, grid, stretched(sh["range"]))[1], ppq)
    if not isinstance(grid, RangeKeys):
        k = range_steps(sh, notes, ppq)
        return exact_named(sh, grid[k, 1] - grid[k, 0], ppq)
    g = np.zeros(len(notes), np.int64)
    for key in np.unique(notes[:, 2]).tolist():
        sq = grid.squares(key)
        g[notes[:, 2] == key] = sq[0, 1] - sq[0, 0]
    return g


def shape_bottom(sh):
    """Lowest key of a custom shape's box, even below key 0; None if it has no box."""
    pts = sh.get("pts")
    if sh.get("kind") != "custom" or sh.get("merge") or not pts or len(pts) != 3:
        return None
    ps = [p for _, p in pts]
    return min(ps + [ps[1] + ps[2] - ps[0]])


def cycle_effect(c):
    """A Colours setting with the options that change nothing removed, so equal ones compare equal."""
    if not c:
        return c
    c = dict(c)
    if c["by"] == "key":
        c.pop("rows", None)
    if c["by"] == "key" or not (c.get("shift") or [0])[0]:
        c.pop("shift", None)
    return c


def cycle_turns(sh, notes, ppq, bottom=None):
    """Turn (0 .. n - 1) of each (start, end, key) note for Colours; bottom: the drawing's lowest key."""
    c = sh["cycle"]
    s = notes[:, 0]

    def slant(k):
        d, m = c.get("shift") or (0, 1)
        if not d or c["by"] == "key" or not len(notes):
            return k
        lo = int(notes[:, 2].min())
        low = bottom if bottom is not None else shape_bottom(sh)
        if lo <= 0 and low is not None:  # the drawing may start below key 0
            lo = min(lo, math.floor(low + 0.5))
        return k + d * ((notes[:, 2] - lo).astype(np.int64) // m)

    rows = bool(c.get("rows")) and c["by"] != "key" and row_restart_ok(sh)
    back = c.get("rows") == "end"
    merge = bool(sh.get("merge"))  # merged shape: each key row is one piece (user)
    if c["by"] == "key":
        k = notes[:, 2] - notes[:, 2].min()
    elif c["by"] == "time":
        a, b = c["every"]
        k = np.floor(s * b / (4 * a * ppq) + 1e-9).astype(np.int64)
        if rows:
            k = row_restart(notes, k, back, notes[:, 2].astype(np.int64) if merge else colour_pieces(sh, notes, ppq))
        return with_rounds(sh, slant(k), c["n"])
    elif merge:  # merged: steps along each key row, since its two shapes' gates may not line up
        k, rows = row_steps_of(notes, back and rows), False
    elif sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS and (sh.get("hz") or {}).get("tones"):
        k = hz_steps(sh, notes, ppq)
    elif sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS and sh.get("range") and not sh.get("hz"):
        k = range_steps(sh, notes, ppq)
    elif sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS:
        g = float(spam_gate(sh, ppq))  # whole ticks, unless Hz bass
        x0 = 0 if sh.get("align") == "aligned" and not sh.get("hz") else int(s.min())
        k = np.floor((s - x0) / g + 0.5).astype(np.int64)
    else:
        k = np.unique(s, return_inverse=True)[1].reshape(-1)
    if rows:
        piece = colour_pieces(sh, notes, ppq)
        if not (sh.get("hz") or {}).get("tones"):  # Place along the piece, not time: rounding to the gate grid could
        # repeat a colour.
            o = np.lexsort((s, notes[:, 2] if piece is None else piece))
            k = np.empty(len(notes), np.int64)
            k[o] = np.arange(len(notes))
        k = row_restart(notes, k, back, piece)
    return with_rounds(sh, slant(k // int(c["every"])), c["n"])


def with_rounds(sh, k, n):
    """Turn k mod n, plus ROUND per round for a shape made with "_rounds". Rounds count from the shape's first step, not
    turn 0 (user: spam aligned to tick 0 put its last colours in the next round's channels)."""
    if not sh.get("_rounds") or not len(k):
        return k % n
    return k % n + (k - k.min()) // n * ROUND


def in_turns(k, n, rounds):
    """Turn k over n colours: k mod n, plus ROUND per round when rounds is set."""
    return k % n + k // n * ROUND if rounds and n > 1 else k % n  # one colour never repeats


def row_restart_ok(sh):
    """True if Colours' Each key row applies: merged shapes, or Spam / Outline spam shapes that are not pasted notes
    (user). Fill, Empty and lines are left out: one note per piece, so every note would start again."""
    if sh.get("merge"):
        return True
    return sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS and "notes" not in sh


def row_steps_of(notes, back=False):
    """Each note's place along its key row: 0 = its first note (back: its last)."""
    o = np.lexsort((-notes[:, 0] if back else notes[:, 0], notes[:, 2]))
    key = notes[o, 2]
    first = np.ones(len(o), bool)
    first[1:] = key[1:] != key[:-1]
    at = np.arange(len(o))
    k = np.empty(len(o), np.int64)
    k[o] = at - np.maximum.accumulate(np.where(first, at, 0))
    return k


def colour_pieces(sh, notes, ppq):
    """Each note's piece of its key row (a gap in the shape starts a new one); None if no pieces."""
    st = merged_rows(range_stretches(sh, ppq))
    if not len(st):
        return None
    j = stretch_of(st, notes)
    return np.where(j >= 0, j, len(st) + np.arange(len(j)))  # a note on no piece gets its own


def row_restart(notes, k, back=False, piece=None):
    """Steps counted again within each key-row piece (piece None: notes touching on one key); back: from the last step
    (user: a ring's right side starts over too)."""
    if piece is None:
        o = np.lexsort((notes[:, 0], notes[:, 2]))
        key = notes[o, 2].astype(np.int64)
        s, e = notes[o, 0].astype(np.int64), notes[o, 1].astype(np.int64)
        big = np.int64(1) << 40
        reach = np.maximum.accumulate(key * big + e) - key * big  # furthest end so far on this key
        first = np.ones(len(o), bool)
        first[1:] = (key[1:] != key[:-1]) | (s[1:] > reach[:-1])
    else:
        o = np.argsort(piece, kind="stable")
        first = np.r_[True, piece[o][1:] != piece[o][:-1]]
    part = np.cumsum(first) - 1
    ks = np.asarray(k, np.int64)[o]
    at = np.flatnonzero(first)
    got = np.maximum.reduceat(ks, at)[part] - ks if back else ks - np.minimum.reduceat(ks, at)[part]
    out = np.empty(len(o), np.int64)
    out[o] = got
    return out


def hz_steps(sh, notes, ppq):
    """Each note's repeat index (hzbass.squares) in a Hz bass with placed tones; per key when keys have their own
    repeats."""
    grid = squares(sh, ppq)
    s = notes[:, 0]
    if not isinstance(grid, KeyGrid):
        return np.maximum(np.searchsorted(grid[:, 0], s, "right") - 1, 0)
    k = np.zeros(len(notes), np.int64)
    for key in np.unique(notes[:, 2]).tolist():
        rows = notes[:, 2] == key
        k[rows] = np.maximum(np.searchsorted(grid.squares(key)[:, 0], s[rows], "right") - 1, 0)
    return k


def _notes_groups(sh, ppq):
    if "notes" in sh:
        if "picture" not in sh and "merge" not in sh and notes_resampled(sh):  # as the engine makes them
            from notes.merge import turned_notes
            return turned_notes(sh, ppq)[:, :3], None
        return block_notes(sh, ppq)[:, :3], None
    if sh["fill"] == "outline_spam":
        return outline_groups(sh, ppq, spam=True)
    if sh["fill"] == "empty" or not fillable(sh["strokes"]):
        return outline_groups(sh, ppq)
    area = None  # area: each stretch's colour; 0 = the shape's own
    if has_areas(sh) or has_pattern(sh):
        got = coloured_spans(sh, ppq)
        spans, area = got[:, :3], got[:, 3]
        rows = merged_rows(spans)  # filled stretches, whatever their colour
    else:
        spans = rows = np.asarray(inside_spans(sh, ppq), np.int64).reshape(-1, 3)[:, [1, 2, 0]]  # (start, end, key)
    flat = flat_notes(sh, ppq)  # same as Outline spam in Spam
    # with coloured areas, each line note takes the colour filled where it is, so the lines blend in (user)

    def flat_area(n):
        return colour_at(n, spans, area, none=0)

    # Outline-only strokes; their colours share numbers with the areas'.
    lines, lc = edge_lines(sh, ppq)
    coloured = area is not None or bool(lc.any())
    apart = sh.get("apart")
    g = edge_gate(sh, ppq) if apart else 0  # smallest outline gate
    zeros = np.zeros
    if sh["fill"] == "fill":
        notes = np.concatenate([spans, flat])
        if apart:  # edge notes, and long inside notes between them
            outline = line_edge(sh, notes, ppq)
            if g:
                ks, ss, es = merged_by_key(thicker(sh, outline, rows, g, ppq))
                outline = np.column_stack([ss, es, ks]).astype(np.int64).reshape(-1, 3)
            if area is not None and sh.get("borders") and has_areas(sh):
                outline = merged_rows(np.concatenate([outline, border_parts(spans, border_lines(sh, ppq))]))
                while True:  # line notes too; repeat until no new pieces
                    fl = cut_out(flat, outline)
                    more = touching_parts(np.concatenate([spans, fl]), np.concatenate([area, flat_area(fl)]),
                                          outline)
                    if not len(more):
                        break
                    outline = merged_rows(np.concatenate([outline, more]))
            if area is None:
                inside = cut_out(notes, outline)
                ids = np.ones(len(inside), np.int64)
            else:  # ids: 1 = the shape's own colour, 1 + k = colour k
                parts = [(cut_out(spans[area == k], outline), 1 + k) for k in np.unique(area).tolist()]
                fl = cut_out(flat, outline)
                inside = np.concatenate([p for p, _ in parts] + [fl])
                ids = np.concatenate([np.full(len(p), k, np.int64) for p, k in parts] + [1 + flat_area(fl)])
            painted = []  # stroke outline colours: group 1 + colour
            for c, own in stroke_paints(sh, ppq, notes):
                painted.append((_within(outline, own), 1 + c))
                outline = cut_out(outline, own)
            oid = np.concatenate([zeros(len(outline), np.int64)] + [np.full(len(p), k, np.int64) for p, k in painted])
            outline = np.concatenate([outline] + [p for p, _ in painted])
            return (np.concatenate([outline, lines, inside]),
                    np.concatenate([oid, np.where(lc > 0, 1 + lc, 0), ids]))
        if not coloured:
            return np.concatenate([notes, lines]), None
        own = zeros(len(spans), np.int64) if area is None else area
        return np.concatenate([notes, lines]), np.concatenate([own, zeros(len(flat), np.int64) if area is None
                                                               else flat_area(flat), lc])
    gate = spam_gate(sh, ppq)
    # chopped as one even with colours (no gaps where colours meet); each note takes the colour at its middle
    main = chop(sh, rows, gate)
    notes = np.concatenate([main, chop_outline(sh, flat, ppq)])
    ids = None
    if area is not None:
        ids = np.concatenate([colour_at(main, spans, area), flat_area(notes[len(main):])])
    lc = np.repeat(lc, chop(sh, lines, gate, count=True)) if len(lines) else lc
    lines = chop_outline(sh, lines, ppq)
    if apart:  # outline: notes line_edge passes through, as in Fill
        body = merged_rows(np.concatenate([rows, flat]))
        edge = colour_edges(notes, line_edge(sh, body, ppq, inside=True)) | row_ends(notes)
        # notes sticking past the keys above / below count as edge
        # notes not covered on both sides count as edge (rows shortened by dropped or rounded ends)
        edge |= ~(covered(notes, shifted(notes, -1)) & covered(notes, shifted(notes, 1)))
        if g and sh.get("edge_mode") == "sideways":
            edge |= near_edge(notes, rows, g)
        elif g:  # even band: notes not wholly in the shrunk inside
            edge |= ~covered(notes, inner_ticks(sh, ppq, g, rows))
        if area is not None and sh.get("borders") and has_areas(sh):
            border = border_lines(sh, ppq)
            both = np.concatenate([spans, notes[len(main):]]), np.concatenate([area, ids[len(main):]])
            edge |= colour_edges(notes, np.concatenate([border, touching_parts(*both, border)]))
        inner = 1 if ids is None else 1 + ids
        group = np.where(edge, 0, inner)
        for c, own in stroke_paints(sh, ppq, body, inside=True):  # outline notes coloured strokes pass through
            group = np.where(edge & (group == 0) & colour_edges(notes, own), 1 + c, group)
        return (np.concatenate([notes, lines]),
                np.concatenate([group, np.where(lc > 0, 1 + lc, 0)]).astype(np.int64))
    if not coloured:
        return np.concatenate([notes, lines]), None
    return np.concatenate([notes, lines]), np.concatenate([zeros(len(notes), np.int64) if ids is None else ids, lc])


def tracks_apart(sh):
    """True if each track needs its own channel: pasted notes, outlines, Colours, path colours, own-channel Hz
    voices."""
    if own_channels(sh.get("hz")):
        return True
    if path_colours(sh):
        return True
    if sh["kind"] != "custom":
        return cycling(sh)
    return ("notes" in sh or bool(sh.get("apart") and sh.get("fill") in ("fill", "spam")) or cycling(sh)
            or has_areas(sh) and any(a[2] for a in sh["areas"]) or coloured_strokes(sh) or has_pattern(sh))


def path_colours(sh):
    """True if a Copy along a path changes copy colours, or a Wrapped slices page is on (sh or its whole)."""
    whole = (sh.get("cut") or {}).get("whole")
    return any(st["tool"] == "path" and not st.get("off") and (st.get("cfg") or {}).get("colours", "keep") != "keep"
               for st in sh.get("fx") or ()) or isinstance(whole, dict) and path_colours(whole) or wrap_sliced(sh)


def wrap_sliced(sh):
    """True if sh, or the whole it was sliced from, has a Wrapped slices page on."""
    whole = (sh.get("cut") or {}).get("whole")
    return any(st["tool"] == "trim" and not st.get("off") and (st.get("cfg") or {}).get("mode") == "wrap"
               for st in sh.get("fx") or ()) or isinstance(whole, dict) and wrap_sliced(whole)


def capped_colours(groups, most=COLOURS):
    """Groups kept to `most` colours (user: never more than 15, 16 with "Use channel 10"); those past it merge into the
    last, so none wraps onto another's colour."""
    ids = np.unique(groups)
    return groups if len(ids) <= most else np.minimum(groups, ids[most - 1])


def merged_by_key(notes):
    """(start, end, key) notes -> (key, start, end) stretches per key, sorted, not overlapping."""
    if not len(notes):
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0, np.int64)
    a = notes[np.lexsort((notes[:, 0], notes[:, 2]))]
    s, e, k = a[:, 0], a[:, 1], a[:, 2]
    from notes.engine import running_max
    run = running_max(e, k)
    new = np.ones(len(a), bool)
    new[1:] = (k[1:] != k[:-1]) | (s[1:] > run[:-1])
    at = np.nonzero(new)[0]
    return k[at], s[at], np.maximum.reduceat(e, at)


def covered(notes, others):
    """Which notes lie wholly inside what the others cover on the same key."""
    ks, ss, es = merged_by_key(others)
    if not len(ks) or not len(notes):
        return np.zeros(len(notes), bool)
    big = np.int64(1) << 40
    i = np.searchsorted(ks * big + ss, notes[:, 2] * big + notes[:, 0], "right") - 1  # last stretch starting at or
    # before
    ok = i >= 0
    i = np.maximum(i, 0)
    return ok & (ks[i] == notes[:, 2]) & (es[i] >= notes[:, 1])


def shifted(notes, keys):
    out = notes.copy()
    out[:, 2] += keys
    return out


def row_ends(notes):
    """Spam "Outline": which notes are first or last on their key's stretch (a row always starts and ends with
    outline)."""
    s, e = notes[:, 0:1], notes[:, 1:2]
    before = np.hstack([s - 1, s, notes[:, 2:3]])
    after = np.hstack([e, e + 1, notes[:, 2:3]])
    return ~(covered(before, notes) & covered(after, notes))


def edge_parts(notes):
    """Fill "Outline": the parts of the long notes on the edge of their filled area, as (start, end, key) notes."""
    ks, ss, es = merged_by_key(notes)
    ends = np.column_stack([np.concatenate([ss, es - 1]), np.concatenate([ss + 1, es]), np.concatenate([ks, ks])])
    parts = np.concatenate([cut_out(notes, shifted(notes, -1)), cut_out(notes, shifted(notes, 1)), ends])
    ks, ss, es = merged_by_key(parts)
    return np.column_stack([ss, es, ks]).astype(np.int64).reshape(-1, 3)


def line_edge(sh, notes, ppq, inside=False):
    """Fill / Spam "Outline": the outline over the filled notes, from the drawn line's own notes; inside: only the parts
    over the fill (user 2026-11-28). Thin lines past the fill only beside a filled key; bands and inside parts only over
    it; where no line runs, the fill's own edge."""
    thin, band = own_lines(sh, ppq)
    filled = merged_rows(notes)
    edge = edge_parts(notes)
    rim = np.concatenate([edge, shifted(edge, -1), shifted(edge, 1)])
    beside = merged_rows(np.concatenate([filled, shifted(filled, -1), shifted(filled, 1)]))
    parts = []
    for line, wide in ((thin, False), (band, True)):
        line = _off_borders(sh, line, ppq)
        if len(line):
            line = line[~covered(line, cut_out(line, filled))]
        if len(line) and sh.get("union"):  # Overlaps cancel out OFF: only pieces mostly on the filled edge or beside it
            line = line[_mostly_on(line, rim)]
        if len(line):  # Spam / bands: over the fill only; else past it only beside a filled key.
            line = _within(line, filled if inside or wide else beside)
        parts.append(line)
    line = merged_rows(np.concatenate(parts))
    near = np.concatenate([line, shifted(line, -1), shifted(line, 1)])
    ks, ss, es = merged_by_key(filled)  # and each stretch's first / last tick, so a row never ends inside
    ends = np.column_stack([np.concatenate([ss, es - 1]), np.concatenate([ss + 1, es]), np.concatenate([ks, ks])])
    out = merged_rows(np.concatenate([line, cut_out(edge, near), cut_out(ends.astype(np.int64), line)]))
    if inside:
        return out
    body = cut_out(filled, out)
    cover = merged_rows(np.concatenate([filled, out]))
    bare = np.concatenate([cut_out(body, shifted(cover, -1)), cut_out(body, shifted(cover, 1))])
    return merged_rows(np.concatenate([out, bare])) if len(bare) else out


def own_lines(sh, ppq, colour=None):
    """Notes of the shape's own strokes (only one outline colour if given): (thin lines, Thickness bands)."""
    none = np.zeros((0, 3), np.int64)
    if sh.get("text"):
        return (merged_rows(np.asarray(outline_notes(sh, ppq), np.int64)[:, :3]), none) if colour in (None, 0) \
            else (none, none)
    own = [k for k, st in enumerate(sh["strokes"]) if role_of(st) is None
           and (colour is None or colour_of(st) == colour)]
    wide = [k for k in own if (sh["strokes"][k].get("thick") or 0) > THICK_MIN]
    thin = [k for k in own if k not in wide]
    got = [merged_rows(np.asarray(outline_notes(sh, ppq, ks), np.int64)[:, :3]) if ks else none
           for ks in (thin, wide)]
    return got[0], got[1]


def stroke_paints(sh, ppq, notes, inside=False):
    """Own strokes with an outline colour as [(colour, notes over or beside the filled notes)]; inside: over the fill
    only (user 2026-11-28)."""
    if sh.get("text") or "notes" in sh:
        return []
    cols = sorted({colour_of(st) for st in sh["strokes"] if role_of(st) is None} - {0})
    if not cols:
        return []
    filled = merged_rows(notes)
    room = filled if inside else merged_rows(np.concatenate([filled, shifted(filled, -1), shifted(filled, 1)]))
    out = []
    for c in cols:
        thin, band = own_lines(sh, ppq, c)
        got = merged_rows(np.concatenate([thin, band]))
        if len(got):
            out.append((c, _within(got, room)))
    return out


def _within(line, room):
    """The parts of the line pieces lying on what room covers."""
    return cut_out(line, cut_out(line, room))


def _off_borders(sh, line, ppq):
    """Drops line pieces lying mostly on a colour border (Outline between colours draws those)."""
    if not len(line) or not has_areas(sh):
        return line
    b = border_lines(sh, ppq)
    if not len(b):
        return line
    b = np.column_stack([b[:, 0] - 2, b[:, 1] + 2, b[:, 2]])
    return line[~_mostly_on(line, np.concatenate([b, shifted(b, -1), shifted(b, 1)]))]


def _mostly_on(line, others):
    """Which merged line pieces lie more than half on what the others cover."""
    off = cut_out(line, others)
    left = np.zeros(len(line), np.int64)  # ticks of each piece not on the others
    if len(off):
        ks, ss, es = merged_by_key(off)
        big = np.int64(1) << 40
        at = np.searchsorted(line[:, 2] * big + line[:, 0], ks * big + ss, "right") - 1
        np.add.at(left, at, es - ss)
    return 2 * left < line[:, 1] - line[:, 0]


def _spans_overlap(spans):
    """(start, end, key) rows -> True when two stretches on one key overlap."""
    if len(spans) < 2:
        return False
    s, e, k = spans[:, 0], spans[:, 1], spans[:, 2]
    same = k[1:] == k[:-1]
    if not np.all((k[1:] > k[:-1]) | (same & (s[1:] >= s[:-1]))):
        from files.speed import key_sort
        o = key_sort(np.ascontiguousarray(k), np.ascontiguousarray(s))
        s, e, k = s[o], e[o], k[o]
        same = k[1:] == k[:-1]
    return bool(np.any(same & (s[1:] < e[:-1])))


def cut_out(spans, others):
    """(start, end, key) rows -> the same, with the others' time on their key cut out."""
    import bisect
    ks, ss, es = merged_by_key(others)
    fast = compiled("cut_rows") if isinstance(spans, np.ndarray) and spans.dtype == np.int64 else None
    if fast is not None and spans.ndim == 2 and spans.shape[1] == 3 and not _spans_overlap(spans):
        # compiled loop: only for spans that don't overlap (room for the pieces; with overlaps the loop refuses and its
        # twin fails)
        out = np.empty((3, len(spans) + len(ks)), np.int64)
        c = np.ascontiguousarray
        m = fast.cut_rows(c(spans[:, 0]), c(spans[:, 1]), c(spans[:, 2]), c(ks, np.int64), c(ss, np.int64),
                          c(es, np.int64), out)
        return out[:, :m].T.copy()
    by_key, ends_of = {}, {}
    for k, s, e in zip(ks.tolist(), ss.tolist(), es.tolist()):
        by_key.setdefault(k, []).append((s, e))
        ends_of.setdefault(k, []).append(e)
    out = []
    for s, e, k in spans.tolist():
        row = by_key.get(k, ())
        # the others on a key are sorted and don't overlap: skip ahead to the first one that can reach s
        for j in range(bisect.bisect_right(ends_of[k], s) if row else 0, len(row)):
            os_, oe = row[j]
            if os_ >= e:
                break
            if oe <= s:
                continue
            if os_ > s:
                out.append((s, os_, k))
            s = max(s, oe)
            if s >= e:
                break
        if s < e:
            out.append((s, e, k))
    return np.asarray(out, np.int64).reshape(-1, 3)


# ---------------------------------------------------------------- pasted notes
# A custom shape can hold notes pasted from another program instead of a drawing.
# sh["notes"] = packed notes, sh["strokes"] = the box outline; a note's place is u = start / T along the box, v = (row +
# 0.5) / K across, so the box moves them. sh["own_vel"]: keep own velocities. Notes keep their track.

BOX_STROKE = {"kind": "poly", "pts": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]}
TRACKS = "t:"  # 32-bit numbers, with the track column
_unpacked = {}


WIDE = "w:"  # 64-bit numbers (notes past 2^31 ticks)
_I4 = np.iinfo(np.int32)


def pack_notes(rows):
    """(start, end, row, velocity, track) rows -> packed text (zlib, base64); 64-bit ("w:") only when a number needs
    it."""
    a = np.asarray(rows, np.int64)
    if a.size and (a.min() < _I4.min or a.max() > _I4.max):
        return WIDE + base64.b64encode(zlib.compress(a.astype("<i8").tobytes(), 1)).decode("ascii")
    return TRACKS + base64.b64encode(zlib.compress(a.astype("<i4").tobytes(), 1)).decode("ascii")


def forget_strokes(texts):
    """engine.forget_shapes' part for strokes and unpacked notes."""
    _POINTS.clear()
    _JSON.clear()
    _held[:] = [0, 0]
    for text in [t for t in list(_unpacked) if t not in texts]:
        _unpacked.pop(text, None)


def unpack_notes(text):
    """pack_notes' text -> (start, end, row, velocity, track) int64 rows."""
    got = _unpacked.get(text)
    if got is None:
        if len(_unpacked) > 20:
            _unpacked.clear()
        wide = text.startswith(WIDE)
        tracks = wide or text.startswith(TRACKS)
        got = np.frombuffer(unzip(base64.b64decode(text[len(TRACKS):] if tracks else text), key=text),
                            "<i8" if wide else "<i4")
        got = got.reshape(-1, 5 if tracks else 4).astype(np.int64)
        if not tracks:
            got = np.column_stack([got, np.zeros(len(got), np.int64)])
        got.flags.writeable = False
        _unpacked[text] = got
    return got


def check_notes(text):
    """text -> True if it is packed notes Spiderweb can use."""
    try:
        rows = unpack_notes(text)
    except (TypeError, ValueError, zlib.error):
        return False
    return (len(rows) > 0 and (rows[:, 0] >= 0).all() and (rows[:, 1] > rows[:, 0]).all() and (rows[:, 2] >= 0).all()
            and (rows[:, 2] <= 10 ** 4).all()  # keys past engine.KEYS_FAR = a changed file
            and (rows[:, 3] >= 1).all() and (rows[:, 3] <= 127).all() and (rows[:, 4] >= 0).all())


def notes_shape(notes, ppq, name):
    """(tick, gate, key, velocity, track) rows -> settings of a custom shape holding them."""
    t0, k0 = int(notes[:, 0].min()), int(notes[:, 2].min())
    rows = np.column_stack([notes[:, 0] - t0, notes[:, 0] - t0 + notes[:, 1], notes[:, 2] - k0, notes[:, 3],
                            notes[:, 4]])
    b0, b1 = t0 / ppq, (t0 + int(rows[:, 1].max())) / ppq
    vel = max(1, min(127, round(float(notes[:, 3].mean()))))
    return dict(kind="custom", name=name, strokes=[dict(BOX_STROKE)], fill="empty", notes=pack_notes(rows),
                own_vel=True, vel0=vel, vel1=vel, pts=box_frame(b0, k0 - 0.5, b1, k0 + 0.5 + int(rows[:, 2].max())))


def notes_resampled(sh):
    """sh -> True if its box is turned, slanted or not the notes' own height: then sampled like a picture (user
    2026-10-12: tilted notes must not leave gaps)."""
    if not frame_upright(sh["pts"]):
        return True
    rows = unpack_notes(sh["notes"])
    return abs(abs(sh["pts"][2][1] - sh["pts"][0][1]) - float(rows[:, 2].max() + 1)) > 1e-6


def block_shift(sh, ppq, rows=None):
    """pasted shape -> (ticks, keys) it was moved by, or None if turned, stretched or a picture."""
    if "picture" in sh:
        return None
    rows = unpack_notes(sh["notes"]) if rows is None else rows
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    t_all, k_all = float(rows[:, 1].max()), float(rows[:, 2].max() + 1)
    t0, k0 = b0 * ppq, p0 + 0.5
    if (up == 0 and vb == 0 and abs(ub * ppq - t_all) <= 1e-9 * t_all and abs(vp - k_all) <= 1e-9 * k_all
            and abs(t0 - round(t0)) <= 1e-9 and abs(k0 - round(k0)) <= 1e-9):
        return int(round(t0)), int(round(k0))
    return None


def block_notes(sh, ppq):
    """pasted shape -> its (start, end, pitch, velocity, track) notes where its box is now."""
    rows = unpack_notes(sh["notes"])
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    t_all, k_all = float(rows[:, 1].max()), float(rows[:, 2].max() + 1)
    if "picture" in sh:  # a picture's box = its whole grid
        t_all, k_all = (float(n) for n in sh["picture"]["grid"])
    else:  # only moved: a quick shift, same notes as the general way below
        got = block_shift(sh, ppq, rows)
        if got is not None:
            T0, K0 = got
            return np.column_stack([rows[:, 0] + T0, rows[:, 1] + T0, rows[:, 2] + K0, rows[:, 3], rows[:, 4]])
    fast = compiled("block_fill")
    if fast is not None and hasattr(fast, "block_notes"):  # compiled, notes on several cores; same notes
        got = fast.block_notes(rows, np.array([b0, p0, ub, up, vb, vp, t_all, k_all, ppq, ROW_EDGE], np.float64))
        if got is not None:
            return got
    v = (rows[:, 2] + 0.5) / k_all
    ends = []
    for u in (rows[:, 0] / t_all, rows[:, 1] / t_all):
        ends.append(np.column_stack([(b0 + u * ub + v * vb) * ppq, p0 + u * up + v * vp]))
    a, b = ends
    swap = (a[:, 0] > b[:, 0]) | ((a[:, 0] == b[:, 0]) & (a[:, 1] > b[:, 1]))  # each note's ends left to right
    a, b = np.where(swap[:, None], b, a), np.where(swap[:, None], a, b)
    n = len(rows)
    raw, per = parts_notes(np.stack([a, b], axis=1).reshape(-1, 2), np.arange(n) * 2, np.zeros(n, bool), counts=True)
    return np.column_stack([raw, np.repeat(rows[:, 3:5], per, axis=0)])


# chop code lives in custom_chop.py; imported last, after the helpers above
from notes import custom_chop as _chop  # noqa: E402
from notes.custom_chop import (chop, chop_count, chop_even, chop_grid, chop_keys, chop_outline, chop_rows,  # noqa: E402,F401
                               coloured_strokes, edge_gate, edge_inner, edge_loops, gate_ticks, grow_inward,
                               inner_ticks, inside_rows, keys_chopped, near_edge, outline_groups, outline_spam,
                               range_spans, set_key_top, spam_gate, span_of, stretch_of, stroke_groups, thicker,
                               with_band, _same)
