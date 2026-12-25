"""
Random glissando runs (the Glissando tool, PLAN.md): a dragged line = a run of short notes on PICKED keys only, one
key per grid step, each note one step long.

sh["kind"] = "gliss", sh["pts"] = [start, end] (beats, keys) like a line; sh["gliss"] = its settings:
  "grids": "halves" (1/1, 1/2 ... as fine as the PPQ allows) or "list" (the typed "list" below) = the grids the step picks from;
  "list": the typed grids, e.g. "1/16, 1/32, 1/48";
  "keys": the picked keys (0 ... 255), sorted; missing / empty = the white keys (user 11-02: a hint says so);
  "step": "auto" (picks itself, below) or a fixed grid ("1/64": 2x faster than 1/32; the run's length follows);
  "above" / "below": copies of the run one picked key over each, above / below it, at the same times (user 11-02:
    one dotted line above the run and one below set them apart);
  "len" + "unit": each note's length, "pct" = % of the step (default 100: up to the next note), "ticks";
  "timing": "grid" (one note per step, default) or "line" (UNSNAPPED, stage E: each note where the line crosses its
    key's row; "pct" = % of the gap up to the next note, user 11-02) or "smooth" (unsnapped too: the same keys, start
    and end, but the gaps between notes smoothed by "smooth" % (0 = as "line", 100 = all the same): user 11-02 after
    a hearing test, the line's own gaps sounded uneven; the notes no longer sit on the line, on purpose).
A BENT RUN (stage E, bent()): sh["pts"] = a pen-tool curve (anchor, handle, handle, anchor ..., bezier.py) instead of
[start, end]; its keys = the picked keys in the order the line crosses their rows (crossings), so an arch goes up
and back down.
sh["end_dot"] = the shared Last note choice (like Line): True = the last note STARTS on the line's end, else it ENDS
there. Picking (pick_key, the piano keys while the tool is in use): a click = that note in every octave (user:
chords rarely skip a key in an octave), Ctrl+click = that one key.
The step picks itself: the grid in the list nearest one key per step for the line as drawn ("fits one key per
step", user 2026-11-01). The run starts on the line's earlier end. THE DRAWN LINE STAYS AS DRAWN (user 11-02); only
editing Grids / My list / Step / copies / Note length / Last note snaps its end onto the notes (fit_pts).
"""

import bisect
import math
import re

import numpy as np

from notes.bezier import sample
from notes.paths import top_key

WHITE = (0, 2, 4, 5, 7, 9, 11)
TOP_KEY = 255  # highest key a project has
LIST_DEFAULT = "1/16, 1/32, 1/64"
DEFAULTS = {"grids": "halves", "list": LIST_DEFAULT, "step": "auto", "above": 0, "below": 0, "len": 100,
            "unit": "pct", "timing": "grid", "smooth": 0}
GRID_KINDS = ("halves", "list")
UNITS = ("pct", "ticks")
TIMINGS = ("grid", "line", "smooth")
SAMPLES = 240  # points per curve piece (as engine.shape_path)
MOST_COPIES = 127  # copies each way
MOST_LEN = {"pct": 100000, "ticks": 10 ** 7}
LEAST_PCT = 0.0001  # smallest %: a 0 would drop the note in a file


def grid_name(text):
    """Typed grid (1/32, " 3 / 16 ") -> "3/16", else None."""
    m = re.fullmatch(r"\s*(\d{1,6})\s*/\s*(\d{1,7})\s*", text) if isinstance(text, str) else None
    if not m or int(m.group(1)) < 1 or int(m.group(2)) < 1:
        return None
    return f"{int(m.group(1))}/{int(m.group(2))}"


def read_list(text):
    """Typed grid list -> its grid names in order; None if any part is bad."""
    parts = [p for p in re.split(r"[,;\s]+", text or "") if p] if isinstance(text, str) else []
    names = [grid_name(p) for p in parts]
    if not names or None in names:
        return None
    return list(dict.fromkeys(names))


def clean_gliss(g):
    """Settings from a file -> valid settings; broken values fall back to defaults."""
    g = g if isinstance(g, dict) else {}
    out: dict = dict(DEFAULTS)
    if g.get("grids") in GRID_KINDS:
        out["grids"] = g["grids"]
    if isinstance(g.get("list"), str) and read_list(g["list"]):
        out["list"] = g["list"][:200]
    if g.get("step") != "auto" and grid_name(g.get("step")):
        out["step"] = grid_name(g["step"])
    for side in ("above", "below"):
        if type(g.get(side)) is int and 0 <= g[side] <= MOST_COPIES:
            out[side] = g[side]
    if g.get("unit") in UNITS:
        out["unit"] = g["unit"]
    if g.get("timing") in TIMINGS:
        out["timing"] = g["timing"]
    sm = g.get("smooth")
    if type(sm) in (int, float) and math.isfinite(sm) and 0 <= sm <= 100:
        out["smooth"] = sm
    n = g.get("len")
    if type(n) in (int, float) and math.isfinite(n) and 0 < n <= MOST_LEN[out["unit"]]:
        out["len"] = n
    elif out["unit"] == "ticks":  # broken length in ticks: back to percent
        out["unit"] = "pct"
    keys = g.get("keys")
    if isinstance(keys, list):
        got = sorted({k for k in keys if type(k) is int and 0 <= k <= TOP_KEY})
        if got:
            out["keys"] = got
    return out


def for_new(g):
    """Settings a new run starts with: the last ones, Note length back to 100 % (user 2026-11-02)."""
    return dict(g, len=DEFAULTS["len"], unit=DEFAULTS["unit"])


def picked(g):
    """Picked keys as a set; empty = white keys."""
    return set(g.get("keys") or ())


def pick_key(g, key, one=False):
    """Picked keys after a click: Ctrl+click toggles one key; a click toggles that note in every octave."""
    keys = picked(g)
    if one:
        keys ^= {key}
    else:
        row = set(range(key % 12, TOP_KEY + 1, 12))
        keys = keys - row if key in keys else keys | row
    return sorted(keys)


def pick_parts(keys, top):
    """Picked keys up to top -> (notes in every octave as 0-11, other keys) for the panel line."""
    full = [n for n in range(12) if all(k in keys for k in range(n, top + 1, 12))]
    return full, [k for k in sorted(keys) if k <= top and k % 12 not in full]


def halves(ppq):
    """Grids 1/1, 1/2, 1/4 ... down to one tick at this PPQ."""
    out, b = [], 1
    while 4 * ppq / b >= 1:
        out.append(f"1/{b}")
        b *= 2
    return out or ["1/1"]


def grids(g, ppq):
    """Grid names the step can use; none under one tick (user 2026-11-02)."""
    names = read_list(g.get("list")) if g.get("grids") == "list" else None
    names = [n for n in names or halves(ppq) if grid_ticks(n, ppq) >= 1]
    return names or [f"1/{4 * ppq}"]  # every grid under a tick: falls back to one tick


def grid_ticks(name, ppq):
    a, b = name.split("/")
    return int(a) * 4 * ppq / int(b)


def run_keys(g, lo, hi):
    """Picked keys from lo to hi, both in; white keys if none picked."""
    keys = picked(g)
    return [k for k in range(max(0, lo), max(0, hi) + 1) if (k in keys if keys else k % 12 in WHITE)]


def bent(sh):
    """True for a run with a curved line (pen-tool points)."""
    return sh.get("kind") == "gliss" and len(sh["pts"]) >= 4


def pen_shape(sh):
    """True for a shape edited with pen-tool anchors and handles: a curve or a bent run."""
    return sh["kind"] == "curve" or bent(sh)


def run_path(sh):
    """Drawn line as (beat, pitch) rows, earlier end first."""
    pts = [tuple(p) for p in sh["pts"]]
    a = np.asarray(sample(pts, SAMPLES) if len(pts) >= 4 else [pts[0], pts[-1]], float)
    return a[::-1] if a[-1, 0] < a[0, 0] else a


_crossed = {}


def crossings(sh):
    """[(key, beat)] in the order the line crosses the picked keys' rows; a key never repeats in a row."""
    g = sh.get("gliss") or DEFAULTS
    k = (json_key(sh["pts"]), tuple(g.get("keys") or ()), top_key())  # top_key() is part of the key: shapes made at
    # different tops must not share a list
    got = _crossed.get(k)
    if got is not None:
        return got
    keys = picked(g)
    a = run_path(sh)
    b, p = a[:, 0], a[:, 1]
    out = []

    def add(key, t):
        if 0 <= key <= top_key() and (key in keys if keys else key % 12 in WHITE) and (not out or out[-1][0] != key):
            out.append((key, float(t)))

    add(math.floor(p[0] + 0.5), b[0])
    pa, pb = p[:-1], p[1:]
    moves = np.nonzero((np.floor(pb) > np.floor(pa)) | (np.ceil(pb) < np.ceil(pa)))[0]
    for j in moves.tolist():  # only pieces crossing a row middle
        x0, x1, t0, t1 = p[j], p[j + 1], b[j], b[j + 1]
        rows = (range(math.floor(x0) + 1, math.floor(x1) + 1) if x1 > x0 else
                range(math.ceil(x0) - 1, math.ceil(x1) - 1, -1))
        for key in rows:
            add(key, t0 + (t1 - t0) * (key - x0) / (x1 - x0))
    add(math.floor(p[-1] + 0.5), b[-1])
    if len(_crossed) > 256:
        _crossed.clear()
    _crossed[k] = out
    return out


def json_key(pts):
    return tuple(tuple(q) for q in pts)


def plan(sh, ppq):
    """(start tick, step ticks, grid name, keys) of a run; no keys = no notes."""
    g = sh.get("gliss") or DEFAULTS
    a = run_path(sh)
    b0, b1 = a[0, 0], a[-1, 0]
    keys = [k for k, _ in crossings(sh)]
    start = math.floor(b0 * ppq + 0.5)
    fixed = g.get("step", "auto")
    if fixed != "auto" and grid_ticks(fixed, ppq) >= 1:  # fixed step: the run's length follows
        return start, grid_ticks(fixed, ppq), fixed, keys
    names = grids(g, ppq)
    span = (b1 - b0) * ppq
    if len(keys) < 2 or span <= 0:  # one key or upright line: finest grid
        name = min(names, key=lambda n: grid_ticks(n, ppq))
    else:  # grid nearest one key per step, compared as a ratio
        want = span / (len(keys) - (1 if sh.get("end_dot") else 0))  # Last note ends on the line's end: one step more
        name = min(names, key=lambda n: abs(math.log(grid_ticks(n, ppq) / want)))
    return start, grid_ticks(name, ppq), name, keys


def auto_name(sh, ppq):
    """Grid the Auto step would pick."""
    return plan(dict(sh, gliss=dict(sh.get("gliss") or DEFAULTS, step="auto")), ppq)[2]


def unsnapped(sh):
    return (sh.get("gliss") or DEFAULTS).get("timing") in ("line", "smooth")


def line_starts(sh, ppq):
    """(note starts, gaps) in ticks of an unsnapped run: each note where the line crosses its row, never before the one
    before. Last note ends on the line's end with its row there: starts squeezed one gap earlier so it fits; starts on
    it: gap = the one before."""
    got = crossings(sh)
    end = run_path(sh)[-1, 0] * ppq
    t = np.maximum.accumulate(np.asarray([b for _, b in got], float) * ppq)
    n = len(t)
    if not sh.get("end_dot") and n > 1 and t[-1] >= end - 1e-6:
        t = t[0] + (t - t[0]) * (n - 1) / n
    nxt = np.append(t[1:], end if not sh.get("end_dot") or n < 2 else 2 * t[-1] - t[-2])
    gap = nxt - t
    g = sh.get("gliss") or DEFAULTS
    if g.get("timing") == "smooth" and g.get("smooth", 0) > 0 and n > 2:
        # Ends on the end: all gaps smoothed; starts on it: gaps between starts, last note as long as the one before.
        k = n if not sh.get("end_dot") else n - 1
        gap[:k] = smoothed(gap[:k], g["smooth"])
        if k < n:
            gap[-1] = gap[-2]
        t = t[0] + np.concatenate([[0.0], np.cumsum(gap[:-1])])
    return t, gap


def smoothed(gap, amount):
    """Gaps smoothed by amount % (0 = as is, 100 = all equal), same total, in log (speed) space; three box averages keep
    it fast with thousands of notes."""
    n, total = len(gap), float(gap.sum())
    u = amount / 100
    if n < 2 or total <= 0:
        return gap
    if u >= 1:
        return np.full(n, total / n)
    lg = np.log(np.maximum(gap, total / n / 100))  # fold back in time = no gap: floored at 1 % of the average
    sigma = n * u / (1 - u) / 12
    w = int(round(math.sqrt(4 * sigma * sigma + 1)))  # three box averages this wide ~ a Gaussian of width sigma
    if w > 1:
        for _ in range(3):
            lg = box_average(lg, w)
    s = np.exp(lg)
    return s * total / s.sum()


def box_average(a, w):
    """Moving average, w wide; at the ends it uses fewer values."""
    h = w // 2
    c = np.concatenate([[0.0], np.cumsum(a)])
    i = np.arange(len(a))
    lo, hi = np.maximum(0, i - h), np.minimum(len(a), i + w - h)
    return (c[hi] - c[lo]) / (hi - lo)


def run_notes(sh, ppq):
    """The run's notes without copies: (starts, ends, keys) arrays."""
    g = sh.get("gliss") or DEFAULTS
    start, step, _, keys = plan(sh, ppq)
    n = g.get("len", 100)
    i = np.arange(len(keys))
    if unsnapped(sh) and len(keys) > 1:
        t, gap = line_starts(sh, ppq)
        gap = np.where(gap > 0, gap, step)  # no room: one grid step
        starts = np.floor(t + 0.5).astype(np.int64)
        ends = np.floor(t + gap * n / 100 + 0.5).astype(np.int64)
    else:
        starts = start + np.floor(i * step + 0.5).astype(np.int64)  # computed from the start: no drift
        ends = start + np.floor((i + n / 100) * step + 0.5).astype(np.int64)  # 100 % = up to the next note
    if g.get("unit") == "ticks":
        ends = starts + max(1, math.floor(n + 0.5))
    return starts, np.maximum(ends, starts + 1), np.asarray(keys, np.int64)


def base_gap(sh, ppq, start=None):
    """100 % of Note length in ticks: the step, or unsnapped the gap at tick start (None: average gap)."""
    step = plan(sh, ppq)[1]
    if not unsnapped(sh) or len(crossings(sh)) < 2:
        return step
    t, gap = line_starts(sh, ppq)
    if start is not None:
        j = int(np.argmin(abs(np.floor(t + 0.5) - start)))
        return gap[j] if gap[j] > 0 else step
    return max(1.0, float(gap.mean()))


def gliss_notes(sh, ppq):
    """Run's notes as (start, end, key) rows, with the copies above / below."""
    g = sh.get("gliss") or DEFAULTS
    starts, ends, keys = run_notes(sh, ppq)
    if not len(keys):
        return np.zeros((0, 3), np.int64)
    keys = keys.tolist()
    rows = [np.column_stack([starts, ends, np.asarray(keys, np.int64)])]
    up, down = g.get("above", 0), g.get("below", 0)
    if up or down:  # copies one picked key over each; counted among all picked keys
        every = run_keys(g, 0, top_key())
        place = {k: j for j, k in enumerate(every)}
        at = np.asarray([place[k] for k in keys], np.int64)
        every = np.asarray(every, np.int64)
        for c in list(range(1, up + 1)) + list(range(-1, -down - 1, -1)):
            j = at + c
            ok = (j >= 0) & (j < len(every))
            rows.append(np.column_stack([starts[ok], ends[ok], every[j[ok]]]))
    return np.concatenate(rows)


def shifted(g, key, c):
    """key moved c picked keys up (down if c < 0); None if key isn't picked."""
    every = run_keys(g, 0, top_key())
    j = bisect.bisect_left(every, key)
    if j >= len(every) or every[j] != key:
        return None
    return every[max(0, min(len(every) - 1, j + c))]


def middle_note(sh, ppq):
    """(start tick, key) of the middle note; None without notes."""
    starts, _, keys = run_notes(sh, ppq)
    if not len(keys):
        return None
    i = len(keys) // 2
    return int(starts[i]), int(keys[i])


def copies_at(sh, keys_away, side, ppq):
    """Copies on one side for a dotted line dragged keys_away from the middle note; the other side never gets any (user
    2026-11-02)."""
    g = sh.get("gliss") or DEFAULTS
    mid = middle_note(sh, ppq)
    if mid is None:
        return 0
    every = run_keys(g, 0, top_key())
    to = mid[1] + keys_away
    near = min(range(len(every)), key=lambda j: abs(every[j] - to))
    n = near - every.index(mid[1])
    return max(0, min(MOST_COPIES, n if side == "above" else -n))


def len_for(sh, ticks, ppq, start=None):
    """Len value (in its unit) for notes ticks long; unsnapped: the note at tick start."""
    g = sh.get("gliss") or DEFAULTS
    ticks = max(1, round(ticks))
    if g.get("unit") == "ticks":
        return min(ticks, MOST_LEN["ticks"])
    return min(max(LEAST_PCT, round(ticks / base_gap(sh, ppq, start) * 100, 4)), MOST_LEN["pct"])


def fit_pts(sh, ppq):
    """Line snapped to its notes (bent runs: end anchors move, handles along); None if nothing to snap."""
    start, step, _, keys = plan(sh, ppq)
    if len(keys) < 2 or unsnapped(sh):
        return None
    a = [start / ppq, float(keys[0])]
    # where the last step starts or ends, never the last note's end: Note length and copies leave the line alone
    end = start + math.floor((len(keys) - (1 if sh.get("end_dot") else 0)) * step + 0.5)
    b = [end / ppq, float(keys[-1])]
    pts = sh["pts"]
    (b0, _), (b1, _) = pts[0], pts[-1]
    first, last = (b, a) if b1 < b0 else (a, b)  # each end stays the end it was
    if len(pts) < 4:
        return [first, last]
    out = [list(p) for p in pts]
    for i, h, to in ((0, 1, first), (len(out) - 1, len(out) - 2, last)):
        d = (to[0] - out[i][0], to[1] - out[i][1])
        out[i] = list(to)
        out[h] = [out[h][0] + d[0], out[h][1] + d[1]]
    return out
