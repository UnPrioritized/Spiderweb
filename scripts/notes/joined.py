"""Joining lines, polylines, freehand strokes, curves and arcs into one Curve shape.

Each shape becomes a Bézier curve (bezier.py); they're chained end to end, each next one the nearest to the chain's
ends (turned round when that's nearer). Ends that touch (or nearly: `touch`) are joined into one continuous piece
with a corner there; shapes that don't touch stay separate pieces of the same curve, with a gap between them that
isn't drawn and makes no notes: sh["gaps"] = the segment numbers of those gaps (bezier.piece_ends).

Tumours: every joined shape keeps its own, so joining moves no bumps: sh["tumours"] = one setting (or None) per
joined shape in chain order, sh["splits"] = the anchors where a new one starts inside a piece (set_tumours). Only
when every piece is one whole shape and they all had the same tumours (or none) does the curve get one setting
(each piece gets its own row of bumps anyway). Changing any tumour setting of the joined curve gives it one
setting for all (tumour_window.py drops "tumours" / "splits"): then the bumps run on across the joints."""

import bisect
import heapq
import json
import math

from notes.arc import arc_bezier, line_bezier
from notes.bezier import anchor_count, fit, sample
from notes.smooth import smooth_path
from notes.tumour import LINE_KINDS

FREE_TOLERANCE = 0.08  # how closely a freehand stroke's curve follows it, in keys (as the piano roll looks)


def to_bezier(sh, k):
    """The shape as (curve points, sharp anchors). k = beats per key on screen (for fitting freehand strokes)."""
    pts = [tuple(p) for p in sh["pts"]]
    kind = sh["kind"]
    if sh.get("shape") or sh.get("pattern"):  # its formulas become ordinary anchors
        from notes.pattern import baked
        got = baked(sh)
        return got["pts"], got["sharp"]
    if kind == "curve":
        return [list(p) for p in pts], list(sh.get("sharp", []))
    if kind == "arc":
        return arc_bezier(pts, sh.get("k", 1.0)), []
    if kind == "free":
        if sh.get("smooth"):
            pts = smooth_path(pts, sh["smooth"], sh.get("k", 1.0))
        if len(pts) < 2:
            pts = [pts[0], pts[0]]
        sharp = []
        got = fit([(b / k, p) for b, p in pts], FREE_TOLERANCE, sharp)
        return [[b * k, p] for b, p in got], sharp
    # line / polyline: straight pieces, corners at every point
    out = line_bezier(pts[0], pts[1])
    for a, b in zip(pts[1:], pts[2:]):
        out += line_bezier(a, b)[1:]
    return out, list(range(1, len(pts) - 1))


def reversed_bezier(pts, sharp):
    last = anchor_count(pts) - 1
    return [list(p) for p in reversed(pts)], sorted(last - a for a in sharp)


def reversed_tumour(tm):
    """Tumour settings for the line run the other way round: same bumps (sides, range and graphs turned round)."""
    if not tm:
        return tm
    tm = json.loads(json.dumps(tm))
    tm["mirror"] = not tm.get("mirror", False)
    tm["start"], tm["end"] = 1 - tm.get("end", 1.0), 1 - tm.get("start", 0.0)
    for key, g in (tm.get("graphs") or {}).items():
        tm["graphs"][key] = [[1 - u, f] for u, f in reversed(g)]
    return tm


class NearEnds:
    """The pieces join_shapes still has to put on the chain, found by their two ends (a, b) in a grid. pick gives
    the piece the one-by-one look through every piece gave (speed hunt 2026-10-29: 4,000 lines ~5 s): the first
    one found nearer than the best so far by more than TIE, in the pieces' order, each piece's ends in the order
    tail-a, tail-b, head-b, head-a. Only distances in the nearest run (each within TIE of the one before) can take
    part in that, so only those are looked at, in that order."""
    TIE = 1e-12

    def __init__(self, ends):
        self.ends, self.left = ends, len(ends)
        pts = [p for ab in ends for p in ab]
        span = max(max(p[0] for p in pts) - min(p[0] for p in pts), max(p[1] for p in pts) - min(p[1] for p in pts),
                   1e-9) if pts else 1.0
        self.cell = span / max(1.0, math.sqrt(len(pts)))
        self.grid = {}
        for n, ab in enumerate(ends):
            for p in ab:
                self.grid.setdefault(self.key(p), set()).add(n)

    def key(self, p):
        return math.floor(p[0] / self.cell), math.floor(p[1] / self.cell)

    def pick(self, head, tail):
        """(piece number, at_end, flip) for the chain's head and tail, and that piece taken out."""
        found = set()
        keys = [self.key(head), self.key(tail)]
        r = 0
        while True:
            if 8 * r > len(self.grid):  # (rings wider than the pieces left: all of them)
                found = {n for got in self.grid.values() for n in got}
                every = True
            else:
                every = False
                for cu, cv in keys:
                    for du in range(-r, r + 1):
                        for dv in ((-r, r) if abs(du) != r else range(-r, r + 1)):
                            found.update(self.grid.get((cu + du, cv + dv), ()))
            if found:
                ds = sorted(d for n in found for d in self.dists(n, head, tail))
                top = ds[0]
                for d in ds[1:]:
                    if d > top + self.TIE:
                        break
                    top = d
                if every or (r - 1) * self.cell > top + self.TIE:  # (pieces not found are further than that)
                    break
            r += 1
        best = None
        for n in sorted(found):
            for d, at_end, flip in zip(self.dists(n, head, tail), (True, True, False, False),
                                       (False, True, False, True)):
                if d <= top and (best is None or d < best[0] - self.TIE):
                    best = (d, n, at_end, flip)
        n = best[1]
        for p in self.ends[n]:
            got = self.grid.get(self.key(p))
            if got is not None:  # (both ends in one cell: gone with the first)
                got.discard(n)
                if not got:
                    del self.grid[self.key(p)]
        self.left -= 1
        return best[1:]

    def dists(self, n, head, tail):
        a, b = self.ends[n]
        return math.dist(tail, a), math.dist(tail, b), math.dist(head, b), math.dist(head, a)


def join_shapes(shapes, k, touch):
    """One Curve shape from the shapes (in the order they're listed; the first one's velocity and last-note
    settings). touch(p, q): whether two ends count as touching. None if fewer than two can be joined."""
    shapes = [sh for sh in shapes if sh["kind"] in LINE_KINDS]
    if len(shapes) < 2:
        return None
    parts = []
    for sh in shapes:
        pts, sharp = to_bezier(sh, k)
        tm = sh.get("tumour")
        parts.append({"pts": pts, "sharp": sharp, "tm": json.loads(json.dumps(tm)) if tm else None})
    chain = [parts[0]]
    ends = NearEnds([(p["pts"][0], p["pts"][-1]) for p in parts[1:]])
    while ends.left:
        # the nearest end to either end of the chain (turned round if that's nearer)
        i, at_end, flip = ends.pick(chain[0]["pts"][0], chain[-1]["pts"][-1])
        p = parts[1 + i]
        if flip:
            p["pts"], p["sharp"] = reversed_bezier(p["pts"], p["sharp"])
            p["tm"] = reversed_tumour(p["tm"])
        if at_end:
            chain.append(p)
        else:
            chain.insert(0, p)
    # put the chain together: touching ends become one point (the later piece moves onto it), others get a gap
    pts, sharp, gaps, splits = [list(p) for p in chain[0]["pts"]], list(chain[0]["sharp"]), [], []
    for p in chain[1:]:
        last = anchor_count(pts) - 1
        q, s = p["pts"], p["sharp"]
        if touch(pts[-1], q[0]):
            d = (pts[-1][0] - q[0][0], pts[-1][1] - q[0][1])
            q = [[x + d[0], y + d[1]] for x, y in q[:2]] + [list(pt) for pt in q[2:]]  # (its start + its handle)
            pts += q[1:]
            sharp.append(last)
            splits.append(last)
            sharp += [a + last for a in s]
        else:
            gaps.append(last)
            pts += line_bezier(pts[-1], q[0])[1:3] + [list(pt) for pt in q]
            sharp += [a + last + 1 for a in s]
    first = shapes[0]
    out = {key: first[key] for key in ("vel0", "vel1", "end_dot", "vel_env") if key in first}
    out.update(kind="curve", pts=pts)
    ends = {0, anchor_count(pts) - 1} | set(gaps) | {g + 1 for g in gaps}
    sharp = sorted(set(a for a in sharp if a not in ends))
    if sharp:
        out["sharp"] = sharp
    if gaps:
        out["gaps"] = gaps
    set_tumours(out, [p["tm"] for p in chain], splits)  # (each shape keeps its own, so no bump moves)
    return out


def last_points(arrays):
    """Where "Last note: starts on it" puts its note on a line made of these pieces (engine.cached_arrays): each
    piece's later end in time, rounded."""
    out = set()
    for a in arrays:
        if len(a):
            p = a[-1] if a[-1][0] >= a[0][0] else a[0]
            out.add((round(float(p[0]), 6), round(float(p[1]), 6)))
    return out


def joined_end_dot(olds, arrays, first):
    """"Last note: starts on it" for the joined curve: on or off, whichever keeps the most of the shapes' last
    notes where they were (a tie: the first shape's). olds: [(its end_dot, its cached arrays)]; arrays: the
    curve's. Returns (end_dot, whether every last note stayed as it was)."""
    want = set().union(*(last_points(a) for dot, a in olds if dot))
    mine = last_points(arrays)
    off, on = len(want), len(want ^ mine)
    dot = on < off or (on == off and bool(first))
    return dot, min(on, off) == 0


def clean_joined(sh, out):
    """A joined curve's gaps / splits / tumours from a file into out (a cleaned curve); anything that doesn't fit
    the curve is dropped."""
    from notes.tumour import clean_tumour
    last = anchor_count(out["pts"]) - 1
    try:
        want = sorted({int(g) for g in sh.get("gaps", ())})
        splits = sorted({int(a) for a in sh.get("splits", ()) if 0 < int(a) < last})
    except (TypeError, ValueError):
        return
    gaps = []  # (every piece needs at least one segment of its own)
    for g in want:
        if 1 <= g <= last - 2 and (not gaps or g >= gaps[-1] + 2):
            gaps.append(g)
    splits = [a for a in splits if a not in gaps and a - 1 not in gaps]
    if gaps:
        out["gaps"] = gaps
    tms = sh.get("tumours")
    if isinstance(tms, list) and len(tms) == len(splits) + len(gaps) + 1:
        out["tumours"] = [clean_tumour(t) for t in tms]
        if splits:
            out["splits"] = splits
        out.pop("tumour", None)


def is_joined(sh):
    return sh["kind"] == "curve" and bool(sh.get("gaps") or sh.get("tumours"))


def joined_paths(sh, tumour_path):
    """The joined curve as one path per piece, with its tumours (tumour_path(path, tm) puts them on)."""
    pts = sh["pts"]
    gaps = sh.get("gaps", [])
    tms = sh.get("tumours")
    splits = sh.get("splits", []) if tms else []
    pieces, a0 = [], 0
    for g in gaps:
        pieces.append((a0, g))
        a0 = g + 1
    pieces.append((a0, anchor_count(pts) - 1))
    if sh.get("shape") or sh.get("pattern"):  # formulas laid along the pieces (pattern.py), then the tumours (one
        from notes.pattern import formed_paths  # setting for all)
        paths = formed_paths([sample(pts[3 * p0:3 * p1 + 1], 240) for p0, p1 in pieces], sh)
        tm = shown_tumour(sh)
        return [tumour_path(path, tm) if tm and tm["on"] else path for path in paths]
    out, section = [], 0
    for p0, p1 in pieces:
        if tms is None:
            path = sample(pts[3 * p0:3 * p1 + 1], 240)
            tm = sh.get("tumour")
            out.append(tumour_path(path, tm) if tm and tm["on"] else path)
            continue
        bounds = [p0] + [a for a in splits if p0 < a < p1] + [p1]
        path = []
        for a, b in zip(bounds, bounds[1:]):
            part = sample(pts[3 * a:3 * b + 1], 240)
            tm = tms[section] if section < len(tms) else None
            section += 1
            if tm and tm["on"]:
                part = tumour_path(part, tm)
            path += part[1:] if path and part and tuple(part[0]) == tuple(path[-1]) else part
        out.append(path)
    return out


def all_tumours(sh):
    """Every tumour setting on the shape (a joined curve can have one per joined shape), to flip / turn them."""
    return [tm for tm in [sh.get("tumour")] + list(sh.get("tumours") or []) if tm]


def shown_tumour(sh):
    """The tumour settings the tumour window shows: the shape's own, or on a joined curve whose shapes kept their own
    ones, the first one there is."""
    if sh.get("tumours"):
        return next((t for t in sh["tumours"] if t), None)
    return sh.get("tumour")


def unify_tumours(sh):
    """A joined curve whose shapes kept their own tumours: from now on the shown one is the whole curve's."""
    if "tumours" in sh:
        tm = shown_tumour(sh)
        sh.pop("tumours")
        sh.pop("splits", None)
        if tm:
            sh["tumour"] = tm
        else:
            sh.pop("tumour", None)


# ---------------------------------------------------------------- splitting

def _cut(sh, a0, a1, tm):
    """Anchors a0..a1 of a curve as a curve of their own (a copy of sh's other settings, tumours tm)."""
    out = {key: json.loads(json.dumps(v)) for key, v in sh.items()
           if key not in ("pts", "sharp", "gaps", "splits", "tumours", "tumour", "sym")}
    out["pts"] = [list(p) for p in sh["pts"][3 * a0:3 * a1 + 1]]
    gaps = [g - a0 for g in sh.get("gaps", []) if a0 <= g < a1]
    sharp = [a - a0 for a in sh.get("sharp", []) if a0 < a < a1]
    if sharp:
        out["sharp"] = sharp
    if gaps:
        out["gaps"] = gaps
    if tm:
        out["tumour"] = json.loads(json.dumps(tm))
    return out


def sections(sh):
    """[(first anchor, last anchor, tumour settings)] of a curve: its pieces, and inside them the joined shapes that
    kept their own tumours."""
    gaps = sh.get("gaps", [])
    tms = sh.get("tumours")
    splits = sh.get("splits", []) if tms else []
    last = anchor_count(sh["pts"]) - 1
    bounds = sorted({0, last} | set(gaps) | {g + 1 for g in gaps} | set(splits))
    out, i = [], 0
    for a, b in zip(bounds, bounds[1:]):
        if a in gaps:  # (a gap, not a piece)
            continue
        out.append((a, b, (tms[i] if i < len(tms) else None) if tms else sh.get("tumour")))
        i += 1
    return out


def split_pieces(sh):
    """A joined curve back as one curve per piece (a piece whose shapes kept their own tumours: one per shape). A
    formula laid across all the pieces is made into ordinary anchors first, so each piece keeps its part of it."""
    parts = [_cut(sh, a, b, tm) for a, b, tm in sections(sh)]
    if (sh.get("shape") or sh.get("pattern")) and not _looks_same(sh, parts):
        from notes.pattern import baked
        tm = shown_tumour(sh)  # (with a formula the tumours are one setting for all: joined_paths)
        plain = dict(sh, **baked(sh), shape=None, pattern=None, tumour=tm, tumours=None, splits=None)
        plain = {key: v for key, v in plain.items() if v is not None and not (key in ("gaps", "sharp") and not v)}
        parts = [_cut(plain, a, b, tm) for a, b, tm in sections(plain)]
    return parts


def _looks_same(sh, parts):
    """Whether the parts' lines (formulas on, tumours off) are the curve's."""
    import numpy as np
    bare = {"tumour": None, "tumours": None, "splits": None}
    whole = joined_paths(dict(sh, **bare), None)
    mine = [p for part in parts for p in joined_paths(dict(part, **bare), None)]
    return len(whole) == len(mine) and all(len(a) == len(b) and np.allclose(a, b, atol=1e-6)
                                           for a, b in zip(whole, mine))


def set_tumours(sh, tms, splits):
    """Give a curve one tumour setting per section (tms, in order; splits = where sections start inside a piece).
    When they're all the same and every section is a whole piece, that's one setting for the curve (each piece
    gets its own row of bumps either way, so it looks the same)."""
    for key in ("tumour", "tumours", "splits"):
        sh.pop(key, None)
    tms = [json.loads(json.dumps(tm)) if tm else None for tm in tms]
    if not any(tms):
        return
    if not splits and len(set(json.dumps(t, sort_keys=True) for t in tms)) == 1:
        if tms[0]:
            sh["tumour"] = tms[0]
        return
    sh["tumours"] = tms
    if splits:
        sh["splits"] = list(splits)


def split_at(sh, a):
    """A curve cut in two at anchor a (a joined curve's tumours go with their sections; the section that's cut is
    shared out so its bumps stay where they were, see tumour.split_tumour). None if a is an end of a piece."""
    from notes.bezier import piece_ends
    from notes.tumour import split_tumour
    if a in piece_ends(sh):
        return None
    pts = sh["pts"]
    left, right = _cut(sh, 0, a, None), _cut(sh, a, anchor_count(pts) - 1, None)
    tl, tr = [], []
    for s0, s1, tm in sections(sh):
        if s1 <= a:
            tl.append(tm)
        elif s0 >= a:
            tr.append(tm)
        else:
            l, r = split_tumour(tm, sample(pts[3 * s0:3 * a + 1], 240), sample(pts[3 * a:3 * s1 + 1], 240))
            tl.append(l)
            tr.append(r)
    splits = sh.get("splits", []) if sh.get("tumours") else []
    set_tumours(left, tl, [s for s in splits if s < a])
    set_tumours(right, tr, [s - a for s in splits if s > a])
    return left, right


LEAD_MOST = 2000  # points of the line before a piece kept at most (a Formula line can have 40,000)
STRAIGHT = 1e-12  # (x (1 + velocity)): a point this close to the line through its neighbours adds nothing


def straight_out(pts):
    """[[u, velocity]] without the points lying on the straight line between the ones beside them (the line reads
    the same). A drawing sliced piece by piece passed every earlier cut's point on to the next piece's line before
    its start (720 pieces: 720 points each, 2026-11-09). First / last points and jumps (two points on one u) stay."""
    if len(pts) < 3:
        return pts
    out = [pts[0]]
    for (u0, v0), (u1, v1), (u2, v2) in zip(pts, pts[1:], pts[2:]):
        if u0 < u1 < u2 and abs(v0 + (v2 - v0) * (u1 - u0) / (u2 - u0) - v1) <= STRAIGHT * (1 + abs(v1)):
            continue
        out.append([u1, v1])
    out.append(pts[-1])
    return out


def thin_lead(env):
    """A piece's velocity line with straight_out on its part before its start (u < 0, plus the point it leads to):
    older files kept every earlier cut's point there. The line reads the same everywhere."""
    k = next((i for i, (u, _) in enumerate(env) if u >= 0), len(env))
    if k < 2:
        return env
    return straight_out([list(p) for p in env[:k + 1]])[:-1] + [list(p) for p in env[k:]] if k < len(env) else \
        straight_out([list(p) for p in env])


def piece_velocity(new, old, new_span, old_span, lead=False):
    """Give `new` (a part of `old`) the velocities it had as part of old: its own envelope over its own time span
    (spans: (earliest, latest) beat). lead: old's envelope before new's span kept too (u < 0): a piece with a
    velocity of its own reads a cut note's velocity where the note started, before the cut (engine)."""
    from notes.envelope import env_values, velocity_env
    import numpy as np
    env = velocity_env(old)
    (n0, n1), (o0, o1) = new_span, old_span
    if o1 - o0 < 1e-12 or n1 - n0 < 1e-12:
        return
    ua, ub = (n0 - o0) / (o1 - o0), (n1 - o0) / (o1 - o0)
    inner = [[(u - ua) / (ub - ua), v] for u, v in env if ua < u < ub]
    va, vb = (float(x) for x in env_values(env, np.array([ua, ub])))
    new.pop("vel_env", None)
    new["vel0"], new["vel1"] = int(round(va)), int(round(vb))
    # (points ON its start too: a jump right at the cut keeps its value before it)
    # (a first piece passes on old's own line from before old's start too)
    before = [[(u - ua) / (ub - ua), float(v)] for u, v in env if u <= ua][-LEAD_MOST:] if lead else []
    if not any(u < -1e-12 for u, _ in before):
        before = []
    before = straight_out(before + [[0.0, va]])[:-1]
    # (old's line past the piece's end too, for a note of the piece starting there: a cut by the path can leave one;
    # kept also where it carries the piece's last stretch on straight: the line is read flat past its last point)
    after = [[(u - ua) / (ub - ua), float(v)] for u, v in env if u > ub + 1e-12][:LEAD_MOST] if lead else []
    if after and all(abs(v - vb) <= 1e-9 * (1 + abs(v)) for _, v in after):
        after = []  # (flat on past the end: read so anyway; a flat piece keeps no line, so a new velocity reaches it)
    if after:
        after = straight_out([[1.0, vb]] + after)[1:]
    if inner or before or after:
        new["vel_env"] = before + [[0.0, va]] + inner + [[1.0, vb]] + after
    elif abs(va - round(va)) > 1e-9 or abs(vb - round(vb)) > 1e-9:
        new["vel_env"] = [[0.0, va], [1.0, vb]]


def join_velocity(new, olds, spans, new_span):
    """Give `new` (olds joined) the velocities its parts had: one envelope over its time span made of each old
    shape's own, over the time that shape covered (spans: (earliest, latest) beat of each). Where shapes cover the
    same time, the one listed first wins; in time between shapes the velocity goes straight from one to the next."""
    from notes.envelope import env_at, env_values, velocity_env
    import numpy as np
    envs = [velocity_env(sh) for sh in olds]
    eus = [[p[0] for p in env] for env in envs]
    t0, t1 = new_span
    if t1 - t0 < 1e-12:
        return

    def value(i, t, left=False):
        a, b = spans[i]
        u = 0.0 if b - a < 1e-12 else (t - a) / (b - a)
        # (t came from a point's u and back: a hair off it would miss a jump in the line, two points on one u, so
        # a point this close counts as on it; then both sides of a jump are read: the value before t / after it)
        # (the NEAREST point within that: a jump drawn as two points 1e-9 apart is two points, not one; the one after
        # the jump was read as the one before it and Split + Join lost the jump, case 111187872)
        k = bisect.bisect_left(eus[i], u - 1e-9)
        near = [j for j in (k, k + 1) if j < len(eus[i]) and abs(eus[i][j] - u) <= 1e-9]
        if near:
            u = eus[i][min(near, key=lambda j: abs(eus[i][j] - u))]
        if left:
            return float(env_at(envs[i], eus[i], u, left=True))
        return float(env_values(envs[i], np.array([u]))[0])
    times = sorted({t for a, b in spans for t in (a, b)} |
                   {a + (b - a) * u for (a, b), env in zip(spans, envs) for u, _ in env})
    pts = []
    # (the first listed shape covering each middle: shapes started so far kept by list number, ones ended dropped
    # as the middles go on; looking through every shape for each took 1.3 s at 4,000 lines, speed hunt 2026-10-29)
    starts = sorted(range(len(spans)), key=lambda i: spans[i][0] - 1e-12)
    live, k = [], 0
    for ta, tb in zip(times, times[1:]):
        m = (ta + tb) / 2
        while k < len(starts) and spans[starts[k]][0] - 1e-12 <= m:
            heapq.heappush(live, starts[k])
            k += 1
        while live and not m <= spans[live[0]][1] + 1e-12:
            heapq.heappop(live)
        owner = live[0] if live else None
        if owner is None:  # (no shape here: straight on to the next one)
            continue
        for t, left in ((ta, False), (tb, True)):
            p = [(t - t0) / (t1 - t0), value(owner, t, left)]
            if not pts or p != pts[-1]:
                pts.append(p)
    if not pts:
        return
    pts = [[min(1.0, max(0.0, u)), v] for u, v in pts]
    # (points on a straight stretch aren't needed)
    keep = [pts[0]] + [b for a, b, c in zip(pts, pts[1:], pts[2:])
                       if not (b[0] - a[0] > 1e-12 and c[0] - b[0] > 1e-12 and
                               abs((b[1] - a[1]) / (b[0] - a[0]) - (c[1] - b[1]) / (c[0] - b[0])) < 1e-9)] + [pts[-1]]
    if keep[0][0] > 1e-12:
        keep.insert(0, [0.0, keep[0][1]])
    if keep[-1][0] < 1 - 1e-12:
        keep.append([1.0, keep[-1][1]])
    new.pop("vel_env", None)
    new["vel0"], new["vel1"] = int(round(keep[0][1])), int(round(keep[-1][1]))
    # (the shape that starts the joined one keeps its line from before its start too (u < 0): a piece with a velocity
    # of its own reads a cut note's velocity where the note started, before the cut, see piece_velocity)
    first = min(range(len(olds)), key=lambda i: (spans[i][0], i))
    fa, fb = spans[first]
    lead = []
    if fb - fa >= 1e-12 and abs(fa - t0) <= 1e-9:
        lead = [[(fa + (fb - fa) * u - t0) / (t1 - t0), float(v)] for u, v in envs[first] if u < -1e-12]
    lead = [p for p in lead if p[0] < -1e-12]
    straight = not lead and len(keep) == 2 and all(abs(v - round(v)) < 1e-9 for _, v in keep)
    if not straight:
        new["vel_env"] = lead + keep


def custom_groups(sh):
    """A custom shape's strokes in groups that touch each other (end on end or on a point), as lists of stroke
    numbers; one group = nothing to split."""
    strokes = sh["strokes"]
    key = json.dumps(strokes)  # (asked after every change, also while dragging: the same strokes = the same answer)
    got = _groups.get(key)  # (got once: the notes may be made in a background thread too, see App.notes_made)
    if got is None:
        if len(_groups) > 32:
            _groups.clear()
        got = _groups[key] = stroke_groups(strokes)
    return [list(g) for g in got]


_groups = {}


def stroke_groups(strokes):
    from notes.custom import stroke_points
    pts =[[tuple(round(c, 6) for c in p) for p in stroke_points(st)] for st in strokes]
    ends = [set([p[0], p[-1]] if st["kind"] != "poly" else p) if p else set() for st, p in zip(strokes, pts)]
    group = list(range(len(strokes)))

    def root(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i
    # (two strokes touch when one's end (a polyline's any point) is a point of the other: each point's strokes looked
    # up once; every pair compared grew with the square, 1,000 strokes 0.7 s a right-click: audit 2026-12-06)
    has = {}
    for i, p in enumerate(pts):
        for q in set(p):
            has.setdefault(q, []).append(i)
    for i in range(len(strokes)):
        for q in ends[i]:
            for j in has.get(q, ()):
                if j != i:
                    group[root(i)] = root(j)
    out = {}
    for i in range(len(strokes)):
        out.setdefault(root(i), []).append(i)
    return list(out.values())


def split_custom(sh):
    """A custom shape (e.g. drawn with Live shape) as one custom shape per group of touching strokes."""
    from notes.custom import refit
    from notes.hzbass import hz_up_to, left_edge
    out = []
    for g in custom_groups(sh):
        new = json.loads(json.dumps(sh))
        new["strokes"] = [new["strokes"][i] for i in g]
        refit(new, song_beats=True)  # (a Hz bass's tones stay where they were)
        if new.get("hz"):
            bs = [b for b, _ in new["pts"]]
            new["hz"] = hz_up_to(new["hz"], max(bs + [bs[1] + bs[2] - bs[0]]) - left_edge(new))
        out.append(new)
    return out
