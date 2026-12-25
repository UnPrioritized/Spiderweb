"""Inside fill "Ripples" (sh["ripples"]): rings that grow out from shapes drawn inside the outline, each ring a
colour of its own (with Multi channel, like Nested's steps). The shape keeps its Fill / Spam (sh["fill"]).

The drawing is read by its closed loops: a loop no other loop holds is a FRAME (it only cuts the rings off, it makes
none of its own); a loop a frame holds is a SOURCE (a loop inside a source, like a donut's hole, is part of that
source). "Holds" = most of the loop's outline lies inside the other's (so where a stroke starts, a side shared with
the frame or a heart poking out past it don't matter; two crossing hearts are two sources). Each frame is filled
only from its own sources (user: two boxes = two separate pictures). Ring k = every source scaled by size k round
its own centre point (and turned), in the view the shape was first drawn in (nested.view_of: a heart stays a heart
however the box was stretched). Where copies meet, the smaller one wins (rings in order, smallest first, each only
where no smaller one is), which makes the seams. Frame left over past the biggest copy stays empty.

sh["ripples"] = {"steps" (rings, up to MOST_STEPS), "grow" (the biggest copy's size, 1 = as drawn; used when "auto"
is off), "auto" (True = the biggest copy just reaches every spot of its frame), "edge" (True = one ring edge lies
exactly on each drawn source: sizes moved so a copy is 1), "turn" (degrees each ring turns more than the one inside
it; the ring at the drawn outline isn't turned, user), "spacing" (-100..100: + = the small rings closer together),
"colours", "skip" (every other ring empty), "inside" (inside the drawn sources: "rings" / "empty" / "plain" = one
colour), "at" ([[u, v] or None, ...] in the shape's box, one per source in the drawing's order, which flips and
moves don't change; missing = its middle), "turns" ([None (= Turn) / "other" (= -Turn) / degrees, ...] per source,
the same way), "trim" (True = Cut at the outline: rings stop at their frame; off = they grow past it to Grow to)}.
A drawing with no frame (no loop holds another) grows rings out of every loop to Grow to, uncut.
Colours count from the drawn outline: the ring just inside it is colour 0, so Steps / Grow to don't change it."""

import json
import math

import numpy as np

from notes.custom import cut_out, frame_to_bp, frame_to_uv, in_turns, merged_rows, poly_edges, rows_spans
from notes.nested import mirrored, view_loops, view_of
from notes.paths import pitch_of, top_key

INSIDES = ("rings", "empty", "plain")
RIPPLES_DEFAULTS = {"steps": 60, "grow": 5.0, "auto": True, "edge": True, "turn": 0.0, "spacing": 0, "colours": 4,
                    "skip": False, "inside": "rings", "trim": True}
MOST_STEPS = 480  # user 2026-11-16: was 120, the same top as Nested
MOST_COLOURS = 16  # 16 with "Use channel 10" (the panel's limit: areas.most_colours)
MOST_GROW = 50.0  # 5000 %, as a size factor
RAYS = 720
GRID = 64  # grid points per side for Auto's frame check
SAMPLES = 96  # points per loop for the holds test
RECOLOUR = ("colours", "skip", "inside")  # settings that change colours only, not shapes
_rings = {}


def clean_ripples(c):
    """saved sh["ripples"] -> cleaned dict, or None (off)"""
    if not isinstance(c, dict):
        return None
    out = dict(RIPPLES_DEFAULTS)
    try:
        out["steps"] = max(2, min(MOST_STEPS, int(c.get("steps", out["steps"]))))
        grow = float(c.get("grow", out["grow"]))
        out["grow"] = max(1.0, min(MOST_GROW, grow)) if math.isfinite(grow) else RIPPLES_DEFAULTS["grow"]
        turn = float(c.get("turn", 0))
        out["turn"] = max(-180.0, min(180.0, turn)) if math.isfinite(turn) else 0.0
        out["spacing"] = max(-100, min(100, int(round(float(c.get("spacing", 0))))))
        out["colours"] = max(1, min(MOST_COLOURS, int(c.get("colours", out["colours"]))))
    except (TypeError, ValueError, OverflowError):
        return None
    for k in ("auto", "edge", "skip", "trim"):
        if k in c:
            out[k] = c[k] is True
    if c.get("inside") in INSIDES:
        out["inside"] = c["inside"]
    at = c.get("at")
    if isinstance(at, list) and any(at):
        out["at"] = [[float(p[0]), float(p[1])] if isinstance(p, (list, tuple)) and len(p) == 2
                     and all(isinstance(x, (int, float)) and math.isfinite(x) for x in p) else None for p in at[:1000]]
    turns = c.get("turns")
    if isinstance(turns, list) and any(t is not None for t in turns):
        out["turns"] = [OTHER if t == OTHER else max(-180.0, min(180.0, float(t)))
                        if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) else None
                        for t in turns[:1000]]
    return out


# ---------------------------------------------------------------- each source by hand

OTHER = "other"  # a source's turn: the opposite of Turn
_middles = {}
_parts = {}


def source_turn(cfg, n):
    """degrees per ring for source n: its own, else Turn (OTHER = -Turn)"""
    turns = cfg.get("turns") or []
    own = turns[n] if n < len(turns) else None
    return cfg["turn"] if own is None else -cfg["turn"] if own == OTHER else own


def own_list(cfg, key, n, value):
    """cfg's per-source list key with entry n set; all None = key removed"""
    got = list(cfg.get(key) or [])
    got += [None] * (n + 1 - len(got))
    got[n] = value
    out = {k: v for k, v in cfg.items() if k != key}
    if any(x is not None for x in got):
        out[key] = got
    return out


def set_source(sh, key, n, value):
    """source n's own "at" or "turns" entry; None clears it"""
    sh["ripples"] = own_list(sh["ripples"], key, n, value)


def recall(cache, key):
    """cached value for key, marked most recent; None if missing"""
    got = cache.pop(key, None)
    if got is not None:
        cache[key] = got
    return got


def remember(cache, key, value, most=30):
    """drops only the oldest past most, so heavy shapes aren't worked out again"""
    while len(cache) >= most:
        cache.pop(next(iter(cache)))
    cache[key] = value
    return value


def layout(sh):
    """(source middles in the box, a frame drawn?): no rings; the side panel asks at every refresh"""
    key = json.dumps([sh["strokes"], sh["pts"], sh.get("round")])
    got = recall(_middles, key)
    if got is not None:
        return got
    view, to_uv = view_of(sh), frame_to_uv(sh["pts"])
    found, framed = {}, False
    if view[1] > 0 and to_uv:
        a, c = view
        for frame, sources in parts(view_loops(sh, view)):
            framed = framed or frame is not None
            for n, src in sources:
                x, y = middle(src[0])
                found[n] = tuple(float(w) for w in to_uv(x - a * y / c, y / c))
    return remember(_middles, key, ([found[n] for n in sorted(found)], framed))


def source_middles(sh):
    """[(u, v), ...] source middles in the box, drawing order"""
    return layout(sh)[0]


def framed(sh):
    """True when a frame is drawn round the sources (Cut at the outline needs one)"""
    return layout(sh)[1]


def grows_free(sh):
    """rings not cut to a frame: they may run past the roll's edges"""
    return bool(sh.get("ripples")) and not (framed(sh) and sh["ripples"].get("trim", True))


def free_span(sh, ppq):
    """(first start, last end) ticks of free rings from tick 0; None = no rings. Velocity lines span these, not the
    drawing (rings past it would share one velocity)"""
    s = ripple_spans(sh, ppq)
    if not len(s):
        return None
    return max(0, int(s[:, 0].min())), int(s[:, 1].max())


def centre_uv(sh, n):
    """source n's centre (u, v) in the box: its own, else its middle"""
    at = sh["ripples"].get("at") or []
    return tuple(at[n]) if n < len(at) and at[n] else source_middles(sh)[n]


def handle_spots(sh):
    """[(beat, pitch), ...] for each source's centre handle; a sliced piece uses its whole's sources"""
    whole = sh
    if sh.get("cut"):
        from notes.sliced import source
        got = source(sh)
        if got and got[0].get("ripples"):
            whole = got[0]
    to_bp = frame_to_bp(whole["pts"])
    return [to_bp(*centre_uv(whole, n)) for n in range(len(source_middles(whole)))]


# ---------------------------------------------------------------- frames and sources

CHUNK = 2_000_000  # points x sides per pass (bigger needs GBs for a 5000-point loop)


def chunked(f):
    """runs f on the points in chunks of CHUNK"""
    def run(pts, loop, *more):
        step = max(1, CHUNK // max(1, len(loop)))
        if len(pts) <= step:
            return f(pts, loop, *more)
        return np.concatenate([f(pts[i:i + step], loop, *more) for i in range(0, len(pts), step)])
    return run


@chunked
def inside_many(pts, loop):
    """bool per point: inside the loop (even-odd)"""
    xa, ya = loop[:, 0], loop[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    x, y = pts[:, :1], pts[:, 1:]
    cross = (ya > y) != (yb > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xs = xa + (y - ya) * (xb - xa) / (yb - ya)
    return (np.count_nonzero(cross & (x < xs), axis=1) % 2).astype(bool)


@chunked
def near_many(pts, loop, eps):
    """bool per point: within eps of the outline"""
    a, b = loop, np.roll(loop, -1, axis=0)
    d = b - a
    ll = (d ** 2).sum(axis=1)
    rel = pts[:, None, :] - a[None]
    t = np.clip((rel * d[None]).sum(axis=2) / np.where(ll > 0, ll, 1)[None], 0, 1)
    gap = rel - t[..., None] * d[None]
    return (np.hypot(gap[..., 0], gap[..., 1]) <= eps).any(axis=1)


def spread_round(loop, n=SAMPLES):
    """n points evenly spaced along the outline, corners included"""
    closed = np.concatenate([loop, loop[:1]])
    seg = np.hypot(*np.diff(closed, axis=0).T)
    at = np.concatenate([[0], np.cumsum(seg)])
    if at[-1] <= 0:
        return loop
    t = np.linspace(0, at[-1], n, endpoint=False)
    even = np.column_stack([np.interp(t, at, closed[:, 0]), np.interp(t, at, closed[:, 1])])
    return np.concatenate([even, loop])


def loop_area(p):
    x, y = p[:, 0], p[:, 1]
    return abs(float((x * np.roll(y, -1) - np.roll(x, -1) * y).sum())) / 2


def parts(loops):
    """[(frame, [(n, [outline, loops inside it...])])]; n = place in drawing order over all frames; no holding loops:
    frame None, each loop its own source (rings grow with no frame, user)"""
    if not loops:
        return []
    allp = np.concatenate(loops)
    # keyed by shape, not place: a moved shape reuses the answer (drag steps took seconds)
    key = (len(loops), tuple(map(len, loops)), np.round(allp - allp.min(axis=0), 9).tobytes())
    got = recall(_parts, key)
    if got is not None:
        return of_loops(got, loops)
    eps = 1e-7 * max(float(np.ptp(allp, axis=0).max()), 1e-12)
    areas = [loop_area(p) for p in loops]
    spots = [spread_round(p) for p in loops]
    boxes = [(p.min(axis=0) - eps, p.max(axis=0) + eps) for p in loops]
    holders = []
    for i, p in enumerate(loops):
        got = []
        for j, q in enumerate(loops):
            if j == i or areas[j] <= areas[i]:
                continue
            lo, hi = boxes[j]  # spots outside q's box can't be held: skip the slow test
            inbox = np.count_nonzero(((spots[i] >= lo) & (spots[i] <= hi)).all(axis=1))
            if inbox * 2 <= len(spots[i]):
                continue
            s = spots[i][~near_many(spots[i], q, eps)]
            if len(s) and np.count_nonzero(inside_many(s, q)) * 2 > len(s):
                got.append(j)
        holders.append(got)
    depth = [len(h) for h in holders]
    frames = {i: [] for i in range(len(loops)) if depth[i] == 0}
    sources = {}
    for i in range(len(loops)):
        if depth[i] == 1:
            sources[i] = [i]
            frames[holders[i][0]].append(i)
    for i in range(len(loops)):  # deeper loops join the smallest source holding them
        if depth[i] >= 2:
            mine = [j for j in holders[i] if j in sources]
            if mine:
                sources[min(mine, key=lambda j: areas[j])].append(i)
    # no holding loops: each is its own source, no frame; an empty frame beside a filled one stays empty (user)
    lone = [] if sources else list(frames)
    for i in lone:
        sources[i] = [i]
    order = {i: n for n, i in enumerate(sorted(sources))}
    found = [(f, srcs) for f, srcs in frames.items() if srcs] + ([(None, lone)] if lone else [])
    got = remember(_parts, key, [(f, [(order[i], sources[i]) for i in srcs]) for f, srcs in found])
    return of_loops(got, loops)


def of_loops(plan, loops):
    """parts' plan (loop numbers) -> the loops"""
    return [(None if f is None else loops[f], [(n, [loops[k] for k in ks]) for n, ks in srcs]) for f, srcs in plan]


def middle(p):
    """a loop's area centre; its points' average when the area is 0"""
    x, y = p[:, 0], p[:, 1]
    x1, y1 = np.roll(x, -1), np.roll(y, -1)
    c = x * y1 - x1 * y
    a = c.sum() / 2
    if abs(a) < 1e-12:
        return np.array([x.mean(), y.mean()])
    return np.array([((x + x1) * c).sum() / (6 * a), ((y + y1) * c).sum() / (6 * a)])


def centres(sh, sources, view):
    """each source's centre in the view: its "at", else its middle"""
    at = sh["ripples"].get("at") or []
    a, c = view
    to_bp = frame_to_bp(sh["pts"])
    out = []
    for n, src in sources:
        uv = at[n] if n < len(at) else None
        if uv:
            b, p = to_bp(*uv)
            out.append(np.array([b + a * p, c * p]))
        else:
            out.append(middle(src[0]))
    return out


# ---------------------------------------------------------------- ring sizes

def reach(outline, centre):
    """distance to the outline per ray (farthest crossing; 0 = none)"""
    t = np.linspace(0, 2 * math.pi, RAYS, endpoint=False)
    dx, dy = np.cos(t)[:, None], np.sin(t)[:, None]
    a = outline - centre
    e = np.roll(a, -1, axis=0) - a
    den = dx * e[:, 1] - dy * e[:, 0]
    with np.errstate(divide="ignore", invalid="ignore"):
        r = (a[:, 0] * e[:, 1] - a[:, 1] * e[:, 0]) / den
        u = (a[:, 0] * dy - a[:, 1] * dx) / den
    ok = (np.abs(den) > 1e-15) & (r > 0) & (u >= 0) & (u <= 1)
    return np.where(ok, r, 0).max(axis=1)


def frame_spots(frame):
    """grid spots inside the frame plus its corners (Auto)"""
    (x0, y0), (x1, y1) = frame.min(axis=0), frame.max(axis=0)
    gx, gy = np.meshgrid(np.linspace(x0, x1, GRID), np.linspace(y0, y1, GRID))
    g = np.column_stack([gx.ravel(), gy.ravel()])
    return np.concatenate([g[inside_many(g, frame)], frame])


def auto_grow(frame, sources, mids, turned):
    """size the biggest copy needs to cover every frame spot; turned sources count their nearest reach all round"""
    spots = frame_spots(frame)
    need = np.full(len(spots), np.inf)
    for (_, src), c, turned in zip(sources, mids, turned):
        r = reach(src[0], c)
        d = spots - c
        if turned:
            rr = np.full(len(spots), r[r > 0].min() if (r > 0).any() else 0)
        else:
            rr = r[np.round(np.arctan2(d[:, 1], d[:, 0]) / (2 * math.pi) * RAYS).astype(int) % RAYS]
        with np.errstate(divide="ignore", invalid="ignore"):
            need = np.minimum(need, np.where(rr > 0, np.hypot(d[:, 0], d[:, 1]) / rr, np.inf))
    worst = need[np.isfinite(need)]
    return float(worst.max()) * 1.02 if len(worst) else 1.0


def ring_sizes(cfg, grow):
    """each ring's copy size, smallest first; k1 = ring at the drawn outline. edge: that size becomes exactly 1 (sizes
    only grow, so Auto still fills)"""
    n = cfg["steps"]
    p = 2.0 ** (cfg["spacing"] / 50)
    s = [grow * ((k + 1) / n) ** p for k in range(n)]
    if cfg["edge"] and s[0] <= 1:
        k1 = max(k for k in range(n) if s[k] <= 1)
        f = 1 / s[k1]
        return [x * f for x in s], k1
    return s, min(range(n), key=lambda k: abs(s[k] - 1))


# ---------------------------------------------------------------- notes

def to_bp_loops(loops, view):
    """loops in the view -> closed loops in beats / pitch"""
    a, c = view
    out = []
    for p in loops:
        q = p[:, 1] / c
        b = np.column_stack([p[:, 0] - a * q, q])
        out.append(np.concatenate([b, b[:1]]))
    return out


def spans_of(loops_bp, ppq, wind=False):
    """(start, end, key) rows of closed loops, filled even-odd; wind = nonzero fill, so crossings and holes stay filled
    (sh["union"])"""
    if not loops_bp:
        return np.zeros((0, 3), np.int64)
    ps = np.concatenate(loops_bp)[:, 1]
    q0, q1 = max(0, pitch_of(float(ps.min()))), min(top_key(), pitch_of(float(ps.max())))
    found = rows_spans(poly_edges(loops_bp, loops=True), q0, q1, ppq, wind)
    return np.asarray(found, np.int64).reshape(-1, 3)[:, [1, 2, 0]]


def union_spans(sets, ppq, wind=False):
    """sets of closed loops unioned in one pass: each set moved into its own time lane so they can't cancel, then moved
    back (a pass per set was most of the time)"""
    if len(sets) == 1:
        return spans_of(sets[0], ppq, wind)
    lows = [math.floor(min(float(p[:, 0].min()) for p in s)) for s in sets]
    wide = max(float(max(p[:, 0].max() for p in s)) - lo for s, lo in zip(sets, lows)) + 2
    lane = int(math.ceil(wide))
    shifts = [j * lane - lo for j, lo in enumerate(lows)]
    moved = [p + np.array([sh, 0.0]) for s, sh in zip(sets, shifts) for p in s]
    found = spans_of(moved, ppq, wind)
    if not len(found):
        return found
    j = np.clip(found[:, 0] // (lane * ppq), 0, len(sets) - 1)
    back = np.asarray(shifts, np.int64)[j] * ppq
    found = np.column_stack([found[:, 0] - back, found[:, 1] - back, found[:, 2]])
    return merged_rows(found)


def within(spans, area):
    """spans cut to the parts inside area"""
    if not len(spans) or not len(area):
        return np.zeros((0, 3), np.int64)
    return cut_out(spans, cut_out(spans, area))


def ripple_rings(sh, ppq):
    """[(pieces, k1, drawn, framed)] per frame: pieces[k] = ring k's stretches not covered by a smaller ring; drawn =
    the sources' insides; framed = a frame was drawn"""
    cfg = sh["ripples"]
    shaped = {k: v for k, v in cfg.items() if k not in RECOLOUR}
    wind = bool(sh.get("union"))  # closed in like Nested: overlaps don't cancel
    key = (json.dumps([sh["strokes"], sh["pts"], shaped, sh.get("round")]), wind, ppq)
    got = recall(_rings, key)
    if got is not None:
        return got
    got = []
    view = view_of(sh)
    if view[1] > 0:
        taken = np.zeros((0, 3), np.int64)  # overlapping frames: the earlier one keeps the overlap
        for frame, sources in parts(view_loops(sh, view)):
            cut = frame is not None and cfg["trim"]
            if cut:
                area = merged_rows(spans_of(to_bp_loops([frame], view), ppq, wind))
                area = cut_out(area, taken) if len(taken) and len(area) else area
                keep = (lambda s, area=area: within(s, area))
            else:  # no frame, or Cut off: rings go as far as they grow (user)
                keep = (lambda s, taken=taken: cut_out(s, taken) if len(s) and len(taken) else s)
            pieces, k1, drawn = make_rings(sh, cfg, frame if cut else None, sources, view, keep, ppq)
            if not cut:
                area = merged_rows(np.concatenate([drawn] + pieces))
            taken = merged_rows(np.concatenate([taken, area]))
            got.append((pieces, k1, drawn, frame is not None))
    return remember(_rings, key, got)


def make_rings(sh, cfg, frame, sources, view, keep, ppq):
    """(pieces, k1, drawn) for one frame, each through keep; frame None = Grow to size, never Auto"""
    wind = bool(sh.get("union"))
    mids = centres(sh, sources, view)
    turns = [source_turn(cfg, n) for n, _ in sources]
    fill = cfg["auto"] and frame is not None
    grow = auto_grow(frame, sources, mids, [bool(t) for t in turns]) if fill else cfg["grow"]
    sizes, k1 = ring_sizes(cfg, grow)
    way = -1 if mirrored(sh) else 1  # a flipped shape turns the other way (its fill mirrors)
    covered = np.zeros((0, 3), np.int64)
    pieces = []
    for k, size in enumerate(sizes):
        sets = [to_bp_loops(copy_of(src, c, size, way * math.radians(t) * (k - k1)), view)
                for (_, src), c, t in zip(sources, mids, turns)]
        ring = union_spans(sets, ppq, wind)
        piece = cut_out(ring, covered) if len(covered) and len(ring) else ring
        covered = merged_rows(np.concatenate([covered, ring]))
        pieces.append(keep(piece))
    drawn = keep(union_spans([to_bp_loops(src, view) for _, src in sources], ppq, wind))
    return pieces, k1, drawn


def copy_of(src, c, size, a):
    """loops scaled by size and turned by a (radians) round c"""
    co, si = math.cos(a) * size, math.sin(a) * size
    return [np.column_stack([c[0] + co * (p[:, 0] - c[0]) - si * (p[:, 1] - c[1]),
                             c[1] + si * (p[:, 0] - c[0]) + co * (p[:, 1] - c[1])]) for p in src]


def biggest_ring(sh, sources, view):
    """outer edge of free rings: each source's biggest copy"""
    cfg = sh["ripples"]
    sizes, k1 = ring_sizes(cfg, cfg["grow"])
    way = -1 if mirrored(sh) else 1
    k = len(sizes) - 1
    return [p for (n, src), c in zip(sources, centres(sh, sources, view))
            for p in copy_of(src, c, sizes[k], way * math.radians(source_turn(cfg, n)) * (k - k1))]


def inside_any(loops, x, y):
    """bool per spot: inside any of the loops (even-odd each)"""
    x, y = np.asarray(x, float).reshape(-1), np.asarray(y, float).reshape(-1)
    out = np.zeros(len(x), bool)
    for p in loops:
        p = np.asarray(p, float)
        x0, y0, x1, y1 = p[:-1, 0], p[:-1, 1], p[1:, 0], p[1:, 1]
        across = (y0[None] > y[:, None]) != (y1[None] > y[:, None])
        with np.errstate(divide="ignore", invalid="ignore"):
            at = x0[None] + (y[:, None] - y0[None]) * (x1 - x0)[None] / (y1 - y0)[None]
        out |= (across & (x[:, None] < at)).sum(axis=1) % 2 == 1
    return out


def edge_outline(sh):
    """(loops, fill test) for the outline gate, beats / pitch: the frames the rings are cut to (or each biggest ring
    when free), plus the empty sources as holes; test = inside any copy, outside the holes"""
    view = view_of(sh)
    if view[1] <= 0:
        return [], None
    outer, holes, free = [], [], False
    for frame, sources in parts(view_loops(sh, view)):
        if frame is not None and sh["ripples"]["trim"]:
            outer.append(frame)
        else:
            outer += biggest_ring(sh, sources, view)
            free = True
        holes += [p for _, src in sources for p in src] if sh["ripples"]["inside"] == "empty" else []
    outer, holes = [p.tolist() for p in to_bp_loops(outer, view)], [p.tolist() for p in to_bp_loops(holes, view)]
    if not free:
        return outer + holes, None

    def test(x, y):
        x, y = np.asarray(x, float), np.asarray(y, float)
        x, y = x.reshape(len(x), -1)[:, 0], y.reshape(len(y), -1)[:, 0]
        return inside_any(outer, x, y) & ~inside_any(holes, x, y)
    test.mode = "ripples"
    return outside_parts(outer) + holes, test


def outside_parts(loops):
    """loop lines as polylines, minus stretches inside another loop (the band follows the outer edge only)"""
    out = []
    for i, p in enumerate(loops):
        p = np.asarray(p, float)
        others = loops[:i] + loops[i + 1:]
        mid = (p[:-1] + p[1:]) / 2
        keep = ~inside_any(others, mid[:, 0], mid[:, 1]) if others else np.ones(len(mid), bool)
        run = []
        for j, k in enumerate(keep):
            if k:
                run = run or [p[j].tolist()]
                run.append(p[j + 1].tolist())
            elif run:
                out.append(run)
                run = []
        if run:
            out.append(run)
    return out


def ripple_spans(sh, ppq):
    """(start, end, key, colour) ticks of every filled stretch, like nested.nested_spans."""
    cfg = sh["ripples"]
    rounds = bool(sh.get("_rounds"))
    every = 2 if cfg["skip"] else 1
    out = []
    for pieces, k1, drawn, _ in ripple_rings(sh, ppq):
        lift = (k1 // every // cfg["colours"] + 1) * cfg["colours"]  # keeps turns >= 0
        for k, piece in enumerate(pieces):
            d = k1 - k  # the ring just inside the outline first
            if d % every or not len(piece):
                continue
            if cfg["inside"] != "rings" and len(drawn):
                piece = cut_out(piece, drawn)
            colour = in_turns((-d) // every + lift, cfg["colours"], rounds)
            out.append(np.column_stack([piece, np.full(len(piece), colour, np.int64)]))
        if cfg["inside"] == "plain" and len(drawn):
            out.append(np.column_stack([drawn, np.full(len(drawn), in_turns(lift, cfg["colours"], rounds),
                                                       np.int64)]))
    out = [o for o in out if len(o)]
    if not out:
        return np.zeros((0, 4), np.int64)
    got = np.concatenate(out)
    return got[np.lexsort((got[:, 0], got[:, 2]))].astype(np.int64)
