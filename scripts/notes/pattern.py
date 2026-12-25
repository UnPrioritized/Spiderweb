"""Patterns along a curve: a formula (like a wave) laid along the curve, which stays as the dotted "origin path".

sh["pattern"] = {"preset": which preset it came from ("" = typed by hand), "formula": y of x for ONE loop (x goes
0 -> 1 along the loop, y = how far to the side, in keys), "vars": {name: number} for the other names in it (like
height), maybe "along": a formula of x moving the line forward / back along the curve, in loops (going back makes
curls; none = 0), "loops": how many times the loop repeats, "each": on a joined curve, every piece gets all the loops
(else they run on across the pieces), "k": beats per key on screen when it was put on (sideways is worked out as
the piano roll looked then, like arcs), "mirror": the other side (flipping the shape), "scale": sideways size after
turning the shape (like tumours)}, and maybe "name" (a saved pattern's) and "loop" = the loop edited by hand as a
curve {"pts": anchors + handles in (along 0 -> 1, sideways in keys), "sharp": corners} (bezier.py): it's used instead
of the formula, which stays so the loop can go back to it. Maybe "graphs": {"loops" or a number's name: [[u, f],
...]} (u 0 -> 1 along the line, f = multiplier, like tumours' graphs): "loops" = how crowded the loops are there
(loop_warp; the count stays).
Both a pattern and a shape may have "sym" = symmetric halves picked by the user: "mirror" (the second half is the
first half mirrored, like an arch) or "turn" (turned half-way round, like an S); only the formula's first half counts.

Sideways = to the left of the way the curve goes, so on a curve going forward in time, up."""

import functools
import math

import numpy as np

from files.lang import tr
from files.mathexpr import formula, without_lead

LOOP_SAMPLES = 256  # a multiple of 4, so a zigzag's tips are exact
MAX_POINTS = 400000  # most points a pattern makes; a huge loop count can't hang the program
MAX_LOOPS = MAX_POINTS // 8  # 8 points a loop at least, so each keeps its shape; the Loops box stops here (user: more
                             # cut the line short)
MOST_SIDE = 4096.0  # keys: the farthest a pattern goes to the side; a Height of a billion ran out of memory (heavy
                    # sweep 2026-11-17)

PATTERN_PRESETS = [
    ("wave", tr("pattern.wave"), "height * sin(x * 2 * pi)", {"height": 4.0}),
    ("zigzag", tr("pattern.zigzag"), "height * 2 / pi * asin(sin(x * 2 * pi))", {"height": 4.0}),
    ("bounce", tr("pattern.bounce"), "height * abs(sin(x * pi))", {"height": 4.0}),
    ("square", tr("pattern.square_wave"), "height * max(-1, min(1, steep * sin(x * 2 * pi)))",
     {"height": 4.0, "steep": 8.0}),
    ("saw", tr("pattern.sawtooth"), "height * 2 * (x - floor(x + 0.5))", {"height": 4.0}),
    ("teeth", tr("pattern.teeth"), "height * (1 - abs(2 * x - 1))", {"height": 4.0}),
    ("spikes", tr("pattern.spikes"), "height * (1 - abs(2 * x - 1))^sharp", {"height": 4.0, "sharp": 3.0}),
    ("bumps", tr("pattern.half_circles"), "height * sqrt(max(0, 1 - (2 * x - 1)^2))", {"height": 4.0}),
    ("stairs", tr("pattern.stair_steps"), "height * min(steps, floor((1 - abs(2 * x - 1)) * (steps + 1))) / steps",
     {"height": 4.0, "steps": 3.0}),
    ("swell", tr("pattern.swell"), "height * sin(x * pi) * sin(x * waves * 2 * pi)", {"height": 4.0, "waves": 4.0}),
    ("fade", tr("pattern.fading_wave"), "height * (1 - x) * sin(x * waves * 2 * pi)", {"height": 4.0, "waves": 4.0}),
    ("curls", tr("pattern.curls"), "height * (1 - cos(x * 2 * pi)) / 2", {"height": 4.0, "curl": 2.0}),
]
PRESET_NAMES = {pid: name for pid, name, _, _ in PATTERN_PRESETS}
# presets that also move the line along the curve; over 1, curl makes it run back
PRESET_ALONG = {"curls": "curl * sin(x * 2 * pi) / (2 * pi)"}
LOOPS_DEFAULT = 4.0


SYMS = ("mirror", "turn")
# Around the centre (user 2026-11-19, shapes only): only the first of N equal slices of t counts; the rest are it turned
# round the centre
# N = typed slices, else petals (Flower's), else SLICES_DEFAULT
AROUND = "around"
SHAPE_SYMS = SYMS + (AROUND,)
SLICES_MIN, SLICES_MAX, SLICES_DEFAULT = 2, 100, 6


def clean_slices(v):
    """Typed slice count made valid (SLICES_MIN..SLICES_MAX, whole), or None."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    # halves round up (Python's round() goes to even: 4.5 gave 4)
    return int(max(SLICES_MIN, min(SLICES_MAX, math.floor(v + 0.5)))) if math.isfinite(v) else None


def shape_slices(p):
    """Slice count of a shape set to Around the centre."""
    typed = clean_slices(p.get("slices")) if p.get("slices") is not None else None
    if typed is not None:
        return typed
    petals = clean_slices(p.get("vars", {}).get("petals")) if "petals" in p.get("vars", {}) else None
    return petals if petals is not None else SLICES_DEFAULT


def own_slices(p):
    """Slices unlinked by hand (user 2026-11-19: a drag changes only that slice), as {number: curve}; keys are text, as
    saved; each drawn where slice 0 sits."""
    out = {}
    for key, c in ((p.get("loop") or {}).get("own") or {}).items():
        try:
            out[int(key)] = c
        except (TypeError, ValueError):
            pass
    return out


def pinned_ends(pts, shared):
    """Unlinked slice's points moved so its ends sit on the shared slice's ends, so joins never open (user
    2026-11-19)."""
    out = [list(q) for q in pts]
    last = len(out) - 1
    for end, handle in ((0, 1), (last, last - 1)):
        dx, dy = shared[end if end == 0 else -1][0] - out[end][0], shared[end if end == 0 else -1][1] - out[end][1]
        for j in (end, handle):
            out[j] = [out[j][0] + dx, out[j][1] + dy]
    return out


def keep_sym(new, old):
    """new with old's symmetry, Flatten, Softness and, for a shape, Around settings kept."""
    old = old or {}
    shape = "x" in new
    if old.get("sym") in (SHAPE_SYMS if shape else SYMS):
        new["sym"] = old["sym"]
    if shape and old.get("slices") is not None and clean_slices(old["slices"]) is not None:
        new["slices"] = clean_slices(old["slices"])
    for key in ("flatten", "soft"):
        try:
            v = float(old.get(key, 0.0))
        except (TypeError, ValueError):
            continue
        if math.isfinite(v) and (v > 0 or key == "soft" and key in old):
            new[key] = max(0.0, min(100.0, v))
    return new


SOFT_DEFAULT = 50.0  # % Softness shown until one is typed


def flattened(side, peak, flatten, soft):
    """Bumps pressed flat at a wall (100 - flatten) % of the peak; soft % rounds the knee (0 = hard corners, 100 =
    round)."""
    cap = (1 - flatten / 100) * peak
    x = np.abs(side)
    w = soft / 100 * min(cap, peak - cap)
    if w <= 1e-12:
        out = np.minimum(x, cap)
    else:  # smooth quadratic knee from cap - w to cap + w
        out = np.where(x <= cap - w, x, np.where(x >= cap + w, cap, x - (x - (cap - w)) ** 2 / (4 * w)))
    return np.sign(side) * out


def new_pattern(preset, k, old=None):
    """Pattern from a preset; k = beats per key on screen; old keeps its loops, Each, symmetry and graphs that still
    fit."""
    _, _, text, values = next(p for p in PATTERN_PRESETS if p[0] == preset)
    old = old or {}
    out = {"preset": preset, "formula": text, "vars": dict(values), "loops": old.get("loops", LOOPS_DEFAULT),
           "each": old.get("each", False), "k": k, "mirror": False, "scale": 1.0}
    if preset in PRESET_ALONG:
        out["along"] = PRESET_ALONG[preset]
    graphs = clean_pattern_graphs(old.get("graphs"), values)
    if graphs:
        out["graphs"] = graphs
    return keep_sym(out, old)


def pattern_names(text, along=""):
    """Number names in a pattern's formulas; ValueError if one can't be read."""
    names = formula(text, named=True).names
    if along.strip():
        names = names + [n for n in formula(along, named=True).names if n not in names]
    if "loops" in names:  # "loops" is the Loops box's name, so a number can't take it
        raise ValueError(tr("pattern.loops_taken"))
    return names


def clean_loop(c):
    """Hand-drawn loop from a file made valid, or None."""
    try:
        pts = [[float(a), float(b)] for a, b in c["pts"]]
        n = len(pts)
        if n < 4 or (n - 1) % 3 or not all(math.isfinite(a) for q in pts for a in q):
            return None
        out = {"pts": pts}
        sharp = sorted({int(a) for a in c.get("sharp", ()) if 0 < int(a) < (n - 1) // 3})
        if sharp:
            out["sharp"] = sharp
        if c.get("sym") in ("mirror", "turn", "flip") and (n - 1) % 6 == 0:  # symmetric halves (see bezier.py)
            out["sym"] = c["sym"]
        if c.get("slice"):  # one slice of an Around-the-centre shape; way = which way round it turns
            out["slice"] = True
            if c.get("way") in (1, -1):
                out["way"] = int(c["way"])
            own = {}
            for key, o in (c.get("own") or {}).items() if isinstance(c.get("own"), dict) else ():
                try:
                    k = int(key)
                except (TypeError, ValueError):
                    continue
                o = clean_loop({"pts": o.get("pts"), "sharp": o.get("sharp", ())}) if isinstance(o, dict) else None
                if o and 0 <= k < SLICES_MAX:
                    own[str(k)] = o
            if own:
                out["own"] = own
        return out
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def clean_pattern(p):
    """Pattern from a file made valid, or None."""
    if not isinstance(p, dict):
        return None
    loop = clean_loop(p["loop"]) if isinstance(p.get("loop"), dict) else None
    try:
        values = {str(a): float(b) for a, b in dict(p.get("vars", {})).items()}
        try:
            text, along = str(p.get("formula", "")), str(p.get("along", ""))
            names = pattern_names(text, along)
        except ValueError:
            if not loop:
                return None
            text, along, names = "", "", []  # a hand-drawn loop needs no formula
        out = {"preset": str(p.get("preset", "")), "formula": text,
               "vars": {n: values.get(n, 1.0) for n in names}, "loops": min(float(p.get("loops", LOOPS_DEFAULT)), MAX_LOOPS),
               "each": bool(p.get("each", False)), "k": float(p.get("k", 1.0)), "mirror": bool(p.get("mirror")),
               "scale": float(p.get("scale", 1.0))}
    except (KeyError, TypeError, ValueError):
        return None
    if not (out["loops"] > 0 and out["k"] > 0 and math.isfinite(out["scale"])):
        return None
    out["k"] = min(max(out["k"], 1e-4), 1e4)  # beats per key, clamped (a file's huge value ran out of memory)
    if along.strip():
        out["along"] = along
    if p.get("name"):
        out["name"] = str(p["name"])
    if loop:
        out["loop"] = loop
    graphs = clean_pattern_graphs(p.get("graphs"), out["vars"])
    if graphs:
        out["graphs"] = graphs
    return keep_sym(out, p)


def clean_pattern_graphs(graphs, values):
    """Graphs from a file, keeping only the usable ones; None if none are left."""
    from notes.tumour import clean_graph
    if not isinstance(graphs, dict):
        return None
    out = {key: g for key in ("loops", *values) if (g := clean_graph(graphs.get(key)))}
    return out or None


def pattern_name(p):
    """Saved name, else the preset's name; "(edited by hand)" once the loop is hand-drawn."""
    if p.get("name"):
        return p["name"]
    name = PRESET_NAMES.get(p.get("preset"), tr("pattern.custom"))
    return tr("pattern.edited", name=name) if p.get("loop") else name


def loop_pieces(holder):
    """Pieces a pattern runs along: polygon sides, joined-curve pieces, else 1."""
    if "points" in holder and "style" in holder:  # a star's sides are twice its points
        return holder["points"] * (2 if holder["style"] == "star" else 1)
    return len(holder.get("gaps") or ()) + 1  # a crossing star's loops together make one side per point


def most_loops(holder, each=None, layer="pattern"):
    """Most Loops a pattern on holder can have: MAX_LOOPS, shared across pieces when Each is on (50,000 on 200 sides
    made 80 million points)."""
    if each is None:
        each = (holder.get(layer) or {}).get("each", False)
    return MAX_LOOPS if not each else max(1, MAX_LOOPS // loop_pieces(holder))


FORMULA_KINDS = ("curve", "line", "poly", "arc")  # shape kinds that take formulas


def origin_paths(sh):
    """Origin path(s) of a shape before its formulas: one per curve piece, else one."""
    from notes.bezier import anchor_count, sample
    pts = [tuple(q) for q in sh["pts"]]
    if sh["kind"] in ("line", "poly"):
        return [pts]
    if sh["kind"] == "arc":
        from notes.arc import arc_points
        return [arc_points(pts, sh.get("k", 1.0))]
    paths, a0 = [], 0
    for a1 in list(sh.get("gaps", [])) + [anchor_count(pts) - 1]:
        paths.append(sample(pts[3 * a0:3 * a1 + 1], 240))
        a0 = a1 + 1
    return paths


def loop_length(sh):
    """Length of one loop in keys as the piano roll looked when put on (first piece's if Each), along the shape if
    any."""
    p = sh["pattern"]
    paths = origin_paths(sh)
    if sh.get("shape"):
        paths = shape_paths(paths, sh["shape"])
    lengths = [float(np.hypot(*np.diff(np.asarray(a, float) / [p["k"], 1.0], axis=0).T).sum()) for a in paths]
    return (lengths[0] if p["each"] else sum(lengths)) / p["loops"]


@functools.lru_cache(maxsize=256)
def _loop(text, values, sym, along=""):
    fns = [formula(text, named=True)] + ([formula(along, named=True)] if along.strip() else [])
    vals = dict(values)
    u = np.linspace(0.0, 1.0, LOOP_SAMPLES + 1)
    half = LOOP_SAMPLES // 2
    xs = u.tolist()[:half + 1] if sym else u.tolist()  # symmetric: only the first half is computed
    got = []
    for fn in fns:
        out = []
        for x in xs:
            try:
                y = fn(x, vals)
            except (ValueError, ArithmeticError, TypeError, KeyError):
                raise ValueError(tr("pattern.can_t_work_it_out_at", x=round(x, 3)))
            if not math.isfinite(y):
                raise ValueError(tr("pattern.can_t_work_it_out_at", x=round(x, 3)))
            out.append(y)
        got.append(np.array(out))
    v = got[0]
    if sym == "mirror":  # mirror: across the middle's up-and-down line
        v = np.concatenate([v, v[-2::-1]])
    elif sym == "turn":  # turn: half-way round the middle point
        v = np.concatenate([v, 2 * v[-1] - v[-2::-1]])
    if len(got) > 1:  # with symmetry, the second half's shifts run back (mirrored)
        a = got[1]
        if sym:
            a = np.concatenate([a, -a[-2::-1]])
        u = u + a
    return u, v


def formula_loop(p):
    """One formula loop as (along 0 -> 1, sideways keys) arrays, unmirrored and unscaled; ValueError if it can't be
    worked out."""
    return _loop(p["formula"], tuple(sorted(p["vars"].items())), p.get("sym") if p.get("sym") in SYMS else None,
                 p.get("along", ""))


def loop_points(p):
    """One loop as (along 0 -> 1, sideways keys) arrays: hand-drawn if there is one, else the formula's; ValueError if
    the formula fails."""
    if p.get("loop"):
        from notes.bezier import sample
        a = np.asarray(sample([tuple(q) for q in p["loop"]["pts"]], 64), float)
        u, v = a[:, 0], a[:, 1]
    else:
        u, v = formula_loop(p)
    return u, v * (-p["scale"] if p["mirror"] else p["scale"])


def _normals(pts):
    """Unit vectors to the left of the path at each point."""
    d = np.diff(pts, axis=0)
    n = np.hypot(d[:, 0], d[:, 1])[:, None]
    d = np.where(n > 1e-12, d / np.where(n > 1e-12, n, 1.0), 0.0)
    t = np.vstack([d[:1], d[:-1] + d[1:], d[-1:]])
    n = np.hypot(t[:, 0], t[:, 1])[:, None]
    t = np.where(n > 1e-12, t / np.where(n > 1e-12, n, 1.0), 0.0)
    return np.column_stack([-t[:, 1], t[:, 0]])


def _lay(pts, lengths, s, v):
    """Points at distances s along the path, moved v sideways; past either end, straight on."""
    x = np.interp(s, lengths, pts[:, 0])
    y = np.interp(s, lengths, pts[:, 1])
    nrm = _normals(pts)
    nx, ny = np.interp(s, lengths, nrm[:, 0]), np.interp(s, lengths, nrm[:, 1])
    n = np.hypot(nx, ny)
    n = np.where(n > 1e-12, n, 1.0)
    nx, ny = nx / n, ny / n
    for end, beyond in ((0, s < 0), (-1, s > lengths[-1])):
        if beyond.any():
            over = s[beyond] - lengths[end]
            tx, ty = nrm[end, 1], -nrm[end, 0]  # the path's direction at that end
            x[beyond] += tx * over
            y[beyond] += ty * over
    return np.column_stack([x + nx * v, y + ny * v])


# ---------------------------------------------------------------- shapes of the curve
# Shape: x(t), y(t) for t 0 -> 1, fitted to the curve (open: from its start to its end; closed: centred on that line,
# from its leftmost point).

SHAPE_SAMPLES = 1024
# ends closer than this share of its size count as closed (a float leftover froze a 10,000x stretch; Flower's 1e-4 must
# count too)
CLOSED_SHARE = 1e-3


# A shape typed as a polar line r(t) has its x / y written from it; typing x / y by hand drops it. Presets start as x /
# y (user 2026-11-16); Flower's use polar_xy so Polar finds its r line.
def polar_xy(r, span=None):
    """x(t), y(t) texts of r(t), once round as t goes over its span (None = 0 -> 1)."""
    r = without_lead(r)  # strips a pasted "r = "
    if span is None:
        turn = "t * 2 * pi"
    elif span[0].strip() == "0":
        turn = f"t / ({span[1]}) * 2 * pi"
    else:
        turn = f"(t - ({span[0]})) / (({span[1]}) - ({span[0]})) * 2 * pi"
    return f"({r}) * cos({turn})", f"({r}) * sin({turn})"


# t's span (user 2026-11-16: websites often run t from 0 to 2 pi), [from, to] as typed;
# like "2pi"; missing = 0 -> 1. Presets have none.
def span_numbers(span):
    """[from, to] texts -> numbers; ValueError if unreadable or equal."""
    try:
        lo, hi = (float(formula(str(s), var="\0")(0.0)) for s in span)
    except (TypeError, ValueError, ArithmeticError):
        raise ValueError(tr("pattern.t_span_bad"))
    if not (math.isfinite(lo) and math.isfinite(hi)) or lo == hi:
        raise ValueError(tr("pattern.t_span_bad"))
    return lo, hi


def t_span(p):
    """Span texts [from, to], or None for 0 -> 1."""
    s = p.get("t_span")
    return [str(s[0]), str(s[1])] if isinstance(s, (list, tuple)) and len(s) == 2 else None


def polar_ok(r):
    """r reads as a formula on its own."""
    if not isinstance(r, str):
        return False
    try:
        formula(r, named=True, var="t")
        return True
    except ValueError:
        return False


def polar_of(x, y, span=None):
    """Polar line r that x(t), y(t) were written from (with that span), or None."""
    tail = polar_xy("", span)[0][2:]  # the text after r's brackets
    if not (x.startswith("(") and x.endswith(tail)):
        return None
    r = x[1:len(x) - len(tail) - 1]
    return r if polar_xy(r, span) == (x, y) and polar_ok(r) else None


# Flower sharpness: 0 = the plain cos wave, plus = pointed tips, minus = rounder petals (user 2026-11-16: one box both
# ways). cos, not abs(sin): sin(5 pi) leaves 1e-16, which opened the shape's ends.
FLOWER_R = "1 + depth * (1 - 2 * ((1 - cos(petals * t * 2 * pi)) / 2)^(2^(-sharpness)))"
SHAPE_PRESETS = [
    ("circle", tr("pattern.circle"), "cos(t * 2 * pi)", "sin(t * 2 * pi)", {}),
    ("spiral", tr("pattern.spiral"), "t * cos(t * turns * 2 * pi)", "t * sin(t * turns * 2 * pi)", {"turns": 3.0}),
    ("flower", tr("pattern.flower"), *polar_xy(FLOWER_R), {"petals": 5.0, "depth": 0.3, "sharpness": 0.0}),
    ("heart", tr("pattern.heart"), "16 * sin(t * 2 * pi)^3",
     "13 * cos(t * 2 * pi) - 5 * cos(4 * pi * t) - 2 * cos(6 * pi * t) - cos(8 * pi * t)", {}),
    ("figure8", tr("pattern.figure8"), "sin(t * 2 * pi)", "sin(t * 2 * pi) * cos(t * 2 * pi)", {}),
    ("slow", tr("pattern.slow_start"), "t", "t^bend", {"bend": 2.0}),
    ("fast", tr("pattern.fast_start"), "t", "1 - (1 - t)^bend", {"bend": 2.0}),
    ("scurve", tr("pattern.s_curve"), "t", "t^steep / (t^steep + (1 - t)^steep)", {"steep": 2.0}),
    ("reverse_s", tr("pattern.reverse_s"), "t^steep / (t^steep + (1 - t)^steep)", "t", {"steep": 2.0}),
    ("quarter", tr("pattern.quarter_circle"), "sin(t * pi / 2)", "1 - cos(t * pi / 2)", {}),
    ("exponential", tr("pattern.exponential"), "t", "(exp(steep * t) - 1) / (exp(steep) - 1)", {"steep": 5.0}),
    ("logarithmic", tr("pattern.logarithmic"), "t", "ln(1 + steep * t) / ln(1 + steep)", {"steep": 20.0}),
]
SHAPE_NAMES = {sid: name for sid, name, _, _, _ in SHAPE_PRESETS}


def new_shape(preset, k, old=None):
    """Shape from a preset; old keeps its symmetry."""
    _, _, x, y, values = next(p for p in SHAPE_PRESETS if p[0] == preset)
    return keep_sym({"preset": preset, "x": x, "y": y, "vars": dict(values), "k": k, "mirror": False}, old)


def shape_names(text_x, text_y):
    """Number names in a shape's x and y formulas; ValueError if unreadable."""
    names = formula(text_x, named=True, var="t").names
    return names + [n for n in formula(text_y, named=True, var="t").names if n not in names]


def clean_shape_formula(p):
    """Shape from a file made valid, or None."""
    if not isinstance(p, dict):
        return None
    loop = clean_loop(p["loop"]) if isinstance(p.get("loop"), dict) else None
    try:
        values = {str(a): float(b) for a, b in dict(p.get("vars", {})).items()}
        try:
            tx, ty = str(p.get("x", "")), str(p.get("y", ""))
            span = t_span(p)
            if span:
                try:
                    span_numbers(span)
                except ValueError:
                    span = None
            if isinstance(p.get("polar"), str):  # the polar line overrides typed x / y
                if not polar_ok(p["polar"]):
                    raise ValueError
                tx, ty = polar_xy(p["polar"], span)
            names = shape_names(tx, ty)
        except ValueError:
            if not loop:
                return None
            tx, ty, names, span = "", "", [], None
        out = {"preset": str(p.get("preset", "")), "x": tx, "y": ty, "vars": {n: values.get(n, 1.0) for n in names},
               "k": float(p.get("k", 1.0)), "mirror": bool(p.get("mirror"))}
    except (KeyError, TypeError, ValueError):
        return None
    if not out["k"] > 0:
        return None
    if p.get("name"):
        out["name"] = str(p["name"])
    if isinstance(p.get("polar"), str) and tx:
        out["polar"] = p["polar"]
    if span:
        out["t_span"] = span
    if loop:
        out["loop"] = loop
    return keep_sym(out, p)


def shape_name(p):
    if p.get("name"):
        return p["name"]
    name = SHAPE_NAMES.get(p.get("preset"), tr("pattern.custom"))
    return tr("pattern.edited", name=name) if p.get("loop") else name


def _drawn(fx, fy, vals, lo, hi, count):
    """(x, y) rows at count + 1 even steps of t from lo to hi."""
    pts = []
    for t in np.linspace(lo, hi, count + 1).tolist():
        try:
            x, y = fx(t, vals), fy(t, vals)
        except (ValueError, ArithmeticError, TypeError, KeyError):
            raise ValueError(tr("pattern.can_t_work_it_out_at_t", t=round(t, 3)))
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(tr("pattern.can_t_work_it_out_at_t", t=round(t, 3)))
        pts.append((x, y))
    return np.array(pts)


@functools.lru_cache(maxsize=256)
def _shape(text_x, text_y, values, sym, lo=0.0, hi=1.0, slices=0):
    fx, fy = formula(text_x, named=True, var="t"), formula(text_y, named=True, var="t")
    vals = dict(values)
    if sym == AROUND:  # around: only its first slice comes from the formulas
        return fitted_shape(_around(text_x, text_y, values, lo, hi, slices)[2])
    a = _drawn(fx, fy, vals, lo, hi, SHAPE_SAMPLES)
    return symmetric_shape(a, sym) if sym else fitted_shape(a)


def _slice_drawn(fx, fy, vals, lo, hi, slices):
    """Slice 0's points (x, y rows) of an Around the centre formula."""
    return _drawn(fx, fy, vals, lo, lo + (hi - lo) / slices, max(16, SHAPE_SAMPLES // slices))


def way_of(a):
    """Drawing (x, y rows) -> +1 anticlockwise, -1 clockwise, None if it encloses next to nothing."""
    x, y = a[:, 0], a[:, 1]
    area = 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))
    size = float(np.ptp(x) + np.ptp(y))
    return None if abs(area) <= 1e-9 * size * size else (1 if area > 0 else -1)


@functools.lru_cache(maxsize=64)
def _around(text_x, text_y, values, lo, hi, slices):
    """Formulas -> (slice 0 points, way round, whole drawing), x / y rows. The way round comes from the WHOLE formula
    (user 2026-11-19: a guess from the slice flipped with small number changes)."""
    fx, fy = formula(text_x, named=True, var="t"), formula(text_y, named=True, var="t")
    vals = dict(values)
    part = _slice_drawn(fx, fy, vals, lo, hi, slices)
    try:
        way = way_of(_drawn(fx, fy, vals, lo, hi, SHAPE_SAMPLES))
    except ValueError:  # formula breaks past slice 0: only that slice counts
        way = None
    if way is None:  # no way round from the whole formula: guess from the slice, once
        way = 1 if around_centre(part, slices)[1] > 0 else -1
    return part, way, around_shape(part, slices, way)


def _around_of(p):
    span = t_span(p)
    lo, hi = span_numbers(span) if span else (0.0, 1.0)
    return _around(p["x"], p["y"], tuple(sorted(p["vars"].items())), lo, hi, shape_slices(p)), lo, hi


@functools.lru_cache(maxsize=64)
def _slice(text_x, text_y, values, lo, hi, slices):
    part, _, whole = _around(text_x, text_y, values, lo, hi, slices)
    _, place = _fit_map(whole)
    return place(part)


def refit_slice(p):
    """After the slice count changes: moves the hand-edited slices so the shape fits A to B again. In place. (user
    2026-11-19 chose A: 100 slices made it 20 times the curve's size)"""
    loop = p.get("loop") or {}
    if not loop.get("slice") or p.get("sym") != AROUND:
        return
    u, v = shape_points(dict(p, mirror=False))
    try:
        _, place = _fit_map(np.column_stack([u, v]))
    except ValueError:  # a dot can't be fitted: left as it is
        return
    for c in [loop] + list((loop.get("own") or {}).values()):
        a, b = place(np.asarray(c["pts"], float))
        c["pts"] = [[float(x), float(y)] for x, y in zip(a, b)]


def formula_slice_way(p):
    """+1 / -1: the way round the slice turns; kept as loop["way"] once hand-edited."""
    return _around_of(p)[0][1]


def formula_slice(p):
    """Slice 0 placed as in the whole: (along, sideways) arrays; ValueError if not workable."""
    span = t_span(p)
    lo, hi = span_numbers(span) if span else (0.0, 1.0)
    return _slice(p["x"], p["y"], tuple(sorted(p["vars"].items())), lo, hi, shape_slices(p))


def formula_slice_ways(p):
    """Slice 0's (du, dv) leaving its start and (du, dv) back from its end, from a tiny step of t (a chord sample was
    off on tight tips). ValueError if not workable."""
    (_, _, whole), lo, hi = _around_of(p)
    n = shape_slices(p)
    fx, fy = formula(p["x"], named=True, var="t"), formula(p["y"], named=True, var="t")
    vals = dict(p["vars"])
    _, place = _fit_map(whole)
    end, tiny = lo + (hi - lo) / n, (hi - lo) / n * 1e-6
    u, v = place(_drawn(fx, fy, vals, lo, lo + tiny, 1))
    u2, v2 = place(_drawn(fx, fy, vals, end - tiny, end, 1))
    return (u[1] - u[0], v[1] - v[0]), (u2[0] - u2[1], v2[0] - v2[1])


def _turn(angle):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s], [s, c]])


def around_centre(part, slices, way=None):
    """Slice points, slices, way (+1 / -1; None = the slice's own) -> (centre, step angle): the turn that joins the
    copies end to start. A big hand edit could fool the guess, so a kept way is passed in."""
    part = np.asarray(part, float)
    p0, p1 = part[0], part[-1]
    best = None
    for sign in ((float(way),) if way in (1, -1) else (1.0, -1.0)):
        step = sign * 2 * math.pi / slices
        r = _turn(step)
        c = np.linalg.solve(np.eye(2) - r, p1 - r @ p0)
        q = part - c
        swept = np.unwrap(np.arctan2(q[:, 1], q[:, 0]))
        miss = abs(swept[-1] - swept[0] - step)
        if best is None or miss < best[0]:
            best = (miss, c, step)
    return best[1], best[2]


def around_shape(part, slices, way=None, own=None):
    """Slice (x, y rows), slices, way, own {slice number: its drawing, placed where slice 0 sits} -> the whole drawing
    (x, y rows); joins with no step are dropped."""
    part = np.asarray(part, float)
    centre, step = around_centre(part, slices, way)
    rows = []
    for i in range(slices):
        b = np.asarray(own[i], float) if own and i in own else part
        rows.append(b if i == 0 and b is part else centre + (b - centre) @ _turn(step * i).T)
    a = np.vstack(rows)
    size = math.hypot(*(a.max(axis=0) - a.min(axis=0)))
    keep = np.concatenate([[True], np.hypot(*np.diff(a, axis=0).T) > 1e-12 * max(size, 1e-300)])
    return a[keep]


def symmetric_shape(a, sym):
    """Drawing (x, y rows) -> its second half made from the first, then fitted. sym: "turn" or mirror."""
    half = SHAPE_SAMPLES // 2
    size = math.hypot(*(a.max(axis=0) - a.min(axis=0)))
    if size > 1e-12 and math.dist(a[0], a[-1]) < CLOSED_SHARE * size:
        first, (p, m) = a[:half + 1], (a[0], a[half])
        if sym == "turn":
            second = p + m - first[1:]
        else:
            d = m - p
            ln = math.hypot(*d)
            if ln < 1e-9 * size:  # middle at the start: nothing to mirror across
                return fitted_shape(a)
            d = d / ln
            q = first[half - 1::-1] - p
            second = p + 2 * np.outer(q @ d, d) - q
        return fitted_shape(np.vstack([first, second]))
    u, v = fitted_shape(a)
    u, v = u[:half + 1], v[:half + 1]
    mu, mv = u[-1], v[-1]
    if sym == "turn":
        u2, v2 = 2 * mu - u[-2::-1], 2 * mv - v[-2::-1]
    else:
        u2, v2 = 2 * mu - u[-2::-1], v[-2::-1]
    return fitted_shape(np.column_stack([np.concatenate([u, u2]), np.concatenate([v, v2])]))


def fitted_shape(a):
    """Drawing (x, y rows) -> (along, sideways) arrays, fitted from (0, 0) to (1, 0)."""
    at, place = _fit_map(a)
    if at:  # closed: start from its leftmost point
        a = np.vstack([a[at:-1], a[:at + 1]])
    return place(a)


def _fit_map(a):
    """Drawing (x, y rows) -> (start row, placing function). Slides, turns and sizes only: shapes keep."""
    lo, hi = a.min(axis=0), a.max(axis=0)
    size = math.hypot(*(hi - lo))
    if size < 1e-12:
        raise ValueError(tr("pattern.it_s_just_a_dot"))
    if math.dist(a[0], a[-1]) < CLOSED_SHARE * size:  # closed: start at its leftmost point, scaled by its width
        width = hi[0] - lo[0]
        if width < 1e-9 * size:
            raise ValueError(tr("pattern.it_s_just_a_dot"))
        mid = (lo[1] + hi[1]) / 2
        return int(a[:-1, 0].argmin()), lambda b: ((b[:, 0] - lo[0]) / width, (b[:, 1] - mid) / width)
    d = a[-1] - a[0]
    length = math.hypot(*d)
    c, s = d / length / length
    a0 = a[0].copy()

    def place(b):
        q = b - a0
        return q[:, 0] * c + q[:, 1] * s, q[:, 1] * c - q[:, 0] * s
    return 0, place


def formula_shape(p):
    """The shape's formulas fitted, not mirrored; ValueError if not workable."""
    span = t_span(p)
    lo, hi = span_numbers(span) if span else (0.0, 1.0)
    sym = p.get("sym") if p.get("sym") in SHAPE_SYMS else None
    return _shape(p["x"], p["y"], tuple(sorted(p["vars"].items())), sym, lo, hi,
                  shape_slices(p) if sym == AROUND else 0)


def shape_points(p):
    """Shape -> (along, sideways) arrays in the curve's length: the hand-edited loop, else the formulas. A hand-edited
    Around the centre loop is one slice, copied round."""
    if p.get("loop"):
        from notes.bezier import sample
        around = p["loop"].get("slice") and p.get("sym") == AROUND
        n = shape_slices(p) if around else 1
        per = max(8, min(64, 320 // n))  # a slice is 1/n of the shape: about 320 points in all, 8 to 64 a piece
        a = np.asarray(sample([tuple(q) for q in p["loop"]["pts"]], per), float)  # 100 slices x 64 a piece was 38,000
        # points a move: too slow
        if around:
            own = {k: np.asarray(sample([tuple(q) for q in pinned_ends(c["pts"], p["loop"]["pts"])], per), float)
                   for k, c in own_slices(p).items() if k < n}
            a = around_shape(a, n, p["loop"].get("way"), own)
        u, v = a[:, 0], a[:, 1]
    else:
        u, v = formula_shape(p)
    return u, -v if p["mirror"] else v


def shape_paths(paths, p):
    """Paths -> the shape laid along each one; unchanged if not workable."""
    try:
        u, v = shape_points(p)
    except ValueError:
        return paths
    k = p["k"]
    out = []
    for path in paths:
        a = np.asarray(path, float).reshape(-1, 2) / [k, 1.0]
        if len(a) < 2:
            out.append(path)
            continue
        ln = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(a, axis=0).T))])
        if ln[-1] <= 1e-12:
            out.append(path)
            continue
        got = _lay(a, ln, u * ln[-1], v * ln[-1]) * [k, 1.0]
        out.append([tuple(q) for q in got.tolist()])
    return out


def formed_paths(paths, sh, most=None):
    """Paths -> with the shape, then the pattern, laid on them."""
    if sh.get("shape"):
        paths = shape_paths(paths, sh["shape"])
    if sh.get("pattern"):
        paths = pattern_paths(paths, sh["pattern"], most=most)
    return paths


def formed_path(path, holder):
    """One path + holder (stroke / curve dict) -> the path with its shape / pattern. rev: holder runs from the path's
    end."""
    if not (holder.get("shape") or holder.get("pattern")):
        return path
    if holder.get("rev"):
        return formed_paths([path[::-1]], holder)[0][::-1]
    return formed_paths([path], holder)[0]


def has_formula(holder):
    return bool(holder.get("shape") or holder.get("pattern"))


def moved_formulas(holder, fn):
    """holder + fn(x, y) moving its points (straight lines must stay straight) -> formulas' k / scale / mirror changed
    so they look the same (exact unless slanted). k = x per y where they look round (piano roll: beats per key)."""
    if not has_formula(holder):
        return
    o = np.asarray(fn(0.0, 0.0), float)
    a = np.column_stack([np.asarray(fn(1.0, 0.0), float) - o, np.asarray(fn(0.0, 1.0), float) - o])
    for layer in ("shape", "pattern", "pattern2"):  # pattern2: a polygon stroke's second pattern
        p = holder.get(layer)
        if not p:
            continue
        b = a @ np.diag([p["k"], 1.0])
        r1, r2 = math.hypot(*b[0]), math.hypot(*b[1])
        if r1 < 1e-12 or r2 < 1e-12:
            continue
        k = r1 / r2
        det = float(np.linalg.det(np.diag([1 / k, 1.0]) @ b))
        new = dict(p, k=k, mirror=p["mirror"] != (det < 0))
        if layer != "shape":
            new["scale"] = p["scale"] * math.sqrt(abs(det))
        holder[layer] = new


BAKE_TOLERANCE = 0.05  # how closely Turn into plain curve follows the pattern, in keys
BAKE_SHARE = 0.001  # same for a drawer stroke / funnel curve, as a share of its size
# polygon sides: closer, since BAKE_SHARE lost whole keys on dense spikes; 40 spikes a side = ~1,400 anchors, under 1 s
POLYGON_BAKE_SHARE = 0.0001


BAKE_SYM = ("mirror", "turn")  # symmetry modes a baked curve may get (bezier.fit_symmetric)


def baked_path(holder, pts, modes=BAKE_SYM, formed=None, share=BAKE_SHARE):
    """Stroke / curve formulas -> (pts, sharp, sym) anchors and handles. formed: the path made, if given; share: how
    closely it follows, as a share of its size."""
    from notes.bezier import fit_symmetric, sample
    path = formed if formed is not None else formed_path(sample([tuple(q) for q in pts], 240), holder)
    k = (holder.get("pattern") or holder["shape"])["k"]
    a = np.asarray(path, float) / [k, 1.0]
    size = max(1e-9, float(np.hypot(*(a.max(axis=0) - a.min(axis=0)))))
    corners = []
    got, sym = fit_symmetric([tuple(q) for q in a.tolist()], share * size, corners, modes)
    return [[x * k, y] for x, y in got], corners, sym


def baked(sh):
    """Curve's shape / pattern -> {"pts", "sharp", "gaps", "sym"} anchors; tumours stay a setting, not baked."""
    from notes.arc import line_bezier
    from notes.bezier import anchor_count, fit_symmetric
    from notes.joined import is_joined, joined_paths
    plain = dict(sh, tumour=None, tumours=None, splits=None)
    if sh["kind"] == "curve" and is_joined(plain):
        paths = joined_paths(plain, None)
    else:
        paths = formed_paths(origin_paths(dict(sh, gaps=[])), sh)
    k = (sh.get("pattern") or sh["shape"])["k"]
    pts, sharp, gaps, sym = None, [], [], None
    for path in paths:
        corners = []
        got, sym = fit_symmetric([(b / k, q) for b, q in path], BAKE_TOLERANCE, corners,
                                 BAKE_SYM if len(paths) == 1 else ())
        got = [[b * k, q] for b, q in got]
        if pts is None:
            pts, sharp = got, corners
            continue
        last = anchor_count(pts) - 1
        gaps.append(last)
        pts += line_bezier(pts[-1], got[0])[1:3] + got
        sharp += [a + last + 1 for a in corners]
    return {"pts": pts, "sharp": sharp, "gaps": gaps, "sym": sym}


def bake_shape(sh):
    """Shape -> plain curve, in place: formulas become anchors and handles; tumours stay one setting."""
    from notes.joined import shown_tumour
    got = baked(sh)
    tm = shown_tumour(sh)
    for key in ("shape", "pattern", "sym", "tumours", "splits", "gaps", "sharp", "k"):
        sh.pop(key, None)
    sh["kind"] = "curve"
    sh["pts"] = got["pts"]
    if got["sharp"]:
        sh["sharp"] = got["sharp"]
    if got["gaps"]:
        sh["gaps"] = got["gaps"]
    if got["sym"]:
        sh["sym"] = got["sym"]
    if tm:
        sh["tumour"] = tm


WARP_STEPS = 8192  # samples in the Loops graph's table along the line


def loop_warp(p):
    """Loops graph -> (u, share of loops before u) table, both 0 -> 1; None if there are no loops."""
    g = (p.get("graphs") or {}).get("loops")
    if not g:
        return None
    gu, gf = np.array([q[0] for q in g], float), np.array([q[1] for q in g], float)
    u = np.unique(np.concatenate([np.linspace(0.0, 1.0, WARP_STEPS + 1), gu]))
    d = np.maximum(np.interp(u, gu, gf), 0.0)  # below 0 = none
    share = np.concatenate([[0.0], np.cumsum((d[1:] + d[:-1]) / 2 * np.diff(u))])
    if share[-1] <= 1e-12:
        return None
    return u, share / share[-1]


def warp_share(warp, u):
    """Warp table, u -> share of the loops before u (u itself if no warp)."""
    return u if warp is None else float(np.interp(u, warp[0], warp[1]))


def warp_place(warp, q):
    """Warp table, share q -> place along the line (0 -> 1). Stretches with no loops: a share goes to the far end (or
    just before it, for the last loop). Outside 0 -> 1: straight on."""
    us, sh = warp
    q = np.asarray(q, float)
    inner = np.clip(q, 0.0, 1.0 - 1e-12)
    i = np.clip(np.searchsorted(sh, inner, side="right"), 1, len(sh) - 1)
    d = sh[i] - sh[i - 1]
    f = np.where(d > 0, (inner - sh[i - 1]) / np.where(d > 0, d, 1.0), 1.0)
    out = us[i - 1] + f * (us[i] - us[i - 1])
    out = np.where(q >= 1.0, out + (q - 1.0), out)
    return np.where(q < 0.0, out + q, out)


def number_graphs(p):
    """Pattern -> {number name: (u, f) arrays} for numbers with a graph; {} for hand-edited loops."""
    if p.get("loop"):
        return {}
    gs = p.get("graphs") or {}
    return {n: (np.array([q[0] for q in gs[n]], float), np.array([q[1] for q in gs[n]], float))
            for n in p["vars"] if gs.get(n)}


@functools.lru_cache(maxsize=256)
def _height_scales(text, values, sym, along):
    """True if height only scales the loop sideways (every preset): then its graph changes it smoothly."""
    vals = dict(values)
    try:
        u1, v1 = _loop(text, tuple(sorted(dict(vals, height=1.0).items())), sym, along)
        u2, v2 = _loop(text, tuple(sorted(dict(vals, height=2.0).items())), sym, along)
    except ValueError:
        return False
    return bool(np.allclose(u1, u2, rtol=0, atol=1e-9) and np.allclose(v2, 2 * v1, rtol=1e-9, atol=1e-9))


def smooth_height(p, graphs):
    """True if the Height graph can change the side sizes smoothly."""
    return "height" in graphs and _height_scales(p["formula"], tuple(sorted(p["vars"].items())),
                                                 p.get("sym") if p.get("sym") in SYMS else None, p.get("along", ""))


def loops_with_values(p, x, values, keep_bad=False):
    """x (loops, samples), values -> (along, side) arrays for many loops; keep_bad: NaN where the formula fails, else
    ValueError."""
    sym = p.get("sym") if p.get("sym") in SYMS else None
    second = x > 0.5
    xh = np.where(second, 1.0 - x, x) if sym else x  # symmetric: the first half makes the second
    v = formula(p["formula"], named=True).arrays(xh, values, keep_bad)
    if sym == "turn":
        mid = formula(p["formula"], named=True).arrays(np.full((x.shape[0], 1), 0.5), values, keep_bad)
        v = np.where(second, 2 * mid - v, v)
    u = x
    if p.get("along", "").strip():
        a = formula(p["along"], named=True).arrays(xh, values, keep_bad)
        u = x + (np.where(second, -a, a) if sym else a)
    return u, v * (-p["scale"] if p["mirror"] else p["scale"])


def bad_loops(p, x, values):
    """As loops_with_values, but loops that fail become a plain line: (along, side, count left plain)."""
    uu, vv = loops_with_values(p, x, values, keep_bad=True)
    bad = ~(np.isfinite(uu).all(axis=1) & np.isfinite(vv).all(axis=1))
    if bad.any():
        uu, vv = np.array(uu, float), np.array(vv, float)
        uu[bad], vv[bad] = x[bad], 0.0
    return uu, vv, int(bad.sum())


def graph_trouble(p, key, pts):
    """Would graph pts for key leave any loops plain? Checked at 401 places along the line."""
    gs = dict(p.get("graphs") or {})
    if pts is not None:
        gs[key] = pts
    p = dict(p, graphs=gs)
    graphs = number_graphs(p)
    if not graphs:
        return False
    at = np.linspace(0.0, 1.0, 401)
    values = dict(p["vars"])
    for name, (gu, gf) in graphs.items():
        values[name] = (p["vars"][name] * np.interp(at, gu, gf))[:, None]
    x = np.broadcast_to(np.linspace(0.0, 1.0, LOOP_SAMPLES + 1), (len(at), LOOP_SAMPLES + 1))
    try:
        return bad_loops(p, x, values)[2] > 0
    except ValueError:
        return False  # no numbers work: the box shows that


def _plain_stretches(s_run, v_run, ln, size):
    """Line runs -> with the path's own points added; plain where no loops are."""
    if s_run[0] > 0:
        s_run, v_run = [0.0] + s_run, [v_run[0]] + v_run
    if s_run[-1] < size:
        s_run, v_run = s_run + [size], v_run + [v_run[-1]]
    s, v = np.array(s_run), np.array(v_run)
    if len(s) < 2:
        return s, v
    if np.any(np.diff(s) < 0):  # an along formula running back (Curls): only where nothing runs over it
        return _clear_stretches(s, v, ln)
    extra = ln[(ln > s[0]) & (ln < s[-1])]
    extra = extra[~np.isin(extra, s)]
    if not len(extra):
        return s, v
    s_all = np.concatenate([s, extra])
    v_all = np.concatenate([v, np.interp(extra, s, v)])
    order = np.argsort(s_all, kind="stable")
    return s_all[order], v_all[order]


def _clear_stretches(s, v, ln):
    """As _plain_stretches, but path points go in only where nothing else reaches, so the line's order stays."""
    d = np.diff(s)
    behind = np.maximum.accumulate(s)[:-1] <= s[:-1]
    ahead = np.minimum.accumulate(s[::-1])[::-1][1:] >= s[1:]
    clear = np.nonzero((d > 0) & behind & ahead)[0]
    lo, hi = np.searchsorted(ln, s[clear], "right"), np.searchsorted(ln, s[clear + 1], "left")
    at, add_s, add_v = [], [], []
    for i, a, b in zip(clear[hi > lo], lo[hi > lo], hi[hi > lo]):
        extra = ln[a:b]
        at.append(np.full(len(extra), i + 1))
        add_s.append(extra)
        add_v.append(v[i] + (v[i + 1] - v[i]) * (extra - s[i]) / d[i])
    if not at:
        return s, v
    at = np.concatenate(at)
    return np.insert(s, at, np.concatenate(add_s)), np.insert(v, at, np.concatenate(add_v))


def pattern_paths(paths, p, arrays=False, most=None):
    """Paths -> pattern laid along each as (beat, pitch) lists, or (n, 2) arrays if arrays; most: side limit; unchanged
    if not workable."""
    try:
        u, v = loop_points(p)
    except ValueError:
        return paths
    warp = loop_warp(p)
    most = MOST_SIDE if most is None else most
    peak = float(np.max(np.abs(v))) if len(v) else 0.0
    graphs = number_graphs(p)
    height = graphs.pop("height") if smooth_height(p, graphs) else None  # the rest: one value per loop
    k = p["k"]
    screens = [np.asarray(path, float).reshape(-1, 2) / [k, 1.0] for path in paths]
    lengths = [np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(a, axis=0).T))]) if len(a) > 1 else np.zeros(1)
               for a in screens]
    if p["each"]:  # MAX_LOOPS shared by the pieces (see most_loops): a loaded file or pieces added since may exceed it.
        loops = min(p["loops"], max(1, MAX_LOOPS // max(1, len(paths))))
        spans = [(0.0, ln[-1], loops) for ln in lengths]
    else:
        total = sum(ln[-1] for ln in lengths)
        starts = np.concatenate([[0.0], np.cumsum([ln[-1] for ln in lengths])])
        spans = [(starts[j], total, p["loops"]) for j in range(len(lengths))]
    # MAX_POINTS shared by every piece: the loops they all touch
    touched = sum(math.ceil(warp_share(warp, (o + ln[-1]) / t) * n) - math.floor(warp_share(warp, o / t) * n)
                  for ln, (o, t, n) in zip(lengths, spans) if t > 1e-12)
    out = []
    for a, ln, (offset, total, loops) in zip(screens, lengths, spans):
        size = ln[-1]
        if len(a) < 2 or size <= 1e-12 or total <= 1e-12:
            out.append(a * [k, 1.0] if arrays else [tuple(q) for q in (a * [k, 1.0]).tolist()])
            continue
        # loops reaching this piece; enough points per loop to follow the path's bends
        first = math.floor(warp_share(warp, offset / total) * loops)
        last = math.ceil(warp_share(warp, (offset + size) / total) * loops)
        need = len(a) / max(1e-9, loops * size / total)  # path points per loop
        per = max(LOOP_SAMPLES, math.ceil(need / LOOP_SAMPLES) * LOOP_SAMPLES)
        per = min(per, max(8, MAX_POINTS // max(1, touched)))
        t = np.linspace(0.0, 1.0, per + 1)
        uu, vv = np.interp(t, np.linspace(0.0, 1.0, len(u)), u), np.interp(t, np.linspace(0.0, 1.0, len(v)), v)
        count = last - first
        if count * per > MAX_POINTS + per:  # a piece can touch one loop more than its share
            count = MAX_POINTS // per + 1
        if count <= 0:  # no loops on this piece (Loops graph at 0 %)
            out.append(a * [k, 1.0] if arrays else [tuple(q) for q in (a * [k, 1.0]).tolist()])
            continue
        if graphs:  # each loop gets its numbers where its middle is
            nos = np.arange(first, first + count, dtype=float)
            mids = (nos + 0.5) / loops
            at = mids if warp is None else warp_place(warp, mids)
            values = dict(p["vars"])
            for name, (gu, gf) in graphs.items():
                values[name] = (p["vars"][name] * np.interp(at, gu, gf))[:, None]
            try:
                uu2, vv2, _ = bad_loops(p, np.broadcast_to(t, (count, per + 1)), values)
            except ValueError:
                return paths
            along = (uu2[:, :-1] + nos[:, None]).ravel()
            side = vv2[:, :-1].ravel()
            along = np.append(along, nos[-1] + uu2[-1, -1])
            side = np.append(side, vv2[-1, -1])
        else:
            loop_no = np.repeat(np.arange(first, first + count), per)
            along = np.tile(uu[:-1], count) + loop_no
            side = np.tile(vv[:-1], count)
            along = np.append(along, first + count - 1 + uu[-1])
            side = np.append(side, vv[-1])
        q = along / loops
        s = (q if warp is None else warp_place(warp, q)) * total - offset
        if height is not None:  # height graph applied smoothly along the line
            side = side * np.interp((s + offset) / total, *height)
        if p.get("flatten"):  # flatten: the wall stays where the plain loop's peak puts it; taller graphed loops press
        # more
            side = flattened(side, peak, p["flatten"], p.get("soft", SOFT_DEFAULT))
        side = np.clip(side, -most, most)  # a huge typed number would run out of memory
        inside = np.nonzero((s >= 0) & (s <= size))[0]
        if not len(inside):
            out.append(a * [k, 1.0] if arrays else [tuple(q) for q in (a * [k, 1.0]).tolist()])
            continue
        i0, i1 = inside[0], inside[-1]
        s_run, v_run = s[i0:i1 + 1], side[i0:i1 + 1]
        if i0 > 0 and s[i0] > 0:  # run starts exactly at the piece's start
            f = (0 - s[i0 - 1]) / (s[i0] - s[i0 - 1])
            s_run = np.concatenate(([0.0], s_run))
            v_run = np.concatenate(([side[i0 - 1] + (side[i0] - side[i0 - 1]) * f], v_run))
        if i1 + 1 < len(s) and s[i1] < size:  # and ends exactly at its end
            f = (size - s[i1]) / (s[i1 + 1] - s[i1])
            s_run = np.append(s_run, size)
            v_run = np.append(v_run, side[i1] + (side[i1 + 1] - side[i1]) * f)
        if warp is not None:
            s_run, v_run = _plain_stretches(list(s_run), list(v_run), ln, size)
        got = _lay(a, ln, np.asarray(s_run, float), np.asarray(v_run, float)) * [k, 1.0]
        out.append(got if arrays else [tuple(q) for q in got.tolist()])
    return out
