"""The tempo line written into a MIDI file together with the notes (the line itself: notes/tempo.py).

Keep timing (user 2026-10-21, per part): the part's tempo is the drawn line, but its notes keep the real time they
have at the tempo heard just before the part, so they move in ticks. Exact (user's rule: tick and microsecond
perfect): every note start / end (and CC message) inside the part is an anchor; between two anchors the file gets
as many ticks as the drawn tempo needs for that time, and one or two Domino-safe tempos adding up to exactly that
time. After the part everything sits that many ticks earlier / later at the same real time. Catch-ups never move
notes.

Bar compensation (tempo "bars", default on): a bar that a Keep timing part made an odd number of ticks long gets
the last gap it has there nudged a few ticks (the tempo there a hair faster / slower, the time the same) so a time
signature fits it: top 1-255, bottom a power of two up to 128 (Domino refuses finer: measured 2026-10-21). Players
ignore time signatures; they only put the bar lines of MIDI programs on the bars heard.

Warnings for the export message: notes starting inside a jump (they play off time), Hz basses where the tempo
really heard isn't the project's BPM (their tone is worked out from it)."""

import bisect
import math
from collections import namedtuple

import numpy as np

from files import speed
from files.midi_scan import MOST_TICK
from notes.meter import EPS as METER_EPS, bar_at as meter_bar_at, bar_start as meter_bar_start, \
    parts as meter_parts, sigs_of, where as meter_where
from notes.tempo import (CATCH_STEPS_MOST, CATCH_TICKS_MOST, EVERY, _put_many, base_us, beat_tick, typed_bpms, step_of,
                         file_segments, has_tempo, keep_heard, known_key, layout, segs_end, tempo_key)
from notes.tempo_ramp import Ramp, fixed_ramp
from notes.tempo_safe import (PAIR_REACH, SAFE_REACH, _fit_blocks, _fit_exact, _flat_pair, _runs, domino_safe,
                              fit_block_runs, flat_pair_runs)

MAX_US = 0xFFFFFF  # the slowest tempo a file holds (us per beat)
PAIR_CACHE = 4096  # longest gap (ticks) whose tempo pair is remembered


def _cut(segs, lo, hi, starts=None):
    """segs cut to ticks lo..hi (in order, not overlapping); starts: their start ticks, for a quick start."""
    out = []
    first = max(0, bisect.bisect_right(starts, lo) - 1) if starts is not None else 0
    for k in range(first, len(segs)):
        a, b, u = segs[k]
        if a >= hi:
            break
        x, y = max(a, lo), min(b, hi)
        if y > x:
            out.append((x, y, u if isinstance(u, int) else u[x - a:y - a]))
    return out


def _per_tick(segs, lo, hi, starts=None):
    """Tempo on every tick lo..hi (int64 array); starts as _cut's."""
    out = np.empty(hi - lo, np.int64)
    for a, b, u in _cut(segs, lo, hi, starts):
        out[a - lo:b - lo] = u
    return out


def bar_lengths(ppq):
    """Every bar length in ticks a time signature can give (top 1-255, bottom 1-128)."""
    out = set()
    for k in range(8):
        d = 2 ** k
        if 4 * ppq % d == 0:
            out.update(range(4 * ppq // d, 255 * 4 * ppq // d + 1, 4 * ppq // d))
    return np.array(sorted(out), np.int64)


def file_sigs(tempo, ppq):
    """Time signatures as file rows: [(tick, top, bottom power)]."""
    return [(round(b * ppq), top, bottom.bit_length() - 1) for b, top, bottom in sigs_of(tempo)]


def file_keys(tempo, ppq):
    """Key signatures as file rows: [(tick, sharps, minor)], each on its bar's first tick."""
    sigs, out = sigs_of(tempo), {}
    starts = [s[0] for s in sigs]
    for b, sf, mi in (tempo or {}).get("keysigs") or ():
        out[round(meter_bar_at(sigs, starts, b) * ppq)] = (sf, mi)  # two in one bar: the last wins
    return [(t, *k) for t, k in sorted(out.items())]


def bar_line(sigs, tick, ppq, after=False):
    """Bar line at or before tick (after: at or after it), by the time signatures in sigs."""
    table = getattr(sigs, "arr", None)
    if table is not None and len(table) > 64:  # big table: binary search on the sorted rows
        a = table[np.lexsort((table[:, 2], table[:, 1], table[:, 0]))]
        i = max(0, int(np.searchsorted(a[:, 0], tick, "right")) - 1)
        at, top, power = (int(x) for x in a[i])
        unit = max(1, top * 4 * ppq // 2 ** power)
        line = at + (tick - at) // unit * unit
        if after and line < tick:
            line += unit
            if i + 1 < len(a):
                line = min(line, int(a[i + 1, 0]))
        return line
    sigs = sorted(sigs)
    i = max(0, [s[0] <= tick for s in sigs].count(True) - 1)
    at, top, power = sigs[i]
    unit = max(1, top * 4 * ppq // 2 ** power)
    line = at + (tick - at) // unit * unit
    if after and line < tick:
        line += unit
        if i + 1 < len(sigs):
            line = min(line, sigs[i + 1][0])
    return line


KEEP_TICKS_MOST = 1 << 24  # longer parts go by runs, not per tick (2^30 would need ~8 GB); user chose 2^24 on
# 2026-11-26
BARS_MOST = 1 << 26  # bars fitted at most; past this, bar lines are written unfitted (2^26 bars ~32 s, ~6 GB at worst;
# user set 2^26 on 2026-11-27)
# the export reports this as "bars_cut"


def bars_fit(tempo, ppq, upto):
    """Whether Fit bar lines is on (tempo "bars")."""
    return bool(tempo.get("bars", True))


def bars_upto(tempo, ppq, upto):
    """Tick the fitted bars reach: upto, or bar BARS_MOST's line if that comes first."""
    sigs = sigs_of(tempo)
    if meter_where(sigs, upto / ppq)[0] < BARS_MOST:
        return upto
    return round(meter_bar_start(sigs, BARS_MOST) * ppq)


def bar_ticks(tempo, ppq, upto, start=0):
    """Bar line ticks from 0 to past upto, from the time signatures (start: a few bars before it); at least two."""
    sigs = sigs_of(tempo)
    longest = max(s[1] * 4 / s[2] for s in sigs)
    lines = np.rint(_bar_beats(sigs, max(0.0, start / ppq - 2 * longest - 1), upto / ppq + 2 * longest + 1)
                    * ppq).astype(np.int64)  # same as rounding each line on its own
    if len(lines) < 2:
        lines = np.append(lines, lines[-1] + 1)
    step = np.diff(lines)
    if (step >= 0).all():  # already in order: only drop repeats
        return lines[np.concatenate([[True], step > 0])]
    return np.unique(lines)


def _bar_beats(sigs, lo, hi):
    """Beats of meter.bar_lines(sigs, lo, hi) as one float64 array, built at once."""
    out = []
    for start, n, first, end in meter_parts(sigs):
        if end < lo or start > hi:
            continue
        k = max(0, math.floor((lo - start) / n))
        if k == 0:
            if start <= hi and start < end - METER_EPS and start >= lo - METER_EPS:
                out.append(np.array([start], np.float64))
            k = 1
        reach = (min(hi, end) - start) / n  # the last bar line it can reach
        if reach + 2 < k:
            continue
        b = start + np.arange(k, math.floor(reach) + 3, dtype=np.int64).astype(np.float64) * n
        stop = np.flatnonzero((b > hi) | (b >= end - METER_EPS))  # stops at the signature's end or past hi
        b = b[:stop[0]] if len(stop) else b
        out.append(b[b >= lo - METER_EPS])
    return np.concatenate(out) if out else np.zeros(0, np.float64)


def signature(length, ppq, prefer=None):
    """(top, bottom power) for a bar of length ticks, or None; prefer: note value tried first."""
    for k in ((prefer,) if prefer is not None else ()) + (2, 3, 4, 5, 6, 7, 1, 0):
        d = 2 ** k
        if 4 * ppq % d:
            continue
        unit = 4 * ppq // d
        if length % unit == 0 and 1 <= length // unit <= 255:
            return length // unit, k
    return None


def _least(total):
    """Fewest file ticks a gap of total us (ticks x us) can take: each at most MAX_US; two if one tick isn't
    Domino-safe."""
    least = np.maximum(1, -(-total // MAX_US))
    return np.where((least == 1) & ~domino_safe(np.clip(total, 1, MAX_US)) & (total >= 2), 2, least)


class _Pairs:
    """Gap tempos remembered by (ticks, time)."""

    def __init__(self):
        self.known = {}

    def get(self, k, total):
        key = (k, total)
        got = self.known.get(key)
        if got is None:
            got = _flat_pair(k, total)
            if got is None:
                got = _fit_exact(np.full(k, total / k), total)
            if k <= PAIR_CACHE and len(self.known) < 65536:
                self.known[key] = got
        return got


class Rows:
    """Tempo events / time signatures as one int64 table that acts like a list of tuples; .arr = the raw table."""
    __slots__ = ("arr",)

    def __init__(self, arr, w=2):
        a = np.asarray(arr, np.int64)
        self.arr = a if a.ndim == 2 else a.reshape(-1, w)

    def __len__(self):
        return len(self.arr)

    def __bool__(self):
        return len(self.arr) > 0

    def __getitem__(self, i):
        if isinstance(i, slice):
            return Rows(self.arr[i])
        return tuple(self.arr[i].tolist())

    def __iter__(self):
        for s in range(0, len(self.arr), 1 << 16):
            yield from map(tuple, self.arr[s:s + (1 << 16)].tolist())

    def __eq__(self, other):
        if isinstance(other, Rows):
            return self.arr.shape == other.arr.shape and bool(np.array_equal(self.arr, other.arr))
        try:
            return len(other) == len(self) and all(tuple(x) == y for x, y in zip(other, self))
        except TypeError:
            return NotImplemented

    __hash__ = None

    def __add__(self, other):
        return list(self) + list(other)

    def __radd__(self, other):
        return list(other) + list(self)

    def __repr__(self):
        return f"Rows({self.arr.tolist()!r})" if len(self) <= 16 else f"Rows(<{len(self):,} rows>)"


def rows_where(rows, above=None, upto=None):
    """Rows with tick > above and <= upto (None = no limit); same kind in, same kind out."""
    table = getattr(rows, "arr", None)
    if table is not None:
        t = table[:, 0]
        keep = np.ones(len(t), bool)
        if above is not None:
            keep &= t > above
        if upto is not None:
            keep &= t <= upto
        return Rows(table[keep])
    return [r for r in rows if (above is None or r[0] > above) and (upto is None or r[0] <= upto)]


def _seg_events(segs):
    """Pieces (a, b, us) as Rows of (tick, value) changes, repeats dropped."""
    arr = getattr(segs, "arr", None)  # tempo.Segs keeps its arrays: use them directly
    if arr is not None and len(segs) > 64:
        t, v = arr
        keep = np.concatenate([[True], v[1:] != v[:-1]])
        return Rows(np.column_stack([t[keep], v[keep]]))
    ticks, vals = [], []
    for a, b, u in segs:
        if isinstance(u, tuple):
            ticks.append(u[0])
            vals.append(u[1])
        elif isinstance(u, (int, np.integer)):
            ticks.append(np.array([a], np.int64))
            vals.append(np.array([u], np.int64))
        elif isinstance(u, Ramp):  # Ramp's changes, moved to the piece's place.
            t, v = u.changes()
            ticks.append(t + (a - u.a))
            vals.append(v)
        else:
            ticks.append(np.arange(a, b, dtype=np.int64))
            vals.append(np.asarray(u, np.int64))
    if not ticks:
        return []
    # counted first, then written into a table of that size (memory)
    def kept():
        prev = None
        for x, y in zip(ticks, vals):
            for s in range(0, len(y), EVENTS_PIECE):
                v = y[s:s + EVENTS_PIECE]
                if not len(v):
                    continue
                keep = np.empty(len(v), bool)
                keep[0] = prev is None or v[0] != prev
                keep[1:] = v[1:] != v[:-1]
                prev = int(v[-1])
                yield x[s:s + EVENTS_PIECE], v, keep

    size = sum(int(keep.sum()) for _, _, keep in kept())
    out = np.empty((size, 2), np.int64)
    w = 0
    for x, v, keep in kept():
        n = int(keep.sum())
        out[w:w + n, 0] = x[keep]
        out[w:w + n, 1] = v[keep]
        w += n
    return Rows(out)


EVENTS_PIECE = 1 << 20


def _quick_pairs(k, total):
    """Every gap's flat tempo pair at once: (ok mask, a, b, ticks of a); not ok = _flat_pair."""
    k, total = np.asarray(k, np.int64), np.asarray(total, np.int64)
    a = total // np.maximum(k, 1)
    exact = total % np.maximum(k, 1) == 0
    b = np.where(exact, a, a + 1)
    ka = np.where(exact, k, k * b - total)
    ok = (k >= 1) & (a >= 1) & (b <= MAX_US) & (_least(total) <= k) & (k <= total)
    ok &= domino_safe(np.clip(a, 1, MAX_US)) & domino_safe(np.clip(b, 1, MAX_US))
    return ok, a, b, ka


class _RunBuf:
    """A Keep timing part's file tempo as runs (ticks, us), not one value per tick."""


    # pieces are kept in the order added, so runs() only joins them: numbering and sorting them back took far more
    # memory

    def __init__(self, size=0):
        self.lens, self.vals = [], []  # add's runs waiting, as Python lists
        self.pend, self.waiting = [], 0  # gaps waiting from add_array
        self.chunks = []  # finished (lens, vals) pieces, in order

    def _lists(self):
        if self.lens:
            self.chunks.append((np.array(self.lens, np.int64), np.array(self.vals, np.int64)))
            self.lens, self.vals = [], []

    def add(self, length, value):
        if length > 0:
            if self.pend:
                self.flush()
            self.lens.append(length)
            self.vals.append(value)

    def add_runs(self, lens, vals):
        """Add runs already made (gap_plan's) as one piece, in order."""
        if self.pend:
            self.flush()
        self._lists()
        self.chunks.append((lens, vals))

    def add_array(self, got):
        """One gap's per-tick values, to be made into runs (each gap its own)."""
        self._lists()
        self.pend.append(got)
        self.waiting += len(got)
        if self.waiting > 1 << 20:  # flush once over 1 M waiting values
            self.flush()

    def flush(self):
        """Turn the waiting gaps into runs, cut at value changes and gap starts."""
        sizes = np.array([len(g) for g in self.pend], np.int64)
        got = np.concatenate(self.pend) if len(self.pend) > 1 else np.asarray(self.pend[0], np.int64)
        cut = np.empty(len(got), bool)
        cut[0] = True
        cut[1:] = got[1:] != got[:-1]
        cut[np.cumsum(sizes[:-1])] = True
        starts = np.flatnonzero(cut)
        self.chunks.append((np.diff(np.append(starts, len(got))), got[starts].astype(np.int64)))
        self.pend, self.waiting = [], 0

    def runs(self):
        """(lens, vals) of every run in order; empties the buffer."""
        if self.pend:
            self.flush()
        self._lists()
        chunks, self.chunks = self.chunks, []
        if not chunks:
            z = np.zeros(0, np.int64)
            return z, z.copy()
        if len(chunks) == 1:
            return np.asarray(chunks[0][0], np.int64), np.asarray(chunks[0][1], np.int64)
        size = sum(len(c[0]) for c in chunks)
        lens, vals = np.empty(size, np.int64), np.empty(size, np.int64)
        at = 0
        chunks.reverse()
        while chunks:  # each piece freed once copied (memory)
            ln, v = chunks.pop()
            lens[at:at + len(ln)] = ln
            vals[at:at + len(v)] = v
            at += len(ln)
        return lens, vals


def _spans_off(segs, keeps, start_u):
    """Lo / hi tick arrays where the heard tempo isn't start_u."""
    lo, hi = [], []
    for a, b, u in segs:
        inside = [(max(a, ka), min(b, ke), ku if isinstance(ku, int) else ku[max(a, ka) - ka:min(b, ke) - ka])
                  for ka, ke, ku in keeps if min(b, ke) > max(a, ka)]
        pieces, at = [], a
        for x, y, ku in inside:
            if x > at:
                pieces.append((at, x, u if isinstance(u, int) else u[at - a:x - a]))
            pieces.append((x, y, ku))
            at = y
        if b > at:
            pieces.append((at, b, u if isinstance(u, int) else u[at - a:b - a]))
        for x, y, v in pieces:
            if isinstance(v, (int, np.integer)):
                if v != start_u:
                    lo.append(x)
                    hi.append(y)
            elif isinstance(v, Ramp):  # a Ramp: steps, touching ones joined
                for s, e, w in v.steps():
                    off = w != start_u
                    edge = np.concatenate([[False], off, [False]])
                    ch = np.flatnonzero(edge[1:] != edge[:-1])
                    lo += (s[ch[0::2]] + (x - v.a)).tolist()
                    hi += (e[ch[1::2] - 1] + (x - v.a)).tolist()
            else:
                off = np.concatenate([[False], np.asarray(v) != start_u, [False]])
                edges = np.flatnonzero(off[1:] != off[:-1])
                lo += (x + edges[0::2]).tolist()
                hi += (x + edges[1::2]).tolist()
    return np.array(lo, np.int64), np.array(hi, np.int64)


def heard_segs(events, end):
    """Tempo changes [(tick, us)] -> [(a, b, us)] up to end (120 BPM before the first)."""
    out, at, u = [], 0, 500000
    for t, v in events:
        if t > at:
            out.append((at, min(t, end), u))
        at, u = max(at, t), int(v)
        if at >= end:
            break
    if at < end:
        out.append((at, end, u))
    return [s for s in out if s[1] > s[0]]


class FileTempo:
    """A loaded MIDI's tempo read once for all its Keep timing parts; answers remembered."""

    def __init__(self, heard, lay):
        self.lay = lay
        self.full = heard_segs(heard, 1 << 62)  # full tempo; each part cuts it at its end
        self.xs = [x for x, _, _ in self.full]
        self.ys = [y for _, y, _ in self.full]
        self.after = {}  # piece end -> first piece without its own line there
        for k, (_, _, e, _) in enumerate(lay["keeps"]):
            if not lay["own_line"][k]:
                self.after.setdefault(e, k)
        self.known = {}

    def part(self, n, end):
        # earlier pieces first, oldest first (no deep recursion)
        chain, seen, key = [], set(), (n, end)
        while key not in self.known and key not in seen:
            chain.append(key)
            seen.add(key)
            prev = self.after.get(self.lay["keeps"][key[0]][1])
            if prev is None:
                break
            key = (prev, self.lay["keeps"][key[0]][1])
        for k in reversed(chain):
            self.known[k] = self._part(*k)
        return self.known[(n, end)]

    def _part(self, n, end):
        a, before = self.lay["keeps"][n][1], self.lay["keeps"][n][3]
        prev = self.after.get(a)
        if prev is not None:  # after another piece: the tempo that one ends on
            got = self.part(prev, a)
            before = got[-1][2] if got else before
        i = bisect.bisect_right(self.ys, a)  # first file piece ending after a
        j = bisect.bisect_left(self.xs, end)  # pieces starting before end
        segs = [(max(x, a), min(y, end), u) for x, y, u in self.full[i:j]]
        if a > 0 and segs:
            x0 = self.full[i][0]
            if x0 < a and int(before) != segs[0][2]:  # piece starts mid-tempo: the tempo heard before counts, not the
            # file's
                segs[0] = (segs[0][0], segs[0][1], int(before))
        return segs


def loaded_part(heard, lay, n, end, known=None):
    """Keep timing piece n heard at the file's tempo up to end, starting at the tempo heard just before it if the line
    there was changed, unless a file change is right on its start (user 2026-10-26); known: a FileTempo to reuse."""
    return (known or FileTempo(heard, lay)).part(n, end)


def sorted_union(parts):
    """np.unique of joined int64 arrays, sorting only when needed."""
    x = np.concatenate(parts) if len(parts) > 1 else np.asarray(parts[0], np.int64)
    if len(x) < 2 or bool(np.all(x[1:] > x[:-1])):
        return x
    x = np.sort(x)
    return x[np.concatenate([[True], x[1:] != x[:-1]])]


def _member(x, s):
    """np.isin for a sorted s."""
    if not len(s):
        return np.zeros(len(x), bool)
    at = np.minimum(np.searchsorted(s, x), len(s) - 1)
    return s[at] == x


def keep_gaps(tempo, base, ppq, beats, ticks, bars=None, loose=None, heard=None, made=None):
    """Keep timing gaps between anchors. Returns (lay, segs, bad, keeps, gaps, dense, gave, times). ticks: anchors
    (int64 array). loose: CC ticks, anchors only where they have room (user decided 2026-10-23). heard: loaded MIDI's
    tempo [(tick, us)]; its notes keep their file time (user decided 2026-10-24). made: dict for "bars". dense: beats
    where two notes are under a tick apart; gave: loose anchors dropped; times: heard time per part."""
    lay = layout(tempo, base, ppq)
    ts = sorted_union([ticks])
    if loose is None:
        loose = np.zeros(0, np.int64)
    else:  # same as np.setdiff1d(loose, ticks)
        loose = sorted_union([np.asarray(loose, np.int64)])
        at = np.searchsorted(ts, loose)
        loose = loose[(at >= len(ts)) | (ts[np.minimum(at, len(ts) - 1)] != loose)] if len(ts) else loose
    # latest tick of both, without joining the arrays (memory)
    tops = [int(x.max()) for x in (np.asarray(ticks), loose) if len(x)]
    segs, bad = file_segments(tempo, base, ppq, max(tops) + 1 if tops else 0)
    last_tick = max(tops) if tops else 0
    # a part running to the song's end stops at the last note
    keeps = [(n, a, last_tick if e is None else e) for n, (_, a, e, _) in enumerate(lay["keeps"])]
    own = [lay["own_line"][n] for n, a, e in keeps if e > a]  # a part's own heard line always wins
    known = None if heard is None else FileTempo(heard, lay)
    files = [None if heard is None else known.part(n, e) for n, a, e in keeps if e > a]
    # long parts: heard tempo as runs
    keeps = [(a, e, _heard_long(lay, n, a, e) if e - a > KEEP_TICKS_MOST else keep_heard(lay, n, a, e))
             for n, a, e in keeps if e > a]
    fit_bars = bars_fit(tempo, ppq, max([last_tick] + [e for _, e, _ in keeps]))
    if fit_bars and bars is None:  # bar lines by the time signatures (fitting works inside each one: user), only as far
        # as the Keep timing parts reach: a far note on a huge-tick song made 16 M bar lines for nothing
        if keeps:
            bars = bar_ticks(tempo, ppq, bars_upto(tempo, ppq, max(e for _, e, _ in keeps)))
            if made is not None:  # so file_plan can reuse the bar lines
                made["bars"] = bars
        else:
            fit_bars = False
    # Gaps between anchors, one list per part: (first tick, end tick, time, file ticks).
    gaps, dense, gave, times = [], [], [], []
    starts = [s[0] for s in segs]
    # sorted once; each part takes its slice (not a scan of every note)
    bs = (bars if len(bars) < 2 or bool((bars[1:] >= bars[:-1]).all()) else np.sort(bars)) if fit_bars else None
    ls = np.sort(loose)
    fast = speed.loops()  # compiled loop does the part in one call
    if fast is not None:
        ts_c = np.ascontiguousarray(ts, np.int64)
        bs_c = np.ascontiguousarray(bs, np.int64) if fit_bars else np.zeros(0, np.int64)
        none = np.zeros(0, np.int64)
    for (a, e, u), mine, part in zip(keeps, own, files):
        if e - a > KEEP_TICKS_MOST:  # huge parts by runs (_keep_long)
            gap, heard_t, d_, g_ = _keep_long(a, e, u, mine, part, segs, starts, ts, bs if fit_bars else None, ls)
            gaps.append(gap)
            times.append(heard_t)
            dense += (np.asarray(d_, np.int64) / ppq).tolist()
            gave += (np.asarray(g_, np.int64) / ppq).tolist()
            continue
        drawn = _per_tick(segs, a, e, starts)
        was = None if part is None else np.concatenate([[0], np.cumsum(_per_tick(part, a, e))])
        if mine:  # a part's own heard line beats the file's tempo, even flat
            was = None if isinstance(u, int) else np.concatenate([[0], np.cumsum(u)])
        lo = ls[np.searchsorted(ls, a, "right"):np.searchsorted(ls, e, "left")]
        if fast is not None and not len(lo):
            n, total, k, close_at = fast.gap_ticks(a, e, ts_c, bs_c, drawn, none if was is None else was,
                                                   int(u) if was is None else 0, MAX_US)
            dense += (close_at / ppq).tolist()
            gaps.append([n, total, k, drawn])
            times.append(was if was is not None else int(u))
            continue
        near = ts[np.searchsorted(ts, a, "left"):np.searchsorted(ts, e, "right")]  # anchors from a to e, inclusive
        inside = near[(near > a) & (near < e)]
        marks = [np.array([a, e], np.int64), inside]
        if fit_bars:
            marks.append(bs[np.searchsorted(bs, a, "right"):np.searchsorted(bs, e, "left")])
        sums =np.concatenate([[0], np.cumsum(drawn, dtype=np.float64)])
        while True:
            n = sorted_union(marks + [lo])
            d = np.diff(n)
            total = d * u if was is None else was[n[1:] - a] - was[n[:-1] - a]
            exact = total / ((sums[n[1:] - a] - sums[n[:-1] - a]) / d)  # file ticks each gap needs
            note = _member(n, near)  # notes near n (inside a..e)
            real = note | _member(n, lo)
            close = real[:-1] & real[1:] & (exact < 1)  # two notes under a tick apart
            if not len(lo):
                break
            # a loose anchor too close gives way, the later first
            j = np.flatnonzero(close)
            drop = np.where(~note[j + 1], n[j + 1], np.where(~note[j], n[j], -1))
            drop = drop[drop >= 0]
            if not len(drop):
                break
            lo = np.setdiff1d(lo, drop)
            gave += (np.unique(drop) / ppq).tolist()
        dense += (n[:-1][close & note[:-1] & note[1:]] / ppq).tolist()
        # rounded on a running total so the average tempo holds
        k = np.diff(np.concatenate([[0], np.rint(np.cumsum(exact))])).astype(np.int64)
        k = np.clip(k, _least(total), total)
        gaps.append([n, total, k, drawn])
        times.append(was if was is not None else int(u))
    return lay, segs, bad, keeps, gaps, dense, sorted(gave), times


RunSet = namedtuple("RunSet", "s e u")  # Long Keep timing tempo as runs: starts, ends, us arrays.


def _heard_long(lay, n, a, e):
    """One heard tempo number, or a Ramp of runs, for a part past KEEP_TICKS_MOST."""
    segs = lay["keep_segs"](n, a, e)
    if len(segs) == 1 and isinstance(segs[0][2], int):
        return segs[0][2]
    s, _, u = _runs_arrays(segs)
    return fixed_ramp(a, e, (s - a).tolist(), u.tolist())


def _prefix(runs, x, exact):
    """Ticks x us from the runs' first tick up to each tick x; exact int64 (OverflowError if too big) or float64."""
    s, t, u = runs
    w = (t - s) * u if exact else (t - s).astype(np.float64) * u
    if exact and len(u) and (int(t[-1]) - int(s[0])) * int(u.max()) >= 1 << 62:
        raise OverflowError
    cum = np.concatenate([[0], np.cumsum(w)])
    x = np.asarray(x, np.int64)
    i = np.clip(np.searchsorted(s, x, "right") - 1, 0, len(s) - 1)
    return cum[i] + (x - s[i]) * (u[i] if exact else u[i].astype(np.float64))


def _keep_long(a, e, u, mine, part, segs, seg_starts, ts, bs, ls):
    """keep_gaps by runs for a part past KEEP_TICKS_MOST: (gap [n, total, k, drawn], heard us or RunSet, dense ticks,
    gave ticks)."""
    drawn = RunSet(*_runs_arrays(_cut(segs, a, e, seg_starts)))
    src = u if mine or part is None else _cut(part, a, e)
    heard = None if isinstance(src, int) else RunSet(*_runs_arrays([(a, e, src)] if isinstance(src, Ramp) else src))
    try:
        if heard is None:
            if (e - a) * int(u) >= 1 << 62:
                raise OverflowError
        else:
            _prefix(heard, [a], True)
    except OverflowError:
        from files.midi_read import MidiError
        raise MidiError("load.keep_too_long", ticks=f"{e - a:,}", most=f"{KEEP_TICKS_MOST:,}") from None
    near = ts[np.searchsorted(ts, a, "left"):np.searchsorted(ts, e, "right")]
    inside = near[np.searchsorted(near, a, "right"):np.searchsorted(near, e, "left")]
    marks = [np.array([a, e], np.int64), inside]
    if bs is not None:
        marks.append(bs[np.searchsorted(bs, a, "right"):np.searchsorted(bs, e, "left")])
    lo = ls[np.searchsorted(ls, a, "right"):np.searchsorted(ls, e, "left")]
    gave = []
    # Gaps in pieces of KEEP_PIECE; the running total carries from piece to piece.
    hp = None if heard is None else _prefix_sums(heard, True)
    dp = _prefix_sums(drawn, False)

    def piece(c0, c1, lo):
        """Gaps c0..c1 of n: (heard us, file ticks needed, on a note?, too close?)."""
        x = n[c0:c1 + 1]
        d = np.diff(x)
        total = d * int(u) if hp is None else np.diff(_prefix_at(hp, x))
        exact = total / (np.diff(_prefix_at(dp, x)) / d)
        note = _member(x, near)
        real = note | _member(x, lo) if len(lo) else note
        return total, exact, note, real[:-1] & real[1:] & (exact < 1)

    while True:
        n = sorted_union(marks + [lo])
        g = len(n) - 1
        if not len(lo):
            break
        drops = []
        for c0 in range(0, g, KEEP_PIECE):  # a close loose tick gives way (the later one first)
            _, _, note, close = piece(c0, min(g, c0 + KEEP_PIECE), lo)
            j = np.flatnonzero(close)
            if len(j):
                x = n[c0:]
                drop = np.where(~note[j + 1], x[j + 1], np.where(~note[j], x[j], -1))
                drops.append(drop[drop >= 0])
        drop = np.concatenate(drops) if drops else np.zeros(0, np.int64)
        if not len(drop):
            break
        lo = np.setdiff1d(lo, drop)
        gave += np.unique(drop).tolist()
    # rounded on a running total, so the average tempo stays the drawn one
    total_all, k = np.empty(g, np.int64), np.empty(g, np.int64)
    dense, carry = [], 0.0
    for c0 in range(0, g, KEEP_PIECE):
        c1 = min(g, c0 + KEEP_PIECE)
        total, exact, note, close = piece(c0, c1, lo)
        dense += n[c0:c1][close & note[:-1] & note[1:]].tolist()
        run = np.cumsum(np.concatenate([[carry], exact]))
        carry = run[-1]
        kc = np.diff(np.rint(run)).astype(np.int64)
        k[c0:c1] = np.clip(kc, _least(total), total)
        total_all[c0:c1] = total
    return [n, total_all, k, drawn], (int(u) if heard is None else heard), dense, gave


KEEP_PIECE = 1 << 20  # gaps _keep_long works on at once


def _prefix_sums(runs, exact):
    """_prefix's sums over the runs, made once for many reads (_prefix_at)."""
    s, t, u = runs
    w = (t - s) * u if exact else (t - s).astype(np.float64) * u
    if exact and len(u) and (int(t[-1]) - int(s[0])) * int(u.max()) >= 1 << 62:
        raise OverflowError
    return s, u if exact else u.astype(np.float64), np.concatenate([[0], np.cumsum(w)])


def _prefix_at(sums, x):
    """Same numbers as _prefix(runs, x, exact), from the sums of _prefix_sums."""
    s, u, cum = sums
    x = np.asarray(x, np.int64)
    i = np.clip(np.searchsorted(s, x, "right") - 1, 0, len(s) - 1)
    return cum[i] + (x - s[i]) * u[i]


FILE_TICKS_MOST = 1 << 27  # Past this many file ticks a short part goes by runs (the per-tick lists would be ~1 GB
# each).


def _file_huge(a, n, k, total, drawn, every):
    """True when a short Keep timing part has too many file ticks for the per-tick ways (steady gaps done by their two
    values don't count); below that the per-tick ways stay, and the runs way may pick other values."""
    if not len(k) or (int(k.max()) <= FILE_TICKS_MOST and int(k.sum()) // every <= FILE_TICKS_MOST):
        return False
    changes = np.flatnonzero(drawn[1:] != drawn[:-1]) + 1 + a
    curved = (k > every) & (np.searchsorted(changes, n[:-1], "right") < np.searchsorted(changes, n[1:], "left"))
    if int((k[curved] // every).sum()) > FILE_TICKS_MOST:
        return True
    big = k > FILE_TICKS_MOST
    return bool(big.any()) and not bool((_quick_pairs(k[big], total[big])[0] & ~curved[big]).all())


def _long_gaps(buf, n, total, k, drawn, every):
    """Fit a part's gaps past KEEP_TICKS_MOST by runs (buf gets the runs; k may change a tick); True if its curve steps
    got longer."""
    s, _, du = drawn
    # gaps in pieces: curved flags first, then the fit in order
    g = len(k)
    curved_all = np.empty(g, np.uint8)
    steps = 0
    for c0 in range(0, g, GAPS_PIECE):
        c1 = min(g, c0 + GAPS_PIECE)
        cv = ((np.searchsorted(s, n[c0 + 1:c1 + 1] - 1, "right") > np.searchsorted(s, n[c0:c1], "right"))
              & (k[c0:c1] > every))
        curved_all[c0:c1] = cv
        steps += int((-(-k[c0:c1][cv] // every)).sum())
    # steps longer past CATCH_STEPS_MOST (user 2026-11-26: one value per step, not per tick)
    ev = every if steps <= CATCH_STEPS_MOST else every * -(-steps // CATCH_STEPS_MOST)
    # compiled loop takes runs of flat gaps; curved gaps stay in Python
    fast = getattr(speed.loops(), "flat_gaps", None)
    if fast is not None and (k.dtype != np.int64 or not k.flags.c_contiguous):
        fast = None  # k is changed in place, so no copy
    last = None
    for c0 in range(0, g, GAPS_PIECE):
        last = _long_piece(buf, n, total, k, du, s, every, ev, curved_all, c0, min(g, c0 + GAPS_PIECE), fast, last)
    return ev != every


GAPS_PIECE = 1 << 20  # _long_gaps' gaps worked on at once


def _long_piece(buf, n, total, k, du, s, every, ev, curved_all, c0, c1, fast, last):
    """_long_gaps on gaps c0..c1 (k changed in place); last = the value the gap before ended on; returns the last
    one."""
    k_c, tot = k[c0:c1], total[c0:c1]
    least_a = _least(tot)
    if fast is not None:
        flat_u8 = curved_all[c0:c1]
        total_c, least_c = np.ascontiguousarray(tot, np.int64), np.ascontiguousarray(least_a, np.int64)
        lens_o, vals_o = np.empty(2 * len(k_c) + 2, np.int64), np.empty(2 * len(k_c) + 2, np.int64)
    curved = curved_all[c0:c1].astype(bool).tolist()
    least = least_a.tolist()
    j = -1
    while j + 1 < len(k_c):
        j += 1
        if fast is not None and not curved[j]:
            got = fast(j, -1 if last is None else last, total_c, k_c, least_c, flat_u8, PAIR_REACH, SAFE_REACH,
                       lens_o, vals_o)
            if got is not None and got[0] > j:
                j2, l2, pos = got
                if pos:
                    buf.add_runs(lens_o[:pos].copy(), vals_o[:pos].copy())
                last = None if l2 == -1 else l2
                j = j2 - 1
                continue
        kj, tj = int(k_c[j]), int(tot[j])
        if curved[j]:
            n0, n1 = int(n[c0 + j]), int(n[c0 + j + 1])
            blk = np.arange(0, kj, ev, dtype=np.int64)
            # where the drawn tempo is read; past 64 bits use Python's whole numbers (no wrap)
            if kj * (n1 - n0) < 1 << 62:
                at = n0 + (blk * (n1 - n0)) // kj
            else:
                at = np.array([n0 + b * (n1 - n0) // kj for b in blk.tolist()], np.int64)
            ideal = du[np.clip(np.searchsorted(s, at, "right") - 1, 0, len(s) - 1)].astype(np.float64)
            lens = np.diff(np.append(blk, kj))
            got = fit_block_runs(ideal, lens, tj) if len(blk) > 1 else None
            if got is not None:
                vals, (a, b, ka) = got
                m = len(vals)
                rest = kj - int(lens[:m].sum())
                tail = [(ka, a), (rest - ka, b)]
                tail = [(x, y) for x, y in tail if x > 0]
                buf.add_runs(np.concatenate([lens[:m], [x for x, _ in tail]]).astype(np.int64),
                             np.array(vals + [y for _, y in tail], np.int64))
                last = tail[-1][1] if tail else (vals[-1] if vals else last)
                continue
        pair = None
        for kk in [kj] + [kj + st * w for st in range(1, 9) for w in (1, -1)]:
            if least[j] <= kk <= tj:
                pair = flat_pair_runs(kk, tj)
                if pair is not None:
                    kj = kk
                    k_c[j] = kk
                    break
        if pair is None:  # nothing near: the nearest split (not Domino-safe)
            q, r = divmod(tj, kj)
            pair = (q, q + 1, kj - r)
        a, b, ka = pair
        if 0 < ka < kj and last is not None and a != last and b == last:
            buf.add(kj - ka, b)  # the run goes on from the gap before: one change fewer
            buf.add(ka, a)
            last = a
        else:
            buf.add(ka, a)
            buf.add(kj - ka, b)
            last = b if ka < kj else a
    return last


def dense_spots(tempo, base, ppq, beats, ticks, heard=None):
    """Beats where Keep timing notes sit under a tick apart at its tempo (user 2026-10-22: the Tempo pane shows
    them)."""
    if not has_tempo(tempo) or not any(len(p) > 5 and p[5] is True for p in tempo.get("points", ())):
        return []
    return keep_gaps(tempo, base, ppq, beats, np.asarray(ticks, np.int64).ravel(), heard=heard)[5]


def limit_spots(tempo, base, ppq, beats, ticks, heard=None, loose=None):
    """Dict of the Conductor pane's limit lists (user 2026-10-24), as file_plan's without tempo values. dense: beats
    where notes in a Keep timing part are under a tick apart; gave: loose CC messages moved a tick or less; unfit: bars
    no time signature fits; moved: bar lines written a little off."""
    out = {"dense": [], "gave": [], "unfit": [], "moved": []}
    if not has_tempo(tempo) or not any(len(p) > 5 and p[5] is True for p in tempo.get("points", ())):
        return out
    ticks = np.asarray(ticks, np.int64).ravel()
    loose = np.zeros(0, np.int64) if loose is None else np.asarray(loose, np.int64).ravel()
    # beat_tick rises with the beat: the latest beat's tick is the last one
    upto = max([int(t.max()) for t in (ticks, loose) if len(t)]
               + ([beat_tick(max(p[0] for p in tempo["points"]), ppq)] if tempo["points"] else []))
    # bar lines only as far as the Keep timing parts reach
    made = {}
    _, _, _, keeps, gaps, out["dense"], out["gave"], _ = keep_gaps(tempo, base, ppq, beats, ticks, None, loose,
                                                                   heard, made)
    if not gaps or not bars_fit(tempo, ppq, max([upto] + [e for _, e, _ in keeps])):
        return out
    bars = made.get("bars")
    if bars is None:
        bars = bar_ticks(tempo, ppq, bars_upto(tempo, ppq, max(e for _, e, _ in keeps)))
    _fit_bar_lines(gaps, keeps, bars, bar_lengths(ppq))
    zero = np.zeros(1, np.int64)
    bp_n, bp_f, offset = [zero], [zero], 0  # file ticks at the anchors, as file_plan's map
    for (a, e, _), (n, _, k, _) in zip(keeps, gaps):
        f = a + offset + np.concatenate([[0], np.cumsum(k)])
        bp_n.append(np.asarray(n, np.int64))
        bp_f.append(f.astype(np.int64))
        offset = int(f[-1]) - e
    bp_n, bp_f = np.concatenate(bp_n), np.concatenate(bp_f)
    stop = min(len(bars) - 2, int(np.searchsorted(bars, max(e for _, e, _ in keeps), "right")))
    lines = bars[:stop + 2]
    i = np.searchsorted(bp_n, lines, "right") - 1
    fl = bp_f[i] + (lines - bp_n[i])  # bar lines are anchors inside the parts, so exact
    _, moved, unfit = _written_lines(fl, bar_lengths(ppq))
    out["unfit"] = [int(lines[m]) / ppq for m in unfit]
    out["moved"] = [int(lines[m + 1]) / ppq for m in moved]
    return out


FINE_MOST = 64  # most times finer a Hz bass's gates go
FINE_TICKS = 1 << 22  # most ticks a beat for finer gates


def finer_parts(tempo, base, ppq, last):
    """[(first tick, end tick, times finer)] for Keep timing parts drawn at least as fast as the tempo heard before;
    last = the last tick a note reaches."""
    if not has_tempo(tempo) or not any(len(p) > 5 and p[5] is True for p in tempo.get("points", ())):
        return []
    segs, _ = file_segments(tempo, base, ppq, last + 1)
    out = []
    lay = layout(tempo, base, ppq)
    starts = [s[0] for s in segs]
    for n, (_, a, e, _) in enumerate(lay["keeps"]):
        e = last + 1 if e is None else e
        if e <= a:
            continue
        if min(e, segs[-1][1]) - a > KEEP_TICKS_MOST:  # a huge part: by runs
            got = _finer_long(lay, n, a, min(e, segs[-1][1]), segs, starts, ppq)
            if got > 1:
                out.append((a, e, got))
            continue
        drawn = _per_tick(segs, a, min(e, segs[-1][1]), starts)
        u = keep_heard(lay, n, a, a + len(drawn))  # the heard tempo: one, or per tick
        if len(drawn) and np.all(drawn <= u):
            times = min(int(np.max(-(-np.asarray(u) // drawn))), FINE_MOST, max(1, FINE_TICKS // ppq))
            if times > 1:
                out.append((a, e, int(times)))
    return out


def _finer_long(lay, n, a, e, segs, starts, ppq):
    """finer_parts' "times finer" for a part past KEEP_TICKS_MOST, by runs; 1 = not finer."""
    ds, _, du = _runs_arrays(_cut(segs, a, e, starts))
    h = _heard_long(lay, n, a, e)
    if isinstance(h, int):
        hs, hu = np.array([a], np.int64), np.array([h], np.int64)
    else:
        hs, _, hu = _runs_arrays([(a, e, h)])
    at = np.union1d(ds, hs)
    d = du[np.clip(np.searchsorted(ds, at, "right") - 1, 0, len(ds) - 1)]
    u = hu[np.clip(np.searchsorted(hs, at, "right") - 1, 0, len(hs) - 1)]
    if not len(at) or not np.all(d <= u):
        return 1
    return min(int(np.max(-(-u // d))), FINE_MOST, max(1, FINE_TICKS // ppq))


def file_plan(tempo, base, ppq, beats=4, ticks=(), starts=(), hz=None, loose=(), heard=None):
    """Output: events (tick, us) pairs; bad, jumps, hz, dense, gave, unfit, moved: beats of warnings; sigs: (tick, top,
    bottom power); map: Spiderweb -> file ticks; bp: anchors and file ticks, or None. Inputs: ticks (must keep time),
    loose (CC messages that may give way), starts, hz, heard (a loaded MIDI's tempo)."""
    out = {"events": [(0, round(60_000_000 / base))], "bad": [], "sigs": file_sigs(tempo, ppq),
           "keys": file_keys(tempo, ppq),
           "map": lambda t: np.asarray(t, np.int64), "bp": None, "jumps": [], "hz": [], "dense": [], "gave": [],
           "unfit": [], "moved": []}
    if not has_tempo(tempo):
        return _in_file(out)
    start_u = base_us(base)
    out["events"] = [(0, start_u)]
    out["typed"] = typed_bpms(tempo)  # Domino's items write these BPMs as typed (domino_clip.dms_bpm).
    ticks = np.asarray(ticks, np.int64).ravel()
    loose = np.asarray(loose, np.int64).ravel()
    # beat_tick rises with the beat: the latest beat's tick is the last one
    upto = max([int(t.max()) for t in (ticks, loose) if len(t)]
               + ([beat_tick(max(p[0] for p in tempo["points"]), ppq)] if tempo["points"] else []))
    # bar lines only as far as the Keep timing parts reach
    bars, made = None, {}
    lay, segs, out["bad"], keeps, gaps, out["dense"], out["gave"], times = keep_gaps(tempo, base, ppq, beats, ticks,
                                                                                    None, loose, heard, made)
    end = segs[-1][1]
    # long curved catch-ups stepped longer than their Interval (the export says so, user 2026-11-26)
    out["coarse"] = [st["line"] for st, cp in lay["worked"] if cp.get("ok") and cp.get("coarse")]
    out["coarse_keep"] = []  # Keep timing parts whose curve steps are longer than their Interval (from _long_gaps)
    every_all = tempo.get("every", EVERY)
    # each part's ramp steps by its own Interval, point[8] (user 2026-11-12)
    every_at = {a: step_of(tempo["points"][i], every_all)[0] for i, a, _, _ in lay["keeps"]}
    fit_bars = bars_fit(tempo, ppq, max([upto] + [e for _, e, _ in keeps]))
    if fit_bars and gaps:
        if keeps:  # bar lines as far as every part, up to BARS_MOST bars
            reach = max(e for _, e, _ in keeps)  # reach = the parts' end, never the last note
            cut = bars_upto(tempo, ppq, reach)
            bars = made["bars"] if "bars" in made else bar_ticks(tempo, ppq, cut)  # keep_gaps' bars, when it made them
            if cut < max(e for _, e, _ in keeps):
                out["bars_cut"] = cut / ppq
        _fit_bar_lines(gaps, keeps, bars, bar_lengths(ppq))
    # the file's tempo: plain stretches shifted, Keep timing parts from their gaps
    pairs = _Pairs()
    zero = np.zeros(1, np.int64)
    file_segs, bp_n, bp_f, clocks = [], [zero], [zero], []  # anchors kept as arrays, joined once
    offset, at = 0, 0
    seg_starts = [s[0] for s in segs]
    for (a, e, u), (n, total, k, drawn), heard_t in zip(keeps, gaps, times):
        file_segs += [(x + offset, y + offset, v) for x, y, v in _cut(segs, at, a, seg_starts)]
        buf = _RunBuf()
        pre = []
        every = every_at.get(a, every_all)
        long_part = isinstance(drawn, RunSet)
        if not long_part and _file_huge(a, n, k, total, drawn, max(1, int(every))):  # short here but huge in the file
            # (drawn far faster than heard): too big for per-tick lists, so by runs
            drawn = RunSet(*_runs_arrays(_cut(segs, a, e, seg_starts)))
            long_part = True
        if long_part:  # a part past KEEP_TICKS_MOST: by runs
            if _long_gaps(buf, n, total, k, drawn, max(1, int(every))):
                out["coarse_keep"].append(a / ppq)

        def slow(j, last, a=a, n=n, total=total, k=k, drawn=drawn, buf=buf, pre=pre, every=every):
            """Gap j's file tempo into buf, NumPy way (no compiled loop, or a gap gap_plan leaves); last = the gap
            before's end value (None = none); returns its end value."""
            if not pre:  # the part's gaps at once, on first need; k only changes at gaps already done
                changes = np.flatnonzero(drawn[1:] != drawn[:-1]) + 1 + a  # ticks where the drawn tempo changes
                curved = (k > every) & (np.searchsorted(changes, n[:-1], "right") <
                                        np.searchsorted(changes, n[1:], "left"))
                quick, qa, qb, qka = _quick_pairs(k, total)
                quick &= ~curved
                pre += [quick.tolist(), qa.tolist(), qb.tolist(), qka.tolist(), curved.tolist(),
                        _least(total).tolist()]
            quick, qa, qb, qka, curved, fewest = pre
            kj, tj = int(k[j]), int(total[j])
            if quick[j]:  # the two values round the average; as runs, never per tick
                aj, bj, kaj = qa[j], qb[j], qka[j]
                if 0 < kaj < kj and last is not None and aj != last and bj == last:
                    buf.add(kj - kaj, bj)  # the run goes on from the gap before: one change fewer
                    buf.add(kaj, aj)
                    return aj
                buf.add(kaj, aj)
                buf.add(kj - kaj, bj)
                return bj if kaj < kj else aj
            n0, n1 = int(n[j]), int(n[j + 1])
            got = None
            if curved[j]:  # a long gap over a curve: steps of `every` ticks, as drawn
                ideal = drawn[n0 - a + (np.arange(kj) * (n1 - n0)) // kj].astype(np.float64)
                got = _fit_blocks(ideal, tj, every)
            if got is None:  # no Domino-safe pair: a tick more or less (rare)
                least = fewest[j]
                for kk in [kj] + [kj + s * w for s in range(1, 9) for w in (1, -1)]:
                    if least <= kk <= tj:
                        got = pairs.get(kk, tj)
                        if got is not None:
                            kj = k[j] = kk
                            break
                if got is None:  # nothing near: the nearest split, not Domino-safe
                    got = np.full(kj, tj // kj, np.int64)
                    got[:tj - int(got.sum())] += 1
                if last is not None and got[0] != last and got[-1] == last:
                    got = got[::-1]  # reversed so the run goes on from the gap before (one change fewer)
            buf.add_array(got)
            return int(got[-1])

        loops = None if long_part else speed.loops()
        if long_part:
            pass
        elif loops is None:
            last = None
            for j in range(len(k)):
                last = slow(j, last)
        else:  # compiled gap_plan does the gaps (same numbers as the NumPy way)
            pref = np.concatenate([[0], np.cumsum(drawn[1:] != drawn[:-1], dtype=np.int64)])
            # room: 3 per gap, plus a step per curved step; a gap changing on every tick needs more, the room grows then
            curved = (k > every) & (pref[n[1:] - a - 1] - pref[n[:-1] - a] > 0)
            quick = _quick_pairs(k, total)[0] & ~curved
            room = 3 * len(k) + 16 + (int((k[curved] // every).sum()) if every > 1 else 0)
            lens_out, vals_out = np.empty(room, np.int64), np.empty(room, np.int64)
            got_out = np.empty((int(k[~quick].max()) if (~quick).any() else 0) + 9, np.int64)
            j, last = 0, -1
            while True:
                j, last, pos = loops.gap_plan(j, last, a, n, total, k, drawn, pref, int(every), MAX_US, SAFE_REACH,
                                              PAIR_REACH, lens_out, vals_out, 0, got_out)
                if pos:
                    buf.add_runs(lens_out[:pos].copy(), vals_out[:pos].copy())
                if j >= len(k):
                    break
                need = 2 if quick[j] else int(k[j]) + 10  # as gap_plan's room check
                if need > len(lens_out):
                    lens_out, vals_out = np.empty(need, np.int64), np.empty(need, np.int64)
                elif not pos:  # never happens: the NumPy way as a safety net
                    last = slow(j, None if last == -1 else last)
                    j += 1
        fa = a + offset
        lens, vals = buf.runs()
        run_at = fa + np.concatenate([[0], np.cumsum(lens)])
        file_segs.append((fa, int(run_at[-1]), (run_at[:-1], vals)))
        # a CC message that gave way goes on the file tick sounding nearest its heard time
        clocks.append([a, e, fa, heard_t, run_at, vals, None])  # clock made on first use (_clock)
        f = fa + np.concatenate([[0], np.cumsum(k)])
        bp_n.append(np.asarray(n, np.int64))
        bp_f.append(f.astype(np.int64))
        offset = int(f[-1]) - e
        at = e
    # drop the gap lists: only the map, runs and CC clocks are still needed
    gaps = n = total = k = drawn = lens = vals = f = buf = pre = slow = None  # noqa: F841
    if not keeps and not file_segs and offset == 0:
        file_segs = segs  # no Keep timing: segs as they are
    else:
        file_segs += [(x + offset, y + offset, v) for x, y, v in _cut(segs, at, end)]
    events = _seg_events(file_segs)
    file_segs = None
    for c in clocks:  # CC clock runs' values fit 4 bytes: stored as int32
        if len(c[5]) and int(c[5].max()) < 1 << 31 and int(c[5].min()) >= 0:
            c[5] = c[5].astype(np.int32)
    if events[0][0] != 0:
        events = Rows(np.concatenate([[[0, start_u]], events.arr]))
    out["events"] = events
    bp_n, bp_f = np.concatenate(bp_n), np.concatenate(bp_f)

    def _clock(c):
        """Part c's file clock: ticks x us summed up to each run's start (made on first need)."""
        if c[6] is None:
            starts, vals = c[4], c[5]
            c[6] = np.concatenate([[0], np.cumsum(np.diff(starts) * vals, dtype=np.float64)])
        return c[6]

    def to_file(t):
        # between anchors: nearest file tick to the heard time; not the earlier anchor's tick if there's room
        t = np.asarray(t, np.int64)
        i = np.searchsorted(bp_n, t, "right") - 1
        out = bp_f[i] + (t - bp_n[i])
        j = np.minimum(i + 1, len(bp_n) - 1)
        d, fd = bp_n[j] - bp_n[i], bp_f[j] - bp_f[i]
        mid = (j > i) & (t > bp_n[i]) & (d > 0) & (fd != d)
        if np.any(mid):
            # product in floats, so it never wraps past 64 bits
            share = bp_f[i] + np.rint((t - bp_n[i]).astype(np.float64) * fd / np.maximum(d, 1)).astype(np.int64)
            for c in clocks:
                a, e, fa, heard_t, starts, vals = c[:6]
                on = mid & (t > a) & (t < e)
                if not np.any(on):
                    continue
                clock = _clock(c)
                x = t[on] - a
                want = (heard_t[x] if isinstance(heard_t, np.ndarray) else _prefix(heard_t, t[on], False)
                        if isinstance(heard_t, RunSet) else x.astype(np.float64) * heard_t)
                r = np.clip(np.searchsorted(clock, want, "right") - 1, 0, len(vals) - 1)
                pos = (starts[r] - fa) + (want - clock[r]) / vals[r]  # file ticks from the part's start
                share[on] = fa + np.ceil(pos - 0.5).astype(np.int64)  # nearer tick; the earlier one on a tie
            # on the note before: a tick on, else the next anchor's tick only when no room (on it, the note-off comes
            # first)
            share = np.clip(share, bp_f[i] + np.minimum(fd, 1), bp_f[j] - (fd >= 2))
            out = np.where(mid, share, out)
        return out

    if keeps:
        # map as anchors -> file ticks (for a loaded MIDI's export too: gave-way CCs become anchors, so they land by
        # time)
        # a look-up instead of np.setdiff1d (which copies and sorts the whole map: ~1.3 GB at 16 M bars)
        if not len(loose):
            lt = loose[:0]
        elif len(bp_n) < 2 or bool((bp_n[1:] >= bp_n[:-1]).all()):
            lt = sorted_union([loose])
            lt = lt[~_member(lt, bp_n)]
        else:
            lt = np.setdiff1d(loose, bp_n)
        if len(lt):
            lf = to_file(lt)
            n_all, f_all = np.concatenate([bp_n, lt]), np.concatenate([bp_f, lf])
            order = np.argsort(n_all, kind="stable")
            out["bp"] = (n_all[order], f_all[order])
        else:
            out["bp"] = (bp_n, bp_f)
        out["map"] = to_file
        out["sigs"] = [(int(to_file(t)), top, p) for t, top, p in out["sigs"]]
        out["keys"] = [(int(to_file(t)), sf, mi) for t, sf, mi in out["keys"]]
    if fit_bars and keeps:
        out["sigs"], unfit, moved = _signatures(keeps, tempo, bars, ppq, to_file)
        out["unfit"] = [t / ppq for t in unfit]
        out["moved"] = [t / ppq for t in moved]
    # the note starts (sorted once: each catch-up takes its own slice)
    starts = np.asarray(starts, np.int64).ravel()
    if lay["worked"] and len(starts) > 1 and not bool((starts[1:] >= starts[:-1]).all()):
        starts = np.sort(starts)
    seg_starts = [s[0] for s in segs]
    for st, plan in lay["worked"]:  # notes in a jump play off time where the time so far isn't the heard time
        if not plan["ok"]:
            continue
        s0, e = beat_tick(st["from"], ppq), beat_tick(st["end"], ppq)
        on = starts[np.searchsorted(starts, s0, "right"):np.searchsorted(starts, e, "left")]
        if not len(on):
            continue
        if e - s0 > CATCH_TICKS_MOST:  # a huge catch-up: by runs, never a tick each
            pieces = _put_many(_cut(segs, s0, e, seg_starts),
                               [(max(a, s0), min(ke, e), [(max(a, s0), min(ke, e), ku if isinstance(ku, int) else
                                                           ku[max(a, s0) - a:min(ke, e) - a])])
                                for a, ke, ku in keeps if min(ke, e) > max(a, s0)])
            off = [t for t, so in zip(on.tolist(), _time_at(pieces, on)) if so != (t - s0) * st["base_u"]]
            if off:
                out["jumps"].append(min(off) / ppq)
            continue
        real = _per_tick(segs, s0, e, seg_starts)
        for a, ke, ku in keeps:
            lo, hi = max(a, s0), min(ke, e)
            if hi > lo:
                real[lo - s0:hi - s0] = ku if isinstance(ku, int) else ku[lo - a:hi - a]
        so_far = np.concatenate([[0], np.cumsum(real)])
        off = on[so_far[on - s0] != (on - s0) * st["base_u"]]
        if len(off):
            out["jumps"].append(int(off.min()) / ppq)
    if hz is not None and len(hz[0]):
        lo, hi = _spans_off(segs, keeps, start_u)
        if len(lo):
            s, e = (np.asarray(x, np.int64).ravel() for x in hz)
            i = np.searchsorted(lo, e, "left") - 1
            bad = (i >= 0) & (hi[np.maximum(i, 0)] > s)
            if bad.any():
                out["hz"] = [int(s[bad].min()) / ppq]
    return _in_file(out)


def _runs_arrays(pieces):
    """pieces (start, end, us) -> run starts, run ends, us as int64 arrays (us may be a Ramp or one per tick)"""
    s_, e_, u_ = [], [], []
    for a, b, u in pieces:
        if b <= a:
            continue
        if isinstance(u, (int, np.integer)):
            s_.append(np.array([a], np.int64))
            e_.append(np.array([b], np.int64))
            u_.append(np.array([u], np.int64))
        elif isinstance(u, Ramp):
            ra, rb, ru = u.spans()
            s_.append(ra + (a - u.a))
            e_.append(rb + (a - u.a))
            u_.append(ru)
        elif isinstance(u, tuple):
            st, v = np.asarray(u[0], np.int64), np.asarray(u[1], np.int64)
            s_.append(st)
            e_.append(np.append(st[1:], b))
            u_.append(v)
        else:
            v = np.asarray(u, np.int64)
            keep = np.ones(len(v), bool)
            keep[1:] = v[1:] != v[:-1]
            st = np.arange(a, b, dtype=np.int64)[keep]
            s_.append(st)
            e_.append(np.append(st[1:], b))
            u_.append(v[keep])
    if not s_:
        z = np.zeros(0, np.int64)
        return z, z, z
    return np.concatenate(s_), np.concatenate(e_), np.concatenate(u_)


def _time_at(pieces, ticks):
    """pieces (start, end, us), sorted ticks -> tick x us sums from the first piece's start (exact ints)"""
    s, _, u = _runs_arrays(pieces)
    s, u = s.tolist(), u.tolist()
    sums = [0]
    for i in range(len(s) - 1):
        sums.append(sums[-1] + (s[i + 1] - s[i]) * u[i])
    out = []
    for t in np.asarray(ticks, np.int64).tolist():
        i = bisect.bisect_right(s, t) - 1
        out.append(sums[i] + (t - s[i]) * u[i])
    return out


def _in_file(out):
    """events / sigs / keys past MOST_TICK dropped (one kept if all are past): a longer file reads back damaged"""
    for k in ("events", "sigs", "keys"):
        if isinstance(out[k], Rows):  # copied only when a row goes: a table of millions of events
            a = out[k].arr
            if len(a) and bool((a[:, 0] > MOST_TICK).any()):
                out[k] = Rows(a[a[:, 0] <= MOST_TICK] if (a[:, 0] <= MOST_TICK).any() else a[:1])
        else:
            out[k] = [e for e in out[k] if e[0] <= MOST_TICK] or out[k][:1]
    return out


def kept_drawn(tempo, base, ppq, end=0):
    """-> [(tick, us)] of drawn tempo in Keep timing parts (user 2026-11-05: Conductor row shows it purple)"""
    if not has_tempo(tempo):
        return []
    lay = layout(tempo, base, ppq)
    if not lay["keeps"]:
        return []
    segs = _file_segs(tempo, base, ppq, end)
    starts = [s[0] for s in segs]  # in order, so bisect finds each part's first piece
    last = segs[-1][1]
    out = []
    for _, a, e, _ in lay["keeps"]:
        e = last if e is None else e
        if e <= a:
            continue
        part, i = [], max(0, bisect.bisect_right(starts, a) - 1)
        while i < len(segs) and segs[i][0] < e:  # index walk, not a slice (a copy per part was slow)
            sa, sb, u = segs[i]
            lo, hi = max(a, sa), min(e, sb)
            if lo < hi:
                part.append((lo, hi, u if isinstance(u, int) else u[lo - sa:hi - sa]))
            i += 1
        out += _runs(part)
    return out


def _file_segs(tempo, base, ppq, end):
    """file_segments' pieces, the last few cached (heard_tempo and kept_drawn both ask)"""
    end = segs_end(tempo, ppq, end)  # ends up to the last point give the same pieces: one cache entry
    key = (tempo_key(tempo), base, ppq, end)
    got = _segs.get(key)
    if got is None:
        if len(_segs) > 4:
            _segs.clear()
        got = _segs[key] = file_segments(tempo, base, ppq, end)[0]
    return got


_segs = {}


def heard_tempo(tempo, base, ppq, end=0, heard=None):
    """-> [(tick, us)] as the MIDI file plays it; None without tempo. heard = a loaded MIDI's tempo: Keep timing parts
    without their own heard line play at it."""
    if not has_tempo(tempo):
        return None
    with known_key(tempo):  # one key for the caches below
        return _heard_tempo(tempo, base, ppq, end, heard)


def _heard_tempo(tempo, base, ppq, end, heard):
    end = segs_end(tempo, ppq, end)
    key = (tempo_key(tempo), base, ppq, end, id(heard))
    if key in _heard:  # cached until the tempo line changes (Play, each edit while playing)
        return _heard[key]
    segs = _file_segs(tempo, base, ppq, end)
    lay = layout(tempo, base, ppq)
    known = None if heard is None else FileTempo(heard, lay)
    puts = []
    for n, (_, a, e, _) in enumerate(lay["keeps"]):
        e = segs[-1][1] if e is None else e
        if heard is not None and not lay["own_line"][n]:
            puts.append((a, e, known.part(n, e)))
            continue
        puts.append((a, e, lay["keep_segs"](n, a, e)))  # its own heard line, if it has one
    segs = _put_many(segs, puts)
    if len(_heard) > 4:
        _heard.clear()
    _heard[key] = out = _runs(segs)
    return out


_heard = {}


def seconds_at(runs, ppq, ticks):
    """ticks (number or array) -> seconds from tick 0 under the tempo runs"""
    at = np.array([t for t, _ in runs], float)
    us = np.array([u for _, u in runs], float)
    sec = np.concatenate([[0.0], np.cumsum(np.diff(at) * us[:-1])]) / (ppq * 1e6)
    t = np.asarray(ticks, float)
    i = np.maximum(np.searchsorted(at, t, "right") - 1, 0)
    out = sec[i] + (t - at[i]) * us[i] / (ppq * 1e6)
    return float(out) if np.isscalar(ticks) else out


def ticks_at(runs, ppq, seconds):
    """seconds (number or array) -> ticks, not rounded (seconds_at's inverse)"""
    at = np.array([t for t, _ in runs], float)
    us = np.array([u for _, u in runs], float)
    sec = np.concatenate([[0.0], np.cumsum(np.diff(at) * us[:-1])]) / (ppq * 1e6)
    s = np.asarray(seconds, float)
    i = np.maximum(np.searchsorted(sec, s, "right") - 1, 0)
    out = at[i] + (s - sec[i]) * (ppq * 1e6) / us[i]
    return float(out) if np.isscalar(seconds) else out


NUDGE = 0.05  # share of a gap's ticks bar compensation may move (at least one tick)


def _fit_length(d, lengths):
    """d (file ticks) -> nearest bar length the time signatures write (longest repeats first; shorter on a tie)"""
    longest, base = int(lengths[-1]), 0
    if d > longest:  # one division for the longest repeats (a loop over them was slow on huge songs)
        base = (d - 1) // longest * longest
        d -= base
    i = int(np.searchsorted(lengths, d))
    if i < len(lengths) and lengths[i] == d:
        return base + int(d)
    near = [int(lengths[j]) for j in (i - 1, i) if 0 <= j < len(lengths)]
    return base + min(near, key=lambda x: (abs(x - d), x))


CARRY_MOST = 64  # bars a carry may run on before it is given up


def _written_lines(fl, lengths):
    """fl (file bar lines) -> (written lines, moved bars, unfit bars); a misfit is carried on (user 2026-10-24). The
    last line stays exact: the project's own signatures go on from there."""
    fast = getattr(speed.loops(), "written_lines", None)  # compiled twin when there is one (same lines)
    got = None if fast is None else fast(fl, lengths, CARRY_MOST)
    if got is not None:
        return got
    w = np.array(fl, np.int64)
    moved, unfit = [], []
    m, last = 0, len(fl) - 1
    while m < last:
        if _fit_length(int(fl[m + 1] - w[m]), lengths) == fl[m + 1] - w[m]:
            m += 1
            continue
        # carried bar by bar until one lands on its line, at most CARRY_MOST; only the moved bars are kept
        k, prev, chain, vals, landed = m, int(w[m]), [], [], False
        while k < last - 1 and len(chain) < CARRY_MOST:
            prev += _fit_length(int(fl[k + 1] - prev), lengths)
            vals.append(prev)
            chain.append(k)
            k += 1
            if _fit_length(int(fl[k + 1] - prev), lengths) == fl[k + 1] - prev:
                landed = True
                break
        if not landed:
            unfit.append(m)  # never settles: this bar alone, with none
            m += 1
            continue
        w[m + 1:m + 1 + len(vals)] = vals
        moved += chain
        m = k
    return w, moved, unfit


FIT_PIECE = 1 << 20  # gaps per piece of bar fitting, whole bars (memory); the carry goes on between pieces


def _fit_bar_lines(gaps, keeps, bars, lengths):
    """gaps, bars, lengths -> nudges the longest gaps of changed bars to fit a signature, a hair each (user
    2026-10-24)"""
    if not gaps:
        return
    state = [0, None]  # [carry, last bar] handed on to the next piece
    if any(len(gaps[p][0]) and len(gaps[p - 1][0]) and gaps[p][0][0] < gaps[p - 1][0][-1]
           for p in range(1, len(gaps))):  # parts out of order (never made so): one piece, sorted by bar
        return _fit_piece(gaps, [(p, 0, len(k)) for p, (_, _, k, _) in enumerate(gaps)], bars, lengths, state,
                          True)
    segs, held, until = [], 0, None  # segs: (part, first gap, end) of one piece; until: the bar line it must reach
    for p, (n, _, k, _) in enumerate(gaps):
        g, j = len(k), 0
        if until is not None:  # the bar the piece stopped in goes on into this part: its gaps join
            j = min(g, int(np.searchsorted(n[:g], until, "left")))
            if j:
                segs.append((p, 0, j))
            if j == g:
                continue
            _fit_piece(gaps, segs, bars, lengths, state)
            segs, held, until = [], 0, None
        while j < g:
            e = j + min(g - j, FIT_PIECE - held)
            held += e - j
            if held >= FIT_PIECE:  # piece runs on to the end of its last gap's bar
                m = int(np.searchsorted(bars, n[e - 1], "right")) - 1
                if m + 1 < len(bars):
                    until = int(bars[m + 1])
                    e = max(e, min(g, int(np.searchsorted(n[:g], until, "left"))))
                segs.append((p, j, e))
                j = e
                if j < g or until is None:
                    _fit_piece(gaps, segs, bars, lengths, state)
                    segs, held, until = [], 0, None
            else:
                segs.append((p, j, e))
                j = e
    if segs:
        _fit_piece(gaps, segs, bars, lengths, state)


def _fit_piece(gaps, segs, bars, lengths, state, unsorted=False):
    """one piece of _fit_bar_lines: segs (part, first gap, end) in bar order; state carried in and out"""
    # each gap's bar, then all gaps together in order (one by one in Python was slow)
    ms = np.concatenate([np.searchsorted(bars, gaps[p][0][a:b], "right") - 1 for p, a, b in segs])
    ps = np.concatenate([np.full(b - a, p, np.int64) for p, a, b in segs])
    js = np.concatenate([np.arange(a, b, dtype=np.int64) for _, a, b in segs])
    kk = np.concatenate([gaps[p][2][a:b] for p, a, b in segs]).astype(np.int64)
    tt = np.concatenate([gaps[p][1][a:b] for p, a, b in segs]).astype(np.int64)
    dk = kk - np.concatenate([np.diff(gaps[p][0][a:b + 1]) for p, a, b in segs])
    inside = ms < len(bars) - 1  # gaps past the last bar line are left as they are
    if not inside.all():
        ms, ps, js, kk, tt, dk = (x[inside] for x in (ms, ps, js, kk, tt, dk))
        if not len(ms):
            return
    if unsorted and len(ms) > 1 and not bool((ms[1:] >= ms[:-1]).all()):
        order_m = np.argsort(ms, kind="stable")
        ms, ps, js, dk, kk, tt = (x[order_m] for x in (ms, ps, js, dk, kk, tt))
    fast = getattr(speed.loops(), "fit_bars", None)  # compiled twin of the walk below (same nudges)
    st = np.array([state[0], -1 if state[1] is None else state[1]], np.int64)  # carry state as an array for it
    share = None if fast is None else fast(ms, dk, kk, tt, bars, lengths, NUDGE, MAX_US, st)
    if share is not None:
        state[0], state[1] = int(st[0]), None if st[1] == -1 else int(st[1])
        nz = np.flatnonzero(share)
        for p in np.unique(ps[nz]).tolist():
            at = nz[ps[nz] == p]
            gaps[p][2][js[at]] += share[at]  # each gap nudged once at most
        return
    cut = np.flatnonzero(np.diff(ms)) + 1
    carry, last = state
    for lo, hi in zip(np.concatenate([[0], cut]).tolist(), np.concatenate([cut, [len(ms)]]).tolist()):
        m = int(ms[lo])
        if carry and last is not None:  # bars with no gaps to nudge: the carry goes on through them
            for b in range(last + 1, m):
                need = int(bars[b + 1] - bars[b]) - carry
                carry = _fit_length(need, lengths) - need
        last = m
        true = int(bars[m + 1] - bars[m]) + int(dk[lo:hi].sum())  # the bar's length in file ticks now
        where = list(zip(ps[lo:hi].tolist(), js[lo:hi].tolist()))
        ks, tots = kk[lo:hi], tt[lo:hi]
        room = np.maximum(1, (ks * NUDGE).astype(np.int64))  # ticks each gap may give or take
        up, down = np.minimum(room, tots - ks), np.minimum(room, ks - _least(tots))
        order = np.argsort(-ks, kind="stable")

        def nudge(have):
            """have (bar length) -> delta the gaps were moved by (0 if it fits already), or None"""
            i = int(np.searchsorted(lengths, have))
            for want in sorted(lengths[max(0, i - 3):i + 3].tolist(), key=lambda x: abs(x - have)):
                delta = want - have
                if delta == 0:
                    return 0
                cap = (up if delta > 0 else down)[order]
                if cap.sum() < abs(delta):
                    continue
                share = np.zeros(len(ks), np.int64)
                # water filling over the longest gaps, each up to its room (round by round took minutes)
                left = abs(delta)
                lo_l, hi_l = 0, int(cap.max())
                while lo_l < hi_l:
                    mid = (lo_l + hi_l + 1) // 2
                    if int(np.minimum(cap, mid).sum()) <= left:
                        lo_l = mid
                    else:
                        hi_l = mid - 1
                got = np.minimum(cap, lo_l)
                rest = left - int(got.sum())
                if rest:
                    more = np.flatnonzero(cap > lo_l)[:rest]
                    got[more] += 1
                share[order] = got if delta > 0 else -got
                for o in np.flatnonzero(share).tolist():
                    p, j = where[o]
                    gaps[p][2][j] += share[o]
                return delta
            return None

        # first: nudge so the bar lands on its line (carry settles); else fit its own length and carry the rest on
        if nudge(true - carry) is not None:
            carry = 0
            continue
        moved_by = nudge(true) if carry else None
        need = true + (moved_by or 0) - carry
        carry = _fit_length(need, lengths) - need
    state[0], state[1] = carry, last


SIG_PIECE = 1 << 20  # bars handled per piece (memory)


def _signatures(keeps, tempo, bars, ppq, to_file):
    """keeps, tempo, bars, ppq, to_file -> ([(file tick, top, power)], unfit bars, bar lines written off). A bar that
    kept its length keeps its own signature (6/8 stays 6/8, not 3/4)."""
    last = max(e for _, e, _ in keeps)
    longest = int(max(bar_lengths(ppq)))
    own = file_sigs(tempo, ppq)
    starts = [t for t, _, _ in own]

    def own_at(tick):
        return own[max(0, bisect.bisect_right(starts, tick) - 1)][1:]

    out, prev, unfit = [], None, []
    stop = min(len(bars) - 2, int(np.searchsorted(bars, last, "right")))
    fl = np.empty(stop + 2, np.int64)  # file ticks of the bar lines, a piece at a time
    for s in range(0, stop + 2, SIG_PIECE):
        fl[s:s + SIG_PIECE] = to_file(bars[s:min(s + SIG_PIECE, stop + 2)])
    lines, moved, _ = _written_lines(fl, bar_lengths(ppq))
    fl = None
    fast = getattr(speed.loops(), "bar_sigs", None)  # compiled twin of the walk below (same rows)
    got, rows = None, None
    if fast is not None:  # a stretch of bars at a time; the last signature carried to the next
        o_top, o_pow = [s[1] for s in own], [s[2] for s in own]
        parts, unf, carry = [], [], None
        for m0 in range(0, stop + 1, SIG_PIECE):
            m1 = min(m0 + SIG_PIECE, stop + 1)  # bars m0 to m1-1, their lines m0 to m1
            piece = fast(lines[m0:m1 + 1], bars[m0:m1 + 1], m1 - m0 - 1, starts, o_top, o_pow, ppq, longest, carry)
            if piece is None:
                parts = None
                break
            parts.append(piece[0])
            unf.append(piece[1])
            carry = piece[2]
        if parts is not None:
            got = (np.concatenate(parts) if len(parts) != 1 else parts[0], np.concatenate(unf), carry)
    if got is not None:  # rows kept as one table (Rows), not a tuple per row
        rows, unf, prev = got
        unfit = unf.tolist()
    for m in range(0, stop + 1) if got is None else ():
        f0, f1 = int(lines[m]), int(lines[m + 1])
        mine = own_at(int(bars[m]))
        sig = mine if f1 - f0 == int(bars[m + 1] - bars[m]) else signature(f1 - f0, ppq, mine[1])
        if sig is None:  # too long for one signature: as many of the longest as fit, then the rest
            at, rest = f0, f1 - f0
            if rest > longest:  # past the longest signature: those bars skipped in one division
                s = signature(longest, ppq)
                if s != prev:
                    out.append((at, *s))
                    prev = s
                skip = (rest - 1) // longest * longest
                at, rest = at + skip, rest - skip
            sig = signature(rest, ppq)
            if sig is None:  # the rest fits none: the next bar writes its own, so its line is right
                prev = None
                unfit.append(int(bars[m]))
                continue
            f0 = at
        if sig != prev:
            out.append((f0, *sig))
            prev = sig
    end = int(bars[stop + 1])
    for t, top, power in own:  # then the project's own signatures from there on
        if t >= end or t == own[max(0, bisect.bisect_right(starts, end) - 1)][0]:
            at = max(t, end)
            if (top, power) != prev:
                out.append((int(to_file(np.array([at]))[0]), top, power))
                prev = (top, power)
    if rows is not None:
        out = Rows(np.concatenate([rows, np.array(out, np.int64).reshape(-1, 3)]))
    return out, unfit, [int(bars[m + 1]) for m in moved]
