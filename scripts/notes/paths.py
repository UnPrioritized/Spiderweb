"""
Paths (lists of (beat, pitch) points) -> notes: the rules every line, polyline, freehand stroke and curve follows.

Shapes are stored as points of (beat, pitch). A line becomes one note per pitch it passes:
each note starts on the tick where the line reaches that pitch (rounded to the nearest tick)
and lasts until the next note starts, so a line over 100 ticks and 13 pitches gives gates like 8, 7, 8, 8, 7...
With "end_dot" on, the last note starts exactly on the shape's last point instead of ending there
(for polylines: on every dot).

Paths are NumPy arrays of (time, pitch) rows here (a line with tiny tumours has hundreds of thousands of points).
"""

import math
import threading
from contextlib import contextmanager

import numpy as np

EDGE = 0.5 - 1e-6  # just inside the row edge, so rounding stays on the row
ROW_EDGE = 1e-7  # points this close to a row edge count as on it (parts_notes)
KEYS = (128, 256)  # key range: 128, or 256 for 256-key MIDI
TOP_KEY = KEYS[-1] - 1  # highest key a shape can make (the project's range filters the rest)
_rows = threading.local()


def top_key():
    """highest key row a fill makes on this thread (raised by rows_up_to)"""
    return getattr(_rows, "top", TOP_KEY)


class MakingStopped(BaseException):
    """Raised mid-shape when a background job is stopped (a BaseException, so "except Exception" can't catch it)."""


_job = threading.local()


@contextmanager
def stoppable(job):
    """Inside this, stop_point raises MakingStopped once job["stop"] is set."""
    old = getattr(_job, "job", None)
    _job.job = job
    try:
        yield
    finally:
        _job.job = old


def stop_point():
    """Raise MakingStopped here if the current background job was told to stop."""
    j = getattr(_job, "job", None)
    if j is not None and j["stop"]:
        raise MakingStopped


@contextmanager
def rows_up_to(top):
    """Fills make rows up to top (at least TOP_KEY) inside this, on this thread."""
    old = getattr(_rows, "top", TOP_KEY)
    _rows.top = max(TOP_KEY, int(top), old)
    try:
        yield
    finally:
        _rows.top = old


# ---------------------------------------------------------------- path -> notes

def pitch_of(y):
    return math.floor(y + 0.5)


def dedupe(path):
    """The path as an (N, 2) array without repeated points."""
    a = np.asarray(path, float).reshape(-1, 2)
    keep = np.ones(len(a), bool)
    keep[1:] = (a[1:] != a[:-1]).any(axis=1)
    return a[keep]


def spans(lo, hi, rev=None):
    """Indices lo..hi of each span, one after another (rev: that span backwards)."""
    size = hi - lo + 1
    k = np.arange(int(size.sum())) - np.repeat(np.cumsum(size) - size, size)
    if rev is None:
        return np.repeat(lo, size) + k
    return np.where(np.repeat(rev, size), np.repeat(hi, size) - k, np.repeat(lo, size) + k)


def direction_changes(v):
    """Indices of segments that turn: their direction differs from the last segment that moved."""
    d = np.sign(np.diff(v))
    nz = np.nonzero(d)[0]
    dn = d[nz]
    return nz[1:][dn[1:] != dn[:-1]]


def _remap(pts, i, j, move_start, move_end, end_dot=False):
    """Stretch pts[i..j]'s pitches so the first/last row is covered fully (end_dot: the last only just reached)."""
    ys, ye = float(pts[i, 1]), float(pts[j, 1])
    ps, pe = pitch_of(ys), pitch_of(ye)
    if ps == pe:
        return
    d = 1 if pe > ps else -1
    ns = ps - d * EDGE if move_start else ys
    ne = (pe - d * EDGE if end_dot else pe + d * EDGE) if move_end else ye
    k = (ne - ns) / (ye - ys)
    pts[i:j + 1, 1] = ns + (pts[i:j + 1, 1] - ys) * k


def stretch_ends(path, end_dot=False):
    """Equal time per pitch: stretches the start and end (turns already get full shares)."""
    pts = np.array(path, float).reshape(-1, 2)
    if len(pts) < 2:
        return pts
    turns = [0, *direction_changes(pts[:, 1]).tolist(), len(pts) - 1]
    if len(turns) == 2:
        _remap(pts, 0, len(pts) - 1, True, True, end_dot)
    else:
        _remap(pts, 0, turns[1], True, False)
        _remap(pts, turns[-2], len(pts) - 1, False, True, end_dot)
    return pts


def keep_longest(raw, u=None):
    """Same key on the same tick twice: keep the longest. Drops notes ending before tick 0. u: each note's spot, kept
    with it."""
    ok = raw[:, 1] >= 0
    raw = raw[ok]
    if u is not None:
        u = u[ok]
    if len(raw) < 2:
        return raw if u is None else (raw, u)
    order = np.lexsort((np.arange(len(raw)), raw[:, 2], raw[:, 0]))
    b = raw[order]
    new = np.ones(len(b), bool)
    new[1:] = (b[1:, 0] != b[:-1, 0]) | (b[1:, 2] != b[:-1, 2])
    at = np.nonzero(new)[0]
    first = np.argsort(order[at])
    notes = np.column_stack([b[at, 0], np.maximum.reduceat(b[:, 1], at), b[at, 2]])[first]
    return notes if u is None else (notes, u[order[at]][first])


def loop_start(path):
    """Index of a closed loop's leftmost point (where loop_from_left restarts it)."""
    return int(np.lexsort((path[:-1, 1], path[:-1, 0]))[0])


def loop_from_left(path):
    """Closed loop restarted at its leftmost point, so its pieces run left to right."""
    i = loop_start(path)
    path = path[:-1]
    return np.concatenate([path[i:], path[:i + 1]])


def ends_forward(path):
    """True if the path reaches its last point moving forward in time."""
    dt = np.diff(path[:, 0])
    moved = np.nonzero(np.abs(dt) > 1e-12)[0]
    return not len(moved) or bool(dt[moved[-1]] > 0)


def path_notes(path, end_dot=False, where=False):
    """Path points (ticks, pitches) -> (start, end, pitch) notes. where: also each note's spot on the path."""
    at = np.arange(len(path), dtype=float) if where else None
    if len(path) > 3 and (path[0] == path[-1]).all():
        loop = len(path) - 1
        if where:
            at += loop_start(path)  # counted on past the end; the % loop below wraps them back
        path = loop_from_left(path)
        end_dot = False
    else:
        loop = None
        end_dot = end_dot and ends_forward(path)
        path = stretch_ends(path, end_dot)
    if not where:
        return keep_longest(line_notes(path, end_dot))
    notes, u = keep_longest(*line_notes(path, end_dot, at))
    return notes, (u % loop if loop else u)


def edges_settled(pts):
    """Points exactly on a row edge go to a row: the one below if the path's neighbours on both sides are lower, else
    the one above (user: no stray notes past the box)."""
    y = pts[:, 1]
    edge = np.abs(y + 0.5 - np.round(y + 0.5)) < ROW_EDGE
    if not edge.any():
        return pts
    n = len(pts)
    level = np.append(True, np.abs(np.diff(y)) > ROW_EDGE)
    run = np.cumsum(level) - 1
    starts = np.flatnonzero(level)
    ends = np.append(starts[1:] - 1, n - 1)
    prev, nxt = starts[run] - 1, ends[run] + 1
    if n > 2 and (pts[0] == pts[-1]).all() and len(starts) > 1:  # closed loop: the first and last runs are neighbours
    # across the start
        first_run, last_run = run == 0, run == run[-1]
        prev = np.where(first_run, starts[-1] - 1, prev)
        nxt = np.where(last_run, ends[0] + 1, nxt)
    on = np.round(y + 0.5) - 0.5
    has_p, has_n = prev >= 0, nxt < n
    below = (~has_p | (y[np.maximum(prev, 0)] < on)) & (~has_n | (y[np.minimum(nxt, n - 1)] < on)) & (has_p | has_n)
    out = pts.astype(float, copy=True)
    out[edge, 1] = np.where(below[edge], on[edge] - 2 * ROW_EDGE, on[edge])  # just under the edge: the row below
    return out


def line_notes(pts, tail=False, at=None):
    """(tick, pitch) points -> (start, end, pitch) notes, before keep_longest. Straight-up parts are split off so their
    notes stay 1 tick (a square's sides). tail: last note starts on the last point. at: also each note's spot."""
    pts = edges_settled(pts)
    n = len(pts)
    cuts = direction_changes(pts[:, 0])
    lo, hi = np.append(0, cuts), np.append(cuts, n - 1)
    iq = spans(lo, hi, pts[hi, 0] < pts[lo, 0])
    q = pts[iq]
    size = hi - lo + 1
    piece_end = np.cumsum(size) - 1
    same = np.ones(len(q) - 1, bool)  # q[i] -> q[i + 1] is a segment, not a jump between pieces
    same[piece_end[:-1]] = False
    up = np.abs(q[1:, 0] - q[:-1, 0]) < 1e-9
    split = np.nonzero(same[1:] & same[:-1] & (up[1:] != up[:-1]))[0] + 1
    first = np.sort(np.concatenate([piece_end - size + 1, split]))
    last = np.sort(np.concatenate([split, piece_end]))
    tails = np.zeros(len(first), bool)
    if tail:
        tails = np.isin(last, piece_end) & (q[last] == pts[-1]).all(axis=1)
    size = last - first + 1
    ir = spans(first, last)
    got = parts_notes(q[ir], np.cumsum(size) - size, tails, spot=None if at is None else at[iq][ir])
    if not tail:  # notes starting on the last tick end there (a square's right side)
        notes = got[0] if isinstance(got, tuple) else got  # nothing may stick out past the last tick (user: notes
        # sticking out of the box)
        right, left = np.floor(pts[:, 0].max() + 0.5), np.floor(pts[:, 0].min() + 0.5)
        late = notes[:, 0] >= right
        if right > left and late.any():
            notes[late, 0] = right - 1
            notes[late, 1] = right
            # a key already reaching that tick gets no second 1-tick note (user: a corner row came out cut in two)
            long = ~late & (notes[:, 1] >= right) & (notes[:, 0] < right - 1)
            extra = late & np.isin(notes[:, 2], notes[long, 2])
            if extra.any():
                got = tuple(a[~extra] for a in got) if isinstance(got, tuple) else got[~extra]
    return got


def parts_notes(r, first, tails, counts=False, spot=None):
    """Parts left to right -> (start, end, pitch) notes, one per pitch crossed. r: (tick, pitch) rows; first: part
    starts. tails: last note starts on the last row. counts: notes per part. spot: each note's spot -> (notes, ...)."""
    t, y = r[:, 0], r[:, 1]
    p = np.floor(y + 0.5).astype(np.int64)
    k_parts = len(first)
    last = np.append(first[1:] - 1, len(r) - 1)
    # an edge point whose part-neighbours are all below belongs to the row below (user: notes past the box)
    edge = np.abs(y + 0.5 - np.round(y + 0.5)) < ROW_EDGE
    if edge.any():
        p[edge] = np.round(y[edge] + 0.5).astype(np.int64)
        starts_part, ends_part = np.zeros(len(r), bool), np.zeros(len(r), bool)
        starts_part[first], ends_part[last] = True, True
        lower_prev = np.append(False, y[:-1] < y[1:] - ROW_EDGE)
        lower_next = np.append(y[1:] < y[:-1] - ROW_EDGE, False)
        alone = starts_part & ends_part
        p[edge & ~alone & (starts_part | lower_prev) & (ends_part | lower_next)] -= 1
    seg = np.ones(max(0, len(r) - 1), bool)
    seg[last[:-1]] = False
    j = np.nonzero(seg)[0]
    j = j[p[j] != p[j + 1]]
    pa, pb = p[j], p[j + 1]
    step = np.sign(pb - pa)
    c = np.abs(pb - pa)
    at = np.repeat(np.cumsum(c) - c, c)
    jj, st = np.repeat(j, c), np.repeat(step, c)
    qq = np.repeat(pa, c) + st * (np.arange(len(at)) - at + 1)
    yy = qq - 0.5 * st  # the row edge the line crosses to enter qq
    ta, tb, ya, yb = t[jj], t[jj + 1], y[jj], y[jj + 1]
    tt = ta + (tb - ta) * (yy - ya) / (yb - ya)

    # each part's first point, then its crossings
    pid = np.searchsorted(first, jj, "right") - 1
    per = np.bincount(pid, minlength=k_parts) + 1
    off = np.cumsum(per) - per
    m = int(per.sum())
    et, ep = np.empty(m), np.empty(m, np.int64)
    et[off], ep[off] = t[first], p[first]
    pos = np.arange(len(tt)) + pid + 1
    et[pos], ep[pos] = tt, qq

    starts = np.floor(et + 0.5).astype(np.int64)
    end_tick = np.floor(t[last] + 0.5).astype(np.int64)
    part = np.repeat(np.arange(k_parts), per)
    e_last = off + per - 1
    # a note lasts until the next note that starts on a later tick.
    # steep lines: pitches sharing a tick get 1 tick, except the last (no stacked long notes)
    same_part = part[1:] == part[:-1]
    later = np.zeros(m, bool)
    later[:-1] = same_part & (starts[1:] > starts[:-1])
    nxt_at = np.minimum.accumulate(np.where(later, np.arange(m), m)[::-1])[::-1]
    inside = nxt_at < e_last[part]
    nxt = np.where(inside, starts[np.minimum(nxt_at + 1, m - 1)], end_tick[part])
    ends = np.maximum(nxt, starts + 1)
    tied = np.zeros(m, bool)
    tied[:-1] = same_part & (starts[1:] == starts[:-1])
    ends[tied] = starts[tied] + 1
    tl = e_last[tails & (per >= 2)]
    tl = tl[starts[tl] == end_tick[tails & (per >= 2)]]
    ends[tl] = starts[tl] + np.maximum(1, ends[tl - 1] - starts[tl - 1])
    # a key on a sloped part's last tick ends with the part (user: notes sticking out of the box)
    last_tick = (starts == end_tick[part]) & (np.floor(t[first] + 0.5).astype(np.int64)[part] < end_tick[part])
    if tails.any():
        last_tick[e_last[tails]] = False
    starts[last_tick] -= 1
    ends[last_tick] = starts[last_tick] + 1
    notes = np.column_stack([starts, ends, ep])
    out = (notes, per) if counts else (notes,)
    if spot is not None:
        eu = np.empty(m)
        eu[off] = spot[first]
        eu[pos] = spot[jj] + (spot[jj + 1] - spot[jj]) * (yy - ya) / (yb - ya)
        out += (eu,)
    return out if len(out) > 1 else notes


SNAP_ENDS = ("cut", "full", "whole", "fit")  # snap_steps "how" choices; the first is the default


def snap_steps(notes, step, origin, end=None, how="cut"):
    """Line notes (start, end, key) -> one-step notes on a grid of `step` ticks from `origin`, plus each one's source
    note index. how (user 2026-10-28): cut = default, the last step ends on the line's end; full = last step a full one,
    past the end; whole = only whole steps, keys squeezed in; fit = steps stretched to fill it."""
    notes = np.asarray(notes, np.int64).reshape(-1, 3)
    if not len(notes):
        return notes, np.zeros(0, np.int64)
    # at least 1 tick (a lower PPQ shrinks a tick step); the saved step stays as typed.
    step = max(float(step), 1.0)
    # time stretched to fill whole steps, so keys share out evenly to the end (user 2026-10-28: a line ending just into
    # a step left one lone key). end = the line's last tick.
    span = (int(notes[:, 1].max()) if end is None else int(end)) - origin
    stop = None  # cut: where the last step ends
    if span <= 0 and how != "full":  # upright line: no time, a 1-tick stack on its point
        stop = origin + 1
    if span > 0:
        if how == "whole":
            steps = max(1, math.floor(span / step + 1e-9))
            if span < step - 1e-9:  # shorter than one step: that step ends on the last point
                stop = origin + span
        elif how == "fit":
            steps = max(1, round(span / step))
            step = span / steps
        else:
            steps = max(1, math.ceil(span / step - 1e-9))
            stop = origin + span if how == "cut" else None
        notes = notes.copy()
        notes[:, :2] = origin + np.floor((np.minimum(notes[:, :2], origin + span) - origin) * (steps * step / span)
                                         + 0.5).astype(np.int64)
        notes[:, 1] = np.maximum(notes[:, 1], notes[:, 0] + 1)  # keys on the last tick still make a note
        # steps * step can land a hair under a whole tick: forgiven
        notes[:, 0] = np.minimum(notes[:, 0], origin + math.floor(steps * step + 1e-9) - 1)
    s, e, k = notes[:, 0], notes[:, 1], notes[:, 2]

    def edge(j):
        return origin + np.floor(j * step + 0.5).astype(np.int64)

    def step_of(x):
        j = np.floor((x - origin) / step).astype(np.int64)
        j -= edge(j) > x
        j += edge(j + 1) <= x
        return j

    # the line goes on from a note's end when the next key starts there (crossings)
    code = s * 4096 + (k + 1024)
    goes_on = np.isin(e * 4096 + (k + 1025), code) | np.isin(e * 4096 + (k + 1023), code)
    first = step_of(s)
    last = np.maximum(first, np.where(goes_on, step_of(e) - 1, step_of(np.maximum(e - 1, s))))
    n = last - first + 1
    src = np.repeat(np.arange(len(notes)), n)
    j = np.repeat(first, n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    out = np.column_stack([edge(j), edge(j + 1), k[src]])
    if stop is not None:
        out[:, 1] = np.maximum(np.minimum(out[:, 1], stop), out[:, 0] + 1)
    _, once = np.unique(out[:, [0, 2]], axis=0, return_index=True)
    once = np.sort(once)
    return out[once], src[once]


def dot_segment_notes(path, where=False):
    """Polyline where each dot's note starts on its tick (each segment works as a line). where: as path_notes."""
    a, b = path[:-1], path[1:]
    swap = (a[:, 0] > b[:, 0]) | ((a[:, 0] == b[:, 0]) & (a[:, 1] > b[:, 1]))
    a, b = np.where(swap[:, None], b, a), np.where(swap[:, None], a, b)
    # _remap with end_dot on each segment
    ys, ye = a[:, 1], b[:, 1]
    ps, pe = np.floor(ys + 0.5), np.floor(ye + 0.5)
    d = np.where(pe > ps, 1, -1)
    ns, ne = ps - d * EDGE, pe - d * EDGE
    moved = ps != pe
    with np.errstate(divide="ignore", invalid="ignore"):
        k = (ne - ns) / (ye - ys)
        y0, y1 = ns + (ys - ys) * k, ns + (ye - ys) * k
    pts = np.stack([np.column_stack([a[:, 0], np.where(moved, y0, ys)]),
                    np.column_stack([b[:, 0], np.where(moved, y1, ye)])], axis=1).reshape(-1, 2)
    n = len(a)
    i = np.arange(n, dtype=float)
    spot = np.column_stack([np.where(swap, i + 1, i), np.where(swap, i, i + 1)]).reshape(-1)
    raw, per, u = parts_notes(pts, np.arange(n) * 2, np.ones(n, bool), counts=True, spot=spot)
    # a dot shared by two segments: keep the next segment's note, not the previous tail
    # a segment's tail: its last note when it has two or more
    row = np.unique(raw, axis=0, return_inverse=True)[1].ravel()
    in_tails = np.isin(row, row[(np.cumsum(per) - 1)[per >= 2]])
    at = np.unique(raw[:, [0, 2]], axis=0, return_inverse=True)[1].ravel()
    keep = ~(in_tails & np.isin(at, at[~in_tails]))
    return (raw[keep], u[keep]) if where else raw[keep]
