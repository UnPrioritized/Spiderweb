"""Slice: cutting shapes along a straight line drawn with the Slice tool. Lines, curves and arcs are cut where it
crosses them (the window does that, like Split here); a custom shape is cut in two filled halves when the line goes
all the way across it: each half keeps its side's strokes (curves, arcs and polylines cut as themselves; with
formulas, ellipses, freehand made perfect: as polylines) and gets the cut line's pieces inside the
shape as a new edge, so its fill closes there. Areas coloured by hand stay with the half their spot is in."""

import copy
import uuid

import numpy as np

from notes.bezier import anchor_count, sample, seg_point, segments, split
from notes.custom import (CURVE_STEPS, filled_uv, frame_to_uv, has_areas, notes_shape, refit, shape_areas, split_areas,
                          stroke_points)
from notes.gaterange import part_range
from notes.pattern import has_formula
from notes.pen import pen_kept

EPS = 1e-9


def crossings(path, a, b, whole_line=False):
    """Path (N, 2) points and segment a-b -> [(point, s along a-b)] in path order; whole_line: the infinite line
    instead."""
    return [(pt, s) for pt, s, _, _ in _crossings(path, a, b, whole_line)]


def _crossings(path, a, b, whole_line):
    """Like crossings, plus the path piece index and t along it: (point, s, piece, t)."""
    p = np.asarray(path, float).reshape(-1, 2)
    if len(p) < 2:
        return []
    a, b = np.asarray(a, float), np.asarray(b, float)
    d = b - a
    q, r = p[:-1], p[1:] - p[:-1]
    den = r[:, 0] * d[1] - r[:, 1] * d[0]
    ok = np.abs(den) > EPS
    den = np.where(ok, den, 1)
    w = a - q
    t = (w[:, 0] * d[1] - w[:, 1] * d[0]) / den  # 0..1 along the path's piece
    s = (w[:, 0] * r[:, 1] - w[:, 1] * r[:, 0]) / den  # 0..1 along a-b
    hit = ok & (t >= -EPS) & (t < 1 - EPS) & (whole_line | ((s >= -EPS) & (s <= 1 + EPS)))
    if len(p) >= 2:  # the path's last point counts too
        hit[-1] |= ok[-1] & (abs(t[-1] - 1) <= EPS) & (whole_line | ((s[-1] >= -EPS) & (s[-1] <= 1 + EPS)))
    out = []
    for j in np.flatnonzero(hit):
        pt = q[j] + r[j] * min(1.0, max(0.0, t[j]))
        if not out or np.hypot(*(pt - out[-1][0])) > 1e-7:
            out.append((pt, float(s[j]), int(j), float(t[j])))
    return out


def cut_pieces(path, a, b):
    """The polyline cut where it crosses segment a-b -> list of polylines."""
    p = [tuple(map(float, pt)) for pt in path]
    if len(p) < 2:
        return [p]
    a, b = np.asarray(a, float), np.asarray(b, float)
    d = b - a
    pieces, cur = [], [p[0]]
    for q0, q1 in zip(p, p[1:]):
        q, r = np.asarray(q0), np.asarray(q1) - np.asarray(q0)
        den = r[0] * d[1] - r[1] * d[0]
        cuts = []
        if abs(den) > EPS:
            w = a - q
            t = (w[0] * d[1] - w[1] * d[0]) / den
            s = (w[0] * r[1] - w[1] * r[0]) / den
            if EPS < t < 1 - EPS and -EPS <= s <= 1 + EPS:
                cuts.append(t)
            elif abs(t - 1) <= EPS and -EPS <= s <= 1 + EPS and q1 != p[-1]:
                cuts.append(1.0)  # a point exactly on the line: cut there
        for t in cuts:
            pt = tuple(q + r * t)
            cur.append(pt)
            if len(cur) >= 2:
                pieces.append(cur)
            cur = [pt]
        if not cuts or cuts[-1] < 1:
            cur.append(q1)
    if len(cur) >= 2:
        pieces.append(cur)
    return pieces


def exact(st):
    """Stroke cut as itself (curves, arcs, polylines), not as its drawn points: no formulas, ellipses or freehand made
    perfect."""
    return st["kind"] in ("curve", "arc", "poly") and not has_formula(st) and not st.get("smooth")


def curve_cuts(pts, a, b):
    """Crossings of a curve's points with line a-b: [(u, point, s along a-b)], found exactly on the curve."""
    d = np.asarray(b, float) - np.asarray(a, float)
    a = np.asarray(a, float)
    segs = segments(pts)

    def f(sg, t):  # signed: side of the line times distance
        x, y = seg_point(*segs[sg], t)
        return d[0] * (y - a[1]) - d[1] * (x - a[0])
    out = []
    for _, _, j, t in _crossings(sample(pts, CURVE_STEPS), a, a + d, True):
        sg, i = divmod(j, CURVE_STEPS)
        lo, hi = i / CURVE_STEPS, (i + 1) / CURVE_STEPS
        flo, fhi = f(sg, lo), f(sg, hi)
        if flo == 0 or fhi == 0 or flo * fhi > 0:  # a drawn point on the line, or a mere touch: use that point
            lo = hi = lo if flo == 0 else hi if fhi == 0 else lo + (hi - lo) * min(1.0, max(0.0, t))
        for _ in range(60):
            if hi - lo < 1e-14:
                break
            mid = (lo + hi) / 2
            if (f(sg, mid) > 0) == (flo > 0):
                lo = mid
            else:
                hi = mid
        u = (lo + hi) / 2
        pt = np.asarray(seg_point(*segs[sg], u))
        out.append((sg + u, pt, float(np.dot(pt - a, d) / np.dot(d, d))))
    return out


def curve_pieces(st, us):
    """Curve cut at spots us (u values) -> its curve pieces, corners kept."""
    nseg = len(segments(st["pts"]))
    us = sorted({round(u, 12) for u in us if 1e-9 < u < nseg - 1e-9})
    at_anchor = [u for u in us if abs(u - round(u)) < 1e-9]
    splits = [u for u in us if u not in at_anchor]
    pts = [list(p) for p in st["pts"]]
    done = {}
    for u in reversed(splits):  # last first, so earlier segment indexes stay valid
        sg = int(u)
        pts = split(pts, sg, (u - sg) / done.get(sg, 1.0))
        done[sg] = u - sg

    def anchor(u):  # anchor's index after the splits (an existing one or a new one)
        return round(u) + sum(x < u for x in splits) if u not in splits else int(u) + 1 + sum(x < u for x in splits)
    ends = [0] + [anchor(u) for u in us] + [anchor_count(pts) - 1]
    sharp = [anchor(m) for m in st.get("sharp", ())]
    out = []
    for x, y in zip(ends, ends[1:]):
        piece = {"kind": "curve", "pts": pts[3 * x:3 * y + 1]}
        if any(x < m < y for m in sharp):
            piece["sharp"] = [m - x for m in sharp if x < m < y]
        out.append(piece)
    return out


def joined_curve(c0, c1):
    """Joins two curve pieces (a closed curve's last and first) into one; the join is a corner unless the handles line
    up."""
    n = anchor_count(c0["pts"]) - 1
    pts = c0["pts"] + c1["pts"][1:]
    p, h0, h1 = (np.asarray(pts[k], float) for k in (3 * n, 3 * n - 1, 3 * n + 1))
    a, b = h0 - p, h1 - p
    smooth = abs(float(a[0] * b[1] - a[1] * b[0])) <= 1e-9 * (np.hypot(*a) * np.hypot(*b) or 1) and np.dot(a, b) <= 0
    sharp = c0.get("sharp", []) + ([] if smooth else [n]) + [m + n for m in c1.get("sharp", [])]
    return dict({"kind": "curve", "pts": pts}, **({"sharp": sharp} if sharp else {}))


def side(pts, a, b):
    """+1 / -1: side of line a-b (the farthest point decides); 0 = on it."""
    p = np.asarray(pts, float).reshape(-1, 2)
    d = np.asarray(b, float) - np.asarray(a, float)
    c = d[0] * (p[:, 1] - a[1]) - d[1] * (p[:, 0] - a[0])
    k = int(np.argmax(np.abs(c)))
    return 0 if abs(c[k]) < 1e-9 else (1 if c[k] > 0 else -1)


def inside(polys, pt):
    """Is pt inside the drawing (even-odd rule over its strokes)?"""
    x, y = pt
    n = 0
    for poly in polys:
        p = np.asarray(poly, float).reshape(-1, 2)
        if len(p) < 2:
            continue
        x0, y0, x1, y1 = p[:-1, 0], p[:-1, 1], p[1:, 0], p[1:, 1]
        c = (y0 > y) != (y1 > y)
        xs = x0[c] + (y - y0[c]) * (x1[c] - x0[c]) / (y1[c] - y0[c])
        n += int((xs > x).sum())
    return n % 2 == 1


def is_closed(poly):
    return len(poly) > 2 and np.hypot(*(np.asarray(poly[0], float) - np.asarray(poly[-1], float))) < 1e-9


def stroke_pieces(st, poly, a, b, us=None):
    """One stroke cut at segment a-b (us: curve cut spots) -> its pieces without role or colour; closed: first and last
    pieces joined."""
    return [pen_kept(st, p) for p in _stroke_pieces(st, poly, a, b, us)]  # each piece keeps its wide pen (else halves
    # go thin once edited)


def _stroke_pieces(st, poly, a, b, us):
    joins = is_closed(poly) and side([poly[0]], a, b)
    if us is not None:
        pieces = curve_pieces(st, us)
        if joins and len(pieces) > 1:
            pieces = [joined_curve(pieces[-1], pieces[0])] + pieces[1:-1]
        return pieces
    pieces = cut_pieces(st["pts"] if st["kind"] == "poly" and exact(st) else poly, a, b)
    if joins and len(pieces) > 1:
        pieces = [pieces[-1] + pieces[0][1:]] + pieces[1:-1]
    if st["kind"] == "arc" and exact(st):  # an arc's piece stays an arc: both ends and a middle point
        return [{"kind": "arc", "pts": [list(p[0]), list(p[len(p) // 2]), list(p[-1])], "k": st.get("k", 1.0)}
                if len(p) > 2 else {"kind": "poly", "pts": [list(pt) for pt in p]} for p in pieces]
    keep = {k: st[k] for k in ("free", "k") if k in st and st["kind"] == "poly" and exact(st)}
    return [dict(keep, kind="poly", pts=[list(pt) for pt in p]) for p in pieces]


def slice_stroke(st, a, b, slack=0.0):
    """One stroke cut along a-b -> its pieces (role, colour, layer kept), or None. Closed: only when a-b crosses all the
    way across (user). slack: board units past its ends (curves)."""
    poly = stroke_points(st)
    if len(poly) < 2:
        return None
    a, b = np.asarray(a, float), np.asarray(b, float)
    length = np.hypot(*(b - a))
    if length < EPS:
        return None
    far = 1e-6 + slack / length  # tolerance, in s along a-b
    closed = is_closed(poly)
    if closed:
        got = crossings(poly, a, b, whole_line=True)
        if len(got) < 2 or any(s < -far or s > 1 + far for _, s in got):
            return None
    us = None
    if st["kind"] == "curve" and exact(st):
        found = [(u, s) for u, _, s in curve_cuts(st["pts"], a, b)]
        if not closed:
            found = [(u, s) for u, s in found if -far <= s <= 1 + far]
        us = [u for u, _ in found]
    pieces = stroke_pieces(st, poly, a, b, us)
    pieces = [p for p in pieces if len(p["pts"]) >= 2
              and np.ptp(np.asarray(stroke_points(p), float).reshape(-1, 2), axis=0).max() > 1e-9]
    if len(pieces) < 2:
        return None
    keep = {k: copy.deepcopy(st[k]) for k in ("role", "colour", "layer") if k in st}
    for p in pieces:  # plain floats, like drawn points
        p["pts"] = [[float(u), float(v)] for u, v in p["pts"]]
    return [dict(keep, **p) for p in pieces]


def slice_custom(sh, a, b, ppq):
    """Custom shape cut along a-b (beats, keys) -> its two halves, or None when a-b doesn't cross all the way across. A
    spam gate Range is shared out between the halves. Glue boxes stay: the caller moves them."""
    to_uv = frame_to_uv(sh["pts"])
    if to_uv is None:
        return None
    a, b = np.array(to_uv(*a)), np.array(to_uv(*b))
    if np.hypot(*(b - a)) < EPS:
        return None
    polys = [stroke_points(st) for st in sh["strokes"]]
    each, cuts, at = {}, {}, {}
    for n, (st, poly) in enumerate(zip(sh["strokes"], polys)):
        got = crossings(poly, a, b, whole_line=True)
        if any(s < -1e-6 or s > 1 + 1e-6 for _, s in got):
            return None  # line passes beyond a-b's end: not all the way across
        if st["kind"] == "curve" and exact(st):  # exact crossing points, so curve halves stay curves
            cuts[n] = curve_cuts(st["pts"], a, b)
            got = [(pt, s) for _, pt, s in cuts[n]]
        each[n] = [s for _, s in got]
        for pt, s in got:  # cut-line ends match the pieces exactly (a hair's gap, with Overlaps cancel out off, fills
        # nothing and opens its loops)
            at.setdefault(round(s, 9), [float(x) for x in pt])
    if sum(map(len, each.values())) < 2:
        return None
    amap = shape_areas(sh)
    groups = [list(range(len(polys)))]
    if sh.get("union") and sh.get("fill") in ("fill", "spam") and not has_areas(sh):
        # Overlaps cancel out off: each closed stroke its own cut lines (else not loops; one shared lid makes extra
        # notes).
        groups = [[n] for n, p in enumerate(polys) if is_closed(p) and "role" not in sh["strokes"][n]]
        rest = [n for n in range(len(polys)) if [n] not in groups]
        groups += [rest] if rest else []
    cut_lines = []
    ss = sorted(set(round(s, 9) for got in each.values() for s in got))
    for group in groups:
        mine, last = [polys[n] for n in group], None
        for s0, s1 in zip(ss, ss[1:]):
            mid = a + (b - a) * (s0 + s1) / 2
            if s1 - s0 <= 1e-9:
                continue
            line = {"kind": "poly", "pts": [list(at[s0]), list(at[s1])]}
            if inside(mine, mid) or (len(groups) == 1 and sh.get("union")
                                     and filled_uv(sh, [mid[0]], [mid[1]])[0]):
                # Overlaps cancel out off: filled bands even-odd leaves out still need their edge.
                pass
            elif len(groups) == 1 and amap is not None and int(amap.cell([mid[0]], [mid[1]])[0]) not in (-1, amap.outside()):
                # closed-in area: closed by a fill line so its colour stays in it (user 2026-10-17); a plain line
                # doubled notes where cut ends meet.
                line["role"] = "cut"
            else:
                last = None
                continue
            if last is not None and last.get("role") == line.get("role"):
                # extend the last same-role line (separate lines double notes where ends meet); a point per crossing
                # keeps faces.
                last["pts"].append(line["pts"][-1])
            else:
                cut_lines.append(line)
                last = line
    halves = {1: [], -1: []}
    for n, (st, poly) in enumerate(zip(sh["strokes"], polys)):
        pieces = stroke_pieces(st, poly, a, b, [u for u, _, _ in cuts[n]] if n in cuts else None)
        keep = {k: st[k] for k in ("role", "colour") if k in st}
        ends = np.array(list(at.values()), float).reshape(-1, 2)
        for piece in pieces:
            for i in (0, -1):  # snap a curve piece's end onto the crossing point it was split at (a hair off otherwise)
                d = np.hypot(*(ends - piece["pts"][i]).T)
                if len(d) and d.min() < 1e-6:
                    piece["pts"][i] = list(ends[int(np.argmin(d))])
            k = side(stroke_points(piece), a, b)
            if k:
                halves[k].append(dict(keep, **piece))
    if not halves[1] or not halves[-1] or not any("role" not in line for line in cut_lines):
        return None
    out = []
    for k in (1, -1):
        new = copy.deepcopy({key: v for key, v in sh.items()
                             if key not in ("strokes", "areas", "polygon", "from", "name")})
        new["name"] = sh.get("name", "")
        new["strokes"] = halves[k] + copy.deepcopy(cut_lines)
        areas = split_areas(sh, new)
        if areas:
            new["areas"] = areas
        refit(new)
        if sh.get("range"):
            new["gate"], new["range"] = part_range(sh, new, ppq)
        out.append(new)
    return out


def clip_segment(a, b, box):
    """The part of segment a-b inside box (any corner order), or None."""
    lo = np.array([min(box[0], box[2]), min(box[1], box[3])], float)
    hi = np.array([max(box[0], box[2]), max(box[1], box[3])], float)
    a, b = np.asarray(a, float), np.asarray(b, float)
    d = b - a
    t0, t1 = 0.0, 1.0
    for k in (0, 1):
        if abs(d[k]) < EPS:
            if not lo[k] <= a[k] <= hi[k]:
                return None
            continue
        u0, u1 = sorted(((lo[k] - a[k]) / d[k], (hi[k] - a[k]) / d[k]))
        t0, t1 = max(t0, u0), min(t1, u1)
        if t0 > t1:
            return None
    return tuple(a + d * t0), tuple(a + d * t1)


def open_end(notes, end, ppq):
    """True if the line end (beat, key) is in empty space on its key rows (or its row is empty)."""
    t, k = end[0] * ppq, end[1]
    for r in range(int(np.floor(k - 0.5 + EPS)), int(np.floor(k + 0.5 + EPS)) + 1):
        if abs(r - k) > 0.5 + EPS:
            continue
        row = notes[notes[:, 2] == r]
        if len(row) and row[:, 0].min() < t < row[:, 1].max():
            return False
    return True


def slice_notes(sh, notes, tracks, a, b, ppq, box=None, seen=None):
    """Pasted notes cut by time along a-b (beats, keys) -> (halves, crossed): two pasted-notes shapes, or None when no
    crossed row has notes on both sides; crossed = the line touched the notes' box (user 2026-10-10: needn't cross all
    the way). Notes before the crossing go to the new shape (user); uncrossed rows stay with those after it."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    dk = b[1] - a[1]
    if not len(notes):
        return None, False
    notes = np.asarray(notes, np.int64)[:, :4]
    if abs(dk) < EPS:  # a flat line lies between key rows and crosses none: flat_cut instead
        return flat_cut(sh, notes, tracks, a, b, ppq, box, seen)
    lo, hi, keys = notes[:, 0], notes[:, 1], notes[:, 2]
    t0, t1, k0, k1 = int(lo.min()), int(hi.max()), int(keys.min()), int(keys.max())
    if (max(a[0], b[0]) * ppq <= t0 or min(a[0], b[0]) * ppq >= t1 or max(a[1], b[1]) < k0
            or min(a[1], b[1]) > k1):  # quick out: a paste can hold millions of notes
        return None, False
    base = min(0, k0)  # rows below key 0 count too (Keep notes made there)
    rows = np.arange(base, k1 + 1)
    s = (rows - a[1]) / dk  # s along a-b where the line crosses each row's middle
    row_on = (s >= -EPS) & (s <= 1 + EPS)
    row_x = np.round((a[0] + (b[0] - a[0]) * s) * ppq).astype(np.int64)
    inside = row_on[k0 - base:] & (row_x[k0 - base:] > t0) & (row_x[k0 - base:] < t1)
    crossed = bool(inside.any())
    on, x = row_on[keys - base], row_x[keys - base]
    # some row needs a note starting before the line and one ending after it
    early = np.bincount(keys[on & (lo < x)] - base, minlength=k1 + 1 - base) > 0
    late = np.bincount(keys[on & (hi > x)] - base, minlength=k1 + 1 - base) > 0
    if not (early & late).any():
        return None, crossed
    tracks = np.zeros(len(notes), np.int64) if tracks is None else np.asarray(tracks, np.int64)
    # notes past an end in empty space go by their middle, never cut (user 2026-10-12); past an end among notes they
    # stay whole.
    sk = s[keys - base]
    past = ~on & (((sk < 0) & open_end(notes, a, ppq)) | ((sk > 1) & open_end(notes, b, ppq)))
    side = past & (lo + hi < 2 * x)
    rest, before = (~on & ~side) | (on & (hi > x)), (on & (lo < x)) | side
    cols = notes[:, 3], tracks
    return _halves(sh, [np.column_stack([s0, s1 - s0, keys, *cols])[keep] for keep, s0, s1 in
                        ((rest, np.where(on, np.maximum(lo, x), lo), hi),
                         (before, lo, np.where(on, np.minimum(hi, x), hi)))],
                   ppq), crossed


def flat_cut(sh, notes, tracks, a, b, ppq, box=None, seen=None):
    """Flat line (user 2026-10-18): notes above it within its length go to a new shape, the rest stays; a note across an
    end is cut there. -> (halves or None, crossed)"""
    tracks = np.zeros(len(notes), np.int64) if tracks is None else np.asarray(tracks, np.int64)
    lo, hi, keys = notes[:, 0], notes[:, 1], notes[:, 2]
    ta, tb = sorted((int(round(a[0] * ppq)), int(round(b[0] * ppq))))
    if ta >= tb:  # a drag snapped to one spot: no line
        return None, False
    k = a[1]
    crossed = bool(ta < hi.max() and tb > lo.min() and keys.min() - 0.5 - EPS <= k <= keys.max() + 0.5 + EPS)
    along = (lo < tb) & (hi > ta)  # sounding somewhere along the line
    if box is not None:
        along &= (keys > min(box[1], box[3])) & (keys < max(box[1], box[3]))
    up = along & (keys > k + EPS)
    shown = keys < seen if seen else True
    if not (up & shown).any() or not (along & ~up & shown).any():
        return None, crossed  # nothing on one side: no cut
    cols = keys, notes[:, 3], tracks
    stay = [np.column_stack([lo, hi - lo, *cols])[~up]]
    for keep, s0, s1 in ((up & (lo < ta), lo, np.minimum(hi, ta)), (up & (hi > tb), np.maximum(lo, tb), hi)):
        stay.append(np.column_stack([s0, s1 - s0, *cols])[keep])  # parts of notes sticking out past its ends stay
    s0, s1 = np.maximum(lo, ta), np.minimum(hi, tb)
    return _halves(sh, [np.concatenate(stay), np.column_stack([s0, s1 - s0, *cols])[up]], ppq), crossed


def laid_part(half, whole, tracks):
    """A paste piece keeps only its own tracks' colour entries (into lists, one per pasted track)."""
    into = half.get("into")
    if not isinstance(into, list) or not into:
        return
    mine = np.searchsorted(whole, np.unique(np.asarray(tracks, np.int64)))
    pick = [int(min(k, len(into) - 1)) for k in mine.tolist()]
    for key in ("into", "into_ch", "into_home"):
        got = half.get(key)
        if isinstance(got, list) and len(got) == len(into):
            half[key] = [got[k] for k in pick]


def _halves(sh, parts, ppq):
    """Each (start, length, key, velocity, track) part -> a pasted-notes shape with sh's other settings and the same
    paste id; None if one part is empty."""
    if any(not len(n) for n in parts):
        return None
    paste = sh.get("paste") or uuid.uuid4().hex[:12]  # tracks keep their channels across the pieces (render)
    from notes.gateflip import colours_back
    mirrored = bool(colours_back(sh))  # gate-flipped paste: pieces keep its colour channels
    from notes.passengers import shared_out
    rides = shared_out(sh, parts, ppq) if "cc" in sh else [None] * len(parts)  # CCs split by time per track
    from notes.sustain import sustain_on
    held = sustain_on(sh) or sh.get("held") is True  # Sustain made in the notes: overlaps kept.
    whole = np.unique(np.concatenate([np.asarray(n[:, 4], np.int64) for n in parts]))  # the colours (tracks) of all
    # parts, in order
    out = []
    for n, cc in zip(parts, rides):
        half = {k: copy.deepcopy(v) for k, v in sh.items()
                if k not in ("notes", "pts", "vel_env", "fx", "glue", "between", "gate_flip", "flip_colours", "unmerge",
                              "leftover_of", "cc", "sustain", "subtract", "extend", "recolour", "order", "off")}
        # those settings are baked into the notes as they sound (user 2026-10-23), not copied
        half.update(notes_shape(n, ppq, sh.get("name")), paste=paste)
        laid_part(half, whole, n[:, 4])
        if held:
            half["held"] = True
        if cc:
            half["cc"] = cc
        if "unmerge" in sh:  # a merge's halves don't Split back: plain name, not "Merged notes"
            from files.lang import tr
            half["name"] = tr("join_split.plain_name", name=sh.get("name") or "")
            from notes.loaded import held_extract
            ex = held_extract(sh)  # take over the parts' Extracts (their notes stay out of the loaded MIDI)
            if ex:
                half["extract"] = ex
        if mirrored:
            half["flip_colours"] = True
        if "name" not in sh:
            half.pop("name")
        out.append(half)
    return out


# ---------------------------------------------------------------- cookie cutter (user, 2026-10-12)

def cutter_loops(sh):
    """Closed loops (beat, key arrays) making a shape's inside, for Cut with this shape; [] when none (open line, text,
    picture, pasted notes)."""
    from notes.between import closed
    from notes.custom import fill_plan
    from notes.engine import cached_path
    if sh["kind"] == "custom":
        if "notes" in sh or "picture" in sh or sh.get("text") or not sh.get("strokes"):
            return []
        return [np.asarray(p, float).reshape(-1, 2) for p in fill_plan(sh)["polys"] if len(p) > 3]
    if sh["kind"] in ("poly", "curve", "arc") and closed(sh):
        return [np.asarray(cached_path(sh), float).reshape(-1, 2)]
    return []

