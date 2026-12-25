"""Text shapes: typed text in an installed font, turned into a custom shape (custom.py) of the letters' outlines.

A text shape is a custom shape with sh["text"] = its settings (TEXT_DEFAULTS plus "text", "bbox", "cap", "k",
"holes", maybe "anchor": the click it was typed at, in the box's 0..1; the part of the text Align picks sits
there, e.g. Left = its first note starts there and its lowest note is on that key, onto_anchor). The letters are laid out in em units (fonts.py: 1.0 = font size, y up from the first line's baseline);
"bbox" = where their outlines are in em units, and sh["pts"] (the custom shape's box) is where that bbox is on
the roll. So em units -> beats / pitch is known from the shape itself (text_axes), and retyping or changing a
setting keeps the text where it is, however it was moved, resized, turned or skewed.

How the letters make notes: Fill / Spam use the nonzero rule (letter parts that overlap stay filled, holes in
O / A / B stay empty) and the threshold (how much of a key's height has to be inside for that key to play there).
"grow" makes the strokes thicker (keys, can be negative) as the text looked on screen when it was typed ("k" =
beats per key then).
"""

import copy
import hashlib
import itertools
import math
import os
import weakref
from collections import deque

import numpy as np

from files.lang import tr
from notes.bezier import segments
from notes.faces import bunches as _bunches
from notes.fonts import DEFAULT_FONT, get_font

UNITS = ("font", "rows")  # font: size = em in keys; rows: capitals = that many keys
TEXT_ALIGNS = ("left", "center", "right")
DIRECTIONS = ("roll", "across", "down")
TEXT_DEFAULTS = {"font": DEFAULT_FONT,"size": 24.0, "unit": "font", "weight": 400, "italic": False, "tracking": 0.0,
                 "leading": 100.0, "align": "left", "threshold": 50.0, "grow": 0.0, "direction": "roll", "turn": 0.0,
                 "flip": False}
SUB_ROWS = 20  # threshold: 5% steps


def clean_text(tx):
    """Saved text settings -> cleaned dict, or None if broken."""
    try:
        out = {"text": str(tx.get("text", "")), "font": str(tx.get("font") or TEXT_DEFAULTS["font"])}
        for key in ("size", "tracking", "leading", "threshold", "grow", "turn"):
            out[key] = float(tx.get(key, TEXT_DEFAULTS[key]))
        if not math.isfinite(out["turn"]):
            out["turn"] = 0.0
        out["unit"] = tx.get("unit") if tx.get("unit") in UNITS else "font"
        out["align"] = tx.get("align") if tx.get("align") in TEXT_ALIGNS else "left"
        out["direction"] = tx.get("direction") if tx.get("direction") in DIRECTIONS else "roll"
        out["flip"] = bool(tx.get("flip", False))
        out["weight"] = min(1000, max(1, int(tx.get("weight", 400))))
        out["italic"] = bool(tx.get("italic", False))
        out["threshold"] = min(100.0, max(0.0, out["threshold"]))
        out["bbox"] = [float(a) for a in tx["bbox"]]
        out["cap"] = float(tx.get("cap", 0.7)) or 0.7
        out["k"] = float(tx.get("k", 1.0)) or 1.0
        out["holes"] = sorted({int(i) for i in tx.get("holes", ())})
        try:  # a bad anchor is dropped, the rest stays
            anchor = [float(a) for a in tx["anchor"]]
            if len(anchor) == 2 and all(math.isfinite(a) for a in anchor):
                out["anchor"] = anchor
                way = [float(a) for a in tx["anchor_way"]]
                if len(way) == 4 and all(math.isfinite(a) for a in way):
                    out["anchor_way"] = way
        except (KeyError, TypeError, ValueError):
            pass
        if tx.get("joined") is True:  # joined: laid out with joined letters; older texts without it are joined on open
            out["joined"] = True
        try:  # grid: line starts on whole ticks / keys (with_grid)
            grid = float(tx["grid"])
            if math.isfinite(grid) and 1e-9 <= grid <= 1e9:  # tiny grids overflow the layout (5e-324 from a file)
                out["grid"] = grid
        except (KeyError, TypeError, ValueError):
            pass
        try:
            ppq = int(tx["ppq"])
            if 1 <= ppq <= 65535:
                out["ppq"] = ppq
        except (KeyError, TypeError, ValueError):
            pass
        form = _clean_form(tx.get("form"))
        if form:  # form: kept glyphs of a letter group split from a joined line
            out["form"] = form
        if len(out["bbox"]) != 4 or not all(math.isfinite(a) for a in out["bbox"]):
            return None
        x0, y0, x1, y1 = out["bbox"]  # zero-size box: widened like build does (else divide by 0)
        if x1 - x0 < 1e-6:
            x0, x1 = x0 - 0.01, x1 + 0.01
        if y1 - y0 < 1e-6:
            y0, y1 = y0 - 0.01, y1 + 0.01
        out["bbox"] = [x0, y0, x1, y1]
        return out
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _clean_form(form):
    """Kept glyphs of a split letter group (shaping.keep_form) -> dict, or None if broken."""
    try:
        out = {"of": str(form["of"]), "font": [str(form["font"][0]), int(form["font"][1]), bool(form["font"][2])],
               "glyphs": [[str(g[0]), int(g[1])] + [float(v) for v in g[2:6]] for g in form["glyphs"]],
               "cells": [[float(a), float(b), bool(r)] for a, b, r in form["cells"]], "width": float(form["width"]),
               "rtl": bool(form["rtl"]), "pre": str(form.get("pre", "")), "post": str(form.get("post", ""))}
        nums = [v for g in out["glyphs"] for v in g[2:]] + [v for c in out["cells"] for v in c[:2]] + [out["width"]]
        if len(out["cells"]) != len(out["of"]) or not out["glyphs"] or not all(math.isfinite(v) for v in nums):
            return None
        return out
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return None


def text_font(tx):
    return get_font(tx["font"], tx["weight"], tx["italic"])


def missing_letters(tx):
    """Letters of the text no installed font has, as one string."""
    font = text_font(tx)
    return "".join(sorted({ch for ch in tx["text"] if font.missing(ch)}))


def with_arial(tx, changes):
    """Changes, plus the default font if the text's font is missing here: a shared text keeps its letters until edited,
    then is redrawn (the user is asked first, missing_font_ok)."""
    return changes if "font" in changes or text_font(tx).found else dict(changes, font=DEFAULT_FONT)


def em_keys(tx, size=None):
    """Keys per em for a size value; in rows, size is the capital height."""
    size = tx["size"] if size is None else size
    return size if tx["unit"] == "font" else size / (tx.get("cap") or text_font(tx).cap)


# ---------------------------------------------------------------- layout

def letter_matrix(tx):
    """(a, b, c, d): em point (x, y) -> (a x + b y, c x + d y); flip first, then turn (degrees, counterclockwise)."""
    t = math.radians(tx.get("turn", 0.0))
    cos, sin = (0.0 if abs(v) < 1e-12 else math.copysign(1.0, v) if abs(abs(v) - 1) < 1e-12 else v
                for v in (math.cos(t), math.sin(t)))
    f = -1.0 if tx.get("flip") else 1.0
    return cos, -sin * f, sin, cos * f


def layout(tx, info=None):
    """Text in em units -> (contours, places); info (dict, optional) gets "joined" and "glyphs". contours: (glyph no.,
    Bezier points). places: one per caret spot, with "o" origin, "cell" room, "caret" line. Direction: roll = along
    time, lines down; across = up the keys; down = along time, columns side by side."""
    font = text_font(tx)
    step = font.line_height * tx["leading"] / 100
    track = tx["tracking"] / 1000
    a, b, c, d = letter_matrix(tx)
    turn = lambda x, y: (a * x + b * y, c * x + d * y)
    asc, desc = font.ascent, font.descent
    mid = (asc - desc) / 2
    way = tx.get("direction", "roll")

    def room(adv):  # room: turned, round its middle (half its size along time / keys)
        pts = [turn(x - adv / 2, y - mid) for x, y in ((0, -desc), (adv, -desc), (adv, asc), (0, asc))]
        return max(abs(x) for x, _ in pts), max(abs(y) for _, y in pts)

    lines = tx["text"].split("\n")
    if way == "down":  # down: every slot as wide as the widest letter
        sizes = [room(font.glyph(ch)[0]) for line in lines for ch in line] or [room(0.5)]
        slot, band = 2 * max(w for w, _ in sizes), 2 * max(h for _, h in sizes)
        step = max(font.line_height, band) * tx["leading"] / 100  # columns never overlap at 100%
    contours, places = [], []
    g = 0
    form = kept_form(tx)
    grid = tx.get("grid")
    if info is not None:
        info["glyphs"] = []
    for n, line in enumerate(lines):
        if way != "down" and (form or joined(line)):  # joined / right-to-left lines go to shaping.py; Down keeps
        # letters one by one, as typed
            if info is not None:
                info["joined"] = True
            g = _joined_line(font, line, n, step, track, mid, desc, asc, (a, b, c, d), way, tx["align"],
                             contours, places, g, form, info, grid)
            continue
        xs, x, prev = [], 0.0, None
        for ch in line:
            if prev is not None:
                x += font.kerning.get((prev, ch), 0.0) + track
            xs.append(x)
            x += font.glyph(ch)[0]
            prev = ch
        shift = line_shift(tx["align"], x, False, grid) if way != "down" else 0.0
        for k in range(len(line) + 1):
            adv = font.glyph(line[k])[0] if k < len(line) else 0.0
            cx, cy = turn(adv / 2, mid)  # where the letter's middle goes once turned
            edge = None
            if way == "down":
                s0 = k * (slot + track)
                h = room(adv)[1]
                at = (s0 + slot / 2, n * step + {"left": h, "center": band / 2, "right": band - h}[tx["align"]])
                o = (at[0] - cx, at[1] - cy)
                edge = [(s0, n * step), (s0 + slot, n * step), (s0 + slot, n * step + band), (s0, n * step + band)]
            elif way == "across":
                pos = (xs[k] if k < len(line) else x) + shift
                o = (-n * step + mid - cx, pos + adv / 2 - cy)
            else:  # unturned: exact start, no rounding
                o = ((xs[k] if k < len(line) else x) + shift + adv / 2 - cx, -n * step + mid - cy)
                if (a, b, c, d) == (1.0, 0.0, 0.0, 1.0):
                    o = ((xs[k] if k < len(line) else x) + shift, -n * step)
            put = lambda x, y: (o[0] + a * x + b * y, o[1] + c * x + d * y)
            cell = edge or [put(x, y) for x, y in ((0, -desc), (adv, -desc), (adv, asc), (0, asc))]
            caret = [edge[0], edge[3]] if edge else [put(0, -desc), put(0, asc)]
            places.append({"o": o, "cell": cell, "caret": caret})
            if k < len(line):
                for cont in font.glyph(line[k])[1]:
                    contours.append((g, [list(put(px, py)) for px, py in cont]))
                if info is not None:
                    info["glyphs"].append((n, None, ("g", g)))
                g += 1
    return contours, places


def kept_form(tx):
    """tx["form"] if it still fits the text and the packages load, else None."""
    form = tx.get("form")
    if not form or form.get("of") != tx["text"] or "\n" in tx["text"]:
        return None
    from notes import shaping
    return form if shaping.available() else None


def joined(line):
    """True if the line needs joined / right-to-left layout and both packages load."""
    from notes import shaping
    return shaping.needs_shaping(line) and shaping.available()


def no_joining(text):
    """True if the text needs joining but the packages are missing (drawn one by one)."""
    from notes import shaping
    return any(shaping.needs_shaping(line) for line in text.split("\n")) and not shaping.available()


# ---------------------------------------------------------------- the caret in joined lines (as Windows' own boxes)

def caret_line(text, c):
    """(start, end) of the line holding position c."""
    end = text.find("\n", c)
    return text.rfind("\n", 0, c) + 1, len(text) if end < 0 else end


def line_stops(text, c, down=False):
    """(stops, rtl) for c's line: caret stops and right-to-left flag; (None, False) if not joined or Down."""
    s, e = caret_line(text, c)
    line = text[s:e]
    if down or not joined(line):
        return None, False
    from notes import shaping
    return [s + k for k in shaping.caret_stops(line)], shaping.line_rtl(line)


def plain_stops(text, c, down=False):
    """Caret stops on a plain line with marks, skin tones or joiners (one step each), else None. Down = letters one by
    one (user): None."""
    s, e = caret_line(text, c)
    line = text[s:e]
    if down or line.isascii():  # ASCII: nothing to group, quick exit
        return None
    from notes import shaping
    stops = shaping.caret_stops(line)
    return [s + k for k in stops] if len(stops) < len(line) + 1 else None


def plain_snap(text, c, down=False):
    """c moved back to its group start (plain_stops) when inside a group."""
    stops = plain_stops(text, c, down)
    return c if not stops or c in stops else max(k for k in stops if k < c)


def caret_step(text, c, forward, down=False):
    """Typed position one step forward or back from c: by caret stops (joined) or plain_stops; else one character."""
    stops, _ = line_stops(text, c, down)
    if stops is None:
        stops = plain_stops(text, c, down)
    if stops:
        nxt = [k for k in stops if k > c] if forward else [k for k in stops if k < c]
        if nxt:
            return nxt[0] if forward else nxt[-1]
    return max(0, min(len(text), c + (1 if forward else -1)))


def caret_snap(text, c):
    """c moved to the nearest caret stop of its line."""
    stops, _ = line_stops(text, c)
    return min(stops, key=lambda k: (abs(k - c), k)) if stops else c


def line_shift(align, width, rtl, grid):
    """Line start (em) for Align; grid: the start lands on a whole tick / key, so typed letters keep their notes (user
    2026-11-12)."""
    shift = {"left": 0.0, "center": -width / 2, "right": -width}[align]
    if not grid:
        return shift
    start = shift + width if rtl else shift
    start = round(start / grid) * grid
    return start - width if rtl else start


def with_grid(tx, axes, ppq):
    """tx with grid (a tick in em for roll, a key for across; none if turned or Down) and ppq (ticks for tick_round)."""
    _, X, Y = axes
    way = tx.get("direction", "roll")
    grid = None
    if way == "roll" and abs(X[1]) < 1e-12 and abs(X[0]) > 1e-12:
        grid = 1.0 / abs(X[0] * ppq)
    elif way == "across" and abs(Y[0]) < 1e-12 and abs(Y[1]) > 1e-12:
        grid = 1.0 / abs(Y[1])
    out = {k: v for k, v in tx.items() if k != "grid"}
    if grid:
        out["grid"] = grid
    out["ppq"] = int(ppq)
    return out


TICK_STEPS = 1024  # points land on 1/1024 ticks
TICK_LIFT = 1 / 8192  # lift past the middle: no point sits exactly between two ticks


def tick_round(b, ppq):
    """Beat of a point on 1/1024 tick, halfway ones to the later tick; never round to 9 places (notes shift when the
    text moves) (user 2026-11-12)."""
    return (math.floor(b * ppq * TICK_STEPS + 0.5) / TICK_STEPS + TICK_LIFT) / ppq


def _joined_line(font, line, n, step, track, mid, desc, asc, m, way, align, contours, places, g, form=None,
                 info=None, grid=None):
    """Line n with joined letters -> contours and places (as layout); turns each joined piece as one (user 2026-11-12);
    returns the next glyph number."""
    from notes import shaping
    a, b, c, d = m
    turn = lambda x, y: (a * x + b * y, c * x + d * y)
    sl = None
    if form:
        sl = shaping.kept_line(font, form) or shaping.shape_line(font, line, track, (form["pre"], form["post"]))
    if sl is None:
        sl = shaping.shape_line(font, line, track)
    shift = line_shift(align, sl["width"], sl["rtl"], grid)
    plain = way == "roll" and m == (1.0, 0.0, 0.0, 1.0)  # unturned: exact starts
    span = {}  # left and right edge of each piece
    for (gx, adv, _, _), p in zip(sl["glyphs"], sl["pieces"]):
        lo, hi = span.get(p, (gx, gx + adv))
        span[p] = (min(lo, gx), max(hi, gx + adv))

    def origin(pos, adv):  # where a letter's (0, 0) goes, as in layout
        cx, cy = turn(adv / 2, mid)
        if way == "across":
            return (-n * step + mid - cx, pos + adv / 2 - cy)
        if m == (1.0, 0.0, 0.0, 1.0):
            return (pos, -n * step)
        return (pos + adv / 2 - cx, -n * step + mid - cy)

    def placed(pos, adv, p):  # origin inside its piece, turned as one
        if plain or p is None:
            return origin(pos + shift, adv)
        lo, hi = span[p]
        o = origin(lo + shift, hi - lo)
        return (o[0] + a * (pos - lo), o[1] + c * (pos - lo))

    def putter(o):
        return lambda x, y: (o[0] + a * x + b * y, o[1] + c * x + d * y)

    char_piece = shaping.piece_of(sl, len(line)) if sl["glyphs"] else [None] * len(line)
    for (x0, x1, rtl), p in zip(sl["cells"], char_piece):
        adv = x1 - x0
        o = placed(x0, adv, p)
        put = putter(o)
        side = adv if rtl else 0.0
        places.append({"o": o, "cell": [put(x, y) for x, y in ((0, -desc), (adv, -desc), (adv, asc), (0, asc))],
                       "caret": [put(side, -desc), put(side, asc)], "rtl": rtl})
    # line end: after the last letter's far side (as Windows' boxes); one-direction lines at their left / right end
    if sl["cells"]:
        x0, x1, rtl = sl["cells"][-1]
        end = x0 if rtl else x1
    else:
        end = 0.0 if sl["rtl"] else sl["width"]
    o = origin(end + shift, 0.0)
    put = putter(o)
    places.append({"o": o, "cell": [put(0, -desc), put(0, -desc), put(0, asc), put(0, asc)],
                   "caret": [put(0, -desc), put(0, asc)], "rtl": sl["rtl"]})
    for (gx, adv, conts, cl), p in zip(sl["glyphs"], sl["pieces"]):
        put = putter(placed(gx, adv, p))
        for cont in conts:
            contours.append((g, [list(put(px, py)) for px, py in cont]))
        if info is not None:
            info["glyphs"].append((n, cl, ("p", n, p)))
        g += 1
    return g


def flatten(pts, tol=0.004):
    """Bezier curve -> points; straight pieces get one step, bends more."""
    out = [tuple(pts[0])]
    for p0, p1, p2, p3 in segments(pts):
        bend = max(_line_dist(p1, p0, p3), _line_dist(p2, p0, p3))
        n = 1 if bend < 1e-9 else max(2, min(24, math.ceil(math.sqrt(bend / tol) * 2)))
        for i in range(1, n + 1):
            t = i / n
            a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
            out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def _line_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    ll = math.hypot(dx, dy)
    if ll < 1e-12:
        return math.dist(p, a)
    return abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / ll


def area(poly):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:])) / 2


def winding(poly, x, y):
    w = 0
    for (xa, ya), (xb, yb) in zip(poly, poly[1:]):
        if (ya <= y) != (yb <= y) and x < xa + (xb - xa) * (y - ya) / (yb - ya):
            w += 1 if yb > ya else -1
    return w


def find_holes(contours, flat=None):
    """Indexes of hole contours (inside an odd number of the same letter's contours). flat: flatten() output per
    contour, optional."""
    flat = [flatten(c) for _, c in contours] if flat is None else flat
    same = {}  # only the same letter's contours are checked
    for i, (g, _) in enumerate(contours):
        same.setdefault(g, []).append(i)
    holes = []
    for i, (g, _) in enumerate(contours):
        x, y = flat[i][0]
        depth = sum(1 for j in same[g] if j != i and winding(flat[j], x, y))
        if depth % 2:
            holes.append(i)
    return holes


# ---------------------------------------------------------------- em units <-> the roll

def text_axes(sh):
    """sh -> axes (O, X, Y): em (x, y) on the roll = O + x X + y Y (beats, pitch)."""
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    x0, y0, x1, y1 = sh["text"]["bbox"]
    w, h = x1 - x0, y1 - y0
    U, V = ((b1 - b0) / w, (p1 - p0) / w), ((b2 - b0) / h, (p2 - p0) / h)
    O = (b0 - x0 * U[0] - y0 * V[0], p0 - x0 * U[1] - y0 * V[1])
    return O, U, V


def new_axes(tx, b, p, k):
    """Axes for new text at (b, p): baseline half a key below p, so capitals sit on the clicked key and up."""
    e = em_keys(tx)
    return (b, p - 0.5), (e * k, 0.0), (0.0, e)


def axes_em(axes, k):
    """Keys per em along the axes; k = beats per key as typed."""
    _, X, Y = axes
    return math.hypot(Y[0] / k, Y[1])


def scale_axes(axes, f):
    O, X, Y = axes
    return O, (X[0] * f, X[1] * f), (Y[0] * f, Y[1] * f)


def to_roll(axes, x, y):
    O, X, Y = axes
    return (O[0] + x * X[0] + y * Y[0], O[1] + x * X[1] + y * Y[1])


def from_roll(axes, b, p):
    """(beat, pitch) -> em units, or None if the axes are flat."""
    O, X, Y = axes
    det = X[0] * Y[1] - X[1] * Y[0]
    if abs(det) < 1e-15:
        return None
    db, dp = b - O[0], p - O[1]
    return ((db * Y[1] - dp * Y[0]) / det, (X[0] * dp - X[1] * db) / det)


class Strokes(list):
    """Strokes with .fp, a fingerprint of their points (engine.shape_key uses it), good while strokes_token says so.
    RULE: never change points in place, replace the strokes. Deepcopy keeps it; slices, +, copy.copy, pickle, files give
    a plain list."""

    def __init__(self, items=(), fp=None):
        super().__init__(items)
        self.fp = fp
        self.guard = [(st, st.get("pts"), len(st.get("pts") or ())) for st in self]

    def __deepcopy__(self, memo):
        new = Strokes([copy.deepcopy(st, memo) for st in self], self.fp if self.valid() else None)
        memo[id(self)] = new
        return new

    def __reduce__(self):  # pickle / copy.copy: plain list, no fingerprint
        return list, (list(self),)

    def valid(self):
        if self.fp is None or len(self.guard) != len(self):
            return False
        for st, (s0, p0, n0) in zip(self, self.guard):
            if st is not s0 or type(st) is not dict or len(st) != 2 or st.get("kind") != "curve":
                return False
            p = st.get("pts")
            if p is not p0 or len(p) != n0:
                return False
        return True


def _changed(name):
    def method(self, *a, **k):
        self.fp = None  # list changed: fingerprint no longer matches
        return getattr(list, name)(self, *a, **k)
    return method


for _name in ("append", "extend", "insert", "remove", "pop", "clear", "sort", "reverse", "__setitem__",
              "__delitem__", "__iadd__", "__imul__"):
    setattr(Strokes, _name, _changed(_name))

_live = weakref.WeakValueDictionary()  # fingerprint -> Strokes (engine.from_key uses it)
_kept = deque(maxlen=4)  # last few kept alive, so from_key finds them


def fingerprint(P, off):
    """Hash of curve points P (N, 2) and their start offsets off."""
    return hashlib.blake2b(np.ascontiguousarray(P, float).tobytes() + np.asarray(off, np.int64).tobytes(),
                           digest_size=16).hexdigest()


def tagged(strokes):
    """A text's curve strokes as Strokes with their fingerprint; other strokes unchanged."""
    if type(strokes) is Strokes or not strokes or any(type(st) is not dict or len(st) != 2 or
                                                      st.get("kind") != "curve" for st in strokes):
        return strokes
    from notes import textfast
    try:
        return Strokes(strokes, fingerprint(*textfast.points_of([st["pts"] for st in strokes])))
    except (TypeError, ValueError):
        return strokes


def tag_texts(shapes):
    """Tag the strokes of every text in shapes."""
    for sh in shapes:
        if isinstance(sh.get("text"), dict) and isinstance(sh.get("strokes"), list):
            sh["strokes"] = tagged(sh["strokes"])


def strokes_token(strokes):
    """Fingerprint of strokes still valid (Strokes.valid), else None."""
    if type(strokes) is Strokes and strokes.valid():
        if _live.get(strokes.fp) is not strokes:
            _live[strokes.fp] = strokes
            _kept.append(strokes)
        return strokes.fp
    return None


def strokes_of(fp):
    """The Strokes for a fingerprint, or None if gone."""
    return _live.get(fp)


def build(sh, tx, axes, ppq=None):
    """Lay out tx at axes into sh; False (sh unchanged) if nothing shows."""
    from notes import textfast
    if ppq:
        tx = with_grid(tx, axes, ppq)
    info = {}
    contours, _ = layout(tx, info)
    if not contours:
        return False
    P, off = textfast.points_of([c for _, c in contours])
    if BATCH:
        flat, counts = textfast.flatten_many(P, off, 0.004)
        x0, x1 = float(flat[:, 0].min()), float(flat[:, 0].max())
        y0, y1 = float(flat[:, 1].min()), float(flat[:, 1].max())
        flat = textfast.split_points(flat, counts)
    else:
        flat = [flatten(c) for _, c in contours]
        pts = [p for f in flat for p in f]
        x0, x1 = min(x for x, _ in pts), max(x for x, _ in pts)
        y0, y1 = min(y for _, y in pts), max(y for _, y in pts)
    if x1 - x0 < 1e-6:
        x0, x1 = x0 - 0.01, x1 + 0.01
    if y1 - y0 < 1e-6:
        y0, y1 = y0 - 0.01, y1 + 0.01
    w, h = x1 - x0, y1 - y0
    # unrounded: text_polys rounds the letters' spots
    U = np.empty_like(P)
    U[:, 0] = (P[:, 0] - x0) / w
    U[:, 1] = (P[:, 1] - y0) / h
    sh["strokes"] = Strokes(({"kind": "curve", "pts": pts} for pts in textfast.split_points(U, np.diff(off))),
                            fingerprint(U, off))
    sh["pts"] = [list(to_roll(axes, x0, y0)), list(to_roll(axes, x1, y0)), list(to_roll(axes, x0, y1))]
    font = text_font(tx)
    sh["text"] = dict(tx, bbox=[x0, y0, x1, y1], cap=font.cap, holes=find_holes(contours, flat))
    sh["text"].pop("joined", None)
    if info.get("joined"):  # old texts have no flag: see rejoin_old
        sh["text"]["joined"] = True
    sh["name"] = text_name(tx["text"])
    return True


def needs_rejoin(tx):
    """True for a text saved before joined letters (1.7.2) that needs them and whose font is installed; with a missing
    font it stays as saved and is joined when edited (user 2026-11-12)."""
    return (tx.get("direction", "roll") != "down" and not tx.get("joined") and not tx.get("form")
            and any(joined(line) for line in tx["text"].split("\n")) and text_font(tx).found)


def rejoin_old(shapes, notes_of, ppq):
    """Re-lay old texts with joined letters on open (user 2026-11-12); returns how many changed."""
    done = 0
    for sh in shapes:
        tx = sh.get("text")
        if not isinstance(tx, dict) or sh.get("cut") or not needs_rejoin(tx):
            continue
        was = copy.deepcopy(sh)
        try:
            if rebuild(sh, dict(tx), text_axes(sh), notes_of, ppq):
                done += 1
        except Exception as e:  # noqa: BLE001 (a text that can't be laid out again stays as it was saved; logged)
            sh.clear()
            sh.update(was)
            from files import errors
            errors.write_log(type(e), e, e.__traceback__, "(joining an old text's letters)")
    return done


def frame_uv(pts, b, p):
    """(beat, pitch) -> 0..1 spot inside the box, or None if the box is flat."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    return from_roll(((b0, p0), (b1 - b0, p1 - p0), (b2 - b0, p2 - p0)), b, p)


def anchor_at(sh):
    """The anchor's (beat, pitch) on the roll, or None (no anchor: stays put). Kept in box units, so moving / resizing
    the text takes it along."""
    uv = sh["text"].get("anchor")
    if not uv:
        return None
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    u, v = uv
    return (b0 + u * (b1 - b0) + v * (b2 - b0), p0 + u * (p1 - p0) + v * (p2 - p0))


def frame_way(pts):
    """Unit steps the box's sides point along: same after move or stretch, changed by turn, flip or skew."""
    (b0, p0), (b1, p1), (b2, p2) = pts
    out = []
    for db, dp in ((b1 - b0, p1 - p0), (b2 - b0, p2 - p0)):
        n = math.hypot(db, dp) or 1.0
        out += [round(db / n, 6), round(dp / n, 6)]
    return out


def letter_notes(sh, notes_of):
    """Notes of the letters only: no Hz bass, note tool pages, gate Range / Sustain."""
    return notes_of({k: v for k, v in sh.items() if k not in ("hz", "fx", "range", "sustain", "subtract", "extend", "gate_flip")})


def whole_letter_notes(sh, notes_of, ppq):
    """letter_notes as if nothing were cut at beat 0 / key 0; the box is measured there, then moved back."""
    bs, ps = zip(*box_corners(sh["pts"]))
    ns = letter_notes(sh, notes_of)
    if min(bs) >= 0 and min(ps) >= -0.5 and (not len(ns) or (ns[:, 0].min() > 0 and ns[:, 2].min() > 0)):
        return ns
    pad_b, pad_p = max(1.0, max(bs) - min(bs)), max(2.0, max(ps) - min(ps))  # turned letters reach past the box
    st = math.ceil((pad_b - min(bs)) * ppq) if min(bs) < pad_b else 0
    sk = math.ceil(pad_p - min(ps)) if min(ps) < pad_p else 0
    if not st and not sk:
        return letter_notes(sh, notes_of)
    pts = sh["pts"]
    sh["pts"] = [[b + st / ppq, p + sk] for b, p in pts]
    try:
        ns = np.array(letter_notes(sh, notes_of), dtype=np.int64)
    finally:
        sh["pts"] = pts
    if len(ns):
        ns[:, 0] -= st
        ns[:, 1] -= st
        ns[:, 2] -= sk
    return ns


def box_corners(pts):
    (b0, p0), (b1, p1), (b2, p2) = pts
    return [tuple(pts[0]), tuple(pts[1]), tuple(pts[2]), (b1 + b2 - b0, p1 + p2 - p0)]


def anchor_spot(sh, notes_of, ppq):
    """Anchor to keep while rebuilding, or None; turned / flipped / skewed: the text's current spot instead (the old
    anchor made it jump)."""
    at = anchor_at(sh)
    way = sh["text"].get("anchor_way")
    if at and way and frame_way(sh["pts"]) != way:
        ns = whole_letter_notes(sh, notes_of, ppq)
        if len(ns):
            t, k = anchor_ref(sh["text"], ns)
            at = (t / ppq, k)
    return at


def keep_anchor(sh, at):
    """Store anchor at (beat, pitch) in the text's box, with which way the box points."""
    uv = frame_uv(sh["pts"], *at)
    if uv:
        sh["text"]["anchor"] = [round(uv[0], 9), round(uv[1], 9)]
        sh["text"]["anchor_way"] = frame_way(sh["pts"])
    else:
        sh["text"].pop("anchor", None)
        sh["text"].pop("anchor_way", None)


def align_parts(tx):
    """(along time, across keys) part on the anchor: 0 = start / lowest, 0.5 = middle, 1 = end / highest."""
    part = {"left": 0.0, "center": 0.5, "right": 1.0}[tx.get("align", "left")]
    return (part, 0.0) if tx.get("direction", "roll") == "roll" else (0.0, part)


def anchor_ref(tx, ns):
    """Whole (tick, key) on the anchor for notes ns, by align_parts."""
    ft, fk = align_parts(tx)
    t0, t1 = int(ns[:, 0].min()), int(ns[:, 1].max())
    k0, k1 = int(ns[:, 2].min()), int(ns[:, 2].max())
    return t0 + math.floor((t1 - t0) * ft), k0 + math.floor((k1 - k0) * fk)


def onto_anchor(sh, at, notes_of, ppq, past=(False, False)):
    """Slide the text so its align part sits on anchor at (beat, pitch); whole ticks and keys only."""
    # rough move only if off by more than a tick / key or past an edge; else measured where it is, so typed letters
    # never move (user 2026-11-12).
    ft, fk = align_parts(sh["text"])
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    corners = sh["pts"] + [[b1 + b2 - b0, p1 + p2 - p0]]
    bs, ps = [b for b, _ in corners], [p for _, p in corners]
    # past: already dragged before beat 0 / under key 0, so no edge there
    left = at[0] - ft * (max(bs) - min(bs))
    bottom = round(at[1]) - 0.5 - fk * (max(ps) - min(ps))
    left, bottom = left if past[0] else max(0.0, left), bottom if past[1] else max(-0.5, bottom)
    # whole ticks / keys: a part-tick move lands edges on other ticks
    db, dp = round((left - min(bs)) * ppq) / ppq, round(bottom - min(ps))
    # under a tick or key: measured where it is (a rough move made notes twice)
    moved = (abs(db * ppq) > 1.5 or abs(dp) > 1 or (min(bs) < 0 and not past[0])
             or (min(ps) < -0.5 and not past[1]))
    if moved:
        sh["pts"] = [[b + db, p + dp] for b, p in sh["pts"]]
    tries = 0
    while tries < 4:  # half-way edges round either way: looked at again
        ns = whole_letter_notes(sh, notes_of, ppq)  # second try: a quarter tick off that half-way spot
        if not len(ns) and not moved:  # none seen here (e.g. past the keys): rough move after all
            moved = True
            sh["pts"] = [[b + db, p + dp] for b, p in sh["pts"]]
            continue
        if not len(ns):
            break
        t, k = anchor_ref(sh["text"], ns)
        dt, dk = round(at[0] * ppq) - t, round(at[1]) - k
        # typing never cuts letters (user 2026-11-12, picked A): stops at beat 0 / key 0 and grows the other way
        dt = dt if past[0] else max(dt, -int(ns[:, 0].min()))
        dk = dk if past[1] else max(dk, -int(ns[:, 2].min()))
        if not dt and not dk:
            break
        nudge = 0.25 if tries == 1 and dt else 0.0
        sh["pts"] = [[b + (dt + nudge) / ppq, p + dk] for b, p in sh["pts"]]
        tries += 1
    keep_anchor(sh, at)


def rebuild(sh, tx, axes, notes_of, ppq):
    """build, then keep the text on its anchor (if any)."""
    at = anchor_spot(sh, notes_of, ppq)
    past = past_edges(sh, notes_of, ppq) if at else (False, False)
    if past[0] or past[1]:  # past an edge: kept where it sits, not where clicked
        ns = whole_letter_notes(sh, notes_of, ppq)  # so a drag doesn't jump back to its old click
        if len(ns):
            t, k = anchor_ref(sh["text"], ns)
            at = (t / ppq if past[0] else at[0], k if past[1] else at[1])
    if not build(sh, tx, axes, ppq):
        return False
    if at:
        onto_anchor(sh, at, notes_of, ppq, past)
    return True


def past_edges(sh, notes_of, ppq):
    """(before beat 0, under key 0): the text already reaches there; typing never pulls it back (user 2026-11-12)."""
    bs, ps = zip(*box_corners(sh["pts"]))
    if min(bs) >= 0 and min(ps) >= -0.5:
        return False, False
    ns = whole_letter_notes(sh, notes_of, ppq)
    if not len(ns):
        return min(bs) < 0, min(ps) < -0.5
    return int(ns[:, 0].min()) < 0, int(ns[:, 2].min()) < 0


def set_anchor(sh, notes_of, ppq):
    """Put the anchor where the text sits now (nothing moves)."""
    ns = letter_notes(sh, notes_of)
    if len(ns):
        t, k = anchor_ref(sh["text"], ns)
        keep_anchor(sh, (t / ppq, k))


def split_letters(sh, notes_of, ppq):
    """Split into one text per letter, in place (joined groups stay as one, user 2026-11-12); spaces go; [] if nothing
    to split."""
    from notes import shaping
    tx, (O, X, Y) = sh["text"], text_axes(sh)
    info = {}
    contours, places = layout(tx, info)  # place j = where character j went
    first = {}
    for g, pts in contours:
        first.setdefault(g, pts[0])
    groups = {}  # (line, letter group) -> its glyph numbers
    for g, (n, cl, _) in enumerate(info["glyphs"]):
        if cl is not None:
            groups.setdefault((n, cl), []).append(g)
    base = {k: v for k, v in tx.items() if k not in ("anchor", "anchor_way", "bbox", "holes", "joined", "form")}
    font, out, j0 = text_font(tx), [], 0

    def put_one(letter, at):
        one = copy.deepcopy({k: v for k, v in sh.items() if k not in ("strokes", "pts", "text", "name")})
        if build(one, letter, (to_roll((O, X, Y), *at), X, Y)):
            set_anchor(one, notes_of, ppq)
            out.append(one)

    for n, line in enumerate(tx["text"].split("\n")):
        if any((n, c) in groups for c in range(len(line))):  # line has joined letters: laid out joined
            sl = shaping.shape_line(font, line, tx["tracking"] / 1000)
            for c, e, ks in shaping.cluster_parts(sl, len(line)):
                was = next((first[g] for g in groups.get((n, c), ()) if g in first), None)
                if was is None:  # a space: nothing to see
                    continue
                form = shaping.keep_form(font, line, sl, c, e, ks)
                letter = dict(base, text=line[c:e], **({"form": form} if form else {}))
                own = layout(letter)[0]
                if own:  # its own drawing moved onto its place in the whole text
                    put_one(letter, (was[0] - own[0][1][0][0], was[1] - own[0][1][0][1]))
        else:
            for k, ch in enumerate(line):
                j = j0 + k
                letter = dict(base, text=ch)
                own = layout(letter)[1][0]["o"]  # where it goes alone, moved onto its place in the whole text
                put_one(letter, (places[j]["o"][0] - own[0], places[j]["o"][1] - own[1]))
        j0 += len(line) + 1
    return out


def to_custom(sh):
    """Turn into a plain custom shape, letters looking the same; overlapping joined pieces become one outline each
    (Overlaps cancel out would cost too much memory)."""
    from notes.custom import refit, stroke_points
    from notes.hzbass import left_edge, shifted_hz
    left = left_edge(sh)  # Hz tones count from here (Grow included): they stay on their beats
    sh["strokes"] = list(sh["strokes"])  # no Strokes tag: strokes get edited
    tx = sh.pop("text")
    x0, y0, x1, y1 = tx["bbox"]
    info = {}
    cons = layout(tx, info)[0]
    groups = [info["glyphs"][g][2] for g, _ in cons]
    # outlines as straight steps, never font curves: 48 steps a curve made 2.9 M points for 800 letters (user
    # 2026-11-12, picked this)
    polys = text_polys(dict(sh, text=tx))
    sh["strokes"] = [{"kind": "poly", "pts": [list(frame_uv(sh["pts"], b, p)) for b, p in poly]} for poly in polys]
    if len(groups) == len(sh["strokes"]):
        groups = _merge_joined(sh, cons, groups, (x0, y0, x1 - x0, y1 - y0))
    sh["round"] = (y1 - y0) / (x1 - x0)  # the letters' own look: the outline gate shrinks them the same way
    refit(sh)
    if sh.get("hz"):
        sh["hz"] = shifted_hz(sh["hz"], left - left_edge(sh))
    loops = [[tuple(p) for p in stroke_points(st)] for st in sh["strokes"]]
    if len(groups) == len(loops) and parts_overlap(loops, groups):
        sh["union"] = True
        sh["areas"] = empty_areas(loops)


def _merge_joined(sh, cons, groups, box):
    """Each overlapping joined piece becomes one outline in the strokes' 0..1 box; returns the new group names, one per
    stroke."""
    from notes.poly_union import union
    x0, y0, w, h = box
    pieces = {}
    for i, g in enumerate(groups):
        if g[0] == "p":
            pieces.setdefault(g, []).append(i)

    def poly(i):
        st = sh["strokes"][i]
        if st["kind"] == "poly":
            return [tuple(p) for p in st["pts"]]
        return [((x - x0) / w, (y - y0) / h) for x, y in flatten(cons[i][1], 0.001)]

    # pieces of 2+ outlines, even ones only touching, count as crossing later
    merged = {g: union([poly(i) for i in idx]) for g, idx in pieces.items() if len(idx) > 1}
    if not merged:
        return groups
    strokes, out, done = [], [], set()
    for st, g in zip(sh["strokes"], groups):
        if g in merged:
            for k, loop in enumerate(merged.pop(g)):  # at its first stroke's place; the piece's others go
                strokes.append({"kind": "poly", "pts": [list(p) for p in loop]})
                out.append(("u", g, k))  # each its own: no overlap any more
            done.add(g)
        elif g not in done:
            strokes.append(st)
            out.append(g)
    sh["strokes"] = strokes
    return out


CROSS_ROWS = 64  # pieces checked at a time (parts_overlap)


def any_self_crossing(loops):
    """True if an outline crosses itself: parts_overlap's crosses(p, p), for all outlines at once."""
    segs, owner = [], []
    for n, p in enumerate(loops):
        a = np.asarray(p, float).reshape(-1, 2)
        if len(a) >= 2:
            segs.append(np.hstack([a[:-1], a[1:]]))
            owner.append(np.full(len(a) - 1, n))
    if not segs:
        return False
    S = np.vstack(segs)
    L = np.concatenate(owner)
    xlo, xhi = np.minimum(S[:, 0], S[:, 2]), np.maximum(S[:, 0], S[:, 2])
    ylo, yhi = np.minimum(S[:, 1], S[:, 3]), np.maximum(S[:, 1], S[:, 3])
    # pieces sorted along x or y per outline; each takes the way with fewer pairs
    N = len(S)
    starts = np.searchsorted(L, np.arange(len(loops) + 1), "left").tolist()
    ways = []
    for lo, hi in ((xlo, xhi), (ylo, yhi)):
        order = np.lexsort((lo, L))  # sorted position -> piece
        slo, shi = lo[order], hi[order]
        stop = np.empty(N, np.int64)
        for n in range(len(loops)):  # each outline's own sorted list
            s, e = starts[n], starts[n + 1]
            if e > s:
                stop[s:e] = s + np.searchsorted(slo[s:e], shi[s:e], "right")
        count = np.maximum(stop - np.arange(N) - 1, 0)  # partners after each sorted position
        ways.append((order, count, np.add.reduceat(count, starts[:-1]) if N else count))
    blocks = []
    for n in range(len(loops)):
        s, e = starts[n], starts[n + 1]
        if e - s < 2:
            continue
        order, count, _ = ways[0] if ways[0][2][n] <= ways[1][2][n] else ways[1]
        c = count[s:e]
        pos = np.repeat(np.arange(s, e), c)
        other = np.repeat(np.arange(s, e) + 1, c) + (np.arange(int(c.sum())) - np.repeat(np.cumsum(c) - c, c))
        blocks.append((order[pos], order[other]))
    for i, j in blocks:
        ok = (xhi[j] >= xlo[i]) & (xlo[j] <= xhi[i]) & (yhi[j] >= ylo[i]) & (ylo[j] <= yhi[i])
        i, j = i[ok], j[ok]
        if not len(i):
            continue
        ax, ay, bx, by = S[i, 0], S[i, 1], S[i, 2], S[i, 3]
        cx, cy, dx, dy = S[j, 0], S[j, 1], S[j, 2], S[j, 3]  # tested both ways round, as crosses() does
        for (ax, ay, bx, by), (cx, cy, dx, dy) in (((ax, ay, bx, by), (cx, cy, dx, dy)),
                                                   ((cx, cy, dx, dy), (ax, ay, bx, by))):
            d1 = (dx - cx) * (ay - cy) - (dy - cy) * (ax - cx)
            d2 = (dx - cx) * (by - cy) - (dy - cy) * (bx - cx)
            d3 = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
            d4 = (bx - ax) * (dy - ay) - (by - ay) * (dx - ax)
            if ((d1 * d2 < 0) & (d3 * d4 < 0)).any():
                return True
    return False


def parts_overlap(loops, glyphs):
    """True if two outlines of one letter overlap with the same turn (the text fills them; even-odd would empty
    them)."""
    def crosses(a, b):  # any piece of a properly crossing one of b; shared ends don't count
        a, b = np.asarray(a, float), np.asarray(b, float)
        if len(a) < 2 or len(b) < 2:
            return False
        lo, hi = np.minimum(b[:-1], b[1:]), np.maximum(b[:-1], b[1:])
        for s in range(0, len(a) - 1, CROSS_ROWS):  # a run of a's pieces against only b's near ones: all against all
            # took ~1 s a letter
            p = a[s:s + CROSS_ROWS + 1]
            plo, phi = p.min(0), p.max(0)
            near = np.flatnonzero((hi[:, 0] >= plo[0]) & (lo[:, 0] <= phi[0]) & (hi[:, 1] >= plo[1])
                                  & (lo[:, 1] <= phi[1]))
            if not len(near):
                continue
            ax, ay, bx, by = p[:-1, 0, None], p[:-1, 1, None], p[1:, 0, None], p[1:, 1, None]  # pieces of a, as rows
            cx, cy, dx, dy = b[None, near, 0], b[None, near, 1], b[None, near + 1, 0], b[None, near + 1, 1]
            d1 = (dx - cx) * (ay - cy) - (dy - cy) * (ax - cx)
            d2 = (dx - cx) * (by - cy) - (dy - cy) * (bx - cx)
            d3 = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
            d4 = (bx - ax) * (dy - ay) - (by - ay) * (dx - ax)
            if ((d1 * d2 < 0) & (d3 * d4 < 0)).any():
                return True
        return False

    box = [(min(x for x, _ in p), min(y for _, y in p), max(x for x, _ in p), max(y for _, y in p)) for p in loops]
    if any_self_crossing(loops):  # one outline crossing itself (some fonts' A)
        return True
    same = {}  # only pairs within one letter
    for i, g in enumerate(glyphs):
        same.setdefault(g, []).append(i)
    for idx in same.values():
        for i, j in itertools.combinations(idx, 2):
            a, b = box[i], box[j]
            if a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1]:
                continue
            if (area(loops[i]) > 0) != (area(loops[j]) > 0):
                continue  # a hole and its letter: fine either way
            if crosses(loops[i], loops[j]) or winding(loops[j], *loops[i][0]) or winding(loops[i], *loops[j][0]):
                return True
    return False


SLIVER = 1e-9  # area too small to count (box 0..1 units)


def empty_areas(loops):
    """Area colour spots [u, v, 0] for areas the text leaves empty; done bunch by bunch (all at once took 23 GB,
    2026-11-12)."""
    from notes.faces import Faces
    boxes = [(min(x for x, _ in p), min(y for _, y in p), max(x for x, _ in p), max(y for _, y in p)) for p in loops]
    out = []
    for idx in _bunches(boxes):
        part = [loops[i] for i in idx]
        xs, ys, size, lab = Faces([np.ascontiguousarray(p, float).reshape(-1, 2) for p in part]).pieces()
        for g in sorted(set(lab.tolist())):
            mine = np.flatnonzero(lab == g)
            if size[mine].sum() < SLIVER:  # no room: lines lying on each other
                continue  # else the spot lands in the filled join
            k = max(mine, key=lambda i: size[i])  # its biggest piece's middle
            x, y = float(xs[k]), float(ys[k])
            if not sum(winding(loops[i], x, y) for i in idx
                       if boxes[i][0] <= x <= boxes[i][2] and boxes[i][1] <= y <= boxes[i][3]):
                out.append([round(x, 9), round(y, 9), 0])
    return out


def shown_size(tx, axes):
    """Size box number for text at these axes (follows box resizing)."""
    e = axes_em(axes, tx.get("k", 1.0))
    return e if tx["unit"] == "font" else e * (tx.get("cap") or text_font(tx).cap)


def restyle(tx, axes, changes):
    """New settings and axes; size number kept unless typed; first line's start stays put."""
    size = changes.get("size", shown_size(tx, axes))
    new = dict(tx, **changes)
    new["cap"] = text_font(new).cap
    new["size"] = size
    before = axes_em(axes, tx.get("k", 1.0))
    return new, (scale_axes(axes, em_keys(new, size) / before) if before > 1e-12 else axes)


def text_name(text):
    one = " ".join(text.split())
    return tr("text.text", one=one[:24]) if len(one) > 25 else f"“{one}”"


# ---------------------------------------------------------------- outlines -> notes

BATCH = os.environ.get("SPIDERWEB_TEXT_BATCH", "1") != "0"  # one pass for all letters; 0 = one letter at a time
BATCH_FROM = 2  # below 2 strokes one by one is quicker (10 letters: 4.3 -> 1.7 ms all at once)
_em = {}  # (strokes token, bbox) -> steps in em units; last few texts
_placed = {}  # (that + box position + grow / ppq) -> finished Polys; last few texts


def text_polys(sh):
    """Letter outlines as closed polygons (beats, pitch), grown or shrunk by grow."""
    tx = sh["text"]
    if BATCH and len(sh["strokes"]) >= BATCH_FROM:
        return _batch_polys(sh)
    x0, y0, x1, y1 = tx["bbox"]
    w, h = x1 - x0, y1 - y0
    O, X, Y = text_axes(sh)
    polys = []
    for st in sh["strokes"]:  # same steps for a split letter as for the whole
        em = flatten([(x0 + u * w, y0 + v * h) for u, v in st["pts"]], 0.001)
        polys.append([(O[0] + x * X[0] + y * Y[0], O[1] + x * X[1] + y * Y[1]) for x, y in em])
    grow = tx.get("grow", 0.0)
    if grow:
        k = tx.get("k", 1.0)
        holes = set(tx.get("holes", ()))
        before, way = polys, sum(area(p + p[:1]) for p in polys)
        polys = [[(x * k, y) for x, y in offset([(b / k, p) for b, p in poly], -grow if i in holes else grow)]
                 for i, poly in enumerate(polys)]
        if grow < 0:
            polys = no_flips(polys, before, way, grow, k)
    # no float noise: edges often sit half way between ticks, where noise would pick another tick
    ppq = tx.get("ppq")
    if ppq:  # on the ticks themselves: same result wherever a move by whole ticks puts the text
        return [[(tick_round(b, ppq), round(p, 9)) for b, p in poly] for poly in polys]
    return [[(round(b, 9), round(p, 9)) for b, p in poly] for poly in polys]


def _batch_polys(sh):
    """All letters at once (textfast): text_polys' numbers without grow."""
    from notes import textfast
    tx = sh["text"]
    x0, y0, x1, y1 = tx["bbox"]
    w, h = x1 - x0, y1 - y0
    tok = strokes_token(sh["strokes"])
    grow, ppq = tx.get("grow", 0.0), tx.get("ppq")
    placed = (tok, x0, y0, x1, y1, tuple(map(tuple, sh["pts"])), grow, tx.get("k", 1.0) if grow else None,
              tuple(tx.get("holes", ())) if grow else None, ppq)
    done = _placed.get(placed) if tok else None  # same text and place: reuse
    if done is not None:  # Polys are never changed in place, so reuse is safe.
        return done
    key = (tok, x0, y0, x1, y1)
    got = _em.get(key) if tok else None
    if got is None:
        P, off = textfast.points_of([st["pts"] for st in sh["strokes"]])
        E = np.empty_like(P)
        E[:, 0] = x0 + P[:, 0] * w
        E[:, 1] = y0 + P[:, 1] * h
        got = textfast.flatten_many(E, off, 0.001)
        if tok:
            if len(_em) >= 4:
                _em.pop(next(iter(_em)))
            _em[key] = got
    em, counts = got
    O, X, Y = text_axes(sh)
    bx = O[0] + em[:, 0] * X[0] + em[:, 1] * Y[0]
    by = O[1] + em[:, 0] * X[1] + em[:, 1] * Y[1]
    if grow:
        holes = set(tx.get("holes", ()))
        before = textfast.polys_of(bx, by, counts) if grow < 0 else None
        way = sum(area(p + p[:1]) for p in before) if grow < 0 else 0
        bx, by, counts = textfast.grow_many(bx, by, counts, [-grow if i in holes else grow
                                                             for i in range(len(counts))], tx.get("k", 1.0))
        if grow < 0:
            got = no_flips(textfast.polys_of(bx, by, counts), before, way, grow, tx.get("k", 1.0))
            bx = np.array([b for p in got for b, _ in p], float)
            by = np.array([q for p in got for _, q in p], float)
            counts = np.array([len(p) for p in got], np.int64)
    bx = (np.floor(bx * ppq * TICK_STEPS + 0.5) / TICK_STEPS + TICK_LIFT) / ppq if ppq else textfast.round9(bx)
    out = textfast.polys_of(bx, textfast.round9(by), counts)
    if tok:
        try:  # the notes thread also makes texts, so the dict can change under the pop
            while len(_placed) >= 4:
                _placed.pop(next(iter(_placed)), None)
        except (RuntimeError, StopIteration):
            pass
        _placed[placed] = out
    return out


def offset(poly, d):
    """Closed polygon (first point = last) grown by d; negative shrinks; sharp corners bevelled."""
    pts = [p for i, p in enumerate(poly[:-1]) if math.dist(p, poly[i + 1]) > 1e-9]
    n = len(pts)
    if n < 3:
        return poly
    s = 1 if area(pts + [pts[0]]) > 0 else -1  # anticlockwise: inside on the left, so out = right
    normals = []
    for i in range(n):
        (xa, ya), (xb, yb) = pts[i], pts[(i + 1) % n]
        ll = math.hypot(xb - xa, yb - ya)
        normals.append((s * (yb - ya) / ll, -s * (xb - xa) / ll))
    out = []
    for i in range(n):
        (ax, ay), (bx, by) = normals[i - 1], normals[i]
        x, y = pts[i]
        dot = ax * bx + ay * by
        if dot > -0.5:  # up to ~120 degrees: one shared corner point; sharper corners bevel
            m = d / (1 + dot)
            out.append((x + (ax + bx) * m, y + (ay + by) * m))
        else:
            out += [(x + ax * d, y + ay * d), (x + bx * d, y + by * d)]
    return out + [out[0]]


def no_flips(polys, before, way, grow, k):
    """Shrunk outlines minus loops turned inside out, and loops nearer the old outline than the shrink (a box shrunk too
    far turns back over the letter). Args: before = old outlines, way = their area (sign = outside turn), k = beats per
    key."""
    from notes.poly_union import union
    if not way:
        return polys
    loops = union(polys, 1 if way > 0 else -1, before)
    if not loops:
        return []
    seg = np.array([(a[0] / k, a[1], b[0] / k, b[1]) for p in before for a, b in zip(p, p[1:] + p[:1])], float)
    out = []
    for loop in loops:
        (ax, ay), (bx, by) = loop[0], loop[1]
        ax, bx = ax / k, bx / k
        ln = math.hypot(bx - ax, by - ay) or 1.0
        q = np.array([(ax + bx) / 2 - (by - ay) / ln * 1e-6, (ay + by) / 2 + (bx - ax) / ln * 1e-6])  # a point just
        # inside the loop's edge
        a, d = seg[:, :2], seg[:, 2:] - seg[:, :2]  # loops are stitched with the filled side on the left
        t = np.clip(((q - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-300), 0, 1)
        if np.hypot(*(a + t[:, None] * d - q).T).min() >= -grow * (1 - 1e-3):
            out.append([tuple(p) for p in loop])
    return out


def row_edges(polys, lo, hi):
    return [(a, b) for poly in polys for a, b in zip(poly, poly[1:])
            if a[1] != b[1] and min(a[1], b[1]) < hi and max(a[1], b[1]) > lo]


def line_spans(edges, y):
    """Spans [(x0, x1)] where horizontal line y is inside, nonzero rule."""
    cross = []
    for (xa, ya), (xb, yb) in edges:
        if (ya <= y) != (yb <= y):
            cross.append((xa + (xb - xa) * (y - ya) / (yb - ya), 1 if yb > ya else -1))
    cross.sort()
    out, w, start = [], 0, None
    for x, d in cross:
        before, w = w, w + d
        if before == 0 and w != 0:
            start = x
        elif before != 0 and w == 0:
            out.append((start, x))
    return out


def threshold_spans(polys, q, threshold):
    """Time ranges (beats) where at least threshold % of key q's height is inside."""
    lo = q - 0.5
    edges = row_edges(polys, lo, lo + 1)
    if not edges:
        return []
    need = max(1, math.ceil(threshold / 100 * SUB_ROWS - 1e-9))
    events = []
    for j in range(SUB_ROWS):
        for a, b in line_spans(edges, lo + (j + 0.5) / SUB_ROWS):
            events += [(a, 1), (b, -1)]
    events.sort()
    out, count, start = [], 0, None
    for x, d in events:
        before, count = count, count + d
        if before < need <= count:
            start = x
        elif count < need <= before:
            if out and start - out[-1][1] < 1e-12:
                out[-1][1] = x
            elif x > start:
                out.append([start, x])
    return out
