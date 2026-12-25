"""
Gate subtract (right-click "Gate subtract..."): every note of a shape ends a little earlier and / or starts a little
later, so a blank space shows between notes that touched. A note never gets shorter than 1 tick.

sh["subtract"] = the NOTE END side: {"by": beats (kept in beats like every length: a PPQ change keeps the look; whole
ticks, 0 or more: 0 = nothing off, user, so a graph can start from no gap),
"touch": True (only notes the next note on their key starts on or before the end of; default: every note)}
+ the graph ("vary": True while it's used; the rest kept while it's off so ticking again brings it back): "to": beats,
"graph": [[u, y]], "dir": "time" / "keys" / "keys_down", "rows", "join", "count" (as Gate Range's, gaterange.py)
+ "off": True (the end side not used, its settings kept) + "start": the NOTE START side, the same keys (no "start"),
its "touch" = only notes the note before on their key ends on or after the start of (user 2026-10-20: two tabs, either
or both; none = end only, as older files).
The amount goes from "by" to "to" along the graph, every whole tick between an equal stretch of y (y_gate). u, per
note: time = its start from the shape's first note start (0) to its last note start (1); keys = its key from the
lowest (0) to the highest (1). "rows" (time only, "Each key row by itself"): each run of a key row on its own (a run =
notes whose gaps are no longer than the usual gap, as Gate aware flip finds them; "join" = the whole row one run),
its first note 0, its last 1: by start time, or by its place among the run's notes ("count"). A run of one note = 0.
Both sides worked out on the notes before either moved; together more than the note has = both cut by the same share
(user). Done LAST, after everything else that makes the shape's notes, Sustain too (engine.fx_notes), so nothing that
makes them sees it. A sideways flip (and Gate aware flip) swaps the sides, so a flipped shape mirrors note for note.
Not on a Hz bass (its own note lengths) or an image (its notes are its picture), like Sustain.
"""

import math

import numpy as np

from files.speed import key_sort
from notes.gaterange import DIRS, STRAIGHT, clean_graph, keys_up

MOST = 10 ** 4  # beats: the most a typed amount may be
MOST_PCT = 1000  # %: the most a typed amount may be (same as Gate extend)
EPS = 1e-7  # rounding margin when the graph's height picks a whole tick


def _beats(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return min(v, MOST) if math.isfinite(v) and v >= 0 else None  # 0 = nothing off (e.g. a graph's start)


def clean_side(s):
    """One side's settings from a file -> cleaned copy, or None."""
    if not isinstance(s, dict):
        return None
    by = _beats(s.get("by"))
    if by is None:
        return None
    pct = s.get("unit") == "pct"  # typed %: "by" / "to" = % of each note's length, "plus" / "plus_to" = beats added;
    # user 2026-11-23, like Gate extend's
    if pct:
        by = min(by, MOST_PCT)
    out = {"by": by}
    if pct:
        out["unit"] = "pct"
        if _beats(s.get("plus")):
            out["plus"] = _beats(s.get("plus"))
    for key in ("touch", "off"):
        if s.get(key) is True:
            out[key] = True
    cuts = s.get("cuts")
    if isinstance(cuts, list):  # see cut_marks
        try:
            cuts = [[float(u), float(v)] for u, v in cuts]
        except (TypeError, ValueError):
            cuts = []
        cuts = [[u, v] for u, v in cuts if 0 <= u <= 1 and 0 <= v <= 1]
        if cuts:
            out["cuts"] = cuts
    to = _beats(s.get("to"))
    if to is not None:  # graph: kept even while the side is off
        if pct:
            to = min(to, MOST_PCT)
        out.update(to=to, graph=clean_graph(s.get("graph") or ()) or [list(p) for p in STRAIGHT],
                   dir=s["dir"] if s.get("dir") in DIRS else "time")
        for key in ("vary", "rows", "join", "count"):
            if s.get(key) is True:
                out[key] = True
        if pct and _beats(s.get("plus_to")):
            out["plus_to"] = _beats(s.get("plus_to"))
    return out


def clean_subtract(s):
    """sh["subtract"] from a file -> cleaned copy, or None (not subtracted)."""
    out = clean_side(s)
    if out is not None:
        out = with_sides(out, clean_side(s.get("start")))
    return out


def is_subtracted(sh):
    """True if sh has subtract settings (not a Hz bass or image), used or not."""
    return isinstance(sh.get("subtract"), dict) and not sh.get("hz") and "picture" not in sh


def side_used(side):
    return bool(side) and not side.get("off")


def subtracts(sh):
    """True if a side is used (not a Hz bass or image): the Shapes list's "(Subtracted)" and the menu tick follow
    this."""
    return is_subtracted(sh) and (side_used(sh["subtract"]) or side_used(sh["subtract"].get("start")))


def empty_side(side):
    """An unused side with nothing kept on it: same as none."""
    return side is None or (side.get("off") and not side.get("by") and "to" not in side and not side.get("touch")
                            and "cuts" not in side)


EMPTY = {"by": 0.0, "off": True}  # an end side that isn't there


def end_side(sub):
    return {k: v for k, v in sub.items() if k != "start"}


def with_sides(end, start):
    """sh["subtract"] from its two sides; an empty start is left out, so flips back and forth keep it."""
    out = dict(end) if end is not None else dict(EMPTY)
    if not empty_side(start):
        out["start"] = start
    return out


def _marks_flipped(side, sideways):
    cuts = side.get("cuts")
    if not cuts:
        return side
    return dict(side, cuts=[[1 - u, v] if sideways else [u, 1 - v] for u, v in cuts])


def flipped_subtract(sub, sideways):
    """sh["subtract"] of a flipped shape: graphs flipped as Gate Range's, cut marks mirrored; sideways swaps the
    sides."""
    from notes.gaterange import flipped_range
    end, start = end_side(sub), sub.get("start")
    end = _marks_flipped(flipped_range(end, sideways) if "graph" in end else end, sideways)
    start = start and _marks_flipped(flipped_range(start, sideways) if "graph" in start else start, sideways)
    if sideways:
        end, start = start, None if empty_side(end) else end
    return with_sides(end, start)


def turned_subtract(sub, clockwise):
    """sh["subtract"] of a shape turned 90 degrees: graphs turned; cut marks dropped (the notes are made again the other
    way, so the marks would not match)."""
    from notes.gaterange import turned_range

    def turned(side):
        side = {k: v for k, v in side.items() if k != "cuts"}
        return turned_range(side, clockwise) if "graph" in side else side
    start = sub.get("start")
    return with_sides(turned(end_side(sub)), start and turned(start))


def same_subtract(a, b):
    """True if two shapes' subtract settings match; empty sides and cut marks don't count."""
    return plain_subtract(a) == plain_subtract(b)


def plain_subtract(sub):
    """sub without cut marks or an empty start side."""
    if not isinstance(sub, dict):
        return sub
    end = {k: v for k, v in end_side(sub).items() if k != "cuts"}
    start = sub.get("start")
    return with_sides(end, start and {k: v for k, v in start.items() if k != "cuts"})


def mixed_subtract(x, y, f, mix):
    """Gate subtract f of the way from x to y: each side blended alone; a side unused at one end counts 0 ticks
    there."""
    def one(a, b):
        a, b = (None if s is None else {k: v for k, v in s.items() if k != "cuts"} for s in (a, b))
        if side_used(a) and not side_used(b):
            b = {k: v for k, v in a.items() if k not in ("plus", "plus_to")}
            b.update(by=0.0, **({"to": 0.0} if "to" in a else {}))
        elif side_used(b) and not side_used(a):
            a = {k: v for k, v in b.items() if k not in ("plus", "plus_to")}
            a.update(by=0.0, **({"to": 0.0} if "to" in b else {}))
        elif a is None or b is None:
            return a if f < 0.5 else b
        if a.get("unit") == "pct" or b.get("unit") == "pct":  # typed %: both sides as % + ticks; a ticks end = 0 % +
            # its ticks
            from notes.extend import _slim, full_form
            a, b = full_form(a), full_form(b)
            if ("to" in a) != ("to" in b):
                return _slim(a if f < 0.5 else b)
            return _slim(mix(a, b, f))
        return mix(a, b, f)
    x, y = plain_subtract(x), plain_subtract(y)
    return with_sides(one(end_side(x), end_side(y)), one(x.get("start"), y.get("start")))


def ticks_of(beats, ppq):
    """Amount in whole ticks (at least 1 unless 0); halves round UP like Gate extend (user 2026-11-26)."""
    return max(1, math.floor(beats * ppq + 0.5 + 1e-9)) if beats > 0 else 0


def touching(notes):
    """Per note: True if the next note on its key starts on or before its end (colours together)."""
    out = np.zeros(len(notes), bool)
    if len(notes) < 2:
        return out
    order = key_sort(notes[:, 2], notes[:, 0])  # same order as np.lexsort((start, key))
    s, e, p = notes[order, 0], notes[order, 1], notes[order, 2]
    out[order[:-1]] = (p[1:] == p[:-1]) & (s[1:] <= e[:-1])
    return out


def touched(notes):
    """Per note: True if the note before it on its key ends on or after its start (colours together)."""
    out = np.zeros(len(notes), bool)
    if len(notes) < 2:
        return out
    order = key_sort(notes[:, 2], notes[:, 0])
    s, e, p = notes[order, 0], notes[order, 1], notes[order, 2]
    out[order[1:]] = (p[1:] == p[:-1]) & (s[1:] <= e[:-1])
    return out


def _share(x, lo, hi, none=0.0):
    span = hi - lo
    return np.where(span > 0, (x - lo) / np.where(span > 0, span, 1), none)


def places(notes, sub, start=False):
    """Each note's u (0..1) along the graph; NaN = nothing to run along (its run is one note, or one key / tick): it
    gets From. start: measured from the notes' ends, so a sideways flip mirrors."""
    if sub["dir"] != "time":
        p = notes[:, 2].astype(float)
        return _share(p, p.min(), p.max(), np.nan)
    s = notes[:, 1 if start else 0].astype(float)
    if not sub.get("rows"):
        return _share(s, s.min(), s.max(), np.nan)
    from notes.sustain import gap_of, row_order
    order, gaps = row_order(notes)
    new = gaps < 0 if sub.get("join") else (gaps < 0) | (gaps > gap_of(gaps))
    first = np.flatnonzero(new)
    run = np.cumsum(new) - 1
    last = np.r_[first[1:], len(order)] - 1
    if sub.get("count"):
        u = _share(np.arange(len(order), dtype=float), first[run].astype(float), last[run].astype(float), np.nan)
    else:
        st = s[order]
        u = _share(st, st[first][run], st[last][run], np.nan)
    out = np.empty(len(notes))
    out[order] = u
    return out


def amounts(notes, sub, ppq, start=False):
    """Each note's amount in whole ticks: "by", or along the graph from "by" to "to"."""
    a = ticks_of(sub["by"], ppq)
    if not sub.get("vary") or "to" not in sub:
        return a
    r = keys_up(sub)
    b = ticks_of(r["to"], ppq)
    u = places(notes, r, start)
    lone = np.isnan(u)  # a run of one note = From (flips mirror)
    y = np.interp(np.where(lone, 0.0, u), [p[0] for p in r["graph"]], [p[1] for p in r["graph"]])
    n = abs(b - a) + 1
    # EPS: a note on a step gets the same tick in a sliced piece's cut graph.
    return np.where(lone, a, a + (1 if b >= a else -1) * np.minimum(n - 1, np.floor(y * n + EPS).astype(np.int64)))


def part_subtract(sub, whole, part, ppq):
    """A piece cut off a shape: its own graph, so each note keeps its amount. whole / part = their notes before Gate
    subtract."""
    start = sub.get("start")
    return with_sides(part_side(end_side(sub), whole, part, ppq),
                      part_side(start, whole, part, ppq, True) if start else start)


def part_side(sub, whole, part, ppq, start=False):
    """part_subtract for one side: the graph cut to the piece's stretch (as gaterange.part_range). Sides with no graph
    or per-row runs stay as they are. start: the start side."""
    if not sub.get("vary") or "to" not in sub or sub["dir"] == "time" and sub.get("rows") or not len(whole) \
            or not len(part):
        return sub
    if sub.get("unit") == "pct":
        from notes.extend import is_mixed, _cut_graph
        if is_mixed(sub):
            return _cut_graph(sub, whole, part, ppq, start)
        ppq = 1
    down = sub["dir"] == "keys_down"
    r = keys_up(sub)
    col = (1 if start else 0) if r["dir"] == "time" else 2
    w0, w1 = int(whole[:, col].min()), int(whole[:, col].max())
    span = max(w1 - w0, 1)
    u0, u1 = (min(1.0, max(0.0, (int(f(part[:, col])) - w0) / span)) for f in (np.min, np.max))
    a, b = ticks_of(sub["by"], ppq), ticks_of(r["to"], ppq)
    n = abs(b - a) + 1
    us, ys = [p[0] for p in r["graph"]], [p[1] for p in r["graph"]]
    pts = [[u0, float(np.interp(u0, us, ys))]] + [[u, y] for u, y in r["graph"] if u0 < u < u1]
    pts.append([u1, float(np.interp(u1, us, ys))])
    band = [min(n - 1, math.floor(y * n + EPS)) for _, y in pts]
    j0, j1 = min(band), max(band)
    m = j1 - j0 + 1
    width = u1 - u0
    graph = [[(u - u0) / width if width > 1e-12 else float(k > 0), min(1.0, max(0.0, (y * n - j0) / m))]
             for k, (u, y) in enumerate(pts)]
    graph[0][0], graph[-1][0] = 0.0, 1.0
    if down:
        graph = [[1 - u, y] for u, y in reversed(graph)]
    sign = 1 if b >= a else -1
    return dict(sub, by=(a + sign * j0) / ppq, to=(a + sign * j1) / ppq, graph=graph)


def box_of(notes):
    """The notes' box: first start, last end, lowest and highest key."""
    return int(notes[:, 0].min()), int(notes[:, 1].max()), int(notes[:, 2].min()), int(notes[:, 2].max())


def cut_marks(notes, flags, col):
    """Cut marks for "Only notes that touch": each [u, v] = tick and key as shares of the piece's box, so they move with
    it. col: 1 end, 0 start."""
    if not flags.any():
        return []
    t0, t1, k0, k1 = box_of(notes)
    sel = notes[flags]
    return [[float(_share(float(t), t0, t1)), float(_share(float(k), k0, k1))] for t, k in zip(sel[:, col], sel[:, 2])]


def marked(notes, cuts, col, box=None):
    """Per note: True where a cut mark is (key, end / start tick). box: the box the marks are shares of."""
    t0, t1, k0, k1 = box or box_of(notes)
    m = np.asarray(cuts, float)
    ticks = np.round(t0 + m[:, 0] * (t1 - t0)).astype(np.int64)
    keys = np.round(k0 + m[:, 1] * (k1 - k0)).astype(np.int64)
    big = np.int64(1) << 40
    return np.isin(notes[:, 2].astype(np.int64) * big + notes[:, col], keys * big + ticks)


def side_amounts(notes, side, ppq, touch, start=False):
    """Each note's ticks off one side (0 where unused); touch: the notes "Only notes that touch" takes."""
    if not side or side.get("off"):
        return np.zeros(len(notes), np.int64)
    if side.get("unit") == "pct":  # % of each note's length, halves up, + ticks (Gate extend's way)
        from notes.extend import is_mixed, ticks_part
        p = np.broadcast_to(np.asarray(amounts(notes, side, 1, start), np.int64), (len(notes),))
        n = ((notes[:, 1].astype(np.int64) - notes[:, 0]) * p * 2 + 100) // 200
        if is_mixed(side):
            n = n + np.asarray(amounts(notes, ticks_part(side), ppq, start), np.int64)
    else:
        n = np.broadcast_to(np.asarray(amounts(notes, side, ppq, start), np.int64), (len(notes),))
    if not side.get("touch"):
        return n
    takes = touch(notes)
    if side.get("cuts"):
        takes = takes | marked(notes, side["cuts"], 0 if start else 1)
    return np.where(takes, n, 0)


def subtracted(notes, sub, ppq):
    """Notes (start, end, pitch, velocity, ...) with ends cut / starts moved in; never under 1 tick; both sides over the
    room = each cut by the same share."""
    if not len(notes):
        return notes
    ne = side_amounts(notes, sub, ppq, touching)
    ns = side_amounts(notes, sub.get("start"), ppq, touched, True)
    out = notes.copy()
    s, e = out[:, 0], out[:, 1]
    room = np.maximum(e - s - 1, 0)
    total = ne + ns
    over = total > room
    if over.any():
        ns = np.where(over, room * ns // np.maximum(total, 1), ns)
        ne = np.where(over, room - ns, ne)
    out[:, 0] = s + ns
    out[:, 1] = e - ne
    return out
