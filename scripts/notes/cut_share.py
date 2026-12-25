"""Cut pieces share the whole's notes (PLAN.md "Cut pieces share the whole's notes", 2026-11-19).

A line piece that hasn't changed since the cut (only moved) makes no notes of its own: its whole is made ONCE,
exactly as if never cut (every step: Sustain, Gate steps, flips, Colours, pages, overlaps), cut at every cut of its
shape into parts, and each part goes to one piece, so the pieces together always hold exactly the whole's notes:
- a note goes to the piece holding the place on the line where it starts: a note the line itself made (same start
  and key as one of its plain line notes) by that note's spot; any other (moved by a step) by its start in time, or
  on a line going back in time / a joined curve by the nearest stretch of the line;
- a cut cuts the note it goes through (sounding there on the crossing key, the one starting last) and, on a
  Sustained line that never goes back in time, every note sounding there on the rows it takes in (every row for a
  Slice, the loop's rows for a Lasso: slice-2.md "SWEEP PICKS 2026-11-19"); the part after a cut goes to the piece on
  the later side of it.
The whole and its parts are made once for all its pieces (each piece only picks its own).
A line piece shares() says no to (not a piece any more) is made as a shape of its own.
"""
import json
import math

import numpy as np

from files import speed
from notes.sliced import BIG, beat_on, moved_by, source, spotted_notes, thick_of, tools, wraps

SHARE = [True]  # always on
_wholes = {}  # key: (src json, ppq, keys); value: the whole made once for all its pieces
_parts = {}  # key: whole key + cuts + held + heard way; value: cut parts and owner spots
MOST = 8


def shares(sh):
    """Is sh a line piece that takes its notes from its whole?"""
    from notes.tumour import LINE_KINDS
    cut = sh.get("cut")
    if not SHARE[0] or not isinstance(cut, dict) or sh.get("kind") not in LINE_KINDS:
        return False
    whole = cut.get("whole")
    part = cut.get("part")
    if not isinstance(whole, dict) or whole.get("cut") or not isinstance(part, list) or len(part) != 2:
        return False
    if isinstance(part[0], list):
        return False
    if (thick_of(sh) or thick_of(whole)) and not cut.get("knife"):  # a wide pen's pieces share only when cut with a
    # knife
        return False
    # older pieces (no kept whole settings): the whole is made with the piece's own; notes may differ a tick (user
    # 2026-11-19: old projects take the new notes)
    return moved_by(sh) is not None


def _whole_settings(sh):
    """The whole's settings as kept at the cut, plus the piece's own changes since; None: not kept."""
    cut = sh.get("cut") or {}
    ws, at = (cut.get("whole") or {}).get("_set"), cut.get("set_at")
    if not isinstance(ws, dict) or not isinstance(at, dict):
        return None
    from notes.sliced import settings_of
    now = settings_of(sh)
    out = dict(ws)
    for k in set(now) | set(at):
        if k == "order":  # order: the whole's; the piece's own glue / pages run after it (on_share)
            continue
        if now.get(k) != at.get(k):
            if k in now:
                out[k] = _merged(out.get(k), at.get(k), now[k])
            else:
                out.pop(k, None)
    return out


def _merged(whole, at, now):
    """A setting the piece changed since its cut: only its changed parts go into the whole's (a cut rewrites some per
    piece: Sustain stops, Gate subtract / extend graphs); non-dicts: the piece's value."""
    if not (isinstance(whole, dict) and isinstance(at, dict) and isinstance(now, dict)):
        return now
    out = dict(whole)
    for k in set(now) | set(at):
        if now.get(k) != at.get(k):
            if k in now:
                out[k] = _merged(whole.get(k), at.get(k), now[k])
            else:
                out.pop(k, None)
    return out


# steps the whole's notes already went through: skipped on a share
STEPS = ("sustain", "extend", "subtract", "gate_flip", "recolour", "order", "off", "_run", "_noglue0", "_sus",
         "_gate", "_upto", "_before", "_whole", "_whole_colours", "_order_was")


def on_share(sh):
    """Stand-in shape making a sharing piece's own glue / pages on its share (the piece without them is _share_of)."""
    # without fx / glue / order: that order is not the whole's (case 492774334)
    bare = {k: v for k, v in sh.items() if k not in ("fx", "glue", "order")}
    out = {k: v for k, v in sh.items() if k not in STEPS and k != "cut"}
    out["_share_of"] = bare
    from notes.sustain import sustain_on
    if sustain_on(sh):  # held: glue / pages keep their overlaps, as on the Sustained piece
        out["held"] = True
    if sh.get("gate_flip"):
        out["_gate"] = True
    return out


def piece_notes(sh, ppq, keys):
    """(notes, tracks) of a sharing piece, in sh's frame (sliced.made_at_cut)"""
    from notes.sliced import made_at_cut
    got = made_at_cut(sh, ppq, keys, lambda here, q, room: _share(here, q, room))
    return got if got is not None else _share(sh, ppq, keys)


def _keep(cache, key, value):
    if len(cache) >= MOST:
        cache.clear()
    cache[key] = value
    return value


def _whole_of(src, ppq, keys, pts_key=None):
    """The whole's notes as if never cut, also before beat 0 / past the keys (they may belong to a piece), with line
    spots, paths and whether it goes back in time. pts_key: the whole's fingerprint + move (keeps points out of the
    key)."""
    from notes.engine import whole_notes_tracks
    key = (json.dumps({k: v for k, v in src.items() if k != "pts"} if pts_key else src, sort_keys=True), pts_key,
           ppq, keys)
    got = _wholes.get(key)
    if got is None:
        notes, tracks = whole_notes_tracks(src, ppq, keys)
        notes = np.asarray(notes, np.int64).reshape(-1, 4)
        base, spots = spotted_notes(src, ppq, src.get("end_dot", False))
        base = np.asarray(base, np.int64).reshape(-1, 3)
        spots = np.asarray(spots, float)
        order = np.lexsort((-spots, base[:, 0], base[:, 2]))  # by key, then start; latest spot first
        paths = paths_of_src(src)
        back = len(paths) > 1 or any(len(a) > 1 and bool((np.diff(a[:, 0]) < -1e-9).any()) for a in paths)
        got = _keep(_wholes, key, (key, notes, None if tracks is None else np.asarray(tracks), base[order],
                                   spots[order], paths, back))
    return got


def paths_of_src(src):
    from notes.sliced import paths_of
    return [np.asarray(a, float) for a in paths_of(src)]


def _at(paths, u):
    """Spot u on the paths -> (beat, key, beats per spot there)."""
    k = min(int(u // BIG), len(paths) - 1)
    a = paths[k]
    if len(a) < 2:
        return float(a[0][0]), float(a[0][1]), 0.0
    r = u - k * BIG
    i = max(0, min(int(r), len(a) - 2))
    p = a[i] + (a[i + 1] - a[i]) * (r - i)
    return float(p[0]), float(p[1]), float(a[i + 1][0] - a[i][0])


def _share(sh, ppq, keys):
    src, part, same_vel = source(sh)
    for k in ("fx", "glue", "_cut_heard", "_cut_kept", "_cut_own"):  # the whole's own pages / glue, not the piece's
        src.pop(k, None)  # reading marks aren't the whole's; _from0 (beat 0) stays
    src.update(tools(sh["cut"]["whole"]))
    ws = _whole_settings(sh)
    if ws is not None:  # the whole's settings, the piece's changes on top
        from notes.sliced import settings_of
        for k in settings_of(src):
            src.pop(k, None)
        src.update(json.loads(json.dumps(ws)))
    rc = src.get("recolour")
    if isinstance(rc, dict) and ("whole" in rc or "cut_frame" in rc):
        # the whole's Recolour box and flips at the cut, as engine.stirred_piece remakes it (recolour.carried)
        then = rc.get("cut_frame")
        rc = {k: v for k, v in rc.items() if k not in ("whole", "frame", "cut_frame")}
        if then and tuple(then) != (1, 0, 0, 1):
            rc["frame"] = list(then)
        src["recolour"] = rc
    if not same_vel:  # a velocity of its own: read on top (own_velocity)
        from notes.sliced import with_whole_velocity
        src = with_whole_velocity(src, sh)
    from notes.engine import whole_token
    d = moved_by(sh)
    whole = _whole_of(src, ppq, keys, (whole_token(sh["cut"]["whole"]), round(d[0], 9), round(d[1], 9)))
    from notes.sustain import sustain_on
    held = sustain_on(src) and not whole[6]
    cuts = sh["cut"].get("group") or [[u, None] for u in part if u]  # every cut of its shape (sliced.sync_cuts)
    rows_of = {round(float(u), 9): rows for u, rows in sh["cut"].get("cuts") or ()}
    marks = []  # marks: (tick, key, rows, spot, later side)
    for u, rows in cuts:
        if not u:
            continue
        u = float(u)
        beat, key, step = _at(whole[5], u)
        rows = rows if rows is not None else rows_of.get(round(u, 9))
        marks.append((int(round(beat * ppq)), key, rows, u, step >= 0))
    marks.sort(key=lambda m: (m[0], m[3]))
    way = sh.get("_cut_heard")
    beat0 = int(round(float(src.get("_from0") or 0) * ppq))
    kept = bool(sh.get("_cut_kept"))
    own = bool(sh.get("_cut_own"))
    pkey = (whole[0], json.dumps([[m[0], m[2], m[3]] for m in marks]), held, way, beat0, kept, own)
    got = _parts.get(pkey)
    if got is None:
        got = _keep(_parts, pkey, _cut_up(whole, marks, held, way, ppq, beat0, kept, own))
    notes, tracks, owner, start0 = got
    a, b = part
    if wraps(part):  # across a closed line's start: a to the end, then start to b
        mine = (owner >= a) | (owner < b)
    else:
        mine = (owner >= (a if a else -np.inf)) & ((owner < b) if b is not None else True)
    out, start0 = notes[mine], start0[mine]
    tracks = None if tracks is None else tracks[mine]
    knife = sh["cut"].get("knife")
    if knife and len(out):  # cut through notes: the whole's notes on its side of each knife (sliced.knife_cut)
        from notes.sliced import knife_cut
        got, tracks = knife_cut(np.column_stack([out, start0]), tracks, knife, moved_by(sh), ppq)
        out, start0 = np.ascontiguousarray(got[:, :4]), got[:, 4]
        if way and len(out):  # a knife half takes the velocity heard there too (case 172320124)
            out = _knife_heard(whole[1], out, start0, way, beat0, kept, own)
    mould = sh["cut"].get("mould")
    if mould and len(out):  # cut with a mould (old cookie-cutter pieces; mould.py)
        from notes.mould import mould_cut
        got, tracks = mould_cut(np.column_stack([out, start0]), tracks, mould, moved_by(sh), ppq)
        out, start0 = np.ascontiguousarray(got[:, :4]), got[:, 4]
    if not same_vel and len(out):
        out = out.copy()
        out[:, 3] = own_velocity(sh, src, out, start0, ppq)
    # keys / beat 0 not cut here: the caller does (engine.edge_made / sliced.made_at_cut); parts past the edges stay
    return np.ascontiguousarray(out), None if tracks is None else np.asarray(tracks)


def own_velocity(sh, src, notes, start0, ppq):
    """A piece's own velocity: the whole's where its line is as it was at the cut, its own line elsewhere (user
    2026-11-02: a line sets only the notes under it)."""
    from notes.engine import cached_arrays, from0_starts, line_span
    from notes.envelope import velocity_env
    from notes.sliced import drawn_spots, own_velocities
    t = np.concatenate(cached_arrays(sh))[:, 0] * ppq
    t_lo, t_hi = line_span(sh, ppq, float(t.min()), float(t.max()))
    if t_hi - t_lo < 1e-6 * ppq:  # shrunk to a point: the whole's time span (velocity.time_span)
        wt = np.concatenate(cached_arrays(src))[:, 0] * ppq
        t_lo, t_hi = float(wt.min()), float(wt.max())
    at = from0_starts(src, notes, np.asarray(start0, float), ppq)
    at = drawn_spots(sh, at, notes[:, 0], t_lo, t_hi)
    env = velocity_env(sh)
    lo, hi = min(0.0, float(env[0][0])), max(1.0, float(env[-1][0]))
    frac = np.clip((at - t_lo) / (t_hi - t_lo), lo, hi) if t_hi > t_lo else np.zeros(len(notes))
    return own_velocities(sh, notes[:, 3], frac)


def _takes(rows, k):
    return rows is None or any(a <= k <= b for a, b in rows)


def _through(notes, t, key, over, way, owner):
    """The note a cut at tick t goes through: the last one sounding on the crossing key, else on a key 1-2 off (a
    curve's notes); -1: none."""
    q = int(np.floor(key + 0.5))
    for reach in (0, 1, 2):
        hit = np.flatnonzero(over & (np.abs(notes[:, 2] - q) <= reach))
        if len(hit):
            first = notes[hit, 0] if way else np.zeros(len(hit))
            return int(hit[np.lexsort((owner[hit], first))[-1]])
    return -1


def _heard_velocity(notes, j, t, way, beat0, kept, among=None):
    """Velocity heard at a cut through note j (Channels modes; user 2026-11-19), or None. kept: notes before beat 0
    count; among: the notes that count (Multi, user 2026-11-20)."""
    if not way:
        return None
    on = (notes[:, 2] == notes[j, 2]) & (notes[:, 0] < t)
    if among is not None:
        on &= among
    if not kept:
        on &= notes[:, 1] > beat0
    before = np.flatnonzero(on)
    if not len(before):
        return None
    starts = notes[before, 0] if kept else np.maximum(notes[before, 0], beat0)
    last = before[starts == starts.max()]
    p = int(last[np.argmax(notes[last, 3])])
    s_j = int(notes[j, 0]) if kept else max(int(notes[j, 0]), beat0)
    if p != j and starts.max() >= s_j and (way != "split" or notes[p, 1] > t):
        return int(notes[p, 3])
    return None


def _knife_heard(wnotes, out, start0, way, beat0, kept, own=False):
    """Cut halves in out take the heard velocity (_heard_velocity); own: only this piece's notes count."""
    cut = np.flatnonzero(out[:, 0] > start0)
    if not len(cut):
        return out
    among = None
    if own:
        mine = np.asarray(start0, np.int64) * (1 << 14) + out[:, 2] + 8192  # start + key packed in one number (keys
        # -4096..4095)
        among = np.isin(wnotes[:, 0] * (1 << 14) + wnotes[:, 2] + 8192, mine)
    out = out.copy()
    for i in cut.tolist():
        k, s, e = int(out[i, 2]), int(start0[i]), int(out[i, 1])
        j = np.flatnonzero((wnotes[:, 0] == s) & (wnotes[:, 2] == k) & (wnotes[:, 1] >= e))
        if len(j):
            v = _heard_velocity(wnotes, int(j[0]), int(out[i, 0]), way, beat0, kept, among)
            if v is not None:
                out[i, 3] = v
    return out


# shortcut: notes x cuts, ~1.5 s for 400 cuts on 200k notes; the cut rules are case-pinned, rework if dense lines get
# many cuts
def _cut_up(whole, marks, held, way, ppq, beat0=0, kept=False, own=False):
    """Whole's notes cut at each mark, returning the parts with owner spot and start tick (held lines cut every note
    sounding there). A cut goes through a note of the piece just before it (case 488603472: a long note of an earlier
    piece stays whole). own (Multi): a half hears only its own piece's notes (user 2026-11-20)."""
    _key, notes, tracks, base, spots, paths, back = whole
    owner, bi = _owners(notes, base, spots, paths, back, marks, ppq)
    cut_at = np.sort(np.array([m[3] for m in marks], float))
    piece0 = np.searchsorted(cut_at, owner, "right")
    start0 = notes[:, 0].copy()
    bend = np.where(bi >= 0, base[np.maximum(bi, 0), 1] if len(base) else 0, -1)  # a line note's end as the line made
    # it, before steps
    src_i = np.arange(len(notes))  # each part's note in the whole (its heard velocity reads the whole's notes)
    if not len(notes) or not marks:
        return notes, tracks, owner, start0
    out = notes.copy()
    trk = None if tracks is None else np.asarray(tracks).copy()
    prev, prevs = -np.inf, {}
    for t, key, rows, u, later in sorted(marks, key=lambda m: m[3]):
        after = u if later else float(np.nextafter(u, -np.inf))
        over = (out[:, 0] < t) & (out[:, 1] > t)
        hit = np.zeros(len(out), bool)
        # prev: the cut before it along the line, at the same tick; a cut of another Slice between them mustn't count
        # (case 211186287).
        if t in prevs:
            prev = prevs[t]
        mine = (owner >= prev) & (owner < u)
        line = mine & (bend >= 0) & (out[:, 0] < t) & (bend > t)  # line notes sounding there, as the line made them
        q = int(np.floor(key + 0.5))
        if (mine & (out[:, 2] == q) & (start0 == t) & (bend >= 0)).any():
            line &= out[:, 2] == q  # a line note on the key starting at the cut: nothing to cut (spiral case 872320488)
        j = _through(out, t, key, line, way, owner)
        if j >= 0 and not over[j]:
            j = -1  # a step ended it before the cut
        elif j < 0 and not line.any():
            j = _through(out, t, key, mine & over & (bend < 0), way, owner)  # notes a step made
        if j >= 0:
            hit[j] = True
        if held:
            take = over.copy()
            if rows is not None and take.any():
                idx = np.flatnonzero(take)
                take[idx] = [_takes(rows, int(k)) for k in out[idx, 2].tolist()]
            hit |= take
        prev = prevs[t] = u
        idx = np.flatnonzero(hit)
        if not len(idx):
            continue
        right = out[idx].copy()
        right[:, 0] = t
        if j >= 0:
            among = piece0 == np.searchsorted(cut_at, after, "right") if own else None
            v = _heard_velocity(notes, int(src_i[j]), t, way, beat0, kept, among)
            if v is not None:
                right[idx == j, 3] = v
        out[idx, 1] = t
        out = np.concatenate([out, right])
        owner = np.concatenate([owner, np.full(len(idx), after)])
        start0 = np.concatenate([start0, start0[idx]])
        bend = np.concatenate([bend, bend[idx]])
        src_i = np.concatenate([src_i, src_i[idx]])
        if trk is not None:
            trk = np.concatenate([trk, trk[idx]])
    return out, trk, owner, start0


def _owners(notes, base, spots, paths, back, marks, ppq):
    """Each note's spot on the line: where it starts."""
    n = len(notes)
    owner = np.zeros(n, float)
    bi = np.full(n, -1, np.int64)  # bi: the line note by start + key (-1: a note a step made)
    if not n:
        return owner, bi
    keyed = base[:, 2] * (1 << 40) + base[:, 0]
    want = notes[:, 2] * (1 << 40) + notes[:, 0]
    if len(keyed):
        i = np.clip(np.searchsorted(keyed, want), 0, len(keyed) - 1)
        hit = keyed[i] == want
        owner[hit] = spots[i[hit]]
        bi[hit] = i[hit]
    else:
        hit = np.zeros(n, bool)
    # a line note rounded onto a cut tick goes after the cut
    ticks = {}
    for t, key, _rows, u, _later in marks:
        ticks.setdefault(t, []).append((u, key))
    for r in np.flatnonzero(hit & np.isin(notes[:, 0], list(ticks))).tolist():
        u = owner[r]
        for c, key in ticks[int(notes[r, 0])]:
            if u < c and abs(int(notes[r, 2]) - key) <= 1:
                k = min(int(u // BIG), len(paths) - 1)
                exact = float(beat_on(paths[k], u - k * BIG)) * ppq
                if exact < notes[r, 0] - 1e-9 or c - u < 1e-6:
                    u = c
        owner[r] = u
    rest = np.flatnonzero(~hit)
    if len(rest):
        beats = notes[rest, 0] / ppq
        owner[rest] = _nearest(paths, beats, notes[rest, 2] + 0.0) if back else _by_time(paths[0], beats)
    return owner, bi


def _by_time(a, beats):
    """Spots on a line that never goes back in time, at these beats (clamped to its start and end)."""
    if len(a) < 2:
        return np.zeros(len(beats))
    t = a[:, 0]
    b = np.asarray(beats, float)
    j = np.clip(np.searchsorted(t, b, "right") - 1, 0, len(a) - 2)
    span = t[j + 1] - t[j]
    f = np.where(span > 0, (b - t[j]) / np.where(span > 0, span, 1), 0.0)
    u = j + np.clip(f, 0, 1)
    u = np.where(b <= t[0], 0.0, u)
    return np.where(b >= t[-1], float(len(a) - 1), u)


NEAR_GRID_FROM = 200_000  # points x stretches above this: _nearest_grid


def _nearest(paths, beats, keys):
    """Spots of the nearest stretches to these (beat, key) points (a beat counts as 4 keys; ties: earlier stretch)."""
    q = np.column_stack([np.asarray(beats, float) * 4, np.asarray(keys, float)])
    if len(q) * sum(max(len(a) - 1, 1) for a in paths) > NEAR_GRID_FROM:
        return _nearest_grid(paths, q)
    best_d = np.full(len(q), np.inf)
    best_u = np.zeros(len(q))
    for k, a in enumerate(paths):
        a = a * [4, 1]
        if len(a) < 2:
            if len(a):
                d = np.hypot(*(q - a[0]).T)
                better = d < best_d
                best_d[better], best_u[better] = d[better], k * BIG
            continue
        for j in range(len(a) - 1):
            p, ab = a[j], a[j + 1] - a[j]
            L = float((ab ** 2).sum())
            f = np.clip(((q - p) @ ab) / L, 0, 1) if L > 0 else np.zeros(len(q))
            d = np.hypot(*(p + f[:, None] * ab - q).T)
            better = d < best_d
            best_d[better], best_u[better] = d[better], k * BIG + j + f[better]
    return best_u


def _nearest_grid(paths, q):
    """_nearest for many points: stretches filed in grid cells, each point searched ring by ring (same answers as
    _nearest)."""
    P, AB, U0 = [], [], []
    for k, a in enumerate(paths):
        a = np.asarray(a, float).reshape(-1, 2) * [4, 1]
        if len(a) < 2:  # a lone point: a stretch of no length
            if len(a):
                P.append(a[:1])
                AB.append(np.zeros((1, 2)))
                U0.append(np.array([k * BIG], float))
            continue
        P.append(a[:-1])
        AB.append(a[1:] - a[:-1])
        U0.append(k * BIG + np.arange(len(a) - 1, dtype=float))
    if not P:
        return np.zeros(len(q))
    P, AB, U0 = np.concatenate(P), np.concatenate(AB), np.concatenate(U0)
    L = AB[:, 0] * AB[:, 0] + AB[:, 1] * AB[:, 1]
    lo = np.minimum(P, P + AB)
    hi = np.maximum(P, P + AB)
    base = np.minimum(lo.min(0), q.min(0))
    span = np.maximum(hi.max(0), q.max(0)) - base
    g = int(min(max(math.sqrt(len(P)), 1), 1024))
    cell = max(float(span.max()) / g, 1e-9)
    c0 = np.floor((lo - base) / cell).astype(np.int64)
    c1 = np.floor((hi - base) / cell).astype(np.int64)
    w = c1 - c0 + 1
    cnt = w[:, 0] * w[:, 1]
    seg = np.repeat(np.arange(len(P)), cnt)
    k = np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    W = g + 2
    key = (c0[seg, 0] + k // w[seg, 1]) * W + c0[seg, 1] + k % w[seg, 1]
    o = np.lexsort((seg, key))
    key, seg = key[o], seg[o]
    qc = np.floor((q - base) / cell).astype(np.int64)
    fast = speed.compiled("near_grid")
    if fast is not None:  # compiled version of the ring search below
        best_i, best_f = np.empty(len(q), np.int64), np.empty(len(q))
        fast.near_grid(np.ascontiguousarray(P).ravel(), np.ascontiguousarray(AB).ravel(), L, key, seg,
                       np.ascontiguousarray(q, float).ravel(), qc.ravel(), g, W, cell, best_i, best_f)
        return U0[best_i] + best_f
    best_d = np.full(len(q), np.inf)
    best_i = np.full(len(q), len(P), np.int64)
    best_f = np.zeros(len(q))
    todo = np.arange(len(q))
    r = 0
    while len(todo):
        ring = [(dx, dy) for dx in range(-r, r + 1) for dy in range(-r, r + 1) if max(abs(dx), abs(dy)) == r]
        for dx, dy in ring:
            cx, cy = qc[todo, 0] + dx, qc[todo, 1] + dy
            ok = (cx >= 0) & (cy >= 0) & (cx <= g + 1) & (cy <= g + 1)
            want = np.where(ok, cx * W + cy, -1)
            s, e = np.searchsorted(key, want, "left"), np.searchsorted(key, want, "right")
            n = e - s
            if not n.any():
                continue
            pt = np.repeat(todo, n)
            sg = seg[np.repeat(s, n) + (np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n))]
            d0 = q[pt] - P[sg]
            ll = L[sg]
            f = np.where(ll > 0, np.clip((d0[:, 0] * AB[sg, 0] + d0[:, 1] * AB[sg, 1]) / np.where(ll > 0, ll, 1),
                                         0, 1), 0.0)
            d = np.hypot(*(P[sg] + f[:, None] * AB[sg] - q[pt]).T)
            better = (d < best_d[pt]) | ((d == best_d[pt]) & (sg < best_i[pt]))
            if better.any():
                pt, sg, d, f = pt[better], sg[better], d[better], f[better]
                oo = np.lexsort((sg, d, pt))  # each point's best: least d, then earliest stretch
                pt, sg, d, f = pt[oo], sg[oo], d[oo], f[oo]
                first = np.r_[True, pt[1:] != pt[:-1]]
                pt, sg, d, f = pt[first], sg[first], d[first], f[first]
                take = (d < best_d[pt]) | ((d == best_d[pt]) & (sg < best_i[pt]))
                pt, sg, d, f = pt[take], sg[take], d[take], f[take]
                best_d[pt], best_i[pt], best_f[pt] = d, sg, f
        # done when nothing outside the searched rings can be nearer; past the grid: all
        done = (best_d < r * cell) | (r > g + 2)
        todo = todo[~done[todo]]
        r += 1
    return U0[best_i] + best_f
