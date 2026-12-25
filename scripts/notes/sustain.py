"""
Sustain (right-click "Sustain..."): a shape's notes held on, made for lagging out MIDI players.

sh["sustain"] = {} (the hold gap worked out by itself), + "gap": beats (typed), + "most": beats (each note at most
this long). Each key row on its own: notes whose gaps are no longer than the hold gap make one group, and every note
of a group ends where the group's last note ends (stacked on the same key), or at its start + "most" if that comes
first (never shorter than it was). Longer gaps are holes in the shape and stay empty, so its look is kept.
Stops ("every": beats from the first note's start, + "from"; "stops": {"at": [share of the notes' time, from the
first start to the last end before Sustain, so they stretch with the shape], "past"?, "off"? (kept while unticked)}):
every note sounding across one ends there and the sustain starts again on the same tick, one note per key (no gap:
the look is kept). "past": a stop put past the last end holds each key row's last group on to it.
Done last, after everything else that makes the shape's notes; only lengths change. A sustained shape keeps its
overlaps in every Channels mode, other shapes still fix their clashes with it (engine.render).
"""

import math

import numpy as np

from files.speed import key_sort, loops

MOST_GAP = 10 ** 4  # in beats
MOST_STOPS = 10 ** 6
MOST_PIECES = 20 * 10 ** 6  # same limit as Chop
MOST_POINTS = 10 ** 4
MOST_PAST = 1000  # in the notes' lengths


def clean_sustain(s):
    """sh["sustain"] from a file -> cleaned copy, or None if not a dict."""
    if not isinstance(s, dict):
        return None
    out = {}
    gap = _beats(s.get("gap"))
    if gap is not None:
        out["gap"] = gap
    most = _beats(s.get("most"))
    if most:  # 0 = nothing to hold
        out["most"] = most
    every = _beats(s.get("every"))
    if every:
        out["every"] = every
        at = _beats(s.get("from"))
        if at:
            out["from"] = at
    stops = s.get("stops")
    if isinstance(stops, dict):
        at, raw = [], stops.get("at")
        for f in raw if isinstance(raw, list) else []:
            try:
                f = float(f)
            except (TypeError, ValueError):
                continue
            if math.isfinite(f) and 0 < f <= MOST_PAST:
                at.append(f)
        out["stops"] = {"at": sorted(set(at))[:MOST_POINTS]}
        for key in ("past", "off"):
            if stops.get(key) is True:
                out["stops"][key] = True
    return out


def _beats(v):
    """Length in beats from a file, clamped to 0..MOST_GAP; None if not a number."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return min(max(v, 0.0), MOST_GAP) if math.isfinite(v) else None


def is_sustained(sh):
    """True if the notes can be held: never a Hz bass or a picture (user: holding ruins them)."""
    return isinstance(sh.get("sustain"), dict) and not sh.get("hz") and "picture" not in sh


def sustain_on(sh):
    """is_sustained and its Sustain step not switched off in Properties (an off step is skipped: its notes aren't held).
    Windows editing the Sustain ask is_sustained, not this."""
    return is_sustained(sh) and ["sustain", 0] not in [list(t) for t in sh.get("off") or ()]


def row_order(notes):
    """notes (start, end, pitch, ...) -> (key-by-key order in time, gap = time since all earlier notes on its key ended;
    -1 = a row's first note). All colours share one row (user: held whole)."""
    order = row_order_only(notes)
    got = compiled_gaps(notes, order)
    if got is not None:
        return order, got[0]
    s, e, p = notes[order, 0], notes[order, 1], notes[order, 2]
    gap = np.full(len(s), -1, np.int64)
    if len(s) > 1:
        same = p[1:] == p[:-1]
        shift = int(e.max() - e.min()) + 1  # lifts each row past the one before
        row = np.concatenate([[0], np.cumsum(~same)])
        ran = np.maximum.accumulate(e - e.min() + row * shift) - row * shift + e.min()
        gap[1:] = np.where(same, np.maximum(s[1:] - ran[:-1], 0), -1)
    return order, gap


def row_order_only(notes):
    """key by key, in time: np.lexsort((start, key)), compiled when it can."""
    return key_sort(notes[:, 2], notes[:, 0])


def compiled_gaps(notes, order):
    """row_order's gaps from the compiled loop: (gaps, copies), or None = NumPy way."""
    from files.speed import loops
    fast = getattr(loops(), "row_gaps", None)
    if fast is None or len(order) < 2 or notes.dtype != np.int64 or notes.ndim != 2 or notes.shape[1] < 3:
        return None
    return fast(notes, order)


def runs_in(notes, order, gap, k=None):
    """Groups from the compiled loop: (first place, count, last end) each; None = NumPy way. order: notes in (k, start)
    order; k: each note's row (default key)."""
    from files.speed import loops
    fast = loops()
    if fast is None or len(order) < 2 or gap < 0:
        return None
    s = notes[:, 0].astype(np.int64)
    e = notes[:, 1].astype(np.int64)
    k = (notes[:, 2] if k is None else k).astype(np.int64)
    lo, k0 = int(s.min()), int(k.min())
    big = int(e.max()) - lo + int(gap) + 2
    if big <= 0 or (int(k.max()) - k0 + 1) * big >= 1 << 62:
        return None
    s, e, k = np.ascontiguousarray(s - lo), np.ascontiguousarray(e - lo), np.ascontiguousarray(k - k0)
    rk, ra, rb = fast.ring_runs(s, e, k, np.ascontiguousarray(order, np.int64), int(gap), big)
    at = (k * big + s)[order]  # sorted for searchsorted
    first = np.searchsorted(at, rk * big + ra, side="left")
    lens = np.diff(np.append(first, len(order)))
    return first, lens, rb + lo


def auto_gap(notes):
    """Hold gap in ticks: the most common gap between notes on a key, plus a little. Holes don't count."""
    if len(notes) < 2:
        return 1
    return gap_of(row_order(notes)[1])


def gap_of(gaps):
    """row_order's gaps -> the hold gap in ticks (most common gap, plus half, at least 1)."""
    gaps = gaps[gaps >= 0]
    if not len(gaps):
        return 1
    vals, counts = np.unique(gaps, return_counts=True)
    most = int(vals[np.argmax(counts)])
    return most + max(1, most // 2)


def hold_gap(sus, notes, ppq):
    """Hold gap in ticks: the typed one, else auto_gap."""
    if "gap" in sus:
        return int(round(sus["gap"] * ppq))
    if "_auto" in sus:  # set before any glue by engine.auto_sustain
        return sus["_auto"]
    return auto_gap(notes)


def sustained(notes, sus, ppq, reach=None):
    """notes (start, end, pitch, velocity) -> each group's notes held to its last end (or start + most, if first; never
    shorter). reach: tick each row's last group is held to, past the shape's end."""
    if len(notes) < (1 if reach is not None else 2):
        return notes
    gap = hold_gap(sus, notes, ppq)
    order = key_sort(notes[:, 2], notes[:, 0])
    got = runs_in(notes, order, gap)
    if got is not None:  # compiled loop: same groups
        first, lens, run_end = got
        group = np.repeat(np.arange(len(first), dtype=np.int64), lens)
        ends = np.repeat(run_end, lens)
    else:
        order, gaps = row_order(notes)
        new = (gaps < 0) | (gaps > gap)  # gap -1 = a row's first note
        first = np.flatnonzero(new)
        group = np.cumsum(new) - 1
        ends = np.maximum.reduceat(notes[order, 1], first)[group]
    if reach is not None:
        p = notes[order, 2]
        last = np.flatnonzero(np.append(p[1:] != p[:-1], True))
        row = np.cumsum(np.append(0, p[1:] != p[:-1]))
        ends = np.where(group == group[last][row], np.maximum(ends, reach), ends)
    if "most" in sus:
        ends = np.maximum(notes[order, 1], np.minimum(ends, notes[order, 0] + max(1, round(sus["most"] * ppq))))
    out = notes.copy()
    out[order, 1] = ends
    return out


def held(notes, tracks, sus, ppq):
    """Sustained notes and tracks (engine.fx_notes): sustained, then cut at the stops."""
    stops = stop_ticks(notes, sus, ppq)
    reach = int(stops[-1]) if len(stops) and stops[-1] > notes[:, 1].max() else None
    notes = sustained(notes, sus, ppq, reach)
    return cut_at(notes, tracks, stops) if len(stops) else (notes, tracks)


def stop_ticks(notes, sus, ppq):
    """Sorted stop ticks inside the notes' time, from the notes before Sustain (past the end with 'past'): every-beat
    ones and hand-put ones."""
    if not len(notes):
        return np.zeros(0, np.int64)
    lo, hi = int(notes[:, 0].min()), int(notes[:, 1].max())
    got = [np.zeros(0, np.int64)]
    if "every" in sus:
        step = max(1, round(sus["every"] * ppq))
        first = lo + round(sus.get("from", 0) * ppq)
        k0 = max(0, (lo - first) // step + 1)  # first stop after the start
        k1 = min((hi - 1 - first) // step + 1, k0 + MOST_STOPS)
        got.append(first + step * np.arange(k0, max(k0, k1), dtype=np.int64))
    stops = sus.get("stops")
    if stops and not stops.get("off") and stops["at"]:
        at = lo + np.round(np.asarray(stops["at"], float) * (hi - lo)).astype(np.int64)
        got.append(at[(at > lo) & ((at < hi) | bool(stops.get("past")))])
    return np.unique(np.concatenate(got))


def stop_tick(notes, f):
    """Hand-put stop (share f) -> tick, for these notes before Sustain."""
    lo, hi = int(notes[:, 0].min()), int(notes[:, 1].max())
    return lo + int(round(f * (hi - lo)))


def alike(sus):
    """sh['sustain'] without the hand-put stops: shapes differing only in those count as alike."""
    if not isinstance(sus, dict) or not isinstance(sus.get("stops"), dict):
        return sus
    return dict(sus, stops={k: v for k, v in sus["stops"].items() if k != "at"})


def carry_shares(olds, notes, top):
    """olds: [(shares, old notes before Sustain)], notes: the new shape's, top: old last end -> shares for the same
    ticks; past its end only if top is reached."""
    if not len(notes):
        return []
    lo, hi = int(notes[:, 0].min()), int(notes[:, 1].max())
    out = set()
    for at, old in olds:
        if not len(old) or not at:
            continue
        for f in at:
            t = stop_tick(old, f)
            f2 = stop_share(notes, t)
            if f2 is not None and (lo < t < hi or t >= hi and hi >= top) and 0 < f2 <= MOST_PAST:
                out.add(f2)
    return sorted(out)[:MOST_POINTS]


def stop_share(notes, tick):
    """Tick -> share, the reverse of stop_tick (None if the notes have no length)."""
    lo, hi = int(notes[:, 0].min()), int(notes[:, 1].max())
    return (tick - lo) / (hi - lo) if hi > lo else None


def _cover(notes, stops):
    """Per note: (a, b) = stops it sounds across (a start on a stop counts). Plus per-key stretches of reached stops
    laid end to end: (place per note, stretch list, total places, reaching notes in (key, first stop) order: places
    never go down)."""
    s, e, p = notes[:, 0], notes[:, 1], notes[:, 2]
    a = np.searchsorted(stops, s, side="left").astype(np.int64)
    b = np.searchsorted(stops, e, side="left").astype(np.int64)
    hit = np.flatnonzero(b > a)
    if not len(hit):
        return a, b, hit, None, None, 0, hit
    o = hit[key_sort(p[hit].astype(np.int64), a[hit])]
    po, ao, bo = p[o], a[o], b[o]
    row = np.concatenate([[0], np.cumsum(po[1:] != po[:-1])])
    lift = int(len(stops)) + 1  # lifts each row past the one before, as in row_order
    ran = np.maximum.accumulate(bo + row * lift) - row * lift
    new = np.ones(len(o), bool)
    new[1:] = (po[1:] != po[:-1]) | (ao[1:] >= ran[:-1])
    first = np.flatnonzero(new)
    seg = np.cumsum(new) - 1
    ends = np.maximum.reduceat(bo, first) if len(first) else bo
    lens = ends - ao[first]
    offs = np.concatenate([[0], np.cumsum(lens)[:-1]])
    place = np.empty(len(notes), np.int64)
    place[o] = offs[seg] + ao - ao[first][seg]
    return a, b, hit, place, (po[first], ao[first], offs, lens), int(lens.sum()), o


def _range_max(n, starts, lens, vals, fill):
    """Per place, the max of vals over the ranges covering it (fill if none). Each range uses its two biggest
    power-of-two blocks, pushed down level by level: cost ~ n, not notes x stops."""
    out = np.full(n, fill, vals.dtype)
    if not len(starts):
        return out
    lv = np.frexp(lens.astype(np.float64))[1] - 1  # floor of log2
    for k in range(int(lv.max()), -1, -1):
        h = 1 << k
        if k < int(lv.max()):  # a block of 2h at i covers blocks of h at i and i + h
            nxt = out.copy()
            np.maximum(nxt[h:], out[:-h], out=nxt[h:])
            out = nxt
        m = lv == k
        if m.any():
            np.maximum.at(out, starts[m], vals[m])
            np.maximum.at(out, starts[m] + lens[m] - h, vals[m])
    return out


def too_many_pieces(notes, stops):
    """True if cutting these notes at these stops gives more than MOST_PIECES notes."""
    return len(stops) > 0 and len(notes) > 0 and len(notes) + _cover(notes, stops)[5] > MOST_PIECES


def cut_at(notes, tracks, stops):
    """Cuts notes at each stop: they end there, a new one starts on the same tick. Notes starting on a stop on one key
    merge (loudest velocity, longest length). Per key row and stop; too many pieces = left whole."""
    a, b, hit, place, segs, n, o = _cover(notes, stops)
    if segs is None or len(notes) + n > MOST_PIECES:
        return notes, tracks
    s, e = notes[:, 0], notes[:, 1]
    idx = np.int64(1) << 32
    fast = loops()
    if fast is not None:  # compiled loop: same result in one pass
        m = len(o)
        reach, loud, last = np.empty(n, np.int64), np.empty(n, np.int64), np.empty(n, np.int64)
        col = [np.ascontiguousarray(notes[:, c], np.int64) for c in (3, 1)]
        fast.stop_pieces(np.ascontiguousarray(o, np.int64), place, a, b, col[0], col[1], reach, loud, last,
                         np.empty(m, np.int64), np.empty(m, np.int64))
    else:
        lens = b[hit] - a[hit]
        starts = place[hit]
        reach = _range_max(n, starts, lens, b[hit].astype(np.int64), np.int64(-1))
        loud = _range_max(n, starts, lens, notes[hit, 3].astype(np.int64) * idx + hit, np.int64(-1))
        last = np.full(n, -1, np.int64)
        np.maximum.at(last, starts + lens - 1, e[hit].astype(np.int64))
    pitch, first, offs, seglen = segs
    j = np.repeat(first - offs, seglen) + np.arange(n)
    take = (loud & (idx - 1)).astype(np.int64)
    new = notes[take].copy()
    new[:, 0] = stops[j]
    new[:, 1] = np.where(reach > j + 1, stops[np.minimum(j + 1, len(stops) - 1)], last)
    new[:, 3] = loud >> 32
    head = hit[s[hit] < stops[a[hit]]]  # lead-in: notes not starting on a stop
    lead = notes[head].copy()
    lead[:, 1] = stops[a[head]]
    whole = np.ones(len(notes), bool)
    whole[hit] = False
    out = np.concatenate([notes[whole], lead, new])
    if tracks is None:
        return out, None
    tr = np.asarray(tracks)
    return out, np.concatenate([tr[whole], tr[head], tr[take]])


def cut_by(normal, held):
    """Normal notes end where a held note on the same key and slot starts inside them; held notes are never cut."""
    if not len(normal) or not len(held):
        return normal
    lo = int(min(normal[:, 0].min(), held[:, 0].min()))
    # one number per key + slot pair (a 2-column unique took 3 s on 3 M notes)
    k0 = int(min(normal[:, 2].min(), held[:, 2].min()))
    span = int(max(normal[:, 2].max(), held[:, 2].max())) - k0 + 1
    s0 = int(min(normal[:, 4].min(), held[:, 4].min()))
    codes = (int(max(normal[:, 4].max(), held[:, 4].max())) - s0 + 1) * span
    sb = int(max(normal[:, 0].max(), held[:, 0].max()) - lo).bit_length()
    has = True
    if (codes - 1).bit_length() + sb <= 62:  # pair and start in one number when they fit
        hp = (held[:, 4] - s0) * span + (held[:, 2] - k0)
        npair = (normal[:, 4] - s0) * span + (normal[:, 2] - k0)
    elif codes < 1 << 62:  # pairs numbered from the held notes only
        sb = 40
        hc = (held[:, 4] - s0) * span + (held[:, 2] - k0)
        nc = (normal[:, 4] - s0) * span + (normal[:, 2] - k0)
        own, hp = np.unique(hc, return_inverse=True)
        hp = hp.reshape(-1).astype(np.int64)
        npair = np.minimum(np.searchsorted(own, nc), len(own) - 1)
        has = own[npair] == nc  # a pair no held note has is never cut
    else:
        sb = 40
        _, pair = np.unique(np.concatenate([held[:, [4, 2]], normal[:, [4, 2]]]), axis=0, return_inverse=True)
        pair = pair.reshape(-1).astype(np.int64)
        hp, npair = pair[:len(held)], pair[len(held):]
    hk = np.sort(hp << sb | (held[:, 0] - lo))
    nk = npair << sb | (normal[:, 0] - lo)
    at = np.searchsorted(hk, nk, side="right")
    ok = at < len(hk)
    nxt = hk[np.minimum(at, len(hk) - 1)]
    start = (nxt & ((1 << sb) - 1)) + lo
    cut = has & ok & (nxt >> sb == nk >> sb) & (start < normal[:, 1])
    if not cut.any():
        return normal
    out = normal.copy()
    out[cut, 1] = start[cut]
    return out
