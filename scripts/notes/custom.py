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
from files.speed import compiled, key_rows
from files.unzip import unzip
from notes.arc import arc_k, arc_points, ellipse_bezier
from notes.areas import ALL_COLOURS, COLOURS, area_maps, area_map, inside_loops  # (areas coloured by hand)
from notes.faces import faces  # (what's filled when it isn't plain even-odd: fill_test)
from notes.gaterange import (RangeKeys, RangeRows, clean_range, halved, range_grid,  # (a spam gate going from one to
                             stretched)                                               # another)
from notes.bezier import sample
from notes.pattern import (baked_path, clean_pattern, clean_shape_formula, formed_path, formed_paths, has_formula,
                           moved_formulas)
from notes.polygon import MIXES, clean_corners, formed_sides
from notes.smooth import clean_level, smooth_path
from notes.pen import THICK_MIN, band_of, clean_pen, clean_thick, clean_ink, joined_rows, pen_k
from notes.paths import (ROW_EDGE, top_key, dedupe, keep_longest, line_notes, loop_from_left, parts_notes, pitch_of,
                         stop_point, stretch_ends)
from notes.hzbass import (HZ_DEFAULTS, KeyGrid, even_squares, heard_layers, left_edge, off_cents, own_channels,
                          shifted_hz, squares, threshold)  # (Hz bass: hzbass.py)
from notes.shrink import (SAMPLES, inner_lines, inner_rows, merge as shrink_merge, minus as shrink_minus,
                          near_lines as shrink_near, proportion as shrink_proportion,
                          segments as shrink_segments)  # (the outline gate's even band)
from notes import textfast
from notes.text import text_polys, threshold_spans

# Custom shapes: how the inside is filled, and the gate of "spam" in beats (1/64 = 60 ticks at PPQ 960).
# "outline_spam" = the outline's notes (like "empty") chopped into notes of the spam gate, the inside stays empty
FILLS = ("empty", "fill", "spam", "outline_spam")
SPAM_FILLS = ("spam", "outline_spam")  # the ones that use the gate and spam start
# Spam start: "auto" = each stretch of a key starts at its own left edge, "aligned" = every note sits on the
# gate grid counted from tick 0 (straight columns, lined up with bar lines and other shapes), "centred" = what
# doesn't fit a whole gate is shared between both ends (a peak comes out the same on both sides)
ALIGNS = ("auto", "aligned", "centred")
# Spam ends (what happens to the bit of a stretch that doesn't fit a whole gate), in the dropdown's order:
# "round" (the default for new shapes) = a whole gate if it's at least half a gate, else dropped (every stretch gets
# at least one gate); "keep" = kept as a shorter note; "drop" = dropped, but a stretch too short for even one gate
# stays one note as it is (shapes saved before Ends existed have no "ends" and load as "drop", so their notes stay);
# "min" = like "drop", but no note shorter than a quarter gate (it grows, centred); "stretch" = the gates in the
# stretch are stretched or squeezed so a whole number fits exactly (the spam start doesn't matter then)
ENDS = ("round", "keep", "drop", "min", "stretch")
CUSTOM_DEFAULTS = {"fill": "empty", "gate": 0.0625, "align": "auto", "ends": "round", "union": False,
                   "apart": False, "borders": False, "even": False}
# on / off settings a custom shape only has when they're on: "union" = where outlines overlap it's filled too (off:
# overlaps cancel out, even-odd); "apart" = Fill / Spam "Outline": the outline's notes on a channel of their own
# (with Multi channel), the inside's on another; "borders" = with "Outline" and areas coloured by hand (areas.py),
# where two colours meet is outline too (else only where the filled part ends)
# "even" = Even steps (even_on; PLAN.md "Even steps"): every key row steps by the same whole gates
CUSTOM_FLAGS = ("union", "apart", "borders", "even")
# "Colours" (any shape but pasted notes): sh["cycle"] = {"by", "n", "every"} (only when on) = the notes take turns
# over n channels (with Multi channel each turn gets a channel, so a colour, of its own). "step" = by the step the
# note starts on (spam: its gate columns; others: each start time in turn), "key" = by key (rows), "time" = by a
# note length from tick 0. every = how many steps / keys one channel lasts; for "time" [a, b] = a/b of a whole note
# (like the snap: 1/4 = a beat). "rows" (step / time only, "Each key row"): True = each part of a key row starts
# again at the first channel from its first note, "end" = counted back from its last note (row_restart).
# "shift" (step / time only, "Diagonal"): [s, m] = every m keys up from the shape's lowest, the turns start s
# channels later, so one channel makes slanted lines; missing = [0, 1] (none).
CYCLES = ("step", "key", "time")
CYCLE_MAX = 15  # (15 note colours; the Diagonal's shift stays within it)
CYCLE_ALL = 16  # (the most channels to take turns over: 16 with "Use channel 10", the panel's box allows it then)
# "New channels each Colours round" (the project's tick, app.all_notes): a shape made with a hidden "_rounds" gives
# each note's turn + ROUND x its round (0 = the shape's first time through its colours), render's rounds
ROUND = 1 << 32


def clean_cycle(c):
    """A saved sh["cycle"] -> a valid one, or None (off)."""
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
            if [s, m] != [0, 1]:  # (kept with any kind, like "rows"; By key ignores it)
                out["shift"] = [s, m]
        except (TypeError, ValueError):
            pass
    return out


def custom_settings(cd, patterns=True):
    """The fill settings a new custom shape gets from cd (the settings for new ones). Never Hz bass (user: new
    shapes start without it; the Hz bass tool adds its own, from cd["hz"]). patterns=False: no Nested / Tiles /
    Ripples either (text and the Hz bass tool can't use them)."""
    out = {k: cd[k] for k in ("fill", "gate", "align", "ends")}
    out.update({k: True for k in CUSTOM_FLAGS if cd.get(k)})
    for key in ("nested", "tiles", "ripples"):  # (Inside fill patterns; a new shape starts at its own middle)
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
# A custom shape is a drawing from the drawer: strokes in its own box, u = 0..1 left to right, v = 0..1 bottom to
# top. A stroke is {"kind": "poly", "pts": [[u, v], ...]}, {"kind": "curve", "pts": [anchor, handle, handle,
# anchor, ...]} (bezier.py; optional "sharp" / "sym" like the roll's Curve shape, "shape" / "pattern" formulas like its
# too: pattern.py, their k = how many u one v is where they look round), {"kind": "arc", "pts": [start,
# through, end], "k": ...} (arc.py; k = how many u one v is, for it to be round) or
# {"kind": "ellipse", "box": [u0, v0, u1, v1]}. A polygon's stroke (polygon.py) is a closed poly with "sides" and
# maybe a "shape" / "pattern" laid along each side.
# On the roll, sh["pts"] = three corners of that box: [u=0 v=0, u=1 v=0, u=0 v=1]. Moving, flipping and turning
# the shape just moves these three points, and the drawing follows.

ELLIPSE_STEPS = 360
CURVE_STEPS = 240
# A stroke's "role" (none = outline and fill: its notes, and it makes the inside like always): "edge" = outline
# only (its notes, but Fill / Spam don't see it: no hole, no gap closed, drawn over what's filled), "cut" = fill
# line (no notes of its own, and it doesn't change what's filled; it splits the inside into areas to colour)
ROLES = ("edge", "cut")


def role_of(st):
    return st.get("role") if st.get("role") in ROLES else None


def colour_of(st):
    """A stroke's outline colour (1 .. COLOURS, the same numbers as the areas': areas.py), 0 = the shape's own."""
    return st.get("colour", 0) if st.get("role") != "cut" else 0


CENTRE_KEYS = ("nested", "tiles", "ripples")  # (fills with centre points in "at", kept in the shape's box)


def shelve_patterns(t, keep=None):
    """Takes the Inside patterns (Nested / Tiles / Ripples) off t, all but keep; each one's settings go to
    t["patterns_kept"] and come back when it's picked again (unshelve; user 2026-10-18: a mouse wheel over Inside
    lost them). Centre points aren't kept (the box may change meanwhile): back in the middle. The kept dict is
    always a new one, so a copy of a shape can be shelved without touching the shape."""
    kept = dict(t.get("patterns_kept") or {})
    for key in CENTRE_KEYS:
        if key != keep and key in t:
            c = t.pop(key)
            if c:
                kept[key] = {k: v for k, v in c.items() if k != "at"}
    if kept:
        t["patterns_kept"] = kept


def unshelve(t, key):
    """The settings kept for pattern key on t (shelve_patterns), taken out of the kept ones; None = none kept."""
    kept = dict(t.get("patterns_kept") or {})
    c = kept.pop(key, None)
    t.pop("patterns_kept", None)
    if kept:
        t["patterns_kept"] = kept
    return c


def moved_at(c, fn):
    """Fill settings c with their centre points ("at": one [u, v], or Ripples' list of [u, v] / None) put through
    fn(u, v) -> (u, v)."""
    at = c.get("at")
    if not at:
        return c
    if isinstance(at[0], (int, float)):
        return dict(c, at=list(fn(*at)))
    return dict(c, at=[list(fn(*p)) if p else None for p in at])


def clean_of_at(c, out):
    """A saved Nested / Tiles fill's "of" (copies of another library shape: its own copy of the drawing) and "at"
    (the centre point, u, v in the shape's box) put into out when they're valid."""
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
                    if st.get("free"):  # drawn freehand: can be made perfect (smooth.py)
                        out[-1].update(free=True, smooth=clean_level(st.get("smooth", 0)), k=arc_k(st))
                        ink = clean_ink(st.get("ink"), len(pts))
                        if ink:  # (each point's width from the hand's speed: pen.py)
                            out[-1]["ink"] = ink
                    else:  # a line / polyline, or a polygon's (polygon.py: the shape / pattern on each side)
                        if st.get("sides"):
                            out[-1]["sides"] = True
                            corners = clean_corners(st.get("corners"), len(pts))  # (a twisted polygon's)
                            if corners:
                                out[-1]["corners"] = corners
                        clean_formulas(st, out[-1])
                if len(out) > n and not out[-1].get("sides"):  # a wide pen on any line stroke (pen.py; not a
                    if "thick" in st and clean_thick(st["thick"]) > THICK_MIN:  # polygon's sides)
                        out[-1]["thick"] = clean_thick(st["thick"])
                        if "pk" in st:  # (the pen's own zoom)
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
    """A drawer stroke's place in the drawer's layers list, from a file: {"name": its own name, "hidden": True,
    "lock": True, "group": its group's name} (each only when set), or None."""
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
    m = layer.get("mirror")  # (drawer Mirror: {"id": its linked strokes' number, "ways": "h" / "v" / "both", "at":
    try:  # the [u, v] mirrored across, "way": which copy}; edits on one are done mirrored on the others)
        at = [float(m["at"][0]), float(m["at"][1])]
        if isinstance(m["id"], int) and m["ways"] in ("h", "v", "both") and all(abs(c) < 1e6 for c in at):
            out["mirror"] = {"id": m["id"], "ways": m["ways"], "at": at}  # (abs < 1e6: no "nan" / "inf" either)
            if m.get("way") in ("", "h", "v", "hv"):
                out["mirror"]["way"] = m["way"]
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    return out or None


def clean_curve(st, pts):
    """A curve stroke from a file: its points, corners and symmetry checked."""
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
    """out (a stroke being read from a file) with st's shape / pattern formulas, checked (pattern.py)."""
    pat, form = clean_pattern(st.get("pattern")), clean_shape_formula(st.get("shape"))
    if pat:
        out["pattern"] = pat
    if form:
        out["shape"] = form
    if out.get("sides"):  # (a polygon's second pattern: polygon.py)
        pat2 = clean_pattern(st.get("pattern2"))
        if pat2:
            out["pattern" if not pat else "pattern2"] = pat2
            if pat and st.get("mix") in MIXES:
                out["mix"] = st["mix"]
    return out


def takes_formula(st):
    """The strokes that can have formulas (like the piano roll's lines, polylines, curves and arcs): not freehand
    ones or ellipses."""
    return st["kind"] in ("curve", "arc") or st["kind"] == "poly" and not st.get("free")


@functools.lru_cache(maxsize=512)
def ellipse_points(u0, v0, u1, v1):
    """An ellipse stroke's points (stroke_points), kept: a custom shape's lines are worked out at every mouse move
    while it's dragged."""
    cu, cv, ru, rv = (u0 + u1) / 2, (v0 + v1) / 2, (u1 - u0) / 2, (v1 - v0) / 2
    pts = [(cu - ru * math.cos(a), cv + rv * math.sin(a))
           for a in (2 * math.pi * i / ELLIPSE_STEPS for i in range(ELLIPSE_STEPS))]
    return tuple(pts + [pts[0]])


_POINTS = {}  # id(stroke) -> (the stroke, a copy of it, its points): curves / formulas worked out once while unchanged
POINTS_KEPT = 4096
POINTS_MOST = 2_000_000  # (points held in all; hunt 2026-11-26: the count alone let old copies pile up to ~1 GB)
_JSON = {}  # id(strokes list) -> (the list, a copy of it, its JSON): strokes_json
JSON_MOST = 16_000_000  # (characters held in all)
_held = [0, 0]  # points in _POINTS, characters in _JSON


def _remembers():
    """Only the window's own thread remembers (hunt 2026-11-26): background jobs and undo work on fresh copies that
    are never asked again, so remembering them only kept old shapes alive."""
    return threading.current_thread() is threading.main_thread()


def strokes_json(strokes):
    """json.dumps(strokes), remembered while the same list stays equal to a copy taken then (==, in C: much quicker
    than writing it out; cache keys ask it at every drag step and redraw, sample15: 31 formula strokes ~3 ms a time)."""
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
    except ValueError:  # (not plain data: not remembered)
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
    """A stroke as (u, v) points. An ellipse starts at its leftmost point and ends exactly where it started.
    Curves, arcs, made-perfect freehand and formula strokes are remembered while the stroke is the same (its own
    points: moving / turning the shape changes none; sample15: 31 formula curves worked out again at every drag step
    and redraw, ~12 ms a step): the same stroke object, equal to a copy taken then (==, in C)."""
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
    got = tuple(tuple(p) for p in _stroke_points(st))  # (points as tuples: shared by every caller, never changed)
    if not _remembers():
        return list(got)
    try:
        kept = marshal.loads(marshal.dumps(st))
    except ValueError:  # (not plain data: not remembered)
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
    if st.get("smooth"):  # a freehand stroke made perfect (its drawn points stay)
        return smooth_path(st["pts"], st["smooth"], st.get("k", 1.0))
    if st.get("sides") and has_formula(st):  # a polygon's sides, each with the shape / pattern (polygon.py)
        out = []
        for side in formed_sides(st):
            out += side[1:] if out else side
        return out
    if not st.get("free") and has_formula(st):  # a line / polyline: along all of it, round its corners
        return formed_path([tuple(p) for p in st["pts"]], st)
    return [tuple(p) for p in st["pts"]]


def plain_stroke(st):
    """The stroke without its formulas (the dashed origin path under them)."""
    return {key: v for key, v in st.items() if key not in ("shape", "pattern", "pattern2", "mix", "rev")}


def baked_stroke(st, modes, share=None):
    """Turn into plain curve: the stroke as it looks with its formulas, as a curve stroke without them (a line /
    polyline / arc becomes a curve; its role, colour and shape it came from stay). modes: the symmetric halves
    it may get; share: how closely it follows (pattern.baked_path; None = as usual)."""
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


MEET = 1e-6  # (join_paths: ends this close are one point)


def join_paths(paths):
    """Point lists that meet end to end become one list (e.g. a curve and a line closing it)."""
    def meet(a, b):
        return math.dist(a, b) < MEET

    done = [list(p) for p in paths if path_closed(p)]
    lines = {n: list(p) for n, p in enumerate(p for p in paths if not path_closed(p))}
    # Joined in the order the one-at-a-time way found them (the first line meeting another, the first one it meets,
    # then from the top again): ends kept in a grid of MEET cells, lines that meet one in a queue by number, only the
    # lines near a join looked at again (from the top every time was lines x lines per join: a sliced drawing's
    # 1,000 strokes ~19 s, speed hunt 2026-10-29; same joins: dev/scratch/join_paths_new.py)
    grid = {}  # (cell, which end) -> the numbers of the lines with that end there, SORTED (the first one meeting
    # found without looking at all: many ends in one spot, e.g. 700 spokes meeting in the middle, Deform Copies)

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
        """The lowest-numbered line (below best) other than n whose end (0 = start) meets p."""
        for c in cells(p):
            for m in grid.get((c, end), ()):
                if m >= best:
                    break
                if m != n and meet(p, lines[m][-end]):
                    best = m
                    break
        return best

    def partner(n):
        """The first line n meets (as n's turn checked them: its end on their start or end, its start on theirs)."""
        a = lines[n]
        best = first(n, a[-1], 0, math.inf)
        best = first(n, a[-1], 1, best)
        best = first(n, a[0], 0, best)
        return None if best == math.inf else best

    for n in lines:
        put(n, True)
    queue = [n for n in lines if partner(n) is not None]
    heapq.heapify(queue)
    # (lines go in the queue once, asked for their partner only at their turn: asking each one near a join at every
    # join was ends-in-one-spot cubed, ~75 s for 700 spokes meeting in the middle; Deform Copies, 2026-11-24)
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
        # (only lines near the joined line's two ends can find a NEW partner (it); the others can only lose one,
        # found at their turn: the joined spot itself isn't looked at again)
        again = {i}
        again.update(near(new[0]))
        again.update(near(new[-1]))
        for m in again:
            if m in lines and m not in queued:
                queued.add(m)
                heapq.heappush(queue, m)
    return done + [lines[n] for n in sorted(lines)]


def stroke_span(st):
    """A stroke's two ends [start, end], or None if it's closed (curves by their points: sampling is slow)."""
    if st["kind"] == "curve" and not has_formula(st):
        pts = st["pts"]
        closed = math.dist(pts[0], pts[-1]) < 1e-6
    else:
        pts = stroke_points(st)
        closed = path_closed(pts)
    return None if closed else [tuple(pts[0]), tuple(pts[-1])]


def open_paths(strokes):
    """The drawing's open outlines once touching strokes are joined: [[start, (joins), end]] in u, v. Each one
    is a gap in the outline (outline-only strokes and fill lines don't count: Fill / Spam don't close them). One
    whose ends both land on a line (another stroke's, or partway along its own) isn't (user: no red dots there)."""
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
    lo = np.minimum(seg[:, :2], seg[:, 2:]) - tol  # each segment's box, tol bigger (only those can be in reach)
    hi = np.maximum(seg[:, :2], seg[:, 2:]) + tol
    lox, loy, hix, hiy = (np.ascontiguousarray(a) for a in (lo[:, 0], lo[:, 1], hi[:, 0], hi[:, 1]))

    grid = _SegGrid(seg, tol) if len(paths) * len(seg) > GRID_FROM else None
    filed = {}  # (grid: strokes' first / last pieces filed by where their start / end is: looked up, not searched)
    if grid is not None:
        for k in np.flatnonzero(loose):
            for p, piece in ((starts[k], first[k]), (ends[k], first[k + 1] - 1)):
                filed.setdefault((math.floor(p[0] / 1e-8), math.floor(p[1] / 1e-8)), []).append((p, piece))

    def lands(end):  # (the segment a stroke's own end is on doesn't count)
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


GRID_FROM = 200_000  # (open ends x line pieces past this: open_paths looks only near each end, _SegGrid. Below it, the
#                      plain all-pieces check: many copied spokes (Deform's Copies) grew with the square, hunt 11-24)


class _SegGrid:
    """A drawing's line pieces ((m, 4) ax, ay, bx, by) cut into short bits filed in a grid, so the distance from a
    point to the nearest piece looks only at bits near it (the same answer as nearest_on over all of them)."""

    def __init__(self, seg, tol):
        a, b = seg[:, :2], seg[:, 2:]
        size = max(float(np.ptp(seg[:, [0, 2]])), float(np.ptp(seg[:, [1, 3]])), 1e-12)
        g = int(min(max(math.sqrt(len(seg)), 1), 256))
        bit = size / g  # (bits at most this long)
        n = np.maximum(np.ceil(np.hypot(*(b - a).T) / bit), 1).astype(np.int64)
        owner = np.repeat(np.arange(len(seg)), n)
        k = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        d = (b - a)[owner]
        t0, t1 = (k / n[owner])[:, None], ((k + 1) / n[owner])[:, None]
        p0, p1 = a[owner] + t0 * d, a[owner] + t1 * d
        p0[k == 0], p1[k == n[owner] - 1] = a[owner][k == 0], b[owner][k == n[owner] - 1]  # (ends exact)
        self.cell = bit / 2 + tol  # (a point within tol of a bit is this near its middle along each axis)
        self.lo = np.minimum(seg[:, :2], seg[:, 2:]).min(0)
        key = self._key((p0 + p1) / 2)
        order = np.argsort(key, kind="stable")
        self.keys, self.bits, self.owner = key[order], np.column_stack([p0, p1])[order], owner[order]

    def _key(self, p):
        c = np.floor((np.asarray(p, float) - self.lo) / self.cell).astype(np.int64)
        return c[..., 0] * 1_000_003 + c[..., 1]

    def near(self, p, own):
        """How far p is from the nearest piece not in own (pieces' places)."""
        cx, cy = np.floor((p - self.lo) / self.cell).astype(np.int64)
        want = np.array([(cx + i) * 1_000_003 + cy + j for i in (-1, 0, 1) for j in (-1, 0, 1)], np.int64)
        lo, hi = np.searchsorted(self.keys, want), np.searchsorted(self.keys, want, side="right")
        idx = np.concatenate([np.arange(s, e) for s, e in zip(lo, hi)]) if (hi > lo).any() else np.zeros(0, np.int64)
        if len(own) and len(idx):
            idx = idx[~np.isin(self.owner[idx], own)]
        return nearest_on(p, self.bits[idx], (1.0, 1.0))[0] if len(idx) else math.inf


class _BoxGrid:
    """Boxes (lox, loy, hix, hiy arrays) filed by the grid cells they cover, so the boxes that may hold a point are
    found without testing every one: at(p) = their places, in order (a superset; the caller tests them exactly, so
    the answer is the same as testing all). The boxes covering the most cells, past FILED per box in all, are
    always given instead (memory)."""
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

    def _cell(self, p):  # (monotonic in p: a point inside a box lands in a cell the box covers)
        return np.floor((p - self.lo) / self.cell).astype(np.int64)

    def at(self, p):
        cx, cy = self._cell(np.asarray(p, float))
        k = cx * 1_000_003 + cy
        s, e = np.searchsorted(self.keys, k), np.searchsorted(self.keys, k, side="right")
        return np.sort(np.concatenate([self.owner[s:e], self.wide]))  # (never both: no repeats)


def nearest_on(p, seg, scale):
    """How far p is from the nearest of these segments ((m, 4): ax, ay, bx, by), counted in scale units (x, y), and
    the spot there (None if there are none)."""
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
    """Every outline ends where it starts."""
    return any(not role_of(st) for st in strokes) and not open_paths(strokes)


def fillable(strokes):
    """Fill and Spam work (any drawing: gaps are closed with straight lines, see fill_plan)."""
    return bool(strokes)


# Gaps in the outline, for Fill / Spam (in beats / keys, not on screen, so zooming never changes the notes):
TOUCH_BEATS, TOUCH_KEYS = 1 / 64, 1.0  # loose ends at most this far apart count as touching (joined straight)
FLAT_KEYS, FLAT_BEATS = 0.5, 1 / 64  # an open part never further than this from its closing line is left unfilled
LAND_SHARE = 1e-4  # in the drawer (u, v): an end this share of the drawing's size from a line lands on it
# The drawing's box as the drawer sees it, for finding its areas: so big that ends count as touching or landing on
# a line only as near as the red dots go by (LAND_SHARE; a small box joined ends far apart, user)
DRAWN_FRAME = [[0.0, 0.0], [TOUCH_BEATS / LAND_SHARE, 0.0], [0.0, TOUCH_KEYS / LAND_SHARE]]
ON_LINE = 0.01  # placed: an end landing this close (in TOUCH_BEATS / TOUCH_KEYS) needs no line closing it
SAME_SIZE = 0.98  # two coloured areas this close in size count as equally big (row_done: they meet in the middle)
_plans = {}
_plan_chars = [0]  # (how much outline the remembered plans hold, roughly: their keys' length)
PLAN_CHARS = 20_000_000
_spans = {}  # inside_spans, remembered
_faces_of = {}  # shape_faces, remembered
_inner = {}  # inner_ticks, remembered
INNER_MOST = 4000


def _inner_room():
    """Room in _inner: past INNER_MOST the oldest half forgotten (100 kept, cleared whole, made 500 outline-gated
    shapes work it out again on each of an edit's 3 passes, speed hunt 2026-10-29)."""
    if len(_inner) > INNER_MOST:
        for k in list(_inner)[:len(_inner) // 2]:
            del _inner[k]


def near_ends(p, q):
    return abs(p[0] - q[0]) <= TOUCH_BEATS + 1e-9 and abs(p[1] - q[1]) <= TOUCH_KEYS + 1e-9


def close_gaps(opens, polys):
    """The nearest two loose ends that count as touching, joined, until there are none (a part whose own two ends
    touch is closed into polys). Ties: the earlier part first. The near pairs are found once, from a grid: looking
    at every pair again after each join took 132 s for 1000 dashes (audit). -> (the open parts left, closers)."""
    cell = TOUCH_BEATS + 1e-9, TOUCH_KEYS + 1e-9
    ends, grid = [], {}
    for a in opens:
        ends += [a[0], a[-1]]  # (end 2i: part i's start, 2i + 1: its end)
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
    pts = dict(enumerate(opens))  # each part left, by its place: a joined part takes the earlier one's
    first = {i: 2 * i for i in pts}
    last = {i: 2 * i + 1 for i in pts}
    owner = [e // 2 for e in range(len(ends))]  # (only asked for ends not used yet)
    used = [False] * len(ends)

    def order(e, f):  # (which of two touching pairs the old one-pair-at-a-time scan took first)
        i, j = owner[e], owner[f]
        if i == j:
            return None if len(pts[i]) < 3 else (i, i, 0, last[i], first[i])
        if i > j:
            e, f, i, j = f, e, j, i
        return i, j, (1 if e == last[i] else 3) + (f == last[j]), e, f

    closers, k = [], 0
    while k < len(near):  # (one group of equally near pairs at a time: the lowest order() first, again after each join)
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
        while heap:  # (a join changes only the pairs at the joined part's two ends: they're put in again, the old
            best = heapq.heappop(heap)  # entries skipped; looking through the whole group again after every join
            i, j, how, e, f = best      # made evenly spaced copies' ends quadratic: audit 2026-12-06)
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
    """The open path never gets further than half a key (up / down) or 1/64 beat (sideways) from the straight line
    between its ends: it has no inside worth filling (a straight line, a very gentle curve)."""
    a = np.asarray(path, float).reshape(-1, 2)
    (b0, p0), (b1, p1) = a[0], a[-1]
    db, dp = b1 - b0, p1 - p0
    for along, across, lim, d_along, d_across, s in ((0, 1, FLAT_KEYS, db, dp, b0), (1, 0, FLAT_BEATS, dp, db, p0)):
        if abs(d_along) < 1e-12:
            continue
        t = (a[:, along] - s) / d_along
        if ((t < -1e-9) | (t > 1 + 1e-9)).any():  # (it goes back past its ends)
            continue
        line = a[0, across] + t * d_across
        if (np.abs(a[:, across] - line) <= lim + 1e-9).all():
            return True
    return abs(db) < 1e-12 and abs(dp) < 1e-12


def fill_plan(sh):
    """How Fill / Spam see a custom shape's outline (beats / pitch), remembered:
    "polys": the closed loops that make the inside, "closers": the straight lines added to close gaps
    (loose ends that nearly touch are joined; every open part left is closed from its end back to its start),
    "flat": open parts too flat to have an inside (they just keep their outline notes), "attached": open parts
    whose ends both land on a line (another one's, or partway along their own; user): not closed, they're walls
    between areas and keep their outline notes (fill_test; an end landing near a line, not on it, gets a short
    closer to it)."""
    key = (strokes_json(sh["strokes"]), json.dumps(sh["pts"]))
    got = _plans.get(key)
    if got is not None:
        return got
    # (also by size: Nested copies of a drawing with many pieces are each a big new outline, every centre move)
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
    reach = np.array([TOUCH_BEATS, TOUCH_KEYS]) * (1 + 1e-9)  # (only segments whose box is this near can count)
    lox, loy = (np.minimum(seg[:, :2], seg[:, 2:]) - reach).T
    hix, hiy = (np.maximum(seg[:, :2], seg[:, 2:]) + reach).T
    # (past GRID_FROM only the pieces filed near each end are tested: every end against every piece made many open
    # lines quadratic, 4,000 hatch lines 1.1 s: audit 2026-12-06)
    grid = _BoxGrid(lox, loy, hix, hiy) if len(opens) * len(seg) > GRID_FROM else None
    flat, attached, n_closed = [], [], len(polys)
    for i, path in enumerate(opens):
        k = n_closed + i
        ends = []
        far = np.hypot(*((np.asarray(path, float) - path[0]) * scale).T) > 1 + 1e-9
        out0 = int(np.argmax(far)) if far.any() else len(path) - 1  # (the first point out of an end's reach)
        far = np.hypot(*((np.asarray(path, float) - path[-1]) * scale).T) > 1 + 1e-9
        out1 = len(path) - 1 - int(np.argmax(far[::-1])) if far.any() else -1
        # not its own line near that end, up to where it leaves the end's reach (user: a small U's end "landed" on its
        # own next short pieces, a big one's didn't); a line coming back to touch itself (a "6") still lands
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
    """The straight lines closing gaps in a custom shape's outline for Fill / Spam (drawn dashed)."""
    return [] if sh.get("text") else fill_plan(sh)["closers"]


def join_strokes(strokes):
    """Open lines that meet end to end become one line, so e.g. three lines drawn as a triangle make one
    closed triangle (only lines with the same role and outline colour, which they keep). Curves and circles stay as
    they are (they still count as joined, see strokes_closed), and so do lines with a formula and lines with a
    Thickness (joined, their pen was lost: hunt 2026-11-19, a library drawing came back thin)."""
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
    # (float noise in the frame dropped: a side meant for 103.5 at 103.5000000000001 gave the row above a stray
    # note, user; roll_custom.tidy keeps new ones clean)
    (b0, p0), (b1, p1), (b2, p2) = ([round(b, 9), round(p, 9)] for b, p in sh["pts"])
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    paths = [[(b0 + u * ub + v * vb, p0 + u * up + v * vp) for u, v in stroke_points(st)] for st in sh["strokes"]]
    lines = row_lines(sh)
    if lines is None:
        return paths
    lo, hi = lines
    la, lb, ha, hb, li, hi_in = lo - ROW_HOLD, lo + ROW_HOLD, hi - ROW_HOLD, hi + ROW_HOLD, lo + ROW_INSET, hi - ROW_INSET
    return [[(b, li if la < p < lb else hi_in if ha < p < hb else p) for b, p in path] for path in paths]  # (inline:
    # a call per point cost ~0.1 us more, 250,000 points of a patterned polygon)


ROW_INSET = 1e-4  # keys: an outline on a box's top / bottom line between keys is made this far inside it
ROW_HOLD = 0.02  # keys: outline points this near such a line are held on it (row_lines)


def row_lines(sh):
    """(bottom, top) of an upright custom shape box lying on the lines between keys (box shapes are drawn there:
    PLAN "Custom shapes on the lines between keys"), else None. Its outline points within ROW_HOLD of them are
    made a hair inside (custom_strokes): an outline lying on such a line, or wobbling round it (a pattern's flat
    stretches between spikes, Turn into plain curve's fitted curves, float noise after a turn) gave the row past
    it stray notes, or moved its notes between two keys. Old shapes with sides on key middles are made as before;
    points past the hold (spikes going out of the box) as they are."""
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
    """custom_strokes by role: {None: outline and fill, "edge": outline only, "cut": fill lines} (text: all None)."""
    paths = custom_strokes(sh)
    out = {None: [], "edge": [], "cut": []}
    if sh.get("text"):
        out[None] = paths
        return out
    for st, path in zip(sh["strokes"], paths):
        out[role_of(st)].append(path)
    return out


def box_frame(b0, p0, b1, p1):
    """The three corner points of a custom shape filling the box from (b0, p0) to (b1, p1)."""
    bl, bh, pl, ph = min(b0, b1), max(b0, b1), min(p0, p1), max(p0, p1)
    return [[bl, pl], [bh, pl], [bl, ph]]


def normalize_strokes(strokes):
    """Strokes stretched so the drawing fills the whole 0..1 box, and its width / height (None if flat)."""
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
                new["k"] = st.get("k", 1.0) * h / w  # still round when stretched back to the drawn proportions
            if "pk" in st and w > 1e-9 and h > 1e-9:  # (a wide pen's own, any line stroke: pen.pen_k)
                new["pk"] = st["pk"] * h / w
            if w > 1e-9 and h > 1e-9:
                moved_formulas(new, lambda u, v: (u / w, v / h))
            out.append(new)
    return out, (w / h if w > 1e-9 and h > 1e-9 else None)


def normalize_areas(strokes, areas):
    """Areas (areas.py) moved like normalize_strokes moves the strokes."""
    pts = [p for st in strokes for p in stroke_points(st)]
    if not pts or not areas:
        return []
    us, vs = [u for u, _ in pts], [v for _, v in pts]
    ul, vl = min(us), min(vs)
    w, h = max(us) - ul, max(vs) - vl
    return [[round((u - ul) / w, 6) if w > 1e-9 else 0.5, round((v - vl) / h, 6) if h > 1e-9 else 0.5, c]
            for u, v, c in areas]


# ---------------------------------------------------------------- live drawing (strokes drawn on the roll)
# With "Live shape" on, lines / curves / arcs / squares / circles drawn on the roll become strokes of one custom shape.
# A stroke drawn in beats / pitch is put into the shape's own box (u, v), then the box is fitted around the drawing.

def frame_to_bp(pts):
    """(u, v) -> (beat, pitch) for a custom shape's frame points."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    return lambda u, v: (b0 + u * ub + v * vb, p0 + u * up + v * vp)


def frame_to_uv(pts):
    """(beat, pitch) -> (u, v), or None if the box is flat."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    det = ub * vp - up * vb
    if abs(det) < 1e-12:
        return None
    return lambda b, p: (((b - b0) * vp - (p - p0) * vb) / det, (ub * (p - p0) - up * (b - b0)) / det)


def uv_k(pts, k):
    """How many u one v of a custom shape's box is on screen, when the screen shows k beats per key."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    lu, lv = math.hypot((b1 - b0) / k, p1 - p0), math.hypot((b2 - b0) / k, p2 - p0)
    return lv / lu if lu > 1e-12 and lv > 1e-12 else 1.0


def frame_upright(pts):
    """The box isn't turned (u runs along time, v along pitch), so an ellipse stays an ellipse in it."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    return abs(p1 - p0) < 1e-12 and abs(b2 - b0) < 1e-12


def map_stroke(st, fn, su=1.0, sv=1.0):
    """The stroke with every point moved by fn(u, v) -> (u, v). su, sv: how many times wider / taller that makes
    it (only for keeping arcs round and ellipse boxes the right way round)."""
    if st["kind"] == "ellipse":
        (a, b), (c, d) = fn(*st["box"][:2]), fn(*st["box"][2:])
        return dict(st, box=[min(a, c), min(b, d), max(a, c), max(b, d)])
    new = dict(st, pts=[list(fn(u, v)) for u, v in st["pts"]])
    if st["kind"] == "arc" or st.get("free"):  # (a freehand stroke's k works like an arc's)
        new["k"] = st.get("k", 1.0) * abs(su / sv)
    if "pk" in st:  # (a wide pen's own, any line stroke, the same way: pen.pen_k)
        new["pk"] = st["pk"] * abs(su / sv)
    moved_formulas(new, fn)  # (a curve's)
    return new


def refit(sh, song_beats=False):
    """Fit a custom shape's box around its drawing again (after a stroke was added or changed): the strokes go back
    to filling 0..1, the frame points move so nothing changes on the roll. A flat drawing keeps its box size that
    way and sits in the middle. A Hz bass's tones follow the box's left edge (user); song_beats: they stay on
    their beats in the song instead (Split)."""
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
        if sh.get("fit"):  # (a fitted box hugs the drawing as it is now)
            fit_upright(sh)
        return
    to_bp = frame_to_bp(sh["pts"])
    left = left_edge(sh)
    sh["pts"] = [list(to_bp(ul, vl)), list(to_bp(ul + w, vl)), list(to_bp(ul, vl + h))]
    if sh.get("hz") and song_beats:  # (its tones count from the box's left edge: they stay where they were)
        sh["hz"] = shifted_hz(sh["hz"], left - left_edge(sh))
    for st in sh["strokes"]:  # (each stroke stays the same dict: a formula window may be holding it)
        new = map_stroke(st, lambda u, v: ((u - ul) / w, (v - vl) / h), 1 / w, 1 / h)
        st.clear()
        st.update(new)
    if sh.get("areas"):
        sh["areas"] = [[(u - ul) / w, (v - vl) / h, c] for u, v, c in sh["areas"]]
    for key in CENTRE_KEYS:  # (Nested's / Tiles' / Ripples' centre points stay where they are on the roll)
        if sh.get(key):
            sh[key] = moved_at(sh[key], lambda u, v: ((u - ul) / w, (v - vl) / h))
    r = sh.get("round")
    if r:  # (still the view it was drawn in, like an arc's k: drawn_view)
        sh["round"] = r * h / w if isinstance(r, (int, float)) else [x * h / w for x in r]
    if sh.get("fit"):  # (a fitted box hugs the drawing as it is now)
        fit_upright(sh)


def stroke_ends(strokes):
    """Points other strokes can join onto: every polyline point, the ends of curves and arcs (with a formula: the
    ends it has then, as seen)."""
    out = []
    for st in strokes:
        if st["kind"] != "ellipse" and has_formula(st) and not st.get("sides"):  # (a polygon's corners stay)
            path = stroke_points(st)
            out += [list(path[0]), list(path[-1])]
        elif st["kind"] == "poly":
            out += st["pts"]
        elif st["kind"] in ("curve", "arc"):
            out += [st["pts"][0], st["pts"][-1]]
    return out


def bp_k(pts, k):
    """uv_k the other way round: the beats per key on screen at which one v of the box is k u (for a stroke's k
    taken out of the box). 1 if there's none."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    # uv_k = hypot(vb / K, vp) / hypot(ub / K, up) = k, solved for x = 1 / K²
    num, den = k * k * up * up - vp * vp, vb * vb - k * k * ub * ub
    x = num / den if abs(den) > 1e-18 else -1
    return 1 / math.sqrt(x) if x > 1e-18 else 1.0


def drawn_view(sh):
    """The view a custom shape was first drawn in, as shrink.py's (a, c): the outline gate shrinks it there (user:
    "first drawn proportion", at any angle: a circle shrinks into a smaller circle however it was turned, skewed or
    stretched since; zoomed differently it may look off, but it's right for the shape). sh["round"] = that view in
    its box: one v was `round` u, at right angles to it (or [m, n]: (u, v) -> (u + m v, n v), when a turned shape
    gave it to a new box: Turn into live shape). Like an arc stroke's k, so moving, stretching, flipping, turning
    and skewing the box carry it along; refit keeps it. Text: its letters' own box (em units, as typed). An older
    shape without it: its first arc / freehand stroke's k (the same thing), else None (as wide as it's tall,
    shrink.proportion). Scaled so one beat along time stays one beat (an upright box: a = 0, c = beats per key)."""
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
    # one beat and one key in the box (u, v), then in the view
    (eu, ev), (fu, fv) = (vp / det, -up / det), (-vb / det, ub / det)
    e, f = (eu + m * ev, n * ev), (fu + m * fv, n * fv)
    s2 = 1 / (e[0] * e[0] + e[1] * e[1])
    a, c = s2 * (e[0] * f[0] + e[1] * f[1]), s2 * abs(e[0] * f[1] - e[1] * f[0])
    return (round(a, 12), round(c, 12)) if c > 1e-15 else None


def stroke_bp(sh, k):
    """Stroke k of custom shape sh in beats / pitch (like a stroke drawn on the roll, for add_stroke): an ellipse
    in a turned box becomes a curve; an arc's / freehand stroke's k becomes beats per key."""
    st = sh["strokes"][k]
    to_bp = frame_to_bp(sh["pts"])
    if st["kind"] == "ellipse" and not frame_upright(sh["pts"]):
        st = dict({k: v for k, v in st.items() if k != "box"}, kind="curve", pts=ellipse_bezier(st["box"]))
    new = map_stroke(st, to_bp)
    if "k" in st:
        new["k"] = bp_k(sh["pts"], st["k"])
    if "pk" in st:  # (the pen's own, the same way: pen.pen_k)
        new["pk"] = bp_k(sh["pts"], st["pk"])
    return new


ADD_CELL = 1e-6  # (add_stroke's grid in the box's u / v: wider than its joining distance 1e-7)


def add_stroke(sh, st, at=None):
    """Put stroke st (drawn in beats / pitch: poly / curve points, or an ellipse box) into custom shape sh and fit its
    box around the drawing again. Its ends that land on another stroke's point are made exactly the same (so the
    outline counts as joined). at: its number (default: after the others). Returns the new stroke's number."""
    to_uv = frame_to_uv(sh["pts"])
    if st["kind"] == "ellipse" and not frame_upright(sh["pts"]):  # turned: an ellipse only fits as a curve
        st = dict({k: v for k, v in st.items() if k != "box"}, kind="curve", pts=ellipse_bezier(st["box"]))
    new = map_stroke(st, to_uv)
    if new.get("free") or new["kind"] == "arc":  # its k: beats per key on screen -> how many u one v is on screen
        new["k"] = uv_k(sh["pts"], st.get("k", 1.0))
    if "pk" in st:  # (a wide pen's own, any line stroke, the same way: pen.pen_k)
        new["pk"] = uv_k(sh["pts"], st["pk"])
    if new["kind"] != "ellipse":
        grid = {}  # (points filed by place: each new point looks only at its own cell and the 8 round it; a cell is
        for n, q in enumerate(stroke_ends(sh["strokes"])):  # wider than the joining distance, so the same point is
            grid.setdefault((math.floor(q[0] / ADD_CELL), math.floor(q[1] / ADD_CELL)), []).append((n, q))  # found)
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


JOIN_CELL = 1e-3  # (add_strokes' grid, in beats / keys: where to look for points to join onto)


def plain_poly(st):
    """A stroke whose points are all there is to it (no formula, freehand, polygon or curve): add_strokes can
    take it the quick way."""
    return st["kind"] == "poly" and not st.get("free") and not st.get("smooth") and not st.get("sides") \
        and not has_formula(st) and "pk" not in st  # (a wide pen's zoom goes through add_stroke)


def add_strokes(sh, strokes):
    """add_stroke for each of strokes in turn (Turn into live shape), with EXACTLY the same numbers: one by one,
    every add fitted every stroke before it again and searched all their points (4,000 lines ~56 s, speed hunt
    2026-10-29). Plain polylines into an empty plain shape: each fit is the same map of every point so far
    ((u - left) / width, (v - bottom) / height), so the maps are only listed, the lowest / highest point followed
    through them (they never change order), ends joined onto points found through a beats / keys grid and brought
    up to date map by map, and at the end every point goes through the maps it missed in the same order (NumPy:
    the same sums one by one). Anything else: add_stroke one by one. Check: dev/scratch/live_compare.py."""
    if sh["strokes"] or not all(plain_poly(st) for st in strokes) or any(
            sh.get(key) for key in ("hz", "areas", "fit") + CENTRE_KEYS):
        for st in strokes:
            add_stroke(sh, st)
        return
    bps = [[list(map(float, p)) for p in st["pts"]] for st in strokes]
    if bps:
        flat = [p for pts in bps for p in pts]
        reach = max(max(b for b, _ in flat) - min(b for b, _ in flat), max(p for _, p in flat) - min(p for _, p in flat))
        if reach * 1e-6 > JOIN_CELL:  # (the joining distance, 1e-7 of the box, could pass a grid cell)
            for st in strokes:
                add_stroke(sh, st)
            return
    maps = []  # (left, width, bottom, height) of each fit that moved the points
    made = []  # per stroke: its points in u, v as put in (after joining) + how many maps there were then
    low = high = None  # [u, v] lowest / highest of all points now
    grid = {}  # beats / keys cell -> [(order, stroke, point number)]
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
        for i, p in enumerate(pts):  # (add_stroke's joining: the nearest point of the strokes before, within 1e-7)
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
        # refit, as it does it: the box round every point (the old ones' lowest / highest followed through the maps)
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
    first = np.array([m for (pts, m) in made for _ in pts], np.int64)  # (never going down)
    for m, (ul, w, vl, h) in enumerate(maps):  # (map m reaches the points put in before it)
        e = int(np.searchsorted(first, m, "right"))
        at[:e, 0] = (at[:e, 0] - ul) / w
        at[:e, 1] = (at[:e, 1] - vl) / h
    rows = at.tolist()
    k = 0
    for st, n in zip(strokes, sizes):
        sh["strokes"].append(dict(st, pts=rows[k:k + n]))
        k += n


def new_live_shape(defaults, custom_defaults, k=None):
    """An empty custom shape to draw into (its box: 1 beat by 1 key at 0, fitted once something is drawn). k: beats
    per key on screen now (the view it's drawn in: drawn_view; in this box one v is k u), or a drawn_view (a, c)."""
    sh = dict(defaults, kind="custom", name=tr("custom.live_drawing"), strokes=[], **custom_settings(custom_defaults),
              pts=[[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    if isinstance(k, (tuple, list)):  # (this box = beats / keys, so the view is its "round" as it is)
        k = k[1] if abs(k[0]) < 1e-12 else [k[0], k[1]]
    if k:
        sh["round"] = k
    return sh


# Fit box to drawing: the drawing and its frame (sh["pts"]) stay exactly as they are, so nothing it makes can change
# (user: it must keep what the piano roll shows); sh["fit"] = the straight box round the drawing, as its three corners
# (u0v0, u1v0, u0v1) in the frame's own u / v. Every move / flip / turn / stretch of the frame carries it along; the
# box handles work on it and change the frame the same way (roll_custom.box_frame).

def box_pts(sh):
    """The box shown round a custom shape, as three corners like sh["pts"]: its frame, or the fitted box."""
    fit = sh.get("fit")
    if not fit:
        return sh["pts"]
    to_bp = frame_to_bp(sh["pts"])
    (b0, p0), (b1, p1), (b2, p2) = (to_bp(u, v) for u, v in fit)
    if abs(p1 - p0) < 1e-7:  # (a straight box counts as exactly straight, frame_upright / grid_aligned: rounding each
        p1 = p0              # corner on its own could leave them 1e-9 apart)
    if abs(b2 - b0) < 1e-7:
        b2 = b0
    return [[round(b, 9) + 0.0, round(p, 9) + 0.0] for b, p in ((b0, p0), (b1, p1), (b2, p2))]


def drawing_in_box(sh):
    """(strokes, areas, box) of a custom shape as its shown box holds them: as stored, or for a fitted box the drawing
    in that box's own u / v (lines and curves exactly; ellipses, arcs, freehand and formula strokes as the lines
    they make). Saving to the library uses it (user: saved as shown)."""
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
    """The frame's points in the shown box's own u / v (they stay the same while box and frame change together),
    or None without a fitted box."""
    to_uv = frame_to_uv(box_pts(sh)) if sh.get("fit") else None
    return [list(to_uv(*p)) for p in sh["pts"]] if to_uv else None


def frame_from_box(box, inside):
    """The frame for a shown box that changed (inside: frame_in_box from before the change)."""
    to_bp = frame_to_bp(box)
    return [list(to_bp(u, v)) for u, v in inside]


def can_fit_upright(sh):
    """Fit box to drawing works on it: a drawn custom shape (not text: its letters work from the box; not Hz bass:
    its keys and length follow the box) whose shown box is turned or skewed."""
    return (sh["kind"] == "custom" and bool(sh.get("strokes")) and not sh.get("text") and "picture" not in sh
            and not sh.get("hz") and not frame_upright(box_pts(sh)))


def fit_upright(sh):
    """The shown box made straight (along time and keys) round the drawing as it is now (sh["fit"]). False (nothing
    changed) when it can't be (no drawing, a flat frame)."""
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
    """(start, end, pitch) notes along every stroke of a custom shape (only: just these stroke numbers), like
    lines. Fill lines make none. paths: custom_strokes(sh) worked out already."""
    paths = custom_strokes(sh) if paths is None else paths
    if only is None and sh.get("text"):
        got = textfast.outline(paths, ppq)  # (a text's letters all at once: the same notes)
        if got is not None:
            return got
    ks = range(len(paths)) if only is None else only
    if not sh.get("text"):
        ks = [k for k in ks if role_of(sh["strokes"][k]) != "cut"]
        wide = [k for k in ks if (sh["strokes"][k].get("thick") or 0) > THICK_MIN]
        if wide:  # (strokes with a Thickness: their band's notes, pen.py; the others as lines)
            ks = [k for k in ks if k not in wide]
            got = [paths_outline(join_paths([paths[k] for k in ks]), ppq)] if ks else []
            bands = []
            for k in wide:
                st, a = sh["strokes"][k], np.asarray(paths[k], float).reshape(-1, 2)  # (in drawing order)
                bands.append(band_of(a * [ppq, 1], st, bp_k(sh["pts"], pen_k(st)), ppq, pen_k(st)))
            got.append(joined_rows(np.concatenate(bands)))  # (bands overlapping on a key = one note, like the
            return keep_longest(np.concatenate(got))  # roll's joined curve pieces: pen.shape_band)
    return paths_outline(join_paths([paths[k] for k in ks]), ppq)


def paths_outline(paths, ppq):
    """(start, end, pitch) notes along these (joined) paths, like lines."""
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
    """paths_outline's notes before keep_longest from the compiled loop (outline.rs: every path in one call), or
    None = the NumPy way above (its twin: the same notes in the same order)."""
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
    """The closed polygons' edges as arrays (x and y where each starts, x and y where it ends), without the level
    ones (row_spans works on these). loops: + a 5th array, each edge's polygon (rows_spans keeps a polygon's edges
    in one group: its dropped flat top / bottom no longer tells)."""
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
    """The row lo..hi cut at every level where an edge (from ya to yb, each one crossing the row) starts or ends
    inside it: between two neighbouring levels no corner lies, so every edge is a straight piece there and each pair
    of crossings is a trapezoid. -> (e, gap, y0, y1, mid): every edge (e = its place) with every gap between two
    levels it runs through, edge by edge (so in each gap they keep their order); the gap's levels and middle.
    No "does it cross the middle" test: two levels a hair apart have a middle equal to one of them, and the test
    then lost an edge there, so the rest of the row swapped inside and outside."""
    ys = np.concatenate([ya, yb])
    levels = np.unique(np.concatenate([[lo, hi], ys[(ys > lo) & (ys < hi)]]))
    first = np.searchsorted(levels, np.maximum(np.minimum(ya, yb), lo))
    n = np.searchsorted(levels, np.minimum(np.maximum(ya, yb), hi)) - first
    e = np.repeat(np.arange(len(ya)), n)
    gap = np.repeat(first, n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    y0, y1 = levels[gap], levels[gap + 1]
    return e, gap, y0, y1, (y0 + y1) / 2


def row_spans(polys, q, edges=None):
    """Time ranges (in beats) where the closed polygons' inside (even-odd, so holes stay empty) touches pitch
    row q anywhere between its bottom and top edge. edges: poly_edges(polys), when it's at hand (many rows)."""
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

    order = np.lexsort((x_at(mid), gap))  # in each gap from left to right (the same spot: in the edges' order)
    gap = gap[order]
    left, right = np.minimum(x_at(y0), x_at(y1))[order], np.maximum(x_at(y0), x_at(y1))[order]
    new = np.ones(len(gap), bool)
    new[1:] = gap[1:] != gap[:-1]
    at = np.arange(len(gap))
    rank = at - np.maximum.accumulate(np.where(new, at, 0))
    pair = np.flatnonzero((rank % 2 == 0) & np.append(~new[1:], False))  # the 1st with the 2nd, the 3rd with ...
    return merge_spans(left[pair], right[pair + 1])


def row_spans_all(polys, q0, q1):
    """{q: row_spans(polys, q)} for rows q0..q1 at once (rows without any left out): the same sums in the same
    order, so exactly the same beats (a funnel with 100 curves spent 0.65 s calling row_spans row by row)."""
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

    order = np.lexsort((x_at(mid), gap))  # in each gap from left to right (the same spot: in the edges' order)
    gap = gap[order]
    left, right = np.minimum(x_at(y0), x_at(y1))[order], np.maximum(x_at(y0), x_at(y1))[order]
    new = np.ones(len(gap), bool)
    new[1:] = gap[1:] != gap[:-1]
    at = np.arange(len(gap))
    rank = at - np.maximum.accumulate(np.where(new, at, 0))
    pair = np.flatnonzero((rank % 2 == 0) & np.append(~new[1:], False))  # the 1st with the 2nd, the 3rd with ...
    a, b, q = left[pair], right[pair + 1], lv_row[gap[pair]]
    o = np.argsort(q, kind="stable")
    a, b, q = a[o], b[o], q[o]
    cut = np.flatnonzero(np.r_[True, q[1:] != q[:-1], True])
    out = {}
    for i, j in zip(cut[:-1].tolist(), cut[1:].tolist()):
        out[int(q[i])] = [[float(a[i]), float(b[i])]] if j - i == 1 else merge_spans(a[i:j], b[i:j])
    return out


def rows_spans(edges, q0, q1, ppq, wind=False):
    """[(pitch, start tick, end tick)] of rows q0..q1: row_spans for every row at once (the same sums, so exactly
    the same notes; row by row was most of a Nested fill's time), in ticks like find_spans. wind: filled where the
    loops wind round at all (nonzero), not even-odd. edges: poly_edges(polys, loops=True) (without the 5th array
    every edge counts as one polygon: rows never split, the same notes, slower)."""
    xa, ya, xb, yb = edges[:4]
    none = []
    if q1 < q0 or not len(xa):
        return none
    c = np.ascontiguousarray
    lp = c(edges[4], np.int64) if len(edges) > 4 else np.zeros(len(xa), np.int64)
    fast = compiled("rows_fill")
    if fast is not None:  # (the same, as a compiled loop: each of 480 Nested / Ripples copies spent ~2 ms here)
        q, s, t = fast.rows_fill(c(xa, float), c(ya, float), c(xb, float), c(yb, float), lp, int(q0), int(q1),
                                 int(ppq), bool(wind))
        return list(zip(q.tolist(), s.tolist(), t.tolist()))
    got = _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, True)
    if isinstance(got, np.ndarray):  # (split rows whose crossings don't add up: those rows again unsplit)
        got = _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, True, got)
    if got is None or isinstance(got, np.ndarray):
        got = _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, False)
    return got


SLICES_MOST = 2_000_000  # (rows_spans' NumPy way: more edge x level entries than this = worked out in parts of
# levels, _rows_spans_parts: a jagged edge of 16,000 points in one row asked for 85 million at once, audit 2026-12-06)


class _ManyGaps(Exception):
    """rows_gaps with more entries than asked: what's needed to work it out in parts of gaps."""

    def __init__(self, e, first, n, levels, lv_row, cut=None):
        super().__init__()
        self.e, self.first, self.n, self.levels, self.lv_row, self.cut = e, first, n, levels, lv_row, cut


def _gap_entries(e, first, n, gaps):
    """rows_gaps' end: each entry's edge e for each of its gaps first..first + n - 1 -> (e, gap). gaps None = all;
    (g0, g1) = only gaps g0..g1 - 1."""
    if gaps is not None:
        f = np.maximum(first, gaps[0])
        n = np.maximum(np.minimum(first + n, gaps[1]) - f, 0)
        first = f
    e = np.repeat(e, n)
    return e, np.repeat(first, n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)


def _rows_spans(xa, ya, xb, yb, lp, q0, q1, ppq, wind, split, whole=None):
    """rows_spans' NumPy way; split: rows with ROWS_SPLIT_FROM edges or more (not the rows in whole) cut only at
    their own groups' corners (_row_groups, as the compiled rows_fill: a row of 2,400 squares cut every edge at every
    square's corners). -> the spans; or, when a split row's crossings don't add up (loops not closed), those rows
    (call again with them in whole); None when an unsplit row's don't (nonzero): call it with split off."""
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
    bottom, top = np.empty(int(gap.max()) + 1), np.empty(int(gap.max()) + 1)  # (each gap's heights)
    bottom[gap], top[gap] = y0, y1
    return _runs_spans(xa, ya, xb, yb, el, er, gs, ge, bottom[gs], top[ge], got[5], q0, q1, ppq)


def _rows_spans_parts(many, xa, ya, xb, yb, lp, q0, q1, ppq, wind, split, whole):
    """_rows_spans over parts of gaps of at most about SLICES_MOST entries each: each part's pairs joined into runs,
    the runs joined across the parts: the same pieces, never every edge at every level at once."""
    none = []
    nlev = len(many.levels)
    per = np.zeros(nlev + 1, np.int64)
    np.add.at(per, many.first, 1)
    np.add.at(per, many.first + many.n, -1)
    per = np.cumsum(per)[:nlev]
    decided = None
    if wind:  # (_gap_pairs' fallback, decided for all gaps at once: a gap whose count doesn't end at 0 = even-odd)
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
    """Runs (left edge, right edge, first gap, last gap) -> joined where one goes on in the next gap with the same two
    edges (in order by left edge, right edge, first gap)."""
    o = np.lexsort((gs, er, el))
    el, er, gs, ge = el[o], er[o], gs[o], ge[o]
    start = np.ones(len(gs), bool)
    start[1:] = (el[1:] != el[:-1]) | (er[1:] != er[:-1]) | (gs[1:] != ge[:-1] + 1)
    s = np.flatnonzero(start)
    t = np.r_[s[1:], len(gs)] - 1
    return el[s], er[s], gs[s], ge[t]


def _runs_spans(xa, ya, xb, yb, el, er, gs, ge, ys, ye, lv_row, q0, q1, ppq):
    """One piece per run (heights ys at its first gap's bottom, ye at its last gap's top), [min of the left edge's x
    at both ends, max of the right edge's] (fastloops._sweep's pieces) -> rows_merged."""

    def x_of(k, y):
        return xa[k] + (xb[k] - xa[k]) * (y - ya[k]) / (yb[k] - ya[k])
    l0, l1, r0, r1 = x_of(el, ys), x_of(el, ye), x_of(er, ys), x_of(er, ye)
    # (two lines lying exactly on each other: nothing between them, twin_pieces)
    keep = (np.abs(r0 - l0) > TWIN) | (np.abs(r1 - l1) > TWIN)
    a, b = np.minimum(l0, l1)[keep], np.maximum(r0, r1)[keep]
    return rows_merged(a, b, lv_row[gs][keep], q0, q1, ppq)


def _gap_pairs(xa, ya, xb, yb, got, wind, decided=None):
    """rows_gaps' items -> each gap's filled pairs (left edge, right edge, gap): even-odd 1st + 2nd, 3rd + 4th...;
    nonzero where the count leaves 0 and where it's back (all gaps' counts not ending at 0 = even-odd; decided = the
    caller's pick between the two for nonzero). Or _split_same's answer when a split row doesn't add up (None /
    those rows), True = no pairs."""
    e, gap, y0, y1, mid, lv_row = got[:6]
    cut_gap = got[6] if len(got) > 6 else None  # (split: which gaps lie in a split row)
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
    if wind:  # (each crossing's way up or down: in from where the count leaves 0, out where it's back at 0)
        d = np.sign(yb - ya)[order].astype(np.int64)
        run = np.cumsum(d)
        run -= (run - d)[first_at]
        was = run - d
        ins, outs = np.flatnonzero((was == 0) & (run != 0)), np.flatnonzero((was != 0) & (run == 0))
        # (always, for closed loops; else even-odd as a fallback)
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
    # (one piece per pair of edges for as long as it goes on: slices one after the other with the same left and right
    # edge joined, _joined_runs / _runs_spans: fastloops._sweep's pieces)
    eo = e[order]
    return eo[lft], eo[rgt], gap[lft]


ROWS_SPLIT_FROM = 64  # (rows_spans: a key row with this many edges or more is split into groups side by side, as
# fastloops.ROWS_SPLIT_FROM)


def _split_same(gap, new, ya, yb, cut_gap, gap_row, wind):
    """fastloops._split_same in NumPy (everything in each gap's left-to-right order): whether the crossings of every
    gap add up to outside (nonzero: every gap; else each gap of a split row has an even count) -> True, or the split
    rows where they don't (keys), or None when an unsplit row's don't. Edges crossing inside a gap are fine: each
    group is then filled as if it were alone in its row."""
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
    """fastloops._rows_fill_by's groups in NumPy: each (edge e, row) entry's group in its row (rows with fewer than
    ROWS_SPLIT_FROM edges or in whole: one), and which rows were split. A polygon's edges (lp) in the row always go
    together (its flat top / bottom, dropped, would leave its sides apart); polygons whose x room touches, chained."""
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
        ids, inv = np.unique(lp[k], return_inverse=True)  # (each polygon's x room in the row)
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
    """row_gaps for every row q0..q1 at once (rows_spans, walled_rows): (e, gap, y0, y1, mid, lv_row) with gap a
    place in one list of every row's levels (row by row) and lv_row[gap] its row, or None when no edge reaches a
    row. split (rows_spans; loops = each edge's polygon): a row with many edges (not a key in whole) as groups side
    by side, each with only its own corners as levels (_row_groups); then a 7th item: per level, whether it lies in
    a split row (_split_same checks those). crossings (rows_spans; always with split): also a level wherever two
    edges cross inside a row (_cross_levels). most: more (edge, gap) entries than this = _ManyGaps raised; gaps =
    (g0, g1): only those gaps' entries (_rows_spans_parts)."""
    mn, mx = np.minimum(ya, yb), np.maximum(ya, yb)

    def first_row(v, below):  # the first row q with v < q + 0.5 (below) / the last with v > q - 0.5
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
    # every edge with every row it reaches, row by row and in each row in the edges' order (as row_spans)
    e = np.repeat(np.arange(len(xa)), n)
    row = np.repeat(r0, n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    order = np.lexsort((e, row))
    e, row = e[order], row[order]
    if split:
        grp, cut = _row_groups(xa, ya, xb, yb, e, row, loops, whole)
        if cut.any():
            return _slot_gaps(xa, ya, xb, yb, e, row, grp, cut, mn, mx, most, gaps)
    # each row's levels: its bottom and top edge and every corner strictly between them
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
    off = np.searchsorted(lv_row, rows)  # (where each row's levels start)

    lo, hi = row - 0.5, row + 0.5

    def below(v):  # how many of its row's levels are under v (searchsorted in that row's levels)
        k = len(levels)
        allrow = np.concatenate([lv_row, row])
        allval = np.concatenate([levels, v])
        is_level = np.concatenate([np.ones(k, np.int64), np.zeros(len(v), np.int64)])
        o = np.lexsort((is_level, allval, allrow))  # (a query before levels equal to it: side "left")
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
    """fastloops._edge_x for many edges k at heights y."""
    with np.errstate(invalid="ignore", divide="ignore"):
        x = xa[k] + (xb[k] - xa[k]) * (y - ya[k]) / (yb[k] - ya[k])
    return np.where(y == ya[k], xa[k], np.where(y == yb[k], xb[k], x))


def _cross_levels(xa, ya, xb, yb, e, key, row):
    """fastloops._with_crossings' heights in NumPy: entries (edge e in row, grouped by key: a slot or a row, each
    key's entries together) -> (key, height) of every place where two edges of one key cross strictly inside their
    common part of the row. Only pairs whose x room in the row touches are asked (the same pairs as the loop)."""
    none = np.zeros(0, np.int64), np.zeros(0)
    if len(e) < 2:
        return none
    lo, hi = row - 0.5, row + 0.5
    ea, eb, xa_, xb_ = ya[e], yb[e], xa[e], xb[e]
    with np.errstate(invalid="ignore", divide="ignore"):  # (fastloops._x_room)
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
    # each one's last partner: how many of its key's rooms start at or before its own room's end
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
    """rows_gaps' end with split rows: each (row, group) a slot of its own whose levels are its row's bottom and top,
    its own edges' corners strictly between and where two of them cross (an unsplit row: every corner in it, as
    rows_gaps); the same numbering of gaps, slot after slot. -> rows_gaps' items + per level whether its row was
    split."""
    o = np.lexsort((e, grp, row))  # (in each slot the edges keep their order)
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

    def below(v):  # (rows_gaps' below, per slot)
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
    """Stretches a..b (beats) on rows q -> [(pitch, start tick, end tick)] merged per row like merge_spans, in
    ticks like find_spans (a bit under a tick only if the row has nothing else)."""
    if not len(a):
        return []
    # merge_spans row by row: the running end compared as ranks, so one row's ends never reach the next row
    order = np.lexsort((b, a, q))
    a, b, q = a[order], b[order], q[order]
    _, rk = np.unique(np.concatenate([a, b]), return_inverse=True)
    m = len(rk) + 1
    ka, kb = (q - q0) * m + rk[:len(a)], (q - q0) * m + rk[len(a):]
    new = np.ones(len(a), bool)
    new[1:] = (q[1:] != q[:-1]) | (ka[1:] > np.maximum.accumulate(kb)[:-1])
    at = np.flatnonzero(new)
    q, s, t = q[at], np.floor(a[at] * ppq + 0.5), np.floor(np.maximum.reduceat(b, at) * ppq + 0.5)
    # a bit under a tick only if the row has nothing else (find_spans)
    some = np.zeros(q1 - q0 + 1, bool)
    some[q[t > s] - q0] = True
    keep = (t > s) | ~some[q - q0]
    s, t = s[keep].astype(np.int64), t[keep].astype(np.int64)
    return list(zip(q[keep].tolist(), s.tolist(), np.maximum(t, s + 1).tolist()))


TWIN = 1e-9  # (beats: two lines this close at both ends of a slice are the same line)


def twin_pieces(x0, x1, pi):
    """Which pieces (from crossing pi to pi + 1 in a slice, x0 / x1 = each crossing line's x at the slice's bottom /
    top) lie between two lines lying exactly on each other: zero width all through the slice, nothing to fill (user
    2026-11-28: their middle spot sat ON the line, a toss-up; filled = a sliver as wide as the slope; with Overlaps
    cancel out, two identical lines cancel)."""
    return (np.abs(x0[pi + 1] - x0[pi]) <= TWIN) & (np.abs(x1[pi + 1] - x1[pi]) <= TWIN)


def walled_rows(edges, q0, q1, ppq, test):
    """find_spans' walled rows (fill_test = test, nothing coloured by hand) q0..q1 all at once: the same notes as
    row_pieces row by row (each piece asked at its middle spot, as fill_test reads it; filled neighbours meet where
    their line crosses the slice's middle, else a piece reaches as far as its line does), with one question for every
    row (row by row was most of the time: the user's shape with 128 Nested steps, 1.3 s a centre point move)."""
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
    pi = np.flatnonzero(~np.append(start[1:], True))  # pieces: from crossing i to i + 1 in the same slice
    if not len(pi):
        return []
    y = y0 + (y1 - y0) * 0.5  # (row_cut's first spot: the piece's middle)
    xy = x_at(y)[order]
    filled = np.asarray(test(xy[pi] + (xy[pi + 1] - xy[pi]) * 0.5, y[order][pi]), bool).reshape(-1)
    filled &= ~twin_pieces(x0, x1, pi)
    joined = np.zeros(len(pi), bool)
    joined[1:] = pi[1:] == pi[:-1] + 1  # (the piece before it is in the same slice)
    left_full = np.zeros(len(pi), bool)
    left_full[1:] = joined[1:] & filled[:-1]
    right_full = np.zeros(len(pi), bool)
    right_full[:-1] = joined[1:] & filled[1:]
    left = np.where(left_full, xm[pi], xl[pi])
    right = np.where(right_full, xm[pi + 1], xr[pi + 1])
    return rows_merged(left[filled], right[filled], lv_row[gap[pi]][filled], q0, q1, ppq)


def merge_spans(a, b):
    """Ranges from a[i] to b[i] -> [[start, end]] in order, the ones that touch or overlap made one."""
    if not len(a):
        return []
    order = np.lexsort((b, a))
    a, b = a[order], b[order]
    new = np.ones(len(a), bool)
    new[1:] = a[1:] > np.maximum.accumulate(b)[:-1]
    at = np.flatnonzero(new)
    return np.column_stack([a[at], np.maximum.reduceat(b, at)]).tolist()


def inside_spans(sh, ppq):
    """[(pitch, start tick, end tick)] for every stretch of every key inside the shape. Text: the nonzero rule and
    its threshold (text.py). Gaps in the outline are closed with straight lines (fill_plan). Remembered: a shape
    with many corners takes a while, and it's asked for again and again (note counts, every change of the gate)."""
    from notes.engine import text_unanchored
    from notes.text import strokes_token
    token = strokes_token(sh["strokes"])  # (a text's strokes: their fingerprint, not every point written out)
    tx = sh.get("text")  # (its anchor never changes the notes: setting it after a rebuild made them all again)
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
    if walled:  # (every piece of a row between two lines: filled as fill_test says)
        return walled_rows(poly_edges(polys), q0, q1, ppq, walled)
    if not tx:
        return rows_spans(poly_edges(polys, loops=True), q0, q1, ppq)
    out = []
    rows = None
    if tx:
        from notes import text as T
        if T.BATCH:  # (all keys' lines together: the same spans, notes/textfast.py)
            rows = textfast.threshold_rows(polys, q0, q1, tx["threshold"], T.SUB_ROWS)
    for q in range(q0, q1 + 1):
        row = [(math.floor(a * ppq + 0.5), math.floor(b * ppq + 0.5)) for a, b, *_ in (
            rows[q - q0] if rows is not None else
            threshold_spans(polys, q, tx["threshold"]))]
        # a bit under a tick only if the row has nothing else (like find_area_spans): two shapes sharing a stretch
        # of the same side made a column of 1-tick notes along it where they overlap
        some = any(e > s for s, e in row)
        out += [(q, s, max(e, s + 1)) for s, e in row if e > s or not some]
    return out


def carried_fill(sh):
    """What find_spans fills, kept in the shape's own box (u, v) for copies of it in other boxes (frame_spans; Nested:
    the lines and areas worked out once, not again for every copy): (walls in u, v, (union, faces) when fill_test
    decides, else None), or None when the box is flat. Not text."""
    walled = fill_test(sh)
    uv = [uv_points(sh["pts"], p) for p in (walls(sh) if walled else fill_plan(sh)["polys"])]
    fc = shape_faces(sh) if walled else None
    if any(p is None for p in uv) or walled and fc is None:
        return None
    return uv, (bool(sh.get("union")), fc) if walled else None


def frame_spans(carried, frame, ppq):
    """find_spans of the shape carried_fill was made from, its box moved to frame (moved / resized / turned)."""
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

    def test(x, y):  # (fill_test's, with the faces at hand)
        x, y = np.asarray(x, float), np.asarray(y, float)
        if not x.size:
            return np.zeros(len(x), bool)
        at = uv_points(frame, np.column_stack([x.reshape(len(x), -1)[:, 0], y.reshape(len(y), -1)[:, 0]]))
        if at is None:
            return np.zeros(len(x), bool)
        d = fc.depth_at(at[:, 0], at[:, 1])
        return d >= 1 if union else d % 2 == 1
    return walled_rows(edges, q0, q1, ppq, test)


# ---------------------------------------------------------------- areas coloured by hand (areas.py)

def has_areas(sh):
    """Fill / Spam with areas given a colour of their own or emptied (sh["areas"]; not text or pasted notes; Nested
    fills take their place)."""
    return (bool(sh.get("areas")) and sh.get("fill") in ("fill", "spam") and not sh.get("text") and "notes" not in sh
            and not has_nested(sh) and not has_tiles(sh) and not has_ripples(sh))


def even_kind(sh):
    """A shape that could take Even steps with another Inside fill (its tick shown, greyed until then;
    user 2026-11-17): a drawn custom shape, never text, pasted notes, pictures or a Hz bass."""
    return (sh.get("kind", "custom") == "custom" and not sh.get("text") and "notes" not in sh
            and "picture" not in sh and not sh.get("hz"))


def even_can(sh):
    """Even steps (sh["even"], PLAN.md "Even steps") can be used on sh: a shape whose notes have a gate =
    Spam, Outline spam, Nested with Spam notes (never text, pasted notes, pictures, Hz bass, Tiles / Ripples)."""
    return even_kind(sh) and sh.get("fill") in SPAM_FILLS and not sh.get("tiles") and not sh.get("ripples")


def even_on(sh):
    """Even steps ticked on a shape that can use it (kept but unused while it can't: back when it can)."""
    return bool(sh.get("even")) and even_can(sh)


def has_nested(sh):
    """Inside fill Nested (nested.py): Fill / Spam cut into steps, each a smaller copy of the shape (not text, pasted
    notes or Hz bass)."""
    return (bool(sh.get("nested")) and sh.get("fill") in ("fill", "spam") and not sh.get("text")
            and "notes" not in sh and not sh.get("hz"))


def has_tiles(sh):
    """Inside fill Tiles (tiles.py): Fill / Spam filled with another shape repeated like wallpaper (as has_nested;
    Nested wins if a shape somehow has both)."""
    return (bool(sh.get("tiles")) and sh.get("fill") in ("fill", "spam") and not sh.get("text")
            and "notes" not in sh and not sh.get("hz") and not sh.get("nested"))


def has_ripples(sh):
    """Inside fill Ripples (ripples.py): Fill / Spam filled with rings growing out from the shapes drawn inside the
    outline (as has_nested; Nested / Tiles win if a shape somehow has one too)."""
    return (bool(sh.get("ripples")) and sh.get("fill") in ("fill", "spam") and not sh.get("text")
            and "notes" not in sh and not sh.get("hz") and not sh.get("nested") and not sh.get("tiles"))


def has_pattern(sh):
    """A Nested, Tiles or Ripples fill: its notes coloured like areas (coloured_spans)."""
    return has_nested(sh) or has_tiles(sh) or has_ripples(sh)


def coloured_spans(sh, ppq):
    """(start, end, key, colour) of a shape with areas coloured by hand or a Nested / Tiles / Ripples fill, else
    None."""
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
    """(beat, pitch) points -> (u, v) array in the box of frame pts (None if the box is flat)."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    det = ub * vp - up * vb
    if abs(det) < 1e-12:
        return None
    a = np.asarray(path, float).reshape(-1, 2)
    db, dp = a[:, 0] - b0, a[:, 1] - p0
    return np.column_stack([(db * vp - dp * vb) / det, (ub * dp - up * db) / det])


def shape_areas(sh):
    """The AreaMap of a custom shape (its Fill / Spam loops and fill lines) in its own box's u, v, so it stays the
    same wherever the shape is put (None if the box is flat)."""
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
    """Every line that walls areas in for Fill / Spam (not fill lines: they don't change what's filled), in beats /
    keys: the loops, the lines ending on lines and the ones too flat to fill."""
    plan = fill_plan(sh)
    return plan["polys"] + plan["attached"] + plan["flat"]


def shape_faces(sh):
    """faces.Faces of walls(sh) in the shape's own box (u, v), so it stays the same wherever the shape is put (None
    if the box is flat). Remembered like fill_plan (fill_test asks for every key row)."""
    key = (json.dumps(sh["strokes"]), json.dumps(sh["pts"]))
    got = _faces_of.get(key, _faces_of)  # (read once: another thread may clear it; None is a value kept)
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
    """For each row of spots (u, v: (n, m) arrays, spread over one piece), the colour given by hand (spot_paint)
    most of them are in, as the exact areas say (as the drawer shows them: in a tip thinner than the cells, e.g.
    where a curve touches a line or many lines start at one point, the cells are on lines or in little pockets with
    no colour, user). sizes: also how big the area most of them are in is (row_done)."""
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
    """For each row of a ((n, m) ints): the value most of it holds. A tie: the one max(set(row), key=row.count)
    gives (worked out one row at a time; the rest all at once)."""
    a = np.asarray(a, np.int64).reshape(len(a), -1)
    if not a.size:
        return np.zeros(len(a), np.int64)
    out = a[:, 0].copy()
    mixed = np.flatnonzero((a != a[:, :1]).any(1))  # (most rows hold one value only)
    b = a[mixed]
    count = (b[:, :, None] == b[:, None, :]).sum(2)  # (how many of its row are like each one)
    top = count.max(1)
    out[mixed] = b[np.arange(len(b)), count.argmax(1)]
    tie = mixed[(count == top[:, None]).sum(1) != top]  # (two values as many times)
    for i in tie.tolist():
        row = a[i].tolist()
        out[i] = max(set(row), key=row.count)
    return out


def filled_uv(sh, u, v, fc=False):
    """fill_test for spots in the shape's box (u, v arrays). fc: shape_faces(sh) if already known."""
    fc = shape_faces(sh) if fc is False else fc
    if fc is None:
        return np.zeros(np.size(u), bool)
    d = fc.depth_at(u, v)
    return d >= 1 if sh.get("union") else d % 2 == 1


def plain_union(sh, plan):
    """Overlaps cancel out off changes nothing here: every line is part of a loop and no area is inside more than
    one (faces' depth never above 1), so it's the plain even-odd fill, made the quick way (the walled way, a key row
    at a time: the user's square with 128 Nested steps took 1.3 s a centre point move, 2026-11-16)."""
    if plan["attached"] or plan["flat"]:
        return False
    fc = shape_faces(sh)
    return fc is not None and fc.depth is not None and len(fc.depth) > 0 and int(fc.depth.max()) <= 1


def fill_test(sh):
    """What Fill / Spam fill, when it isn't the plain even-odd of fill_plan's loops: test(x, y) = for each row of
    spots in beats / keys ((n, m) arrays spread over one piece of a key row; the first one, its middle, decides)
    whether it's filled. Overlaps cancel out off: every area closed in (user: overlaps and holes too, also where ONE
    line crosses itself). On: areas an odd number of lines in (faces.py; the same as even-odd, but a line ending on
    lines leaves both sides as they were, user). None: plain even-odd (text, or every line part of a loop)."""
    if sh.get("text"):
        return None
    plan = fill_plan(sh)
    if not (sh.get("union") or plan["attached"] or plan["flat"]):
        return None
    if sh.get("union") and plain_union(sh, plan):
        return None
    frame = sh["pts"]
    known = []  # (shape_faces, found at the first question: asked for every key row)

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
    test.mode = "union" if sh.get("union") else "odd"  # (remembered results differ: shrink.field)
    return test


def as_normal(x, y):
    """row_pieces' colour when nothing is coloured: every piece filled as normal."""
    return np.full(len(x), -1, np.int64)


def carry_areas(old, new):
    """new["areas"] after the lines moved (old: the shape before, its areas in the same order): each area's colour
    stays with the area it was in. Each new area is paired with the old one most of it came from (surest first,
    each used once; works for a big jump too, where overlap alone would hand a squeezed area's colour to the
    neighbour that took most of it), so an area squeezed past its colour's spot keeps the colour (the spot moves
    into it). A colour whose area found no pair (merged into another for now) keeps its spot, so it comes back when
    the areas part again; paired ones go after those, so they win the merged area. Returns the new areas list."""
    areas = new.get("areas") or []
    a0, a1 = (shape_areas(old), shape_areas(new)) if areas else (None, None)
    if a0 is None or a1 is None:
        return areas

    def grid(m):  # every fourth cell's middle, in the map's u, v
        ys, xs = np.mgrid[0:m.h:4, 0:m.w:4]
        return (np.column_stack([xs.ravel(), ys.ravel()]) + 0.5) / m.k + m.lo

    def moved(uv, src, dst):  # u, v in shape src's box -> in dst's (through beats / keys)
        (b0, p0), (b1, p1), (b2, p2) = src
        u, v = uv[:, 0], uv[:, 1]
        return uv_points(dst, np.column_stack([b0 + u * (b1 - b0) + v * (b2 - b0), p0 + u * (p1 - p0) + v * (p2 - p0)]))

    g0, g1 = grid(a0), grid(a1)
    at1 = np.concatenate([moved(g0, old["pts"], new["pts"]), g1])  # (the spots, in the new box)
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
    share = both[pairs] / size1[j]  # (how much of the new area came from the old one)
    match, taken = {}, set()
    for k in np.argsort(-share, kind="stable"):
        if i[k] not in match and j[k] not in taken:
            match[int(i[k])] = int(j[k])
            taken.add(int(j[k]))
    old_labs = a0.at(*np.asarray([a[:2] for a in old["areas"]], float).reshape(-1, 2).T)
    new_labs = a1.at(*np.asarray([a[:2] for a in areas], float).reshape(-1, 2).T)
    source = both.reshape(a0.count, n1).argmax(0)  # (the old area most of each new one came from)
    lost, out = [], []
    for a, lab0, lab1 in zip(areas, old_labs.tolist(), new_labs.tolist()):
        to = match.get(lab0) if lab0 >= 0 else None
        if to is None:
            lost.append(a)
        elif to == lab1 or lab1 >= 0 and lab1 not in taken and source[lab1] == lab0:  # (or: a piece of its area)
            out.append(a)
        else:  # into its area: the spot there nearest the middle of it
            pts = at1[l1 == to]
            mid = np.median(pts, axis=0)
            best = pts[np.argmin(np.hypot(*(pts - mid).T))]
            out.append([round(float(best[0]), 6), round(float(best[1]), 6), a[2]])
    return lost + out


def settled_areas(old, new):
    """new["areas"] after lines were drawn, erased or changed in one go (not dragged: carry_areas): each colour goes
    to the new area most of its old area became, so a new line splitting a coloured area leaves the colour on the
    bigger part and the new part starts as normal (user). A colour whose area is gone (its lines erased, or merged
    into another coloured area that kept more of it) is forgotten: it doesn't come back on lines drawn there later
    (user). old: the shape before, its areas in the same order. Returns the new areas list."""
    areas = new.get("areas") or []
    a0, a1 = (shape_areas(old), shape_areas(new)) if areas else (None, None)
    if a0 is None or a1 is None:
        return areas
    ys, xs = np.mgrid[0:a1.h:2, 0:a1.w:2]  # (every other cell of the new map, in u, v)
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
    best = {}  # new area -> (how much of the old area went there, which spot)
    for i, lab in enumerate(labs):
        if lab < 0:  # (no free cell by it: left as it is)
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
        here = pts[l1 == to]  # (into its area: the spot there nearest the middle of it)
        mid = np.median(here, axis=0)
        spot = here[np.argmin(np.hypot(*(here - mid).T))]
        out.append([round(float(spot[0]), 6), round(float(spot[1]), 6), a[2]])
    return out


def split_areas(old, piece):
    """piece["areas"] for a piece cut off old (Slice: its strokes still in old's box, before refit): every area of the
    piece takes the colour of the old area most of it came from, its spot moved into it when it isn't there, so both
    halves keep the colours (user). An old area holding more spots: the last one in this piece's area, else the last
    one (the one that showed). Returns the areas list."""
    spots = old.get("areas") or []
    a0, a1 = (shape_areas(old), shape_areas(piece)) if spots else (None, None)
    if a0 is None or a1 is None:
        return []
    ys, xs = np.mgrid[0:a1.h:2, 0:a1.w:2]  # (every other cell of the piece's map, in u, v)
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
        here = pts[l1 == j]  # (into its area: the spot there nearest the middle of it)
        mid = np.median(here, axis=0)
        spot = here[np.argmin(np.hypot(*(here - mid).T))]
        out.append([round(float(spot[0]), 6), round(float(spot[1]), 6), a[2]])
    return out


def carried_spots(strokes, idx, areas, frame):
    """For each coloured area's spot: whether it goes along when strokes idx are flipped / turned (all of them: the
    whole drawing). It does when those strokes close its area in more tightly than the others do (a bar turned
    inside a box: the bar's colour, not the box's). frame: the strokes' box (pts)."""
    if len(idx) == len(strokes) or not areas:
        return [len(idx) == len(strokes)] * len(areas)
    u, v = [a[0] for a in areas], [a[1] for a in areas]

    def sizes(some):  # how big the area each spot is in is (u x v), with these strokes only (outside: inf)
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
    """The lines that split areas without closing a loop, in beats / keys: fill lines, and outline lines too flat to
    fill (fill_plan "flat": a box's side touching the rest only partway along its lines, user, was no wall)."""
    return role_paths(sh)["cut"] + fill_plan(sh)["flat"]


def area_spans(sh, ppq):
    """has_areas shapes: (start, end, key, colour) ticks of every stretch filled, colour 0 = the shape's own.
    Remembered like inside_spans."""
    key = ("areas", json.dumps([sh["strokes"], sh["pts"], sh["areas"]]), bool(sh.get("union")), ppq)
    got = _spans.get(key)
    if got is None:
        if len(_spans) > 100:
            _spans.clear()
        got = _spans[key] = find_area_spans(sh, ppq)
        got.flags.writeable = False
    return got


def area_paint(sh, amap):
    """Each area's colour as given by hand (-1: as normal, 0: empty, k: colour k); one more at the end for walls.
    The area around the drawing never takes one (a coloured area whose lines were erased: its spot is out there,
    and coloured the gaps between the drawing's parts)."""
    paint = np.full(amap.count + 1, -1, np.int64)
    seeds = np.asarray([a[:2] for a in sh["areas"]], float).reshape(-1, 2)
    out = amap.outside()
    for lab, a in zip(amap.at(seeds[:, 0], seeds[:, 1]).tolist(), sh["areas"]):
        if lab >= 0 and lab != out:
            paint[lab] = a[2]
    return paint


def spot_paint(sh, u, v):
    """The colour given by hand at each spot (u, v arrays in the shape's box), as the drawer shows the areas (-1: as
    normal, 0: empty, k: colour k). Placed, ends up to TOUCH_BEATS / TOUCH_KEYS apart count as touching, so a small
    shape can have walls the drawer doesn't show (it goes by LAND_SHARE): every part keeps the colour clicked in the
    drawer (user). What's filled as normal stays as the placed shape's lines say."""
    drawn = shape_areas({"strokes": sh["strokes"], "pts": DRAWN_FRAME})
    if drawn is None:
        return np.full(len(u), -1, np.int64)
    return area_paint(sh, drawn)[drawn.fine_at(u, v)]


def spot_state(sh, amap, u, v, exact=True):
    """At each spot (u, v arrays in the shape's box): (filled, colour) as Fill / Spam make it, colour 0 = the shape's
    own. The colours as the drawer shows them (spot_paint), what's filled as normal by the placed shape's areas
    (amap; exact: as faces.py finds them, else the map's cells, walls: not filled)."""
    lab = amap.fine_at(u, v) if exact else amap.at(u, v)
    paint = spot_paint(sh, u, v)
    filled = np.where(paint >= 0, paint > 0, np.append(areas_filled(sh, amap), False)[lab]) & (lab >= 0)
    return filled, np.where(filled & (paint > 0), paint, 0)


def areas_filled(sh, amap):
    """Which areas of AreaMap amap Fill / Spam fill as normal (nothing coloured)."""
    return filled_spots(sh, amap.spots[:, 0], amap.spots[:, 1])


def filled_spots(sh, u, v):
    """Which spots (u, v arrays, in the shape's box) Fill / Spam fill as normal (nothing coloured)."""
    if fill_test(sh):
        return filled_uv(sh, u, v)
    loops = [uv_points(sh["pts"], p) for p in fill_plan(sh)["polys"]]
    return inside_loops(u, v, loops)


def area_lines(sh):
    """Every line of a custom shape that cuts areas (Fill / Spam loops, lines ending on lines and fill lines), (ax,
    ay, bx, by) in beats / keys."""
    return shrink_segments(fill_plan(sh)["polys"] + fill_plan(sh)["attached"] + area_cuts(sh))


def area_edges(sh, amap, borders_only=False):
    """The lines with a filled area on one side only ("Outline between colours": or two colours meeting), as
    (ax, ay, bx, by) in beats / keys: where the outline gate's band grows in from. borders_only: just the lines
    with two different colours on their sides."""
    seg = area_lines(sh)
    if not len(seg):
        return seg
    a, b = uv_points(sh["pts"], seg[:, :2]), uv_points(sh["pts"], seg[:, 2:])
    # long lines cut into pieces a few map cells long, each looked at on its own: what's beside a line changes
    # where other lines cross it (one looked at in its middle only grew the band along all of it, user)
    cells = np.hypot(*((b - a) * amap.k).T)
    n = np.maximum(1, np.ceil(cells / 4).astype(np.int64))
    i = np.repeat(np.arange(len(seg)), n)
    t0 = (np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(n, n)
    t1 = t0 + 1 / np.repeat(n, n)
    seg = np.column_stack([seg[i, :2] + (seg[i, 2:] - seg[i, :2]) * t0[:, None],
                           seg[i, :2] + (seg[i, 2:] - seg[i, :2]) * t1[:, None]])
    a, b = a[i] + (b[i] - a[i]) * t0[:, None], a[i] + (b[i] - a[i]) * t1[:, None]
    d = (b - a) * amap.k  # (in map cells)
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
    # pieces kept one after another on the same line: one piece again (fewer for the band's distances: quicker)
    new = np.ones(len(keep), bool)
    new[1:] = (i[keep][1:] != i[keep][:-1]) | (keep[1:] != keep[:-1] + 1)
    first = keep[new]
    last = keep[np.append(np.flatnonzero(new)[1:] - 1, len(keep) - 1)]
    return np.column_stack([seg[first, :2], seg[last, 2:]])


def area_inner_lines(sh, ppq, g, keys):
    """What's filled (areas.py) shrunk by g ticks from area_edges, on SAMPLES lines across each of these keys:
    (heights, [[(start, end)] in beats] per line)."""
    ys, on, edges, view = area_filled_lines(sh, tuple(keys))
    if edges is None:
        return ys, [[] for _ in ys]
    near = shrink_near(edges, ys, g / ppq, view)
    return ys, [shrink_merge(shrink_minus(spans, cut)) for spans, cut in zip(on, near)]


def area_filled_lines(sh, keys):
    """What the areas fill on SAMPLES lines across each of these keys ([(start, end)] in beats per line), with the
    heights, area_edges and the view to shrink in (drawn_view, else shrink.proportion). Remembered: the same for
    every outline gate tried (working it out was most of a gate step's time)."""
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
    # (every line's pieces asked at once; exact: a piece thinner than a cell is no free cell)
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
    """inner_ticks for coloured areas: what's filled (areas.py) shrunk by g ticks from area_edges."""
    _, per = area_inner_lines(sh, ppq, g, keys)
    out = []
    for n, q in enumerate(keys):
        got = [p for spans in per[n * SAMPLES:(n + 1) * SAMPLES] for p in spans]
        row = []
        for a, b in shrink_merge(got):
            s, e = math.floor(a * ppq + 0.5), math.floor(b * ppq + 0.5)
            if e <= s:
                continue
            # a gap narrower than the gate closed: at a sloping colour border (filled on both sides) the row's lines
            # each leave their gap somewhere else, and what was left between them made 1-tick slivers (user)
            if row and s - row[-1][1] < g:
                row[-1] = (row[-1][0], max(row[-1][1], e), q)
            else:
                row.append((s, e, q))
        out += row
    return np.asarray(out, np.int64).reshape(-1, 3)


def outline_of_lines(ys, per, gap):
    """The outline of what's on these lines (heights ys going up, [(start, end)] on each), joining each end to the
    matching end on the next line: straight pieces (b0, k0, b1, k1, bi, ki), (bi, ki) a spot on the inner side.
    Gaps narrower than gap are closed first."""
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
    e = dy * 0.25  # (how far the inner side's spot is from a piece)
    segs = []
    lines = [(ys[0] - dy, [])] + list(zip(ys, per)) + [(ys[-1] + dy, [])]
    for (y0, below), (y1, above) in zip(lines, lines[1:]):
        over_b = [[i for i, q in enumerate(above) if q[0] < p[1] and q[1] > p[0]] for p in below]
        over_a = [[i for i, p in enumerate(below) if q[0] < p[1] and q[1] > p[0]] for q in above]
        for i, (a, b) in enumerate(below):
            o = over_b[i]
            if not o:  # (ends between the lines: across at the lower one)
                segs.append((a, y0, b, y0, (a + b) / 2, y0 - e))
                continue
            first, last = above[o[0]], above[o[-1]]
            if over_a[o[0]][0] == i:
                segs.append((a, y0, first[0], y1, (a + first[0]) / 2 + e, (y0 + y1) / 2))
            if over_a[o[-1]][-1] == i:
                segs.append((b, y0, last[1], y1, (b + last[1]) / 2 - e, (y0 + y1) / 2))
            for q0, q1 in zip(o, o[1:]):  # (a gap opening above it)
                x0, x1 = above[q0][1], above[q1][0]
                segs.append((x0, y1, x1, y1, (x0 + x1) / 2, y1 - e))
        for i, (a, b) in enumerate(above):
            o = over_a[i]
            if not o:  # (starts between the lines: across at the upper one)
                segs.append((a, y1, b, y1, (a + b) / 2, y1 + e))
                continue
            for p0, p1 in zip(o, o[1:]):  # (a gap closing above it)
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
    if not parts:  # (only one-point lines left, from a file: nothing coloured to fill)
        return none
    a = np.concatenate([p[:-1] for p, _ in parts])
    b = np.concatenate([p[1:] for p, _ in parts])
    lid = np.concatenate([np.full(len(p) - 1, i) for p, i in parts])
    keep = a[:, 1] != b[:, 1]
    edges = (a[keep, 0], a[keep, 1], b[keep, 0], b[keep, 1], lid[keep])
    frame = sh["pts"]

    def colour(x, y, sizes=False):  # (pieces, spots) spots inside each piece -> its colour: the one most are in
        uv = uv_points(frame, np.column_stack([x.ravel(), y.ravel()]))
        return spot_colour(sh, uv[:, 0].reshape(x.shape), uv[:, 1].reshape(x.shape), sizes)

    walled = fill_test(sh)
    rows = [(q, row_cut(edges, q)) for q in range(max(0, pitch_of(min(ps))), min(top_key(), pitch_of(max(ps))) + 1)]
    rows = [(q, cut) for q, cut in rows if cut]
    # (every row's spots asked at once: one row at a time, asking took most of the time)
    asked = []
    for i in (1, 2):  # the pieces' spots (+ their areas' sizes), the spots on the rows' middle lines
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
        stop_point()  # (a background job not wanted any more: stops here, not after the whole shape)
        row = [(math.floor(s * ppq + 0.5), math.floor(e * ppq + 0.5), g)
               for s, e, g in row_done(cut, asked[0][0][j], asked[0][1][j], asked[1][0][j], asked[1][1][j],
                                       asked[0][2][j])]
        some = any(e > s for s, e, _ in row)  # (a bit under a tick, e.g. at a tip: only if the row has nothing else)
        out += [(s, max(e, s + 1), q, g) for s, e, g in row if e > s or not some]
    return np.asarray(out, np.int64).reshape(-1, 4) if out else none


def row_pieces(edges, q, walled, colour):
    """Like row_spans, but every line (fill lines too, loop number -1 in edges) cuts the row into pieces, and each
    piece is filled as normal (even-odd, or as walled(x, y) = fill_test says) or as colour(x, y)
    says (-1: as normal, 0: empty, k: colour k).
    [(start, end, colour)] in beats, merged per colour; colour 0 = the shape's own. Where two filled pieces meet,
    they meet where the line between them crosses the middle of the row's slice; on the outside edge the piece
    reaches as far as the line does in the slice (like row_spans, so with nothing coloured the notes are the
    same)."""
    cut = row_cut(edges, q)
    if not cut:
        return []
    (xs, ys), (cxs, cys) = cut[1:3]
    return row_done(cut, colour(xs, ys), walled(xs, ys) if walled else None,
                    colour(cxs, cys) if len(cxs) else np.zeros(0, np.int64),
                    walled(cxs, cys) if walled and len(cxs) else None)


def row_cut(edges, q):
    """row_pieces up to its questions: (pieces, (x, y) spots in each piece, (x, y) spots on the row's middle line
    (centre_spots)), or None when the row has no pieces. The answers go to row_done."""
    lo, hi = q - 0.5, q + 0.5
    xa, ya, xb, yb, lid = edges
    here = np.flatnonzero((np.minimum(ya, yb) < hi) & (np.maximum(ya, yb) > lo))
    if not len(here):
        return None
    xa, ya, xb, yb, lid = xa[here], ya[here], xb[here], yb[here], lid[here]
    near = (xa, ya, xb, yb, lid)  # (for the row's middle line, centre_spots)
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
    depth = run - run[begin] + step[begin]  # (counted from the slice's left end, up to and with this crossing)
    pi = np.flatnonzero(~np.append(start[1:], True))  # pieces: from crossing i to i + 1 in the same slice
    if not len(pi):
        return None
    # spots spread over each piece (its slice between the two lines), so one near a line can't decide its area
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
    """(nb, groups): for each bit j and colour g, the smallest size of colour g's pieces covering it (ia <= j < ib),
    inf where none. Each piece goes in as two blocks of a power-of-two length (together exactly its bits), then the
    blocks are halved down to single bits: about (bits + pieces) x log(bits), not bits x pieces (a row of 9,400
    pieces took 0.2 s that way, sample15)."""
    out = np.full((nb, groups), np.inf)
    ln = ib - ia
    use = ln > 0
    if nb == 0 or not use.any():
        return out
    ia, ib, which, size, ln = ia[use], ib[use], which[use], size[use], ln[use]
    k = np.floor(np.log2(ln)).astype(np.int64)
    k = np.where(np.left_shift(1, k + 1) <= ln, k + 1, k)  # (log2's float rounding either way)
    k = np.where(np.left_shift(1, k) > ln, k - 1, k)
    top = int(k.max())
    tabs = [out] + [np.full((nb, groups), np.inf) for _ in range(top)]
    for lv in range(top + 1):
        s = k == lv
        if s.any():
            np.minimum.at(tabs[lv], (ia[s], which[s]), size[s])
            np.minimum.at(tabs[lv], (ib[s] - (1 << lv), which[s]), size[s])
    for lv in range(top, 0, -1):
        h, n = 1 << (lv - 1), nb - (1 << lv) + 1  # (half a block; how many blocks of this length fit)
        src = tabs[lv][:n]
        np.minimum(tabs[lv - 1][:n], src, out=tabs[lv - 1][:n])
        np.minimum(tabs[lv - 1][h:h + n], src, out=tabs[lv - 1][h:h + n])
    return out


def row_done(cut, c, wall, cpaint, cwall, size=None):
    """row_pieces from row_cut's cut and the answers: c = colour and wall = walled (None: even-odd) of the pieces'
    spots, cpaint / cwall the same of the middle line's, size: how big each piece's area is (None: all alike).
    Where two colours meet, the SMALLER area's notes cover the line like on an outside edge and the bigger one fills
    up to it (user: every line looks the same, a small area like its shape drawn alone); about as big: they meet
    where the line crosses the row's middle."""
    pi, depth, xm, xl, xr, tall, cx, clid, twin = cut[0]
    filled = np.where(c >= 0, c > 0, wall if wall is not None else depth[pi] % 2 == 1) & ~twin
    group = np.where(c > 0, c, 0)
    size = np.ones(len(pi)) if size is None else np.asarray(size, float)
    joined = np.zeros(len(pi), bool)
    joined[1:] = pi[1:] == pi[:-1] + 1  # (the piece before it is in the same slice)
    left_full = np.zeros(len(pi), bool)
    left_full[1:] = joined[1:] & filled[:-1]
    right_full = np.zeros(len(pi), bool)
    right_full[:-1] = joined[1:] & filled[1:]
    left = np.where(left_full, xm[pi], xl[pi])
    right = np.where(right_full, xm[pi + 1], xr[pi + 1])
    b = np.flatnonzero(left_full & filled & np.r_[False, group[1:] != group[:-1]])  # (a colour border on the left)
    if len(b):
        mine, theirs = size[b], size[b - 1]
        line = np.where(mine < theirs * SAME_SIZE, xl[pi[b]], np.where(theirs < mine * SAME_SIZE, xr[pi[b]],
                                                                       xm[pi[b]]))
        left[b], right[b - 1] = line, line
    lo_, hi_, k, tall, size = left[filled], right[filled], group[filled], tall[pi][filled], size[filled]
    if len(set(k.tolist())) <= 1:
        return [(s, e, int(k[0])) for s, e in merge_spans(lo_, hi_)] if len(k) else []
    # colours overlapping in the row (pieces from different slices of it): each bit of time goes to the colour that
    # fills the most of the row's height there, all its slices added up (so a thin sliver by a line can't take the
    # whole row, and a sloping border switches where it crosses the row's middle)
    at = np.unique(np.concatenate([lo_, hi_]))
    a, b = at[:-1], at[1:]
    m = (a + b) / 2
    # (each piece covers the bits from its start to its end: added where it starts, taken off where it ends)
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
    # where two filled colours meet, the switch goes where the line crosses the row's middle (the slices only say
    # how far the filling reaches): the colour of the piece of the middle line each bit is on
    if len(cx) >= 2:
        inside = cwall if cwall is not None else np.cumsum(clid[:-1] >= 0) % 2 == 1
        cfill, cgroup = np.where(cpaint >= 0, cpaint > 0, inside), np.where(cpaint > 0, cpaint, 0)
        j = np.searchsorted(cx, m) - 1
        ok = (j >= 0) & (j < len(cx) - 1)
        ok[ok] &= cfill[j[ok]]
        best = np.where(ok, cgroup[np.clip(j, 0, max(0, len(cgroup) - 1))], best)
    # the smaller area wins every bit it reaches (its pieces reach as far as the line does in the row)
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
    """For each (start, end, key) note, the colour of the (start, end, key) stretch on its key holding its middle
    (none does: the nearest one before it, else 0; or none if given)."""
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
    """"Outline between colours": the lines where two colours meet (area_edges) as notes, like a drawn line's: on
    every key row it crosses, from where it comes into the row to where it leaves, (start, end, key) ticks. The
    border is where its line is (user: going by colour number, the outline switched sides along a flat border
    where the colours beside it changed)."""
    amap = shape_areas(sh)
    seg = area_edges(sh, amap, borders_only=True) if amap is not None else np.zeros((0, 4))
    if not len(seg):
        return np.zeros((0, 3), np.int64)
    up = seg[:, 1] <= seg[:, 3]
    xa, ya = np.where(up, seg[:, 0], seg[:, 2]), np.where(up, seg[:, 1], seg[:, 3])  # (a = the lower end)
    xb, yb = np.where(up, seg[:, 2], seg[:, 0]), np.where(up, seg[:, 3], seg[:, 1])
    q0, q1 = np.floor(ya + 0.5).astype(np.int64), np.floor(yb + 0.5).astype(np.int64)  # (rows it passes)
    n = q1 - q0 + 1
    i = np.repeat(np.arange(len(seg)), n)
    q = q0[i] + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    flat = ya[i] == yb[i]
    lo, hi = np.maximum(ya[i], q - 0.5), np.minimum(yb[i], q + 0.5)
    keep = flat | (hi > lo)  # (in the row, not just touching its edge)
    i, q, lo, hi, flat = i[keep], q[keep], lo[keep], hi[keep], flat[keep]
    dy = np.where(flat, 1, yb[i] - ya[i])
    x0 = np.where(flat, xa[i], xa[i] + (xb[i] - xa[i]) * (lo - ya[i]) / dy)
    x1 = np.where(flat, xb[i], xa[i] + (xb[i] - xa[i]) * (hi - ya[i]) / dy)
    s = np.floor(np.minimum(x0, x1) * ppq + 0.5).astype(np.int64)
    e = np.maximum(np.floor(np.maximum(x0, x1) * ppq + 0.5).astype(np.int64), s + 1)
    return merged_rows(np.column_stack([s, e, q]))


def border_parts(spans, lines):
    """Fill "Outline between colours": the parts of the filled (start, end, key) stretches the colour border lines
    (border_lines) cross."""
    return cut_out(spans, cut_out(spans, lines))


def touching_parts(spans, colours, lines):
    """"Outline between colours": where two colours still touch with the outline (lines, (start, end, key)) taken
    out, side by side on a key or one over the other (where a line runs too near another for the map's cells, no
    border is found, e.g. a curve touching a side), the touching part of the shorter stretch, as (start, end, key)
    notes: the outline never lets two colours touch (user). spans may overlap (the notes of lines ending on lines,
    in the colour where each is)."""
    if not len(spans):  # (nothing filled: every area emptied, or the shape is above the top key)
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
        for i, a in enumerate(row):  # (side by side, or over each other)
            for b in row[i + 1:]:
                if b[0] > a[1]:
                    break
                if a[2] != b[2]:
                    s, e, _ = min(a, b, key=lambda r: r[1] - r[0])
                    out.append((s, e, k))
        for a in row:  # (over the next key's)
            for b in by.get(k + 1, ()):
                s, e = max(a[0], b[0]), min(a[1], b[1])
                if e > s and a[2] != b[2]:
                    out.append((s, e, k if a[1] - a[0] <= b[1] - b[0] else k + 1))
    return np.asarray(out, np.int64).reshape(-1, 3)


def colour_edges(notes, lines):
    """Spam "Outline between colours": which notes a colour border line (border_lines) crosses."""
    return ~covered(notes, cut_out(notes, lines))


def centre_spots(edges, q):
    """Where the lines cross the middle of row q (x in order), their loop numbers, and (x, y) spots on each piece
    between two of them, whose colour says if it's filled and how (like row_pieces)."""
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
    """(start, end, key) stretches -> the same merged per key where they touch (whatever their colour)."""
    ks, ss, es = merged_by_key(np.asarray(spans, np.int64).reshape(-1, 3))
    return np.column_stack([ss, es, ks]).astype(np.int64).reshape(-1, 3)


def library_lower():
    """The shape library's names in lower case (box_drawn's names=: read once for many shapes; a disk scan)."""
    from window.drawer_library import library_names  # (late: the library lives with the drawer)
    return {n.lower() for n in library_names()}


def box_drawn(sh, names=None):
    """A custom shape drawn as a box (Circle, Polygon, a library shape placed), not a live drawing: such boxes go on
    the lines between keys (PLAN "Custom shapes on the lines between keys"). Live drawings: their own name, or the
    strokes Turn into live shape gave them ("src"; it keeps the first shape's name)."""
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
    """Properties' "Top and bottom" works on it: a straight box shape (box_drawn, not turned / skewed), not Even
    steps (its box hugs the drawing; its flat sides go on the lines anyway). User 2026-11-24. names: library_lower()
    read once for many shapes."""
    return (sh.get("kind") == "custom" and frame_upright(box_pts(sh)) and not even_on(sh)
            and box_drawn(sh, names))


def row_edges_of(sh):
    """Where a box shape's top and bottom sit: "lines" (between keys), "middles" (on key middles), or None (off
    both, e.g. Shift-moved)."""
    ps = sorted({p for _, p in box_pts(sh)})
    if len(ps) != 2:
        return None
    if all(abs(p - math.floor(p) - 0.5) < 1e-9 for p in ps):
        return "lines"
    if all(abs(p - round(p)) < 1e-9 for p in ps):
        return "middles"
    return None


def with_row_edges(sh, to):
    """sh's frame points with its box's top and bottom on the lines between keys (to "lines") or on key middles
    ("middles"): from the other one, half a key out / in each way (the same keys' notes, those rows whole / half);
    from anywhere else, each edge to the nearest one. None: it stays as it is (already there / would go flat)."""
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
    """How many notes a custom shape makes, without making them (spam can be millions)."""
    if "notes" in sh:
        return len(unpack_notes(sh["notes"]))
    if sh.get("even"):  # Even steps: counted on the even version (even_steps.py)
        from notes.even_steps import even_version
        sh = even_version(sh, ppq)
    if sh.get("apart") and sh["fill"] == "fill":
        return None  # (made to count them: the outline cuts the long notes. Spam "Outline" = the same notes)
    if (sh.get("hz") or {}).get("layers") and not sh.get("cut"):  # each layer heard makes its own (engine)
        counts = [custom_note_count(dict(sh, hz=hz), ppq) for hz in heard_layers(sh["hz"])]
        return None if None in counts else sum(counts)
    if sh["fill"] == "outline_spam":
        return chop_count(sh, outline_groups(sh, ppq)[0], spam_gate(sh, ppq))
    if sh["fill"] == "empty" or not fillable(sh["strokes"]):
        return None
    flat = np.concatenate([flat_notes(sh, ppq), edge_notes(sh, ppq)])
    if has_areas(sh) or has_pattern(sh):
        spans = coloured_spans(sh, ppq)[:, :3]
        # (Ripples rings growing free run before tick 0 / past the keys: dropped when made, so not counted)
        spans = spans[(spans[:, 1] > 0) & (spans[:, 2] >= 0) & (spans[:, 2] <= _chop.KEY_TOP)]
        spans[:, 0] = np.maximum(spans[:, 0], 0)
        if sh["fill"] == "spam":  # (chopped as whole stretches, whatever their colours)
            spans = merged_rows(spans)
    else:
        spans = np.asarray(inside_spans(sh, ppq), np.int64).reshape(-1, 3)[:, [1, 2, 0]]
    if sh["fill"] == "fill":
        return len(spans) + len(flat)
    g = spam_gate(sh, ppq)
    return chop_count(sh, spans, g) + chop_count(sh, flat, g)


def flat_notes(sh, ppq):
    """The outline notes of a filled shape's parts too flat to fill and lines ending on lines (fill_plan), so they
    don't vanish (a line across a filled area: both sides stay filled, its notes show it, user). With coloured
    areas not where two colours meet: each colour fills up to the line as one note (they cut the colour beside them
    in two, and in Spam covered "Outline between colours", user)."""
    flat = [] if sh.get("text") else fill_plan(sh)["flat"] + fill_plan(sh)["attached"]
    if not flat:
        return np.zeros((0, 3), np.int64)
    notes = paths_outline(flat, ppq)
    if has_areas(sh) and len(notes):  # (a line's notes go by where it crosses the keys, the colours by the rows'
        # middles: half a key apart, so not the colours beside each note but the borders, a tick either way)
        near = border_lines(sh, ppq) + [-1, 1, 0]
        notes = notes[covered(notes, cut_out(notes, near))] if len(near) else notes
    return notes


def edge_notes(sh, ppq):
    """The notes of a filled shape's outline-only strokes (drawn over what's filled)."""
    return edge_lines(sh, ppq)[0]


def edge_lines(sh, ppq):
    """edge_notes, and each one's outline colour (colour_of; 0 = the shape's own)."""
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
    """Empty = the outline; Fill = one note per stretch of each key inside; Spam = each stretch filled with
    back-to-back notes of the spam gate (chop: where they start and what happens to the bit that doesn't fit a
    whole gate). Outline spam = the outline chopped the same way (open ends are fine)."""
    return custom_notes_groups(sh, ppq)[0]


def custom_notes_groups(sh, ppq):
    """custom_notes, and which group each note belongs to (None = all one: see outline_groups). "Colours"
    (sh["cycle"]): every group split into its turns (cycle_turns); with "Outline" the outline stays one group."""
    if sh.get("even"):  # Even steps: made from the even version (even_steps.py)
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
    if sh.get("apart") and sh["fill"] in ("fill", "spam"):  # (0 = the outline, 1 = the inside, 1 + k = colour k)
        out = np.where(groups == 0, 0, 1 + (groups - 1) * n + turn).astype(np.int64)
        turn_lap = np.where(groups == 0, 0, turn_lap)  # (the outline takes no turns: one channel, hunt)
    else:
        out = groups * n + turn
    most = sh.get("_most", COLOURS)  # (16 with "Use channel 10": App's all_notes)
    if has_pattern(sh) and len(np.unique(out)) > most:  # (Nested / Tiles / Ripples colours x Colours turns too many
        # to pair: the pairs go round the colours, else all past the 15th merged into one, user 2026-10-18)
        inner = groups != 0 if sh.get("apart") and sh["fill"] in ("fill", "spam") else np.ones(len(out), bool)
        room = most - 1 if not inner.all() else most  # (the outline keeps colour 0 to itself)
        rank = np.unique(out[inner], return_inverse=True)[1].reshape(-1)  # (pairs counted, none skipped)
        out = out.copy()
        out[inner] = rank % room + (most - room)
    if lap.any() and len(turn_lap):  # (a Nested / Tiles round and a Colours round: each pair its own round, as
        lo = int(turn_lap.min())  # one number)
        turn_lap = lap * (int(turn_lap.max()) - lo + 1) + turn_lap - lo
    return notes, out + turn_lap * ROUND


def paints(sh):
    """Some area or stroke of the shape is given a colour by hand (area colours, outline colours): with "New
    channels each Colours round" each separate piece of one colour after the first is a repeat (paint_rounds)."""
    return (sh.get("kind") == "custom" and not cycling(sh) and not has_pattern(sh)
            and (has_areas(sh) and any(a[2] > 0 for a in sh["areas"]) or coloured_strokes(sh)))


def paint_rounds(sh, notes, groups, ppq):
    """_notes_groups' groups + ROUND x each note's repeat (user 2026-10-19): each separate piece of one colour given
    by hand, the first piece (by its first note) keeps the channels, each next one is the next repeat. The shape's
    own colour and its "Outline" never repeat. Pieces: Fill / Spam = the drawer's areas (paint_pieces); outlines =
    the notes of one colour that touch (spam: within a gate)."""
    if not paints(sh) or not len(notes):
        return groups
    outline = sh["fill"] in ("empty", "outline_spam") or not fillable(sh["strokes"])
    found = stroke_groups(sh) if outline else None  # (outline_groups: group n = the n-th (source, colour))
    one = groups is None
    if one:  # (all one group: an outline colour on every stroke still repeats, hunt)
        if not outline:
            return groups
        groups = np.zeros(len(notes), np.int64)
    groups = np.asarray(groups, np.int64)
    if outline:
        colour = np.asarray([c for (_, c) in sorted(found)] if found else [colour_of(sh["strokes"][0])],
                            np.int64)[groups]
    else:
        colour = groups - 1 if sh.get("apart") and sh["fill"] in ("fill", "spam") else groups  # (0 outline, 1 own)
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
    """(the drawer's AreaMap of sh, each of its areas' piece number) for paint_pieces, or None (no map): areas
    painted one colour that share a line are one piece (one blob of one colour; their notes run into each other)."""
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
    for dy in range(0, 3):  # (areas 2 cells or less apart: only a line between them)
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
    blob = np.asarray([top(i) for i in range(drawn.count)] + [-1], np.int64)  # (last: walls)
    if len(_blobs) > 50:
        _blobs.clear()
    got = _blobs[key] = (drawn, blob, paint)
    return got


def paint_pieces(sh, notes, c, ppq):
    """Which piece each (start, end, key) note of area colour c is in (paint_rounds): the drawer's area its middle
    is in (paint_blobs; user's hunt: an outline gate pinching an area, a thin band of another colour or a Turn page
    must not change the pieces). A note not in an area of colour c (a line, a border) goes with the area the notes
    it touches are in, else the notes it touches are a piece of their own."""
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
    if has.any():  # (each touching piece: the area most of its notes in an area are in)
        pair, count = np.unique(piece[has] * (drawn.count + 1) + mine[has], return_counts=True)
        o = np.lexsort((-count, pair // (drawn.count + 1)))
        o = o[np.r_[True, (pair[o] // (drawn.count + 1))[1:] != (pair[o] // (drawn.count + 1))[:-1]]]
        took = np.full(pn, -1, np.int64)
        took[pair[o] // (drawn.count + 1)] = pair[o] % (drawn.count + 1)
        mine = np.where(has, mine, took[piece])
    out = np.where(mine >= 0, mine, drawn.count + 1 + piece)
    return np.unique(out, return_inverse=True)[1].reshape(-1)


def touching_pieces(notes, gap=0):
    """Which piece each (start, end, key) note is in: notes on one key or on keys next to each other that overlap or
    are at most gap ticks apart in time are in one piece. Piece numbers 0, 1, ..."""
    n = len(notes)
    if not n:
        return np.zeros(0, np.int64)
    o = np.lexsort((notes[:, 0], notes[:, 2]))
    s, e, k = notes[o, 0], notes[o, 1], notes[o, 2]
    # runs: notes on one key touching one after another (reach = the latest end so far on the key)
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
    first = np.searchsorted(ke, (rk + 1) * wide + (rs - lo - gap), "left")  # runs on the next key touching this one
    cnt = np.maximum(np.searchsorted(ks, (rk + 1) * wide + (re_ - lo + gap), "right") - first, 0)
    a = np.repeat(np.arange(m), cnt)
    b = np.repeat(first, cnt) + np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    lab = np.arange(m)
    while len(a):  # (as areas.AreaMap._label: the smallest run number of each piece passed along)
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
    """The shape's notes take turns over channels ("Colours"; not pasted notes, they keep their tracks; a merged
    shape does, across both its shapes, user)."""
    return bool(sh.get("cycle")) and ("notes" not in sh or bool(sh.get("merge")))


def range_steps(sh, notes, ppq):
    """Spam steps of a shape with a gate Range: which of its gates each note starts nearest to (time: the same for
    every key, so columns line up; keys: counted along each key's own row). Fit: the square its middle is in (a row's
    first and last note reach past their own square's start / end). Along each key row: counted along its stretch."""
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
    """Which of the squares (their starts) each spot s is in (fit: s = a note's middle) / starts nearest to."""
    if fit:
        return np.maximum(np.searchsorted(starts, s, "right") - 1, 0)
    return np.searchsorted((starts[:-1] + starts[1:]) / 2, s, "right")


def range_stretches(sh, ppq):
    """The (start, end, key) stretches a spam shape's notes are chopped from (as _notes_groups chops them)."""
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
    """range_steps / range_gates along each key row: (each note's square in its stretch, that square's gate). A
    note's stretch: stretch_of; one too short for any square = step 0 and the first gate (chop_rows)."""
    k, g = np.zeros(len(notes), np.int64), np.full(len(notes), grid.a, np.int64)
    st = range_stretches(sh, ppq)
    if not len(st) or not len(notes):
        return k, g
    t0, t1 = range_spans(st, grid.join)
    j = stretch_of(st, notes)
    s = (notes[:, 0] + notes[:, 1]) / 2 if fit else notes[:, 0]
    has = np.flatnonzero(j >= 0)
    for length, rows in _same((t1 - t0)[j[has]]):  # (the squares only depend on the length, as in chop_rows)
        idx, w = has[rows], j[has[rows]]
        sq = grid.squares(0, length)
        kk = _nearest(sq[:, 0], s[idx] - t0[w], fit)
        gg = sq[kk, 1] - sq[kk, 0]
        if not fit:  # (too short: the first gate)
            short = chop_grid(np.column_stack([st[w, 0] - t0[w], st[w, 1] - t0[w], w]), sq, True) == 0
            kk, gg = np.where(short, 0, kk), np.where(short, grid.a, gg)
        k[idx], g[idx] = kk, gg
    return k, g


def exact_named(sh, g, ppq):
    """Exact's gates as counted (Notes per gate chart, colours by step): a last note stretched / trimmed where the
    gates can't add up (one gate, Steps, too narrow) counts as the gate it was stretched from, the nearest real one
    (as Stretch's do; hunt 2026-11-01)."""
    r = sh["range"]
    if not r.get("exact") or not len(g):
        return g
    a = max(1, math.floor(sh["gate"] * ppq + 0.5))
    b = max(1, math.floor(r["to"] * ppq + 0.5))
    lo, hi = sorted((a, b))
    near = np.clip(g, lo, hi)
    return halved(near, a, b) if r.get("halves") else near


def range_gates(sh, notes, ppq):
    """The gate (ticks) each note of a shape with a gate Range was cut with (its step's; with Fit a row's first and
    last note count as their step's gate even when stretched or trimmed)."""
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
    """The lowest key of a custom shape's box, even below the piano roll's keys (None: not one with a box)."""
    pts = sh.get("pts")
    if sh.get("kind") != "custom" or sh.get("merge") or not pts or len(pts) != 3:
        return None
    ps = [p for _, p in pts]
    return min(ps + [ps[1] + ps[2] - ps[0]])


def cycle_effect(c):
    """A Colours setting as what it does: Diagonal / Each key row left out where they change nothing (Diagonal 0,
    By key), so two that colour the same count as the same."""
    if not c:
        return c
    c = dict(c)
    if c["by"] == "key":
        c.pop("rows", None)
    if c["by"] == "key" or not (c.get("shift") or [0])[0]:
        c.pop("shift", None)
    return c


def cycle_turns(sh, notes, ppq, bottom=None):
    """Which turn (0 .. n - 1) each (start, end, key) note gets (CYCLES). Spam steps are counted from the shape's
    first note (with the "aligned" start from tick 0, so they keep to the gate grid), at the shape's gate (a gate
    Range: its own gates, range_steps; Hz bass with placed tones: its repeats, hz_steps), each note in the step it
    starts nearest to; other notes: each start time is a step. "Each key row" (Spam / Outline spam only,
    row_restart_ok): counted again from each piece of a key row, from its first note or back from its last.
    "Diagonal" (shift [s, m], not By key): every m keys up from the shape's lowest key, s channels later. bottom:
    the lowest key of the drawing (a line's path), for a shape reaching below key 0 (its stripes move with it)."""
    c = sh["cycle"]
    s = notes[:, 0]

    def slant(k):
        d, m = c.get("shift") or (0, 1)
        if not d or c["by"] == "key" or not len(notes):
            return k
        lo = int(notes[:, 2].min())
        low = bottom if bottom is not None else shape_bottom(sh)
        if lo <= 0 and low is not None:  # (cut off at key 0: counted from where the drawing really starts)
            lo = min(lo, math.floor(low + 0.5))
        return k + d * ((notes[:, 2] - lo).astype(np.int64) // m)

    rows = bool(c.get("rows")) and c["by"] != "key" and row_restart_ok(sh)
    back = c.get("rows") == "end"
    merge = bool(sh.get("merge"))  # (a merged shape, merge.py: each key row = one piece, user)
    if c["by"] == "key":
        k = notes[:, 2] - notes[:, 2].min()
    elif c["by"] == "time":
        a, b = c["every"]
        k = np.floor(s * b / (4 * a * ppq) + 1e-9).astype(np.int64)
        if rows:
            k = row_restart(notes, k, back, notes[:, 2].astype(np.int64) if merge else colour_pieces(sh, notes, ppq))
        return with_rounds(sh, slant(k), c["n"])
    elif merge:  # by step: each key row's notes one after another (its two shapes' gates needn't line up in time)
        k, rows = row_steps_of(notes, back and rows), False
    elif sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS and (sh.get("hz") or {}).get("tones"):
        k = hz_steps(sh, notes, ppq)
    elif sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS and sh.get("range") and not sh.get("hz"):
        k = range_steps(sh, notes, ppq)
    elif sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS:
        g = float(spam_gate(sh, ppq))  # (the gate chop cut with: whole ticks unless Hz bass)
        x0 = 0 if sh.get("align") == "aligned" and not sh.get("hz") else int(s.min())
        k = np.floor((s - x0) / g + 0.5).astype(np.int64)
    else:
        k = np.unique(s, return_inverse=True)[1].reshape(-1)
    if rows:
        piece = colour_pieces(sh, notes, ppq)
        if not (sh.get("hz") or {}).get("tones"):  # (each note's place along its piece, not its time: rounding to the
            o = np.lexsort((s, notes[:, 2] if piece is None else piece))  # gate grid made a colour come twice in a
            k = np.empty(len(notes), np.int64)  # row, at other spots when gate flipped, hunt)
            k[o] = np.arange(len(notes))
        k = row_restart(notes, k, back, piece)
    return with_rounds(sh, slant(k // int(c["every"])), c["n"])


def with_rounds(sh, k, n):
    """cycle_turns' turns from the steps k counted on: k mod n, + ROUND x the round for a shape made with "_rounds".
    Rounds count from the shape's first step, not from turn 0 (user's v10: spam aligned to tick 0 started at turn 4,
    so its last colours went into the next round's channels)."""
    if not sh.get("_rounds") or not len(k):
        return k % n
    return k % n + (k - k.min()) // n * ROUND


def in_turns(k, n, rounds):
    """Turn k over n colours: k mod n, + ROUND x how many times the colours went round when rounds ("New channels
    each Colours round": Nested / Tiles fills; with_rounds for Colours)."""
    return k % n + k // n * ROUND if rounds and n > 1 else k % n  # (one colour never repeats, hunt)


def row_restart_ok(sh):
    """Colours' "Each key row" works on Spam / Outline spam shapes only (user): Fill, Empty and lines have one note
    per piece of a key row, so every note would start again (one colour)."""
    if sh.get("merge"):  # (a merged shape: its key rows' notes in a row, merge.py)
        return True
    return sh.get("kind") == "custom" and sh.get("fill") in SPAM_FILLS and "notes" not in sh


def row_steps_of(notes, back=False):
    """Each note's place along its key row (0 = the row's first note; back: 0 = its last)."""
    o = np.lexsort((-notes[:, 0] if back else notes[:, 0], notes[:, 2]))
    key = notes[o, 2]
    first = np.ones(len(o), bool)
    first[1:] = key[1:] != key[:-1]
    at = np.arange(len(o))
    k = np.empty(len(o), np.int64)
    k[o] = at - np.maximum.accumulate(np.where(first, at, 0))
    return k


def colour_pieces(sh, notes, ppq):
    """Which piece of its key row each note of a spam shape is in: the shape's own pieces (a gap between them in the
    shape starts a new one even where a note sticks out over it, user's hunt), by stretch_of; None = none found."""
    st = merged_rows(range_stretches(sh, ppq))
    if not len(st):
        return None
    j = stretch_of(st, notes)
    return np.where(j >= 0, j, len(st) + np.arange(len(j)))  # (a note on no piece: one of its own)


def row_restart(notes, k, back=False, piece=None):
    """Colours' "Each key row": each note's step k counted again from the first step of its piece of a key row (a
    gap starts a new piece, user: a ring's right side starts over too). piece: each note's piece (colour_pieces); None
    = the notes on one key touching or overlapping each other. back: counted back from the piece's last step instead
    (the colours follow the shape's right edge)."""
    if piece is None:
        o = np.lexsort((notes[:, 0], notes[:, 2]))
        key = notes[o, 2].astype(np.int64)
        s, e = notes[o, 0].astype(np.int64), notes[o, 1].astype(np.int64)
        big = np.int64(1) << 40
        reach = np.maximum.accumulate(key * big + e) - key * big  # (the furthest end so far on this key)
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
    """Spam steps of a Hz bass with placed tones: which of its repeats (hzbass.squares) each note starts in, counted
    over all its tones in time (with effects every key has its own repeats, counted along each key)."""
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
        if "picture" not in sh and "merge" not in sh and notes_resampled(sh):  # (as engine makes them)
            from notes.merge import turned_notes
            return turned_notes(sh, ppq)[:, :3], None
        return block_notes(sh, ppq)[:, :3], None
    if sh["fill"] == "outline_spam":
        return outline_groups(sh, ppq, spam=True)
    if sh["fill"] == "empty" or not fillable(sh["strokes"]):
        return outline_groups(sh, ppq)
    area = None  # (areas coloured by hand / Nested steps: each stretch's colour, 0 = the shape's own)
    if has_areas(sh) or has_pattern(sh):
        got = coloured_spans(sh, ppq)
        spans, area = got[:, :3], got[:, 3]
        rows = merged_rows(spans)  # (what's filled, whatever its colour)
    else:
        spans = rows = np.asarray(inside_spans(sh, ppq), np.int64).reshape(-1, 3)[:, [1, 2, 0]]  # (start, end, key)
    flat = flat_notes(sh, ppq)  # (like Outline spam in Spam)
    # (with coloured areas the colour filled where each is, so they blend in as without colours; not the shape's
    # own colour all along the line, showing between two colours like an outline, user)

    def flat_area(n):
        return colour_at(n, spans, area, none=0)

    # outline-only strokes: over what's filled, the outline's with "Outline"; their colours (colour_of) are the same
    # numbers as the areas'
    lines, lc = edge_lines(sh, ppq)
    coloured = area is not None or bool(lc.any())
    apart = sh.get("apart")
    g = edge_gate(sh, ppq) if apart else 0  # (the smallest outline gate)
    zeros = np.zeros
    if sh["fill"] == "fill":
        notes = np.concatenate([spans, flat])
        if apart:  # the edge's notes, and the inside's long notes between them
            outline = line_edge(sh, notes, ppq)
            if g:
                ks, ss, es = merged_by_key(thicker(sh, outline, rows, g, ppq))
                outline = np.column_stack([ss, es, ks]).astype(np.int64).reshape(-1, 3)
            if area is not None and sh.get("borders") and has_areas(sh):
                outline = merged_rows(np.concatenate([outline, border_parts(spans, border_lines(sh, ppq))]))
                while True:  # (the lines' notes too: each piece left takes the colour where it is, so again)
                    fl = cut_out(flat, outline)
                    more = touching_parts(np.concatenate([spans, fl]), np.concatenate([area, flat_area(fl)]),
                                          outline)
                    if not len(more):
                        break
                    outline = merged_rows(np.concatenate([outline, more]))
            if area is None:
                inside = cut_out(notes, outline)
                ids = np.ones(len(inside), np.int64)
            else:  # (each colour's own stretches; 1 = the shape's own colour, 1 + k = colour k)
                parts = [(cut_out(spans[area == k], outline), 1 + k) for k in np.unique(area).tolist()]
                fl = cut_out(flat, outline)
                inside = np.concatenate([p for p, _ in parts] + [fl])
                ids = np.concatenate([np.full(len(p), k, np.int64) for p, k in parts] + [1 + flat_area(fl)])
            painted = []  # (strokes' own outline colours: the outline where their notes are, group 1 + colour)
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
    # with coloured areas the whole filled stretch is chopped as one (like without them: no gaps where colours
    # meet), then each note takes the colour where its middle is
    main = chop(sh, rows, gate)
    notes = np.concatenate([main, chop_outline(sh, flat, ppq)])
    ids = None
    if area is not None:
        ids = np.concatenate([colour_at(main, spans, area), flat_area(notes[len(main):])])
    lc = np.repeat(lc, chop(sh, lines, gate, count=True)) if len(lines) else lc
    lines = chop_outline(sh, lines, ppq)
    if apart:  # the same spam; the notes the outline (as Fill's: line_edge) passes through are the outline's
        body = merged_rows(np.concatenate([rows, flat]))
        edge = colour_edges(notes, line_edge(sh, body, ppq, inside=True)) | row_ends(notes)
        # (and every note sticking out past the keys above / below: no inside corner at the edge, both sides alike)
        # (against the spam notes themselves: dropped / rounded ends leave rows shorter than what's filled)
        edge |= ~(covered(notes, shifted(notes, -1)) & covered(notes, shifted(notes, 1)))
        if g and sh.get("edge_mode") == "sideways":
            edge |= near_edge(notes, rows, g)
        elif g:  # (the even band: every note not wholly in the shrunk inside)
            edge |= ~covered(notes, inner_ticks(sh, ppq, g, rows))
        if area is not None and sh.get("borders") and has_areas(sh):
            border = border_lines(sh, ppq)
            both = np.concatenate([spans, notes[len(main):]]), np.concatenate([area, ids[len(main):]])
            edge |= colour_edges(notes, np.concatenate([border, touching_parts(*both, border)]))
        inner = 1 if ids is None else 1 + ids
        group = np.where(edge, 0, inner)
        for c, own in stroke_paints(sh, ppq, body, inside=True):  # (outline notes the coloured strokes pass through)
            group = np.where(edge & (group == 0) & colour_edges(notes, own), 1 + c, group)
        return (np.concatenate([notes, lines]),
                np.concatenate([group, np.where(lc > 0, 1 + lc, 0)]).astype(np.int64))
    if not coloured:
        return np.concatenate([notes, lines]), None
    return np.concatenate([notes, lines]), np.concatenate([zeros(len(notes), np.int64) if ids is None else ids, lc])


def tracks_apart(sh):
    """True if the shape's tracks must get channels of their own with Multi channel: pasted notes (each copied
    track keeps its own channel even when the tracks don't overlap), Fill / Spam with "Outline" (the outline
    and the inside) and "Colours" (each turn, any shape), copies along a path that change colour (copypath.py), and
    a Hz bass with its own channel per note (each voice its own: hz_cc.voices)."""
    if own_channels(sh.get("hz")):
        return True
    if path_colours(sh):
        return True
    if sh["kind"] != "custom":
        return cycling(sh)
    return ("notes" in sh or bool(sh.get("apart") and sh.get("fill") in ("fill", "spam")) or cycling(sh)
            or has_areas(sh) and any(a[2] for a in sh["areas"]) or coloured_strokes(sh) or has_pattern(sh))


def path_colours(sh):
    """A Copy along a path page that changes the copies' colours (copypath.py) or a Wrapped slices page (wrap.py), on
    sh or on the whole it was sliced from (its pages made the piece's notes, sliced.py; hunt: the copies all took one
    channel)."""
    whole = (sh.get("cut") or {}).get("whole")
    return any(st["tool"] == "path" and not st.get("off") and (st.get("cfg") or {}).get("colours", "keep") != "keep"
               for st in sh.get("fx") or ()) or isinstance(whole, dict) and path_colours(whole) or wrap_sliced(sh)


def wrap_sliced(sh):
    """Has sh (or the whole it was sliced from) a Wrapped slices page switched on (wrap.py)?"""
    whole = (sh.get("cut") or {}).get("whole")
    return any(st["tool"] == "trim" and not st.get("off") and (st.get("cfg") or {}).get("mode") == "wrap"
               for st in sh.get("fx") or ()) or isinstance(whole, dict) and wrap_sliced(whole)


def capped_colours(groups, most=COLOURS):
    """A shape's groups (custom_notes_groups) kept to `most` colours (user: a shape never has more than 15, like a
    MIDI player's colours, 16 with "Use channel 10": areas.most_colours; the outline and the shape's own fill count
    too): the groups past the last one used are merged into it, so none wraps round onto another's colour."""
    ids = np.unique(groups)
    return groups if len(ids) <= most else np.minimum(groups, ids[most - 1])


def merged_by_key(notes):
    """(start, end, key) notes -> per key, the stretches they cover: (key, start, end) arrays sorted by key and
    start, not overlapping."""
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
    i = np.searchsorted(ks * big + ss, notes[:, 2] * big + notes[:, 0], "right") - 1  # the last stretch starting at or before
    ok = i >= 0
    i = np.maximum(i, 0)
    return ok & (ks[i] == notes[:, 2]) & (es[i] >= notes[:, 1])


def shifted(notes, keys):
    out = notes.copy()
    out[:, 2] += keys
    return out


def row_ends(notes):
    """Spam "Outline": which (start, end, key) notes are first or last on their key's stretch (nothing right before
    or after them): a row always starts and ends with outline, also where the line's notes don't reach that far."""
    s, e = notes[:, 0:1], notes[:, 1:2]
    before = np.hstack([s - 1, s, notes[:, 2:3]])
    after = np.hstack([e, e + 1, notes[:, 2:3]])
    return ~(covered(before, notes) & covered(after, notes))


def edge_parts(notes):
    """Fill "Outline": the parts of the (start, end, key) long notes on the edge of the area they fill: the time
    the key above or below doesn't cover, and the first and last tick of each stretch (like a line's upright
    part), as (start, end, key) notes."""
    ks, ss, es = merged_by_key(notes)
    ends = np.column_stack([np.concatenate([ss, es - 1]), np.concatenate([ss + 1, es]), np.concatenate([ks, ks])])
    parts = np.concatenate([cut_out(notes, shifted(notes, -1)), cut_out(notes, shifted(notes, 1)), ends])
    ks, ss, es = merged_by_key(parts)
    return np.column_stack([ss, es, ks]).astype(np.int64).reshape(-1, 3)


def line_edge(sh, notes, ppq, inside=False):
    """Fill / Spam "Outline": the outline over the filled (start, end, key) notes as the drawn line's own notes (what
    Inside: Empty makes; user 2026-11-28: corners thinner than a key and lines across the middle came out as slivers /
    broken dots from the filled notes' edge). A line's notes sharing time with the fill on their key are kept (a
    sloped line's notes reach past the fill, as Empty's do: see HUNT below); ones lying wholly outside it are dropped (lines
    between two emptied areas, a flat line on the empty side of a key line, an upright side's 1-tick notes just
    past the fill's end). Where no line runs on the key or the keys beside it (closers, those dropped bits), the
    filled notes' own edge (edge_parts) as before. Colour borders are left to "Outline between colours".
    inside: only the line's parts over the fill count (Spam: notes past it can't be coloured).
    HUNT 2026-11-28 (user took all): a line's notes past the fill stay only where the key beside is filled (a
    sloped line's natural overhang; flat runs over emptied areas / gaps cut back); strokes with a Thickness: their
    band only over the fill (grows inward, like Spam); no inside colour touching the outside: any inside part with
    nothing (filled or outline) above or below becomes outline (letters' tops / bottoms, open shapes' closers)."""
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
        if len(line) and sh.get("union"):  # (Overlaps cancel out off: the outer edge only, no outline on the strokes
            # closed inside, as before: only line pieces lying mostly on the filled notes' edge or a key beside it)
            line = line[_mostly_on(line, rim)]
        if len(line):  # (Spam / a band: over the fill only; else past it only beside a filled key)
            line = _within(line, filled if inside or wide else beside)
        parts.append(line)
    line = merged_rows(np.concatenate(parts))
    near = np.concatenate([line, shifted(line, -1), shifted(line, 1)])
    ks, ss, es = merged_by_key(filled)  # (and every stretch's first / last tick: a row never ends inside)
    ends = np.column_stack([np.concatenate([ss, es - 1]), np.concatenate([ss + 1, es]), np.concatenate([ks, ks])])
    out = merged_rows(np.concatenate([line, cut_out(edge, near), cut_out(ends.astype(np.int64), line)]))
    if inside:
        return out
    body = cut_out(filled, out)
    cover = merged_rows(np.concatenate([filled, out]))
    bare = np.concatenate([cut_out(body, shifted(cover, -1)), cut_out(body, shifted(cover, 1))])
    return merged_rows(np.concatenate([out, bare])) if len(bare) else out


def own_lines(sh, ppq, colour=None):
    """Fill / Spam "Outline": the notes of the shape's own strokes (not outline-only / fill lines; only those of
    one outline colour if given), merged per key: (thin lines', bands of strokes with a Thickness)."""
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
    """Fill / Spam "Outline": the own strokes with an outline colour (colour_of, user 2026-11-28: like Empty's) as
    [(colour, their notes over the filled notes or beside them; inside: over them only)] by colour number (where
    two colours' lines lie on each other, the lower number takes it); [] if none."""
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
    """The parts of the (start, end, key) line pieces lying on what room covers."""
    return cut_out(line, cut_out(line, room))


def _off_borders(sh, line, ppq):
    """Line pieces lying mostly on a colour border dropped: "Outline between colours" outlines those its own way,
    as before, or they stay off; the border comes from the areas' map, the line from the strokes: a few ticks
    apart, a flat one on the key beside."""
    if not len(line) or not has_areas(sh):
        return line
    b = border_lines(sh, ppq)
    if not len(b):
        return line
    b = np.column_stack([b[:, 0] - 2, b[:, 1] + 2, b[:, 2]])
    return line[~_mostly_on(line, np.concatenate([b, shifted(b, -1), shifted(b, 1)]))]


def _mostly_on(line, others):
    """Which of the merged (start, end, key) line pieces (sorted, as merged_rows gives) lie more than half on what
    the others cover."""
    off = cut_out(line, others)
    left = np.zeros(len(line), np.int64)  # (each piece's ticks off the others)
    if len(off):
        ks, ss, es = merged_by_key(off)
        big = np.int64(1) << 40
        at = np.searchsorted(line[:, 2] * big + line[:, 0], ks * big + ss, "right") - 1
        np.add.at(left, at, es - ss)
    return 2 * left < line[:, 1] - line[:, 0]


def _spans_overlap(spans):
    """True when two (start, end, key) stretches on one key overlap. Sorted by key then start, any overlap shows
    between neighbours (a later start inside an earlier stretch is inside the one right before it too)."""
    if len(spans) < 2:
        return False
    s, e, k = spans[:, 0], spans[:, 1], spans[:, 2]
    same = k[1:] == k[:-1]
    if not np.all((k[1:] > k[:-1]) | (same & (s[1:] >= s[:-1]))):  # (already in order: the usual case, no sort)
        from files.speed import key_sort
        o = key_sort(np.ascontiguousarray(k), np.ascontiguousarray(s))
        s, e, k = s[o], e[o], k[o]
        same = k[1:] == k[:-1]
    return bool(np.any(same & (s[1:] < e[:-1])))


def cut_out(spans, others):
    """(start, end, key) stretches with the time the others cover on the same key taken out."""
    import bisect
    ks, ss, es = merged_by_key(others)
    fast = compiled("cut_rows") if isinstance(spans, np.ndarray) and spans.dtype == np.int64 else None
    if fast is not None and spans.ndim == 2 and spans.shape[1] == 3 and not _spans_overlap(spans):
        # (the same, as a compiled loop: 480 steps
        # of Ripples / Nested spent seconds here, 11-16). Room for spans + others pieces: each other's start lies
        # inside at most one span when a key's spans don't overlap (overlapping ones = the plain way below:
        # one other could split several, past the room = the loop refused and its twin failed, 2026-11-28)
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
        # (the others on a key are sorted and don't overlap: start at the first one ending past s, stop at the first
        # starting at or past e; every span with every other on its key grew with the square on long rows)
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
# A custom shape can hold notes pasted from another program instead of a drawing: sh["notes"] = the notes packed
# (pack_notes), sh["strokes"] = just the box's outline. In the box a note runs from u = start / T to end / T at
# v = (row + 0.5) / K (T = the last note's end in ticks, K = keys from the lowest to the highest), so moving,
# stretching, flipping and turning the box moves the notes with it. sh["own_vel"]: the notes keep their own
# velocities (until the velocity is changed in Spiderweb). Each note also remembers its track (which copied track
# it came from): with Multi channel every track gets a channel of its own (engine.render, tracks_apart).

BOX_STROKE = {"kind": "poly", "pts": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]}
TRACKS = "t:"  # packed notes starting with this have the track column (the first test version didn't)
_unpacked = {}


WIDE = "w:"  # (... with 64-bit numbers: notes spanning past 2^31 ticks, a huge-tick MIDI's Extract; hunt 2026-11-26)
_I4 = np.iinfo(np.int32)


def pack_notes(rows):
    """(start, end, row, velocity, track) rows -> text for the save file (zlib, base64). 32-bit numbers ("t:") as
    always; a number past them (ticks over 2^31 from the box's start) = 64-bit ("w:"), the same text otherwise."""
    a = np.asarray(rows, np.int64)
    if a.size and (a.min() < _I4.min or a.max() > _I4.max):
        return WIDE + base64.b64encode(zlib.compress(a.astype("<i8").tobytes(), 1)).decode("ascii")
    return TRACKS + base64.b64encode(zlib.compress(a.astype("<i4").tobytes(), 1)).decode("ascii")


def unpack_notes(text):
    """pack_notes' text -> (start, end, row, velocity, track) int64 rows (remembered: it's asked for often)."""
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
    """True if text is packed notes Spiderweb can use."""
    try:
        rows = unpack_notes(text)
    except (TypeError, ValueError, zlib.error):
        return False
    return (len(rows) > 0 and (rows[:, 0] >= 0).all() and (rows[:, 1] > rows[:, 0]).all() and (rows[:, 2] >= 0).all()
            and (rows[:, 2] <= 10 ** 4).all()  # (engine.KEYS_FAR: key rows past it are a changed file)
            and (rows[:, 3] >= 1).all() and (rows[:, 3] <= 127).all() and (rows[:, 4] >= 0).all())


def notes_shape(notes, ppq, name):
    """(tick, gate, key, velocity, track) rows -> the settings of a custom shape holding them (see above), its box
    starting at the first note's tick / ppq beats and the lowest key."""
    t0, k0 = int(notes[:, 0].min()), int(notes[:, 2].min())
    rows = np.column_stack([notes[:, 0] - t0, notes[:, 0] - t0 + notes[:, 1], notes[:, 2] - k0, notes[:, 3],
                            notes[:, 4]])
    b0, b1 = t0 / ppq, (t0 + int(rows[:, 1].max())) / ppq
    vel = max(1, min(127, round(float(notes[:, 3].mean()))))
    return dict(kind="custom", name=name, strokes=[dict(BOX_STROKE)], fill="empty", notes=pack_notes(rows),
                own_vel=True, vel0=vel, vel1=vel, pts=box_frame(b0, k0 - 0.5, b1, k0 + 0.5 + int(rows[:, 2].max())))


def notes_resampled(sh):
    """Is a plain-notes shape's box turned, slanted or not its notes' own height any more (taller / shorter)? Then
    it's sampled like a turned image (merge.turned_notes; user, 2026-10-12: tilted notes left gaps and
    staircases). Moved, flipped or stretched sideways = its notes exactly (block_notes)."""
    if not frame_upright(sh["pts"]):
        return True
    rows = unpack_notes(sh["notes"])
    return abs(abs(sh["pts"][2][1] - sh["pts"][0][1]) - float(rows[:, 2].max() + 1)) > 1e-6


def block_shift(sh, ppq, rows=None):
    """A pasted-notes shape (not a picture) only MOVED since pasted: (ticks, keys) every note is shifted by, else
    None (block_notes: then its notes are exactly its packed rows shifted)."""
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
    """A pasted-notes shape's (start, end, pitch, velocity, track) notes where its box is now. Each note is a flat
    line in the box; a stretched / turned box makes them like any line (a note turned upright = 1-tick notes up the
    keys)."""
    rows = unpack_notes(sh["notes"])
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    t_all, k_all = float(rows[:, 1].max()), float(rows[:, 2].max() + 1)
    if "picture" in sh:  # (a picture's box is its whole grid, even where its edges are see-through)
        t_all, k_all = (float(n) for n in sh["picture"]["grid"])
    else:  # (only moved: upright, its notes' own size, on a tick and a key = every note shifted by as much; the
        # same notes as the way below, checked on random boxes, dev/scratch/lag_block.py; 3 M notes 0.5 s -> quick)
        got = block_shift(sh, ppq, rows)
        if got is not None:
            T0, K0 = got
            return np.column_stack([rows[:, 0] + T0, rows[:, 1] + T0, rows[:, 2] + K0, rows[:, 3], rows[:, 4]])
    fast = compiled("block_fill")
    if fast is not None and hasattr(fast, "block_notes"):  # (compiled, notes on several cores: the same notes)
        got = fast.block_notes(rows, np.array([b0, p0, ub, up, vb, vp, t_all, k_all, ppq, ROW_EDGE], np.float64))
        if got is not None:
            return got
    v = (rows[:, 2] + 0.5) / k_all
    ends = []
    for u in (rows[:, 0] / t_all, rows[:, 1] / t_all):
        ends.append(np.column_stack([(b0 + u * ub + v * vb) * ppq, p0 + u * up + v * vp]))
    a, b = ends
    swap = (a[:, 0] > b[:, 0]) | ((a[:, 0] == b[:, 0]) & (a[:, 1] > b[:, 1]))  # every note left to right
    a, b = np.where(swap[:, None], b, a), np.where(swap[:, None], a, b)
    n = len(rows)
    raw, per = parts_notes(np.stack([a, b], axis=1).reshape(-1, 2), np.arange(n) * 2, np.zeros(n, bool), counts=True)
    return np.column_stack([raw, np.repeat(rows[:, 3:5], per, axis=0)])


# (moved: the chop block lives in custom_chop.py; imported last so it sees every helper above)
from notes import custom_chop as _chop  # noqa: E402
from notes.custom_chop import (chop, chop_count, chop_even, chop_grid, chop_keys, chop_outline, chop_rows,  # noqa: E402,F401
                               coloured_strokes, edge_gate, edge_inner, edge_loops, gate_ticks, grow_inward,
                               inner_ticks, inside_rows, keys_chopped, near_edge, outline_groups, outline_spam,
                               range_spans, set_key_top, spam_gate, span_of, stretch_of, stroke_groups, thicker,
                               with_band, _same)
